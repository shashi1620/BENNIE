# BENNIE — General-Purpose Autonomous Capability & Readiness Report

**Repository:** `~/Desktop/BENNIE 2.0 copy`  
**Branch:** `recovery-parts-a-to-f`  
**Baseline Commit:** `7a58615f`  
**Target Hardware:** Apple MacBook Air M1, 8 GB unified RAM, 256 GB SSD  
**Local Models:** `qwen2.5:3b` (reasoning), `qwen2.5vl:3b` (visual perception), `nomic-embed-text:latest` (embeddings)  
**Architecture Preserved:** Nexus, Cortex, Oculus, Crosshair, Aegis, Striker, Verdict, Phoenix, Recall, Quartermaster.

---

## 1. Confirmed Root Causes Fixed

1. **Course / "Platforms" Misclassification as `form_filling` (`backend/schemas/task.py`)**
   - `build_intent_contract()` matched `"form"` as a substring inside `"platforms"`, classifying `"Find 5 free AI courses with course names, platforms, duration, free-access status and direct links."` as `objective_type = "form_filling"` and bypassing the research/entity-extraction pipeline.
   - **Fix:** Replaced substring `"form"` matching with word-boundary regex excluding course/research prompts, and added a shared Hinglish multilingual normalization layer across shopping, courses, flights, hotels, comparisons, weather, and browser actions.

2. **Prose Paragraphs & Metadata Counted as Entities (`backend/execution/universal_navigator.py`, `backend/schemas/task.py`)**
   - `extract_page_deliverable()` grouped `<p>` siblings inside `<article>` as `candidateGroups`, turning blog paragraphs and author bylines into 5 "course" cards.
   - **Fix:** Excluded `<p>`, `<span>`, `<small>`, `<time>` from `candidateGroups`, required structured card/link/list/table containers, extracted `entity_links` from roundup pages as discovery leads, and enforced schema-based validation (`detect_entity_schema`, `is_article_or_metadata_noise`, `validate_entity_record`) with canonical deduplication.

3. **Lack of Iterative Multi-Source Discovery & Recovery (`backend/research/search_providers.py`, `backend/orchestration/task_runner.py`)**
   - `SearchProviderManager` previously stopped at Exa even when validated entities were insufficient, and `TaskRunner` terminated after inspecting 1 website without following roundup leads or recovering missing mandatory fields.
   - **Fix:** Implemented a bounded `Search → Rank → Extract → Validate → Follow Leads → Targeted Missing-Field Follow-Up → Quality-Driven Tavily Fallback → Merge → Verify` loop in `TaskRunner`, preserving valid entities across iterations and recording Phoenix `recovery_events`.

4. **Local-First Worker Dispatch & UI Wiring (`backend/celery_app/dispatcher.py`, `backend/api/routes.py`, `frontend/`)**
   - Added `CeleryDispatcher.has_active_workers()` so `uvicorn` executes tasks in-process when Redis is running without a Celery worker.
   - Connected `Cortex Goal Understanding & Plan`, merged `Evidence & Sources`, replaced the black `Proof of Execution` block with a light execution summary, added `entity_cards` rendering, and finalized `100%` progress and terminal timeline states.

---

## 2. Files Modified / Added

- `backend/schemas/task.py` — Word-boundary `form_filling`, Hinglish intent rules, `detect_entity_schema()`, `is_article_or_metadata_noise()`, `validate_entity_record()`, `evidence_text` preservation, `build_structured_result()` fields.
- `backend/execution/universal_navigator.py` — Structured container filtering, metadata noise exclusion, `entity_links` extraction for roundup leads.
- `backend/research/search_providers.py` — Authoritative course/educational domain scoring, `600`-char provider snippets, quality-driven Tavily fallback.
- `backend/orchestration/task_runner.py` — Bounded iterative discovery & recovery loop (roundup leads, targeted missing-field follow-up, requirement-aware Tavily fallback, Phoenix `recovery_events`), entity-level Verdict gate (`got == 0 -> FAILED`).
- `backend/celery_app/dispatcher.py` & `backend/api/routes.py` — Active worker check + in-process local-first fallback.
- `frontend/index.html`, `frontend/app.js`, `frontend/styles.css` — `entity_cards`, Cortex plan panel, merged `Evidence & Sources`, light execution summary, terminal `100%` progress & timeline cleanup, safe Markdown rendering.
- `backend/tests/test_discovery_recovery_loop.py`, `backend/tests/test_capability_matrix.py`, `backend/tests/test_entity_semantic_pipeline.py`, `backend/tests/test_final_stabilization_suite.py` — Controlled offline, recovery, capability matrix, and E2E suites.

---

## 3. Controlled & Live Test Results (Observed)

### Controlled & Offline Suites
- `node --check frontend/app.js`: **Passed** (exit `0`).
- `backend/tests/test_capability_matrix.py`: **2 passed, 0 failed** (`0.05s`) — Hinglish across 6 capabilities + dynamic product/unseen schemas.
- `backend/tests/test_discovery_recovery_loop.py`: **1 passed (7 cases), 0 failed** (`108.06s`) — irrelevant primary + duplicates, incomplete record follow-up for missing `duration`, roundup lead following + multi-source merge, and budget exhaustion (`PARTIALLY_COMPLETED` 2/5).
- `backend/tests/test_entity_semantic_pipeline.py`: **3 passed, 0 failed** (`75.18s`).
- `backend/tests/test_final_stabilization_suite.py`: **5 passed, 0 failed** (`187.72s`) — Hinglish weather, Akamai/error rejection, fallback URLs, task/chat listing, Phoenix `18099 -> local` recovery, and visual green-rectangle click (`GREEN_OK`).
- Core regression suite (`test_evidence_quality_gate.py`, `test_intent_accuracy_suite.py`, `test_work_mode_contract_and_result.py`, `test_parts_bc_mode_and_chat.py`): **7 passed, 0 failed** (`695.19s`).

### Live Frontend Acceptance (Playwright Chromium against `uvicorn` on port `8018`)
- **5 Free AI Courses (`live_courses_recovered.png`):** **Success** (`58.98s`), **5/5 verified course cards** (`Harvard CS50 free courses`, `Yuva AI for All`, `Elements of AI: Introduction to AI`, `Introduction to Large Language Models`, `CS50x: Introduction to Computer Science`) with platform badges, `Free` status, duration pills, and direct `Open Course →` links; `Cortex` visible, `Evidence & Sources` visible, `0` stale `Running` badges.
- **Unseen Entity Discovery — 3 Python Web Frameworks (`live_unseen_frameworks.png`):** **Success** (`41.10s`), **3/3 verified cards**, `Cortex` visible, `Evidence & Sources` visible, `0` stale `Running` badges.
- **Earlier Unseen Entity Discovery — 3 Open-Source Vector Databases (`live_unseen_vectordb_result.png`):** **Success** (`56.25s`), **3/3 verified cards** (`Chroma`, `Weaviate`, `Qdrant`).

### Exa & Tavily Usage
- Live run (`task-3642`): `USAGE_BEFORE`: Exa `15`, Tavily `9`, Cache Hits `23` → `USAGE_AFTER`: Exa `17`, Tavily `9`, Cache Hits `23` (**2** Exa requests used for both live tasks; exhibition reserves preserved).

---

## 4. Remaining Limitations & Honest Scope
- Live shopping, flights, and hotels across arbitrary external retail/airline/OTA websites remain constrained by external anti-bot protections (Akamai/Cloudflare/login walls); BENNIE rejects blocked/error pages instead of fabricating results.
- Live `test_unseen_frameworks` returned 3 framework directory/guide pages rather than 3 individual framework homepages when the top search results were curated directory pages.

---

## 5. Startup Instructions
```bash
cd "~/Desktop/BENNIE 2.0 copy"
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8011
```
Open `http://127.0.0.1:8011/` in Chrome/Safari. Ensure Ollama (`qwen2.5:3b`, `qwen2.5vl:3b`) is running on `127.0.0.1:11434`.
