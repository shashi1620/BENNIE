# Bennie Phase 5 — Persistent Memory Evaluation

**Evaluation Date:** 2026-11-11  
**Module Scope:** `backend/memory/memory_manager.py`, `backend/memory/sanitizer.py`, `backend/memory/embeddings.py`, `backend/schemas/memory.py`, `backend/database/schema.sql`, `backend/database/db.py`

---

## 1. Architecture & Requirements Coverage

| Requirement | Implementation | Verification Evidence |
|---|---|---|
| 5 Memory Categories (`user_preference`, `task_history`, `procedural_knowledge`, `failure_recovery`, `website_observation`) | `MemoryCategory` enum stored in `memories.memory_type` (`backend/schemas/memory.py`) | `test_phase5_categories_and_provenance` **PASSED** |
| Timestamps, provenance, confidence & source task references | `created_at`, `updated_at`, `provenance_type` (`explicit_user` / `inferred` / `verified_execution`), `confidence`, `source_task_id`, `source_url`, `domain` persisted in SQLite `memories` table | `test_phase5_categories_and_provenance` **PASSED** |
| Semantic ranking when embeddings available + lexical fallback when unavailable | `MemoryManager.retrieve_memories()` computes real cosine similarity via `cosine_similarity()` when an embedding provider is active and matching embeddings exist; falls back to `lexical_fallback` without inventing semantic scores | `test_phase5_lexical_fallback_vs_real_semantic_embeddings` **PASSED** (note: semantic embedding path verified using deterministic test `DeterministicTestEmbeddingProvider`; live `OllamaEmbeddingProvider` could not reach `127.0.0.1:11434` inside the network-restricted sandbox) |
| Selection reason & source returned on retrieval | `RetrievedMemory.selection_reason`, `score`, `retrieval_method`, and `memory.source_task_id` / `provenance_type` | `test_phase5_lexical_fallback_vs_real_semantic_embeddings`, `test_phase5_6_end_to_end_research_and_memory_lifecycle` **PASSED** |
| Freshness rules for `website_observation` | Default 72h TTL (`settings.website_memory_ttl_hours`), `expires_at` persistence, automatic `is_stale` evaluation; stale rows excluded when `include_stale=False` and explicitly tagged `stale_website_observation` when `include_stale=True` | `test_phase5_stale_website_observation_and_unverified_procedure_guard` **PASSED** |
| Unverified / failed workflow exclusion from `procedural_knowledge` | `MemoryManager.store_memory()` raises `ValueError` for `procedural_knowledge` with `verified=False`; `store_procedural_memory()` returns `None` if `not (verified and task_succeeded)`; failed `TaskRunner` runs store `failure_recovery` instead | `test_phase5_stale_website_observation_and_unverified_procedure_guard`, `test_phase5_6_failed_research_excludes_procedural_memory_and_records_failure` **PASSED** |
| Secret, token, cookie, and PII redaction | `MemorySanitizer.inspect_sensitive_data()` + `redact()` sanitize content, summary, URLs (`_sanitize_url`), and nested metadata (`_sanitize_metadata`) prior to DB insertion and embedding generation | `test_phase5_secret_redaction_privacy_gate_and_api_deletion` **PASSED** |
| No silent remote transmission of local memory | `MemoryManager.retrieve_for_model()` returns `blocked_remote_privacy_policy` (empty list) when `model_is_remote=True` and `settings.allow_remote_memory_context=False`; remote `OpenAIEmbeddingProvider` is similarly gated | `test_phase5_secret_redaction_privacy_gate_and_api_deletion` **PASSED** |
| Memory inspection & deletion (API + UI) | `GET /api/memory`, `POST /api/memory`, `POST /api/memory/retrieve`, `DELETE /api/memory/{id}`, `DELETE /api/memory`, plus `#view-memory` tab in `frontend/index.html` & `frontend/app.js` | `test_phase5_secret_redaction_privacy_gate_and_api_deletion` **PASSED** |

---

## 2. Observed Test Outcomes

All 4 dedicated unit/API tests in `backend/tests/test_phase5_memory.py` and both end-to-end integration tests in `backend/tests/test_phase5_6_integration.py` passed (`0` failures, `0` skipped) in the full `pytest` run (`30 passed in 34.69s`).

### Known Limitations & Honest Environment Notes
- **Live Embedding / LLM Providers:** No remote LLM or embedding API keys (`BENNIE_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`) were configured, and local Ollama (`127.0.0.1:11434`) was unreachable inside the sandbox (`operation not permitted`). Thus, live Ollama embedding inference was **not** executed; semantic cosine ranking was tested using `DeterministicTestEmbeddingProvider`, while default runtime behavior cleanly operates in transparent `lexical_fallback` mode.
- **Keyword/Lexical Limitation:** When embeddings are disabled, lexical fallback relies on alphanumeric token overlap and domain matching, so pure synonym retrieval requires enabling a local or configured embedding provider (`BENNIE_EMBEDDING_PROVIDER=ollama` / `openai`).

