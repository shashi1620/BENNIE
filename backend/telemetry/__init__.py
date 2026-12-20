"""
Bennie Telemetry Module.
Observability, Execution Tracing, Diagnostics & Replay.
"""
from backend.telemetry.errors import ErrorCategory, ExecutionStatus, classify_error
from backend.telemetry.metrics_service import MetricsService

__all__ = [
    "ErrorCategory",
    "ExecutionStatus",
    "classify_error",
    "MetricsService",
]

