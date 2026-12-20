# Bennie Phase 8.5 — Goal Integrity Report

## 1. Root Cause of `books_rerun_da1804` False Completion
In Phase 7–8 validation, task `books_rerun_da1804` ("Navigate to https://books.toscrape.com, open the Travel category, and extract two book titles and prices.") clicked into **Classics** instead of **Travel** and extracted *The Secret Garden* and *The Metamorphosis*, yet was finalized as `COMPLETED` because `VerificationEngine` only checked generic action completion and non-empty evidence rather than semantic alignment with the immutable user goal.

Both historical records remain preserved untouched in `data/database/bennie.db`:
- `books_bench_8d39db`: `status = OBSERVING`, `evidence_count = 3`
- `books_rerun_da1804`: `status = COMPLETED`, `evidence_count = 1`

## 2. Implemented Goal-Aware Verification & Recovery
- **`backend/verification/goal_integrity.py`** (`GoalIntegrityEvaluator`, `GoalEvaluation`):
  - Preserves the original user instruction as an immutable `original_instruction`.
  - Separates three distinct dimensions:
    1. `action_success` (`bool`)
    2. `evidence_validity` (`VALID | INSUFFICIENT | OFF_TOPIC`)
    3. `goal_satisfaction` (`SATISFIED | PARTIAL | MISMATCHED | UNSATISFIED`)
  - Evaluates host match, requested category/topic vs active URL slugs and headings (guarding against sidebar link false positives), requested attributes (e.g., prices, counts), required steps, and objective drift in proposed summaries.
  - Emits actionable `recovery_hint` strings on mismatch or missing requirements.
- **`backend/verification/engine.py`** (`VerificationEngine.evaluate_goal`):
  - Exposes goal-integrity evaluation to `TaskRunner`.
- **`backend/orchestration/task_runner.py`** (`TaskRunner.run`):
  - Intercepts `ActionType.FINISH` with `VerificationEngine.evaluate_goal(...)`.
  - On `MISMATCHED` or `UNSATISFIED`, preserves already-captured evidence, logs a `goal_recovery` step, emits `RECOVERING` status, and injects the `recovery_hint` into `history` (up to `max_goal_recoveries = 2`).
  - Never marks an unrecovered mismatch as `COMPLETED`; finalizes as `PARTIALLY_COMPLETED` (when evidence exists) or `FAILED`.
- **`backend/planning/planner.py`** (`TaskAnalyst.analyze_instruction`):
  - Strips trailing sentence punctuation (`.,;:!?)`) when extracting inline URLs so natural-language instructions like `Navigate to https://books.toscrape.com, open...` resolve to `https://books.toscrape.com` instead of `https://books.toscrape.com,`.

## 3. Verification Results

### 3.1 Automated Tests (`backend/tests/test_phase8_5_goal_integrity.py`)
- `test_goal_integrity_unit_travel_vs_classics_trap`: **PASSED**
- `test_task_runner_recovers_from_wrong_category_and_never_marks_unrecovered_complete`: **PASSED**
  - Confirmed recovery path detects Classics mismatch, preserves Classics evidence, recovers to Travel, and completes (`COMPLETED`).
  - Confirmed stubborn wrong-category provider is blocked from `COMPLETED` and finalized as `PARTIALLY_COMPLETED` with `goal_satisfaction == "MISMATCHED"`.

### 3.2 Live Real-Browser + `qwen2.5:3b` Regression Run (`books_p85_278cfc`)
Executed via `scripts/evaluate_phase8_5.py` against `https://books.toscrape.com/` with `ModelRouter(policy="auto", primary=APIModelProvider("qwen2.5:3b"), fallback=LocalHeuristicProvider())`:
- **Status:** `PARTIALLY_COMPLETED` (NOT falsely marked `COMPLETED`)
- **Goal Evaluation:**
  - `action_success`: `true`
  - `evidence_validity`: `OFF_TOPIC`
  - `goal_satisfaction`: `MISMATCHED` (`satisfied: false`)
  - `target_host_matched`: `true`, `category_matched`: `false`, `attributes_matched`: `true`, `steps_matched`: `false`, `objective_preserved`: `false`
  - **Mismatches recorded:**
    - `Category/topic mismatch: requested ['travel'], but current page is 'Classics' (slugs=['classics']).`
    - `Objective drift detected: proposed summary claims 'classics' results instead of requested ['travel'].`
- **Execution Trace & Latency:**
  - 7 steps (`navigate` -> `click` -> `extract_text` -> `goal_recovery` [FAILED] -> `extract_text` -> `goal_recovery` [FAILED] -> `extract_text`)
  - 3 preserved evidence items on `https://books.toscrape.com/catalogue/category/books/classics_6/index.html`
  - `model_calls`: `7`, `model_inference_ms`: `150308.27` ms, `total_duration_ms`: `158681.27` ms, `observation_reuses`: `3`

## 4. Honest Assessment
The goal integrity gate successfully prevented the exact `books_rerun_da1804` false-completion bug under live `qwen2.5:3b` inference. At the same time, live `qwen2.5:3b` itself still failed to navigate from Classics back to Travel despite two recovery hints within `max_steps_per_task = 10`, demonstrating that while the safety/honesty gate works reliably, `qwen2.5:3b` multi-step recovery accuracy remains a model capability limitation.

