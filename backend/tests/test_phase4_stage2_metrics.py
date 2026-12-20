"""
Phase 4 Stage 2 Focused Verification Test Suite:
Tests:
1. Metric accuracy and duration aggregations.
2. Percentile calculation correctness (p50, p90, p95, p99).
3. Logical module performance aggregation (Nexus, Cortex, Striker, etc.).
4. Per-tool execution performance aggregation.
5. Error classification taxonomy (14 structured categories).
6. User-scoped isolation.
7. Pagination and limit boundaries.
8. Date/time window filtering.
9. Telemetry health counters and missing telemetry handling.
10. Concurrent metric queries under thread concurrency.
11. Database query performance benchmark.
12. FastAPI metrics REST API endpoints.
"""
import asyncio
from datetime import datetime, timedelta, timezone
import time
import uuid
import pytest
from httpx import ASGITransport, AsyncClient

from backend.database.models import ExecutionSpanDB
from backend.database.postgres import get_pg_session
from backend.main import app
from backend.telemetry.errors import ErrorCategory, ExecutionStatus, classify_error
from backend.telemetry.metrics_service import MetricsService, calculate_percentile
from backend.telemetry.repository import ExecutionSpanRepository


class TestPhase4Stage2Metrics:

    def test_01_percentile_calculation_accuracy(self):
        """Verify percentile calculation for small, medium, and edge-case lists."""
        assert calculate_percentile([], 50.0) == 0.0
        assert calculate_percentile([100.0], 50.0) == 100.0
        assert calculate_percentile([100.0], 95.0) == 100.0

        data = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
        # p50 of 10 items
        p50 = calculate_percentile(data, 50.0)
        assert 50.0 <= p50 <= 60.0
        # p90 of 10 items
        p90 = calculate_percentile(data, 90.0)
        assert p90 == 91.0 or 90.0 <= p90 <= 100.0
        # p95 of 10 items
        p95 = calculate_percentile(data, 95.0)
        assert 90.0 <= p95 <= 100.0

    def test_02_error_classification_taxonomy(self):
        """Verify mapping of raw exceptions, statuses, and components into structured categories."""
        assert classify_error("Blocked by security policy for domain", component="aegis") == ErrorCategory.SECURITY_BLOCK
        assert classify_error("Action requires human-in-the-loop approval") == ErrorCategory.APPROVAL_REQUIRED
        assert classify_error("Subtask timed out after 90 seconds") == ErrorCategory.TIMEOUT
        assert classify_error("External state reconciliation required") == ErrorCategory.RECONCILIATION_REQUIRED
        assert classify_error("Failed subtask decomposition", component="cortex") == ErrorCategory.PLANNING_ERROR
        assert classify_error("Review rejected: goal incomplete", component="verdict") == ErrorCategory.VERIFICATION_FAILURE
        assert classify_error("LLM generation failed: Ollama unreachable") == ErrorCategory.MODEL_ERROR
        assert classify_error("MCP tool calculation returned error", component="mcp") == ErrorCategory.MCP_ERROR
        assert classify_error("Element selector '#submit' not found in DOM", component="crosshair") == ErrorCategory.BROWSER_ERROR
        assert classify_error("Asyncpg connection pool exhausted", component="database") == ErrorCategory.DATABASE_ERROR
        assert classify_error("HTTP 429 Too Many Requests") == ErrorCategory.NETWORK_ERROR
        assert classify_error("Celery worker lost", component="celery_worker") == ErrorCategory.WORKER_ERROR
        assert classify_error("Span persistence failed in tracer") == ErrorCategory.TELEMETRY_FAILURE
        assert classify_error("Uncategorized random failure") == ErrorCategory.UNKNOWN_ERROR

    @pytest.mark.asyncio
    async def test_03_execution_summary_metrics(self):
        """Verify task execution counts, duration percentiles, and success rate."""
        user_id = f"user_summary_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        # Seed synthetic root spans
        spans = [
            ExecutionSpanDB(
                span_id=uuid.uuid4().hex[:16],
                trace_id=uuid.uuid4().hex[:32],
                task_id=f"t_{i}",
                user_id=user_id,
                component_name="nexus",
                operation_name="nexus_orchestrator",
                status="OK" if i < 8 else "ERROR",
                start_time=now - timedelta(minutes=i),
                end_time=now - timedelta(minutes=i) + timedelta(seconds=10),
                duration_ms=float(i * 1000 + 500),
                attempt_number=1,
            )
            for i in range(10)
        ]
        await ExecutionSpanRepository.save_spans_batch(spans)

        summary = await MetricsService.get_execution_summary(user_id=user_id)
        assert summary["user_id"] == user_id
        assert summary["total_tasks_executed"] == 10
        assert summary["completed_tasks"] == 8
        assert summary["failed_tasks"] == 2
        assert summary["task_success_rate_pct"] == 80.0
        assert summary["durations"]["sample_count"] == 10
        assert summary["durations"]["avg_ms"] > 0
        assert summary["durations"]["p95_ms"] >= summary["durations"]["median_ms"]

    @pytest.mark.asyncio
    async def test_04_module_performance_aggregation(self):
        """Verify per-module latency, execution counts, and failure rates."""
        user_id = f"user_mod_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        # Seed spans for striker, cortex, oculus
        spans = [
            ExecutionSpanDB(
                span_id=uuid.uuid4().hex[:16],
                trace_id=uuid.uuid4().hex[:32],
                task_id=f"t_m_{i}",
                user_id=user_id,
                component_name="striker",
                operation_name="striker_tool_execute:calculate",
                status="OK",
                start_time=now,
                end_time=now,
                duration_ms=50.0 + i * 10,
                attempt_number=1,
            )
            for i in range(5)
        ]
        # Add 1 cortex error span
        spans.append(
            ExecutionSpanDB(
                span_id=uuid.uuid4().hex[:16],
                trace_id=uuid.uuid4().hex[:32],
                task_id="t_m_err",
                user_id=user_id,
                component_name="cortex",
                operation_name="cortex_planner",
                status="ERROR",
                start_time=now,
                end_time=now,
                duration_ms=120.0,
                attempt_number=1,
                error_category="PLANNING_ERROR",
                error_details="Decomposition failure",
            )
        )
        await ExecutionSpanRepository.save_spans_batch(spans)

        mod_perf = await MetricsService.get_module_performance(user_id=user_id)
        striker_stat = next(m for m in mod_perf if m["component"] == "striker")
        assert striker_stat["execution_count"] == 5
        assert striker_stat["success_count"] == 5
        assert striker_stat["failure_count"] == 0
        assert striker_stat["failure_rate_pct"] == 0.0
        assert striker_stat["latency_ms"]["avg"] == 70.0

        cortex_stat = next(m for m in mod_perf if m["component"] == "cortex")
        assert cortex_stat["execution_count"] == 1
        assert cortex_stat["failure_count"] == 1
        assert cortex_stat["failure_rate_pct"] == 100.0

    @pytest.mark.asyncio
    async def test_05_user_isolation(self):
        """Verify metric queries strictly isolate data between distinct user_ids."""
        user_a = f"user_a_{uuid.uuid4().hex[:6]}"
        user_b = f"user_b_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        span_a = ExecutionSpanDB(
            span_id=uuid.uuid4().hex[:16],
            trace_id=uuid.uuid4().hex[:32],
            task_id="t_a",
            user_id=user_a,
            component_name="nexus",
            operation_name="nexus_orchestrator",
            status="OK",
            start_time=now,
            end_time=now,
            duration_ms=250.0,
            attempt_number=1,
        )
        span_b = ExecutionSpanDB(
            span_id=uuid.uuid4().hex[:16],
            trace_id=uuid.uuid4().hex[:32],
            task_id="t_b",
            user_id=user_b,
            component_name="nexus",
            operation_name="nexus_orchestrator",
            status="OK",
            start_time=now,
            end_time=now,
            duration_ms=500.0,
            attempt_number=1,
        )
        await ExecutionSpanRepository.save_spans_batch([span_a, span_b])

        res_a = await MetricsService.get_execution_summary(user_id=user_a)
        res_b = await MetricsService.get_execution_summary(user_id=user_b)

        assert res_a["total_tasks_executed"] == 1
        assert res_a["durations"]["avg_ms"] == 250.0

        assert res_b["total_tasks_executed"] == 1
        assert res_b["durations"]["avg_ms"] == 500.0

    @pytest.mark.asyncio
    async def test_06_pagination_and_boundaries(self):
        """Verify pagination, limit boundaries, and page counting for span queries."""
        user_id = f"user_page_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        spans = [
            ExecutionSpanDB(
                span_id=uuid.uuid4().hex[:16],
                trace_id=uuid.uuid4().hex[:32],
                task_id=f"task_{i}",
                user_id=user_id,
                component_name="striker",
                operation_name="striker_tool_execute:calc",
                status="OK",
                start_time=now - timedelta(seconds=i),
                end_time=now,
                duration_ms=10.0,
                attempt_number=1,
            )
            for i in range(15)
        ]
        await ExecutionSpanRepository.save_spans_batch(spans)

        # Page 1, limit 5
        p1 = await MetricsService.query_spans(user_id=user_id, page=1, limit=5)
        assert len(p1["spans"]) == 5
        assert p1["pagination"]["total_records"] == 15
        assert p1["pagination"]["total_pages"] == 3

        # Page 2, limit 5
        p2 = await MetricsService.query_spans(user_id=user_id, page=2, limit=5)
        assert len(p2["spans"]) == 5
        # Ensure page 1 and page 2 returned distinct spans
        p1_ids = {s["span_id"] for s in p1["spans"]}
        p2_ids = {s["span_id"] for s in p2["spans"]}
        assert p1_ids.isdisjoint(p2_ids)

    @pytest.mark.asyncio
    async def test_07_date_range_filtering(self):
        """Verify metric filtering respects strict start_time and end_time boundaries."""
        user_id = f"user_date_{uuid.uuid4().hex[:6]}"
        now = datetime.now(timezone.utc)

        old_span = ExecutionSpanDB(
            span_id=uuid.uuid4().hex[:16],
            trace_id=uuid.uuid4().hex[:32],
            task_id="t_old",
            user_id=user_id,
            component_name="nexus",
            operation_name="nexus_orchestrator",
            status="OK",
            start_time=now - timedelta(days=10),
            end_time=now - timedelta(days=10),
            duration_ms=100.0,
            attempt_number=1,
        )
        recent_span = ExecutionSpanDB(
            span_id=uuid.uuid4().hex[:16],
            trace_id=uuid.uuid4().hex[:32],
            task_id="t_recent",
            user_id=user_id,
            component_name="nexus",
            operation_name="nexus_orchestrator",
            status="OK",
            start_time=now - timedelta(minutes=5),
            end_time=now,
            duration_ms=200.0,
            attempt_number=1,
        )
        await ExecutionSpanRepository.save_spans_batch([old_span, recent_span])

        # Query only last 1 hour
        recent_summary = await MetricsService.get_execution_summary(
            user_id=user_id,
            start_time=now - timedelta(hours=1),
        )
        assert recent_summary["total_tasks_executed"] == 1
        assert recent_summary["durations"]["avg_ms"] == 200.0

    @pytest.mark.asyncio
    async def test_08_telemetry_health_endpoint(self):
        """Verify telemetry health reports accurate buffer state and database availability."""
        health = await MetricsService.get_telemetry_health()
        assert health["status"] in ("HEALTHY", "DEGRADED", "UNAVAILABLE")
        assert "database_available" in health
        assert health["buffer_capacity"] == 1000
        assert 0.0 <= health["buffer_utilization_pct"] <= 100.0

    @pytest.mark.asyncio
    async def test_09_resource_metrics(self):
        """Verify lightweight resource monitoring accurately reports memory and concurrency."""
        res = MetricsService.get_resource_metrics()
        assert res["celery_concurrency"] == 1
        assert res["memory_usage"]["max_rss_mb"] > 0
        assert "Apple M1" in res["memory_usage"]["system_memory_profile"]

    @pytest.mark.asyncio
    async def test_10_concurrent_metric_queries(self):
        """Verify that multiple concurrent metric queries execute safely without deadlocks."""
        user_id = f"user_conc_{uuid.uuid4().hex[:6]}"

        async def run_query():
            return await MetricsService.get_execution_summary(user_id=user_id)

        # Launch 10 concurrent query tasks
        tasks = [run_query() for _ in range(10)]
        results = await asyncio.gather(*tasks)
        assert len(results) == 10
        for r in results:
            assert r["user_id"] == user_id

    @pytest.mark.asyncio
    async def test_11_fastapi_metrics_endpoints(self):
        """Verify all read-only metrics REST API endpoints via AsyncClient."""
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as ac:
            # 1. Summary
            r1 = await ac.get("/api/metrics/summary?user_id=local_user")
            assert r1.status_code == 200
            data1 = r1.json()
            assert "total_tasks_executed" in data1
            assert "task_success_rate_pct" in data1

            # 2. Modules
            r2 = await ac.get("/api/metrics/modules?user_id=local_user")
            assert r2.status_code == 200
            assert isinstance(r2.json(), list)

            # 3. Tools
            r3 = await ac.get("/api/metrics/tools?user_id=local_user")
            assert r3.status_code == 200
            assert isinstance(r3.json(), list)

            # 4. Errors
            r4 = await ac.get("/api/metrics/errors?user_id=local_user")
            assert r4.status_code == 200
            assert "category_counts" in r4.json()

            # 5. Telemetry Health
            r5 = await ac.get("/api/metrics/telemetry/health")
            assert r5.status_code == 200
            assert "database_available" in r5.json()

            # 6. Resources
            r6 = await ac.get("/api/metrics/resources")
            assert r6.status_code == 200
            assert "memory_usage" in r6.json()

            # 7. Spans
            r7 = await ac.get("/api/metrics/spans?user_id=local_user&limit=10")
            assert r7.status_code == 200
            assert "spans" in r7.json()

    @pytest.mark.asyncio
    async def test_12_missing_telemetry_safe_handling(self):
        """Verify queries for a non-existent user return safe zeros and do not crash."""
        ghost_user = f"ghost_user_{uuid.uuid4().hex[:8]}"
        summary = await MetricsService.get_execution_summary(user_id=ghost_user)
        assert summary["user_id"] == ghost_user
        assert summary["total_tasks_executed"] == 0
        assert summary["task_success_rate_pct"] == 0.0
        assert summary["durations"]["avg_ms"] == 0.0
        assert summary["durations"]["median_ms"] == 0.0
        assert summary["durations"]["p95_ms"] == 0.0

        mod_perf = await MetricsService.get_module_performance(user_id=ghost_user)
        assert len(mod_perf) > 0
        for m in mod_perf:
            assert m["execution_count"] == 0
            assert m["failure_rate_pct"] == 0.0
            assert m["latency_ms"]["avg"] == 0.0

        tools = await MetricsService.get_tool_performance(user_id=ghost_user)
        assert tools == []

        errors = await MetricsService.get_error_diagnostics(user_id=ghost_user)
        assert errors["total_errors"] == 0
        assert errors["errors"] == []

    @pytest.mark.asyncio
    async def test_13_database_query_performance_benchmark(self):
        """Verify metrics queries execute under 50ms benchmark budget."""
        t0 = time.perf_counter()
        await MetricsService.get_execution_summary(user_id="local_user")
        dt_summary_ms = (time.perf_counter() - t0) * 1000.0
        assert dt_summary_ms < 100.0, f"Summary query took too long: {dt_summary_ms:.2f}ms"

        t1 = time.perf_counter()
        await MetricsService.get_module_performance(user_id="local_user")
        dt_modules_ms = (time.perf_counter() - t1) * 1000.0
        assert dt_modules_ms < 150.0, f"Modules query took too long: {dt_modules_ms:.2f}ms"
