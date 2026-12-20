import uuid
from pathlib import Path
from typing import Any, Dict, List

import pytest
from httpx import ASGITransport, AsyncClient

from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.main import app
from backend.memory.embeddings import NullEmbeddingProvider
from backend.memory.memory_manager import MemoryManager
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import TaskStatus, TaskType
from backend.schemas.memory import MemoryCategory, MemoryCreateRequest, ProvenanceType


@pytest.mark.asyncio
async def test_phase5_6_end_to_end_research_and_memory_lifecycle():
    await init_db()
    marker = f"integ_{uuid.uuid4().hex[:6]}"

    # Seed explicit user preference so subsequent research retrieves it
    mem_mgr = MemoryManager(embedding_provider=NullEmbeddingProvider())
    pref = await mem_mgr.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=f"Include exact pricing figures when researching cloud storage plans ({marker}).",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            verified=True,
        )
    )

    file_a = Path(f"/tmp/bennie_plan_a_{marker}.html")
    file_b = Path(f"/tmp/bennie_plan_b_{marker}.html")
    file_a.write_text(
        f"<html><head><title>CloudDocs Spec A</title></head><body><p>CloudVault Pro ({marker}) costs $15 per month for 2TB storage.</p></body></html>"
    )
    file_b.write_text(
        f"<html><head><title>CloudDocs Spec B</title></head><body><p>CloudVault Pro ({marker}) costs $15 per month for 2TB storage.</p></body></html>"
    )

    task_id = f"int_res_{marker}"
    emitted_events: List[Dict[str, Any]] = []

    try:
        await TaskRepository.create_task(
            task_id=task_id,
            instruction=f"Research cloud storage plans pricing for CloudVault Pro ({marker})",
            normalized_goal="Research pricing",
            task_type=TaskType.RESEARCH,
        )
        runner = TaskRunner(
            task_id=task_id,
            instruction=f"Research cloud storage plans pricing for CloudVault Pro ({marker})",
            research_mode=True,
            target_url=f"file://{file_a}",
        )

        orig_emit = runner.emit

        async def capture_emit(event_type: str, payload: Dict[str, Any]):
            emitted_events.append({"event": event_type, "data": payload})
            await orig_emit(event_type, payload)

        runner.emit = capture_emit  # type: ignore[method-assign]
        await runner.run()

        task = await TaskRepository.get_task(task_id)
        assert task is not None
        assert task.status == TaskStatus.COMPLETED

        event_names = [e["event"] for e in emitted_events]
        assert "memory.retrieved" in event_names
        assert "research.planned" in event_names
        assert "research.source_retrieved" in event_names
        assert "research.claims_verified" in event_names
        assert "research.report_generated" in event_names

        # Confirm memory retrieval event included seeded preference
        mem_evt = next(e["data"] for e in emitted_events if e["event"] == "memory.retrieved")
        assert mem_evt["count"] >= 1
        assert any(m["id"] == pref.id for m in mem_evt["memories"])

        # Confirm research report & API endpoint
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            rep_res = await client.get(f"/api/research/{task_id}")
            assert rep_res.status_code == 200
            rep = rep_res.json()
            assert rep["metrics"]["sources_retrieved"] == 2
            assert rep["metrics"]["claims_verified"] >= 1

            status_res = await client.get("/api/providers/status")
            assert status_res.status_code == 200
            assert status_res.json()["local_first_mode"] is True

        # Confirm verified execution generated procedural_knowledge + task_history
        stored = await mem_mgr.list_memories(limit=50)
        for_task = [m for m in stored if m.source_task_id == task_id]
        cats = {m.category for m in for_task}
        assert MemoryCategory.TASK_HISTORY in cats
        assert MemoryCategory.PROCEDURAL_KNOWLEDGE in cats

        for m in for_task:
            await mem_mgr.delete_memory(m.id)
    finally:
        file_a.unlink(missing_ok=True)
        file_b.unlink(missing_ok=True)
        await mem_mgr.delete_memory(pref.id)


@pytest.mark.asyncio
async def test_phase5_6_failed_research_excludes_procedural_memory_and_records_failure():
    await init_db()
    tag = uuid.uuid4().hex[:6]
    task_id = f"int_fail_{tag}"
    mem_mgr = MemoryManager(embedding_provider=NullEmbeddingProvider())

    await TaskRepository.create_task(
        task_id=task_id,
        instruction="Research broken source URL",
        normalized_goal="Research broken source URL",
        task_type=TaskType.RESEARCH,
    )
    runner = TaskRunner(
        task_id=task_id,
        instruction="Research broken source URL",
        research_mode=True,
        target_url=f"file:///tmp/bennie_broken_src_{tag}.html",
    )
    await runner.run()

    task = await TaskRepository.get_task(task_id)
    assert task is not None
    assert task.status == TaskStatus.FAILED

    stored = await mem_mgr.list_memories(limit=50)
    for_task = [m for m in stored if m.source_task_id == task_id]
    cats = {m.category for m in for_task}
    assert MemoryCategory.PROCEDURAL_KNOWLEDGE not in cats
    assert MemoryCategory.FAILURE_RECOVERY in cats

    for m in for_task:
        await mem_mgr.delete_memory(m.id)
