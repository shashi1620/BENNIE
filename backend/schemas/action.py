from typing import Optional, Dict, Any
from pydantic import BaseModel, Field
from backend.schemas.enums import ActionType, RiskLevel

class ActionTarget(BaseModel):
    element_id: Optional[int] = Field(None, description="Indexed element id from DOM observation (@id)")
    role: Optional[str] = Field(None, description="Accessible role, e.g. button, link, input")
    name: Optional[str] = Field(None, description="Accessible name or label")
    text: Optional[str] = Field(None, description="Exact or partial text content")
    selector: Optional[str] = Field(None, description="CSS or XPath locator fallback")
    coordinates: Optional[Dict[str, float]] = Field(None, description="Visual x, y coordinates if visual grounding used")

class BrowserAction(BaseModel):
    task_id: str
    step_id: str
    action: ActionType
    target: Optional[ActionTarget] = None
    parameters: Dict[str, Any] = Field(default_factory=dict)
    reason: str = Field(..., description="Justification for why this action is being taken")
    expected_result: str = Field(..., description="Observable state change expected after this action")
    risk_level: RiskLevel = RiskLevel.LOW
    requires_approval: bool = False

