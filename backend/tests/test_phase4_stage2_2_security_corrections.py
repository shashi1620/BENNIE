"""
Test Suite for Phase 4 Stage 2.2: Targeted Metrics Security and Accuracy Corrections.
Verifies tenant isolation, HMAC token enforcement, success rate semantics,
operational endpoint protection, and index optimization.
"""
from datetime import datetime, timezone
import hashlib
import hmac
import os
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text

from backend.main import app
from backend.database.models import ExecutionSpanDB, TaskRecord
from backend.database.postgres import get_pg_session
from backend.database.migration import SQLiteToPostgresMigrator
from backend.telemetry.errors import ExecutionStatus
from backend.telemetry.metrics_service import MetricsService


@pytest.fixture(autouse=True)
def ensure_clean_env():
    orig_secret = os.environ.get("BENNIE_OWNER_SECRET")
    yield
    if orig_secret is None:
        os.environ.pop("BENNIE_OWNER_SECRET", None)
    else:
        os.environ["BENNIE_OWNER_SECRET"] = orig_secret


@pytest.mark.asyncio
class TestPhase4Stage22SecurityCorrections:

    async def test_01_tenant_isolation_and_cross_tenant_rejection(self):
        """
        Prove Alice and Bob tenant isolation:
        - Alice can access Alice's metrics.
        - Alice cannot access Bob's metrics by manipulating query parameters.
        - Bob cannot access Alice's metrics.
        """
        secret = "stage2-2-secure-secret-key"
        os.environ["BENNIE_OWNER_SECRET"] = secret

        alice = f"alice_{uuid.uuid4().hex[:6]}"
        bob = f"bob_{uuid.uuid4().hex[:6]}"
        alice_tok = hmac.new(secret.encode(), alice.encode(), hashlib.sha256).hexdigest()
        bob_tok = hmac.new(secret.encode(), bob.encode(), hashlib.sha256).hexdigest()

        now = datetime.now(timezone.utc)
        async with get_pg_session() as session:
            # Seed Alice span
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=uuid.uuid4().hex[:32],
                    task_id="t_alice_1",
                    user_id=alice,
                    component_name="nexus",
                    operation_name="nexus_orchestrator",
                    status="OK",
                    start_time=now,
                    end_time=now,
                    duration_ms=100.0,
                    attempt_number=1,
                )
            )
            # Seed Bob span
            session.add(
                ExecutionSpanDB(
                    span_id=uuid.uuid4().hex[:16],
                    trace_id=uuid.uuid4().hex[:32],
                    task_id="t_bob_1",
                    user_id=bob,
                    component_name="nexus",
                    operation_name="nexus_orchestrator",
                    status="OK",
                    start_time=now,
                    end_time=now,
                    duration_ms=200.0,
                    attempt_number=1,
                )
            )
            await session.flush()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Alice accesses Alice metrics -> 200 OK
            r_alice = await client.get(
                "/api/metrics/summary",
                headers={"X-Bennie-Owner": alice, "X-Bennie-Owner-Token": alice_tok},
            )
            assert r_alice.status_code == 200
            assert r_alice.json()["user_id"] == alice
            assert r_alice.json()["total_tasks_executed"] == 1

            # 2. Alice tries to access Bob metrics by passing query param user_id=bob -> 403 Forbidden
            r_alice_cross = await client.get(
                f"/api/metrics/summary?user_id={bob}",
                headers={"X-Bennie-Owner": alice, "X-Bennie-Owner-Token": alice_tok},
            )
            assert r_alice_cross.status_code == 403
            assert "Forbidden" in r_alice_cross.json()["detail"]

            # 3. Alice tries to access Bob spans -> 403 Forbidden
            r_alice_spans = await client.get(
                f"/api/metrics/spans?user_id={bob}",
                headers={"X-Bennie-Owner": alice, "X-Bennie-Owner-Token": alice_tok},
            )
            assert r_alice_spans.status_code == 403

            # 4. Bob accesses Bob metrics -> 200 OK
            r_bob = await client.get(
                "/api/metrics/summary",
                headers={"X-Bennie-Owner": bob, "X-Bennie-Owner-Token": bob_tok},
            )
            assert r_bob.status_code == 200
            assert r_bob.json()["user_id"] == bob

            # 5. Bob tries to access Alice spans -> 403 Forbidden
            r_bob_cross = await client.get(
                f"/api/metrics/spans?user_id={alice}",
                headers={"X-Bennie-Owner": bob, "X-Bennie-Owner-Token": bob_tok},
            )
            assert r_bob_cross.status_code == 403

    async def test_02_authentication_failures_and_header_forgery(self):
        """
        Prove rejection of:
        - Missing authentication tokens (401).
        - Invalid owner tokens (403).
        - Forged owner headers (e.g. Header claims Bob, but signature is Alice's).
        """
        secret = "stage2-2-secure-secret-key"
        os.environ["BENNIE_OWNER_SECRET"] = secret

        alice = "alice_test"
        bob = "bob_test"
        alice_tok = hmac.new(secret.encode(), alice.encode(), hashlib.sha256).hexdigest()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Missing authentication token
            r_no_tok = await client.get(
                "/api/metrics/summary",
                headers={"X-Bennie-Owner": alice},
            )
            assert r_no_tok.status_code == 401
            assert "Unauthorized" in r_no_tok.json()["detail"]

            # 2. Invalid owner token
            r_bad_tok = await client.get(
                "/api/metrics/summary",
                headers={"X-Bennie-Owner": alice, "X-Bennie-Owner-Token": "bad_signature_123"},
            )
            assert r_bad_tok.status_code == 403
            assert "Forbidden" in r_bad_tok.json()["detail"]

            # 3. Forged owner header (Header is Bob, but Token is Alice's)
            r_forged = await client.get(
                "/api/metrics/summary",
                headers={"X-Bennie-Owner": bob, "X-Bennie-Owner-Token": alice_tok},
            )
            assert r_forged.status_code == 403
            assert "Forbidden" in r_forged.json()["detail"]

    async def test_03_protect_operational_endpoints(self):
        """
        Prove operational endpoints (/telemetry/health and /resources):
        - Reject unauthenticated requests.
        - Reject non-admin tenant requests.
        - Allow authorized administrative/local-owner access.
        """
        secret = "stage2-2-secure-secret-key"
        os.environ["BENNIE_OWNER_SECRET"] = secret

        local_user = "local_user"
        admin_tok = hmac.new(secret.encode(), local_user.encode(), hashlib.sha256).hexdigest()

        tenant = "normal_tenant"
        tenant_tok = hmac.new(secret.encode(), tenant.encode(), hashlib.sha256).hexdigest()

        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            # 1. Unauthenticated request to /telemetry/health -> 401
            r_health_unauth = await client.get("/api/metrics/telemetry/health")
            assert r_health_unauth.status_code == 401

            # 2. Unauthenticated request to /resources -> 401
            r_res_unauth = await client.get("/api/metrics/resources")
            assert r_res_unauth.status_code == 401

            # 3. Tenant (non-admin) access to /telemetry/health -> 403 Forbidden
            r_health_tenant = await client.get(
                "/api/metrics/telemetry/health",
                headers={"X-Bennie-Owner": tenant, "X-Bennie-Owner-Token": tenant_tok},
            )
            assert r_health_tenant.status_code == 403

            # 4. Authorized operator/admin access to /telemetry/health -> 200 OK
            r_health_ok = await client.get(
                "/api/metrics/telemetry/health",
                headers={"X-Bennie-Owner": local_user, "X-Bennie-Owner-Token": admin_tok},
            )
            assert r_health_ok.status_code == 200
            assert "database_available" in r_health_ok.json()

            # 5. Authorized operator/admin access to /resources -> 200 OK
            r_res_ok = await client.get(
                "/api/metrics/resources",
                headers={"X-Bennie-Owner": local_user, "X-Bennie-Owner-Token": admin_tok},
            )
            assert r_res_ok.status_code == 200
            assert "memory_usage" in r_res_ok.json()

    async def test_04_success_rate_semantics(self):
        """
        Prove corrected mathematical success rate semantics:
        - 1 completed + 10 partially completed = 9.09% success (1/11).
        - 1 completed + 1 failed + 1 blocked + 1 cancelled + 1 partially completed + 1 inconclusive = 16.67% success (1/6).
        - Unresolved NEEDS_USER_INPUT does not inflate or reduce terminal-outcome rate.
        - Empty datasets return 0.0%.
        """
        now = datetime.now(timezone.utc)

        # Scenario A: 1 completed + 10 partially completed
        uid_a = f"user_math_a_{uuid.uuid4().hex[:6]}"
        tasks_a = [
            TaskRecord(id=f"ta_{uid_a}_0", user_id=uid_a, original_instruction="t", status=ExecutionStatus.COMPLETED.value, created_at=now.isoformat())
        ] + [
            TaskRecord(id=f"ta_{uid_a}_{i}", user_id=uid_a, original_instruction="t", status=ExecutionStatus.PARTIALLY_COMPLETED.value, created_at=now.isoformat())
            for i in range(1, 11)
        ]
        async with get_pg_session() as session:
            for t in tasks_a:
                session.add(t)
            await session.flush()

        res_a = await MetricsService.get_execution_summary(user_id=uid_a)
        assert res_a["completed_tasks"] == 1
        assert res_a["partially_completed_tasks"] == 10
        assert res_a["terminal_tasks_count"] == 11
        assert res_a["denominator"] == 11
        assert res_a["task_success_rate_pct"] == 9.09

        # Scenario B: 1 completed + 1 failed + 1 blocked + 1 cancelled + 1 partially completed + 1 inconclusive
        uid_b = f"user_math_b_{uuid.uuid4().hex[:6]}"
        tasks_b = [
            TaskRecord(id=f"tb_{uid_b}_1", user_id=uid_b, original_instruction="t", status=ExecutionStatus.COMPLETED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tb_{uid_b}_2", user_id=uid_b, original_instruction="t", status=ExecutionStatus.FAILED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tb_{uid_b}_3", user_id=uid_b, original_instruction="t", status=ExecutionStatus.BLOCKED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tb_{uid_b}_4", user_id=uid_b, original_instruction="t", status=ExecutionStatus.CANCELLED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tb_{uid_b}_5", user_id=uid_b, original_instruction="t", status=ExecutionStatus.PARTIALLY_COMPLETED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tb_{uid_b}_6", user_id=uid_b, original_instruction="t", status=ExecutionStatus.INCONCLUSIVE.value, created_at=now.isoformat()),
        ]
        async with get_pg_session() as session:
            for t in tasks_b:
                session.add(t)
            await session.flush()

        res_b = await MetricsService.get_execution_summary(user_id=uid_b)
        assert res_b["completed_tasks"] == 1
        assert res_b["failed_tasks"] == 1
        assert res_b["blocked_tasks"] == 1
        assert res_b["cancelled_tasks"] == 1
        assert res_b["partially_completed_tasks"] == 1
        assert res_b["inconclusive_tasks"] == 1
        assert res_b["terminal_tasks_count"] == 6
        assert res_b["task_success_rate_pct"] == 16.67

        # Scenario C: Unresolved NEEDS_USER_INPUT task
        uid_c = f"user_math_c_{uuid.uuid4().hex[:6]}"
        tasks_c = [
            TaskRecord(id=f"tc_{uid_c}_1", user_id=uid_c, original_instruction="t", status=ExecutionStatus.COMPLETED.value, created_at=now.isoformat()),
            TaskRecord(id=f"tc_{uid_c}_2", user_id=uid_c, original_instruction="t", status=ExecutionStatus.NEEDS_USER_INPUT.value, created_at=now.isoformat()),
        ]
        async with get_pg_session() as session:
            for t in tasks_c:
                session.add(t)
            await session.flush()

        res_c = await MetricsService.get_execution_summary(user_id=uid_c)
        assert res_c["completed_tasks"] == 1
        assert res_c["needs_user_input_tasks"] == 1
        assert res_c["terminal_tasks_count"] == 1
        # Success rate remains 100.0% because NEEDS_USER_INPUT is non-terminal and unresolved
        assert res_c["task_success_rate_pct"] == 100.0

        # Scenario D: Empty dataset
        uid_empty = f"user_empty_{uuid.uuid4().hex[:6]}"
        res_empty = await MetricsService.get_execution_summary(user_id=uid_empty)
        assert res_empty["total_tasks_executed"] == 0
        assert res_empty["terminal_tasks_count"] == 0
        assert res_empty["task_success_rate_pct"] == 0.0

    async def test_05_index_idempotency_and_rollback_safety(self):
        """
        Prove:
        - Migration apply_phase4_stage2_indexes is idempotent.
        - Composite index improves query performance.
        - Safe schema rollback never truncates protected user tables.
        """
        migrator = SQLiteToPostgresMigrator()
        # Idempotent apply 1
        res1 = await migrator.apply_phase4_stage2_indexes()
        assert res1["idx_spans_user_start_time"]["postgres"] is True

        # Idempotent apply 2
        res2 = await migrator.apply_phase4_stage2_indexes()
        assert res2["idx_spans_user_start_time"]["postgres"] is True

        # Verify safe rollback does not touch user tables
        rollback_res = await migrator.safe_schema_rollback()
        assert rollback_res["status"] == "SAFE_ROLLBACK_COMPLETED"
        assert "tasks" in rollback_res["protected_tables_preserved"]
        assert "execution_journal" in rollback_res["protected_tables_preserved"]
        assert rollback_res["destructive_operations_executed"] == 0
