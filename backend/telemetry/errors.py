"""
Structured Error Classification and Diagnostics Taxonomy for Bennie 2.0.
"""
from enum import Enum
from typing import Any, Dict, Optional


class ErrorCategory(str, Enum):
    PLANNING_ERROR = "PLANNING_ERROR"
    MODEL_ERROR = "MODEL_ERROR"
    TOOL_ERROR = "TOOL_ERROR"
    BROWSER_ERROR = "BROWSER_ERROR"
    MCP_ERROR = "MCP_ERROR"
    NETWORK_ERROR = "NETWORK_ERROR"
    DATABASE_ERROR = "DATABASE_ERROR"
    WORKER_ERROR = "WORKER_ERROR"
    TIMEOUT = "TIMEOUT"
    APPROVAL_REQUIRED = "APPROVAL_REQUIRED"
    SECURITY_BLOCK = "SECURITY_BLOCK"
    VERIFICATION_FAILURE = "VERIFICATION_FAILURE"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    TELEMETRY_FAILURE = "TELEMETRY_FAILURE"
    UNKNOWN_ERROR = "UNKNOWN_ERROR"


class ExecutionStatus(str, Enum):
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    NEEDS_USER_INPUT = "NEEDS_USER_INPUT"
    CANCELLED = "CANCELLED"
    INCONCLUSIVE = "INCONCLUSIVE"


def classify_error(
    error_message: Optional[str] = None,
    error_type: Optional[str] = None,
    component: Optional[str] = None,
) -> ErrorCategory:
    """
    Deterministically maps raw errors, exceptions, and component context into
    standardized structured ErrorCategory taxonomy.
    """
    msg = (error_message or "").lower()
    typ = (error_type or "").lower()
    comp = (component or "").lower()

    # 1. Security block
    if "security" in typ or "security" in msg or "blocked by security policy" in msg or comp == "aegis":
        return ErrorCategory.SECURITY_BLOCK

    # 2. Human approval
    if "approval" in msg or "human-in-the-loop" in msg or "approval_required" in typ:
        return ErrorCategory.APPROVAL_REQUIRED

    # 3. Timeout
    if "timeout" in typ or "timed out" in msg or "soft time limit" in msg:
        return ErrorCategory.TIMEOUT

    # 4. State reconciliation
    if "reconciliation" in msg or "reconciliation_required" in typ:
        return ErrorCategory.RECONCILIATION_REQUIRED

    # 5. Planning error
    if comp == "cortex" or "plan" in typ or "planning" in msg or "decomposition" in msg:
        return ErrorCategory.PLANNING_ERROR

    # 6. Verification failure
    if comp == "verdict" or "verification" in typ or "goal integrity" in msg or "review rejected" in msg:
        return ErrorCategory.VERIFICATION_FAILURE

    # 7. Model error
    if "ollama" in msg or "gemini" in msg or "llm" in msg or "model" in typ or comp in ("model_manager", "cortex_llm"):
        return ErrorCategory.MODEL_ERROR

    # 8. MCP error
    if comp == "mcp" or "mcp" in msg or "mcp" in typ or "local_tools" in msg:
        return ErrorCategory.MCP_ERROR

    # 9. Browser / DOM error
    if comp in ("oculus", "crosshair", "browser") or "playwright" in msg or "dom_tree" in msg or "selector" in msg or "target element" in msg or " dom " in f" {msg} ":
        return ErrorCategory.BROWSER_ERROR

    # 10. Database error
    if "asyncpg" in msg or "psycopg" in msg or "sqlalchemy" in msg or "sqlite" in msg or "database" in msg:
        return ErrorCategory.DATABASE_ERROR

    # 11. Network / connectivity error
    if "connection" in msg or "connect" in msg or "network" in msg or "dns" in msg or "http 429" in msg or "http 5" in msg:
        return ErrorCategory.NETWORK_ERROR

    # 12. Celery / worker error
    if comp == "celery_worker" or "celery" in msg or "worker" in msg:
        return ErrorCategory.WORKER_ERROR

    # 13. Telemetry failure
    if "telemetry" in msg or "span" in msg or "tracer" in msg:
        return ErrorCategory.TELEMETRY_FAILURE

    # 14. Tool execution error
    if comp == "striker" or "tool" in typ or "tool" in msg:
        return ErrorCategory.TOOL_ERROR

    return ErrorCategory.UNKNOWN_ERROR
