# Bennie Phase 6.5 — Real-World & UI Test Results

**Execution Date:** 2026-11-11  
**Live Server:** `uvicorn backend.main:app --host 127.0.0.1 --port 8011` (launched with `BENNIE_MODEL_PROVIDER=api`, `BENNIE_API_BASE=http://127.0.0.1:11434/v1`, `BENNIE_MODEL_NAME=qwen2.5:3b`, `BENNIE_EMBEDDING_PROVIDER=ollama`)  
**Command:** `python3 scripts/benchmark_phase6_5.py live` (run outside restricted sandbox)

---

## 1. Automated Fixture & Reliability Tests
- Command: `python3 -m pytest backend/tests/ -v`
- Result: **`34 passed in 35.17s`** (`0` failed, `0` skipped) covering Phases 0–4 (`22`), Phase 5 & 6 (`8`), and Phase 6.5 (`4`).
- Frontend static JS check: `node --check frontend/app.js` -> exit code `0`.

---

## 2. Real-Provider Tests (Local Ollama `qwen2.5:3b`)
- **Provider Status Endpoint (`/api/providers/status`):**
  - `model_provider`: `"APIModelProvider"`
  - `model_name`: `"qwen2.5:3b"`
  - `model_is_remote`: `false`
  - `embedding_provider`: `"OllamaEmbeddingProvider"`
  - `embedding_available`: `false` (honestly disabled because `/api/embeddings` returned `"This server does not support embeddings. Start it with --embeddings"`)
  - `allow_remote_memory_context`: `false`
- **Live Chat Completions (`http://127.0.0.1:11434/v1/chat/completions`):** Verified working on `qwen2.5:3b`.
- **Failure Catch During Live Inference (`task_fd9946e7`):** On an initial live run, `qwen2.5:3b` returned `"is_task_complete": null`, which triggered `ModelDecision` validation retries (`3 / 3` attempts) and halted honestly with `status: FAILED` rather than silently succeeding. Default-value `None` coercion was subsequently added in [`APIModelProvider._parse_decision_json()`](file://<repo-root>%202.0/backend/models/provider.py#L131-L154) for `parameters`, `is_task_complete`, `risk_level`, and `requires_approval`.

---

## 3. Real-Website Tests (Public Internet URLs)

### A. Real Multi-Source Research Task (UI End-to-End)
- **Target URLs:**
  - `https://www.python.org/about/`
  - `https://docs.python.org/3/whatsnew/3.13.html`
- **Observed Outcome:** **`COMPLETED`**
  - Sources retrieved: `2 / 2`
  - Verified claims / status breakdown: `10` total (`0` `VERIFIED`, `9` `PARTIALLY_SUPPORTED`, `0` `CONTRADICTED`, `1` `UNVERIFIED` — reflecting non-overlapping page topics)
  - Clickable citations rendered inside `#researchReportMarkdown`: **`11`** `<a href="...">` links.
- **Screenshot:** [03_research_real_sources.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/03_research_real_sources.png)

### B. Real Browser Task on Unfamiliar Public Website (`https://quotes.toscrape.com/`)
- **Task:** `task_3862dea4` (`"Inspect https://quotes.toscrape.com/ and extract visible quotes from the page."`) powered by real `qwen2.5:3b` decisions.
- **Observed Outcome (Honest Report):** Timed out of the `90s` polling budget at `93.15s` while in `OBSERVING` after executing **5 real browser steps** and capturing **1 verified evidence item**:
  - Step 1: `NAVIGATE` to `https://quotes.toscrape.com/` (`COMPLETED`)
  - Step 2: `CLICK` `'Next ->'` (`COMPLETED`)
  - Step 3: `CLICK` tag `'friends'` (`COMPLETED` — live browser preview shows `"Viewing tag: friendship"` quotes)
  - Step 4: `EXTRACT_TEXT` (`COMPLETED` — recorded Friedrich Nietzsche / Mark Twain / Bob Marley quotes in `evidence`)
  - Step 5: `NAVIGATE` (`COMPLETED` — observed limitation: [`TaskRunner.run()`](file://<repo-root>%202.0/backend/orchestration/task_runner.py) lacks an execution branch when the LLM chooses `ActionType.NAVIGATE` mid-loop, and local `qwen2.5:3b` takes ~18s per inference call without choosing `finish`).
- **Screenshot:** [05_real_website_workspace.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/05_real_website_workspace.png)

---

## 4. Live UI Verification (Playwright Driving Bennie Frontend at `http://127.0.0.1:8011`)

| Flow Tested | Observed DOM & API Behavior | Screenshot |
|---|---|---|
| Home & Engine Health | Top badge rendered `"● Bennie Engine Connected (Local-First)"`; `/api/health` returned `healthy`. | [01_home_live.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/01_home_live.png) |
| Memory Create / Retrieve / Delete | Created explicit preference via UI form; searched `"official Python documentation"`; UI displayed `Retrieval mode: lexical_fallback`, score `0.95`, provenance, and selection reason; clicked card `Delete` button and confirmed removal from DOM. | [02_memory_ui_live.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/02_memory_ui_live.png) |
| Research Submission & Progress | WebSocket progress updated live; 2 source cards, verification badges, and clickable citation links rendered cleanly. | [03_research_real_sources.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/03_research_real_sources.png) |
| Browser Takeover & Return | Toggled `#toggleTakeoverBtn` -> button changed to `"🤖 Return Control to Bennie"` and status showed `"User Takeover Active"`; toggled back -> `"🎮 Take Over Control"`. | [04_browser_takeover.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/04_browser_takeover.png) |
| Task Workspace & Cancellation | `task_3862dea4` live timeline & evidence rendered in `#view-workspace`; separate task `task_cfe1eb47` cancelled cleanly via `/api/tasks/{id}/cancel` (`final_status: "CANCELLED"`). | [05_real_website_workspace.png](file://<repo-root>%202.0/docs/phase6_5/screenshots/05_real_website_workspace.png) |

