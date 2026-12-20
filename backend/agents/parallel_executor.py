import asyncio
import logging
from typing import Any, Dict, List

from backend.agents.browser_specialist import execute_browser_subtask
from backend.agents.research_specialist import execute_research_subtask
from backend.agents.state import AgentState, SubtaskRecord, SubtaskStatus, _utc_now_iso
from backend.telemetry.tracer import get_tracer
from backend.tools.registry import ToolRegistry
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.agents.parallel_executor")


async def execute_single_subtask(
    subtask: SubtaskRecord,
    state: AgentState,
    registry: ToolRegistry,
) -> Dict[str, Any]:
    """Dispatches a single subtask to its assigned specialist with span tracing."""
    tracer = get_tracer("bennie")
    span_name = f"specialist_execution:{subtask.assigned_specialist}"
    with tracer.start_as_current_span(span_name) as span:
        span.set_attribute("bennie.component", subtask.assigned_specialist)
        span.set_attribute("bennie.task_id", state.get("task_id", ""))
        span.set_attribute("bennie.subtask_id", subtask.id)

        if subtask.assigned_specialist == "research_specialist":
            res = await execute_research_subtask(subtask, state, registry=registry)
        elif subtask.assigned_specialist == "browser_specialist":
            res = await execute_browser_subtask(subtask, state, registry=registry)
        else:
            # Default fallback to browser
            res = await execute_browser_subtask(subtask, state, registry=registry)

        if isinstance(res, dict) and res.get("success"):
            span.set_status(StatusCode.OK)
        else:
            err = res.get("error") if isinstance(res, dict) else "Specialist execution failed"
            span.set_status(StatusCode.ERROR, description=str(err))
        return res


async def parallel_executor_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph node for Parallel Subtask Execution.
    Executes multiple independent ready subtasks concurrently using asyncio.gather.
    """
    ready_ids = list(state.get("ready_subtask_ids", []))
    subtasks = dict(state.get("subtasks", {}))
    working_memory = dict(state.get("working_memory", {}))
    completed_ids = list(state.get("completed_subtask_ids", []))
    failed_ids = list(state.get("failed_subtask_ids", []))
    errors = list(state.get("errors", []))
    registry = ToolRegistry.get_instance()

    if not ready_ids:
        return {"step_count": state.get("step_count", 0) + 1}

    tracer = get_tracer("bennie")
    with tracer.start_as_current_span("parallel_subtasks") as span:
        span.set_attribute("bennie.component", "parallel_executor")
        span.set_attribute("bennie.task_id", state.get("task_id", ""))
        span.set_attribute("parallel.subtask_count", len(ready_ids))

        # Prepare subtask objects
        tasks_to_run: List[SubtaskRecord] = []
        for sid in ready_ids:
            raw = subtasks.get(sid)
            if raw:
                st = SubtaskRecord(**raw)
                st.status = SubtaskStatus.IN_PROGRESS
                subtasks[sid] = st.model_dump()
                tasks_to_run.append(st)

        # Concurrently execute all ready independent subtasks
        results = await asyncio.gather(
            *(execute_single_subtask(st, state, registry) for st in tasks_to_run),
            return_exceptions=True,
        )

        executed_ids: List[str] = []
        for st, res in zip(tasks_to_run, results):
            sid = st.id
            executed_ids.append(sid)

            if isinstance(res, Exception):
                st.status = SubtaskStatus.FAILED
                st.error = str(res)
                failed_ids.append(sid)
                errors.append(f"Subtask {sid} raised exception: {res}")
            elif isinstance(res, dict) and res.get("success"):
                st.status = SubtaskStatus.COMPLETED
                st.output = res
                st.completed_at = _utc_now_iso()
                completed_ids.append(sid)
                working_memory[sid] = res
            else:
                st.status = SubtaskStatus.FAILED
                err_msg = res.get("error", "Execution failed") if isinstance(res, dict) else "Unknown failure"
                st.error = err_msg
                failed_ids.append(sid)
                errors.append(f"Subtask {sid} failed: {err_msg}")

            subtasks[sid] = st.model_dump()

        span.set_status(StatusCode.OK)

        return {
            "subtasks": subtasks,
            "ready_subtask_ids": [],
            "completed_subtask_ids": completed_ids,
            "failed_subtask_ids": failed_ids,
            "current_executing_ids": executed_ids,
            "working_memory": working_memory,
            "errors": errors,
            "step_count": state.get("step_count", 0) + 1,
        }
