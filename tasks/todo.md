# BENNIE 2.0 Implementation Task List

## Phase 1: Domain Intelligence & Knowledge Expansion

- [x] **Task 1**: Create domain taxonomy with 150 named domains across 15 categories
  - **Files**: `backend/domain/taxonomy.py`, `backend/tests/test_domain_taxonomy.py`
  - **Deps**: None

- [x] **Task 2**: Implement DomainProfile structure and DomainProfileRegistry
  - **Files**: `backend/domain/profiles.py`, `backend/domain/chroma_integration.py`, `backend/tests/test_domain_profiles.py`
  - **Deps**: Task 1

- [x] **Task 3**: Implement autonomous knowledge expansion pipeline
  - **Files**: `backend/domain/knowledge_expander.py`, `backend/tests/test_knowledge_expansion.py`
  - **Deps**: Task 2

- [x] **Task 4**: Integrate domain intelligence with Cortex planner
  - **Files**: `backend/domain/cortex_integration.py`, `backend/tests/test_domain_aware_cortex.py`
  - **Deps**: Task 2, Task 3

### Checkpoint: Domain Intelligence Foundation
- [x] All domain taxonomy tests pass (150 domains, 15 categories)
- [x] Domain profiles created and retrievable via ChromaDB
- [x] Knowledge expansion works for unseen subdomain
- [x] Cortex uses domain profiles for at least 3 test tasks

## Phase 2: General-Purpose Web Execution Capabilities ✅ COMPLETE

- [x] **Task 5**: Implement semantic target discovery for unknown websites
  - **Files**: `backend/research/semantic_discovery.py`, `backend/tests/test_semantic_discovery.py`
  - **Deps**: Task 1

- [x] **Task 6**: Build general-purpose browser navigation & perception
  - **Files**: `backend/execution/universal_navigator.py`, `backend/execution/browser.py`, `backend/tests/test_universal_navigation.py`
  - **Deps**: None

- [x] **Task 7**: Implement evidence-based extraction & research pipeline
  - **Files**: `backend/research/evidence_pipeline.py`, `backend/tests/test_evidence_pipeline.py`
  - **Deps**: Task 5, Task 6

- [x] **Task 8**: Build dynamic multi-step execution with replanning
  - **Files**: `backend/orchestration/task_runner.py`, `backend/verification/engine.py`, `backend/tests/test_dynamic_execution.py`
  - **Deps**: Task 6, Task 7

- [x] **Task 9**: Implement deliverable generation for multiple formats
  - **Files**: `backend/deliverables/generator.py`, `backend/tests/test_deliverables.py`
  - **Deps**: Task 7

### Checkpoint: General-Purpose Execution ✅ ALL PASS
- [x] Semantic discovery finds sources for 5 unseen domains
- [x] Universal navigation works on 3 unfamiliar site types
- [x] Evidence pipeline produces verified claims with citations
- [x] Dynamic execution completes multi-step task with recovery
- [x] Deliverables generated in 3+ formats validated

## Phase 3: Chat Mode, Work Mode & Dashboard

- [x] **Task 10**: Implement Chat Mode (local-first conversation)
  - **Files**: `backend/api/routes.py`, `backend/agents/chat_agent.py`, `frontend/app.js`, `backend/tests/test_chat_mode.py`
  - **Deps**: None

- [x] **Task 11**: Implement Work Mode (outcome-oriented execution)
  - **Files**: `backend/api/routes.py`, `backend/planning/cortex.py`, `frontend/app.js`, `backend/tests/test_work_mode.py`
  - **Deps**: Task 10

- [x] **Task 12**: Clean up dashboard UI per specification
  - **Files**: `frontend/index.html`, `frontend/styles.css`, `frontend/app.js`, `frontend/tests/test_dashboard.py`
  - **Deps**: None

- [x] **Task 13**: Implement Demo Signup with backend persistence (backend & frontend done)
  - **Files**: `backend/database/models.py`, `backend/database/migration.py`, `backend/api/routes.py`, `frontend/app.js`, `backend/tests/test_demo_signup.py`
  - **Deps**: Task 12

- [x] **Task 14**: Implement task isolation & approval controls
  - **Files**: `backend/orchestration/task_runner.py`, `backend/api/websocket.py`, `backend/safety/security.py`, `frontend/app.js`, `backend/tests/test_task_isolation.py`
  - **Deps**: Task 12

### Checkpoint: Product Experience
- [x] Chat Mode handles 5-turn conversation without browser
- [x] Work Mode executes research task end-to-end
- [x] Dashboard sidebar has exactly 6 items
- [x] Demo Signup persists to database with validation
- [x] Task isolation verified with concurrent tasks
- [x] Approval blocks state-changing action

## Phase 4: Integrated Validation & Benchmark

- [ ] **Task 15**: Build generalization benchmark suite (100-150 test cases)
  - **Files**: `backend/tests/benchmark/`, `scripts/run_benchmark.py`, `docs/benchmark_results.md`
  - **Deps**: All prior phases

- [ ] **Task 16**: Run end-to-end validation on real websites
  - **Files**: `scripts/validate_final.py`, `docs/final_acceptance_report.md`
  - **Deps**: Task 15

- [ ] **Task 17**: Resource validation on M1 8GB
  - **Files**: `backend/core/resource_monitor.py`, `scripts/resource_stress_test.py`
  - **Deps**: Task 16

### Checkpoint: Final Validation
- [ ] Benchmark suite runs, results documented
- [ ] 20 acceptance tests pass on real websites
- [ ] Resource usage within M1 8GB limits
- [ ] Final delivery report generated