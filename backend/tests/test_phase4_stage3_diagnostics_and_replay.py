"""
Comprehensive Test Suite for Phase 4 Stage 3:
Diagnostics and Read-Only Execution Replay.
Verifies timeline reconstruction, tree hierarchy, read-only replay guarantees,
automated technical diagnostics, privacy redaction, and cross-tenant security.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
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
)
from backend.database.postgres import get_pg_session
from backend.diagnostics.diagnostics_service import DiagnosticsService
from backend.diagnostics.privacy import redact_string, redact_url, sanitize_dict_or_json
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
class TestPhase4Stage3DiagnosticsAndReplay:

    async def test_01_successful_execution_timeline_and_replay(self):
        """
        Verify successful task timeline reconstruction, span hierarchy,
        and step-by-step read-only replay.
        """
        uid = f"user_succ_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        trace_id = uuid.uuid4().hex[:32]
        root_span_id = uuid.uuid4().hex[:16]
        cortex_span_id = uuid.uuid4().hex[:16]
        striker_span_id = uuid.uuid4().hex[:16]

        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            # 1. Task
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Search Flights to Paris",
                    original_instruction="Find flights to Paris on example.com",
                    normalized_goal="Navigate to example.com and extract flights",
                    task_type="search",
                    status="COMPLETED",
                    result_summary="Found 3 flights starting at $450",
                    created_at=now.isoformat(),
                    completed_at=(now + timedelta(seconds=15)).isoformat(),
                )
            )
            # 2. Plan & Subtasks
            session.add(
                PlanRecord(
                    id=f"plan_{tid}",
                    task_id=tid,
                    plan_version=1,
                    created_at=now.isoformat(),
                )
            )
            session.add(
                SubtaskRecordDB(
                    id=f"st_{tid}_1",
                    task_id=tid,
                    sequence=1,
                    description="Navigate to flights portal",
                    target_site="https://example.com/flights",
                    status="COMPLETED",
                )
            )
            # 3. Steps
            session.add(
                StepRecordDB(
                    id=f"step_{tid}_1",
                    task_id=tid,
                    subtask_id=f"st_{tid}_1",
                    sequence=1,
                    action_type="navigate",
                    action_input='{"url": "https://example.com/flights"}',
                    actual_result="Page loaded successfully",
                    status="COMPLETED",
                    verification_status="OK",
                    started_at=now.isoformat(),
                    completed_at=(now + timedelta(seconds=2)).isoformat(),
                )
            )
            # 4. Spans (Root Nexus -> Child Cortex -> Child Striker)
            session.add(
                ExecutionSpanDB(
                    span_id=root_span_id,
                    trace_id=trace_id,
                    parent_span_id=None,
                    task_id=tid,
                    user_id=uid,
                    component_name="nexus",
                    operation_name="nexus_orchestrator",
                    status="OK",
                    start_time=now,
                    end_time=now + timedelta(seconds=15),
                    duration_ms=15000.0,
                    attempt_number=1,
                )
            )
            session.add(
                ExecutionSpanDB(
                    span_id=cortex_span_id,
                    trace_id=trace_id,
                    parent_span_id=root_span_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="cortex",
                    operation_name="cortex_planner",
                    status="OK",
                    start_time=now + timedelta(seconds=1),
                    end_time=now + timedelta(seconds=3),
                    duration_ms=2000.0,
                    attempt_number=1,
                )
            )
            session.add(
                ExecutionSpanDB(
                    span_id=striker_span_id,
                    trace_id=trace_id,
                    parent_span_id=root_span_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:navigate",
                    status="OK",
                    start_time=now + timedelta(seconds=3),
                    end_time=now + timedelta(seconds=5),
                    duration_ms=2000.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        # A. Verify Timeline
        timeline = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid)
        assert timeline is not None
        assert timeline["task_id"] == tid
        assert timeline["trace_completeness"] == "COMPLETE"
        assert timeline["summary"]["total_spans"] == 3
        assert len(timeline["span_tree"]) == 1
        assert timeline["span_tree"][0]["span_id"] == root_span_id
        assert len(timeline["span_tree"][0]["children"]) == 2

        # B. Verify Replay
        replay = await ReplayService.get_execution_replay(task_id=tid, user_id=uid)
        assert replay is not None
        assert replay["is_read_only"] is True
        assert replay["external_actions_invoked"] == 0
        assert replay["total_steps"] >= 3
        assert replay["playback_steps"][0]["phase"] == "INITIALIZATION"

        # C. Verify Stepped Playback
        step2 = await ReplayService.get_execution_replay(task_id=tid, user_id=uid, step_index=2)
        assert step2["requested_step"] == 2
        assert step2["has_previous_step"] is True
        assert step2["has_next_step"] is True
        assert step2["step"]["step_number"] == 2

    async def test_02_failed_and_partially_completed_diagnostics(self):
        """
        Verify technical diagnostics on a failed task identifying failed stages,
        timeouts, and inferred root causes.
        """
        uid = f"user_fail_{uuid.uuid4().hex[:6]}"
        tid = f"task_fail_{uuid.uuid4().hex[:8]}"
        trace_id = uuid.uuid4().hex[:32]
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    title="Checkout purchase",
                    original_instruction="Buy item",
                    status="FAILED",
                    error_message="Gateway timeout waiting for payment response",
                    created_at=now.isoformat(),
                )
            )
            # Add failed span with timeout
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:submit_payment",
                    status="ERROR",
                    error_category="TIMEOUT",
                    error_details="Operation timed out after 30000ms",
                    start_time=now,
                    end_time=now + timedelta(seconds=30),
                    duration_ms=30000.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag is not None
        assert diag["health_assessment"] == "CRITICAL"
        assert diag["summary_counts"]["failed_stages"] == 1
        assert diag["summary_counts"]["timeouts"] == 1
        assert len(diag["distinction_layer"]["inferred_explanations"]) > 0
        assert diag["distinction_layer"]["inferred_explanations"][0]["diagnosis"] == "EXECUTION_TIMEOUT"

    async def test_03_multiple_retries_and_phoenix_recovery(self):
        """Verify diagnostics correctly captures retries and Phoenix self-healing."""
        uid = f"user_ret_{uuid.uuid4().hex[:6]}"
        tid = f"task_ret_{uuid.uuid4().hex[:8]}"
        trace_id = uuid.uuid4().hex[:32]
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(
                    id=tid,
                    user_id=uid,
                    status="COMPLETED",
                    created_at=now.isoformat(),
                )
            )
            # Attempt 1 failed
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:click_button",
                    status="ERROR",
                    error_details="Element not clickable",
                    start_time=now,
                    end_time=now,
                    duration_ms=500.0,
                    attempt_number=1,
                )
            )
            # Phoenix recovery span
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="phoenix",
                    operation_name="phoenix_dom_repair",
                    status="OK",
                    start_time=now + timedelta(milliseconds=600),
                    end_time=now + timedelta(milliseconds=800),
                    duration_ms=200.0,
                    attempt_number=1,
                )
            )
            # Attempt 2 succeeded
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:click_button",
                    status="OK",
                    start_time=now + timedelta(milliseconds=900),
                    end_time=now + timedelta(milliseconds=1200),
                    duration_ms=300.0,
                    attempt_number=2,
                )
            )
            await session.flush()

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag["summary_counts"]["retries"] == 1
        assert diag["summary_counts"]["recovery_attempts"] == 1
        assert len(diag["findings"]["retries_and_recovery"]["recovery_attempts"]) == 1

    async def test_04_broken_relationships_and_orphan_spans(self):
        """Verify orphan spans with missing parents are flagged without crashing."""
        uid = f"user_orph_{uuid.uuid4().hex[:6]}"
        tid = f"task_orph_{uuid.uuid4().hex[:8]}"
        trace_id = uuid.uuid4().hex[:32]
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(id=tid, user_id=uid, status="COMPLETED", created_at=now.isoformat())
            )
            # Span referencing non-existent parent
            missing_parent = uuid.uuid4().hex[:16]
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=trace_id,
                    parent_span_id=missing_parent,
                    task_id=tid,
                    user_id=uid,
                    component_name="striker",
                    operation_name="striker_tool_execute:type",
                    status="OK",
                    start_time=now,
                    end_time=now,
                    duration_ms=100.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        timeline = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid)
        assert timeline["summary"]["orphan_spans_count"] == 1
        assert timeline["trace_completeness"] == "PARTIAL_DISCONNECTED"
        assert timeline["events"][0]["evidence_status"] == "DISCONNECTED_PARENT"

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag["summary_counts"]["broken_relationships"] >= 1
        assert diag["findings"]["broken_relationships"][0]["issue"] == "MISSING_PARENT_SPAN_IN_TRACE"

    async def test_05_telemetry_gaps_safe_handling(self):
        """Verify task with zero persisted telemetry produces safe diagnostic flags."""
        uid = f"user_gap_{uuid.uuid4().hex[:6]}"
        tid = f"task_gap_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(id=tid, user_id=uid, status="IDLE", created_at=now.isoformat())
            )
            await session.flush()

        timeline = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid)
        assert timeline["trace_completeness"] == "NO_TELEMETRY"
        assert timeline["summary"]["total_spans"] == 0

        diag = await DiagnosticsService.get_diagnostics_summary(task_id=tid, user_id=uid)
        assert diag["health_assessment"] == "INCOMPLETE_TELEMETRY"
        assert diag["summary_counts"]["telemetry_gaps"] >= 1

    async def test_06_cross_tenant_access_rejection(self):
        """
        Verify tenant isolation on all three diagnostic endpoints:
        Alice cannot access Bob's task timeline, replay, or summary.
        """
        secret = "stage3-auth-secret-key"
        os.environ["BENNIE_OWNER_SECRET"] = secret

        alice = f"alice_{uuid.uuid4().hex[:6]}"
        bob = f"bob_{uuid.uuid4().hex[:6]}"
        alice_tok = hmac.new(secret.encode(), alice.encode(), hashlib.sha256).hexdigest()
        bob_tok = hmac.new(secret.encode(), bob.encode(), hashlib.sha256).hexdigest()

        now = datetime.now(timezone.utc)
        tid_bob = f"task_bob_{uuid.uuid4().hex[:8]}"

        async with get_pg_session() as session:
            session.add(
                TaskRecord(id=tid_bob, user_id=bob, title="Bob Secret Task", status="COMPLETED", created_at=now.isoformat())
            )
            await session.flush()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            endpoints = [
                f"/api/diagnostics/tasks/{tid_bob}/timeline",
                f"/api/diagnostics/tasks/{tid_bob}/replay",
                f"/api/diagnostics/tasks/{tid_bob}/summary",
            ]

            for ep in endpoints:
                # 1. Alice tries to access Bob's task -> 403 Forbidden
                r_cross = await client.get(ep, headers={"X-Bennie-Owner": alice, "X-Bennie-Owner-Token": alice_tok})
                assert r_cross.status_code == 403
                assert "forbidden" in r_cross.json()["detail"].lower()

                # 2. Missing authentication -> 401 Unauthorized
                r_no_auth = await client.get(ep, headers={"X-Bennie-Owner": bob})
                assert r_no_auth.status_code == 401

                # 3. Invalid token -> 403 Forbidden
                r_bad_tok = await client.get(ep, headers={"X-Bennie-Owner": bob, "X-Bennie-Owner-Token": "bad_token"})
                assert r_bad_tok.status_code == 403

                # 4. Bob accesses his own task -> 200 OK
                r_ok = await client.get(ep, headers={"X-Bennie-Owner": bob, "X-Bennie-Owner-Token": bob_tok})
                assert r_ok.status_code == 200

    async def test_07_strict_read_only_replay_guarantees(self):
        """
        Prove replay cannot invoke live tools, browser, or celery tasks.
        """
        from unittest.mock import patch

        uid = f"user_ro_{uuid.uuid4().hex[:6]}"
        tid = f"task_ro_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(id=tid, user_id=uid, status="COMPLETED", created_at=now.isoformat())
            )
            await session.flush()

        with patch("backend.execution.primitives.BrowserPrimitives.navigate") as mock_nav, \
             patch("backend.execution.primitives.BrowserPrimitives.click") as mock_click, \
             patch("backend.celery_app.tasks.execute_subtask.delay") as mock_celery, \
             patch("backend.bennie_mcp.client.SecureMCPClient.call_tool") as mock_mcp:

            # Execute replay
            replay = await ReplayService.get_execution_replay(task_id=tid, user_id=uid)
            assert replay["is_read_only"] is True
            assert replay["external_actions_invoked"] == 0

            # Verify no external processes or tool actions were called
            assert mock_nav.call_count == 0
            assert mock_click.call_count == 0
            assert mock_celery.call_count == 0
            assert mock_mcp.call_count == 0

    async def test_08_pagination_and_bounded_queries(self):
        """Verify large trace timeline pagination and query bounds (max limit 100)."""
        uid = f"user_page_{uuid.uuid4().hex[:6]}"
        tid = f"task_page_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(
                TaskRecord(id=tid, user_id=uid, status="COMPLETED", created_at=now.isoformat())
            )
            # Add 25 spans
            for i in range(25):
                session.add(
                    ExecutionSpanDB(
                        span_id=uuid.uuid4().hex[:16],
                        trace_id=f"tr_{tid}",
                        task_id=tid,
                        user_id=uid,
                        component_name="striker",
                        operation_name=f"op_{i}",
                        status="OK",
                        start_time=now + timedelta(seconds=i),
                        end_time=now + timedelta(seconds=i + 1),
                        duration_ms=100.0,
                        attempt_number=1,
                    )
                )
            await session.flush()

        # Page 1, limit 10
        p1 = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid, page=1, limit=10)
        assert len(p1["events"]) == 10
        assert p1["pagination"]["total_records"] == 25
        assert p1["pagination"]["total_pages"] == 3

        # Page 2, limit 10
        p2 = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid, page=2, limit=10)
        assert len(p2["events"]) == 10
        assert p2["events"][0]["event_id"] != p1["events"][0]["event_id"]

        # Limit clamping: requesting limit=500 -> clamped to 100
        p_large = await TimelineService.get_execution_timeline(task_id=tid, user_id=uid, limit=500)
        assert p_large["pagination"]["limit"] == 100

    async def test_09_data_privacy_and_credential_redaction(self):
        """Verify sensitive credentials, auth headers, and tokens are redacted."""
        from urllib.parse import unquote

        url_with_secret = "https://example.com/api?token=secret123&user=john"
        redacted = redact_url(url_with_secret)
        assert "secret123" not in redacted
        assert "[REDACTED]" in unquote(redacted)

        text_with_auth = "Connecting with Bearer my_jwt_token_456"
        assert "my_jwt_token_456" not in redact_string(text_with_auth)
        assert "[REDACTED]" in redact_string(text_with_auth)

        nested = {
            "password": "supersecretpassword",
            "api_key": "abc-123-xyz",
            "metadata": {"session_id": "sess_999", "normal_field": "public_data"},
        }
        clean = sanitize_dict_or_json(nested)
        assert clean["password"] == "[REDACTED]"
        assert clean["api_key"] == "[REDACTED]"
        assert clean["metadata"]["session_id"] == "[REDACTED]"
        assert clean["metadata"]["normal_field"] == "public_data"
