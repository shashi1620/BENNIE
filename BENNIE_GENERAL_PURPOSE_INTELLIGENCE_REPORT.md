# BENNIE — General-Purpose Intelligence & Human-in-the-Loop Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Base Commit:** `2b13a90d`  
**Runtime Port:** `8024`  

---

## 1. Architecture Changes Implemented

### 1.1 Cortex Universal Intent Intelligence (`backend/schemas/task.py`)
- **Typo & Hinglish Normalization (`_normalize_nl_typos`):** Normalizes common spelling variants (`weathr`, `fligt`/`fligts`, `hotl`, `budjet`, `chepest`, `cours`, `bengluru`, `hydrabad`, `mumbay`, `delhii`, `laptopp`, `smartfone`) while preserving URLs verbatim.
- **Cross-Domain Decomposition (`sub_objectives`, `is_cross_domain`):** Splits multi-objective instructions across distinct domains (e.g., Weather + Flights, Hotels + Weather) into independent `sub_objectives` and sets `expected_deliverable = "mixed_domain"`.
- **Follow-Up & Clarification Detection:** Detects Recall follow-up intents (`remove_expensive`, `compare_indices`, `explain_hindi`, `same_spec_alternatives`, `change_destination`) and essential missing parameters (`needs_clarification`, `clarification_question`) for ambiguous commands (`"Find flights"`, `"Check weather"`, `"Find hotels"`).
- **Count & Constraint Robustness:** Fixed `m_cnt` to handle star-rating modifiers (`"2 4-star hotels"`) and preserved `assumptions` and `dependencies` in the intent contract.

### 1.2 Capability Registry (`backend/tools/registry.py`)
- Added `select_capabilities_for_contract(contract)` to map intent contracts to minimal cost-aware capabilities (`clarification`, `persistent_memory`, `local_reasoning`, `structured_data_open_meteo`, `structured_data_serpapi`, `search_discovery`, `browser_dom_extraction`, `visual_grounding`, `aegis_human_review`, `result_synthesis`).

### 1.3 Nexus Adaptive Execution & Recall Follow-Ups (`backend/orchestration/task_runner.py`, `frontend/app.js`)
- Added instant 1-step `clarify_intent` planning in `_create_plan()` and fast-path clarification / Recall follow-up resolution (`remove_expensive`, `compare_indices`, `explain_hindi` via `TaskRepository` + `ModelRouter.chat`) in `_execute_plan()`.
- Added `mixed_domain` deliverable rendering in `frontend/app.js` (`_renderDeliverableBlock`).

### 1.4 Real Aegis Human-in-the-Loop (`backend/aegis/review_manager.py`, `backend/api/routes.py`, `frontend/app.js`)
- Created `AegisReviewManager` implementing explicit lifecycle states (`DISCOVERED`, `VALIDATED`, `PREPARED`, `AWAITING_AUTHORIZED_USER`, `HANDED_OFF`, `CANCELLED`, `EXPIRED`, `OUTCOME_UNVERIFIED`) with:
  - SHA-256 `action_hash` binding to `task_id`, `user_id`, `category`, `entity_identity`, `official_url`, and `observed_price`.
  - Automatic invalidation (`EXPIRED` / `STALE_PRICE_CHANGED`) when observed price changes or TTL expires.
  - Explicit rejection of local/internal URLs, unverified/generic entities, and forbidden secret fields (`card_number`, `cvv`, `otp`, `password`, `pin`).
  - Zero fabricated order confirmations or booking references (`HANDED_OFF` sets `outcome = "OUTCOME_UNVERIFIED"`).
- Exposed `/api/aegis/review/prepare`, `/api/aegis/review/task/{task_id}`, and `/api/aegis/review/{review_id}/decide` in `backend/api/routes.py`, and wired `renderAegisActionPrepCard()` in `frontend/app.js` to persist and decide via these endpoints.

---

## 2. Modified & Added Files
- `backend/aegis/review_manager.py` (new)
- `backend/api/routes.py`
- `backend/schemas/task.py`
- `backend/tools/registry.py`
- `backend/orchestration/task_runner.py`
- `frontend/app.js`
- `backend/tests/test_aegis_hil.py` (new)
- `backend/tests/test_generalization_60.py` (new)

---

## 3. Verification Results

### 3.1 Syntax & Automated Suites (Run After Final Edit)
- `node --check frontend/app.js`: **PASSED** (`0` errors).
- `python3 -m py_compile` on all modified Python files: **PASSED** (`0` errors).
- `PYTHONPATH=. pytest backend/tests/test_aegis_hil.py backend/tests/test_generalization_60.py backend/tests/test_unfamiliar_acceptance.py backend/tests/test_stabilization_regressions.py backend/tests/test_serpapi_and_aegis.py -W ignore::DeprecationWarning -v`: **82 passed, 0 failed** in `0.68s`:
  - `test_aegis_hil.py`: **2/2 passed** (all 8 HIL states, hash tampering, price-change invalidation, secret rejection, local-URL rejection, cancel, expire, cross-user 403).
  - `test_generalization_60.py`: **61/61 passed** (60 varied held-out tasks across Shopping, Education, Research, Comparison, Conceptual, Weather, Flights, Hotels, Cross-domain, Follow-ups, Clarifications, Hinglish, typos + impossible exclusion test).
  - `test_unfamiliar_acceptance.py`: **6/6 passed**.
  - `test_stabilization_regressions.py`: **10/10 passed**.
  - `test_serpapi_and_aegis.py`: **3/3 passed**.

### 3.2 Live Playwright Verification (Port `8024`)
- `HIL_CARD_OK: True` — `renderAegisActionPrepCard()` rendered `"Continue to Official Site"` with zero `"SIM-"` fabricated confirmation IDs and `JS_ERRORS: []`.
- **Provider Usage:** Exa/Tavily `requests_today` went from `174` → `175` (**+1**, cap: 15); SerpAPI `monthly_used` remained `16` (**+0**, cap: 5).

---

## 4. Unresolved Limitations
- `TaskRunner.run()` still initializes Playwright before `_create_plan()`, so cold browser startup (~12–15s) precedes `clarify_intent` in live UI runs.
- Live end-to-end execution of all 60 generalization tasks was evaluated via the controlled offline suite (`test_generalization_60.py`) rather than 60 live paid API runs to preserve exhibition credits.

---

## 5. Server Startup Command
```bash
python3 -m uvicorn backend.main:app --host 127.0.0.1 --port 8024
```
