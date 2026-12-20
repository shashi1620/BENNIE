"""
FastAPI Diagnostics and Read-Only Execution Replay Router for Bennie 2.0.
Provides authenticated access to execution timelines, step-by-step playback replay,
and automated execution diagnostics summaries with strict tenant isolation.
"""
from typing import Any, Dict, Optional
from fastapi import APIRouter, Depends, HTTPException, Query

from backend.api.metrics import _resolve_authenticated_owner
from backend.diagnostics.diagnostics_service import DiagnosticsService
from backend.diagnostics.replay_service import ReplayService
from backend.diagnostics.timeline_service import TimelineService

diagnostics_router = APIRouter(prefix="/diagnostics", tags=["Execution Diagnostics & Replay"])


@diagnostics_router.get("/tasks/{task_id}/timeline")
async def get_task_timeline(
    task_id: str,
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(50, ge=1, le=100, description="Items per page"),
    component_name: Optional[str] = Query(None, description="Filter by component name"),
    status: Optional[str] = Query(None, description="Filter by execution status"),
) -> Dict[str, Any]:
    """Reconstructs the chronological event timeline and span tree for a task."""
    try:
        timeline = await TimelineService.get_execution_timeline(
            task_id=task_id,
            user_id=authenticated_owner,
            page=page,
            limit=limit,
            component_name=component_name,
            status=status,
        )
        if timeline is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return timeline
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to reconstruct timeline: {exc}")


@diagnostics_router.get("/tasks/{task_id}/replay")
async def get_task_replay(
    task_id: str,
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    step_index: Optional[int] = Query(None, ge=1, description="Optional step number for stepped playback"),
) -> Dict[str, Any]:
    """
    Reconstructs the discrete execution steps for safe read-only playback inspection.
    Guaranteed zero external actions: never invokes live tools, browser, or Celery.
    """
    try:
        replay = await ReplayService.get_execution_replay(
            task_id=task_id,
            user_id=authenticated_owner,
            step_index=step_index,
        )
        if replay is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return replay
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to generate execution replay: {exc}")


@diagnostics_router.get("/tasks/{task_id}/summary")
async def get_task_diagnostics_summary(
    task_id: str,
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
) -> Dict[str, Any]:
    """Provides automated execution diagnostics identifying failed stages, timeouts, ambiguities, and broken links."""
    try:
        diag = await DiagnosticsService.get_diagnostics_summary(
            task_id=task_id,
            user_id=authenticated_owner,
        )
        if diag is None:
            raise HTTPException(status_code=404, detail=f"Task '{task_id}' not found")
        return diag
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to generate diagnostics summary: {exc}")
