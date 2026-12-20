"""
Extraction schemas for structured data extraction from web sources.
Defines interfaces for schema inference, field extraction, and result validation.
"""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class SourceType(str, Enum):
    """Types of source content structures that can be extracted."""
    TABLE = "table"
    LIST = "list"
    KEY_VALUE = "key_value"
    FREE_TEXT = "free_text"
    MIXED = "mixed"


class MissingValuePolicy(str, Enum):
    """Policy for handling missing values in extraction and output."""
    OMIT = "omit"              # Skip missing fields entirely
    NULL = "null"              # Include as explicit null
    PLACEHOLDER = "placeholder"  # Include with placeholder value
    EXPLICIT_MISSING = "explicit_missing"  # Include with NOT_FOUND marker and tracking


class ExtractedFieldDef(BaseModel):
    """Definition of an expected field for extraction."""
    name: str = Field(..., description="Field name/identifier")
    description: Optional[str] = Field(None, description="Human-readable description of the field")
    expected_type: str = Field("string", description="Expected data type: string, number, boolean, date, array, object")
    required: bool = Field(False, description="Whether this field is required for valid extraction")
    xpath_hint: Optional[str] = Field(None, description="Optional XPath/CSS hint for locating this field")
    pattern_hint: Optional[str] = Field(None, description="Optional regex pattern for value validation")
    source_type: SourceType = Field(SourceType.FREE_TEXT, description="Expected source structure type")


class ExtractedField(BaseModel):
    """A single extracted field with value, confidence, and source tracking."""
    name: str = Field(..., description="Field name")
    value: Any = Field(None, description="Extracted value (null if missing)")
    confidence: float = Field(0.0, ge=0.0, le=1.0, description="Extraction confidence [0, 1]")
    source_span: Optional[str] = Field(None, description="Source text span or location reference")
    is_missing: bool = Field(False, description="True if field was expected but not found")
    source_type: SourceType = Field(SourceType.FREE_TEXT, description="Type of source this was extracted from")
    extraction_method: str = Field("llm", description="Method used: llm, regex, xpath, heuristic")
    extracted_at: str = Field(default_factory=_utc_now_iso)


class ExtractionSchema(BaseModel):
    """Schema defining expected fields for extraction from a source."""
    fields: List[ExtractedFieldDef] = Field(default_factory=list)
    source_type: SourceType = Field(SourceType.FREE_TEXT, description="Primary source structure type")
    confidence: float = Field(0.0, ge=0.0, le=1.0, description="Overall schema inference confidence")
    inferred_at: str = Field(default_factory=_utc_now_iso)
    domain_pattern: Optional[str] = Field(None, description="Domain/path pattern for schema caching")
    source_url: Optional[str] = Field(None, description="Source URL this schema was inferred for")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Additional schema metadata")


class ExtractionResult(BaseModel):
    """Result of structured extraction from a source."""
    fields: List[ExtractedField] = Field(default_factory=list)
    raw_text: str = Field("", description="Raw text content of the source")
    source_url: str = Field("", description="Source URL")
    schema_used: ExtractionSchema = Field(default_factory=ExtractionSchema)
    missing_fields: List[str] = Field(default_factory=list, description="Names of expected fields not found")
    extraction_confidence: float = Field(0.0, ge=0.0, le=1.0, description="Overall extraction confidence")
    extracted_at: str = Field(default_factory=_utc_now_iso)
    extraction_duration_ms: Optional[float] = Field(None, description="Extraction time in milliseconds")
    warnings: List[str] = Field(default_factory=list, description="Extraction warnings")


class TableData(BaseModel):
    """Structured table extraction result."""
    headers: List[str] = Field(default_factory=list)
    rows: List[List[Any]] = Field(default_factory=list)
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    source_span: Optional[str] = None
    source_url: str = ""


class ListData(BaseModel):
    """Structured list extraction result."""
    items: List[Dict[str, Any]] = Field(default_factory=list)
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    source_span: Optional[str] = None
    source_url: str = ""


class KeyValueData(BaseModel):
    """Structured key-value pair extraction result."""
    pairs: Dict[str, Any] = Field(default_factory=dict)
    confidence: float = Field(0.0, ge=0.0, le=1.0)
    source_span: Optional[str] = None
    source_url: str = ""


class SchemaInferenceRequest(BaseModel):
    """Request for schema inference from source content."""
    source_text: str = Field(..., description="Source text content to analyze")
    source_url: Optional[str] = Field(None, description="Source URL for context")
    question: str = Field("", description="Research question guiding extraction")
    max_fields: int = Field(20, description="Maximum fields to infer")


class SchemaInferenceResponse(BaseModel):
    """Response from schema inference."""
    schema: ExtractionSchema
    reasoning: str = Field("", description="LLM reasoning for inferred schema")
    alternative_schemas: List[ExtractionSchema] = Field(default_factory=list)
