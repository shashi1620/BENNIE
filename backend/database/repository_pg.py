import logging
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import desc, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import (
    ApprovalRecordDB,
    AuditEventRecordDB,
    EvidenceRecordDB,
    ObservationRecordDB,
    PlanRecord,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
    ToolExecutionDB,
    _utc_now_iso,
)
from backend.database.postgres import get_pg_session
from backend.schemas.enums import ActionType, TaskStatus, TaskType

logger = logging.getLogger("bennie.database.repository_pg")


class TaskRepositoryPG:
    """
    PostgreSQL-backed repository implementing the exact TaskRepository contract.
    Provides ACID transaction guarantees and connection-pooled operations.
    """

    @staticmethod
    async def create_task(
        task_id: str,
        instruction: str,
        normalized_goal: str,
        task_type: TaskType,
        user_id: str = "local_user",
    ) -> TaskRecord:
        now = _utc_now_iso()
        title = (instruction[:60] + "...") if len(instruction) > 60 else instruction
        task = TaskRecord(
            id=task_id,
            user_id=user_id,
            title=title,
            original_instruction=instruction,
            normalized_goal=normalized_goal,
            task_type=task_type.value if hasattr(task_type, "value") else str(task_type),
            status=TaskStatus.PLANNING.value,
            created_at=now,
            updated_at=now,
        )
        async with get_pg_session() as session:
            session.add(task)
            await session.flush()
        return task

    @staticmethod
    async def get_task(task_id: str) -> Optional[TaskRecord]:
        async with get_pg_session() as session:
            stmt = select(TaskRecord).where(TaskRecord.id == task_id)
            res = await session.execute(stmt)
            return res.scalar_one_or_none()

    @staticmethod
    async def get_task_owner(task_id: str) -> Optional[str]:
        async with get_pg_session() as session:
            stmt = select(TaskRecord.user_id).where(TaskRecord.id == task_id)
            res = await session.execute(stmt)
            return res.scalar_one_or_none()

    @staticmethod
    async def save_plan(task_id: str, plan: Any) -> None:
        import json
        plan_id = getattr(plan, "plan_id", f"plan_{task_id}")
        dump = plan.model_dump() if hasattr(plan, "model_dump") else (plan if isinstance(plan, dict) else {})
        dump["is_confirmed"] = False
        dump["confirmed_by"] = None
        dump["confirmed_at"] = None
        plan_json = json.dumps(dump)
        record = PlanRecord(
            id=plan_id,
            task_id=task_id,
            plan_version=1,
            plan_json=plan_json,
            created_at=_utc_now_iso(),
        )
        async with get_pg_session() as session:
            session.add(record)
            if hasattr(plan, "subtasks"):
                for st in plan.subtasks:
                    st_id = getattr(st, "id", None)
                    if st_id:
                        session.add(
                            SubtaskRecordDB(
                                id=st_id,
                                task_id=task_id,
                                plan_id=plan_id,
                                sequence=getattr(st, "sequence", 1),
                                description=getattr(st, "description", ""),
                                target_site=getattr(st, "target_site", ""),
                                status="PENDING",
                                success_criteria=getattr(st, "success_criteria", ""),
                            )
                        )
            await session.flush()

    @staticmethod
    async def get_plan(task_id: str) -> Optional[Dict[str, Any]]:
        import json
        async with get_pg_session() as session:
            stmt = select(PlanRecord).where(PlanRecord.task_id == task_id).order_by(PlanRecord.created_at.desc()).limit(1)
            result = await session.execute(stmt)
            record = result.scalar_one_or_none()
            if record and record.plan_json:
                try:
                    return json.loads(record.plan_json)
                except Exception:
                    return None
            return None

    @staticmethod
    async def confirm_plan(task_id: str, owner: str) -> Tuple[bool, Optional[str]]:
        import json
        async with get_pg_session() as session:
            stmt = select(PlanRecord).where(PlanRecord.task_id == task_id).order_by(PlanRecord.created_at.desc()).limit(1)
            result = await session.execute(stmt)
            record = result.scalar_one_or_none()
            if not record:
                return False, "No execution plan found for task"

            plan_data = json.loads(record.plan_json) if record.plan_json else {}
            if plan_data.get("is_confirmed") is True and plan_data.get("confirmed_by") == owner:
                return True, "already_confirmed"

            now = _utc_now_iso()
            plan_data["is_confirmed"] = True
            plan_data["confirmed_by"] = owner
            plan_data["confirmed_at"] = now
            record.plan_json = json.dumps(plan_data)
            await session.flush()
            return True, None

    @staticmethod
    async def is_plan_confirmed(task_id: str, owner: Optional[str] = None) -> Tuple[bool, Optional[Dict[str, Any]]]:
        import json
        async with get_pg_session() as session:
            stmt = select(PlanRecord).where(PlanRecord.task_id == task_id).order_by(PlanRecord.created_at.desc()).limit(1)
            result = await session.execute(stmt)
            record = result.scalar_one_or_none()
            if not record or not record.plan_json:
                return False, None
            try:
                plan_data = json.loads(record.plan_json)
            except Exception:
                return False, None
            if plan_data.get("is_confirmed") is True:
                if owner is not None and plan_data.get("confirmed_by") != owner:
                    return False, plan_data
                return True, plan_data
            return False, plan_data

    @staticmethod
    async def update_subtask_status(subtask_id: str, status: str) -> None:
        async with get_pg_session() as session:
            stmt = update(SubtaskRecordDB).where(SubtaskRecordDB.id == subtask_id).values(status=status)
            await session.execute(stmt)

    @staticmethod
    async def log_step(step: Any) -> None:
        import json
        step_id = getattr(step, "id", None)
        task_id = getattr(step, "task_id", None)
        if not step_id or not task_id:
            return
        inp = getattr(step, "action_input", {})
        inp_str = json.dumps(inp) if isinstance(inp, dict) else str(inp)
        rec = StepRecordDB(
            id=step_id,
            task_id=task_id,
            subtask_id=getattr(step, "subtask_id", None),
            sequence=getattr(step, "sequence", 1),
            action_type=getattr(step, "action_type", "").value if hasattr(getattr(step, "action_type", None), "value") else str(getattr(step, "action_type", "")),
            action_input=inp_str,
            expected_result=getattr(step, "expected_result", ""),
            actual_result=getattr(step, "actual_result", None),
            status=getattr(step, "status", "").value if hasattr(getattr(step, "status", None), "value") else str(getattr(step, "status", "")),
            verification_status=getattr(step, "verification_status", None),
            screenshot_path=getattr(step, "screenshot_path", None),
            retry_count=getattr(step, "retry_count", 0),
            started_at=getattr(step, "started_at", _utc_now_iso()),
            completed_at=getattr(step, "completed_at", None),
        )
        async with get_pg_session() as session:
            session.add(rec)
            await session.flush()

    @staticmethod
    async def add_evidence(item: Any) -> None:
        ev_id = getattr(item, "id", None)
        task_id = getattr(item, "task_id", None)
        if not ev_id or not task_id:
            return
        rec = EvidenceRecordDB(
            id=ev_id,
            task_id=task_id,
            step_id=getattr(item, "step_id", None),
            evidence_type=getattr(item, "evidence_type", "text"),
            source_url=getattr(item, "source_url", ""),
            source_title=getattr(item, "source_title", ""),
            content_reference=getattr(item, "content_reference", ""),
            integrity_hash=getattr(item, "integrity_hash", None),
            timestamp=getattr(item, "timestamp", _utc_now_iso()),
        )
        async with get_pg_session() as session:
            session.add(rec)
            await session.flush()

    @staticmethod
    async def log_observation(obs: Any, obs_id: str, tab_id: str = "tab_0") -> None:
        task_id = getattr(obs, "task_id", None)
        rec = ObservationRecordDB(
            id=obs_id,
            task_id=task_id or "task_default",
            step_id=getattr(obs, "step_id", None),
            browser_tab_id=tab_id,
            url=getattr(obs, "url", ""),
            title=getattr(obs, "title", ""),
            text_summary=getattr(obs, "text_summary", None),
            dom_summary=getattr(obs, "dom_summary", None),
            screenshot_reference=getattr(obs, "screenshot_path", None),
            timestamp=getattr(obs, "timestamp", _utc_now_iso()),
        )
        async with get_pg_session() as session:
            session.add(rec)
            await session.flush()
        async with get_pg_session() as session:
            stmt = select(TaskRecord).where(TaskRecord.id == task_id)
            res = await session.execute(stmt)
            return res.scalar_one_or_none()

    @staticmethod
    async def update_task_status(
        task_id: str,
        status: TaskStatus,
        error: Optional[str] = None,
        result_summary: Optional[str] = None,
    ) -> None:
        now = _utc_now_iso()
        st_val = status.value if hasattr(status, "value") else str(status)
        async with get_pg_session() as session:
            values: Dict[str, Any] = {
                "status": st_val,
                "updated_at": now,
            }
            if error:
                values["error_message"] = error
            if result_summary:
                values["result_summary"] = result_summary
            if status in (TaskStatus.COMPLETED, TaskStatus.FAILED, TaskStatus.CANCELLED):
                values["completed_at"] = now

            stmt = update(TaskRecord).where(TaskRecord.id == task_id).values(**values)
            await session.execute(stmt)

    @staticmethod
    async def list_tasks(limit: int = 50) -> List[TaskRecord]:
        async with get_pg_session() as session:
            stmt = select(TaskRecord).order_by(desc(TaskRecord.created_at)).limit(limit)
            res = await session.execute(stmt)
            return list(res.scalars().all())

    @staticmethod
    async def record_tool_execution(
        execution_id: str,
        task_id: Optional[str],
        tool_name: str,
        specialist: str,
        parameters_json: Optional[str],
        success: bool,
        latency_ms: float,
        error: Optional[str],
        started_at: str,
        completed_at: str,
        celery_task_id: Optional[str] = None,
        worker_id: Optional[str] = None,
        mcp_server: Optional[str] = None,
        retry_count: int = 0,
        status: Optional[str] = None,
    ) -> ToolExecutionDB:
        record = ToolExecutionDB(
            id=execution_id,
            execution_id=execution_id,
            task_id=task_id,
            tool_name=tool_name,
            specialist=specialist,
            parameters_json=parameters_json,
            success=success,
            latency_ms=latency_ms,
            error=error,
            started_at=started_at,
            completed_at=completed_at,
            celery_task_id=celery_task_id,
            worker_id=worker_id,
            mcp_server=mcp_server,
            retry_count=retry_count,
            status=status or ("SUCCESS" if success else "FAILURE"),
        )
        async with get_pg_session() as session:
            session.add(record)
            await session.flush()
        return record

    @staticmethod
    async def get_tool_execution_by_celery_id(celery_task_id: str) -> Optional[ToolExecutionDB]:
        async with get_pg_session() as session:
            stmt = select(ToolExecutionDB).where(ToolExecutionDB.celery_task_id == celery_task_id)
            res = await session.execute(stmt)
            return res.scalar_one_or_none()
