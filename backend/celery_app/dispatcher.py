import asyncio
import logging
from typing import Any, Dict, Optional

from celery.result import AsyncResult
import redis

from backend.celery_app.app import celery_app
from backend.celery_app.config import CELERY_BROKER_URL
from backend.celery_app.tasks import execute_subtask
from backend.memory.redis_memory import RedisWorkingMemory
from backend.telemetry.context import inject_trace_context

logger = logging.getLogger("bennie.celery.dispatcher")


class CeleryDispatcher:
    """
    Dispatcher managing asynchronous background execution of subtasks via Celery.
    Coordinates between LangGraph, Redis broker, and PostgreSQL execution history.
    """

    def __init__(self):
        self.working_mem = RedisWorkingMemory()

    @staticmethod
    def is_broker_connected() -> bool:
        """Verifies connectivity to Celery Redis broker."""
        try:
            client = redis.from_url(CELERY_BROKER_URL, socket_timeout=1.5)
            client.ping()
            return True
        except Exception:
            return False

    @staticmethod
    def has_active_workers() -> bool:
        """Checks whether at least one Celery worker is currently alive."""
        try:
            workers = celery_app.control.inspect(timeout=0.5).ping()
            return bool(workers)
        except Exception:
            return False

    def dispatch_task(
        self,
        task_payload: Dict[str, Any],
        idempotency_key: Optional[str] = None,
        countdown: int = 0,
        headers: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Dispatches a complete task lifecycle asynchronously to a Celery worker.
        Propagates W3C Trace Context via Celery task headers and payload.
        Fails closed in production if broker is disconnected.
        Returns the Celery task ID.
        """
        if not self.is_broker_connected():
            from backend.core.config import settings
            import os
            import sys
            allow_direct = (
                settings.env in ("test", "testing")
                or "pytest" in sys.modules
                or os.getenv("PYTEST_CURRENT_TEST") is not None
                or os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
                or getattr(settings, "allow_direct_execution", False)
            )
            if not allow_direct:
                raise RuntimeError("Broker unavailable: production execution halted under fail-closed policy.")

        carrier: Dict[str, Any] = headers.copy() if headers else {}
        inject_trace_context(carrier)
        if "traceparent" in carrier and "traceparent" not in task_payload:
            task_payload["traceparent"] = carrier["traceparent"]

        from backend.celery_app.tasks import execute_task_lifecycle
        async_result = execute_task_lifecycle.apply_async(
            args=[task_payload],
            kwargs={"idempotency_key": idempotency_key},
            countdown=countdown,
            headers=carrier,
        )
        logger.info(
            f"Dispatched task lifecycle '{task_payload.get('task_id')}' to Celery "
            f"task_id={async_result.id} with idempotency_key={idempotency_key}"
        )
        return async_result.id

    def dispatch_task_resume(
        self,
        task_payload: Dict[str, Any],
        idempotency_key: Optional[str] = None,
        countdown: int = 0,
        headers: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Dispatches a task lifecycle for checkpoint resume after worker crash.
        Adds resume_step='resume_from_checkpoint' to task payload.
        """
        task_payload = dict(task_payload)
        task_payload["resume_step"] = "resume_from_checkpoint"
        return self.dispatch_task(task_payload, idempotency_key, countdown, headers)

    def dispatch_subtask(
        self,
        subtask_payload: Dict[str, Any],
        idempotency_key: Optional[str] = None,
        countdown: int = 0,
        headers: Optional[Dict[str, Any]] = None,
    ) -> str:
        """
        Dispatches a subtask asynchronously to a Celery worker.
        Propagates W3C Trace Context via Celery task headers and payload.
        Returns the Celery task ID.
        """
        carrier: Dict[str, Any] = headers.copy() if headers else {}
        inject_trace_context(carrier)
        if "traceparent" in carrier and "traceparent" not in subtask_payload:
            subtask_payload["traceparent"] = carrier["traceparent"]

        async_result = execute_subtask.apply_async(
            args=[subtask_payload],
            kwargs={"idempotency_key": idempotency_key},
            countdown=countdown,
            headers=carrier,
        )
        logger.info(
            f"Dispatched subtask '{subtask_payload.get('subtask_id')}' to Celery "
            f"task_id={async_result.id} with idempotency_key={idempotency_key}"
        )
        return async_result.id

    async def execute_subtask_direct(
        self,
        subtask_payload: Dict[str, Any],
        idempotency_key: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Directly executes subtask core asynchronously without worker queuing.
        Used by LangGraph orchestrator or async test harnesses.
        Fails closed in production if broker is down and direct execution is disallowed.
        """
        from backend.core.config import settings
        import os
        import sys
        allow_direct = (
            settings.env in ("test", "testing")
            or "pytest" in sys.modules
            or os.getenv("PYTEST_CURRENT_TEST") is not None
            or os.getenv("BENNIE_ALLOW_DIRECT_EXECUTION", "false").lower() in ("true", "1", "yes")
            or getattr(settings, "allow_direct_execution", False)
        )
        if not allow_direct and not self.is_broker_connected():
            raise RuntimeError("Direct execution blocked in production: fail-closed policy requires active Celery broker.")

        from backend.celery_app.tasks import execute_subtask_core
        return await execute_subtask_core(
            subtask_payload=subtask_payload,
            idempotency_key=idempotency_key,
        )

    def execute_subtask_sync(
        self,
        subtask_payload: Dict[str, Any],
        idempotency_key: Optional[str] = None,
        headers: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes subtask synchronously via Celery apply() for testing or synchronous workflows.
        Propagates W3C Trace Context via headers and payload.
        """
        carrier: Dict[str, Any] = headers.copy() if headers else {}
        inject_trace_context(carrier)
        if "traceparent" in carrier and "traceparent" not in subtask_payload:
            subtask_payload["traceparent"] = carrier["traceparent"]

        result = execute_subtask.apply(
            args=[subtask_payload],
            kwargs={"idempotency_key": idempotency_key},
            headers=carrier,
        )
        return result.get()

    def get_task_status(self, celery_task_id: str) -> Dict[str, Any]:
        """Queries the current execution status and result of a Celery background task."""
        res = AsyncResult(celery_task_id, app=celery_app)
        status_info = {
            "celery_task_id": celery_task_id,
            "state": res.state,
            "ready": res.ready(),
            "successful": res.successful() if res.ready() else False,
            "failed": res.failed() if res.ready() else False,
        }
        if res.ready():
            try:
                status_info["result"] = res.result
            except Exception as exc:
                status_info["error"] = str(exc)
        return status_info

    async def wait_for_subtask(
        self,
        celery_task_id: str,
        timeout: float = 30.0,
        poll_interval: float = 0.2,
    ) -> Dict[str, Any]:
        """
        Asynchronously awaits completion of a background Celery task.
        """
        loop = asyncio.get_event_loop()
        res = AsyncResult(celery_task_id, app=celery_app)
        t0 = loop.time()

        while not res.ready():
            if loop.time() - t0 > timeout:
                return {
                    "success": False,
                    "status": "TIMEOUT",
                    "error": f"Awaiting Celery task '{celery_task_id}' exceeded {timeout}s timeout.",
                }
            await asyncio.sleep(poll_interval)

        if not isinstance(res.result, dict):
            return {
                "success": res.successful(),
                "status": "SUCCESS" if res.successful() else "FAILURE",
                "error": str(res.result) if not res.successful() else None,
                "data": res.result if res.successful() else None,
            }
        return res.result

    async def cancel_subtask(self, celery_task_id: str, task_id: Optional[str] = None) -> bool:
        """
        Signals cooperative cancellation and revokes the Celery task.
        """
        try:
            # 1. Set cooperative cancellation flag in Redis
            if task_id:
                await self.working_mem.set_cancellation_signal(task_id)

            # 2. Revoke Celery task
            celery_app.control.revoke(celery_task_id, terminate=True, signal="SIGTERM")
            logger.info(f"Revoked Celery task '{celery_task_id}' (task_id={task_id})")
            return True
        except Exception as exc:
            logger.warning(f"Failed revoking Celery task '{celery_task_id}': {exc}")
            return False

