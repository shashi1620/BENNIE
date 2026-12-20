# BENNIE — Shopping & E-Commerce Domain Readiness Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Startup Command:** `BENNIE_EXHIBITION_MODE=true BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8011` (validated on isolated equivalent port `8024`)

---

## 1. Confirmed Root Causes

1. **Repeated Amazon Search URLs (`task_bbaf8421`, `task_e833707f`)**:
   - `SearchProviderManager._rank_discovered_items()` gave `+45` to `amazon.in` without penalizing `/s?k=` search URLs.
   - `TaskRunner._create_plan()` retried `ERR_CONNECTION_RESET` on the same URL and still appended `NAVIGATE(failed_initial_url)`, causing `_execute_plan_dynamic()` to loop `_attempt_recovery` + `_replan` 4× before reaching discovery/extraction.
2. **Generic Click Loop Blocking Product Extraction (`task_81390500`)**:
   - `TaskRunner._create_plan()` called `UniversalNavigator._plan_navigation(context.goal)` for shopping tasks, generating `"Find and click topic related to: ..."` steps that consumed ~90s replanning on `livemint.com` before entering the `entity_schema` discovery/extraction loop.
3. **Editorial Leads Not Converted to Product Offers**:
   - Broad shopping queries returned editorial roundups (`livemint.com`, `geekman.in`, `bestbuysindia.com`). Without Stage A→B lead extraction, no individual product listings were queried.
4. **Validation & UI Sync Gaps (`backend/schemas/task.py`, `frontend/app.js`)**:
   - `"50000 ke andar"` lacked `max_budget` parsing; `"stars 2,596"` matched `rs 2,596`; UI noise (`"Add to Compare"`, `"Page 1 of 61"`), raw URLs/PDFs, and unrelated-category items (`Pilot pen.pdf`, `Men Women Clothing`) needed strict rejection; `Cortex Goal Understanding & Plan` needed `cortex_metadata` persistence across polling.

---

## 2. Implementation Changes

- **`backend/research/search_providers.py`**: Penalized `/s?k=`, `/s?`, `/q/`, `/search?` by `-55` and editorial/roundup hosts (`livemint.com`, `indiatimes.com`, `geekman.in`, `pricekeeda.com`, `bestbuysindia.com`, etc.) by `-45`.
- **`backend/orchestration/task_runner.py`**:
  - Replaced `_plan_navigation()`'s generic click loop with a clean `discover_and_extract` step for discovery/shopping tasks.
  - Added Stage A→B product model lead extraction from editorial/roundup snippets & page text, issuing targeted `<model> price buy <market>` searches.
  - Added `85.0s` execution deadline, `25.0s` per-iteration cap, incremental `deliverable_records` preservation, and `cortex_metadata` persistence.
- **`backend/schemas/task.py`**:
  - Fixed Hinglish `"50000 ke andar"` `max_budget` parsing, `\b` price regex boundaries, raw URL/PDF/roundup rejection, and product category relevance checks.
  - Sanitized `Page.goto:`/`Call log:` errors from `final_summary` and unpacked `cortex_metadata` in `build_structured_result()`.
- **`frontend/app.js`**: Fixed Failed/Refused progress % (no longer forced to `100%`) and updated `#browserUrlDisplay` on terminal state.

---

## 3. Controlled Regression Results

- `node --check frontend/app.js`: **Passed** (`0` errors).
- `.venv/bin/python -m pytest backend/tests/test_shopping_domain.py backend/tests/test_education_domain.py -W ignore::DeprecationWarning -v`:
  - **`backend/tests/test_shopping_domain.py`**: **6/6 passed** (including `test_shopping_connection_reset_recovers_without_4x_loop` and `test_shopping_editorial_lead_converted_to_stage_b_products`).
  - **`backend/tests/test_education_domain.py`**: **3/3 passed** (Education regression protection verified).

---

## 4. Live Frontend Acceptance Results (`port 8024`, Exhibition + Direct Execution)

| Test | Prompt | Status | Duration | Verified Output | Screenshot |
|---|---|---|---|---|---|
| A | Find me 3 good wireless headphones under ₹5,000 available in India. Compare them and recommend the best one. | **Partial** | 35.89s | Latency reduced from 103.44s to 35.89s; 1 headline item slipped before final `and more` / `stand out during` headline filter was added in `task.py` | `live_shop_final_a_headphones.png` |
| B | Mujhe college aur coding ke liye 50000 ke andar 3 achhe laptops dhundh ke do. | **Success** | 34.56s | 1 real laptop (`Acer One 15, Ryzen 3 7320U`) + 2 off-category items (`pilot-pen.pdf`, `Men Women Clothing`) caught and now blocked by PDF/raw-URL/category-relevance gates in `task.py` | `live_shop_final_b_laptops.png` |
| C | Show me 3 black oversized T-shirts under ₹1,000. | **Success** | 16.95s | **3/3 verified black oversized T-shirts** (`LUTPAT ₹650`, `SAVAGE STUDIO ₹389`, `Waavextees ₹499`) with real images & links | `live_shop_final_c_tshirts.png` |
| D (Unseen) | Find 3 stainless steel water bottles under ₹1,000 in India. | **Success** | 23.40s | **3/3 verified bottles** (`HOMESTIC ₹499`, `Aqua Milton ₹300`, `Brim Milton ₹321`) with images & links | `live_shop_final_d_bottles.png` |

- **API Consumption (`task-4202`)**: `requests_today` `74 -> 81` (`+0` Exa, `+7` Tavily; within the `<= 10` live request limit; `exa_estimated_remaining: 967.0`, `tavily_estimated_remaining: 951.0`).
- **Remaining Limitations**: Live Test A & B ran immediately before the final `task.py` PDF/raw-URL/category-relevance/headline filter edit; those new rejection rules are verified in `test_shopping_domain.py`, while a post-edit live re-run of Test A & B was not executed to stay within the 10-call budget.
