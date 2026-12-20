import logging
from typing import Literal

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph

from backend.agents.browser_specialist import browser_specialist_node
from backend.agents.checkpoint import RedisSaver, get_checkpoint_saver
from backend.agents.parallel_executor import parallel_executor_node
from backend.agents.research_specialist import research_specialist_node
from backend.agents.reviewer import reviewer_node
from backend.agents.state import AgentState
from backend.agents.supervisor import supervisor_node, synthesizer_node

logger = logging.getLogger("bennie.agents.graph")


def route_supervisor(
    state: AgentState,
) -> Literal["parallel_executor", "browser_specialist", "research_specialist", "synthesizer", "__end__"]:
    """Conditional router determining next execution node from Supervisor."""
    if state.get("is_cancelled", False):
        return END

    status = state.get("status", "RUNNING")
    if status in ("FAILED", "BLOCKED"):
        return END

    ready_ids = state.get("ready_subtask_ids", [])
    subtasks = state.get("subtasks", {})

    if status == "COMPLETED" or (not ready_ids and len(state.get("completed_subtask_ids", [])) == len(subtasks) and subtasks):
        return "synthesizer"

    if len(ready_ids) > 1:
        return "parallel_executor"

    if len(ready_ids) == 1:
        sid = ready_ids[0]
        specialist = subtasks.get(sid, {}).get("assigned_specialist", "browser_specialist")
        if specialist == "research_specialist":
            return "research_specialist"
        return "browser_specialist"

    # If no ready tasks found and not completed, end
    return END


def route_reviewer(state: AgentState) -> Literal["supervisor", "synthesizer", "__end__"]:
    """Conditional router determining next step after Reviewer assessment."""
    if state.get("is_cancelled", False):
        return END

    status = state.get("status", "RUNNING")
    if status in ("FAILED", "BLOCKED"):
        return END

    latest_review = state.get("latest_review") or {}
    approved = latest_review.get("approved", True)

    subtasks = state.get("subtasks", {})
    completed_ids = state.get("completed_subtask_ids", [])

    if approved:
        if len(completed_ids) == len(subtasks) and subtasks:
            return "synthesizer"
        return "supervisor"

    # Review rejected: check if subtask retries are exhausted
    subtask_id = latest_review.get("subtask_id")
    retry_counts = state.get("retry_counts", {})
    max_retries = state.get("max_retries", 2)
    current_retries = retry_counts.get(subtask_id, 0)

    if current_retries > max_retries:
        return END

    # Route back to supervisor to apply correction and retry
    return "supervisor"


def create_agent_graph(checkpointer: bool = True) -> StateGraph:
    """
    Constructs and compiles the full LangGraph Multi-Agent workflow:
    Supervisor -> [Specialists / Parallel] -> Reviewer -> (Correction Loop | Synthesizer -> END).
    """
    workflow = StateGraph(AgentState)

    # 1. Add agent nodes
    workflow.add_node("supervisor", supervisor_node)
    workflow.add_node("browser_specialist", browser_specialist_node)
    workflow.add_node("research_specialist", research_specialist_node)
    workflow.add_node("parallel_executor", parallel_executor_node)
    workflow.add_node("reviewer", reviewer_node)
    workflow.add_node("synthesizer", synthesizer_node)

    # 2. Add entry edge
    workflow.set_entry_point("supervisor")

    # 3. Add conditional routing from supervisor
    workflow.add_conditional_edges(
        "supervisor",
        route_supervisor,
        {
            "parallel_executor": "parallel_executor",
            "browser_specialist": "browser_specialist",
            "research_specialist": "research_specialist",
            "synthesizer": "synthesizer",
            END: END,
        },
    )

    # 4. Specialist and Parallel execution nodes lead to Reviewer
    workflow.add_edge("browser_specialist", "reviewer")
    workflow.add_edge("research_specialist", "reviewer")
    workflow.add_edge("parallel_executor", "reviewer")

    # 5. Conditional routing from Reviewer
    workflow.add_conditional_edges(
        "reviewer",
        route_reviewer,
        {
            "supervisor": "supervisor",
            "synthesizer": "synthesizer",
            END: END,
        },
    )

    # 6. Synthesizer completes execution
    workflow.add_edge("synthesizer", END)

    if checkpointer is True:
        memory = get_checkpoint_saver()
    elif checkpointer:
        memory = checkpointer
    else:
        memory = None
    return workflow.compile(checkpointer=memory)

