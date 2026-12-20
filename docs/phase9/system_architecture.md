# Bennie — System Architecture (Phase 9)

Bennie ("Make it happen.") is a local-first autonomous browser agent built around a closed-loop execution architecture where **the live browser state is the source of truth**.

```text
User Request (Web UI / REST / Extension)
   │
   ▼
TaskAnalyst & Planner (backend/planning/planner.py)
   │  └─ Intent classification, URL extraction, subtask decomposition
   ▼
TaskRunner Closed Loop (backend/orchestration/task_runner.py)
   ├── Memory Retrieval (backend/memory/memory_manager.py)
   ├── BrowserManager & Isolated Contexts (backend/execution/browser.py)
   ├── DOMExtractor & Element Grounding (backend/perception/, backend/grounding/)
   ├── ModelRouter (backend/models/router.py)
   │     ├─ Primary: APIModelProvider (Ollama qwen2.5:3b or OpenAI-compatible)
   │     └─ Fallback: LocalHeuristicProvider (deterministic local planner)
   ├── SecurityGuard & Risk Approval (backend/safety/security.py)
   ├── BrowserPrimitives Dispatch (backend/execution/primitives.py)
   ├── VerificationEngine & GoalIntegrityEvaluator (backend/verification/)
   └── SQLite Persistence & WebSocket Stream (backend/database/, backend/api/websocket.py)
```

## Core Subsystems
- **Execution & Isolation (`backend/execution/`):** Playwright Chromium with per-task isolated `BrowserContext`/`Page` sessions (`session_id=task_id`), event-loop lifecycle guards, coordinate verification (`document.elementFromPoint` + scroll drift checks), and download path containment.
- **Goal Integrity (`backend/verification/goal_integrity.py`):** Evaluates `action_success`, `evidence_validity` (`VALID | INSUFFICIENT | OFF_TOPIC`), and `goal_satisfaction` (`SATISFIED | PARTIAL | MISMATCHED | UNSATISFIED`) against the immutable user instruction before allowing `COMPLETED`.
- **Memory (`backend/memory/`):** SQLite-backed 5-category memory (`user_preference`, `task_history`, `procedural_knowledge`, `failure_recovery`, `website_observation`) with secret redaction, freshness TTL, model-compatibility checks, and Ollama semantic embeddings with lexical fallback.
- **Research (`backend/research/`):** Multi-source retrieval, claim extraction, contradiction detection, and citation verification.
- **Automations (`backend/automations/`):** SQLite-persisted recurring/daily/conditional scheduler with `zoneinfo` DST support, execution leases, duplicate-slot prevention, missed-run policies, global pause, and emergency stop.
- **Companion Extension (`extension/`):** Manifest V3 local-only tab handover with explicit user approval (`user_approved=true`) and URL token redaction.

