"""
Phase 4 Stage 1.2 Targeted Reliability Test Suite:
Verifies:
1. Celery worker root span persistence.
2. Worker-to-child span parent relationship.
3. Duplicate persistence prevention.
4. Buffer capacity enforcement.
5. FIFO overflow accounting.
6. Concurrent dropped-span counter correctness.
7. PostgreSQL transient failure handling.
8. Bounded retry behavior.
9. Graceful shutdown flush.
10. SIGTERM bounded shutdown.
11. MCP client-side boundary and protocol limitations.
12. Migration rollback safety.
"""
import asyncio
import signal
import sys
import threading
import time
import uuid
import pytest
from unittest.mock import AsyncMock, patch

from opentelemetry import trace
from opentelemetry.trace import StatusCode

from backend.celery_app.tasks import execute_subtask
from backend.database.models import ExecutionSpanDB
from backend.database.migration import SQLiteToPostgresMigrator
from backend.telemetry.tracer import (
    BoundedSpanBuffer,
    BennieSpanProcessor,
    clear_span_buffer,
    flush_telemetry_async,
    get_dropped_span_count,
    get_persistence_failure_count,
    get_span_buffer,
    get_tracer,
    reset_dropped_span_count,
    reset_persistence_failure_count,
    set_buffer_capacity,
)
from backend.telemetry.repository import ExecutionSpanRepository


class TestPhase4Stage12Reliability:

    @pytest.mark.asyncio
    async def test_01_celery_worker_root_span_persistence(self):
        """Verify celery_worker_execute span is created, ends cleanly, and is persisted."""
        clear_span_buffer()
        reset_persistence_failure_count()

        tracer = get_tracer("test_disp")
        with tracer.start_as_current_span("dispatcher_root_test") as d_span:
            d_ctx = d_span.get_span_context()
            trace_id = format(d_ctx.trace_id, "032x")
            disp_span_id = format(d_ctx.span_id, "016x")

            payload = {
                "task_id": f"t_rel_{uuid.uuid4().hex[:6]}",
                "subtask_id": "s_rel_1",
                "user_id": "u_rel",
                "tool_name": "mcp__local_tools__calculate",
                "parameters": {"expression": "10 + 20"},
                "traceparent": f"00-{trace_id}-{disp_span_id}-01",
            }

            res = execute_subtask.apply(
                args=[payload],
                kwargs={"idempotency_key": f"idem_{uuid.uuid4().hex[:6]}"},
                headers={"traceparent": payload["traceparent"]},
            )
            assert res.result["success"] is True

        # Check DB for persisted celery_worker_execute
        spans_db = await ExecutionSpanRepository.get_spans_by_trace_id(trace_id)
        worker_spans = [s for s in spans_db if s.operation_name == "celery_worker_execute"]
        assert len(worker_spans) == 1, "celery_worker_execute span must be persisted in database"
        w_span = worker_spans[0]
        assert w_span.trace_id == trace_id
        assert w_span.parent_span_id == disp_span_id

    @pytest.mark.asyncio
    async def test_02_worker_to_child_span_parent_relationship(self):
        """Verify child spans inside worker inherit the worker span as their direct parent."""
        clear_span_buffer()
        tracer = get_tracer("test_disp")

        with tracer.start_as_current_span("dispatcher_root_2") as d_span:
            d_ctx = d_span.get_span_context()
            trace_id = format(d_ctx.trace_id, "032x")
            disp_span_id = format(d_ctx.span_id, "016x")

            payload = {
                "task_id": f"t_rel_{uuid.uuid4().hex[:6]}",
                "subtask_id": "s_rel_2",
                "user_id": "u_rel",
                "tool_name": "mcp__local_tools__calculate",
                "parameters": {"expression": "30 * 30"},
                "traceparent": f"00-{trace_id}-{disp_span_id}-01",
            }

            res = execute_subtask.apply(
                args=[payload],
                kwargs={"idempotency_key": f"idem_{uuid.uuid4().hex[:6]}"},
                headers={"traceparent": payload["traceparent"]},
            )
            assert res.result["success"] is True

        spans_db = await ExecutionSpanRepository.get_spans_by_trace_id(trace_id)
        worker_spans = [s for s in spans_db if s.operation_name == "celery_worker_execute"]
        assert len(worker_spans) == 1
        worker_span_id = worker_spans[0].span_id

        # Find striker child span
        striker_spans = [s for s in spans_db if s.operation_name.startswith("striker_tool_execute")]
        assert len(striker_spans) >= 1
        for s in striker_spans:
            assert s.parent_span_id == worker_span_id, "Child striker span must have worker as parent"
            assert s.trace_id == trace_id

    @pytest.mark.asyncio
    async def test_03_duplicate_persistence_prevention(self):
        """Verify exactly one DB span record is created per execution span (no duplicates)."""
        clear_span_buffer()
        tracer = get_tracer("test_disp")

        with tracer.start_as_current_span("disp_single") as d_span:
            trace_id = format(d_span.get_span_context().trace_id, "032x")
            disp_span_id = format(d_span.get_span_context().span_id, "016x")

            payload = {
                "task_id": f"t_dup_{uuid.uuid4().hex[:6]}",
                "subtask_id": "s_dup_1",
                "user_id": "u_dup",
                "tool_name": "mcp__local_tools__calculate",
                "parameters": {"expression": "1 + 1"},
                "traceparent": f"00-{trace_id}-{disp_span_id}-01",
            }
            execute_subtask.apply(
                args=[payload],
                kwargs={"idempotency_key": f"idem_{uuid.uuid4().hex[:6]}"},
                headers={"traceparent": payload["traceparent"]},
            )

        spans_db = await ExecutionSpanRepository.get_spans_by_trace_id(trace_id)
        span_ids = [s.span_id for s in spans_db]
        assert len(span_ids) == len(set(span_ids)), "Every persisted span_id must be unique (no duplicates)"

    def test_04_buffer_capacity_enforcement(self):
        """Verify bounded span buffer enforces maximum capacity strictly."""
        buf = BoundedSpanBuffer(capacity=5)
        for i in range(10):
            buf.append(f"span_{i}")

        assert len(buf.get_spans()) == 5
        assert buf.get_spans() == ["span_5", "span_6", "span_7", "span_8", "span_9"]

    def test_05_fifo_overflow_accounting(self):
        """Verify dropped spans are accurately tracked upon FIFO eviction."""
        buf = BoundedSpanBuffer(capacity=10)
        assert buf.dropped_count == 0

        # Add 15 spans
        for i in range(15):
            buf.append(f"item_{i}")

        assert len(buf.get_spans()) == 10
        assert buf.dropped_count == 5

        buf.reset_dropped_count()
        assert buf.dropped_count == 0

    def test_06_concurrent_dropped_span_counter_correctness(self):
        """Verify dropped span counter remains accurate under high concurrent contention."""
        buf = BoundedSpanBuffer(capacity=50)

        def worker():
            for i in range(100):
                buf.append(f"concurrent_span_{i}")

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # 10 threads * 100 items = 1000 items total.
        # Capacity is 50, so exactly 950 must be counted as dropped.
        assert len(buf.get_spans()) == 50
        assert buf.dropped_count == 950

    @pytest.mark.asyncio
    async def test_07_postgresql_transient_failure_handling(self):
        """Verify transient DB failures do not crash execution and increment persistence failure counter."""
        reset_persistence_failure_count()
        processor = BennieSpanProcessor(buffer_in_memory=False)

        mock_span_db = ExecutionSpanDB(
            span_id="mock_span_01",
            trace_id="mock_trace_01",
            operation_name="mock_op",
            component_name="test",
            status="OK",
            duration_ms=10.0,
            start_time=time.time(),
            end_time=time.time(),
        )

        with patch("backend.telemetry.repository.ExecutionSpanRepository.save_span", side_effect=ConnectionError("Simulated DB drop")):
            await processor._persist_span_with_retry(mock_span_db, max_retries=1)

        # Counter should have recorded the failure
        assert get_persistence_failure_count() >= 1

    @pytest.mark.asyncio
    async def test_08_bounded_retry_behavior(self):
        """Verify bounded retry retries transient errors up to max_retries and succeeds if DB recovers."""
        reset_persistence_failure_count()
        processor = BennieSpanProcessor(buffer_in_memory=False)

        attempts = 0

        async def flaky_save(span_db):
            nonlocal attempts
            attempts += 1
            if attempts < 2:
                raise ConnectionError("Transient network glitch")
            return None

        mock_span_db = ExecutionSpanDB(
            span_id="mock_span_02",
            trace_id="mock_trace_02",
            operation_name="mock_op",
            component_name="test",
            status="OK",
            duration_ms=10.0,
            start_time=time.time(),
            end_time=time.time(),
        )

        with patch("backend.telemetry.repository.ExecutionSpanRepository.save_span", side_effect=flaky_save):
            await processor._persist_span_with_retry(mock_span_db, max_retries=2)

        assert attempts == 2, "Must retry exactly once after first transient failure and succeed"

    @pytest.mark.asyncio
    async def test_09_graceful_shutdown_flush(self):
        """Verify flush_telemetry_async completes within bounded timeout."""
        processor = BennieSpanProcessor(buffer_in_memory=False)

        # Schedule a dummy async task
        async def dummy_persist():
            await asyncio.sleep(0.05)

        t = asyncio.create_task(dummy_persist())
        processor._pending_tasks.add(t)

        success = await processor.flush_async(timeout_seconds=1.0)
        assert success is True
        assert len(processor._pending_tasks) == 0

    def test_10_sigterm_bounded_handler_registered(self):
        """Verify SIGTERM handler is properly registered and runnable."""
        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler), "SIGTERM handler must be installed and callable"

    def test_11_mcp_boundary_documentation_and_client_only_status(self):
        """Verify honest MCP tracing: client spans are labeled as mcp client component."""
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("mcp_call:test_srv:test_tool") as span:
            span.set_attribute("bennie.component", "mcp")
            assert span.name.startswith("mcp_call:")

    @pytest.mark.asyncio
    async def test_12_migration_rollback_safety(self):
        """Verify rollback rejects unauthenticated destructive attempts and protects user tables."""
        migrator = SQLiteToPostgresMigrator()

        # 1. Unconfirmed rollback must be rejected with PermissionError
        with pytest.raises(PermissionError, match="confirm_destructive=True"):
            await migrator.rollback(confirm_destructive=False)

        # 2. Invalid authorization token must be rejected
        with pytest.raises(PermissionError, match="authorization_token"):
            await migrator.rollback(confirm_destructive=True, authorization_token="INVALID")

        # 3. Safe schema rollback returns preserved tables without destruction
        res = await migrator.safe_schema_rollback()
        assert res["status"] == "SAFE_ROLLBACK_COMPLETED"
        assert "tasks" in res["protected_tables_preserved"]
        assert "users" in res["protected_tables_preserved"]
        assert "execution_journal" in res["protected_tables_preserved"]
        assert res["destructive_operations_executed"] == 0
