# BENNIE 2.0 — Final System-Wide Stabilization Report

**Branch:** `recovery-parts-a-to-f`  
**Base Commit:** `fab49d84`  
**Runtime Target:** Apple MacBook Air M1 (8 GB RAM), local-first Ollama (`qwen2.5:3b`, `qwen2.5vl:3b`), FastAPI + Playwright + Vanilla JS on port `8024`.

---

## 1. Root-Cause Fixes Implemented

### 1.1 Chat / Work Mode Isolation & Markdown Rendering (`frontend/app.js`)
- **Mode Persistence:** Updated `setMode()` in `frontend/app.js` to persist the user's selected mode (`bennie_preferred_mode`) in `localStorage` so Chat Mode stays isolated across renders/reloads.
- **Markdown Tables & Code Blocks:** Upgraded `renderSafeMarkdown()` in `frontend/app.js` to parse GitHub-style Markdown tables into `<table class="rc-table">` and fenced code blocks into `<pre class="md-code">`, while preserving HTML escaping.

### 1.2 Conceptual Explanation Fast-Path (`backend/schemas/task.py`, `backend/orchestration/task_runner.py`, `frontend/app.js`)
- Added `objective_type = "conceptual_explanation"` in `backend/schemas/task.py` for conceptual questions (`"difference between"`, `"explain "`, `"what is "`, `"define"`, `"describe"`) that do not request web research, sources, courses, products, or click actions.
- Added `conceptual_explanation` handling in `backend/orchestration/task_runner.py` using `self.model_provider or get_routed_model_provider()` (`ModelRouter.chat`) with a `markdown` deliverable renderer in `frontend/app.js` (`d.type === "markdown"`).

### 1.3 Education & Learning Hardening (`backend/schemas/task.py`)
- Updated `validate_entity_record()` for `etype == "course"` to reject ALL-CAPS navigation headings (e.g., `"DISCOVER LEARNING RESOURCES"`) and navigation phrases.
- Enforced multi-word `course_subject` matching while excluding generic filler words (`programming`, `language`, `skills`) so valid courses for `"python programming"` match `"python"` without false rejections.

### 1.4 Research Subtopic Dynamic Sections & Subject Extraction (`backend/schemas/task.py`, `backend/orchestration/task_runner.py`)
- Extended `required_topics` extraction in `backend/schemas/task.py` to capture `"explain its ..."`, `"cover its ..."`, and `"discuss its ..."` clauses, and updated `subj_text` splitting so those trailing clauses are excluded from the extracted research subject.
- Replaced hardcoded Advantages/Disadvantages/Applications fallback buckets in `backend/orchestration/task_runner.py` with dynamic `subtopics`-driven classification (`det_sections` + `missing_subtopics`).

### 1.5 Atmosphere Weather Multi-City & 24h Trend Visualization (`backend/schemas/task.py`, `frontend/styles.css`)
- Fixed multi-city comparison parsing (`m_cmp_w` in `backend/schemas/task.py`) to split comma-separated city lists so 3+ cities (e.g., `Bengaluru, Ranchi and Delhi`) all resolve and render.
- Added `.atm-trend-svg { width: 100%; height: 72px; display: block; }` in `frontend/styles.css` for full-width 24-hour temperature sparklines.

### 1.6 Flight Round-Trip Discovery & Baggage Priority Honesty (`backend/research/serpapi_provider.py`, `backend/flights/flight_engine.py`, `backend/orchestration/task_runner.py`, `backend/schemas/task.py`, `frontend/app.js`)
- Added `departure_token` return-leg resolution (`return_leg`) for round-trip flights (`trip_type == 1`) in `SerpApiProvider.search_flights()`, preserved `trip_type` and `return_leg` in `backend/schemas/task.py`, verified `return_leg` completeness in `TaskRunner._final_verification()`, and rendered the return-leg row in `frontend/app.js`.
- Prevented `build_flight_deliverable()` in `backend/flights/flight_engine.py` from falling back to recommending the cheapest flight when the user's priority is `baggage`, `refundability`, or `fastest` and that attribute is unverified (`recommendation = None`).

### 1.7 Hotel Location Cleanup & Recommendation Consistency (`backend/research/serpapi_provider.py`, `backend/hotels/hotel_engine.py`)
- Cleaned property `location` in `SerpApiProvider.search_hotels()` using `neighborhood`/`address`/stripped destination so query strings like `"Jaipur hotels"` are never displayed as a property's location.
- Unified `cheapest_name` / `cheapest_price` with `best_h` in `backend/hotels/hotel_engine.py` so the Best Value pill and `Recommended:` summary always agree.

### 1.8 Aegis Post-Discovery Simulation Lifecycle (`backend/orchestration/task_runner.py`)
- Removed premature upfront `_wait_for_confirmation` timeouts on `shopping`, `travel_search`, and `hotel_search` before discovery runs, setting `requires_aegis_demo_approval = True` so discovery completes first and the user approves/rejects the simulated transaction (`SIM-...`) cleanly.

---

## 2. Verification Results

### 2.1 Syntax & Regression Suite (Run After Final Edit)
- `node --check frontend/app.js`: **PASSED** (exit code `0`).
- `python3 -m py_compile` on `backend/schemas/task.py`, `backend/research/serpapi_provider.py`, `backend/flights/flight_engine.py`, `backend/hotels/hotel_engine.py`, `backend/orchestration/task_runner.py`, `backend/tests/test_stabilization_regressions.py`, `backend/tests/test_hotel_domain.py`: **PASSED** (exit code `0`).
- `PYTHONPATH=. pytest backend/tests/test_serpapi_and_aegis.py backend/tests/test_stabilization_regressions.py backend/tests/test_education_domain.py backend/tests/test_hotel_domain.py -W ignore::DeprecationWarning -v`: **21 passed in 22.93s** (0 failures, 0 skipped).

### 2.2 Live Playwright Browser Acceptance (Port `8024`)
- **Search Credit Usage:** `exa_tavily` remained at `160` and `serpapi` remained at `12` across the stabilization acceptance run (within the 15-request phase cap).
- **Chat Mode Markdown Table & Isolation (`final_1_chat_md.png`):** Stayed in Chat Mode (`chat_mode_kept: true`), rendered 3-row Markdown table (`chat_has_table: true`) in `20.64s`.
- **Conceptual Explanation (`final_2_conceptual.png`):** `"Explain the difference between TCP and UDP and compare their use cases."` completed (`COMPLETED`, `Success`, `Checks: 1/1`) in `54.70s` after the final `ModelRouter.chat` fix.
- **3-City Weather Comparison (`final_3_weather3.png`):** `"Compare today's weather in Bengaluru, Ranchi and Delhi."` (`task_60c17103`) `COMPLETED` with all 3 cities and full-width 24h temperature SVG sparkline.
- **Research Subtopics (`final_4_research_cyber.png`):** `"Research the impact of Artificial Intelligence on cybersecurity. Explain its benefits, limitations, ethical challenges, applications and future scope."` (`task_041f0c0a`) `COMPLETED` with dynamic `Benefits`, `Limitations`, and `Ethical Challenges` sections across 6 verified sources.
- **Hotel + Aegis Simulation (`final_5_hotel_aegis.png`):** `"Find 3 hotels in Jaipur for January 15–17, 2027, for 2 guests under ₹3,500 per night"` (`task_256cef20`) `COMPLETED` with clean `Jaipur` locations, `Nahar Singh Haveli` recommendation, and `Simulated Confirmation (SIM-CD3A5AED)`.
