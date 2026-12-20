from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# Base schemas
class BaseToolInput(BaseModel):
    pass


class BaseToolOutput(BaseModel):
    success: bool
    error: Optional[str] = None
    data: Optional[Dict[str, Any]] = None


# Browser Tools Schemas
class BrowserNavigateInput(BaseToolInput):
    url: str = Field(..., description="Target URL to navigate to")
    session_id: Optional[str] = Field("default", description="Browser session ID")
    timeout_ms: Optional[int] = Field(30000, description="Navigation timeout in milliseconds")


class BrowserNavigateOutput(BaseToolOutput):
    current_url: str = ""
    page_title: str = ""
    status_code: Optional[int] = None
    blocked: bool = False


class BrowserClickInput(BaseToolInput):
    session_id: Optional[str] = Field("default", description="Browser session ID")
    selector: Optional[str] = Field(None, description="CSS or text selector to click")
    element_id: Optional[int] = Field(None, description="DOM element index (@id) to click")
    coordinates: Optional[Dict[str, float]] = Field(None, description="Optional visual (x, y) coordinates")


class BrowserClickOutput(BaseToolOutput):
    clicked_selector: Optional[str] = None
    new_url: Optional[str] = None
    url_changed: bool = False


class BrowserTypeInput(BaseToolInput):
    session_id: Optional[str] = Field("default", description="Browser session ID")
    text: str = Field(..., description="Text content to type into focused or targeted element")
    selector: Optional[str] = Field(None, description="CSS selector for target element")
    element_id: Optional[int] = Field(None, description="DOM element index to target")
    press_enter: bool = Field(False, description="Whether to press Enter after typing")
    clear_first: bool = Field(True, description="Whether to clear input before typing")


class BrowserTypeOutput(BaseToolOutput):
    typed_length: int = 0
    target_selector: Optional[str] = None


class BrowserExtractInput(BaseToolInput):
    session_id: Optional[str] = Field("default", description="Browser session ID")
    selector: Optional[str] = Field(None, description="Optional selector to extract text from, defaults to body")
    max_length: int = Field(8000, description="Maximum character length to return")


class BrowserExtractOutput(BaseToolOutput):
    extracted_text: str = ""
    character_count: int = 0
    current_url: str = ""
    page_title: str = ""


class BrowserScreenshotInput(BaseToolInput):
    session_id: Optional[str] = Field("default", description="Browser session ID")
    filename: Optional[str] = Field(None, description="Custom filename for screenshot")


class BrowserScreenshotOutput(BaseToolOutput):
    screenshot_path: str = ""
    relative_path: str = ""


# Research / Web Search Tool Schemas
class WebSearchInput(BaseToolInput):
    query: str = Field(..., description="Clean search query")
    desired_count: int = Field(3, description="Number of distinct sources to discover")
    session_id: Optional[str] = Field("default", description="Browser session ID for headless search")


class WebSearchOutput(BaseToolOutput):
    query: str = ""
    provider_used: str = ""
    discovered_urls: List[str] = Field(default_factory=list)
    distinct_count: int = 0
    blocked: bool = False
    suggestion: Optional[str] = None


# Logging and Metadata Schemas
class ToolMetadata(BaseModel):
    name: str
    description: str
    input_schema: str
    output_schema: str
    authorized_specialists: List[str]
    timeout_seconds: float
    rate_limit_per_minute: int
    supports_idempotency_token: bool = False
    supports_status_check: bool = False


class ToolExecutionLog(BaseModel):
    execution_id: str
    tool_name: str
    invoking_specialist: str
    parameters: Dict[str, Any]
    success: bool
    latency_ms: float
    error: Optional[str] = None
    started_at: str
    completed_at: str

