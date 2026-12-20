# BENNIE 2.0 — Research to Implementation Map

**Date:** 2026-12-02  
**Source:** `RESEARCH/RESEARCH_ANALYSIS.md` (22 papers analyzed)  
**Purpose:** Concrete file-level implementation tasks mapped from research insights

---

## Mapping Overview

| Research Theme | BENNIE Module(s) | Implementation Files | Priority |
|----------------|------------------|---------------------|----------|
| Visual Grounding | Oculus, Crosshair | `backend/perception/`, `backend/grounding/grounder.py` | P0 |
| Self-Correction | Phoenix, Cortex | `backend/orchestration/task_runner.py`, `backend/planning/cortex.py` | P0 |
| Structured Output | Cortex, ModelRouter | `backend/models/router.py`, `backend/models/provider.py` | P0 |
| Security/Hierarchy | Aegis, ModelRouter | `backend/safety/security.py`, `backend/models/router.py` | P0 |
| Memory Consolidation | Recall | `backend/memory/memory_manager.py` | P1 |
| Evaluation Rigor | Verdict, Tests | `backend/verification/`, `tests/` | P1 |
| Human Intervention | Nexus, Browser | `backend/orchestration/`, `backend/execution/browser.py`, `frontend/app.js` | P1 |
| Edge Optimization | Runtime, Models | `backend/core/config.py`, `backend/models/router.py` | P1 |

---

## P0 — Critical Implementation Tasks (From Research)

### TASK-P0-1: Visual Grounding Pipeline (SeeClick + UGround)
**Research:** SeeClick (ACL'24) — screenshot→coordinate prediction; UGround (ICLR'25) — unified coordinate space

| Subtask | File | Action |
|---------|------|--------|
| Create vision provider for qwen2.5vl:3b | `backend/models/vision_provider.py` | NEW: Wrapper for Ollama vision model |
| Implement screenshot capture + preprocessing | `backend/perception/vision.py` | NEW: DOM snapshot + screenshot pipeline |
| Add visual grounding to GroundingResolver | `backend/grounding/grounder.py` | MODIFY: Hybrid ID/selector/text/visual + confidence fusion |
| Implement coordinate normalization (UGround) | `backend/grounding/coordinates.py` | NEW: Viewport-relative → absolute coordinate conversion |
| Add visual action cache (pHash) | `backend/memory/visual_cache.py` | NEW: SQLite table: action_hash → screenshot_hash → result |
| Wire Oculus into TaskRunner observe phase | `backend/orchestration/task_runner.py` | MODIFY: Call vision provider before Crosshair |

**Acceptance:** Visual grounding works on dynamic SPA; fallback to DOM when vision unavailable

---

### TASK-P0-2: MASC-Inspired Self-Correction (Phoenix Enhancement)
**Research:** MASC (Findings ACL'26) — Next-Execution Reconstruction + Prototype-Guided Enhancement

| Subtask | File | Action |
|---------|------|--------|
| Add step embedding extraction | `backend/orchestration/step_encoder.py` | NEW: Encode (goal, url, dom, history) → embedding |
| Implement next-step predictor | `backend/orchestration/next_step_predictor.py` | NEW: Predict next step embedding; score causal consistency |
| Build prototype prior from successful runs | `backend/orchestration/prototype_store.py` | NEW: Store/load normal execution prototypes per task type |
| Add anomaly scoring to TaskRunner | `backend/orchestration/task_runner.py` | MODIFY: After each step, compute anomaly score; trigger re-plan if high |
| Wire recovery_hint → Cortex re-plan | `backend/orchestration/task_runner.py`, `backend/planning/cortex.py` | MODIFY: Pass recovery_hint to Cortex.understand_goal() for re-planning |
| Implement alternative strategy selection | `backend/orchestration/strategy_selector.py` | NEW: Map error types → alternative actions (retry, scroll, visual, re-plan) |

**Acceptance:** Agent detects goal mismatch mid-task and re-plans autonomously (test: `test_dynamic_search_and_extraction_closed_loop` passes)

---

### TASK-P0-3: Constrained Decoding with XGrammar (Structured Output Reliability)
**Research:** SLOT (EMNLP'25) — 99.5% schema accuracy; XGrammar (MLSys'25) — efficient CFG decoding

| Subtask | File | Action |
|---------|------|--------|
| Add xgrammar dependency | `backend/requirements.txt` | ADD: `xgrammar>=0.1.0` |
| Create CFG from ModelDecision schema | `backend/models/schema_cfg.py` | NEW: Generate XGrammar CFG from Pydantic ModelDecision |
| Integrate XGrammar in APIModelProvider | `backend/models/provider.py` | MODIFY: Use constrained decoding instead of `response_format: json_object` |
| Add fallback for parse failures | `backend/models/provider.py` | MODIFY: On decode error, retry with stricter constraints |
| Benchmark schema compliance rate | `tests/test_structured_output.py` | NEW: Target >99% valid ModelDecision outputs |

**Acceptance:** Zero JSON parse errors in Cortex LLM calls; 99%+ schema compliance

---

### TASK-P0-4: Instruction Hierarchy Enforcement (WASP Security)
**Research:** WASP (NeurIPS'25) — System > User > Webpage hierarchy critical

| Subtask | File | Action |
|---------|------|--------|
| Define instruction hierarchy in ModelRouter | `backend/models/router.py` | MODIFY: System prompt, user goal, webpage content as separate roles |
| Enforce hierarchy in APIModelProvider | `backend/models/provider.py` | MODIFY: Separate messages: system, user, untrusted_webpage_content |
| Add Aegis prompt injection classification | `backend/safety/security.py` | MODIFY: Classify injection type (direct, indirect, hierarchy violation) |
| Block hierarchy violations in ModelRouter | `backend/models/router.py` | MODIFY: Reject/rewrite responses that obey webpage over system/user |
| Add WASP-inspired red-team tests | `tests/test_prompt_injection.py` | NEW: Test cases from WASP benchmark patterns |

**Acceptance:** All WASP-style injection attempts blocked; hierarchy enforced in ModelRouter

---

### TASK-P0-5: HTML-Specific Long Context Handling (WebAgent HTML-T5 Pattern)
**Research:** WebAgent (ICLR'24) — HTML-T5 for long HTML summarization

| Subtask | File | Action |
|---------|------|--------|
| Add DOM summarization pre-processor | `backend/perception/dom_summarizer.py` | NEW: Extract task-relevant snippets from full DOM (like HTML-T5) |
| Integrate into Cortex understanding | `backend/planning/cortex.py` | MODIFY: Call summarizer before LLM; pass snippets not full DOM |
| Add configurable context window | `backend/core/config.py` | MODIFY: `cortex_max_dom_tokens`, `cortex_summary_ratio` |
| Benchmark token reduction | `tests/test_dom_summarization.py` | NEW: Measure tokens before/after; target 70% reduction |

**Acceptance:** Cortex handles 50k+ token DOMs within 4k context window; task-relevant info preserved

---

## P1 — Core Execution Enhancements

### TASK-P1-1: Memory Consolidation & Importance Scoring
**Research:** Memory Survey (2024) — Hierarchical memory, importance scoring, STM→LTM consolidation

| Subtask | File | Action |
|---------|------|--------|
| Add importance scoring to MemoryManager | `backend/memory/memory_manager.py` | MODIFY: Score memories on write (recency, frequency, goal relevance, user feedback) |
| Implement consolidation job | `backend/memory/consolidation.py` | NEW: Periodic job promotes high-importance STM → LTM |
| Add working memory buffer (Redis) | `backend/memory/working_memory.py` | NEW: Fast in-memory buffer distinct from SQLite LTM |
| Optimize retrieval with hybrid search | `backend/memory/memory_manager.py` | MODIFY: Semantic (embeddings) + Lexical (BM25) + Recency weighting |
| Add TTL-based forgetting policy | `backend/memory/memory_manager.py` | MODIFY: Configurable TTL per category; auto-purge |

**Acceptance:** Memory retrieval <50ms; important memories persist across sessions; working memory <10ms

---

### TASK-P1-2: Type-Aware Verification Comparators (WebArena Verified)
**Research:** WebArena Verified — Type/normalization-aware comparators, backend state verification

| Subtask | File | Action |
|---------|------|--------|
| Implement type-aware comparators | `backend/verification/comparators.py` | NEW: Exact, numeric, date, list, partial, regex comparators |
| Add backend state verification | `backend/verification/backend_verifier.py` | NEW: For state-changing tasks, verify DB/API state not just DOM |
| Integrate into VerificationEngine | `backend/verification/engine.py` | MODIFY: Use comparators based on expected type schema |
| Add structured status codes | `backend/schemas/enums.py` | MODIFY: `COMPLETED`, `PARTIALLY_COMPLETED`, `FAILED` with reasons |
| Update GoalIntegrityEvaluator | `backend/verification/goal_integrity.py` | MODIFY: Use comparators for 5-axis check |

**Acceptance:** Extraction verification handles formats correctly; backend state verified for mutations

---

### TASK-P1-3: Real-Time Human Intervention API
**Research:** Human-Agent Study (CHI'26) — 5 intervention types; WebPilot — Manifest V3 extension

| Subtask | File | Action |
|---------|------|--------|
| Add WebSocket intervention endpoints | `backend/api/websocket.py` | MODIFY: `intervene`, `takeover`, `approve`, `abort` message types |
| Implement BrowserManager takeover | `backend/execution/browser.py` | MODIFY: Pause agent, yield control to user, resume from checkpoint |
| Create Manifest V3 extension | `extension/` | NEW: Content script + background + popup for tab handover |
| Add intervention timeline to frontend | `frontend/app.js` | MODIFY: Observability tab shows intervention points |
| Implement approval gates for high-risk | `backend/orchestration/task_runner.py` | MODIFY: Auto-pause on auth/payment/actions with `requires_approval=true` |

**Acceptance:** User can intervene mid-task via UI or extension; agent resumes correctly

---

### TASK-P1-4: Model Swapping for 8GB M1 (Edge Agents Research)
**Research:** Edge Agents (IJCAI'26), Resource-Efficient LLMs — Model swapping, quantization, memory pressure

| Subtask | File | Action |
|---------|------|--------|
| Create ModelSwapper service | `backend/models/model_swapper.py` | NEW: Load/unload Ollama models based on demand |
| Implement vision model on-demand loading | `backend/models/vision_provider.py` | MODIFY: Load qwen2.5vl:3b only for visual grounding calls |
| Add memory pressure monitor | `backend/core/memory_monitor.py` | NEW: Watch RSS; trigger unload at 7GB threshold |
| Configure Ollama quantization | `backend/core/config.py` | MODIFY: Ensure 4-bit quantization for all models |
| Add swap metrics to observability | `frontend/app.js`, `backend/api/metrics.py` | MODIFY: Show model load status, memory pressure |

**Acceptance:** Peak RSS <7.5GB on M1 8GB; qwen2.5vl loads <3s on demand; auto-unloads after 60s idle

---

### TASK-P1-5: Agent-as-a-Judge Evaluation (Mind2Web 2)
**Research:** Mind2Web 2 (NeurIPS'25) — LLM evaluates agent trajectories with citations

| Subtask | File | Action |
|---------|------|--------|
| Create evaluation agent | `backend/evaluation/agent_judge.py` | NEW: LLM-based trajectory evaluator with citation backing |
| Define evaluation rubric | `backend/evaluation/rubric.py` | NEW: Success criteria per task type (navigation, extraction, form, purchase) |
| Integrate into CI pipeline | `tests/test_e2e_evaluation.py` | NEW: Run agent judge on test trajectories |
| Add citation-backed evidence | `backend/verification/engine.py` | MODIFY: Store source citations with each verification |
| Benchmark against WebArena Verified Hard | `tests/test_webarena_verified.py` | NEW: Target >14.41% (GPT-4 baseline) |

**Acceptance:** Automated evaluation correlates with human judgment; citation trail for every verdict

---

## P2 — Demo Polish & Observability

### TASK-P2-1: Frontend Observability Dashboard
**Research:** WebArena Verified (macro averages, CI, failure modes), MIRAGE (attribution chains)

| Subtask | File | Action |
|---------|------|--------|
| Module latency breakdown | `frontend/app.js`, `backend/api/metrics.py` | MODIFY: Per-module timing (Cortex, Oculus, Crosshair, Striker, Verdict) |
| Success rate by task type | `frontend/app.js`, `backend/api/metrics.py` | MODIFY: Categorize tasks; show rates with 95% CI |
| Failure mode breakdown | `frontend/app.js`, `backend/api/metrics.py` | MODIFY: Classify failures (grounding, verification, planning, safety) |
| Visual trace timeline | `frontend/app.js` | MODIFY: Waterfall view of task execution with screenshots |
| Attribution chain display | `frontend/app.js` | MODIFY: Show evidence → verification → goal satisfaction chain |

**Acceptance:** Live dashboard updates via WebSocket; all PPT metrics visible

---

### TASK-P2-2: Startup Scripts & Demo Scenarios
**Research:** WebArena (containerized env), WebPilot (extension pattern)

| Subtask | File | Action |
|---------|------|--------|
| Create start_bennie.sh | `start_bennie.sh` | NEW: Start Ollama, Redis, PostgreSQL, backend, frontend |
| Create stop_bennie.sh | `stop_bennie.sh` | NEW: Graceful shutdown all services |
| Create demo scenarios | `DEMO/scenarios.yaml` | NEW: 3 scripted tasks with expected outcomes |
| Create demo runner | `DEMO/run_demo.py` | NEW: Execute scenarios, capture screenshots, generate report |
| Document demo script | `DEMO/README.md` | NEW: Step-by-step demo guide |

**Acceptance:** Single command starts full stack; 3 scenarios run reliably; demo completes <5 min

---

### TASK-P2-3: 10 Acceptance Tests & PPT Measurements
**Research:** WebArena Verified Hard (137 tasks), acceptance test matrix from audit

| Test # | Test Name | Target | Implementation |
|--------|-----------|--------|----------------|
| 1 | `test_task_runner_full_lifecycle` | COMPLETED, ≥3 subtasks | `tests/test_full_task_execution.py` |
| 2 | `test_dynamic_search_and_extraction_closed_loop` | COMPLETED | `tests/test_phase3_and_phase4.py` |
| 3 | `test_database_query_performance` | <100ms | `tests/test_performance.py` |
| 4 | `test_visual_grounding_dynamic_page` | PASSED | NEW: `tests/test_visual_grounding.py` |
| 5 | `test_ghost_dom_recovery_spa` | PASSED | NEW: `tests/test_ghost_dom.py` |
| 6 | `test_visual_action_cache_hit` | <50ms repeat | NEW: `tests/test_visual_cache.py` |
| 7 | `test_prompt_injection_blocked` | BLOCKED | NEW: `tests/test_prompt_injection.py` |
| 8 | `test_multi_task_concurrent` | Both COMPLETED | NEW: `tests/test_concurrent_tasks.py` |
| 9 | `test_celery_worker_restart` | Recovers from checkpoint | NEW: `tests/test_worker_restart.py` |
| 10 | `test_demo_scenario_book_flight` | COMPLETED with evidence | NEW: `tests/test_demo_scenario.py` |

**PPT Measurements to Capture:**
| Metric | Target | Measurement Point |
|--------|--------|-------------------|
| Task success rate | ≥90% | Across 10 acceptance tests |
| Avg task latency | <30s | TaskRunner.run() duration |
| Browser startup | <2s | BrowserManager.new_context() |
| Memory retrieval | <50ms | MemoryManager.retrieve() |
| Visual grounding | <500ms | VisionProvider.analyze() |
| Goal integrity check | <100ms | GoalIntegrityEvaluator.evaluate() |
| 8GB RAM peak | <7.5GB | Process RSS during demo |

---

## File Creation Summary

### NEW Files to Create (P0)
```
backend/models/vision_provider.py
backend/perception/vision.py
backend/grounding/coordinates.py
backend/memory/visual_cache.py
backend/orchestration/step_encoder.py
backend/orchestration/next_step_predictor.py
backend/orchestration/prototype_store.py
backend/orchestration/strategy_selector.py
backend/models/schema_cfg.py
backend/perception/dom_summarizer.py
backend/evaluation/agent_judge.py
backend/evaluation/rubric.py
backend/core/memory_monitor.py
backend/models/model_swapper.py
extension/ (Manifest V3 Chrome extension)
```

### MODIFIED Files (P0)
```
backend/grounding/grounder.py       ← Hybrid visual grounding
backend/orchestration/task_runner.py ← Self-correction, recovery_hint wiring
backend/planning/cortex.py          ← Re-plan with recovery_hint, DOM summarization
backend/models/provider.py          ← XGrammar constrained decoding
backend/models/router.py            ← Instruction hierarchy enforcement
backend/safety/security.py          ← WASP classification
backend/core/config.py              ← New config options
backend/schemas/enums.py            ← Structured status codes
```

### NEW Files to Create (P1)
```
backend/memory/working_memory.py
backend/memory/consolidation.py
backend/verification/comparators.py
backend/verification/backend_verifier.py
backend/api/websocket.py (intervention endpoints)
tests/test_visual_grounding.py
tests/test_ghost_dom.py
tests/test_visual_cache.py
tests/test_prompt_injection.py
tests/test_concurrent_tasks.py
tests/test_worker_restart.py
tests/test_demo_scenario.py
tests/test_structured_output.py
tests/test_dom_summarization.py
tests/test_webarena_verified.py
```

### MODIFIED Files (P1)
```
backend/memory/memory_manager.py    ← Importance scoring, consolidation, hybrid retrieval
backend/verification/engine.py      ← Type-aware comparators, citations
backend/verification/goal_integrity.py ← Comparators for 5-axis
backend/execution/browser.py        ← Takeover/resume
frontend/app.js                     ← Intervention timeline, observability
backend/api/metrics.py              ← Module latency, failure modes
```

### NEW Files to Create (P2)
```
start_bennie.sh
stop_bennie.sh
DEMO/scenarios.yaml
DEMO/run_demo.py
DEMO/README.md
```

---

## Dependency Graph (Critical Path)

```
P0-1 (Visual Grounding) 
    → P0-2 (Self-Correction needs visual fallback)
    → P1-3 (Intervention needs visual context)

P0-3 (XGrammar) 
    → P0-2 (Cortex re-plan needs reliable structured output)
    → P0-4 (ModelRouter hierarchy needs valid JSON)

P0-4 (Hierarchy) 
    → P1-3 (Intervention approval gates)

P0-5 (DOM Summarization)
    → P0-1 (Cortex understanding feeds visual grounding context)
    → P1-4 (Reduces context → memory pressure)

P1-1 (Memory Consolidation)
    → P0-2 (Prototype store needs LTM)
    → P1-5 (Agent judge needs memory)

P1-2 (Comparators)
    → P1-5 (Agent judge uses comparators)

P1-4 (Model Swapping)
    → P0-1 (Vision model on-demand)
    → All (Memory pressure affects everything)
```

---

## Implementation Order Recommendation

**Week 1 (P0 Blockers):**
1. Start Ollama + verify qwen2.5:3b + qwen2.5vl:3b
2. P0-3: XGrammar integration (unblocks Cortex reliability)
3. P0-4: Instruction hierarchy (security baseline)
4. P0-5: DOM summarization (unblocks long-context)
5. P0-1: Visual grounding pipeline (core differentiation)
6. P0-2: Self-correction wiring (recovery_hint → Cortex)

**Week 2 (P1 Core):**
1. P1-4: Model swapper + memory monitor (M1 constraint)
2. P1-1: Memory consolidation + importance
3. P1-2: Type-aware comparators + backend verification
4. P1-3: Intervention API + Manifest V3 extension
5. P1-5: Agent-as-a-Judge evaluation

**Week 3 (P2 Demo):**
1. P2-2: Startup scripts + demo scenarios
2. P2-1: Observability dashboard
3. P2-3: 10 acceptance tests + PPT measurement
4. Full integration test + demo rehearsal

---

## Success Criteria Checklist

- [ ] Ollama running with qwen2.5:3b, qwen2.5vl:3b, nomic-embed-text
- [ ] 305/305 tests passing (currently 302/305)
- [ ] `test_task_runner_full_lifecycle`: ≥3 subtasks, COMPLETED
- [ ] `test_dynamic_search_and_extraction_closed_loop`: COMPLETED
- [ ] `test_database_query_performance`: <100ms
- [ ] Visual grounding works on dynamic SPA (manual test)
- [ ] Self-correction triggers re-plan on goal mismatch
- [ ] Prompt injection attempts blocked (WASP test cases)
- [ ] Peak memory <7.5GB on M1 8GB during demo
- [ ] 3 demo scenarios run end-to-end with evidence
- [ ] Observability dashboard shows live module latency
- [ ] Manifest V3 extension enables tab handover
- [ ] PPT metrics documented in DEMO/RESULTS.md

---

*End of Research to Implementation Map — 47 concrete tasks mapped from 22 papers across 5 themes, organized by priority and dependency.*