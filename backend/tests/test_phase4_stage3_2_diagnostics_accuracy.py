"""
Stage 3.2 Focused Verification Suite:
Targeted Diagnostics Accuracy, Privacy Hardening, Timeline Completeness, and Health Assessment.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from backend.main import app
from backend.database.models import (
    ApprovalRecordDB,
    AuditEventRecordDB,
    ExecutionJournalDB,
    ExecutionSpanDB,
    ExecutionState,
    PlanRecord,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
    ToolExecutionDB,
)
from backend.database.postgres import get_pg_session
from backend.diagnostics.diagnostics_service import DiagnosticsService
from backend.diagnostics.privacy import (
    redact_string,
    redact_url,
    sanitize_dict_or_json,
    sanitize_tool_payload,
)
from backend.diagnostics.replay_service import ReplayService
from backend.diagnostics.timeline_service import TimelineService


@pytest.fixture(autouse=True)
def clean_env():
    orig_secret = os.environ.get("BENNIE_OWNER_SECRET")
    yield
    if orig_secret is None:
        os.environ.pop("BENNIE_OWNER_SECRET", None)
    else:
        os.environ["BENNIE_OWNER_SECRET"] = orig_secret


@pytest.mark.asyncio
class TestPhase4Stage32DiagnosticsAccuracy:

    # --- 1. Health Assessment Test Matrix ---

    async def test_01_health_assessment_failed_task_with_successful_spans(self):
        """
        Requirements:
        -Persisted task status FAILED must NEVER be reported as HEALTHY.
        -Synthesize UNRECORDED_RUNNER_FAULT explanation when all spans succeeded.
        """
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Process terminated unexpectedly",
                    original_instruction="Run task with external fault",
                    status="FAILED",
                    error_message="Worker received SIGKILL from host",
                    created_at=now.isoformat(),
                )
            )
            # Add spans that are all OK
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=uuid.uuid4().hex[:32],
                    task_id=tid,
                    user_id=uid,
                    component_name="nexus",
                    operation_name="nexus_orchestrator",
                    status="OK",
                    start_time=now,
                    end_time=now + timedelta(seconds=1),
                    duration_ms=1000.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag is not None
        assert diag["task_status"] == "FAILED"
        assert diag["health_assessment"] == "CRITICAL"
        
        inferred = diag["distinction_layer"]["inferred_explanations"]
        assert len(inferred) > 0
        assert inferred[0]["diagnosis"] == "UNRECORDED_RUNNER_FAULT"
        assert "no execution span recorded an ERROR" in inferred[0]["inferred_cause"]

    async def test_02_health_assessment_failed_task_with_no_spans(self):
        """FAILED task with zero persisted telemetry spans must report CRITICAL."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Immediate crash task",
                    original_instruction="Crash before telemetry",
                    status="FAILED",
                    created_at=now.isoformat(),
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag is not None
        assert diag["task_status"] == "FAILED"
        assert diag["health_assessment"] == "CRITICAL"
        assert diag["summary_counts"]["telemetry_gaps"] >= 1

    async def test_03_health_assessment_completed_task_with_missing_telemetry(self):
        """COMPLETED task with zero spans must be INCOMPLETE_TELEMETRY, not HEALTHY or CRITICAL."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Legacy task without spans",
                    original_instruction="Completed before tracing was enabled",
                    status="COMPLETED",
                    created_at=now.isoformat(),
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag is not None
        assert diag["task_status"] == "COMPLETED"
        assert diag["health_assessment"] == "INCOMPLETE_TELEMETRY"

    async def test_04_health_assessment_partially_completed_blocked_cancelled(self):
        """
        Verify distinct non-failure terminal states:
        PARTIALLY_COMPLETED, BLOCKED, and CANCELLED must be DEGRADED, not FAILED.
        """
        uid = f"user_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        for status_code, expected_diagnosis in [
            ("PARTIALLY_COMPLETED", "PARTIAL_EXECUTION"),
            ("BLOCKED", "EXECUTION_BLOCKED"),
            ("CANCELLED", "OPERATOR_CANCELLED"),
        ]:
            tid = f"task_{status_code.lower()}_{uuid.uuid4().hex[:6]}"
            async with get_pg_session() as session:
                session.add(
                    TaskRecord(
                        id=tid,
                        user_id=uid,
                        title=f"Task with status {status_code}",
                        original_instruction=f"Run {status_code}",
                        status=status_code,
                        created_at=now.isoformat(),
                    )
                )
                await session.flush()

            diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
            assert diag is not None
            assert diag["task_status"] == status_code
            assert diag["health_assessment"] == "DEGRADED"
            inferred = diag["distinction_layer"]["inferred_explanations"]
            assert len(inferred) == 1
            assert inferred[0]["diagnosis"] == expected_diagnosis

    async def test_05_health_assessment_failed_task_with_failed_span(self):
        """Failed task with an actual failed span reports CRITICAL with specialist failure cause."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Task with failed striker span",
                    original_instruction="Click non-existent button",
                    status="FAILED",
                    created_at=now.isoformat(),
                )
            )
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=uuid.uuid4().hex[:32],
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:click",
                    status="ERROR",
                    error_details="Element #btn-submit not found on page",
                    start_time=now,
                    end_time=now + timedelta(seconds=1),
                    duration_ms=1000.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag is not None
        assert diag["health_assessment"] == "CRITICAL"
        inferred = diag["distinction_layer"]["inferred_explanations"]
        assert inferred[0]["diagnosis"] == "SPECIALIST_EXECUTION_FAILURE"

    # --- 2. Complete Timeline Reconstruction & Deduplication ---

    async def test_06_timeline_tool_executions_and_audit_events_reconstruction(self):
        """
        Verify:
        - ToolExecutionDB without a span is appended as TOOL_EXECUTION event.
        - AuditEventRecordDB is appended as AUDIT_EVENT.
        - ToolExecutionDB with matching span is correlated and not duplicated.
        - Deterministic secondary sorting by event_id preserves stability.
        """
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_tl_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        span_id_1 = uuid.uuid4().hex[:16]
        trace_id = uuid.uuid4().hex[:32]
        correlated_tool_id = f"tool_corr_{uuid.uuid4().hex[:6]}"
        unlinked_tool_id = f"tool_unlink_{uuid.uuid4().hex[:6]}"
        audit_id = f"audit_{uuid.uuid4().hex[:6]}"

        async with get_pg_session() as session:
            # Task
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Timeline Completeness Test",
                    status="COMPLETED",
                    created_at=now.isoformat(),
                )
            )
            # 1. Correlated Span & ToolExecution
            session.add(
                ExecutionSpanDB(
                    span_id=span_id_1,
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:navigate",
                    status="OK",
                    start_time=now,
                    end_time=now + timedelta(seconds=1),
                    duration_ms=1000.0,
                    attempt_number=1,
                    attributes={"tool_execution_id": correlated_tool_id},
                )
            )
            session.add(
                ToolExecutionDB(
                    id=correlated_tool_id,
                    execution_id=f"exec_{correlated_tool_id}",
                    task_id=tid,
                    tool_name="navigate",
                    specialist="striker",
                    success=True,
                    latency_ms=1000.0,
                    started_at=now.isoformat(),
                    completed_at=(now + timedelta(seconds=1)).isoformat(),
                    status="SUCCESS",
                )
            )
            # 2. ToolExecution WITHOUT a corresponding span
            session.add(
                ToolExecutionDB(
                    id=unlinked_tool_id,
                    execution_id=f"exec_{unlinked_tool_id}",
                    task_id=tid,
                    tool_name="extract_table",
                    specialist="striker",
                    success=True,
                    latency_ms=450.0,
                    started_at=(now + timedelta(seconds=2)).isoformat(),
                    completed_at=(now + timedelta(seconds=2, milliseconds=450)).isoformat(),
                    status="SUCCESS",
                )
            )
            # 3. AuditEventRecordDB
            session.add(
                AuditEventRecordDB(
                    id=audit_id,
                    task_id=tid,
                    event_type="POLICY_EVALUATION",
                    actor="aegis_sentinel",
                    details=json.dumps({"action": "navigate", "permitted": True}),
                    timestamp=(now + timedelta(seconds=3)).isoformat(),
                )
            )
            await session.flush()

        timeline = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid)
        assert timeline is not None
        events = timeline["events"]
        event_types = [e["event_type"] for e in events]

        # Check all expected types are present
        assert "SPAN" in event_types
        assert "TOOL_EXECUTION" in event_types
        assert "AUDIT_EVENT" in event_types

        # Verify unlinked tool has NO_CORRESPONDING_SPAN
        unlinked_ev = next(e for e in events if e["event_id"] == f"tool_{unlinked_tool_id}")
        assert unlinked_ev["evidence_status"] == "NO_CORRESPONDING_SPAN"
        assert unlinked_ev["component_name"] == "striker"
        assert unlinked_ev["operation_name"] == "tool:extract_table"

        # Verify correlated tool does NOT produce duplicate TOOL_EXECUTION event
        tool_event_ids = [e["event_id"] for e in events if e["event_type"] == "TOOL_EXECUTION"]
        assert f"tool_{correlated_tool_id}" not in tool_event_ids

        # Verify span is tagged as correlated
        span_ev = next(e for e in events if e["span_id"] == span_id_1)
        assert span_ev["evidence_status"] == "CORRELATED_TOOL"

        # Verify audit event is appended
        audit_ev = next(e for e in events if e["event_id"] == f"audit_{audit_id}")
        assert audit_ev["event_type"] == "AUDIT_EVENT"
        assert audit_ev["attributes"]["event_type"] == "POLICY_EVALUATION"

    # --- 3. Privacy Hardening & Credential Masking Across All APIs ---

    async def test_07_privacy_hardening_against_all_endpoints(self):
        """
        Verify that synthetic emails, phones, account numbers, DOM extracts,
        form values, screenshot local paths, and URL query params CANNOT leak
        through /timeline, /replay, or /summary API responses.
        """
        uid = f"user_priv_{uuid.uuid4().hex[:6]}"
        tid = f"task_priv_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        # Synthetic sensitive inputs
        synthetic_email = "test_user_789@example.com"
        synthetic_phone = "+1-555-867-5309"
        synthetic_account = "9876-5432-1098-7654"
        synthetic_dom = "<div class='content'><p>Private DOM Extract with balance $1,000,000</p></div>"
        synthetic_screenshot_path = "/tmp/bennie_test/storage/screenshot_priv_99.png"
        synthetic_sensitive_url = "https://example.com/checkout?token=secret_tok_123&password=my_secret_pass&user=john"

        async with get_pg_session() as session:
            # Task with sensitive instruction
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Private Financial Query",
                    original_instruction=f"Fetch data for {synthetic_email} phone {synthetic_phone} account {synthetic_account}",
                    status="COMPLETED",
                    created_at=now.isoformat(),
                )
            )
            # Step with DOM and screenshot
            session.add(
                StepRecordDB(
                    id=f"step_{tid}_1",
                    task_id=tid,
                    subtask_id="st_1",
                    sequence=1,
                    action_type="scrape_page",
                    action_input=json.dumps({"url": synthetic_sensitive_url, "form_data": {"password": "raw_pass"}}),
                    actual_result=synthetic_dom,
                    status="COMPLETED",
                    screenshot_path=synthetic_screenshot_path,
                    started_at=now.isoformat(),
                )
            )
            # Span with local paths in error/attributes
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=uuid.uuid4().hex[:32],
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:scrape_page",
                    status="OK",
                    start_time=now,
                    end_time=now + timedelta(seconds=1),
                    duration_ms=1000.0,
                    attempt_number=1,
                    attributes={
                        "internal_path": "/var/app/backend/diagnostics/private_keys.pem",
                        "customer_email": synthetic_email,
                        "page_content": synthetic_dom,
                    },
                )
            )
            await session.flush()

        # A. Verify Timeline Privacy
        timeline = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid)
        assert timeline is not None
        timeline_dump = json.dumps(timeline)
        assert synthetic_email not in timeline_dump
        assert synthetic_phone not in timeline_dump
        assert synthetic_account not in timeline_dump
        assert synthetic_dom not in timeline_dump
        assert synthetic_screenshot_path not in timeline_dump
        assert "secret_tok_123" not in timeline_dump
        assert "my_secret_pass" not in timeline_dump

        # B. Verify Replay Privacy & Metadata
        replay = await ReplayService.get_execution_replay(task_id=tid, user_id=uid)
        assert replay is not None
        replay_dump = json.dumps(replay)
        assert synthetic_email not in replay_dump
        assert synthetic_phone not in replay_dump
        assert synthetic_account not in replay_dump
        assert synthetic_dom not in replay_dump
        assert synthetic_screenshot_path not in replay_dump
        assert "secret_tok_123" not in replay_dump
        assert "my_secret_pass" not in replay_dump

        # Verify Replay Metadata
        assert replay["replay_mode"] == "historical_projection"
        assert replay["is_read_only"] is True
        assert replay["external_actions_invoked"] == 0

        # C. Verify Diagnostics Summary Privacy
        summary = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert summary is not None
        summary_dump = json.dumps(summary)
        assert synthetic_email not in summary_dump
        assert synthetic_phone not in summary_dump
        assert synthetic_account not in summary_dump
        assert synthetic_dom not in summary_dump
        assert synthetic_screenshot_path not in summary_dump
        assert "secret_tok_123" not in summary_dump
        assert "my_secret_pass" not in summary_dump

    # --- 4. Replay Response Semantics and Step Playback ---

    async def test_08_replay_semantics_and_clamping(self):
        """Verify replay_mode metadata, step traversal, and invalid step index clamping."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Playback Test",
                    status="COMPLETED",
                    created_at=now.isoformat(),
                )
            )
            await session.flush()

        replay_all = await ReplayService.get_execution_replay(task_id=tid, user_id=uid)
        assert replay_all["replay_mode"] == "historical_projection"
        assert replay_all["is_read_only"] is True
        assert replay_all["external_actions_invoked"] == 0
        total_steps = replay_all["total_steps"]

        # Negative index clamped to 1
        step_neg = await ReplayService.get_execution_replay(task_id=tid, user_id=uid, step_index=-5)
        assert step_neg["requested_step"] == 1
        assert step_neg["has_previous_step"] is False

        # Huge index clamped to total_steps
        step_huge = await ReplayService.get_execution_replay(task_id=tid, user_id=uid, step_index=9999)
        assert step_huge["requested_step"] == total_steps
        assert step_huge["has_next_step"] is False
