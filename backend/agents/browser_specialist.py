import logging
from typing import Any, Dict, List, Optional

from backend.agents.state import AgentState, SubtaskRecord, SubtaskStatus, _utc_now_iso
from backend.tools.registry import ToolRegistry

logger = logging.getLogger("bennie.agents.browser_specialist")


async def execute_browser_subtask(
    subtask: SubtaskRecord,
    state: AgentState,
    registry: Optional[ToolRegistry] = None,
) -> Dict[str, Any]:
    """
    Executes a browser subtask using only authorized tools from the ToolRegistry.
    Enforces specialist authorization ('browser_specialist') and records execution steps.
    """
    reg = registry or ToolRegistry.get_instance()
    inputs = subtask.inputs or {}
    session_id = inputs.get("session_id") or state.get("session_id", "default")
    actions_taken: List[Dict[str, Any]] = []

    url = inputs.get("url")
    if url:
        nav_res = await reg.execute(
            tool_name="browser_navigate",
            specialist="browser_specialist",
            parameters={"url": url, "session_id": session_id},
        )
        actions_taken.append({"action": "navigate", "url": url, "result": nav_res.model_dump()})
        if not nav_res.success:
            return {
                "success": False,
                "error": nav_res.error or "Navigation failed",
                "actions_taken": actions_taken,
                "url": url,
            }

    # Action execution (click, type, or extract)
    action_type = inputs.get("action_type") or inputs.get("action")
    if action_type == "click":
        click_params = {
            "session_id": session_id,
            "selector": inputs.get("selector"),
            "element_id": inputs.get("element_id"),
            "coordinates": inputs.get("coordinates"),
        }
        c_res = await reg.execute(
            tool_name="browser_click",
            specialist="browser_specialist",
            parameters=click_params,
        )
        actions_taken.append({"action": "click", "params": click_params, "result": c_res.model_dump()})
        if not c_res.success:
            return {
                "success": False,
                "error": c_res.error or "Click failed",
                "actions_taken": actions_taken,
            }

    elif action_type == "type":
        type_params = {
            "session_id": session_id,
            "text": inputs.get("text", ""),
            "selector": inputs.get("selector"),
            "element_id": inputs.get("element_id"),
            "press_enter": inputs.get("press_enter", False),
            "clear_first": inputs.get("clear_first", True),
        }
        t_res = await reg.execute(
            tool_name="browser_type",
            specialist="browser_specialist",
            parameters=type_params,
        )
        actions_taken.append({"action": "type", "params": type_params, "result": t_res.model_dump()})
        if not t_res.success:
            return {
                "success": False,
                "error": t_res.error or "Typing failed",
                "actions_taken": actions_taken,
            }

    # Extract text from page for evidence
    ext_res = await reg.execute(
        tool_name="browser_extract",
        specialist="browser_specialist",
        parameters={"session_id": session_id, "max_length": 4000},
    )
    extracted_text = ""
    current_url = url or ""
    page_title = ""
    if ext_res.success and ext_res.data:
        extracted_text = ext_res.data.get("text", "")
        current_url = ext_res.data.get("url", current_url)
        page_title = ext_res.data.get("title", "")

    # Capture screenshot for visual audit
    shot_res = await reg.execute(
        tool_name="browser_screenshot",
        specialist="browser_specialist",
        parameters={"session_id": session_id},
    )
    screenshot_path = shot_res.data.get("path") if shot_res.success and shot_res.data else None

    return {
        "success": True,
        "current_url": current_url,
        "page_title": page_title,
        "extracted_text": extracted_text,
        "screenshot_path": screenshot_path,
        "actions_taken": actions_taken,
    }


async def browser_specialist_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph node for Browser Specialist.
    Picks ready subtasks assigned to browser_specialist and executes them.
    """
    ready_ids = state.get("ready_subtask_ids", [])
    subtasks = state.get("subtasks", {})
    working_memory = dict(state.get("working_memory", {}))
    completed_ids = list(state.get("completed_subtask_ids", []))
    failed_ids = list(state.get("failed_subtask_ids", []))
    errors = list(state.get("errors", []))

    # Identify browser tasks ready to run
    browser_ready_ids = [
        sid for sid in ready_ids
        if subtasks.get(sid, {}).get("assigned_specialist") == "browser_specialist"
    ]

    executed_ids: List[str] = []
    for sid in browser_ready_ids:
        raw = subtasks.get(sid)
        if not raw:
            continue
        subtask = SubtaskRecord(**raw)
        subtask.status = SubtaskStatus.IN_PROGRESS

        out = await execute_browser_subtask(subtask, state)
        if out.get("success"):
            subtask.status = SubtaskStatus.COMPLETED
            subtask.output = out
            subtask.completed_at = _utc_now_iso()
            completed_ids.append(sid)
            working_memory[sid] = out
        else:
            subtask.status = SubtaskStatus.FAILED
            subtask.error = out.get("error", "Unknown browser error")
            failed_ids.append(sid)
            errors.append(f"Subtask {sid} failed: {subtask.error}")

        subtasks[sid] = subtask.model_dump()
        executed_ids.append(sid)

    # Remaining ready subtasks
    remaining_ready = [sid for sid in ready_ids if sid not in executed_ids]

    return {
        "subtasks": subtasks,
        "ready_subtask_ids": remaining_ready,
        "completed_subtask_ids": completed_ids,
        "failed_subtask_ids": failed_ids,
        "current_executing_ids": executed_ids,
        "working_memory": working_memory,
        "errors": errors,
        "step_count": state.get("step_count", 0) + 1,
    }

