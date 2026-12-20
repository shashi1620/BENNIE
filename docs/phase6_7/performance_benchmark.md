# Bennie Phase 6.7 — Model Latency & Performance Benchmark

**Validation Date:** 2026-11-12  
**Live Model Provider:** Local Ollama `qwen2.5:3b` (`http://127.0.0.1:11434/v1/chat/completions`, `max_tokens=180`)  
**Target Website (Apples-to-Apples):** `https://quotes.toscrape.com/` (`"Inspect https://quotes.toscrape.com/ and extract visible quotes from the page."`)

---

## 1. Before vs After Stage-by-Stage Measurements (`https://quotes.toscrape.com/`)

| Metric | BEFORE (Phase 6.5 Baseline, `before_bench_108f13`) | AFTER (Phase 6.7 Hardened, `after_bench_303e93`) | Change |
|---|---:|---:|---|
| **Final Status** | `OBSERVING` (**Timed out at 65s**) | **`COMPLETED`** (`timed_out: false`) | Closed loop succeeded |
| **Steps Executed** | `3` (`navigate, click, click`) | **`4`** (`navigate, extract_text, extract_text, finish`) | Verified completion |
| **Evidence Captured** | `0` items | **`2`** verified quote citations | Grounded evidence persisted |
| **Total Task Duration** | `65,004.7 ms` (aborted) | **`58,650.7 ms`** (complete) | Finished inside budget |
| **Model Inference Total** | `52,592.9 ms` (`3` calls; `17,531 ms/call`) | `53,430.2 ms` (`3` calls; `17,810 ms/call`) | Bottlenecked by local 3B CPU decode |
| **Navigation Time** | `2,885.8 ms` | **`1,652.3 ms`** | `-42.7%` |
| **Observation Extraction** | `118.0 ms` (`39.3 ms/step`) | **`41.1 ms`** across 4 steps (`10.3 ms/step`) | **`-73.8%` per step** |
| **Observation Reuses** | `0` (not implemented) | **`2`** (`DOMExtractor.get_dom_fingerprint`) | Skipped redundant full scans |
| **Action Execution (`extract_text`)** | `30,161.0 ms` (in intermediate failed selector run `after_bench_4cd464`) | **`77.8 ms`** (with `3s` selector timeout + body fallback) | **`-99.7%` (`387x` faster)** |
| **Verification Engine** | `1.7 ms` (never skipped) | **`3.2 ms`** (all steps verified) | Zero skipped checks |

*(Note: Grounding latency remained `< 1 ms` (`0.5 ms` before vs `0.8 ms` after).)*

---

## 2. Performance Hardening Changes Implemented

1. **Compact Prioritized DOM Context ([dom_extractor.py](file://<repo-root>%202.0/backend/perception/dom_extractor.py)):** Ranked form controls (`input`, `textarea`, `select`, `button`) ahead of link lists, shortened noisy attributes cleanly, and capped serialized DOM context (`max_elements=45`, `max_chars=1600`) passed into [`APIModelProvider.decide_next_action()`](file://<repo-root>%202.0/backend/models/provider.py#L155-L234) (`dom_summary[:1400]`, `max_tokens=180`).
2. **State-Aware Observation Reuse ([dom_extractor.py](file://<repo-root>%202.0/backend/perception/dom_extractor.py), [task_runner.py](file://<repo-root>%202.0/backend/orchestration/task_runner.py)):** Added lightweight [`DOMExtractor.get_dom_fingerprint()`](file://<repo-root>%202.0/backend/perception/dom_extractor.py#L58-L70) so non-mutating steps (`extract_text`, `screenshot`, `wait_for_element`) reuse cached interactive element snapshots when URL and DOM fingerprint are unchanged.
3. **Visible Page Text Injection & Progress Hints ([provider.py](file://<repo-root>%202.0/backend/models/provider.py)):** Passed `page_text_snippet` and `"Status Hint"` indicating when evidence was already extracted on the active URL so small local models stop blindly clicking links or repeating `extract_text`.
4. **Fast Optional Selector Fallback ([primitives.py](file://<repo-root>%202.0/backend/execution/primitives.py#L266-L277)):** Bounded selector `inner_text` calls (`timeout=3000ms`) and fell back to `body` extraction in [`_exec_extract_text()`](file://<repo-root>%202.0/backend/orchestration/task_runner.py#L265-L289), eliminating 30-second timeouts when models pass an empty/invalid `target_id` to `extract_text`.

---

## 3. Honest Second-Website Multi-Hop Benchmark (`https://books.toscrape.com/`)

- **Task (`books_bench_8d39db`):** `"Open https://books.toscrape.com/ navigate into the Travel category or first book listing and extract book titles and prices."`
- **Observed Result:** **Timed out of `140s` harness cap** while in `OBSERVING` after **7 steps** (`navigate, click, click, extract_text, extract_text, extract_text, click`) and capturing **3 verified evidence items** (`observation_reuses: 3`).
- **Stage Breakdown:** `model_inference_ms: 113,721.5 ms` (`6` calls averaging `18,953.6 ms/call`), `navigation_ms: 12,944.4 ms`, `execution_ms: 1,622.6 ms`, `observation_ms: 193.0 ms`, `verification_ms: 1.7 ms`.
- **Root Bottleneck Identified:** Host CPU inference with `qwen2.5:3b` still requires **~18–23 seconds per LLM turn**; tasks requiring >=6 multi-page turns reliably exceed 2 minutes regardless of DOM/observation optimizations (`observation_ms` + `execution_ms` + `verification_ms` combined are `< 2%` of total runtime).

