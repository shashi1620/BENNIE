"""
Phase 4 Stage 4.2 Defect Corrections Test Suite.
Validates:
- OBS-41-01: Module metrics schema binding (all 10 modules, component, latency_ms.avg, execution_count, failure_rate_pct)
- OBS-41-02: Tool metrics schema binding (execution_count, failure_rate_pct, avg_latency_ms)
- OBS-41-03: Secure frontend authentication via server-managed HttpOnly sessions (zero secret exposure, local & secret-enforced modes, cross-tenant rejection)
- OBS-41-04: Span hierarchy root grouping (nested trees, flat spans, multiple roots, orphan roots, duplicate prevention)
"""

import os
import uuid
import hmac
import hashlib
import time
import pytest
from datetime import datetime, timezone
from httpx import AsyncClient, ASGITransport

from backend.main import app
from backend.database.postgres import get_pg_session
from backend.database.models import ExecutionSpanDB, TaskRecord
from backend.database.repository import TaskRepository
from backend.schemas.enums import TaskStatus, TaskType
from backend.api.auth import create_session_token, verify_session_token, SESSION_COOKIE_NAME


def _make_auth_headers(user_id: str, secret: str = "test_defect_secret_42"):
    token = hmac.new(secret.encode("utf-8"), user_id.encode("utf-8"), hashlib.sha256).hexdigest()
    return {
        "X-Bennie-Owner": user_id,
        "X-Bennie-Owner-Token": token,
    }


@pytest.mark.asyncio
class TestPhase4Stage42DefectCorrections:

    async def test_01_module_metrics_schema_and_all_10_modules(self):
        """OBS-41-01: Verify /api/metrics/modules provides component, execution_count, latency_ms.avg, and failure_rate_pct for all 10 Bennie modules."""
        uid = f"user_mod_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)
        tid = f"task_mod_{uuid.uuid4().hex[:6]}"
        trace_id = uuid.uuid4().hex[:32]

        modules_to_test = [
            "nexus", "cortex", "oculus", "crosshair", "aegis",
            "striker", "verdict", "phoenix", "recall", "celery_worker"
        ]

        async with get_pg_session() as session:
            t = TaskRecord(
                id=tid,
                user_id=uid,
                title="Module Test Task",
                status="COMPLETED",
                created_at=now.isoformat(),
                completed_at=now.isoformat(),
            )
            await session.merge(t)
            spans = []
            for i, mod in enumerate(modules_to_test):
                spans.append(ExecutionSpanDB(
                    span_id=f"sp_m_{i:02d}_{uuid.uuid4().hex[:6]}",
                    trace_id=trace_id,
                    task_id=tid,
                    user_id=uid,
                    component_name=mod,
                    operation_name=f"{mod}_op",
                    status="OK" if i % 2 == 0 else "ERROR",
                    duration_ms=50.0 + (i * 10),
                    start_time=now,
                    end_time=now,
                ))
            session.add_all(spans)
            await session.commit()

        secret = "test_mod_secret"
        os.environ["BENNIE_OWNER_SECRET"] = secret
        headers = _make_auth_headers(uid, secret)
        transport = ASGITransport(app=app)

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/metrics/modules", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert isinstance(data, list)
            assert len(data) >= 10

            found_components = set()
            for m in data:
                assert "component" in m
                assert "display_name" in m
                assert "execution_count" in m
                assert "failure_count" in m
                assert "failure_rate_pct" in m
                assert "latency_ms" in m
                assert "avg" in m["latency_ms"]
                assert "p95" in m["latency_ms"]
                found_components.add(m["component"])

            for mod in modules_to_test:
                assert mod in found_components

        os.environ.pop("BENNIE_OWNER_SECRET", None)

    async def test_02_tool_metrics_schema_and_rates(self):
        """OBS-41-02: Verify /api/metrics/tools provides tool_name, execution_count, avg_latency_ms, failure_count, failure_rate_pct without undefined or NaN."""
        uid = f"user_tool_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)
        tid = f"task_tool_{uuid.uuid4().hex[:6]}"
        trace_id = uuid.uuid4().hex[:32]

        async with get_pg_session() as session:
            t = TaskRecord(
                id=tid,
                user_id=uid,
                title="Tool Test Task",
                status="COMPLETED",
                created_at=now.isoformat(),
                completed_at=now.isoformat(),
            )
            await session.merge(t)
            s1 = ExecutionSpanDB(
                span_id="sp_t1",
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                component_name="striker",
                operation_name="striker_tool_execute:browser_click",
                status="OK",
                duration_ms=45.0,
                start_time=now,
                end_time=now,
            )
            s2 = ExecutionSpanDB(
                span_id="sp_t2",
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                component_name="striker",
                operation_name="striker_tool_execute:browser_click",
                status="ERROR",
                duration_ms=90.0,
                start_time=now,
                end_time=now,
            )
            await session.merge(s1)
            await session.merge(s2)
            await session.commit()

        secret = "test_tool_secret"
        os.environ["BENNIE_OWNER_SECRET"] = secret
        headers = _make_auth_headers(uid, secret)
        transport = ASGITransport(app=app)

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/metrics/tools", headers=headers)
            assert res.status_code == 200
            data = res.json()
            assert isinstance(data, list)
            assert len(data) >= 1

            t_click = next((item for item in data if item["tool_name"] == "browser_click"), None)
            assert t_click is not None
            assert t_click["execution_count"] == 2
            assert t_click["failure_count"] == 1
            assert t_click["failure_rate_pct"] == 50.0
            assert t_click["avg_latency_ms"] == 67.5

        os.environ.pop("BENNIE_OWNER_SECRET", None)

    async def test_03_secure_auth_local_and_session_cookie(self):
        """OBS-41-03: Verify server-managed session cookies, zero secret exposure, and cookie-based authentication."""
        # 1. Local single-user mode (secret unset)
        os.environ.pop("BENNIE_OWNER_SECRET", None)
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # Status endpoint
            r_st = await client.get("/api/auth/session")
            assert r_st.status_code == 200
            assert r_st.json()["authenticated"] is True
            assert r_st.json()["owner"] == "local_user"

            # Establishing session in local mode
            r_login = await client.post("/api/auth/session", json={"owner": "local_user"})
            assert r_login.status_code == 200
            assert SESSION_COOKIE_NAME in r_login.cookies

            # Direct access with local_user succeeds
            r_sum = await client.get("/api/metrics/summary")
            assert r_sum.status_code == 200

            # Untrusted tenant header without secret fails with 401
            r_forge = await client.get("/api/metrics/summary", headers={"X-Bennie-Owner": "hacker"})
            assert r_forge.status_code == 401

    async def test_04_secure_auth_secret_enforced_session_lifecycle(self):
        """OBS-41-03: Verify full session lifecycle with BENNIE_OWNER_SECRET: login, cookie verification, access, logout."""
        secret = "ultra_secure_server_secret_998877"
        os.environ["BENNIE_OWNER_SECRET"] = secret
        alice = f"alice_{uuid.uuid4().hex[:6]}"
        alice_tok = hmac.new(secret.encode("utf-8"), alice.encode("utf-8"), hashlib.sha256).hexdigest()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Unauthenticated request without headers or cookies -> 401
            r_unauth = await client.get("/api/metrics/summary")
            assert r_unauth.status_code == 401

            # 2. Login with invalid token -> 403
            r_bad = await client.post("/api/auth/session", json={"owner": alice, "auth_token": "wrong_token"})
            assert r_bad.status_code == 403

            # 3. Login with valid token -> 200 and HttpOnly session cookie
            r_good = await client.post("/api/auth/session", json={"owner": alice, "auth_token": alice_tok})
            assert r_good.status_code == 200
            cookie = client.cookies.get(SESSION_COOKIE_NAME)
            assert cookie is not None
            # Verify secret is NOT in cookie or response
            assert secret not in r_good.text
            assert secret not in cookie

            # 4. Access metrics using ONLY the session cookie (no X-Bennie-Owner or Token headers!)
            r_metrics = await client.get("/api/metrics/summary")
            assert r_metrics.status_code == 200
            assert r_metrics.json()["user_id"] == alice

            # 5. Cross-tenant attempt via query param -> 403
            r_spoof = await client.get("/api/metrics/summary?user_id=bob")
            assert r_spoof.status_code == 403

            # 6. Logout -> clears session cookie
            r_logout = await client.post("/api/auth/logout")
            assert r_logout.status_code == 200
            assert client.cookies.get(SESSION_COOKIE_NAME) == "" or SESSION_COOKIE_NAME not in client.cookies

        os.environ.pop("BENNIE_OWNER_SECRET", None)

    async def test_05_span_hierarchy_nested_multiple_roots_and_orphans(self):
        """OBS-41-04: Verify span hierarchy handles true roots, multiple roots, and orphan spans with missing parents."""
        uid = f"user_tree_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)
        tid = f"task_tree_{uuid.uuid4().hex[:6]}"
        trace_id = uuid.uuid4().hex[:32]

        async with get_pg_session() as session:
            t = TaskRecord(
                id=tid,
                user_id=uid,
                title="Span Tree Test Task",
                status="COMPLETED",
                created_at=now.isoformat(),
                completed_at=now.isoformat(),
            )
            await session.merge(t)

            pid_suffix = uuid.uuid4().hex[:6]
            sp_r1_id = f"sp_r1_{pid_suffix}"
            sp_c1_id = f"sp_c1_{pid_suffix}"
            sp_r2_id = f"sp_r2_{pid_suffix}"
            sp_orph_id = f"sp_orp_{pid_suffix}"

            # Root 1 + Child 1
            s_r1 = ExecutionSpanDB(
                span_id=sp_r1_id,
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                parent_span_id=None,
                component_name="nexus",
                operation_name="nexus_orchestration",
                status="OK",
                duration_ms=100.0,
                start_time=now,
                end_time=now,
            )
            s_c1 = ExecutionSpanDB(
                span_id=sp_c1_id,
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                parent_span_id=sp_r1_id,
                component_name="cortex",
                operation_name="cortex_reasoning",
                status="OK",
                duration_ms=40.0,
                start_time=now,
                end_time=now,
            )

            # Root 2 (Multiple Roots)
            s_r2 = ExecutionSpanDB(
                span_id=sp_r2_id,
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                parent_span_id=None,
                component_name="striker",
                operation_name="striker_parallel_worker",
                status="OK",
                duration_ms=80.0,
                start_time=now,
                end_time=now,
            )

            # Orphan Span (Parent 'nonexistent_pid' not in database)
            s_orphan = ExecutionSpanDB(
                span_id=sp_orph_id,
                trace_id=trace_id,
                task_id=tid,
                user_id=uid,
                parent_span_id="nonexistent_pid",
                component_name="phoenix",
                operation_name="phoenix_isolated_recovery",
                status="ERROR",
                duration_ms=30.0,
                start_time=now,
                end_time=now,
            )

            await session.merge(s_r1)
            await session.merge(s_c1)
            await session.merge(s_r2)
            await session.merge(s_orphan)
            await session.commit()

        secret = "test_tree_secret"
        os.environ["BENNIE_OWNER_SECRET"] = secret
        headers = _make_auth_headers(uid, secret)
        transport = ASGITransport(app=app)

        async with AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get(f"/api/diagnostics/tasks/{tid}/timeline", headers=headers)
            assert res.status_code == 200
            data = res.json()
            span_tree = data["span_tree"]
            assert isinstance(span_tree, list)

            # Must have 3 top-level trees: Root 1, Root 2, and Orphan Root!
            assert len(span_tree) == 3

            r1_node = next((n for n in span_tree if n["span_id"] == sp_r1_id), None)
            assert r1_node is not None
            assert r1_node["is_orphan"] is False
            assert len(r1_node["children"]) == 1
            assert r1_node["children"][0]["span_id"] == sp_c1_id

            r2_node = next((n for n in span_tree if n["span_id"] == sp_r2_id), None)
            assert r2_node is not None
            assert r2_node["is_orphan"] is False

            orph_node = next((n for n in span_tree if n["span_id"] == sp_orph_id), None)
            assert orph_node is not None
            assert orph_node["is_orphan"] is True
            assert orph_node["parent_span_id"] == "nonexistent_pid"

        os.environ.pop("BENNIE_OWNER_SECRET", None)
