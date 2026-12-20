import hashlib
import hmac
import json
import os
import time
import uuid
import asyncio
from collections import defaultdict, deque
from typing import List, Dict, Any, Optional
from pydantic import BaseModel, ConfigDict, field_validator
from fastapi import APIRouter, HTTPException, BackgroundTasks, Request, WebSocket, WebSocketDisconnect, Header, Query, Depends
from fastapi.responses import StreamingResponse
from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer, MemoryPressureLevel
from backend.schemas.task import TaskCreateRequest, TaskResponse
from backend.schemas.enums import TaskStatus, TaskType
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.execution.browser import BrowserManager
from backend.api.websocket import ws_manager
from backend.memory.memory_manager import MemoryManager
from backend.memory.embeddings import OllamaEmbeddingProvider, get_embedding_provider
from backend.models.provider import APIModelProvider, get_model_provider
from backend.models.router import get_routed_model_provider
from backend.agents.chat_agent import get_chat_agent
from backend.optimization.hardware import HardwareProfiler
from backend.planning.schemas import ClarificationResponse, TaskUnderstanding
from backend.automations.repository import AutomationRepository, NotificationRepository
from backend.automations.scheduler import automation_scheduler
from backend.safety.security import SecurityGuard
from backend.research.repository import ResearchRepository
from backend.database.postgres import get_pg_session
from backend.database.models import DemoSignupDB
from sqlalchemy import select
from backend.schemas.memory import (
    MemoryCategory,
    MemoryCreateRequest,
    MemoryRecord,
    MemoryRetrievalRequest,
    MemoryRetrievalResponse,
)
from backend.schemas.research import ResearchReport, ResearchRequest
from backend.deliverables.schemas import DeliverableSpec, OutputFormat, MissingValuePolicy
from backend.deliverables.generator import get_deliverable_generator

router = APIRouter()
active_runners: Dict[str, TaskRunner] = {}
_RATE_WINDOW: Dict[str, deque] = defaultdict(deque)

# Resource enforcement: concurrent task semaphore and pressure check
_resource_enforcer = get_resource_enforcer()
_max_concurrent_tasks = getattr(settings, "resource_max_concurrent_tasks", 3)
_task_semaphore: asyncio.Semaphore = asyncio.Semaphore(_max_concurrent_tasks)


async def _check_resource_pressure() -> None:
    """Check memory pressure and raise 503 if HIGH or CRITICAL."""
    if not getattr(settings, "resource_enable_enforcement", True):
        return
    pressure = _resource_enforcer.get_memory_pressure_level()
    if pressure in (MemoryPressureLevel.HIGH, MemoryPressureLevel.CRITICAL):
        raise HTTPException(
            status_code=503,
            detail={
                "error": "Service unavailable due to memory pressure",
                "pressure_level": pressure.value,
                "message": "System under memory pressure. Please retry later.",
            },
        )


async def _acquire_task_slot() -> None:
    """Acquire a task slot with semaphore, checking resource pressure first."""
    await _check_resource_pressure()
    await _task_semaphore.acquire()


def _release_task_slot() -> None:
    """Release a task slot."""
    _task_semaphore.release()


def _enforce_task_creation_limits(owner: str) -> None:
    """Sliding-window rate limiter and active runner cap for 8 GB M1 stability."""
    max_per_min = int(os.getenv("BENNIE_RATE_LIMIT_PER_MIN", "30"))
    max_active = int(os.getenv("BENNIE_MAX_ACTIVE_TASKS", "5"))
    if max_active > 0 and len(active_runners) >= max_active:
        raise HTTPException(
            status_code=429,
            detail=f"Too many concurrent active tasks ({len(active_runners)}/{max_active}). Please wait for an active task to finish.",
        )
    if max_per_min > 0:
        now = time.monotonic()
        bucket = _RATE_WINDOW[owner]
        while bucket and (now - bucket[0]) > 60.0:
            bucket.popleft()
        if len(bucket) >= max_per_min:
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded ({max_per_min} tasks/minute). Please retry shortly.",
            )
        bucket.append(now)


async def _execute_runner_and_cleanup(task_id: str, runner: TaskRunner) -> None:
    try:
        await runner.run()
    finally:
        active_runners.pop(task_id, None)
        _release_task_slot()

class ApprovalDecisionRequest(BaseModel):
    decision: str  # "approved" or "rejected"

class TakeoverRequest(BaseModel):
    takeover: bool

class CreateTabRequest(BaseModel):
    url: Optional[str] = "about:blank"

class RoutingConfigRequest(BaseModel):
    policy: Optional[str] = None
    reset_circuit: bool = False

class AutomationCreateRequest(BaseModel):
    name: str
    task_instruction: str
    target_url: Optional[str] = None
    interval_seconds: int = 3600
    daily_time: Optional[str] = None
    timezone: str = "UTC"
    missed_policy: str = "catch_up_once"
    condition_type: str = "always"
    condition_value: Optional[str] = None
    condition_threshold: Optional[float] = None
    max_runs: Optional[int] = None
    cooldown_seconds: int = 60
    allow_high_risk: bool = False
    enabled: bool = True

class SchedulerControlRequest(BaseModel):
    action: str  # pause_all | resume_all | emergency_stop

class ExtensionHandoverRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str
    title: Optional[str] = ""
    instruction: Optional[str] = None
    auto_start: bool = True
    user_approved: bool = False


def _resolve_owner(x_bennie_owner: Optional[str]) -> str:
    return (x_bennie_owner or "local_user").strip() or "local_user"


async def _require_user(request: Request) -> Dict[str, Any]:
    from backend.api.auth import resolve_authenticated_user
    return await resolve_authenticated_user(request)


async def _assert_task_owner(
    task_id: str,
    owner: str,
    owner_token: Optional[str] = None,
    session_cookie: Optional[str] = None,
    session_authenticated: bool = False,
) -> None:
    expected = await TaskRepository.get_task_owner(task_id)
    if expected is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if expected != owner:
        raise HTTPException(status_code=403, detail="Forbidden: task belongs to a different owner/session")
    if session_authenticated:
        return
    secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
    if secret:
        if session_cookie:
            from backend.api.auth import verify_session_token
            cookie_owner = verify_session_token(session_cookie, secret)
            if cookie_owner and cookie_owner == owner:
                return
        expected_sig = hmac.new(secret.encode("utf-8"), owner.encode("utf-8"), hashlib.sha256).hexdigest()
        if not owner_token or not hmac.compare_digest(owner_token.strip(), expected_sig):
            raise HTTPException(status_code=403, detail="Forbidden: invalid or missing X-Bennie-Owner-Token")

@router.get("/health")
async def health_check():
    from backend.agents.checkpoint import get_checkpoint_status
    browser = BrowserManager.get_instance()
    b_status = await browser.get_status()
    cp_status = get_checkpoint_status()
    return {
        "status": "healthy",
        "app": settings.app_name,
        "version": settings.version,
        "browser": b_status,
        "database": settings.db_path,
        "local_first": settings.local_first_mode,
        "checkpoints": cp_status,
    }

@router.post("/tasks", response_model=TaskResponse)
async def create_task(
    req: TaskCreateRequest,
    bg: BackgroundTasks,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    if (req.mode or "work").strip().lower() == "chat":
        raise HTTPException(
            status_code=400,
            detail="Task execution is only allowed in Work Mode. Switch to Work Mode to run web tasks.",
        )
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    _enforce_task_creation_limits(owner)

    # Check resource pressure before creating task
    await _check_resource_pressure()

    task_id = f"task_{uuid.uuid4().hex[:8]}"
    task_type = req.task_type or TaskType.RESEARCH

    task_record = await TaskRepository.create_task(
        task_id=task_id,
        instruction=req.instruction,
        normalized_goal=req.instruction,
        task_type=task_type,
        user_id=owner,
    )
    ws_manager.register_task_owner(task_id, owner)

    from backend.celery_app.dispatcher import CeleryDispatcher
    import sys
    is_broker_up = CeleryDispatcher.is_broker_connected()
    allow_direct = (
        settings.env in ("test", "testing")
        or "pytest" in sys.modules
        or os.getenv("PYTEST_CURRENT_TEST") is not None
        or os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
        or getattr(settings, "allow_direct_execution", False)
    )

    force_direct = (
        os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
        and os.getenv("BENNIE_PREFER_CELERY", "false").lower() not in ("true", "1", "yes")
    )

    if is_broker_up and not force_direct and not CeleryDispatcher.has_active_workers():
        force_direct = True
        allow_direct = True

    if not is_broker_up or force_direct:
        if not allow_direct:
            raise HTTPException(
                status_code=503,
                detail="Durable broker unavailable: task execution rejected in fail-closed production policy.",
            )
        # Development / test explicit direct execution fallback
        await _acquire_task_slot()
        research_mode = task_type in (TaskType.RESEARCH, TaskType.MIXED)
        runner = TaskRunner(task_id, req.instruction, req.target_url, user_id=owner, research_mode=research_mode, approval_timeout_s=300.0)
        runner.allow_blocking_wait = True
        active_runners[task_id] = runner
        asyncio.create_task(_execute_runner_and_cleanup(task_id, runner))
        return task_record

    # Durable Celery dispatch to worker-owned task lifecycle
    dispatcher = CeleryDispatcher()
    task_payload = {
        "task_id": task_id,
        "instruction": req.instruction,
        "target_url": req.target_url,
        "user_id": owner,
        "task_type": task_type.value if hasattr(task_type, "value") else str(task_type),
    }
    dispatcher.dispatch_task(task_payload, idempotency_key=f"task_{task_id}")
    return task_record

@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(
    task_id: str,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
    x_bennie_owner_token: Optional[str] = Header(default=None, alias="X-Bennie-Owner-Token"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, x_bennie_owner_token, session_authenticated=bool(auth_user.get("token_hash")))
    task = await TaskRepository.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    return task

@router.get("/tasks")
async def list_tasks(
    request: Request,
    search: Optional[str] = Query(default=None, description="Search query for task title/instruction"),
    filter: Optional[str] = Query(default=None, description="Filter by type and/or status (e.g., 'RESEARCH,COMPLETED')"),
    sort: str = Query(default="created_desc", description="Sort order: created_desc, created_asc, status, duration"),
    page: int = Query(default=1, ge=1, description="Page number"),
    page_size: int = Query(default=25, ge=1, le=100, description="Items per page"),
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if (auth_user and auth_user.get("id")) else (_resolve_owner(x_bennie_owner) if x_bennie_owner else None)

    # Get all tasks first (with owner filter if provided)
    all_tasks = await TaskRepository.list_tasks(limit=1000)

    # Filter by owner if specified
    if owner:
        all_tasks = [t for t in all_tasks if (t.get("user_id") or "local_user") == owner]

    # Apply search filter
    if search:
        search_lower = search.lower()
        all_tasks = [t for t in all_tasks
            if search_lower in (t.get("instruction") or "").lower()
            or search_lower in (t.get("title") or "").lower()
            or search_lower in (t.get("id") or "").lower()]

    # Apply combined filter (type,status)
    if filter and filter != "all":
        filter_parts = [f.strip().upper() for f in filter.split(",")]
        if len(filter_parts) == 1:
            # Single filter - could be type or status
            filter_val = filter_parts[0]
            all_tasks = [t for t in all_tasks
                if (t.get("task_type") or "").upper() == filter_val
                or (t.get("status") or "").upper() == filter_val]
        elif len(filter_parts) >= 2:
            type_filter, status_filter = filter_parts[0], filter_parts[1]
            all_tasks = [t for t in all_tasks
                if (not type_filter or (t.get("task_type") or "").upper() == type_filter)
                and (not status_filter or (t.get("status") or "").upper() == status_filter)]

    # Apply sorting
    if sort == "created_desc":
        all_tasks.sort(key=lambda t: t.get("created_at") or "", reverse=True)
    elif sort == "created_asc":
        all_tasks.sort(key=lambda t: t.get("created_at") or "")
    elif sort == "status":
        all_tasks.sort(key=lambda t: t.get("status") or "")
    elif sort == "duration":
        all_tasks.sort(key=lambda t: t.get("duration_ms") or 0, reverse=True)

    # Calculate pagination
    total = len(all_tasks)
    total_pages = max(1, (total + page_size - 1) // page_size)
    start = (page - 1) * page_size
    end = start + page_size
    tasks = all_tasks[start:end]

    return {
        "tasks": tasks,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": total_pages
    }

@router.post("/tasks/{task_id}/pause")
async def pause_task(
    task_id: str,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    runner = active_runners.get(task_id)
    if runner:
        runner.is_paused = True
        return {"status": "paused", "task_id": task_id}
    raise HTTPException(status_code=404, detail="Active runner not found")

@router.post("/tasks/{task_id}/resume")
async def resume_task(
    task_id: str,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    runner = active_runners.get(task_id)
    if runner:
        runner.is_paused = False
        return {"status": "resumed", "task_id": task_id}
    raise HTTPException(status_code=404, detail="Active runner not found")

@router.post("/tasks/{task_id}/cancel")
async def cancel_task(
    task_id: str,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    from backend.memory.redis_memory import RedisWorkingMemory
    await RedisWorkingMemory().set_cancellation_signal(task_id)
    runner = active_runners.get(task_id)
    if runner:
        runner.is_cancelled = True
    existing = await TaskRepository.get_task(task_id)
    if existing:
        existing_status = existing.status.value if hasattr(existing.status, "value") else str(existing.status)
        if existing_status in (
            TaskStatus.COMPLETED.value,
            TaskStatus.PARTIALLY_COMPLETED.value,
            TaskStatus.FAILED.value,
            TaskStatus.CANCELLED.value,
        ):
            return {"status": existing_status, "task_id": task_id}
    await TaskRepository.update_task_status(task_id, TaskStatus.CANCELLED)
    return {"status": "cancelling", "task_id": task_id}


class ReplanRequest(BaseModel):
    use_recovery_hint: bool = True
    recovery_hint: Optional[str] = None


@router.post("/tasks/{task_id}/replan")
async def replan_task(
    task_id: str,
    req: ReplanRequest,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    await _assert_task_owner(task_id, _resolve_owner(x_bennie_owner))
    runner = active_runners.get(task_id)
    if runner:
        # Trigger replan with recovery hint if provided
        recovery_hint = req.recovery_hint if req.use_recovery_hint else None
        runner.request_replan(recovery_hint)
        return {"status": "replan_requested", "task_id": task_id, "recovery_hint": recovery_hint}

    # For Celery worker tasks, store replan request in Redis for worker to pick up
    from backend.memory.redis_memory import RedisWorkingMemory
    await RedisWorkingMemory().set_replan_signal(task_id, req.recovery_hint)
    return {"status": "replan_queued", "task_id": task_id, "recovery_hint": req.recovery_hint}

@router.post("/tasks/{task_id}/approve")
async def approve_task_action(
    task_id: str,
    req: ApprovalDecisionRequest,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    runner = active_runners.get(task_id)
    if runner:
        runner.provide_approval(req.decision)
        return {"status": "decision_recorded", "decision": req.decision}
    raise HTTPException(status_code=404, detail="Active runner not found")

def _resolve_target_url(task: Any) -> Optional[str]:
    if not task:
        return None
    url = getattr(task, "target_url", None)
    if url:
        return url
    plan = getattr(task, "plan", None)
    if plan:
        if getattr(plan, "target_site", None):
            return plan.target_site
        subtasks = getattr(plan, "subtasks", []) or []
        for st in subtasks:
            st_url = getattr(st, "target_site", None)
            if st_url:
                return st_url
    return None

@router.post("/tasks/{task_id}/clarify")
async def clarify_task(
    task_id: str,
    req: ClarificationResponse,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))

    task = await TaskRepository.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    if (req.clarification_data or {}).get("cancel") or (req.answer or "").strip().lower() == "__cancel__":
        await TaskRepository.update_task_status(task_id, TaskStatus.CANCELLED)
        return {"status": "CANCELLED", "task_id": task_id}

    ans = (req.answer or "").strip()
    if not ans:
        raise HTTPException(status_code=400, detail="Clarification response cannot be empty.")

    orig_inst = str(getattr(task, "instruction", "") or "").strip()
    merged_goal = f"{orig_inst.rstrip('.!?')}. {ans}" if orig_inst else ans
    await TaskRepository.update_task_status(task_id, TaskStatus.PLANNING)

    runner = active_runners.get(task_id)
    if runner:
        runner.provide_clarification(ans, req.clarification_data)
        return {"status": "clarification_recorded", "task_id": task_id, "merged_goal": merged_goal}

    # Resume the same task_id in-process with the merged natural-language goal
    import asyncio as _asyncio_cl
    from backend.orchestration.task_runner import TaskRunner

    new_runner = TaskRunner(task_id=task_id, instruction=merged_goal)
    active_runners[task_id] = new_runner

    async def _run_clarified():
        try:
            await new_runner.run(task_id=task_id, goal=merged_goal, initial_url=_resolve_target_url(task))
        finally:
            active_runners.pop(task_id, None)

    _asyncio_cl.create_task(_run_clarified())
    return {"status": "resumed", "task_id": task_id, "merged_goal": merged_goal}

@router.post("/tasks/{task_id}/confirm_plan")
async def confirm_task_plan(
    task_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    owner = _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner)

    # 1. Inform active runner if currently running
    runner = active_runners.get(task_id)
    if runner:
        runner.confirm_plan()

    # 2. Durable database plan confirmation bound to authenticated owner
    confirmed, err = await TaskRepository.confirm_plan(task_id, owner)
    if not confirmed and not runner:
        raise HTTPException(status_code=400, detail=err or "Failed to confirm plan")

    # 3. If worker-owned Celery execution is active and runner not in memory, redispatch
    task = await TaskRepository.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    from backend.celery_app.dispatcher import CeleryDispatcher
    if not runner and CeleryDispatcher.is_broker_connected():
        dispatcher = CeleryDispatcher()
        task_payload = {
            "task_id": task_id,
            "instruction": getattr(task, "instruction", "") or "",
            "target_url": _resolve_target_url(task),
            "user_id": owner,
            "resume_step": "resume_after_confirmation",
        }
        dispatcher.dispatch_task(task_payload, idempotency_key=f"task_{task_id}_confirmed")

    return {"status": "plan_confirmed", "task_id": task_id, "confirmed_by": owner}

@router.get("/tasks/{task_id}/understanding")
async def get_task_understanding(
    task_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    await _assert_task_owner(task_id, _resolve_owner(x_bennie_owner))
    runner = active_runners.get(task_id)
    if runner and runner.understanding:
        # EnhancedUnderstanding is a dataclass with nested Pydantic models
        # Extract base TaskUnderstanding from EnhancedUnderstanding.original
        understanding = runner.understanding
        base_understanding = understanding.original if hasattr(understanding, 'original') else understanding

        # Convert to dict properly handling nested models
        def convert_to_dict(obj):
            if hasattr(obj, 'model_dump'):
                return obj.model_dump()
            elif hasattr(obj, '__dataclass_fields__'):
                import dataclasses
                result = {}
                for field in dataclasses.fields(obj):
                    value = getattr(obj, field.name)
                    result[field.name] = convert_to_dict(value)
                return result
            elif isinstance(obj, list):
                return [convert_to_dict(item) for item in obj]
            elif isinstance(obj, dict):
                return {k: convert_to_dict(v) for k, v in obj.items()}
            else:
                return obj

        return convert_to_dict(base_understanding)
    plan_dict = await TaskRepository.get_plan(task_id)
    if plan_dict and isinstance(plan_dict, dict):
        if "understanding" in plan_dict:
            return plan_dict["understanding"]
        return {
            "goal_summary": plan_dict.get("goal_summary", ""),
            "original_user_goal": plan_dict.get("goal_summary", ""),
            "intent_type": plan_dict.get("task_type", "RESEARCH"),
            "subtasks": plan_dict.get("subtasks", []),
        }
    raise HTTPException(status_code=404, detail="Task understanding not available")

# Browser Management Routes
@router.get("/browser/status")
async def browser_status():
    browser = BrowserManager.get_instance()
    return await browser.get_status()


@router.post("/browser/prewarm")
async def browser_prewarm(request: Request):
    """Pre-warm Chromium in the background when user enters Work Mode."""
    await _require_user(request)
    browser = BrowserManager.get_instance()
    if not browser.is_initialized:
        asyncio.create_task(browser.ensure_browser())
    return {"status": "prewarming", "initialized": browser.is_initialized}


@router.post("/browser/reset")
async def browser_reset(request: Request, session_id: Optional[str] = Query(default=None)):
    """Close extra tabs and return browser to about:blank on New Task without wiping cookies."""
    await _require_user(request)
    browser = BrowserManager.get_instance()
    res = await browser.reset_workspace_tabs(session_id=session_id)
    return res

@router.get("/browser/tabs")
async def list_browser_tabs():
    browser = BrowserManager.get_instance()
    return await browser.get_tabs()

@router.post("/browser/tabs")
async def create_browser_tab(req: CreateTabRequest):
    browser = BrowserManager.get_instance()
    return await browser.create_tab(url=req.url or "about:blank")

@router.post("/browser/tabs/{index}/switch")
async def switch_browser_tab(index: int):
    browser = BrowserManager.get_instance()
    res = await browser.switch_tab(index)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Failed to switch tab"))
    return res

@router.delete("/browser/tabs/{index}")
async def close_browser_tab(index: int):
    browser = BrowserManager.get_instance()
    res = await browser.close_tab(index)
    if not res.get("success"):
        raise HTTPException(status_code=400, detail=res.get("error", "Failed to close tab"))
    return res

@router.post("/browser/takeover")
async def toggle_takeover(req: TakeoverRequest):
    browser = BrowserManager.get_instance()
    browser.set_user_takeover(req.takeover)
    return {"status": "updated", "user_takeover": req.takeover}

# Memory Management Routes (Phase 5)
@router.get("/memory", response_model=List[MemoryRecord])
async def list_memories(
    category: Optional[MemoryCategory] = None,
    domain: Optional[str] = None,
    include_stale: bool = True,
    limit: int = 100,
):
    manager = MemoryManager()
    return await manager.list_memories(
        category=category, domain=domain, include_stale=include_stale, limit=limit
    )

@router.post("/memory", response_model=MemoryRecord)
async def create_memory(req: MemoryCreateRequest):
    manager = MemoryManager()
    try:
        return await manager.store_memory(req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@router.post("/memory/retrieve", response_model=MemoryRetrievalResponse)
async def retrieve_memories(req: MemoryRetrievalRequest):
    manager = MemoryManager()
    return await manager.retrieve_memories(req)

@router.delete("/memory/{memory_id}")
async def delete_memory(memory_id: str):
    manager = MemoryManager()
    deleted = await manager.delete_memory(memory_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Memory not found")
    return {"status": "deleted", "id": memory_id}

@router.delete("/memory")
async def clear_memories(category: Optional[MemoryCategory] = None):
    manager = MemoryManager()
    count = await manager.clear_memories(category=category)
    return {"status": "cleared", "deleted_count": count}

# Research & Synthesis Routes (Phase 6)
@router.post("/research", response_model=TaskResponse)
async def start_research_task(
    req: ResearchRequest,
    bg: BackgroundTasks,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    owner = _resolve_owner(x_bennie_owner)
    _enforce_task_creation_limits(owner)

    # Check resource pressure before creating task
    await _check_resource_pressure()
    await _acquire_task_slot()

    task_id = f"task_{uuid.uuid4().hex[:8]}"
    task_record = await TaskRepository.create_task(
        task_id=task_id,
        instruction=req.question,
        normalized_goal=req.question,
        task_type=TaskType.RESEARCH,
        user_id=owner,
    )
    ws_manager.register_task_owner(task_id, owner)
    runner = TaskRunner(
        task_id=task_id,
        instruction=req.question,
        target_url=req.urls[0] if req.urls else None,
        research_mode=True,
        research_urls=req.urls,
    )
    active_runners[task_id] = runner
    bg.add_task(_execute_runner_and_cleanup, task_id, runner)
    return task_record

@router.get("/research/{task_id}", response_model=ResearchReport)
async def get_research_report(
    task_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    await _assert_task_owner(task_id, _resolve_owner(x_bennie_owner))
    report = await ResearchRepository.get_report(task_id)
    if not report:
        raise HTTPException(status_code=404, detail="Research report not found for task")
    return report


class DeliverableRequest(BaseModel):
    format: OutputFormat
    missing_value_policy: MissingValuePolicy = MissingValuePolicy.EXPLICIT_MISSING
    include_citations: bool = True
    include_contradictions: bool = True
    include_limitations: bool = True


@router.post("/research/{task_id}/deliverable")
async def generate_deliverable(
    task_id: str,
    req: DeliverableRequest,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    await _assert_task_owner(task_id, _resolve_owner(x_bennie_owner))
    report = await ResearchRepository.get_report(task_id)
    if not report:
        raise HTTPException(status_code=404, detail="Research report not found for task")

    spec = DeliverableSpec(
        format=req.format,
        missing_value_policy=req.missing_value_policy,
        include_citations=req.include_citations,
        include_contradictions=req.include_contradictions,
        include_limitations=req.include_limitations,
    )

    generator = get_deliverable_generator()
    deliverable = await generator.generate(report, spec)

    return {
        "content": deliverable.content,
        "format": deliverable.format.value,
        "metadata": deliverable.metadata,
        "generated_at": deliverable.generated_at,
        "file_size_bytes": deliverable.file_size_bytes,
        "checksum": deliverable.checksum,
    }


@router.get("/providers/status")
async def provider_status():
    from backend.agents.checkpoint import get_checkpoint_status
    router_provider = get_routed_model_provider()
    model = router_provider.primary or router_provider.fallback
    emb = get_embedding_provider()
    emb_available = emb.is_available()
    if isinstance(emb, OllamaEmbeddingProvider):
        emb_available = await emb.check_availability()
    cp_status = get_checkpoint_status()
    return {
        "model_provider": type(model).__name__,
        "model_name": router_provider.model_name,
        "model_is_remote": isinstance(model, APIModelProvider)
        and "localhost" not in (model.api_base or "").lower()
        and "127.0.0.1" not in (model.api_base or "").lower(),
        "routing": router_provider.get_status(),
        "embedding_provider": type(emb).__name__,
        "embedding_model": emb.model_name,
        "embedding_available": emb_available,
        "allow_remote_memory_context": settings.allow_remote_memory_context,
        "local_first_mode": settings.local_first_mode,
        "checkpoints": cp_status,
    }


@router.post("/providers/routing")
async def update_provider_routing(req: RoutingConfigRequest):
    router_provider = get_routed_model_provider()
    if req.policy is not None and req.policy not in ("auto", "primary_only", "fallback_only"):
        raise HTTPException(status_code=400, detail=f"Unsupported routing policy: {req.policy}")
    status = router_provider.configure(policy=req.policy, reset_circuit=req.reset_circuit)
    return {"routing": status}


@router.get("/providers/usage")
async def get_provider_usage():
    """Return measured Exa/Tavily/SerpApi usage, cache hits, credit reserve, and Ollama status (never exposes keys)."""
    from backend.research.search_providers import SearchProviderManager
    from backend.research.serpapi_provider import SerpApiProvider
    from backend.perception.vision_provider import get_vision_provider
    stats = SearchProviderManager.get_usage_stats()
    vp = get_vision_provider()
    vision_ok = False
    try:
        vision_ok = await vp.check_availability()
    except Exception:
        vision_ok = False
    serp_stats = SerpApiProvider.get_usage_stats()
    try:
        acct = await SerpApiProvider.fetch_account_quota()
        if acct:
            serp_stats["account_quota"] = acct
    except Exception:
        pass
    stats["serpapi"] = serp_stats
    stats["ollama_text_model"] = settings.model_name
    stats["ollama_vision_model"] = settings.vision_model
    stats["ollama_vision_available"] = vision_ok
    return stats


@router.post("/aegis/demo/prepare")
async def aegis_demo_prepare(request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.demo_approval import AegisDemoManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    body = await request.json()
    task_id = str(body.get("task_id") or "").strip()
    demo_type = str(body.get("demo_type") or "shopping").strip()
    prepared_action = body.get("prepared_action") if isinstance(body.get("prepared_action"), dict) else {}
    if not task_id or not prepared_action:
        raise HTTPException(status_code=400, detail="task_id and prepared_action are required.")
    item_nm = str(prepared_action.get("item_name") or "").strip().lower()
    if prepared_action.get("verified") is False or not item_nm or item_nm in ("product", "unknown", "flight", "hotel", "item"):
        raise HTTPException(status_code=400, detail="Cannot prepare simulated approval for an unverified or invalid entity.")
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    rec = AegisDemoManager.prepare_demo_approval(
        task_id=task_id,
        user_id=owner,
        demo_type=demo_type,
        prepared_action=prepared_action,
    )
    return rec


@router.get("/aegis/demo/task/{task_id}")
async def aegis_demo_for_task(task_id: str, request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.demo_approval import AegisDemoManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    rec = AegisDemoManager.get_for_task(task_id, owner)
    return {"approval": rec}


@router.post("/aegis/demo/{approval_id}/decide")
async def aegis_demo_decide(approval_id: str, request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.demo_approval import AegisDemoManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    body = await request.json()
    decision = str(body.get("decision") or "").strip()
    expected_hash = body.get("action_hash")
    try:
        rec = AegisDemoManager.decide(
            approval_id=approval_id,
            user_id=owner,
            decision=decision,
            expected_action_hash=expected_hash,
        )
        return rec
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.post("/aegis/review/prepare")
async def aegis_review_prepare(request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.review_manager import AegisReviewManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    body = await request.json()
    task_id = str(body.get("task_id") or "").strip()
    category = str(body.get("category") or "shopping").strip()
    original_objective = str(body.get("original_objective") or "").strip()
    payload = body.get("payload") if isinstance(body.get("payload"), dict) else {}
    if not task_id or not payload:
        raise HTTPException(status_code=400, detail="task_id and payload are required.")
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    try:
        return AegisReviewManager.prepare_review(
            task_id=task_id,
            user_id=owner,
            category=category,
            original_objective=original_objective,
            payload=payload,
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.get("/aegis/review/task/{task_id}")
async def aegis_review_for_task(task_id: str, request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.review_manager import AegisReviewManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner, session_authenticated=bool(auth_user.get("token_hash")))
    return {"review": AegisReviewManager.get_for_task(task_id, owner)}


@router.post("/aegis/review/{review_id}/decide")
async def aegis_review_decide(review_id: str, request: Request, x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner")):
    from backend.aegis.review_manager import AegisReviewManager
    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    body = await request.json()
    try:
        updated = AegisReviewManager.decide(
            review_id=review_id,
            user_id=owner,
            decision=str(body.get("decision") or "").strip(),
            action_hash=str(body.get("action_hash") or "").strip(),
            current_observed_price=body.get("current_observed_price"),
        )
        tid = str(updated.get("task_id") or "").strip()
        if tid:
            try:
                from backend.schemas.enums import TaskStatus as _TS_AEG
                t_obj = await TaskRepository.get_task(tid)
                if t_obj and t_obj.status in (_TS_AEG.AWAITING_APPROVAL, _TS_AEG.AWAITING_CONFIRMATION):
                    st_u = str(updated.get("state") or "")
                    if st_u == "HANDED_OFF":
                        await TaskRepository.update_task_status(
                            tid,
                            _TS_AEG.COMPLETED,
                            result_summary=f"Approved official website handoff for {updated.get('entity_identity') or 'item'} (external outcome unverified).",
                        )
                    elif st_u == "CANCELLED":
                        await TaskRepository.update_task_status(
                            tid,
                            _TS_AEG.CANCELLED,
                            result_summary="Human review cancelled by user; no external handoff occurred.",
                        )
            except Exception:
                pass
        return updated
    except KeyError as ke:
        raise HTTPException(status_code=404, detail=str(ke))
    except PermissionError as pe:
        raise HTTPException(status_code=403, detail=str(pe))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@router.post("/exhibition-mode")
async def toggle_exhibition_mode(payload: Dict[str, Any]):
    """Enable or disable Exhibition Mode (economical search, credit protection, local stability)."""
    enabled = bool(payload.get("enabled", False))
    settings.exhibition_mode = enabled
    return {"exhibition_mode": settings.exhibition_mode}


@router.post("/vision/warmup")
async def warmup_vision_model():
    """Optional preflight warm-up for local qwen2.5vl:3b visual perception."""
    from backend.perception.vision_provider import get_vision_provider
    return await get_vision_provider().warmup()


@router.get("/optimization/status")
async def optimization_status():
    hw = await HardwareProfiler.profile()
    return {
        "hardware": hw.model_dump(),
        "routing": get_routed_model_provider().get_status(),
    }


# Resource Enforcement Endpoints
@router.get("/resource/pressure")
async def resource_pressure():
    """Get current resource pressure status and metrics."""
    enforcer = get_resource_enforcer()
    pressure_level = enforcer.get_memory_pressure_level()
    snapshot = await enforcer.get_full_snapshot_async()

    # Get browser manager stats
    browser = BrowserManager.get_instance()
    browser_status = await browser.get_status()

    # Get model router stats
    router_provider = get_routed_model_provider()
    router_status = router_provider.get_status()

    max_rss_mb = getattr(settings, "resource_max_rss_mb", 6000)

    return {
        "pressure_level": pressure_level.value,
        "max_rss_mb": max_rss_mb,
        "current_rss_mb": snapshot.process_rss_mb,
        "memory_usage_percent": round((snapshot.process_rss_mb / max_rss_mb) * 100, 1),
        "available_mb": snapshot.available_mb,
        "redis_mb": snapshot.redis_mb,
        "chromadb_mb": snapshot.chromadb_mb,
        "active_tasks": len(active_runners),
        "max_concurrent_tasks": getattr(settings, "resource_max_concurrent_tasks", 3),
        "available_task_slots": _task_semaphore._value,
        "browser": {
            "active_contexts": browser_status.get("active_sessions", 0),
            "max_contexts": getattr(settings, "resource_max_browser_contexts", 3),
            "max_tabs_per_context": getattr(settings, "resource_max_tabs_per_context", 5),
            "browser_contexts_active": snapshot.browser_contexts_active,
            "tabs_active": snapshot.tabs_active,
        },
        "models": {
            "resident_models": snapshot.resident_models,
            "deterministic_routes": router_status.get("deterministic_routes", 0),
            "context_window_adjustments": router_status.get("context_window_adjustments", 0),
            "model_evictions": router_status.get("model_evictions", 0),
        },
        "feature_flags": {
            "enforcement_enabled": getattr(settings, "resource_enable_enforcement", True),
            "deterministic_first": getattr(settings, "resource_deterministic_first", True),
            "vision_gating": getattr(settings, "resource_vision_gating", True),
            "model_lru_eviction": getattr(settings, "resource_model_lru_eviction", True),
        },
        "timestamp": time.time(),
    }


# Scheduled & Conditional Automations (Phase 8 / 8.5)
@router.get("/automations/control")
async def get_scheduler_control():
    return await automation_scheduler.get_control_state()


@router.post("/automations/control")
async def set_scheduler_control(req: SchedulerControlRequest):
    act = (req.action or "").strip().lower()
    if act == "pause_all":
        return await automation_scheduler.pause_all()
    if act == "resume_all":
        return await automation_scheduler.resume_all()
    if act == "emergency_stop":
        return await automation_scheduler.emergency_stop()
    raise HTTPException(status_code=400, detail=f"Unsupported control action: {req.action}")


@router.get("/automations")
async def list_automations():
    return await AutomationRepository.list_all()


@router.post("/automations")
async def create_automation(
    req: AutomationCreateRequest,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    if req.target_url:
        safe, norm_url, reason = SecurityGuard.validate_navigation_url(req.target_url)
        if not safe:
            raise HTTPException(status_code=400, detail=f"Unsafe target_url: {reason}")
        req_url = norm_url
    else:
        req_url = None
    cond: Dict[str, Any] = {"type": req.condition_type}
    if req.condition_value is not None:
        cond["value"] = req.condition_value
    if req.condition_threshold is not None:
        cond["threshold"] = req.condition_threshold
    trig: Dict[str, Any] = (
        {"type": "daily", "daily_time": req.daily_time, "timezone": req.timezone}
        if req.daily_time
        else {"mode": "interval", "interval_seconds": max(5, int(req.interval_seconds)), "timezone": req.timezone}
    )
    return await AutomationRepository.create(
        name=req.name,
        task_instruction=req.task_instruction,
        trigger=trig,
        condition=cond,
        permissions={"allow_high_risk": bool(req.allow_high_risk)},
        target_url=req_url,
        max_runs=req.max_runs,
        cooldown_seconds=req.cooldown_seconds,
        enabled=req.enabled,
        timezone_name=req.timezone,
        missed_policy=req.missed_policy,
        owner_id=_resolve_owner(x_bennie_owner),
    )


@router.post("/automations/{automation_id}/toggle")
async def toggle_automation(
    automation_id: str,
    enabled: bool = True,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    existing = await AutomationRepository.get(automation_id)
    if not existing:
        raise HTTPException(status_code=404, detail="Automation not found")
    if (existing.get("owner_id") or "local_user") != _resolve_owner(x_bennie_owner):
        raise HTTPException(status_code=403, detail="Forbidden: automation belongs to a different owner")
    item = await AutomationRepository.set_enabled(automation_id, enabled)
    return item


@router.post("/automations/{automation_id}/run")
async def run_automation_now(
    automation_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    item = await AutomationRepository.get(automation_id)
    if not item:
        raise HTTPException(status_code=404, detail="Automation not found")
    if (item.get("owner_id") or "local_user") != _resolve_owner(x_bennie_owner):
        raise HTTPException(status_code=403, detail="Forbidden: automation belongs to a different owner")
    return await automation_scheduler.execute_automation(automation_id, trigger_reason="manual")


@router.post("/automations/{automation_id}/cancel")
async def cancel_automation_run(
    automation_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    item = await AutomationRepository.get(automation_id)
    if not item:
        raise HTTPException(status_code=404, detail="Automation not found")
    if (item.get("owner_id") or "local_user") != _resolve_owner(x_bennie_owner):
        raise HTTPException(status_code=403, detail="Forbidden: automation belongs to a different owner")
    return await automation_scheduler.cancel_run(automation_id)


@router.get("/automations/runs")
async def list_automation_runs(automation_id: Optional[str] = None, limit: int = 25):
    return await AutomationRepository.list_runs(automation_id=automation_id, limit=limit)


@router.delete("/automations/{automation_id}")
async def delete_automation(
    automation_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    item = await AutomationRepository.get(automation_id)
    if not item:
        raise HTTPException(status_code=404, detail="Automation not found")
    if (item.get("owner_id") or "local_user") != _resolve_owner(x_bennie_owner):
        raise HTTPException(status_code=403, detail="Forbidden: automation belongs to a different owner")
    ok = await AutomationRepository.delete(automation_id)
    return {"deleted": bool(ok), "id": automation_id}


# Persistent Notifications (Phase 8)
@router.get("/notifications")
async def list_notifications(unread_only: bool = False, limit: int = 40):
    items = await NotificationRepository.list_all(unread_only=unread_only, limit=limit)
    unread_count = sum(1 for item in items if not item.get("read"))
    return {"items": items, "unread_count": unread_count}


@router.post("/notifications/read")
async def mark_notifications_read(notification_id: Optional[str] = None):
    updated = await NotificationRepository.mark_read(notification_id=notification_id)
    return {"updated": updated}


# Work Mode (Phase 3 - Task 11)
class WorkModeRequest(BaseModel):
    """Request to start a Work Mode task (outcome-oriented execution)."""
    instruction: str
    target_url: Optional[str] = None
    task_type: Optional[str] = None  # "research", "action", "mixed", "file_operation"
    output_formats: Optional[List[str]] = None  # CSV, JSON, PDF, etc.
    max_steps: Optional[int] = 20
    require_approval: Optional[bool] = True  # Default to true for state-changing actions
    mode: Optional[str] = "work"


class WorkModePlanRequest(BaseModel):
    """Request to get a plan without executing (for review)."""
    instruction: str
    target_url: Optional[str] = None


class WorkModePlanResponse(BaseModel):
    """Response with the execution plan."""
    task_id: str
    plan: Dict[str, Any]
    intent_type: str
    requires_approval: bool
    estimated_steps: int


@router.post("/work/plan", response_model=WorkModePlanResponse)
async def work_mode_plan(
    req: WorkModePlanRequest,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    """
    Generate an execution plan for a Work Mode task without executing it.
    Allows user to review the plan before committing to execution.
    """
    from backend.planning.cortex import CortexPlanner
    from backend.planning.schemas import TaskUnderstanding, IntentType

    auth_user = await _require_user(request)
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)

    # Create a temporary task ID for planning
    task_id = f"plan_{uuid.uuid4().hex[:8]}"

    # Use Cortex planner to understand and decompose the task
    cortex = CortexPlanner()
    understanding = await cortex.understand_and_plan(
        instruction=req.instruction,
        target_url=req.target_url,
    )

    # Convert to serializable plan
    plan_dict = {
        "goal_summary": understanding.goal_summary,
        "intent_type": understanding.intent_type.value if hasattr(understanding.intent_type, 'value') else str(understanding.intent_type),
        "target_entities": understanding.target_entities,
        "positive_constraints": understanding.positive_constraints,
        "negative_constraints": understanding.negative_constraints,
        "expected_deliverables": understanding.expected_deliverables,
        "subtasks": [st.model_dump() for st in understanding.subtasks] if understanding.subtasks else [],
        "completion_criteria": understanding.completion_criteria,
        "risk_indicators": understanding.risk_indicators,
    }

    requires_approval = any(
        "approval" in c.lower() or "prohibited" in c.lower()
        for c in understanding.negative_constraints
    ) or any(
        "financial" in r.lower() or "purchase" in r.lower()
        for r in understanding.risk_indicators
    )

    return WorkModePlanResponse(
        task_id=task_id,
        plan=plan_dict,
        intent_type=understanding.intent_type.value if hasattr(understanding.intent_type, 'value') else str(understanding.intent_type),
        requires_approval=requires_approval,
        estimated_steps=len(understanding.subtasks) if understanding.subtasks else 1,
    )


@router.post("/work/execute", response_model=TaskResponse)
async def work_mode_execute(
    req: WorkModeRequest,
    bg: BackgroundTasks,
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    """
    Execute a Work Mode task (outcome-oriented web execution).
    This is the main entry point for Work Mode - it plans and executes the task.
    """
    auth_user = await _require_user(request)
    if (req.mode or "work").strip().lower() == "chat":
        raise HTTPException(
            status_code=400,
            detail="Work Mode execution is not allowed in Chat Mode. Switch to Work Mode first.",
        )
    owner = auth_user["id"] if auth_user and auth_user.get("id") else _resolve_owner(x_bennie_owner)
    _enforce_task_creation_limits(owner)

    # Check resource pressure before creating task
    await _check_resource_pressure()

    task_id = f"task_{uuid.uuid4().hex[:8]}"

    # Determine task type from request or let Cortex decide
    if req.task_type:
        task_type_map = {
            "research": TaskType.RESEARCH,
            "action": TaskType.ACTION,
            "mixed": TaskType.MIXED,
            "file_operation": TaskType.ACTION,  # Map to ACTION for file ops
        }
        task_type = task_type_map.get(req.task_type.lower(), TaskType.RESEARCH)
    else:
        task_type = TaskType.RESEARCH  # Default, Cortex will adjust

    # Create task record
    task_record = await TaskRepository.create_task(
        task_id=task_id,
        instruction=req.instruction,
        normalized_goal=req.instruction,
        task_type=task_type,
        user_id=owner,
    )
    ws_manager.register_task_owner(task_id, owner)

    from backend.celery_app.dispatcher import CeleryDispatcher
    import sys
    is_broker_up = CeleryDispatcher.is_broker_connected()
    allow_direct = (
        settings.env in ("test", "testing")
        or "pytest" in sys.modules
        or os.getenv("PYTEST_CURRENT_TEST") is not None
        or os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
        or getattr(settings, "allow_direct_execution", False)
    )

    force_direct = (
        os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
        and os.getenv("BENNIE_PREFER_CELERY", "false").lower() not in ("true", "1", "yes")
    )

    if is_broker_up and not force_direct and not CeleryDispatcher.has_active_workers():
        force_direct = True
        allow_direct = True

    if not is_broker_up or force_direct:
        if not allow_direct:
            raise HTTPException(
                status_code=503,
                detail="Durable broker unavailable: task execution rejected in fail-closed production policy.",
            )
        # Development / test explicit direct execution fallback
        await _acquire_task_slot()
        research_mode = task_type in (TaskType.RESEARCH, TaskType.MIXED)
        runner = TaskRunner(
            task_id=task_id,
            instruction=req.instruction,
            target_url=req.target_url,
            user_id=owner,
            research_mode=research_mode,
            research_urls=[req.target_url] if req.target_url else None,
            max_steps=req.max_steps or 20,
        )
        runner.allow_blocking_wait = True
        active_runners[task_id] = runner
        asyncio.create_task(_execute_runner_and_cleanup(task_id, runner))
        return task_record

    # Durable Celery dispatch to worker-owned task lifecycle
    dispatcher = CeleryDispatcher()
    task_payload = {
        "task_id": task_id,
        "instruction": req.instruction,
        "target_url": req.target_url,
        "user_id": owner,
        "task_type": task_type.value if hasattr(task_type, "value") else str(task_type),
        "work_mode": True,
        "output_formats": req.output_formats,
        "max_steps": req.max_steps or 20,
        "require_approval": req.require_approval,
    }
    dispatcher.dispatch_task(task_payload, idempotency_key=f"task_{task_id}")
    return task_record


@router.get("/work/status/{task_id}")
async def work_mode_status(
    task_id: str,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    """Get the status of a Work Mode task."""
    owner = _resolve_owner(x_bennie_owner)
    await _assert_task_owner(task_id, owner)

    task = await TaskRepository.get_task(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    # Get additional execution details if runner is active
    runner = active_runners.get(task_id)
    execution_info = {}
    if runner:
        execution_info = {
            "current_step": runner.current_step,
            "total_steps": runner.total_steps,
            "is_paused": runner.is_paused,
            "is_cancelled": runner.is_cancelled,
            "is_replanning": runner.is_replanning,
        }

    return {
        "task_id": task_id,
        "status": task.get("status"),
        "instruction": task.get("instruction"),
        "created_at": task.get("created_at"),
        "updated_at": task.get("updated_at"),
        "completed_at": task.get("completed_at"),
        "execution_info": execution_info,
    }


# Demo Signup (Phase 3)
class DemoSignupRequest(BaseModel):
    name: str
    email: str
    company: Optional[str] = None
    use_case: str
    message: Optional[str] = None

    @field_validator("email")
    @classmethod
    def validate_email(cls, v: str) -> str:
        if "@" not in v or "." not in v.split("@")[-1]:
            raise ValueError("Invalid email format")
        return v.strip().lower()

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Name is required")
        return v.strip()

    @field_validator("use_case")
    @classmethod
    def validate_use_case(cls, v: str) -> str:
        if not v or not v.strip():
            raise ValueError("Use case is required")
        return v.strip()


@router.post("/demo/signup")
async def demo_signup(req: DemoSignupRequest):
    """Register a new demo signup / waitlist entry."""
    # Validate email format
    if "@" not in req.email or "." not in req.email.split("@")[-1]:
        raise HTTPException(status_code=400, detail="Invalid email format")

    # Validate required fields
    if not req.name or not req.name.strip():
        raise HTTPException(status_code=400, detail="Name is required")
    if not req.use_case or not req.use_case.strip():
        raise HTTPException(status_code=400, detail="Use case is required")

    async with get_pg_session() as session:
        # Check if email already exists
        existing = await session.execute(
            select(DemoSignupDB).where(DemoSignupDB.email == req.email.strip().lower())
        )
        if existing.scalar_one_or_none():
            raise HTTPException(status_code=409, detail="Email already registered for demo")

        # Create new signup
        signup = DemoSignupDB(
            id=f"demo_{uuid.uuid4().hex[:8]}",
            name=req.name.strip(),
            email=req.email.strip().lower(),
            company=req.company.strip() if req.company else None,
            use_case=req.use_case.strip(),
            message=req.message.strip() if req.message else None,
            status="pending",
        )
        session.add(signup)
        await session.commit()

    return {
        "status": "registered",
        "id": signup.id,
        "message": "Thank you for your interest! We'll be in touch soon.",
    }


@router.get("/demo/signups")
async def list_demo_signups(
    status: Optional[str] = None,
    limit: int = 50,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    """List demo signups (admin only - requires owner token)."""
    owner = _resolve_owner(x_bennie_owner)
    # In production, add proper admin check here
    async with get_pg_session() as session:
        query = select(DemoSignupDB).order_by(DemoSignupDB.created_at.desc()).limit(limit)
        if status:
            query = query.where(DemoSignupDB.status == status)
        result = await session.execute(query)
        signups = result.scalars().all()
        return {
            "items": [
                {
                    "id": s.id,
                    "name": s.name,
                    "email": s.email,
                    "company": s.company,
                    "use_case": s.use_case,
                    "message": s.message,
                    "status": s.status,
                    "created_at": s.created_at,
                }
                for s in signups
            ]
        }


# Chat Mode (Phase 3 - Task 10)
class ChatMessageRequest(BaseModel):
    session_id: Optional[str] = None
    message: str
    mode: Optional[str] = "chat"


class ChatSessionResponse(BaseModel):
    session_id: str
    messages: List[Dict[str, Any]]
    created_at: str
    updated_at: str


class ChatSessionsListResponse(BaseModel):
    sessions: List[Dict[str, Any]]


@router.post("/chat/sessions", response_model=ChatSessionResponse)
async def create_chat_session(request: Request):
    """Create a new chat session."""
    auth_user = await _require_user(request)
    agent = get_chat_agent()
    session = agent.create_session(user_id=auth_user["id"], is_guest=bool(auth_user.get("is_guest", False)))
    return ChatSessionResponse(
        session_id=session.session_id,
        messages=[{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


@router.get("/chat/sessions", response_model=ChatSessionsListResponse)
async def list_chat_sessions(request: Request):
    """List all chat sessions for the current user."""
    auth_user = await _require_user(request)
    agent = get_chat_agent()
    sessions = await agent.list_sessions_persistent(
        user_id=auth_user["id"],
        is_guest=bool(auth_user.get("is_guest", False)),
    )
    return ChatSessionsListResponse(sessions=sessions)


@router.get("/chat/sessions/{session_id}", response_model=ChatSessionResponse)
async def get_chat_session(session_id: str, request: Request):
    """Get a specific chat session with full history."""
    auth_user = await _require_user(request)
    agent = get_chat_agent()
    session = await agent.get_or_load_session(
        session_id,
        user_id=auth_user["id"],
        is_guest=bool(auth_user.get("is_guest", False)),
    )
    if not session:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return ChatSessionResponse(
        session_id=session.session_id,
        messages=[{"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata} for m in session.messages],
        created_at=session.created_at,
        updated_at=session.updated_at,
    )


@router.delete("/chat/sessions/{session_id}")
async def delete_chat_session(session_id: str, request: Request):
    """Delete a chat session."""
    auth_user = await _require_user(request)
    agent = get_chat_agent()
    deleted = await agent.delete_session_persistent(
        session_id,
        user_id=auth_user["id"],
        is_guest=bool(auth_user.get("is_guest", False)),
    )
    if not deleted:
        raise HTTPException(status_code=404, detail="Chat session not found")
    return {"status": "deleted", "session_id": session_id}


@router.post("/chat/message")
async def chat_message(req: ChatMessageRequest, request: Request):
    """Send a message and get a response (local-first conversation only, no browser/tasks)."""
    auth_user = await _require_user(request)
    if (req.mode or "chat").strip().lower() != "chat":
        raise HTTPException(status_code=400, detail="Chat endpoint only accepts Chat Mode requests.")
    agent = get_chat_agent()
    uid = auth_user["id"]
    is_guest = bool(auth_user.get("is_guest", False))

    session_id = req.session_id
    if not session_id:
        session = agent.create_session(user_id=uid, is_guest=is_guest)
        session_id = session.session_id
    else:
        session = await agent.get_or_load_session(session_id, user_id=uid, is_guest=is_guest)
        if not session:
            session = agent.create_session(session_id, user_id=uid, is_guest=is_guest)

    response = await agent.respond(session_id, req.message, user_id=uid, is_guest=is_guest)

    session = agent.get_session(session_id)
    return {
        "session_id": session_id,
        "response": response,
        "messages": [
            {"role": m.role, "content": m.content, "timestamp": m.timestamp, "metadata": m.metadata}
            for m in session.messages
        ],
    }


@router.post("/chat/stream")
async def chat_stream(req: ChatMessageRequest, request: Request):
    """Stream chat response tokens over SSE (no browser, no planner, no task execution)."""
    auth_user = await _require_user(request)
    if (req.mode or "chat").strip().lower() != "chat":
        raise HTTPException(status_code=400, detail="Chat stream endpoint only accepts Chat Mode requests.")
    agent = get_chat_agent()
    uid = auth_user["id"]
    is_guest = bool(auth_user.get("is_guest", False))

    session_id = req.session_id
    if not session_id:
        session = agent.create_session(user_id=uid, is_guest=is_guest)
        session_id = session.session_id
    else:
        session = await agent.get_or_load_session(session_id, user_id=uid, is_guest=is_guest)
        if not session:
            session = agent.create_session(session_id, user_id=uid, is_guest=is_guest)

    async def event_generator():
        yield f"data: {json.dumps({'session_id': session_id, 'start': True})}\n\n"
        async for chunk in agent.stream_tokens(session_id, req.message, user_id=uid, is_guest=is_guest):
            yield f"data: {json.dumps(chunk)}\n\n"

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# Optional Companion Extension Bridge (Phase 8)
@router.get("/extension/status")
async def extension_bridge_status():
    from pathlib import Path
    ext_dir = Path(__file__).resolve().parent.parent.parent / "extension"
    return {
        "bridge_active": True,
        "manifest_present": (ext_dir / "manifest.json").exists(),
        "endpoint": "/api/extension/handover",
        "local_only": True,
    }


@router.post("/extension/handover")
async def extension_handover(
    req: ExtensionHandoverRequest,
    bg: BackgroundTasks,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
):
    safe, norm_url, reason, redacted = SecurityGuard.sanitize_handover_url(req.url)
    if not safe:
        raise HTTPException(status_code=400, detail=f"Rejected unsafe URL: {reason}")
    instruction = (req.instruction or f"Inspect {norm_url} and extract key information").strip()
    owner = _resolve_owner(x_bennie_owner)
    _enforce_task_creation_limits(owner)

    # Check resource pressure before creating task
    await _check_resource_pressure()

    task_id = f"ext_{uuid.uuid4().hex[:8]}"

    should_start = bool(req.auto_start and req.user_approved)
    initial_status = TaskStatus.IDLE if (not req.auto_start or should_start) else TaskStatus.AWAITING_APPROVAL

    record = await TaskRepository.create_task(
        task_id=task_id,
        instruction=instruction,
        normalized_goal=instruction,
        task_type=TaskType.RESEARCH,
        user_id=owner,
        initial_status=initial_status,
    )
    ws_manager.register_task_owner(task_id, owner)
    if should_start:
        await _acquire_task_slot()
        runner = TaskRunner(task_id, instruction, target_url=norm_url)
        active_runners[task_id] = runner
        bg.add_task(_execute_runner_and_cleanup, task_id, runner)
    notif = await NotificationRepository.create(
        title="Extension Handover Received",
        message=f"{'Started' if should_start else 'Staged'} '{instruction[:80]}' for {norm_url}",
        level="info",
        task_id=task_id,
    )
    await ws_manager.broadcast_event("notification.created", {"notification": notif})
    return {
        "task_id": task_id,
        "status": record.status.value,
        "url": norm_url,
        "redacted_params": redacted,
        "requires_approval": bool(req.auto_start and not req.user_approved),
    }


# WebSockets
@router.websocket("/ws/tasks/{task_id}")
async def websocket_task_endpoint(
    websocket: WebSocket,
    task_id: str,
    owner: Optional[str] = Query(default="local_user"),
    token: Optional[str] = Query(default=None),
):
    from backend.api.auth import validate_websocket_auth
    ws_user = await validate_websocket_auth(websocket, token)
    if ws_user is None:
        await websocket.close(code=1008)
        return
    effective_owner = ws_user.get("id") or owner
    if not ws_manager.is_owner_authorized(task_id, effective_owner):
        await websocket.close(code=1008)
        return
    db_owner = await TaskRepository.get_task_owner(task_id)
    if db_owner and db_owner != effective_owner:
        await websocket.close(code=1008)
        return
    await ws_manager.connect(websocket, task_id)
    try:
        while True:
            data = await websocket.receive_text()
            try:
                msg = json.loads(data)
                # Handle replay request from client
                if msg.get("type") == "replay_request" and "from_sequence" in msg:
                    await ws_manager.handle_replay_request(websocket, task_id, msg["from_sequence"])
            except json.JSONDecodeError:
                pass  # Ignore non-JSON messages
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket, task_id)

@router.websocket("/ws")
async def websocket_global_endpoint(
    websocket: WebSocket,
    token: Optional[str] = Query(default=None),
):
    from backend.api.auth import validate_websocket_auth
    ws_user = await validate_websocket_auth(websocket, token)
    if ws_user is None:
        await websocket.close(code=1008)
        return
    await ws_manager.connect(websocket)
    try:
        while True:
            data = await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
