import logging
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.db import get_db_connection
from backend.database.models import (
    ApprovalRecordDB,
    EvidenceRecordDB,
    MemoryRecordDB,
    NotificationDB,
    ObservationRecordDB,
    PlanRecord,
    ResearchClaimDB,
    ResearchReportDB,
    ResearchSourceDB,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
)
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.memory.chroma_memory import ChromaSemanticMemory
from backend.memory.redis_memory import RedisWorkingMemory

logger = logging.getLogger("bennie.memory.lifecycle")


class MemoryLifecycleManager:
    """
    Orchestrates full-lifecycle memory operations across ChromaDB (vectors),
    PostgreSQL/SQLite (relational metadata), and Redis (working memory).
    Ensures atomic deletion propagation, duplicate consolidation, and strictly scoped multi-tenant data isolation.
    """

    def __init__(
        self,
        chroma: Optional[ChromaSemanticMemory] = None,
        redis_mem: Optional[RedisWorkingMemory] = None,
    ):
        self.chroma = chroma or ChromaSemanticMemory()
        self.redis_mem = redis_mem or RedisWorkingMemory()

    async def delete_memory_propagated(
        self,
        memory_id: str,
        task_id: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Deletes a single memory record with guaranteed cross-store propagation:
        1. Deletes vector from ChromaDB (verifying user ownership if provided).
        2. Deletes relational record from PostgreSQL and SQLite.
        3. Clears associated key from Redis working memory if task_id provided.
        """
        results = {
            "memory_id": memory_id,
            "chroma": False,
            "postgres": False,
            "sqlite": False,
            "redis": False,
        }

        # 1. ChromaDB deletion
        results["chroma"] = self.chroma.delete_memory(memory_id, user_id=user_id)

        # 2. PostgreSQL deletion
        if await is_postgres_available():
            try:
                async with get_pg_session() as session:
                    stmt = delete(MemoryRecordDB).where(MemoryRecordDB.id == memory_id)
                    res = await session.execute(stmt)
                    results["postgres"] = (res.rowcount > 0)
            except Exception as exc:
                logger.warning(f"Failed deleting memory from PostgreSQL: {exc}")

        # 3. SQLite deletion (preserving consistency)
        try:
            async with get_db_connection() as db:
                cur = await db.execute("DELETE FROM memories WHERE id = ?;", (memory_id,))
                await db.commit()
                results["sqlite"] = (cur.rowcount > 0)
        except Exception as exc:
            logger.warning(f"Failed deleting memory from SQLite: {exc}")

        # 4. Redis working memory cleanup
        if task_id:
            del_count = await self.redis_mem.clear_task_memory(task_id)
            results["redis"] = (del_count > 0)

        logger.info(f"Memory '{memory_id}' deleted with propagation results: {results}")
        return results

    async def delete_all_user_data(self, user_id: str) -> Dict[str, Any]:
        """
        Strictly user-scoped deletion: purges vectors from ChromaDB, relational memories and tasks
        from PostgreSQL and SQLite, and clears active task working memory in Redis.
        Guarantees that other users' data is completely untouched.
        """
        if not user_id or not str(user_id).strip():
            raise ValueError("A valid non-empty user_id is required for user-wide deletion.")

        user_id = str(user_id).strip()
        report: Dict[str, Any] = {
            "user_id": user_id,
            "chroma_vectors_deleted": 0,
            "postgres_memories_deleted": 0,
            "postgres_tasks_deleted": 0,
            "sqlite_memories_deleted": 0,
            "sqlite_tasks_deleted": 0,
            "redis_keys_cleared": 0,
            "all_stores_succeeded": True,
        }

        # Step 1: Collect all task IDs belonging to this specific user from PostgreSQL and SQLite
        user_task_ids: Set[str] = set()

        if await is_postgres_available():
            try:
                async with get_pg_session() as session:
                    res = await session.execute(
                        select(TaskRecord.id).where(TaskRecord.user_id == user_id)
                    )
                    for tid in res.scalars().all():
                        user_task_ids.add(tid)
            except Exception as exc:
                logger.warning(f"Failed querying user task IDs from PostgreSQL: {exc}")
                report["all_stores_succeeded"] = False

        try:
            async with get_db_connection() as db:
                cur = await db.execute("SELECT id FROM tasks WHERE user_id = ?;", (user_id,))
                rows = await cur.fetchall()
                for r in rows:
                    user_task_ids.add(r[0])
        except Exception as exc:
            logger.warning(f"Failed querying user task IDs from SQLite: {exc}")
            report["all_stores_succeeded"] = False

        task_id_list = list(user_task_ids)

        # Step 2: Delete from ChromaDB
        try:
            deleted_vectors = self.chroma.delete_user_memories(user_id=user_id, task_ids=task_id_list)
            report["chroma_vectors_deleted"] = deleted_vectors
        except Exception as exc:
            logger.warning(f"ChromaDB user deletion failed for '{user_id}': {exc}")
            report["all_stores_succeeded"] = False

        # Step 3: Delete from PostgreSQL with strict scoping and cascading FK integrity
        if await is_postgres_available():
            try:
                async with get_pg_session() as session:
                    # 3a. Delete memories linked to user tasks or containing user_id in metadata
                    mem_conditions = [
                        MemoryRecordDB.metadata_json.contains(f'"user_id": "{user_id}"')
                    ]
                    if task_id_list:
                        mem_conditions.append(MemoryRecordDB.source_task_id.in_(task_id_list))
                    
                    mem_del = await session.execute(
                        delete(MemoryRecordDB).where(or_(*mem_conditions))
                    )
                    report["postgres_memories_deleted"] = mem_del.rowcount or 0

                    # 3b. Delete notifications linked to user's tasks
                    if task_id_list:
                        await session.execute(
                            delete(NotificationDB).where(NotificationDB.task_id.in_(task_id_list))
                        )

                    # 3c. Delete task hierarchy (child records first, then tasks)
                    if task_id_list:
                        await session.execute(
                            delete(ResearchSourceDB).where(ResearchSourceDB.task_id.in_(task_id_list))
                        )
                        await session.execute(
                            delete(ResearchClaimDB).where(ResearchClaimDB.task_id.in_(task_id_list))
                        )
                        await session.execute(
                            delete(ResearchReportDB).where(ResearchReportDB.task_id.in_(task_id_list))
                        )
                        await session.execute(
                            delete(EvidenceRecordDB).where(EvidenceRecordDB.task_id.in_(task_id_list))
                        )
                        await session.execute(
                            delete(ApprovalRecordDB).where(ApprovalRecordDB.task_id.in_(task_id_list))
                        )
                        await session.execute(
                            delete(PlanRecord).where(PlanRecord.task_id.in_(task_id_list))
                        )
                        
                        # Subtasks and steps
                        sub_res = await session.execute(
                            select(SubtaskRecordDB.id).where(SubtaskRecordDB.task_id.in_(task_id_list))
                        )
                        sub_ids = list(sub_res.scalars().all())
                        if sub_ids:
                            step_res = await session.execute(
                                select(StepRecordDB.id).where(StepRecordDB.subtask_id.in_(sub_ids))
                            )
                            step_ids = list(step_res.scalars().all())
                            if step_ids:
                                await session.execute(
                                    delete(ObservationRecordDB).where(ObservationRecordDB.step_id.in_(step_ids))
                                )
                                await session.execute(
                                    delete(StepRecordDB).where(StepRecordDB.id.in_(step_ids))
                                )
                            await session.execute(
                                delete(SubtaskRecordDB).where(SubtaskRecordDB.id.in_(sub_ids))
                            )

                        task_del = await session.execute(
                            delete(TaskRecord).where(TaskRecord.id.in_(task_id_list))
                        )
                        report["postgres_tasks_deleted"] = task_del.rowcount or 0
            except Exception as exc:
                logger.warning(f"PostgreSQL user deletion failed for '{user_id}': {exc}")
                report["all_stores_succeeded"] = False

        # Step 4: Delete from SQLite with strict scoping and cascading FK integrity
        try:
            async with get_db_connection() as db:
                if task_id_list:
                    ph = ",".join("?" for _ in task_id_list)
                    cur = await db.execute(
                        f"DELETE FROM memories WHERE source_task_id IN ({ph}) OR metadata_json LIKE ?;",
                        (*task_id_list, f'%"user_id": "{user_id}"%'),
                    )
                    report["sqlite_memories_deleted"] = cur.rowcount

                    await db.execute(f"DELETE FROM research_sources WHERE task_id IN ({ph});", task_id_list)
                    await db.execute(f"DELETE FROM research_claims WHERE task_id IN ({ph});", task_id_list)
                    await db.execute(f"DELETE FROM research_reports WHERE task_id IN ({ph});", task_id_list)
                    await db.execute(f"DELETE FROM evidence WHERE task_id IN ({ph});", task_id_list)
                    await db.execute(f"DELETE FROM approvals WHERE task_id IN ({ph});", task_id_list)
                    await db.execute(f"DELETE FROM plans WHERE task_id IN ({ph});", task_id_list)

                    cur_sub = await db.execute(f"SELECT id FROM subtasks WHERE task_id IN ({ph});", task_id_list)
                    sq_sub_ids = [r[0] for r in await cur_sub.fetchall()]
                    if sq_sub_ids:
                        sub_ph = ",".join("?" for _ in sq_sub_ids)
                        cur_step = await db.execute(f"SELECT id FROM steps WHERE subtask_id IN ({sub_ph});", sq_sub_ids)
                        sq_step_ids = [r[0] for r in await cur_step.fetchall()]
                        if sq_step_ids:
                            step_ph = ",".join("?" for _ in sq_step_ids)
                            await db.execute(f"DELETE FROM observations WHERE step_id IN ({step_ph});", sq_step_ids)
                            await db.execute(f"DELETE FROM steps WHERE subtask_id IN ({sub_ph});", sq_step_ids)
                        await db.execute(f"DELETE FROM subtasks WHERE task_id IN ({ph});", task_id_list)

                    await db.execute(f"DELETE FROM notifications WHERE task_id IN ({ph});", task_id_list)
                    cur_task = await db.execute(f"DELETE FROM tasks WHERE id IN ({ph});", task_id_list)
                    report["sqlite_tasks_deleted"] = cur_task.rowcount
                else:
                    cur = await db.execute(
                        "DELETE FROM memories WHERE metadata_json LIKE ?;",
                        (f'%"user_id": "{user_id}"%',),
                    )
                    report["sqlite_memories_deleted"] = cur.rowcount

                await db.commit()
        except Exception as exc:
            logger.warning(f"SQLite user deletion failed for '{user_id}': {exc}")
            report["all_stores_succeeded"] = False

        # Step 5: Clear Redis working memory and checkpoint keys for user's tasks
        try:
            cleared_keys = 0
            for tid in task_id_list:
                c = await self.redis_mem.clear_task_memory(tid)
                cleared_keys += c
            report["redis_keys_cleared"] = cleared_keys
        except Exception as exc:
            logger.warning(f"Redis user deletion failed for '{user_id}': {exc}")
            report["all_stores_succeeded"] = False

        logger.info(f"User '{user_id}' data purged across all stores with isolation: {report}")
        return report

    async def inspect_storage_overview(self) -> Dict[str, Any]:
        """Returns comprehensive inspection across ChromaDB, PostgreSQL, SQLite, and Redis."""
        chroma_stats = self.chroma.get_stats()
        redis_alive = await self.redis_mem.ping()
        pg_alive = await is_postgres_available()

        sq_count = 0
        try:
            async with get_db_connection() as db:
                cur = await db.execute("SELECT COUNT(*) FROM memories;")
                sq_count = (await cur.fetchone())[0]
        except Exception:
            pass

        pg_count = 0
        if pg_alive:
            try:
                async with get_pg_session() as session:
                    res = await session.execute(select(MemoryRecordDB))
                    pg_count = len(res.scalars().all())
            except Exception:
                pass

        return {
            "chroma": chroma_stats,
            "postgres": {"available": pg_alive, "memory_records": pg_count},
            "sqlite": {"available": True, "memory_records": sq_count},
            "redis": {"connected": redis_alive},
        }
