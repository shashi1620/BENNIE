# BENNIE — Human-in-the-Loop (Aegis) Stabilization Report

## 1. Root Cause
Confirmed failures `task_94116de8` (Shopping) and `task_a793498d` (Hotels) completed with `COMPLETED` without preparing an Aegis review card because:
1. `build_intent_contract` in `backend/schemas/task.py` did not detect natural-language human-review or explicit-approval requirements (`human_review_requested`, `approval_required`, `review_mode`) across English, Hindi, and Hinglish.
2. `TaskRunner._final_verification` in `backend/orchestration/task_runner.py` had no automatic hook calling `AegisReviewManager.prepare_review(...)` or transitioning `approval_required` tasks to `TaskStatus.AWAITING_APPROVAL`.
3. `TaskRepository.get_task` in `backend/database/repository.py` did not merge the live `AegisReviewManager` record into `structured_result`, and `openWorkspace` in `frontend/app.js` polled `AWAITING_APPROVAL` tasks against stale SQLite metadata.
4. `frontend/app.js` only rendered `.aegis-prep-card` on manual `Review Product` clicks rather than automatically rendering the `Human Review Required` card from `sr.aegis_review` / `approval.required` / `/api/aegis/review/task/{task_id}`.

## 2. Changed Files
- `backend/schemas/task.py`: Added English/Hindi/Hinglish `approval_required`, `human_review_requested`, and `review_mode` (`approval_required` vs `review_only`) detection, preserved them in `requirement_ledger`, and exposed `aegis_review` in `build_structured_result`.
- `backend/aegis/review_manager.py`: Added duplicate-action prevention in `prepare_review` (reusing an active `AWAITING_AUTHORIZED_USER` record for the same `task_id`, `user_id`, and `action_hash`), while preserving `action_hash` verification, external URL validation, TTL expiration, price-change invalidation, and secret-field rejection.
- `backend/orchestration/task_runner.py`: Added `TaskStatus.AWAITING_APPROVAL`, wired `_maybe_prepare_human_review` into `_final_verification` (and persisted `aegis_review` in `cortex_metadata`), emitted `approval.required` when explicit approval is requested, and marked `approval_required` tasks `FAILED` if review preparation fails.
- `backend/api/routes.py`: Synchronized `AegisReviewManager.decide` with `TaskRepository.update_task_status` (`HANDED_OFF` → `COMPLETED`, `CANCELLED` → `CANCELLED`).
- `backend/database/repository.py`: Attached live `AegisReviewManager.get_for_task` state to `structured_result` in `get_task` for refresh persistence.
- `frontend/app.js`: Automatically rendered the theme-compatible `Human Review Required` card (`Approve Handoff`, `Cancel`, Selected Result, Verified Details, Source URL, Proposed Action, Constraints, Status badge), handled `AWAITING_APPROVAL` in `openWorkspace`, `startTaskPolling`, `handleTaskEvent`, and `renderStructuredResultCard`, and cleaned up `.aegis-prep-card` when switching to non-review tasks.
- `backend/tests/test_human_in_the_loop_integration.py`: Offline unit/integration tests for NL approval detection and all `AegisReviewManager` safeguards.

## 3. Live Frontend Acceptance Results (Port 8024)
| Test | Task ID | Status | Duration | Result |
|---|---|---|---|---|
| Test 1: RGB mechanical keyboards + wait for approval | `task_57626f6e` | `AWAITING APPROVAL` | `18.18s` | Automatically rendered `🛡 Human Review Required` card (`AWAITING_AUTHORIZED_USER`), no premature handoff |
| Test 6: Refresh during pending approval + reopen from Tasks History | `task_57626f6e` | `AWAITING APPROVAL` | — | Clean Home on refresh; reopening restored `AWAITING APPROVAL` & `AWAITING_AUTHORIZED_USER` |
| Test 4: Approve official website handoff | `task_57626f6e` | `COMPLETED` | — | Review state transitioned to `HANDED_OFF` (`OUTCOME_UNVERIFIED` on backend) |
| Test 2: Jaipur hotels under ₹2500 + prepare for human review (review-only) | `task_9e4fd521` | `COMPLETED` | `10.07s` | Valid hotels extracted, `.aegis-prep-card` automatically prepared, no reservation made |
| Test 3: Cisco free cybersecurity course + wait for approval | `task_8a7bd1ce` | `AWAITING APPROVAL` | `101.30s` | Automatically rendered `🛡 Human Review Required` card & persisted `AWAITING_APPROVAL` |
| Test 5: Cancel pending review | `task_8a7bd1ce` | `CANCELLED` | — | Review state transitioned to `CANCELLED`, task marked `CANCELLED`, no external handoff |
| Test 7: Ordinary request without approval (`office chairs`) | `task_b3975e9a` | `COMPLETED` | `17s` | Completed normally with `0` automatic `.aegis-prep-card` elements |

## 4. Offline Regression Results
- `PYTHONPATH=. pytest -q backend/tests/test_human_in_the_loop_integration.py backend/tests/test_aegis_hil.py backend/tests/test_shopping_edu_research_stabilization.py`: **30 passed** in `0.26s` (covering Test 8 expired, modified `action_hash`, price-change, secret-field, local-URL, and duplicate-action rejections).
- `py_compile` & `node --check frontend/app.js`: passed.
- `curl http://127.0.0.1:8024/api/health`: `HTTP 200`.

## 5. Screenshots
Saved in `<local-artifact-dir>/`:
- `hil_test1_shopping_approval.png`
- `hil_test2_hotel_review.png`
- `hil_test3_course_approval.png`
- `hil_test4_approved_handoff.png`
- `hil_test5_cancelled.png`

## 6. Provider API Usage
- SerpAPI `monthly_used` remained `26` (`cache_hits: 18`; `0` new SerpAPI requests consumed during the final HIL Playwright verification run).

## 7. Final Commit Hash
Committed on branch `recovery-parts-a-to-f`.
