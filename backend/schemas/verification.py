from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field
from backend.schemas.enums import VerificationStatus

class VerificationRequirement(BaseModel):
    description: str
    target_type: str = Field(..., description="url_change | element_present | text_present | value_match | custom")
    expected_value: Any
    actual_value: Optional[Any] = None

class VerificationResult(BaseModel):
    task_id: str
    step_id: str
    status: VerificationStatus
    evidence: str
    details: Dict[str, Any] = Field(default_factory=dict)
    timestamp: str

