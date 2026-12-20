# Bennie Phase 6.7 — Execution Reliability & Action Dispatch Report

**Validation Date:** 2026-11-12  
**Suite:** Phases 0–6.7 (`38 passed in 37.41s`, `node --check frontend/app.js` exit `0`)  
**Verdict:** All 13 members of [`ActionType`](file://<repo-root>%202.0/backend/schemas/enums.py#L28-L41) are explicitly mapped, validated, executed, and verified in [`TaskRunner`](file://<repo-root>%202.0/backend/orchestration/task_runner.py#L89-L320). Mid-loop `NAVIGATE` completes cleanly in both regression tests and real `qwen2.5:3b` closed-loop execution on `https://quotes.toscrape.com/` (`COMPLETED` in `58.65s`), while multi-hop exploration on `https://books.toscrape.com/` remains bounded by local 3B inference latency (~`19s/call`).

---

## 1. Action Dispatch Completeness ([task_runner.py](file://<repo-root>%202.0/backend/orchestration/task_runner.py))

Phase 6.5 revealed that `TaskRunner.run()` only handled `CLICK`, `FILL`, `PRESS_KEY`, `SCROLL`, `EXTRACT_TEXT`, and `FINISH`, allowing `NAVIGATE`, `TYPE`, `SELECT`, `HOVER`, `WAIT_FOR_ELEMENT`, `SCREENSHOT`, and `SWITCH_TAB` to fall through with `{ "success": True }`.

### Action-to-Handler Registry Audit (`set(ActionType) == set(runner._action_handlers.keys())`)

| `ActionType` Member | Pre-Execution Validation | Handler Method | Post-Action Verification |
|---|---|---|---|
| `navigate` | [`SecurityGuard.validate_navigation_url()`](file://<repo-root>%202.0/backend/safety/security.py#L61-L86) (rejects empty / `javascript:` / `data:` / `vbscript:`) | `_exec_navigate` | [`VerificationEngine.verify_step()`](file://<repo-root>%202.0/backend/verification/engine.py#L12-L70) confirms `action_success` + URL change or host match |
| `click` | Requires grounded selector | `_exec_click` (stale re-ground retry) | URL change / DOM state verification |
| `type` | Requires selector + non-empty `value`/`text` | `_exec_type` | Input field value check |
| `fill` | Requires selector + non-empty `value`/`text` | `_exec_fill` (stale re-ground retry) | Input field value check |
| `select` | Requires selector + `value`/`label`/`option_selector` | `_exec_select` | Applied option verification |
| `scroll` | Validates `direction` in `{down, up, bottom}` | `_exec_scroll` | Verified scroll completion |
| `hover` | Requires grounded selector | `_exec_hover` (`BrowserPrimitives.hover`) | Verified selector hover |
| `wait_for_element` | Requires selector or `wait_dom=true` | `_exec_wait_for_element` | Passes iff `found=True` |
| `extract_text` | Optional selector (safe 3s timeout fallback to `body`) | `_exec_extract_text` | Requires `> 20` readable chars + logs `EvidenceItem` |
| `screenshot` | Valid step screenshot path | `_exec_screenshot` | Confirms file exists on disk + logs `EvidenceItem` |
| `switch_tab` | Requires integer `tab_index >= 0` | `_exec_switch_tab` | Confirms tab switch & syncs active `page` |
| `press_key` | Requires non-empty `key` | `_exec_press_key` | Step state verified |
| `finish` | Requires captured evidence or verified step prior to completion | `_exec_finish` | Logs final `TaskStep` + records verified memory |
| *Unregistered / invalid* | Rejected upfront in `validate_action_parameters` / `dispatch_action` | Explicit error dict (`unsupported: True, success: False`) | Marked `FAILED` by `VerificationEngine` |

---

## 2. Separated Validation Evidence

### A. Automated Fixture Tests (`python3 -m pytest backend/tests/ -v`)
- **`38 passed in 37.41s`** (`0` failed, `0` skipped) — Phases 0–6.5 (`34` tests) + Phase 6.7 ([test_phase6_7_dispatch_and_verification.py](file://<repo-root>%202.0/backend/tests/test_phase6_7_dispatch_and_verification.py)):
  - `test_phase6_7_action_dispatch_registry_is_complete_and_explicit`: verifies full `ActionType` registry coverage and unsafe URL scheme rejection (`javascript:alert(1)`).
  - `test_phase6_7_midloop_navigate_regression_and_unsupported_action`: reproduces Phase 6.5 mid-loop `ActionType.NAVIGATE` from HTML Page A -> Page B -> `EXTRACT_TEXT` -> `FINISH` (`COMPLETED`, Page B evidence captured, `observation_reuses >= 1`) plus explicit unsupported action rejection.
  - `test_phase6_7_all_action_handlers_and_validation_work_end_to_end`: exercises parameter validation + execution for `HOVER`, `CLICK`, `TYPE`, `SELECT`, `WAIT_FOR_ELEMENT`, `SCROLL`, `PRESS_KEY`, `SCREENSHOT`, `EXTRACT_TEXT`, `SWITCH_TAB`.
  - `test_phase6_7_research_topic_similarity_vs_evidence_and_inference`: confirms topic-only overlap (`anechoic chamber review rated battery as modular`) returns `UNVERIFIED` while comparative numeric bound (`under 2 kg` vs `1.55 kg`) returns `PARTIALLY_SUPPORTED` (`INFERENCE`).
- **Frontend JS check (`node --check frontend/app.js`):** exited `0`.

### B. Real-Provider & Unfamiliar Public Website Execution (`python3 scripts/benchmark_phase6_7.py live`)
Run against local Ollama `qwen2.5:3b` (`http://127.0.0.1:11434/v1/chat/completions`, `BENNIE_MODEL_PROVIDER=api`):
1. **`https://quotes.toscrape.com/` (`after_bench_303e93`):**
   - **Status:** **`COMPLETED`** in **`58,650.68 ms`** (`4` steps: `navigate`, `extract_text`, `extract_text`, `finish`; `3` real `qwen2.5:3b` calls; `2` verified quote citations from Albert Einstein & J.K. Rowling persisted; `observation_reuses: 2`).
   - UI Screenshot: [01_completed_quotes_workspace.png](file://<repo-root>%202.0/docs/phase6_7/screenshots/01_completed_quotes_workspace.png)
2. **`https://books.toscrape.com/` (`books_bench_8d39db`):**
   - **Status:** Timed out at the `140s` harness cap while in `OBSERVING` (**honestly reported incomplete**, not `COMPLETED`).
   - Executed **`7` real closed-loop steps** (`navigate, click, click, extract_text, extract_text, extract_text, click`) capturing **`3` verified evidence items** (`observation_reuses: 3`, `6` `qwen2.5:3b` calls totaling `113,721.5 ms`).
   - UI Screenshot: [02_books_workspace.png](file://<repo-root>%202.0/docs/phase6_7/screenshots/02_books_workspace.png)

### C. Live UI Walkthrough (`http://127.0.0.1:8012`)
- Verified live FastAPI health badge (`"● Bennie Engine Connected (Local-First)"`), Workspace detail rendering (fixing stale `#browserUrlDisplay` so loaded tasks show their captured URL instead of `"Initializing..."`), and Memory create/stemmed-retrieve/delete:
  - [03_memory_ui_improved.png](file://<repo-root>%202.0/docs/phase6_7/screenshots/03_memory_ui_improved.png)

---

## 3. Benchmarks & Companion Reports
- Performance before/after metrics: [performance_benchmark.md](file://<repo-root>%202.0/docs/phase6_7/performance_benchmark.md)
- Memory retrieval benchmark (`Recall@5=0.9389`, `MRR@5=1.0000`, `Precision@5=0.2733`): [memory_benchmark.md](file://<repo-root>%202.0/docs/phase6_7/memory_benchmark.md)
- Research verification benchmark (`54 / 55 = 98.18%` accuracy, 4×4 confusion matrix): [research_benchmark.md](file://<repo-root>%202.0/docs/phase6_7/research_benchmark.md)

---

## 4. Remaining Honest Limitations
1. **3B CPU Decode Latency on Multi-Hop Workflows:** `qwen2.5:3b` still averages `~18–23s` per inference turn on host CPU; single/two-page workflows (`quotes.toscrape.com`) now complete reliably inside `60s`, whereas `6+` turn deep category crawls (`books.toscrape.com`) exceed `120s`.
2. **No Active Dense Embedding Server:** Ollama `127.0.0.1:11434` still returns `--embeddings` unsupported, so memory benchmarks strictly reflect `lexical_fallback`.
3. **Compound Tag Edge Case in Verification (`1 / 55`):** Shared technical compound modifiers (`dual-band`) caused `"NovaBook Pro supports eSIM dual-band."` to match `"Bluetooth 4.2 dual-band module"` across outdated sources (`PARTIALLY_SUPPORTED` instead of `UNVERIFIED`).

---

## 5. Unresolved Issue & Root-Cause Trace: `books_bench_8d39db` (`140s` Timeout)

`books_bench_8d39db` remains explicitly recorded in Bennie's database (`status = OBSERVING`, `completed_at = null`) and benchmark suite as an **unresolved Phase 6.7 real-world reliability timeout** (`https://books.toscrape.com/`). It is **never removed or retroactively marked as passed**.

### SQLite Execution Trace (`data/database/bennie.db`)

| Step | Action | Recorded `action_input` | Duration | Observation / Outcome |
|---|---|---|---|---|
| 1 | `navigate` | `Opened https://books.toscrape.com/` | `13.0s` | Loaded `All products \| Books to Scrape - Sandbox` (`https://books.toscrape.com/`) |
| 2 | `click` | `Navigate to the Books category` | `19.4s` | Navigated to `index.html`; `dom_summary` started with 20 identical `<button> text='Add to basket'` (`@id=56..113`) pushing product links out |
| 3 | `click` | `Navigate to the Books category to start exploring.` | `16.3s` | Model repeated clicking `"Books"` (`index.html`), leaving page unchanged |
| 4 | `extract_text` | `Navigate to the Books category to start exploring book listings.` | `17.2s` | Duplicate Guard converted 3rd repeated `click` into `extract_text`, but saved pre-mutation signature (`click`) in `last_action_signature`; `text_summary[:650]` contained only the 50 sidebar category names (`Books..Crime`) with 0 book titles/prices |
| 5 | `extract_text` | `Extract visible page text to verify if book titles and prices are available` | `22.9s` | Model saw zero prices in `Visible Page Text[:650]`; `curr_sig` did not match saved pre-mutation signature (`duplicate_counter = 0`) |
| 6 | `extract_text` | `Extract visible page text to find book titles and prices` | `19.7s` | Same unchanged `index.html`; `duplicate_counter` hit `1` (`< 2` threshold), executing `extract_text` a 3rd time |
| 7 | `click` | `Navigate to the Books page and click on the first book listing...` | `20.3s` | `6` LLM calls totaled `113,721.5 ms`; harness hit its `140s` cap while task remained in `OBSERVING` |

### Root-Cause Classification

- **Model Latency (`113,721.5 ms` = `81.2%` of total time):** Local `qwen2.5:3b` averaged `~18.95s/call` across `6` turns on host CPU, leaving tight wall-clock headroom for multi-page tasks.
- **Unnecessary Actions & Incomplete Termination (`5` wasted calls = `~96s`):** Duplicate-action signature tracking stored the pre-mutation signature and used `duplicate_counter >= 2`, allowing `3` unchanged `extract_text` calls plus repeated `"Books"` clicks; `Previous Actions` also omitted target element text (`target_label`) and `url_changed`.
- **Perception / Grounding Crowding:** `DOMExtractor.format_dom_summary()` serialized all `20` identical `'Add to basket'` buttons ahead of `<a>` links, pushing product/book links out of context, while `page_text[:650]` extracted `<aside>` sidebar category text before main-area titles and `£` prices.

### Targeted Remediation Applied (Pre-Phase 7)

General-purpose fixes (no site-specific rules or fine-tuning) were implemented and are evaluated on a separate rerun ID (`books_bench_8d39db` remains preserved as the failed Phase 6.7 run):
- [`DOMExtractor.format_dom_summary`](file://<repo-root>%202.0/backend/perception/dom_extractor.py#L81-L148): deduplicates identical repeated button labels (max `2` per label) and promotes goal-keyword-matching links.
- [`BrowserPrimitives.extract_text`](file://<repo-root>%202.0/backend/execution/primitives.py#L266-L315): extracts semantic `<main>` / non-`<nav>`/`<aside>` primary content before sidebar chrome (`page_text[:1000]` in prompts).
- [`TaskRunner.run`](file://<repo-root>%202.0/backend/orchestration/task_runner.py#L793-L826): binds `last_action_signature` to the post-mutation executed signature + DOM fingerprint, terminates/recovers at `duplicate_counter >= 1`, and includes `target` label + `url_changed` in `history`.
- [`APIModelProvider._parse_decision_json`](file://<repo-root>%202.0/backend/models/provider.py#L136-L162): preserves strict required fields for interactive actions while supplying safe defaults if `action == "finish"` omits `reason`/`expected_result` alongside `final_summary`.

### Rerun Verification (`books_rerun_da1804` with Real `qwen2.5:3b`)
- **Result:** **`COMPLETED`** in **`96,671.06 ms`** (`0` timeout, `5` steps: `navigate`, `click`, `click`, `extract_text`, `finish`; `4` `qwen2.5:3b` calls averaging `20.2s/call`, `observation_reuses: 1`, `1` verified evidence item).
- **Honest Note:** On step 3, `qwen2.5:3b` clicked into `Classics` (`classics_6/index.html`) rather than `Travel` (`travel_2/index.html`) and extracted real Classics titles and prices (`The Secret Garden £15.08`, `The Metamorphosis £28.58`, `The Pilgrim's Progress £50.26`). Thus the `140s` timeout and infinite-loop blockers are resolved cleanly, while `books_bench_8d39db` remains logged as an unresolved Phase 6.7 timeout and 3B target-disambiguation precision motivates Phase 7 held-out evaluation.



