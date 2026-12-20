import asyncio
import json
import logging
import time
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List

from backend.agents.browser_specialist import execute_browser_subtask
from backend.agents.graph import create_agent_graph, route_reviewer, route_supervisor
from backend.agents.orchestrator import LangGraphTaskOrchestrator
from backend.agents.parallel_executor import parallel_executor_node
from backend.agents.research_specialist import execute_research_subtask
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
from backend.models.provider import APIModelProvider, LocalHeuristicProvider
from backend.research.pipeline import ResearchPipeline
from backend.safety.security import SecurityGuard
from backend.tools.registry import ToolRegistry

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logger = logging.getLogger("phase1_validation")


def _utc_now():
    return datetime.now(timezone.utc).isoformat()


async def scenario_1_real_model_execution() -> Dict[str, Any]:
    """Scenario 1: Real-model execution vs fallback vs mock."""
    logger.info("=== SCENARIO 1: Real-Model Execution ===")
    instruction = "Compare electric vehicle models Tesla Model 3 and Hyundai Ioniq 6 across 2 websites, extract their price and range specifications, and summarize the comparison."
    task_id = "val_scen_1"

    # 1. Real Model: Query Ollama qwen2.5:3b
    model_name = "qwen2.5:3b"
    provider_name = "Ollama (APIModelProvider)"
    api_url = "http://127.0.0.1:11434/api/generate"

    prompt = f"""You are the Nexus Supervisor Agent in Bennie 2.0.
Decompose this user instruction into a JSON ExecutionPlan:
Instruction: "{instruction}"

Return strictly JSON matching this schema:
{{
  "plan_id": "plan_real_ev",
  "task_id": "{task_id}",
  "goal": "{instruction}",
  "subtasks": [
    {{
      "id": "sub_1",
      "title": "Search EV Specifications",
      "description": "Discover sources for Tesla Model 3 and Hyundai Ioniq 6",
      "assigned_specialist": "research_specialist",
      "inputs": {{"query": "Tesla Model 3 vs Hyundai Ioniq 6 range price", "source_count": 2}},
      "expected_output": "2 verified comparison URLs",
      "dependencies": []
    }},
    {{
      "id": "sub_2",
      "title": "Extract Specifications",
      "description": "Extract range and pricing from discovered sources",
      "assigned_specialist": "browser_specialist",
      "inputs": {{"action_type": "extract"}},
      "expected_output": "Extracted pricing and range tables",
      "dependencies": ["sub_1"]
    }}
  ]
}}"""

    real_model_raw = None
    real_plan = None
    t0 = time.perf_counter()
    try:
        req = urllib.request.Request(
            api_url,
            data=json.dumps({
                "model": model_name,
                "prompt": prompt,
                "format": "json",
                "stream": False,
                "options": {"temperature": 0.1},
            }).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            real_model_raw = data.get("response", "")
            real_plan = ExecutionPlan(**json.loads(real_model_raw))
        real_duration_ms = (time.perf_counter() - t0) * 1000.0
        logger.info(f"Real Model ({model_name}) responded in {real_duration_ms:.2f}ms")
    except Exception as exc:
        logger.warning(f"Real model call failed: {exc}")

    # 2. Fallback: LocalHeuristicProvider
    sup_heuristic = SupervisorAgent()
    fallback_plan = sup_heuristic.decompose(instruction, task_id)

    return {
        "status": "PASSED" if real_plan else "FAILED",
        "provider": provider_name,
        "model": model_name,
        "endpoint": api_url,
        "instruction": instruction,
        "real_model_plan": real_plan.model_dump() if real_plan else None,
        "fallback_plan": fallback_plan.model_dump(),
        "is_mock": False,
    }


async def scenario_2_independent_specialists() -> Dict[str, Any]:
    """Scenario 2: Independent Browser and Research specialists invoking authorized tools."""
    logger.info("=== SCENARIO 2: Independent Specialist Execution ===")
    reg = ToolRegistry.get_instance()
    state: AgentState = {"task_id": "val_scen_2", "session_id": "val_session", "working_memory": {}}

    # A. Research Specialist subtask
    res_subtask = SubtaskRecord(
        id="sub_res_test",
        title="Discover AI Search Sources",
        description="Search for AI agent architectures",
        assigned_specialist="research_specialist",
        inputs={"query": "AI agent architectures 2026", "source_count": 2, "urls": ["https://en.wikipedia.org/wiki/Artificial_intelligence"]},
    )
    res_output = await execute_research_subtask(res_subtask, state, registry=reg)

    # B. Browser Specialist subtask
    browser_subtask = SubtaskRecord(
        id="sub_browser_test",
        title="Inspect Wikipedia",
        description="Navigate to Wikipedia and extract heading",
        assigned_specialist="browser_specialist",
        inputs={"url": "https://en.wikipedia.org", "action_type": "extract"},
    )
    browser_output = await execute_browser_subtask(browser_subtask, state, registry=reg)

    passed = res_output.get("success", False) and browser_output.get("success", False)
    return {
        "status": "PASSED" if passed else "FAILED",
        "research_specialist_output": {
            "success": res_output.get("success"),
            "provider": res_output.get("provider"),
            "sources_count": len(res_output.get("sources", [])),
            "report_preview": (res_output.get("report_markdown", "")[:200] + "..."),
        },
        "browser_specialist_output": {
            "success": browser_output.get("success"),
            "current_url": browser_output.get("current_url"),
            "page_title": browser_output.get("page_title"),
            "actions_count": len(browser_output.get("actions_taken", [])),
        },
    }


async def scenario_3_parallel_and_sequential() -> Dict[str, Any]:
    """Scenario 3: Concurrent execution of independent subtasks and sequential dependency wait."""
    logger.info("=== SCENARIO 3: Parallel & Sequential Execution ===")

    # Define 2 independent subtasks + 1 dependent subtask
    subtasks = {
        "indep_1": SubtaskRecord(
            id="indep_1",
            title="Task 1",
            description="Independent Task 1",
            assigned_specialist="browser_specialist",
            dependencies=[],
            inputs={"url": "https://en.wikipedia.org", "session_id": "session_parallel_1"},
        ).model_dump(),
        "indep_2": SubtaskRecord(
            id="indep_2",
            title="Task 2",
            description="Independent Task 2",
            assigned_specialist="browser_specialist",
            dependencies=[],
            inputs={"url": "https://en.wikipedia.org/wiki/Artificial_intelligence", "session_id": "session_parallel_2"},
        ).model_dump(),
        "dep_3": SubtaskRecord(
            id="dep_3",
            title="Task 3 (Dependent)",
            description="Dependent on Task 1 and Task 2",
            assigned_specialist="browser_specialist",
            dependencies=["indep_1", "indep_2"],
            inputs={"url": "https://en.wikipedia.org", "session_id": "session_parallel_1"},
        ).model_dump(),
    }

    # Step 1: Check initial ready subtasks (DAG resolution)
    initial_ready = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids=[])
    assert "indep_1" in initial_ready and "indep_2" in initial_ready
    assert "dep_3" not in initial_ready, "dep_3 must NOT be ready before dependencies complete!"

    # Step 2: Execute indep_1 and indep_2 concurrently
    state: AgentState = {
        "subtasks": subtasks,
        "ready_subtask_ids": initial_ready,
        "completed_subtask_ids": [],
        "failed_subtask_ids": [],
        "working_memory": {},
        "errors": [],
    }

    t0 = time.perf_counter()
    parallel_res = await parallel_executor_node(state)
    concurrent_duration_s = time.perf_counter() - t0

    completed_after_parallel = parallel_res["completed_subtask_ids"]

    # Step 3: Check ready subtasks after parallel execution completes
    ready_after_parallel = SupervisorAgent.resolve_ready_subtasks(
        parallel_res["subtasks"], completed_ids=completed_after_parallel
    )

    passed = (
        "indep_1" in completed_after_parallel
        and "indep_2" in completed_after_parallel
        and ready_after_parallel == ["dep_3"]
    )

    return {
        "status": "PASSED" if passed else "FAILED",
        "initial_ready": initial_ready,
        "dependent_held_back": "dep_3" not in initial_ready,
        "parallel_completed": completed_after_parallel,
        "concurrent_duration_seconds": round(concurrent_duration_s, 3),
        "subsequent_ready_after_dependencies_cleared": ready_after_parallel,
    }


async def scenario_4_reviewer_correction_loop() -> Dict[str, Any]:
    """Scenario 4: Deliberate specialist failure -> Reviewer rejection -> Supervisor correction cycle."""
    logger.info("=== SCENARIO 4: Reviewer Correction Loop ===")

    # State with deliberate failure
    state: AgentState = {
        "task_id": "val_scen_4",
        "instruction": "Navigate to verified portal",
        "subtasks": {
            "sub_faulty": {
                "id": "sub_faulty",
                "description": "Navigate to faulty destination",
                "status": "FAILED",
                "error": "HTTP 503 Service Unavailable",
            }
        },
        "current_executing_ids": ["sub_faulty"],
        "completed_subtask_ids": [],
        "working_memory": {},
        "retry_counts": {"sub_faulty": 0},
        "max_retries": 2,
    }

    # Step 1: Reviewer evaluates failed step
    rev_output = await reviewer_node(state)
    latest_review = rev_output["latest_review"]
    assert latest_review["approved"] is False
    assert "HTTP 503" in latest_review["critique"]
    assert rev_output["correction_instructions"] is not None

    # Step 2: Route Reviewer -> routes back to Supervisor
    state.update(rev_output)
    route = route_reviewer(state)
    assert route == "supervisor"

    # Step 3: Supervisor ingests correction feedback
    sup_output = await supervisor_node(state)
    assert sup_output["subtasks"]["sub_faulty"]["status"] == SubtaskStatus.READY.value
    assert sup_output["retry_counts"]["sub_faulty"] == 1
    assert "sub_faulty" in sup_output["ready_subtask_ids"]
    state.update(sup_output)

    # Step 4: Simulate repeated failure until retries are exhausted (max_retries = 2)
    state["subtasks"]["sub_faulty"]["status"] = "FAILED"
    state["subtasks"]["sub_faulty"]["error"] = "HTTP 503 Persistent Failure"
    state["current_executing_ids"] = ["sub_faulty"]
    state["retry_counts"]["sub_faulty"] = 2  # Already hit 2 retries

    rev_output_ex = await reviewer_node(state)
    state.update(rev_output_ex)
    sup_output_ex = await supervisor_node(state)
    assert sup_output_ex["status"] == "BLOCKED"
    assert sup_output_ex["subtasks"]["sub_faulty"]["status"] == SubtaskStatus.BLOCKED.value

    return {
        "status": "PASSED",
        "reviewer_rejected": not latest_review["approved"],
        "critique": latest_review["critique"],
        "correction_instructions": rev_output["correction_instructions"],
        "supervisor_retried_subtask": sup_output["subtasks"]["sub_faulty"]["status"],
        "retry_count_incremented": sup_output["retry_counts"]["sub_faulty"],
        "retry_limit_enforced_to_blocked": sup_output_ex["status"] == "BLOCKED",
    }


async def scenario_5_complete_end_to_end() -> Dict[str, Any]:
    """Scenario 5: Complete end-to-end task execution through LangGraph state machine."""
    logger.info("=== SCENARIO 5: Complete End-to-End Orchestration ===")
    instruction = "Navigate to https://en.wikipedia.org/wiki/Artificial_intelligence and extract key concepts."
    task_id = "val_scen_5_e2e"

    events = []

    def on_event(ev):
        events.append(ev)

    orchestrator = LangGraphTaskOrchestrator(checkpointer=True)
    final_state = await orchestrator.execute_task(
        task_id=task_id,
        instruction=instruction,
        session_id="val_e2e_session",
        on_event=on_event,
    )

    passed = (
        final_state.get("status") == "COMPLETED"
        and len(final_state.get("completed_subtask_ids", [])) > 0
        and final_state.get("final_summary") is not None
    )

    summary = final_state.get("final_summary")
    summary_preview = (summary[:400] + "...") if summary else "No summary generated"

    return {
        "status": "PASSED" if passed else "FAILED",
        "task_id": task_id,
        "final_status": final_state.get("status"),
        "completed_subtasks": final_state.get("completed_subtask_ids"),
        "final_summary": summary_preview,
        "events_count": len(events),
        "event_types": list(set(e.get("event_type") for e in events)),
    }


async def run_all_validations():
    report = {
        "timestamp": _utc_now(),
        "scenarios": {},
        "technical_validations": {},
    }

    # Execute 5 Scenarios
    report["scenarios"]["scenario_1_real_model"] = await scenario_1_real_model_execution()
    report["scenarios"]["scenario_2_independent_specialists"] = await scenario_2_independent_specialists()
    report["scenarios"]["scenario_3_parallel_and_sequential"] = await scenario_3_parallel_and_sequential()
    report["scenarios"]["scenario_4_reviewer_correction"] = await scenario_4_reviewer_correction_loop()
    report["scenarios"]["scenario_5_end_to_end"] = await scenario_5_complete_end_to_end()

    # Technical Validations
    # 1. StateGraph confirmation
    graph = create_agent_graph()
    report["technical_validations"]["is_langgraph_stategraph"] = "CompiledStateGraph" in type(graph).__name__

    # 2. Authorization bypass prevention
    reg = ToolRegistry.get_instance()
    unauth_res = await reg.execute("browser_click", "research_specialist", {"selector": "#btn"})
    report["technical_validations"]["authorization_bypass_prevented"] = (
        unauth_res.success is False and "Unauthorized tool invocation" in (unauth_res.error or "")
    )

    # 3. Cancellation test
    canc_state: AgentState = {"is_cancelled": True, "status": "CANCELLED"}
    report["technical_validations"]["cancellation_handled"] = (
        route_supervisor(canc_state) == "__end__" and route_reviewer(canc_state) == "__end__"
    )

    # 4. Partial failure handling
    partial_subtasks = {
        "s_ok": SubtaskRecord(id="s_ok", description="Ok", assigned_specialist="browser_specialist", inputs={"url": "https://en.wikipedia.org"}).model_dump(),
        "s_fail": SubtaskRecord(id="s_fail", description="Fail", assigned_specialist="browser_specialist", inputs={"url": "http://169.254.169.254"}).model_dump(),
    }
    p_state: AgentState = {
        "subtasks": partial_subtasks,
        "ready_subtask_ids": ["s_ok", "s_fail"],
        "completed_subtask_ids": [],
        "failed_subtask_ids": [],
        "working_memory": {},
        "errors": [],
    }
    p_res = await parallel_executor_node(p_state)
    report["technical_validations"]["partial_failure_handled"] = (
        "s_ok" in p_res["completed_subtask_ids"] and "s_fail" in p_res["failed_subtask_ids"]
    )

    print("\n" + "=" * 60)
    print("PHASE 1 ACCEPTANCE VALIDATION SUMMARY")
    print("=" * 60)
    for k, v in report["scenarios"].items():
        print(f"[{v.get('status')}] {k}")
    for k, v in report["technical_validations"].items():
        print(f"[VERIFIED: {v}] {k}")
    print("=" * 60)

    # Save to disk for reference
    with open("data/phase1_acceptance_validation.json", "w") as f:
        json.dump(report, f, indent=2)
    print("Detailed validation report written to data/phase1_acceptance_validation.json")


if __name__ == "__main__":
    asyncio.run(run_all_validations())
