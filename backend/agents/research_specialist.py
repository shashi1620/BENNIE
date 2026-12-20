import logging
from typing import Any, Dict, List, Optional

from backend.agents.state import AgentState, SubtaskRecord, SubtaskStatus, _utc_now_iso
from backend.research.pipeline import ResearchPipeline
from backend.tools.registry import ToolRegistry

logger = logging.getLogger("bennie.agents.research_specialist")


async def execute_research_subtask(
    subtask: SubtaskRecord,
    state: AgentState,
    registry: Optional[ToolRegistry] = None,
) -> Dict[str, Any]:
    """
    Executes a research subtask using authorized tools from ToolRegistry and ResearchPipeline.
    Enforces specialist authorization ('research_specialist').
    """
    reg = registry or ToolRegistry.get_instance()
    session_id = state.get("session_id", "default")
    inputs = subtask.inputs or {}

    query = inputs.get("query") or subtask.description
    desired_count = int(inputs.get("source_count", 3))

    # 1. Execute web search through registered web_search tool
    search_res = await reg.execute(
        tool_name="web_search",
        specialist="research_specialist",
        parameters={
            "query": query,
            "desired_count": desired_count,
            "session_id": session_id,
        },
    )

    discovered_urls = []
    provider = "unknown"
    if search_res.success and search_res.data:
        discovered_urls = search_res.data.get("discovered_urls", [])
        provider = search_res.data.get("provider", "unknown")

    # If no discovered URLs or search failed, check if explicit URLs provided in inputs
    if not discovered_urls and inputs.get("urls"):
        discovered_urls = inputs.get("urls", [])

    # 2. Extract content from sources (up to desired_count)
    sources_data: List[Dict[str, Any]] = []
    for u in discovered_urls[:desired_count]:
        nav_res = await reg.execute(
            tool_name="browser_navigate",
            specialist="research_specialist",
            parameters={"url": u, "session_id": session_id},
        )
        if nav_res.success:
            ext_res = await reg.execute(
                tool_name="browser_extract",
                specialist="research_specialist",
                parameters={"session_id": session_id, "max_length": 2500},
            )
            text = ext_res.data.get("text", "") if ext_res.success and ext_res.data else ""
            title = ext_res.data.get("title", "") if ext_res.success and ext_res.data else ""
            sources_data.append({
                "url": u,
                "title": title,
                "text": text,
            })

    # 3. Compile report using ResearchPipeline synthesis if sources available
    report_md = ""
    if sources_data:
        report_md = f"# Research Findings for: {query}\n\n"
        report_md += f"**Search Provider:** {provider}\n"
        report_md += f"**Discovered Sources ({len(sources_data)}):**\n"
        for idx, s in enumerate(sources_data, 1):
            report_md += f"{idx}. [{s['title'] or s['url']}]({s['url']})\n"
        report_md += "\n## Key Extracted Claims\n\n"
        for s in sources_data:
            snippet = s["text"][:300].replace("\n", " ").strip()
            if snippet:
                report_md += f"- **Source ({s['url']})**: {snippet}...\n"
    else:
        report_md = f"# Research Summary\nNo sources could be extracted for query: {query}"

    return {
        "success": len(sources_data) > 0 or search_res.success,
        "query": query,
        "provider": provider,
        "discovered_urls": discovered_urls,
        "sources": sources_data,
        "report_markdown": report_md,
        "error": search_res.error if not search_res.success and not sources_data else None,
    }


async def research_specialist_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph node for Research Specialist.
    Picks ready subtasks assigned to research_specialist and executes them.
    """
    ready_ids = state.get("ready_subtask_ids", [])
    subtasks = state.get("subtasks", {})
    working_memory = dict(state.get("working_memory", {}))
    completed_ids = list(state.get("completed_subtask_ids", []))
    failed_ids = list(state.get("failed_subtask_ids", []))
    errors = list(state.get("errors", []))

    research_ready_ids = [
        sid for sid in ready_ids
        if subtasks.get(sid, {}).get("assigned_specialist") == "research_specialist"
    ]

    executed_ids: List[str] = []
    for sid in research_ready_ids:
        raw = subtasks.get(sid)
        if not raw:
            continue
        subtask = SubtaskRecord(**raw)
        subtask.status = SubtaskStatus.IN_PROGRESS

        out = await execute_research_subtask(subtask, state)
        if out.get("success"):
            subtask.status = SubtaskStatus.COMPLETED
            subtask.output = out
            subtask.completed_at = _utc_now_iso()
            completed_ids.append(sid)
            working_memory[sid] = out
        else:
            subtask.status = SubtaskStatus.FAILED
            subtask.error = out.get("error", "Research subtask failed")
            failed_ids.append(sid)
            errors.append(f"Subtask {sid} failed: {subtask.error}")

        subtasks[sid] = subtask.model_dump()
        executed_ids.append(sid)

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

