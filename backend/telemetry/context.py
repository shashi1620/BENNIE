import enum
import logging
import re
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from opentelemetry import context, trace
from opentelemetry.trace import NonRecordingSpan, SpanContext, TraceFlags
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator

logger = logging.getLogger("bennie.telemetry.context")

PROPAGATOR = TraceContextTextMapPropagator()


def inject_trace_context(carrier: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Injects current active W3C trace context into carrier dict."""
    if carrier is None:
        carrier = {}
    PROPAGATOR.inject(carrier)
    return carrier


def extract_trace_context(carrier: Dict[str, str]) -> context.Context:
    """Extracts W3C trace context from carrier dict."""
    if not carrier:
        return context.Context()
    return PROPAGATOR.extract(carrier)

HEX_32_RE = re.compile(r"^[0-9a-fA-F]{32}$")
HEX_16_RE = re.compile(r"^[0-9a-fA-F]{16}$")


class CorrelationStatus(str, enum.Enum):
    CORRELATION_RESTORED = "CORRELATION_RESTORED"
    ROOT_EXECUTION = "ROOT_EXECUTION"
    CORRELATION_UNAVAILABLE_MISSING_PARENT = "CORRELATION_UNAVAILABLE_MISSING_PARENT"
    CORRELATION_REJECTED_INVALID_IDENTIFIERS = "CORRELATION_REJECTED_INVALID_IDENTIFIERS"


@dataclass
class BoundaryContextInfo:
    task_context: context.Context
    correlation_status: str
    is_unlinked_attempt: bool
    was_ambient_contaminated: bool
    stale_ambient_span_id: Optional[str]
    stale_ambient_trace_id: Optional[str]


def resolve_execution_context(
    persisted_trace_id_hex: Optional[str] = None,
    persisted_parent_span_id_hex: Optional[str] = None,
    is_redelivery: bool = False,
) -> Tuple[context.Context, str, bool]:
    """
    Deterministically resolves OpenTelemetry context for execution.
    NEVER calls context.get_current(). Never leaks ambient thread context.

    Returns:
        (resolved_context, correlation_status, is_unlinked_attempt)
    """
    # Case B: Genuine new root execution
    if not persisted_trace_id_hex and not persisted_parent_span_id_hex and not is_redelivery:
        return context.Context(), CorrelationStatus.ROOT_EXECUTION.value, False

    # Syntax and non-zero validation
    valid_trace = bool(
        persisted_trace_id_hex
        and HEX_32_RE.match(persisted_trace_id_hex)
        and int(persisted_trace_id_hex, 16) != 0
    )
    valid_parent = bool(
        persisted_parent_span_id_hex
        and HEX_16_RE.match(persisted_parent_span_id_hex)
        and int(persisted_parent_span_id_hex, 16) != 0
    )

    # Case A: Valid persisted trace and parent span
    if valid_trace and valid_parent:
        span_ctx = SpanContext(
            trace_id=int(persisted_trace_id_hex, 16),
            span_id=int(persisted_parent_span_id_hex, 16),
            is_remote=True,
            trace_flags=TraceFlags(0x01),
        )
        resolved_ctx = trace.set_span_in_context(NonRecordingSpan(span_ctx), context=context.Context())
        return resolved_ctx, CorrelationStatus.CORRELATION_RESTORED.value, False

    # Case C: Redelivery with missing or invalid parent span
    if is_redelivery and valid_trace and not valid_parent:
        logger.warning(
            f"Broker redelivery trace correlation unavailable: persisted trace_id '{persisted_trace_id_hex}' "
            f"has missing or invalid parent_span_id ('{persisted_parent_span_id_hex}'). Creating unlinked diagnostic root."
        )
        return context.Context(), CorrelationStatus.CORRELATION_UNAVAILABLE_MISSING_PARENT.value, True

    # Case D: Invalid or corrupted identifiers
    logger.warning(
        f"Rejecting invalid execution telemetry identifiers: trace_id='{persisted_trace_id_hex}', "
        f"parent_span_id='{persisted_parent_span_id_hex}'."
    )
    return context.Context(), CorrelationStatus.CORRELATION_REJECTED_INVALID_IDENTIFIERS.value, True


@contextmanager
def worker_context_boundary(
    persisted_trace_id_hex: Optional[str] = None,
    persisted_parent_span_id_hex: Optional[str] = None,
    is_redelivery: bool = False,
):
    """
    Dedicated, deterministic worker-context cleanup boundary.
    Guarantees:
      1. Detects and records any initial ambient contamination on the worker thread.
      2. Enforces an explicitly clean base context.Context().
      3. Attaches validated task context.
      4. Guarantees detaching of exact tokens on normal return, exceptions, and cancellation.
      5. Post-sanitizes the thread so no active span can leak to subsequent tasks.
    """
    # 1. Detect and inspect initial ambient thread state
    initial_ctx = context.get_current()
    initial_span = trace.get_current_span(initial_ctx)
    was_contaminated = initial_span.get_span_context().is_valid

    stale_span_id = None
    stale_trace_id = None
    if was_contaminated:
        stale_span_id = format(initial_span.get_span_context().span_id, "016x")
        stale_trace_id = format(initial_span.get_span_context().trace_id, "032x")
        logger.warning(
            f"Contaminated ambient context detected on worker thread at entry! "
            f"Stale span: {stale_span_id}, Stale trace: {stale_trace_id}. Forcing clean baseline."
        )

    # 2. Establish clean baseline
    entry_token = context.attach(context.Context())
    task_token = None
    try:
        task_ctx, corr_status, is_unlinked = resolve_execution_context(
            persisted_trace_id_hex=persisted_trace_id_hex,
            persisted_parent_span_id_hex=persisted_parent_span_id_hex,
            is_redelivery=is_redelivery,
        )
        task_token = context.attach(task_ctx)
        
        yield BoundaryContextInfo(
            task_context=task_ctx,
            correlation_status=corr_status,
            is_unlinked_attempt=is_unlinked,
            was_ambient_contaminated=was_contaminated,
            stale_ambient_span_id=stale_span_id,
            stale_ambient_trace_id=stale_trace_id,
        )
    finally:
        # Unwind task context
        if task_token is not None:
            context.detach(task_token)
        # Unwind entry context
        context.detach(entry_token)

        # 3. Post-execution sanitization guarantee:
        # Even if the thread had prior ambient contamination that detach(entry_token) restored,
        # forcibly sanitize the worker thread ContextVar to an empty Context().
        final_span = trace.get_current_span()
        if final_span.get_span_context().is_valid:
            logger.warning("Sanitizing worker thread context to empty Context() post-task.")
            context.attach(context.Context())


def execute_worker_task_safely(
    task_id: str,
    logical_execution_id: str,
    persisted_trace_id_hex: Optional[str],
    persisted_parent_span_id_hex: Optional[str],
    is_redelivery: bool,
    task_callable: Callable,
    *args,
    **kwargs,
) -> Any:
    """
    Executes a worker task wrapped inside worker_context_boundary with span telemetry.
    """
    tracer = trace.get_tracer("bennie")

    with worker_context_boundary(
        persisted_trace_id_hex=persisted_trace_id_hex,
        persisted_parent_span_id_hex=persisted_parent_span_id_hex,
        is_redelivery=is_redelivery,
    ) as boundary_info:
        span_name = "celery_execute_tool" if not boundary_info.is_unlinked_attempt else "diagnostic_unlinked_attempt"
        with tracer.start_as_current_span(span_name) as span:
            span.set_attribute("bennie.task_id", task_id)
            span.set_attribute("bennie.logical_execution_id", logical_execution_id)
            span.set_attribute("bennie.correlation_status", boundary_info.correlation_status)
            span.set_attribute("bennie.is_redelivery", is_redelivery)
            span.set_attribute("bennie.is_unlinked_attempt", boundary_info.is_unlinked_attempt)

            if persisted_trace_id_hex:
                span.set_attribute("bennie.original_trace_id", persisted_trace_id_hex)

            if boundary_info.was_ambient_contaminated:
                span.set_attribute("bennie.ambient_contamination_detected", True)
                if boundary_info.stale_ambient_span_id:
                    span.set_attribute("bennie.stale_span_id", boundary_info.stale_ambient_span_id)

            return task_callable(*args, **kwargs)

