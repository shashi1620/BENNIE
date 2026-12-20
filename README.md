<div align="center">

<img src="docs/assets/readme/hero-banner.svg" alt="BENNIE — Intelligence, closer to the device. Local-First Autonomous Browser Agent" width="100%"/>

<br/><br/>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/brand/bennie-logo-dark.png"/>
  <source media="(prefers-color-scheme: light)" srcset="assets/brand/bennie-logo-light.png"/>
  <img src="assets/brand/bennie-logo-light.png" alt="BENNIE Official Logo" width="150"/>
</picture>

<p>
  <strong>Intelligence, closer to the device.</strong><br/>
  <sub>A local-first autonomous browser agent exploring on-device visual perception, DOM-first hybrid grounding, verified execution, and human-in-the-loop control.</sub>
</p>

<p>
  <a href="#overview">Overview</a> &nbsp;·&nbsp;
  <a href="#architecture">Architecture</a> &nbsp;·&nbsp;
  <a href="#hybrid-perception">Hybrid Perception</a> &nbsp;·&nbsp;
  <a href="#experimental-evaluation">Evaluation</a> &nbsp;·&nbsp;
  <a href="#interface-gallery">Screenshots</a> &nbsp;·&nbsp;
  <a href="#installation--setup">Setup</a> &nbsp;·&nbsp;
  <a href="#research-references">References</a> &nbsp;·&nbsp;
  <a href="#limitations--roadmap">Roadmap</a>
</p>

</div>

---

## Overview

**BENNIE** is a local-first autonomous browser agent built to translate natural-language instructions into structured browser plans, perceive live pages via Playwright, verify extracted evidence against user goals, recover deterministically from common failures, and pause cleanly for human approval on sensitive actions.

Rather than streaming every browser frame to remote cloud models or invoking heavy vision-language inference on every UI interaction, BENNIE executes **locally on consumer hardware** (validated on an Apple M1 with 8 GB unified memory) by pairing fast DOM inspection with conditional on-demand visual grounding served through Ollama.

### Research Problem

Autonomous web agents running on personal devices encounter four coupled engineering challenges:

1. **Cloud Dependency & Privacy Exposure:** Streaming full HTML snapshots, cookies, and screenshots to external APIs creates recurring cost, latency, and privacy risks for everyday desktop workflows.
2. **Selector Brittleness:** Purely DOM/selector-based automation breaks on unlabeled icon controls, dynamic Single-Page Application updates, and visually indistinguishable repeated cards.
3. **Consumer Memory Ceilings:** Running multimodal vision models alongside Chromium on an 8 GB unified-memory system introduces severe RAM contention and macOS swap thrashing when vision inference runs unconditionally.
4. **Silent Failure & Hallucinated Completion:** Without independent post-action checks, compact local models frequently mistake intermediate navigation steps for finished tasks.

### Proposed Solution & Local-First Philosophy

BENNIE is designed around **local authority first**:

- **On-Device Execution & State:** FastAPI orchestration, SQLite persistence (`bennie.db`), Playwright Chromium contexts, and Ollama models (`qwen2.5:3b`, `qwen2.5vl:3b`, `nomic-embed-text`) run entirely on the host machine. External search providers (Exa, Tavily, SerpAPI) and Open-Meteo weather queries are strictly opt-in or domain-scoped.
- **DOM-First Hybrid Perception:** Fast semantic DOM localization resolves standard controls in milliseconds, reserving `qwen2.5vl:3b` viewport analysis for low-confidence or visually ambiguous targets.
- **Evidence-Grounded Verification & Bounded Control:** Every action runs inside a closed verification loop with explicit user gates before external handoffs.

---

## Architecture

BENNIE separates reasoning, perception, grounding, safety governance, actuation, verification, recovery, and memory into **nine dedicated modules**:

<div align="center">
  <img src="docs/assets/readme/architecture-diagram.svg" alt="BENNIE Nine-Module Control Architecture" width="100%"/>
</div>

| Module | Role | Core Responsibility | Primary Code Location |
|---|---|---|---|
| **NEXUS** | Orchestration | Closed-loop task lifecycle (`TaskRunner`), isolation & WebSocket event streaming | [`backend/orchestration/task_runner.py`](backend/orchestration/task_runner.py) |
| **CORTEX** | Reasoning & Planning | Natural-language intent understanding, constraint extraction, clarification & planning | [`backend/planning/cortex.py`](backend/planning/cortex.py), [`backend/domain/cortex_integration.py`](backend/domain/cortex_integration.py) |
| **OCULUS** | Perception | Fast interactive DOM/ARIA extraction (`DOMExtractor`) & on-demand screenshot VLM inference (`VisionProvider`) | [`backend/perception/dom_extractor.py`](backend/perception/dom_extractor.py), [`backend/perception/vision_provider.py`](backend/perception/vision_provider.py) |
| **CROSSHAIR** | Grounding | Multi-tier element resolution (`ID → selector → fuzzy text → viewport bbox`) | [`backend/grounding/grounder.py`](backend/grounding/grounder.py) |
| **AEGIS** | Safety & Approval | SSRF checks, prompt-injection isolation, owner verification & human approval state machine | [`backend/safety/security.py`](backend/safety/security.py), [`backend/aegis/review_manager.py`](backend/aegis/review_manager.py) |
| **STRIKER** | Execution | Isolated per-task Playwright Chromium `BrowserContext` sessions & action primitives | [`backend/execution/browser.py`](backend/execution/browser.py), [`backend/execution/primitives.py`](backend/execution/primitives.py) |
| **VERDICT** | Verification | Evidence quality gate, goal-integrity scoring & honest `PARTIALLY_COMPLETED` / `FAILED` verdicts | [`backend/verification/verdict.py`](backend/verification/verdict.py), [`backend/verification/goal_integrity.py`](backend/verification/goal_integrity.py) |
| **PHOENIX** | Recovery | Bounded retry strategies, stale-target recovery & execution checkpoints | [`backend/verification/phoenix.py`](backend/verification/phoenix.py) |
| **RECALL** | Memory | SQLite persistence, semantic/lexical retrieval & credential redaction | [`backend/memory/`](backend/memory/), [`backend/database/repository.py`](backend/database/repository.py) |

---

## Core Subsystems

### DOM-First Hybrid Perception

<div align="center">
  <img src="docs/assets/readme/hybrid-perception.svg" alt="DOM-First Hybrid Perception Pipeline" width="100%"/>
</div>

1. **Deterministic DOM Pass (`Oculus` + `Crosshair`):** `DOMExtractor` serializes interactive elements, ARIA attributes, and bounding boxes, letting `GroundingResolver` match controls cleanly at sub-100 ms median latency without loading a VLM.
2. **Confidence-Gated Visual Fallback (`Oculus VisionProvider`):** When DOM grounding fails or returns confidence `< 0.5`, `VisionProvider` queries `qwen2.5vl:3b` on the rendered viewport screenshot and feeds predicted coordinates back into `Crosshair` bbox resolution.
3. **Implementation Boundary:** `VisionProvider` and hybrid fallback are implemented and evaluated in controlled grounding benchmarks; full live fallback wiring inside `TaskRunner` remains partially integrated.

### Chat Mode & Work Mode

| Dimension | Chat Mode | Work Mode |
|---|---|---|
| **Purpose** | Fast local Q&A and lightweight assistance | Multi-step autonomous browser research & extraction |
| **Browser Launch** | None — stays in pure text inference (`qwen2.5:3b` + heuristic fallback) | Launches isolated per-task Playwright `BrowserContext` |
| **Persistence** | Dedicated `chat_sessions` & `chat_messages` tables | Dedicated `tasks`, steps, evidence & `Verdict` artifacts |
| **Safety** | Never triggers browser navigation or Aegis browser handoffs | Enforces URL/SSRF gates, Aegis approval & session isolation |

### Human-in-the-Loop Approval (Aegis)

<div align="center">
  <img src="docs/assets/readme/human-approval.svg" alt="Aegis Human-in-the-Loop Approval Lifecycle" width="100%"/>
</div>

`AegisReviewManager` binds every sensitive preparation to an immutable SHA-256 `action_hash` and transitions through `DISCOVERED → VALIDATED → PREPARED → AWAITING_AUTHORIZED_USER → HANDED_OFF | CANCELLED | EXPIRED`. Upon confirmation, BENNIE opens the official destination in the user's browser with status `OUTCOME_UNVERIFIED`. BENNIE **does not** submit payments, complete commercial checkouts/bookings, store payment credentials, or bypass CAPTCHA/MFA prompts—users can take over any live tab at any time via **Browser Takeover**.

### Browser Execution, Verdict & Phoenix Recovery

- **Execution (`Striker`):** Runs Playwright actions (`navigate`, `click`, `type`, `scroll`, `extract_text`, modal/dropdown handling) inside isolated browser contexts with explicit per-owner API and WebSocket authorization.
- **Verification (`Verdict`):** Evaluates goal integrity against collected DOM/page evidence (`COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED`) instead of trusting raw LLM self-reports.
- **Recovery (`Phoenix`):** Intercepts repeated identical actions, transient connection resets, and stale bounding boxes using bounded retries and checkpoint state without infinite retry loops.

---

## Experimental Evaluation

Controlled element-grounding experiments ([`VISUAL_PERCEPTION_BENCHMARK_REPORT.md`](VISUAL_PERCEPTION_BENCHMARK_REPORT.md), [`BENNIE_EXPERIMENTAL_RESULTS.csv`](BENNIE_EXPERIMENTAL_RESULTS.csv)) evaluated **30 annotated target-identification cases** (`C01`–`C30`) on a deterministic Playwright-rendered `1280×800` testbed spanning 9 UI categories (buttons, hyperlinks, inputs, dropdowns, checkboxes, unlabeled icon-only SVG buttons, visually similar cards/rows, dynamic modals/banners, and visual-context elements) on **Apple M1 (8 GB unified memory)**.

<div align="center">
  <img src="docs/assets/readme/experimental-results.svg" alt="Controlled Grounding Accuracy and Latency Benchmark" width="100%"/>
</div>

| Metric | DOM-Only (`n = 30`) | Hybrid DOM + Vision (`n = 30`) | Delta / Notes |
|---|---:|---:|---|
| **Grounding Accuracy** | **66.7%** (`20 / 30`) | **76.7%** (`23 / 30`) | **+10.0 percentage points** |
| **Visual Fallback Invocation** | `0 / 30` (`0.0%`) | **`7 / 30`** (`23.3%`) | Triggered only on DOM miss / `< 0.5` confidence |
| **Mean Latency** | **93.03 ms** | **17.24 s** (`17,242.75 ms`) | Lifted by 7 slow on-device VLM calls (`26.6–91.2 s`) |
| **Median Latency** | **61.68 ms** | **120.10 ms** | Preserves sub-second responsiveness on standard DOM |
| **Experimental Hardware** | Apple M1, 8 GB unified memory | Apple M1, 8 GB unified memory | `qwen2.5:3b` + `qwen2.5vl:3b` via Ollama |

> **Scope Clarification:** These metrics measure **controlled single-step element grounding** on a `1280×800` HTML testbed, **not** overall autonomous end-to-end task completion rates on open websites.

### Accuracy–Latency Trade-Off

- **Why DOM-first matters:** Semantic controls (labeled buttons, links, inputs, dropdowns, checkboxes) resolve with `100%` accuracy in `< 100 ms`, keeping the hybrid **median latency at `120.10 ms`**.
- **Where visual grounding helps:** Conditional `qwen2.5vl:3b` fallback lifted accuracy by **+10.0 percentage points**, recovering unlabeled icon buttons (`C19`, `C22`) and visual-context cards (`C28`) where DOM-only scored `0/4` on icon-only controls.
- **Why mean latency jumps to 17.24 s:** Loading and running `qwen2.5vl:3b` (~3.2 GB) alongside `qwen2.5:3b` (~1.9 GB) and Chromium on 8 GB unified memory induces swap pressure, costing `26.6 s–91.2 s` per VLM fallback call.
- **Remaining failure case:** Visually similar repeated controls (`C23`–`C25`, such as `"Add to Cart"` across sibling cards) can produce high lexical DOM confidence on the wrong sibling and bypass visual fallback.

### Offline Validation Summary

Offline validation runs were executed with paid search API keys cleared (`EXA_API_KEY="" TAVILY_API_KEY="" SERPAPI_API_KEY=""`) across distinct pytest suites:

- **WebSocket & Auth Gate Verification (Post-Fix):** `test_phase8_5_extension_visual_and_isolation.py::test_websocket_task_owner_isolation_sync` and `test_part_a_auth_gate.py::test_part_a_websocket_rejects_unauthenticated` — **2 passed, 0 failed** (after fixing `websocket_task_endpoint` to reject unregistered-in-DB `ws_manager` owner mismatches and check DB owners even when in-memory cache is empty).
- **Mode Isolation, Auth & Domain Suites:** `test_unit.py`, `test_part_a_auth_gate.py`, `test_parts_bc_mode_and_chat.py`, `test_parts_def_work_isolation_result.py`, `test_phase6_5_reliability.py`, `test_phase7_optimization.py`, `test_phase8_5_goal_integrity.py`, `test_phase9_security_and_release.py`, `test_dynamic_execution.py`, `test_shopping_domain.py`, `test_aegis_hil.py`, and `test_human_in_the_loop_integration.py` — passed cleanly in offline runs.
- **Known Pre-Existing Suite Failures (Reported Openly):**
  - `test_phase8_5_extension_visual_and_isolation.py::test_concurrent_browser_task_isolation_and_ownership_authorization`: Both concurrent `TaskRunner` instances stay strictly isolated (`Site A` vs `Site B`), but strict structured-deliverable gating sets status to `PARTIALLY_COMPLETED` instead of `COMPLETED`.
  - `test_task_isolation.py::TestTaskIsolation::test_pause_resume_task`: Mocked two-step plan completes immediately (`COMPLETED`) before post-resume `EXECUTING` assertion (`7/8` passed in `test_task_isolation.py`).
  - `test_phase8_5_scheduler_reliability.py` (3 tests) and `test_phase8_automations_and_routing.py` (`test_phase8_safe_recurring_scheduler_and_notifications`): Pre-existing automation runner status expectations (`PARTIALLY_COMPLETED` / `FAILED` vs `COMPLETED`).

---

## Technology Stack

| Layer | Technologies |
|---|---|
| **Backend & API** | Python 3.11+ (tested on 3.13), FastAPI, Uvicorn, Pydantic, `httpx`, WebSockets |
| **Browser Engine** | Playwright, Chromium |
| **Local AI (Ollama)** | `qwen2.5:3b` (reasoning & Chat Mode), `qwen2.5vl:3b` (visual perception), `nomic-embed-text` (embeddings) |
| **Persistence & Orchestration** | SQLite (`aiosqlite`), SQLAlchemy, Alembic, LangGraph, LangChain Core, ChromaDB |
| **Frontend & Extension** | HTML5, CSS3, Vanilla JavaScript ([`frontend/`](frontend/)), Manifest V3 Chrome Extension ([`extension/`](extension/)) |
| **External Data Providers (Optional)** | Exa, Tavily, SerpAPI (API-key gated), Open-Meteo (weather forecasts) |
| **Testing** | Pytest, `pytest-asyncio` |

---

## Installation & Setup

### Prerequisites

- **OS:** macOS or Linux (validated on Apple Silicon M1, 8 GB RAM)
- **Python:** 3.11 or newer
- **Ollama:** Download and start the local daemon from [ollama.com](https://ollama.com/) (`ollama serve`)

### 1. Clone and Create a Virtual Environment

```bash
git clone https://github.com/shashi1620/BENNIE.git
cd BENNIE
python3 -m venv .venv
source .venv/bin/activate
```

### 2. Install Python Dependencies and Playwright Chromium

```bash
pip install -r requirements.txt
python3 -m playwright install chromium
```

### 3. Download Local Ollama Models

```bash
ollama pull qwen2.5:3b
ollama pull qwen2.5vl:3b
ollama pull nomic-embed-text
```

### 4. Configure Environment Variables

```bash
cp .env.example .env
```

Default local mode initializes SQLite (`data/database/bennie.db`) automatically on startup via `init_db()`. Edit `.env` only if you wish to add optional search keys (`EXA_API_KEY`, `TAVILY_API_KEY`, `SERPAPI_API_KEY`) or enable live vision inference (`BENNIE_VISION_ENABLED=true`).

### 5. Launch BENNIE

```bash
python3 run.py
```

- **Web Interface:** `http://127.0.0.1:8000/`
- **OpenAPI Docs:** `http://127.0.0.1:8000/docs`
- **Health Endpoint:** `http://127.0.0.1:8000/api/health`

*(Optional validation command without consuming paid search credits:)*

```bash
EXA_API_KEY="" TAVILY_API_KEY="" SERPAPI_API_KEY="" python3 -m pytest -q backend/tests/test_unit.py backend/tests/test_phase9_security_and_release.py backend/tests/test_part_a_auth_gate.py
```

---

## Example Tasks

- **Education:** `"Find official Python asyncio documentation and summarize its core primitives."`
- **Shopping Discovery:** `"Find 3 mechanical keyboards under ₹5,000 and compare their switch types and key features."`
- **Research:** `"Compare SQLite and PostgreSQL for local desktop applications with verifiable citations."`
- **Weather:** `"What is the current weather and 3-day forecast in Bengaluru?"`
- **Human-in-the-Loop Approval:** `"Prepare a comparison summary for a USB-C hub under ₹2,000 and pause for my approval before opening the official product page."`

---

## Interface Gallery

All screenshots below are captured directly from the local BENNIE web workspace:

<table>
  <tr>
    <td width="50%">
      <img src="docs/phase9/screenshots/01_home.png" alt="BENNIE Home Workspace"/>
      <p align="center"><sub><strong>Home Workspace</strong> — Mode entry, quick prompts & local connection status</sub></p>
    </td>
    <td width="50%">
      <img src="docs/phase6_5/screenshots/05_real_website_workspace.png" alt="Live Work Mode Execution and Verified Citations"/>
      <p align="center"><sub><strong>Work Mode Execution</strong> — Live browser pane, execution plan & citation trail</sub></p>
    </td>
  </tr>
  <tr>
    <td width="50%">
      <img src="docs/phase6_5/screenshots/04_browser_takeover.png" alt="Manual Browser Takeover State"/>
      <p align="center"><sub><strong>Browser Takeover</strong> — Active tab control handover to human operator</sub></p>
    </td>
    <td width="50%">
      <img src="docs/phase9/screenshots/06_memory.png" alt="Persistent Memory Inspector"/>
      <p align="center"><sub><strong>Recall Memory Inspector</strong> — Categorized SQLite memory with provenance & redaction</sub></p>
    </td>
  </tr>
</table>

---

## Project Structure

```text
BENNIE/
├── run.py                           # FastAPI + Desktop UI server entrypoint
├── .env.example                     # Safe placeholder environment template
├── .gitignore                       # Excludes secrets, DBs, logs, PDFs & caches
├── requirements.txt                 # Python dependencies
├── pytest.ini                       # Pytest configuration
├── assets/                          # Brand logos and UI reference assets
├── backend/
│   ├── aegis/                       # Human-in-the-loop review & approval manager
│   ├── agents/                      # LangGraph specialist agents & checkpoints
│   ├── api/                         # FastAPI routes, auth, diagnostics & WebSockets
│   ├── automations/                 # Scheduled & conditional automation engine
│   ├── core/                        # Settings and 8 GB hardware resource budgets
│   ├── database/                    # SQLite schema, migrations & repositories
│   ├── execution/                   # Playwright BrowserManager, primitives & navigation
│   ├── grounding/                   # Crosshair multi-strategy target grounding
│   ├── memory/                      # Recall memory storage, retrieval & sanitization
│   ├── models/                      # Ollama LLM/VLM providers & model routing
│   ├── orchestration/               # Nexus TaskRunner closed-loop coordinator
│   ├── perception/                  # Oculus DOMExtractor & VisionProvider
│   ├── planning/                    # Cortex intent classification & task planning
│   ├── research/                    # Evidence pipeline & search provider adapters
│   ├── safety/                      # Security, SSRF & prompt-injection guards
│   ├── schemas/                     # Typed Pydantic task, action & verdict schemas
│   ├── verification/                # Verdict quality gate & Phoenix recovery
│   ├── flights/ & hotels/ & weather/# Domain search & Open-Meteo adapters
│   └── tests/                       # Offline, security & domain test suites
├── docs/
│   ├── assets/readme/               # Lightweight SVG hero, architecture & result assets
│   └── ...                          # Phase evaluation reports, screenshots & research notes
├── extension/                       # Optional Manifest V3 Chrome handover extension
├── frontend/                        # Web UI (index.html, app.js, styles.css)
├── research/                        # Bibliography (REFERENCES.md) & literature analyses
├── research_charts/                 # Benchmark SVG exports
├── VISUAL_PERCEPTION_BENCHMARK_REPORT.md
├── BENNIE_EXPERIMENTAL_RESULTS.csv
└── BENNIE_ARCHITECTURE_VALIDATION.md
```

---

## Research References

Third-party research PDFs are excluded from version control to respect publisher copyrights. Complete citations, authors, DOIs, official publication URLs, and architectural mappings for all **22 reference papers** are documented in:

- **[`research/REFERENCES.md`](research/REFERENCES.md)** — Verified bibliography with DOIs and official links
- [`research/RESEARCH_ANALYSIS.md`](research/RESEARCH_ANALYSIS.md) — Synthesis across architecture, visual grounding, verification, structured generation, and agent security
- [`research/RESEARCH_TO_IMPLEMENTATION_MAP.md`](research/RESEARCH_TO_IMPLEMENTATION_MAP.md) — Literature-to-module design mapping
- [`docs/research/research_inventory.md`](docs/research/research_inventory.md) — Catalog inventory and paper analysis index

---

## Contributors

- **Maintainer & Commit Attribution:** [`shashi1620`](https://github.com/shashi1620)
- **Research Acknowledgments:** Literature analyses in [`research/REFERENCES.md`](research/REFERENCES.md) and [`docs/research/research-analysis/`](docs/research/research-analysis/) synthesize published academic research by their respective authors. Additional project contributors and supervisors can be explicitly credited here upon mutual confirmation.

---

## Limitations & Roadmap

### Current Limitations

1. **8 GB RAM Memory Pressure:** Running `qwen2.5:3b` (~1.9 GB), `qwen2.5vl:3b` (~3.2 GB), and Chromium concurrently causes swap pressure on 8 GB Apple Silicon systems, resulting in `26.6–91.2 s` per VLM invocation.
2. **Partial Live Hybrid Vision Wiring:** `VisionProvider` (`qwen2.5vl:3b`) is implemented and evaluated in the 30-case benchmark, but full live target-resolution fallback inside `TaskRunner` remains partially integrated.
3. **Visually Similar Repeated Controls:** Confidence-gated DOM matching can assign high lexical confidence to duplicate button labels (e.g., sibling `"Add to Cart"` cards) without triggering visual disambiguation.
4. **External Search & Anti-Bot Gates:** Open-web discovery degrades without optional `EXA_API_KEY` / `TAVILY_API_KEY` / `SERPAPI_API_KEY` credentials, and Cloudflare/CAPTCHA/authenticated gates require manual browser takeover.
5. **Strict End-to-End Task Variance & Legacy Helper Scripts:** Live site structural diversity yields honest `PARTIALLY_COMPLETED` / `FAILED` outcomes on unfamiliar workflows, and a few standalone root evaluation scripts (`test_runner*.py`, `scripts/evaluate_phase*.py`) contain historical paths and are not portable out of the box.

### Future Roadmap

- Complete end-to-end live `VisionProvider` coordinate fallback integration inside `TaskRunner` with duplicate-label ambiguity triggers (`C23`–`C25` class).
- Resolve pre-existing deliverable-gating alignment in `test_phase8_5_scheduler_reliability.py` and `test_concurrent_browser_task_isolation_and_ownership_authorization`.
- Benchmark quantized smaller VLM candidates and speculative DOM-disambiguation heuristics to trim hybrid tail latency on 8 GB edge hardware.
- Formalize contributor consensus on an explicit open-source or academic software license.

---

## License

This repository is currently **unlicensed** (`All Rights Reserved`) pending contributor agreement on licensing terms.
