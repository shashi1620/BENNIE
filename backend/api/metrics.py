"""
FastAPI Metrics and Observability Router for Bennie 2.0.
Provides authenticated access to execution metrics, module performance, tool benchmarks,
error diagnostics, and telemetry health counters with strict tenant isolation.
"""
from datetime import datetime
import hashlib
import hmac
import os
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request

from backend.telemetry.metrics_service import MetricsService
from backend.api.auth import verify_session_token, SESSION_COOKIE_NAME

metrics_router = APIRouter(prefix="/metrics", tags=["Observability & Metrics"])


def _resolve_authenticated_owner(
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
    x_bennie_owner_token: Optional[str] = Header(default=None, alias="X-Bennie-Owner-Token"),
    user_id: Optional[str] = Query(default=None, description="Optional caller user identifier to verify"),
) -> str:
    """
    Resolves caller identity from server-managed HttpOnly session cookie,
    or from X-Bennie-Owner and X-Bennie-Owner-Token headers.
    Enforces HMAC token verification via BENNIE_OWNER_SECRET if configured.
    Eliminates reliance on caller-supplied user_id query parameters.
    Rejects unauthorized, forged, and cross-tenant requests.
    """
    secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME) if request else None

    if secret:
        # 1. Check for server-managed HttpOnly session cookie
        if cookie_val:
            cookie_owner = verify_session_token(cookie_val, secret)
            if cookie_owner:
                if x_bennie_owner and x_bennie_owner.strip() != cookie_owner:
                    raise HTTPException(
                        status_code=401,
                        detail=f"Unauthorized: X-Bennie-Owner '{x_bennie_owner}' does not match authenticated session '{cookie_owner}'",
                    )
                if user_id and user_id.strip() != cookie_owner:
                    raise HTTPException(
                        status_code=403,
                        detail=f"Forbidden: cross-tenant access prohibited; requested user_id '{user_id}' does not match authenticated identity '{cookie_owner}'",
                    )
                return cookie_owner

        # 2. Check for X-Bennie-Owner and X-Bennie-Owner-Token headers (CLI / Direct API)
        owner = (x_bennie_owner or "local_user").strip() or "local_user"
        if not x_bennie_owner_token:
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: missing X-Bennie-Owner-Token",
            )
        expected_sig = hmac.new(
            secret.encode("utf-8"),
            owner.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(x_bennie_owner_token.strip(), expected_sig):
            raise HTTPException(
                status_code=403,
                detail="Forbidden: invalid X-Bennie-Owner-Token",
            )
    else:
        # Without a secret, arbitrary tenant headers are untrusted
        if x_bennie_owner and x_bennie_owner.strip() != "local_user":
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: tenant authentication requires BENNIE_OWNER_SECRET to be configured",
            )
        owner = "local_user"

    # Reject cross-tenant spoofing via query parameter
    if user_id and user_id.strip() != owner:
        raise HTTPException(
            status_code=403,
            detail=f"Forbidden: cross-tenant access prohibited; requested user_id '{user_id}' does not match authenticated identity '{owner}'",
        )

    return owner


def _authenticate_operational_admin(
    request: Request,
    x_bennie_owner: Optional[str] = Header(default=None, alias="X-Bennie-Owner"),
    x_bennie_owner_token: Optional[str] = Header(default=None, alias="X-Bennie-Owner-Token"),
) -> str:
    """
    Protects sensitive operational telemetry and resource diagnostic endpoints.
    Requires valid session cookie or HMAC token and local-owner or administrative privileges.
    """
    secret = os.getenv("BENNIE_OWNER_SECRET", "").strip()
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME) if request else None

    if secret:
        # 1. Check session cookie
        if cookie_val:
            cookie_owner = verify_session_token(cookie_val, secret)
            if cookie_owner:
                owner = cookie_owner
            else:
                raise HTTPException(
                    status_code=403,
                    detail="Forbidden: invalid operational session token",
                )
        else:
            # 2. Check header
            owner = (x_bennie_owner or "local_user").strip() or "local_user"
            if not x_bennie_owner_token:
                raise HTTPException(
                    status_code=401,
                    detail="Unauthorized: missing authentication for operational endpoint",
                )
            expected_sig = hmac.new(
                secret.encode("utf-8"),
                owner.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(x_bennie_owner_token.strip(), expected_sig):
                raise HTTPException(
                    status_code=403,
                    detail="Forbidden: invalid operational authorization token",
                )
    else:
        if x_bennie_owner and x_bennie_owner.strip() != "local_user":
            raise HTTPException(
                status_code=401,
                detail="Unauthorized: operational telemetry requires authentication",
            )
        owner = "local_user"

    # Check administrative / local-owner privilege
    if owner not in ("local_user", "admin") and not owner.endswith("_admin"):
        raise HTTPException(
            status_code=403,
            detail="Forbidden: operational telemetry endpoints require administrator or local-owner privileges",
        )

    return owner


@metrics_router.get("/summary")
async def get_summary_metrics(
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    start_time: Optional[datetime] = Query(None, description="Start date/time in ISO-8601 UTC format"),
    end_time: Optional[datetime] = Query(None, description="End date/time in ISO-8601 UTC format"),
) -> Dict[str, Any]:
    """Retrieves high-level task counts, success rates, duration percentiles, retries, and recovery metrics."""
    try:
        return await MetricsService.get_execution_summary(
            user_id=authenticated_owner,
            start_time=start_time,
            end_time=end_time,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to calculate summary metrics: {exc}")


@metrics_router.get("/modules")
async def get_module_performance(
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    start_time: Optional[datetime] = Query(None, description="Start date/time in ISO-8601 UTC format"),
    end_time: Optional[datetime] = Query(None, description="End date/time in ISO-8601 UTC format"),
) -> List[Dict[str, Any]]:
    """Retrieves module performance benchmarks for Nexus, Cortex, Oculus, Crosshair, Aegis, Striker, Verdict, Phoenix, Recall, and Model Manager."""
    try:
        return await MetricsService.get_module_performance(
            user_id=authenticated_owner,
            start_time=start_time,
            end_time=end_time,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to calculate module metrics: {exc}")


@metrics_router.get("/tools")
async def get_tool_performance(
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    start_time: Optional[datetime] = Query(None, description="Start date/time in ISO-8601 UTC format"),
    end_time: Optional[datetime] = Query(None, description="End date/time in ISO-8601 UTC format"),
) -> List[Dict[str, Any]]:
    """Retrieves per-tool execution count, avg latency, p95 latency, and failure rates."""
    try:
        return await MetricsService.get_tool_performance(
            user_id=authenticated_owner,
            start_time=start_time,
            end_time=end_time,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to calculate tool metrics: {exc}")


@metrics_router.get("/errors")
async def get_error_diagnostics(
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    error_category: Optional[str] = Query(None, description="Filter by structured error category"),
    start_time: Optional[datetime] = Query(None, description="Start date/time in ISO-8601 UTC format"),
    end_time: Optional[datetime] = Query(None, description="End date/time in ISO-8601 UTC format"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(20, ge=1, le=100, description="Items per page"),
) -> Dict[str, Any]:
    """Retrieves structured error category aggregations and paginated error details."""
    try:
        return await MetricsService.get_error_diagnostics(
            user_id=authenticated_owner,
            error_category=error_category,
            start_time=start_time,
            end_time=end_time,
            page=page,
            limit=limit,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to retrieve error diagnostics: {exc}")


@metrics_router.get("/telemetry/health")
async def get_telemetry_health(
    _: str = Depends(_authenticate_operational_admin),
) -> Dict[str, Any]:
    """Retrieves internal telemetry health counters, buffer utilization, and database persistence status."""
    try:
        return await MetricsService.get_telemetry_health()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to inspect telemetry health: {exc}")


@metrics_router.get("/resources")
def get_resource_metrics(
    _: str = Depends(_authenticate_operational_admin),
) -> Dict[str, Any]:
    """Retrieves lightweight host resource usage (max RSS, platform architecture, concurrency limits)."""
    try:
        return MetricsService.get_resource_metrics()
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to inspect resources: {exc}")


@metrics_router.get("/spans")
async def query_spans(
    authenticated_owner: str = Depends(_resolve_authenticated_owner),
    task_id: Optional[str] = Query(None, description="Filter by task ID"),
    trace_id: Optional[str] = Query(None, description="Filter by trace ID"),
    component_name: Optional[str] = Query(None, description="Filter by component"),
    status: Optional[str] = Query(None, description="Filter by status (OK, ERROR, UNSET)"),
    start_time: Optional[datetime] = Query(None, description="Start date/time in ISO-8601 UTC format"),
    end_time: Optional[datetime] = Query(None, description="End date/time in ISO-8601 UTC format"),
    page: int = Query(1, ge=1, description="Page number"),
    limit: int = Query(50, ge=1, le=100, description="Items per page"),
) -> Dict[str, Any]:
    """Retrieves paginated execution spans with allowlist-sanitized attributes."""
    try:
        return await MetricsService.query_spans(
            user_id=authenticated_owner,
            task_id=task_id,
            trace_id=trace_id,
            component_name=component_name,
            status=status,
            start_time=start_time,
            end_time=end_time,
            page=page,
            limit=limit,
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to query execution spans: {exc}")
