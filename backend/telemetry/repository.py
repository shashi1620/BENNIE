"""
Async repository for persisting and querying execution spans from PostgreSQL / SQLite.
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.database.models import ExecutionSpanDB
from backend.database.postgres import get_pg_session

logger = logging.getLogger("bennie.telemetry.repository")


class ExecutionSpanRepository:
    """Repository managing durable OpenTelemetry execution spans in PostgreSQL."""

    @staticmethod
    async def save_span(span_db: ExecutionSpanDB) -> None:
        """Persists a single ExecutionSpanDB to the database."""
        async with get_pg_session() as session:
            session.add(span_db)
            await session.flush()

    @staticmethod
    async def save_spans_batch(spans_db: List[ExecutionSpanDB]) -> None:
        """Persists a batch of ExecutionSpanDB records in a single transaction."""
        if not spans_db:
            return
        async with get_pg_session() as session:
            session.add_all(spans_db)
            await session.flush()

    @staticmethod
    async def get_spans_by_trace_id(trace_id: str) -> List[ExecutionSpanDB]:
        """
        Retrieves all spans for a given trace_id in deterministic chronological order.
        Orders by start_time ASC, attempt_number ASC, span_id ASC.
        """
        async with get_pg_session() as session:
            stmt = (
                select(ExecutionSpanDB)
                .where(ExecutionSpanDB.trace_id == trace_id)
                .order_by(
                    ExecutionSpanDB.start_time.asc(),
                    ExecutionSpanDB.attempt_number.asc(),
                    ExecutionSpanDB.span_id.asc(),
                )
            )
            res = await session.execute(stmt)
            return list(res.scalars().all())

    @staticmethod
    async def get_spans_by_task_id(task_id: str) -> List[ExecutionSpanDB]:
        """Retrieves all spans associated with a task_id."""
        async with get_pg_session() as session:
            stmt = (
                select(ExecutionSpanDB)
                .where(ExecutionSpanDB.task_id == task_id)
                .order_by(ExecutionSpanDB.created_at.asc())
            )
            res = await session.execute(stmt)
            return list(res.scalars().all())

