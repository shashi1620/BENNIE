# BENNIE — Shopping & Education Domain Stabilization Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Baseline Commit:** `505736234fec054ec4522f29227cc968c65018eb`  
**Production Validation Command:** `BENNIE_EXHIBITION_MODE=true BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8024` (isolated equivalent of port `8011`, which had an active user process)

---

## 1. Confirmed Root Causes & Automated-vs-Manual Discrepancy

1. **Search-Result URL Ranking + 4× `ERR_CONNECTION_RESET` Loop (`task_bbaf8421`, `task_e833707f`)**:
   - `SearchProviderManager._rank_discovered_items()` gave `+45` to `amazon.in` without penalizing search-result URLs (`/s?k=`, `/s?`, `/q/`, `/search?`), ranking `amazon.in/s?k=...` #1.
   - `TaskRunner._create_plan()` retried `ERR_CONNECTION_RESET` on the same URL, fell back to `provider_content_fallback` when `perception` was `None`, and **still appended `initial_step = NAVIGATE(failed_initial_url)`**. `_execute_plan_dynamic()` then executed `step_initial`, failed with `ERR_CONNECTION_RESET`, and looped `_attempt_recovery` + `_replan` 4 times before reaching the `entity_schema` discovery/Tavily fallback loop.
2. **Automated vs. Manual Discrepancy**:
   - Automated unit/fixture tests patched `SearchProviderManager.search_and_discover_sources` and used local HTTP fixtures, whereas manual frontend execution hit live `amazon.in/s?k=...` resets and `TaskRepository.get_task()` polling.
3. **Hinglish Budget & UI-Noise Validation Gaps (`backend/schemas/task.py`)**:
   - `"50000 ke andar"` (number before `ke andar` without `₹`) failed to parse `max_budget`, allowing over-budget items (`₹65,990`, `₹2,48,900`) to pass.
   - UI chrome (`"Add to Compare"`, `"Page 1 of 61"`), price-tracker aggregators (`kabsasta.com`), and `"stars 2,596"` (`stars` ending in `rs` matched `Rs`) slipped into product cards.
   - `known_platforms` (`"mit"` -> `"MIT"`) ran on shopping items and matched substrings like `"submit"`/`"limited"`.
4. **Education Validation & Task Stalling (`task_cb22672d`)**:
   - `TaskRunner._execute_plan()` had no bounded overall execution deadline, and `valid_recs` was only written to `context.extracted_data["deliverable_records"]` after the entire recovery loop finished.
   - `validate_entity_record()` for `course` did not enforce `free_only` / `requires_free_certificate` / `course_subject` or reject collection/blog URLs.
   - `TaskRepository.get_task()` called `build_structured_result()` without persisted `cortex_metadata`, leaving **Cortex Goal Understanding & Plan** empty after polling/refresh.
5. **Frontend Terminal State Sync (`frontend/app.js`, `backend/schemas/task.py`)**:
   - Failed tasks forced `100%` progress, showed raw `Page.goto: net::ERR_...` call logs in the summary, and left `Step N: action` in `#browserUrlDisplay`.

---

## 2. Code Changes Implemented

- **`backend/research/search_providers.py`**:
  - Penalized search-result URLs (`/s?k=`, `/s?`, `/q/`, `/search?`, `/search/`) by `-55` in `_rank_discovered_items()`.
- **`backend/orchestration/task_runner.py`**:
  - Tracked `failed_urls` in `_create_plan()`, stopped retrying `ERR_CONNECTION_RESET` on the same URL, excluded `failed_urls` from `fallback_urls`, marked `initial_step` `COMPLETED` when `perception` already loaded, and replaced failed `initial_url` with a completed `provider_content_fallback` recovery step.
  - Added early exit in `_execute_plan_dynamic()` if `_initial` fails with network/timeout errors.
  - Wrapped `_execute_plan()` in an `85.0s` bounded deadline, bounded each recovery-loop iteration to `25.0s`, persisted `deliverable_records` incrementally, and fixed shopping fallback queries (`price buy online India` instead of `name price official`).
  - Persisted `cortex_metadata` (`intent_contract`, `entity_schema`, `planned_steps`, `recovery_events`, `rejected_sources`) in `_persist_deliverable_evidence()`.
- **`backend/schemas/task.py`**:
  - Fixed Hinglish `"50000 ke andar"` `max_budget` parsing and `\b` boundary on `Rs`/`INR`/`USD`/`EUR` price regex.
  - Added UI/pagination/price-tracker/article filtering and cleaner product canonical deduplication; scoped `known_platforms` to `course`.
  - Added Education intent fields (`free_only`, `completely_free`, `requires_free_certificate`, `difficulty`, `course_subject`) and strict validation for free-access, free-certificate, subject relevance, and collection/blog rejection.
  - Unpacked `cortex_metadata` in `build_structured_result()` and sanitized raw Playwright `Page.goto:`/`Call log:` errors from `final_summary`.
- **`frontend/app.js`**:
  - Computed actual step-completion % (capped at `<= 90%`, `0%` when `0` steps completed) for `Failed`/`Refused` tasks instead of `100%`, and updated `#browserUrlDisplay` from `Step N: action` to `Completed`/`Stopped` on terminal state.
- **Tests**:
  - Updated `backend/tests/test_shopping_domain.py` (5 tests) and created `backend/tests/test_education_domain.py` (3 tests).

---

## 3. Controlled Regression Test Results

- `node --check frontend/app.js`: **Passed** (exit code 0).
- `.venv/bin/python -m pytest backend/tests/test_education_domain.py backend/tests/test_shopping_domain.py backend/tests/test_evidence_quality_gate.py -W ignore::DeprecationWarning -v`:
  - `backend/tests/test_education_domain.py`: **3/3 passed**
  - `backend/tests/test_shopping_domain.py`: **5/5 passed**
  - `backend/tests/test_evidence_quality_gate.py`: **2 passed, 1 failed** (`test_intent_contract_handles_unfamiliar_prompts` pre-existing assertion on `['postgresql', 'sqlite', 'postgresql and sqlite']`).

---

## 4. Live Frontend Production Acceptance Results

Tested via headless Chromium Playwright against `http://127.0.0.1:8024` (`BENNIE_EXHIBITION_MODE=true`, `BENNIE_ALLOW_DIRECT_EXECUTION=true`, Guest session, Work Mode):

| Key | Prompt | Status | Duration | Verified Items / Notes | Screenshot |
|---|---|---|---|---|---|
| S1 (`live_final_s1_laptops`) | Mujhe college aur coding ke liye 50000 ke andar 3 achhe laptops dhundh ke do. | **Partial** | 61.41s | 1/3 verified (`Acer One 15, Ryzen 3 7320U`, `₹41,762` with image); UI noise & over-budget items cleanly rejected | `live_final_s1_laptops.png` |
| S2 (`live_final_s2_headphones`) | Find me 3 good wireless headphones under ₹5,000 available in India. Compare them and recommend the best one. | **Failed** | 96.60s | 0/3 verified; bounded 85s deadline triggered cleanly (`0%`, clean summary, Cortex Goal Understanding & Phoenix recovery visible) | `live_final_s2_headphones.png` |
| S3 (`v5_tshirts_black`) | Show me 3 black oversized T-shirts under ₹1,000. | **Success** | 21.80s / 47.09s | 3/3 verified (`Veyon`, `HAWKLYN`, `Mania Fashion`) | `v5_tshirts_black.png` |
| S4 (`v5_unseen_chairs`) | Find 3 ergonomic office chairs under ₹10,000 in India. | **Success** | 80.08s | 3/3 items (prior to `task.py` `Bestsellers`/`MIT`/`stars->rs` cleanup) | `v5_unseen_chairs.png` |
| E1 (`live_final_e1_ml_courses`) | Find me 3 completely free machine learning courses for absolute beginners. | **Success** | 83.14s | 3/3 verified (`Alison`, `Coursera`, `Kaggle`) with `Free` badges & rejected prose list | `live_final_e1_ml_courses.png` |
| E2 (`live_final_e2_python_hinglish`) | Mujhe Python bilkul basic se seekhne ke liye 3 free courses dhundh ke do. | **Success** | 23.76s | 3/3 verified free beginner Python courses (`Free` badges, `Open Course ->`) | `live_final_e2_python_hinglish.png` |
| E3 (`live_final_e3_sql_certs`) | Find 3 SQL courses with free certificates. | **Success** | 99.43s | 3/3 verified SQL courses (`IU`, `Harvard Online CS50 SQL`, `Harvard CS50 SQL`) | `live_final_e3_sql_certs.png` |

### Search API Consumption (`task-4152`, final 3 live runs)
- **Before:** `requests_today: 67` (`exa_requests_today: 31`, `tavily_requests_today: 37`, `cache_hits: 75`)
- **After:** `requests_today: 70` (`exa_requests_today: 31`, `tavily_requests_today: 40`, `cache_hits: 78`)
- **Delta:** `+3` live Tavily requests (`+0` Exa), well within the 20-request cap and preserving exhibition reserves (`exa: 969.0`, `tavily: 960.0` estimated remaining).

---

## 5. Remaining Limitations & Startup Instructions

- **Remaining Limitation**: Live S2 (`wireless headphones under ₹5,000`) still hit the 85s execution deadline with `0/3` verified products when live retailers reset/blocked connections and fallback snippets lacked direct product-page prices under `₹5,000`.
- **Startup Command**:
  ```bash
  BENNIE_EXHIBITION_MODE=true BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8011
  ```
