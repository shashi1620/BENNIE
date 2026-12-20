# Bennie Phases 7 & 8 — Model Optimization, Routing, Automations & Advanced Grounding Report

**Date:** 2026-11-12  
**Preserved Baseline:** Phases 0–6.7 implementation, reports, DB history (`books_bench_8d39db` preserved as an unresolved Phase 6.7 timeout in `OBSERVING`), brand assets, and UI light theme remain intact.

---

## 1. Phase 6.7 Timeout Trace & Rerun (`https://books.toscrape.com/`)

1. **Recorded Unresolved Phase 6.7 Failure (`books_bench_8d39db`):**
   - Preserved untouched in `data/database/bennie.db` (`status = OBSERVING`) and logged in Section 5 of [execution_reliability.md](file://<repo-root>%202.0/docs/phase6_7/execution_reliability.md#L74-L108).
   - **Root Cause Breakdown:** Local `qwen2.5:3b` CPU inference consumed `113,721.5 ms` (`81.2%` of `140s`, `~18.95s/call`), amplified by `5` wasted turns (`~96s`) where `DOMExtractor.format_dom_summary()` crowded out links with `20` identical `'Add to basket'` buttons, `page_text[:650]` contained only `<aside>` category links, and `TaskRunner`'s pre-mutation duplicate signature + `>= 2` threshold executed `extract_text` three times without terminating.
2. **Targeted General-Purpose Remediation & Rerun (`books_rerun_da1804` with real `qwen2.5:3b`):**
   - [`DOMExtractor.format_dom_summary`](file://<repo-root>%202.0/backend/perception/dom_extractor.py#L81-L157) caps repeated button labels at `2` and promotes goal-keyword-matching links.
   - [`BrowserPrimitives.extract_text`](file://<repo-root>%202.0/backend/execution/primitives.py#L280-L330) extracts semantic `<main>` / non-nav content first.
   - [`TaskRunner.run`](file://<repo-root>%202.0/backend/orchestration/task_runner.py#L793-L832) compares post-mutation executed signatures on DOM fingerprints at `duplicate_counter >= 1` and logs element labels + `url_changed` in `history`.
   - [`APIModelProvider._parse_decision_json`](file://<repo-root>%202.0/backend/models/provider.py#L136-L162) preserves strict required schema on interactive actions while defaulting missing `reason`/`expected_result` on valid `finish` outputs.
   - **Observed Rerun (`books_rerun_da1804`):** **`COMPLETED`** in **`96,671.06 ms`** (`5` steps: `navigate`, `click`, `click`, `extract_text`, `finish`; `4` `qwen2.5:3b` calls averaging `20.2s`; `1` verified evidence citation). Honestly noted: on step 3, `qwen2.5:3b` entered `Classics` (`classics_6/index.html`) rather than `Travel` and extracted real Classics book titles and `£` prices (`The Secret Garden £15.08`, `The Metamorphosis £28.58`).

---

## 2. Phase 7 — Model Optimization & Evidence-Gated Training Readiness

- **Hardware Profile ([hardware.py](file://<repo-root>%202.0/backend/optimization/hardware.py)):** Apple M1, `8` CPUs, `8.0 GB` unified RAM, `0` local ML training libraries (`torch`/`peft`/`mlx_lm` not installed), Ollama active with `qwen2.5:3b` (`3.1B`, `Q4_K_M`, `1.8 GB`).
- **Trajectory Curation & Leak-Free Splits ([collector.py](file://<repo-root>%202.0/training/datasets/collector.py), [pipeline.py](file://<repo-root>%202.0/training/preprocessing/pipeline.py)):**
  - Extracted **`387`** raw SQLite trajectory steps -> removed **`298`** duplicates -> **`89`** deduplicated schema-valid (`100%`) examples written to `training/datasets/bennie_v1/` with strict task-ID-grouped splits (`train: 51`, `val: 17`, `test: 21`, zero task overlap) and secret/credential scrubbing (`MemorySanitizer.redact`).
- **Held-Out Candidate Evaluation ([evaluator.py](file://<repo-root>%202.0/training/evaluation/evaluator.py), `scripts/evaluate_phase7_and_8.py`):**
  - **`ollama_qwen2.5_3b_primary` (`qwen2.5:3b`):** Schema validity **`100%` (`6/6`)**, Action accuracy **`50.0%` (`3/6`)**, Target grounding **`75.0%` (`3/4`)**, Avg latency **`8,963.61 ms`**, RSS `53.19 MB`.
  - **`local_heuristic_fallback` (`LocalHeuristicProvider`):** Schema validity **`100%` (`6/6`)**, Action accuracy **`66.67%` (`4/6`)**, Avg latency **`0.03 ms`**.
- **Fine-Tuning Gate Decision (`OptimizationDecision`):**
  - `should_finetune_locally = False`, `should_consider_remote_lora = False`.
  - Justification: `89 < 100` minimum verified examples and host `8.0 GB` Apple M1 (`< 16 GB` minimum, no local training stack) make unverified local LoRA unsafe and premature. Reference config template saved at [lora_qwen25_3b.json](file://<repo-root>%202.0/training/configs/lora_qwen25_3b.json) without fabricated training claims. Both `qwen2.5:3b` and `LocalHeuristicProvider` remain active via `ModelRouter`.

---

## 3. Phase 8 — Automation, Notifications, Routing, Visual Grounding & Extension Bridge

- **Capability & Health Model Router ([router.py](file://<repo-root>%202.0/backend/models/router.py)):** Supports `auto`, `primary_only`, and `fallback_only` policies, circuit-breaker failover after consecutive primary errors, and live API/Settings configuration (`/api/providers/routing`, `/api/optimization/status`).
- **Scheduled, Conditional & Safe Recurring Workflows ([conditions.py](file://<repo-root>%202.0/backend/automations/conditions.py), [repository.py](file://<repo-root>%202.0/backend/automations/repository.py), [scheduler.py](file://<repo-root>%202.0/backend/automations/scheduler.py)):**
  - Persistent SQLite `automations`, `automation_runs`, and `notifications` tables + FastAPI `lifespan` scheduler (`15s` loop).
  - Evaluates `always`, `text_contains`, `text_not_contains`, `changed_from_previous`, `number_below`, and `number_above` conditions.
  - Enforces re-entrancy locks, `cooldown_seconds`, `max_runs`, and blocks unattended `HIGH`-risk instructions unless explicitly authorized (`allow_high_risk=True`).
- **Hybrid Visual Bounding-Box Grounding ([grounder.py](file://<repo-root>%202.0/backend/grounding/grounder.py), [dom_extractor.py](file://<repo-root>%202.0/backend/perception/dom_extractor.py)):** Captures `DOMElement.bbox` viewport coordinates, cross-checks text labels, and provides [`BrowserPrimitives.click_coordinates`](file://<repo-root>%202.0/backend/execution/primitives.py#L132-L143) mouse fallback.
- **Optional Companion Extension Bridge ([manifest.json](file://<repo-root>%202.0/extension/manifest.json), [popup.js](file://<repo-root>%202.0/extension/popup.js)):** Manifest V3 opt-in local bridge sending active tab URLs through URL-validated `/api/extension/handover`.
- **Desktop UI Wiring ([index.html](file://<repo-root>%202.0/frontend/index.html), [app.js](file://<repo-root>%202.0/frontend/app.js)):** Working **Automations** view, top-bar **Notifications** popover, and **Settings -> Model Routing & Optimization** panel.

