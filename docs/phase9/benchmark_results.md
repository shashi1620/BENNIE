# Bennie Phase 9 — Benchmark & Evaluation Results

All results below were directly observed from `python3 -m pytest backend/tests/ -v` and `python3 scripts/evaluate_phase9.py`.

---

## 1. Automated Regression Suite
- **Command:** `python3 -m pytest backend/tests/ -v`
- **Result:** **`59 passed, 1 warning in 43.74s`** (0 failures, 0 skipped)
- **Coverage areas:** Core browser primitives, multi-tab/dropdown/modal/scroll/download/takeover, closed-loop task execution, goal integrity & recovery, memory categories/redaction/compatibility, research verification & contradictions, model routing & circuit breaker, scheduler restart/DST/leases/pause/emergency stop, extension handover sanitization, visual coordinate grounding, download traversal, research ownership, and rate limiting.

---

## 2. Browser Task Evaluation (20 Tasks: 18 Fixture + 2 Live Real Websites)

| Metric | Observed Value |
| --- | --- |
| Total Tasks | **20** (18 deterministic `file://` + 2 live websites with `qwen2.5:3b`) |
| `COMPLETED` | **15** (`75.0%`) |
| `PARTIALLY_COMPLETED` | **4** (`20.0%`) — 2 search/extract goal-mismatch checks, 2 `<select>` label-timeout runs |
| `FAILED` | **1** (`5.0%`) — intentional unreachable domain (`nonexistent-invalid-domain-bennie-test.invalid`) |
| Average Duration | **8919.45 ms** |
| Median Duration | **769.50 ms** |
| Average Observation Latency | **19.70 ms** |
| Average Execution Latency | **2647.12 ms** |

### Live Real-Website Runs (`ModelRouter(auto)` + `Ollama(qwen2.5:3b)`)
1. **`p9_live_quotes_qwen_1cb1f`** (`https://quotes.toscrape.com/`): **`COMPLETED`** in `37678.63 ms` (`goal_satisfaction = SATISFIED`, `evidence_validity = VALID`).
2. **`p9_live_books_travel_qwen_b540d`** (`https://books.toscrape.com/` Travel category): **`COMPLETED`** in `74854.20 ms` (`goal_satisfaction = SATISFIED`, `evidence_validity = VALID`, `category_matched = true`, 2 book titles & prices captured).

---

## 3. Model Routing Evaluation (54 Leak-Free Held-Out Cases, `0` Train Overlaps)

| Provider | Schema Valid | Invalid Action Rate | Action Accuracy | Target Grounding Accuracy | Avg Latency (ms) | P95 Latency (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| `LocalHeuristicProvider` | 1.0000 | 0.0000 | **1.0000 (54/54)** | **0.9722 (35/36)** | **0.02** | **0.03** |
| `Ollama(qwen2.5:3b)` | 1.0000 | 0.0000 | 0.7407 (40/54) | 0.9459 (35/37) | 7513.30 | 8498.57 |
| `ModelRouter(auto)` | 1.0000 | 0.0000 | 0.7222 (39/54) | 0.9459 (35/37) | 5841.35 | 9097.04 |

**Routing Insight:** `LocalHeuristicProvider` achieves 100% action accuracy at 0.02 ms on structured DOM patterns (search-fill-submit, direct link matching, finish-after-extract), whereas `qwen2.5:3b` still over-predicts `extract_text` or `click` on `fin_*` and `fill_*` cases (~5.8–7.5 s/call). Retaining deterministic heuristic fallback alongside `ModelRouter(auto)` is essential for both speed and reliability on 8 GB M1 hardware.

---

## 4. Research Verification & Memory Retrieval
- **Research Claims (`99` claims across multi-source fixtures):** `33` `VERIFIED`, `22` `PARTIALLY_SUPPORTED`, `44` `CONTRADICTED`, `0` `UNVERIFIED`; `3` contradictions detected in primary report across `2` sources.
- **Memory Retrieval (`30` queries across 5 categories):**
  - `semantic_embeddings_available`: `false` (Ollama `nomic-embed-text` not pulled in local Ollama instance; fell back cleanly to `lexical_fallback`)
  - `recall@5`: **`1.0000`** (`30/30`)
  - `precision@5`: **`0.2000`** (1 expected target per 5-item window)

