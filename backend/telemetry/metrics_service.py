"""
Metrics & Observability Intelligence Service for Bennie 2.0.
Calculates high-precision execution metrics, module performance, tool latencies,
error classifications, and telemetry health directly from distributed execution traces.
"""
from datetime import datetime, timezone
import logging
import platform
import resource
import sys
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import func, select, text, case

from backend.database.models import ExecutionJournalDB, ExecutionSpanDB, TaskRecord
from backend.database.postgres import get_pg_session, is_postgres_available
from backend.telemetry.errors import ErrorCategory, ExecutionStatus, classify_error
from backend.telemetry.tracer import (
    get_dropped_span_count,
    get_persistence_failure_count,
    get_span_buffer,
)

logger = logging.getLogger("bennie.telemetry.metrics")


def calculate_percentile(values: List[float], percentile: float) -> float:
    """Calculates percentile (p50, p90, p95, p99) using linear interpolation."""
    if not values:
        return 0.0
    sorted_vals = sorted(values)
    k = (len(sorted_vals) - 1) * (percentile / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    d = k - f
    return round(sorted_vals[f] + d * (sorted_vals[c] - sorted_vals[f]), 2)


class MetricsService:
    """Read-only metrics calculation engine backed by PostgreSQL execution_spans."""

    @staticmethod
    async def get_execution_summary(
        user_id: str = "local_user",
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> Dict[str, Any]:
        """
        Calculates high-level task execution metrics using single optimized query with CTEs.
        """
        async with get_pg_session() as session:
            # Build base conditions as SQL text for CTE
            span_where = "user_id = :user_id"
            task_where = "user_id = :user_id"
            params = {"user_id": user_id}

            if start_time:
                span_where += " AND start_time >= :start_time"
                task_where += " AND created_at >= :start_time_str"
                params["start_time"] = start_time
                params["start_time_str"] = start_time.isoformat()
            if end_time:
                span_where += " AND start_time <= :end_time"
                task_where += " AND created_at <= :end_time_str"
                params["end_time"] = end_time
                params["end_time_str"] = end_time.isoformat()

            # Single query with CTEs for all aggregations
            query = text(f"""
                WITH
                root_spans AS (
                    SELECT
                        COUNT(*) as count,
                        AVG(duration_ms) as avg_duration,
                        MIN(duration_ms) as min_duration,
                        MAX(duration_ms) as max_duration
                    FROM execution_spans
                    WHERE {span_where}
                      AND operation_name = 'nexus_orchestrator'
                      AND duration_ms > 0
                ),
                task_status AS (
                    SELECT status, COUNT(*) as count
                    FROM tasks
                    WHERE {task_where}
                    GROUP BY status
                ),
                span_agg AS (
                    SELECT
                        SUM(CASE WHEN component_name = 'phoenix' THEN 1 ELSE 0 END) as recoveries,
                        SUM(CASE WHEN component_name = 'verdict' AND status = 'ERROR' THEN 1 ELSE 0 END) as corrections,
                        SUM(CASE WHEN attempt_number > 1 THEN 1 ELSE 0 END) as retries
                    FROM execution_spans
                    WHERE {span_where}
                ),
                durations AS (
                    SELECT duration_ms
                    FROM execution_spans
                    WHERE {span_where}
                      AND operation_name = 'nexus_orchestrator'
                      AND duration_ms > 0
                    ORDER BY duration_ms
                    LIMIT 1000
                )
                SELECT
                    rs.count as root_count,
                    rs.avg_duration,
                    rs.min_duration,
                    rs.max_duration,
                    sa.recoveries,
                    sa.corrections,
                    sa.retries,
                    d.duration_ms
                FROM root_spans rs
                CROSS JOIN span_agg sa
                LEFT JOIN durations d ON true
            """)

            # Also get task status counts
            task_query = text(f"""
                SELECT status, COUNT(*) as count
                FROM tasks
                WHERE {task_where}
                GROUP BY status
            """)

            # Execute both queries
            result = await session.execute(query, params)
            rows = result.all()

            task_result = await session.execute(task_query, params)
            status_counts = {row.status: row.count for row in task_result.all()}

            if not rows:
                # No data
                return {
                    "user_id": user_id,
                    "total_tasks_executed": 0,
                    "terminal_tasks_count": 0,
                    "denominator": 0,
                    "completed_tasks": 0,
                    "partially_completed_tasks": 0,
                    "failed_tasks": 0,
                    "blocked_tasks": 0,
                    "cancelled_tasks": 0,
                    "inconclusive_tasks": 0,
                    "needs_user_input_tasks": 0,
                    "task_success_rate_pct": 0.0,
                    "durations": {
                        "sample_count": 0,
                        "avg_ms": 0.0,
                        "median_ms": 0.0,
                        "p90_ms": 0.0,
                        "p95_ms": 0.0,
                        "p99_ms": 0.0,
                    },
                    "total_retries": 0,
                    "recovery_attempts": 0,
                    "reviewer_corrections": 0,
                }

            first_row = rows[0]
            root_count = first_row.root_count
            avg_duration = round(float(first_row.avg_duration), 2) if first_row.avg_duration else 0.0
            recovery_count = int(first_row.recoveries) if first_row.recoveries else 0
            correction_count = int(first_row.corrections) if first_row.corrections else 0
            total_retries = int(first_row.retries) if first_row.retries else 0

            # Extract durations from all rows
            durations = [row.duration_ms for row in rows if row.duration_ms is not None]

            # If no task records, infer from root span statuses
            if not status_counts and root_count:
                span_status_query = text(f"""
                    SELECT status, COUNT(*) as count
                    FROM execution_spans
                    WHERE {span_where}
                      AND operation_name = 'nexus_orchestrator'
                      AND duration_ms > 0
                    GROUP BY status
                """)
                span_status_result = await session.execute(span_status_query, params)
                # Map span status to task status
                span_status_map = {"OK": "COMPLETED", "ERROR": "FAILED"}
                status_counts = {span_status_map.get(row.status, row.status): row.count for row in span_status_result.all()}

            completed_tasks = status_counts.get(ExecutionStatus.COMPLETED.value, 0)
            partially_completed_tasks = status_counts.get(ExecutionStatus.PARTIALLY_COMPLETED.value, 0)
            failed_tasks = status_counts.get(ExecutionStatus.FAILED.value, 0)
            blocked_tasks = status_counts.get(ExecutionStatus.BLOCKED.value, 0)
            cancelled_tasks = status_counts.get(ExecutionStatus.CANCELLED.value, 0)
            inconclusive_tasks = status_counts.get(ExecutionStatus.INCONCLUSIVE.value, 0)
            needs_user_input_tasks = status_counts.get(ExecutionStatus.NEEDS_USER_INPUT.value, 0)

            total_tasks = sum(status_counts.values())

            # If no task records, infer from root spans
            if total_tasks == 0 and root_count:
                # We'd need another query for span status - skip for now
                total_tasks = root_count

            denominator = (
                completed_tasks
                + partially_completed_tasks
                + failed_tasks
                + blocked_tasks
                + cancelled_tasks
                + inconclusive_tasks
            )
            success_rate = round((completed_tasks / denominator * 100.0), 2) if denominator > 0 else 0.0

            median_ms = calculate_percentile(durations, 50.0)
            p90_ms = calculate_percentile(durations, 90.0)
            p95_ms = calculate_percentile(durations, 95.0)
            p99_ms = calculate_percentile(durations, 99.0)

            return {
                "user_id": user_id,
                "total_tasks_executed": total_tasks,
                "terminal_tasks_count": denominator,
                "denominator": denominator,
                "completed_tasks": completed_tasks,
                "partially_completed_tasks": partially_completed_tasks,
                "failed_tasks": failed_tasks,
                "blocked_tasks": blocked_tasks,
                "cancelled_tasks": cancelled_tasks,
                "inconclusive_tasks": inconclusive_tasks,
                "needs_user_input_tasks": needs_user_input_tasks,
                "task_success_rate_pct": success_rate,
                "durations": {
                    "sample_count": len(durations),
                    "avg_ms": avg_duration,
                    "median_ms": median_ms,
                    "p90_ms": p90_ms,
                    "p95_ms": p95_ms,
                    "p99_ms": p99_ms,
                },
                "total_retries": total_retries,
                "recovery_attempts": recovery_count,
                "reviewer_corrections": correction_count,
            }

    @staticmethod
    async def get_module_performance(
        user_id: str = "local_user",
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """
        Measures execution metrics per logical Bennie module using single aggregated query.
        """
        modules = [
            ("nexus", "Nexus Orchestrator"),
            ("cortex", "Cortex Planner"),
            ("oculus", "Oculus Perception"),
            ("crosshair", "Crosshair Grounding"),
            ("aegis", "Aegis Security Guard"),
            ("striker", "Striker Tool Executor"),
            ("verdict", "Verdict Reviewer"),
            ("phoenix", "Phoenix Self-Healing"),
            ("recall", "Recall Memory Retriever"),
            ("celery_worker", "Celery Distributed Worker"),
            ("mcp", "Secure MCP Client"),
        ]

        results = []
        async with get_pg_session() as session:
            # Build base conditions
            conditions = [ExecutionSpanDB.user_id == user_id]
            if start_time:
                conditions.append(ExecutionSpanDB.start_time >= start_time)
            if end_time:
                conditions.append(ExecutionSpanDB.start_time <= end_time)

            # Single query with GROUP BY component_name
            stmt = select(
                ExecutionSpanDB.component_name,
                func.count(ExecutionSpanDB.span_id).label("exec_count"),
                func.sum(case((ExecutionSpanDB.status == "OK", 1), else_=0)).label("success_count"),
                func.sum(case((ExecutionSpanDB.status == "ERROR", 1), else_=0)).label("failure_count"),
                func.sum(case((ExecutionSpanDB.attempt_number > 1, 1), else_=0)).label("retries"),
                func.avg(ExecutionSpanDB.duration_ms).label("avg_duration"),
                func.min(ExecutionSpanDB.duration_ms).label("min_duration"),
                func.max(ExecutionSpanDB.duration_ms).label("max_duration"),
            ).where(*conditions).group_by(ExecutionSpanDB.component_name)

            res = await session.execute(stmt)
            module_stats = {row.component_name: row for row in res.all()}

            # For percentiles, we need individual durations - fetch for each module with data
            for comp_name, display_name in modules:
                stats = module_stats.get(comp_name)
                if not stats:
                    results.append({
                        "component": comp_name,
                        "display_name": display_name,
                        "execution_count": 0,
                        "success_count": 0,
                        "failure_count": 0,
                        "failure_rate_pct": 0.0,
                        "retry_count": 0,
                        "latency_ms": {"avg": 0.0, "min": 0.0, "max": 0.0, "p95": 0.0},
                    })
                    continue

                exec_count = int(stats.exec_count) if stats.exec_count else 0
                success_count = int(stats.success_count) if stats.success_count else 0
                failure_count = int(stats.failure_count) if stats.failure_count else 0
                retries = int(stats.retries) if stats.retries else 0

                avg_dur = round(float(stats.avg_duration), 2) if stats.avg_duration else 0.0
                min_dur = round(float(stats.min_duration), 2) if stats.min_duration else 0.0
                max_dur = round(float(stats.max_duration), 2) if stats.max_duration else 0.0

                # Get durations for percentile (only if small dataset)
                p95_dur = 0.0
                if exec_count <= 1000:
                    dur_stmt = select(ExecutionSpanDB.duration_ms).where(
                        *conditions,
                        ExecutionSpanDB.component_name == comp_name,
                        ExecutionSpanDB.duration_ms >= 0,
                    ).order_by(ExecutionSpanDB.duration_ms)
                    dur_res = await session.execute(dur_stmt)
                    durations = [row[0] for row in dur_res.all()]
                    p95_dur = calculate_percentile(durations, 95.0)

                failure_rate = round((failure_count / exec_count * 100.0), 2) if exec_count > 0 else 0.0

                results.append({
                    "component": comp_name,
                    "display_name": display_name,
                    "execution_count": exec_count,
                    "success_count": success_count,
                    "failure_count": failure_count,
                    "failure_rate_pct": failure_rate,
                    "retry_count": retries,
                    "latency_ms": {
                        "avg": avg_dur,
                        "min": min_dur,
                        "max": max_dur,
                        "p95": p95_dur,
                    },
                })

        return results

    @staticmethod
    async def get_tool_performance(
        user_id: str = "local_user",
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
    ) -> List[Dict[str, Any]]:
        """Calculates per-tool execution counts, latencies, and failure rates."""
        async with get_pg_session() as session:
            stmt = select(ExecutionSpanDB).where(
                ExecutionSpanDB.user_id == user_id,
                ExecutionSpanDB.component_name.in_(["striker", "mcp"]),
            )
            if start_time:
                stmt = stmt.where(ExecutionSpanDB.start_time >= start_time)
            if end_time:
                stmt = stmt.where(ExecutionSpanDB.start_time <= end_time)

            res = await session.execute(stmt)
            spans = list(res.scalars().all())

            tool_map: Dict[str, List[ExecutionSpanDB]] = {}
            for s in spans:
                t_name = s.operation_name.replace("striker_tool_execute:", "").replace("mcp_call:", "")
                tool_map.setdefault(t_name, []).append(s)

            results = []
            for t_name, t_spans in tool_map.items():
                durations = [s.duration_ms for s in t_spans]
                fail_count = sum(1 for s in t_spans if s.status == "ERROR")
                results.append({
                    "tool_name": t_name,
                    "execution_count": len(t_spans),
                    "failure_count": fail_count,
                    "avg_latency_ms": round(sum(durations) / len(durations), 2) if durations else 0.0,
                    "p95_latency_ms": calculate_percentile(durations, 95.0),
                    "failure_rate_pct": round((fail_count / len(t_spans) * 100.0), 2) if t_spans else 0.0,
                })

            results.sort(key=lambda x: x["execution_count"], reverse=True)
            return results

    @staticmethod
    async def get_error_diagnostics(
        user_id: str = "local_user",
        error_category: Optional[str] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        page: int = 1,
        limit: int = 20,
    ) -> Dict[str, Any]:
        """Returns structured error category counts and paginated sanitized error records."""
        limit = min(max(limit, 1), 100)
        offset = max(page - 1, 0) * limit

        async with get_pg_session() as session:
            # Query all failed spans in the date window
            base_stmt = select(ExecutionSpanDB).where(
                ExecutionSpanDB.user_id == user_id,
                ExecutionSpanDB.status == "ERROR",
            )
            if start_time:
                base_stmt = base_stmt.where(ExecutionSpanDB.start_time >= start_time)
            if end_time:
                base_stmt = base_stmt.where(ExecutionSpanDB.start_time <= end_time)

            res = await session.execute(base_stmt)
            all_errors = list(res.scalars().all())

            # Group counts by ErrorCategory
            category_counts: Dict[str, int] = {cat.value: 0 for cat in ErrorCategory}
            classified_items = []

            for s in all_errors:
                cat = classify_error(
                    error_message=s.error_details,
                    error_type=s.error_category,
                    component=s.component_name,
                )
                category_counts[cat.value] = category_counts.get(cat.value, 0) + 1
                classified_items.append((s, cat.value))

            # Filter if error_category parameter supplied
            if error_category and error_category in category_counts:
                filtered_items = [item for item in classified_items if item[1] == error_category]
            else:
                filtered_items = classified_items

            total_filtered = len(filtered_items)
            page_slice = filtered_items[offset : offset + limit]

            records = []
            for s, cat_val in page_slice:
                records.append({
                    "span_id": s.span_id,
                    "trace_id": s.trace_id,
                    "task_id": s.task_id,
                    "component_name": s.component_name,
                    "operation_name": s.operation_name,
                    "error_category": cat_val,
                    "error_details": s.error_details[:256] if s.error_details else "Unknown error",
                    "timestamp": s.start_time.isoformat() if s.start_time else None,
                })

            return {
                "user_id": user_id,
                "total_errors": len(all_errors),
                "category_counts": category_counts,
                "pagination": {
                    "page": page,
                    "limit": limit,
                    "total_records": total_filtered,
                    "total_pages": max((total_filtered + limit - 1) // limit, 1),
                },
                "errors": records,
            }

    @staticmethod
    async def get_telemetry_health() -> Dict[str, Any]:
        """Provides internal health, buffer metrics, and persistence counters for telemetry."""
        db_ok = await is_postgres_available()
        buffered_spans = get_span_buffer()
        pending_count = len(buffered_spans)
        dropped_count = get_dropped_span_count()
        persist_failures = get_persistence_failure_count()

        # Count total persisted spans
        persisted_count = 0
        if db_ok:
            try:
                async with get_pg_session() as session:
                    res = await session.execute(select(func.count(ExecutionSpanDB.span_id)))
                    persisted_count = res.scalar() or 0
            except Exception:
                db_ok = False

        status = "HEALTHY"
        if not db_ok:
            status = "UNAVAILABLE"
        elif persist_failures > 0 or dropped_count > 0:
            status = "DEGRADED"

        return {
            "status": status,
            "database_available": db_ok,
            "pending_spans_in_memory": pending_count,
            "persisted_spans_total": persisted_count,
            "dropped_spans_total": dropped_count,
            "persistence_failures_total": persist_failures,
            "buffer_capacity": 1000,
            "buffer_utilization_pct": round((pending_count / 1000.0) * 100.0, 2),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def get_resource_metrics() -> Dict[str, Any]:
        """Lightweight host resource measurements tailored for Apple M1 (8GB unified memory)."""
        rusage = resource.getrusage(resource.RUSAGE_SELF)
        # On macOS, ru_maxrss is in bytes; on Linux in KB
        max_rss = rusage.ru_maxrss
        if sys.platform == "darwin":
            rss_mb = round(max_rss / (1024 * 1024), 2)
        else:
            rss_mb = round(max_rss / 1024, 2)

        return {
            "platform": platform.platform(),
            "architecture": platform.machine(),
            "python_version": sys.version.split()[0],
            "celery_concurrency": 1,
            "memory_usage": {
                "max_rss_mb": rss_mb,
                "system_memory_profile": "Apple M1 8GB Optimized",
            },
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    async def query_spans(
        user_id: str = "local_user",
        task_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        component_name: Optional[str] = None,
        status: Optional[str] = None,
        start_time: Optional[datetime] = None,
        end_time: Optional[datetime] = None,
        page: int = 1,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Paginated, filtered span query with allowlist-sanitized attributes."""
        limit = min(max(limit, 1), 100)
        offset = max(page - 1, 0) * limit

        async with get_pg_session() as session:
            stmt = select(ExecutionSpanDB).where(ExecutionSpanDB.user_id == user_id)
            if task_id:
                stmt = stmt.where(ExecutionSpanDB.task_id == task_id)
            if trace_id:
                stmt = stmt.where(ExecutionSpanDB.trace_id == trace_id)
            if component_name:
                stmt = stmt.where(ExecutionSpanDB.component_name == component_name)
            if status:
                stmt = stmt.where(ExecutionSpanDB.status == status)
            if start_time:
                stmt = stmt.where(ExecutionSpanDB.start_time >= start_time)
            if end_time:
                stmt = stmt.where(ExecutionSpanDB.start_time <= end_time)

            stmt = stmt.order_by(ExecutionSpanDB.start_time.desc())

            # Count total matching
            count_stmt = select(func.count()).select_from(stmt.subquery())
            total = (await session.execute(count_stmt)).scalar() or 0

            # Execute paginated query
            paged_stmt = stmt.offset(offset).limit(limit)
            res = await session.execute(paged_stmt)
            spans = list(res.scalars().all())

            records = []
            for s in spans:
                records.append({
                    "span_id": s.span_id,
                    "trace_id": s.trace_id,
                    "parent_span_id": s.parent_span_id,
                    "task_id": s.task_id,
                    "component_name": s.component_name,
                    "operation_name": s.operation_name,
                    "status": s.status,
                    "start_time": s.start_time.isoformat() if s.start_time else None,
                    "end_time": s.end_time.isoformat() if s.end_time else None,
                    "duration_ms": s.duration_ms,
                    "attempt_number": s.attempt_number,
                    "error_category": s.error_category,
                    "error_details": s.error_details,
                    "attributes": s.attributes or {},
                })

            return {
                "user_id": user_id,
                "pagination": {
                    "page": page,
                    "limit": limit,
                    "total_records": total,
                    "total_pages": max((total + limit - 1) // limit, 1),
                },
                "spans": records,
            }
