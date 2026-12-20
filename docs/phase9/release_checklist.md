# Bennie Phase 9 — Release Checklist

| # | Acceptance Criterion | Status | Evidence |
| --- | --- | --- | --- |
| 1 | Core browser tasks complete end to end | **PASS** | `59 passed` pytest suite + `15/20` completed in `evaluate_phase9.py` (including live `quotes.toscrape.com` & `books.toscrape.com`) |
| 2 | Real model inference works | **PASS** | Ollama `qwen2.5:3b` verified on 54 routing cases + 2 live websites |
| 3 | Incorrect actions are detected | **PASS** | `GoalIntegrityEvaluator` + `books_p85_278cfc` MISMATCHED detection + `select_option` 5s timeout |
| 4 | Goal completion is independently verified | **PASS** | `VerificationEngine.evaluate_goal` intercepts `FINISH` before `COMPLETED` |
| 5 | Recovery works or failure is honestly reported | **PASS** | `test_task_runner_recovers_from_wrong_category_and_never_marks_unrecovered_complete` + `books_p85_278cfc` (`PARTIALLY_COMPLETED`) |
| 6 | Memory persists and retrieves correctly | **PASS** | `30/30` retrieval queries (`recall@5 = 1.0` lexical fallback) + redaction & deletion tests |
| 7 | Research claims have traceable evidence & citations | **PASS** | `99` claims evaluated; `test_phase6_research_verification_contradictions_and_citations` |
| 8 | Automations survive restarts & prevent duplicates | **PASS** | `test_scheduler_restart_missed_policies_duplicate_prevention_and_dst` |
| 9 | Browser sessions remain isolated | **PASS** | Per-task `BrowserContext` + `test_concurrent_browser_task_isolation_and_ownership_authorization` |
| 10 | Sensitive actions require approval & users can stop/take over | **PASS** | `test_high_risk_approval_flow`, `test_user_takeover_control`, Global Pause / Emergency Stop |
| 11 | Browser extension works or limitations documented | **PASS (WITH LIMITATION)** | Manifest/popup/API/sanitization verified; manual unpacked Chrome GUI click documented in `known_limitations.md` |
| 12 | Frontend has no dead controls | **PASS** | All 9 sidebar views + Notifications + `.clip-btn` + `.mic-btn` + scheduler controls wired; 10 screenshots, 0 console errors |
| 13 | Clean installation packaging & docs | **PASS** | `requirements.txt`, `.env.example`, updated `README.md`, and `docs/phase9/` created |
| 14 | Full regression suite passes | **PASS** | `59 passed, 1 warning in 43.74s` |

