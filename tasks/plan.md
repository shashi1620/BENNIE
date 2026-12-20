# Implementation Plan: BENNIE 2.0 Phase 2-4 + General-Purpose Autonomous Web Agent Completion

Source spec: User's comprehensive requirements for completing BENNIE 2.0

## Overview
Complete the remaining implementation of BENNIE 2.0 to achieve a fully functional general-purpose autonomous web agent. The system currently has Phase 1 implemented and verified (302/304 tests passing), with audit-documented gaps in: domain intelligence/knowledge expansion (150-domain taxonomy), autonomous web execution on unfamiliar sites, Chat/Work modes, professional dashboard, browser reliability, and integrated validation. This plan addresses all gaps systematically.

## Architecture Decisions
- **Preserve existing 5-domain / 9-module architecture** — no new agents or renames
- **Extend Cortex semantic understanding** for general-purpose task analysis (already partially done)
- **Build domain intelligence system** with 150-domain taxonomy, ChromaDB embeddings, autonomous knowledge expansion
- **Implement semantic discovery & navigation** for unknown websites (no hardcoded selectors)
- **Two operating modes**: Chat Mode (local LLM) and Work Mode (full browser execution)
- **Dashboard cleanup** per spec: remove Research/Memory/Apps/Automations from sidebar, keep Browser/Observability/Settings/Chats/Tasks
- **Demo Signup** with backend persistence and validation
- **Task isolation** with independent browser contexts, approval boundaries, duplicate prevention

## Task List

### Phase 1: Domain Intelligence & Knowledge Expansion (Priority 2)

- [ ] **Task 1**: Create domain taxonomy with 150 named domains across 15 categories
  - **Description**: Implement `backend/domain/taxonomy.py` with complete 150-domain taxonomy from original Bennie master campaign
  - **Acceptance criteria**:
    - [ ] 15 categories with 150 total domains defined
    - [ ] `get_domain_by_id()`, `get_domains_by_category()` functions work
    - [ ] Domain IDs follow consistent naming (kebab-case)
  - **Verification**: Unit test validates 150 domains, 15 categories
  - **Dependencies**: None
  - **Files**: `backend/domain/taxonomy.py`, `backend/tests/test_domain_taxonomy.py`
  - **Estimated scope**: Medium

- [ ] **Task 2**: Implement DomainProfile structure and DomainProfileRegistry
  - **Description**: Create structured domain profiles with concepts, terminology, tools, standards, authoritative sources, embeddings
  - **Acceptance criteria**:
    - [ ] `DomainProfile` dataclass with all required fields
    - [ ] `DomainProfileRegistry` with register/get/list methods
    - [ ] Initial profiles for at least 20 core domains populated with real data
    - [ ] ChromaDB integration for semantic retrieval
  - **Verification**: Test creates registry, adds profiles, retrieves by semantic query
  - **Dependencies**: Task 1
  - **Files**: `backend/domain/profiles.py`, `backend/domain/chroma_integration.py`, `backend/tests/test_domain_profiles.py`
  - **Estimated scope**: Large

- [ ] **Task 3**: Implement autonomous knowledge expansion pipeline
  - **Description**: When task requires unfamiliar knowledge, identify gap → discover sources → research → extract → validate → store → embed → retrieve
  - **Acceptance criteria**:
    - [ ] `KnowledgeExpander` class with `expand_for_task()` method
    - [ ] Integrates with Cortex to detect knowledge gaps from understanding
    - [ ] Uses SearchProviderManager for source discovery
    - [ ] Stores new knowledge in DomainProfileRegistry + ChromaDB
    - [ ] Retrieves newly acquired knowledge within same task execution
  - **Verification**: Integration test with unfamiliar subdomain (e.g., "quantum computing error correction")
  - **Dependencies**: Task 2
  - **Files**: `backend/domain/knowledge_expander.py`, `backend/tests/test_knowledge_expansion.py`
  - **Estimated scope**: Large

- [ ] **Task 4**: Integrate domain intelligence with Cortex planner
  - **Description**: Cortex uses domain profiles for planning, constraint extraction, and tool selection
  - **Acceptance criteria**:
    - [ ] `DomainAwareCortex` wraps/plans with CortexPlanner
    - [ ] Domain profiles inform required_capabilities, expected_deliverables, risk_indicators
    - [ ] Cross-domain reasoning works (multiple domains in single task)
  - **Verification**: Test with multi-domain task (e.g., "AI in cybersecurity for healthcare")
  - **Dependencies**: Task 2, Task 3
  - **Files**: `backend/domain/cortex_integration.py`, `backend/tests/test_domain_aware_cortex.py`
  - **Estimated scope**: Medium

### Checkpoint: Domain Intelligence Foundation
- [ ] All domain taxonomy tests pass (150 domains, 15 categories)
- [ ] Domain profiles created and retrievable via ChromaDB
- [ ] Knowledge expansion works for unseen subdomain
- [ ] Cortex uses domain profiles for at least 3 test tasks

### Phase 2: General-Purpose Web Execution Capabilities (Priority 1)

- [ ] **Task 5**: Implement semantic target discovery for unknown websites
  - **Description**: Replace hardcoded KNOWN_DOMAINS with dynamic discovery using search + browser inspection
  - **Acceptance criteria**:
    - [ ] `SemanticTargetDiscoverer` discovers relevant sites for any query
    - [ ] Uses multiple search providers (Google, Bing, DuckDuckGo)
    - [ ] Ranks results by authority/credibility signals
    - [ ] No website-specific hardcoded selectors
  - **Verification**: Test discovers sites for 5 unseen domains (e.g., "renewable energy policy", "university admissions")
  - **Dependencies**: Task 1 (taxonomy for domain classification)
  - **Files**: `backend/research/semantic_discovery.py`, `backend/tests/test_semantic_discovery.py`
  - **Estimated scope**: Large

- [ ] **Task 6**: Build general-purpose browser navigation & perception
  - **Description**: Unified navigation that works on any site using DOM + accessibility + visual grounding
  - **Acceptance criteria**:
    - [ ] `UniversalNavigator` handles pagination, menus, search forms, dynamic content
    - [ ] `DOMExtractor` + `VisionProvider` for element grounding
    - [ ] Recovers from missing elements, page changes, navigation failures
    - [ ] Maintains browser context across multi-page sessions
  - **Verification**: Navigate 3 unfamiliar sites (docs, e-commerce, university) and extract info
  - **Dependencies**: None (extends existing `execution/browser.py`, `perception/*`)
  - **Files**: `backend/execution/universal_navigator.py`, `backend/execution/browser.py` (enhance), `backend/tests/test_universal_navigation.py`
  - **Estimated scope**: Large

- [ ] **Task 7**: Implement evidence-based extraction & research pipeline
  - **Description**: Extract structured evidence with source attribution, cross-check claims, detect contradictions
  - **Acceptance criteria**:
    - [ ] `EvidenceExtractor` extracts claims with verbatim excerpts + source URLs
    - [ ] `CrossChecker` verifies claims against ≥2 independent sources
    - [ ] Contradiction detection with explicit documentation
    - [ ] Uncertainty preserved in output (not fabricated)
  - **Verification**: Research task on controversial topic produces verified/partially-supported/contradicted labels
  - **Dependencies**: Task 5, Task 6
  - **Files**: `backend/research/evidence_pipeline.py`, `backend/tests/test_evidence_pipeline.py`
  - **Estimated scope**: Large

- [ ] **Task 8**: Build dynamic multi-step execution with replanning
  - **Description**: TaskRunner executes dynamic subtask DAG with recovery, verification, goal integrity evaluation
  - **Acceptance criteria**:
    - [ ] Subtasks dynamically composed from Cortex understanding (not fixed templates)
    - [ ] Phoenix recovery triggered on verification failures
    - [ ] GoalIntegrityEvaluator runs every N steps, produces recovery hints
    - [ ] Max 2 recoveries, then PARTIALLY_COMPLETED or FAILED honestly
  - **Verification**: Complex task with injected failure recovers and completes
  - **Dependencies**: Task 6, Task 7
  - **Files**: `backend/orchestration/task_runner.py` (enhance), `backend/verification/engine.py`, `backend/tests/test_dynamic_execution.py`
  - **Estimated scope**: Large

- [ ] **Task 9**: Implement deliverable generation for multiple formats
  - **Description**: Generate Markdown, PDF, CSV, Excel, JSON, HTML from research results
  - **Acceptance criteria**:
    - [ ] `DeliverableGenerator` supports all 7 formats
    - [ ] Citations, cross-check results, limitations included
    - [ ] Format chosen based on user request (not hardcoded)
    - [ ] Files validated after generation (checksum, readability)
  - **Verification**: Single research task produces 3 different format outputs
  - **Dependencies**: Task 7
  - **Files**: `backend/deliverables/generator.py` (enhance), `backend/tests/test_deliverables.py`
  - **Estimated scope**: Medium

### Checkpoint: General-Purpose Execution
- [ ] Semantic discovery finds sources for 5 unseen domains
- [ ] Universal navigation works on 3 unfamiliar site types
- [ ] Evidence pipeline produces verified claims with citations
- [ ] Dynamic execution completes multi-step task with recovery
- [ ] Deliverables generated in 3+ formats validated

### Phase 3: Chat Mode, Work Mode & Dashboard (Priority 3)

- [ ] **Task 10**: Implement Chat Mode (local-first conversation)
  - **Description**: Handle greetings, explanations, general questions without browser execution
  - **Acceptance criteria**:
    - [ ] `/api/chat` endpoint for conversational requests
    - [ ] Uses local Ollama (qwen2.5:3b) for responses
    - [ ] No browser launch, no task creation for pure chat
    - [ ] Maintains conversation context via Recall memory
  - **Verification**: Chat session with 5 turns, no browser activity
  - **Dependencies**: None (new endpoint)
  - **Files**: `backend/api/routes.py` (add chat endpoint), `backend/agents/chat_agent.py`, `frontend/app.js` (mode toggle), `backend/tests/test_chat_mode.py`
  - **Estimated scope**: Medium

- [ ] **Task 11**: Implement Work Mode (outcome-oriented execution)
  - **Description**: Full research/browser/execution pipeline for outcome requests
  - **Acceptance criteria**:
    - [ ] Mode detection via Cortex semantic analysis (not keywords)
    - [ ] Work Mode triggers full TaskRunner pipeline
    - [ ] Clear visual distinction in UI (mode badge, composer hints)
    - [ ] Seamless switch between modes
  - **Verification**: Same phrasing "compare X" triggers Work Mode, "what is X" triggers Chat Mode
  - **Dependencies**: Task 10
  - **Files**: `backend/api/routes.py`, `backend/planning/cortex.py` (intent detection), `frontend/app.js`, `backend/tests/test_work_mode.py`
  - **Estimated scope**: Medium

- [ ] **Task 12**: Clean up dashboard UI per specification
  - **Description**: Remove Research/Memory/Apps/Automations from sidebar; refine Browser/Observability/Settings/Chats/Tasks
  - **Acceptance criteria**:
    - [ ] Sidebar shows only: Home, Chats, Tasks, Browser, Observability, Settings
    - [ ] Browser page shows live tabs, session status, takeover control
    - [ ] Observability has 4 panes: Metrics, Trace, Replay, Diagnostics
    - [ ] Settings shows routing policy, hardware profile, model status
    - [ ] Technical Details toggle hides internal planning clutter
  - **Verification**: Visual inspection + automated UI tests for nav items
  - **Dependencies**: None (frontend only)
  - **Files**: `frontend/index.html`, `frontend/styles.css`, `frontend/app.js`, `frontend/tests/test_dashboard.py`
  - **Estimated scope**: Large

- [ ] **Task 13**: Implement Demo Signup with backend persistence
  - **Description**: Top-right Demo Signup button → modal → validation → database storage
  - **Acceptance criteria**:
    - [ ] Modal collects: Full Name (req), Email (req), Organization (opt), Use Case (opt)
    - [ ] Backend validates email format, required fields
    - [ ] Stores in database (new `demo_signups` table)
    - [ ] Returns success/failure, no fake success
    - [ ] No passwords collected
  - **Verification**: Submit form → verify DB record → verify email validation rejects invalid
  - **Dependencies**: Task 12 (modal in frontend)
  - **Files**: `backend/database/models.py` (add DemoSignupDB), `backend/database/migration.py`, `backend/api/routes.py` (add /demo/signup), `frontend/index.html` (modal exists), `frontend/app.js` (form handler), `backend/tests/test_demo_signup.py`
  - **Estimated scope**: Medium

- [ ] **Task 14**: Implement task isolation & approval controls
  - **Description**: New Task clears workspace only; each task has independent browser context, approval state, timeline
  - **Acceptance criteria**:
    - [ ] New Task button clears active workspace, preserves history
    - [ ] Each task: unique ID, browser context, WS subscription, approval state
    - [ ] Approval required for: purchases, payments, sending, publishing, account changes, deletion
    - [ ] Read-only research auto-executes
    - [ ] Approval enforced by backend (not just frontend)
    - [ ] Rejection prevents execution, new approval needed if action changes
  - **Verification**: Two concurrent tasks don't share screenshots/results; approval flow blocks payment action
  - **Dependencies**: Task 12 (New Task button)
  - **Files**: `backend/orchestration/task_runner.py`, `backend/api/websocket.py`, `backend/safety/security.py`, `frontend/app.js`, `backend/tests/test_task_isolation.py`
  - **Estimated scope**: Large

### Checkpoint: Product Experience
- [ ] Chat Mode handles 5-turn conversation without browser
- [ ] Work Mode executes research task end-to-end
- [ ] Dashboard sidebar has exactly 6 items
- [ ] Demo Signup persists to database with validation
- [ ] Task isolation verified with concurrent tasks
- [ ] Approval blocks state-changing action

### Phase 4: Integrated Validation & Benchmark (Priority 4)

- [ ] **Task 15**: Build generalization benchmark suite (100-150 test cases)
  - **Description**: Evaluation suite across 12 capability families with unseen variations
  - **Acceptance criteria**:
    - [ ] 100+ natural-language prompts across 12 families
    - [ ] Unseen test cases (not used during implementation)
    - [ ] Variations: wording, subjects, sites, layouts, formats, constraints
    - [ ] Scoring: PASS/PARTIAL/FAIL/BLOCKED/NOT_TESTED with evidence
  - **Verification**: Run benchmark, document results
  - **Dependencies**: All prior phases
  - **Files**: `backend/tests/benchmark/`, `scripts/run_benchmark.py`, `docs/benchmark_results.md`
  - **Estimated scope**: Large

- [ ] **Task 16**: Run end-to-end validation on real websites
  - **Description**: Execute 20 acceptance tests covering all critical paths
  - **Acceptance criteria**:
    - [ ] Normal conversation (Chat Mode)
    - [ ] Multi-source research with verification
    - [ ] Domain knowledge retrieval + expansion
    - [ ] Cross-domain reasoning
    - [ ] File generation (3 formats)
    - [ ] Real browser activity + screenshots
    - [ ] Sensitive action approval
    - [ ] Task isolation
    - [ ] Duplicate prevention
    - [ ] Unfamiliar website navigation (3+ sites)
    - [ ] Research paper extraction
    - [ ] Multi-page navigation
    - [ ] Missing element recovery
    - [ ] Unseen task generalization (5+)
  - **Verification**: All 20 tests pass with evidence
  - **Dependencies**: Task 15
  - **Files**: `scripts/validate_final.py`, `docs/final_acceptance_report.md`
  - **Estimated scope**: Large

- [ ] **Task 17**: Resource validation on M1 8GB
  - **Description**: Verify memory/CPU stay within bounds during benchmark
  - **Acceptance criteria**:
    - [ ] Peak RSS < 6GB during heaviest task
    - [ ] No memory leaks over 10 sequential tasks
    - [ ] Browser contexts ≤ 3, tabs ≤ 5 per context
    - [ ] Model loading lazy, LRU eviction works
  - **Verification**: Resource monitor logs during benchmark run
  - **Dependencies**: Task 16
  - **Files**: `backend/core/resource_monitor.py`, `scripts/resource_stress_test.py`
  - **Estimated scope**: Medium

### Checkpoint: Final Validation
- [ ] Benchmark suite runs, results documented
- [ ] 20 acceptance tests pass on real websites
- [ ] Resource usage within M1 8GB limits
- [ ] Final delivery report generated

## Risks and Mitigations

| Risk | Impact | Mitigation |
|------|--------|------------|
| Domain knowledge expansion too slow | High | Implement async background expansion, cache embeddings aggressively |
| Unknown site navigation fails on complex SPA | High | Vision grounding fallback, increase timeout budget, Phoenix recovery |
| Chat/Work mode confusion | Medium | Clear intent classification in Cortex, UI mode indicator |
| Duplicate results from WebSocket reconnection | Medium | Idempotent task IDs, event deduplication in WS manager |
| M1 memory pressure during benchmark | High | Sequential test execution, resource enforcement, headless browser |
| Celery broker unavailable in test env | Medium | Allow direct execution fallback (already implemented) |

## Open Questions
1. Should domain profiles be pre-populated from a data file or built dynamically?
2. What's the threshold for "authoritative source" in cross-checking?
3. Should Demo Signup send confirmation email or just store?
4. Benchmark: run all 100+ tests or curated subset for CI?