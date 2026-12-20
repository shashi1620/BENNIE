import asyncio
import contextlib
import uuid
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, Optional

import aiosqlite

from backend.api.websocket import ws_manager
from backend.automations.conditions import ConditionEvaluator
from backend.automations.repository import (
    AutomationRepository,
    NotificationRepository,
    SystemControlRepository,
    compute_next_run_at,
    utc_iso,
    utc_now,
)
from backend.database.db import get_db_connection
from backend.database.repository import TaskRepository
from backend.orchestration.task_runner import TaskRunner
from backend.safety.security import SecurityGuard
from backend.schemas.enums import RiskLevel, TaskStatus, TaskType


class AutomationScheduler:
    """
    Safe recurring and conditional workflow scheduler (Phase 8).
    Enforces:
      - Re-entrancy / overlap protection per automation ID
      - Cooldown window & max_runs budget
      - Unattended high-risk safety block unless explicit allow_high_risk permission
      - Conditional alerting via persistent notifications + WebSocket push
    """

    def __init__(self):
        self._worker_id: str = f"sched_{uuid.uuid4().hex[:8]}"
        self._in_flight: set[str] = set()
        self._active_runners: Dict[str, TaskRunner] = {}
        self._bg_task: Optional[asyncio.Task] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._previous_outputs: Dict[str, str] = {}

    async def get_control_state(self) -> Dict[str, Any]:
        return {
            "global_paused": await SystemControlRepository.get_flag("global_paused", default=False),
            "emergency_stop": await SystemControlRepository.get_flag("emergency_stop", default=False),
            "active_runs": list(self._active_runners.keys()),
        }

    async def pause_all(self) -> Dict[str, Any]:
        await SystemControlRepository.set_flag("global_paused", True)
        await self._log_audit(None, "automation.global_paused", "Scheduler globally paused")
        await ws_manager.broadcast_event("scheduler.state_changed", await self.get_control_state())
        return await self.get_control_state()

    async def resume_all(self) -> Dict[str, Any]:
        await SystemControlRepository.set_flag("global_paused", False)
        await SystemControlRepository.set_flag("emergency_stop", False)
        await self._log_audit(None, "automation.global_resumed", "Scheduler globally resumed")
        await ws_manager.broadcast_event("scheduler.state_changed", await self.get_control_state())
        return await self.get_control_state()

    async def emergency_stop(self) -> Dict[str, Any]:
        await SystemControlRepository.set_flag("emergency_stop", True)
        await SystemControlRepository.set_flag("global_paused", True)
        cancelled: list[str] = []
        for aid, runner in list(self._active_runners.items()):
            await runner.cancel()
            cancelled.append(aid)
        await self._log_audit(None, "automation.emergency_stop", f"Emergency stop triggered; cancelled={cancelled}")
        state = await self.get_control_state()
        state["cancelled_runs"] = cancelled
        await ws_manager.broadcast_event("scheduler.state_changed", state)
        return state

    async def cancel_run(self, automation_id: str) -> Dict[str, Any]:
        runner = self._active_runners.get(automation_id)
        if not runner:
            return {"cancelled": False, "automation_id": automation_id, "reason": "No active run"}
        await runner.cancel()
        await self._log_audit(runner.task_id, "automation.cancel_requested", f"Cancelled active run for {automation_id}")
        return {"cancelled": True, "automation_id": automation_id, "task_id": runner.task_id}

    async def start_background_loop(self, poll_seconds: float = 15.0) -> None:
        if self._bg_task is not None and not self._bg_task.done():
            return
        self._stop_event = asyncio.Event()
        self._bg_task = asyncio.create_task(self._loop(poll_seconds))

    async def stop_background_loop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._bg_task is not None:
            self._bg_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._bg_task
            self._bg_task = None

    async def _loop(self, poll_seconds: float) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.tick()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=poll_seconds)
            except asyncio.TimeoutError:
                continue

    @staticmethod
    def _is_high_risk_instruction(instruction: str) -> bool:
        risk = SecurityGuard.classify_risk("click", {"instruction": instruction})
        if risk == RiskLevel.HIGH:
            return True
        low = (instruction or "").lower()
        return any(
            kw in low
            for kw in (
                "transfer funds",
                "wire money",
                "complete purchase",
                "place order",
                "confirm payment",
                "delete account",
                "send email",
            )
        )

    @staticmethod
    async def _log_audit(task_id: Optional[str], event_type: str, details: str) -> None:
        async with get_db_connection() as db:
            await db.execute(
                "INSERT INTO audit_events (id, task_id, event_type, actor, details, timestamp) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    f"aud_{uuid.uuid4().hex[:8]}",
                    task_id,
                    event_type,
                    "automation_scheduler",
                    details,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            await db.commit()

    async def execute_automation(
        self,
        automation_id: str,
        trigger_reason: str = "scheduled",
        runner_fn: Optional[Callable[[TaskRunner], Awaitable[None]]] = None,
        scheduled_slot: Optional[str] = None,
    ) -> Dict[str, Any]:
        if await SystemControlRepository.get_flag("emergency_stop", default=False):
            return {"status": "EMERGENCY_STOPPED", "automation_id": automation_id}
        if trigger_reason == "scheduled" and await SystemControlRepository.get_flag("global_paused", default=False):
            return {"status": "GLOBAL_PAUSED", "automation_id": automation_id}

        auto = await AutomationRepository.get(automation_id)
        if not auto:
            return {"status": "NOT_FOUND", "automation_id": automation_id}

        if automation_id in self._in_flight:
            return {"status": "SKIPPED_OVERLAP", "automation_id": automation_id}

        trigger = auto.get("trigger") or {}
        interval_s = int(trigger.get("interval_seconds") or 3600)
        max_runs = auto.get("max_runs")
        run_count = int(auto.get("run_count") or 0)
        if max_runs is not None and run_count >= int(max_runs):
            await AutomationRepository.set_enabled(automation_id, False)
            return {"status": "MAX_RUNS_REACHED", "automation_id": automation_id}

        # Cooldown guard on automatic scheduled triggers
        cooldown_s = int(auto.get("cooldown_seconds") or 0)
        if trigger_reason == "scheduled" and auto.get("last_run_at") and cooldown_s > 0:
            try:
                last_dt = datetime.fromisoformat(auto["last_run_at"])
                if (datetime.now(timezone.utc) - last_dt).total_seconds() < cooldown_s:
                    return {"status": "SKIPPED_COOLDOWN", "automation_id": automation_id}
            except Exception:
                pass

        # Safe recurring policy: block unattended HIGH-risk workflows unless explicitly authorized
        perms = auto.get("permissions") or {}
        if self._is_high_risk_instruction(auto["task_instruction"]) and not bool(perms.get("allow_high_risk")):
            msg = "Blocked recurring execution of high-risk instruction without explicit allow_high_risk permission."
            res = await AutomationRepository.record_run(
                automation_id=automation_id,
                task_id=None,
                trigger_reason=trigger_reason,
                condition_matched=False,
                status="BLOCKED_SAFETY",
                summary=msg,
                interval_seconds=interval_s,
                disable_after_run=True,
            )
            notif = await NotificationRepository.create(
                title=f"Automation Blocked: {auto['name']}",
                message=msg,
                level="warning",
                automation_id=automation_id,
            )
            await self._log_audit(None, "automation.blocked_safety", f"{automation_id}: {msg}")
            await ws_manager.broadcast_event("notification.created", {"notification": notif})
            return res

        slot_key = scheduled_slot or (auto.get("next_run_at") if trigger_reason == "scheduled" else None)
        claimed = await AutomationRepository.claim_execution_lease(
            automation_id=automation_id,
            owner_token=self._worker_id,
            slot_key=slot_key,
            lease_seconds=300,
        )
        if not claimed:
            return {"status": "SKIPPED_DUPLICATE", "automation_id": automation_id, "slot_key": slot_key}

        self._in_flight.add(automation_id)
        task_id = f"auto_task_{uuid.uuid4().hex[:8]}"
        exec_key = f"{automation_id}@{slot_key}" if slot_key else None
        runner: Optional[TaskRunner] = None
        try:
            await TaskRepository.create_task(
                task_id=task_id,
                instruction=auto["task_instruction"],
                normalized_goal=auto["task_instruction"],
                task_type=TaskType.RESEARCH,
            )
            runner = TaskRunner(
                task_id=task_id,
                instruction=auto["task_instruction"],
                target_url=auto.get("target_url"),
            )
            self._active_runners[automation_id] = runner

            run_exc: Optional[Exception] = None
            try:
                if runner_fn is not None:
                    await runner_fn(runner)
                else:
                    await runner.run()
            except Exception as exc:
                run_exc = exc

            task_rec = await TaskRepository.get_task(task_id)
            if runner.is_cancelled or isinstance(run_exc, asyncio.CancelledError):
                task_status = TaskStatus.CANCELLED.value
                output_text = "Execution cancelled by user/emergency stop."
            elif run_exc is not None:
                task_status = TaskStatus.FAILED.value
                output_text = f"Execution error: {run_exc}"
            else:
                task_status = task_rec.status.value if task_rec else TaskStatus.FAILED.value
                output_text = (task_rec.result_summary if task_rec and task_rec.result_summary else "") or ""
                if not output_text and task_rec and task_rec.error_message:
                    output_text = task_rec.error_message
                if not output_text and task_rec and task_rec.evidence:
                    output_text = task_rec.evidence[0].content

            prev_text = self._previous_outputs.get(automation_id, "")
            if not prev_text:
                prior_runs = await AutomationRepository.list_runs(automation_id=automation_id, limit=1)
                if prior_runs and prior_runs[0].get("summary"):
                    prev_text = str(prior_runs[0]["summary"]).split("):", 1)[-1].strip()

            if task_status in (TaskStatus.FAILED.value, TaskStatus.BLOCKED.value, TaskStatus.CANCELLED.value):
                cond_matched = False
                cond_reason = f"Skipped condition match due to {task_status}"
            else:
                cond_matched, cond_reason = ConditionEvaluator.evaluate(
                    auto.get("condition"),
                    current_text=output_text,
                    previous_text=prev_text,
                )
                if output_text:
                    self._previous_outputs[automation_id] = output_text

            next_run_count = run_count + 1
            hit_max = max_runs is not None and next_run_count >= int(max_runs)
            run_summary = f"[{task_status}] Condition ({cond_reason}): {output_text[:240]}"
            rec = await AutomationRepository.record_run(
                automation_id=automation_id,
                task_id=task_id,
                trigger_reason=trigger_reason,
                condition_matched=cond_matched,
                status=task_status,
                summary=run_summary,
                interval_seconds=interval_s,
                disable_after_run=hit_max,
                execution_key=exec_key,
                slot_key=slot_key,
            )
            if cond_matched or task_status in (TaskStatus.FAILED.value, TaskStatus.BLOCKED.value):
                notif_level = "success" if task_status == TaskStatus.COMPLETED.value else ("error" if task_status == TaskStatus.FAILED.value else "warning")
                notif = await NotificationRepository.create(
                    title=f"Automation: {auto['name']}",
                    message=run_summary,
                    level=notif_level,
                    task_id=task_id,
                    automation_id=automation_id,
                )
                await ws_manager.broadcast_event("notification.created", {"notification": notif})
            await self._log_audit(task_id, f"automation.{task_status.lower()}", f"{automation_id}: {run_summary}")
            await ws_manager.broadcast_event("automation.executed", {"automation_id": automation_id, "run": rec})
            return {**rec, "task_id": task_id, "condition_reason": cond_reason}
        finally:
            self._active_runners.pop(automation_id, None)
            self._in_flight.discard(automation_id)
            await AutomationRepository.release_execution_lease(automation_id, slot_key=slot_key)

    async def tick(
        self,
        runner_fn: Optional[Callable[[TaskRunner], Awaitable[None]]] = None,
        now_override: Optional[datetime] = None,
    ) -> list[Dict[str, Any]]:
        if await SystemControlRepository.get_flag("emergency_stop", default=False):
            return []
        if await SystemControlRepository.get_flag("global_paused", default=False):
            return []

        now = (now_override or utc_now()).astimezone(timezone.utc)
        due = await AutomationRepository.list_due(now_iso=utc_iso(now))
        results: list[Dict[str, Any]] = []
        for item in due:
            due_iso = item.get("next_run_at")
            trigger = item.get("trigger") or {}
            interval_s = int(trigger.get("interval_seconds") or 3600)
            missed_policy = item.get("missed_policy") or "catch_up_once"
            grace_s = int(trigger.get("grace_seconds") or max(30, interval_s))
            tz_name = item.get("timezone") or "UTC"

            is_missed_stale = False
            if due_iso:
                try:
                    due_dt = datetime.fromisoformat(due_iso)
                    if due_dt.tzinfo is None:
                        due_dt = due_dt.replace(tzinfo=timezone.utc)
                    delay_s = (now - due_dt).total_seconds()
                    is_missed_stale = delay_s > grace_s
                except Exception:
                    is_missed_stale = False

            if is_missed_stale and missed_policy == "skip_missed":
                next_future = utc_iso(compute_next_run_at(trigger, after=now, tz_name=tz_name))
                await AutomationRepository.advance_next_run(
                    item["id"],
                    next_run_iso=next_future,
                    last_slot_key=due_iso,
                    status="SKIPPED_MISSED",
                )
                await self._log_audit(
                    None,
                    "automation.skipped_missed",
                    f"{item['id']}: missed slot {due_iso} exceeded grace={grace_s}s; next={next_future}",
                )
                results.append({
                    "status": "SKIPPED_MISSED",
                    "automation_id": item["id"],
                    "missed_slot": due_iso,
                    "next_run_at": next_future,
                })
                continue

            results.append(
                await self.execute_automation(
                    item["id"],
                    trigger_reason="scheduled",
                    runner_fn=runner_fn,
                    scheduled_slot=due_iso,
                )
            )
        return results


automation_scheduler = AutomationScheduler()

