# Bennie Phase 6 — Research Synthesis & Evidence Verification Evaluation

**Evaluation Date:** 2026-11-11  
**Module Scope:** `backend/research/pipeline.py`, `backend/research/repository.py`, `backend/schemas/research.py`, `backend/orchestration/task_runner.py`, `backend/api/routes.py`, `frontend/` Research Workspace

---

## 1. End-to-End 9-Stage Pipeline Verification

`ResearchPipeline.run()` executes the full 9-stage pipeline with SQLite persistence (`research_sources`, `research_claims`, `research_reports`) and real Playwright Chromium page retrieval:

1. **Understand research request & Plan searches** (`ResearchPipeline.understand_and_plan`): Extracts explicit/inline URLs and constructs search queries.
2. **Retrieve sources & Inspect sources** (`ResearchPipeline.retrieve_source`, `inspect_source_sentences`): Navigates via `BrowserManager`, verifies HTTP status and page exceptions (`RETRIEVED` vs `FAILED` without fabricating data), computes `sha256` `content_hash`, and runs `SecurityGuard.inspect_untrusted_text()` to flag and strip prompt-injection instructions.
3. **Extract claims, Associate evidence, Detect contradictions, Verify claims** (`extract_associate_and_verify`): Extracts verifiable propositions, binds verbatim `SourceExcerpt` items strictly to `RETRIEVED` sources, classifies `support_type` (`DIRECT_EVIDENCE`, `INFERENCE`, `UNSUPPORTED`), detects numeric/polarity contradictions (`ContradictionRecord`) across sources without silent winner selection, and assigns `ClaimStatus`:
   - `VERIFIED`
   - `PARTIALLY_SUPPORTED`
   - `CONTRADICTED`
   - `UNVERIFIED`
4. **Validate citations & Generate report** (`validate_citations`, `build_report_markdown`): Enforces strict URL membership against `RETRIEVED` sources, generates Markdown with clickable `[Source Title](url)` citations and explicit **Limitations** / **Detected Contradictions**, and emits WebSocket events (`research.planned`, `research.source_retrieved`, `research.claims_verified`, `research.report_generated`).

---

## 2. Observed Test Outcomes

Tests executed via `python3 -m pytest backend/tests/ -v` (`30 passed in 34.69s`):

| Test Case | Scenario Tested (Playwright Chromium on local `file://` HTML fixtures) | Observed Outcome |
|---|---|---|
| `test_phase6_research_verification_contradictions_and_citations` | 2 valid HTML fixtures (1 with prompt injection + conflicting battery life & USB-C charging claims) + 1 missing file URL + 1 fabricated hypothesis claim (`"2TB holographic projector"`) | **PASSED**: 2 `RETRIEVED`, 1 `FAILED`; prompt injection flagged & excluded; agreed OLED spec marked `VERIFIED` (`DIRECT_EVIDENCE`, 2 citations); conflicting `12 hours` vs `8 hours` and `supports` vs `does not support` marked `CONTRADICTED` with explicit `ContradictionRecord` items; unsupported hypothesis marked `UNVERIFIED` (`UNSUPPORTED`, 0 citations); clickable citations & report persistence verified. |
| `test_phase6_all_sources_failed_reports_unverified_without_fabrication` | Only missing/unretrievable URL with a candidate claim | **PASSED**: `sources_retrieved == 0`, `sources_failed == 1`, candidate claim remains `UNVERIFIED`, limitations explicitly explain lack of retrieved sources. |
| `test_phase5_6_end_to_end_research_and_memory_lifecycle` | Seeded `USER_PREFERENCE` -> `TaskRunner` with `research_mode=True` -> WebSocket lifecycle -> `/api/research/{task_id}` -> post-task memory persistence | **PASSED**: `memory.retrieved` surfaced seeded preference; all 4 `research.*` events emitted; task completed with `sources_retrieved == 2`; `TASK_HISTORY` and verified `PROCEDURAL_KNOWLEDGE` persisted. |
| `test_phase5_6_failed_research_excludes_procedural_memory_and_records_failure` | `TaskRunner` research run where target URL fails retrieval | **PASSED**: Task status `FAILED`; `PROCEDURAL_KNOWLEDGE` excluded; `FAILURE_RECOVERY` memory saved. |

---

## 3. Honest Evaluation & Methodological Disclaimers

- **Benchmarks & Attribution References:** Bennie's verification pipeline does **not** claim to implement MIRAGE's internal attribution mechanism or pass Mind2Web 2. Mind2Web 2 concepts (factual precision, source grounding, failure honesty) were used solely as internal design criteria against local reproducible fixtures.
- **External Network Execution:** Because the execution environment sandbox restricts outbound internet access and localhost TCP sockets during test runs, multi-source retrieval tests verified real Playwright page loading against local `file://` HTML documents rather than live public web search URLs. Live search retrieval should be smoke-tested outside the restricted sandbox against public URLs when deploying locally.
- **Claim Extraction Scope:** When running on the default local heuristic mode (`LocalHeuristicProvider`), claim extraction and contradiction matching rely on deterministic sentence parsing, normalized numeric/unit matching, and polarity markers (`supports` vs `does not support`). Complex paraphrased claims across distinct grammatical structures will require an active LLM provider (`BENNIE_MODEL_PROVIDER=api`).

