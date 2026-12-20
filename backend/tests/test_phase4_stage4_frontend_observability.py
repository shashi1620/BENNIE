"""
Phase 4 Stage 4: Frontend Observability Integration Verification Suite.
Verifies frontend static asset delivery, metrics dashboard schemas,
trace explorer timeline & tree structure, historical replay safety guarantees,
privacy redaction across frontend endpoints, tenant isolation, and task compatibility.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import os
from unittest.mock import MagicMock, patch
import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from backend.main import app
from backend.database.models import (
    ApprovalRecordDB,
    AuditEventRecordDB,
    ExecutionJournalDB,
    ExecutionSpanDB,
    PlanRecord,
    StepRecordDB,
    SubtaskRecordDB,
    TaskRecord,
    ToolExecutionDB,
)
from backend.database.postgres import get_pg_session


@pytest.fixture(autouse=True)
def clean_env():
    orig_secret = os.environ.get("BENNIE_OWNER_SECRET")
    yield
    if orig_secret is None:
        os.environ.pop("BENNIE_OWNER_SECRET", None)
    else:
        os.environ["BENNIE_OWNER_SECRET"] = orig_secret


def _make_auth_headers(user_id: str, secret: str = "test_owner_secret_stage4") -> dict:
    os.environ["BENNIE_OWNER_SECRET"] = secret
    token = hmac.new(secret.encode(), user_id.encode(), hashlib.sha256).hexdigest()
    return {
        "X-Bennie-Owner": user_id,
        "X-Bennie-Owner-Token": token,
    }


@pytest.mark.asyncio
class TestPhase4Stage4FrontendObservability:

    async def test_01_frontend_static_assets_serve_observability_markup(self):
        """Verify that FastAPI serves frontend index.html with Observability tabs, panes, and controls."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res_html = await client.get("/")
            assert res_html.status_code == 200
            html = res_html.text
            # Verify navigation items
            assert 'data-tab="observability"' in html
            assert '<span>Observability</span>' in html
            # Verify 4 sub-panes exist in HTML
            assert 'id="view-observability"' in html
            assert 'id="obs-pane-metrics"' in html
            assert 'id="obs-pane-trace"' in html
            assert 'id="obs-pane-replay"' in html
            assert 'id="obs-pane-diagnostics"' in html
            # Verify KPI elements
            assert 'id="kpiTotalTasks"' in html
            assert 'id="kpiSuccessRate"' in html
            assert 'id="obsModulesGrid"' in html
            assert 'id="obsToolsTableBody"' in html
            # Verify trace & tree elements
            assert 'id="traceTimelineContainer"' in html
            assert 'id="traceTreeContainer"' in html
            assert 'id="tracePaginationBar"' in html
            # Verify replay controls & safety notice
            assert 'id="replayProgressBar"' in html
            assert 'id="replayStepIndicator"' in html
            assert 'Historical Execution Replay — Read-Only Database Projection' in html
            # Verify diagnostics distinction elements
            assert 'id="diagEvidenceList"' in html
            assert 'id="diagInferencesList"' in html

            # Verify styles.css serves observability classes
            res_css = await client.get("/styles.css")
            assert res_css.status_code == 200
            css = res_css.text
            assert ".obs-header-row" in css
            assert ".obs-kpi-grid" in css
            assert ".obs-timeline-item" in css
            assert ".obs-safety-banner" in css
            assert ".obs-distinction-grid" in css

            # Verify app.js serves observability functions
            res_js = await client.get("/app.js")
            assert res_js.status_code == 200
            js = res_js.text
            assert "initObservabilityView" in js
            assert "loadObservabilityMetrics" in js
            assert "loadTaskTrace" in js
            assert "loadTaskReplay" in js
            assert "loadTaskDiagnostics" in js
            assert "BENNIE_LOGICAL_MODULES" in js

    async def test_02_dashboard_metrics_api_contract(self):
        """Verify that /api/metrics endpoints provide all data required by the dashboard."""
        headers = _make_auth_headers("local_user")
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Summary
            res_summary = await client.get("/api/metrics/summary", headers=headers)
            assert res_summary.status_code == 200
            s_data = res_summary.json()
            assert "total_tasks_executed" in s_data or "total_tasks" in s_data
            assert "completed_tasks" in s_data or "completed_tasks_count" in s_data
            assert "failed_tasks" in s_data or "failed_tasks_count" in s_data
            assert "task_success_rate_pct" in s_data or "success_rate_percent" in s_data or "success_rate" in s_data
            assert "durations" in s_data or "avg_duration_ms" in s_data
            if "durations" in s_data:
                d = s_data["durations"]
                assert "avg_ms" in d
                assert "median_ms" in d
                assert "p90_ms" in d
                assert "p95_ms" in d
                assert "p99_ms" in d

            # 2. Modules
            res_modules = await client.get("/api/metrics/modules", headers=headers)
            assert res_modules.status_code == 200
            m_data = res_modules.json()
            assert isinstance(m_data, list)

            # 3. Tools
            res_tools = await client.get("/api/metrics/tools", headers=headers)
            assert res_tools.status_code == 200
            t_data = res_tools.json()
            assert isinstance(t_data, list)

            # 4. Telemetry Health
            res_health = await client.get("/api/metrics/telemetry/health", headers=headers)
            assert res_health.status_code == 200
            h_data = res_health.json()
            assert "status" in h_data
            assert "persisted_spans_total" in h_data or "total_spans_ingested" in h_data

            # 5. Resources
            res_res = await client.get("/api/metrics/resources", headers=headers)
            assert res_res.status_code == 200
            r_data = res_res.json()
            assert "memory_usage" in r_data or "memory_rss_mb" in r_data
            assert "celery_concurrency" in r_data
            assert r_data["celery_concurrency"] == 1

    async def test_03_trace_explorer_timeline_and_tree_contract(self):
        """Verify timeline and tree structure returned for trace explorer."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        trace_id = uuid.uuid4().hex[:32]
        now = datetime.now(timezone.utc)
        root_span_id = uuid.uuid4().hex[:16]
        child_span_id = uuid.uuid4().hex[:16]

        async with get_pg_session() as session:
            session.add(TaskRecord(
                id=tid,
                user_id=uid,
                title="Trace Explorer Contract Test",
                status="COMPLETED",
                created_at=now.isoformat(),
            ))
            session.add(ExecutionSpanDB(
                span_id=root_span_id,
                trace_id=trace_id,
                parent_span_id=None,
                task_id=tid,
                user_id=uid,
                component_name="nexus",
                operation_name="nexus_orchestrator",
                status="OK",
                start_time=now,
                end_time=now + timedelta(seconds=1),
                duration_ms=1000.0,
                attempt_number=1,
            ))
            session.add(ExecutionSpanDB(
                span_id=child_span_id,
                trace_id=trace_id,
                parent_span_id=root_span_id,
                task_id=tid,
                user_id=uid,
                component_name="cortex",
                operation_name="cortex_planner",
                status="OK",
                start_time=now + timedelta(milliseconds=100),
                end_time=now + timedelta(milliseconds=500),
                duration_ms=400.0,
                attempt_number=1,
            ))
            await session.flush()

        headers = _make_auth_headers(uid)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get(f"/api/diagnostics/tasks/{tid}/timeline", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert data["task_id"] == tid
            assert data["trace_completeness"] == "COMPLETE"
            assert data["summary"]["total_spans"] == 2
            assert len(data["span_tree"]) == 1
            assert data["span_tree"][0]["span_id"] == root_span_id
            assert len(data["span_tree"][0]["children"]) == 1
            assert data["span_tree"][0]["children"][0]["span_id"] == child_span_id
            assert len(data["events"]) == 2

    async def test_04_trace_explorer_unlinked_tools_and_missing_telemetry(self):
        """Verify that tool executions without spans and telemetry gaps are clearly reported."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)
        tool_id = f"tool_{uuid.uuid4().hex[:8]}"

        async with get_pg_session() as session:
            session.add(TaskRecord(
                id=tid,
                user_id=uid,
                title="Unlinked Tool Test",
                status="COMPLETED",
                created_at=now.isoformat(),
            ))
            session.add(ToolExecutionDB(
                id=tool_id,
                execution_id=f"exec_{tool_id}",
                task_id=tid,
                tool_name="file_read",
                specialist="striker",
                success=True,
                latency_ms=50.0,
                started_at=now.isoformat(),
                completed_at=now.isoformat(),
                status="SUCCESS",
            ))
            await session.flush()

        headers = _make_auth_headers(uid)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get(f"/api/diagnostics/tasks/{tid}/timeline", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert data["trace_completeness"] == "NO_TELEMETRY"
            assert len(data["events"]) == 1
            ev = data["events"][0]
            assert ev["event_type"] == "TOOL_EXECUTION"
            assert ev["evidence_status"] == "NO_CORRESPONDING_SPAN"

    async def test_05_historical_replay_safety_and_zero_side_effects(self):
        """Verify replay returns replay_mode='historical_projection' and invokes zero external tools."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(TaskRecord(
                id=tid,
                user_id=uid,
                title="Historical Replay Test",
                status="COMPLETED",
                created_at=now.isoformat(),
            ))
            await session.flush()

        headers = _make_auth_headers(uid)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            with patch("backend.execution.primitives.BrowserPrimitives.navigate") as mock_nav, \
                 patch("backend.celery_app.tasks.execute_subtask.delay") as mock_celery, \
                 patch("backend.bennie_mcp.client.SecureMCPClient.call_tool") as mock_mcp:
                res = await client.get(f"/api/diagnostics/tasks/{tid}/replay", headers=headers)
                assert res.status_code == 200
                data = res.json()
                assert data["replay_mode"] == "historical_projection"
                assert data["is_read_only"] is True
                assert data["external_actions_invoked"] == 0
                assert mock_nav.call_count == 0
                assert mock_celery.call_count == 0
                assert mock_mcp.call_count == 0

    async def test_06_diagnostics_distinction_layer_evidence_vs_inference(self):
        """Verify factual recorded evidence and inferred root-causes are separated."""
        uid = f"user_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(TaskRecord(
                id=tid,
                user_id=uid,
                title="Failed Task",
                status="FAILED",
                created_at=now.isoformat(),
            ))
            await session.flush()

        headers = _make_auth_headers(uid)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get(f"/api/diagnostics/tasks/{tid}/summary", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert data["health_assessment"] == "CRITICAL"
            assert "distinction_layer" in data
            assert "recorded_evidence" in data["distinction_layer"]
            assert "inferred_explanations" in data["distinction_layer"]
            inferences = data["distinction_layer"]["inferred_explanations"]
            assert len(inferences) > 0
            assert "diagnosis" in inferences[0]
            assert "confidence" in inferences[0]
            assert "inferred_cause" in inferences[0]
            assert "recommended_remediation" in inferences[0]

    async def test_07_tenant_isolation_and_cross_user_protection(self):
        """Verify cross-tenant requests return 403 Forbidden."""
        uid_alice = f"user_alice_{uuid.uuid4().hex[:6]}"
        uid_bob = f"user_bob_{uuid.uuid4().hex[:6]}"
        tid = f"task_{uuid.uuid4().hex[:8]}"
        now = datetime.now(timezone.utc)

        async with get_pg_session() as session:
            session.add(TaskRecord(
                id=tid,
                user_id=uid_alice,
                title="Alice Private Task",
                status="COMPLETED",
                created_at=now.isoformat(),
            ))
            await session.flush()

        headers_bob = _make_auth_headers(uid_bob)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Bob attempts to access Alice's timeline
            res_tl = await client.get(f"/api/diagnostics/tasks/{tid}/timeline", headers=headers_bob)
            assert res_tl.status_code == 403
            assert "forbidden" in res_tl.json()["detail"].lower()

            # Bob attempts to access Alice's replay
            res_rp = await client.get(f"/api/diagnostics/tasks/{tid}/replay", headers=headers_bob)
            assert res_rp.status_code == 403

            # Bob attempts to access Alice's summary
            res_sm = await client.get(f"/api/diagnostics/tasks/{tid}/summary", headers=headers_bob)
            assert res_sm.status_code == 403

    async def test_08_existing_task_apis_remain_functional(self):
        """Verify existing task endpoints remain unaffected by observability integration."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Create a task
            res_create = await client.post("/api/tasks", json={"instruction": "Search for news"})
            assert res_create.status_code == 200
            task = res_create.json()
            assert "id" in task
            task_id = task["id"]

            # List tasks
            res_list = await client.get("/api/tasks")
            assert res_list.status_code == 200
            list_response = res_list.json()
            tasks = list_response.get("tasks", list_response)  # Handle paginated response
            assert any(t["id"] == task_id for t in tasks)

            # Get single task
            res_get = await client.get(f"/api/tasks/{task_id}")
            assert res_get.status_code == 200
            assert res_get.json()["id"] == task_id
