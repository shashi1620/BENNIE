import asyncio
import logging
from typing import Any, Callable, Dict, Optional

from backend.agents.graph import create_agent_graph
from backend.agents.state import AgentState, SubtaskStatus
from backend.database.postgres import is_postgres_available
from backend.database.repository import TaskRepository
from backend.database.repository_pg import TaskRepositoryPG
from backend.memory.redis_memory import RedisWorkingMemory
from backend.schemas.enums import TaskStatus
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.agents.orchestrator")


class LangGraphTaskOrchestrator:
    """
    High-level orchestrator interfacing LangGraph Multi-Agent workflows
    with Bennie's SQLite/PostgreSQL persistence, Redis working memory, and real-time WebSocket events.
    Preserves TaskRunner alongside for comparative execution.
    """

    def __init__(self, checkpointer: bool = True):
        self.graph = create_agent_graph(checkpointer=checkpointer)
        self._cancellation_flags: Dict[str, bool] = {}
        self.working_mem = RedisWorkingMemory()

    def cancel_task(self, task_id: str) -> None:
        """Signals cancellation to an active task."""
        self._cancellation_flags[task_id] = True
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                asyncio.create_task(self.working_mem.set_cancellation_signal(task_id))
        except Exception:
            pass

    async def execute_task(
        self,
        task_id: str,
        instruction: str,
        session_id: str = "default",
        on_event: Optional[Callable[[Dict[str, Any]], Any]] = None,
    ) -> Dict[str, Any]:
        """
        Executes a task through the compiled LangGraph state machine.
        Persists state to SQLite and dispatches real-time progression events.
        """
        self._cancellation_flags[task_id] = False

        initial_state: AgentState = {
            "task_id": task_id,
            "instruction": instruction,
            "session_id": session_id,
            "plan": None,
            "subtasks": {},
            "ready_subtask_ids": [],
            "completed_subtask_ids": [],
            "failed_subtask_ids": [],
            "current_executing_ids": [],
            "working_memory": {},
            "latest_review": None,
            "correction_instructions": None,
            "retry_counts": {},
            "max_retries": 2,
            "status": "RUNNING",
            "final_summary": None,
            "errors": [],
            "is_cancelled": False,
            "step_count": 0,
        }

        config = {"configurable": {"thread_id": task_id}}

        async def _notify(event_type: str, data: Dict[str, Any]):
            if on_event:
                try:
                    payload = {"task_id": task_id, "event_type": event_type, "data": data}
                    if asyncio.iscoroutinefunction(on_event):
                        await on_event(payload)
                    else:
                        on_event(payload)
                except Exception as exc:
                    logger.warning(f"Failed to dispatch event callback: {exc}")

        await _notify("task_started", {"instruction": instruction})

        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("nexus_orchestrator") as root_span:
            root_span.set_attribute("bennie.component", "nexus")
            root_span.set_attribute("bennie.task_id", task_id)
            root_span.set_attribute("bennie.session_id", session_id)
            if instruction:
                root_span.set_attribute("bennie.instruction_preview", instruction[:60])

            final_state = initial_state
            try:
                async for step_output in self.graph.astream(initial_state, config=config):
                    # Check for cancellation signal
                    if self._cancellation_flags.get(task_id, False):
                        final_state["is_cancelled"] = True
                        final_state["status"] = "CANCELLED"
                        root_span.set_status(StatusCode.ERROR, description="Execution cancelled by user")
                        await _notify("task_cancelled", {"task_id": task_id})
                        break

                    for node_name, state_update in step_output.items():
                        final_state.update(state_update)
                        try:
                            await self.working_mem.set_task_state(task_id, final_state)
                        except Exception:
                            pass
                        await _notify("node_transition", {"node": node_name, "update": state_update})

                # Sync completion to TaskRepository and PostgreSQL
                final_status = final_state.get("status", "COMPLETED")
                db_status = TaskStatus.COMPLETED if final_status == "COMPLETED" else TaskStatus.FAILED
                err_msg = final_state.get("errors", [None])[0] if final_state.get("errors") else None

                if final_status == "COMPLETED":
                    root_span.set_status(StatusCode.OK)
                elif final_status != "CANCELLED":
                    root_span.set_status(StatusCode.ERROR, description=err_msg or "Task failed")

                # 1. SQLite sync
                try:
                    await TaskRepository.update_task_status(
                        task_id=task_id,
                        status=db_status,
                        error=err_msg,
                    )
                except Exception as db_err:
                    logger.debug(f"TaskRepository status update skipped or failed: {db_err}")

                # 2. PostgreSQL sync
                try:
                    if await is_postgres_available():
                        await TaskRepositoryPG.update_task_status(
                            task_id=task_id,
                            status=db_status,
                            error=err_msg,
                            result_summary=final_state.get("final_summary"),
                        )
                except Exception as pg_err:
                    logger.debug(f"TaskRepositoryPG status update skipped: {pg_err}")

                await _notify("task_completed", {
                    "status": final_status,
                    "summary": final_state.get("final_summary"),
                    "completed_count": len(final_state.get("completed_subtask_ids", [])),
                })

                return final_state
            except Exception as exc:
                logger.error(f"Error during LangGraph task execution: {exc}", exc_info=True)
                root_span.set_status(StatusCode.ERROR, description=str(exc))
                root_span.record_exception(exc)
                final_state["status"] = "FAILED"
                final_state.setdefault("errors", []).append(str(exc))
                await _notify("task_failed", {"error": str(exc)})
                return final_state
            return final_state

