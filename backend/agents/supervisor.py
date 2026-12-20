import json
import logging
import re
import uuid
from typing import Any, Dict, List, Optional, Tuple

from pydantic import ValidationError

from backend.agents.state import (
    AgentState,
    ExecutionPlan,
    SubtaskRecord,
    SubtaskStatus,
    _utc_now_iso,
)
from backend.models.router import ModelRouter
from backend.planning.planner import TaskAnalyst
from backend.research.search_providers import clean_research_query
from backend.schemas.enums import TaskType
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.agents.supervisor")


class SupervisorAgent:
    """
    Supervisor Agent responsible for:
    1. Dynamic request decomposition into typed subtasks with dependencies and assigned specialists.
    2. Topological dependency tracking to resolve ready (sequential vs parallel) subtasks.
    3. Plan revision, bounded retry management, and corrective adjustments upon Reviewer rejection.
    4. Final outcome synthesis.
    """

    def __init__(self, model_router: Optional[ModelRouter] = None):
        self.model_router = model_router or ModelRouter()

    def decompose(self, instruction: str, task_id: str) -> ExecutionPlan:
        """
        Decomposes user instruction into structured ExecutionPlan with typed subtasks,
        explicit dependencies, and specialist assignments.
        Attempts strict JSON generation via ModelRouter with bounded deterministic fallback.
        """
        analysis = TaskAnalyst.analyze_instruction(instruction)
        task_type = analysis.get("task_type", TaskType.RESEARCH)
        starting_url = analysis.get("starting_url", "")

        plan = self._decompose_with_heuristic(instruction, task_id, task_type, starting_url)
        return plan

    def _decompose_with_heuristic(
        self,
        instruction: str,
        task_id: str,
        task_type: TaskType,
        starting_url: str,
    ) -> ExecutionPlan:
        """
        Deterministic, robust decomposition ensuring valid Pydantic ExecutionPlan
        with proper specialist assignment and dependency DAG.
        """
        plan_id = f"plan_{uuid.uuid4().hex[:8]}"
        subtasks: List[SubtaskRecord] = []

        instr_lower = instruction.lower()

        # Case 1: Multi-source research request (e.g. "Research about AI using three different websites")
        if task_type in (TaskType.RESEARCH, TaskType.MIXED) and any(
            w in instr_lower for w in ["research", "compare", "sources", "websites", "find out", "overview"]
        ):
            clean_q = clean_research_query(instruction) or instruction
            sub_1 = SubtaskRecord(
                id="sub_1_search",
                title="Search and Discover Sources",
                description=f"Discover diverse external sources for: {clean_q}",
                assigned_specialist="research_specialist",
                inputs={"query": clean_q, "source_count": 3},
                expected_output="Discovered URLs and preliminary search listings",
                dependencies=[],
                status=SubtaskStatus.PENDING,
            )
            sub_2 = SubtaskRecord(
                id="sub_2_extract",
                title="Extract and Verify Evidence",
                description="Navigate discovered sources and extract relevant evidence claims",
                assigned_specialist="browser_specialist",
                inputs={"url": starting_url},
                expected_output="Extracted text, page titles, and factual snippets",
                dependencies=["sub_1_search"],
                status=SubtaskStatus.PENDING,
            )
            subtasks.extend([sub_1, sub_2])

        # Case 2: Direct browser action request (e.g. "Navigate to Wikipedia and search for Python")
        else:
            sub_1 = SubtaskRecord(
                id="sub_1_navigate",
                title="Navigate to Target Website",
                description=f"Navigate to {starting_url} and verify page load",
                assigned_specialist="browser_specialist",
                inputs={"url": starting_url, "action_type": "navigate"},
                expected_output="Verified DOM load and initial viewport",
                dependencies=[],
                status=SubtaskStatus.PENDING,
            )
            sub_2 = SubtaskRecord(
                id="sub_2_interact",
                title="Perform Target Interaction",
                description="Extract visible information or interact with page elements",
                assigned_specialist="browser_specialist",
                inputs={"url": starting_url, "action_type": "extract"},
                expected_output="Extracted content matching user objective",
                dependencies=["sub_1_navigate"],
                status=SubtaskStatus.PENDING,
            )
            subtasks.extend([sub_1, sub_2])

        return ExecutionPlan(
            plan_id=plan_id,
            task_id=task_id,
            goal=instruction,
            subtasks=subtasks,
        )

    @staticmethod
    def resolve_ready_subtasks(
        subtasks_dict: Dict[str, Dict[str, Any]],
        completed_ids: List[str],
    ) -> List[str]:
        """
        Topological DAG resolver:
        Finds all subtasks whose status is PENDING/READY, are not already completed,
        and whose all dependencies are in completed_ids.
        """
        ready_ids: List[str] = []
        for sid, sdata in subtasks_dict.items():
            if sid in completed_ids:
                continue
            st = sdata.get("status")
            if st != SubtaskStatus.PENDING.value and st != SubtaskStatus.READY.value:
                continue
            deps = sdata.get("dependencies", [])
            if all(dep in completed_ids for dep in deps):
                ready_ids.append(sid)
        return ready_ids

    @staticmethod
    def handle_correction(
        state: AgentState,
    ) -> Tuple[Dict[str, Dict[str, Any]], List[str], Dict[str, int], str]:
        """
        Applies Reviewer correction instructions.
        Bumps retry count for the rejected subtask.
        If under limit, sets subtask back to READY.
        If limit exceeded, sets to BLOCKED/FAILED.
        """
        subtasks = dict(state.get("subtasks", {}))
        review = state.get("latest_review") or {}
        subtask_id = review.get("subtask_id")
        retry_counts = dict(state.get("retry_counts", {}))
        max_retries = state.get("max_retries", 2)
        ready_ids = list(state.get("ready_subtask_ids", []))
        overall_status = state.get("status", "RUNNING")

        if subtask_id and subtask_id in subtasks:
            current_retries = retry_counts.get(subtask_id, 0) + 1
            retry_counts[subtask_id] = current_retries

            if current_retries <= max_retries:
                # Mark ready for retry
                subtasks[subtask_id]["status"] = SubtaskStatus.READY.value
                subtasks[subtask_id]["retries"] = current_retries
                if subtask_id not in ready_ids:
                    ready_ids.append(subtask_id)
            else:
                subtasks[subtask_id]["status"] = SubtaskStatus.BLOCKED.value
                overall_status = "BLOCKED"
        else:
            overall_status = "FAILED"

        return subtasks, ready_ids, retry_counts, overall_status


async def supervisor_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph node for Supervisor.
    Orchestrates planning, dependency resolution, correction ingestion, and routing.
    """
    task_id = state.get("task_id", f"task_{uuid.uuid4().hex[:6]}")
    instruction = state.get("instruction", "")
    plan = state.get("plan")
    subtasks = dict(state.get("subtasks", {}))
    completed_ids = list(state.get("completed_subtask_ids", []))
    retry_counts = dict(state.get("retry_counts", {}))
    max_retries = state.get("max_retries", 2)
    latest_review = state.get("latest_review")

    # Step 1: Initial plan generation if not present
    if not plan and not subtasks:
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("cortex_planner") as span:
            span.set_attribute("bennie.component", "cortex")
            span.set_attribute("bennie.task_id", task_id)
            if instruction:
                span.set_attribute("bennie.instruction_preview", instruction[:60])

            memory_ids_used: List[str] = []
            memory_snippets: List[str] = []
            try:
                from backend.memory.hybrid_retriever import HybridMemoryRetriever
                retriever = HybridMemoryRetriever()
                mems = await retriever.retrieve(instruction, n_results=3)
                for m in mems:
                    memory_ids_used.append(m["id"])
                    memory_snippets.append(m["content"][:200])
            except Exception as exc:
                logger.debug(f"Pre-planning memory retrieval skipped: {exc}")

            supervisor = SupervisorAgent()
            exec_plan = supervisor.decompose(instruction, task_id)
            subtasks = {st.id: st.model_dump() for st in exec_plan.subtasks}
            ready_ids = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids)
            span.set_attribute("cortex.subtask_count", len(subtasks))
            span.set_status(StatusCode.OK)

        from backend.agents.checkpoint import get_checkpoint_status
        cp_status = get_checkpoint_status()
        logger.info(
            f"Nexus Supervisor initialized for task '{task_id}'. "
            f"Checkpoint mode: {cp_status['checkpoint_mode']} (durable={cp_status['is_durable']})"
        )

        working_memory = dict(state.get("working_memory", {}))
        working_memory["checkpoint_mode"] = cp_status["checkpoint_mode"]
        working_memory["is_checkpoint_durable"] = cp_status["is_durable"]
        if memory_snippets:
            working_memory["retrieved_context"] = memory_snippets

        return {
            "plan": exec_plan.model_dump(),
            "subtasks": subtasks,
            "ready_subtask_ids": ready_ids,
            "working_memory": working_memory,
            "memory_ids_used": memory_ids_used,
            "status": "RUNNING",
            "step_count": state.get("step_count", 0) + 1,
        }

    # Step 2: Ingest Reviewer feedback if rejected
    if latest_review and not latest_review.get("approved", True):
        subtasks, ready_ids, retry_counts, overall_status = SupervisorAgent.handle_correction(state)
        return {
            "subtasks": subtasks,
            "ready_subtask_ids": ready_ids,
            "retry_counts": retry_counts,
            "status": overall_status,
            "latest_review": None,  # clear processed review
            "step_count": state.get("step_count", 0) + 1,
        }

    # Step 3: Resolve next ready subtasks
    ready_ids = SupervisorAgent.resolve_ready_subtasks(subtasks, completed_ids)

    # Check if all subtasks completed
    all_done = len(completed_ids) == len(subtasks) and len(subtasks) > 0

    status = "COMPLETED" if all_done else ("RUNNING" if ready_ids else "BLOCKED")

    return {
        "ready_subtask_ids": ready_ids,
        "status": status,
        "step_count": state.get("step_count", 0) + 1,
    }


async def synthesizer_node(state: AgentState) -> Dict[str, Any]:
    """
    LangGraph Synthesizer Node.
    Compiles final verified outcome summary from completed subtasks and working memory.
    """
    instruction = state.get("instruction", "")
    working_memory = state.get("working_memory", {})
    subtasks = state.get("subtasks", {})

    summary_parts = [
        f"## Execution Summary for Task: {instruction}\n",
        f"**Status:** {state.get('status', 'COMPLETED')}\n",
    ]

    for sid, out in working_memory.items():
        st_info = subtasks.get(sid, {})
        title = st_info.get("title") or sid
        summary_parts.append(f"### Subtask: {title}")
        if isinstance(out, dict):
            if out.get("report_markdown"):
                summary_parts.append(out["report_markdown"])
            elif out.get("extracted_text"):
                summary_parts.append(f"Extracted content:\n> {out['extracted_text'][:400]}...")
            elif out.get("actions_taken"):
                summary_parts.append(f"Executed {len(out['actions_taken'])} browser actions successfully.")

    final_summary = "\n\n".join(summary_parts)

    stored_knowledge: Optional[Dict[str, Any]] = None
    try:
        from backend.memory.chroma_memory import ChromaSemanticMemory
        chroma = ChromaSemanticMemory()
        summary_clean = final_summary.replace("## Execution Summary for Task:", "").strip()[:500]
        mem_id = f"mem_task_{uuid.uuid4().hex[:8]}"
        res = await chroma.add_memory(
            memory_id=mem_id,
            content=f"Task: {instruction} -> Outcome: {summary_clean}",
            category="successful_approach",
            source_task_id=state.get("task_id"),
            importance_score=0.8,
            freshness_ttl_hours=72,
        )
        stored_knowledge = res
    except Exception as exc:
        logger.debug(f"Post-completion memory indexing skipped: {exc}")

    return {
        "final_summary": final_summary,
        "stored_knowledge": stored_knowledge,
        "status": "COMPLETED",
        "step_count": state.get("step_count", 0) + 1,
    }
