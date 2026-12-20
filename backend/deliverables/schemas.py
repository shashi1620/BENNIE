"""
Deliverable schemas for multi-format output generation.
Defines output formats, deliverable specifications, and rendered deliverable models.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class OutputFormat(str, Enum):
    """Supported output formats for deliverables."""
    CSV = "csv"
    JSON = "json"
    MARKDOWN = "markdown"
    PDF = "pdf"
    HTML = "html"
    EXCEL = "excel"


class MissingValuePolicy(str, Enum):
    """Policy for handling missing values in outputs."""
    OMIT = "omit"                    # Skip missing fields entirely
    NULL = "null"                    # Include as explicit null/None
    PLACEHOLDER = "placeholder"      # Include with placeholder like "N/A"
    EXPLICIT_MISSING = "explicit_missing"  # Include with NOT_FOUND marker and tracking


class DeliverableSpec(BaseModel):
    """Specification for a deliverable to be generated."""
    format: OutputFormat = Field(..., description="Output format")
    schema: Optional[Any] = Field(None, description="Optional ExtractionSchema for structured output")
    missing_value_policy: MissingValuePolicy = Field(
        MissingValuePolicy.EXPLICIT_MISSING,
        description="How to handle missing values in output"
    )
    include_citations: bool = Field(True, description="Include source citations")
    include_contradictions: bool = Field(True, description="Include contradiction analysis")
    include_limitations: bool = Field(True, description="Include limitations section")
    custom_template: Optional[str] = Field(None, description="Custom template for rendering")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Additional metadata")


class ValidationResult(BaseModel):
    """Result of deliverable validation against schema."""
    is_valid: bool = Field(..., description="Whether output conforms to schema")
    errors: List[str] = Field(default_factory=list, description="Validation errors")
    warnings: List[str] = Field(default_factory=list, description="Validation warnings")
    missing_required_fields: List[str] = Field(default_factory=list, description="Required fields missing from output")
    extra_fields: List[str] = Field(default_factory=list, description="Fields in output not in schema")


class RenderedDeliverable(BaseModel):
    """A rendered deliverable with content and metadata."""
    content: str = Field(..., description="Rendered content (text for CSV/JSON/MD/HTML, base64 for PDF/Excel)")
    format: OutputFormat = Field(..., description="Output format")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Generation metadata")
    validation_results: Optional[ValidationResult] = Field(None, description="Schema validation results")
    generated_at: str = Field(default_factory=_utc_now_iso)
    source_report_id: Optional[str] = Field(None, description="Source ResearchReport ID")
    file_size_bytes: Optional[int] = Field(None, description="Size of rendered content")
    checksum: Optional[str] = Field(None, description="SHA256 checksum of content")


class DeliverableGenerator:
    """Interface for deliverable generation."""

    async def generate(self, report: Any, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate deliverable from research report."""
        raise NotImplementedError

    def validate_output(self, deliverable: RenderedDeliverable, expected_schema: Optional[Any] = None) -> ValidationResult:
        """Validate deliverable output against expected schema."""
        raise NotImplementedError

    def get_supported_formats(self) -> List[OutputFormat]:
        """Get list of supported output formats."""
        raise NotImplementedError


# CSV-specific schemas
class CSVRenderOptions(BaseModel):
    """Options for CSV rendering."""
    delimiter: str = Field(",", description="Field delimiter")
    include_header: bool = Field(True, description="Include header row")
    quote_char: str = Field('"', description="Quote character")
    escape_char: str = Field('\\', description="Escape character")
    missing_value: str = Field("NOT_FOUND", description="Value for missing fields")
    flatten_nested: bool = Field(True, description="Flatten nested objects with dot notation")


# JSON-specific schemas
class JSONRenderOptions(BaseModel):
    """Options for JSON rendering."""
    indent: int = Field(2, description="Indentation level")
    sort_keys: bool = Field(True, description="Sort keys alphabetically")
    ensure_ascii: bool = Field(False, description="Ensure ASCII output")
    missing_value: Any = Field(None, description="Value for missing fields (null or placeholder)")
    include_metadata: bool = Field(True, description="Include extraction metadata")


# Markdown-specific schemas
class MarkdownRenderOptions(BaseModel):
    """Options for Markdown rendering."""
    table_format: str = Field("pipe", description="Table format: pipe, grid, simple")
    include_toc: bool = Field(True, description="Include table of contents")
    citation_style: str = Field("numeric", description="Citation style: numeric, author-date")
    missing_value: str = Field("NOT_FOUND", description="Value for missing fields")


# PDF-specific schemas
class PDFRenderOptions(BaseModel):
    """Options for PDF rendering."""
    page_size: str = Field("A4", description="Page size")
    margin_top: str = Field("20mm", description="Top margin")
    margin_bottom: str = Field("20mm", description="Bottom margin")
    margin_left: str = Field("20mm", description="Left margin")
    margin_right: str = Field("20mm", description="Right margin")
    font_family: str = Field("DejaVu Sans", description="Font family")
    font_size: int = Field(10, description="Base font size")
    include_toc: bool = Field(True, description="Include table of contents")
    missing_value: str = Field("NOT_FOUND", description="Value for missing fields")


# HTML-specific schemas
class HTMLRenderOptions(BaseModel):
    """Options for HTML rendering."""
    theme: str = Field("light", description="Theme: light, dark, auto")
    include_css: bool = Field(True, description="Include embedded CSS")
    responsive: bool = Field(True, description="Responsive design")
    table_sortable: bool = Field(True, description="Make tables sortable")
    missing_value: str = Field("NOT_FOUND", description="Value for missing fields")


# Excel-specific schemas
class ExcelRenderOptions(BaseModel):
    """Options for Excel rendering."""
    sheet_name: str = Field("Research Data", description="Worksheet name")
    freeze_header: bool = Field(True, description="Freeze header row")
    auto_filter: bool = Field(True, description="Enable auto-filter")
    column_width: int = Field(20, description="Default column width")
    missing_value: str = Field("NOT_FOUND", description="Value for missing fields")
    header_format: Dict[str, Any] = Field(
        default_factory=lambda: {"bold": True, "bg_color": "#4472C4", "font_color": "#FFFFFF"},
        description="Header cell format"
    )


class RenderOptions(BaseModel):
    """Union of all render options."""
    csv: CSVRenderOptions = Field(default_factory=CSVRenderOptions)
    json: JSONRenderOptions = Field(default_factory=JSONRenderOptions)
    markdown: MarkdownRenderOptions = Field(default_factory=MarkdownRenderOptions)
    pdf: PDFRenderOptions = Field(default_factory=PDFRenderOptions)
    html: HTMLRenderOptions = Field(default_factory=HTMLRenderOptions)
    excel: ExcelRenderOptions = Field(default_factory=ExcelRenderOptions)
