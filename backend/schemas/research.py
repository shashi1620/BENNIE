from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


class ClaimStatus(str, Enum):
    VERIFIED = "VERIFIED"
    PARTIALLY_SUPPORTED = "PARTIALLY_SUPPORTED"
    CONTRADICTED = "CONTRADICTED"
    UNVERIFIED = "UNVERIFIED"


class EvidenceSupportType(str, Enum):
    DIRECT_EVIDENCE = "DIRECT_EVIDENCE"
    INFERENCE = "INFERENCE"
    UNSUPPORTED = "UNSUPPORTED"


class ResearchSourceStatus(str, Enum):
    RETRIEVED = "RETRIEVED"
    FAILED = "FAILED"
    BLOCKED = "BLOCKED"


class ResearchSource(BaseModel):
    id: str
    task_id: str
    url: str
    title: str
    domain: Optional[str] = None
    status: ResearchSourceStatus = ResearchSourceStatus.RETRIEVED
    error_message: Optional[str] = None
    raw_excerpt: Optional[str] = None
    content_hash: Optional[str] = None
    retrieved_at: str
    prompt_injection_flagged: bool = False
    is_outdated: bool = False
    outdated_reason: Optional[str] = None


class SourceExcerpt(BaseModel):
    source_id: str
    url: str
    title: str
    retrieved_at: str
    excerpt: str
    support_type: EvidenceSupportType = EvidenceSupportType.DIRECT_EVIDENCE


class ResearchClaim(BaseModel):
    id: str
    task_id: str
    claim_text: str
    topic_key: Optional[str] = None
    support_type: EvidenceSupportType = EvidenceSupportType.UNSUPPORTED
    verification_status: ClaimStatus = ClaimStatus.UNVERIFIED
    supporting_source_ids: List[str] = Field(default_factory=list)
    contradicting_source_ids: List[str] = Field(default_factory=list)
    excerpts: List[SourceExcerpt] = Field(default_factory=list)
    verification_note: Optional[str] = None
    created_at: str


class ContradictionRecord(BaseModel):
    topic_key: str
    description: str
    claim_a_text: str
    claim_b_text: str
    source_a_id: str
    source_a_url: str
    source_a_title: str
    source_b_id: str
    source_b_url: str
    source_b_title: str


class ResearchReport(BaseModel):
    id: str
    task_id: str
    research_question: str
    search_queries: List[str] = Field(default_factory=list)
    sources: List[ResearchSource] = Field(default_factory=list)
    claims: List[ResearchClaim] = Field(default_factory=list)
    contradictions: List[ContradictionRecord] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    summary_markdown: str
    metrics: Dict[str, Any] = Field(default_factory=dict)
    generated_at: str


class ResearchRequest(BaseModel):
    question: str = Field(..., min_length=3)
    urls: List[str] = Field(default_factory=list)
    max_sources: int = Field(5, ge=1, le=10)

