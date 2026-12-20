# Bennie Phase 8.5 — Automation & Scheduler Reliability

## 1. Hardening Implemented
- **Database Schema & Migrations (`backend/database/schema.sql`, `backend/database/db.py`):**
  - Added `timezone`, `missed_policy`, `last_slot_key`, `lease_owner`, `lease_expires_at`, and `owner_id` to `automations`.
  - Added `execution_key` (unique index) to `automation_runs` and `system_controls` table for persisted global pause / emergency stop flags.
- **Scheduler & Repository (`backend/automations/repository.py`, `backend/automations/scheduler.py`, `backend/automations/conditions.py`):**
  - `compute_next_run_at`: `zoneinfo.ZoneInfo`-backed wall-clock scheduling across DST transitions (tested on `America/New_York` spring-forward `2026-03-08` and fall-back `2026-11-01`).
  - `claim_execution_lease`, `release_execution_lease`, `advance_next_run`, and `execution_key` duplicate-slot prevention across scheduler restarts.
  - Missed-execution policies: `catch_up_once` (runs once without backlog storm) and `skip_missed` (advances schedule and records `SKIPPED_MISSED`).
  - `SystemControlRepository`: persistent `pause_all()`, `resume_all()`, `emergency_stop()`, and active `cancel_run()`.
  - `ConditionEvaluator`: deterministic evaluation (`always`, `text_contains`, `text_not_contains`, `changed_from_previous`, `number_below`, `number_above`), loading prior run output from SQLite across fresh scheduler instances.
  - API controls exposed in `backend/api/routes.py` (`/automations/control`, `/automations/{id}/cancel`).

## 2. Verification (`backend/tests/test_phase8_5_scheduler_reliability.py`)
All 3 tests in `test_phase8_5_scheduler_reliability.py` passed (`3 passed in 3.44s`, and passed inside the full 56-test suite):
1. `test_scheduler_restart_missed_policies_duplicate_prevention_and_dst`: **PASSED**
   - Verified pre-due tick does not fire early, post-restart `now_override` tick fires once, duplicate slot execution returns `SKIPPED_DUPLICATE`, `catch_up_once` vs `skip_missed` avoid backlog storms, and `America/New_York` DST transitions compute exact UTC timestamps.
2. `test_scheduler_overlap_cancellation_pause_emergency_stop_and_errors`: **PASSED**
   - Verified overlapping concurrent trigger returns `SKIPPED_OVERLAP`, mid-run `cancel_run` yields `CANCELLED`, `pause_all` persists across scheduler instances (`GLOBAL_PAUSED`), `emergency_stop` cancels active runs and blocks subsequent runs (`EMERGENCY_STOPPED`), and provider errors persist error notifications in SQLite.
3. `test_scheduler_real_browser_changing_webpage_condition_and_notification_persistence`: **PASSED**
   - Executed real Playwright `TaskRunner` against a mutating local `file://` HTML page (`$100.00` -> unchanged `$100.00` -> mutated `$75.00`) across three separate `AutomationScheduler` instances using `changed_from_previous`.
   - Verified baseline observation (`True`), unchanged (`False`), changed (`True`), and persisted SQLite notification containing `$75.00`.

