# Bennie Phase 6.5 — Real-World Reliability Report

**Validation Date:** 2026-11-11  
**Verdict:** Bennie's persistent memory isolation, secret redaction, 9-stage research verification pipeline, failure handling, and full-stack Web/WebSocket UI are **reliable and honestly behaved** under realistic tests; **semantic embeddings remain unavailable** on the current host server (`qwen2.5:3b` only), and **autonomous multi-step loop completion with `qwen2.5:3b` is latency-bound (~18s/step) and incomplete for mid-loop `NAVIGATE` actions**.

---

## 1. Evidence Separation Summary

1. **Automated Fixture Tests:** `34 passed in 35.17s` (`python3 -m pytest backend/tests/ -v`), plus `node --check frontend/app.js` (exit code `0`).
2. **Real-Provider Tests:** `APIModelProvider` verified live against local Ollama `qwen2.5:3b` (`http://127.0.0.1:11434/v1/chat/completions`). `OllamaEmbeddingProvider` probed live against `http://127.0.0.1:11434/api/embeddings` and honestly detected `This server does not support embeddings`, remaining in `lexical_fallback`.
3. **Real-Website Tests:**
   - Public multi-source Research (`https://www.python.org/about/` + `https://docs.python.org/3/whatsnew/3.13.html`) **COMPLETED** (`2/2` sources, `11` clickable citations).
   - Unfamiliar public website task (`https://quotes.toscrape.com/` with `qwen2.5:3b`) executed **5 real steps** and extracted **1 real quote citation**, but hit the `90s` harness timeout at `93.15s` in `OBSERVING`.
4. **Live UI Verification:** Full Playwright walkthrough against `uvicorn` on `http://127.0.0.1:8011` verified Home, Memory CRUD, Research Workspace, Browser Takeover/Return, Task Workspace, and Cancellation (`5` PNG screenshots in `docs/phase6_5/screenshots/`).

See detailed metrics in:
- [memory_benchmark.md](file://<repo-root>%202.0/docs/phase6_5/memory_benchmark.md)
- [research_benchmark.md](file://<repo-root>%202.0/docs/phase6_5/research_benchmark.md)
- [real_world_test_results.md](file://<repo-root>%202.0/docs/phase6_5/real_world_test_results.md)

---

## 2. Hardening Fixes Implemented During Phase 6.5

1. **Honest Embedding Capability Probe ([embeddings.py](file://<repo-root>%202.0/backend/memory/embeddings.py)):** Updated `OllamaEmbeddingProvider.check_availability()` to actually probe `/api/embeddings` rather than assuming tag presence implies embedding support.
2. **Strict Embedding Model/Dimension Isolation ([memory_manager.py](file://<repo-root>%202.0/backend/memory/memory_manager.py)):** Skipped mismatched stored model vectors (`incompatible_vectors_skipped`) cleanly instead of silently mixing incompatible dimensions.
3. **Expanded Secret & Nested Metadata Redaction ([sanitizer.py](file://<repo-root>%202.0/backend/memory/sanitizer.py), [memory_manager.py](file://<repo-root>%202.0/backend/memory/memory_manager.py)):** Added JSON-quoted password redaction, JWT/AWS/Stripe/cookie patterns, URL-encoded & Base64 credential detection, URL userinfo/fragment stripping, recursive list-of-dict metadata redaction, and remote outbound JSON payload filtering in `APIModelProvider`.
4. **Outdated, Misleading, & Exclusive-Term Research Verification ([pipeline.py](file://<repo-root>%202.0/backend/research/pipeline.py)):** Added outdated source markers (`2020/2021/Archived/Deprecated`), rumor/contrast clause exclusions, numeric unit-category consistency guards, and exclusive term conflict checks (`OLED` vs `IPS LCD`).
5. **Malformed Model Output & DB Error Safety ([provider.py](file://<repo-root>%202.0/backend/models/provider.py), [task_runner.py](file://<repo-root>%202.0/backend/orchestration/task_runner.py)):** Added model retry-budget consumption on malformed JSON/schema errors, `None`-default field coercion for 3B models (`qwen2.5:3b`), and guarded error-state DB updates.

---

## 3. Remaining Observed Limitations

1. **No Live Dense Embedding Model:** No dedicated embedding model (e.g., `nomic-embed-text`) is running on `127.0.0.1:11434`. Lexical fallback achieves `0.8944` Recall@5 / `0.9667` MRR@5 on keyword queries, but fails pure synonym queries (`airfare` vs `flights`).
2. **3B Model Speed & Mid-Loop `NAVIGATE` Gap:** `qwen2.5:3b` takes ~15–20s per decision and once proposed `ActionType.NAVIGATE` mid-loop, which `TaskRunner.run()` currently skips without calling `BrowserPrimitives.navigate()`.
3. **Lexical Inference False Positive on Rare Shared Nouns:** `1 / 15` controlled research claims (`"anechoic chamber review rated battery as modular"`) was over-classified as `PARTIALLY_SUPPORTED` (`INFERENCE`) instead of `UNVERIFIED` (`Research Benchmark Accuracy = 93.33%`).
4. **Minor UI Cosmetic Note:** When reloading historical tasks in `viewTaskDetails()`, `#browserUrlDisplay` still displays `"Initializing..."` instead of the last step's URL.

