import asyncio
import json
import logging
import uuid
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from backend.database.models import (
    ExecutionJournalDB,
    ExecutionState,
    InvalidStateTransitionError,
    _utc_now_iso,
    validate_state_transition,
)
from backend.database.postgres import get_pg_session, is_postgres_available

logger = logging.getLogger("bennie.database.execution_journal")


class ExecutionJournalRepository:
    """
    Authoritative PostgreSQL repository managing the durable execution journal,
    concurrency control, and state machine transitions.
    """

    @staticmethod
    async def prepare_execution(
        logical_execution_id: str,
        task_id: str,
        subtask_id: Optional[str],
        celery_task_id: Optional[str],
        user_id: str,
        tool_name: str,
        specialist: str,
        parameters_json: Optional[str],
        idempotency_token: Optional[str] = None,
        supports_token: bool = False,
        supports_status_check: bool = False,
        worker_id: Optional[str] = None,
        trace_id: Optional[str] = None,
        parent_span_id: Optional[str] = None,
    ) -> Tuple[ExecutionJournalDB, bool]:
        """
        Atomically registers an execution intent or retrieves an existing one.
        Enforces tenant isolation and logical execution uniqueness.
        Returns (record, created_flag).
        """
        async with get_pg_session() as session:
            # 1. Row-level locked lookup for existing logical execution
            stmt = select(ExecutionJournalDB).where(
                ExecutionJournalDB.logical_execution_id == logical_execution_id
            ).with_for_update()
            res = await session.execute(stmt)
            existing = res.scalar_one_or_none()

            if existing:
                # Enforce strict cross-user access prevention
                if existing.user_id != user_id:
                    raise PermissionError(
                        f"Access denied: logical execution '{logical_execution_id}' belongs to user '{existing.user_id}', not '{user_id}'."
                    )
                # Update celery_task_id or worker_id on redelivery if changed
                if celery_task_id and existing.celery_task_id != celery_task_id:
                    existing.celery_task_id = celery_task_id
                    existing.updated_at = _utc_now_iso()
                if worker_id:
                    existing.worker_id = worker_id
                if trace_id and not existing.trace_id:
                    existing.trace_id = trace_id
                if parent_span_id and not existing.parent_span_id:
                    existing.parent_span_id = parent_span_id
                await session.flush()
                return existing, False

            # 2. Insert new PREPARED execution intent
            now = _utc_now_iso()
            record = ExecutionJournalDB(
                id=f"jnl_{uuid.uuid4().hex[:12]}",
                logical_execution_id=logical_execution_id,
                trace_id=trace_id,
                parent_span_id=parent_span_id,
                task_id=task_id,
                subtask_id=subtask_id,
                celery_task_id=celery_task_id,
                user_id=user_id,
                tool_name=tool_name,
                specialist=specialist,
                parameters_json=parameters_json,
                idempotency_token=idempotency_token,
                supports_token=supports_token,
                supports_status_check=supports_status_check,
                status=ExecutionState.PREPARED.value,
                attempt_number=1,
                worker_id=worker_id,
                created_at=now,
                updated_at=now,
            )
            session.add(record)
            try:
                await session.flush()
                return record, True
            except IntegrityError:
                # Concurrent race condition: another worker inserted simultaneously
                await session.rollback()
                stmt_retry = select(ExecutionJournalDB).where(
                    ExecutionJournalDB.logical_execution_id == logical_execution_id
                ).with_for_update()
                res_retry = await session.execute(stmt_retry)
                existing_retry = res_retry.scalar_one()
                if existing_retry.user_id != user_id:
                    raise PermissionError("Access denied: cross-user access violation.")
                return existing_retry, False

    @staticmethod
    async def transition_state(
        logical_execution_id: str,
        user_id: str,
        target_state: ExecutionState,
        worker_id: Optional[str] = None,
        result_json: Optional[str] = None,
        error_message: Optional[str] = None,
        reconciliation_notes: Optional[str] = None,
        increment_attempt: bool = False,
    ) -> ExecutionJournalDB:
        """
        Atomically executes a validated state machine transition with row locking.
        """
        async with get_pg_session() as session:
            stmt = select(ExecutionJournalDB).where(
                ExecutionJournalDB.logical_execution_id == logical_execution_id
            ).with_for_update()
            res = await session.execute(stmt)
            record = res.scalar_one_or_none()

            if not record:
                raise KeyError(f"Execution record '{logical_execution_id}' does not exist.")

            if record.user_id != user_id:
                raise PermissionError(
                    f"Access denied: cannot update execution record belonging to user '{record.user_id}'."
                )

            current_state = ExecutionState(record.status)
            validate_state_transition(current_state, target_state)

            now = _utc_now_iso()
            record.status = target_state.value
            record.updated_at = now

            if target_state == ExecutionState.IN_PROGRESS:
                if not record.started_at:
                    record.started_at = now
            elif target_state in (
                ExecutionState.SUCCESS,
                ExecutionState.FAILED_CONFIRMED,
                ExecutionState.RECONCILED,
                ExecutionState.CANCELLED,
            ):
                record.completed_at = now

            if worker_id:
                record.worker_id = worker_id
            if result_json is not None:
                record.result_json = result_json
            if error_message is not None:
                record.error_message = error_message
            if reconciliation_notes is not None:
                record.reconciliation_notes = reconciliation_notes
            if increment_attempt:
                record.attempt_number += 1

            await session.flush()
            logger.info(
                f"Execution '{logical_execution_id}' transitioned: "
                f"{current_state.value} -> {target_state.value} (attempt {record.attempt_number})"
            )
            return record

    @staticmethod
    async def get_journal_record(
        logical_execution_id: str,
        user_id: str,
    ) -> Optional[ExecutionJournalDB]:
        """Queries an execution record validating user ownership."""
        async with get_pg_session() as session:
            stmt = select(ExecutionJournalDB).where(
                ExecutionJournalDB.logical_execution_id == logical_execution_id
            )
            res = await session.execute(stmt)
            rec = res.scalar_one_or_none()
            if rec and rec.user_id != user_id:
                raise PermissionError(f"Access denied: record belongs to another user.")
            return rec

    @staticmethod
    async def format_reconciliation_context(
        logical_execution_id: str,
        user_id: str,
    ) -> Dict[str, Any]:
        """
        Formats human-reviewable evidence explaining execution uncertainty.
        """
        rec = await ExecutionJournalRepository.get_journal_record(logical_execution_id, user_id)
        if not rec:
            raise KeyError(f"Record '{logical_execution_id}' not found.")

        params = json.loads(rec.parameters_json) if rec.parameters_json else {}

        return {
            "logical_execution_id": rec.logical_execution_id,
            "task_id": rec.task_id,
            "subtask_id": rec.subtask_id,
            "tool_name": rec.tool_name,
            "specialist": rec.specialist,
            "parameters": params,
            "attempt_number": rec.attempt_number,
            "idempotency_token": rec.idempotency_token,
            "supports_token": rec.supports_token,
            "supports_status_check": rec.supports_status_check,
            "last_status": rec.status,
            "started_at": rec.started_at,
            "created_at": rec.created_at,
            "worker_id": rec.worker_id,
            "uncertainty_reason": (
                "Worker terminated abruptly during external tool execution. "
                "The external service does not provide an idempotency token or status query mechanism. "
                "Automatic retry was halted to prevent potential duplicate financial or state-altering side effects."
            ),
            "reconciliation_options": ["approve_retry", "cancel_and_abort", "mark_reconciled_manually"],
        }

    @staticmethod
    async def reconcile_with_human_decision(
        logical_execution_id: str,
        user_id: str,
        decision: str,  # 'approve_retry' or 'cancel' or 'reconciled'
        operator_notes: Optional[str] = None,
    ) -> ExecutionJournalDB:
        """
        Applies a human review decision to an operation in RECONCILIATION_REQUIRED state.
        """
        if decision == "approve_retry":
            notes = f"Human Approved Retry: {operator_notes or 'Operator verified external system state and authorized retry.'}"
            return await ExecutionJournalRepository.transition_state(
                logical_execution_id=logical_execution_id,
                user_id=user_id,
                target_state=ExecutionState.PREPARED,
                reconciliation_notes=notes,
                increment_attempt=True,
            )
        elif decision in ("cancel", "reject"):
            notes = f"Human Rejected: {operator_notes or 'Operator rejected retry to prevent duplicate side effects.'}"
            return await ExecutionJournalRepository.transition_state(
                logical_execution_id=logical_execution_id,
                user_id=user_id,
                target_state=ExecutionState.CANCELLED,
                reconciliation_notes=notes,
            )
        elif decision == "reconciled":
            notes = f"Human Confirmed Externally Succeeded: {operator_notes or 'Operator manually verified external success.'}"
            return await ExecutionJournalRepository.transition_state(
                logical_execution_id=logical_execution_id,
                user_id=user_id,
                target_state=ExecutionState.RECONCILED,
                reconciliation_notes=notes,
            )
        else:
            raise ValueError(f"Unknown human reconciliation decision: '{decision}'")

