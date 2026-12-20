import asyncio
import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest
from sqlalchemy import select, text

from backend.agents.checkpoint import RedisSaver
from backend.database.db import get_db_connection
from backend.database.models import MemoryRecordDB, TaskRecord, UserRecord
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.memory.chroma_memory import ChromaSemanticMemory
from backend.memory.lifecycle import MemoryLifecycleManager
from backend.memory.redis_memory import RedisWorkingMemory
from backend.research.pipeline import ResearchPipeline
from backend.schemas.enums import TaskStatus


@pytest.mark.asyncio
async def test_01_user_isolation_deletion():
    """
    Critical verification: Creates data for User A and User B across PostgreSQL,
    SQLite, Redis, and ChromaDB.
    Deletes User A.
    Proves User A's data is 100% deleted while User B's data is 100% intact.
    """
    user_a = f"user_a_{uuid.uuid4().hex[:6]}"
    user_b = f"user_b_{uuid.uuid4().hex[:6]}"

    task_a = f"task_{user_a}"
    task_b = f"task_{user_b}"

    mem_a = f"mem_{user_a}"
    mem_b = f"mem_{user_b}"

    lifecycle = MemoryLifecycleManager()
    chroma = lifecycle.chroma
    redis_mem = lifecycle.redis_mem

    # 1. Seed ChromaDB for User A and User B
    await chroma.add_memory(
        memory_id=mem_a,
        content="Confidential strategy notes for User A",
        source_task_id=task_a,
        user_id=user_a,
    )
    await chroma.add_memory(
        memory_id=mem_b,
        content="Confidential strategy notes for User B",
        source_task_id=task_b,
        user_id=user_b,
    )

    # 2. Seed Redis working memory
    await redis_mem.set_task_state(task_a, {"user": user_a, "active": True})
    await redis_mem.set_task_state(task_b, {"user": user_b, "active": True})

    # 3. Seed SQLite
    async with get_db_connection() as db:
        await db.execute(
            "INSERT INTO tasks (id, user_id, title, original_instruction, normalized_goal, task_type, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'browser', 'COMPLETED', '2026-11-14T12:00:00Z', '2026-11-14T12:00:00Z');",
            (task_a, user_a, "Task A", "Instruction A", "Goal A"),
        )
        await db.execute(
            "INSERT INTO tasks (id, user_id, title, original_instruction, normalized_goal, task_type, status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'browser', 'COMPLETED', '2026-11-14T12:00:00Z', '2026-11-14T12:00:00Z');",
            (task_b, user_b, "Task B", "Instruction B", "Goal B"),
        )
        await db.execute(
            "INSERT INTO memories (id, memory_type, content, source_task_id, confidence, sensitivity, provenance_type, verified, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-11-14T12:00:00Z', '2026-11-14T12:00:00Z');",
            (mem_a, "user_preference", "Note A", task_a, 1.0, "normal", "inferred", 1, json.dumps({"user_id": user_a})),
        )
        await db.execute(
            "INSERT INTO memories (id, memory_type, content, source_task_id, confidence, sensitivity, provenance_type, verified, metadata_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-11-14T12:00:00Z', '2026-11-14T12:00:00Z');",
            (mem_b, "user_preference", "Note B", task_b, 1.0, "normal", "inferred", 1, json.dumps({"user_id": user_b})),
        )
        await db.commit()

    # 4. Seed PostgreSQL if available
    if await is_postgres_available():
        async with get_pg_session() as session:
            # Seed users
            session.add(UserRecord(id=user_a, username=user_a, role="user"))
            session.add(UserRecord(id=user_b, username=user_b, role="user"))
            await session.flush()

            session.add(TaskRecord(id=task_a, user_id=user_a, title="Task A", status="COMPLETED"))
            session.add(TaskRecord(id=task_b, user_id=user_b, title="Task B", status="COMPLETED"))
            await session.flush()

            session.add(MemoryRecordDB(
                id=mem_a, memory_type="user_preference", content="Note A", source_task_id=task_a,
                confidence=1.0, sensitivity="normal", provenance_type="inferred", verified=1,
                metadata_json=json.dumps({"user_id": user_a})
            ))
            session.add(MemoryRecordDB(
                id=mem_b, memory_type="user_preference", content="Note B", source_task_id=task_b,
                confidence=1.0, sensitivity="normal", provenance_type="inferred", verified=1,
                metadata_json=json.dumps({"user_id": user_b})
            ))
            await session.commit()

    # --- EXECUTE USER A DELETION ---
    del_report = await lifecycle.delete_all_user_data(user_a)
    assert del_report["all_stores_succeeded"] is True

    # --- VERIFY USER A IS GONE ---
    # ChromaDB
    res_a = chroma.collection.get(ids=[mem_a])
    assert len(res_a["ids"]) == 0

    # Redis
    assert await redis_mem.get_task_state(task_a) is None

    # SQLite
    async with get_db_connection() as db:
        cur = await db.execute("SELECT count(*) FROM tasks WHERE id = ?;", (task_a,))
        assert (await cur.fetchone())[0] == 0
        cur = await db.execute("SELECT count(*) FROM memories WHERE id = ?;", (mem_a,))
        assert (await cur.fetchone())[0] == 0

    # PostgreSQL
    if await is_postgres_available():
        async with get_pg_session() as session:
            t_a = await session.execute(select(TaskRecord).where(TaskRecord.id == task_a))
            assert t_a.scalar_one_or_none() is None
            m_a = await session.execute(select(MemoryRecordDB).where(MemoryRecordDB.id == mem_a))
            assert m_a.scalar_one_or_none() is None

    # --- VERIFY USER B REMAINS 100% INTACT ---
    # ChromaDB
    res_b = chroma.collection.get(ids=[mem_b])
    assert len(res_b["ids"]) == 1
    assert res_b["ids"][0] == mem_b

    # Redis
    state_b = await redis_mem.get_task_state(task_b)
    assert state_b is not None
    assert state_b["user"] == user_b

    # SQLite
    async with get_db_connection() as db:
        cur = await db.execute("SELECT count(*) FROM tasks WHERE id = ?;", (task_b,))
        assert (await cur.fetchone())[0] == 1
        cur = await db.execute("SELECT count(*) FROM memories WHERE id = ?;", (mem_b,))
        assert (await cur.fetchone())[0] == 1

    # PostgreSQL
    if await is_postgres_available():
        async with get_pg_session() as session:
            t_b = await session.execute(select(TaskRecord).where(TaskRecord.id == task_b))
            assert t_b.scalar_one_or_none() is not None
            m_b = await session.execute(select(MemoryRecordDB).where(MemoryRecordDB.id == mem_b))
            assert m_b.scalar_one_or_none() is not None

    # Clean up User B cleanly
    await lifecycle.delete_all_user_data(user_b)


@pytest.mark.asyncio
async def test_02_deletion_persistence_across_restart():
    """Confirms user deletion remains effective after re-instantiating storage instances."""
    test_user = f"restart_u_{uuid.uuid4().hex[:6]}"
    mem_id = f"mem_{test_user}"
    task_id = f"task_{test_user}"

    chroma1 = ChromaSemanticMemory()
    await chroma1.add_memory(
        memory_id=mem_id,
        content="Temporary user preference to be deleted",
        source_task_id=task_id,
        user_id=test_user,
    )

    lifecycle = MemoryLifecycleManager(chroma=chroma1)
    await lifecycle.delete_all_user_data(test_user)

    # Fresh client simulating process restart
    chroma2 = ChromaSemanticMemory()
    res = chroma2.collection.get(ids=[mem_id])
    assert len(res["ids"]) == 0


@pytest.mark.asyncio
async def test_03_unscoped_deletion_prevention():
    """Ensures empty, None, or whitespace user_id is rejected with ValueError."""
    lifecycle = MemoryLifecycleManager()
    with pytest.raises(ValueError, match="valid non-empty user_id is required"):
        await lifecycle.delete_all_user_data("")

    with pytest.raises(ValueError, match="valid non-empty user_id is required"):
        await lifecycle.delete_all_user_data("   ")


def test_04_redis_checkpoint_immunity_from_eviction():
    """
    Verifies that RedisSaver stores checkpoints persistently without expiration by default,
    rendering them immune to eviction under Redis volatile-lru memory policy.
    """
    saver = RedisSaver()
    thread_id = f"th_persist_{uuid.uuid4().hex[:6]}"
    cfg = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    cp = {
        "v": 1,
        "id": "cp_p1",
        "ts": "2026-11-14T12:00:00Z",
        "channel_values": {"status": "PAUSED", "step": 1},
        "channel_versions": {"status": 1, "step": 1},
        "versions_seen": {},
    }
    saver.put(cfg, cp, {}, {"status": 1, "step": 1})

    if saver._redis_available and saver._redis_client:
        ttl = saver._redis_client.ttl(saver._redis_key(thread_id))
        # TTL of -1 in Redis indicates a persistent key with no expiration set
        assert ttl == -1, f"Checkpoints must not have TTL to prevent volatile-lru eviction; got {ttl}"


@pytest.mark.asyncio
async def test_05_redis_working_memory_ttl_enforcement():
    """Verifies that disposable working memory keys DO have expiration set for LRU eviction."""
    mem = RedisWorkingMemory(default_ttl=60)
    task_id = f"ttl_task_{uuid.uuid4().hex[:6]}"
    await mem.set_task_state(task_id, {"step": 2})

    client = await mem._get_client()
    if client:
        ttl = await client.ttl(mem._task_key(task_id, "state"))
        # Must have a positive TTL
        assert 0 < ttl <= 60


@pytest.mark.asyncio
async def test_06_research_pipeline_explicit_urls_completion():
    """
    Verifies that ResearchPipeline correctly assesses requested website count
    when explicit URLs are supplied, returning COMPLETED when all provided sources are inspected.
    """
    f_a = Path(f"/tmp/bench_a_{uuid.uuid4().hex[:6]}.html")
    f_b = Path(f"/tmp/bench_b_{uuid.uuid4().hex[:6]}.html")
    f_a.write_text("<html><body><p>CloudVault Pro costs $15 per month for 2TB.</p></body></html>")
    f_b.write_text("<html><body><p>CloudVault Pro costs $15 per month for 2TB.</p></body></html>")

    pipeline = ResearchPipeline()
    report = await pipeline.run(
        task_id=f"res_{uuid.uuid4().hex[:6]}",
        question="Research pricing for CloudVault Pro",
        urls=[f"file://{f_a}", f"file://{f_b}"],
    )

    assert report.metrics["sources_retrieved"] == 2
    assert report.metrics["requested_websites_count"] == 2
    assert report.metrics["distinct_websites_inspected"] == 2
    # Cleanup files
    f_a.unlink(missing_ok=True)
    f_b.unlink(missing_ok=True)
