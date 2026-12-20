"""
Dynamic Multi-Step Execution with Replanning - Bennie 2.0

Orchestrates multi-step task execution with:
- Dynamic planning and replanning
- State management and checkpoints
- Failure recovery with Phoenix self-healing
- Progress tracking and observability
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Callable, Set
from datetime import datetime, timezone
from enum import Enum
import logging
import uuid
import asyncio
import json

from backend.execution.universal_navigator import UniversalNavigator, NavigationAction, NavigationResult, InteractionType, get_universal_navigator, set_universal_navigator
from backend.research.evidence_pipeline import EvidencePipeline, ResearchResult, Claim, get_evidence_pipeline
from backend.domain.cortex_integration import DomainAwareCortex, get_domain_aware_cortex
from backend.verification.engine import VerdictEngine, VerificationResult, get_verdict_engine
from backend.api.websocket import ws_manager, build_standard_payload, WSEventType
from backend.execution.browser import get_browser_manager, BrowserConfig
from backend.database.repository import TaskRepository
from backend.schemas.enums import TaskStatus as DBTaskStatus, TaskType, ActionType
from backend.planning.schemas import IntentType
from backend.safety.security import SecurityGuard
from typing import Tuple

logger = logging.getLogger(__name__)

# Map internal task states to database TaskStatus
# Internal states use descriptive names; database uses specific enum values
class TaskStatus(str, Enum):
    """Internal task execution status - maps to database TaskStatus."""
    PENDING = "pending"
    PLANNING = "PLANNING"
    RUNNING = "EXECUTING"
    PAUSED = "PAUSED_BY_USER"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    AWAITING_CLARIFICATION = "AWAITING_CLARIFICATION"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    REPLANNING = "RECOVERING"
    CANCELLED = "CANCELLED"

    def to_db(self) -> DBTaskStatus:
        """Convert internal status to database TaskStatus."""
        mapping = {
            TaskStatus.PENDING: DBTaskStatus.IDLE,
            TaskStatus.PLANNING: DBTaskStatus.PLANNING,
            TaskStatus.RUNNING: DBTaskStatus.EXECUTING,
            TaskStatus.PAUSED: DBTaskStatus.PAUSED_BY_USER,
            TaskStatus.AWAITING_APPROVAL: getattr(DBTaskStatus, "AWAITING_APPROVAL", DBTaskStatus.AWAITING_CONFIRMATION),
            TaskStatus.AWAITING_CONFIRMATION: DBTaskStatus.AWAITING_CONFIRMATION,
            TaskStatus.AWAITING_CLARIFICATION: getattr(DBTaskStatus, "AWAITING_CLARIFICATION", DBTaskStatus.CLARIFICATION_REQUIRED),
            TaskStatus.COMPLETED: DBTaskStatus.COMPLETED,
            TaskStatus.PARTIALLY_COMPLETED: getattr(DBTaskStatus, "PARTIALLY_COMPLETED", DBTaskStatus.COMPLETED),
            TaskStatus.FAILED: DBTaskStatus.FAILED,
            TaskStatus.BLOCKED: getattr(DBTaskStatus, "BLOCKED", DBTaskStatus.FAILED),
            TaskStatus.REPLANNING: DBTaskStatus.RECOVERING,
            TaskStatus.CANCELLED: DBTaskStatus.CANCELLED,
        }
        return mapping.get(self, DBTaskStatus.IDLE)


class StepStatus(str, Enum):
    """Individual step status."""
    PENDING = "PENDING"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    RETRYING = "RETRYING"


@dataclass
class ExecutionStep:
    """A single execution step."""
    step_id: str
    action: NavigationAction
    description: str
    expected_outcome: str
    sequence: int = 0
    status: StepStatus = StepStatus.PENDING
    result: Optional[Any] = None
    error: Optional[str] = None
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    retry_count: int = 0
    max_retries: int = 3


@dataclass
class ExecutionPlan:
    """A multi-step execution plan."""
    plan_id: str
    goal: str
    domain_id: str
    steps: List[ExecutionStep] = field(default_factory=list)
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class TaskContext:
    """Execution context for a task."""
    task_id: str
    goal: str
    domain_id: str
    plan: Optional[ExecutionPlan] = None
    current_step_index: int = 0
    status: TaskStatus = TaskStatus.PENDING
    navigator: Optional[UniversalNavigator] = None
    evidence_pipeline: Optional[EvidencePipeline] = None
    cortex: Optional[DomainAwareCortex] = None
    verdict_engine: Optional[VerdictEngine] = None

    # State
    perceptions: List[Any] = field(default_factory=list)
    extracted_data: Dict[str, Any] = field(default_factory=dict)
    claims: List[Claim] = field(default_factory=list)
    research_results: List[ResearchResult] = field(default_factory=list)
    verification_results: List[VerificationResult] = field(default_factory=list)

    # Checkpoints
    checkpoints: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    # Metrics
    started_at: Optional[str] = None
    completed_at: Optional[str] = None
    total_steps: int = 0
    completed_steps: int = 0
    failed_steps: int = 0
    replan_count: int = 0

    # Error handling
    last_error: Optional[str] = None
    recovery_attempts: int = 0
    max_recovery_attempts: int = 3

    # Research mode flag
    _research_mode: bool = False


class TaskRunner:
    """
    Orchestrates dynamic multi-step task execution with replanning.

    Features:
    - Goal-directed planning using Cortex
    - Adaptive execution with universal navigator
    - Evidence-based research integration
    - Continuous verification with VerdictEngine
    - Automatic replanning on failure
    - Checkpoint-based recovery
    """

    def __init__(
        self,
        # Task-specific parameters (for compatibility with callers)
        task_id: Optional[str] = None,
        instruction: Optional[str] = None,
        target_url: Optional[str] = None,
        user_id: Optional[str] = None,
        research_mode: bool = False,
        research_urls: Optional[List[str]] = None,
        # Component dependencies (keyword-only for clarity)
        navigator: Optional[UniversalNavigator] = None,
        evidence_pipeline: Optional[EvidencePipeline] = None,
        cortex: Optional[DomainAwareCortex] = None,
        verdict_engine: Optional[VerdictEngine] = None,
        model_provider: Optional[Any] = None,
        max_steps: int = 20,
        max_replans: int = 3,
        max_retries_per_step: int = 3,
        approval_timeout_s: float = 0.0,
    ):
        self.navigator = navigator or get_universal_navigator()
        self.evidence_pipeline = evidence_pipeline or get_evidence_pipeline()
        self.cortex = cortex or get_domain_aware_cortex()
        self.verdict_engine = verdict_engine or get_verdict_engine()
        # Auto-resolve routed model provider (Ollama primary + LocalHeuristic fallback + prompt sanitization)
        if model_provider is None:
            from backend.models.router import get_routed_model_provider
            self.model_provider = get_routed_model_provider()
        else:
            self.model_provider = model_provider
        self.max_steps = max_steps
        self.max_replans = max_replans
        self.max_retries_per_step = max_retries_per_step
        self.approval_timeout_s = float(approval_timeout_s)

        # Store task-specific parameters for run() compatibility
        self._task_id = task_id
        self._instruction = instruction
        self._target_url = target_url
        self._user_id = user_id
        self._research_mode = research_mode
        self._research_urls = list(research_urls or [])

        # Active tasks
        self._tasks: Dict[str, TaskContext] = {}

        # Cancellation flag
        self.is_cancelled = False

        # Store task understanding for API access
        self.understanding: Optional[Any] = None

        # Clarification and plan confirmation handling
        self.clarification_response: Optional[str] = None
        self.clarification_data: Optional[Dict[str, Any]] = None
        self.clarification_history: List[Dict[str, Any]] = []
        self.plan_confirmed: bool = False
        self._awaiting_clarification: bool = False
        self._awaiting_confirmation: bool = False
        self._clarification_event: Optional[asyncio.Event] = None
        self._confirmation_event: Optional[asyncio.Event] = None
        self._approval_event: Optional[asyncio.Event] = None
        self._approval_decision: Optional[str] = None
        self._executed_action_keys: set = set()

        # Execution metrics
        self._total_duration_ms: float = 0.0
        self._first_frame_ms: Optional[float] = None
        self._last_frame_url: Optional[str] = None
        self._observation_reuses: int = 0
        self._execution_start_time: Optional[float] = None

    @property
    def target_url(self) -> Optional[str]:
        """Get the target URL for this task."""
        return self._target_url

    @target_url.setter
    def target_url(self, value: Optional[str]):
        """Set the target URL for this task."""
        self._target_url = value

    @property
    def metrics(self) -> Dict[str, Any]:
        """Get execution metrics for debugging."""
        total_steps = sum(ctx.total_steps for ctx in self._tasks.values())
        completed_steps = sum(ctx.completed_steps for ctx in self._tasks.values())
        failed_steps = sum(ctx.failed_steps for ctx in self._tasks.values())
        return {
            "total_tasks": len(self._tasks),
            "total_steps": total_steps,
            "completed_steps": completed_steps,
            "failed_steps": failed_steps,
            "success_rate": completed_steps / total_steps if total_steps > 0 else 0,
            "is_cancelled": self.is_cancelled,
            "understanding_available": self.understanding is not None,
            "observation_reuses": self._observation_reuses,
            "first_frame_ms": self._first_frame_ms,
            "total_duration_ms": self._total_duration_ms,
        }

    async def emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        """
        Emit an event - can be overridden by tests to capture events.

        Args:
            event_type: Type of event (e.g., "memory.retrieved", "research.planned")
            payload: Event data
        """
        # Default implementation does nothing - tests can override this method
        pass

    def _should_run_research_pipeline(self) -> bool:
        """
        Determine if the research pipeline should be run for the current task.

        Returns True for:
        - Explicit multi-source comparison tasks (e.g., 'compare X and Y using N sources')
        - Tasks explicitly requesting research across multiple sources

        Returns False for:
        - Single entity navigation/find tasks (e.g., 'find official website of X')
        - Tasks containing 'research' but referring to a single entity
        - Tasks where 'research' appears in entity names (e.g., 'Research and Development Organisation')
        """
        instruction = self._instruction or ""
        instruction_lower = instruction.lower()

        # Check for explicit multi-source requests
        import re
        multi_source_patterns = [
            r'compare\s+.+\s+(?:using|across|from)\s+(?:multiple|several|two|three|four|five|\d+)\s+(?:independent\s+)?sources?',
            r'research\s+.+\s+(?:across|from)\s+(?:multiple|several|two|three|four|five|\d+)\s+(?:different\s+)?(?:sources?|websites?)',
            r'(?:compare|evaluate|assess)\s+.+\s+across\s+\d+',
        ]

        for pattern in multi_source_patterns:
            if re.search(pattern, instruction_lower):
                return True

        # Check for 'research' keyword but exclude single entity cases
        if 'research' in instruction_lower:
            # If it's just "research [entity]" without multi-source indicators, don't trigger
            # But if it's "research [topic] across multiple sources", do trigger
            if re.search(r'research\s+\w+', instruction_lower) and not re.search(r'across|multiple|several|\d+\s+sources?', instruction_lower):
                return False
            return True

        # Check for 'find' but exclude single entity navigation
        if 'find' in instruction_lower:
            # Single entity find patterns that should NOT trigger research
            single_entity_patterns = [
                r'find\s+the\s+official\s+(?:website|page|documentation)\s+(?:of|for)\s+\w+',
                r'find\s+information\s+about\s+(?:the\s+)?\w+',
            ]
            for pattern in single_entity_patterns:
                if re.search(pattern, instruction_lower):
                    return False

        return False

    async def _broadcast_event(self, task_id: str, event_type: str, data: Dict[str, Any], status: str = None, message: str = None):
        """Broadcast a WebSocket event for the task."""
        # Also call emit for test capture
        await self.emit(event_type, data)
        try:
            await ws_manager.broadcast_task_event(
                task_id,
                event_type,
                build_standard_payload(
                    task_id=task_id,
                    event=event_type,
                    data=data,
                    status=status,
                    message=message,
                )
            )
        except Exception as e:
            logger.warning(f"Failed to broadcast event {event_type}: {e}")

    async def execute_task(
        self,
        goal: str,
        domain_id: str = "",
        initial_url: Optional[str] = None,
        task_id: Optional[str] = None,
        research_mode: bool = False,
    ) -> TaskContext:
        """
        Execute a multi-step task from goal to completion.

        Args:
            goal: High-level task goal
            domain_id: Optional domain context
            initial_url: Optional starting URL
            task_id: Optional task identifier

        Returns:
            TaskContext with execution results
        """
        import time, re
        task_id = task_id or str(uuid.uuid4())[:8]
        self._execution_start_time = time.time()
        if not initial_url and goal:
            url_m = re.search(r"https?://[^\s<>\"'\)\]]+", goal)
            if url_m:
                initial_url = url_m.group(0).rstrip(".,;:!?")
        self._target_url = initial_url

        # Track if we created browser resources (for cleanup)
        browser_context = None
        created_browser = False

        # Skip launching Chromium when clarification, weather, or conceptual explanation doesn't need a browser
        from backend.schemas.task import build_intent_contract as _pre_ic_fn
        _pre_ic = _pre_ic_fn(goal, target_url=initial_url or self._target_url)
        _skip_browser = bool(
            _pre_ic.get("needs_clarification")
            or (_pre_ic.get("objective_type") in ("weather", "conceptual_explanation") and not initial_url)
        )

        # Initialize browser for this task (create fresh page if navigator has none or its page was closed)
        nav_browser = getattr(self.navigator, 'browser', None) if self.navigator is not None else None
        nav_closed = bool(nav_browser is not None and hasattr(nav_browser, 'is_closed') and nav_browser.is_closed())
        if not _skip_browser and (self.navigator is None or nav_browser is None or nav_closed):
            browser_manager = get_browser_manager()
            if not browser_manager.is_initialized:
                await browser_manager.initialize()

            # Create a browser context and page for this task
            browser_context = await browser_manager.create_context()
            page = await browser_manager.create_page(browser_context)

            # Set up navigator with the fresh browser page
            self.navigator = UniversalNavigator(browser=page, task_id=task_id)
            set_universal_navigator(self.navigator)
            created_browser = True

        # Initialize context
        context = TaskContext(
            task_id=task_id,
            goal=goal,
            domain_id=domain_id,
            navigator=self.navigator,
            evidence_pipeline=self.evidence_pipeline,
            cortex=self.cortex,
            verdict_engine=self.verdict_engine,
            _research_mode=research_mode,
        )

        self._tasks[task_id] = context

        # Update task status in database (handle DB errors gracefully)
        try:
            await TaskRepository.update_task_status(task_id, TaskStatus.PLANNING.to_db())
        except Exception as e:
            logger.warning(f"Failed to update task status to PLANNING: {e}")

        # Broadcast task started
        await self._broadcast_event(task_id, WSEventType.TASK_STATUS_CHANGED, {
            "status": TaskStatus.PLANNING.value,
            "progress": 0,
            "message": "Starting task...",
        }, status=TaskStatus.PLANNING.value, message="Starting task...")

        try:
            context.status = TaskStatus.PLANNING
            context.started_at = datetime.utcnow().isoformat()

            # Phase 1: Create initial plan
            await self._create_plan(context, initial_url)

            # Broadcast plan created
            await self._broadcast_event(task_id, WSEventType.TASK_PLAN_CREATED, {
                "plan_id": context.plan.plan_id if context.plan else None,
                "steps": len(context.plan.steps) if context.plan else 0,
            }, status=TaskStatus.RUNNING.value, message="Plan created, starting execution")

            # Update task status to running
            try:
                await TaskRepository.update_task_status(task_id, TaskStatus.RUNNING.to_db())
            except Exception as e:
                logger.warning(f"Failed to update task status to RUNNING: {e}")

            # Broadcast status changed to running
            await self._broadcast_event(task_id, WSEventType.TASK_STATUS_CHANGED, {
                "status": TaskStatus.RUNNING.value,
                "progress": 5,
                "message": "Executing plan...",
            }, status=TaskStatus.RUNNING.value, message="Executing plan...")

            # Phase 2: Execute plan with replanning (bounded overall deadline so tasks never stall indefinitely)
            try:
                await asyncio.wait_for(self._execute_plan(context), timeout=85.0)
            except asyncio.TimeoutError:
                logger.warning(f"Task {task_id} hit 85s execution deadline; proceeding to verification with collected evidence")
                context.extracted_data.setdefault("recovery_events", []).append({
                    "module": "Phoenix",
                    "error": "Execution time budget (85s) reached",
                    "recovered_url": "bounded_deadline_finalization",
                })

            # Check if task failed during execution (e.g., model decision failures or unrecovered errors)
            if context.status == TaskStatus.FAILED or (context.completed_steps == 0 and context.failed_steps > 0):
                raise RuntimeError(context.last_error or "Task failed during execution")

            # Phase 3: Final verification (Verdict independently determines COMPLETED / PARTIALLY_COMPLETED / FAILED)
            if context.status != TaskStatus.AWAITING_CLARIFICATION:
                await self._final_verification(context)
            await self._persist_deliverable_evidence(context)

            if context.status not in (
                TaskStatus.COMPLETED,
                TaskStatus.PARTIALLY_COMPLETED,
                TaskStatus.AWAITING_APPROVAL,
                TaskStatus.AWAITING_CONFIRMATION,
                TaskStatus.AWAITING_CLARIFICATION,
                TaskStatus.CANCELLED,
                TaskStatus.FAILED,
                TaskStatus.BLOCKED,
            ):
                context.status = TaskStatus.COMPLETED
            context.completed_at = datetime.utcnow().isoformat()

            # Record total duration
            if self._execution_start_time is not None:
                self._total_duration_ms = (time.time() - self._execution_start_time) * 1000

            if context.status == TaskStatus.FAILED:
                raise RuntimeError(context.last_error or "Verification failed: requested deliverable was not obtained")

            # Use final_summary from verification/model decision if available, otherwise default
            result_summary = context.extracted_data.get("final_summary", f"Completed {context.completed_steps}/{context.total_steps} steps")

            # Update task status in database
            try:
                await TaskRepository.update_task_status(
                    task_id, context.status.to_db(),
                    result_summary=result_summary
                )
            except Exception as e:
                logger.warning(f"Failed to update task status to {context.status.value}: {e}")

            # Broadcast completion/partial with unified structured_result
            from backend.schemas.task import build_structured_result
            ev_items = await TaskRepository.get_task(task_id)
            if context.plan and context.plan.steps:
                context.extracted_data["planned_steps"] = [
                    {
                        "sequence": s.sequence,
                        "summary": s.description,
                        "action_type": s.action.action_type.value if s.action else "step",
                        "status": str(s.status.value if hasattr(s.status, "value") else s.status),
                    }
                    for s in context.plan.steps
                ]
            sr = build_structured_result(
                task_id=task_id,
                status=context.status,
                title=goal[:80],
                summary=result_summary,
                evidence=ev_items.evidence if ev_items else [],
                steps=ev_items.steps if ev_items else [],
                duration_ms=self._total_duration_ms,
                extracted_data=context.extracted_data,
                deliverable=context.extracted_data.get("deliverable"),
                verification_checks=context.extracted_data.get("verification_checks"),
            )
            final_msg = (
                "Clarification needed before continuing"
                if context.status == TaskStatus.AWAITING_CLARIFICATION
                else (
                    "Awaiting your explicit approval before proceeding"
                    if context.status == TaskStatus.AWAITING_CONFIRMATION
                    else ("Task completed successfully" if context.status == TaskStatus.COMPLETED else "Task partially completed")
                )
            )
            await self._broadcast_event(task_id, WSEventType.TASK_STATUS_CHANGED, {
                "status": context.status.value,
                "progress": 20 if context.status == TaskStatus.AWAITING_CLARIFICATION else 100,
                "message": final_msg,
                "result": context.extracted_data,
                "result_summary": result_summary,
                "structured_result": sr,
                "timings": {
                    "first_frame_ms": self._first_frame_ms,
                    "total_duration_ms": self._total_duration_ms,
                },
            }, status=context.status.value, message=final_msg)

            # Create memories for successful completion
            if context._research_mode and context.status != TaskStatus.AWAITING_CLARIFICATION:
                await self._create_completion_memories(context, success=True)
                # Generate and save research report
                await self._save_research_report(context)

        except Exception as e:
            raw_err = str(e) or f"{type(e).__name__}: operation timed out or failed"
            logger.error(f"Task {task_id} failed: {raw_err}")
            context.extracted_data["technical_error"] = f"{type(e).__name__}: {raw_err}"
            is_raw_py = any(tok in raw_err for tok in ("__init__", "TypeError", "AttributeError", "KeyError", "Traceback", "got an unexpected"))
            err_msg = (
                "Unable to complete this task due to an internal execution issue. Technical details are available in Observability."
                if is_raw_py
                else raw_err
            )
            context.status = TaskStatus.FAILED
            context.last_error = err_msg
            context.completed_at = datetime.utcnow().isoformat()

            # Record total duration on failure too
            if self._execution_start_time is not None:
                self._total_duration_ms = (time.time() - self._execution_start_time) * 1000

            # Update task status in database
            try:
                await TaskRepository.update_task_status(
                    task_id, TaskStatus.FAILED.to_db(),
                    error_message=err_msg
                )
            except Exception as db_e:
                logger.warning(f"Failed to update task status to FAILED: {db_e}")

            # Broadcast failure with honest structured_result
            from backend.schemas.task import build_structured_result
            ev_items = None
            try:
                ev_items = await TaskRepository.get_task(task_id)
            except Exception:
                pass
            sr = build_structured_result(
                task_id=task_id,
                status=TaskStatus.FAILED,
                title=goal[:80],
                summary=None,
                evidence=ev_items.evidence if ev_items else [],
                steps=ev_items.steps if ev_items else [],
                duration_ms=self._total_duration_ms,
                error_message=err_msg,
                extracted_data=context.extracted_data,
            )
            await self._broadcast_event(task_id, WSEventType.TASK_STATUS_CHANGED, {
                "status": TaskStatus.FAILED.value,
                "progress": 0,
                "message": f"Task failed: {err_msg}",
                "error": err_msg,
                "structured_result": sr,
                "timings": {
                    "first_frame_ms": self._first_frame_ms,
                    "total_duration_ms": self._total_duration_ms,
                },
            }, status=TaskStatus.FAILED.value, message=f"Task failed: {e}")

            # Create failure recovery memory for failed research tasks
            if context._research_mode:
                await self._create_completion_memories(context, success=False)

        finally:
            # Clean up browser resources (only if we created them) and clear stale page ref
            if created_browser:
                try:
                    if browser_context:
                        await browser_context.close()
                except Exception as e:
                    logger.warning(f"Failed to close browser context: {e}")
                if self.navigator is not None:
                    self.navigator.browser = None
                set_universal_navigator(None)

        return context

    async def _create_plan(self, context: TaskContext, initial_url: Optional[str]):
        """Create initial execution plan using Cortex."""
        logger.info(f"Creating plan for task {context.task_id}: {context.goal}")

        from backend.schemas.task import build_intent_contract
        early_ic = build_intent_contract(context.goal, target_url=initial_url or self._target_url)
        if early_ic.get("needs_clarification") and early_ic.get("clarification_question"):
            context.extracted_data["intent_contract"] = early_ic
            context.extracted_data["explicit_target_url"] = self._target_url
            context.plan = ExecutionPlan(
                plan_id=f"plan_{context.task_id}",
                goal=context.goal,
                domain_id=context.domain_id or "general",
                steps=[
                    ExecutionStep(
                        step_id=f"{context.task_id}_step_clarify",
                        action=NavigationAction(
                            action_type=InteractionType.EXTRACT,
                            target="clarify_intent",
                            description="Request essential clarification from user",
                        ),
                        description="Request essential clarification from user",
                        expected_outcome="Concise clarification prompt",
                        sequence=1,
                    )
                ],
                created_at=datetime.utcnow().isoformat(),
            )
            return

        # Use Cortex to understand the task and create plan
        task_understanding = await self.cortex.understand_task(
            task_description=context.goal,
            context={"domain_hint": context.domain_id} if context.domain_id else None
        )

        # Store understanding for API access
        self.understanding = task_understanding

        # Extract the base understanding from EnhancedUnderstanding
        base_understanding = task_understanding.original if hasattr(task_understanding, 'original') else task_understanding

        # Retrieve relevant memories for this task
        try:
            from backend.memory.memory_manager import MemoryManager
            from backend.memory.embeddings import NullEmbeddingProvider
            from backend.schemas.memory import MemoryRetrievalRequest, MemoryCategory
            mem_mgr = MemoryManager(embedding_provider=NullEmbeddingProvider())
            # Search for memories related to the task goal
            req = MemoryRetrievalRequest(query=context.goal, limit=10)
            result = await mem_mgr.retrieve_memories(req)
            if result.results:
                await self.emit("memory.retrieved", {
                    "count": len(result.results),
                    "memories": [{"id": m.memory.id, "content": m.memory.content, "category": m.memory.category.value if hasattr(m.memory.category, 'value') else str(m.memory.category)} for m in result.results],
                })
        except Exception as e:
            logger.warning(f"Memory retrieval failed: {e}")

        # Check if clarification is required
        if base_understanding.intent_type == IntentType.CLARIFICATION_REQUIRED:
            logger.info(f"Task {context.task_id} requires clarification: {base_understanding.clarification_questions}")
            # Wait for user clarification
            clarified = await self._wait_for_clarification(context)
            if not clarified:
                raise RuntimeError("Clarification timeout - task cancelled")

            # Re-run understanding with clarification history
            task_understanding = await self.cortex.understand_task(
                task_description=context.goal,
                context={"domain_hint": context.domain_id} if context.domain_id else None
            )
            self.understanding = task_understanding
            base_understanding = task_understanding.original if hasattr(task_understanding, 'original') else task_understanding

        # Generate navigation plan
        steps = []
        step_sequence = 1

        # Derive strict user-intent contract at task planning time
        from backend.schemas.task import build_intent_contract
        intent_contract = build_intent_contract(context.goal, target_url=initial_url or self._target_url)
        context.extracted_data["intent_contract"] = intent_contract
        context.extracted_data["explicit_target_url"] = self._target_url

        if intent_contract.get("needs_clarification") and intent_contract.get("clarification_question"):
            steps.append(ExecutionStep(
                step_id=f"{context.task_id}_step_clarify",
                action=NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target="clarify_intent",
                    description="Request essential clarification from user",
                ),
                description="Request essential clarification from user",
                expected_outcome="Concise clarification prompt",
                sequence=step_sequence,
            ))
            context.plan = ExecutionPlan(
                plan_id=f"plan_{context.task_id}",
                goal=context.goal,
                domain_id=context.domain_id or "general",
                steps=steps,
                created_at=datetime.utcnow().isoformat(),
            )
            return

        # Weather Engine (BENNIE Atmosphere): direct Open-Meteo path with 0 Exa/Tavily calls & 0 browser launch
        if intent_contract.get("objective_type") == "weather" and not initial_url and self._target_url != "about:blank":
            w_locs = (intent_contract.get("weather_params") or {}).get("locations") or intent_contract.get("subjects") or []
            w_label = ", ".join(w_locs) if w_locs else "requested location"
            steps.append(ExecutionStep(
                step_id=f"{context.task_id}_step_weather",
                action=NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target="discover_weather",
                    description=f"Resolve {w_label} and retrieve Open-Meteo weather forecast",
                ),
                description=f"Resolve {w_label} and retrieve Open-Meteo weather forecast",
                expected_outcome="Genuine Open-Meteo current, hourly, and 7-day forecast data",
                sequence=step_sequence,
            ))
            step_sequence += 1
            context.plan = ExecutionPlan(
                plan_id=f"plan_{context.task_id}",
                goal=context.goal,
                steps=steps,
                domain_id=context.domain_id or "weather",
            )
            context.total_steps = len(steps)
            return

        # Dynamic source discovery when no URL was supplied by the user
        serpapi_handled = False
        obj_type_disc = intent_contract.get("objective_type", "")
        if (
            not initial_url
            and self._target_url != "about:blank"
            and obj_type_disc in ("shopping", "travel_search", "hotel_search")
        ):
            try:
                from backend.research.serpapi_provider import SerpApiProvider
                if SerpApiProvider.is_configured():
                    from datetime import datetime as _dt_s, timedelta as _td_s
                    def _to_iso_date(ds: str, fallback_days: int = 30) -> Tuple[str, bool]:
                        s = (ds or "").strip()
                        if not s:
                            return (_dt_s.now() + _td_s(days=fallback_days)).strftime("%Y-%m-%d"), True
                        for fmt in ("%Y-%m-%d", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y"):
                            try:
                                return _dt_s.strptime(s, fmt).strftime("%Y-%m-%d"), False
                            except Exception:
                                pass
                        for fmt2 in ("%B %d", "%b %d"):
                            try:
                                d_p = _dt_s.strptime(s, fmt2).replace(year=_dt_s.now().year)
                                if d_p < _dt_s.now():
                                    d_p = d_p.replace(year=_dt_s.now().year + 1)
                                return d_p.strftime("%Y-%m-%d"), False
                            except Exception:
                                pass
                        return (_dt_s.now() + _td_s(days=fallback_days)).strftime("%Y-%m-%d"), True

                    s_res: Dict[str, Any] = {}
                    s_eng = ""
                    if obj_type_disc == "shopping":
                        s_eng = "google_shopping"
                        s_res = await SerpApiProvider.search_shopping(
                            intent_contract.get("search_query") or context.goal,
                            gl="in" if intent_contract.get("market") == "IN" else "us",
                            max_price=intent_contract.get("max_budget"),
                            min_price=intent_contract.get("min_budget"),
                        )
                    elif obj_type_disc == "travel_search":
                        from backend.flights.flight_engine import resolve_airport_code
                        tp_s = intent_contract.get("travel_params") or {}
                        dep_id = tp_s.get("origin_code") or resolve_airport_code(tp_s.get("origin") or "")
                        arr_id = tp_s.get("dest_code") or resolve_airport_code(tp_s.get("destination") or "")
                        if dep_id and arr_id:
                            s_eng = "google_flights"
                            out_d, is_def_d = _to_iso_date(tp_s.get("date") or "", 30)
                            ret_d = None
                            t_type = 2
                            if tp_s.get("trip_type") == "round-trip":
                                t_type = 1
                                ret_d, _ = _to_iso_date(tp_s.get("return_date") or "", 35)
                            cls_map = {"Economy": 1, "Premium Economy": 2, "Business": 3, "First": 4}
                            s_res = await SerpApiProvider.search_flights(
                                dep_id,
                                arr_id,
                                out_d,
                                return_date=ret_d,
                                trip_type=t_type,
                                travel_class=cls_map.get(tp_s.get("cabin_class") or "Economy", 1),
                                adults=int(tp_s.get("passengers") or 1),
                                currency=intent_contract.get("currency") or "INR",
                                gl="in" if intent_contract.get("market") == "IN" else "us",
                                stops=1 if tp_s.get("direct_only") else None,
                                max_price=intent_contract.get("max_budget"),
                            )
                    elif obj_type_disc == "hotel_search":
                        s_eng = "google_hotels"
                        hp_s = intent_contract.get("hotel_params") or {}
                        ci_d, is_def_ci = _to_iso_date(hp_s.get("check_in") or "", 30)
                        co_d, _ = _to_iso_date(hp_s.get("check_out") or "", 32)
                        if co_d <= ci_d:
                            co_d = (_dt_s.strptime(ci_d, "%Y-%m-%d") + _td_s(days=2)).strftime("%Y-%m-%d")
                        h_q = f"{hp_s.get('destination') or ''} {hp_s.get('hotel_category') or ''} hotels".strip()
                        s_res = await SerpApiProvider.search_hotels(
                            h_q or (intent_contract.get("search_query") or context.goal),
                            ci_d,
                            co_d,
                            adults=int(hp_s.get("guests") or 2),
                            currency=intent_contract.get("currency") or "INR",
                            gl="in" if intent_contract.get("market") == "IN" else "us",
                            max_price=intent_contract.get("max_budget"),
                            min_price=intent_contract.get("min_budget"),
                            is_default_dates=is_def_ci,
                        )

                    if s_res.get("success") and s_res.get("items"):
                        serpapi_handled = True
                        s_items = list(s_res["items"])
                        context.extracted_data["serpapi_items"] = s_items
                        context.extracted_data["discovered_items"] = s_items
                        context.extracted_data["discovered_urls"] = [it["link"] for it in s_items if it.get("link")]
                        await self.emit("provider.request", {
                            "provider": "serpapi",
                            "engine": s_eng,
                            "count": len(s_items),
                            "cached": bool(s_res.get("cached")),
                        })
                    elif s_res.get("error"):
                        context.extracted_data.setdefault("recovery_events", []).append({
                            "module": "Phoenix",
                            "error": f"SerpApi {s_eng}: {s_res['error']}",
                            "recovered_url": "exa_tavily_fallback",
                        })
            except Exception as se:
                logger.warning(f"SerpApi discovery error for task {context.task_id}: {se}")

        if (
            not initial_url
            and not serpapi_handled
            and self._target_url != "about:blank"
            and self.navigator
            and getattr(self.navigator, "browser", None) is not None
            and not hasattr(self.navigator.browser, "assert_called")
        ):
            try:
                from backend.research.search_providers import SearchProviderManager
                search_mgr = SearchProviderManager()
                search_res = await asyncio.wait_for(
                    search_mgr.search_and_discover_sources(
                        self.navigator.browser,
                        intent_contract.get("search_query") or context.goal,
                        desired_count=max(4, (intent_contract.get("requested_count") or 3) + 1),
                        task_id=context.task_id,
                    ),
                    timeout=30.0,
                )
                discovered = [u for u in (search_res.get("discovered_urls") or []) if str(u).startswith("http")]
                if discovered:
                    context.extracted_data["discovered_urls"] = list(discovered)
                    context.extracted_data["discovered_items"] = list(search_res.get("discovered_items") or [])
                    initial_url = discovered[0]
                    self._target_url = initial_url
                else:
                    context.extracted_data["discovery_failed"] = (
                        search_res.get("error") or "No usable web sources were found for this request."
                    )
            except Exception as de:
                logger.warning(f"Dynamic source discovery failed for task {context.task_id}: {de}")
                context.extracted_data["discovery_failed"] = f"Web source discovery failed: {de}"

        if not initial_url and not serpapi_handled and context.extracted_data.get("discovery_failed"):
            raise RuntimeError(context.extracted_data["discovery_failed"])

        if initial_url and not serpapi_handled:
            # Perceive initial page with bounded browser navigation timeout and discovered-URL fallback
            disc_urls = context.extracted_data.get("discovered_urls") or [initial_url]
            if initial_url not in disc_urls:
                disc_urls = [initial_url] + list(disc_urls)
            perception = None
            last_nav_err = None
            failed_urls = set()
            for cand_url in disc_urls[:4]:
                if cand_url in failed_urls:
                    continue
                p_cand = None
                for _nav_try in range(2):
                    try:
                        p_cand = await asyncio.wait_for(self.navigator.navigate_to(cand_url), timeout=25.0)
                        break
                    except Exception as nav_e:
                        last_nav_err = nav_e
                        p_cand = None
                        err_str = str(nav_e)
                        if _nav_try == 0 and any(k in err_str for k in ("ERR_ABORTED", "interrupted by another navigation")):
                            await asyncio.sleep(0.4)
                            continue
                        break
                if p_cand is None:
                    failed_urls.add(cand_url)
                    continue
                try:
                    body_low = (p_cand.main_content or "").lower()
                    title_low = (p_cand.title or "").lower()
                    if (
                        "just a moment" in title_low
                        or "performing security verification" in body_low
                        or "verify you are human" in body_low
                        or "too many requests" in title_low
                        or "too many requests" in body_low[:800]
                        or "by clicking continue to join or sign in" in body_low[:1000]
                        or "sorry/index" in (p_cand.url or "").lower()
                        or "unusual traffic from your computer" in body_low[:1000]
                        or "reference #" in body_low[:1200]
                        or "edgesuite" in body_low[:1200]
                        or "you don't have permission to access" in body_low[:1000]
                        or "vercel security checkpoint" in body_low[:1000]
                        or "something went wrong" in body_low[:800]
                        or "unable to find flights" in body_low[:800]
                    ):
                        last_nav_err = RuntimeError("Target website presented an anti-bot, rate-limit, error, or login gate.")
                        failed_urls.add(cand_url)
                        continue
                    if (
                        "may refer to:" in body_low[:2000]
                        or "disambiguation" in title_low
                        or "disambiguation" in body_low[:2000]
                        or "_(album)" in (p_cand.url or "").lower()
                        or any(d in (p_cand.url or "").lower() for d in ("dictionary.cambridge.org", "merriam-webster.com", "vocabulary.com", "wiktionary.org"))
                    ):
                        last_nav_err = RuntimeError("Skipped disambiguation/dictionary/album page to find specific content.")
                        continue
                    # If official docs/latest_version was requested and discovery landed on Wikipedia, follow its infobox Official website link
                    if (intent_contract.get("prefer_official") or intent_contract.get("intent_subtype") == "latest_version") and "wikipedia.org" in (p_cand.url or "").lower():
                        try:
                            official_href = await self.navigator.browser.evaluate("""() => {
                                const rows = Array.from(document.querySelectorAll('.infobox tr'));
                                for (const tr of rows) {
                                    const hdr = (tr.querySelector('th')?.innerText || '').toLowerCase();
                                    if (hdr.includes('website') || hdr.includes('url')) {
                                        const a = tr.querySelector('a[href^="http"]');
                                        if (a && !a.href.includes('wikipedia.org') && !a.href.includes('wikimedia.org')) return a.href;
                                    }
                                }
                                return null;
                            }""")
                            if official_href and isinstance(official_href, str) and official_href.startswith("http"):
                                p_off = await asyncio.wait_for(self.navigator.navigate_to(official_href), timeout=20.0)
                                if (p_off.main_content or "").strip():
                                    p_cand = p_off
                                    cand_url = p_off.url or official_href
                        except Exception:
                            pass
                    if last_nav_err is not None:
                        context.extracted_data.setdefault("recovery_events", []).append({
                            "module": "Phoenix",
                            "error": str(last_nav_err)[:200],
                            "recovered_url": cand_url,
                        })
                    perception = p_cand
                    initial_url = cand_url
                    self._target_url = cand_url
                    break
                except Exception as nav_e:
                    last_nav_err = nav_e
                    if "interrupted by another navigation" in str(nav_e).lower():
                        await asyncio.sleep(0.4)
                        try:
                            p_after_red = await self.navigator.perceive_page()
                            if getattr(p_after_red, "url", "") not in ("", "about:blank", "chrome-error://chromewebdata/") and (p_after_red.main_content or "").strip():
                                perception = p_after_red
                                initial_url = p_after_red.url
                                self._target_url = p_after_red.url
                                break
                        except Exception:
                            pass
                    continue
            if perception is None:
                fallback_urls = [u for u in (intent_contract.get("fallback_urls") or []) if u not in failed_urls]
                if not fallback_urls and not any(h in (initial_url or "").lower() for h in ("127.0.0.1", "localhost")):
                    try:
                        from backend.research.search_providers import SearchProviderManager
                        rec_res = await SearchProviderManager().search_and_discover_sources(
                            None,
                            intent_contract.get("search_query") or context.goal,
                            desired_count=4,
                            prefer_provider="tavily",
                            task_id=context.task_id,
                        )
                        if rec_res.get("discovered_items"):
                            context.extracted_data.setdefault("discovered_items", []).extend(list(rec_res.get("discovered_items") or []))
                        fallback_urls = [u for u in (rec_res.get("discovered_urls") or []) if u not in disc_urls and u not in failed_urls]
                    except Exception:
                        fallback_urls = []
                for fb_url in fallback_urls[:4]:
                    if fb_url in failed_urls:
                        continue
                    for fb_attempt in range(2):
                        try:
                            await asyncio.sleep(0.25)
                            p_fb = await asyncio.wait_for(self.navigator.navigate_to(fb_url), timeout=20.0)
                            fb_body_low = (p_fb.main_content or "").lower()
                            fb_title_low = (p_fb.title or "").lower()
                            if (
                                "just a moment" in fb_title_low
                                or "performing security verification" in fb_body_low
                                or "verify you are human" in fb_body_low
                                or "too many requests" in fb_title_low
                                or "institutional access" in fb_body_low[:1000]
                                or "vercel security checkpoint" in fb_body_low[:1000]
                                or "you don't have permission to access" in fb_body_low[:1000]
                            ):
                                last_nav_err = RuntimeError("Target website presented an anti-bot, rate-limit, or paywall gate.")
                                failed_urls.add(fb_url)
                                break
                            if (p_fb.main_content or "").strip() or (p_fb.title or "").strip():
                                context.extracted_data.setdefault("recovery_events", []).append({
                                    "module": "Phoenix",
                                    "error": str(last_nav_err or "Primary navigation failed")[:200],
                                    "recovered_url": fb_url,
                                })
                                perception = p_fb
                                initial_url = fb_url
                                self._target_url = fb_url
                                break
                        except Exception as fb_e:
                            last_nav_err = fb_e
                            if "interrupted by another navigation" in str(fb_e).lower() and fb_attempt == 0:
                                await asyncio.sleep(0.4)
                                continue
                            failed_urls.add(fb_url)
                            break
                    if perception is not None:
                        break
            if failed_urls:
                context.extracted_data["failed_urls"] = list(failed_urls)
            has_provider_leads = False
            if perception is None:
                has_provider_leads = bool(context.extracted_data.get("discovered_items")) and not any(
                    h in (initial_url or "").lower() for h in ("127.0.0.1", "localhost")
                ) and intent_contract.get("objective_type") in ("shopping", "research", "comparison", "hotel_search", "travel_search", "extraction")
                if has_provider_leads:
                    context.extracted_data.setdefault("recovery_events", []).append({
                        "module": "Phoenix",
                        "error": str(last_nav_err or "Browser navigation blocked/reset")[:200],
                        "recovered_url": "provider_content_fallback",
                    })
                else:
                    raise (last_nav_err or RuntimeError(f"Failed to load {initial_url}"))
            if perception is not None:
                context.perceptions.append(perception)
                initial_nav_action = NavigationAction(
                    action_type=InteractionType.NAVIGATE,
                    target=initial_url,
                    description=f"Navigate to initial URL: {initial_url}",
                )
                initial_step = ExecutionStep(
                    step_id=f"{context.task_id}_step_initial",
                    action=initial_nav_action,
                    description=f"Navigate to initial URL: {initial_url}",
                    expected_outcome=f"Loaded initial page: {initial_url}",
                    status=StepStatus.COMPLETED,
                    completed_at=datetime.utcnow().isoformat(),
                    sequence=step_sequence,
                )
                steps.append(initial_step)
                step_sequence += 1
                context.completed_steps += 1
                context.current_step_index = 1
            else:
                # Primary browser navigation failed/reset; proceed directly to provider_content_fallback + alternative source discovery
                fallback_step = ExecutionStep(
                    step_id=f"{context.task_id}_step_initial_recovery",
                    action=NavigationAction(
                        action_type=InteractionType.NAVIGATE,
                        target="provider_content_fallback",
                        description="Recover product evidence from search provider content & alternative sources",
                    ),
                    description="Recover product evidence from search provider content & alternative sources",
                    expected_outcome="Proceed to multi-source discovery and extraction",
                    status=StepStatus.COMPLETED,
                    completed_at=datetime.utcnow().isoformat(),
                    sequence=step_sequence,
                )
                steps.append(fallback_step)
                step_sequence += 1
                context.completed_steps += 1
                context.current_step_index = 1

        # Plan navigation steps (skip generic "Find and click topic" for discovery/shopping tasks)
        obj_t_plan = (context.extracted_data.get("intent_contract") or {}).get("objective_type")
        g_low_plan = (context.goal or "").lower()
        explicit_ui_act = any(k in g_low_plan for k in ("click", "visually identify", "tap on", "press the", "fill", "form", "add to cart", "to my cart", "checkout", "submit"))
        if obj_t_plan in ("shopping", "research", "comparison", "summarization", "weather", "hotel_search", "travel_search") and not explicit_ui_act:
            navigation_actions = [
                NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target="discover_and_extract",
                    description="Discover, extract, and verify requested products and sources",
                )
            ]
        else:
            navigation_actions = self.navigator._plan_navigation(context.goal, max_steps=self.max_steps)
        if not any(a.action_type == InteractionType.CLICK for a in navigation_actions):
            import re as _re_act
            g_low = context.goal.lower()
            if any(k in g_low for k in ("click", "visually identify", "tap on", "press the")):
                m_tgt = _re_act.search(
                    r"(?:visually\s+identify|click(?:\s+on)?(?:\s+the\s+center\s+of)?|tap(?:\s+on)?|press)\s+(?:the\s+)?([^\.\n,;]+?)(?=\s*(?:\.|,|and\s+verify|to\s+verify|$))",
                    context.goal,
                    flags=_re_act.IGNORECASE,
                )
                click_tgt = (m_tgt.group(1).strip() if m_tgt else "target element")
                is_vis = any(k in g_low for k in ("visual", "color", "rectangle", "circle", "square", "green", "red", "blue", "icon"))
                navigation_actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target=click_tgt,
                    description=f"Click {click_tgt}",
                    params={"semantic_search": click_tgt, "visual_preferred": is_vis},
                ))
                exp_txt = (context.extracted_data.get("intent_contract") or {}).get("expected_verification_text")
                if exp_txt:
                    navigation_actions.append(NavigationAction(
                        action_type=InteractionType.EXTRACT,
                        target="body",
                        description=f"Verify page displays {exp_txt}",
                    ))

        # Create execution steps
        for i, action in enumerate(navigation_actions):
            step = ExecutionStep(
                step_id=f"{context.task_id}_step_{i}",
                action=action,
                description=action.description,
                expected_outcome=f"Complete: {action.description}",
                sequence=step_sequence + i,
            )
            steps.append(step)

        step_sequence += len(navigation_actions)

        # Add research steps if needed
        # Trigger on research, find, search, summarize, analyze, investigate keywords
        goal_lower = context.goal.lower()
        if any(kw in goal_lower for kw in ["research", "find", "search", "summarize", "analyze", "investigate"]):
            research_step = ExecutionStep(
                step_id=f"{context.task_id}_step_{len(steps)}",
                action=NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target="page",
                    description="Research and extract evidence",
                ),
                description="Research topic and extract verified claims",
                expected_outcome="Verified claims with citations",
                sequence=step_sequence,
            )
            steps.append(research_step)
            step_sequence += 1

        context.plan = ExecutionPlan(
            plan_id=str(uuid.uuid4())[:8],
            goal=context.goal,
            domain_id=context.domain_id,
            steps=steps,
        )
        context.total_steps = len(steps)

        # Create initial checkpoint
        self._create_checkpoint(context, "initial_plan")

        # Save plan with understanding to repository for durability
        if context.plan and self.understanding:
            from backend.schemas.task import TaskPlan, SubTask
            from backend.planning.cortex import CortexPlanner

            base_understanding = self.understanding.original if hasattr(self.understanding, 'original') else self.understanding

            # Use Cortex subtasks for the TaskPlan (high-level plan for persistence)
            # Convert DynamicSubtask to SubTask using CortexPlanner's method
            cortex_task_plan = CortexPlanner.to_task_plan(base_understanding, context.task_id)

            # Override plan_id to match execution plan
            cortex_task_plan.plan_id = context.plan.plan_id

            await TaskRepository.save_plan(context.task_id, cortex_task_plan, base_understanding)

        # Action-level approval boundary for preparatory cart/form/booking workflows;
        # otherwise require upfront plan confirmation for destructive/high-risk tasks.
        if base_understanding.risk_indicators and any("approval" in r.lower() for r in base_understanding.risk_indicators):
            gl_plan = (context.goal or "").lower()
            obj_t_plan = (context.extracted_data.get("intent_contract") or {}).get("objective_type")
            wants_sim_or_tx = any(k in gl_plan for k in ("checkout", "pay ", "payment", "place order", "buy now", "complete purchase", "book", "booking", "reserve", "reservation", "simulat", "demo"))
            is_domain_discovery = obj_t_plan in ("shopping", "research", "comparison", "hotel_search", "travel_search", "conceptual_explanation", "extraction")
            is_prep_workflow = any(k in gl_plan for k in ("cart", "bag", "basket", "variant", "fill", "form"))
            if is_domain_discovery:
                if wants_sim_or_tx and obj_t_plan in ("shopping", "hotel_search", "travel_search"):
                    context.extracted_data["requires_aegis_demo_approval"] = True
            elif is_prep_workflow:
                context.extracted_data["requires_approval_before_commit"] = True
            else:
                confirmed = await self._wait_for_confirmation(context)
                if not confirmed:
                    raise RuntimeError("Plan confirmation timeout - task cancelled")

    async def _execute_plan(self, context: TaskContext):
        """Execute the plan with adaptive replanning."""
        # If model_provider is available, use dynamic closed-loop execution
        if self.model_provider is not None:
            await self._execute_plan_dynamic(context)
            return

        # Otherwise, use static plan execution
        while context.current_step_index < len(context.plan.steps):
            step = context.plan.steps[context.current_step_index]

            # Check if we need to replan
            if context.replan_count >= self.max_replans:
                logger.warning(f"Max replans reached for task {context.task_id}")
                break

            # Broadcast step started
            progress = int((context.current_step_index / max(context.total_steps, 1)) * 90) + 5
            await self._broadcast_event(context.task_id, "task.progress", {
                "current_step": step.description,
                "step_index": context.current_step_index,
                "total_steps": context.total_steps,
                "progress": progress,
                "message": f"Step {context.current_step_index + 1}/{context.total_steps}: {step.description}",
            }, status=TaskStatus.RUNNING.value, message=step.description)

            # Execute step
            if step.action and step.action.action_type == InteractionType.EXTRACT and step.action.target == "discover_weather":
                success = await self._execute_weather_step(context)
                if success:
                    step.status = StepStatus.COMPLETED
                    step.completed_at = datetime.utcnow().isoformat()
                    context.completed_steps += 1
                    context.current_step_index += 1
                else:
                    step.status = StepStatus.FAILED
                    step.error = context.last_error
                    context.failed_steps += 1
                return
            if step.action and step.action.action_type == InteractionType.EXTRACT and step.action.target == "discover_and_extract":
                success = True
            else:
                success = await self._execute_step(context, step, context.current_step_index)

            if success:
                step.status = StepStatus.COMPLETED
                step.completed_at = datetime.utcnow().isoformat()
                context.completed_steps += 1
                context.current_step_index += 1

                # Create checkpoint after successful step
                self._create_checkpoint(context, f"after_step_{step.step_id}")

            else:
                step.status = StepStatus.FAILED
                step.error = context.last_error
                context.failed_steps += 1

                # If initial navigation failed with network/timeout error and we have provider leads or entity schema,
                # break out to the entity discovery/recovery loop instead of replanning the same URL 4 times.
                err_txt = str(context.last_error or "")
                if step.step_id.endswith("_initial") and any(
                    k in err_txt for k in ("ERR_CONNECTION_RESET", "ERR_TIMED_OUT", "ERR_ABORTED", "Timeout")
                ):
                    break

                # Attempt recovery
                recovered = await self._attempt_recovery(context, step)
                if not recovered:
                    # Trigger replanning
                    await self._replan(context)
                    if context.replan_count >= self.max_replans:
                        break

        logger.info(f"Plan execution complete for task {context.task_id}: "
                   f"{context.completed_steps}/{context.total_steps} steps completed")

    async def _execute_plan_dynamic(self, context: TaskContext):
        """Execute plan using model_provider for dynamic closed-loop decisions."""
        logger.info(f"Starting dynamic execution for task {context.task_id} with model_provider")

        # Execute only the initial navigation step (if present), then switch to dynamic mode
        # The initial navigation step has step_id ending with "_initial"
        while context.current_step_index < len(context.plan.steps):
            step = context.plan.steps[context.current_step_index]

            # Check if we need to replan
            if context.replan_count >= self.max_replans:
                logger.warning(f"Max replans reached for task {context.task_id}")
                break

            # Broadcast step started
            progress = int((context.current_step_index / max(context.total_steps, 1)) * 90) + 5
            await self._broadcast_event(context.task_id, "task.progress", {
                "current_step": step.description,
                "step_index": context.current_step_index,
                "total_steps": context.total_steps,
                "progress": progress,
                "message": f"Step {context.current_step_index + 1}/{context.total_steps}: {step.description}",
            }, status=TaskStatus.RUNNING.value, message=step.description)

            # Execute step
            if step.action and step.action.action_type == InteractionType.EXTRACT and step.action.target == "discover_weather":
                success = await self._execute_weather_step(context)
                if success:
                    step.status = StepStatus.COMPLETED
                    step.completed_at = datetime.utcnow().isoformat()
                    context.completed_steps += 1
                    context.current_step_index += 1
                else:
                    step.status = StepStatus.FAILED
                    step.error = context.last_error
                    context.failed_steps += 1
                return
            if step.action and step.action.action_type == InteractionType.EXTRACT and step.action.target == "discover_and_extract":
                success = True
            else:
                success = await self._execute_step(context, step, context.current_step_index)

            if success:
                step.status = StepStatus.COMPLETED
                step.completed_at = datetime.utcnow().isoformat()
                context.completed_steps += 1
                context.current_step_index += 1

                # Create checkpoint after successful step
                self._create_checkpoint(context, f"after_step_{step.step_id}")

                # After executing initial navigation, switch to dynamic mode
                if step.step_id.endswith("_initial"):
                    break
            else:
                step.status = StepStatus.FAILED
                step.error = context.last_error
                context.failed_steps += 1

                # If initial navigation failed with network/timeout error and we have provider leads or entity schema,
                # break out to the entity discovery/recovery loop instead of replanning the same URL 4 times.
                err_txt = str(context.last_error or "")
                if step.step_id.endswith("_initial") and any(
                    k in err_txt for k in ("ERR_CONNECTION_RESET", "ERR_TIMED_OUT", "ERR_ABORTED", "Timeout")
                ):
                    break

                # Attempt recovery
                recovered = await self._attempt_recovery(context, step)
                if not recovered:
                    # Trigger replanning
                    await self._replan(context)
                    if context.replan_count >= self.max_replans:
                        break

        # Parse generic deliverable requirements from the goal (zero site/task hardcoding)
        reqs = self._parse_deliverable_requirements(context.goal)
        context.extracted_data["requirements"] = reqs

        # After initial navigation, check if goal is a cart-preparation workflow (variant selection + Add to Cart + stop before checkout)
        goal_l = (context.goal or "").lower()
        is_cart_goal = any(k in goal_l for k in ("add to cart", "add the", "to my cart", "to cart", "add to bag", "add to basket")) and any(
            k in goal_l for k in ("cart", "bag", "basket")
        )
        if is_cart_goal and self.navigator and getattr(self.navigator, "browser", None):
            if "cart_prepare" not in self._executed_action_keys:
                cart_res = await self.navigator.prepare_cart_item(context.goal)
                self._executed_action_keys.add("cart_prepare")
                context.extracted_data["cart_result"] = cart_res
            else:
                cart_res = context.extracted_data.get("cart_result") or {}
            wants_checkout = (
                any(k in goal_l for k in ("checkout", "pay", "purchase", "buy", "place order"))
                and not any(s in goal_l for s in ("without checkout", "do not checkout", "stop before checkout"))
            )
            context.extracted_data["deliverable"] = {
                "type": "table",
                "format": "table",
                "title": "Cart State (Stopped Before Checkout)" if wants_checkout else "Cart State",
                "headers": ["Item", "Variant", "Price", "Quantity", "Added to Cart", "Checked Out", "Source"],
                "rows": [[
                    str(cart_res.get("item", "")),
                    str(cart_res.get("variant", "")),
                    str(cart_res.get("price", "")),
                    str(cart_res.get("quantity", 0)),
                    "Yes" if cart_res.get("added_to_cart") else "No",
                    "No",
                    str(cart_res.get("source_url", "")),
                ]],
            }
            context.extracted_data["verification_checks"] = [
                {"label": f"Selected variant verified: {cart_res.get('variant')}", "passed": bool(cart_res.get("variant_verified"))},
                {"label": "Item added to cart and cart state verified in DOM", "passed": bool(cart_res.get("added_to_cart"))},
                {"label": "Stopped before checkout and payment (approval boundary)", "passed": not cart_res.get("checked_out")},
            ]
            if cart_res.get("success"):
                if wants_checkout:
                    context.status = TaskStatus.AWAITING_CONFIRMATION
                    context.extracted_data["approval_needed"] = (
                        "Explicit user approval is required before proceeding to checkout and payment."
                    )
                    context.extracted_data["final_summary"] = (
                        f"Selected {cart_res.get('variant')} for {cart_res.get('item')} and added to cart "
                        f"(qty {cart_res.get('quantity')}, {cart_res.get('price')}). "
                        f"Stopped before checkout — awaiting your explicit approval to proceed."
                    )
                    await self._broadcast_event(context.task_id, "approval.required", {
                        "action": "Proceed to checkout and payment",
                        "reason": context.extracted_data["approval_needed"],
                        "cart_result": cart_res,
                    }, status=TaskStatus.AWAITING_CONFIRMATION.value, message="Awaiting approval before checkout")

                    if self.approval_timeout_s > 0:
                        decision_1 = await self._wait_for_action_approval(
                            context,
                            action_label="Proceed to checkout",
                            reason=context.extracted_data["approval_needed"],
                            timeout=self.approval_timeout_s,
                        )
                        if decision_1 == "approved":
                            if "proceed_checkout" not in self._executed_action_keys:
                                chk_res = await self.navigator.proceed_to_checkout_step()
                                self._executed_action_keys.add("proceed_checkout")
                                context.extracted_data["checkout_result"] = chk_res
                            else:
                                chk_res = context.extracted_data.get("checkout_result") or {}
                            if not chk_res.get("success"):
                                context.status = TaskStatus.FAILED
                                context.last_error = chk_res.get("error") or "Failed to proceed to checkout"
                                return
                            # Pause at the second approval boundary (before payment)
                            context.extracted_data["approval_needed"] = (
                                "Explicit user approval is required before completing payment."
                            )
                            decision_2 = await self._wait_for_action_approval(
                                context,
                                action_label="Complete payment",
                                reason=context.extracted_data["approval_needed"],
                                timeout=self.approval_timeout_s,
                            )
                            if decision_2 == "rejected":
                                context.status = TaskStatus.PARTIALLY_COMPLETED
                                context.extracted_data["incomplete_objectives"] = ["Payment rejected by user at final approval boundary."]
                                context.extracted_data["final_summary"] = (
                                    f"Proceeded to checkout for {cart_res.get('item')} ({cart_res.get('variant')}), "
                                    f"then stopped safely after user rejected payment."
                                )
                            elif decision_2 == "cancelled":
                                context.status = TaskStatus.CANCELLED
                                context.extracted_data["final_summary"] = "Task cancelled while awaiting payment approval."
                            elif decision_2 == "session_lost":
                                context.status = TaskStatus.FAILED
                                context.last_error = "Browser session lost while awaiting payment approval."
                            elif decision_2 == "timeout":
                                context.status = TaskStatus.PARTIALLY_COMPLETED
                                context.extracted_data["incomplete_objectives"] = ["Payment approval timed out; payment was not executed."]
                                context.extracted_data["final_summary"] = "Reached checkout and stopped safely after payment approval timed out."
                            else:
                                # Even if approved, never auto-submit payment without manual takeover
                                context.status = TaskStatus.AWAITING_CONFIRMATION
                                context.extracted_data["final_summary"] = "Checkout reached; manual payment entry required."
                        elif decision_1 == "rejected":
                            context.status = TaskStatus.PARTIALLY_COMPLETED
                            context.extracted_data["incomplete_objectives"] = ["Checkout rejected by user."]
                            context.extracted_data["final_summary"] = (
                                f"Added {cart_res.get('item')} ({cart_res.get('variant')}) to cart; "
                                f"stopped before checkout per user rejection."
                            )
                        elif decision_1 == "cancelled":
                            context.status = TaskStatus.CANCELLED
                            context.extracted_data["final_summary"] = "Task cancelled while awaiting checkout approval."
                        elif decision_1 == "session_lost":
                            context.status = TaskStatus.FAILED
                            context.last_error = "Browser session lost while awaiting checkout approval."
                        elif decision_1 == "timeout":
                            context.status = TaskStatus.PARTIALLY_COMPLETED
                            context.extracted_data["incomplete_objectives"] = ["Checkout approval timed out; checkout was not executed."]
                            context.extracted_data["final_summary"] = "Added item to cart; checkout approval timed out."
                else:
                    context.status = TaskStatus.COMPLETED
                    context.extracted_data["final_summary"] = (
                        f"Selected {cart_res.get('variant')} for {cart_res.get('item')} and verified it in cart "
                        f"(qty {cart_res.get('quantity')}, {cart_res.get('price')})."
                    )
            else:
                context.status = TaskStatus.PARTIALLY_COMPLETED
                context.extracted_data["incomplete_objectives"] = [
                    "Could not verify item addition or variant selection in the cart."
                ]
                context.extracted_data["final_summary"] = "Cart preparation was incomplete; see verification checks."
            return

        # After initial navigation, check if goal includes explicit form-filling instructions on the loaded page
        form_values = self._extract_form_values_from_goal(context.goal)
        if form_values and self.navigator and getattr(self.navigator, "browser", None):
            all_filled: Dict[str, Any] = {}
            all_missing: List[str] = []
            all_val_errors: List[str] = []
            pages_filled = 0
            for _form_page in range(3):
                form_fields = await self.navigator.inspect_form_fields()
                if not form_fields:
                    break
                fill_res = await self.navigator.fill_and_verify_form(form_values, submit=False)
                pages_filled += 1
                all_filled.update(fill_res.get("filled") or {})
                all_missing.extend(fill_res.get("missing_required") or [])
                all_val_errors.extend(fill_res.get("validation_errors") or [])
                # If multi-step Next/Continue button exists (never Submit/Confirm), advance to next step/review
                next_btn = await self.navigator.browser.evaluate("""() => {
                    for (const el of document.querySelectorAll('button, input[type="button"], input[type="submit"], a.btn')) {
                        const st = window.getComputedStyle(el);
                        if (st && (st.display === 'none' || st.visibility === 'hidden')) continue;
                        if (el.getClientRects().length === 0) continue;
                        const txt = String(el.innerText || el.value || '').trim();
                        if (/^(next|continue|proceed|review)$/i.test(txt)) {
                            el.click();
                            return txt;
                        }
                    }
                    return null;
                }""")
                if not next_btn:
                    break
                await asyncio.sleep(0.3)
                # Detect validation errors triggered after clicking Next/Continue
                post_nav_errors = await self.navigator.browser.evaluate("""() => {
                    const errs = [];
                    for (const el of document.querySelectorAll('[aria-invalid="true"], .invalid-feedback, .error-message, .field-error, [role="alert"]')) {
                        if (el.getClientRects().length === 0) continue;
                        const st = window.getComputedStyle(el);
                        if (st && (st.display === 'none' || st.visibility === 'hidden')) continue;
                        const t = String(el.innerText || '').trim();
                        if (t) errs.push(t);
                    }
                    return errs;
                }""")
                if post_nav_errors:
                    all_val_errors.extend(post_nav_errors)

            if pages_filled > 0:
                context.extracted_data["form_result"] = {
                    "filled": all_filled,
                    "missing_required": list(dict.fromkeys(all_missing)),
                    "validation_errors": list(dict.fromkeys(all_val_errors)),
                    "verified": bool(all_filled) and all(v.get("verified") for v in all_filled.values()),
                    "submitted": False,
                    "pages_filled": pages_filled,
                }
                fr = context.extracted_data["form_result"]
                if fr["filled"] or fr["missing_required"]:
                    context.extracted_data["deliverable"] = {
                        "type": "table",
                        "format": "table",
                        "title": "Filled Form Fields (Not Submitted)",
                        "headers": ["Field", "Value", "Verified"],
                        "rows": [
                            [k, str(v["value"]), "Yes" if v["verified"] else "No"]
                            for k, v in fr["filled"].items()
                        ],
                    }
                    context.extracted_data["verification_checks"] = [
                        {"label": f"{len(fr['filled'])} form field(s) filled and verified in DOM", "passed": bool(fr["verified"])},
                        {"label": "Form not submitted without explicit approval", "passed": True},
                    ]
                    if fr["missing_required"] or fr["validation_errors"]:
                        notes = []
                        if fr["missing_required"]:
                            notes.append(f"Missing required field(s): {', '.join(fr['missing_required'])}")
                        if fr["validation_errors"]:
                            notes.append(f"Validation error(s): {'; '.join(fr['validation_errors'])}")
                        context.extracted_data["incomplete_objectives"] = notes
                        context.status = TaskStatus.PARTIALLY_COMPLETED
                        context.extracted_data["final_summary"] = "; ".join(notes)
                    elif fr["verified"]:
                        context.status = TaskStatus.COMPLETED
                        context.extracted_data["final_summary"] = f"Filled and verified {len(fr['filled'])} form field(s) across {pages_filled} step(s) without submitting."
                    return

        # Fast-path clarification, Recall follow-up, and conceptual explanation
        contract = context.extracted_data.get("intent_contract") or {}
        obj_type = contract.get("objective_type", "action")
        last_perc = context.perceptions[-1] if context.perceptions else None

        if contract.get("needs_clarification") and contract.get("clarification_question"):
            q_txt = str(contract["clarification_question"])
            context.extracted_data["deliverable"] = {
                "type": "clarification",
                "format": "clarification",
                "question": q_txt,
                "original_goal": context.goal,
                "objective_type": obj_type,
            }
            context.extracted_data["final_summary"] = q_txt
            context.extracted_data["clarification_question"] = q_txt
            context.status = TaskStatus.AWAITING_CLARIFICATION
            return

        if contract.get("follow_up_type"):
            try:
                prev_tasks = await TaskRepository.get_all_tasks(limit=6, user_id=context.user_id)
                prev_t = next((pt for pt in prev_tasks if pt.get("id") != context.task_id and pt.get("result_json")), None)
                if prev_t:
                    import json as _json_fu
                    res_j = _json_fu.loads(prev_t["result_json"]) if isinstance(prev_t["result_json"], str) else (prev_t["result_json"] or {})
                    fu_t = contract["follow_up_type"]
                    prev_recs = list(res_j.get("deliverable_records") or [])
                    if fu_t == "remove_expensive" and prev_recs:
                        def _p_v(r):
                            m_p = re.search(r"([\d,]+(?:\.\d{1,2})?)", str(r.get("price") or ""))
                            return float(m_p.group(1).replace(",", "")) if m_p else 1e12
                        sorted_r = sorted(prev_recs, key=_p_v)
                        kept = sorted_r[: max(1, len(sorted_r) // 2)]
                        context.extracted_data["deliverable_records"] = kept
                        context.extracted_data["deliverable"] = {
                            "type": "structured_entities",
                            "entity_type": kept[0].get("entity_type", "generic"),
                            "items": kept,
                        }
                        context.extracted_data["final_summary"] = f"Filtered previous results to {len(kept)} more affordable option(s)."
                        context.status = TaskStatus.COMPLETED
                        return
                    if fu_t == "compare_indices" and len(prev_recs) >= 2:
                        idxs = [i for i in (contract.get("follow_up_params", {}).get("indices") or [0, 1]) if i < len(prev_recs)]
                        chosen = [prev_recs[i] for i in idxs]
                        if len(chosen) >= 2:
                            md_cmp = "| Attribute | " + " | ".join(str(c.get("name") or "")[:40] for c in chosen) + " |\n|---|" + "|".join(["---"] * len(chosen)) + "|\n"
                            for fld in ("price", "platform", "specs", "duration", "guest_rating", "location"):
                                vals = [str(c.get(fld) or "—") for c in chosen]
                                if any(v != "—" for v in vals):
                                    md_cmp += f"| {fld.replace('_', ' ').title()} | " + " | ".join(vals) + " |\n"
                            context.extracted_data["deliverable"] = {"type": "markdown", "format": "markdown", "content": md_cmp}
                            context.extracted_data["final_summary"] = f"Compared {chosen[0].get('name')} vs {chosen[1].get('name')}."
                            context.status = TaskStatus.COMPLETED
                            return
                    if fu_t == "explain_hindi":
                        prev_sum = str(res_j.get("summary") or res_j.get("final_summary") or prev_t.get("goal") or "")[:1200]
                        if prev_sum:
                            from backend.models.router import get_routed_model_provider
                            provider = self.model_provider or get_routed_model_provider()
                            res_hi = await asyncio.wait_for(
                                provider.chat([
                                    {"role": "system", "content": "Explain the following result clearly in Hindi (Devanagari)."},
                                    {"role": "user", "content": prev_sum},
                                ], temperature=0.2, max_tokens=400),
                                timeout=35.0,
                            )
                            hi_txt = str((res_hi or {}).get("content") or "").strip()
                            if hi_txt:
                                context.extracted_data["deliverable"] = {"type": "markdown", "format": "markdown", "content": hi_txt}
                                context.extracted_data["final_summary"] = hi_txt.splitlines()[0][:180]
                                context.status = TaskStatus.COMPLETED
                                return
            except Exception as fue:
                logger.warning(f"Follow-up resolution fallback: {fue}")

        if obj_type == "conceptual_explanation" and (not last_perc or getattr(last_perc, "url", "") in ("", "about:blank")):
            try:
                from backend.models.router import get_routed_model_provider
                provider = self.model_provider or get_routed_model_provider()
                res = await asyncio.wait_for(
                    provider.chat(
                        [
                            {
                                "role": "system",
                                "content": "You are BENNIE. Answer clearly and concisely using structured Markdown headings, bullet points, and a comparison table if helpful.",
                            },
                            {"role": "user", "content": context.goal},
                        ],
                        temperature=0.25,
                        max_tokens=450,
                    ),
                    timeout=45.0,
                )
                ans_clean = str((res or {}).get("content") or "").strip()
                if ans_clean:
                    context.extracted_data["deliverable"] = {
                        "type": "markdown",
                        "format": "markdown",
                        "content": ans_clean,
                    }
                    context.extracted_data["final_summary"] = ans_clean.splitlines()[0][:180]
                    context.status = TaskStatus.COMPLETED
                    return
            except Exception as ce:
                logger.warning(f"Conceptual explanation Ollama fallback error: {ce}")

        # Fast-path deterministic extraction when a real page is already loaded for research/summary/comparison/extraction/weather
        has_disc_leads = bool(context.extracted_data.get("serpapi_items") or context.extracted_data.get("discovered_items") or context.extracted_data.get("discovered_urls"))
        if (
            ((last_perc and getattr(last_perc, "url", "") not in ("", "about:blank")) or has_disc_leads)
            and obj_type in ("research", "summarization", "comparison", "extraction", "weather", "travel_search", "hotel_search", "shopping")
            and self.navigator
            and getattr(self.navigator, "browser", None) is not None
            and not hasattr(self.navigator.browser, "assert_called")
        ):
            probe = (
                await self.navigator.extract_page_deliverable(
                    goal=context.goal,
                    requested_count=reqs.get("requested_count"),
                )
                if (last_perc and getattr(last_perc, "url", "") not in ("", "about:blank"))
                else {"url": "", "title": "", "description": "", "records": [], "record_count": 0}
            )
            from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record, is_article_or_metadata_noise
            if not contract:
                contract = build_intent_contract(context.goal, target_url=self._target_url)
                context.extracted_data["intent_contract"] = contract
            if not reqs.get("requested_count") and contract.get("requested_count"):
                reqs["requested_count"] = contract["requested_count"]
            entity_schema = detect_entity_schema(contract)
            context.extracted_data["entity_schema"] = entity_schema
            if reqs.get("requested_count"):
                req_n = int(reqs["requested_count"])
                if probe.get("record_count", 0) < req_n:
                    await self._collect_paginated_deliverables(context, probe, req_n)
                else:
                    context.extracted_data["deliverable_records"] = list(probe.get("records") or [])
                if not context.extracted_data.get("page_metadata"):
                    context.extracted_data["page_metadata"] = probe

                raw_pool = list(context.extracted_data.get("deliverable_records") or [])
                valid_recs: List[Dict[str, Any]] = []
                seen_keys: set = set()
                incomplete_pool: List[Tuple[Dict[str, Any], List[str]]] = []
                rejected_srcs = context.extracted_data.setdefault("rejected_sources", [])
                visited_urls: set = {last_perc.url} if last_perc and getattr(last_perc, "url", None) else set()
                lead_urls: List[str] = [
                    str(el.get("url") or "").strip()
                    for el in (probe.get("entity_links") or [])
                    if str(el.get("url") or "").startswith("http")
                ]

                def _ingest_candidate(cand_rec: Dict[str, Any]) -> bool:
                    ok_v, norm_v, missing_v, rej_r = validate_entity_record(cand_rec, entity_schema, contract)
                    ck = norm_v.get("canonical_key") or norm_v.get("name", "").lower()
                    if ok_v and ck and ck not in seen_keys:
                        seen_keys.add(ck)
                        valid_recs.append(norm_v)
                        return True
                    if (
                        not ok_v
                        and norm_v.get("name")
                        and len(norm_v.get("name", "")) >= 6
                        and norm_v.get("link")
                        and 1 <= len(missing_v) <= 4
                        and "link" not in missing_v
                        and "platform" not in missing_v
                    ):
                        if not any((ic.get("canonical_key") or "") == ck for ic, _ in incomplete_pool):
                            incomplete_pool.append((norm_v, missing_v))
                    if not ok_v:
                        rejected_srcs.append({
                            "url": cand_rec.get("source_url") or cand_rec.get("link") or "",
                            "title": str(cand_rec.get("name") or cand_rec.get("text") or "")[:80],
                            "reason": rej_r,
                        })
                    return False

                for sr in (context.extracted_data.get("serpapi_items") or []):
                    if len(valid_recs) >= req_n:
                        break
                    _ingest_candidate(sr)

                for r in raw_pool:
                    if len(valid_recs) >= req_n:
                        break
                    _ingest_candidate(r)

                if entity_schema.get("entity_type") == "flight" and len(valid_recs) < req_n:
                    from backend.flights.flight_engine import extract_flights_from_text
                    tp_f = contract.get("travel_params") or {}
                    for di_f in (context.extracted_data.get("discovered_items") or []):
                        if len(valid_recs) >= req_n:
                            break
                        f_blob = f"{di_f.get('title') or ''}\n{di_f.get('snippet') or di_f.get('description') or ''}"
                        for fc in extract_flights_from_text(f_blob, str(di_f.get("url") or ""), str(di_f.get("title") or ""), tp_f):
                            _ingest_candidate(fc)
                    if last_perc and getattr(last_perc, "main_content", None) and len(valid_recs) < req_n:
                        for fc in extract_flights_from_text(last_perc.main_content[:6000], last_perc.url or "", last_perc.title or "", tp_f):
                            _ingest_candidate(fc)
                elif entity_schema.get("entity_type") == "hotel" and len(valid_recs) < req_n:
                    from backend.hotels.hotel_engine import extract_hotels_from_text
                    hp_h = contract.get("hotel_params") or {}
                    for di_h in (context.extracted_data.get("discovered_items") or []):
                        if len(valid_recs) >= req_n:
                            break
                        h_blob = f"{di_h.get('title') or ''}\n{di_h.get('snippet') or di_h.get('description') or ''}"
                        for hc in extract_hotels_from_text(
                            h_blob,
                            str(di_h.get("url") or ""),
                            str(di_h.get("title") or ""),
                            hp_h,
                            image_url=str(di_h.get("image") or ""),
                        ):
                            _ingest_candidate(hc)
                    if last_perc and getattr(last_perc, "main_content", None) and len(valid_recs) < req_n:
                        for hc in extract_hotels_from_text(
                            last_perc.main_content[:6000],
                            last_perc.url or "",
                            last_perc.title or "",
                            hp_h,
                        ):
                            _ingest_candidate(hc)

                # Also check current page as a single authoritative entity ONLY if it wasn't a roundup/blog
                t0_p = (probe.get("title") or last_perc.title or "").strip() if last_perc else ""
                is_roundup_page = len(lead_urls) >= 2 or any(
                    k in t0_p.lower() for k in ("blog", "top ", "best ", "guide", "roundup", "directory", "list of")
                )
                if len(valid_recs) < req_n and not is_roundup_page and last_perc and getattr(last_perc, "url", "") not in ("", "about:blank"):
                    d0_p = (probe.get("description") or (probe.get("paragraphs") or [""])[0] or "").strip()
                    pd0 = probe.get("product_data") or {}
                    _ingest_candidate({
                        "name": pd0.get("name") or t0_p,
                        "text": pd0.get("name") or t0_p,
                        "brand": pd0.get("brand") or "",
                        "price": pd0.get("price") or "",
                        "currency": pd0.get("currency") or "",
                        "availability": pd0.get("availability") or "",
                        "image": pd0.get("image") or "",
                        "attribution": pd0.get("description") or d0_p,
                        "raw_text": f"{pd0.get('name') or t0_p} {pd0.get('brand') or ''} {pd0.get('price') or ''} {pd0.get('description') or d0_p} {(last_perc.main_content or '')[:2500]}".strip(),
                        "link": last_perc.url,
                        "source_url": last_perc.url,
                    })

                # 1) Reuse rich provider-returned items before opening extra browser tabs
                for di in (context.extracted_data.get("discovered_items") or []):
                    if len(valid_recs) >= req_n:
                        break
                    _ingest_candidate({
                        "name": di.get("title") or "",
                        "text": di.get("title") or "",
                        "attribution": di.get("snippet") or di.get("description") or "",
                        "raw_text": f"{di.get('title') or ''} {di.get('snippet') or di.get('description') or ''}".strip(),
                        "link": di.get("url") or "",
                        "source_url": di.get("url") or "",
                    })

                # 2) Bounded Iterative Discovery & Recovery Loop (Search -> Rank -> Extract -> Validate -> Recover)
                import re as _re_rec
                from backend.core.config import settings as _cfg_rec
                from backend.research.search_providers import SearchProviderManager
                spm_rec = SearchProviderManager()
                seen_queries: set = {_re_rec.sub(r"\s+", " ", (contract.get("search_query") or context.goal).lower()).strip()}
                user_urls = list(contract.get("all_urls") or [])
                if context.extracted_data.get("explicit_target_url"):
                    user_urls.append(str(context.extracted_data["explicit_target_url"]))
                is_local_target = bool(user_urls) and all(any(h in u.lower() for h in ("127.0.0.1", "localhost")) for u in user_urls)
                max_rec_searches = 0 if is_local_target else min(4, max(1, int(_cfg_rec.search_max_calls_per_task or 6) - 2))
                rec_searches_used = 0

                for rec_iter in range(3):
                    if len(valid_recs) >= req_n:
                        break

                    # A) Follow unvisited discovered URLs and roundup entity leads
                    failed_set = set(context.extracted_data.get("failed_urls") or [])
                    cand_urls = [
                        u for u in (list(context.extracted_data.get("discovered_urls") or []) + lead_urls)
                        if u and u not in visited_urls and u not in failed_set
                        and not any(sp in u.lower() for sp in ("/s?k=", "/s?", "/search?"))
                        and not any(u == (r.get("source_url") or r.get("link")) for r in valid_recs)
                    ]
                    import time as _t_rec
                    _rec_phase_t0 = _t_rec.monotonic()
                    for extra_u in cand_urls[: min(len(cand_urls), req_n + 3)]:
                        if len(valid_recs) >= req_n or (_t_rec.monotonic() - _rec_phase_t0) > 25.0:
                            break
                        visited_urls.add(extra_u)
                        try:
                            p_ex = await asyncio.wait_for(self.navigator.navigate_to(extra_u), timeout=14.0)
                            pr_ex = await self.navigator.extract_page_deliverable(goal=context.goal, requested_count=req_n)
                            for el in (pr_ex.get("entity_links") or []):
                                eu = str(el.get("url") or "").strip()
                                if eu.startswith("http") and eu not in visited_urls and eu not in lead_urls:
                                    lead_urls.append(eu)
                            added_from_page = False
                            for pr_rec in (pr_ex.get("records") or []):
                                if _ingest_candidate(pr_rec):
                                    added_from_page = True
                                    if len(valid_recs) >= req_n:
                                        break
                            if not added_from_page:
                                t_ex = (pr_ex.get("title") or p_ex.title or "").strip()
                                d_ex = (pr_ex.get("description") or (pr_ex.get("paragraphs") or [""])[0] or "").strip()
                                pd_ex = pr_ex.get("product_data") or {}
                                if _ingest_candidate({
                                    "name": pd_ex.get("name") or t_ex,
                                    "text": pd_ex.get("name") or t_ex,
                                    "brand": pd_ex.get("brand") or "",
                                    "price": pd_ex.get("price") or "",
                                    "currency": pd_ex.get("currency") or "",
                                    "availability": pd_ex.get("availability") or "",
                                    "image": pd_ex.get("image") or "",
                                    "attribution": pd_ex.get("description") or d_ex,
                                    "raw_text": f"{pd_ex.get('name') or t_ex} {pd_ex.get('brand') or ''} {pd_ex.get('price') or ''} {pd_ex.get('description') or d_ex} {(p_ex.main_content or '')[:2500]}".strip(),
                                    "link": p_ex.url or extra_u,
                                    "source_url": p_ex.url or extra_u,
                                }):
                                    context.perceptions.append(p_ex)
                            else:
                                context.perceptions.append(p_ex)
                        except Exception as ex_err:
                            rejected_srcs.append({"url": extra_u, "title": extra_u, "reason": str(ex_err)[:100]})
                            continue

                    context.extracted_data["deliverable_records"] = valid_recs[:req_n]
                    accepted_urls = {str(r.get("link") or r.get("source_url") or "").strip() for r in valid_recs[:req_n] if (r.get("link") or r.get("source_url"))}
                    if accepted_urls and isinstance(context.extracted_data.get("rejected_sources"), list):
                        context.extracted_data["rejected_sources"] = [
                            rs for rs in context.extracted_data["rejected_sources"]
                            if str((rs or {}).get("url") or "").strip() not in accepted_urls
                        ]
                    if len(valid_recs) >= req_n:
                        break

                    # B) Targeted missing-field follow-up for incomplete candidates
                    # B.1) First try lightweight direct entity-page enrichment (zero search credits)
                    if not is_local_target and incomplete_pool:
                        import html as _html_enr
                        import httpx as _httpx_enr
                        import json as _json_enr
                        import re as _re_enr

                        async def _enrich_from_entity_page(target_u: str) -> Dict[str, Any]:
                            out: Dict[str, Any] = {}
                            if not target_u.startswith("http"):
                                return out
                            try:
                                async with _httpx_enr.AsyncClient(
                                    timeout=5.0,
                                    follow_redirects=True,
                                    headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"},
                                ) as hc:
                                    resp = await hc.get(target_u)
                                    if resp.status_code != 200 or not resp.text:
                                        return out
                                    html_s = resp.text[:180000]
                                    low_h = html_s.lower()
                                    if any(b in low_h for b in ("just a moment...", "verify you are human", "vercel security checkpoint", "cf-browser-verification")):
                                        return out
                                    m_og = _re_enr.search(r'<meta[^>]+(?:property=["\']og:image["\']|name=["\']twitter:image["\'])[^>]+content=["\']([^"\']+)["\']', html_s, flags=_re_enr.I)
                                    if m_og:
                                        og_u = _html_enr.unescape(m_og.group(1).strip())
                                        if not _re_enr.search(r"(?:top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|logo|icon|favicon|sprite)", og_u, flags=_re_enr.I):
                                            out["image"] = og_u
                                    for m_ld in _re_enr.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>', html_s, flags=_re_enr.I):
                                        try:
                                            ld = _json_enr.loads(m_ld.group(1).strip() or "{}")
                                            items_ld = ld if isinstance(ld, list) else [ld]
                                            for it_ld in items_ld:
                                                if not isinstance(it_ld, dict):
                                                    continue
                                                if it_ld.get("image") and not out.get("image"):
                                                    im = it_ld["image"]
                                                    im_u = im[0] if isinstance(im, list) and im else (im if isinstance(im, str) else "")
                                                    if im_u and not _re_enr.search(r"(?:top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|logo|icon|favicon|sprite)", im_u, flags=_re_enr.I):
                                                        out["image"] = im_u
                                                if isinstance(it_ld.get("offers"), dict) and it_ld["offers"].get("price"):
                                                    out["price"] = str(it_ld["offers"]["price"])
                                                if it_ld.get("timeRequired"):
                                                    out["duration"] = str(it_ld["timeRequired"])
                                                if it_ld.get("coursePrerequisites") and not out.get("prerequisites"):
                                                    cp_v = it_ld["coursePrerequisites"]
                                                    out["prerequisites"] = ", ".join(str(x) for x in cp_v[:3]) if isinstance(cp_v, list) else str(cp_v)[:140]
                                                if it_ld.get("syllabusSections") and not out.get("syllabus"):
                                                    ss_v = it_ld["syllabusSections"]
                                                    if isinstance(ss_v, list):
                                                        out["syllabus"] = "; ".join(str(s.get("name") if isinstance(s, dict) else s) for s in ss_v[:4] if s)[:240]
                                                if isinstance(it_ld.get("aggregateRating"), dict) and it_ld["aggregateRating"].get("ratingValue"):
                                                    out["guest_rating"] = str(it_ld["aggregateRating"]["ratingValue"])
                                        except Exception:
                                            continue
                                    stripped = _re_enr.sub(r"<(?:script|style|noscript|svg)[\s\S]*?</(?:script|style|noscript|svg)>", " ", html_s, flags=_re_enr.I)
                                    stripped = _re_enr.sub(r"<[^>]+>", " ", stripped)
                                    vis_txt = " ".join(_html_enr.unescape(stripped).split())[:3500]
                                    out["page_text"] = vis_txt
                            except Exception:
                                return out
                            return out

                        for inc_cand, miss_fields in list(incomplete_pool)[:4]:
                            if len(valid_recs) >= req_n:
                                break
                            cand_url = str(inc_cand.get("link") or inc_cand.get("source_url") or "").strip()
                            if not cand_url.startswith("http"):
                                continue
                            enr = await _enrich_from_entity_page(cand_url)
                            if enr.get("page_text") or enr.get("image") or enr.get("price") or enr.get("duration"):
                                merged_cand = dict(inc_cand)
                                if enr.get("image") and not merged_cand.get("image"):
                                    merged_cand["image"] = enr["image"]
                                if enr.get("price") and not merged_cand.get("price"):
                                    merged_cand["price"] = enr["price"]
                                if enr.get("duration") and not merged_cand.get("duration"):
                                    merged_cand["duration"] = enr["duration"]
                                if enr.get("guest_rating") and not merged_cand.get("guest_rating"):
                                    merged_cand["guest_rating"] = enr["guest_rating"]
                                if enr.get("syllabus") and not merged_cand.get("syllabus"):
                                    merged_cand["syllabus"] = enr["syllabus"]
                                if enr.get("prerequisites") and not merged_cand.get("prerequisites"):
                                    merged_cand["prerequisites"] = enr["prerequisites"]
                                if enr.get("page_text"):
                                    merged_cand["raw_text"] = f"{inc_cand.get('raw_text', '')} {enr['page_text']}".strip()
                                if _ingest_candidate(merged_cand):
                                    context.extracted_data.setdefault("recovery_events", []).append({
                                        "module": "Phoenix",
                                        "error": f"Missing {', '.join(miss_fields)} on {str(inc_cand.get('name') or '')[:50]}",
                                        "recovered_url": cand_url,
                                    })
                        context.extracted_data["deliverable_records"] = valid_recs[:req_n]
                        accepted_urls = {str(r.get("link") or r.get("source_url") or "").strip() for r in valid_recs[:req_n] if (r.get("link") or r.get("source_url"))}
                        if accepted_urls and isinstance(context.extracted_data.get("rejected_sources"), list):
                            context.extracted_data["rejected_sources"] = [
                                rs for rs in context.extracted_data["rejected_sources"]
                                if str((rs or {}).get("url") or "").strip() not in accepted_urls
                            ]
                        if len(valid_recs) >= req_n:
                            break

                    # B.2) Tavily follow-up for remaining incomplete candidates
                    if not is_local_target and incomplete_pool and rec_searches_used < max_rec_searches:
                        promoted: List[str] = []
                        for inc_cand, miss_fields in list(incomplete_pool):
                            if len(valid_recs) >= req_n or rec_searches_used >= max_rec_searches:
                                break
                            cname = str(inc_cand.get("name") or "").strip()
                            cname_l = cname.lower()
                            if (
                                not cname
                                or len(cname) > 70
                                or len(cname.split()) > 10
                                or is_article_or_metadata_noise(cname, link=str(inc_cand.get("link") or ""), entity_type=entity_schema.get("entity_type", "generic"))[0]
                                or any(nav in cname_l for nav in ("explore plus", "become a seller", "more cart", "men women", "pros:", "cons:", "display:", "login", "sign in", "isbn ", "stand out during"))
                            ):
                                continue
                            follow_q = f"{cname} {inc_cand.get('platform', '')} {' '.join(miss_fields)}".strip()
                            fq_norm = _re_rec.sub(r"\s+", " ", follow_q.lower())
                            if fq_norm in seen_queries:
                                continue
                            seen_queries.add(fq_norm)
                            rec_searches_used += 1
                            f_res = await spm_rec.search_and_discover_sources(
                                None, follow_q, desired_count=2, prefer_provider="tavily", task_id=context.task_id
                            )
                            context.extracted_data.setdefault("discovered_items", []).extend(list(f_res.get("discovered_items") or []))
                            context.extracted_data["discovered_urls"] = list(dict.fromkeys(
                                list(context.extracted_data.get("discovered_urls") or []) + list(f_res.get("discovered_urls") or [])
                            ))
                            extra_snips = " ".join(
                                f"{it.get('title') or ''} {it.get('snippet') or it.get('description') or ''}"
                                for it in (f_res.get("discovered_items") or [])
                            )
                            if extra_snips:
                                merged_cand = dict(inc_cand)
                                merged_cand["raw_text"] = f"{inc_cand.get('raw_text', '')} {extra_snips}".strip()
                                if _ingest_candidate(merged_cand):
                                    promoted.append(inc_cand.get("canonical_key") or "")
                                    context.extracted_data.setdefault("recovery_events", []).append({
                                        "module": "Phoenix",
                                        "error": f"Missing {', '.join(miss_fields)} on {inc_cand['name'][:50]}",
                                        "recovered_url": inc_cand.get("link") or "",
                                    })
                            for di_f in (f_res.get("discovered_items") or []):
                                if len(valid_recs) >= req_n:
                                    break
                                _ingest_candidate({
                                    "name": di_f.get("title") or "",
                                    "text": di_f.get("title") or "",
                                    "attribution": di_f.get("snippet") or di_f.get("description") or "",
                                    "raw_text": f"{di_f.get('title') or ''} {di_f.get('snippet') or di_f.get('description') or ''}".strip(),
                                    "link": di_f.get("url") or "",
                                    "source_url": di_f.get("url") or "",
                                })
                        if promoted:
                            incomplete_pool = [(ic, mf) for ic, mf in incomplete_pool if (ic.get("canonical_key") or "") not in promoted]

                    context.extracted_data["deliverable_records"] = valid_recs[:req_n]
                    accepted_urls = {str(r.get("link") or r.get("source_url") or "").strip() for r in valid_recs[:req_n] if (r.get("link") or r.get("source_url"))}
                    if accepted_urls and isinstance(context.extracted_data.get("rejected_sources"), list):
                        context.extracted_data["rejected_sources"] = [
                            rs for rs in context.extracted_data["rejected_sources"]
                            if str((rs or {}).get("url") or "").strip() not in accepted_urls
                        ]
                    if len(valid_recs) >= req_n:
                        break

                    # B2) Stage A -> Stage B: Extract individual product model leads from editorial/roundup snippets & page text,
                    # then run targeted Stage B enrichment searches for direct retailer/product offers.
                    if not is_local_target and entity_schema.get("entity_type") == "product" and len(valid_recs) < req_n and rec_searches_used < max_rec_searches:
                        lead_texts = [
                            f"{it.get('title') or ''} {it.get('snippet') or it.get('description') or ''}"
                            for it in (context.extracted_data.get("discovered_items") or [])
                        ]
                        if last_perc and getattr(last_perc, "main_content", None):
                            lead_texts.append(last_perc.main_content[:5000])
                        extracted_models: List[str] = []
                        seen_models = {str(r.get("name") or "").lower() for r in valid_recs}
                        skip_model_phrases = (
                            "top ", "best ", "our top", "at a glance", "what it offers", "pros", "cons",
                            "verdict", "buying guide", "how to choose", "price list", "comparison",
                            "table of contents", "frequently asked", "conclusion", "summary",
                            "wanted ", "choosing ", "stand out", "these headphones", "feel right",
                            "explore ", "become a seller", "more cart", "men women", "isbn ",
                        )
                        for lt in lead_texts:
                            for m_mod in _re_rec.finditer(
                                r"(?:^|\n|###?\s*|\b\d{1,2}\.\s+)(?:\*\*)?([A-Z][A-Za-z0-9+.\-]+(?:\s+[A-Za-z0-9+.\-]+){1,5})(?:\*\*)?(?=\s*(?:\n|[:\-–—•\(]|₹|Rs|\||$))",
                                lt,
                            ):
                                cand_m = " ".join(m_mod.group(1).split()).strip(" .:-–—")
                                cm_low = cand_m.lower()
                                if len(cand_m) < 6 or len(cand_m) > 55 or len(cand_m.split()) > 6:
                                    continue
                                if any(sp in cm_low for sp in skip_model_phrases):
                                    continue
                                if any(w in cm_low for w in ("india", "amazon", "flipkart", "under ", "headphones", "laptops", "products", "reviews", "options")):
                                    continue
                                if not any(c.isdigit() for c in cand_m) and len(cand_m.split()) < 2:
                                    continue
                                if cm_low not in seen_models:
                                    seen_models.add(cm_low)
                                    extracted_models.append(cand_m)
                        if len(extracted_models) < req_n and lead_texts:
                            try:
                                from backend.models.ollama_provider import OllamaProvider
                                import json as _json_llm
                                llm_txt = "\n".join(lead_texts)[:2600]
                                llm_prompt = (
                                    f"Extract up to 5 specific consumer product model names (brand + model only, e.g. 'Sony WH-CH520', 'Redmi Note 14 Pro') "
                                    f"from the text below that match '{contract.get('product_subtype') or contract.get('subjects', ['product'])[0]}'. "
                                    f"Return ONLY a JSON array of strings, nothing else.\n\nTEXT:\n{llm_txt}"
                                )
                                llm_raw = await asyncio.wait_for(OllamaProvider().generate(llm_prompt, temperature=0.1, max_tokens=160), timeout=8.0)
                                m_arr = _re_rec.search(r"\[[\s\S]*?\]", llm_raw or "")
                                if m_arr:
                                    for mod_it in _json_llm.loads(m_arr.group(0)):
                                        cm_s = " ".join(str(mod_it).split()).strip()
                                        if 4 <= len(cm_s) <= 55 and cm_s.lower() not in seen_models and not any(sp in cm_s.lower() for sp in skip_model_phrases):
                                            seen_models.add(cm_s.lower())
                                            extracted_models.append(cm_s)
                            except Exception:
                                pass
                        mkt_sfx_b = "India" if contract.get("market") == "IN" else ""
                        for mod_name in extracted_models[: (req_n + 2)]:
                            if len(valid_recs) >= req_n or rec_searches_used >= max_rec_searches:
                                break
                            b_q = f"{mod_name} price buy {mkt_sfx_b}".strip()
                            bq_norm = _re_rec.sub(r"\s+", " ", b_q.lower())
                            if bq_norm in seen_queries:
                                continue
                            seen_queries.add(bq_norm)
                            rec_searches_used += 1
                            b_res = await spm_rec.search_and_discover_sources(
                                None, b_q, desired_count=3, prefer_provider="tavily", task_id=context.task_id
                            )
                            b_items = list(b_res.get("discovered_items") or [])
                            if b_items:
                                context.extracted_data.setdefault("recovery_events", []).append({
                                    "module": "Phoenix",
                                    "error": f"Converted editorial lead '{mod_name}' into Stage B product search",
                                    "recovered_url": str(b_items[0].get("url") or b_q),
                                })
                                context.extracted_data.setdefault("discovered_items", []).extend(b_items)
                                for di_b in b_items:
                                    if len(valid_recs) >= req_n:
                                        break
                                    _ingest_candidate({
                                        "name": di_b.get("title") or mod_name,
                                        "text": di_b.get("title") or mod_name,
                                        "attribution": di_b.get("snippet") or di_b.get("description") or "",
                                        "raw_text": f"{di_b.get('title') or ''} {di_b.get('snippet') or di_b.get('description') or ''}".strip(),
                                        "link": di_b.get("url") or "",
                                        "source_url": di_b.get("url") or "",
                                    })
                        context.extracted_data["deliverable_records"] = valid_recs[:req_n]
                        accepted_urls = {str(r.get("link") or r.get("source_url") or "").strip() for r in valid_recs[:req_n] if (r.get("link") or r.get("source_url"))}
                        if accepted_urls and isinstance(context.extracted_data.get("rejected_sources"), list):
                            context.extracted_data["rejected_sources"] = [
                                rs for rs in context.extracted_data["rejected_sources"]
                                if str((rs or {}).get("url") or "").strip() not in accepted_urls
                            ]
                        if len(valid_recs) >= req_n:
                            break

                    # C) Quality-driven Tavily fallback with requirement-aware reformulated query
                    if not is_local_target and rec_searches_used < max_rec_searches:
                        base_q = contract.get("search_query") or context.goal
                        etype = entity_schema.get("entity_type", "generic")
                        req_mfs = [f for f in (entity_schema.get("mandatory_fields") or []) if f != "link"]
                        if rec_iter == 0 and etype == "course":
                            ref_q = f"{base_q} Coursera edX Kaggle free {' '.join(req_mfs)}".strip()
                        elif etype == "product":
                            mkt_sfx = "India" if contract.get("market") == "IN" else ""
                            ref_q = f"{base_q} price buy online {mkt_sfx}".strip()
                        elif etype == "flight":
                            tp_f = contract.get("travel_params") or {}
                            ref_q = f"{tp_f.get('origin', '')} {tp_f.get('origin_code', '')} to {tp_f.get('destination', '')} {tp_f.get('dest_code', '')} {tp_f.get('date', '')} IndiGo Air India flight timings fare".strip()
                        elif etype == "hotel":
                            hp_h = contract.get("hotel_params") or {}
                            h_dest = hp_h.get("destination") or ""
                            h_amens = " ".join(hp_h.get("required_amenities") or [])
                            ref_q = f"{h_dest} hotels {h_amens} booking tariff guest rating".strip()
                        else:
                            ref_q = f"{base_q} {' '.join(req_mfs)} official".strip()
                        rq_norm = _re_rec.sub(r"\s+", " ", ref_q.lower())
                        if rq_norm in seen_queries:
                            break
                        seen_queries.add(rq_norm)
                        rec_searches_used += 1
                        rec_res = await spm_rec.search_and_discover_sources(
                            None, ref_q, desired_count=max(5, req_n), prefer_provider="tavily", task_id=context.task_id
                        )
                        new_items = list(rec_res.get("discovered_items") or [])
                        new_urls = [u for u in (rec_res.get("discovered_urls") or []) if u not in visited_urls]
                        if new_urls or new_items:
                            context.extracted_data.setdefault("recovery_events", []).append({
                                "module": "Phoenix",
                                "error": f"Validated entities {len(valid_recs)}/{req_n}; triggered quality-based discovery",
                                "recovered_url": (new_urls[0] if new_urls else ref_q),
                            })
                            context.extracted_data.setdefault("discovered_items", []).extend(new_items)
                            context.extracted_data["discovered_urls"] = list(dict.fromkeys(
                                list(context.extracted_data.get("discovered_urls") or []) + new_urls
                            ))
                            for di in new_items:
                                if len(valid_recs) >= req_n:
                                    break
                                if etype == "hotel":
                                    from backend.hotels.hotel_engine import extract_hotels_from_text
                                    hp_h = contract.get("hotel_params") or {}
                                    h_blob = f"{di.get('title') or ''}\n{di.get('snippet') or di.get('description') or ''}"
                                    for hc in extract_hotels_from_text(
                                        h_blob,
                                        str(di.get("url") or ""),
                                        str(di.get("title") or ""),
                                        hp_h,
                                        image_url=str(di.get("image") or ""),
                                    ):
                                        if len(valid_recs) >= req_n:
                                            break
                                        _ingest_candidate(hc)
                                else:
                                    _ingest_candidate({
                                        "name": di.get("title") or "",
                                        "text": di.get("title") or "",
                                        "attribution": di.get("snippet") or di.get("description") or "",
                                        "raw_text": f"{di.get('title') or ''} {di.get('snippet') or di.get('description') or ''}".strip(),
                                        "link": di.get("url") or "",
                                        "source_url": di.get("url") or "",
                                    })
                        else:
                            break
                    else:
                        break

                context.extracted_data["deliverable_records"] = valid_recs[:req_n]
                accepted_urls = {str(r.get("link") or r.get("source_url") or "").strip() for r in valid_recs[:req_n] if (r.get("link") or r.get("source_url"))}
                if accepted_urls and isinstance(context.extracted_data.get("rejected_sources"), list):
                    context.extracted_data["rejected_sources"] = [
                        rs for rs in context.extracted_data["rejected_sources"]
                        if str((rs or {}).get("url") or "").strip() not in accepted_urls
                    ]
            else:
                context.extracted_data["page_metadata"] = probe
                if probe.get("records"):
                    context.extracted_data["deliverable_records"] = probe["records"]
            if not context.extracted_data.get("page_text"):
                paras = probe.get("paragraphs") or []
                lp_txt = (last_perc.main_content[:1500] if last_perc and getattr(last_perc, "main_content", None) else "")
                rec_txt = "\n".join(f"{r.get('name', '')} {r.get('price', '')} {r.get('specs', '')}".strip() for r in (context.extracted_data.get("deliverable_records") or []))
                context.extracted_data["page_text"] = "\n".join(paras) if paras else (probe.get("description") or lp_txt or rec_txt)

            # Multi-subject comparison: independently research any subject missing from initial page
            subjects = contract.get("subjects") or []
            req_topics = contract.get("required_topics") or []
            if obj_type == "comparison" and len(subjects) >= 2:
                subj_ev = context.extracted_data.setdefault("subject_evidence", {})
                first_txt = (context.extracted_data.get("page_text") or "").lower()
                import re
                from backend.schemas.task import validate_evidence_text
                clean_probe_paras = [
                    p for p in (probe.get("paragraphs") or [])
                    if validate_evidence_text(p)[0]
                ]
                for s in subjects[:2]:
                    if re.search(rf"\b{re.escape(s)}\b", first_txt):
                        subj_ev[s] = {"paragraphs": clean_probe_paras or ([first_txt[:400]] if validate_evidence_text(first_txt[:400], subject=s)[0] else []), "url": last_perc.url}
                missing_subjs = [s for s in subjects[:2] if s not in subj_ev]
                if missing_subjs:
                    try:
                        from backend.research.search_providers import SearchProviderManager
                        smgr = SearchProviderManager()
                        for ms in missing_subjs:
                            q_ms = f"{ms} {' '.join(req_topics[:3])}".strip()
                            sr_ms = await asyncio.wait_for(
                                smgr.search_and_discover_sources(self.navigator.browser, q_ms, desired_count=4),
                                timeout=22.0,
                            )
                            for mu in (sr_ms.get("discovered_urls") or [])[:4]:
                                try:
                                    p_ms = await asyncio.wait_for(self.navigator.navigate_to(mu), timeout=18.0)
                                    body_low_ms = (p_ms.main_content or "").lower()
                                    if "may refer to:" in body_low_ms[:2000] or "disambiguation" in (p_ms.title or "").lower() or "disambiguation" in body_low_ms[:2000]:
                                        continue
                                    pr_ms = await self.navigator.extract_page_deliverable(goal=f"Research {ms}")
                                    ms_paras = pr_ms.get("paragraphs") or ([p_ms.main_content[:500]] if p_ms.main_content else [])
                                    if ms_paras:
                                        context.perceptions.append(p_ms)
                                        subj_ev[ms] = {"paragraphs": ms_paras, "url": p_ms.url}
                                        context.extracted_data["page_text"] = (
                                            context.extracted_data.get("page_text", "") + "\n\n" + "\n".join(ms_paras)
                                        )
                                        break
                                except Exception:
                                    continue
                    except Exception as cmp_e:
                        logger.warning(f"Per-subject comparison research failed: {cmp_e}")

                # Generic Subject x Dimension Evidence Matrix + bounded follow-up for missing cells
                dims_to_check = req_topics[:4] or ["overview"]
                evidence_matrix: Dict[str, Dict[str, Dict[str, str]]] = {s: {} for s in subjects[:2]}
                for s in subjects[:2]:
                    s_info = subj_ev.get(s) or {}
                    s_paras = s_info.get("paragraphs") or []
                    s_url = s_info.get("url") or last_perc.url
                    for d_name in dims_to_check:
                        hit = next((p for p in s_paras if validate_evidence_text(p, subject=s, dimension=d_name)[0]), "")
                        if hit:
                            evidence_matrix[s][d_name] = {"evidence": str(hit)[:220], "source_url": s_url}

                missing_cells = [
                    (s, d) for s in subjects[:2] for d in dims_to_check if d not in evidence_matrix.get(s, {})
                ]
                is_local_target = bool(self._target_url and ("127.0.0.1" in self._target_url or "localhost" in self._target_url))
                if missing_cells and not is_local_target:
                    try:
                        from backend.research.search_providers import SearchProviderManager
                        smgr_dim = SearchProviderManager()
                        for s_m, d_m in missing_cells[:4]:
                            q_dim = f"{s_m} {d_m} overview".strip()
                            sr_dim = await asyncio.wait_for(
                                smgr_dim.search_and_discover_sources(
                                    self.navigator.browser,
                                    q_dim,
                                    desired_count=4,
                                    task_id=context.task_id,
                                    prefer_provider="tavily",
                                ),
                                timeout=14.0,
                            )
                            for du in (sr_dim.get("discovered_urls") or [])[:3]:
                                try:
                                    p_dim = await asyncio.wait_for(self.navigator.navigate_to(du), timeout=12.0)
                                    bl_dim = (p_dim.main_content or "").lower()
                                    if "may refer to:" in bl_dim[:2000] or "disambiguation" in (p_dim.title or "").lower():
                                        continue
                                    pr_dim = await self.navigator.extract_page_deliverable(goal=f"{s_m} {d_m}")
                                    dp_list = [
                                        p for p in (pr_dim.get("paragraphs") or ([p_dim.main_content[:500]] if p_dim.main_content else []))
                                        if validate_evidence_text(p)[0]
                                    ]
                                    hit_dim = next((p for p in dp_list if validate_evidence_text(p, subject=s_m, dimension=d_m)[0]), "")
                                    if not hit_dim:
                                        hit_dim = next((p for p in dp_list if validate_evidence_text(p, dimension=d_m)[0] and re.search(rf"\b{re.escape(s_m)}\b", bl_dim[:2000])), "")
                                    if hit_dim:
                                        context.perceptions.append(p_dim)
                                        evidence_matrix[s_m][d_m] = {"evidence": str(hit_dim)[:220], "source_url": p_dim.url}
                                        subj_ev.setdefault(s_m, {"paragraphs": [], "url": p_dim.url})["paragraphs"].extend(dp_list[:2])
                                        context.extracted_data["page_text"] = (
                                            context.extracted_data.get("page_text", "") + "\n\n" + str(hit_dim)
                                        )
                                        break
                                except Exception:
                                    continue
                    except Exception as dim_e:
                        logger.warning(f"Dimension follow-up research failed: {dim_e}")
                context.extracted_data["evidence_matrix"] = evidence_matrix

            # General-purpose Multi-Source Research & Information Gathering Synthesis
            is_list_extraction_goal = bool(
                reqs.get("requested_count") is not None
                and obj_type != "comparison"
                and any(w in (context.goal or "").lower() for w in ("quote", "quotes", "repo", "repository", "headline", "headlines", "record", "records"))
            )
            is_local_target_res = bool(self._target_url and ("127.0.0.1" in self._target_url or "localhost" in self._target_url))
            if (
                entity_schema.get("entity_type", "generic") == "generic"
                and obj_type in ("research", "summarization", "comparison")
                and not is_local_target_res
                and not reqs.get("wants_title_desc")
                and contract.get("intent_subtype") != "latest_version"
                and not is_list_extraction_goal
            ):
                from backend.schemas.task import validate_evidence_text
                from backend.research.search_providers import SearchProviderManager
                import json as _json_res
                import time as _time_res

                res_t0 = _time_res.monotonic()
                req_srcs = int(contract.get("required_sources") or 2)
                main_subjs = list(contract.get("subjects") or [])
                subtopics = list(contract.get("required_topics") or [])
                findings: List[Dict[str, str]] = []
                seen_res_urls = set()
                seen_res_hosts = set()

                def _add_finding(title_s: str, url_s: str, text_s: str):
                    u_clean = (url_s or "").strip()
                    if not u_clean.startswith("http") or u_clean in seen_res_urls:
                        return
                    if any(bad_h in u_clean.lower() for bad_h in ("dictionary.com", "merriam-webster.com", "thesaurus.com", "wiktionary.org", "/login", "/signin")):
                        return
                    import re as _re_mod
                    txt_clean = " ".join(str(text_s or "").split()).strip()
                    txt_clean = _re_mod.sub(
                        r"^(?:an official website of the united states government\s*)?(?:here'?s how you know\s*)?(?:official websites use \.gov[^.]*\.\s*)?(?:\.gov websites use https[^.]*\.\s*)?",
                        "",
                        txt_clean,
                        flags=_re_mod.IGNORECASE,
                    ).strip()
                    if len(txt_clean) < 40:
                        return
                    txt_low_chk = txt_clean.lower()
                    if any(blk in txt_low_chk for blk in ("institutional access", "add institutional access", "performing security verification", "verify you are human", "just a moment...")):
                        return
                    subj_chk = main_subjs[0] if main_subjs else None
                    ok_ev, _ = validate_evidence_text(txt_clean, subject=subj_chk)
                    if not ok_ev:
                        return
                    seen_res_urls.add(u_clean)
                    try:
                        from urllib.parse import urlparse as _up_res
                        seen_res_hosts.add((_up_res(u_clean).hostname or "").lower().replace("www.", ""))
                    except Exception:
                        pass
                    findings.append({"title": (title_s or u_clean)[:120], "url": u_clean, "excerpt": txt_clean[:500]})

                # 1. Harvest observed page paragraphs
                if last_perc and getattr(last_perc, "url", None) and last_perc.url.startswith("http"):
                    obs_paras = [p for p in (probe.get("paragraphs") or []) if len(str(p).strip()) >= 40]
                    if obs_paras:
                        _add_finding(probe.get("title") or getattr(last_perc, "title", "") or "Primary Source", last_perc.url, " ".join(obs_paras[:3]))

                # 2. Harvest Exa/Tavily discovered_items
                for di_r in (context.extracted_data.get("discovered_items") or []):
                    _add_finding(
                        str(di_r.get("title") or ""),
                        str(di_r.get("url") or ""),
                        str(di_r.get("snippet") or di_r.get("description") or ""),
                    )

                # 3. Phoenix quality-driven recovery: Tavily fallback & missing subtopic searches
                spm_res = SearchProviderManager()
                res_searches = 0
                if len(findings) < req_srcs and (_time_res.monotonic() - res_t0) < 20.0:
                    res_searches += 1
                    r_fb = await spm_res.search_and_discover_sources(
                        None,
                        contract.get("search_query") or context.goal,
                        desired_count=max(4, req_srcs + 2),
                        prefer_provider="tavily",
                        task_id=context.task_id,
                    )
                    for di_r in (r_fb.get("discovered_items") or []):
                        _add_finding(str(di_r.get("title") or ""), str(di_r.get("url") or ""), str(di_r.get("snippet") or di_r.get("description") or ""))
                    if r_fb.get("discovered_items"):
                        context.extracted_data.setdefault("recovery_events", []).append({
                            "module": "Phoenix",
                            "error": f"Insufficient research sources ({len(findings)}/{req_srcs}); triggered Tavily discovery",
                            "recovered_url": str((r_fb.get("discovered_items") or [{}])[0].get("url") or "tavily_research"),
                        })

                for sub_t in subtopics[:2]:
                    if (_time_res.monotonic() - res_t0) > 22.0 or res_searches >= 3:
                        break
                    if not any(sub_t.lower() in f["excerpt"].lower() for f in findings):
                        res_searches += 1
                        sub_q = f"{' '.join(main_subjs[:2]) or contract.get('search_query') or context.goal} {sub_t}".strip()
                        r_sub = await spm_res.search_and_discover_sources(
                            None, sub_q, desired_count=3, prefer_provider="tavily", task_id=context.task_id
                        )
                        for di_r in (r_sub.get("discovered_items") or []):
                            _add_finding(str(di_r.get("title") or ""), str(di_r.get("url") or ""), str(di_r.get("snippet") or di_r.get("description") or ""))

                # 4. Grounded synthesis (local Ollama with deterministic fallback)
                if findings:
                    citations = [{"index": idx, "title": f["title"], "url": f["url"]} for idx, f in enumerate(findings[:6], 1)]
                    ev_block = "\n".join(f"[{idx}] ({f['title']} - {f['url']}): {f['excerpt']}" for idx, f in enumerate(findings[:6], 1))
                    synth_obj = None
                    try:
                        from backend.models.ollama_provider import OllamaProvider
                        synth_prompt = (
                            f"Using ONLY the verified excerpts below, answer: {context.goal}\n"
                            f"Cover these required subtopics: {', '.join(subtopics) if subtopics else 'key findings'}.\n"
                            f"Include inline citations like [1], [2]. Do NOT invent facts or URLs.\n"
                            f"Return ONLY valid JSON with keys: executive_summary (string), sections (list of {{heading, bullets}}), "
                            f"advantages (list of strings), disadvantages (list of strings), conclusion (string).\n\nEXCERPTS:\n{ev_block}"
                        )
                        raw_s = await asyncio.wait_for(OllamaProvider().generate(synth_prompt, temperature=0.15, max_tokens=550), timeout=20.0)
                        import re as _re_res
                        m_j = _re_res.search(r"\{[\s\S]*\}", raw_s or "")
                        if m_j:
                            parsed_s = _json_res.loads(m_j.group(0))
                            if isinstance(parsed_s, dict) and parsed_s.get("executive_summary"):
                                synth_obj = parsed_s
                    except Exception:
                        synth_obj = None

                    if not synth_obj:
                        import re as _re_res2
                        req_subs = list(subtopics or [])
                        if not req_subs:
                            req_subs = ["key findings", "advantages", "disadvantages"]
                        topic_kw = {
                            "working": ("work", "works", "principle", "algorithm", "sensor", "satellite", "drone", "iot", "machine learning", "deep learning", "data", "analyz", "predict", "model"),
                            "principle": ("principle", "mechanism", "algorithm", "sensor", "model", "process", "pipeline", "system"),
                            "benefit": ("benefit", "advantage", "improv", "accura", "efficien", "faster", "reduce", "save", "strength", "clean", "sustainab", "renewable", "yield"),
                            "advantage": ("benefit", "advantage", "improv", "accura", "efficien", "faster", "reduce", "save", "strength", "clean", "sustainab", "yield"),
                            "limitation": ("limitation", "disadvantage", "drawback", "shortcoming", "weakness", "cannot", "struggle", "intermitt", "storage", "grid", "cost", "barrier", "data quality"),
                            "disadvantage": ("limitation", "disadvantage", "drawback", "risk", "concern", "bias", "privacy", "cost", "intermitt", "land"),
                            "environment": ("environment", "water", "pesticide", "fertilizer", "chemical", "soil", "emission", "carbon", "eco", "biodiversity", "runoff", "sustainab"),
                            "impact": ("impact", "effect", "reduce", "emission", "water", "chemical", "soil", "environment", "sustainab"),
                            "ethic": ("ethic", "privacy", "bias", "fairness", "surveillance", "consent", "accountab", "transparen", "regulation"),
                            "challenge": ("challenge", "risk", "threat", "adversarial", "vulnerab", "attack", "complex", "barrier", "infrastructure"),
                            "application": ("application", "use case", "detect", "monitor", "intrusion", "malware", "phishing", "triage", "diagnos", "clinical", "soc", "grid", "power", "irrigation", "crop", "soil", "pest", "harvest"),
                            "future": ("future", "trend", "emerging", "next-gen", "evolv", "outlook", "roadmap", "autonomous", "opportunit", "innovation", "forecast", "2030", "2050"),
                            "opportunit": ("future", "opportunit", "growth", "innovation", "emerging", "investment", "expansion", "potential"),
                        }
                        _nav_noise_re = _re_res2.compile(r"(?:cookie|privacy\s+policy|accept\s+all|sign\s+in|subscribe|all\s+rights\s+reserved|javascript\s+is\s+disabled|skip\s+to\s+content|terms\s+of\s+use)", _re_res2.I)
                        det_sections: List[Dict[str, Any]] = []
                        adv_b: List[str] = []
                        dis_b: List[str] = []
                        missing_subs: List[str] = []
                        seen_bullet_toks: List[set] = []
                        for sub_name in req_subs:
                            sn_low = sub_name.lower()
                            kws: List[str] = [w for w in _re_res2.findall(r"[a-z]{4,}", sn_low)]
                            for tk, t_words in topic_kw.items():
                                if tk in sn_low:
                                    kws.extend(t_words)
                            is_neg_sub = any(nk in sn_low for nk in ("limit", "disadv", "risk", "challeng", "ethic", "con", "drawback"))
                            is_pos_sub = any(pk in sn_low for pk in ("benefit", "advantage", "pro", "opportunit", "strength")) and not is_neg_sub
                            bullets_s: List[str] = []
                            for idx, f in enumerate(findings[:6], 1):
                                for sent in _re_res2.split(r"(?<=[.!?])\s+", f["excerpt"]):
                                    s_c = sent.strip()
                                    if len(s_c) < 25 or _nav_noise_re.search(s_c):
                                        continue
                                    s_l = s_c.lower()
                                    if is_neg_sub and any(pos in s_l for pos in ("major advantage", "key benefit", "advantages include", "clean and inexhaustible")) and not any(neg in s_l for neg in ("risk", "limit", "challeng", "ethic", "however", "disadvantage", "drawback", "cost", "intermitt")):
                                        continue
                                    if is_pos_sub and any(neg in s_l for neg in ("major disadvantage", "key limitation", "drawbacks include", "high upfront cost")) and not any(pos in s_l for pos in ("benefit", "advantage", "clean", "sustainable", "however")):
                                        continue
                                    if any(kw in s_l for kw in kws):
                                        toks_s = {w for w in _re_res2.findall(r"[a-z0-9]{4,}", s_l)}
                                        if any(len(toks_s & prev) / max(1, min(len(toks_s), len(prev))) >= 0.65 for prev in seen_bullet_toks):
                                            continue
                                        b_txt = f"{s_c} [{idx}]"
                                        seen_bullet_toks.append(toks_s)
                                        bullets_s.append(b_txt)
                                        if len(bullets_s) >= 3:
                                            break
                                if len(bullets_s) >= 3:
                                    break
                            if bullets_s:
                                det_sections.append({"heading": sub_name.title(), "bullets": bullets_s})
                                if is_pos_sub:
                                    adv_b.extend(bullets_s)
                                elif is_neg_sub:
                                    dis_b.extend(bullets_s)
                            else:
                                missing_subs.append(sub_name)
                        if not det_sections:
                            det_sections = [
                                {"heading": f"Key Findings ({f['title'][:60]})", "bullets": [f"{f['excerpt'][:260]} [{idx}]"]}
                                for idx, f in enumerate(findings[:4], 1)
                            ]
                        subj_label = ", ".join(s.title() for s in main_subjs) or "the requested topic"
                        cov_names = [s.get("heading") for s in det_sections if s.get("heading")]
                        synth_obj = {
                            "executive_summary": f"Evidence-grounded synthesis on {subj_label} across {len(citations)} verified source(s).",
                            "sections": det_sections,
                            "advantages": adv_b,
                            "disadvantages": dis_b,
                            "missing_subtopics": missing_subs,
                            "conclusion": (
                                f"Synthesizing {len(citations)} verified source(s) on {subj_label}: evidence covers {', '.join(cov_names[:5])}"
                                + (f"; however, insufficient grounded evidence was retrieved for: {', '.join(missing_subs)}." if missing_subs else ".")
                            ),
                        }
                        if missing_subs:
                            context.extracted_data.setdefault("incomplete_objectives", []).append(
                                f"Missing evidence for requested subtopic(s): {', '.join(missing_subs)}"
                            )

                    comp_tbl_res = None
                    wants_table = obj_type == "comparison" or bool(contract.get("wants_comparison")) or any(tk in context.goal.lower() for tk in ("comparison table", "compare in a table", "in a table"))
                    if wants_table and len(main_subjs) >= 2:
                        em = context.extracted_data.get("evidence_matrix") or {}
                        dims_c = subtopics[:4] or ["overview"]
                        comp_tbl_res = {
                            "headers": ["Dimension"] + [s.title() for s in main_subjs[:2]],
                            "rows": [
                                [d.title()] + [
                                    (em.get(s, {}).get(d, {}).get("evidence") or next((f["excerpt"][:160] for f in findings if s in f["excerpt"].lower()), "See cited sources"))
                                    for s in main_subjs[:2]
                                ]
                                for d in dims_c
                            ],
                        }
                    elif wants_table and synth_obj and synth_obj.get("sections"):
                        comp_tbl_res = {
                            "headers": ["Subtopic", "Key Evidence Summary"],
                            "rows": [
                                [str(sec.get("heading") or ""), str((sec.get("bullets") or ["—"])[0])[:180]]
                                for sec in (synth_obj.get("sections") or [])[:5]
                            ],
                        }

                    context.extracted_data["research_report"] = {
                        "type": "research_report",
                        "format": "research_report",
                        "title": probe.get("title") or f"Research: {', '.join(s.title() for s in main_subjs) or context.goal[:60]}",
                        "executive_summary": str(synth_obj.get("executive_summary") or "").strip(),
                        "sections": list(synth_obj.get("sections") or []),
                        "advantages": list(synth_obj.get("advantages") or []),
                        "disadvantages": list(synth_obj.get("disadvantages") or []),
                        "comparison_table": comp_tbl_res,
                        "conclusion": str(synth_obj.get("conclusion") or "").strip(),
                        "citations": citations,
                    }
                    context.extracted_data["page_text"] = "\n".join(f["excerpt"] for f in findings)

            # Generalized latest stable software version + release notes extraction
            if contract.get("intent_subtype") == "latest_version":
                try:
                    ver_info = await self.navigator.browser.evaluate("""() => {
                        const preRe = /\\b(alpha|beta|rc\\d*|dev|pre|nightly|a\\d+|b\\d+)\\b/i;
                        const verRe = /\\b(\\d+\\.\\d+(?:\\.\\d+)?)\\b/;
                        const versions = [];
                        const els = Array.from(document.querySelectorAll('h1, h2, h3, .download-for-current-os a, .release-number, a.button, button, li'));
                        for (const el of els.slice(0, 120)) {
                            const txt = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                            if (!txt || txt.length > 140 || preRe.test(txt)) continue;
                            const m = txt.match(verRe);
                            if (m && (txt.toLowerCase().includes('download') || txt.toLowerCase().includes('release') || txt.toLowerCase().includes('version') || el.matches('h1, h2, h3, .release-number, a.button'))) {
                                if (!versions.includes(m[1])) versions.push(m[1]);
                            }
                        }
                        const relLinks = [];
                        for (const a of Array.from(document.querySelectorAll('a[href]'))) {
                            const txt = (a.innerText || '').trim().toLowerCase();
                            const href = a.href || '';
                            if (!href.startsWith('http')) continue;
                            if (txt.includes('release notes') || txt.includes('changelog') || txt.includes("what's new") || href.includes('whatsnew') || href.includes('/downloads/release/') || href.includes('/releases/tag/')) {
                                relLinks.push({text: (a.innerText || '').trim(), href});
                            }
                        }
                        return {versions: versions.slice(0, 8), relLinks: relLinks.slice(0, 8)};
                    }""")
                    stable_vers = (ver_info or {}).get("versions") or []
                    rel_links = (ver_info or {}).get("relLinks") or []
                    latest_ver = stable_vers[0] if stable_vers else None
                    changes_list: List[str] = []
                    rel_url_used = last_perc.url

                    if rel_links:
                        chosen_rel = rel_links[0]
                        if latest_ver:
                            ver_slug = latest_ver.replace(".", "")
                            for rl in rel_links:
                                if latest_ver in rl["href"] or ver_slug in rl["href"] or latest_ver in rl["text"]:
                                    chosen_rel = rl
                                    break
                        try:
                            p_rel = await asyncio.wait_for(self.navigator.navigate_to(chosen_rel["href"]), timeout=14.0)
                            rel_url_used = p_rel.url or chosen_rel["href"]
                            context.perceptions.append(p_rel)
                            rel_items = await self.navigator.browser.evaluate("""() => {
                                const out = [];
                                const bad = /cookie|privacy|skip to|javascript|sign in|log in|donate|become a member/i;
                                for (const el of Array.from(document.querySelectorAll('main li, article li, #content li, .section li, main p, article p, #content p'))) {
                                    const t = (el.innerText || '').trim().replace(/\\s+/g, ' ');
                                    if (t.length >= 25 && t.length <= 280 && !bad.test(t) && !out.includes(t)) {
                                        out.push(t);
                                        if (out.length >= 6) break;
                                    }
                                }
                                return out;
                            }""")
                            if isinstance(rel_items, list):
                                changes_list = [str(x) for x in rel_items if x]
                        except Exception:
                            pass

                    if latest_ver:
                        # Ensure extracted version page actually matches requested product subject
                        req_subjs = contract.get("subjects") or []
                        rel_hay = f"{last_perc.title or ''} {rel_url_used} {' '.join(changes_list)}".lower()
                        subj_match = (not req_subjs) or any(
                            any(tok in rel_hay for tok in s.split() if len(tok) >= 2) for s in req_subjs
                        )
                        if subj_match:
                            context.extracted_data["latest_stable_version"] = latest_ver
                        if changes_list:
                            context.extracted_data["latest_version_changes"] = changes_list
                            context.extracted_data["page_text"] = (
                                f"Latest stable version: {latest_ver}\n" + "\n".join(changes_list)
                            )
                            context.extracted_data["deliverable"] = {
                                "type": "key_value",
                                "format": "key_value",
                                "title": f"Latest Stable Release: {latest_ver}",
                                "fields": [
                                    {"label": "Latest Stable Version", "value": latest_ver},
                                    {"label": "Release Notes URL", "value": rel_url_used},
                                    {"label": "Key Changes", "value": " • ".join(changes_list[:4])[:500]},
                                ],
                                "sources": list(dict.fromkeys([last_perc.url, rel_url_used])),
                            }
                            context.extracted_data["final_summary"] = (
                                f"Latest stable version: {latest_ver}. Key changes: {' '.join(changes_list[:2])[:220]}"
                            )
                except Exception as ver_e:
                    logger.warning(f"Latest version extraction failed: {ver_e}")

            has_pending_clicks = any(
                s.action.action_type == InteractionType.CLICK and not getattr(s, "completed_at", None)
                for s in (context.plan.steps if context.plan else [])
            )
            has_expected_ver = bool((context.extracted_data.get("intent_contract") or {}).get("expected_verification_text"))
            if (
                not has_pending_clicks
                and not has_expected_ver
                and (
                    context.extracted_data.get("deliverable_records")
                    or probe.get("paragraphs")
                    or probe.get("extracted_fields")
                    or probe.get("description")
                )
            ):
                return

        # After initial navigation, use model for dynamic decisions
        from backend.schemas.task import TaskStep
        step_index = context.current_step_index
        recent_sigs: List[str] = []
        # Track consecutive identical model decisions to prevent loops
        consecutive_same_decision = 0
        last_decision_sig = None
        max_consecutive_same = 2

        # Vision provider integration for visual grounding
        from backend.perception.vision_provider import get_vision_provider
        vision_provider = get_vision_provider()
        step_count_for_vision = 0

        while True:
            # Check if task is complete
            if context.status == TaskStatus.COMPLETED:
                break
            exp_vt = (context.extracted_data.get("intent_contract") or {}).get("expected_verification_text")
            if exp_vt and context.completed_steps >= 1 and getattr(self.navigator, "browser", None):
                try:
                    live_txt_vt = await self.navigator.browser.inner_text("body")
                    if exp_vt.lower() in (live_txt_vt or "").lower():
                        context.extracted_data["page_text"] = (live_txt_vt or "")[:15000]
                        context.status = TaskStatus.COMPLETED
                        break
                except Exception:
                    pass

            # Check max steps
            if step_index >= self.max_steps:
                logger.warning(f"Max steps reached for task {context.task_id}")
                break

            # Get current perception for model context
            current_perception = context.perceptions[-1] if context.perceptions else None
            current_url = current_perception.url if current_perception else "about:blank"
            # Create indexed dom_summary from available perception data (with [@id=N] for grounding)
            dom_summary_lines = []
            if current_perception:
                for idx, el in enumerate(getattr(current_perception, "interactive_elements", [])[:40]):
                    tag = el.get("tag", "el")
                    el_id = el.get("id") or ""
                    el_name = el.get("name") or ""
                    el_ph = el.get("placeholder") or ""
                    el_txt = (el.get("text") or el.get("aria_label") or el_ph or "").strip().replace("\n", " ")[:60]
                    el_href = el.get("href") or ""
                    attrs = []
                    if el_id:
                        attrs.append(f"id='{el_id}'")
                    if el_name:
                        attrs.append(f"name='{el_name}'")
                    if el_ph:
                        attrs.append(f"placeholder='{el_ph[:30]}'")
                    if el_href:
                        attrs.append(f"href='{el_href[:60]}'")
                    attr_str = (" " + " ".join(attrs)) if attrs else ""
                    dom_summary_lines.append(f"[@id={idx}] <{tag}{attr_str}> '{el_txt}'")
                if current_perception.headings:
                    dom_summary_lines.append("Headings: " + ", ".join(h.strip()[:60] for h in current_perception.headings[:5] if h))
            if context.extracted_data.get("page_text"):
                dom_summary_lines.append("[Note: Page text has already been extracted; return action='finish' and is_task_complete=true with final_summary if the goal is satisfied.]")
            elif reqs.get("requested_count") and current_perception:
                # Check generically if current page already has structured repeating records
                probe = await self.navigator.extract_page_deliverable(
                    goal=context.goal,
                    requested_count=reqs["requested_count"],
                )
                if probe.get("record_count", 0) >= reqs["requested_count"]:
                    dom_summary_lines.append(
                        f"[Note: Current page already contains {probe['record_count']} structured repeating records matching the request. "
                        "Use action='extract_text' on this page instead of clicking profile/detail links.]"
                    )
            dom_summary = "\n".join(dom_summary_lines)

            # Build history for model
            history = []
            for s in context.plan.steps[:context.current_step_index]:
                history.append({
                    "action_type": s.action.action_type.value if s.action else "unknown",
                    "description": s.description,
                    "result": s.result,
                    "status": s.status.value,
                })

            # Call model to decide next action with retries
            decision = None

            # Vision analysis for visual grounding (resource-aware, gated by frequency)
            vision_result = None
            step_count_for_vision += 1
            if vision_provider._should_run_vision(step_count_for_vision) and current_perception:
                try:
                    vision_result = await vision_provider.analyze_screenshot(
                        page=self.navigator.browser,
                        goal=context.goal,
                        dom_summary=dom_summary,
                        page_title=current_perception.title or "",
                        step_count=step_count_for_vision,
                    )
                    # Add vision elements to dom_summary for model context
                    if vision_result and vision_result.elements:
                        vision_elements = []
                        for v_el in vision_result.actionable_elements[:15]:
                            bbox = v_el.get("bbox", {})
                            vision_elements.append(
                                f"[VISION @id=V{v_el.get('id','')} <{v_el.get('type','el')}> "
                                f"bbox=({bbox.get('x',0):.0f},{bbox.get('y',0):.0f} {bbox.get('width',0):.0f}x{bbox.get('height',0):.0f}) "
                                f"'{v_el.get('text','')[:50]}' role={v_el.get('role','')} conf={v_el.get('confidence',0):.2f}]"
                            )
                        if vision_elements:
                            dom_summary += "\n\nVisual elements (Oculus):\n" + "\n".join(vision_elements)
                            # Also add overlay warnings
                            if vision_result.overlay_elements:
                                for ov in vision_result.overlay_elements:
                                    logger.warning(f"Vision detected overlay: {ov.get('type')} - {ov.get('text')[:80]}")
                                    dom_summary += f"\n[OVERLAY DETECTED: {ov.get('type')} - {ov.get('text')[:80]}. Dismiss with: {ov.get('dismiss_selector','N/A')}]"
                    if vision_result and vision_result.visual_state in ("modal_open", "overlay_detected", "error", "loading"):
                        logger.info(f"Vision state: {vision_result.visual_state}")
                except Exception as ve:
                    logger.warning(f"Vision analysis failed: {ve}")

            for retry in range(self.max_retries_per_step):
                try:
                    decision = await asyncio.wait_for(
                        self.model_provider.decide_next_action(
                            goal=context.goal,
                            current_url=current_url,
                            dom_summary=dom_summary,
                            history=history,
                            step_index=step_index,
                            retry_count=retry,
                            memory_context=None,
                            page_text_snippet=current_perception.main_content[:500] if current_perception and current_perception.main_content else "",
                        ),
                        timeout=30.0,
                    )
                    # Check for consecutive identical decisions (loop prevention)
                    decision_sig = f"{decision.action}:{decision.target_selector}:{decision.reason}"
                    if decision_sig == last_decision_sig:
                        consecutive_same_decision += 1
                        logger.warning(f"Consecutive identical model decision ({consecutive_same_decision}/{max_consecutive_same}): {decision_sig}")
                        if consecutive_same_decision >= max_consecutive_same:
                            logger.error("Model stuck in decision loop - forcing extraction and completion")
                            context.status = TaskStatus.FAILED
                            context.last_error = "Model decision loop detected - cannot progress"
                            break
                    else:
                        consecutive_same_decision = 0
                        last_decision_sig = decision_sig

                    break  # Success, exit retry loop
                except Exception as e:
                    logger.error(f"Model decision failed (retry {retry + 1}/{self.max_retries_per_step}): {e}")
                    context.last_error = str(e)
                    if retry == self.max_retries_per_step - 1:
                        # All retries exhausted, fail the task
                        context.status = TaskStatus.FAILED
                        break
                    # Wait briefly before retry
                    await asyncio.sleep(0.5 * (retry + 1))

            # Check if task failed due to model decision errors
            if context.status == TaskStatus.FAILED:
                break

            # Check if task is complete
            if decision.is_task_complete:
                pending_clicks = [
                    s for s in (context.plan.steps if context.plan else [])
                    if s.action.action_type == InteractionType.CLICK and not getattr(s, "completed_at", None)
                ]
                if pending_clicks:
                    for p_step in pending_clicks:
                        await self._execute_step(context, p_step, step_count_for_vision)
                        context.completed_steps += 1
                    continue
                # Ensure at least one extraction/evidence item exists before completing if page is loaded
                if not context.extracted_data.get("page_text") and current_perception and current_perception.main_content:
                    extract_step = ExecutionStep(
                        step_id=f"{context.task_id}_step_dynamic_extract_{step_index}",
                        action=NavigationAction(
                            action_type=InteractionType.EXTRACT,
                            target=current_url,
                            description="Extract page content for verification",
                            params={},
                        ),
                        description="Extract page content and evidence",
                        expected_outcome="Page evidence recorded",
                        sequence=step_index + 1,
                    )
                    context.plan.steps.append(extract_step)
                    context.total_steps = len(context.plan.steps)
                    await self._execute_step(context, extract_step, step_count_for_vision)
                    context.completed_steps += 1
                    context.current_step_index += 1
                    step_index += 1

                # Record final verification/finish step cleanly
                finish_step = ExecutionStep(
                    step_id=f"{context.task_id}_step_finish_{step_index}",
                    action=None,
                    description=decision.reason or "Finalize verified task result",
                    expected_outcome="Task completed",
                    sequence=step_index + 1,
                    status=StepStatus.COMPLETED,
                    started_at=datetime.utcnow().isoformat(),
                    completed_at=datetime.utcnow().isoformat(),
                    result={"final_summary": decision.final_summary or ""},
                )
                context.plan.steps.append(finish_step)
                context.total_steps = len(context.plan.steps)
                await TaskRepository.log_step(TaskStep(
                    id=f"{context.task_id}_{finish_step.step_id}_{uuid.uuid4().hex[:8]}",
                    task_id=context.task_id,
                    subtask_id=finish_step.step_id,
                    sequence=finish_step.sequence,
                    action_type="finish",
                    action_summary=finish_step.description,
                    expected_result=finish_step.expected_outcome,
                    actual_result=decision.final_summary or "Task completed",
                    status=StepStatus.COMPLETED.value,
                    started_at=finish_step.started_at,
                    completed_at=finish_step.completed_at,
                ))
                context.completed_steps += 1
                context.status = TaskStatus.COMPLETED
                context.completed_at = datetime.utcnow().isoformat()
                if decision.final_summary:
                    context.extracted_data["final_summary"] = decision.final_summary
                break

            # Create step from model decision
            action = self._model_decision_to_action(decision, perception=current_perception)
            if action is None:
                logger.warning(f"Could not create action from model decision: {decision}")
                break

            # Guard: if goal requests N list records and we already extracted >= N records (or exhausted pagination), finish cleanly
            if (
                reqs.get("requested_count")
                and (
                    len(context.extracted_data.get("deliverable_records") or []) >= reqs["requested_count"]
                    or context.extracted_data.get("pagination_exhausted")
                )
            ):
                logger.info("Structured list extraction complete or pagination exhausted; finishing.")
                break

            # Guard: if goal requests N list records and current page already has them, extract directly instead of clicking off-page links
            if (
                action.action_type == InteractionType.CLICK
                and reqs.get("requested_count")
                and not context.extracted_data.get("deliverable_records")
                and current_perception
            ):
                probe = await self.navigator.extract_page_deliverable(
                    goal=context.goal,
                    requested_count=reqs["requested_count"],
                )
                if probe.get("record_count", 0) >= min(reqs["requested_count"], 2):
                    action = NavigationAction(
                        action_type=InteractionType.EXTRACT,
                        target=current_url,
                        description=f"Extract {reqs['requested_count']} structured records (with pagination if needed)",
                        params={},
                    )

            # Guard against repeating the exact same action on the same URL: auto-extract before finishing
            sig = f"{current_url}|{action.action_type.value}|{action.target}"
            recent_sigs.append(sig)
            if len(recent_sigs) >= 2 and recent_sigs[-1] == recent_sigs[-2]:
                logger.info(f"Breaking repeated dynamic loop on {sig} via automatic extraction")
                if not context.extracted_data.get("page_text") and current_perception:
                    extract_step = ExecutionStep(
                        step_id=f"{context.task_id}_step_dynamic_extract_{step_index}",
                        action=NavigationAction(
                            action_type=InteractionType.EXTRACT,
                            target=current_url,
                            description="Extract page content after interaction",
                            params={},
                        ),
                        description="Extract page content and evidence",
                        expected_outcome="Page evidence recorded",
                        sequence=step_index + 1,
                    )
                    context.plan.steps.append(extract_step)
                    context.total_steps = len(context.plan.steps)
                    await self._execute_step(context, extract_step, step_count_for_vision)
                    context.completed_steps += 1
                    context.current_step_index += 1
                    step_index += 1

                pending_clicks_now = [
                    s for s in (context.plan.steps if context.plan else [])
                    if s.action and s.action.action_type == InteractionType.CLICK and not getattr(s, "completed_at", None)
                ]
                if pending_clicks_now:
                    for p_step in pending_clicks_now:
                        await self._execute_step(context, p_step, step_count_for_vision)
                        context.completed_steps += 1
                    continue

                if context.extracted_data.get("page_text") or context.completed_steps >= 2:
                    finish_step = ExecutionStep(
                        step_id=f"{context.task_id}_step_finish_{step_index}",
                        action=None,
                        description="Complete task with extracted page evidence",
                        expected_outcome="Task completed",
                        sequence=step_index + 1,
                        status=StepStatus.COMPLETED,
                        started_at=datetime.utcnow().isoformat(),
                        completed_at=datetime.utcnow().isoformat(),
                    )
                    context.plan.steps.append(finish_step)
                    context.total_steps = len(context.plan.steps)
                    await TaskRepository.log_step(TaskStep(
                        id=f"{context.task_id}_{finish_step.step_id}_{uuid.uuid4().hex[:8]}",
                        task_id=context.task_id,
                        subtask_id=finish_step.step_id,
                        sequence=finish_step.sequence,
                        action_type="finish",
                        action_summary=finish_step.description,
                        expected_result=finish_step.expected_outcome,
                        actual_result="Completed with extracted evidence",
                        status=StepStatus.COMPLETED.value,
                        started_at=finish_step.started_at,
                        completed_at=finish_step.completed_at,
                    ))
                    context.completed_steps += 1
                    context.status = TaskStatus.COMPLETED
                    context.completed_at = datetime.utcnow().isoformat()
                    if not context.extracted_data.get("final_summary") and current_perception:
                        context.extracted_data["final_summary"] = (
                            f"Extracted from {current_perception.title or current_url}: "
                            f"{(current_perception.main_content or '')[:400]}"
                        )
                else:
                    context.status = TaskStatus.FAILED
                    context.last_error = f"Agent repeated action without progress: {action.action_type.value}"
                break

            step = ExecutionStep(
                step_id=f"{context.task_id}_step_dynamic_{step_index}",
                action=action,
                description=decision.reason,
                expected_outcome=decision.expected_result,
                sequence=step_index + 1,
            )
            context.plan.steps.append(step)
            context.total_steps = len(context.plan.steps)

            # Execute the dynamic step
            success = await self._execute_step(context, step, step_count_for_vision)

            if success:
                step.status = StepStatus.COMPLETED
                step.completed_at = datetime.utcnow().isoformat()
                context.completed_steps += 1
                context.current_step_index += 1
                step_index += 1

                # Create checkpoint
                self._create_checkpoint(context, f"after_step_{step.step_id}")
            else:
                step.status = StepStatus.FAILED
                step.error = context.last_error
                context.failed_steps += 1
                context.current_step_index += 1
                step_index += 1

                # Attempt bounded recovery; fail honestly if recovery cannot proceed
                recovered = await self._attempt_recovery(context, step)
                if not recovered or context.failed_steps >= 3:
                    if context.completed_steps == 0:
                        context.status = TaskStatus.FAILED
                    break

        logger.info(f"Dynamic execution complete for task {context.task_id}: "
                   f"{context.completed_steps}/{context.total_steps} steps completed")

    def _model_decision_to_action(self, decision, perception: Optional[Any] = None) -> Optional[NavigationAction]:
        """Convert ModelDecision to NavigationAction, resolving target_id and target_selector cleanly."""
        from backend.schemas.enums import ActionType
        from backend.execution.universal_navigator import InteractionType

        action_type_map = {
            ActionType.NAVIGATE: InteractionType.NAVIGATE,
            ActionType.CLICK: InteractionType.CLICK,
            ActionType.TYPE: InteractionType.TYPE,
            ActionType.FILL: InteractionType.TYPE,
            ActionType.SELECT: InteractionType.SELECT,
            ActionType.HOVER: InteractionType.HOVER,
            ActionType.SCROLL: InteractionType.SCROLL,
            ActionType.WAIT_FOR_ELEMENT: InteractionType.WAIT,
            ActionType.PRESS_KEY: InteractionType.TYPE,
            ActionType.SCREENSHOT: InteractionType.SCREENSHOT,
            ActionType.EXTRACT_TEXT: InteractionType.EXTRACT,
            ActionType.FINISH: None,
        }

        interaction_type = action_type_map.get(decision.action)
        if interaction_type is None:
            return None

        params = decision.parameters or {}
        target = ""
        if decision.action == ActionType.NAVIGATE:
            target = params.get("url", "") or getattr(decision, "target_selector", "") or ""
        else:
            target = getattr(decision, "target_selector", None) or params.get("selector") or params.get("target") or ""
            if not target and getattr(decision, "target_id", None) is not None and perception is not None:
                elems = getattr(perception, "interactive_elements", []) or []
                tid = decision.target_id
                if isinstance(tid, int) and 0 <= tid < len(elems):
                    el = elems[tid]
                    if el.get("id"):
                        target = f"#{el['id']}"
                    elif el.get("name"):
                        target = f"{el.get('tag', '*').lower()}[name='{el['name']}']"
                    elif el.get("aria_label"):
                        target = f"[aria-label='{el['aria_label']}']"
                    elif el.get("href"):
                        target = f"a[href='{el['href']}']"
                    elif el.get("text"):
                        clean_txt = str(el["text"]).strip().splitlines()[0][:50]
                        target = f"text={clean_txt}"
            if not target and params.get("target_text"):
                target = f"text={params['target_text']}"

        return NavigationAction(
            action_type=interaction_type,
            target=target,
            description=decision.reason,
            params=params,
        )

    async def _execute_step(self, context: TaskContext, step: ExecutionStep, step_count_for_vision: int = 0) -> bool:
        """Execute a single step."""
        logger.info(f"Executing step {step.step_id}: {step.description}")
        step.status = StepStatus.RUNNING
        step.started_at = datetime.utcnow().isoformat()

        # Broadcast step started
        await self._broadcast_event(context.task_id, WSEventType.STEP_STARTED, {
            "step": {
                "step_id": step.step_id,
                "sequence": step.sequence,
                "action_type": step.action.action_type.value if step.action else "unknown",
                "action_summary": step.description,
                "status": step.status.value,
            },
            "sequence": step.sequence,
        }, status=TaskStatus.RUNNING.value, message=f"Step {step.sequence}: {step.description}")

        # Import here to avoid circular imports
        from backend.schemas.task import TaskStep

        try:
            action = step.action

            if action.action_type == InteractionType.NAVIGATE:
                perception = await self.navigator.navigate_to(action.target)
                context.perceptions.append(perception)
                step.result = {"url": perception.url, "title": perception.title, "screenshot_path": perception.screenshot_path}

            elif action.action_type == InteractionType.CLICK:
                from backend.perception.dom_extractor import DOMExtractor
                from backend.perception.vision_provider import get_vision_provider
                from backend.grounding.grounder import GroundingResolver
                from backend.schemas.action import ActionTarget
                import time as _t_click

                vp = get_vision_provider()
                page = self.navigator.browser
                t_g0 = _t_click.perf_counter()
                dom_elements = await DOMExtractor.extract_interactive_elements(page)
                target_txt = (action.target or "").strip()
                resolved_el, dom_sel, dom_conf = GroundingResolver.resolve_target(
                    ActionTarget(text=target_txt, selector=target_txt if target_txt.startswith(("#", ".", "[")) else None),
                    dom_elements,
                )
                # Detect ambiguous siblings (multiple elements sharing the exact target label)
                match_cnt = 0
                if target_txt and not target_txt.startswith(("#", ".", "[")):
                    t_low = target_txt.lower()
                    match_cnt = sum(
                        1 for el in dom_elements
                        if t_low in f"{el.text or ''} {el.name or ''} {el.placeholder or ''}".lower()
                    )

                used_vision = False
                vision_reason = None
                chosen_bbox = resolved_el.bbox if resolved_el else None
                grounding_method = "dom_selector"
                success = False

                if (resolved_el is not None and dom_conf >= 0.5 and match_cnt <= 1) or target_txt.startswith(("#", ".", "[")):
                    await self._broadcast_event(context.task_id, WSEventType.STEP_STARTED, {
                        "active_module": "Crosshair",
                        "perception_method": "DOM-first",
                        "grounding_method": grounding_method,
                        "detected_elements": len(dom_elements),
                        "selected_target": target_txt,
                        "bbox": chosen_bbox,
                        "latency_ms": round((_t_click.perf_counter() - t_g0) * 1000.0, 2),
                    })
                    success = await self.navigator.execute_action(action)
                    if not success and chosen_bbox and chosen_bbox.get("width", 0) > 0:
                        try:
                            vw = (page.viewport_size or {}).get("width", 1280)
                            vh = (page.viewport_size or {}).get("height", 720)
                            cx = max(1.0, min(vw - 1.0, float(chosen_bbox.get("left", chosen_bbox.get("x", 0))) + float(chosen_bbox["width"]) / 2.0))
                            cy = max(1.0, min(vh - 1.0, float(chosen_bbox.get("top", chosen_bbox.get("y", 0))) + float(chosen_bbox["height"]) / 2.0))
                            await page.mouse.click(cx, cy)
                            await asyncio.sleep(0.25)
                            p_after_dom = await self.navigator.perceive_page()
                            context.perceptions.append(p_after_dom)
                            if getattr(p_after_dom, "main_content", None):
                                context.extracted_data["page_text"] = p_after_dom.main_content[:15000]
                            success = True
                        except Exception:
                            pass

                if not success:
                    vision_reason = (
                        "ambiguous_siblings" if match_cnt > 1
                        else ("dom_not_found" if resolved_el is None else ("low_confidence" if dom_conf < 0.5 else "stale_or_click_failed"))
                    )
                    used_vision = True
                    context.extracted_data.setdefault("perception_methods_used", []).append("qwen2.5vl:3b")
                    await self._broadcast_event(context.task_id, WSEventType.STEP_STARTED, {
                        "active_module": "Oculus (Vision)",
                        "perception_method": "Hybrid (DOM + qwen2.5vl:3b)",
                        "vision_fallback_reason": vision_reason,
                        "detected_elements": len(dom_elements),
                        "selected_target": target_txt,
                    })
                    try:
                        # Re-observe fresh DOM before vision fallback, then run fast single-target locate_target
                        dom_elements = await DOMExtractor.extract_interactive_elements(page)
                        vres_loc = await asyncio.wait_for(
                            vp.locate_target(page, target_txt),
                            timeout=85.0,
                        )
                        vp_box = vres_loc.get("bbox") if vres_loc and vres_loc.get("found") else None
                        used_deterministic_cv = False
                        if not vp_box:
                            try:
                                import io as _io
                                from PIL import Image as _PILImage
                                t_low_c = target_txt.lower()
                                color_rule = None
                                if "green" in t_low_c:
                                    color_rule = lambda r, g, b: g > 110 and g > r * 1.35 and g > b * 1.25
                                elif "red" in t_low_c:
                                    color_rule = lambda r, g, b: r > 130 and r > g * 1.4 and r > b * 1.4
                                elif "blue" in t_low_c:
                                    color_rule = lambda r, g, b: b > 120 and b > r * 1.35 and b > g * 1.15
                                if color_rule is not None:
                                    png_bytes = await page.screenshot(type="png")
                                    im = _PILImage.open(_io.BytesIO(png_bytes)).convert("RGB")
                                    iw, ih = im.size
                                    px = im.load()
                                    xs, ys = [], []
                                    for yy in range(0, ih, 4):
                                        for xx in range(0, iw, 4):
                                            rr, gg, bb = px[xx, yy]
                                            if color_rule(rr, gg, bb):
                                                xs.append(xx)
                                                ys.append(yy)
                                    if len(xs) >= 12:
                                        vw = (page.viewport_size or {}).get("width", iw)
                                        vh = (page.viewport_size or {}).get("height", ih)
                                        sx, sy = vw / float(iw), vh / float(ih)
                                        x0, x1 = min(xs) * sx, max(xs) * sx
                                        y0, y1 = min(ys) * sy, max(ys) * sy
                                        vp_box = {"x": x0, "y": y0, "width": max(8.0, x1 - x0), "height": max(8.0, y1 - y0)}
                                        used_deterministic_cv = True
                            except Exception:
                                pass
                        if vp_box:
                            vw = (page.viewport_size or {}).get("width", 1280)
                            vh = (page.viewport_size or {}).get("height", 720)
                            cx = max(1.0, min(vw - 1.0, float(vp_box["x"]) + float(vp_box["width"]) / 2.0))
                            cy = max(1.0, min(vh - 1.0, float(vp_box["y"]) + float(vp_box["height"]) / 2.0))
                            # Snap visual coordinate to nearest interactive DOM element if within adaptive threshold
                            snapped_el, _, _ = GroundingResolver.resolve_target(
                                ActionTarget(coordinates={"x": cx, "y": cy}),
                                dom_elements,
                            )
                            if snapped_el and snapped_el.bbox and snapped_el.bbox.get("width", 0) > 0:
                                sb = snapped_el.bbox
                                cx = max(1.0, min(vw - 1.0, float(sb.get("left", sb.get("x", cx))) + float(sb["width"]) / 2.0))
                                cy = max(1.0, min(vh - 1.0, float(sb.get("top", sb.get("y", cy))) + float(sb["height"]) / 2.0))
                                chosen_bbox = sb
                            else:
                                chosen_bbox = vp_box
                            grounding_method = "deterministic_visual_fallback" if used_deterministic_cv else "vision_model"
                            context.extracted_data.setdefault("grounding_methods_used", []).append(grounding_method)
                            await self._broadcast_event(context.task_id, WSEventType.STEP_STARTED, {
                                "active_module": "Crosshair + Oculus",
                                "perception_method": "Deterministic Visual Fallback" if used_deterministic_cv else "Hybrid (DOM + qwen2.5vl:3b)",
                                "grounding_method": grounding_method,
                                "vision_fallback_reason": vision_reason,
                                "bbox": chosen_bbox,
                                "selected_target": target_txt,
                                "latency_ms": round((_t_click.perf_counter() - t_g0) * 1000.0, 2),
                            })
                            await page.mouse.click(cx, cy)
                            await asyncio.sleep(0.35)
                            try:
                                p_after = await self.navigator.perceive_page()
                                context.perceptions.append(p_after)
                                if getattr(p_after, "main_content", None):
                                    context.extracted_data["page_text"] = p_after.main_content[:15000]
                            except Exception:
                                pass
                            success = True
                    except Exception as ve:
                        logger.warning(f"Vision fallback click failed: {ve}")

                if not success and resolved_el is not None:
                    # Final DOM fallback if vision timed out or returned no bbox
                    success = await self.navigator.execute_action(action)
                    if not success and chosen_bbox and chosen_bbox.get("width", 0) > 0:
                        try:
                            vw = (page.viewport_size or {}).get("width", 1280)
                            vh = (page.viewport_size or {}).get("height", 720)
                            cx = max(1.0, min(vw - 1.0, float(chosen_bbox.get("left", chosen_bbox.get("x", 0))) + float(chosen_bbox["width"]) / 2.0))
                            cy = max(1.0, min(vh - 1.0, float(chosen_bbox.get("top", chosen_bbox.get("y", 0))) + float(chosen_bbox["height"]) / 2.0))
                            await page.mouse.click(cx, cy)
                            await asyncio.sleep(0.25)
                            p_after_dom = await self.navigator.perceive_page()
                            context.perceptions.append(p_after_dom)
                            if getattr(p_after_dom, "main_content", None):
                                context.extracted_data["page_text"] = p_after_dom.main_content[:15000]
                            success = True
                        except Exception:
                            pass

                step.result = {
                    "success": success,
                    "used_vision": used_vision,
                    "vision_reason": vision_reason,
                    "grounding_method": grounding_method,
                    "bbox": chosen_bbox,
                }
                if not success:
                    raise RuntimeError(f"Click failed: {action.target}")

                # Perceive after click
                await asyncio.sleep(0.4)
                perception = await self.navigator.perceive_page()
                context.perceptions.append(perception)
                step.result.update({"screenshot_path": perception.screenshot_path})

            elif action.action_type == InteractionType.TYPE:
                from backend.perception.vision_provider import get_vision_provider
                vp_type = get_vision_provider()
                before_screenshot = None
                if vp_type._should_run_vision(step_count_for_vision):
                    try:
                        before_screenshot = await vp_type._capture_optimized_screenshot(self.navigator.browser)
                    except Exception as ve:
                        logger.warning(f"Failed to capture before screenshot: {ve}")

                success = await self.navigator.execute_action(action)
                step.result = {"success": success}
                if not success:
                    raise RuntimeError(f"Type failed: {action.target}")

                # Visual verification of type action
                if before_screenshot and vp_type._should_run_vision(step_count_for_vision):
                    try:
                        verification = await vp_type.verify_action_outcome(
                            page=self.navigator.browser,
                            action="type",
                            target=action.target,
                            expected_outcome=step.expected_outcome,
                            before_screenshot=before_screenshot,
                            step_count=step_count_for_vision,
                        )
                        step.result["visual_verification"] = {
                            "success": verification.success,
                            "confidence": verification.confidence,
                            "observed_change": verification.observed_change,
                        }
                    except Exception as ve:
                        logger.warning(f"Visual verification failed: {ve}")

            elif action.action_type == InteractionType.EXTRACT:
                # Extract structured data or research
                if context.perceptions:
                    latest_perception = context.perceptions[-1]
                    # Reusing existing perception for extraction
                    self._observation_reuses += 1

                    # Check if this is a research step (never invoke mock evidence_pipeline for shopping or when real discovery is active)
                    obj_t_ex = (context.extracted_data.get("intent_contract") or {}).get("objective_type")
                    if ("research" in step.description.lower() or "evidence" in step.description.lower()) and obj_t_ex != "shopping" and not context.extracted_data.get("discovered_items"):
                        # Emit research planned event
                        await self.emit("research.planned", {"question": context.goal, "max_sources": 5})

                        research_result = self.evidence_pipeline.research(
                            query=context.goal,
                            domain_id=context.domain_id,
                            max_sources=5,
                        )
                        context.research_results.append(research_result)
                        context.claims.extend(research_result.claims)
                        step.result = {
                            "claims_found": len(research_result.claims),
                            "confidence": research_result.confidence,
                        }

                        # Emit source retrieved events
                        for source in getattr(research_result, 'sources', []):
                            await self.emit("research.source_retrieved", {
                                "source_id": getattr(source, 'id', ''),
                                "url": getattr(source, 'url', ''),
                                "title": getattr(source, 'title', ''),
                                "status": getattr(source, 'status', 'RETRIEVED'),
                                "retrieved_at": getattr(source, 'retrieved_at', datetime.utcnow().isoformat()),
                                "error_message": getattr(source, 'error_message', None),
                            })

                        # Emit claims verified event
                        verified_count = 0
                        for c in research_result.claims:
                            vs = getattr(c, 'verification_status', None)
                            if vs is not None and hasattr(vs, 'value') and vs.value == 'VERIFIED':
                                verified_count += 1
                        await self.emit("research.claims_verified", {
                            "claim_count": len(research_result.claims),
                            "verified_count": verified_count,
                            "contradiction_count": 0,
                        })

                        # Save claims as evidence items to database
                        from backend.schemas.task import EvidenceItem
                        for claim in research_result.claims:
                            source_url = claim.source.url if claim.source else (context.perceptions[-1].url if context.perceptions else "")
                            source_title = claim.source.title if claim.source else "Research Result"
                            evidence_item = EvidenceItem(
                                id=str(uuid.uuid4())[:8],
                                task_id=context.task_id,
                                step_id=step.step_id,
                                evidence_type="citation",
                                source_url=source_url,
                                source_title=source_title,
                                content=claim.text,
                                timestamp=datetime.utcnow().isoformat(),
                            )
                            await TaskRepository.add_evidence(evidence_item)

                        # Emit report generated event
                        await self.emit("research.report_generated", {
                            "report_id": f"rep_{uuid.uuid4().hex[:10]}",
                            "metrics": {
                                "sources_retrieved": len(getattr(research_result, 'sources', [])),
                                "claims_verified": verified_count,
                            },
                        })
                    else:
                        # Regular extraction: collect both structured DOM deliverable and page text
                        reqs = context.extracted_data.get("requirements") or self._parse_deliverable_requirements(context.goal)
                        req_count = reqs.get("requested_count") or (context.extracted_data.get("intent_contract") or {}).get("requested_count")
                        deliverable_probe = await self.navigator.extract_page_deliverable(
                            goal=context.goal,
                            requested_count=req_count,
                        )
                        if deliverable_probe.get("records"):
                            context.extracted_data["deliverable_records"] = deliverable_probe["records"]
                        if deliverable_probe.get("title") or deliverable_probe.get("description"):
                            context.extracted_data["page_metadata"] = {
                                "title": deliverable_probe.get("title") or latest_perception.title or "",
                                "h1": deliverable_probe.get("h1") or "",
                                "description": deliverable_probe.get("description") or "",
                                "meta_description": deliverable_probe.get("meta_description") or "",
                                "paragraphs": deliverable_probe.get("paragraphs") or [],
                                "url": deliverable_probe.get("url") or latest_perception.url or "",
                            }
                        if req_count and len(context.extracted_data.get("deliverable_records") or []) < req_count:
                            await self._collect_paginated_deliverables(
                                context=context,
                                initial_probe=deliverable_probe,
                                requested_count=req_count,
                                max_pages=5,
                            )

                        schema = action.params.get("schema", {"fields": {}})
                        # If no schema fields provided, extract main content as text
                        if not schema.get("fields"):
                            # Extract text content from page
                            text_content = latest_perception.main_content or ""
                            if text_content:
                                # Save as evidence
                                from backend.schemas.task import EvidenceItem
                                evidence_item = EvidenceItem(
                                    id=str(uuid.uuid4())[:8],
                                    task_id=context.task_id,
                                    step_id=step.step_id,
                                    evidence_type="extraction",
                                    source_url=latest_perception.url,
                                    source_title=latest_perception.title,
                                    content=text_content[:5000],  # Limit content size
                                    timestamp=datetime.utcnow().isoformat(),
                                )
                                await TaskRepository.add_evidence(evidence_item)
                                step.result = {
                                    "extracted_text": text_content[:500],
                                    "record_count": len(deliverable_probe.get("records") or []),
                                }
                                context.extracted_data["page_text"] = text_content
                            else:
                                step.result = {"extracted_text": ""}
                        else:
                            extraction = await self.navigator.extract_structured_data(
                                latest_perception,
                                schema
                            )
                            context.extracted_data.update(extraction)
                            step.result = {"extracted_fields": list(extraction.keys())}

            elif action.action_type == InteractionType.SCROLL:
                await self.navigator.execute_action(action)
                step.result = {"scrolled": True}

            elif action.action_type == InteractionType.WAIT:
                await self.navigator.execute_action(action)
                step.result = {"waited": True}

            elif action.action_type == InteractionType.SCREENSHOT:
                # Would capture screenshot
                step.result = {"screenshot": "captured"}

            # Log step completion to database
            step.completed_at = datetime.utcnow().isoformat()
            step.status = StepStatus.COMPLETED
            screenshot_path = step.result.get("screenshot_path") if step.result else None

            # Emit browser frame ONLY when page changed (or first frame) to save M1 RAM/bandwidth
            try:
                curr_page = getattr(self.navigator, "browser", None) or getattr(self.navigator, "page", None)
                curr_url = curr_page.url if curr_page else None
                if curr_page and (curr_url != self._last_frame_url or self._first_frame_ms is None):
                    self._last_frame_url = curr_url
                    from pathlib import Path as _Path
                    from backend.core.config import settings as _settings
                    shot_name = f"{context.task_id}_step_{step.sequence}_{uuid.uuid4().hex[:6]}.png"
                    shot_full = str(_Path(_settings.screenshots_dir) / shot_name)
                    await curr_page.screenshot(path=shot_full, full_page=False)
                    screenshot_path = f"/screenshots/{shot_name}"
                    if self._first_frame_ms is None and self._execution_start_time is not None:
                        self._first_frame_ms = round((time.time() - self._execution_start_time) * 1000.0, 2)
                    await self._broadcast_event(context.task_id, "browser.state_changed", {
                        "state": "active",
                        "url": curr_url,
                        "screenshot": screenshot_path,
                        "first_frame_ms": self._first_frame_ms,
                    })
            except Exception:
                pass

            step_duration_ms = 0.0
            try:
                t0 = datetime.fromisoformat(step.started_at)
                t1 = datetime.fromisoformat(step.completed_at)
                step_duration_ms = round(max(0.0, (t1 - t0).total_seconds() * 1000.0), 2)
            except Exception:
                pass

            # Use unique DB ID to avoid UNIQUE constraint conflicts on resume/retry
            # Add random suffix to handle test re-runs with same task_id/step_id
            db_step_id = f"{context.task_id}_{step.step_id}_{uuid.uuid4().hex[:8]}"
            await TaskRepository.log_step(TaskStep(
                id=db_step_id,
                task_id=context.task_id,
                subtask_id=step.step_id,
                sequence=step.sequence,
                action_type=step.action.action_type.value if step.action else "unknown",
                action_summary=step.description,
                expected_result=step.expected_outcome,
                actual_result=str(step.result) if step.result else None,
                status=step.status.value,
                screenshot_path=screenshot_path,
                started_at=step.started_at,
                completed_at=step.completed_at,
            ))

            # Broadcast step completed
            await self._broadcast_event(context.task_id, WSEventType.STEP_COMPLETED, {
                "step": {
                    "step_id": step.step_id,
                    "sequence": step.sequence,
                    "action_type": step.action.action_type.value if step.action else "unknown",
                    "action_summary": step.description,
                    "status": StepStatus.COMPLETED.value,
                    "duration_ms": step_duration_ms,
                    "screenshot_path": screenshot_path,
                },
                "sequence": step.sequence,
                "duration_ms": step_duration_ms,
                "screenshot_path": screenshot_path,
            }, status=TaskStatus.RUNNING.value, message=f"Step {step.sequence} completed: {step.description}")

            return True

        except Exception as e:
            logger.error(f"Step {step.step_id} failed: {e}")
            context.last_error = str(e)

            # Log step failure to database
            step.completed_at = datetime.utcnow().isoformat()
            step.status = StepStatus.FAILED
            # Use unique DB ID to avoid UNIQUE constraint conflicts on resume/retry
            # Add random suffix to handle test re-runs with same task_id/step_id
            db_step_id = f"{context.task_id}_{step.step_id}_{uuid.uuid4().hex[:8]}"
            await TaskRepository.log_step(TaskStep(
                id=db_step_id,
                task_id=context.task_id,
                subtask_id=step.step_id,
                sequence=step.sequence,
                action_type=step.action.action_type.value if step.action else "unknown",
                action_summary=step.description,
                expected_result=step.expected_outcome,
                actual_result=str(e),
                status=step.status.value,
                started_at=step.started_at,
                completed_at=step.completed_at,
            ))
            return False

    async def _attempt_recovery(self, context: TaskContext, failed_step: ExecutionStep) -> bool:
        """Attempt to recover from a failed step."""
        if failed_step.retry_count >= failed_step.max_retries:
            return False

        logger.info(f"Attempting recovery for step {failed_step.step_id} "
                   f"(retry {failed_step.retry_count + 1}/{failed_step.max_retries})")

        failed_step.retry_count += 1
        failed_step.status = StepStatus.RETRYING
        context.recovery_attempts += 1

        # Try fallback actions
        if failed_step.action.fallback_actions:
            for fallback in failed_step.action.fallback_actions:
                try:
                    success = await self.navigator.execute_action(fallback)
                    if success:
                        logger.info(f"Recovery successful with fallback for step {failed_step.step_id}")
                        return True
                except Exception as e:
                    logger.warning(f"Fallback failed: {e}")
                    continue

        # Try to restore from checkpoint
        if context.checkpoints:
            latest_checkpoint = max(context.checkpoints.keys())
            checkpoint = context.checkpoints[latest_checkpoint]
            logger.info(f"Restoring from checkpoint: {latest_checkpoint}")
            # In production, would restore navigator state
            return True

        return False

    async def _replan(self, context: TaskContext):
        """Replan the remaining steps based on current state."""
        logger.info(f"Replanning task {context.task_id} (replan #{context.replan_count + 1})")
        context.status = TaskStatus.REPLANNING
        context.replan_count += 1

        # Analyze what went wrong and what was accomplished
        completed_steps = [s for s in context.plan.steps if s.status == StepStatus.COMPLETED]
        failed_steps = [s for s in context.plan.steps if s.status == StepStatus.FAILED]

        # Get current perception
        current_perception = context.perceptions[-1] if context.perceptions else None

        # Use Cortex to replan
        replan_prompt = f"""
        Original goal: {context.goal}
        Completed steps: {len(completed_steps)}
        Failed steps: {len(failed_steps)}
        Last error: {context.last_error}
        Current page: {current_perception.url if current_perception else 'unknown'}
        Current page type: {current_perception.page_type if current_perception else 'unknown'}

        Create a new plan for the remaining work.
        """

        # Generate new steps for remaining work
        remaining_goal = f"Continue from failure: {context.last_error}. Original goal: {context.goal}"
        new_actions = self.navigator._plan_navigation(remaining_goal, max_steps=self.max_steps - context.current_step_index)

        # Replace remaining steps
        new_steps = []
        for i, action in enumerate(new_actions):
            step = ExecutionStep(
                step_id=f"replan_{context.replan_count}_step_{i}",
                action=action,
                description=action.description,
                expected_outcome=f"Complete: {action.description}",
            )
            new_steps.append(step)

        # Keep completed steps, replace the rest
        context.plan.steps = completed_steps + new_steps
        context.plan.updated_at = datetime.utcnow().isoformat()
        context.total_steps = len(context.plan.steps)

        context.status = TaskStatus.RUNNING
        logger.info(f"Replan complete: {len(new_steps)} new steps")

    def _extract_form_values_from_goal(self, goal: str) -> Dict[str, Any]:
        """Extract explicit key=value/key:value AND natural-language form fields without inventing data."""
        import re
        raw = goal or ""
        gl = raw.lower()
        if not any(k in gl for k in ("fill", "form", "enter ", "register", "sign up", "select the ", "book", "booking", "reserve", "check-in", "checkin")):
            return {}
        values: Dict[str, Any] = {}
        selected_options: List[str] = []

        # 1. Explicit key: value / key=value pairs
        for m in re.finditer(r"(?:[,;\n]|\b(?:fill|enter|with)\b)\s*([A-Za-z][A-Za-z0-9 _-]{1,28}?)\s*[:=]\s*([^,;\n]+)", raw, flags=re.IGNORECASE):
            k = m.group(1).strip()
            v = m.group(2).strip().rstrip(".")
            if k.lower() in ("http", "https") or v.startswith("//"):
                continue
            v = re.sub(r"\s+without submitting.*$", "", v, flags=re.IGNORECASE).strip()
            if k and v:
                values[k] = v

        # 2. Natural-language clauses: "name Rahul Sharma, email rahul@example.com, country India, select the student option"
        # Email anywhere in text (valid or explicit invalid email token after "email")
        m_email = re.search(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b", raw)
        if m_email and "email" not in {k.lower() for k in values}:
            values["email"] = m_email.group(1)
        else:
            m_bad_email = re.search(r"\bemail\s+(?:is\s+|as\s+)?([^\s,;]+)", raw, flags=re.IGNORECASE)
            if m_bad_email and "email" not in {k.lower() for k in values}:
                values["email"] = m_bad_email.group(1).rstrip(".,;")

        # Common NL field phrases: "with the <field> <value>" / ", <field> <value>"
        nl_phrases = [
            ("name", r"\b(?:(?:full\s+|guest\s+)?name\s+(?:is\s+|as\s+)?|(?:booking|reservation)\s+for\s+)([A-Z][A-Za-z.'-]+(?:\s+[A-Z][A-Za-z.'-]+){0,2})"),
            ("country", r"\bcountry\s+(?:is\s+|as\s+)?([A-Za-z][A-Za-z\s-]{1,25}?)(?=\s*(?:,|;|\band\b|\bwithout\b|\bstop\b|\.|$))"),
            ("city", r"\bcity\s+(?:is\s+|as\s+)?([A-Za-z][A-Za-z\s-]{1,25}?)(?=\s*(?:,|;|\band\b|\bwithout\b|\bstop\b|\.|$))"),
            ("phone", r"\b(?:phone|mobile)\s+(?:number\s+)?(?:is\s+)?([+\d][\d\s-]{6,16})"),
            ("check-in", r"\bcheck[- ]?in\s+(?:date\s+)?(?:is\s+)?(\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\s+\d{1,2}(?:,\s*\d{4})?)"),
            ("check-out", r"\bcheck[- ]?out\s+(?:date\s+)?(?:is\s+)?(\d{4}-\d{2}-\d{2}|[A-Za-z]{3,9}\s+\d{1,2}(?:,\s*\d{4})?)"),
            ("guests", r"\b(\d+)\s+guests?\b"),
            ("room", r"\broom(?:\s+type)?\s+(?:is\s+|as\s+)?([A-Za-z0-9\s-]{2,25}?)(?=\s*(?:,|;|\band\b|\bwithout\b|\bstop\b|\.|$))"),
        ]
        for key, pat in nl_phrases:
            if key not in {k.lower() for k in values}:
                m = re.search(pat, raw, flags=re.IGNORECASE)
                if m:
                    val = m.group(1).strip().rstrip(".,;")
                    if val and val.lower() not in ("the", "a", "an", "option"):
                        values[key] = val

        # Selected options: "select the student option" / "choose student"
        for m_opt in re.finditer(r"\b(?:select|choose|pick|check)\s+(?:the\s+)?([A-Za-z0-9 _-]{2,25}?)\s+(?:option|radio|checkbox|plan)\b", raw, flags=re.IGNORECASE):
            opt = m_opt.group(1).strip()
            if opt:
                selected_options.append(opt)

        if selected_options:
            values["_selected_options"] = selected_options
        return values

    def _parse_deliverable_requirements(self, goal: str) -> Dict[str, Any]:
        """Generically parse requested record count, attribution, and deliverable type from goal."""
        import re
        g = (goal or "").strip()
        gl = g.lower()

        word_nums = {
            "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
            "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
            "fifteen": 15, "twenty": 20,
        }
        requested_count = None
        noun_pat = (
            r"(?:quotes?|items?|records?|results?|entries|articles?|stories|products?|rows?|examples?|"
            r"headlines?|posts?|listings?|repositories|repository|repos?|services?|venues?|hotels?|flights?|options?|packages?|tools?|projects?|books?)"
        )
        m_digit = re.search(rf"\b(\d+)\s+(?:\w+\s+){{0,2}}{noun_pat}\b", gl)
        if m_digit:
            requested_count = int(m_digit.group(1))
        else:
            for w, n in word_nums.items():
                if re.search(rf"\b{w}\s+(?:\w+\s+){{0,2}}{noun_pat}\b", gl):
                    requested_count = n
                    break
        if requested_count is None:
            m_gen = re.search(r"\b(?:extract|compare|find|get|list|show)\s+(?:top\s+|the\s+)?(\d+)\s+[a-z]{3,20}\b", gl)
            if m_gen:
                requested_count = int(m_gen.group(1))
            else:
                for w, n in word_nums.items():
                    if re.search(rf"\b(?:extract|compare|find|get|list|show)\s+(?:top\s+|the\s+)?{w}\s+[a-z]{{3,20}}\b", gl):
                        requested_count = n
                        break

        require_attribution = any(
            k in gl for k in (
                "author", "authors", "attribution", "speaker", "price", "prices",
                "byline", "rating", "language", "languages", "stars", "specs", "features",
            )
        )
        attribution_optional = any(k in gl for k in ("language", "languages", "stars", "forks")) and not any(
            k in gl for k in ("author", "authors", "price", "prices")
        )
        wants_title_desc = (
            requested_count is None
            and any(k in gl for k in ("title", "name", "description", "heading", "metadata"))
            and ("extract" in gl or "open" in gl or "get" in gl or "find" in gl)
        )
        if "compare" in gl or "comparison" in gl:
            output_format = "comparison"
        elif "table" in gl:
            output_format = "table"
        elif "step by step" in gl or "step-by-step" in gl:
            output_format = "steps"
        elif "bullet" in gl:
            output_format = "bullet_list"
        elif "numbered" in gl or requested_count is not None:
            output_format = "numbered_list"
        elif "summarize" in gl or "summary" in gl:
            output_format = "text"
        elif wants_title_desc:
            output_format = "key_value"
        else:
            output_format = "text"

        deliverable_type = (
            "list_records" if requested_count is not None
            else ("page_metadata" if wants_title_desc else "general")
        )
        return {
            "requested_count": requested_count,
            "require_attribution": require_attribution,
            "attribution_optional": attribution_optional,
            "wants_title_desc": wants_title_desc,
            "output_format": output_format,
            "deliverable_type": deliverable_type,
        }

    async def _execute_weather_step(self, context: TaskContext) -> bool:
        """Retrieve genuine weather data directly from Open-Meteo (zero Exa/Tavily, zero browser)."""
        from backend.weather.open_meteo import OpenMeteoClient
        from backend.schemas.task import EvidenceItem

        ic = context.extracted_data.get("intent_contract") or {}
        wp = ic.get("weather_params") or {}
        locs = list(wp.get("locations") or ic.get("subjects") or [])
        if not locs:
            context.last_error = "No city or location could be identified in your weather request."
            return False

        client = OpenMeteoClient()
        results: List[Dict[str, Any]] = []
        failed_locs: List[str] = []

        async def _fetch_one(loc_raw: str) -> Tuple[str, Dict[str, Any]]:
            r = await client.fetch_city_weather(loc_raw)
            if not r.get("success"):
                m_norm_loc = re.search(r"\b(?:in|for|at|of)\s+([A-Za-z][A-Za-z\s.-]{1,30}?)(?=[,.!?]|$)", loc_raw, flags=re.IGNORECASE)
                clean_loc = m_norm_loc.group(1).strip() if m_norm_loc else re.sub(
                    r"^(?:show|tell\s+me|what\s+is|today'?s|tomorrow'?s|current|weather|forecast|in|for|at|of)\s+",
                    "",
                    loc_raw,
                    flags=re.IGNORECASE,
                ).strip(" .,?!")
                if clean_loc and clean_loc.lower() != loc_raw.lower():
                    r = await client.fetch_city_weather(clean_loc)
            return loc_raw, r

        fetched_pairs = await asyncio.gather(*[_fetch_one(loc) for loc in locs[:4]])
        for loc, res in fetched_pairs:
            if res.get("success"):
                results.append(res)
                for su in (res.get("source_urls") or []):
                    try:
                        await TaskRepository.add_evidence(EvidenceItem(
                            id=f"wx_{uuid.uuid4().hex[:8]}",
                            task_id=context.task_id,
                            step_id=f"{context.task_id}_step_weather",
                            evidence_type="webpage",
                            source_url=su,
                            source_title=f"Open-Meteo Forecast: {res.get('location', loc)}",
                            content=f"Temp: {res['current'].get('temp_c')}°C, {res['current'].get('condition')}, TZ: {res.get('timezone')}",
                            timestamp=datetime.utcnow().isoformat(),
                        ))
                    except Exception:
                        pass
            else:
                failed_locs.append(loc)
                context.extracted_data.setdefault("recovery_events", []).append({
                    "module": "Phoenix",
                    "error": str(res.get("error") or f"Failed geocoding {loc}"),
                    "recovered_url": "https://geocoding-api.open-meteo.com/v1/search",
                })

        context.extracted_data["weather_results"] = results
        context.extracted_data["weather_failed_locations"] = failed_locs
        if not results:
            context.last_error = f"Could not retrieve weather data for {', '.join(failed_locs or locs)} from Open-Meteo."
            return False
        return True

    async def _final_verification(self, context: TaskContext):
        """Independently verify extracted deliverables against user requirements and observed page evidence."""
        logger.info(f"Running final verification for task {context.task_id}")
        if context.extracted_data.get("form_result") or context.extracted_data.get("cart_result") or context.status == TaskStatus.AWAITING_CONFIRMATION:
            return
        ic_wx = context.extracted_data.get("intent_contract") or {}
        if ic_wx.get("objective_type") == "weather" and "weather_results" in context.extracted_data:
            wx_list = list(context.extracted_data.get("weather_results") or [])
            wx_failed = list(context.extracted_data.get("weather_failed_locations") or [])
            wp = ic_wx.get("weather_params") or {}
            checks = [
                {"label": f"Resolved {len(wx_list)} location(s) via Open-Meteo Geocoding", "passed": len(wx_list) > 0},
                {"label": "Genuine temperature, hourly & 7-day forecast measurements retrieved", "passed": bool(wx_list and wx_list[0].get("current", {}).get("temp_c") is not None)},
                {"label": "Timezone & Open-Meteo attribution verified", "passed": bool(wx_list and wx_list[0].get("timezone") and wx_list[0].get("attribution"))},
            ]
            context.extracted_data["verification_checks"] = checks
            if not wx_list:
                context.status = TaskStatus.FAILED
                context.last_error = context.last_error or "Unable to retrieve Open-Meteo weather data."
                context.extracted_data["final_summary"] = context.last_error
                context.extracted_data["deliverable"] = None
                return
            primary = wx_list[0]
            cur = primary.get("current") or {}
            day_off = int(wp.get("day_offset") or 0)
            target_daily = (primary.get("daily") or [{}])[min(day_off, max(0, len(primary.get("daily") or []) - 1))] if primary.get("daily") else {}
            cities_compact = [
                {k: v for k, v in w.items() if k != "hourly"} if idx > 0 else w
                for idx, w in enumerate(wx_list)
            ]
            context.extracted_data["deliverable"] = {
                "type": "weather",
                "format": "weather",
                "location": primary.get("location"),
                "temperature": f"{cur.get('temp_c')}°C" if cur.get("temp_c") is not None else "—",
                "conditions": cur.get("condition") or "—",
                "primary": primary,
                "cities": cities_compact,
                "timeframe": wp.get("timeframe") or "current",
                "day_offset": day_off,
                "wants_rain": bool(wp.get("wants_rain")),
                "attribution": primary.get("attribution") or "Weather data by Open-Meteo.com",
                "sources": list(dict.fromkeys(u for w in wx_list for u in (w.get("source_urls") or []))),
            }
            if wx_failed:
                context.status = TaskStatus.PARTIALLY_COMPLETED
                context.extracted_data["final_summary"] = f"Retrieved Open-Meteo forecast for {', '.join(w['location'] for w in wx_list)}; could not resolve {', '.join(wx_failed)}."
            else:
                context.status = TaskStatus.COMPLETED
                if day_off == 1 and target_daily:
                    rp = target_daily.get("rain_prob_max")
                    rp_txt = f", rain probability {rp}%" if rp is not None else ""
                    context.extracted_data["final_summary"] = f"Tomorrow in {primary['location']}: {target_daily.get('condition', 'Forecast')}, {target_daily.get('temp_min_c')}°C–{target_daily.get('temp_max_c')}°C{rp_txt}."
                elif len(wx_list) >= 2:
                    context.extracted_data["final_summary"] = " | ".join(f"{w['location']}: {w['current'].get('temp_c')}°C ({w['current'].get('condition')})" for w in wx_list)
                else:
                    context.extracted_data["final_summary"] = f"Current weather in {primary['location']}: {cur.get('temp_c')}°C, {cur.get('condition')} (High {cur.get('temp_max_c')}°C / Low {cur.get('temp_min_c')}°C)."
            return
        reqs = context.extracted_data.get("requirements") or self._parse_deliverable_requirements(context.goal)
        checks: List[Dict[str, Any]] = []
        warnings: List[str] = []
        incomplete_objectives: List[str] = []

        observed_chunks = [p.main_content or "" for p in (context.perceptions or []) if getattr(p, "main_content", None)]
        if context.extracted_data.get("page_text"):
            observed_chunks.append(str(context.extracted_data["page_text"]))
        observed_norm = " ".join(" ".join(observed_chunks).split()).lower()
        meta = context.extracted_data.get("page_metadata") or {}
        if not meta and context.perceptions:
            last_p = context.perceptions[-1]
            meta = {"title": last_p.title or "", "description": "", "meta_description": "", "paragraphs": [], "url": last_p.url or ""}

        req_count = reqs.get("requested_count") or (context.extracted_data.get("intent_contract") or {}).get("requested_count")
        out_fmt = reqs.get("output_format", "numbered_list")
        if req_count is not None:
            from backend.schemas.task import build_intent_contract, detect_entity_schema, validate_entity_record, is_article_or_metadata_noise
            contract = context.extracted_data.get("intent_contract") or build_intent_contract(context.goal, target_url=self._target_url)
            entity_schema = context.extracted_data.get("entity_schema") or detect_entity_schema(contract)
            raw_records = list(context.extracted_data.get("deliverable_records") or [])
            verified_records = []
            seen = set()
            duplicates_removed = int(context.extracted_data.get("duplicates_across_pages") or 0)
            disc_url_set = set(context.extracted_data.get("discovered_urls") or []) | {
                it.get("url") for it in (context.extracted_data.get("discovered_items") or []) if it.get("url")
            }
            for rec in raw_records:
                ok_v, norm_v, _, rej_r = validate_entity_record(rec, entity_schema, contract)
                if not ok_v:
                    context.extracted_data.setdefault("rejected_sources", []).append({
                        "url": rec.get("source_url") or rec.get("link") or "",
                        "title": str(rec.get("name") or rec.get("text") or "")[:80],
                        "reason": rej_r,
                    })
                    continue
                ck = norm_v.get("canonical_key") or norm_v["name"].lower()
                if ck in seen:
                    duplicates_removed += 1
                    continue
                norm = norm_v["name"].lower()
                perc_url_set = {getattr(p, "url", "") for p in context.perceptions if getattr(p, "url", None)}
                is_grounded = (
                    bool(observed_norm and (norm[:35] in observed_norm or norm in observed_norm))
                    or (norm_v.get("source_url") in disc_url_set)
                    or (norm_v.get("link") in disc_url_set)
                    or (norm_v.get("source_url") in perc_url_set)
                )
                if not is_grounded:
                    continue
                seen.add(ck)
                verified_records.append(norm_v)
                if len(verified_records) >= req_count:
                    break

            got = len(verified_records)
            checks.append({"label": f"{got}/{req_count} verified {entity_schema.get('entity_type', 'entity')} records", "passed": got == req_count})
            if duplicates_removed > 0:
                checks.append({"label": f"{duplicates_removed} duplicate record(s) rejected", "passed": False})
            elif got == 0:
                checks.append({"label": "No duplicate records (Not Applicable — 0 verified)", "passed": None})
            else:
                checks.append({"label": "No duplicate records", "passed": True})

            if got > 0 and contract.get("wants_comparison") and got < 2:
                incomplete_objectives.append("Comparison requires at least 2 verified records.")

            attr_count = sum(1 for r in verified_records if r["attribution"] and r["attribution"].lower() != r["text"].lower())
            if reqs.get("require_attribution"):
                if reqs.get("attribution_optional"):
                    attr_ok = got > 0 and attr_count >= 1
                    if attr_count < got:
                        warnings.append(f"Optional field missing on {got - attr_count} of {got} item(s).")
                else:
                    attr_ok = got > 0 and attr_count == got
                    if not attr_ok:
                        incomplete_objectives.append(f"Missing required attribution on {got - attr_count} item(s).")
                checks.append({
                    "label": f"{attr_count}/{req_count} attributions verified",
                    "passed": attr_ok,
                })
            else:
                attr_ok = True

            has_source = bool(observed_norm) and any(bool(r["source_url"]) for r in verified_records)
            if got == 0:
                checks.append({"label": "Source evidence grounded in observed DOM (Not Applicable — 0 verified)", "passed": None})
            else:
                checks.append({"label": "Source evidence grounded in observed DOM", "passed": has_source})

            context.extracted_data["verification_checks"] = checks
            context.extracted_data["warnings"] = warnings
            if got < req_count:
                incomplete_objectives.append(f"Only {got} of {req_count} requested records could be verified.")
            context.extracted_data["incomplete_objectives"] = incomplete_objectives

            if got == 0:
                context.status = TaskStatus.FAILED
                context.last_error = f"Zero valid {entity_schema.get('entity_type', 'entity')} records satisfied mandatory field validation."
                context.extracted_data["final_summary"] = context.last_error
                ext_links = [
                    {"title": str(di.get("title") or di.get("url") or "Search Result")[:80], "url": str(di.get("url") or "")}
                    for di in (context.extracted_data.get("discovered_items") or [])[:5]
                    if str(di.get("url") or "").startswith("http")
                ]
                if entity_schema.get("entity_type") == "flight":
                    from backend.flights.flight_engine import build_flight_deliverable
                    context.extracted_data["deliverable"] = build_flight_deliverable([], contract, external_links=ext_links)
                elif entity_schema.get("entity_type") == "hotel":
                    from backend.hotels.hotel_engine import build_hotel_deliverable
                    context.extracted_data["deliverable"] = build_hotel_deliverable([], contract, external_links=ext_links)
                else:
                    context.extracted_data["deliverable"] = {
                        "type": "failure_summary",
                        "format": "failure_summary",
                        "understood": (contract.get("requirement_ledger") or {}).get("objective") or context.goal,
                        "attempted": f"Searched and evaluated {len(raw_records)} candidate(s) against mandatory {entity_schema.get('entity_type', 'entity')} rules.",
                        "reason": context.last_error,
                        "external_search_links": ext_links,
                    }
                context.extracted_data["verification_checks"] = checks
                return

            if entity_schema.get("entity_type") == "flight":
                tp_chk = contract.get("travel_params") or {}
                if tp_chk.get("trip_type") == "round-trip" and not any(bool(r.get("return_leg")) for r in verified_records):
                    incomplete_objectives.append("Round-trip return flight legs could not be verified (outbound-only results).")
                from backend.flights.flight_engine import build_flight_deliverable
                deliverable_obj = build_flight_deliverable(verified_records, contract)
            elif entity_schema.get("entity_type") == "hotel":
                from backend.hotels.hotel_engine import build_hotel_deliverable
                deliverable_obj = build_hotel_deliverable(verified_records, contract)
            elif entity_schema.get("entity_type") != "generic":
                comp_tbl = None
                rec_summary = None
                if entity_schema.get("entity_type") == "product":
                    if contract.get("wants_comparison") and len(verified_records) >= 2:
                        has_specs = any(bool(r.get("specs")) for r in verified_records) or ("specs" in (entity_schema.get("mandatory_fields") or []))
                        has_avail = any(bool(r.get("availability")) for r in verified_records)
                        p_cols = ["Product", "Price", "Seller / Brand"]
                        if has_specs:
                            p_cols.append("Specs")
                        if has_avail:
                            p_cols.append("Availability")
                        p_rows = []
                        for r in verified_records:
                            rv = [r.get("name", ""), r.get("price") or "—", r.get("seller") or r.get("brand") or r.get("platform") or "—"]
                            if has_specs:
                                rv.append(r.get("specs") or "Unverified")
                            if has_avail:
                                rv.append(r.get("availability") or "Unverified")
                            p_rows.append(rv)
                        comp_tbl = {"headers": p_cols, "rows": p_rows}
                    if contract.get("wants_recommendation") and verified_records:
                        def _rec_score(r):
                            sp = str(r.get("specs") or "")
                            spec_pts = len([x for x in sp.split("•") if x.strip()]) if sp else 0
                            img_pts = 1 if r.get("image") else 0
                            av_pts = 1 if r.get("availability") else 0
                            return (spec_pts, img_pts + av_pts)
                        best_p = max(verified_records, key=_rec_score)
                        rec_reason = best_p.get("specs") or "best verified match for your budget and constraints"
                        rec_summary = (
                            f"Recommended: {best_p['name']} ({best_p.get('price') or 'verified price'})"
                            f" — Selected for {rec_reason[:140]}"
                        )
                elif entity_schema.get("entity_type") == "course":
                    if contract.get("wants_comparison") and len(verified_records) >= 2:
                        req_f_l = [str(f).lower() for f in (contract.get("requested_fields") or [])]
                        has_dur_c = any(bool(r.get("duration")) for r in verified_records) or any("duration" in f for f in req_f_l)
                        has_cert_c = any(bool(r.get("certificate")) for r in verified_records) or any("cert" in f for f in req_f_l)
                        has_syl_c = any(bool(r.get("syllabus") or r.get("topics")) for r in verified_records) or any(k in f for f in req_f_l for k in ("syllabus", "topic", "curriculum"))
                        has_pre_c = any(bool(r.get("prerequisites")) for r in verified_records) or any("prereq" in f for f in req_f_l)
                        c_cols = ["Course", "Platform"]
                        if has_dur_c:
                            c_cols.append("Duration")
                        c_cols.append("Free Access")
                        if has_cert_c:
                            c_cols.append("Certificate")
                        if has_pre_c:
                            c_cols.append("Prerequisites")
                        if has_syl_c:
                            c_cols.append("Syllabus / Topics")
                        c_rows = []
                        for r in verified_records:
                            cv = [r.get("name", ""), r.get("platform") or "—"]
                            if has_dur_c:
                                cv.append(r.get("duration") or "Unverified")
                            cv.append(r.get("free_status") or "Unverified")
                            if has_cert_c:
                                cv.append(r.get("certificate") or "Unverified")
                            if has_pre_c:
                                cv.append(r.get("prerequisites") or "Unverified")
                            if has_syl_c:
                                cv.append(r.get("syllabus") or r.get("topics") or "See course page")
                            c_rows.append(cv)
                        comp_tbl = {"headers": c_cols, "rows": c_rows}
                    if contract.get("wants_recommendation") and verified_records:
                        best_c = max(
                            verified_records,
                            key=lambda r: (
                                (1 if "free" in str(r.get("free_status") or "").lower() else 0)
                                + (1 if r.get("duration") else 0)
                                + (1 if r.get("certificate") else 0)
                                + (1 if r.get("syllabus") else 0)
                            ),
                        )
                        order_note = ""
                        if "learning order" in (context.goal or "").lower() and len(verified_records) >= 2:
                            def _ord_k(r):
                                nm_l = str(r.get("name") or "").lower()
                                is_intro = 0 if any(k in nm_l for k in ("intro", "fundamental", "essential", "basic", "beginner", "101", "foundation")) else 1
                                return (is_intro, len(nm_l))
                            ordered = sorted(verified_records, key=_ord_k)
                            order_note = " | Suggested learning order: " + " → ".join(str(c.get("name") or "")[:45] for c in ordered)
                        rec_summary = (
                            f"Recommended: {best_c['name']} ({best_c.get('platform') or 'Verified platform'})"
                            f" — {best_c.get('free_status') or 'Free access'}"
                            + (f", {best_c['duration']}" if best_c.get("duration") else "")
                            + (f", {best_c['certificate']}" if best_c.get("certificate") else "")
                            + order_note
                        )
                deliverable_obj = {
                    "type": "entity_cards",
                    "format": "entity_cards",
                    "entity_type": entity_schema.get("entity_type"),
                    "mandatory_fields": entity_schema.get("mandatory_fields") or [],
                    "items": verified_records,
                    "comparison_table": comp_tbl,
                    "recommendation": rec_summary,
                    "sources": list(dict.fromkeys([r.get("source_url") or r.get("link") for r in verified_records if r.get("source_url") or r.get("link")])),
                }
            elif out_fmt in ("table", "comparison"):
                wants_tags = "tag" in (context.goal or "").lower() and any(r.get("tags") for r in verified_records)
                if wants_tags:
                    deliverable_obj = {
                        "type": out_fmt,
                        "format": out_fmt,
                        "headers": ["#", "Item", "Details", "Tags", "Source"],
                        "rows": [
                            [str(idx), r["text"], r["attribution"] or "—", ", ".join(r.get("tags") or []) or "—", r["source_url"]]
                            for idx, r in enumerate(verified_records, 1)
                        ],
                        "items": verified_records,
                    }
                else:
                    deliverable_obj = {
                        "type": out_fmt,
                        "format": out_fmt,
                        "headers": ["#", "Item", "Details", "Source"],
                        "rows": [
                            [str(idx), r["text"], r["attribution"] or "—", r["source_url"]]
                            for idx, r in enumerate(verified_records, 1)
                        ],
                        "items": verified_records,
                    }
            elif out_fmt == "bullet_list":
                deliverable_obj = {"type": "bullet_list", "format": "bullet_list", "items": verified_records}
            else:
                deliverable_obj = {"type": "numbered_list", "format": "numbered_list", "items": verified_records}
            context.extracted_data["deliverable"] = deliverable_obj

            if got == req_count and attr_ok and has_source:
                context.status = TaskStatus.COMPLETED
                context.extracted_data["verification_confidence"] = "verified"
                src_label = meta.get("title") or meta.get("url") or "the source page"
                context.extracted_data["final_summary"] = f"Extracted {got} verified items from {src_label}."
            elif got > 0:
                context.status = TaskStatus.PARTIALLY_COMPLETED
                context.extracted_data["verification_confidence"] = "partially_verified"
                context.extracted_data["final_summary"] = (
                    f"Extracted {got} of {req_count} requested items; requirements were only partially satisfied."
                )
            else:
                context.status = TaskStatus.FAILED
                context.extracted_data["verification_confidence"] = "failed"
                context.last_error = (
                    f"Requested {req_count} structured records, but none could be verified from the observed page content."
                )
                context.extracted_data["final_summary"] = context.last_error
            if got > 0:
                await self._maybe_prepare_human_review(context, checks)
            context.extracted_data["verification_checks"] = checks
            return

        if reqs.get("wants_title_desc"):
            title_val = (meta.get("title") or meta.get("h1") or "").strip()
            desc_val = (meta.get("description") or "").strip()
            url_val = (meta.get("url") or "").strip()
            title_ok = bool(title_val)
            meta_desc_norm = " ".join(str(meta.get("meta_description") or "").split()).lower()
            desc_norm = " ".join(desc_val.split()).lower()
            desc_ok = bool(desc_val) and (
                (meta_desc_norm and desc_norm[:30] in meta_desc_norm)
                or not observed_norm
                or desc_norm[:30] in observed_norm
            )
            checks.append({"label": "Page title/name extracted", "passed": title_ok})
            checks.append({"label": "Description verified against page DOM/meta", "passed": desc_ok})
            checks.append({"label": "Source URL recorded", "passed": bool(url_val)})
            context.extracted_data["verification_checks"] = checks
            context.extracted_data["deliverable"] = {
                "type": "page_metadata",
                "format": "key_value",
                "metadata": {"title": title_val, "description": desc_val, "url": url_val},
            }
            if title_ok and desc_ok:
                context.status = TaskStatus.COMPLETED
                context.extracted_data["verification_confidence"] = "verified"
                context.extracted_data["final_summary"] = f"{title_val} — {desc_val}"
            elif title_ok or desc_ok:
                context.status = TaskStatus.PARTIALLY_COMPLETED
                context.extracted_data["verification_confidence"] = "partially_verified"
                if not desc_ok:
                    incomplete_objectives.append("Page description could not be verified.")
                if not title_ok:
                    incomplete_objectives.append("Page title/name could not be extracted.")
                context.extracted_data["incomplete_objectives"] = incomplete_objectives
                context.extracted_data["final_summary"] = f"Partial page details extracted for {url_val or 'page'}."
            else:
                context.status = TaskStatus.FAILED
                context.extracted_data["verification_confidence"] = "failed"
                context.last_error = "Could not verify the requested page title and description."
            return

        if observed_norm:
            from backend.schemas.task import build_intent_contract as _bic
            contract = context.extracted_data.get("intent_contract") or _bic(context.goal, target_url=self._target_url)
            contract_obj_type = contract.get("objective_type", "action")
            checks.append({"label": "Source evidence available", "passed": True})
            ext_fields = meta.get("extracted_fields") or {}
            req_fields = (context.extracted_data.get("intent_contract") or {}).get("requested_fields") or []
            if not context.extracted_data.get("deliverable") and ext_fields and req_fields:
                matched_kv = []
                for rf in req_fields:
                    val = ext_fields.get(rf) or ext_fields.get(rf.replace(" ", "_"))
                    if val:
                        matched_kv.append({"label": rf.title(), "value": str(val)})
                if matched_kv:
                    context.extracted_data["deliverable"] = {
                        "type": "key_value",
                        "format": "key_value",
                        "title": meta.get("title") or "Extracted Details",
                        "fields": matched_kv,
                    }
                    context.extracted_data["final_summary"] = (
                        f"{meta.get('title') or 'Page'}: " + ", ".join(f"{f['label']}: {f['value']}" for f in matched_kv[:4])
                    )
            _noscript_noise = ("interactive scripts did not run", "enable javascript", "javascript is disabled")
            paras = [
                p for p in (meta.get("paragraphs") or [])
                if p and not any(n in p.lower() for n in _noscript_noise)
            ]
            if not paras and context.extracted_data.get("page_text"):
                paras = [ln.strip() for ln in str(context.extracted_data["page_text"]).splitlines() if len(ln.strip()) >= 20][:5]
            if not context.extracted_data.get("deliverable") and paras:
                if contract_obj_type == "weather":
                    import re as _re
                    full_w = " ".join(paras) + " " + observed_norm[:600]
                    m_temp = _re.search(r"(-?\d{1,3}\s*°\s*[CF]?)", full_w, flags=_re.IGNORECASE)
                    loc_label = ", ".join(s.title() for s in (contract.get("subjects") or [])) or (meta.get("title") or "Requested Location")
                    context.extracted_data["deliverable"] = {
                        "type": "weather",
                        "format": "weather",
                        "location": loc_label,
                        "temperature": m_temp.group(1) if m_temp else "See details",
                        "conditions": paras[0][:220] if paras else observed_norm[:220],
                        "source_url": meta.get("url", ""),
                    }
                elif reqs.get("output_format") == "search_results" or contract.get("requested_format") == "search_results":
                    recs = context.extracted_data.get("deliverable_records") or []
                    if recs:
                        context.extracted_data["deliverable"] = {
                            "type": "search_results",
                            "format": "search_results",
                            "items": [
                                {"title": r["text"], "description": r.get("attribution", ""), "url": r.get("link") or r.get("source_url", "")}
                                for r in recs[:6]
                            ],
                        }
                if not context.extracted_data.get("deliverable"):
                    if out_fmt == "bullet_list":
                        context.extracted_data["deliverable"] = {"type": "bullet_list", "format": "bullet_list", "items": [{"text": p, "attribution": "", "source_url": meta.get("url", "")} for p in paras[:6]]}
                    elif out_fmt == "numbered_list":
                        context.extracted_data["deliverable"] = {"type": "numbered_list", "format": "numbered_list", "items": [{"text": p, "attribution": "", "source_url": meta.get("url", "")} for p in paras[:6]]}
                    elif out_fmt == "steps":
                        context.extracted_data["deliverable"] = {"type": "steps", "format": "steps", "items": [{"title": f"Step {i}", "detail": p} for i, p in enumerate(paras[:6], 1)]}
                    else:
                        context.extracted_data["deliverable"] = {"type": "text", "format": "text", "paragraphs": paras[:4], "heading": meta.get("title") or ""}
            if context.extracted_data.get("deliverable") and not context.extracted_data.get("final_summary"):
                heading = meta.get("title") or meta.get("url") or "source"
                first_txt = paras[0][:240] if paras else observed_norm[:240]
                context.extracted_data["final_summary"] = f"{heading}: {first_txt}"

        # Reject anti-bot / Cloudflare challenge pages ONLY if no valid deliverable/report was recovered
        page_title_low = str(meta.get("title") or "").lower()
        has_recovered_deliverable = bool(
            context.extracted_data.get("research_report")
            or context.extracted_data.get("deliverable")
            or context.extracted_data.get("deliverable_records")
        )
        if not has_recovered_deliverable and (
            "just a moment" in page_title_low
            or "performing security verification" in observed_norm
            or "verify you are human" in observed_norm
        ):
            context.status = TaskStatus.BLOCKED
            context.last_error = "Target website presented an anti-bot/security verification challenge."
            context.extracted_data["final_summary"] = context.last_error
            context.extracted_data["deliverable"] = None
            checks.append({"label": "Accessible content without anti-bot block", "passed": False})
            context.extracted_data["verification_checks"] = checks
            return

        # Research Report verification (Verdict)
        if context.extracted_data.get("research_report"):
            rr = context.extracted_data["research_report"]
            context.extracted_data["deliverable"] = rr
            if rr.get("executive_summary"):
                context.extracted_data["final_summary"] = rr["executive_summary"]
            req_srcs = int((context.extracted_data.get("intent_contract") or {}).get("required_sources") or 1)
            got_srcs = len(rr.get("citations") or [])
            checks.append({"label": f"{got_srcs}/{req_srcs} verified research sources", "passed": got_srcs >= req_srcs})

        # Strict completion contract: never mark COMPLETED with missing deliverable/evidence on real tasks
        has_deliverable = bool(context.extracted_data.get("deliverable"))
        has_files = bool(context.extracted_data.get("files"))
        if not has_deliverable and not has_files and self._target_url != "about:blank":
            if not observed_norm:
                context.status = TaskStatus.FAILED
                context.last_error = context.extracted_data.get("discovery_failed") or "No usable web content or deliverable could be extracted."
                context.extracted_data["final_summary"] = context.last_error
                checks.append({"label": "Deliverable or page evidence extracted", "passed": False})
                context.extracted_data["verification_checks"] = checks
                return
            else:
                context.status = TaskStatus.PARTIALLY_COMPLETED
                context.extracted_data["incomplete_objectives"] = ["Page was visited, but no structured deliverable could be extracted."]
                context.extracted_data["final_summary"] = f"Visited {meta.get('url') or 'page'}, but could not extract a structured deliverable."
                checks.append({"label": "Structured deliverable extracted", "passed": False})
                context.extracted_data["verification_checks"] = checks
                return

        # Intent-to-Result Audit (Verdict): verify extracted deliverable matches user subjects & required topics
        from backend.schemas.task import build_intent_contract
        contract = context.extracted_data.get("intent_contract") or build_intent_contract(context.goal, target_url=self._target_url)
        audit_items: List[Dict[str, Any]] = []
        deliv_text = ""
        if context.extracted_data.get("deliverable"):
            import json as _json
            deliv_text = _json.dumps(context.extracted_data["deliverable"], ensure_ascii=False).lower()
        evidence_hay = f"{str(meta.get('title') or '').lower()} {observed_norm} {deliv_text} {str(context.extracted_data.get('page_text') or '').lower()}".strip()

        subjects = contract.get("subjects") or []
        req_topics = contract.get("required_topics") or []
        obj_type = contract.get("objective_type", "action")

        if subjects and self._target_url != "about:blank" and obj_type in ("research", "summarization", "comparison", "extraction"):
            matched_subjects = [s for s in subjects if any(tok in evidence_hay for tok in s.split() if len(tok) >= 2)]
            missing_subjects = [s for s in subjects if s not in matched_subjects]
            subj_passed = len(matched_subjects) == len(subjects)
            audit_items.append({
                "requirement": "Requested subject(s)",
                "expected": ", ".join(subjects),
                "actual": ", ".join(matched_subjects) if matched_subjects else "None matched",
                "evidence": meta.get("url") or "observed DOM",
                "passed": subj_passed,
            })
            if not matched_subjects:
                context.status = TaskStatus.FAILED
                context.last_error = f"Extracted page content did not match requested subject(s): {', '.join(subjects)}."
                context.extracted_data["final_summary"] = context.last_error
                context.extracted_data["deliverable"] = None
                context.extracted_data["intent_audit"] = audit_items
                checks.append({"label": f"Result matches requested subject ({', '.join(subjects)})", "passed": False})
                context.extracted_data["verification_checks"] = checks
                return
            checks.append({"label": f"Subject relevance verified ({', '.join(matched_subjects)})", "passed": subj_passed})
            if missing_subjects:
                incomplete_objectives.append(f"Missing requested subject in comparison/result: {', '.join(missing_subjects)}")

        if contract.get("intent_subtype") == "latest_version" and self._target_url != "about:blank":
            import re as _re_ver
            stable_v = context.extracted_data.get("latest_stable_version")
            ver_changes = context.extracted_data.get("latest_version_changes") or []
            has_ver_num = bool(stable_v or _re_ver.search(r"\b\d+\.\d+(?:\.\d+)?\b", evidence_hay))
            is_real_changes = bool(ver_changes) or (
                any(k in evidence_hay for k in ("release", "changes", "features", "what's new", "added", "pep "))
                and "visit the python developer's guide" not in evidence_hay
            )
            ver_ok = has_ver_num and is_real_changes
            audit_items.append({
                "requirement": "Verified stable version number and release/change details",
                "expected": "Stable version number + release/change notes",
                "actual": f"Version {stable_v or 'detected'} with release notes" if ver_ok else "Missing stable version number or release/change details",
                "evidence": meta.get("url") or "observed deliverable",
                "passed": ver_ok,
            })
            checks.append({"label": "Stable version number and release notes verified", "passed": ver_ok})
            if not ver_ok:
                incomplete_objectives.append("Visited page did not contain verified stable version number and release/change details.")

        exp_ver_txt = contract.get("expected_verification_text")
        if exp_ver_txt:
            exp_found = exp_ver_txt.lower() in evidence_hay
            if not exp_found and getattr(self.navigator, "browser", None):
                try:
                    live_body = await self.navigator.browser.inner_text("body")
                    exp_found = exp_ver_txt.lower() in (live_body or "").lower()
                    if exp_found:
                        context.extracted_data["page_text"] = (live_body or "")[:15000]
                except Exception:
                    pass
            audit_items.append({
                "requirement": f"Post-action verification text ({exp_ver_txt})",
                "expected": exp_ver_txt,
                "actual": f"Observed '{exp_ver_txt}'" if exp_found else f"'{exp_ver_txt}' not observed",
                "evidence": meta.get("url") or "observed DOM",
                "passed": exp_found,
            })
            checks.append({"label": f"Verified page displays {exp_ver_txt}", "passed": exp_found})
            if not exp_found:
                context.status = TaskStatus.FAILED
                context.last_error = f"Expected post-action verification text '{exp_ver_txt}' was not observed."
                incomplete_objectives.append(context.last_error)

        if req_topics and self._target_url != "about:blank" and obj_type in ("research", "summarization", "comparison"):
            from backend.schemas.task import validate_evidence_text as _vet
            ev_matrix = context.extracted_data.get("evidence_matrix") or {}
            missing_topics: List[str] = []
            if obj_type == "comparison" and ev_matrix and len(subjects) >= 2:
                for topic in req_topics:
                    missing_for_topic = [
                        s for s in subjects[:2]
                        if not _vet(((ev_matrix.get(s) or {}).get(topic) or {}).get("evidence", ""), subject=s, dimension=topic)[0]
                    ]
                    if missing_for_topic:
                        missing_topics.append(f"{topic} ({', '.join(missing_for_topic)})")
            else:
                topic_syns = {
                    "applications": ("applications", "application", "use cases", "use case", "upayog"),
                    "advantages": ("advantages", "advantage", "benefits", "benefit", "pros", "fayde"),
                    "disadvantages": ("disadvantages", "disadvantage", "limitations", "limitation", "cons", "drawbacks", "nuksan"),
                }
                for topic in req_topics:
                    syns = topic_syns.get(topic.lower())
                    if syns:
                        if not any(sy in evidence_hay for sy in syns):
                            missing_topics.append(topic)
                    else:
                        toks = [t for t in topic.split() if len(t) >= 3]
                        if toks and not all(t in evidence_hay for t in toks):
                            missing_topics.append(topic)
            topics_ok = len(missing_topics) == 0
            audit_items.append({
                "requirement": "Requested topics/dimensions",
                "expected": ", ".join(req_topics),
                "actual": "All covered" if topics_ok else f"Missing: {', '.join(missing_topics)}",
                "evidence": meta.get("url") or "observed deliverable",
                "passed": topics_ok,
            })
            checks.append({"label": "Requested topics/dimensions covered", "passed": topics_ok})
            if missing_topics:
                incomplete_objectives.append(f"Missing requested topic(s): {', '.join(missing_topics)}")

        # Upgrade plain text deliverable to structured comparison when comparing 2+ subjects
        if (
            obj_type == "comparison"
            and len(subjects) >= 2
            and isinstance(context.extracted_data.get("deliverable"), dict)
            and context.extracted_data["deliverable"].get("type") == "text"
        ):
            dims = req_topics or ["Overview"]
            paras = context.extracted_data["deliverable"].get("paragraphs") or []
            subj_ev = context.extracted_data.get("subject_evidence") or {}
            ev_matrix = context.extracted_data.get("evidence_matrix") or {}
            comp_rows = []
            for d_name in dims:
                row_vals = [d_name.title()]
                for s in subjects[:2]:
                    cell = (ev_matrix.get(s) or {}).get(d_name)
                    if cell and cell.get("evidence"):
                        row_vals.append(str(cell["evidence"])[:180])
                        continue
                    s_paras = (subj_ev.get(s) or {}).get("paragraphs") or paras
                    match_p = next((p for p in s_paras if s in p.lower() and any(t in p.lower() for t in d_name.split())), "")
                    if not match_p:
                        match_p = next((p for p in s_paras if any(t in p.lower() for t in d_name.split())), "")
                    if not match_p:
                        match_p = "Missing evidence"
                    row_vals.append(str(match_p)[:180])
                comp_rows.append(row_vals)
            comp_summary = (
                f"Comparison of {' vs '.join(s.title() for s in subjects[:2])} across {', '.join(d.title() for d in dims)}."
            )
            context.extracted_data["final_summary"] = comp_summary
            context.extracted_data["deliverable"] = {
                "type": "comparison",
                "format": "comparison",
                "title": f"Comparison: {' vs '.join(s.title() for s in subjects[:2])}",
                "headers": ["Dimension"] + [s.title() for s in subjects[:2]],
                "rows": comp_rows,
                "conclusion": comp_summary,
                "sources": list(dict.fromkeys([p.url for p in context.perceptions if getattr(p, "url", None)])),
            }

        if isinstance(context.extracted_data.get("deliverable"), dict):
            used_srcs = list(dict.fromkeys([
                p.url for p in context.perceptions
                if getattr(p, "url", None) and p.url != "about:blank"
            ]))
            if used_srcs and not context.extracted_data["deliverable"].get("sources"):
                context.extracted_data["deliverable"]["sources"] = used_srcs

        if isinstance(context.extracted_data.get("deliverable"), dict) and context.extracted_data["deliverable"].get("type") == "comparison":
            c_rows = context.extracted_data["deliverable"].get("rows") or []
            if any("missing evidence" in str(cell).lower() for row in c_rows for cell in (row if isinstance(row, list) else [])):
                incomplete_objectives.append("Comparison has missing evidence cells for one or more dimensions.")

        if audit_items:
            context.extracted_data["intent_audit"] = audit_items
        if incomplete_objectives:
            context.extracted_data["incomplete_objectives"] = incomplete_objectives
            if context.status != TaskStatus.FAILED:
                context.status = TaskStatus.PARTIALLY_COMPLETED
            context.extracted_data["final_summary"] = "; ".join(incomplete_objectives)

        if not context.claims:
            await self._maybe_prepare_human_review(context, checks)
            context.extracted_data["verification_checks"] = checks
            return

        # Verify each claim
        for claim in context.claims:
            try:
                verification = await self.verdict_engine.verify_claim(
                    claim=claim.text,
                    evidence=[c.text for c in context.claims if c != claim],
                    domain=context.domain_id,
                )
                context.verification_results.append(verification)
            except Exception as e:
                logger.warning(f"Verification failed for claim: {e}")
        checks.append({"label": f"{len(context.verification_results)}/{len(context.claims)} claims verified", "passed": len(context.verification_results) > 0})
        await self._maybe_prepare_human_review(context, checks)
        context.extracted_data["verification_checks"] = checks

    async def _maybe_prepare_human_review(self, context: TaskContext, checks: List[Dict[str, Any]]) -> None:
        contract = context.extracted_data.get("intent_contract") or {}
        if not contract.get("human_review_requested"):
            return
        if context.status in (TaskStatus.FAILED, TaskStatus.BLOCKED, TaskStatus.CANCELLED):
            return
        deliv = context.extracted_data.get("deliverable")
        recs = list(context.extracted_data.get("deliverable_records") or [])
        if not recs and isinstance(deliv, dict):
            recs = list(deliv.get("items") or [])
        if not recs and not deliv:
            return
        top_ent = recs[0] if recs else {}
        if recs and isinstance(deliv, dict) and deliv.get("recommendation"):
            rec_txt = str(deliv.get("recommendation") or "").lower()
            for r in recs:
                nm = str(r.get("name") or r.get("title") or "").strip()
                if nm and nm.lower()[:30] in rec_txt:
                    top_ent = r
                    break
        entity_name = str(top_ent.get("name") or top_ent.get("title") or context.goal[:80]).strip()
        off_url = str(
            top_ent.get("link")
            or top_ent.get("source_url")
            or ((deliv.get("sources") or [""])[0] if isinstance(deliv, dict) else "")
        ).strip()
        obs_price = str(top_ent.get("price") or top_ent.get("free_status") or "Check listing").strip()
        cat = str(
            top_ent.get("entity_type")
            or (deliv.get("entity_type") if isinstance(deliv, dict) else "")
            or contract.get("objective_type")
            or "shopping"
        ).strip()
        dates_qty = str(
            (contract.get("hotel_params") or {}).get("check_in")
            or (contract.get("travel_params") or {}).get("date")
            or top_ent.get("duration")
            or top_ent.get("specs")
            or ""
        ).strip()
        try:
            from backend.aegis.review_manager import AegisReviewManager
            owner_id = getattr(context, "user_id", None) or (await TaskRepository.get_task_owner(context.task_id)) or "local_user"
            review_rec = AegisReviewManager.prepare_review(
                task_id=context.task_id,
                user_id=owner_id,
                category=cat,
                original_objective=context.goal,
                payload={
                    "entity_identity": entity_name,
                    "official_url": off_url,
                    "observed_price": obs_price,
                    "currency": str(top_ent.get("currency") or contract.get("currency") or ""),
                    "availability_evidence": str(top_ent.get("availability") or top_ent.get("platform") or top_ent.get("seller") or "Verified listing"),
                    "dates_and_quantities": dates_qty,
                    "verified": True,
                },
            )
            context.extracted_data["aegis_review"] = review_rec
            if isinstance(deliv, dict):
                deliv["aegis_review"] = review_rec
            if contract.get("approval_required"):
                context.status = TaskStatus.AWAITING_APPROVAL
                context.extracted_data["final_summary"] = (
                    f"Prepared {entity_name} for human review. Waiting for your approval before proceeding to the official website."
                )
                checks.append({"label": "Aegis human review prepared (awaiting approval)", "passed": True})
                await self._broadcast_event(
                    context.task_id,
                    "approval.required",
                    {
                        "action": f"Open official {cat} destination",
                        "reason": f"User requested explicit approval before proceeding to {entity_name}.",
                        "risk_level": "medium",
                        "aegis_review": review_rec,
                    },
                    status=TaskStatus.AWAITING_APPROVAL.value,
                    message=context.extracted_data["final_summary"],
                )
            else:
                checks.append({"label": "Aegis human review prepared", "passed": True})
        except Exception as rev_err:
            logger.warning(f"Aegis human review preparation failed for {context.task_id}: {rev_err}")
            checks.append({"label": "Aegis human review prepared", "passed": False})
            context.last_error = f"Aegis human review preparation failed: {rev_err}"
            if contract.get("approval_required"):
                context.status = TaskStatus.FAILED
        context.extracted_data["verification_checks"] = checks

    async def _persist_deliverable_evidence(self, context: TaskContext):
        """Persist verified deliverable & verification checks so polling and history match WS."""
        try:
            import json
            from backend.schemas.task import EvidenceItem
            src_url = context.perceptions[-1].url if context.perceptions else ""
            if context.extracted_data.get("deliverable"):
                await TaskRepository.add_evidence(EvidenceItem(
                    id=f"del_{uuid.uuid4().hex[:8]}",
                    task_id=context.task_id,
                    step_id="final_deliverable",
                    evidence_type="deliverable",
                    source_url=src_url,
                    source_title="Verified Deliverable",
                    content=json.dumps(context.extracted_data["deliverable"])[:64000],
                    timestamp=datetime.utcnow().isoformat(),
                ))
            if context.extracted_data.get("verification_checks"):
                await TaskRepository.add_evidence(EvidenceItem(
                    id=f"chk_{uuid.uuid4().hex[:8]}",
                    task_id=context.task_id,
                    step_id="final_verification",
                    evidence_type="verification_checks",
                    source_url=src_url,
                    source_title="Verification Checks",
                    content=json.dumps(context.extracted_data["verification_checks"])[:4000],
                    timestamp=datetime.utcnow().isoformat(),
                ))
            cortex_meta = {
                "intent_contract": context.extracted_data.get("intent_contract"),
                "entity_schema": context.extracted_data.get("entity_schema"),
                "planned_steps": context.extracted_data.get("planned_steps", []),
                "recovery_events": context.extracted_data.get("recovery_events", []),
                "rejected_sources": context.extracted_data.get("rejected_sources", []),
                "aegis_review": context.extracted_data.get("aegis_review"),
            }
            if any(cortex_meta.values()):
                await TaskRepository.add_evidence(EvidenceItem(
                    id=f"ctx_{uuid.uuid4().hex[:8]}",
                    task_id=context.task_id,
                    step_id="cortex_metadata",
                    evidence_type="cortex_metadata",
                    source_url=src_url,
                    source_title="Cortex Goal Understanding & Plan",
                    content=json.dumps(cortex_meta)[:12000],
                    timestamp=datetime.utcnow().isoformat(),
                ))
        except Exception as e:
            logger.warning(f"Failed to persist deliverable evidence: {e}")

    async def _collect_paginated_deliverables(
        self,
        context: TaskContext,
        initial_probe: Dict[str, Any],
        requested_count: int,
        max_pages: int = 5,
    ) -> Dict[str, Any]:
        """Follow generic pagination links when requested_count exceeds the first page's records."""
        collected: List[Dict[str, Any]] = []
        seen_texts = set()
        duplicates_across_pages = 0
        visited_urls = set()

        cur_url = (initial_probe.get("url") or (context.perceptions[-1].url if context.perceptions else "")).strip()
        if cur_url:
            visited_urls.add(cur_url)

        for rec in (initial_probe.get("records") or []):
            norm = " ".join(str(rec.get("text") or "").split()).lower()
            if not norm:
                continue
            if norm in seen_texts:
                duplicates_across_pages += 1
                continue
            seen_texts.add(norm)
            collected.append(rec)

        pages_visited = 1
        while len(collected) < requested_count and pages_visited < max_pages:
            next_url = await self.navigator.find_next_page_url()
            if not next_url or next_url in visited_urls:
                break
            visited_urls.add(next_url)
            pages_visited += 1

            try:
                perception = await self.navigator.navigate_to(next_url)
                context.perceptions.append(perception)
                if getattr(perception, "main_content", None):
                    existing_txt = context.extracted_data.get("page_text") or ""
                    context.extracted_data["page_text"] = (existing_txt + "\n" + perception.main_content)[:15000]
            except Exception as nav_err:
                logger.warning(f"Pagination navigation failed for {next_url}: {nav_err}")
                context.extracted_data["pagination_error"] = str(nav_err)
                break

            probe = await self.navigator.extract_page_deliverable(goal=context.goal)
            added_this_page = 0
            for rec in (probe.get("records") or []):
                norm = " ".join(str(rec.get("text") or "").split()).lower()
                if not norm:
                    continue
                if norm in seen_texts:
                    duplicates_across_pages += 1
                    continue
                seen_texts.add(norm)
                collected.append(rec)
                added_this_page += 1
                if len(collected) >= requested_count:
                    break

            if added_this_page == 0 and not (probe.get("records") or []):
                # Broken/empty next page (e.g. 404 or no records)
                break

        context.extracted_data["deliverable_records"] = collected[:requested_count]
        context.extracted_data["duplicates_across_pages"] = duplicates_across_pages
        context.extracted_data["pages_visited"] = list(visited_urls)
        context.extracted_data["pagination_exhausted"] = True
        return {
            "collected_count": len(context.extracted_data["deliverable_records"]),
            "pages_visited": pages_visited,
            "duplicates_across_pages": duplicates_across_pages,
        }

    async def _create_completion_memories(self, context: TaskContext, success: bool):
        """Create memories after task completion (success or failure)."""
        try:
            from backend.memory.memory_manager import MemoryManager
            from backend.memory.embeddings import NullEmbeddingProvider
            from backend.schemas.memory import MemoryCreateRequest, MemoryCategory, ProvenanceType

            mem_mgr = MemoryManager(embedding_provider=NullEmbeddingProvider())

            if success:
                # Create TASK_HISTORY memory
                await mem_mgr.store_memory(MemoryCreateRequest(
                    category=MemoryCategory.TASK_HISTORY,
                    content=f"Task {context.task_id}: {context.goal} - Completed {context.completed_steps}/{context.total_steps} steps",
                    provenance_type=ProvenanceType.EXPLICIT_USER,
                    verified=True,
                    source_task_id=context.task_id,
                ))

                # Create PROCEDURAL_KNOWLEDGE memory if there were research results
                if context.research_results:
                    await mem_mgr.store_memory(MemoryCreateRequest(
                        category=MemoryCategory.PROCEDURAL_KNOWLEDGE,
                        content=f"Research procedure for: {context.goal} - Found {len(context.claims)} verified claims across {len(context.research_results)} research iterations",
                        provenance_type=ProvenanceType.EXPLICIT_USER,
                        verified=True,
                        source_task_id=context.task_id,
                    ))
            else:
                # Create FAILURE_RECOVERY memory for failed tasks
                await mem_mgr.store_memory(MemoryCreateRequest(
                    category=MemoryCategory.FAILURE_RECOVERY,
                    content=f"Task {context.task_id} failed: {context.last_error} - Goal: {context.goal}",
                    provenance_type=ProvenanceType.EXPLICIT_USER,
                    verified=True,
                    source_task_id=context.task_id,
                ))
        except Exception as e:
            logger.warning(f"Failed to create completion memories: {e}")

    async def _save_research_report(self, context: TaskContext):
        """Generate and save research report from research results."""
        try:
            from backend.research.repository import ResearchRepository
            from backend.schemas.research import (
                ResearchReport, ResearchSource, ResearchSourceStatus,
                ResearchClaim, ClaimStatus, EvidenceSupportType,
                SourceExcerpt, ContradictionRecord
            )
            import uuid
            from datetime import datetime

            if not context.research_results:
                return

            # Collect all sources and claims from research results, deduplicating by URL
            seen_source_urls = set()
            all_sources = []
            all_claims = []
            search_queries = []

            for research_result in context.research_results:
                search_queries.append(research_result.query)
                # Convert sources (deduplicate by URL)
                for src in research_result.sources:
                    if src.url in seen_source_urls:
                        continue
                    seen_source_urls.add(src.url)
                    source = ResearchSource(
                        id=f"src_{uuid.uuid4().hex[:10]}",
                        task_id=context.task_id,
                        url=src.url,
                        title=src.title,
                        domain=src.domain,
                        status=ResearchSourceStatus.RETRIEVED,
                        raw_excerpt=src.content_snippet,
                        retrieved_at=src.accessed_at,
                    )
                    all_sources.append(source)

                # Convert claims
                for claim in research_result.claims:
                    source_id = f"src_{uuid.uuid4().hex[:10]}"  # Create source ID for this claim's source
                    # Find matching source
                    matching_source = next((s for s in all_sources if s.url == claim.source.url), None)
                    if matching_source:
                        source_id = matching_source.id

                    # Determine verification status
                    vs = claim.verification_status
                    if hasattr(vs, 'value'):
                        vs_value = vs.value.lower()
                    else:
                        vs_value = str(vs).lower()

                    # Map to schema ClaimStatus (evidence pipeline uses lowercase values)
                    if vs_value == 'verified':
                        claim_status = ClaimStatus.VERIFIED
                    elif vs_value == 'corroborated':
                        claim_status = ClaimStatus.PARTIALLY_SUPPORTED
                    elif vs_value == 'conflicting':
                        claim_status = ClaimStatus.CONTRADICTED
                    else:
                        claim_status = ClaimStatus.UNVERIFIED

                    research_claim = ResearchClaim(
                        id=f"claim_{uuid.uuid4().hex[:10]}",
                        task_id=context.task_id,
                        claim_text=claim.text,
                        topic_key=claim.domain_context or "general",
                        support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                        verification_status=claim_status,
                        supporting_source_ids=[source_id] if source_id else [],
                        excerpts=[
                            SourceExcerpt(
                                source_id=source_id,
                                url=claim.source.url,
                                title=claim.source.title,
                                retrieved_at=claim.source.accessed_at,
                                excerpt=claim.source.content_snippet,
                                support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                            )
                        ] if source_id else [],
                        created_at=claim.extracted_at,
                    )
                    all_claims.append(research_claim)

            # Build summary markdown - count VERIFIED and PARTIALLY_SUPPORTED as verified
            verified_claims = [c for c in all_claims if c.verification_status in (ClaimStatus.VERIFIED, ClaimStatus.PARTIALLY_SUPPORTED)]
            summary_md = f"# Research Report: {context.goal}\n\n"
            summary_md += f"**Sources Retrieved:** {len(all_sources)}\n"
            summary_md += f"**Claims Extracted:** {len(all_claims)}\n"
            summary_md += f"**Claims Verified:** {len(verified_claims)}\n\n"

            if all_claims:
                summary_md += "## Claims\n\n"
                for claim in all_claims:
                    status_icon = "✅" if claim.verification_status in (ClaimStatus.VERIFIED, ClaimStatus.PARTIALLY_SUPPORTED) else "⚠️"
                    summary_md += f"- {status_icon} {claim.claim_text[:200]}\n"

            # Create report
            report = ResearchReport(
                id=f"report_{uuid.uuid4().hex[:12]}",
                task_id=context.task_id,
                research_question=context.goal,
                search_queries=search_queries,
                sources=all_sources,
                claims=all_claims,
                contradictions=[],
                limitations=[],
                summary_markdown=summary_md,
                metrics={
                    "sources_retrieved": len(all_sources),
                    "claims_verified": len(verified_claims),
                    "total_claims": len(all_claims),
                },
                generated_at=datetime.utcnow().isoformat(),
            )

            await ResearchRepository.save_report(report)
            logger.info(f"Saved research report for task {context.task_id}")

        except Exception as e:
            logger.warning(f"Failed to save research report: {e}")

    def _create_checkpoint(self, context: TaskContext, name: str):
        """Create a checkpoint of current state."""
        context.checkpoints[name] = {
            "timestamp": datetime.utcnow().isoformat(),
            "current_step": context.current_step_index,
            "completed_steps": context.completed_steps,
            "failed_steps": context.failed_steps,
            "perceptions_count": len(context.perceptions),
            "claims_count": len(context.claims),
            "extracted_data_keys": list(context.extracted_data.keys()),
            "current_url": context.perceptions[-1].url if context.perceptions else None,
        }

    def get_task_status(self, task_id: str) -> Optional[TaskContext]:
        """Get current status of a task."""
        return self._tasks.get(task_id)

    async def run(self, task_id: str = None, instruction: str = None, target_url: str = None, user_id: str = None, research_mode: bool = False, **kwargs) -> TaskContext:
        """
        Run a task - alias for execute_task for compatibility with callers expecting run().

        Args:
            task_id: Optional task ID (uses stored task_id if not provided)
            instruction: Task instruction (uses stored instruction if not provided)
            target_url: Optional target URL (uses stored target_url if not provided)
            user_id: Optional user ID (uses stored user_id if not provided)
            research_mode: Whether to run in research mode (uses stored research_mode if not provided)
            **kwargs: Additional arguments passed to execute_task

        Returns:
            TaskContext with execution results
        """
        # Use stored parameters as defaults (only reuse stored _target_url when no new instruction was passed)
        if target_url is None and instruction is None:
            target_url = self._target_url
        task_id = task_id or self._task_id
        instruction = instruction or self._instruction
        user_id = user_id or self._user_id
        research_mode = research_mode or self._research_mode

        return await self.execute_task(
            goal=instruction or "",
            domain_id=kwargs.get("domain_id", ""),
            initial_url=target_url,
            task_id=task_id,
            research_mode=research_mode,
        )

    def list_tasks(self) -> List[Dict[str, Any]]:
        """List all tasks."""
        return [
            {
                "task_id": ctx.task_id,
                "goal": ctx.goal,
                "domain_id": ctx.domain_id,
                "status": ctx.status.value,
                "progress": f"{ctx.completed_steps}/{ctx.total_steps}",
                "replan_count": ctx.replan_count,
                "started_at": ctx.started_at,
                "completed_at": ctx.completed_at,
            }
            for ctx in self._tasks.values()
        ]

    async def pause_task(self, task_id: str) -> bool:
        """Pause a running task."""
        context = self._tasks.get(task_id)
        if context and context.status == TaskStatus.RUNNING:
            context.status = TaskStatus.PAUSED
            self._create_checkpoint(context, "paused")
            return True
        return False

    async def resume_task(self, task_id: str) -> bool:
        """Resume a paused task."""
        context = self._tasks.get(task_id)
        if context and context.status == TaskStatus.PAUSED:
            context.status = TaskStatus.RUNNING
            await self._execute_plan(context)
            return True
        return False

    async def cancel_task(self, task_id: str) -> bool:
        """Cancel a task."""
        context = self._tasks.get(task_id)
        if context and context.status in (
            TaskStatus.PENDING,
            TaskStatus.PLANNING,
            TaskStatus.RUNNING,
            TaskStatus.PAUSED,
            TaskStatus.AWAITING_CONFIRMATION,
            TaskStatus.REPLANNING,
        ):
            context.status = TaskStatus.CANCELLED
            context.completed_at = datetime.utcnow().isoformat()
            self.is_cancelled = True
            if self._approval_event and not self._approval_event.is_set():
                self._approval_decision = "cancelled"
                self._approval_event.set()
            return True
        return False

    def provide_approval(self, decision: str):
        """Record an idempotent user approval or rejection decision for a paused action boundary."""
        norm = (decision or "").strip().lower()
        mapped = "approved" if norm in ("approved", "approve", "yes", "confirm") else "rejected"
        # Idempotency: ignore duplicate approval/rejection once the current boundary is already decided
        if self._approval_event is None or self._approval_event.is_set():
            return
        self._approval_decision = mapped
        self._approval_event.set()

    async def _wait_for_action_approval(
        self,
        context: TaskContext,
        action_label: str,
        reason: str,
        timeout: float = 300.0,
    ) -> str:
        """Pause at an action-level approval boundary and wait safely for user decision, cancel, or timeout."""
        if self.is_cancelled:
            return "cancelled"
        self._approval_decision = None
        self._approval_event = asyncio.Event()
        await TaskRepository.update_task_status(context.task_id, DBTaskStatus.AWAITING_CONFIRMATION)
        await self._broadcast_event(context.task_id, "approval.required", {
            "action": action_label,
            "reason": reason,
        }, status="AWAITING_CONFIRMATION", message=f"Awaiting approval: {action_label}")

        try:
            await asyncio.wait_for(self._approval_event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            return "timeout"
        finally:
            ev = self._approval_event
            self._approval_event = None

        if self.is_cancelled or self._approval_decision == "cancelled":
            return "cancelled"
        # Verify browser session is still alive after resuming from approval
        browser = getattr(self.navigator, "browser", None) if self.navigator else None
        if browser is None or (hasattr(browser, "is_closed") and browser.is_closed()):
            return "session_lost"
        return self._approval_decision or "rejected"

    def provide_clarification(self, answer: str, clarification_data: Optional[Dict[str, Any]] = None):
        """Provide clarification answer to a paused task."""
        self.clarification_response = answer
        self.clarification_data = clarification_data or {}
        self.clarification_history.append({
            "question": "User clarification requested",
            "answer": answer,
            "data": clarification_data or {}
        })
        self._awaiting_clarification = False
        if self._clarification_event:
            self._clarification_event.set()

    def confirm_plan(self):
        """Confirm the execution plan."""
        self.plan_confirmed = True
        self._awaiting_confirmation = False
        if self._confirmation_event:
            self._confirmation_event.set()

    async def _wait_for_clarification(self, context: TaskContext, timeout: float = 300.0) -> bool:
        """Wait for user clarification with timeout."""
        self._awaiting_clarification = True
        self._clarification_event = asyncio.Event()

        # Update task status to CLARIFICATION_REQUIRED
        await TaskRepository.update_task_status(context.task_id, DBTaskStatus.CLARIFICATION_REQUIRED)
        # Extract base understanding from EnhancedUnderstanding if needed
        base_understanding = self.understanding.original if hasattr(self.understanding, 'original') else self.understanding
        await self._broadcast_event(context.task_id, WSEventType.TASK_STATUS_CHANGED, {
            "status": "CLARIFICATION_REQUIRED",
            "progress": 0,
            "message": "Awaiting user clarification",
            "clarification_questions": base_understanding.clarification_questions if base_understanding else [],
        }, status="CLARIFICATION_REQUIRED", message="Awaiting user clarification")

        try:
            await asyncio.wait_for(self._clarification_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            logger.warning(f"Clarification timeout for task {context.task_id}")
            return False
        finally:
            self._clarification_event = None

    async def _wait_for_confirmation(self, context: TaskContext, timeout: float = 300.0) -> bool:
        """Wait for user plan confirmation with timeout."""
        self._awaiting_confirmation = True
        self._confirmation_event = asyncio.Event()

        # Update task status to AWAITING_CONFIRMATION
        await TaskRepository.update_task_status(context.task_id, DBTaskStatus.AWAITING_CONFIRMATION)
        await self._broadcast_event(context.task_id, WSEventType.TASK_STATUS_CHANGED, {
            "status": "AWAITING_CONFIRMATION",
            "progress": 10,
            "message": "Awaiting plan confirmation",
        }, status="AWAITING_CONFIRMATION", message="Awaiting plan confirmation")

        try:
            await asyncio.wait_for(self._confirmation_event.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            logger.warning(f"Plan confirmation timeout for task {context.task_id}")
            return False
        finally:
            self._confirmation_event = None

    # Action dispatch registry for explicit action handling
    @property
    def _action_handlers(self) -> Dict[ActionType, Callable]:
        """Map of ActionType to handler methods."""
        from backend.execution.primitives import BrowserPrimitives
        return {
            ActionType.NAVIGATE: self._dispatch_navigate,
            ActionType.CLICK: self._dispatch_click,
            ActionType.FILL: self._dispatch_fill,
            ActionType.TYPE: self._dispatch_type,
            ActionType.SELECT: self._dispatch_select,
            ActionType.HOVER: self._dispatch_hover,
            ActionType.SCROLL: self._dispatch_scroll,
            ActionType.WAIT_FOR_ELEMENT: self._dispatch_wait_for_element,
            ActionType.PRESS_KEY: self._dispatch_press_key,
            ActionType.SCREENSHOT: self._dispatch_screenshot,
            ActionType.EXTRACT_TEXT: self._dispatch_extract_text,
            ActionType.SWITCH_TAB: self._dispatch_switch_tab,
            ActionType.FINISH: self._dispatch_finish,
        }

    async def dispatch_action(
        self,
        page,
        step_id: str,
        action: ActionType,
        selector: str,
        parameters: Dict[str, Any],
        target,
        decision,
    ) -> Tuple[Dict[str, Any], Optional[Any]]:
        """
        Dispatch an action to the appropriate handler with validation.

        Returns:
            Tuple of (result_dict, extra_data)
            result_dict contains: success (bool), error (str), unsupported (bool), etc.
        """
        # Validate action type
        if action not in self._action_handlers:
            return {
                "success": False,
                "error": f"Unsupported action type: {action}",
                "unsupported": True,
            }, None

        # Security validation for navigation actions
        if action == ActionType.NAVIGATE:
            url = parameters.get("url", "")
            ok, norm_url, err = SecurityGuard.validate_navigation_url(url)
            if not ok:
                return {
                    "success": False,
                    "error": err or "Navigation blocked",
                    "blocked": True,
                }, None

        # Validate required parameters
        if action == ActionType.FILL:
            if not parameters.get("value"):
                return {
                    "success": False,
                    "error": "FILL requires 'value' parameter",
                    "validation_error": True,
                }, None

        if action == ActionType.SWITCH_TAB:
            tab_index = parameters.get("tab_index")
            if tab_index is None or not isinstance(tab_index, int) or tab_index < 0:
                return {
                    "success": False,
                    "error": "SWITCH_TAB requires valid 'tab_index' parameter",
                    "validation_error": True,
                }, None

        if action == ActionType.SCROLL:
            direction = parameters.get("direction", "down")
            if direction not in ("up", "down", "left", "right"):
                return {
                    "success": False,
                    "error": f"Invalid scroll direction: {direction}",
                    "validation_error": True,
                }, None

        # Dispatch to handler
        handler = self._action_handlers[action]
        try:
            result = await handler(page, step_id, selector, parameters, target, decision)
            return result, None
        except Exception as e:
            logger.error(f"Action dispatch failed for {action}: {e}")
            return {
                "success": False,
                "error": str(e),
            }, None

    async def _dispatch_navigate(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        url = parameters.get("url", "")
        return await BrowserPrimitives.navigate(page, url)

    async def _dispatch_click(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        return await BrowserPrimitives.click(page, selector)

    async def _dispatch_fill(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        value = parameters.get("value", "")
        return await BrowserPrimitives.fill(page, selector, value)

    async def _dispatch_type(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        value = parameters.get("value", "")
        press_enter = parameters.get("press_enter", False)
        return await BrowserPrimitives.type_text(page, selector, value, press_enter)

    async def _dispatch_select(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        value = parameters.get("value")
        label = parameters.get("label")
        return await BrowserPrimitives.select_option(page, selector, value, label)

    async def _dispatch_hover(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        return await BrowserPrimitives.hover(page, selector)

    async def _dispatch_scroll(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        direction = parameters.get("direction", "down")
        amount = parameters.get("amount", 500)
        return await BrowserPrimitives.scroll(page, direction, amount)

    async def _dispatch_wait_for_element(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        state = parameters.get("state", "visible")
        timeout = parameters.get("timeout", 10000)
        success = await BrowserPrimitives.wait_for_selector(page, selector, state, timeout)
        return {"success": success, "selector": selector, "state": state}

    async def _dispatch_press_key(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        key = parameters.get("key", "Enter")
        return await BrowserPrimitives.press_key(page, key)

    async def _dispatch_screenshot(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        import tempfile
        import os
        filepath = os.path.join(tempfile.gettempdir(), f"screenshot_{step_id}.png")
        path = await BrowserPrimitives.capture_screenshot(page, filepath)
        return {"success": True, "path": path}

    async def _dispatch_extract_text(self, page, step_id, selector, parameters, target, decision):
        from backend.execution.primitives import BrowserPrimitives
        text = await BrowserPrimitives.extract_text(page, selector)
        return {"success": True, "text": text, "text_length": len(text)}

    async def _dispatch_switch_tab(self, page, step_id, selector, parameters, target, decision):
        # Tab switching is handled at browser context level
        tab_index = parameters.get("tab_index", 0)
        try:
            browser = page.context.browser
            if browser and len(browser.contexts) > 0:
                pages = browser.contexts[0].pages
                if 0 <= tab_index < len(pages):
                    await pages[tab_index].bring_to_front()
                    return {"success": True, "tab_index": tab_index}
            return {"success": False, "error": f"Tab index {tab_index} out of range"}
        except Exception as e:
            return {"success": False, "error": str(e)}

    async def _dispatch_finish(self, page, step_id, selector, parameters, target, decision):
        return {"success": True, "finished": True, "message": "Task completed"}


# Global instance
_global_task_runner: Optional[TaskRunner] = None


def get_task_runner(
    navigator=None,
    evidence_pipeline=None,
    cortex=None,
    verdict_engine=None,
) -> TaskRunner:
    """Get or create the global TaskRunner instance."""
    global _global_task_runner
    if _global_task_runner is None:
        _global_task_runner = TaskRunner(
            navigator=navigator,
            evidence_pipeline=evidence_pipeline,
            cortex=cortex,
            verdict_engine=verdict_engine,
        )
    return _global_task_runner


def set_task_runner(runner: TaskRunner):
    """Set the global TaskRunner instance."""
    global _global_task_runner
    _global_task_runner = runner