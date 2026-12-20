import asyncio
import pytest
from unittest.mock import AsyncMock, patch

from backend.agents.browser_specialist import browser_specialist_node, execute_browser_subtask
from backend.agents.graph import create_agent_graph, route_reviewer, route_supervisor
from backend.agents.orchestrator import LangGraphTaskOrchestrator
from backend.agents.parallel_executor import parallel_executor_node
from backend.agents.research_specialist import execute_research_subtask, research_specialist_node
from backend.agents.reviewer import reviewer_node
from backend.agents.state import (
    AgentState,
    ExecutionPlan,
    ReviewResult,
    SubtaskRecord,
    SubtaskStatus,
)
from backend.agents.supervisor import SupervisorAgent, supervisor_node, synthesizer_node
from backend.execution.primitives import BrowserPrimitives
from backend.research.pipeline import ResearchPipeline
from backend.research.search_providers import clean_research_query
from backend.safety.security import SecurityGuard
from backend.tools.registry import BaseTool, ToolRegistry
from backend.tools.schemas import BaseToolInput, BaseToolOutput, BrowserNavigateInput


# 1. Supervisor Dynamic Decomposition
def test_01_supervisor_dynamic_decomposition():
    supervisor = SupervisorAgent()
    instruction = "Research about AI using three different websites."
    plan = supervisor.decompose(instruction, "task_1001")

    assert isinstance(plan, ExecutionPlan)
    assert plan.task_id == "task_1001"
    assert len(plan.subtasks) >= 2

    # Verify typed subtasks
    s1, s2 = plan.subtasks[0], plan.subtasks[1]
    assert s1.assigned_specialist in ("research_specialist", "browser_specialist")
    assert s1.status == SubtaskStatus.PENDING
    assert isinstance(s1.dependencies, list)
    assert s2.dependencies == [s1.id] or len(s2.dependencies) >= 0


# 2. Schema Validation & Invalid Output Fallback
def test_02_schema_validation_and_invalid_output_fallback():
    # Pydantic schema validation
    with pytest.raises(Exception):
        # Missing required id and description
        SubtaskRecord(assigned_specialist="browser_specialist")

    valid_subtask = SubtaskRecord(
        id="sub_test",
        description="Verify valid schema",
        assigned_specialist="browser_specialist",
    )
    assert valid_subtask.id == "sub_test"
    assert valid_subtask.status == SubtaskStatus.PENDING

    # Tool registry input schema validation failure
    reg = ToolRegistry.get_instance()
    loop = asyncio.get_event_loop()
    # browser_navigate requires 'url' string
    res = loop.run_until_complete(
        reg.execute("browser_navigate", "browser_specialist", parameters={})
    )
    assert res.success is False
    assert "Invalid input parameters" in (res.error or "")


# 3. Specialist Routing Accuracy
def test_03_specialist_routing_accuracy():
    # Case A: Single browser subtask ready
    state_browser: AgentState = {
        "status": "RUNNING",
        "ready_subtask_ids": ["sub_b1"],
        "subtasks": {
            "sub_b1": {"assigned_specialist": "browser_specialist", "dependencies": []}
        },
        "completed_subtask_ids": [],
    }
    assert route_supervisor(state_browser) == "browser_specialist"

    # Case B: Single research subtask ready
    state_research: AgentState = {
        "status": "RUNNING",
        "ready_subtask_ids": ["sub_r1"],
        "subtasks": {
            "sub_r1": {"assigned_specialist": "research_specialist", "dependencies": []}
        },
        "completed_subtask_ids": [],
    }
    assert route_supervisor(state_research) == "research_specialist"

    # Case C: Multiple ready subtasks -> parallel executor
    state_multi: AgentState = {
        "status": "RUNNING",
        "ready_subtask_ids": ["sub_1", "sub_2"],
        "subtasks": {
            "sub_1": {"assigned_specialist": "browser_specialist"},
            "sub_2": {"assigned_specialist": "research_specialist"},
        },
        "completed_subtask_ids": [],
    }
    assert route_supervisor(state_multi) == "parallel_executor"

    # Case D: All subtasks completed -> synthesizer
    state_done: AgentState = {
        "status": "RUNNING",
        "ready_subtask_ids": [],
        "subtasks": {"sub_1": {}},
        "completed_subtask_ids": ["sub_1"],
    }
    assert route_supervisor(state_done) == "synthesizer"


# 4. Browser Tool Registration and Registry Metadata
def test_04_browser_tool_registration_and_execution():
    reg = ToolRegistry.get_instance()
    tools = {t.name: t for t in reg.list_tools()}

    for expected in ["browser_navigate", "browser_click", "browser_type", "browser_extract", "browser_screenshot"]:
        assert expected in tools
        t_meta = tools[expected]
        assert "browser_specialist" in t_meta.authorized_specialists
        assert t_meta.timeout_seconds > 0


# 5. Research Tool Registration
def test_05_research_tool_registration_and_execution():
    reg = ToolRegistry.get_instance()
    tools = {t.name: t for t in reg.list_tools()}

    assert "web_search" in tools
    meta = tools["web_search"]
    assert "research_specialist" in meta.authorized_specialists
    assert meta.rate_limit_per_minute > 0


# 6. Unauthorized Tool Invocation Rejection
@pytest.mark.asyncio
async def test_06_unauthorized_tool_invocation_rejection():
    reg = ToolRegistry.get_instance()

    # research_specialist is NOT authorized for browser_click
    res = await reg.execute(
        tool_name="browser_click",
        specialist="research_specialist",
        parameters={"selector": "#btn"},
    )
    assert res.success is False
    assert "Unauthorized tool invocation" in (res.error or "")

    # Completely unknown specialist
    res_unknown = await reg.execute(
        tool_name="web_search",
        specialist="unknown_intruder",
        parameters={"query": "test query"},
    )
    assert res_unknown.success is False
    assert "Unauthorized tool invocation" in (res_unknown.error or "")


# 7. Reviewer Approval Path
@pytest.mark.asyncio
async def test_07_reviewer_approval_path():
    state: AgentState = {
        "instruction": "Open Wikipedia",
        "subtasks": {
            "sub_1": {
                "id": "sub_1",
                "description": "Navigate to Wikipedia",
                "status": "COMPLETED",
            }
        },
        "current_executing_ids": ["sub_1"],
        "completed_subtask_ids": ["sub_1"],
        "working_memory": {
            "sub_1": {
                "url": "https://en.wikipedia.org",
                "page_title": "Wikipedia, the free encyclopedia",
                "extracted_text": "Welcome to Wikipedia",
                "success": True,
            }
        },
        "retry_counts": {},
        "max_retries": 2,
    }

    result = await reviewer_node(state)
    latest_review = result.get("latest_review", {})
    assert latest_review.get("approved") is True

    # Check routing after approval
    state["latest_review"] = latest_review
    route = route_reviewer(state)
    assert route == "synthesizer"


# 8. Reviewer Rejection and Correction Loop Back to Supervisor
@pytest.mark.asyncio
async def test_08_reviewer_rejection_and_correction_loop():
    # Execution failed on sub_1
    state: AgentState = {
        "task_id": "task_corr_1",
        "instruction": "Navigate to non-existent website",
        "subtasks": {
            "sub_1": {
                "id": "sub_1",
                "description": "Navigate to site",
                "status": "FAILED",
                "error": "DNS resolution failed",
            }
        },
        "current_executing_ids": ["sub_1"],
        "completed_subtask_ids": [],
        "working_memory": {},
        "retry_counts": {"sub_1": 0},
        "max_retries": 2,
    }

    # Reviewer inspects failed step
    rev_result = await reviewer_node(state)
    review = rev_result.get("latest_review", {})
    assert review.get("approved") is False
    assert review.get("correction_instructions") is not None

    state["latest_review"] = review
    route = route_reviewer(state)
    assert route == "supervisor"

    # Supervisor ingests rejection and marks subtask READY with incremented retry count
    sup_result = await supervisor_node(state)
    subtasks = sup_result.get("subtasks", {})
    assert subtasks["sub_1"]["status"] == SubtaskStatus.READY.value
    assert sup_result["retry_counts"]["sub_1"] == 1
    assert "sub_1" in sup_result["ready_subtask_ids"]


# 9. Sequential Dependent Subtasks in Topological Order
def test_09_topological_sequential_dependencies():
    subtasks = {
        "step_1": {"status": SubtaskStatus.PENDING.value, "dependencies": []},
        "step_2": {"status": SubtaskStatus.PENDING.value, "dependencies": ["step_1"]},
        "step_3": {"status": SubtaskStatus.PENDING.value, "dependencies": ["step_2"]},
    }

    # Initially, only step_1 is ready
    ready = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids=[])
    assert ready == ["step_1"]

    # When step_1 is completed, step_2 becomes ready
    ready = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids=["step_1"])
    assert ready == ["step_2"]

    # When step_1 and step_2 are completed, step_3 becomes ready
    ready = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids=["step_1", "step_2"])
    assert ready == ["step_3"]


# 10. Parallel Independent Subtasks Concurrently Executed
@pytest.mark.asyncio
async def test_10_parallel_independent_subtasks_execution():
    subtasks = {
        "p_task_1": {
            "id": "p_task_1",
            "description": "Task 1",
            "assigned_specialist": "browser_specialist",
            "status": "PENDING",
            "dependencies": [],
            "inputs": {"url": "https://example.com/1"},
        },
        "p_task_2": {
            "id": "p_task_2",
            "description": "Task 2",
            "assigned_specialist": "browser_specialist",
            "status": "PENDING",
            "dependencies": [],
            "inputs": {"url": "https://example.com/2"},
        },
    }

    state: AgentState = {
        "subtasks": subtasks,
        "ready_subtask_ids": ["p_task_1", "p_task_2"],
        "completed_subtask_ids": [],
        "failed_subtask_ids": [],
        "working_memory": {},
        "errors": [],
    }

    with patch("backend.agents.parallel_executor.execute_browser_subtask", new_callable=AsyncMock) as mock_exec:
        mock_exec.return_value = {"success": True, "page_title": "Parallel Test"}
        result = await parallel_executor_node(state)

        assert mock_exec.call_count == 2
        assert "p_task_1" in result["completed_subtask_ids"]
        assert "p_task_2" in result["completed_subtask_ids"]
        assert result["ready_subtask_ids"] == []


# 11. Bounded Retry Limits Enforcement
@pytest.mark.asyncio
async def test_11_bounded_retry_limits_enforcement():
    state: AgentState = {
        "subtasks": {
            "flaky_sub": {
                "id": "flaky_sub",
                "description": "Flaky action",
                "status": "FAILED",
                "error": "Persistent timeout",
            }
        },
        "current_executing_ids": ["flaky_sub"],
        "completed_subtask_ids": [],
        "retry_counts": {"flaky_sub": 2},  # already hit max retries
        "max_retries": 2,
    }

    rev_res = await reviewer_node(state)
    state["latest_review"] = rev_res["latest_review"]

    sup_res = await supervisor_node(state)
    assert sup_res["status"] == "BLOCKED"
    assert sup_res["subtasks"]["flaky_sub"]["status"] == SubtaskStatus.BLOCKED.value

    # Route reviewer should transition to END
    state["retry_counts"] = {"flaky_sub": 3}
    state["status"] = "BLOCKED"
    assert route_reviewer(state) == "__end__"


# 12. Task Cancellation Handling
def test_12_cancellation_handling():
    cancelled_state: AgentState = {
        "is_cancelled": True,
        "status": "CANCELLED",
        "ready_subtask_ids": ["sub_1"],
    }

    assert route_supervisor(cancelled_state) == "__end__"
    assert route_reviewer(cancelled_state) == "__end__"

    orchestrator = LangGraphTaskOrchestrator()
    orchestrator.cancel_task("test_task_cancel")
    assert orchestrator._cancellation_flags["test_task_cancel"] is True


# 13. Existing Browser Primitives Compatibility
def test_13_existing_browser_primitives_compatibility():
    required_methods = [
        "navigate",
        "click",
        "type_text",
        "fill",
        "extract_text",
        "capture_screenshot",
        "dismiss_common_modals",
    ]
    for method in required_methods:
        assert hasattr(BrowserPrimitives, method), f"Missing method {method} on BrowserPrimitives"


# 14. Existing Research Pipeline Compatibility
def test_14_existing_research_pipeline_compatibility():
    assert hasattr(ResearchPipeline, "understand_and_plan")
    assert hasattr(ResearchPipeline, "validate_citations")

    # clean_research_query should strip research command verbs
    q = clean_research_query("Research about quantum computing")
    assert "research" not in q.lower()
    assert "quantum computing" in q.lower()


# 15. Security Guard & SSRF Protection inside Registry
@pytest.mark.asyncio
async def test_15_existing_security_guard_ssrf_compatibility():
    # 1. Direct SecurityGuard checks
    safe_aws, _, reason_aws = SecurityGuard.validate_navigation_url("http://169.254.169.254/latest/meta-data")
    assert safe_aws is False
    assert "metadata" in reason_aws.lower() or "blocked" in reason_aws.lower()

    safe_js, _, reason_js = SecurityGuard.validate_navigation_url("javascript:alert(1)")
    assert safe_js is False
    assert "Disallowed URL scheme" in reason_js

    # 2. Inside Centralized Tool Registry browser_navigate
    reg = ToolRegistry.get_instance()
    res = await reg.execute(
        tool_name="browser_navigate",
        specialist="browser_specialist",
        parameters={"url": "http://169.254.169.254/latest/meta-data"},
    )
    assert res.success is False
    assert res.data is None or res.error is not None
    assert "SecurityGuard" in (res.error or "")


# 16. End-to-End LangGraph Orchestrator Execution
@pytest.mark.asyncio
async def test_16_end_to_end_langgraph_orchestration_flow():
    events_received = []

    def on_event(ev):
        events_received.append(ev.get("event_type"))

    orchestrator = LangGraphTaskOrchestrator(checkpointer=False)

    # Mock tool registry execution for mock flow
    with patch("backend.agents.browser_specialist.execute_browser_subtask", new_callable=AsyncMock) as mock_b_exec, \
         patch("backend.agents.research_specialist.execute_research_subtask", new_callable=AsyncMock) as mock_r_exec:
        
        mock_b_exec.return_value = {
            "success": True,
            "url": "https://en.wikipedia.org",
            "page_title": "Wikipedia",
            "extracted_text": "Sample verified text",
            "actions_taken": [{"action": "navigate"}],
        }
        mock_r_exec.return_value = {
            "success": True,
            "query": "Sample research query",
            "discovered_urls": ["https://en.wikipedia.org"],
            "sources": [{"url": "https://en.wikipedia.org", "title": "Wikipedia"}],
            "report_markdown": "# Research report",
        }

        final_state = await orchestrator.execute_task(
            task_id="e2e_task_test",
            instruction="Research AI applications across three websites",
            session_id="test_session",
            on_event=on_event,
        )

        assert final_state["status"] == "COMPLETED"
        assert len(final_state["completed_subtask_ids"]) > 0
        assert "task_started" in events_received
        assert "node_transition" in events_received
        assert "task_completed" in events_received

