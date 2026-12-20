# Bennie Phase 9 — Pre-Release Audit

This audit inspects the existing Bennie codebase (Phases 0–8.5) prior to Phase 9 hardening, polish, and release packaging. Every finding cites exact files, functions, observed behavior, and recommended corrections.

---

## Summary of Findings

| ID | Area | File & Function | Severity | Summary |
| --- | --- | --- | --- | --- |
| AUD-01 | Execution / Security | `backend/execution/primitives.py` (`BrowserPrimitives.download_file`) | **HIGH** | Unsanitized `download.suggested_filename` / `target_filename` joined directly to `dest_dir` without path traversal containment or dangerous executable extension checks. |
| AUD-02 | Frontend / UX | `frontend/index.html` (`nav-item[data-tab="chats"]`, `nav-item[data-tab="apps"]`) | **HIGH** | Sidebar navigation buttons `Chats` and `Apps` switch to `#view-chats` and `#view-apps`, which do not exist in `frontend/index.html`, causing a blank screen when clicked. |
| AUD-03 | Frontend / UX | `frontend/index.html` (`.clip-btn`, `.mic-btn`) & `frontend/app.js` | **MEDIUM** | Composer attachment button (`.clip-btn`) and voice button (`.mic-btn`) have no event listeners in `frontend/app.js` (dead controls). |
| AUD-04 | Security / API | `backend/main.py` (`CORSMiddleware`) | **MEDIUM** | `allow_origins=["*"]` combined with `allow_credentials=True` allows any origin to make credentialed cross-origin requests to the local API. |
| AUD-05 | Security / API | `backend/api/routes.py` (`start_research_task`, `get_research_report`, `list_tasks`) | **MEDIUM** | `POST /api/research` does not record `user_id` or register WebSocket task ownership; `GET /api/research/{task_id}` does not enforce `_assert_task_owner`; `GET /api/tasks` does not scope by owner when `X-Bennie-Owner` is provided. |
| AUD-06 | Security / Reliability | `backend/api/routes.py` (`create_task`, `start_research_task`, `extension_handover`) | **MEDIUM** | No per-owner rate limiting or active runner cap on task creation endpoints; unbounded task spawning can exhaust 8 GB RAM on Apple M1. |
| AUD-07 | Security / Prompt Hygiene | `backend/models/provider.py` (`APIModelProvider.decide_next_action`) | **MEDIUM** | `Visible Page Text` and `Interactive Elements` are interpolated directly into `user_content` without explicit `<untrusted_webpage_content>` boundary tags or an instruction-hierarchy directive in `system_prompt`. |
| AUD-08 | Security / SSRF | `backend/safety/security.py` (`SecurityGuard.validate_navigation_url`) | **LOW/MEDIUM** | Allows `http://` / `https://` to cloud metadata IPs (`169.254.169.254`) and localhost/private IPs indiscriminately unless configured; metadata endpoints should be blocked by default. |
| AUD-09 | Frontend / Automations | `frontend/index.html` (`#view-automations`) & `frontend/app.js` | **LOW/MEDIUM** | Backend exposes `/api/automations/control` (`pause_all`, `resume_all`, `emergency_stop`) and `/api/automations/{id}/cancel`, but the Automations UI lacks buttons to trigger global pause/resume/emergency stop. |
| AUD-10 | Release Packaging | Root directory (`requirements.txt`, `.env.example`, `README.md`) | **HIGH** | Missing `requirements.txt` and `.env.example` at repository root; `README.md` still reflects Phase 1 ("8 verification tests", omits Phases 2–8.5, Ollama, extension, automations, and troubleshooting). |

---

## Detailed Findings

### AUD-01 — Download Path Traversal & Executable Guard
- **File & Function:** `backend/execution/primitives.py` — `BrowserPrimitives.download_file` (lines 387–404)
- **Current Behavior:** Joins `fname = target_filename or download.suggested_filename` directly onto `dest_dir = Path(settings.downloads_dir)` and calls `download.save_as(str(save_path))`.
- **Evidence:** Inspected `backend/execution/primitives.py:394-396`. No `Path(fname).name` normalization, no `is_relative_to(dest_dir.resolve())` check, and no dangerous extension check.
- **Missing Functionality:** Filename sanitization, directory containment assertion, and blocking of high-risk executable extensions (`.exe`, `.bat`, `.cmd`, `.sh`, `.dmg`, `.pkg`, `.msi`, `.ps1`, `.vbs`, `.scr`, `.app`).
- **Severity:** **HIGH**
- **Recommended Correction:** Normalize to `Path(fname).name`, replace unsafe characters, assert `save_path.resolve().is_relative_to(dest_dir.resolve())`, and reject dangerous executable extensions unless explicitly overridden.

### AUD-02 — Blank Views for `Chats` and `Apps` Navigation Items
- **File & Function:** `frontend/index.html` (lines 27–32, 49–57) & `frontend/app.js` (`switchTab`, lines 32–61)
- **Current Behavior:** Sidebar renders `Chats` (`data-tab="chats"`) and `Apps` (`data-tab="apps"`). Clicking either hides all `.content-view` sections and looks up `#view-chats` / `#view-apps`, neither of which exists in `frontend/index.html`.
- **Evidence:** Inspected `frontend/index.html:1-596`.
- **Missing Functionality:** Either real functional views (`#view-chats` showing task conversation/step transcripts and `#view-apps` showing connected local runtime, Ollama, and Chrome Extension bridge status) or removing dead nav items.
- **Severity:** **HIGH**
- **Recommended Correction:** Implement real, functional `#view-chats` (backed by `/api/tasks` & `/api/tasks/{id}`) and `#view-apps` (backed by `/api/providers/status`, `/api/extension/status`, `/api/optimization/status`) in `frontend/index.html` and `frontend/app.js`.

### AUD-03 — Dead Composer Buttons (`.clip-btn`, `.mic-btn`)
- **File & Function:** `frontend/index.html` (lines 134–156) & `frontend/app.js`
- **Current Behavior:** Both buttons render in the Home composer but have no JavaScript event listeners.
- **Evidence:** `grep -n "clip-btn\|mic-btn" frontend/index.html frontend/app.js` returned matches only in `frontend/index.html`.
- **Missing Functionality:** `.clip-btn` should prompt/insert a target URL into `#taskInput`; `.mic-btn` should invoke Web Speech API (`SpeechRecognition` / `webkitSpeechRecognition`) when supported or display an honest unsupported notice.
- **Severity:** **MEDIUM**
- **Recommended Correction:** Wire `.clip-btn` and `.mic-btn` in `frontend/app.js` with real behavior and honest fallback messaging.

### AUD-04 — Overly Permissive CORS Policy
- **File & Function:** `backend/main.py` (lines 31–37)
- **Current Behavior:** `CORSMiddleware` configures `allow_origins=["*"]` with `allow_credentials=True`.
- **Evidence:** Inspected `backend/main.py:31-37`.
- **Severity:** **MEDIUM**
- **Recommended Correction:** Default `allow_origins` to `["http://127.0.0.1:8000", "http://localhost:8000"]` (configurable via `BENNIE_ALLOWED_ORIGINS`) with `allow_credentials=False`, plus `allow_origin_regex=r"^chrome-extension://.*$"` for the local companion extension.

### AUD-05 — Research & Task Ownership Gaps
- **File & Function:** `backend/api/routes.py` (`list_tasks` line 137, `start_research_task` line 269, `get_research_report` line 289)
- **Current Behavior:** `POST /api/research` omits `user_id=owner` and `ws_manager.register_task_owner`; `GET /api/research/{task_id}` does not call `_assert_task_owner`; `GET /api/tasks` ignores `X-Bennie-Owner`.
- **Evidence:** Inspected `backend/api/routes.py:136-139, 268-293`.
- **Severity:** **MEDIUM**
- **Recommended Correction:** Enforce `_resolve_owner` + `_assert_task_owner` consistently across research and task listing routes.

### AUD-06 — Missing Task Creation Rate Limiting & Concurrency Cap
- **File & Function:** `backend/api/routes.py` (`create_task`, `start_research_task`, `extension_handover`)
- **Current Behavior:** Unlimited concurrent or rapid-fire task creation.
- **Severity:** **MEDIUM**
- **Recommended Correction:** Add a lightweight sliding-window rate limiter (`BENNIE_RATE_LIMIT_PER_MIN`, default `30`) and active runner cap (`BENNIE_MAX_ACTIVE_TASKS`, default `5`), returning HTTP `429` cleanly when exceeded.

### AUD-07 — Untrusted Webpage Content Delimiters in LLM Prompt
- **File & Function:** `backend/models/provider.py` (`APIModelProvider.decide_next_action`, lines 279–340)
- **Current Behavior:** Inserts `page_text_snippet` and `dom_summary` without `<untrusted_webpage_content>` delimiters or explicit prompt-injection resistance rule in `system_prompt`.
- **Severity:** **MEDIUM**
- **Recommended Correction:** Add explicit instruction-hierarchy rule in `system_prompt` and wrap `Visible Page Text` and `Interactive Elements` in `<untrusted_webpage_content>...</untrusted_webpage_content>`.

### AUD-08 — Cloud Metadata Endpoint Guard
- **File & Function:** `backend/safety/security.py` (`SecurityGuard.validate_navigation_url`, lines 70–98)
- **Current Behavior:** Permits any `http://` / `https://` host, including cloud metadata IP `169.254.169.254` or `metadata.google.internal`.
- **Severity:** **LOW/MEDIUM**
- **Recommended Correction:** Block cloud metadata hosts (`169.254.169.254`, `metadata.google.internal`, `100.100.100.200`) in `validate_navigation_url`.

### AUD-09 — Automations Global Controls Missing in UI
- **File & Function:** `frontend/index.html` (`#view-automations`) & `frontend/app.js`
- **Current Behavior:** Backend supports `GET/POST /api/automations/control` (`pause_all`, `resume_all`, `emergency_stop`) and `POST /api/automations/{id}/cancel`, but UI has no buttons for them.
- **Severity:** **LOW/MEDIUM**
- **Recommended Correction:** Add Global Pause / Resume / Emergency Stop controls and status indicator to `#view-automations`.

### AUD-10 — Missing Clean Release Packaging (`requirements.txt`, `.env.example`, updated `README.md`)
- **File & Function:** Root repository
- **Current Behavior:** No `requirements.txt` or `.env.example`; `README.md` is outdated (Phase 1 only).
- **Severity:** **HIGH**
- **Recommended Correction:** Create pinned/clean `requirements.txt`, `.env.example`, and comprehensive `README.md`.

---

## Preserved Working Subsystems
The following subsystems were verified passing in Phase 8.5 (`56 passed in 44.20s`) and must be preserved:
- `backend/verification/goal_integrity.py` (`GoalIntegrityEvaluator`)
- `backend/orchestration/task_runner.py` (`TaskRunner.run` action dispatch & goal recovery loop)
- `backend/execution/browser.py` (`BrowserManager` per-task isolated contexts & event-loop guards)
- `backend/memory/` (`MemoryManager`, `OllamaEmbeddingProvider`, `sanitizer.py`)
- `backend/research/` (`ResearchPipeline`, `ResearchRepository`)
- `backend/automations/` (`AutomationScheduler`, `AutomationRepository`, `ConditionEvaluator`, `SystemControlRepository`)
- `backend/models/router.py` (`ModelRouter` circuit breaker & telemetry)
- `extension/` (`manifest.json`, `popup.html`, `popup.js`)

