import asyncio
import json
import logging
import time
import uuid
from typing import Any, Dict, Optional

from celery import Task
from celery.app import trace
from celery.exceptions import SoftTimeLimitExceeded
from celery.signals import worker_process_init

from backend.celery_app.app import celery_app
from backend.database.models import ExecutionState, InvalidStateTransitionError
from backend.database.postgres import is_postgres_available
from backend.database.execution_journal import ExecutionJournalRepository
from backend.database.repository import TaskRepository
from backend.memory.redis_memory import RedisWorkingMemory
from backend.safety.security import SecurityGuard
from backend.schemas.enums import TaskStatus
from backend.telemetry.context import CorrelationStatus, worker_context_boundary
from backend.telemetry.tracer import get_tracer
from backend.tools.registry import ToolRegistry
from backend.verification.verdict import map_execution_journal_to_task_status
from opentelemetry.trace import StatusCode

# Monkey-patch setup_worker_optimizations to disable fast_trace_task
# The fast path requires tasks to be fully finalized which doesn't happen in our setup
_original_setup_worker_optimizations = trace.setup_worker_optimizations

def _patched_setup_worker_optimizations(app, hostname=None):
    _original_setup_worker_optimizations(app, hostname)
    app.use_fast_trace_task = False

trace.setup_worker_optimizations = _patched_setup_worker_optimizations

# Also disable in main process
celery_app.use_fast_trace_task = False

logger = logging.getLogger("bennie.celery.tasks")


class TransientWorkerError(Exception):
    """Recoverable failure eligible for retry."""
    pass


class PermanentWorkerError(Exception):
    """Unrecoverable failure resulting in permanent abort."""
    pass


async def execute_subtask_core(
    subtask_payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
    celery_task_id: Optional[str] = None,
    worker_id: Optional[str] = None,
    current_retry: int = 0,
    cleanup_mcp: bool = False,
) -> Dict[str, Any]:
    """
    Pure asynchronous core logic for subtask and tool execution.
    Features:
    - Distributed Redis lock with automatic 30s TTL.
    - Idempotency deduplication preventing repeat execution of external actions.
    - Cooperative cancellation check via Redis working memory.
    - Timeout-bounded ToolRegistry execution.
    - Immediate idempotency caching upon external tool output.
    - Durable execution history write to PostgreSQL and SQLite.
    - Deterministic MCP session and stdio stream cleanup before event-loop teardown.
    """
    task_id = subtask_payload.get("task_id", f"task_{uuid.uuid4().hex[:6]}")
    subtask_id = subtask_payload.get("subtask_id", f"sub_{uuid.uuid4().hex[:6]}")
    tool_name = subtask_payload.get("tool_name", "")
    specialist = subtask_payload.get("specialist", "general")
    parameters = subtask_payload.get("parameters", {})
    mcp_server = subtask_payload.get("mcp_server")
    t0 = time.perf_counter()

    celery_task_id = celery_task_id or f"celery_{uuid.uuid4().hex[:8]}"
    worker_id = worker_id or "worker_local"
    user_id = subtask_payload.get("user_id", "local_user")
    logical_execution_id = (
        f"exec_{idempotency_key}" if idempotency_key
        else f"exec_{task_id}_{subtask_id}_{tool_name}"
    )

    wm = RedisWorkingMemory()
    lock_acquired = False
    lock_name = f"idempotency:{idempotency_key}" if idempotency_key else None
    connected_on_demand = set()
    exec_exc: Optional[Exception] = None
    journal_record = None

    # Authoritative capability detection from registered tool ONLY
    registry = ToolRegistry.get_instance()
    tool = registry.get_tool(tool_name)
    if not tool and tool_name.startswith("mcp__"):
        parts = tool_name.split("__")
        if len(parts) >= 3:
            server_name = parts[1]
            from backend.bennie_mcp.manager import MCPManager
            mgr = MCPManager.get_instance()
            try:
                await mgr.connect_and_register_server(server_name)
                tool = registry.get_tool(tool_name)
                connected_on_demand.add(server_name)
            except Exception as exc:
                logger.warning(f"Worker failed on-demand connection to MCP server '{server_name}': {exc}")

    supports_token = bool(getattr(tool, "supports_idempotency_token", False))
    supports_status_check = bool(getattr(tool, "supports_status_check", False))

    external_token: Optional[str] = None
    if supports_token:
        # Verified token-supported tool:
        # Use supplied non-empty token, or generate deterministically from logical_execution_id
        caller_token = parameters.get("idempotency_token")
        if caller_token and isinstance(caller_token, str) and caller_token.strip():
            external_token = caller_token.strip()
        else:
            external_token = f"tok_{logical_execution_id}"
        parameters["idempotency_token"] = external_token
    else:
        # Genuinely non-idempotent tool:
        # NEVER synthesize an external token, never inject logical_execution_id,
        # and strip any empty or accidental token parameter
        parameters.pop("idempotency_token", None)
        external_token = None

    traceparent = subtask_payload.get("traceparent")
    persisted_trace_id = subtask_payload.get("trace_id")
    persisted_parent_span_id = subtask_payload.get("parent_span_id")
    if traceparent and not persisted_trace_id:
        parts = str(traceparent).split("-")
        if len(parts) >= 3:
            persisted_trace_id = parts[1]
            persisted_parent_span_id = parts[2]

    try:
        # 1. Authoritative Durable PostgreSQL Journal Check
        if await is_postgres_available():
            try:
                journal_record, created = await ExecutionJournalRepository.prepare_execution(
                    logical_execution_id=logical_execution_id,
                    task_id=task_id,
                    subtask_id=subtask_id,
                    celery_task_id=celery_task_id,
                    user_id=user_id,
                    tool_name=tool_name,
                    specialist=specialist,
                    parameters_json=json.dumps(parameters),
                    idempotency_token=external_token,
                    supports_token=supports_token,
                    supports_status_check=supports_status_check,
                    worker_id=worker_id,
                    trace_id=persisted_trace_id,
                    parent_span_id=persisted_parent_span_id,
                )

                if not created and journal_record:
                    curr_status = journal_record.status
                    logger.info(f"Existing journal record found for '{logical_execution_id}': status={curr_status}")

                    # Case A: Already succeeded or reconciled
                    if curr_status in (ExecutionState.SUCCESS.value, ExecutionState.RECONCILED.value):
                        res_data = json.loads(journal_record.result_json) if journal_record.result_json else {}
                        return {
                            "success": True,
                            "cached": True,
                            "status": "SUCCESS",
                            "logical_execution_id": logical_execution_id,
                            "data": res_data,
                            "celery_task_id": celery_task_id,
                        }

                    # Case B: Worker crashed mid-execution
                    elif curr_status == ExecutionState.IN_PROGRESS.value:
                        await ExecutionJournalRepository.transition_state(
                            logical_execution_id, user_id, ExecutionState.UNKNOWN_EXTERNAL_STATE,
                            worker_id=worker_id,
                        )

                        # Case C: Token-based deduplication supported -> reuse exact token
                        if journal_record.supports_token and journal_record.idempotency_token:
                            logger.info(f"Token-based reconciliation: reusing token '{journal_record.idempotency_token}'")
                            parameters["idempotency_token"] = journal_record.idempotency_token
                            await ExecutionJournalRepository.transition_state(
                                logical_execution_id, user_id, ExecutionState.IN_PROGRESS,
                                worker_id=worker_id, increment_attempt=True,
                            )
                        elif journal_record.supports_status_check:
                            logger.info("External status check supported: querying downstream status...")
                            try:
                                status_params = dict(parameters)
                                status_params["check_status_only"] = True
                                status_res = await registry.execute(
                                    tool_name=tool_name,
                                    specialist=specialist,
                                    parameters=status_params,
                                    context={"user_id": user_id, "check_status_only": True},
                                )
                                status_data = status_res.data if isinstance(status_res.data, dict) else {}
                                if isinstance(status_data.get("result"), str):
                                    try:
                                        status_data = json.loads(status_data["result"])
                                    except Exception:
                                        pass

                                if status_res.success and status_data.get("executed"):
                                    await ExecutionJournalRepository.transition_state(
                                        logical_execution_id, user_id, ExecutionState.RECONCILED,
                                        result_json=json.dumps(status_data),
                                        reconciliation_notes="Reconciled via external status query.",
                                    )
                                    return {
                                        "success": True,
                                        "reconciled": True,
                                        "status": "RECONCILED",
                                        "logical_execution_id": logical_execution_id,
                                        "data": status_data,
                                        "celery_task_id": celery_task_id,
                                    }
                            except Exception as sq_exc:
                                logger.warning(f"Status query check failed: {sq_exc}")

                            await ExecutionJournalRepository.transition_state(
                                logical_execution_id, user_id, ExecutionState.RECONCILIATION_REQUIRED,
                                reconciliation_notes="Status query inconclusive. Human review required.",
                            )
                            return {
                                "success": False,
                                "status": "RECONCILIATION_REQUIRED",
                                "logical_execution_id": logical_execution_id,
                                "task_id": task_id,
                                "subtask_id": subtask_id,
                                "error": "Operation outcome uncertain; status check did not confirm completion. Human reconciliation required.",
                                "celery_task_id": celery_task_id,
                            }
                        else:
                            # Case E: Non-idempotent operation with no reconciliation mechanism
                            await ExecutionJournalRepository.transition_state(
                                logical_execution_id, user_id, ExecutionState.RECONCILIATION_REQUIRED,
                                reconciliation_notes="Worker crashed during external operation. Automated retry stopped.",
                            )
                            logger.warning(f"Execution '{logical_execution_id}' halted: RECONCILIATION_REQUIRED.")
                            return {
                                "success": False,
                                "status": "RECONCILIATION_REQUIRED",
                                "logical_execution_id": logical_execution_id,
                                "task_id": task_id,
                                "subtask_id": subtask_id,
                                "error": "Operation outcome uncertain after worker crash. Duplicate execution prevented; human reconciliation required.",
                                "celery_task_id": celery_task_id,
                            }

                    elif curr_status == ExecutionState.RECONCILIATION_REQUIRED.value:
                        return {
                            "success": False,
                            "status": "RECONCILIATION_REQUIRED",
                            "logical_execution_id": logical_execution_id,
                            "error": "Operation is awaiting human reconciliation.",
                            "celery_task_id": celery_task_id,
                        }

                    elif curr_status == ExecutionState.CANCELLED.value:
                        return {
                            "success": False,
                            "status": "CANCELLED",
                            "logical_execution_id": logical_execution_id,
                            "error": "Operation was cancelled.",
                            "celery_task_id": celery_task_id,
                        }
            except PermissionError:
                raise
            except Exception as jnl_prep_err:
                logger.warning(f"Journal preparation warning: {jnl_prep_err}")

        # 1b. Fast Redis Working Memory Check
        if idempotency_key:
            cached = await wm.get_subtask_output("idempotency", idempotency_key)
            if cached:
                logger.info(f"Duplicate delivery prevented: idempotency key '{idempotency_key}' already completed in Redis.")
                return {
                    "success": True,
                    "cached": True,
                    "idempotency_key": idempotency_key,
                    "data": cached,
                    "celery_task_id": celery_task_id,
                }

        # 1c. Distributed Lock Acquisition
        if idempotency_key:
            lock_acquired = await wm.acquire_lock(lock_name, timeout_s=30.0)
            if not lock_acquired:
                for _ in range(10):
                    await asyncio.sleep(0.3)
                    cached = await wm.get_subtask_output("idempotency", idempotency_key)
                    if cached:
                        return {
                            "success": True,
                            "cached": True,
                            "idempotency_key": idempotency_key,
                            "data": cached,
                            "celery_task_id": celery_task_id,
                        }

        # 2. Cooperative Cancellation Check
        if await wm.is_cancelled(task_id):
            if journal_record:
                try:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.CANCELLED,
                    )
                except Exception:
                    pass
            logger.info(f"Subtask '{subtask_id}' aborted due to cooperative cancellation signal.")
            return {
                "success": False,
                "status": "CANCELLED",
                "task_id": task_id,
                "subtask_id": subtask_id,
                "error": "Task was cancelled by user.",
                "celery_task_id": celery_task_id,
            }

        # 3. Tool Execution via ToolRegistry
        started_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        registry = ToolRegistry.get_instance()
        tool = registry.get_tool(tool_name)
        if not tool and tool_name.startswith("mcp__"):
            parts = tool_name.split("__")
            if len(parts) >= 3:
                server_name = parts[1]
                from backend.bennie_mcp.manager import MCPManager
                mgr = MCPManager.get_instance()
                try:
                    await mgr.connect_and_register_server(server_name)
                    tool = registry.get_tool(tool_name)
                    connected_on_demand.add(server_name)
                except Exception as exc:
                    logger.warning(f"Worker failed on-demand connection to MCP server '{server_name}': {exc}")

        if not tool:
            if journal_record:
                try:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.FAILED_CONFIRMED,
                        error_message=f"Tool '{tool_name}' not registered",
                    )
                except Exception:
                    pass
            raise PermanentWorkerError(f"Tool '{tool_name}' is not registered in ToolRegistry.")

        # Transition journal to IN_PROGRESS immediately before external tool execution
        if journal_record:
            try:
                await ExecutionJournalRepository.transition_state(
                    logical_execution_id, user_id, ExecutionState.IN_PROGRESS, worker_id=worker_id,
                )
            except Exception as t_err:
                logger.warning(f"Failed transitioning to IN_PROGRESS: {t_err}")

        # Central Aegis Negative Constraint Enforcement
        negative_constraints = subtask_payload.get("negative_constraints") or []
        if not negative_constraints and task_id:
            try:
                plan_dict = await TaskRepository.get_plan(task_id)
                if plan_dict and isinstance(plan_dict, dict) and "understanding" in plan_dict:
                    negative_constraints = plan_dict["understanding"].get("negative_constraints", [])
            except Exception:
                pass

        is_safe, violation_reason = SecurityGuard.check_action_against_constraints(
            action_type=tool_name,
            action_params=parameters or {},
            negative_constraints=negative_constraints,
        )
        if not is_safe:
            block_msg = f"Aegis central boundary blocked worker tool execution: {violation_reason}"
            logger.warning(block_msg)
            if journal_record:
                try:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.FAILED_CONFIRMED,
                        error_message=block_msg,
                    )
                except Exception:
                    pass
            return {
                "success": False,
                "status": "BLOCKED",
                "task_id": task_id,
                "subtask_id": subtask_id,
                "tool_name": tool_name,
                "data": None,
                "error": block_msg,
                "celery_task_id": celery_task_id,
                "worker_id": worker_id,
            }

        tool_output = await registry.execute(
            tool_name=tool_name,
            specialist=specialist,
            parameters=parameters,
            context={
                "task_id": task_id,
                "subtask_id": subtask_id,
                "negative_constraints": negative_constraints,
            },
        )

        latency_ms = (time.perf_counter() - t0) * 1000.0
        completed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        # 4. Immediate Idempotency Caching on Success
        if idempotency_key and tool_output.success:
            try:
                await wm.store_subtask_output("idempotency", idempotency_key, tool_output.data or {})
            except Exception as exc:
                logger.warning(f"Failed caching idempotency result: {exc}")

        # Update Journal to SUCCESS or FAILED_CONFIRMED
        if journal_record:
            try:
                if tool_output.success:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.SUCCESS,
                        result_json=json.dumps(tool_output.data or {}),
                    )
                else:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.FAILED_CONFIRMED,
                        error_message=tool_output.error,
                    )
            except Exception as j_err:
                logger.warning(f"Failed updating journal after execution: {j_err}")

        # Check for transient recoverable error condition
        if not tool_output.success and tool_output.error and "transient" in tool_output.error.lower():
            raise TransientWorkerError(tool_output.error)

        exec_status = "SUCCESS" if tool_output.success else "FAILURE"

        # 5. Durable Execution Recording in PostgreSQL and SQLite
        try:
            await TaskRepository.record_tool_execution(
                execution_id=f"exec_{uuid.uuid4().hex[:8]}",
                task_id=task_id,
                tool_name=tool_name,
                specialist=specialist,
                parameters_json=json.dumps(parameters),
                success=tool_output.success,
                latency_ms=round(latency_ms, 2),
                error=tool_output.error,
                started_at=started_at,
                completed_at=completed_at,
                celery_task_id=celery_task_id,
                worker_id=worker_id,
                mcp_server=mcp_server,
                retry_count=current_retry,
                status=exec_status,
            )
        except Exception as exc:
            logger.warning(f"Failed persisting tool execution record: {exc}")

        result_payload = {
            "success": tool_output.success,
            "status": exec_status,
            "task_id": task_id,
            "subtask_id": subtask_id,
            "tool_name": tool_name,
            "data": tool_output.data,
            "error": tool_output.error,
            "latency_ms": round(latency_ms, 2),
            "celery_task_id": celery_task_id,
            "worker_id": worker_id,
            "retry_count": current_retry,
        }

        return result_payload

    except Exception as exc:
        exec_exc = exc
        raise

    finally:
        # 6. Release Idempotency Lock
        if lock_acquired and lock_name:
            try:
                await wm.release_lock(lock_name)
            except Exception as lock_err:
                logger.warning(f"Failed releasing lock '{lock_name}': {lock_err}")

        # 7. Deterministic MCP Resource Teardown Before Event-Loop Exit
        if cleanup_mcp:
            from backend.bennie_mcp.manager import MCPManager
            mgr = MCPManager.get_instance()
            try:
                await asyncio.wait_for(mgr.shutdown(timeout=4.0), timeout=5.0)
            except Exception as cleanup_err:
                logger.error(f"Error during worker MCP shutdown: {cleanup_err}")
                if exec_exc is None:
                    logger.warning("Cleanup error occurred after execution.")
        elif connected_on_demand:
            from backend.bennie_mcp.manager import MCPManager
            mgr = MCPManager.get_instance()
            for s_name in connected_on_demand:
                try:
                    await asyncio.wait_for(mgr.unregister_server(s_name), timeout=4.0)
                except Exception as unreg_err:
                    logger.warning(f"Error unregistering on-demand server '{s_name}': {unreg_err}")


async def _execute_subtask_traced(
    boundary_info: Any,
    subtask_payload: Dict[str, Any],
    idempotency_key: Optional[str],
    celery_task_id: str,
    worker_id: str,
    current_retry: int,
    is_redelivered: bool,
    trace_id_hex: Optional[str],
) -> Dict[str, Any]:
    """
    Async execution wrapper running inside the active event loop.
    Ensures the celery_worker_execute span closes while the event loop is running,
    and flushes pending telemetry writes before loop teardown.
    """
    from backend.telemetry.tracer import flush_telemetry_async
    tracer = get_tracer("bennie")
    span_name = "celery_worker_execute" if not boundary_info.is_unlinked_attempt else "celery_unlinked_diagnostic"
    with tracer.start_as_current_span(span_name) as span:
        span.set_attribute("bennie.component", "celery_worker")
        span.set_attribute("bennie.task_id", subtask_payload.get("task_id", "unknown"))
        span.set_attribute("bennie.subtask_id", subtask_payload.get("subtask_id", "unknown"))
        span.set_attribute("bennie.celery_task_id", celery_task_id)
        span.set_attribute("bennie.attempt_number", current_retry + 1)
        span.set_attribute("bennie.is_redelivery", is_redelivered)
        span.set_attribute("bennie.correlation_status", boundary_info.correlation_status)
        if trace_id_hex:
            span.set_attribute("bennie.original_trace_id", trace_id_hex)

        res = await execute_subtask_core(
            subtask_payload=subtask_payload,
            idempotency_key=idempotency_key,
            celery_task_id=celery_task_id,
            worker_id=worker_id,
            current_retry=current_retry,
            cleanup_mcp=True,
        )
        if res.get("success"):
            span.set_status(StatusCode.OK)
        else:
            span.set_status(StatusCode.ERROR, description=res.get("error") or "Subtask failure")
            span.set_attribute("error.message", res.get("error") or "Subtask failure")

    # Outermost span has ended; await pending telemetry writes on this loop before loop closes
    await flush_telemetry_async(timeout_seconds=3.0)
    return res


@celery_app.task(
    bind=True,
    name="backend.celery_app.tasks.execute_subtask",
    max_retries=3,
    acks_late=True,
    reject_on_worker_lost=True,
)
def execute_subtask(
    self: Task,
    subtask_payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Celery background worker entry point for subtask execution.
    Wraps execute_subtask_core with Celery retry policies, timeouts, and exception translation.
    """
    celery_task_id = getattr(self.request, "id", None) or subtask_payload.get("celery_task_id") or f"celery_{uuid.uuid4().hex[:8]}"
    worker_id = getattr(self.request, "hostname", None) or "worker_local"
    current_retry = getattr(self.request, "retries", 0) or subtask_payload.get("current_retry", 0)

    headers = getattr(self.request, "headers", None) or {}
    traceparent = headers.get("traceparent") or subtask_payload.get("traceparent")
    delivery_info = getattr(self.request, "delivery_info", None) or {}
    is_redelivered = bool(
        delivery_info.get("redelivered")
        or current_retry > 0
        or subtask_payload.get("is_redelivery")
    )

    trace_id_hex = None
    parent_span_id_hex = None
    if traceparent and isinstance(traceparent, str):
        parts = traceparent.split("-")
        if len(parts) >= 3:
            trace_id_hex = parts[1]
            parent_span_id_hex = parts[2]
            subtask_payload["trace_id"] = trace_id_hex
            subtask_payload["parent_span_id"] = parent_span_id_hex
    elif subtask_payload.get("trace_id"):
        trace_id_hex = subtask_payload.get("trace_id")
        parent_span_id_hex = subtask_payload.get("parent_span_id")

    try:
        with worker_context_boundary(
            persisted_trace_id_hex=trace_id_hex,
            persisted_parent_span_id_hex=parent_span_id_hex,
            is_redelivery=is_redelivered,
        ) as boundary_info:
            try:
                loop = asyncio.get_running_loop()
                import concurrent.futures
                import contextvars
                ctx = contextvars.copy_context()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(
                        ctx.run,
                        asyncio.run,
                        _execute_subtask_traced(
                            boundary_info=boundary_info,
                            subtask_payload=subtask_payload,
                            idempotency_key=idempotency_key,
                            celery_task_id=celery_task_id,
                            worker_id=worker_id,
                            current_retry=current_retry,
                            is_redelivered=is_redelivered,
                            trace_id_hex=trace_id_hex,
                        ),
                    )
                    return fut.result(timeout=60.0)
            except RuntimeError:
                # Normal Celery worker: no active event loop on main thread
                return asyncio.run(
                    _execute_subtask_traced(
                        boundary_info=boundary_info,
                        subtask_payload=subtask_payload,
                        idempotency_key=idempotency_key,
                        celery_task_id=celery_task_id,
                        worker_id=worker_id,
                        current_retry=current_retry,
                        is_redelivered=is_redelivered,
                        trace_id_hex=trace_id_hex,
                    )
                )

    except SoftTimeLimitExceeded:
        err_msg = f"Soft time limit exceeded executing subtask '{subtask_payload.get('subtask_id')}'"
        logger.error(err_msg)
        return {
            "success": False,
            "status": "TIMEOUT",
            "task_id": subtask_payload.get("task_id"),
            "subtask_id": subtask_payload.get("subtask_id"),
            "error": err_msg,
            "celery_task_id": celery_task_id,
        }

    except TransientWorkerError as exc:
        logger.warning(f"Transient error in subtask (attempt {current_retry + 1}/3): {exc}")
        countdown = 2 ** current_retry
        try:
            raise self.retry(exc=exc, countdown=countdown)
        except Exception:
            return {
                "success": False,
                "status": "RETRY_EXHAUSTED",
                "task_id": subtask_payload.get("task_id"),
                "subtask_id": subtask_payload.get("subtask_id"),
                "error": f"Retry limit exhausted after {current_retry} attempts: {exc}",
                "celery_task_id": celery_task_id,
                "retry_count": current_retry,
            }

    except Exception as exc:
        logger.error(f"Execution error in subtask: {exc}")
        return {
            "success": False,
            "status": "FAILURE",
            "task_id": subtask_payload.get("task_id"),
            "subtask_id": subtask_payload.get("subtask_id"),
            "error": str(exc),
            "celery_task_id": celery_task_id,
            "retry_count": current_retry,
        }


async def _execute_task_lifecycle_core(
    task_payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
    celery_task_id: Optional[str] = None,
    worker_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Worker-owned end-to-end task lifecycle execution.
    Initializes TaskRunner inside worker process, owning BrowserManager,
    Cortex planning, clarification/confirmation gates, observation/action loop,
    and post-task cleanup.
    Supports checkpoint resume for worker crash recovery.
    """
    from backend.orchestration.task_runner import TaskRunner
    from backend.database.repository import TaskRepository
    from backend.database.execution_journal import ExecutionJournalRepository
    from backend.database.postgres import is_postgres_available
    from backend.database.models import ExecutionState
    from backend.memory.redis_memory import RedisWorkingMemory
    from backend.schemas.enums import TaskStatus
    from backend.api.websocket import ws_manager, build_standard_payload, WSEventType

    task_id = task_payload["task_id"]
    instruction = task_payload["instruction"]
    target_url = task_payload.get("target_url")
    user_id = task_payload.get("user_id", "local_user")
    resume_step = task_payload.get("resume_step")
    logical_execution_id = f"task_{task_id}"

    wm = RedisWorkingMemory()
    # Check cooperative cancellation
    if await wm.is_cancelled(task_id):
        await TaskRepository.update_task_status(task_id, TaskStatus.CANCELLED)
        return {"success": False, "status": "CANCELLED", "task_id": task_id}

    # Record journal entry for task if postgres available
    journal_record = None
    if await is_postgres_available():
        try:
            journal_record, _ = await ExecutionJournalRepository.prepare_execution(
                logical_execution_id=logical_execution_id,
                task_id=task_id,
                subtask_id="lifecycle",
                celery_task_id=celery_task_id,
                user_id=user_id,
                tool_name="task_lifecycle",
                specialist="nexus_manager",
                parameters_json=json.dumps({"instruction": instruction}),
                idempotency_token=idempotency_key or f"idem_{task_id}",
                worker_id=worker_id,
            )
            if journal_record:
                await ExecutionJournalRepository.transition_state(
                    logical_execution_id, user_id, ExecutionState.IN_PROGRESS, worker_id=worker_id,
                )
        except Exception as e:
            logger.warning(f"Could not record task journal in Postgres: {e}")

    # Instantiate runner inside worker
    task_type = task_payload.get("task_type", "RESEARCH")
    research_mode = task_type in ("RESEARCH", "MIXED")
    runner = TaskRunner(task_id, instruction, target_url, user_id=user_id, research_mode=research_mode)
    if resume_step == "resume_after_confirmation":
        runner.plan_confirmed = True
    elif resume_step == "resume_after_clarification":
        runner.clarification_response = task_payload.get("clarification_answer")
        # Also populate clarification_history so Cortex knows about previous clarification
        clarification_answer = task_payload.get("clarification_answer")
        if clarification_answer:
            runner.clarification_history.append({
                "question": task_payload.get("clarification_question", "Previous clarification"),
                "answer": clarification_answer,
                "data": task_payload.get("clarification_data", {})
            })
    elif resume_step == "resume_from_checkpoint":
        # Checkpoint resume is handled automatically in TaskRunner.run() via _load_checkpoint()
        # The runner will restore state from the database checkpoint
        logger.info(f"Task {task_id} resuming from checkpoint via TaskRunner")
        pass

    try:
        run_res = await runner.run()
        # Check paused states (worker slot release)
        if isinstance(run_res, dict) and run_res.get("status") in (
            TaskStatus.AWAITING_CONFIRMATION.value,
            TaskStatus.CLARIFICATION_REQUIRED.value,
            TaskStatus.NEEDS_USER_INPUT.value,
            TaskStatus.INCONCLUSIVE.value,
            TaskStatus.RECONCILIATION_REQUIRED.value,
        ):
            return run_res

        # If completed / failed / blocked / reconciliation required
        current_task = await TaskRepository.get_task(task_id)
        if current_task:
            final_status = current_task.status.value if hasattr(current_task.status, "value") else str(current_task.status)
            result_summary = current_task.result_summary or ""
            error_msg = current_task.error_message or "Task did not complete successfully"
        else:
            final_status = "COMPLETED"
            result_summary = ""
            error_msg = "Task did not complete successfully"

        if journal_record:
            try:
                if final_status in (TaskStatus.COMPLETED.value, TaskStatus.PARTIALLY_COMPLETED.value):
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.SUCCESS,
                    )
                elif final_status == TaskStatus.RECONCILIATION_REQUIRED.value:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.RECONCILIATION_REQUIRED,
                        reconciliation_notes=result_summary or error_msg,
                    )
                    # Emit reconciliation required WebSocket event
                    try:
                        await ws_manager.broadcast_task_event(task_id, WSEventType.TASK_RECONCILIATION_REQUIRED, build_standard_payload(
                            task_id=task_id,
                            event=WSEventType.TASK_RECONCILIATION_REQUIRED,
                            data={},
                            status=final_status,
                            message=result_summary or error_msg,
                            execution_context={"instruction": instruction, "target_url": target_url},
                        ))
                    except Exception as ws_err:
                        logger.warning(f"Failed to emit reconciliation WebSocket event: {ws_err}")
                else:
                    await ExecutionJournalRepository.transition_state(
                        logical_execution_id, user_id, ExecutionState.FAILED_CONFIRMED,
                        error_message=str(error_msg),
                    )
            except Exception:
                pass

        return {
            "success": final_status in (TaskStatus.COMPLETED.value, TaskStatus.PARTIALLY_COMPLETED.value),
            "status": final_status,
            "task_id": task_id,
            "summary": result_summary,
            "celery_task_id": celery_task_id,
            "worker_id": worker_id,
        }
    except Exception as exc:
        logger.error(f"Error in worker task lifecycle: {exc}")
        if journal_record:
            try:
                await ExecutionJournalRepository.transition_state(
                    logical_execution_id, user_id, ExecutionState.FAILED_CONFIRMED,
                    error_message=str(exc),
                )
            except Exception:
                pass
        raise
    finally:
        # Guarantee browser cleanup in worker
        try:
            from backend.execution.browser import BrowserManager
            await BrowserManager.get_instance().close_session(task_id)
        except Exception:
            pass


@celery_app.task(
    bind=True,
    base=Task,
    name="backend.celery_app.tasks.execute_task_lifecycle",
    max_retries=2,
    acks_late=True,
    reject_on_worker_lost=True,
)
def execute_task_lifecycle(
    self: Task,
    task_payload: Dict[str, Any],
    idempotency_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Celery background worker entry point for end-to-end task execution.
    """
    celery_task_id = getattr(self.request, "id", None) or f"celery_{uuid.uuid4().hex[:8]}"
    worker_id = getattr(self.request, "hostname", None) or "worker_local"
    current_retry = getattr(self.request, "retries", 0)

    headers = getattr(self.request, "headers", None) or {}
    traceparent = headers.get("traceparent") or task_payload.get("traceparent")

    trace_id_hex = None
    parent_span_id_hex = None
    if traceparent and isinstance(traceparent, str):
        parts = traceparent.split("-")
        if len(parts) >= 3:
            trace_id_hex = parts[1]
            parent_span_id_hex = parts[2]
            task_payload["trace_id"] = trace_id_hex
            task_payload["parent_span_id"] = parent_span_id_hex

    try:
        with worker_context_boundary(
            persisted_trace_id_hex=trace_id_hex,
            persisted_parent_span_id_hex=parent_span_id_hex,
            is_redelivery=(current_retry > 0),
        ) as boundary_info:
            try:
                loop = asyncio.get_running_loop()
                import concurrent.futures
                import contextvars
                ctx = contextvars.copy_context()
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    fut = pool.submit(
                        ctx.run,
                        asyncio.run,
                        _execute_task_lifecycle_core(
                            task_payload=task_payload,
                            idempotency_key=idempotency_key,
                            celery_task_id=celery_task_id,
                            worker_id=worker_id,
                        ),
                    )
                    return fut.result(timeout=180.0)
            except RuntimeError:
                return asyncio.run(
                    _execute_task_lifecycle_core(
                        task_payload=task_payload,
                        idempotency_key=idempotency_key,
                        celery_task_id=celery_task_id,
                        worker_id=worker_id,
                    )
                )
    except Exception as exc:
        logger.error(f"Execution error in task lifecycle: {exc}")
        return {
            "success": False,
            "status": "FAILURE",
            "task_id": task_payload.get("task_id"),
            "error": str(exc),
            "celery_task_id": celery_task_id,
            "worker_id": worker_id,
        }
