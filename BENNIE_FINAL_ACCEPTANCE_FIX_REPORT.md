# BENNIE — Final Acceptance Fix Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Base Commit:** `50aa9c63`  
**Server Port:** `8024`  

---

## 1. Confirmed Root Causes
1. **Shopping (`backend/schemas/task.py`, `backend/execution/universal_navigator.py`, `backend/api/routes.py`):**
   - `validate_entity_record()` did not reject feature-description-only titles (`"Ergonomic Design, Silent Clicks..."`, `"Easy to Connect with..."`), retailer directory/browse-node URLs (`/b?`, `/pr?`, `/c/`, `/gp/bestsellers`), or wired-for-wireless mismatches (`intent_contract.get("goal")` was checked instead of `intent_contract.get("original_request")`).
   - `universal_navigator.py` picked the first `<img>` in a card, allowing Top Seller/Best Seller promotional badges to be captured as product images.
   - `/api/aegis/demo/prepare` did not reject unverified/generic entities.
2. **Education (`backend/schemas/task.py`, `backend/orchestration/task_runner.py`):**
   - Multi-word course subjects (`"SQL and Database Management"`) required exact singular token matches (`database` != `databases`), rejecting Harvard CS50 SQL and Oracle Dev Gym.
   - `_enrich_from_entity_page()` did not extract `syllabus` or `prerequisites` from JSON-LD `Course` data, and `rejected_sources` was not deduplicated against final accepted `deliverable_records`.
3. **Research (`backend/orchestration/task_runner.py`):**
   - Deterministic subtopic fallback lacked mutual positive/negative guards, semantic bullet deduplication, navigation/cookie noise filtering, and `future opportunities` keywords, and did not record `missing_subtopics` into `incomplete_objectives` or generate comparison tables when requested outside `obj_type == "comparison"`.
4. **Weather (`backend/orchestration/task_runner.py`, `frontend/app.js`, `frontend/styles.css`):**
   - Multi-city weather fetched cities sequentially instead of concurrently.
   - `frontend/app.js` initialized the Time Machine slider at `0` (midnight) instead of the location's current hour, lacked interactive city-switching tabs, omitted a city label on the 7-day forecast, and did not set `preserveAspectRatio="none"` on the 24h SVG.
5. **Flight (`backend/schemas/task.py`):**
   - `travel_params` route regex did not stop before relative time expressions (`"next month"`, `"next week"`, `"tomorrow"`), causing `"San Francisco to Tokyo next month"` to capture `"Tokyo next month"` and fall back to `"Flexible"`.
6. **Hotel (`backend/schemas/task.py`):**
   - `budget_scope` checked `"total stay"` across the entire prompt string, so `"under ₹3,500 per night. Compare per-night price, total stay price"` was misclassified as `"total"`.
   - Hostel dorm-bed listings were not rejected for multi-guest (`guests >= 2`) hotel requests.

---

## 2. Files Modified
- `backend/schemas/task.py`
- `backend/execution/universal_navigator.py`
- `backend/orchestration/task_runner.py`
- `backend/api/routes.py`
- `frontend/app.js`
- `frontend/styles.css`
- `backend/tests/test_stabilization_regressions.py`
- `backend/tests/test_flight_domain.py`

---

## 3. Fixes Implemented (Before vs. After)
- **Shopping:** Before, feature-only titles, directory URLs (`/b?`, `/pr?`), wired mice for wireless queries, and Top Seller badge images could pass validation and enter simulated checkout. After, all four are rejected in `validate_entity_record()` and `universal_navigator.py`, and `/api/aegis/demo/prepare` rejects unverified/generic items.
- **Education:** Before, `"SQL and Database Management"` rejected `"CS50's Introduction to Databases with SQL"` and `"Databases for Developers: Foundations"` due to strict singular token matching. After, plural/stem matching and `"A and B"` topic handling accept valid courses, JSON-LD `syllabus`/`prerequisites` are enriched, and accepted URLs are removed from `rejected_sources`.
- **Research:** Before, positive/negative claims could cross-contaminate sections and duplicate sentences appeared. After, mutual pos/neg guards, 65% token-overlap deduplication, cookie/nav noise filtering, requested comparison-table generation, and `incomplete_objectives` tracking for missing subtopics are enforced.
- **Weather:** Before, 3-city weather took ~52.67s sequentially, defaulted to `00:00`, and had no city switcher or 7-day city label. After, `asyncio.gather` fetches cities concurrently (`33.91s`), Time Machine defaults to the location's current hour (`22:00 (Now)`), interactive city tabs switch hero/Time Machine/24h/7-day views with zero extra API calls, and the 7-day forecast shows the active city name.
- **Flight:** Before, `"San Francisco to Tokyo next month"` produced `destination: "Tokyo next month"` and `Date: Flexible`. After, relative dates (`tomorrow`, `today`, `next week`, `next month`, `this weekend`) are stripped from `destination` and resolved to `YYYY-MM-DD` with `date_window_label`.
- **Hotel:** Before, `"under ₹3,500 per night. Compare per-night price, total stay price"` parsed `budget_scope = "total"`, and dorm beds could pass for 2+ guests. After, explicit `per night` budget patterns take precedence over comparison-column mentions, and dorm beds are rejected for `guests >= 2`.
- **Chat & Dashboard CSS:** Added `.rc-table` borders/padding/zebra striping, `.chat-markdown` paragraph/heading spacing, `.atm-city-tabs`, `.atm-now-btn`, and `.atm-cmp-head strong` truncation.

---

## 4. Controlled Test Results
- `node --check frontend/app.js`: **PASSED** (exit code `0`).
- `python3 -m py_compile` on all modified Python files: **PASSED** (exit code `0`).
- `PYTHONPATH=. pytest backend/tests/test_serpapi_and_aegis.py backend/tests/test_stabilization_regressions.py backend/tests/test_education_domain.py backend/tests/test_hotel_domain.py backend/tests/test_weather_domain.py backend/tests/test_flight_domain.py -W ignore::DeprecationWarning -v`: **27 passed, 0 failed** in `111.61s`.
- Post-final-regex-tweak check (`test_stabilization_regressions.py`): **10 passed, 0 failed** in `0.18s`.

---

## 5. Actual Frontend Acceptance Results (Port `8024`)
- **Weather (`accept_weather.png`):** `"Compare today's weather in Bengaluru, Ranchi and Delhi."` — `COMPLETED` in `33.91s`; Time Machine defaulted to `2026-12-18 • 22:00 (Now)`, clicking `Ranchi` tab switched hero, comparison highlight, and `7-Day Forecast • Ranchi, Jharkhand, India` cleanly with zero extra API requests.
- **Education (`accept_education.png`):** `"Find 3 free SQL and Database Management courses for beginners."` — `COMPLETED` (`108.82s`, `Checks: 3/3`), returning `Databases & SQL (Free Course) - Atlas Open Academy`, `Learn SQL with this FREE Online Course - Oracle Dev Gym`, and `SQL Tutorial - Full Database Course for Beginners - YouTube`, with `CS50's Introduction to Databases with SQL` cleanly listed under Rejected/Filtered Candidates (`Missing mandatory field(s): free_status`).
- **Shopping (`accept_shopping.png`):** `"Find 3 wireless mice under ₹2,000 in India."` — `COMPLETED` (`46.09s`, `Checks: 3/3`). Visual inspection of `accept_shopping.png` caught Moglix marketing-blurb card titles (`"Easily Customise Your Pebble Mouse 2"`, `"Easy to Connect with the Included Usb Nano Receiver"`), which was subsequently added to `is_feature_only_name` in `backend/schemas/task.py` and covered by `test_final_acceptance_domain_hardening`.

---

## 6. Provider Usage Before and After
- **Exa / Tavily (`SearchProviderManager.get_usage_stats()`):**
  - Before: `requests_today = 173` (`exa = 68`, `tavily = 107`, `cache_hits = 174`)
  - After: `requests_today = 174` (`exa = 68`, `tavily = 108`, `cache_hits = 181`) — **+1 request** (budget cap: 10).
- **SerpAPI (`SerpApiProvider.get_usage_stats()`):**
  - Before: `monthly_used = 15` (`google_shopping = 3`, `google_flights = 7`, `google_hotels = 5`)
  - After: `monthly_used = 16` (`google_shopping = 4`, `google_flights = 7`, `google_hotels = 5`) — **+1 request** (budget cap: 5).

---

## 7. Remaining Limitations
- Live Playwright acceptance after the final `"easily "` / `"easy to "` feature-title regex update was verified via unit/regression test (`test_final_acceptance_domain_hardening`) rather than re-running a second live SerpAPI shopping call, to preserve exhibition quota.
- Local `qwen2.5:3b` synthesis on M1 8 GB RAM still accounts for ~30–90s latency on multi-step extraction tasks.

---

## 8. Server Startup Command
```bash
python3 -m uvicorn backend.main:app --host 127.0.0.1 --port 8024
```
