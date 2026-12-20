from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field
from typing_extensions import TypedDict


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SubtaskStatus(str, Enum):
    PENDING = "PENDING"
    READY = "READY"
    IN_PROGRESS = "IN_PROGRESS"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"
    REJECTED = "REJECTED"


class SubtaskRecord(BaseModel):
    id: str
    title: str = ""
    description: str
    assigned_specialist: str = "browser_specialist"
    inputs: Dict[str, Any] = Field(default_factory=dict)
    expected_output: str = ""
    dependencies: List[str] = Field(default_factory=list)
    status: SubtaskStatus = SubtaskStatus.PENDING
    output: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    retries: int = 0
    max_retries: int = 2
    created_at: str = Field(default_factory=_utc_now_iso)
    completed_at: Optional[str] = None


class ExecutionPlan(BaseModel):
    plan_id: str
    task_id: str
    goal: str
    subtasks: List[SubtaskRecord] = Field(default_factory=list)
    created_at: str = Field(default_factory=_utc_now_iso)


class ReviewResult(BaseModel):
    approved: bool
    quality_score: float = 1.0
    confidence: float = 1.0
    critique: str = ""
    correction_instructions: Optional[str] = None
    drift_detected: bool = False
    recovery_hint: Optional[str] = None
    subtask_id: Optional[str] = None


class AgentState(TypedDict, total=False):
    task_id: str
    instruction: str
    session_id: str
    plan: Optional[Dict[str, Any]]
    subtasks: Dict[str, Dict[str, Any]]
    ready_subtask_ids: List[str]
    completed_subtask_ids: List[str]
    failed_subtask_ids: List[str]
    current_executing_ids: List[str]
    working_memory: Dict[str, Any]
    latest_review: Optional[Dict[str, Any]]
    correction_instructions: Optional[str]
    retry_counts: Dict[str, int]
    max_retries: int
    status: str
    final_summary: Optional[str]
    errors: List[str]
    is_cancelled: bool
    step_count: int
    memory_ids_used: Optional[List[str]]
    stored_knowledge: Optional[Dict[str, Any]]

