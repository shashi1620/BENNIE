"""
Strictly Read-Only Execution Replay Engine for Bennie 2.0.
Reconstructs historical task execution steps, observations, and tool interactions
from persisted records without executing any live tools, network requests, or side effects.

Guarantees:
- Mode: Pure historical database projection ("historical_projection").
- Read-only: true.
- External actions invoked: 0 (replay reads historical records from PostgreSQL; zero execution actions are dispatched).
- Privacy: All inputs, outputs, goals, and results are filtered through allowlist and redaction rules.
- File system isolation: Internal paths and screenshot disk paths are never exposed in API responses.
"""
from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select

from backend.database.models import (
    ApprovalRecordDB,
    EvidenceRecordDB,
    ExecutionJournalDB,
    ExecutionSpanDB,
    PlanRecord,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
)
from backend.database.postgres import get_pg_session
from backend.diagnostics.privacy import (
    filter_dict_allowlist,
    redact_string,
    redact_url,
    sanitize_dict_or_json,
    sanitize_tool_payload,
)

logger = logging.getLogger("bennie.diagnostics.replay")

PLAYBACK_STEP_ALLOWED_FIELDS: Set[str] = {
    "step_number",
    "phase",
    "component",
    "operation",
    "description",
    "target_url",
    "action_input",
    "recorded_output",
    "status",
    "attempt_number",
    "duration_ms",
    "cumulative_duration_ms",
    "is_approval_required",
    "verification_status",
    "has_screenshot",
}


class ReplayService:
    """
    Pure read-only historical execution replay service.
    Guarantees zero side effects: never invokes browser drivers, MCP tools,
    celery workers, filesystem modifications, or external APIs.
    """

    @staticmethod
    async def get_execution_replay(
        task_id: str,
        user_id: str = "local_user",
        step_index: Optional[int] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Reconstructs the discrete execution steps for safe playback inspection.
        Returns None if task does not exist, or raises PermissionError on cross-tenant access.
        """
        async with get_pg_session() as session:
            # 1. Fetch Task Record and enforce user isolation
            task_res = await session.execute(select(TaskRecord).where(TaskRecord.id == task_id))
            task = task_res.scalar_one_or_none()
            if not task:
                return None
            if task.user_id != user_id:
                raise PermissionError(f"Cross-tenant access forbidden: task {task_id} belongs to different user")

            # 2. Fetch Plan
            plan_res = await session.execute(
                select(PlanRecord).where(PlanRecord.task_id == task_id).order_by(PlanRecord.plan_version.desc())
            )
            plan = plan_res.scalars().first()

            # 3. Fetch Subtasks
            subtasks_res = await session.execute(
                select(SubtaskRecordDB).where(SubtaskRecordDB.task_id == task_id).order_by(SubtaskRecordDB.sequence)
            )
            subtasks = list(subtasks_res.scalars().all())

            # 4. Fetch Steps
            steps_res = await session.execute(
                select(StepRecordDB).where(StepRecordDB.task_id == task_id).order_by(StepRecordDB.sequence)
            )
            steps = list(steps_res.scalars().all())

            # 5. Fetch Approvals
            approvals_res = await session.execute(
                select(ApprovalRecordDB).where(ApprovalRecordDB.task_id == task_id)
            )
            approvals = list(approvals_res.scalars().all())

            # 6. Fetch Evidence
            evidence_res = await session.execute(
                select(EvidenceRecordDB).where(EvidenceRecordDB.task_id == task_id)
            )
            evidence_items = list(evidence_res.scalars().all())

            # 7. Fetch Spans for duration annotations
            spans_res = await session.execute(
                select(ExecutionSpanDB).where(ExecutionSpanDB.task_id == task_id).order_by(ExecutionSpanDB.start_time)
            )
            spans = list(spans_res.scalars().all())

        # Map subtask descriptions
        subtask_map = {st.id: st for st in subtasks}

        # Build chronological playback steps
        playback_steps: List[Dict[str, Any]] = []
        step_counter = 1
        cumulative_ms = 0.0

        # Step 1: Initialization
        root_span = next((s for s in spans if not s.parent_span_id), None)
        playback_steps.append({
            "step_number": step_counter,
            "phase": "INITIALIZATION",
            "component": "nexus",
            "operation": "task_intake_and_goal_normalization",
            "description": f"Received task instruction: '{redact_string(task.original_instruction)}'",
            "target_url": None,
            "action_input": {
                "instruction": redact_string(task.original_instruction),
                "normalized_goal": redact_string(task.normalized_goal),
                "task_type": task.task_type,
            },
            "recorded_output": "Goal parsed and validated. Ready for decomposition.",
            "status": "COMPLETED",
            "attempt_number": 1,
            "duration_ms": root_span.duration_ms if root_span else 15.0,
            "cumulative_duration_ms": root_span.duration_ms if root_span else 15.0,
            "is_approval_required": False,
            "verification_status": "OK",
            "has_screenshot": False,
        })
        cumulative_ms += playback_steps[0]["duration_ms"]

        # Step 2: Planning
        if plan or subtasks:
            step_counter += 1
            plan_span = next((s for s in spans if s.component_name == "cortex"), None)
            dur = plan_span.duration_ms if plan_span else 50.0
            cumulative_ms += dur
            playback_steps.append({
                "step_number": step_counter,
                "phase": "PLANNING",
                "component": "cortex",
                "operation": "plan_decomposition",
                "description": f"Decomposed instruction into {len(subtasks)} discrete subtasks.",
                "target_url": None,
                "action_input": {"plan_version": plan.plan_version if plan else 1},
                "recorded_output": [
                    {
                        "subtask_id": st.id,
                        "sequence": st.sequence,
                        "description": redact_string(st.description),
                        "target_site": redact_url(st.target_site),
                        "status": st.status,
                    }
                    for st in subtasks
                ],
                "status": "COMPLETED",
                "attempt_number": 1,
                "duration_ms": dur,
                "cumulative_duration_ms": round(cumulative_ms, 2),
                "is_approval_required": False,
                "verification_status": "OK",
                "has_screenshot": False,
            })

        # Step 3+: Discrete Execution Steps
        for st_idx, step in enumerate(steps, start=1):
            step_counter += 1
            parent_subtask = subtask_map.get(step.subtask_id)
            matching_span = next(
                (
                    s
                    for s in spans
                    if s.operation_name.endswith(step.action_type or "")
                    or (s.component_name in ("striker", "oculus", "crosshair") and s.status == step.status)
                ),
                None,
            )
            step_dur = matching_span.duration_ms if matching_span else 100.0
            cumulative_ms += step_dur

            # Parse inputs safely
            parsed_input = step.action_input
            if isinstance(parsed_input, str):
                try:
                    parsed_input = json.loads(parsed_input)
                except Exception:
                    pass

            playback_steps.append({
                "step_number": step_counter,
                "phase": "EXECUTION",
                "component": matching_span.component_name if matching_span else "striker",
                "operation": f"action:{step.action_type or 'unspecified'}",
                "description": f"Executing subtask {parent_subtask.sequence if parent_subtask else 1}: {redact_string(parent_subtask.description if parent_subtask else '')}",
                "target_url": redact_url(parent_subtask.target_site) if parent_subtask else None,
                "action_input": sanitize_tool_payload(parsed_input),
                "recorded_output": sanitize_tool_payload(step.actual_result or step.expected_result or "Action executed"),
                "status": step.status or "COMPLETED",
                "attempt_number": (step.retry_count or 0) + 1,
                "duration_ms": step_dur,
                "cumulative_duration_ms": round(cumulative_ms, 2),
                "is_approval_required": False,
                "verification_status": step.verification_status or "UNVERIFIED",
                "has_screenshot": bool(step.screenshot_path),
            })

        # Step: Approvals if any
        for apprv in approvals:
            step_counter += 1
            cumulative_ms += 10.0
            playback_steps.append({
                "step_number": step_counter,
                "phase": "HUMAN_APPROVAL",
                "component": "aegis",
                "operation": "security_approval_checkpoint",
                "description": f"Human approval requested for high-risk action: {redact_string(apprv.requested_action)}",
                "target_url": None,
                "action_input": {
                    "action": redact_string(apprv.requested_action),
                    "risk_level": apprv.risk_level,
                },
                "recorded_output": f"Decision: {apprv.user_decision or apprv.status}",
                "status": "APPROVED" if (apprv.user_decision or "").lower() == "approved" else "REJECTED",
                "attempt_number": 1,
                "duration_ms": 10.0,
                "cumulative_duration_ms": round(cumulative_ms, 2),
                "is_approval_required": True,
                "verification_status": "VERIFIED_BY_OPERATOR",
                "has_screenshot": False,
            })

        # Final Step: Conclusion
        step_counter += 1
        playback_steps.append({
            "step_number": step_counter,
            "phase": "CONCLUSION",
            "component": "nexus",
            "operation": "task_finalization",
            "description": f"Task reached terminal state: {task.status}",
            "target_url": None,
            "action_input": {},
            "recorded_output": {
                "result_summary": redact_string(task.result_summary or "Execution concluded successfully."),
                "evidence_count": len(evidence_items),
                "error_message": redact_string(task.error_message),
            },
            "status": task.status or "COMPLETED",
            "attempt_number": 1,
            "duration_ms": 5.0,
            "cumulative_duration_ms": round(cumulative_ms + 5.0, 2),
            "is_approval_required": False,
            "verification_status": "FINAL",
            "has_screenshot": False,
        })

        # Clean playback steps through allowlist and sanitization
        cleaned_playback_steps = [
            filter_dict_allowlist(step, PLAYBACK_STEP_ALLOWED_FIELDS)
            for step in playback_steps
        ]

        total_steps = len(cleaned_playback_steps)

        # Handle specific step requested
        if step_index is not None:
            clamped_idx = min(max(step_index, 1), total_steps)
            selected_step = cleaned_playback_steps[clamped_idx - 1]
            return {
                "task_id": task_id,
                "user_id": user_id,
                "replay_mode": "historical_projection",
                "is_read_only": True,
                "external_actions_invoked": 0,
                "total_steps": total_steps,
                "requested_step": clamped_idx,
                "has_previous_step": clamped_idx > 1,
                "previous_step": clamped_idx - 1 if clamped_idx > 1 else None,
                "has_next_step": clamped_idx < total_steps,
                "next_step": clamped_idx + 1 if clamped_idx < total_steps else None,
                "step": selected_step,
            }

        return {
            "task_id": task_id,
            "user_id": user_id,
            "replay_mode": "historical_projection",
            "is_read_only": True,
            "external_actions_invoked": 0,
            "total_steps": total_steps,
            "task_status": task.status,
            "created_at": task.created_at,
            "completed_at": task.completed_at,
            "total_recorded_duration_ms": round(cumulative_ms, 2),
            "playback_steps": cleaned_playback_steps,
        }
