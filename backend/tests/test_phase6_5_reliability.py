import base64
import json
import uuid
from typing import Any, Dict, List

import httpx
import pytest

from backend.core.config import settings
from backend.database.db import get_db_connection, init_db
from backend.database.repository import TaskRepository
from backend.execution.browser import BrowserManager
from backend.memory.embeddings import BaseEmbeddingProvider, NullEmbeddingProvider, OllamaEmbeddingProvider
from backend.memory.memory_manager import MemoryManager
from backend.memory.sanitizer import MemorySanitizer
from backend.models.provider import APIModelProvider, BaseModelProvider, ModelDecision
from backend.orchestration.task_runner import TaskRunner
from backend.research.pipeline import ResearchPipeline
from backend.schemas.enums import ActionType, TaskStatus, TaskType
from backend.schemas.memory import MemoryCategory, MemoryCreateRequest, MemoryRetrievalRequest, ProvenanceType
from backend.schemas.research import (
    ClaimStatus,
    EvidenceSupportType,
    ResearchClaim,
    ResearchSource,
    ResearchSourceStatus,
    SourceExcerpt,
)


class _ModelV1Embedder(BaseEmbeddingProvider):
    model_name = "embed-model-v1-3d"

    def is_available(self) -> bool:
        return True

    async def embed(self, text: str):
        return [1.0, 0.2, 0.0]


class _ModelV2Embedder(BaseEmbeddingProvider):
    model_name = "embed-model-v2-4d"

    def is_available(self) -> bool:
        return True

    async def embed(self, text: str):
        return [1.0, 0.2, 0.0, 0.5]


@pytest.mark.asyncio
async def test_phase6_5_incompatible_embedding_models_never_mixed():
    await init_db()
    tag = uuid.uuid4().hex[:6]

    mgr_v1 = MemoryManager(embedding_provider=_ModelV1Embedder())
    rec_v1 = await mgr_v1.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=f"Prefer bullet summary output ({tag})",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            verified=True,
        )
    )

    mgr_v2 = MemoryManager(embedding_provider=_ModelV2Embedder())
    rec_v2 = await mgr_v2.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=f"Prefer concise executive summary ({tag})",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            verified=True,
        )
    )

    try:
        resp = await mgr_v2.retrieve_memories(
            MemoryRetrievalRequest(query=f"bullet summary {tag}", limit=10)
        )
        # v1 (3D) must NOT be mixed with v2 (4D) semantic similarity
        assert resp.incompatible_vectors_skipped >= 1
        assert resp.retrieval_method == "mixed_semantic_and_lexical_fallback"

        v1_match = next(r for r in resp.results if r.memory.id == rec_v1.id)
        v2_match = next(r for r in resp.results if r.memory.id == rec_v2.id)
        assert v1_match.retrieval_method == "lexical_fallback"
        assert "incompatible_vector_skipped" in v1_match.selection_reason
        assert v2_match.retrieval_method == "semantic_embedding"
    finally:
        await mgr_v1.delete_memory(rec_v1.id)
        await mgr_v1.delete_memory(rec_v2.id)


@pytest.mark.asyncio
async def test_phase6_5_security_patterns_nested_metadata_and_outbound_payload_isolation(monkeypatch):
    await init_db()
    manager = MemoryManager(embedding_provider=NullEmbeddingProvider())

    encoded_secret = base64.b64encode(b"password=HiddenBase64Pass99").decode("ascii")
    raw_content = (
        "Form submission details: {\"password\": \"Space Pass Word 123\"}, "
        "Header Cookie: PHPSESSID=sess_deadbeef99, "
        "Authorization: Bearer tok_live_secret_8899, "
        "AWS key AKIA1234567890ABCDEF, "
        "JWT eyJhbGciOiJIUzI1NiJ9.eyJ1c2VyIjoiYWRtaW4ifQ.sig_xyz999, "
        "Fragmented s k - l i v e - a b c d e f 1 2 3 4 5 6, "
        "Encoded %3D check token%3DurlEncodedSecret77, "
        f"Blob {encoded_secret}"
    )

    rec = await manager.store_memory(
        MemoryCreateRequest(
            category=MemoryCategory.USER_PREFERENCE,
            content=raw_content,
            source_url="https://admin:TopUserPass@portal.example.com/auth?code=oauthSecret11#access_token=fragSecret22",
            provenance_type=ProvenanceType.EXPLICIT_USER,
            metadata={
                "nested_list": [
                    {"headers": ["Cookie: JSESSIONID=nestedCookie33", "safe-header"]},
                    {"client_secret": "nestedSecret44", "display": "ok"},
                ],
                "safe_pref": "Use dark sidebar",
            },
            verified=True,
        )
    )

    try:
        # Assert every single secret variant was removed
        forbidden_substrings = [
            "Space Pass Word 123",
            "sess_deadbeef99",
            "tok_live_secret_8899",
            "AKIA1234567890ABCDEF",
            "eyJhbGciOiJIUzI1NiJ9",
            "urlEncodedSecret77",
            encoded_secret,
            "TopUserPass",
            "oauthSecret11",
            "fragSecret22",
            "nestedCookie33",
            "nestedSecret44",
        ]
        serialized = json.dumps(rec.model_dump())
        for secret in forbidden_substrings:
            assert secret not in serialized, f"Leaked secret substring: {secret}"
        assert rec.sensitivity == "redacted"
        assert rec.metadata["safe_pref"] == "Use dark sidebar"
        assert rec.metadata["nested_list"][1]["display"] == "ok"

        # Inspect ACTUAL outbound HTTP payload sent by APIModelProvider to a remote vs local endpoint
        captured_payloads: List[Dict[str, Any]] = []

        class _FakeAsyncClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, tb):
                return False

            async def post(self, url, headers=None, json=None):
                captured_payloads.append({"url": url, "json": json})
                return httpx.Response(
                    200,
                    request=httpx.Request("POST", url),
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": '{"action":"extract_text","reason":"inspect","expected_result":"text","is_task_complete":false}'
                                }
                            }
                        ]
                    },
                )

        monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)

        secret_local_memory = ["User preference: home address 742 Evergreen Terrace; Use Markdown"]
        old_flag = settings.allow_remote_memory_context
        try:
            settings.allow_remote_memory_context = False

            remote_provider = APIModelProvider(
                api_base="https://api.openai.com/v1",
                api_key="dummy",
                model_name="gpt-4o-mini",
            )
            await remote_provider.decide_next_action(
                goal="Summarize page",
                current_url="https://example.com",
                dom_summary="",
                history=[],
                step_index=1,
                memory_context=secret_local_memory,
            )
            remote_body = json.dumps(captured_payloads[-1]["json"])
            assert "742 Evergreen Terrace" not in remote_body
            assert "Relevant Local Memory" not in remote_body

            # Contrast with local provider (127.0.0.1): memory context IS allowed locally
            local_provider = APIModelProvider(
                api_base="http://127.0.0.1:11434/v1",
                api_key="",
                model_name="qwen2.5:3b",
            )
            await local_provider.decide_next_action(
                goal="Summarize page",
                current_url="https://example.com",
                dom_summary="",
                history=[],
                step_index=1,
                memory_context=secret_local_memory,
            )
            local_body = json.dumps(captured_payloads[-1]["json"])
            assert "742 Evergreen Terrace" in local_body
        finally:
            settings.allow_remote_memory_context = old_flag
    finally:
        await manager.delete_memory(rec.id)


def test_phase6_5_research_controlled_7_case_discrimination():
    pipeline = ResearchPipeline()
    task_id = "eval_7_cases"
    now_iso = "2026-11-11T17:00:00+00:00"

    sources = [
        ResearchSource(
            id="s_curr_1",
            task_id=task_id,
            url="https://specs-one.example.com/device",
            title="Specs One Official",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Widget Alpha includes a 5000mAh battery capacity.\n"
                "Widget Alpha weighs 180 grams.\n"
                "Widget Alpha features an OLED display panel.\n"
                "Widget Alpha supports Wi-Fi 7 wireless connectivity.\n"
                "Competitor Beta costs $99, whereas Widget Alpha costs $149."
            ),
            retrieved_at=now_iso,
        ),
        ResearchSource(
            id="s_curr_2",
            task_id=task_id,
            url="https://specs-two.example.com/review",
            title="Specs Two Lab Review",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Widget Alpha includes a 5000mAh battery capacity.\n"
                "Widget Alpha features an IPS LCD display panel.\n"
                "Contrary to rumors, Widget Alpha supports 90W turbo charging is false and disproved.\n"
                "Widget Alpha keyboard ergonomics and webcam quality were tested extensively."
            ),
            retrieved_at=now_iso,
        ),
        ResearchSource(
            id="s_outdated",
            task_id=task_id,
            url="https://archive.example.com/old",
            title="Archived 2020 Preview",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Published: 2020 Archived legacy spec sheet.\n"
                "Widget Alpha ships with Bluetooth 4.2 radio."
            ),
            retrieved_at=now_iso,
            is_outdated=True,
            outdated_reason="Published: 2020 Archived",
        ),
        ResearchSource(
            id="s_outdated_2",
            task_id=task_id,
            url="https://archive2.example.com/old2",
            title="Deprecated 2021 Spec",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt=(
                "Deprecated 2021 guide.\n"
                "Widget Alpha ships with Bluetooth 4.2 radio."
            ),
            retrieved_at=now_iso,
            is_outdated=True,
            outdated_reason="Deprecated 2021",
        ),
    ]

    candidate_claims = [
        # 1. Directly supported by >=2 current sources -> VERIFIED
        "Widget Alpha includes a 5000mAh battery capacity.",
        # 2. Partially supported (only 1 current source mentions it) -> PARTIALLY_SUPPORTED
        "Widget Alpha weighs 180 grams.",
        # 3. Unsupported claim -> UNVERIFIED
        "Widget Alpha has a dual titanium kickstand.",
        # 4. Contradictory exclusive attribute (OLED vs IPS LCD) -> CONTRADICTED
        "Widget Alpha features an OLED display panel.",
        # 5. Outdated-only sources -> MUST NOT be VERIFIED (downgraded to PARTIALLY_SUPPORTED)
        "Widget Alpha ships with Bluetooth 4.2 radio.",
        # 6. Misleading/contrast excerpt ($99 belongs to Competitor Beta) -> MUST NOT be VERIFIED/SUPPORTED
        "Widget Alpha costs $99.",
        # 7. Misleading/debunked rumor claim -> CONTRADICTED or UNVERIFIED (never VERIFIED/PARTIALLY_SUPPORTED)
        "Widget Alpha supports 90W turbo charging.",
        # 8. Same topic, unsupported detail -> UNVERIFIED
        "Widget Alpha webcam supports 8K 120fps studio tracking.",
    ]

    claims, contradictions = pipeline.extract_associate_and_verify(
        task_id=task_id,
        question="Widget Alpha specs",
        sources=sources,
        candidate_claims=candidate_claims,
    )
    by_text = {c.claim_text: c for c in claims}

    # Verify each of the 8 controlled cases honestly
    assert by_text[candidate_claims[0]].verification_status == ClaimStatus.VERIFIED
    assert by_text[candidate_claims[0]].support_type == EvidenceSupportType.DIRECT_EVIDENCE
    assert len(by_text[candidate_claims[0]].excerpts) >= 2

    assert by_text[candidate_claims[1]].verification_status == ClaimStatus.PARTIALLY_SUPPORTED
    assert by_text[candidate_claims[2]].verification_status == ClaimStatus.UNVERIFIED
    assert by_text[candidate_claims[3]].verification_status == ClaimStatus.CONTRADICTED
    assert any("oled" in ctr.description.lower() or "lcd" in ctr.description.lower() for ctr in contradictions)

    assert by_text[candidate_claims[4]].verification_status == ClaimStatus.PARTIALLY_SUPPORTED
    assert "outdated" in (by_text[candidate_claims[4]].verification_note or "").lower()

    assert by_text[candidate_claims[5]].verification_status == ClaimStatus.UNVERIFIED
    assert by_text[candidate_claims[6]].verification_status == ClaimStatus.CONTRADICTED
    assert by_text[candidate_claims[7]].verification_status == ClaimStatus.UNVERIFIED


@pytest.mark.asyncio
async def test_phase6_5_failure_handling_matrix(monkeypatch):
    await init_db()

    # 1. Unavailable embedding server (like server returning "This server does not support embeddings")
    class _UnsupportedEmbedClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url):
            return httpx.Response(
                200,
                request=httpx.Request("GET", url),
                json={"models": [{"name": "qwen2.5:3b"}]},
            )

        async def post(self, url, json=None):
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={"error": "This server does not support embeddings. Start it with `--embeddings`"},
            )

    monkeypatch.setattr(httpx, "AsyncClient", _UnsupportedEmbedClient)
    ollama_emb = OllamaEmbeddingProvider(base_url="http://127.0.0.1:11434", model_name="qwen2.5:3b")
    assert await ollama_emb.check_availability() is False
    assert await ollama_emb.embed("test") is None

    # 2. Malformed model JSON/schema responses trigger retry budget & honest FAILED status
    class _BrokenModelProvider(BaseModelProvider):
        def __init__(self):
            self.calls = 0

        async def decide_next_action(self, *args, **kwargs) -> ModelDecision:
            self.calls += 1
            return APIModelProvider._parse_decision_json("{not valid json")

    task_id = f"fail_malformed_{uuid.uuid4().hex[:6]}"
    await TaskRepository.create_task(task_id, "Test malformed model", "Test malformed", TaskType.ACTION)
    runner = TaskRunner(task_id=task_id, instruction="Test malformed model", target_url="about:blank")
    broken_model = _BrokenModelProvider()
    runner.model_provider = broken_model
    await runner.run()

    failed_task = await TaskRepository.get_task(task_id)
    assert failed_task is not None
    assert failed_task.status == TaskStatus.FAILED
    assert broken_model.calls == settings.max_retries_per_step
    assert "Malformed model JSON" in (failed_task.error_message or "")

    # 3. Invalid citation rejection
    pipeline = ResearchPipeline()
    bad_claim = ResearchClaim(
        id="clm_bad",
        task_id="t_cit",
        claim_text="Fabricated claim",
        support_type=EvidenceSupportType.DIRECT_EVIDENCE,
        verification_status=ClaimStatus.VERIFIED,
        supporting_source_ids=["src_fake"],
        excerpts=[
            SourceExcerpt(
                source_id="src_fake",
                url="https://never-retrieved.example.com",
                title="Fake",
                retrieved_at="2026-11-11T00:00:00Z",
                excerpt="Fake",
            )
        ],
        created_at="2026-11-11T00:00:00Z",
    )
    cit_errors = pipeline.validate_citations([], [bad_claim])
    assert len(cit_errors) == 1
    assert "never-retrieved.example.com" in cit_errors[0]

    # 4. Database error safety during TaskRunner failure reporting
    orig_update = TaskRepository.update_task_status
    emitted: List[str] = []

    async def broken_update(*args, **kwargs):
        raise RuntimeError("Simulated SQLite disk I/O error")

    task_id_db = f"fail_db_{uuid.uuid4().hex[:6]}"
    runner_db = TaskRunner(task_id=task_id_db, instruction="Test DB error", target_url="about:blank")

    async def capture_emit(evt, data):
        emitted.append(evt)

    runner_db.emit = capture_emit  # type: ignore[method-assign]
    monkeypatch.setattr(TaskRepository, "update_task_status", broken_update)
    await runner_db.run()
    monkeypatch.setattr(TaskRepository, "update_task_status", orig_update)
    assert "task.status_changed" in emitted

