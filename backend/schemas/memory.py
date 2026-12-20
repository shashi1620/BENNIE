from enum import Enum
from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

class MemoryCategory(str, Enum):
    USER_PREFERENCE = "user_preference"
    TASK_HISTORY = "task_history"
    PROCEDURAL_KNOWLEDGE = "procedural_knowledge"
    FAILURE_RECOVERY = "failure_recovery"
    WEBSITE_OBSERVATION = "website_observation"

class ProvenanceType(str, Enum):
    EXPLICIT_USER = "explicit_user"
    INFERRED = "inferred"
    VERIFIED_EXECUTION = "verified_execution"

class MemoryCreateRequest(BaseModel):
    category: MemoryCategory = MemoryCategory.USER_PREFERENCE
    content: str = Field(..., min_length=1)
    summary: Optional[str] = None
    provenance_type: ProvenanceType = ProvenanceType.EXPLICIT_USER
    source_task_id: Optional[str] = None
    source_url: Optional[str] = None
    domain: Optional[str] = None
    confidence: float = Field(1.0, ge=0.0, le=1.0)
    verified: bool = True
    freshness_ttl_hours: Optional[int] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

class MemoryRecord(BaseModel):
    id: str
    category: MemoryCategory
    content: str
    summary: Optional[str] = None
    source_task_id: Optional[str] = None
    provenance_type: ProvenanceType
    source_url: Optional[str] = None
    domain: Optional[str] = None
    confidence: float = 1.0
    sensitivity: str = "normal"
    verified: bool = False
    freshness_ttl_hours: Optional[int] = None
    expires_at: Optional[str] = None
    embedding_model: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)
    created_at: str
    updated_at: str
    is_stale: bool = False

class RetrievedMemory(BaseModel):
    memory: MemoryRecord
    score: float
    retrieval_method: str  # "semantic_embedding" | "lexical_fallback"
    selection_reason: str
    is_stale: bool = False

class MemoryRetrievalRequest(BaseModel):
    query: str
    categories: Optional[List[MemoryCategory]] = None
    domain: Optional[str] = None
    limit: int = Field(5, ge=1, le=50)
    include_stale: bool = False

class MemoryRetrievalResponse(BaseModel):
    query: str
    embedding_available: bool
    embedding_model: Optional[str] = None
    retrieval_method: str
    incompatible_vectors_skipped: int = 0
    results: List[RetrievedMemory] = Field(default_factory=list)

