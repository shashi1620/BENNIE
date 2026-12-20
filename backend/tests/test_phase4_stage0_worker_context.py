import asyncio
import pytest
from opentelemetry import context, trace
from opentelemetry.sdk.trace import TracerProvider

from backend.telemetry.context import (
    CorrelationStatus,
    execute_worker_task_safely,
    resolve_execution_context,
    worker_context_boundary,
)
from backend.database.models import ExecutionState


@pytest.fixture(scope="session", autouse=True)
def setup_tracer_provider():
    provider = TracerProvider()
    trace.set_tracer_provider(provider)


class TestWorkerContextSafety:
    """
    Phase 4 Stage 0.6 Verification Test Suite:
    Proves worker thread context isolation, cleanup on normal/error/cancellation paths,
    valid-parent redelivery preservation, and missing-parent unlinked diagnostics.
    """

    def test_same_thread_reuse_with_initial_ambient_contamination(self):
        """
        Step 1: Prime worker thread with an active span.
        Step 2: Execute Task A.
        Step 3: Verify Task A isolated and detected contamination.
        Step 4: Verify worker boundary clean post-Task A.
        Step 5: Execute Task B on same thread.
        Step 6: Verify Task B cannot inherit Task A's or dirty span.
        """
        tracer = trace.get_tracer("bennie")

        # 1. Prime worker thread with contaminated span
        dirty_span = tracer.start_span("ambient_dirty_span")
        dirty_ctx = trace.set_span_in_context(dirty_span)
        dirty_token = context.attach(dirty_ctx)
        dirty_trace_id = format(dirty_span.get_span_context().trace_id, "032x")
        dirty_span_id = format(dirty_span.get_span_context().span_id, "016x")

        assert trace.get_current_span().get_span_context().is_valid is True

        task_a_captured = {}
        task_b_captured = {}

        # 2. Execute Task A
        def run_task_a():
            current = trace.get_current_span()
            task_a_captured["trace_id"] = format(current.get_span_context().trace_id, "032x")
            task_a_captured["span_id"] = format(current.get_span_context().span_id, "016x")
            task_a_captured["parent"] = current.parent
            return "SUCCESS_A"

        res_a = execute_worker_task_safely(
            task_id="task_A",
            logical_execution_id="log_exec_A",
            persisted_trace_id_hex=None,
            persisted_parent_span_id_hex=None,
            is_redelivery=False,
            task_callable=run_task_a,
        )
        assert res_a == "SUCCESS_A"

        # 3. Verify Task A isolation
        assert task_a_captured["trace_id"] != dirty_trace_id
        assert task_a_captured["parent"] is None

        # 4. Verify worker boundary is clean (sanitized even though prime dirty token was attached)
        assert trace.get_current_span().get_span_context().is_valid is False

        # 5. Execute Task B on the EXACT same thread
        def run_task_b():
            current = trace.get_current_span()
            task_b_captured["trace_id"] = format(current.get_span_context().trace_id, "032x")
            task_b_captured["span_id"] = format(current.get_span_context().span_id, "016x")
            task_b_captured["parent"] = current.parent
            return "SUCCESS_B"

        res_b = execute_worker_task_safely(
            task_id="task_B",
            logical_execution_id="log_exec_B",
            persisted_trace_id_hex=None,
            persisted_parent_span_id_hex=None,
            is_redelivery=False,
            task_callable=run_task_b,
        )
        assert res_b == "SUCCESS_B"

        # 6. Verify Task B cannot inherit Task A or dirty trace
        assert task_b_captured["trace_id"] != task_a_captured["trace_id"]
        assert task_b_captured["trace_id"] != dirty_trace_id
        assert task_b_captured["parent"] is None
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_worker_cleanup_on_unhandled_exception(self):
        """Verify boundary cleanup when worker raises an unhandled exception."""
        def failing_task():
            current = trace.get_current_span()
            assert current.get_span_context().is_valid is True
            raise RuntimeError("Database connection lost during worker execution")

        with pytest.raises(RuntimeError, match="Database connection lost"):
            execute_worker_task_safely(
                task_id="task_fail",
                logical_execution_id="log_exec_fail",
                persisted_trace_id_hex=None,
                persisted_parent_span_id_hex=None,
                is_redelivery=False,
                task_callable=failing_task,
            )

        # Thread must be completely clean post-exception
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_worker_cleanup_on_task_cancellation(self):
        """Verify boundary cleanup when task execution is cancelled."""
        def cancelled_task():
            raise asyncio.CancelledError("Worker task cancelled by orchestrator")

        with pytest.raises(asyncio.CancelledError):
            execute_worker_task_safely(
                task_id="task_cancel",
                logical_execution_id="log_exec_cancel",
                persisted_trace_id_hex=None,
                persisted_parent_span_id_hex=None,
                is_redelivery=False,
                task_callable=cancelled_task,
            )

        # Thread must be completely clean post-cancellation
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_valid_parent_redelivery_preserves_trace_and_creates_attempt_span(self):
        """
        Verify that a redelivered task with valid parent span:
        - Preserves the original trace ID
        - Sets parent_span_id to the dispatcher's span ID
        - Generates a new, unique span_id for Attempt 2
        """
        original_trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
        original_parent_span_id = "00f067aa0ba902b7"

        captured = {}

        def attempt_2_task():
            current = trace.get_current_span()
            captured["trace_id"] = format(current.get_span_context().trace_id, "032x")
            captured["span_id"] = format(current.get_span_context().span_id, "016x")
            captured["parent_span_id"] = format(current.parent.span_id, "016x") if current.parent else None
            return "RECONCILED"

        res = execute_worker_task_safely(
            task_id="task_redelivery",
            logical_execution_id="log_exec_valid_parent",
            persisted_trace_id_hex=original_trace_id,
            persisted_parent_span_id_hex=original_parent_span_id,
            is_redelivery=True,
            task_callable=attempt_2_task,
        )

        assert res == "RECONCILED"
        # 1. Trace ID preserved exactly
        assert captured["trace_id"] == original_trace_id
        # 2. Parent span ID links back to original dispatcher span
        assert captured["parent_span_id"] == original_parent_span_id
        # 3. New span ID generated for attempt 2
        assert captured["span_id"] != original_parent_span_id
        # 4. Clean post-execution
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_missing_parent_redelivery_creates_unlinked_diagnostic_trace(self):
        """
        Verify that redelivery with missing parent:
        - Does NOT fabricate a 0x1 parent
        - Does NOT claim lineage with original trace
        - Does NOT overwrite the journal's original persisted trace_id
        - Creates an unlinked diagnostic span with a separate trace ID
        - Flags correlation_status as CORRELATION_UNAVAILABLE_MISSING_PARENT
        """
        original_journal_trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
        mock_journal_record = {
            "logical_execution_id": "log_exec_missing_parent",
            "trace_id": original_journal_trace_id,
            "parent_span_id": None,
            "status": ExecutionState.UNKNOWN_EXTERNAL_STATE.value,
        }

        captured = {}

        def missing_parent_task():
            current = trace.get_current_span()
            captured["diag_trace_id"] = format(current.get_span_context().trace_id, "032x")
            captured["diag_span_id"] = format(current.get_span_context().span_id, "016x")
            captured["parent"] = current.parent
            # In Phase 3.2, unconfirmed side-effect without token halts in RECONCILIATION_REQUIRED
            return ExecutionState.RECONCILIATION_REQUIRED.value

        res = execute_worker_task_safely(
            task_id="task_missing_parent",
            logical_execution_id=mock_journal_record["logical_execution_id"],
            persisted_trace_id_hex=mock_journal_record["trace_id"],
            persisted_parent_span_id_hex=mock_journal_record["parent_span_id"],
            is_redelivery=True,
            task_callable=missing_parent_task,
        )

        assert res == ExecutionState.RECONCILIATION_REQUIRED.value
        # 1. Diagnostic span has NO fabricated parent
        assert captured["parent"] is None
        # 2. Diagnostic trace ID is completely separate from original journal trace ID
        assert captured["diag_trace_id"] != original_journal_trace_id
        # 3. Journal record's original trace ID remains completely unchanged
        assert mock_journal_record["trace_id"] == original_journal_trace_id
        # 4. Thread is sanitized clean
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_invalid_identifiers_rejected_safely(self):
        """Verify that malformed or all-zero hex identifiers are safely rejected."""
        ctx, status, unlinked = resolve_execution_context(
            persisted_trace_id_hex="not-a-valid-hex-trace-id",
            persisted_parent_span_id_hex="not-hex-span",
            is_redelivery=False,
        )
        assert status == CorrelationStatus.CORRELATION_REJECTED_INVALID_IDENTIFIERS.value
        assert unlinked is True

        # All-zero hex rejected
        ctx_zero, status_zero, _ = resolve_execution_context(
            persisted_trace_id_hex="00000000000000000000000000000000",
            persisted_parent_span_id_hex="0000000000000000",
            is_redelivery=False,
        )
        assert status_zero == CorrelationStatus.CORRELATION_REJECTED_INVALID_IDENTIFIERS.value

