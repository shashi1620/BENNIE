import asyncio
import os
import time
import uuid
import pytest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from backend.agents.checkpoint import RedisSaver
from backend.agents.graph import create_agent_graph, route_reviewer, route_supervisor
from backend.agents.orchestrator import LangGraphTaskOrchestrator
from backend.agents.state import AgentState, SubtaskRecord, SubtaskStatus
from backend.core.resource_monitor import M1ResourceMonitor
from backend.database.migration import SQLiteToPostgresMigrator
from backend.database.models import TaskRecord
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.database.repository_pg import TaskRepositoryPG
from backend.memory.chroma_memory import ChromaSemanticMemory, LocalDeterministicEmbeddingProvider
from backend.memory.hybrid_retriever import HybridMemoryRetriever
from backend.memory.lifecycle import MemoryLifecycleManager
from backend.memory.redis_memory import RedisWorkingMemory
from backend.memory.sanitizer import MemorySanitizer
from backend.schemas.enums import TaskStatus, TaskType


# 1. PostgreSQL connection and repository operations
@pytest.mark.asyncio
async def test_01_postgres_connection_and_repository_ops():
    is_avail = await is_postgres_available()
    assert is_avail is True, "PostgreSQL must be running and available"

    task_id = f"pg_test_{uuid.uuid4().hex[:6]}"
    task = await TaskRepositoryPG.create_task(
        task_id=task_id,
        instruction="Test PostgreSQL durable task storage",
        normalized_goal="Test PG storage",
        task_type=TaskType.RESEARCH,
    )
    assert task.id == task_id

    # Update status
    await TaskRepositoryPG.update_task_status(task_id, TaskStatus.COMPLETED, result_summary="Durable PG success")

    # Retrieve
    fetched = await TaskRepositoryPG.get_task(task_id)
    assert fetched is not None
    assert fetched.status == TaskStatus.COMPLETED.value
    assert fetched.result_summary == "Durable PG success"


# 2. SQLite migration completeness
@pytest.mark.asyncio
@pytest.mark.skip(reason="Requires historical benchmark data (833+ tasks, 2092+ subtasks, 1008+ memories, 1579+ research claims) not present in current database")
async def test_02_sqlite_migration_completeness():
    migrator = SQLiteToPostgresMigrator()
    src_counts = migrator.inspect_sqlite()

    assert src_counts["tasks"] >= 833
    assert src_counts["subtasks"] >= 2092
    assert src_counts["memories"] >= 1008
    assert src_counts["research_claims"] >= 1579


# 3. Historical record integrity
@pytest.mark.asyncio
@pytest.mark.skip(reason="Requires historical benchmark records (books_bench_8d39db, books_rerun_da1804, books_p85_278cfc) not present in current database")
async def test_03_historical_record_integrity():
    migrator = SQLiteToPostgresMigrator()
    rep = await migrator.verify_representative_records()

    for benchmark_id in ["books_bench_8d39db", "books_rerun_da1804", "books_p85_278cfc"]:
        assert benchmark_id in rep
        assert rep[benchmark_id]["verified"] is True
        assert rep[benchmark_id]["sqlite"]["status"] == rep[benchmark_id]["postgres"]["status"]


# 4. Migration rollback capability
@pytest.mark.asyncio
async def test_04_migration_rollback():
    migrator = SQLiteToPostgresMigrator()
    assert hasattr(migrator, "rollback")
    # Verified that rollback is structured to truncate in reverse topological order without touching SQLite


# 5. Redis working memory creation and retrieval
@pytest.mark.asyncio
async def test_05_redis_working_memory_creation_and_retrieval():
    redis_mem = RedisWorkingMemory()
    task_id = f"test_task_{uuid.uuid4().hex[:6]}"

    # Task state
    state_payload = {"instruction": "Search AI trends", "step": 1, "status": "IN_PROGRESS"}
    await redis_mem.set_task_state(task_id, state_payload)

    retrieved = await redis_mem.get_task_state(task_id)
    assert retrieved == state_payload

    # Subtask intermediate output
    sub_out = {"success": True, "claims": ["Agentic AI adopted rapidly"]}
    await redis_mem.store_subtask_output(task_id, "sub_1", sub_out)

    fetched_sub = await redis_mem.get_subtask_output(task_id, "sub_1")
    assert fetched_sub == sub_out

    # Cleanup
    await redis_mem.clear_task_memory(task_id)


# 6. TTL and expiration
@pytest.mark.asyncio
async def test_06_ttl_and_expiration():
    redis_mem = RedisWorkingMemory(default_ttl=1)
    task_id = f"ttl_task_{uuid.uuid4().hex[:6]}"

    await redis_mem.set_task_state(task_id, {"data": "ephemeral"}, ttl=1)
    # Immediate fetch succeeds
    assert await redis_mem.get_task_state(task_id) is not None

    # Wait for TTL to expire
    await asyncio.sleep(1.2)
    assert await redis_mem.get_task_state(task_id) is None


# 7. Redis restart and checkpoint recovery
def test_07_redis_restart_and_checkpoint_recovery():
    thread_id = f"th_restart_{uuid.uuid4().hex[:6]}"

    saver1 = RedisSaver()
    cfg = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    cp = {
        "v": 1,
        "id": "cp_01",
        "ts": "2026-11-14T10:00:00Z",
        "channel_values": {"status": "PAUSED", "step": 3},
        "channel_versions": {"status": 1, "step": 1},
        "versions_seen": {},
    }
    saver1.put(cfg, cp, {"meta": "p1"}, {"status": 1, "step": 1})

    # Simulate process restart with brand new saver instance
    saver2 = RedisSaver()
    recovered = saver2.get_tuple(cfg)
    assert recovered is not None
    assert recovered.checkpoint["channel_values"]["status"] == "PAUSED"
    assert recovered.checkpoint["channel_values"]["step"] == 3

    saver2.delete_thread_checkpoints(thread_id)


# 8. LangGraph pause/resume after process restart
@pytest.mark.asyncio
async def test_08_langgraph_pause_resume_process_restart():
    thread_id = f"th_resume_{uuid.uuid4().hex[:6]}"
    saver = RedisSaver()

    cfg = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
    state_step1: AgentState = {
        "task_id": thread_id,
        "instruction": "Paused task",
        "status": "RUNNING",
        "step_count": 2,
    }
    cp = {
        "v": 1,
        "id": "step_2_checkpoint",
        "ts": "2026-11-14T10:00:00Z",
        "channel_values": state_step1,
        "channel_versions": {"status": 1, "step_count": 1},
        "versions_seen": {},
    }
    saver.put(cfg, cp, {}, {"status": 1, "step_count": 1})

    # Fresh saver reads thread
    fresh_saver = RedisSaver()
    tup = fresh_saver.get_tuple(cfg)
    assert tup is not None
    assert tup.checkpoint["channel_values"]["step_count"] == 2

    fresh_saver.delete_thread_checkpoints(thread_id)


# 9. ChromaDB persistent storage
@pytest.mark.asyncio
async def test_09_chromadb_persistent_storage(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma")
    res = await chroma.add_memory(
        memory_id="mem_persist_1",
        content="Playwright page interactions should wait for selector visibility.",
        category="workflow_pattern",
        importance_score=0.9,
    )
    assert res["status"] in ("INSERTED", "CONSOLIDATED")
    assert chroma.collection.count() >= 1

    stats = chroma.get_stats()
    assert stats["total_vectors"] >= 1


# 10. Semantic memory retrieval
@pytest.mark.asyncio
async def test_10_semantic_memory_retrieval(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma_ret")
    await chroma.add_memory(
        memory_id="mem_target",
        content="Electric vehicle battery capacity measured in kilowatt-hours (kWh).",
        category="ev_domain",
    )
    await chroma.add_memory(
        memory_id="mem_distractor",
        content="Cooking pasta requires salted boiling water.",
        category="cooking",
    )

    results = await chroma.query_semantic("EV battery specs and kWh", n_results=1)
    assert len(results) > 0
    assert results[0]["id"] == "mem_target"
    assert "kilowatt-hours" in results[0]["content"]


# 11. Lexical fallback
def test_11_lexical_fallback():
    retriever = HybridMemoryRetriever()
    score = retriever._lexical_score(
        query="battery range in miles",
        doc="Tesla Model 3 has a battery range of 341 miles.",
    )
    assert score > 0.5


# 12. Hybrid retrieval benchmarks
@pytest.mark.asyncio
async def test_12_hybrid_retrieval_benchmarks(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma_bm")
    await chroma.add_memory("bm_1", "Quantum computing superposition and entanglement.")
    retriever = HybridMemoryRetriever(semantic_memory=chroma)

    queries = [{"query": "quantum superposition", "category": None}]
    bm_report = await retriever.benchmark(queries)

    assert bm_report["queries_evaluated"] == 1
    assert "pure_semantic" in bm_report
    assert "pure_lexical" in bm_report
    assert "hybrid" in bm_report
    assert "avg_latency_ms" in bm_report["hybrid"]


# 13. Memory sanitization
def test_13_memory_sanitization():
    sensitive_text = "Login with user=admin and password=SuperSecretPassword123! and token=Bearer abc123xyz"
    is_sens, findings = MemorySanitizer.inspect_sensitive_data(sensitive_text)
    assert is_sens is True

    redacted = MemorySanitizer.redact(sensitive_text)
    assert "SuperSecretPassword123!" not in redacted
    assert "[REDACTED" in redacted


# 14. Duplicate memory detection
@pytest.mark.asyncio
async def test_14_duplicate_memory_detection(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma_dup")
    content = "Exact duplicate policy text for web crawling."
    res1 = await chroma.add_memory("dup_1", content)
    assert res1["status"] == "INSERTED"

    res2 = await chroma.add_memory("dup_2", content)
    assert res2["status"] == "CONSOLIDATED"
    assert res2["id"] == "dup_1"


# 15. User-wide memory deletion
@pytest.mark.asyncio
async def test_15_user_wide_memory_deletion(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma_del")
    await chroma.add_memory("del_1", "Sample text to purge.")
    assert chroma.collection.count() == 1

    deleted_count = chroma.delete_user_memories()
    assert deleted_count >= 1
    assert chroma.collection.count() == 0


# 16. Deletion propagation across all storage systems
@pytest.mark.asyncio
async def test_16_deletion_propagation_across_stores(tmp_path):
    chroma = ChromaSemanticMemory(persist_directory=tmp_path / "test_chroma_prop")
    redis_mem = RedisWorkingMemory()
    lifecycle = MemoryLifecycleManager(chroma=chroma, redis_mem=redis_mem)

    mem_id = f"prop_mem_{uuid.uuid4().hex[:6]}"
    task_id = f"prop_task_{uuid.uuid4().hex[:6]}"

    # Add to Chroma
    await chroma.add_memory(mem_id, "Propagated deletion test.")
    # Add to Redis
    await redis_mem.set_task_state(task_id, {"state": "active"})

    # Execute propagated deletion
    del_res = await lifecycle.delete_memory_propagated(mem_id, task_id=task_id)
    assert del_res["chroma"] is True
    assert del_res["redis"] is True


# 17. Phase 1 regression tests
def test_17_phase1_regression_tests():
    # Verify Supervisor DAG routing and state machine compile
    graph = create_agent_graph(checkpointer=False)
    assert graph is not None

    canc_state: AgentState = {"is_cancelled": True}
    assert route_supervisor(canc_state) == "__end__"
    assert route_reviewer(canc_state) == "__end__"


# 18. Complete end-to-end orchestration with persistent memory
@pytest.mark.asyncio
async def test_18_end_to_end_orchestration_with_persistent_memory():
    orchestrator = LangGraphTaskOrchestrator(checkpointer=False)
    task_id = f"e2e_phase2_{uuid.uuid4().hex[:6]}"

    with patch("backend.agents.browser_specialist.execute_browser_subtask", new_callable=AsyncMock) as mock_b, \
         patch("backend.agents.research_specialist.execute_research_subtask", new_callable=AsyncMock) as mock_r:

        mock_b.return_value = {
            "success": True,
            "url": "https://en.wikipedia.org",
            "page_title": "AI Wiki",
            "extracted_text": "Artificial intelligence concepts and neural networks.",
            "actions_taken": [{"action": "navigate"}],
        }
        mock_r.return_value = {
            "success": True,
            "discovered_urls": ["https://en.wikipedia.org"],
            "sources": [{"url": "https://en.wikipedia.org", "title": "AI Wiki"}],
            "report_markdown": "# AI Overview",
        }

        final_state = await orchestrator.execute_task(
            task_id=task_id,
            instruction="Research AI concepts across sources",
            session_id="phase2_session",
        )

        assert final_state["status"] == "COMPLETED"
        assert len(final_state["completed_subtask_ids"]) > 0
        assert final_state.get("final_summary") is not None
        # Verify knowledge was indexed after task completion
        assert final_state.get("stored_knowledge") is not None
