# BENNIE — General-Purpose Shopping & E-Commerce Engine Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Baseline Commit:** `2336883706056b5f97746fd4e4a7594f870609b6`  
**Startup Command:** `BENNIE_EXHIBITION_MODE=true BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8011` (validated on isolated equivalent port `8024`)

---

## 1. Confirmed Architectural Root Causes

1. **Placeholder Wikipedia & MDN Citations on Shopping Tasks**:
   - `TaskRunner` (`backend/orchestration/task_runner.py:2658`) checked `if "research" in step.description.lower() or "evidence" in step.description.lower():` and invoked `self.evidence_pipeline.research()`, which returned hardcoded `https://en.wikipedia.org/` and `https://developer.mozilla.org/` mock citations and persisted them to SQLite `evidence`.
2. **Article Author & Budget-as-Price Contamination (`task_d7ba0314`)**:
   - `"Srushti, Author at DigitalVTech"` (`https://digitalvtech.com/author/admin/`) was accepted because `/author/` URLs and `"Author at ..."` titles were not filtered by `is_article_or_metadata_noise()` / `validate_entity_record()`.
   - `validate_entity_record()` extracted `"₹25,000"` from `"under ₹25,000"` in the article heading/snippet as the product's selling price.
3. **Missing Mandatory Shopping Attribute Enforcement (`task_c7d4c987`)**:
   - `build_intent_contract()` did not extract `product_subtype`, `color`, `fit`, `material`, `size`, or `excluded_brands`, allowing navy track pants and beige regular T-shirts to pass for `"3 black oversized T-shirts under ₹1,000"`.
4. **Search Cache Contamination & Exa/Tavily Routing**:
   - Unversioned cache keys in `SearchProviderManager` served stale entries across runs, explaining why earlier runs showed zero Exa calls on repeated queries.

---

## 2. Files Changed & Architecture Implemented

- **`backend/orchestration/task_runner.py`**:
  - Disabled mock `self.evidence_pipeline.research()` for `shopping` tasks and whenever real `discovered_items` are present.
  - Preserved `discover_and_extract` routing, `85.0s` bounded execution deadline, Stage A→B editorial-lead-to-product search enrichment, and `cortex_metadata` persistence.
- **`backend/schemas/task.py`**:
  - **Universal Shopping Intent Contract (`build_intent_contract`)**: dynamically extracts `subjects` (arbitrary categories), `product_subtype`, `color` (English + Hindi aliases), `fit`, `material`, `size`, `excluded_brands`, `mandatory_attributes`, `max_budget`, `currency`, `market`.
  - **Identity & Author Validation**: rejects `/author/`, `/authors/`, `/profile/`, `/user/` URLs, `"Author at ..."`, `", Author"`, raw URLs, `.pdf` files, and sale/roundup headlines.
  - **Price vs. Budget Separation**: strips `"under/below/within/starting at/save ... ₹..."` and `"ke andar/tak"` phrases before extracting actual product selling prices.
  - **Universal Semantic Constraint Validator**: enforces `product_subtype`, `color`, `fit`, `material`, `excluded_brands`, and electronics off-category rejection.
  - **Evidence Isolation (`build_structured_result`)**: strips any placeholder `en.wikipedia.org` / `developer.mozilla.org` `citation` items from shopping `sources`.
- **`backend/research/search_providers.py`**:
  - Versioned cache keys (`v2::<prefer_provider>::<query>::<count>`) and filtered `/author/`, `/authors/`, `/profile/`, `/user/` from candidate ranking.
- **`backend/tests/test_shopping_domain.py`**:
  - Added `test_shopping_universal_attributes_author_budget_and_evidence_isolation`.

---

## 3. Controlled Regression Results

- `.venv/bin/python -m pytest backend/tests/test_shopping_domain.py backend/tests/test_education_domain.py -W ignore::DeprecationWarning -v`:
  - **`backend/tests/test_shopping_domain.py`**: **7/7 passed** (all assertions passing after final edit).
  - **`backend/tests/test_education_domain.py`**: **3/3 passed** (Education behavior preserved).

---

## 4. Live Frontend Acceptance Results (`port 8024`, Guest Session, Exhibition + Direct Execution)

| Test | Prompt | Status | Duration | Verified Behavior & Evidence | Screenshot |
|---|---|---|---|---|---|
| A (Headphones) | Find me 3 good wireless headphones under ₹5,000 available in India. Compare them and recommend the best one. | **Failed** | 59.50s | `0/3` verified; **zero Wikipedia/MDN sources**, editorial headlines cleanly rejected instead of fake `Success` | `recon_a_headphones.png` |
| B (Clothing) | Find me 3 black oversized T-shirts under ₹1,000 available in India. | **Partial** | 33.64s | `1/3` verified (`Men Pack of 3 Drop Shoulder Oversized Black White and Grey Casual T-Shirts`, `₹999`, Meesho); regular-fit & wrong-subtype items cleanly rejected; **zero Wikipedia/MDN sources** | `recon_b_tshirts.png` |
| C (Smartphones) | Find me 3 good smartphones under ₹25,000 with excellent battery life and camera quality. | **Failed** | 46.34s | `0/3` verified; **rejected `"Srushti, Author at DigitalVTech"`**, **rejected `"under ₹25,000"` budget-as-price**, **zero Wikipedia/MDN sources** | `recon_c_smartphones.png` |
| D (Generalization: Material) | Find 3 stainless steel water bottles under ₹1,000 in India. | **Success** | 29.54s | **3/3 verified stainless steel bottles** (`₹674`, `₹678`, `₹766`); plastic bottles cleanly rejected for `Missing required material (stainless steel)`; **zero Wikipedia/MDN sources** | `recon_d_bottles.png` |

### Search API Usage (`task-4268`)
- **Before:** `requests_today: 87` (`exa_requests_today: 35`, `tavily_requests_today: 53`, `cache_hits: 88`)
- **After:** `requests_today: 102` (`exa_requests_today: 39`, `tavily_requests_today: 64`, `cache_hits: 88`)
- **Delta:** `+4` Exa, `+11` Tavily (`+15` total, within the `<= 25` budget). Exa was actively invoked as primary on all 4 tasks, with Tavily as quality-driven fallback.

---

## 5. Remaining Limitations & Exact Run Command

- **Remaining Limitations**:
  - When live search providers return predominantly editorial buying guides whose individual model names lack direct retailer `₹` prices in Stage B snippets (Tests A & C), the engine now honestly fails (`0/3`) or returns a verified subset (`Partial 1/3` on Test B) rather than fabricating or relaxing constraints.
- **Exact Run Command**:
  ```bash
  BENNIE_EXHIBITION_MODE=true BENNIE_ALLOW_DIRECT_EXECUTION=true .venv/bin/uvicorn backend.main:app --host 127.0.0.1 --port 8011
  ```
