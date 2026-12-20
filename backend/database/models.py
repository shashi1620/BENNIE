import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    TypeDecorator,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, relationship


class UTCDateTime(TypeDecorator):
    """
    Enforces timezone-aware UTC datetimes across both PostgreSQL and SQLite.
    Normalizes naive inputs on write and ensures timezone-aware UTC results on read.
    """
    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Optional[datetime], dialect) -> Optional[datetime]:
        if value is not None:
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value

    def process_result_value(self, value: Optional[datetime], dialect) -> Optional[datetime]:
        if value is not None:
            if value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc)
        return value


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class UserRecord(Base):
    __tablename__ = "users"

    id = Column(String(64), primary_key=True)
    username = Column(String(128), unique=True, nullable=False, index=True)
    email = Column(String(256), nullable=True)
    role = Column(String(64), default="user", nullable=False)
    created_at = Column(String(64), default=_utc_now_iso, nullable=False)
    updated_at = Column(String(64), default=_utc_now_iso, nullable=False)


class TaskRecord(Base):
    __tablename__ = "tasks"

    id = Column(String(64), primary_key=True)
    user_id = Column(String(64), default="local_user", nullable=False, index=True)
    title = Column(String(256), nullable=True)
    original_instruction = Column(Text, nullable=True)
    normalized_goal = Column(Text, nullable=True)
    task_type = Column(String(64), nullable=True)
    status = Column(String(64), nullable=True, index=True)
    result_summary = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(String(64), nullable=True, index=True)
    updated_at = Column(String(64), nullable=True)
    completed_at = Column(String(64), nullable=True)

    __table_args__ = (
        Index("idx_tasks_user_status", "user_id", "status"),
        Index("idx_tasks_user_created", "user_id", "created_at"),
    )

    plans = relationship("PlanRecord", back_populates="task", cascade="all, delete-orphan")
    subtasks = relationship("SubtaskRecordDB", back_populates="task", cascade="all, delete-orphan")
    steps = relationship("StepRecordDB", back_populates="task", cascade="all, delete-orphan")
    observations = relationship("ObservationRecordDB", back_populates="task", cascade="all, delete-orphan")
    evidence = relationship("EvidenceRecordDB", back_populates="task", cascade="all, delete-orphan")
    approvals = relationship("ApprovalRecordDB", back_populates="task", cascade="all, delete-orphan")


class PlanRecord(Base):
    __tablename__ = "plans"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_version = Column(Integer, default=1, nullable=False)
    plan_json = Column(Text, nullable=True)
    created_at = Column(String(64), default=_utc_now_iso, nullable=False)

    task = relationship("TaskRecord", back_populates="plans")


class SubtaskRecordDB(Base):
    __tablename__ = "subtasks"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    plan_id = Column(String(64), nullable=True, index=True)
    sequence = Column(Integer, nullable=True)
    description = Column(Text, nullable=True)
    target_site = Column(String(512), nullable=True)
    status = Column(String(64), nullable=True, index=True)
    success_criteria = Column(Text, nullable=True)

    task = relationship("TaskRecord", back_populates="subtasks")


class StepRecordDB(Base):
    __tablename__ = "steps"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    subtask_id = Column(String(64), nullable=True, index=True)
    sequence = Column(Integer, nullable=True)
    action_type = Column(String(64), nullable=True)
    action_input = Column(Text, nullable=True)
    expected_result = Column(Text, nullable=True)
    actual_result = Column(Text, nullable=True)
    status = Column(String(64), nullable=True, index=True)
    verification_status = Column(String(64), nullable=True)
    screenshot_path = Column(String(512), nullable=True)
    retry_count = Column(Integer, default=0, nullable=False)
    started_at = Column(String(64), nullable=True)
    completed_at = Column(String(64), nullable=True)

    task = relationship("TaskRecord", back_populates="steps")


class ObservationRecordDB(Base):
    __tablename__ = "observations"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(String(64), nullable=True, index=True)
    browser_tab_id = Column(String(64), nullable=True)
    url = Column(Text, nullable=True)
    title = Column(Text, nullable=True)
    text_summary = Column(Text, nullable=True)
    dom_summary = Column(Text, nullable=True)
    screenshot_reference = Column(String(512), nullable=True)
    timestamp = Column(String(64), nullable=True, index=True)

    task = relationship("TaskRecord", back_populates="observations")


class EvidenceRecordDB(Base):
    __tablename__ = "evidence"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(String(64), nullable=True, index=True)
    evidence_type = Column(String(64), nullable=True)
    source_url = Column(Text, nullable=True)
    source_title = Column(Text, nullable=True)
    content_reference = Column(Text, nullable=True)
    integrity_hash = Column(String(128), nullable=True)
    timestamp = Column(String(64), nullable=True)

    task = relationship("TaskRecord", back_populates="evidence")


class ApprovalRecordDB(Base):
    __tablename__ = "approvals"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    step_id = Column(String(64), nullable=True)
    requested_action = Column(Text, nullable=True)
    risk_level = Column(String(64), nullable=True)
    status = Column(String(64), nullable=True)
    user_decision = Column(String(64), nullable=True)
    timestamp = Column(String(64), nullable=True)

    task = relationship("TaskRecord", back_populates="approvals")


class MemoryRecordDB(Base):
    __tablename__ = "memories"

    id = Column(String(64), primary_key=True)
    memory_type = Column(String(64), nullable=True, index=True)
    content = Column(Text, nullable=True)
    source_task_id = Column(String(64), nullable=True, index=True)
    confidence = Column(Float, default=1.0, nullable=False)
    sensitivity = Column(String(64), default="normal", nullable=False)
    created_at = Column(String(64), nullable=True, index=True)
    updated_at = Column(String(64), nullable=True)
    summary = Column(Text, nullable=True)
    provenance_type = Column(String(64), default="inferred", nullable=False)
    source_url = Column(Text, nullable=True)
    domain = Column(String(256), nullable=True, index=True)
    verified = Column(Integer, default=0, nullable=False)
    freshness_ttl_hours = Column(Integer, nullable=True)
    expires_at = Column(String(64), nullable=True, index=True)
    embedding_json = Column(Text, nullable=True)
    embedding_model = Column(String(128), nullable=True)
    metadata_json = Column(Text, nullable=True)
    importance_score = Column(Float, default=0.5, nullable=True)
    access_count = Column(Integer, default=0, nullable=True)
    last_accessed_at = Column(String(64), nullable=True)

    __table_args__ = (
        Index("idx_memories_domain_type", "domain", "memory_type"),
    )


class AutomationRecordDB(Base):
    __tablename__ = "automations"

    id = Column(String(64), primary_key=True)
    name = Column(String(256), nullable=False)
    trigger_config = Column(Text, nullable=False)
    task_instruction = Column(Text, nullable=False)
    permission_config = Column(Text, nullable=True)
    enabled = Column(Integer, default=1, nullable=False)
    next_run_at = Column(String(64), nullable=True, index=True)
    last_run_at = Column(String(64), nullable=True)
    condition_config = Column(Text, nullable=True)
    target_url = Column(String(512), nullable=True)
    run_count = Column(Integer, default=0, nullable=False)
    max_runs = Column(Integer, nullable=True)
    cooldown_seconds = Column(Integer, default=60, nullable=False)
    last_status = Column(String(64), nullable=True)
    last_task_id = Column(String(64), nullable=True)
    created_at = Column(String(64), nullable=True)
    owner_id = Column(String(64), default="local_user", nullable=False, index=True)
    timezone = Column(String(64), default="UTC", nullable=False)
    missed_policy = Column(String(64), default="catch_up_once", nullable=False)
    lease_owner = Column(String(128), nullable=True)
    lease_expires_at = Column(String(64), nullable=True)
    last_slot_key = Column(String(128), nullable=True)


class AuditEventRecordDB(Base):
    __tablename__ = "audit_events"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=True, index=True)
    event_type = Column(String(128), nullable=False, index=True)
    actor = Column(String(128), nullable=False)
    details = Column(Text, nullable=True)
    timestamp = Column(String(64), nullable=False, index=True)


class ResearchSourceDB(Base):
    __tablename__ = "research_sources"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=False, index=True)
    url = Column(Text, nullable=False)
    title = Column(Text, nullable=False)
    domain = Column(String(256), nullable=True, index=True)
    status = Column(String(64), nullable=False)
    error_message = Column(Text, nullable=True)
    raw_excerpt = Column(Text, nullable=True)
    content_hash = Column(String(128), nullable=True)
    retrieved_at = Column(String(64), nullable=False)


class ResearchClaimDB(Base):
    __tablename__ = "research_claims"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=False, index=True)
    claim_text = Column(Text, nullable=False)
    topic_key = Column(String(256), nullable=True)
    support_type = Column(String(64), nullable=False)
    verification_status = Column(String(64), nullable=False)
    supporting_source_ids_json = Column(Text, nullable=False)
    contradicting_source_ids_json = Column(Text, nullable=False)
    excerpts_json = Column(Text, nullable=False)
    verification_note = Column(Text, nullable=True)
    created_at = Column(String(64), nullable=False)


class ResearchReportDB(Base):
    __tablename__ = "research_reports"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=False, index=True)
    research_question = Column(Text, nullable=False)
    search_queries_json = Column(Text, nullable=False)
    contradictions_json = Column(Text, nullable=False)
    limitations_json = Column(Text, nullable=False)
    summary_markdown = Column(Text, nullable=False)
    metrics_json = Column(Text, nullable=False)
    generated_at = Column(String(64), nullable=False)


class AutomationRunDB(Base):
    __tablename__ = "automation_runs"

    id = Column(String(64), primary_key=True)
    automation_id = Column(String(64), nullable=False, index=True)
    task_id = Column(String(64), nullable=True, index=True)
    trigger_reason = Column(String(256), nullable=False)
    condition_matched = Column(Integer, default=1, nullable=False)
    status = Column(String(64), nullable=False)
    summary = Column(Text, nullable=True)
    started_at = Column(String(64), nullable=False)
    completed_at = Column(String(64), nullable=True)
    execution_key = Column(String(128), nullable=True)


class NotificationDB(Base):
    __tablename__ = "notifications"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=True, index=True)
    automation_id = Column(String(64), nullable=True, index=True)
    level = Column(String(32), default="info", nullable=False)
    title = Column(String(256), nullable=False)
    message = Column(Text, nullable=False)
    read = Column(Integer, default=0, nullable=False)
    created_at = Column(String(64), nullable=False)


class SystemControlDB(Base):
    __tablename__ = "system_control"

    key = Column(String(128), primary_key=True)
    value = Column(Text, nullable=False)
    updated_at = Column(String(64), nullable=False)


class ToolExecutionDB(Base):
    __tablename__ = "tool_executions"

    id = Column(String(64), primary_key=True)
    execution_id = Column(String(64), unique=True, nullable=False, index=True)
    task_id = Column(String(64), nullable=True, index=True)
    tool_name = Column(String(128), nullable=False, index=True)
    specialist = Column(String(128), nullable=False, index=True)
    parameters_json = Column(Text, nullable=True)
    success = Column(Boolean, nullable=False)
    latency_ms = Column(Float, nullable=False)
    error = Column(Text, nullable=True)
    started_at = Column(String(64), nullable=False)
    completed_at = Column(String(64), nullable=False)
    celery_task_id = Column(String(128), nullable=True, index=True)
    worker_id = Column(String(128), nullable=True)
    mcp_server = Column(String(128), nullable=True, index=True)
    retry_count = Column(Integer, default=0, nullable=True)
    status = Column(String(32), default="SUCCESS", nullable=True)


import enum


class ExecutionState(str, enum.Enum):
    PREPARED = "PREPARED"
    IN_PROGRESS = "IN_PROGRESS"
    SUCCESS = "SUCCESS"
    FAILED_CONFIRMED = "FAILED_CONFIRMED"
    UNKNOWN_EXTERNAL_STATE = "UNKNOWN_EXTERNAL_STATE"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    RECONCILED = "RECONCILED"
    CANCELLED = "CANCELLED"


class InvalidStateTransitionError(ValueError):
    """Raised when an illegal execution journal state machine transition is attempted."""
    pass


VALID_STATE_TRANSITIONS: Dict[ExecutionState, Set[ExecutionState]] = {
    ExecutionState.PREPARED: {
        ExecutionState.IN_PROGRESS,
        ExecutionState.CANCELLED,
        ExecutionState.FAILED_CONFIRMED,
    },
    ExecutionState.IN_PROGRESS: {
        ExecutionState.SUCCESS,
        ExecutionState.FAILED_CONFIRMED,
        ExecutionState.UNKNOWN_EXTERNAL_STATE,
        ExecutionState.CANCELLED,
    },
    ExecutionState.UNKNOWN_EXTERNAL_STATE: {
        ExecutionState.IN_PROGRESS,  # Allowed for token-based downstream reconciliation
        ExecutionState.RECONCILIATION_REQUIRED,
        ExecutionState.RECONCILED,
        ExecutionState.FAILED_CONFIRMED,
        ExecutionState.CANCELLED,
    },
    ExecutionState.RECONCILIATION_REQUIRED: {
        ExecutionState.RECONCILED,
        ExecutionState.CANCELLED,
        ExecutionState.PREPARED,  # Explicit human approval to retry
        ExecutionState.FAILED_CONFIRMED,
    },
    ExecutionState.SUCCESS: set(),  # Terminal state
    ExecutionState.RECONCILED: set(),  # Terminal state
    ExecutionState.CANCELLED: set(),  # Terminal state
    ExecutionState.FAILED_CONFIRMED: {
        ExecutionState.PREPARED,  # Explicit human approval to retry
    },
}


def validate_state_transition(current: ExecutionState, target: ExecutionState) -> None:
    """Enforces strict execution state transition rules."""
    if current == target:
        return
    allowed = VALID_STATE_TRANSITIONS.get(current, set())
    if target not in allowed:
        raise InvalidStateTransitionError(
            f"Invalid execution state transition from '{current.value}' to '{target.value}'. "
            f"Allowed transitions: {[s.value for s in allowed]}"
        )


class ExecutionJournalDB(Base):
    """
    Durable PostgreSQL Execution Journal providing authoritative state tracking,
    two-phase execution intent registration, and redelivery ambiguity protection.
    """
    __tablename__ = "execution_journal"

    id = Column(String(64), primary_key=True)
    logical_execution_id = Column(String(128), unique=True, nullable=False, index=True)
    trace_id = Column(String(32), nullable=True, index=True)
    parent_span_id = Column(String(16), nullable=True, index=True)
    task_id = Column(String(64), nullable=False, index=True)
    subtask_id = Column(String(64), nullable=True, index=True)
    celery_task_id = Column(String(128), nullable=True, index=True)
    user_id = Column(String(64), default="local_user", nullable=False, index=True)
    tool_name = Column(String(128), nullable=False, index=True)
    specialist = Column(String(128), default="general", nullable=False)
    parameters_json = Column(Text, nullable=True)
    idempotency_token = Column(String(128), nullable=True, index=True)
    supports_token = Column(Boolean, default=False, nullable=False)
    supports_status_check = Column(Boolean, default=False, nullable=False)
    status = Column(String(32), default=ExecutionState.PREPARED.value, nullable=False, index=True)
    attempt_number = Column(Integer, default=1, nullable=False)
    worker_id = Column(String(128), nullable=True)
    result_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    reconciliation_notes = Column(Text, nullable=True)
    created_at = Column(String(64), nullable=False)
    updated_at = Column(String(64), nullable=False)
    started_at = Column(String(64), nullable=True)
    completed_at = Column(String(64), nullable=True)


class ExecutionSpanDB(Base):
    """
    Durable execution span table storing OpenTelemetry-compliant execution traces
    across local and distributed worker executions.
    """
    __tablename__ = "execution_spans"

    span_id = Column(String(16), primary_key=True)
    trace_id = Column(String(32), nullable=False, index=True)
    parent_span_id = Column(String(16), nullable=True, index=True)
    logical_execution_id = Column(String(128), nullable=True, index=True)
    task_id = Column(String(64), nullable=False, index=True)
    user_id = Column(String(64), default="local_user", nullable=False, index=True)
    component_name = Column(String(64), nullable=False, index=True)
    operation_name = Column(String(128), nullable=False)
    status = Column(String(32), nullable=False)
    start_time = Column(UTCDateTime, nullable=False)
    end_time = Column(UTCDateTime, nullable=False)
    duration_ms = Column(Float, nullable=False)
    attempt_number = Column(Integer, default=1, nullable=False)
    error_category = Column(String(64), nullable=True)
    error_details = Column(Text, nullable=True)
    attributes = Column(JSON().with_variant(JSONB, "postgresql"), nullable=True)
    created_at = Column(UTCDateTime, default=lambda: datetime.now(timezone.utc), nullable=False, index=True)

    __table_args__ = (
        Index("idx_spans_trace_chronological", "trace_id", "start_time", "attempt_number", "span_id"),
        Index("idx_spans_task_created", "task_id", "created_at"),
        Index("idx_spans_user_start_time", "user_id", "start_time"),
        # Composite indexes for MetricsService queries
        Index("idx_spans_user_component_time", "user_id", "component_name", "start_time"),
        Index("idx_spans_user_operation_time", "user_id", "operation_name", "start_time"),
        Index("idx_spans_user_status_time", "user_id", "status", "start_time"),
    )


class TaskCheckpointDB(Base):
    """
    Durable task execution checkpoint for worker crash recovery and pause/resume.
    Stores complete execution state to enable mid-task resumption.
    """
    __tablename__ = "task_checkpoints"

    id = Column(String(64), primary_key=True)
    task_id = Column(String(64), nullable=False, index=True)
    user_id = Column(String(64), nullable=False, index=True)
    step_sequence = Column(Integer, default=0, nullable=False)
    action_count = Column(Integer, default=0, nullable=False)
    plan_version = Column(Integer, default=1, nullable=False)
    current_url = Column(Text, nullable=True)
    current_title = Column(Text, nullable=True)
    history_json = Column(Text, nullable=True)  # Serialized action history
    evidence_json = Column(Text, nullable=True)  # Serialized captured evidence
    understanding_json = Column(Text, nullable=True)  # Serialized TaskUnderstanding
    plan_json = Column(Text, nullable=True)  # Serialized TaskPlan
    metrics_json = Column(Text, nullable=True)  # Serialized metrics
    phoenix_state_json = Column(Text, nullable=True)  # Serialized Phoenix healing state
    step_seq = Column(Integer, default=0, nullable=False)
    duplicate_counter = Column(Integer, default=0, nullable=False)
    last_action_signature = Column(Text, nullable=True)
    goal_recovery_attempts = Column(Integer, default=0, nullable=False)
    is_paused = Column(Boolean, default=False, nullable=False)
    is_cancelled = Column(Boolean, default=False, nullable=False)
    approval_decision = Column(String(32), nullable=True)
    clarification_response = Column(Text, nullable=True)
    plan_confirmed = Column(Boolean, default=False, nullable=False)
    require_plan_confirmation = Column(Boolean, default=False, nullable=False)
    retrieved_memory_notes_json = Column(Text, nullable=True)
    created_at = Column(String(64), nullable=False)
    updated_at = Column(String(64), nullable=False)

    __table_args__ = (
        Index("idx_checkpoints_task_user", "task_id", "user_id"),
        Index("idx_checkpoints_task_updated", "task_id", "updated_at"),
    )


class DemoSignupDB(Base):
    """Demo signup waitlist records."""
    __tablename__ = "demo_signups"

    id = Column(String(64), primary_key=True)
    name = Column(String(256), nullable=False)
    email = Column(String(256), nullable=False, unique=True, index=True)
    company = Column(String(256), nullable=True)
    use_case = Column(String(128), nullable=False)
    message = Column(Text, nullable=True)
    status = Column(String(32), default="pending", nullable=False)  # pending, contacted, converted
    created_at = Column(String(64), default=_utc_now_iso, nullable=False, index=True)
    updated_at = Column(String(64), default=_utc_now_iso, nullable=False)

    def __init__(self, **kwargs):
        # Ensure status has a default value
        if "status" not in kwargs:
            kwargs["status"] = "pending"
        # Ensure created_at and updated_at are set (SQLAlchemy default only applies on DB insert)
        if "created_at" not in kwargs:
            kwargs["created_at"] = _utc_now_iso()
        if "updated_at" not in kwargs:
            kwargs["updated_at"] = _utc_now_iso()
        super().__init__(**kwargs)
