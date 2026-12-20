"""
Execution Timeline Reconstruction Engine for Bennie 2.0.
Reconstructs chronological execution histories from distributed execution spans,
journal entries, subtasks, steps, tool executions, and audit records.
Guarantees deterministic ordering, privacy allowlist filtering, and memory safety.
"""
from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

from sqlalchemy import select

from backend.database.models import (
    ApprovalRecordDB,
    AuditEventRecordDB,
    ExecutionJournalDB,
    ExecutionSpanDB,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
    ToolExecutionDB,
)
from backend.database.postgres import get_pg_session
from backend.diagnostics.privacy import (
    filter_dict_allowlist,
    redact_string,
    redact_url,
    sanitize_dict_or_json,
    sanitize_tool_payload,
)

logger = logging.getLogger("bennie.diagnostics.timeline")

ALLOWED_EVENT_FIELDS: Set[str] = {
    "event_id",
    "event_type",
    "timestamp",
    "trace_id",
    "span_id",
    "parent_span_id",
    "component_name",
    "operation_name",
    "status",
    "start_time",
    "end_time",
    "duration_ms",
    "attempt_number",
    "error_category",
    "error_details",
    "attributes",
    "evidence_status",
    "children_span_ids",
    "source_record_id",
}


def _parse_timestamp(ts: Any) -> datetime:
    """Safely normalizes varied database timestamp formats into UTC datetime."""
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    if isinstance(ts, str) and ts:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                return dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except Exception:
            pass
    return datetime.fromtimestamp(0, tz=timezone.utc)


class TimelineService:
    """Read-only execution timeline reconstruction service."""

    @staticmethod
    async def get_execution_timeline(
        task_id: str,
        user_id: str = "local_user",
        page: int = 1,
        limit: int = 50,
        component_name: Optional[str] = None,
        status: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Reconstructs the full chronological event timeline for a task,
        including span tree hierarchies, journal transitions, tool executions,
        and approval/audit checkpoints.
        Returns None if task does not exist, or raises PermissionError on cross-tenant access.
        """
        limit = min(max(limit, 1), 100)
        offset = max(page - 1, 0) * limit

        async with get_pg_session() as session:
            # 1. Fetch Task Record and enforce user isolation
            task_res = await session.execute(select(TaskRecord).where(TaskRecord.id == task_id))
            task = task_res.scalar_one_or_none()
            if not task:
                return None
            if task.user_id != user_id:
                raise PermissionError(f"Cross-tenant access forbidden: task {task_id} belongs to different user")

            # 2. Fetch Execution Spans
            span_stmt = select(ExecutionSpanDB).where(ExecutionSpanDB.task_id == task_id)
            if component_name:
                span_stmt = span_stmt.where(ExecutionSpanDB.component_name == component_name)
            if status:
                span_stmt = span_stmt.where(ExecutionSpanDB.status == status)
            spans_res = await session.execute(span_stmt)
            spans = list(spans_res.scalars().all())

            # 3. Fetch Execution Journal entries
            journal_res = await session.execute(
                select(ExecutionJournalDB).where(ExecutionJournalDB.task_id == task_id)
            )
            journal_entries = list(journal_res.scalars().all())

            # 4. Fetch Subtasks and Steps
            subtasks_res = await session.execute(
                select(SubtaskRecordDB).where(SubtaskRecordDB.task_id == task_id).order_by(SubtaskRecordDB.sequence)
            )
            subtasks = list(subtasks_res.scalars().all())

            steps_res = await session.execute(
                select(StepRecordDB).where(StepRecordDB.task_id == task_id).order_by(StepRecordDB.sequence)
            )
            steps = list(steps_res.scalars().all())

            # 5. Fetch Tool Executions
            tools_res = await session.execute(
                select(ToolExecutionDB).where(ToolExecutionDB.task_id == task_id)
            )
            tool_execs = list(tools_res.scalars().all())

            # 6. Fetch Approvals & Audit Events
            approvals_res = await session.execute(
                select(ApprovalRecordDB).where(ApprovalRecordDB.task_id == task_id)
            )
            approvals = list(approvals_res.scalars().all())

            audit_res = await session.execute(
                select(AuditEventRecordDB).where(AuditEventRecordDB.task_id == task_id)
            )
            audit_events = list(audit_res.scalars().all())

        # Build Span Index for Parent-Child Analysis
        span_by_id = {s.span_id: s for s in spans}
        children_by_parent: Dict[str, List[str]] = {}
        for s in spans:
            if s.parent_span_id:
                children_by_parent.setdefault(s.parent_span_id, []).append(s.span_id)

        # Cross-reference Tool Executions and Spans to avoid duplicate events
        matched_tool_ids: Set[str] = set()
        matched_span_ids: Set[str] = set()

        for s in spans:
            # Check if this span represents a tool operation
            s_attrs = s.attributes or {}
            for te in tool_execs:
                if (
                    te.id == s_attrs.get("tool_execution_id")
                    or te.execution_id == s_attrs.get("execution_id")
                    or (te.tool_name in s.operation_name and te.specialist == s.component_name)
                ):
                    matched_tool_ids.add(te.id)
                    matched_span_ids.add(s.span_id)
                    break

        # Unify all records into standardized chronological Timeline Events
        raw_events: List[Dict[str, Any]] = []

        # A. Spans
        for s in spans:
            is_orphan = bool(s.parent_span_id and s.parent_span_id not in span_by_id)
            if is_orphan:
                evidence_status = "DISCONNECTED_PARENT"
            elif s.component_name in ("striker", "oculus", "crosshair"):
                evidence_status = "CORRELATED_TOOL" if s.span_id in matched_span_ids else "NO_TOOL_EXECUTION_RECORD"
            else:
                evidence_status = "RECORDED"

            clean_attrs = sanitize_tool_payload(s.attributes or {})
            if isinstance(clean_attrs, dict):
                clean_attrs["tool_execution_correlated"] = s.span_id in matched_span_ids

            event = {
                "event_id": f"span_{s.span_id}",
                "event_type": "SPAN",
                "timestamp": s.start_time.isoformat() if s.start_time else "",
                "_sort_key_dt": _parse_timestamp(s.start_time),
                "trace_id": s.trace_id,
                "span_id": s.span_id,
                "parent_span_id": s.parent_span_id,
                "component_name": s.component_name,
                "operation_name": s.operation_name,
                "status": s.status,
                "start_time": s.start_time.isoformat() if s.start_time else None,
                "end_time": s.end_time.isoformat() if s.end_time else None,
                "duration_ms": s.duration_ms,
                "attempt_number": s.attempt_number,
                "error_category": s.error_category,
                "error_details": redact_string(s.error_details),
                "attributes": clean_attrs,
                "evidence_status": evidence_status,
                "children_span_ids": children_by_parent.get(s.span_id, []),
                "source_record_id": s.span_id,
            }
            raw_events.append(event)

        # B. Tool Executions without a corresponding span
        for te in tool_execs:
            if te.id not in matched_tool_ids:
                clean_params = sanitize_tool_payload(te.parameters_json)
                event = {
                    "event_id": f"tool_{te.id}",
                    "event_type": "TOOL_EXECUTION",
                    "timestamp": te.started_at or "",
                    "_sort_key_dt": _parse_timestamp(te.started_at),
                    "trace_id": None,
                    "span_id": None,
                    "parent_span_id": None,
                    "component_name": te.specialist or "striker",
                    "operation_name": f"tool:{te.tool_name}",
                    "status": te.status or ("COMPLETED" if te.success else "ERROR"),
                    "start_time": te.started_at,
                    "end_time": te.completed_at,
                    "duration_ms": te.latency_ms,
                    "attempt_number": (te.retry_count or 0) + 1,
                    "error_category": "TOOL_FAILURE" if not te.success else None,
                    "error_details": redact_string(te.error),
                    "attributes": {
                        "tool_name": te.tool_name,
                        "specialist": te.specialist,
                        "celery_task_id": te.celery_task_id,
                        "mcp_server": te.mcp_server,
                        "parameters": clean_params,
                        "has_telemetry_span": False,
                    },
                    "evidence_status": "NO_CORRESPONDING_SPAN",
                    "children_span_ids": [],
                    "source_record_id": te.id,
                }
                raw_events.append(event)

        # C. Audit Events
        for audit in audit_events:
            event = {
                "event_id": f"audit_{audit.id}",
                "event_type": "AUDIT_EVENT",
                "timestamp": audit.timestamp or "",
                "_sort_key_dt": _parse_timestamp(audit.timestamp),
                "trace_id": None,
                "span_id": None,
                "parent_span_id": None,
                "component_name": "aegis_audit",
                "operation_name": f"audit:{audit.event_type}",
                "status": "RECORDED",
                "start_time": audit.timestamp,
                "end_time": audit.timestamp,
                "duration_ms": 0.0,
                "attempt_number": 1,
                "error_category": None,
                "error_details": None,
                "attributes": {
                    "event_type": audit.event_type,
                    "actor": redact_string(audit.actor),
                    "details": sanitize_dict_or_json(audit.details),
                },
                "evidence_status": "RECORDED",
                "children_span_ids": [],
                "source_record_id": audit.id,
            }
            raw_events.append(event)

        # D. Journal entries
        for j in journal_entries:
            raw_events.append({
                "event_id": f"journal_{j.id}",
                "event_type": "JOURNAL_STEP",
                "timestamp": j.started_at or j.created_at,
                "_sort_key_dt": _parse_timestamp(j.started_at or j.created_at),
                "trace_id": j.trace_id,
                "span_id": None,
                "parent_span_id": j.parent_span_id,
                "component_name": j.specialist,
                "operation_name": f"journal_intent:{j.tool_name}",
                "status": j.status,
                "start_time": j.started_at or j.created_at,
                "end_time": j.completed_at,
                "duration_ms": None,
                "attempt_number": j.attempt_number,
                "error_category": None,
                "error_details": redact_string(j.error_message),
                "attributes": {
                    "tool_name": j.tool_name,
                    "idempotency_token": j.idempotency_token,
                    "supports_token": j.supports_token,
                    "reconciliation_notes": redact_string(j.reconciliation_notes),
                },
                "evidence_status": "RECORDED",
                "children_span_ids": [],
                "source_record_id": str(j.id),
            })

        # E. Approvals
        for apprv in approvals:
            raw_events.append({
                "event_id": f"approval_{apprv.id}",
                "event_type": "APPROVAL_EVENT",
                "timestamp": apprv.timestamp or "",
                "_sort_key_dt": _parse_timestamp(apprv.timestamp),
                "trace_id": None,
                "span_id": None,
                "parent_span_id": None,
                "component_name": "aegis",
                "operation_name": "human_approval_checkpoint",
                "status": apprv.user_decision or apprv.status or "AWAITING_APPROVAL",
                "start_time": apprv.timestamp,
                "end_time": apprv.timestamp,
                "duration_ms": 0.0,
                "attempt_number": 1,
                "error_category": None,
                "error_details": None,
                "attributes": {
                    "requested_action": redact_string(apprv.requested_action),
                    "risk_level": apprv.risk_level,
                    "decision": apprv.user_decision,
                },
                "evidence_status": "RECORDED",
                "children_span_ids": [],
                "source_record_id": str(apprv.id),
            })

        # F. Steps
        for step in steps:
            raw_events.append({
                "event_id": f"step_{step.id}",
                "event_type": "PLAN_STEP",
                "timestamp": step.started_at or "",
                "_sort_key_dt": _parse_timestamp(step.started_at),
                "trace_id": None,
                "span_id": None,
                "parent_span_id": None,
                "component_name": "cortex",
                "operation_name": f"step:{step.action_type or 'action'}",
                "status": step.status or "COMPLETED",
                "start_time": step.started_at,
                "end_time": step.completed_at,
                "duration_ms": None,
                "attempt_number": (step.retry_count or 0) + 1,
                "error_category": None,
                "error_details": None,
                "attributes": {
                    "subtask_id": step.subtask_id,
                    "sequence": step.sequence,
                    "action_input": sanitize_tool_payload(step.action_input),
                    "expected_result": redact_string(step.expected_result),
                    "verification_status": step.verification_status,
                    "has_screenshot": bool(step.screenshot_path),
                },
                "evidence_status": "RECORDED",
                "children_span_ids": [],
                "source_record_id": str(step.id),
            })

        # Deterministic sorting: primary key is UTC timestamp, secondary key is event_id string
        raw_events.sort(key=lambda x: (x["_sort_key_dt"], str(x["event_id"])))

        # Remove internal sort key and enforce response allowlist
        cleaned_events: List[Dict[str, Any]] = []
        for ev in raw_events:
            ev.pop("_sort_key_dt", None)
            cleaned_events.append(filter_dict_allowlist(ev, ALLOWED_EVENT_FIELDS))

        total_records = len(cleaned_events)
        paged_events = cleaned_events[offset : offset + limit]

        # Trace completeness check
        root_spans = [s for s in spans if not s.parent_span_id]
        orphan_spans = [s for s in spans if s.parent_span_id and s.parent_span_id not in span_by_id]
        if not spans:
            completeness = "NO_TELEMETRY"
        elif orphan_spans:
            completeness = "PARTIAL_DISCONNECTED"
        elif not root_spans:
            completeness = "MISSING_ROOT"
        else:
            completeness = "COMPLETE"

        # Build Hierarchical Span Tree with Cycle Detection and Depth Bound (Max Depth 15)
        def _build_tree(node_id: str, visited: Set[str], depth: int = 0, is_orphan: bool = False) -> Dict[str, Any]:
            if node_id in visited or depth > 15:
                return {
                    "span_id": node_id,
                    "cycle_detected": node_id in visited,
                    "depth_limit_reached": depth > 15,
                    "children": [],
                }
            visited.add(node_id)
            sp = span_by_id[node_id]
            child_ids = children_by_parent.get(node_id, [])
            return {
                "span_id": sp.span_id,
                "trace_id": sp.trace_id,
                "parent_span_id": sp.parent_span_id,
                "component_name": sp.component_name,
                "operation_name": sp.operation_name,
                "status": sp.status,
                "duration_ms": sp.duration_ms,
                "attempt_number": sp.attempt_number,
                "is_orphan": is_orphan,
                "children": [_build_tree(cid, visited.copy(), depth + 1, False) for cid in child_ids],
            }

        # Build complete tree: true roots (parent_span_id is None) + orphan roots
        # Avoid duplicate rendering: track spans reachable from earlier roots
        reachable_ids: Set[str] = set()

        def _mark_reachable(nid: str, seen: Set[str]):
            seen.add(nid)
            for cid in children_by_parent.get(nid, []):
                if cid not in seen:
                    _mark_reachable(cid, seen)

        span_tree = []
        for r in root_spans:
            span_tree.append(_build_tree(r.span_id, set(), 0, False))
            _mark_reachable(r.span_id, reachable_ids)

        for o in orphan_spans:
            if o.span_id not in reachable_ids:
                span_tree.append(_build_tree(o.span_id, set(), 0, True))
                _mark_reachable(o.span_id, reachable_ids)

        return {
            "task_id": task_id,
            "user_id": user_id,
            "task_title": redact_string(task.title or task.original_instruction or "Untitled Task"),
            "task_status": task.status,
            "created_at": task.created_at,
            "completed_at": task.completed_at,
            "trace_completeness": completeness,
            "root_trace_id": root_spans[0].trace_id if root_spans else (spans[0].trace_id if spans else None),
            "summary": {
                "total_events": total_records,
                "total_spans": len(spans),
                "total_journal_entries": len(journal_entries),
                "total_subtasks": len(subtasks),
                "total_steps": len(steps),
                "total_approvals": len(approvals),
                "total_tool_executions": len(tool_execs),
                "total_audit_events": len(audit_events),
                "orphan_spans_count": len(orphan_spans),
            },
            "pagination": {
                "page": page,
                "limit": limit,
                "total_records": total_records,
                "total_pages": max((total_records + limit - 1) // limit, 1),
            },
            "span_tree": span_tree,
            "events": paged_events,
        }
