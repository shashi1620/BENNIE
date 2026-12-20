import hashlib
import json
import logging
import aiosqlite
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Tuple
from backend.database.db import get_db_connection
from backend.schemas.task import TaskResponse, TaskPlan, TaskStep, EvidenceItem, SubTask
from backend.schemas.observation import BrowserObservation
from backend.schemas.enums import TaskStatus, TaskType

def utc_now_iso():
    return datetime.now(timezone.utc).isoformat()

class TaskRepository:
    @staticmethod
    async def create_task(
        task_id: str,
        instruction: str,
        normalized_goal: str,
        task_type: TaskType,
        user_id: str = "local_user",
        initial_status: TaskStatus = TaskStatus.IDLE,
    ) -> TaskResponse:
        now = utc_now_iso()
        title = instruction[:60] + ("..." if len(instruction) > 60 else "")
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                INSERT INTO tasks (id, user_id, title, original_instruction, normalized_goal, task_type, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (task_id, user_id or "local_user", title, instruction, normalized_goal, task_type.value, initial_status.value, now, now)
            )
            await db.commit()
        return TaskResponse(
            id=task_id,
            instruction=instruction,
            normalized_goal=normalized_goal,
            task_type=task_type,
            status=initial_status,
            created_at=now,
            updated_at=now
        )

    @staticmethod
    async def get_task_owner(task_id: str) -> Optional[str]:
        async with get_db_connection() as db:
            async with db.execute("SELECT user_id FROM tasks WHERE id = ?", (task_id,)) as cur:
                row = await cur.fetchone()
                return (row[0] or "local_user") if row else None

    @staticmethod
    async def update_task_status(task_id: str, status: TaskStatus, result_summary: Optional[str] = None, error_message: Optional[str] = None):
        now = utc_now_iso()
        # Terminal states that set completed_at
        terminal_statuses = (
            TaskStatus.COMPLETED, TaskStatus.PARTIALLY_COMPLETED,
            TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.BLOCKED,
            TaskStatus.INCONCLUSIVE, TaskStatus.NEEDS_USER_INPUT,
            TaskStatus.RECONCILIATION_REQUIRED
        )
        completed_at = now if status in terminal_statuses else None
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                UPDATE tasks
                SET status = ?, result_summary = COALESCE(?, result_summary),
                    error_message = COALESCE(?, error_message), updated_at = ?,
                    completed_at = COALESCE(?, completed_at)
                WHERE id = ?
                """,
                (status.value, result_summary, error_message, now, completed_at, task_id)
            )
            await db.commit()

    @staticmethod
    async def update_task_type(task_id: str, task_type: TaskType):
        """Update the task_type after planning determines the actual intent."""
        now = utc_now_iso()
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                UPDATE tasks
                SET task_type = ?, updated_at = ?
                WHERE id = ?
                """,
                (task_type.value, now, task_id)
            )
            await db.commit()

    @staticmethod
    def map_execution_journal_to_task_status(journal_status: str) -> TaskStatus:
        """
        Map ExecutionJournal ExecutionState to TaskStatus.

        This is the canonical mapping used by TaskRepository, Celery workers, and TaskRunner.
        """
        from backend.verification.verdict import map_execution_journal_to_task_status as _map_fn
        status_str = _map_fn(journal_status)
        return TaskStatus(status_str)

    @staticmethod
    async def save_plan(task_id: str, plan: TaskPlan, understanding: Optional[Any] = None):
        now = utc_now_iso()
        dump = plan.model_dump()
        dump["is_confirmed"] = False
        dump["confirmed_by"] = None
        dump["confirmed_at"] = None
        if understanding is not None:
            dump["understanding"] = understanding.model_dump() if hasattr(understanding, "model_dump") else understanding
        plan_json = json.dumps(dump)
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                "INSERT INTO plans (id, task_id, plan_json, created_at) VALUES (?, ?, ?, ?)",
                (plan.plan_id, task_id, plan_json, now)
            )
            for sub in plan.subtasks:
                await db.execute(
                    """
                    INSERT OR REPLACE INTO subtasks (id, task_id, plan_id, sequence, description, target_site, status, success_criteria)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (sub.id, task_id, plan.plan_id, sub.sequence, sub.description, sub.target_site, sub.status, sub.success_criteria)
                )
            await db.commit()

    @staticmethod
    async def get_plan(task_id: str) -> Optional[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT plan_json FROM plans WHERE task_id = ? ORDER BY created_at DESC LIMIT 1", (task_id,)) as cursor:
                row = await cursor.fetchone()
                if row and row["plan_json"]:
                    try:
                        return json.loads(row["plan_json"])
                    except Exception:
                        return None
        return None

    @staticmethod
    async def confirm_plan(task_id: str, owner: str) -> Tuple[bool, Optional[str]]:
        """
        Durable plan confirmation gate.
        Persists confirmation state bound to task_id and authenticated owner in the database.
        Idempotent on repeat requests.
        """
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, plan_json FROM plans WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
                (task_id,)
            ) as cursor:
                row = await cursor.fetchone()
                if not row:
                    return False, "No execution plan found for task"

                plan_id = row["id"]
                plan_data = json.loads(row["plan_json"]) if row["plan_json"] else {}

                # Idempotency check
                if plan_data.get("is_confirmed") is True and plan_data.get("confirmed_by") == owner:
                    return True, "already_confirmed"

                now = utc_now_iso()
                plan_data["is_confirmed"] = True
                plan_data["confirmed_by"] = owner
                plan_data["confirmed_at"] = now

                await db.execute(
                    "UPDATE plans SET plan_json = ? WHERE id = ?",
                    (json.dumps(plan_data), plan_id)
                )
                await db.commit()
                return True, None

    @staticmethod
    async def is_plan_confirmed(task_id: str, owner: Optional[str] = None) -> Tuple[bool, Optional[Dict[str, Any]]]:
        """
        Checks whether the latest plan for task_id is durably confirmed in the database.
        Returns (is_confirmed: bool, plan_data: Optional[dict]).
        """
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT plan_json FROM plans WHERE task_id = ? ORDER BY created_at DESC LIMIT 1",
                (task_id,)
            ) as cursor:
                row = await cursor.fetchone()
                if not row or not row["plan_json"]:
                    return False, None
                try:
                    plan_data = json.loads(row["plan_json"])
                except Exception:
                    return False, None
                if plan_data.get("is_confirmed") is True:
                    if owner is not None and plan_data.get("confirmed_by") != owner:
                        return False, plan_data
                    return True, plan_data
                return False, plan_data

    @staticmethod
    async def update_subtask_status(subtask_id: str, status: str):
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute("UPDATE subtasks SET status = ? WHERE id = ?", (status, subtask_id))
            await db.commit()

    @staticmethod
    async def log_step(step: TaskStep):
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                INSERT INTO steps (id, task_id, subtask_id, sequence, action_type, action_input, expected_result, actual_result, status, verification_status, screenshot_path, started_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (step.id, step.task_id, step.subtask_id, step.sequence, step.action_type, step.action_summary, step.expected_result, step.actual_result, step.status, step.verification_status, step.screenshot_path, step.started_at, step.completed_at)
            )
            await db.commit()

    @staticmethod
    async def add_evidence(item: EvidenceItem):
        integrity_hash = hashlib.sha256(
            f"{item.source_url}|{item.source_title}|{item.content}".encode("utf-8")
        ).hexdigest()
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                INSERT INTO evidence (id, task_id, step_id, evidence_type, source_url, source_title, content_reference, integrity_hash, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (item.id, item.task_id, item.step_id, item.evidence_type, item.source_url, item.source_title, item.content, integrity_hash, item.timestamp)
            )
            await db.commit()

    @staticmethod
    async def log_observation(obs: BrowserObservation, obs_id: str, tab_id: str = "tab_0"):
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                INSERT INTO observations (id, task_id, step_id, browser_tab_id, url, title, text_summary, dom_summary, screenshot_reference, timestamp)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (obs_id, obs.task_id, obs.step_id, tab_id, obs.url, obs.title, obs.text_summary, obs.dom_summary, obs.screenshot_path, obs.timestamp)
            )
            await db.commit()

    @staticmethod
    async def get_task(task_id: str) -> Optional[TaskResponse]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)) as cursor:
                task_row = await cursor.fetchone()
                if not task_row:
                    return None
            
            # Get plan
            plan = None
            async with db.execute("SELECT plan_json FROM plans WHERE task_id = ? ORDER BY created_at DESC LIMIT 1", (task_id,)) as cursor:
                plan_row = await cursor.fetchone()
                if plan_row:
                    try:
                        plan_data = json.loads(plan_row["plan_json"])
                        plan = TaskPlan(**plan_data)
                    except Exception:
                        pass
            
            # Get steps
            steps = []
            async with db.execute("SELECT * FROM steps WHERE task_id = ? ORDER BY sequence ASC", (task_id,)) as cursor:
                rows = await cursor.fetchall()
                for r in rows:
                    steps.append(TaskStep(
                        id=r["id"],
                        task_id=r["task_id"],
                        subtask_id=r["subtask_id"],
                        sequence=r["sequence"],
                        action_type=r["action_type"],
                        action_summary=r["action_input"],
                        expected_result=r["expected_result"],
                        actual_result=r["actual_result"],
                        status=r["status"],
                        verification_status=r["verification_status"],
                        screenshot_path=r["screenshot_path"],
                        started_at=r["started_at"],
                        completed_at=r["completed_at"]
                    ))

            # Get evidence
            evidence = []
            async with db.execute("SELECT * FROM evidence WHERE task_id = ? ORDER BY timestamp ASC", (task_id,)) as cursor:
                rows = await cursor.fetchall()
                for r in rows:
                    evidence.append(EvidenceItem(
                        id=r["id"],
                        task_id=r["task_id"],
                        step_id=r["step_id"],
                        evidence_type=r["evidence_type"],
                        source_url=r["source_url"],
                        source_title=r["source_title"],
                        content=r["content_reference"],
                        timestamp=r["timestamp"]
                    ))

            from backend.schemas.task import build_structured_result
            t_status = TaskStatus(task_row["status"])
            total_dur_ms = 0.0
            if task_row["created_at"] and task_row["completed_at"]:
                try:
                    t0 = datetime.fromisoformat(task_row["created_at"].replace("Z", "+00:00"))
                    t1 = datetime.fromisoformat(task_row["completed_at"].replace("Z", "+00:00"))
                    total_dur_ms = max(0.0, (t1 - t0).total_seconds() * 1000.0)
                except Exception:
                    total_dur_ms = 0.0

            sr = build_structured_result(
                task_id=task_row["id"],
                status=t_status,
                title=task_row["title"] or task_row["original_instruction"][:80],
                summary=task_row["result_summary"],
                evidence=evidence,
                steps=steps,
                duration_ms=total_dur_ms,
                error_message=task_row["error_message"],
            )
            try:
                from backend.aegis.review_manager import AegisReviewManager
                live_rev = AegisReviewManager.get_for_task(task_row["id"], task_row["user_id"] or "local_user")
                if live_rev:
                    sr["aegis_review"] = live_rev
            except Exception:
                pass
            sr_deliv = sr.get("deliverable")
            sr_sources = [s["url"] for s in (sr.get("sources") or []) if isinstance(s, dict) and s.get("url")]
            if not sr_sources and isinstance(sr_deliv, dict):
                if isinstance(sr_deliv.get("sources"), list):
                    sr_sources = [str(u) for u in sr_deliv["sources"] if u]
                elif sr_deliv.get("source_url"):
                    sr_sources = [str(sr_deliv["source_url"])]
            sr_dtype = sr.get("dtype") or (
                (sr_deliv.get("type") or sr_deliv.get("format")) if isinstance(sr_deliv, dict) else None
            )

            return TaskResponse(
                id=task_row["id"],
                instruction=task_row["original_instruction"],
                normalized_goal=task_row["normalized_goal"],
                task_type=TaskType(task_row["task_type"]),
                status=t_status,
                plan=plan,
                current_step=len(steps),
                total_steps=len(plan.subtasks) if plan else len(steps),
                steps=steps,
                evidence=evidence,
                result_summary=task_row["result_summary"],
                error_message=task_row["error_message"],
                created_at=task_row["created_at"],
                updated_at=task_row["updated_at"],
                completed_at=task_row["completed_at"],
                sources=sr_sources,
                dtype=sr_dtype,
                deliverable=sr_deliv if isinstance(sr_deliv, dict) else None,
                structured_result=sr,
            )

    @staticmethod
    async def list_tasks(limit: int = 50) -> List[Dict[str, Any]]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, user_id, title, original_instruction, status, task_type, result_summary, created_at, updated_at, completed_at "
                "FROM tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
                items: List[Dict[str, Any]] = []
                for r in rows:
                    d = dict(r)
                    d["instruction"] = d.get("original_instruction") or d.get("title") or ""
                    if d.get("created_at") and d.get("completed_at"):
                        try:
                            from datetime import datetime
                            t0 = datetime.fromisoformat(str(d["created_at"]).replace("Z", "+00:00"))
                            t1 = datetime.fromisoformat(str(d["completed_at"]).replace("Z", "+00:00"))
                            d["duration_ms"] = max(0, int((t1 - t0).total_seconds() * 1000))
                        except Exception:
                            d["duration_ms"] = None
                    else:
                        d["duration_ms"] = None
                    items.append(d)
                return items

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
    ) -> None:
        # 1. Dual-write to PostgreSQL if available
        try:
            from backend.database.postgres import is_postgres_available
            from backend.database.repository_pg import TaskRepositoryPG
            if await is_postgres_available():
                await TaskRepositoryPG.record_tool_execution(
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
                    status=status,
                )
        except Exception as exc:
            logging.getLogger("bennie.repository").warning(f"PG tool execution recording failed: {exc}")

        # 2. Write to SQLite
        try:
            async with get_db_connection() as db:
                await db.execute(
                    """
                    INSERT OR REPLACE INTO tool_executions (
                        id, execution_id, task_id, tool_name, specialist,
                        parameters_json, success, latency_ms, error,
                        started_at, completed_at, celery_task_id, worker_id,
                        mcp_server, retry_count, status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        execution_id,
                        execution_id,
                        task_id,
                        tool_name,
                        specialist,
                        parameters_json,
                        1 if success else 0,
                        latency_ms,
                        error,
                        started_at,
                        completed_at,
                        celery_task_id,
                        worker_id,
                        mcp_server,
                        retry_count,
                        status or ("SUCCESS" if success else "FAILURE"),
                    ),
                )
                await db.commit()
        except Exception as exc:
            logging.getLogger("bennie.repository").warning(f"SQLite tool execution recording failed: {exc}")

    @staticmethod
    async def get_tool_execution_by_celery_id(celery_task_id: str) -> Optional[Dict[str, Any]]:
        # 1. Check PostgreSQL
        try:
            from backend.database.postgres import is_postgres_available
            from backend.database.repository_pg import TaskRepositoryPG
            if await is_postgres_available():
                rec = await TaskRepositoryPG.get_tool_execution_by_celery_id(celery_task_id)
                if rec and rec.success:
                    return {
                        "execution_id": rec.execution_id,
                        "task_id": rec.task_id,
                        "tool_name": rec.tool_name,
                        "specialist": rec.specialist,
                        "success": rec.success,
                        "status": rec.status,
                        "parameters": json.loads(rec.parameters_json) if rec.parameters_json else {},
                    }
        except Exception:
            pass

        # 2. Check SQLite
        try:
            async with get_db_connection() as db:
                db.row_factory = aiosqlite.Row
                async with db.execute(
                    "SELECT * FROM tool_executions WHERE celery_task_id = ? ORDER BY started_at DESC LIMIT 1",
                    (celery_task_id,),
                ) as cursor:
                    row = await cursor.fetchone()
                    if row and row["success"] == 1:
                        return {
                            "execution_id": row["execution_id"],
                            "task_id": row["task_id"],
                            "tool_name": row["tool_name"],
                            "specialist": row["specialist"],
                            "success": True,
                            "status": row["status"],
                            "parameters": json.loads(row["parameters_json"]) if row["parameters_json"] else {},
                        }
        except Exception:
            pass
        return None
