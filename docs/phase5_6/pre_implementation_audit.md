# Bennie Phase 5 & 6 Pre-Implementation Audit

**Audit Date:** 2026-11-11  
**Baseline Test Run:** `python3 -m pytest backend/tests/ -v` → **22 passed in 34.67s** (0 failures, 0 skipped).

---

## Audit Findings

### 1. Configured LLM Provider and Model
- **Exact File & Function:** `backend/core/config.py` (`Settings.model_provider`, line 37); `backend/models/provider.py` (`get_model_provider()`, lines 163–171).
- **Existing Behavior:** `Settings.model_provider` defaults to `"local_rule_planner"` via `BENNIE_MODEL_PROVIDER`. `get_model_provider()` checks `os.getenv("BENNIE_MODEL_PROVIDER", "local_heuristic")` and returns `LocalHeuristicProvider()` unless `"api"` is explicitly configured. `APIModelProvider` implements OpenAI-compatible `/chat/completions` HTTP calls via `httpx`.
- **Evidence:** Environment check showed no `BENNIE_MODEL_PROVIDER`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `ANTHROPIC_API_KEY` environment variables set. `/usr/local/bin/ollama` is installed on the host, though `127.0.0.1:11434` is unreachable inside the network-restricted sandbox (`connect: operation not permitted`).
- **Missing Functionality:** No embedding provider abstraction; no live provider availability/health probe; `Settings.model_provider` and `get_model_provider()` env defaults (`local_rule_planner` vs `local_heuristic`) are slightly misaligned; no runtime UI/API configuration visibility.
- **Needs Modification:** **Yes** — unify model & embedding provider inspection, expose real provider/mode status honestly, and support optional embeddings with reliable lexical fallback.

---

### 2. Task Planning Mechanism (Live Inference vs. Heuristics)
- **Exact File & Function:** `backend/planning/planner.py` (`TaskAnalyst.analyze_instruction`, lines 13–53; `Planner.create_plan`, lines 57–119); `backend/orchestration/task_runner.py` (`TaskRunner.run`, lines 51–63, 155–161).
- **Existing Behavior:** `TaskAnalyst.analyze_instruction` classifies `RESEARCH` / `ACTION` / `MIXED` purely via keyword matching and extracts URLs via regex. `Planner.create_plan` returns a fixed 4-subtask template (`subtasks[0..3]`) without calling any LLM. Per-step action selection in `TaskRunner.run` calls `self.model_provider.decide_next_action(...)`, which uses `LocalHeuristicProvider` by default or `APIModelProvider` when `BENNIE_MODEL_PROVIDER=api`.
- **Evidence:** Inspected `backend/planning/planner.py` lines 1–120 (no imports from `backend.models`).
- **Missing Functionality:** No structured multi-query search planner for research tasks; no contradiction/claim-verification planning stages; subtask statuses 2–4 are never updated from `PENDING` during dynamic loop execution.
- **Needs Modification:** **Yes** — add dedicated research workflow planning (with LLM support when configured and deterministic query decomposition fallback) and update subtask states accurately.

---

### 3. Action Schema Validation Before Execution
- **Exact File & Function:** `backend/models/provider.py` (`ModelDecision`, lines 9–19; `APIModelProvider.decide_next_action`, lines 158–160); `backend/schemas/action.py` (`BrowserAction`); `backend/orchestration/task_runner.py` (`TaskRunner.run`, lines 231–245).
- **Existing Behavior:** `APIModelProvider` validates raw LLM JSON against `ModelDecision` (Pydantic). However, `TaskRunner.run()` does **not** construct or validate `BrowserAction` before executing. Worse, lines 241 and 244 fall back to `selector or "button"` and `selector or "input"`, which would click an arbitrary first `<button>` or fill the first `<input>` if grounding returned an empty selector.
- **Evidence:** `backend/orchestration/task_runner.py` lines 240–245.
- **Missing Functionality:** Strict pre-execution `BrowserAction` validation and refusal to execute ungrounded click/fill actions (`selector == ""`).
- **Needs Modification:** **Yes** — validate `BrowserAction` strictly and trigger recovery/failure if target grounding fails instead of blindly targeting `"button"` or `"input"`.

---

### 4. Persistence of Browser Observations, Outcomes, and Evidence
- **Exact File & Function:** `backend/database/schema.sql` (`observations`, `evidence`, `steps`, `tasks`, lines 3–82); `backend/database/repository.py` (`TaskRepository`, lines 12–189); `backend/orchestration/task_runner.py` (lines 139–142, 255–266).
- **Existing Behavior:** `tasks`, `plans`, `subtasks`, `steps`, and `evidence` are persisted to SQLite. However, `TaskRepository` has **no** methods for inserting or reading from the `observations` table, and `TaskRunner.run()` never saves `BrowserObservation` records. In `evidence`, `integrity_hash` is in the schema (line 79) but `TaskRepository.add_evidence` leaves it `NULL`.
- **Evidence:** `backend/database/repository.py` lines 12–189 (no SQL referencing `observations`, `approvals`, or `audit_events`).
- **Missing Functionality:** Observation persistence, evidence content hashing (`sha256`), and structured research claim/source provenance tables.
- **Needs Modification:** **Yes** — add observation persistence, evidence hashing, and research synthesis tables/repository methods.

---

### 5. Memory-Related Database Tables and Subsystem
- **Exact File & Function:** `backend/database/schema.sql` (`memories` table, lines 96–105); `backend/memory/` directory.
- **Existing Behavior:** The `memories` table exists in SQLite (`id, memory_type, content, source_task_id, confidence, sensitivity, created_at, updated_at`), **but `backend/memory/` is completely empty** (no Python modules, no repository CRUD, no retrieval, no redaction, no freshness rules, no UI/API endpoints).
- **Evidence:** Directory listing and `schema.sql` lines 96–105.
- **Missing Functionality:** Entire Phase 5 memory subsystem: typed memory categories (user preferences, task history, procedural knowledge, failure/recovery, website observations), provenance (`explicit_user` vs `inferred`), freshness/expiry, verified-only procedural promotion, secret/cookie redaction, semantic/lexical retrieval with selection reasons, and memory inspection/deletion APIs & UI.
- **Needs Modification:** **Yes** — full Phase 5 implementation required.

---

### 6. Task and Browser Session Isolation
- **Exact File & Function:** `backend/execution/browser.py` (`BrowserManager`, lines 6–185); `backend/api/routes.py` (`active_runners`, line 15).
- **Existing Behavior:** Task records, steps, plans, and evidence in SQLite are strictly isolated by `task_id`. `BrowserManager` uses a singleton browser process and a single `BrowserContext` (`self._context`), with session/loop tracking (`self._loop`) and user-takeover flag (`self._user_takeover`).
- **Evidence:** `backend/execution/browser.py` lines 55–80.
- **Missing Functionality:** Sequential/concurrent tasks share `self._context` (cookies/cache) unless explicitly isolated or reset; memory retrieval must ensure sensitive session/cookie/auth data from one task is never persisted into shared memory.
- **Needs Modification:** **Moderate** — add optional isolated context support per task or clean storage reset, and strictly enforce memory redaction so session tokens/cookies never leak across tasks.

---

### 7. WebSocket Event Accuracy
- **Exact File & Function:** `backend/api/websocket.py` (`ConnectionManager`, lines 5–42); `backend/orchestration/task_runner.py` (`TaskRunner.emit`, lines 38–39, and `run()`, lines 47–329); `frontend/app.js` (`handleTaskEvent`, lines 146–164).
- **Existing Behavior:** WebSocket broadcasts real task status changes (`UNDERSTANDING`, `PLANNING`, `STARTING_BROWSER`, `OBSERVING`, `GROUNDING`, `EXECUTING`, `VERIFYING`, `AWAITING_APPROVAL`, `COMPLETED`, `FAILED`, `CANCELLED`, `PARTIALLY_COMPLETED`), `task.plan_created`, `step.completed`, `evidence.added`, and `safety.warning`.
- **Evidence:** Inspected `task_runner.py` and `app.js`.
- **Missing Functionality:** `step.started` is omitted inside the dynamic loop (lines 151–310); no dedicated `research.*` progress events (`research.plan`, `research.source_retrieved`, `research.claims_extracted`, `research.verified`, `research.report_ready`); frontend `browserUrlDisplay` is not updated on `step.completed`.
- **Needs Modification:** **Yes** — emit accurate `step.started`, `memory.retrieved`, and `research.*` lifecycle events, and wire them cleanly in `frontend/app.js`.

