import os
import signal
import sys

from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer, MemoryPressureLevel

CELERY_BROKER_URL = os.getenv(
    "BENNIE_CELERY_BROKER_URL",
    "redis://localhost:6379/2",
)

CELERY_RESULT_BACKEND = os.getenv(
    "BENNIE_CELERY_RESULT_BACKEND",
    "redis://localhost:6379/3",
)

# Apple M1 8GB bounded configuration: single-worker conservative concurrency
CELERY_CONFIG = {
    "broker_url": CELERY_BROKER_URL,
    "result_backend": CELERY_RESULT_BACKEND,
    "task_serializer": "json",
    "result_serializer": "json",
    "accept_content": ["json"],
    "timezone": "UTC",
    "enable_utc": True,
    # Worker reliability and crash-protection
    "task_acks_late": True,
    "task_reject_on_worker_lost": True,
    "worker_prefetch_multiplier": 1,
    "worker_concurrency": int(os.getenv("BENNIE_WORKER_CONCURRENCY", "1")),
    "worker_pool": "solo",  # Use solo pool to avoid fork-related uvicorn startup issues
    # Execution timeouts
    "task_time_limit": 360,       # Hard time limit: 6 minutes
    "task_soft_time_limit": 300,  # Soft time limit: 5 minutes
    "broker_connection_retry_on_startup": True,
    "result_expires": 3600,       # Expire results after 1 hour
    "imports": ("backend.celery_app.tasks",),
    # Connection pooling for Redis
    "broker_pool_limit": int(os.getenv("BENNIE_BROKER_POOL_LIMIT", "10")),
    "result_backend_max_retries": 3,
    "result_backend_retry_on_timeout": True,
    # Worker resource limits
    "worker_max_memory_per_child": settings.resource_worker_max_memory_mb * 1024 * 1024,  # Convert to bytes
    "worker_max_tasks_per_child": int(os.getenv("BENNIE_WORKER_MAX_TASKS_PER_CHILD", "10")),
}


# Worker signal handlers for graceful shutdown and memory pressure
_worker_shutdown = False


def _setup_worker_signals():
    """Setup signal handlers for graceful worker shutdown."""
    def _handle_sigterm(signum, frame):
        global _worker_shutdown
        _worker_shutdown = True
        sys.exit(0)

    def _handle_sigusr1(signum, frame):
        # USR1: Trigger memory pressure check and potential task rejection
        enforcer = get_resource_enforcer()
        pressure = enforcer.get_memory_pressure_level()
        if pressure in (MemoryPressureLevel.HIGH, MemoryPressureLevel.CRITICAL):
            # Signal worker to stop accepting new tasks
            global _worker_shutdown
            _worker_shutdown = True

    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGUSR1, _handle_sigusr1)


def is_worker_shutting_down() -> bool:
    """Check if worker is shutting down due to memory pressure or signals."""
    return _worker_shutdown


def check_worker_memory_pressure() -> MemoryPressureLevel:
    """Check memory pressure for worker-level enforcement."""
    enforcer = get_resource_enforcer()
    return enforcer.get_memory_pressure_level()


def should_reject_new_task() -> bool:
    """Determine if worker should reject new tasks due to memory pressure."""
    pressure = check_worker_memory_pressure()
    return pressure in (MemoryPressureLevel.HIGH, MemoryPressureLevel.CRITICAL) or _worker_shutdown

