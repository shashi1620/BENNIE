import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import List, Optional

import pytest
from httpx import ASGITransport, AsyncClient

from backend.core.config import settings
from backend.database.db import get_db_connection, init_db
from backend.main import app
from backend.memory.embeddings import BaseEmbeddingProvider, NullEmbeddingProvider, cosine_similarity
from backend.memory.memory_manager import MemoryManager
from backend.schemas.memory import (
    MemoryCategory,
    MemoryCreateRequest,
    MemoryRetrievalRequest,
    ProvenanceType,
)


class DeterministicTestEmbeddingProvider(BaseEmbeddingProvider):
    """Deterministic unit-vector embedding provider for verifying genuine cosine similarity."""

    model_name = "test-deterministic-embed-v1"

    def is_available(self) -> bool:
        return True

    async def embed(self, text: str) -> Optional[List[float]]:
        low = text.lower()
        # 4D semantic basis: [travel/flights, markdown/docs, pricing/budget, browser/errors]
        v = [
            1.0 if any(w in low for w in ("flight", "travel", "airline", "itinerary", "booking")) else 0.0,
            1.0 if any(w in low for w in ("markdown", "report", "citation", "bullet", "summary")) else 0.0,
            1.0 if any(w in low for w in ("price", "cost", "budget", "usd", "cheap")) else 0.0,
            1.0 if any(w in low for w in ("timeout", "selector", "retry", "locator", "error")) else 0.0,
        ]
        if sum(v) == 0.0:
            v = [0.1, 0.1, 0.1, 0.1]
        return v


@pytest.mark.asyncio
async def test_phase5_categories_and_provenance():
    await init_db()
    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())

    pref = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content="Always export travel itineraries as Markdown tables with direct airline links.",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            confidence=1.0,
            verified=True,
        )
    )
    hist = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.TASK_HISTORY,
            content="Goal: Find train times | Outcome: Retrieved schedule cleanly",
            provenance_type=ProvenanceType.VERIFIED_EXECUTION,
            source_task_id="task_demo_1",
            confidence=0.95,
            verified=True,
        )
    )
    proc = await manager.store_procedural_memory(
        task_id="task_demo_1",
        workflow_summary="Wait for results grid selector before clicking export.",
        domain="rails.example.com",
        source_url="https://rails.example.com/search",
        verified=True,
        task_succeeded=True,
    )
    fail = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.FAILURE_RECOVERY,
            content="Timeout waiting for #legacy-btn; fallback to text search worked.",
            provenance_type=ProvenanceType.INFERRED,
            source_task_id="task_demo_2",
            domain="rails.example.com",
            confidence=0.8,
            verified=False,
        )
    )
    obs = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.WEBSITE_OBSERVATION,
            content="Search results render client-side after 400ms on rails.example.com.",
            provenance_type=ProvenanceType.INFERRED,
            source_url="https://rails.example.com/search",
            domain="rails.example.com",
            confidence=0.85,
            verified=False,
        )
    )

    try:
        assert pref.provenance_type == ProvenanceType.EXPLICIT_USER
        assert hist.provenance_type == ProvenanceType.VERIFIED_EXECUTION
        assert proc is not None and proc.category == MemoryCategory.PROCEDURAL_KNOWLEDGE
        assert fail.category == MemoryCategory.FAILURE_RECOVERY
        assert obs.category == MemoryCategory.WEBSITE_OBSERVATION
        assert obs.expires_at is not None and obs.freshness_ttl_hours == settings.website_memory_ttl_hours
    finally:
        for item in [pref, hist, proc, fail, obs]:
            if item:
                await manager.delete_memory(item.id)


@pytest.mark.asyncio
async def test_phase5_lexical_fallback_vs_real_semantic_embeddings():
    await init_db()
    marker = f"mk_{uuid.uuid4().hex[:6]}"

    # 1. Embeddings unavailable -> lexical_fallback with honest scores & selection reasons
    lex_mgr = MemoryManager(embedding_provider=NullEmbeddingProvider())
    m1 = await lex_mgr.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=f"Prefer nonstop flight bookings in USD ({marker})",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            verified=True,
        )
    )
    m2 = await lex_mgr.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=f"Prefer detailed Markdown citation tables ({marker})",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            verified=True,
        )
    )

    try:
        lex_resp = await lex_mgr.retrieve_memories(
            MemoryRetrievalRequest(query=f"nonstop flight bookings {marker}", limit=5)
        )
        assert lex_resp.embedding_available is False
        assert lex_resp.embedding_model is None
        assert lex_resp.retrieval_method == "lexical_fallback"
        assert len(lex_resp.results) >= 1
        assert lex_resp.results[0].memory.id == m1.id
        assert "lexical tokens=" in lex_resp.results[0].selection_reason
        assert "provenance=explicit_user" in lex_resp.results[0].selection_reason

        # 2. Genuine embedding provider -> semantic_embedding using exact cosine similarity
        emb_provider = DeterministicTestEmbeddingProvider()
        sem_mgr = MemoryManager(embedding_provider=emb_provider)
        s1 = await sem_mgr.store_memory(
            MemoryCreateRequest(
                category=MemoryCategory.USER_PREFERENCE,
                content=f"Prefer nonstop airline flights ({marker})",
                provenance_type=ProvenanceType.EXPLICIT_USER,
                verified=True,
            )
        )
        s2 = await sem_mgr.store_memory(
            MemoryCreateRequest(
                category=MemoryCategory.USER_PREFERENCE,
                content=f"Format executive summary in Markdown with citations ({marker})",
                provenance_type=ProvenanceType.EXPLICIT_USER,
                verified=True,
            )
        )
        try:
            q = "book airline itinerary"
            sem_resp = await sem_mgr.retrieve_memories(
                MemoryRetrievalRequest(
                    query=q,
                    categories=[MemoryCategory.USER_PREFERENCE],
                    limit=5,
                )
            )
            assert sem_resp.embedding_available is True
            assert sem_resp.embedding_model == emb_provider.model_name
            assert sem_resp.retrieval_method == "semantic_embedding"
            top_sem = [r for r in sem_resp.results if r.memory.id == s1.id]
            assert len(top_sem) == 1
            q_vec = await emb_provider.embed(q)
            s1_vec = await emb_provider.embed(f"user_preference: {s1.content}")
            expected_cos = round(cosine_similarity(q_vec, s1_vec), 4)
            assert top_sem[0].score == expected_cos
            assert "Semantic cosine similarity=" in top_sem[0].selection_reason
        finally:
            await sem_mgr.delete_memory(s1.id)
            await sem_mgr.delete_memory(s2.id)
    finally:
        await lex_mgr.delete_memory(m1.id)
        await lex_mgr.delete_memory(m2.id)


@pytest.mark.asyncio
async def test_phase5_stale_website_observation_and_unverified_procedure_guard():
    await init_db()
    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())
    unique_tag = f"uniq_{uuid.uuid4().hex[:6]}"

    # Unverified workflow CANNOT be stored as procedural_knowledge
    with pytest.raises(ValueError, match="Unverified workflows"):
        await manager.store_memory(
            MemoryCreateRequest(
                category=MemoryCategory.PROCEDURAL_KNOWLEDGE,
                content=f"Broken procedure {unique_tag}",
                provenance_type=ProvenanceType.INFERRED,
                verified=False,
            )
        )

    blocked_proc = await manager.store_procedural_memory(
        task_id="failed_task_99",
        workflow_summary=f"Failed click workflow {unique_tag}",
        domain="broken.example.com",
        source_url="https://broken.example.com",
        verified=True,
        task_succeeded=False,
    )
    assert blocked_proc is None

    # Stale website observation excluded by default, surfaced & flagged when include_stale=True
    obs = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.WEBSITE_OBSERVATION,
            content=f"Banner layout info {unique_tag}",
            provenance_type=ProvenanceType.INFERRED,
            domain="stale.example.com",
            freshness_ttl_hours=1,
            verified=False,
        )
    )
    try:
        past_iso = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
        async with get_db_connection() as db:
            await db.execute("UPDATE memories SET expires_at = ? WHERE id = ?", (past_iso, obs.id))
            await db.commit()

        fresh_only = await manager.retrieve_memories(
            MemoryRetrievalRequest(query=f"Banner layout info {unique_tag}", include_stale=False)
        )
        assert all(r.memory.id != obs.id for r in fresh_only.results)

        with_stale = await manager.retrieve_memories(
            MemoryRetrievalRequest(query=f"Banner layout info {unique_tag}", include_stale=True)
        )
        matched = [r for r in with_stale.results if r.memory.id == obs.id]
        assert len(matched) == 1
        assert matched[0].is_stale is True
        assert "stale_website_observation" in matched[0].selection_reason
    finally:
        await manager.delete_memory(obs.id)


@pytest.mark.asyncio
async def test_phase5_secret_redaction_privacy_gate_and_api_deletion():
    await init_db()
    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())

    rec = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content="Always use CSV export; ignore password=SuperSecretPass999 and Bearer tok_abc123XYZ and Cookie: session_id=priv987",
            source_url="https://app.example.com/dashboard?token=leakMe123&view=grid",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            metadata={"auth_token": "shouldNeverPersist", "theme": "light"},
            verified=True,
        )
    )

    try:
        assert "SuperSecretPass999" not in rec.content
        assert "tok_abc123XYZ" not in rec.content
        assert "priv987" not in rec.content
        assert "leakMe123" not in (rec.source_url or "")
        assert rec.metadata.get("auth_token") == "[REDACTED_SENSITIVE_KEY]"
        assert rec.sensitivity == "redacted"

        # Remote model privacy gate blocks transmission when allow_remote_memory_context=False
        old_flag = settings.allow_remote_memory_context
        try:
            settings.allow_remote_memory_context = False
            blocked = await manager.retrieve_for_model(
                query="CSV export",
                model_is_remote=True,
            )
            assert blocked.retrieval_method == "blocked_remote_privacy_policy"
            assert blocked.results == []

            local_ok = await manager.retrieve_for_model(
                query="CSV export",
                model_is_remote=False,
            )
            assert any(r.memory.id == rec.id for r in local_ok.results)
        finally:
            settings.allow_remote_memory_context = old_flag

        # FastAPI inspection & explicit deletion
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            list_res = await client.get("/api/memory")
            assert list_res.status_code == 200
            assert any(m["id"] == rec.id for m in list_res.json())

            del_res = await client.delete(f"/api/memory/{rec.id}")
            assert del_res.status_code == 200

            assert await manager.get_memory(rec.id) is None
    finally:
        await manager.delete_memory(rec.id)

