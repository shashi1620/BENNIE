import asyncio
import uuid
from unittest.mock import AsyncMock, patch
import pytest
from opentelemetry import context, trace
from opentelemetry.trace import StatusCode

from backend.agents.orchestrator import LangGraphTaskOrchestrator
from backend.agents.parallel_executor import parallel_executor_node
from backend.agents.state import AgentState, SubtaskRecord, SubtaskStatus
from backend.celery_app.dispatcher import CeleryDispatcher
from backend.celery_app.tasks import execute_subtask_core, execute_subtask
from backend.database.models import ExecutionState, ExecutionSpanDB
from backend.database.execution_journal import ExecutionJournalRepository
from backend.grounding.grounder import GroundingResolver
from backend.bennie_mcp.manager import MCPManager
from backend.perception.dom_extractor import DOMExtractor
from backend.safety.security import SecurityGuard
from backend.schemas.action import ActionTarget
from backend.schemas.enums import RiskLevel, TaskType
from backend.schemas.observation import DOMElement
from backend.telemetry.context import (
    CorrelationStatus,
    inject_trace_context,
    resolve_execution_context,
    worker_context_boundary,
)
from backend.telemetry.sanitizer import sanitize_attributes
from backend.telemetry.tracer import (
    clear_span_buffer,
    get_span_buffer,
    get_tracer,
    init_tracer_provider,
)
from backend.tools.registry import ToolRegistry


@pytest.fixture(scope="session", autouse=True)
def setup_telemetry():
    init_tracer_provider()


@pytest.fixture(autouse=True)
def clear_buffers():
    clear_span_buffer()


@pytest.fixture(autouse=True)
async def cleanup_mcp_servers():
    yield
    try:
        mgr = MCPManager.get_instance()
        await asyncio.wait_for(mgr.shutdown(), timeout=2.0)
    except Exception:
        pass


class TestDistributedTracingInfrastructure:
    """
    Phase 4 Stage 1 Verification Suite:
    Tests distributed execution tracing across Nexus, Cortex, Striker, MCP,
    Celery, Aegis, Oculus, Crosshair, Verdict, and Phoenix.
    """

    @pytest.mark.asyncio
    async def test_01_root_execution_creates_unique_trace(self):
        """Verify that a new user execution creates one root trace with cohesive child spans."""
        orchestrator = LangGraphTaskOrchestrator(checkpointer=False)
        task_id = f"task_{uuid.uuid4().hex[:8]}"
        instruction = "Research recent developments in AI browser agents"

        state = await orchestrator.execute_task(task_id=task_id, instruction=instruction)
        assert state["status"] in ("COMPLETED", "RUNNING", "BLOCKED")

        spans = get_span_buffer()
        assert len(spans) > 0

        # Find the root nexus span
        root_spans = [s for s in spans if s.name == "nexus_orchestrator"]
        assert len(root_spans) == 1
        root_span = root_spans[0]
        root_trace_id = format(root_span.get_span_context().trace_id, "032x")

        # Verify attributes on root span
        assert root_span.attributes.get("bennie.component") == "nexus"
        assert root_span.attributes.get("bennie.task_id") == task_id

        # Verify child spans produced during the execution share the exact same trace_id
        child_spans = [s for s in spans if s != root_span]
        for child in child_spans:
            c_trace_id = format(child.get_span_context().trace_id, "032x")
            assert c_trace_id == root_trace_id, f"Span {child.name} has divergent trace_id {c_trace_id}"

    @pytest.mark.asyncio
    async def test_02_nested_module_spans_preserve_parent_relationships(self):
        """Verify hierarchical parent-child relationships across nested architectural modules."""
        tracer = get_tracer("bennie")
        task_id = f"task_nest_{uuid.uuid4().hex[:6]}"

        with tracer.start_as_current_span("nexus_orchestrator") as root_span:
            root_span.set_attribute("bennie.component", "nexus")
            root_span.set_attribute("bennie.task_id", task_id)
            root_span_id = format(root_span.get_span_context().span_id, "016x")

            # 1. Cortex Planning
            with tracer.start_as_current_span("cortex_planner") as plan_span:
                plan_span.set_attribute("bennie.component", "cortex")
                assert format(plan_span.parent.span_id, "016x") == root_span_id

            # 2. Aegis Security Check
            risk = SecurityGuard.classify_risk("click", {"text": "view details"})
            assert risk == RiskLevel.LOW

            # 3. Crosshair Target Resolution
            el, sel, conf = GroundingResolver.resolve_target(
                ActionTarget(text="Submit"),
                [DOMElement(id=1, tag="button", role="button", name="Submit", text="Submit", value="", placeholder="", href="", selector="button", bbox={"x": 10, "y": 10, "width": 50, "height": 20})],
            )
            assert el is not None

        spans = get_span_buffer()
        aegis_spans = [s for s in spans if s.name == "aegis_security_check"]
        crosshair_spans = [s for s in spans if s.name == "crosshair_target"]

        assert len(aegis_spans) >= 1
        assert format(aegis_spans[0].parent.span_id, "016x") == root_span_id
        assert aegis_spans[0].attributes.get("bennie.component") == "aegis"

        assert len(crosshair_spans) >= 1
        assert format(crosshair_spans[0].parent.span_id, "016x") == root_span_id
        assert crosshair_spans[0].attributes.get("bennie.component") == "crosshair"

    @pytest.mark.asyncio
    async def test_03_parallel_subtasks_preserve_correct_trace_context(self):
        """Verify that concurrent execution branches retain root trace_id with distinct branch span_ids."""
        await MCPManager.get_instance().connect_and_register_server("local_tools")
        tracer = get_tracer("bennie")
        task_id = f"task_par_{uuid.uuid4().hex[:6]}"

        with tracer.start_as_current_span("nexus_root") as root:
            root_trace_id = format(root.get_span_context().trace_id, "032x")
            root_span_id = format(root.get_span_context().span_id, "016x")

            st1 = SubtaskRecord(
                id="sub_1",
                title="Branch 1",
                description="Calculate 1+1",
                assigned_specialist="research_specialist",
                status=SubtaskStatus.READY,
                inputs={"expression": "1 + 1"},
            )
            st2 = SubtaskRecord(
                id="sub_2",
                title="Branch 2",
                description="Calculate 2+2",
                assigned_specialist="research_specialist",
                status=SubtaskStatus.READY,
                inputs={"expression": "2 + 2"},
            )

            state: AgentState = {
                "task_id": task_id,
                "instruction": "Parallel test",
                "session_id": "test",
                "plan": None,
                "subtasks": {"sub_1": st1.model_dump(), "sub_2": st2.model_dump()},
                "ready_subtask_ids": ["sub_1", "sub_2"],
                "completed_subtask_ids": [],
                "failed_subtask_ids": [],
                "current_executing_ids": [],
                "working_memory": {},
                "latest_review": None,
                "correction_instructions": None,
                "retry_counts": {},
                "max_retries": 2,
                "status": "RUNNING",
                "final_summary": None,
                "errors": [],
                "is_cancelled": False,
                "step_count": 0,
            }

            with patch("backend.agents.parallel_executor.execute_research_subtask", new_callable=AsyncMock) as mock_res:
                mock_res.return_value = {"success": True, "data": "parallel result"}
                res = await parallel_executor_node(state)
            assert len(res["completed_subtask_ids"]) == 2

        spans = get_span_buffer()
        par_node_spans = [s for s in spans if s.name == "parallel_subtasks"]
        spec_spans = [s for s in spans if s.name == "specialist_execution:research_specialist"]

        assert len(par_node_spans) == 1
        assert format(par_node_spans[0].get_span_context().trace_id, "032x") == root_trace_id
        assert format(par_node_spans[0].parent.span_id, "016x") == root_span_id

        assert len(spec_spans) == 2
        for s in spec_spans:
            # Both branches share the root trace ID
            assert format(s.get_span_context().trace_id, "032x") == root_trace_id
            # Both branches are children of parallel_subtasks span
            assert format(s.parent.span_id, "016x") == format(par_node_spans[0].get_span_context().span_id, "016x")

        # Verify distinct branch span IDs
        assert spec_spans[0].get_span_context().span_id != spec_spans[1].get_span_context().span_id

    def test_04_celery_worker_receives_originating_trace_context(self):
        """Verify W3C trace context propagation across the Celery boundary."""
        tracer = get_tracer("bennie")
        dispatcher = CeleryDispatcher()

        with tracer.start_as_current_span("orchestrator_dispatch") as parent_span:
            orig_trace_id = format(parent_span.get_span_context().trace_id, "032x")
            orig_span_id = format(parent_span.get_span_context().span_id, "016x")

            payload = {
                "task_id": "task_celery_1",
                "subtask_id": "sub_celery_1",
                "tool_name": "mcp__local_tools__calculate",
                "specialist": "research_specialist",
                "parameters": {"expression": "100 + 25"},
            }

            # Dispatch synchronously (using Celery apply() simulation)
            res = dispatcher.execute_subtask_sync(payload, idempotency_key="test_idem_celery_1")
            assert res["success"] is True

        spans = get_span_buffer()
        worker_spans = [s for s in spans if s.name == "celery_worker_execute"]
        assert len(worker_spans) >= 1
        worker_span = worker_spans[0]

        # Verify worker span received and preserved the exact originating trace ID
        assert format(worker_span.get_span_context().trace_id, "032x") == orig_trace_id
        # Verify parent links back to orchestrator dispatch span
        assert format(worker_span.parent.span_id, "016x") == orig_span_id

    def test_05_celery_retry_preserves_trace_and_creates_new_attempt_span(self):
        """Verify that Celery retries preserve trace identity while generating a new attempt span."""
        orig_trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
        orig_parent_span_id = "00f067aa0ba902b7"

        # Simulate attempt 2 delivery
        payload = {
            "task_id": "task_retry_test",
            "subtask_id": "sub_retry_test",
            "tool_name": "mcp__local_tools__calculate",
            "specialist": "research_specialist",
            "parameters": {"expression": "50 * 2"},
            "traceparent": f"00-{orig_trace_id}-{orig_parent_span_id}-01",
            "is_redelivery": True,
            "current_retry": 1,
        }

        res_obj = execute_subtask.apply(
            args=[payload],
            kwargs={"idempotency_key": "idem_retry_key_1"},
            headers={"traceparent": f"00-{orig_trace_id}-{orig_parent_span_id}-01"},
        )
        res = res_obj.get()
        assert res["success"] is True

        spans = get_span_buffer()
        retry_spans = [s for s in spans if s.name == "celery_worker_execute"]
        assert len(retry_spans) >= 1
        retry_span = retry_spans[-1]

        # 1. Trace ID preserved exactly
        assert format(retry_span.get_span_context().trace_id, "032x") == orig_trace_id
        # 2. Parent links back to original dispatcher
        assert format(retry_span.parent.span_id, "016x") == orig_parent_span_id
        # 3. New attempt span ID generated
        assert format(retry_span.get_span_context().span_id, "016x") != orig_parent_span_id
        # 4. Attempt number attribute recorded as 2 (retries + 1)
        assert retry_span.attributes.get("bennie.attempt_number") == 2
        assert retry_span.attributes.get("bennie.is_redelivery") is True

    @pytest.mark.asyncio
    async def test_06_mcp_calls_preserve_trace_context_and_sanitize_attributes(self):
        """Verify that MCP tool invocations create properly nested spans with sanitized attributes."""
        await MCPManager.get_instance().connect_and_register_server("local_tools")
        tracer = get_tracer("bennie")

        with tracer.start_as_current_span("orchestrator_mcp_root") as root_span:
            root_trace_id = format(root_span.get_span_context().trace_id, "032x")
            root_span_id = format(root_span.get_span_context().span_id, "016x")

            registry = ToolRegistry.get_instance()
            # Execute tool through ToolRegistry
            res = await registry.execute(
                tool_name="mcp__local_tools__calculate",
                specialist="research_specialist",
                parameters={"expression": "12 * 12", "secret_token": "SUPER_SECRET_123"},
            )
            assert res.success is True

        spans = get_span_buffer()
        mcp_spans = [s for s in spans if s.name.startswith("mcp_call:")]
        assert len(mcp_spans) >= 1
        mcp_span = mcp_spans[0]

        # Verify trace propagation
        assert format(mcp_span.get_span_context().trace_id, "032x") == root_trace_id
        # Verify allowlist attributes
        assert mcp_span.attributes.get("bennie.component") == "mcp"
        assert mcp_span.attributes.get("mcp.tool_name") == "calculate"
        assert mcp_span.attributes.get("mcp.success") is True

        # Privacy verification: verify secret_token value is absent from span attributes
        raw_attrs_str = str(mcp_span.attributes)
        assert "SUPER_SECRET_123" not in raw_attrs_str

    def test_07_missing_parent_redelivery_creates_unlinked_diagnostic_trace(self):
        """Verify that redelivery with missing parent creates an unlinked diagnostic span without dummy parents."""
        orig_journal_trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"

        payload = {
            "task_id": "task_missing_p",
            "subtask_id": "sub_missing_p",
            "tool_name": "mcp__local_tools__calculate",
            "specialist": "research_specialist",
            "parameters": {"expression": "2 + 2"},
            "trace_id": orig_journal_trace_id,
            "parent_span_id": None,  # Explicitly missing
            "is_redelivery": True,
            "current_retry": 1,
        }

        res_obj = execute_subtask.apply(
            args=[payload],
            kwargs={"idempotency_key": "idem_missing_p_key"},
            headers={},
        )
        res = res_obj.get()
        assert res["success"] is True

        spans = get_span_buffer()
        diag_spans = [s for s in spans if s.name == "celery_unlinked_diagnostic"]
        assert len(diag_spans) >= 1
        diag_span = diag_spans[-1]

        # 1. No fabricated parent
        assert diag_span.parent is None
        # 2. Separate root trace ID
        assert format(diag_span.get_span_context().trace_id, "032x") != orig_journal_trace_id
        # 3. Explicit diagnostic attributes
        assert diag_span.attributes.get("bennie.correlation_status") == "CORRELATION_UNAVAILABLE_MISSING_PARENT"
        assert diag_span.attributes.get("bennie.original_trace_id") == orig_journal_trace_id

    def test_08_invalid_trace_identifiers_safely_rejected(self):
        """Verify that malformed or all-zero hex IDs are rejected safely without crashing."""
        ctx, status, unlinked = resolve_execution_context(
            persisted_trace_id_hex="malformed-not-32-chars",
            persisted_parent_span_id_hex="bad",
            is_redelivery=False,
        )
        assert status == CorrelationStatus.CORRELATION_REJECTED_INVALID_IDENTIFIERS.value
        assert unlinked is True

    @pytest.mark.asyncio
    async def test_09_exceptions_record_span_failure_information(self):
        """Verify that runtime exceptions record error status and details on spans."""
        tracer = get_tracer("bennie")

        with pytest.raises(ValueError, match="Explicit tool failure"):
            with tracer.start_as_current_span("failing_component_operation") as span:
                span.set_attribute("bennie.component", "striker")
                try:
                    raise ValueError("Explicit tool failure for telemetry test")
                except Exception as exc:
                    span.set_status(StatusCode.ERROR, description=str(exc))
                    span.record_exception(exc)
                    raise

        spans = get_span_buffer()
        fail_spans = [s for s in spans if s.name == "failing_component_operation"]
        assert len(fail_spans) == 1
        assert fail_spans[0].status.status_code == StatusCode.ERROR
        assert "Explicit tool failure" in fail_spans[0].status.description

    @pytest.mark.asyncio
    async def test_10_cancellation_closes_spans_correctly(self):
        """Verify that cooperative cancellation properly closes spans and detaches thread context."""
        tracer = get_tracer("bennie")

        with pytest.raises(asyncio.CancelledError):
            with tracer.start_as_current_span("cancellable_operation") as span:
                span.set_attribute("bennie.component", "orchestrator")
                raise asyncio.CancelledError("Simulated task cancellation")

        spans = get_span_buffer()
        cancel_spans = [s for s in spans if s.name == "cancellable_operation"]
        assert len(cancel_spans) == 1

        # Thread context must be clean post-cancellation
        assert trace.get_current_span().get_span_context().is_valid is False

    def test_11_worker_context_cleanup_on_same_thread(self):
        """Verify consecutive worker dispatches on the same thread never leak context."""
        tracer = get_tracer("bennie")

        # Task 1
        with worker_context_boundary(persisted_trace_id_hex=None, persisted_parent_span_id_hex=None) as b1:
            with tracer.start_as_current_span("task_1_span") as s1:
                t1_id = format(s1.get_span_context().trace_id, "032x")

        assert trace.get_current_span().get_span_context().is_valid is False

        # Task 2 on SAME thread
        with worker_context_boundary(persisted_trace_id_hex=None, persisted_parent_span_id_hex=None) as b2:
            with tracer.start_as_current_span("task_2_span") as s2:
                t2_id = format(s2.get_span_context().trace_id, "032x")
                assert s2.parent is None

        assert trace.get_current_span().get_span_context().is_valid is False
        assert t1_id != t2_id
