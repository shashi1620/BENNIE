from typing import Optional, List, Dict, Any
from pydantic import BaseModel, Field

class DOMElement(BaseModel):
    id: int
    tag: str
    role: Optional[str] = None
    name: Optional[str] = None
    text: Optional[str] = None
    value: Optional[str] = None
    placeholder: Optional[str] = None
    href: Optional[str] = None
    is_interactive: bool = True
    selector: Optional[str] = None
    bbox: Optional[Dict[str, float]] = None

class BrowserObservation(BaseModel):
    task_id: str
    step_id: Optional[str] = None
    url: str
    title: str
    interactive_elements: List[DOMElement] = Field(default_factory=list)
    text_summary: str = ""
    dom_summary: str = ""
    screenshot_path: Optional[str] = None
    timestamp: str

