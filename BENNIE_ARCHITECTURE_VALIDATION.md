# BENNIE — Architecture Validation

**Project:** BENNIE  
**Architecture:** Nine-Module Local-First Autonomous Web Agent (`bf5a5b8a`)

---

## 1. Nine-Module Implementation Status

| Module | Domain | Actual Code Location | Implementation Status |
|---|---|---|---|
| **Nexus** | Intelligence & Coordination | `backend/orchestration/task_runner.py` | **IMPLEMENTED** — Task lifecycle, WebSocket events, fast-path & dynamic execution |
| **Cortex** | Intelligence & Coordination | `backend/planning/cortex.py`, `backend/domain/cortex_integration.py` | **IMPLEMENTED** — Intent understanding, decomposition, Ollama `qwen2.5:3b` + heuristic fallback |
| **Oculus** | Perception & Observation | `backend/perception/dom_extractor.py`, `backend/perception/vision_provider.py`, `backend/execution/universal_navigator.py` | **IMPLEMENTED (DOM)** / **PARTIALLY IMPLEMENTED (Live Vision Fallback)** — DOM extraction & screenshots active in `TaskRunner`; `VisionProvider` (`qwen2.5vl:3b`) implemented and benchmarked, `BrowserPrimitives` verification hooks present, full target-resolution fallback not yet wired into `TaskRunner` |
| **Crosshair** | Perception & Grounding | `backend/grounding/grounder.py` | **IMPLEMENTED** — ID → selector → fuzzy text → adaptive coordinate fallback |
| **Aegis** | Safety & Governance | `backend/safety/security.py` | **IMPLEMENTED** — URL validation, approval boundaries for checkout/payment/submit |
| **Striker** | Execution & Reliability | `backend/execution/browser.py`, `backend/execution/primitives.py` | **IMPLEMENTED** — Playwright Chromium management & action primitives |
| **Verdict** | Execution & Reliability | `backend/verification/verdict.py`, `backend/orchestration/task_runner.py` (`_final_verification`), `backend/schemas/task.py` (`validate_evidence_text`) | **IMPLEMENTED** — Universal evidence quality gate, subject×dimension matrix verification, honest `PARTIALLY_COMPLETED`/`FAILED` enforcement |
| **Phoenix** | Execution & Reliability | `backend/verification/phoenix.py` | **IMPLEMENTED** — Recovery & checkpoint restoration |
| **Recall** | Memory & Learning | `backend/memory/`, `backend/database/repository.py` | **IMPLEMENTED** — SQLite task/evidence persistence, Chroma/hybrid memory retrieval |

---

## 2. Implemented Perception Workflow

```mermaid
flowchart LR
    U["User NL Instruction"] --> C["Cortex (qwen2.5:3b Intent & Plan)"]
    C --> N["Nexus (TaskRunner)"]
    N --> S["Striker (Playwright Chromium)"]
    S --> O["Oculus DOMExtractor + Screenshot"]
    O --> X["Crosshair GroundingResolver (ID / Selector / Text)"]
    X -->|"Conf >= 0.5"| A["Aegis Safety Check & Action"]
    X -.->|"Fallback (Benchmarked; Partial in Live Loop)"| V["Oculus VisionProvider (qwen2.5vl:3b)"]
    V -.->|"BBox Center Coords"| X
    A --> VR["Verdict (validate_evidence_text + Matrix Audit)"]
    VR --> RC["Recall (SQLite) & Result Card"]
```

![Hybrid Vision Fallback and Live Outcomes](research_charts/fallback_and_outcomes.svg)
