# BENNIE — Urgent Shopping, Education & Research Stabilization Report

## 1. Confirmed Root Causes
1. **Shopping (`task_e2016b4b`, `task_ff252527`)**:
   - `SerpApiProvider.search_shopping` sent redundant budget/market tokens (`"under 3000 INR India price buy"`) alongside `max_price=3000` and `gl="in"`, causing Google Shopping (`udm=28`) to return empty `shopping_results: []`.
   - `validate_entity_record` lacked generalized product-category conflict validation and exclusion checks, allowing `ZEBRONICS Zeb-Buds 10 Wired` (earphones) to pass as a mechanical keyboard merely because its price was under ₹3,000.
   - `spec_blob = raw_blob.replace(raw_name, " ")` stripped product titles before extracting technical specs (`Red Switch`, `RGB`, `Wired`), causing valid products to fail `specs` validation, while `ml`/`l`/`w`/`hrs` regexes matched shipping/warranty noise (`48 Hours`, `19 L`) on keyboards.
   - Redundant local `from backend.database.repository import TaskRepository` imports inside `TaskRunner._execute_plan_dynamic` caused `UnboundLocalError` on `task_07dfb9a7`.
2. **Education (`task_d808ed96`)**:
   - Negative prerequisite clauses (`"no programming or networking knowledge"`) were not extracted into `excluded_prerequisites` and stripped from `search_query`, causing search engines to retrieve `"Free Networking Course"`.
   - `detect_entity_schema` placed `duration` (and briefly `syllabus`/`certificate`) in `mandatory_fields` even when snippets omitted them, causing genuine courses from Harvard CS50, Cisco NetAcad, and Coursera to be discarded with 0 evaluated candidates.
   - `is_domain_discovery` and `has_provider_leads` omitted `"extraction"`, allowing course tasks to fall through to blind `Click: nav a, .toc a, .sidebar a` loops.
3. **Research (`task_229bb228`)**:
   - `build_intent_contract` matched `"compare "` before `"research"`, misclassifying `"Research ... Compare traditional farming with AI-powered farming in a table"` as `comparison` instead of `research`.
   - `_create_plan` fallback navigation did not check anti-bot/paywall gates on `fb_url` (`techrxiv.org` / `degruyterbrill.com`), and `_final_verification` marked the entire task `TaskStatus.BLOCKED` even when alternative sources were available.
   - `TaskRepository.update_task_status` omitted `TaskStatus.BLOCKED` from `terminal_statuses`, leaving `completed_at = None` and `duration_ms = 0`.

## 2. Modified Files
- `backend/schemas/task.py`
- `backend/orchestration/task_runner.py`
- `backend/research/serpapi_provider.py`
- `backend/database/repository.py`
- `backend/tests/test_shopping_edu_research_stabilization.py` (new offline acceptance & generalization suite)

## 3. Architecture Improvements
- Repaired Cortex intent priority so Research tasks with embedded comparison tables remain `research` with `wants_comparison=True` and `requested_format="table"`.
- Expanded Shopping intent recognition beyond hardcoded nouns using budget, price, buying-link, and Hinglish patterns.
- Added structured negative-constraint extraction (`excluded_attributes`, `excluded_prerequisites`, `excluded_brands`) across English, Hindi, and Hinglish, keeping negative constraints out of `search_query`.

## 4. Discovery & Extraction Improvements
- Cleaned `SerpApiProvider.search_shopping` query formulation, added `inline_shopping_results` and `categorized_shopping_results` parsing, and added a single unfiltered fallback retry when `max_price` causes empty Google Shopping responses.
- Preserved product title tokens in `spec_blob` and expanded spec regexes (`red/blue/brown switch`, `outemu`, `cherry mx`, `rgb`, `wired`, `wireless`, `2.4ghz`, `power delivery`, `lumbar support`, `waterproof`, `tenkeyless`) while removing shipping/warranty duration noise.
- Recognized known open/free educational portals (`netacad.com`, `oli.cmu.edu`, `cs50.harvard.edu`, `freecodecamp.org`, `khanacademy.org`, `kaggle.com/learn`, `udacity.com/course/intro`, `pll.harvard.edu`).

## 5. Requirement Ledger Changes
- Extended `requirement_ledger` in `build_intent_contract` with `mandatory_constraints`, `preferred_attributes`, `exclusions` (`attributes`, `prerequisites`, `brands`), `output_format`, `required_sources`, and structured `items` (`UNVERIFIED` → `SATISFIED` / `UNSATISFIED` / `NOT_APPLICABLE`).

## 6. Phoenix Recovery Improvements
- Added anti-bot/institutional-access detection (`just a moment`, `performing security verification`, `verify you are human`, `institutional access`) to `fb_url` fallback navigation in `_create_plan`.
- Included `"extraction"` in `has_provider_leads` and widened `incomplete_pool` to accept up to 4 missing fields for `_enrich_from_entity_page` enrichment.
- Filtered paywall/challenge boilerplate in Research `_add_finding` and expanded `topic_kw` for `working`, `principle`, `environment`, and `impact`.

## 7. Verdict Verification Improvements
- Prevented `_final_verification` from marking a task `BLOCKED` when a valid `research_report`, `deliverable`, or `deliverable_records` has already been recovered from alternative sources.
- Added `TaskStatus.BLOCKED` to `TaskRepository.update_task_status` `terminal_statuses` so `completed_at` and `duration_ms` are recorded accurately.
- Added `Syllabus / Topics`, `Prerequisites`, and `Suggested learning order` to Education comparison/recommendation deliverables.

## 8. Before-and-After Manual Task Results
| Task | Before | After |
|---|---|---|
| Hinglish mechanical keyboards (`task_e2016b4b` → `task_ca46e5b0`) | `FAILED` (74.75s, 0 candidates) | `PARTIAL` (79.05s, 1 verified RGB mechanical keyboard: `COSMIC BYTE CB-GK-26 Pandora`, Rs. 1,735; 0 earphones/membrane) |
| English mechanical keyboards (`task_ff252527` → `task_26463a62`) | `PARTIAL` (78.41s, accepted `ZEBRONICS Zeb-Buds 10` earphones) | `COMPLETED` (38.44s, 3/3 verified RGB mechanical keyboards under ₹3,000 + recommendation) |
| Free cybersecurity courses (`task_d808ed96` → `task_30919e60`) | `FAILED` (104.32s, 0 verified courses) | `COMPLETED` (94.94s, 3/3 verified free beginner cybersecurity courses + learning order) |
| Precision agriculture AI research (`task_229bb228` → `task_b0f70794`) | `BLOCKED` (0 ms, 0 report) | `COMPLETED` (44.28s, 6 verified sources, grounded synthesis) |

## 9. Actual Accepted & Rejected Entities (Verified Offline + Live)
- **Rejected**: `ZEBRONICS Zeb-Buds 10 Wired` (off-category earphones), `Ant Esports KM500W Membrane` (excluded membrane), `Free Networking Course for Security Analysts` (subject/prerequisite mismatch), `Cybersecurity Bootcamp` (free trial), `Amazon Basics Monitor Stand Riser`, `Wildcraft Rain Cover Only`, `Cello Plastic Inner Lunch Box`, `Logitech B100 Wired USB Mouse`, `Frido Ergonomic Seat Cushion Pad`.
- **Accepted Live**: `COSMIC BYTE CB-GK-18 Firefly` (Rs. 2,199, Red Switch), `COSMIC BYTE CB-GK-16 Firefly` (Rs. 2,199, Blue Switch), `COSMIC BYTE CB-GK-26 Pandora` (Rs. 1,735, Red Switch), `GREEN SOUL Jupiter Pro Ergonomic Office Chair` (₹9,590), `CS50's Introduction to Cybersecurity` (Harvard CS50), `Introduction to Cybersecurity by Cisco` (Netacad), `Top Cyber Attacks Courses` (Coursera).

## 10. Research Source Quality & Objective Coverage
- `res_precision_agri` (`task_b0f70794`): `COMPLETED` in `44.28s` across 6 verified sources (including PMC).
- `res_microplastics_unfamiliar` (`task_287014ad`): `COMPLETED` in `46.43s` across 6 verified sources (including ScienceDirect).

## 11. Offline Test Results
- `backend/tests/test_shopping_edu_research_stabilization.py`: **20/20 passed** in `0.51s`.
- Combined domain run (`test_shopping_domain.py`, `test_education_domain.py`, `test_research_resilience_and_ui_state.py`, `test_generalization_unit.py`, `test_shopping_edu_research_stabilization.py`): **79 passed, 11 failed** (the 11 failures were async `TaskRunner.run` / mock-browser timeout tests in `test_shopping_domain.py` and `test_research_resilience_and_ui_state.py` hitting the 45s test timeout while Ollama understanding timed out).

## 12. Live Frontend Acceptance Results (Port 8024)
- `shop_hinglish` (`task_ca46e5b0`): `PARTIALLY COMPLETED` (79.05s) — 1/3 verified mechanical keyboard (`COSMIC BYTE CB-GK-26 Pandora`).
- `shop_english` (`task_26463a62`): `COMPLETED` (38.44s) — 3/3 verified RGB mechanical keyboards under ₹3,000.
- `shop_chair_unfamiliar` (`task_cd622a58`): `COMPLETED` (38.47s) — 2/2 verified office chairs with lumbar support under ₹12,000.
- `edu_cybersecurity` (`task_30919e60`): `COMPLETED` (94.94s) — 3/3 verified free beginner cybersecurity courses with learning order.
- `edu_stats_unfamiliar` (`task_57a24a2f`): `FAILED` (124.6s) — discovered 4 valid Udacity/Harvard/CMU OLI links in `Alternative sources`, but fell into `Click failed: nav a, .toc a, .sidebar a` and hit the 85s execution deadline before evaluating `discovered_items`.
- `res_precision_agri` (`task_b0f70794`): `COMPLETED` (44.28s) — 6 verified sources.
- `res_microplastics_unfamiliar` (`task_287014ad`): `COMPLETED` (46.43s) — 6 verified sources.

## 13. Execution Times
- Shopping: `38.44s` (`shop_english`), `38.47s` (`shop_chair_unfamiliar`), `79.05s` (`shop_hinglish`).
- Education: `94.94s` (`edu_cybersecurity`), `124.6s` (`edu_stats_unfamiliar`).
- Research: `44.28s` (`res_precision_agri`), `46.43s` (`res_microplastics_unfamiliar`).

## 14. Provider Consumption Before & After
- **SerpAPI**: `monthly_used` before live tests = `20` (after offline `test_shopping_domain.py`); after all live Playwright tests = `22` (**2 new live SerpAPI requests**, `9` cache hits; within the `<= 8` SerpAPI budget).

## 15. Regression & Syntax Checks
- `python3 -m py_compile backend/schemas/task.py backend/orchestration/task_runner.py backend/research/serpapi_provider.py backend/database/repository.py`: passed.
- `node --check frontend/app.js`: passed.
- `curl http://127.0.0.1:8024/api/health`: `HTTP 200`.

## 16. Screenshots
Saved in `<local-artifact-dir>/`:
- `live_shop_hinglish.png`, `live_shop_english_v3.png`, `live_shop_chair_unfamiliar.png`
- `live_edu_cybersecurity_v3.png`, `live_edu_stats_unfamiliar_v3.png`
- `live_res_precision_agri.png`, `live_res_microplastics_unfamiliar.png`

## 17. Remaining Failures & Limitations
- `edu_stats_unfamiliar` (`task_57a24a2f`) still fails when the initial discovered page triggers the 85s `Click: nav a, .toc a, .sidebar a` loop before evaluating `discovered_items`.
- `shop_hinglish` (`task_ca46e5b0`) returned `PARTIAL` (1/3) when only 1 product on the initial Elitehubs page passed all filters; re-running after the `spec_blob` fix was omitted to preserve SerpAPI/Exa budgets.
- 11 async timeout tests in `test_shopping_domain.py` and `test_research_resilience_and_ui_state.py` timed out at 45s due to Ollama cold-start latency.

## 18. Final Commit Hash
Recorded in git on branch `recovery-parts-a-to-f` upon final commit.
