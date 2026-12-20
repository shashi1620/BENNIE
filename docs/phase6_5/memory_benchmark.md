# Bennie Phase 6.5 — Memory & Embedding Benchmark

**Benchmark Date:** 2026-11-11  
**Script:** `scripts/benchmark_phase6_5.py benchmarks`  
**Automated Suite:** `backend/tests/test_phase5_memory.py` + `backend/tests/test_phase6_5_reliability.py`

---

## 1. Real Embedding Provider Probe (Honest Status)

| Check | Target | Exact Observed Result |
|---|---|---|
| Host CLI check (`ollama list`) | Local Ollama installation | Listed `qwen2.5:3b` (`1.9 GB`, capabilities: `["completion", "tools"]`). |
| Live embedding probe (`OllamaEmbeddingProvider.check_availability()`) | `http://127.0.0.1:11434/api/embeddings` (`model: "qwen2.5:3b"`) | **Unavailable (`false`)** — server returned: `{"error":"This server does not support embeddings. Start it with --embeddings"}`. |
| API Keys (`OPENAI_*`, `GEMINI_*`, `BENNIE_API_KEY`) | Process environment | None set. |
| **Semantic Benchmark Status** | Real dense embeddings | **NOT RUN (`NOT_RUN_NO_EMBEDDING_SERVER`)** — Per reliability rules, deterministic test vectors were **not** substituted for a real-world embedding benchmark. |

### Fixes Verified from Audit
- Hardened [`OllamaEmbeddingProvider.check_availability()`](file://<repo-root>%202.0/backend/memory/embeddings.py#L43-L68) so it probes `/api/embeddings` instead of trusting `/api/tags` alone.
- Hardened [`MemoryManager.retrieve_memories()`](file://<repo-root>%202.0/backend/memory/memory_manager.py#L334-L500) so incompatible stored models or dimensions (`incompatible_vectors_skipped`) are never silently mixed with active model vectors (`test_phase6_5_incompatible_embedding_models_never_mixed` **PASSED**).

---

## 2. 30-Query / 32-Memory Evaluation (`lexical_fallback`)

- **Dataset Size:** 32 labeled memory items spanning all 5 categories (`user_preference`, `task_history`, `procedural_knowledge`, `failure_recovery`, `website_observation`).
- **Evaluation Queries:** 30 manually labeled queries (combining keyword queries and conceptual/paraphrased queries).
- **Retrieval Mode Tested:** `lexical_fallback` (`embedding_available: false`).

| Metric | Observed Score | Notes |
|---|---|---|
| **Precision@5** | `0.2533` | Upper bound across 5 slots when ground-truth relevant count averages `~1.37` per query is `~0.274` (and shared isolation benchmark tag matched non-target items when scores were positive). |
| **Recall@5** | `0.8944` | 29 of 30 queries retrieved at least one relevant target memory within Top-5. |
| **MRR@5** | `0.9667` | Relevant target memory ranked #1 on 29 of 30 queries. |
| **Zero-Hit Queries (Failure Case)** | `1 / 30` | `"airfare travel cost refund seating policy"` missed `"Prefer window seats and refundable fares..."` because `lexical_fallback` lacks morphological stemming (`refundable`/`refund`, `seats`/`seating`) and dense semantic embeddings (`airfare` vs `flights`). |

---

## 3. Memory Security & Remote Privacy Inspection

Executed in `test_phase6_5_security_patterns_nested_metadata_and_outbound_payload_isolation`:
- **Redacted & Verified Absent from Serialized Records:** JSON form passwords with spaces (`"password": "Space Pass Word 123"`), `PHPSESSID` & `JSESSIONID` cookies, `Bearer` tokens, AWS keys (`AKIA...`), JWTs (`eyJ...`), whitespace-fragmented keys, percent-encoded secrets (`token%3D...`), Base64-encoded secrets, URL userinfo credentials, sensitive URL query & fragment params (`?code=...#access_token=...`), and nested secrets inside lists of dicts in `metadata`.
- **Outbound Payload Inspection:** Captured serialized JSON sent by [`APIModelProvider.decide_next_action()`](file://<repo-root>%202.0/backend/models/provider.py#L156-L208). When `api_base="https://api.openai.com/v1"` (`is_remote() == True`) and `allow_remote_memory_context == False`, local memory strings were completely absent from `payload["messages"]`. When targeting local `http://127.0.0.1:11434/v1` (`is_remote() == False`), non-sensitive memory context was included locally.

