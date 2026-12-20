import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
import uuid
import pytest

from backend.automations.repository import (
    AutomationRepository,
    NotificationRepository,
    SystemControlRepository,
    compute_next_run_at,
    utc_iso,
)
from backend.automations.scheduler import AutomationScheduler
from backend.core.config import settings
from backend.database.db import init_db
from backend.database.repository import TaskRepository
from backend.models.provider import BaseModelProvider, ModelDecision
from backend.orchestration.task_runner import TaskRunner
from backend.schemas.enums import ActionType, TaskStatus


@pytest.mark.asyncio
async def test_scheduler_restart_missed_policies_duplicate_prevention_and_dst():
    await init_db()
    await SystemControlRepository.set_flag("global_paused", False)
    await SystemControlRepository.set_flag("emergency_stop", False)

    tag = uuid.uuid4().hex[:6]

    async def ok_runner(runner: TaskRunner):
        await TaskRepository.update_task_status(
            runner.task_id,
            TaskStatus.COMPLETED,
            result_summary=f"Extracted price=$79 ({runner.task_id})",
        )

    # 1. Schedule before due run -> restart scheduler instance -> does NOT fire early, fires when due
    future_iso = utc_iso(datetime.now(timezone.utc) + timedelta(minutes=10))
    auto_future = await AutomationRepository.create(
        name=f"Restart Future {tag}",
        task_instruction="Check catalog price",
        trigger={"mode": "interval", "interval_seconds": 300},
        next_run_at=future_iso,
        cooldown_seconds=0,
    )
    sched_a = AutomationScheduler()
    early_res = await sched_a.tick(runner_fn=ok_runner)
    assert not any(r.get("automation_id") == auto_future["id"] for r in early_res)

    # Simulate restart + time reaches due run
    sched_b = AutomationScheduler()
    due_res = await sched_b.tick(
        runner_fn=ok_runner,
        now_override=datetime.now(timezone.utc) + timedelta(minutes=11),
    )
    hit_future = [r for r in due_res if r.get("automation_id") == auto_future["id"]]
    assert len(hit_future) == 1
    assert hit_future[0]["status"] == "COMPLETED"

    # 2. Duplicate prevention across restarts for the same scheduled slot
    sched_c = AutomationScheduler()
    dup_res = await sched_c.execute_automation(
        auto_future["id"],
        trigger_reason="scheduled",
        runner_fn=ok_runner,
        scheduled_slot=future_iso,
    )
    assert dup_res["status"] == "SKIPPED_DUPLICATE"

    # 3. Missed execution policies: catch_up_once vs skip_missed
    past_missed = utc_iso(datetime.now(timezone.utc) - timedelta(minutes=30))
    auto_catchup = await AutomationRepository.create(
        name=f"Catchup {tag}",
        task_instruction="Check price catchup",
        trigger={"mode": "interval", "interval_seconds": 60, "grace_seconds": 30},
        missed_policy="catch_up_once",
        next_run_at=past_missed,
        cooldown_seconds=0,
    )
    auto_skip = await AutomationRepository.create(
        name=f"SkipMissed {tag}",
        task_instruction="Check price skip",
        trigger={"mode": "interval", "interval_seconds": 60, "grace_seconds": 30},
        missed_policy="skip_missed",
        next_run_at=past_missed,
        cooldown_seconds=0,
    )
    sched_d = AutomationScheduler()
    missed_tick = await sched_d.tick(runner_fn=ok_runner)
    cu_hits = [r for r in missed_tick if r.get("automation_id") == auto_catchup["id"]]
    sk_hits = [r for r in missed_tick if r.get("automation_id") == auto_skip["id"]]
    assert len(cu_hits) == 1 and cu_hits[0]["status"] == "COMPLETED"
    assert len(sk_hits) == 1 and sk_hits[0]["status"] == "SKIPPED_MISSED"
    # Second tick immediately after restart must NOT backlog-storm catch_up_once
    second_tick = await AutomationScheduler().tick(runner_fn=ok_runner)
    assert not any(r.get("automation_id") in (auto_catchup["id"], auto_skip["id"]) for r in second_tick)

    # 4. Timezone & DST wall-clock preservation (America/New_York spring forward 2026-03-08 & fall back 2026-11-01)
    # Winter EST (UTC-5): 2026-03-07 20:00Z -> next 09:00 America/New_York is 2026-03-08 13:00Z (EDT UTC-4!)
    before_spring = datetime(2026, 3, 7, 20, 0, tzinfo=timezone.utc)
    next_spring = compute_next_run_at({"type": "daily", "daily_time": "09:00"}, after=before_spring, tz_name="America/New_York")
    assert next_spring == datetime(2026, 3, 8, 13, 0, tzinfo=timezone.utc)
    # Fall back EDT (UTC-4) -> EST (UTC-5): 2026-10-31 20:00Z -> next 09:00 NY is 2026-11-01 14:00Z!
    before_fall = datetime(2026, 10, 31, 20, 0, tzinfo=timezone.utc)
    next_fall = compute_next_run_at({"type": "daily", "daily_time": "09:00"}, after=before_fall, tz_name="America/New_York")
    assert next_fall == datetime(2026, 11, 1, 14, 0, tzinfo=timezone.utc)

    # Clean up test automations
    for aid in (auto_future["id"], auto_catchup["id"], auto_skip["id"]):
        await AutomationRepository.delete(aid)


@pytest.mark.asyncio
async def test_scheduler_overlap_cancellation_pause_emergency_stop_and_errors():
    await init_db()
    await SystemControlRepository.set_flag("global_paused", False)
    await SystemControlRepository.set_flag("emergency_stop", False)
    tag = uuid.uuid4().hex[:6]
    sched = AutomationScheduler()

    auto = await AutomationRepository.create(
        name=f"Control Auto {tag}",
        task_instruction="Check page updates",
        trigger={"mode": "interval", "interval_seconds": 30},
        cooldown_seconds=0,
        max_runs=3,
    )

    started_evt = asyncio.Event()
    release_evt = asyncio.Event()

    async def slow_runner(runner: TaskRunner):
        started_evt.set()
        while not runner.is_cancelled and not release_evt.is_set():
            await asyncio.sleep(0.05)
        if runner.is_cancelled:
            await TaskRepository.update_task_status(runner.task_id, TaskStatus.CANCELLED, error_message="Cancelled")
        else:
            await TaskRepository.update_task_status(runner.task_id, TaskStatus.COMPLETED, result_summary="Slow done")

    # 1. Overlapping concurrent trigger must be skipped cleanly
    task_run = asyncio.create_task(sched.execute_automation(auto["id"], trigger_reason="manual", runner_fn=slow_runner))
    await started_evt.wait()
    overlap = await sched.execute_automation(auto["id"], trigger_reason="manual", runner_fn=slow_runner)
    assert overlap["status"] == "SKIPPED_OVERLAP"
    release_evt.set()
    first_res = await task_run
    assert first_res["status"] == "COMPLETED"

    # 2. Mid-run cancellation
    started_evt.clear()
    release_evt.clear()
    cancel_task = asyncio.create_task(sched.execute_automation(auto["id"], trigger_reason="manual", runner_fn=slow_runner))
    await started_evt.wait()
    cancel_info = await sched.cancel_run(auto["id"])
    assert cancel_info["cancelled"] is True
    cancelled_res = await cancel_task
    assert cancelled_res["status"] == "CANCELLED"

    # 3. Global Pause persists across scheduler instances
    await sched.pause_all()
    sched_restarted = AutomationScheduler()
    paused_state = await sched_restarted.get_control_state()
    assert paused_state["global_paused"] is True
    paused_exec = await sched_restarted.execute_automation(auto["id"], trigger_reason="scheduled", runner_fn=slow_runner)
    assert paused_exec["status"] == "GLOBAL_PAUSED"
    await sched_restarted.resume_all()

    # 4. Emergency Stop cancels active execution and persists block across restarts
    started_evt.clear()
    emerg_task = asyncio.create_task(sched_restarted.execute_automation(auto["id"], trigger_reason="manual", runner_fn=slow_runner))
    await started_evt.wait()
    stop_res = await sched_restarted.emergency_stop()
    assert stop_res["emergency_stop"] is True
    assert auto["id"] in stop_res["cancelled_runs"]
    emerg_done = await emerg_task
    assert emerg_done["status"] == "CANCELLED"
    blocked_after = await AutomationScheduler().execute_automation(auto["id"], trigger_reason="manual", runner_fn=slow_runner)
    assert blocked_after["status"] == "EMERGENCY_STOPPED"
    await AutomationScheduler().resume_all()

    # 5. Provider error / unreachable target creates persistent error notification & fails cleanly
    async def crash_runner(runner: TaskRunner):
        raise RuntimeError("Simulated unreachable host / provider error")

    err_auto = await AutomationRepository.create(
        name=f"Error Auto {tag}",
        task_instruction="Check unreachable site",
        trigger={"mode": "interval", "interval_seconds": 30},
        cooldown_seconds=0,
    )
    err_res = await sched_restarted.execute_automation(err_auto["id"], trigger_reason="manual", runner_fn=crash_runner)
    assert err_res["status"] == "FAILED"
    notifs = await NotificationRepository.list_all(limit=20)
    assert any(n.get("automation_id") == err_auto["id"] and n.get("level") == "error" for n in notifs)

    await AutomationRepository.delete(auto["id"])
    await AutomationRepository.delete(err_auto["id"])


class _DynamicPriceProvider(BaseModelProvider):
    """Scripted real-browser provider: extracts page text then finishes."""
    async def decide_next_action(self, goal, current_url, dom_summary, history, step_index, retry_count=0, memory_context=None, page_text_snippet=""):
        if not any(h.get("action_type") == "extract_text" for h in history):
            return ModelDecision(action=ActionType.EXTRACT_TEXT, reason="Extract current page price", expected_result="Price extracted")
        return ModelDecision(
            action=ActionType.FINISH,
            is_task_complete=True,
            final_summary=page_text_snippet.strip()[:200],
            reason="Extracted visible price",
            expected_result="Done",
        )


@pytest.mark.asyncio
async def test_scheduler_real_browser_changing_webpage_condition_and_notification_persistence(tmp_path: Path):
    await init_db()
    await SystemControlRepository.set_flag("global_paused", False)
    await SystemControlRepository.set_flag("emergency_stop", False)

    page_file = tmp_path / "price_watch.html"

    def write_page(price: str) -> None:
        page_file.write_text(
            f"<html><head><title>Widget Offer</title></head><body><h1>Widget Offer</h1><p>Current price: {price}</p></body></html>",
            encoding="utf-8",
        )

    write_page("$100.00")

    tag = uuid.uuid4().hex[:6]
    url = page_file.as_uri()
    auto = await AutomationRepository.create(
        name=f"Price Watch {tag}",
        task_instruction=f"Visit {url} and extract the current price.",
        target_url=url,
        trigger={"mode": "interval", "interval_seconds": 60},
        condition={"type": "changed_from_previous"},
        cooldown_seconds=0,
    )

    orig_delay = settings.action_delay_ms
    settings.action_delay_ms = 50
    try:
        async def run_real(runner: TaskRunner):
            runner.model_provider = _DynamicPriceProvider()
            await runner.run()

        sched1 = AutomationScheduler()
        r1 = await sched1.execute_automation(auto["id"], trigger_reason="manual", runner_fn=run_real)
        assert r1["status"] == "COMPLETED"
        assert "$100.00" in r1["summary"]
        assert r1["condition_matched"] is True  # First baseline observation recorded

        # Unchanged content across fresh scheduler instance -> condition_matched False
        sched2 = AutomationScheduler()
        r2 = await sched2.execute_automation(auto["id"], trigger_reason="manual", runner_fn=run_real)
        assert r2["condition_matched"] is False

        # Mutate live webpage content -> condition_matched True + notification persisted in SQLite!
        write_page("$75.00")
        sched3 = AutomationScheduler()
        r3 = await sched3.execute_automation(auto["id"], trigger_reason="manual", runner_fn=run_real)
        assert r3["status"] == "COMPLETED"
        assert "$75.00" in r3["summary"]
        assert r3["condition_matched"] is True

        persisted_notifs = await NotificationRepository.list_all(limit=30)
        matched_notif = [n for n in persisted_notifs if n.get("automation_id") == auto["id"]]
        assert len(matched_notif) >= 1
        assert "$75.00" in matched_notif[0]["message"]
    finally:
        settings.action_delay_ms = orig_delay
        await AutomationRepository.delete(auto["id"])

