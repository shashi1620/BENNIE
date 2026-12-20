import re
import uuid
from typing import Dict, Any, List, Optional
from datetime import datetime, timezone
from urllib.parse import quote_plus
from backend.schemas.enums import TaskType
from backend.schemas.task import TaskPlan, SubTask
from backend.research.search_providers import clean_research_query
from backend.planning.cortex import CortexPlanner
from backend.planning.schemas import IntentType

def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()

# Global CortexPlanner instance (lazy initialization)
_cortex_planner: Optional[CortexPlanner] = None

def get_cortex_planner() -> CortexPlanner:
    global _cortex_planner
    if _cortex_planner is None:
        _cortex_planner = CortexPlanner()
    return _cortex_planner

class TaskAnalyst:
    @staticmethod
    def analyze_instruction(instruction: str, default_url: Optional[str] = None) -> Dict[str, Any]:
        instr_lower = instruction.lower()

        # Determine TaskType
        research_indicators = ["compare", "find", "research", "search", "what is", "look up", "overview"]
        action_indicators = ["fill", "book", "submit", "buy", "sign up", "register", "create", "order", "login"]

        has_research = any(w in instr_lower for w in research_indicators)
        has_action = any(w in instr_lower for w in action_indicators)

        if has_research and has_action:
            task_type = TaskType.MIXED
        elif has_action:
            task_type = TaskType.ACTION
        else:
            task_type = TaskType.RESEARCH

        # Extract URL if present, stripping trailing sentence punctuation
        url_match = re.search(r'https?://[^\s<>"\']+', instruction)
        target_url = url_match.group(0).rstrip(".,;:!?)") if url_match else default_url

        if not target_url:
            bare_domain_match = re.search(r'\b([a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+\.(?:com|org|net|io|dev|edu|gov|co)(?:/[^\s<>"\']*)?)\b', instruction)
            if bare_domain_match:
                target_url = f"https://{bare_domain_match.group(1).rstrip('.,;:!?)')}"

        if not target_url:
            clean_q = clean_research_query(instruction)
            # Heuristic default destinations based on keywords
            if "wikipedia" in instr_lower:
                sub = re.sub(r"\s+(?:on|in|at)\s+wikipedia.*$", "", instruction, flags=re.IGNORECASE)
                sub = clean_research_query(sub)
                sub = re.sub(r"\bwikipedia\b", "", sub, flags=re.IGNORECASE).strip(" .!?,:;")
                if sub and sub.lower() not in {"open", "visit", "go to", "search", "find", "the", "page", "article"}:
                    target_url = f"https://en.wikipedia.org/wiki/{sub.replace(' ', '_')}"
                else:
                    target_url = "https://en.wikipedia.org"
            else:
                # Use generic search for all other queries (no hardcoded flight/news/trip routing)
                target_url = f"https://www.google.com/search?q={quote_plus(clean_q or instruction)}"

        return {
            "normalized_goal": instruction.strip(),
            "task_type": task_type,
            "starting_url": target_url
        }

class Planner:
    @staticmethod
    def create_plan(task_id: str, instruction: str, task_type: TaskType, starting_url: str) -> TaskPlan:
        """
        Creates a task plan. For RESEARCH and MIXED tasks, uses CortexPlanner for semantic
        decomposition into full research lifecycle phases. For ACTION tasks, uses the
        simple 4-subtask structure.
        """
        # For RESEARCH and MIXED tasks, use CortexPlanner for full lifecycle decomposition
        if task_type in (TaskType.RESEARCH, TaskType.MIXED):
            return Planner._create_cortex_plan(task_id, instruction, task_type, starting_url)

        # For ACTION tasks, use simple deterministic planner
        return Planner._create_simple_plan(task_id, instruction, task_type, starting_url)

    @staticmethod
    def _create_cortex_plan(task_id: str, instruction: str, task_type: TaskType, starting_url: str) -> TaskPlan:
        """
        Creates a plan using CortexPlanner for semantic decomposition into research lifecycle phases:
        1. Source Discovery (autonomous multi-provider search)
        2. Page Navigation & Retrieval
        3. Evidence Extraction with provenance
        4. Cross-Check & Contradiction Detection
        5. Synthesis & Deliverable Generation (includes report_synthesizer for comparison_table, CSV, JSON, etc.)
        """
        import asyncio

        # Run CortexPlanner synchronously (it handles async internally)
        # We need to run the async understand_and_plan method
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)

        cortex = get_cortex_planner()
        understanding = loop.run_until_complete(
            cortex.understand_and_plan(
                instruction=instruction,
                target_url=starting_url,
                memory_context=None,
                clarification_history=None,
            )
        )

        # Convert TaskUnderstanding to TaskPlan
        return CortexPlanner.to_task_plan(understanding, task_id)

    @staticmethod
    def _create_simple_plan(task_id: str, instruction: str, task_type: TaskType, starting_url: str) -> TaskPlan:
        """Creates a simple 4-subtask plan for ACTION tasks."""
        plan_id = f"plan_{uuid.uuid4().hex[:8]}"
        now = utc_now_iso()
        subtasks: List[SubTask] = []

        # Subtask 1: Open starting site
        subtasks.append(SubTask(
            id=f"sub_{uuid.uuid4().hex[:6]}",
            sequence=1,
            description=f"Navigate to {starting_url} and observe page structure",
            target_site=starting_url,
            success_criteria=f"Browser loaded {starting_url} and verified DOM is ready"
        ))

        # Subtask 2: Search or locate primary section
        subtasks.append(SubTask(
            id=f"sub_{uuid.uuid4().hex[:6]}",
            sequence=2,
            description="Ground target elements and perform required search or navigation",
            target_site=starting_url,
            success_criteria="Target elements grounded and search/interaction performed"
        ))

        # Subtask 3: Execute interaction
        subtasks.append(SubTask(
            id=f"sub_{uuid.uuid4().hex[:6]}",
            sequence=3,
            description="Execute intended interaction and verify state change",
            target_site=starting_url,
            success_criteria="State transition verified with observable evidence"
        ))

        # Subtask 4: Verify post-condition
        subtasks.append(SubTask(
            id=f"sub_{uuid.uuid4().hex[:6]}",
            sequence=4,
            description="Verify post-condition and generate completion confirmation",
            target_site=starting_url,
            success_criteria="Outcome confirmed without errors"
        ))

        return TaskPlan(
            plan_id=plan_id,
            task_id=task_id,
            task_type=task_type,
            goal_summary=instruction,
            subtasks=subtasks,
            created_at=now
        )

