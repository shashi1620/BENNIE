"""
Automated Execution Diagnostics and Health Intelligence Engine for Bennie 2.0.
Performs deep technical forensics on distributed execution traces, journal state transitions,
broken parent-child spans, external execution ambiguities, and verification failures.
"""
from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import select

from backend.database.models import (
    ApprovalRecordDB,
    ExecutionJournalDB,
    ExecutionSpanDB,
    ExecutionState,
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
from backend.telemetry.errors import ErrorCategory, classify_error

logger = logging.getLogger("bennie.diagnostics.summary")


class DiagnosticsService:
    """Read-only automated diagnostics engine for task executions."""

    @staticmethod
    async def get_diagnostics_summary(
        task_id: str,
        user_id: str = "local_user",
    ) -> Optional[Dict[str, Any]]:
        """
        Analyzes a task execution and produces a detailed forensic diagnostic summary.
        Distinguishes factual recorded evidence from inferred root-cause explanations.
        Returns None if task not found, or raises PermissionError on cross-tenant access.
        """
        async with get_pg_session() as session:
            # 1. Fetch Task Record and enforce user isolation
            task_res = await session.execute(select(TaskRecord).where(TaskRecord.id == task_id))
            task = task_res.scalar_one_or_none()
            if not task:
                return None
            if task.user_id != user_id:
                raise PermissionError(f"Cross-tenant access forbidden: task {task_id} belongs to different user")

            # 2. Fetch Spans
            spans_res = await session.execute(
                select(ExecutionSpanDB).where(ExecutionSpanDB.task_id == task_id).order_by(ExecutionSpanDB.start_time)
            )
            spans = list(spans_res.scalars().all())

            # 3. Fetch Journal entries
            journal_res = await session.execute(
                select(ExecutionJournalDB).where(ExecutionJournalDB.task_id == task_id)
            )
            journal_entries = list(journal_res.scalars().all())

            # 4. Fetch Subtasks and Steps
            subtasks_res = await session.execute(
                select(SubtaskRecordDB).where(SubtaskRecordDB.task_id == task_id)
            )
            subtasks = list(subtasks_res.scalars().all())

            steps_res = await session.execute(
                select(StepRecordDB).where(StepRecordDB.task_id == task_id)
            )
            steps = list(steps_res.scalars().all())

            # 5. Fetch Approvals
            approvals_res = await session.execute(
                select(ApprovalRecordDB).where(ApprovalRecordDB.task_id == task_id)
            )
            approvals = list(approvals_res.scalars().all())

            # 6. Fetch Tool Executions
            tools_res = await session.execute(
                select(ToolExecutionDB).where(ToolExecutionDB.task_id == task_id)
            )
            tool_execs = list(tools_res.scalars().all())

        # --- Diagnostic Analysis ---
        span_ids = {s.span_id for s in spans}
        root_spans = [s for s in spans if not s.parent_span_id]

        recorded_evidence: List[Dict[str, Any]] = []
        inferred_explanations: List[Dict[str, Any]] = []

        # 1. Failed or Incomplete Stages
        failed_stages: List[Dict[str, Any]] = []
        for s in spans:
            if s.status == "ERROR":
                cat = s.error_category or classify_error(s.error_details, component=s.component_name).value
                clean_err = redact_string(s.error_details)
                failed_stages.append({
                    "component": s.component_name,
                    "operation": s.operation_name,
                    "span_id": s.span_id,
                    "error_category": cat,
                    "error_details": clean_err,
                    "attempt_number": s.attempt_number,
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": "ERROR",
                    "fact": f"Span '{s.operation_name}' failed with category {cat}: {clean_err}",
                })

        for step in steps:
            if (step.status or "").upper() in ("FAILED", "ERROR"):
                clean_step_res = redact_string(step.actual_result)
                failed_stages.append({
                    "component": "cortex",
                    "operation": f"step:{step.action_type}",
                    "step_id": step.id,
                    "error_category": "STEP_EXECUTION_FAILURE",
                    "error_details": clean_step_res,
                    "attempt_number": (step.retry_count or 0) + 1,
                })

        for te in tool_execs:
            if (te.status or "").upper() in ("FAILED", "ERROR"):
                clean_tool_err = redact_string(te.error or te.result)
                failed_stages.append({
                    "component": "tool_execution",
                    "operation": f"tool:{te.tool_name}",
                    "tool_id": te.id,
                    "error_category": "TOOL_EXECUTION_FAILURE",
                    "error_details": clean_tool_err,
                    "attempt_number": 1,
                })
                recorded_evidence.append({
                    "source": "tool_executions",
                    "id": te.id,
                    "status": "ERROR",
                    "fact": f"Tool execution '{te.tool_name}' failed: {clean_tool_err}",
                })

        # 2. Broken Parent-Child Relationships
        broken_relationships: List[Dict[str, Any]] = []
        for s in spans:
            if s.parent_span_id and s.parent_span_id not in span_ids:
                broken_relationships.append({
                    "span_id": s.span_id,
                    "parent_span_id": s.parent_span_id,
                    "component": s.component_name,
                    "operation": s.operation_name,
                    "issue": "MISSING_PARENT_SPAN_IN_TRACE",
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": "UNLINKED",
                    "fact": f"Span '{s.operation_name}' specifies parent_span_id '{s.parent_span_id}' which does not exist in trace.",
                })

        if spans and not root_spans:
            broken_relationships.append({
                "issue": "NO_ROOT_SPAN",
                "detail": "Task contains spans but no genuine root span without parent was found.",
            })

        # 3. Retries and Recovery Attempts
        retries: List[Dict[str, Any]] = []
        recovery_attempts: List[Dict[str, Any]] = []
        for s in spans:
            if s.attempt_number > 1:
                retries.append({
                    "span_id": s.span_id,
                    "component": s.component_name,
                    "operation": s.operation_name,
                    "attempt_number": s.attempt_number,
                    "status": s.status,
                })
            if s.component_name == "phoenix":
                clean_phoenix_details = redact_string(s.error_details)
                recovery_attempts.append({
                    "span_id": s.span_id,
                    "operation": s.operation_name,
                    "status": s.status,
                    "details": clean_phoenix_details,
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": s.status,
                    "fact": f"Phoenix self-healing intervention executed: {s.operation_name}.",
                })

        for j in journal_entries:
            if j.attempt_number > 1:
                retries.append({
                    "journal_id": j.id,
                    "logical_execution_id": j.logical_execution_id,
                    "tool_name": j.tool_name,
                    "attempt_number": j.attempt_number,
                    "status": j.status,
                })

        # 4. Timeouts
        timeouts: List[Dict[str, Any]] = []
        for s in spans:
            if s.error_category == ErrorCategory.TIMEOUT.value or "timeout" in (s.error_details or "").lower():
                clean_timeout_err = redact_string(s.error_details)
                timeouts.append({
                    "span_id": s.span_id,
                    "component": s.component_name,
                    "operation": s.operation_name,
                    "duration_ms": s.duration_ms,
                    "error": clean_timeout_err,
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": "TIMEOUT",
                    "fact": f"Operation '{s.operation_name}' timed out after {s.duration_ms}ms.",
                })

        # 5. Security Blocks
        security_blocks: List[Dict[str, Any]] = []
        for s in spans:
            if (s.component_name == "aegis" and s.status == "ERROR") or s.error_category == ErrorCategory.SECURITY_BLOCK.value:
                clean_sec_err = redact_string(s.error_details)
                security_blocks.append({
                    "span_id": s.span_id,
                    "component": "aegis",
                    "operation": s.operation_name,
                    "policy_violation": clean_sec_err,
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": "SECURITY_BLOCK",
                    "fact": f"Aegis security guard blocked operation '{s.operation_name}': {clean_sec_err}",
                })

        # 6. Approval Waits
        approval_waits: List[Dict[str, Any]] = []
        for a in approvals:
            clean_act = redact_string(a.requested_action)
            approval_waits.append({
                "approval_id": a.id,
                "requested_action": clean_act,
                "risk_level": a.risk_level,
                "decision": a.user_decision or a.status or "AWAITING_APPROVAL",
                "timestamp": a.timestamp,
            })
            recorded_evidence.append({
                "source": "approvals",
                "id": a.id,
                "status": a.user_decision or a.status,
                "fact": f"Human approval requested for {clean_act} (Risk: {a.risk_level}). Decision: {a.user_decision or 'PENDING'}.",
            })

        # 7. External Execution Ambiguities
        ambiguities: List[Dict[str, Any]] = []
        for j in journal_entries:
            if j.status in (ExecutionState.UNKNOWN_EXTERNAL_STATE.value, ExecutionState.RECONCILIATION_REQUIRED.value):
                ambiguities.append({
                    "journal_id": j.id,
                    "logical_execution_id": j.logical_execution_id,
                    "tool_name": j.tool_name,
                    "status": j.status,
                    "idempotency_token": j.idempotency_token,
                    "reconciliation_notes": redact_string(j.reconciliation_notes),
                })
                recorded_evidence.append({
                    "source": "execution_journal",
                    "id": j.id,
                    "status": j.status,
                    "fact": f"Tool '{j.tool_name}' entered ambiguous state '{j.status}'. Reconciliation required.",
                })

        # 8. Telemetry Gaps
        telemetry_gaps: List[Dict[str, Any]] = []
        if not spans:
            telemetry_gaps.append({
                "issue": "EMPTY_SPAN_TELEMETRY",
                "detail": "Task record exists in database, but zero execution spans were persisted.",
            })
        if steps and not any(s.component_name == "cortex" for s in spans):
            telemetry_gaps.append({
                "issue": "MISSING_PLANNER_TELEMETRY",
                "detail": "Step records exist, but Cortex planning spans were not found in telemetry.",
            })
        # Check tool executions lacking matching spans
        tool_names_in_spans = {s.operation_name for s in spans}
        unlinked_tools = [te for te in tool_execs if not any(te.tool_name in op for op in tool_names_in_spans)]
        if unlinked_tools:
            telemetry_gaps.append({
                "issue": "TOOL_EXECUTIONS_WITHOUT_SPANS",
                "count": len(unlinked_tools),
                "detail": f"{len(unlinked_tools)} tool execution record(s) exist without matching span telemetry.",
            })

        # 9. Verification Failures
        verification_failures: List[Dict[str, Any]] = []
        for s in spans:
            if s.component_name == "verdict" and s.status == "ERROR":
                clean_verdict_err = redact_string(s.error_details)
                verification_failures.append({
                    "span_id": s.span_id,
                    "component": "verdict",
                    "operation": s.operation_name,
                    "rejection_details": clean_verdict_err,
                })
                recorded_evidence.append({
                    "source": "execution_spans",
                    "id": s.span_id,
                    "status": "VERIFICATION_REJECTED",
                    "fact": f"Verdict reviewer rejected execution output: {clean_verdict_err}",
                })

        # 10. Generate Inferred Root-Cause Explanations
        task_status_upper = (task.status or "").upper()
        if task_status_upper in ("FAILED", "ERROR") or failed_stages:
            if timeouts:
                inferred_explanations.append({
                    "diagnosis": "EXECUTION_TIMEOUT",
                    "confidence": "HIGH",
                    "inferred_cause": f"Execution halted due to timeout in {timeouts[0]['operation']} after {timeouts[0].get('duration_ms', 0)}ms.",
                    "recommended_remediation": "Increase timeout threshold or check network/site responsiveness.",
                })
            elif security_blocks:
                inferred_explanations.append({
                    "diagnosis": "SECURITY_POLICY_VIOLATION",
                    "confidence": "HIGH",
                    "inferred_cause": f"Execution was blocked by Aegis security policy: {security_blocks[0]['policy_violation']}",
                    "recommended_remediation": "Verify target URL safety or request administrator authorization.",
                })
            elif verification_failures:
                inferred_explanations.append({
                    "diagnosis": "VERDICT_REVIEW_REJECTION",
                    "confidence": "HIGH",
                    "inferred_cause": f"The Verdict review stage rejected the specialist output: {verification_failures[0]['rejection_details']}",
                    "recommended_remediation": "Review specialist prompts and verify target element grounding.",
                })
            elif ambiguities:
                inferred_explanations.append({
                    "diagnosis": "UNCONFIRMED_EXTERNAL_SIDE_EFFECT",
                    "confidence": "HIGH",
                    "inferred_cause": f"Tool '{ambiguities[0]['tool_name']}' entered state '{ambiguities[0]['status']}'. Downstream status is unconfirmed.",
                    "recommended_remediation": "Execute status reconciliation query using idempotency token before retrying.",
                })
            elif failed_stages:
                primary_error = failed_stages[0]
                inferred_explanations.append({
                    "diagnosis": "SPECIALIST_EXECUTION_FAILURE",
                    "confidence": "MEDIUM",
                    "inferred_cause": f"Failure occurred in {primary_error['component']} ({primary_error['operation']}): {primary_error['error_details']}",
                    "recommended_remediation": "Inspect tool parameters and DOM state.",
                })
            else:
                # Task status is FAILED/ERROR, but no individual span or tool record reported an ERROR status
                inferred_explanations.append({
                    "diagnosis": "UNRECORDED_RUNNER_FAULT",
                    "confidence": "MEDIUM",
                    "inferred_cause": f"Task was marked '{task.status}', but no execution span recorded an ERROR status. Possible cause: host process termination, unhandled worker exception, or external abort before telemetry dispatch.",
                    "recommended_remediation": "Inspect Celery worker process logs and host system events around task execution time.",
                })
        elif task_status_upper == "PARTIALLY_COMPLETED":
            inferred_explanations.append({
                "diagnosis": "PARTIAL_EXECUTION",
                "confidence": "HIGH",
                "inferred_cause": "Task executed a subset of planned steps but stopped before reaching the terminal goal.",
                "recommended_remediation": "Check subtask completion status and subsequent plan step preconditions.",
            })
        elif task_status_upper == "BLOCKED":
            inferred_explanations.append({
                "diagnosis": "EXECUTION_BLOCKED",
                "confidence": "HIGH",
                "inferred_cause": "Task was blocked by a safety guard, security block, or pending operator approval checkpoint.",
                "recommended_remediation": "Review Aegis policy violations or pending approval requests.",
            })
        elif task_status_upper == "CANCELLED":
            inferred_explanations.append({
                "diagnosis": "OPERATOR_CANCELLED",
                "confidence": "HIGH",
                "inferred_cause": "Task execution was cancelled by user or operator command.",
                "recommended_remediation": "No remediation required.",
            })
        elif task_status_upper == "COMPLETED":
            inferred_explanations.append({
                "diagnosis": "SUCCESSFUL_EXECUTION",
                "confidence": "HIGH",
                "inferred_cause": "All planned subtasks and steps concluded successfully and satisfied verification criteria.",
                "recommended_remediation": "No remediation required.",
            })

        # Overall health classification
        if task_status_upper in ("FAILED", "ERROR") or failed_stages or ambiguities or security_blocks:
            health = "CRITICAL"
        elif task_status_upper in ("PARTIALLY_COMPLETED", "BLOCKED", "CANCELLED", "INCONCLUSIVE") or broken_relationships or timeouts or verification_failures or retries:
            health = "DEGRADED"
        elif telemetry_gaps:
            health = "INCOMPLETE_TELEMETRY"
        else:
            health = "HEALTHY"

        response_payload = {
            "task_id": task_id,
            "user_id": user_id,
            "task_status": task.status,
            "health_assessment": health,
            "summary_counts": {
                "failed_stages": len(failed_stages),
                "broken_relationships": len(broken_relationships),
                "retries": len(retries),
                "recovery_attempts": len(recovery_attempts),
                "timeouts": len(timeouts),
                "security_blocks": len(security_blocks),
                "approval_waits": len(approval_waits),
                "external_ambiguities": len(ambiguities),
                "telemetry_gaps": len(telemetry_gaps),
                "verification_failures": len(verification_failures),
            },
            "findings": {
                "failed_stages": failed_stages,
                "broken_relationships": broken_relationships,
                "retries_and_recovery": {
                    "total_retries": len(retries),
                    "retries": retries,
                    "recovery_attempts": recovery_attempts,
                },
                "timeouts": timeouts,
                "security_blocks": security_blocks,
                "approval_waits": approval_waits,
                "external_ambiguities": ambiguities,
                "telemetry_gaps": telemetry_gaps,
                "verification_failures": verification_failures,
            },
            "distinction_layer": {
                "recorded_evidence": recorded_evidence,
                "inferred_explanations": inferred_explanations,
            },
        }

        # Apply final sanitization pass across entire payload
        return sanitize_dict_or_json(response_payload)
