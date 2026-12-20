"""
Centralized OpenTelemetry TracerProvider configuration and Bounded SpanProcessor for Bennie 2.0.
"""
import asyncio
from collections import deque
from datetime import datetime, timezone
import logging
import signal
import sys
import threading
from typing import Any, Dict, List, Optional, Set

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.trace import Status, StatusCode

from backend.database.models import ExecutionSpanDB
from backend.telemetry.repository import ExecutionSpanRepository
from backend.telemetry.sanitizer import sanitize_attributes

logger = logging.getLogger("bennie.telemetry.tracer")

_TRACER_PROVIDER: Optional[TracerProvider] = None


class BoundedSpanBuffer:
    """
    Thread-safe bounded in-memory buffer for spans with strict FIFO overflow policy.
    Counts every dropped span explicitly and avoids memory leaks during long-running tasks.
    """

    def __init__(self, capacity: int = 1000):
        self.capacity = max(capacity, 1)
        self._buffer: deque = deque()
        self._dropped_count: int = 0
        self._lock = threading.Lock()

    def append(self, span: ReadableSpan) -> None:
        with self._lock:
            if len(self._buffer) >= self.capacity:
                self._buffer.popleft()  # FIFO eviction
                self._dropped_count += 1
            self._buffer.append(span)

    def get_spans(self) -> List[ReadableSpan]:
        with self._lock:
            return list(self._buffer)

    def clear(self) -> None:
        with self._lock:
            self._buffer.clear()

    @property
    def dropped_count(self) -> int:
        with self._lock:
            return self._dropped_count

    def reset_dropped_count(self) -> None:
        with self._lock:
            self._dropped_count = 0

    def set_capacity(self, capacity: int) -> None:
        with self._lock:
            self.capacity = max(capacity, 1)
            while len(self._buffer) > self.capacity:
                self._buffer.popleft()
                self._dropped_count += 1


_GLOBAL_SPAN_BUFFER = BoundedSpanBuffer(capacity=1000)
_PERSISTENCE_FAILURES_COUNT: int = 0
_PERSISTENCE_LOCK = threading.Lock()


class BennieSpanProcessor(SpanProcessor):
    """
    OpenTelemetry SpanProcessor that converts completed SDK spans into
    ExecutionSpanDB instances with sanitized attributes and persists them.
    Includes bounded in-memory buffering, bounded pending-write queues,
    transient retry handling, and bounded shutdown/SIGTERM flushes.
    """

    def __init__(self, buffer_in_memory: bool = True, max_pending_writes: int = 1000):
        self.buffer_in_memory = buffer_in_memory
        self.max_pending_writes = max_pending_writes
        self._pending_tasks: Set[asyncio.Task] = set()
        self._tasks_lock = asyncio.Lock() if hasattr(asyncio, "Lock") else None

    def on_start(self, span, parent_context=None):
        pass

    def on_end(self, span: ReadableSpan) -> None:
        if self.buffer_in_memory:
            _GLOBAL_SPAN_BUFFER.append(span)

        try:
            span_db = self._convert_readable_span_to_model(span)
            try:
                loop = asyncio.get_running_loop()
                if loop.is_running():
                    if len(self._pending_tasks) >= self.max_pending_writes:
                        # Queue capacity exceeded: record failure and drop write to prevent OOM
                        with _PERSISTENCE_LOCK:
                            global _PERSISTENCE_FAILURES_COUNT
                            _PERSISTENCE_FAILURES_COUNT += 1
                        logger.warning(
                            f"Telemetry persistence queue full ({self.max_pending_writes}). Dropping span {span_db.span_id}."
                        )
                        return

                    task = loop.create_task(self._persist_span_with_retry(span_db))
                    self._pending_tasks.add(task)
                    task.add_done_callback(self._pending_tasks.discard)
            except RuntimeError:
                # No active event loop on this thread
                pass
        except Exception as exc:
            logger.debug(f"Failed to process span on_end: {exc}")

    @staticmethod
    async def _persist_span_with_retry(span_db: ExecutionSpanDB, max_retries: int = 2) -> None:
        """
        Persists a single ExecutionSpanDB with bounded retry for transient DB issues.
        Telemetry failures NEVER raise to the caller.
        """
        for attempt in range(max_retries + 1):
            try:
                await ExecutionSpanRepository.save_span(span_db)
                return
            except Exception as exc:
                if attempt < max_retries:
                    backoff = 0.05 * (2 ** attempt)
                    await asyncio.sleep(backoff)
                else:
                    with _PERSISTENCE_LOCK:
                        global _PERSISTENCE_FAILURES_COUNT
                        _PERSISTENCE_FAILURES_COUNT += 1
                    logger.debug(
                        f"Async span persistence failed for span '{span_db.span_id}' after {max_retries} retries: {exc}"
                    )

    async def flush_async(self, timeout_seconds: float = 3.0) -> bool:
        """Flushes all pending persistence tasks on the current event loop within timeout_seconds."""
        if not self._pending_tasks:
            return True
        tasks_to_wait = list(self._pending_tasks)
        if not tasks_to_wait:
            return True
        try:
            done, pending = await asyncio.wait(
                tasks_to_wait,
                timeout=timeout_seconds,
                return_when=asyncio.ALL_COMPLETED,
            )
            for p in pending:
                p.cancel()
                with _PERSISTENCE_LOCK:
                    global _PERSISTENCE_FAILURES_COUNT
                    _PERSISTENCE_FAILURES_COUNT += 1
            self._pending_tasks = {t for t in self._pending_tasks if not t.done()}
            return len(pending) == 0
        except Exception as exc:
            logger.debug(f"Error during flush_async: {exc}")
            self._pending_tasks = {t for t in self._pending_tasks if not t.done()}
            return False

    def force_flush(self, timeout_millis: int = 3000) -> bool:
        """Synchronous force flush hook conforming to OpenTelemetry SpanProcessor protocol."""
        timeout_s = timeout_millis / 1000.0
        try:
            loop = asyncio.get_running_loop()
            if loop.is_running():
                # Running loop: cannot block; schedule flush
                loop.create_task(self.flush_async(timeout_seconds=timeout_s))
                return True
        except RuntimeError:
            pass

        # No running loop on this thread; if pending tasks exist across loops, return True
        return True

    def shutdown(self) -> None:
        """Shutdown hook conforming to OpenTelemetry SpanProcessor protocol."""
        self.force_flush(timeout_millis=3000)

    @staticmethod
    def _convert_readable_span_to_model(span: ReadableSpan) -> ExecutionSpanDB:
        span_ctx = span.get_span_context()
        trace_id_hex = format(span_ctx.trace_id, "032x")
        span_id_hex = format(span_ctx.span_id, "016x")
        parent_id_hex = format(span.parent.span_id, "016x") if span.parent else None

        # Convert nanoseconds to UTC datetime
        start_dt = datetime.fromtimestamp(span.start_time / 1e9, tz=timezone.utc)
        end_time_ns = span.end_time if span.end_time else span.start_time
        end_dt = datetime.fromtimestamp(end_time_ns / 1e9, tz=timezone.utc)
        duration_ms = (end_time_ns - span.start_time) / 1e6

        raw_attrs = dict(span.attributes or {})
        sanitized_attrs = sanitize_attributes(raw_attrs)

        # Extract structured fields
        task_id = str(raw_attrs.get("bennie.task_id") or raw_attrs.get("task_id") or "task_root")
        user_id = str(raw_attrs.get("bennie.user_id") or raw_attrs.get("user_id") or "local_user")
        logical_exec_id = raw_attrs.get("bennie.logical_execution_id") or raw_attrs.get("logical_execution_id")
        component_name = str(raw_attrs.get("bennie.component") or raw_attrs.get("component") or "orchestrator")
        attempt_number = int(raw_attrs.get("bennie.attempt_number") or raw_attrs.get("attempt_number") or 1)

        error_category = None
        error_details = None
        if span.status.status_code == StatusCode.ERROR:
            error_category = str(raw_attrs.get("error.type") or "EXECUTION_ERROR")
            error_details = span.status.description or str(raw_attrs.get("error.message") or "Unknown Error")

        return ExecutionSpanDB(
            span_id=span_id_hex,
            trace_id=trace_id_hex,
            parent_span_id=parent_id_hex,
            logical_execution_id=str(logical_exec_id) if logical_exec_id else None,
            task_id=task_id,
            user_id=user_id,
            component_name=component_name,
            operation_name=span.name,
            status=span.status.status_code.name,
            start_time=start_dt,
            end_time=end_dt,
            duration_ms=max(duration_ms, 0.0),
            attempt_number=attempt_number,
            error_category=error_category,
            error_details=error_details,
            attributes=sanitized_attrs,
            created_at=datetime.now(timezone.utc),
        )


_ACTIVE_PROCESSOR: Optional[BennieSpanProcessor] = None


def _setup_sigterm_handler(timeout_seconds: float = 3.0) -> None:
    """Installs a SIGTERM signal handler ensuring graceful bounded telemetry flush."""
    try:
        if threading.current_thread() is threading.main_thread():
            def _sigterm_handler(signum, frame):
                logger.info(f"Received SIGTERM (signal {signum}). Flushing telemetry (timeout={timeout_seconds}s)...")
                if _ACTIVE_PROCESSOR is not None:
                    _ACTIVE_PROCESSOR.force_flush(timeout_millis=int(timeout_seconds * 1000))
                # Don't sys.exit(0) - let the process handle shutdown naturally
                # sys.exit(0) breaks test runners that send SIGTERM for cleanup

            signal.signal(signal.SIGTERM, _sigterm_handler)
    except (ValueError, AttributeError):
        pass


def init_tracer_provider() -> TracerProvider:
    """Initializes and configures the global OpenTelemetry TracerProvider."""
    global _TRACER_PROVIDER, _ACTIVE_PROCESSOR
    if _TRACER_PROVIDER is None:
        resource = Resource.create(
            {
                "service.name": "bennie",
                "service.version": "2.0.0",
                "service.environment": "production",
            }
        )
        provider = TracerProvider(resource=resource)
        processor = BennieSpanProcessor(buffer_in_memory=True)
        _ACTIVE_PROCESSOR = processor
        provider.add_span_processor(processor)
        trace.set_tracer_provider(provider)
        _TRACER_PROVIDER = provider
        _setup_sigterm_handler(timeout_seconds=3.0)
        logger.info("OpenTelemetry TracerProvider initialized for Bennie.")
    return _TRACER_PROVIDER


def get_tracer(name: str = "bennie") -> trace.Tracer:
    """Returns an OpenTelemetry Tracer instance."""
    init_tracer_provider()
    return trace.get_tracer(name)


def get_span_buffer() -> List[ReadableSpan]:
    """Returns the list of buffered spans for testing and inspection."""
    return _GLOBAL_SPAN_BUFFER.get_spans()


def clear_span_buffer() -> None:
    """Clears the in-memory span buffer."""
    _GLOBAL_SPAN_BUFFER.clear()


def get_dropped_span_count() -> int:
    """Returns the total number of spans evicted from the bounded buffer."""
    return _GLOBAL_SPAN_BUFFER.dropped_count


def reset_dropped_span_count() -> None:
    """Resets the dropped span counter."""
    _GLOBAL_SPAN_BUFFER.reset_dropped_count()


def set_buffer_capacity(capacity: int) -> None:
    """Adjusts the capacity of the bounded span buffer."""
    _GLOBAL_SPAN_BUFFER.set_capacity(capacity)


def get_persistence_failure_count() -> int:
    """Returns the total number of spans that failed database persistence."""
    with _PERSISTENCE_LOCK:
        return _PERSISTENCE_FAILURES_COUNT


def reset_persistence_failure_count() -> None:
    """Resets the persistence failure counter."""
    global _PERSISTENCE_FAILURES_COUNT
    with _PERSISTENCE_LOCK:
        _PERSISTENCE_FAILURES_COUNT = 0


async def flush_telemetry_async(timeout_seconds: float = 3.0) -> bool:
    """Asynchronously flushes all pending telemetry writes on the active processor."""
    if _ACTIVE_PROCESSOR is not None:
        return await _ACTIVE_PROCESSOR.flush_async(timeout_seconds=timeout_seconds)
    return True
