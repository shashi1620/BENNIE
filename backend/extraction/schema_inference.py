"""
Generic schema inference for unfamiliar sources.
Uses LLM to analyze page structure and propose field definitions.
Supports table detection, list extraction, key-value pair extraction.
Caches inferred schemas by domain/path pattern for reuse.
"""

import hashlib
import json
import logging
import re
from typing import Any, Dict, List, Optional, Tuple

from backend.core.config import settings
from backend.extraction.schemas import (
    ExtractionSchema,
    ExtractedFieldDef,
    SchemaInferenceRequest,
    SchemaInferenceResponse,
    SourceType,
)
from backend.models.router import ModelRouter

logger = logging.getLogger(__name__)


# In-memory schema cache (can be replaced with Redis in production)
_schema_cache: Dict[str, ExtractionSchema] = {}


def _cache_key(source_url: str, question: str) -> str:
    """Generate cache key from URL and question."""
    # Use domain + path pattern + question hash
    from urllib.parse import urlparse
    parsed = urlparse(source_url) if source_url else None
    domain_path = f"{parsed.netloc}{parsed.path}" if parsed else "unknown"
    question_hash = hashlib.md5(question.encode()).hexdigest()[:8]
    return f"{domain_path}:{question_hash}"


def _get_cached_schema(cache_key: str) -> Optional[ExtractionSchema]:
    """Retrieve cached schema if available."""
    return _schema_cache.get(cache_key)


def _cache_schema(cache_key: str, schema: ExtractionSchema) -> None:
    """Cache schema for reuse."""
    _schema_cache[cache_key] = schema


def _detect_source_type(html: str) -> SourceType:
    """Heuristically detect the primary source type from HTML."""
    html_lower = html.lower()

    # Check for table structures
    table_indicators = ["<table", "<thead", "<tbody", "<tr>", "<td>", "<th>"]
    table_score = sum(html_lower.count(ind) for ind in table_indicators)

    # Check for list structures
    list_indicators = ["<ul>", "<ol>", "<li>", "<dl>", "<dt>", "<dd>"]
    list_score = sum(html_lower.count(ind) for ind in list_indicators)

    # Check for key-value structures (definition lists, dl/dt/dd, or common patterns)
    kv_indicators = ["<dl>", "<dt>", "<dd>", "class=\"key", "class=\"value", "data-key", "data-value"]
    kv_score = sum(html_lower.count(ind) for ind in kv_indicators)

    # Check for structured data attributes
    structured_indicators = ["itemprop", "itemscope", "itemtype", "property=", "typeof="]
    structured_score = sum(html_lower.count(ind) for ind in structured_indicators)

    scores = {
        SourceType.TABLE: table_score + structured_score * 0.5,
        SourceType.LIST: list_score,
        SourceType.KEY_VALUE: kv_score + structured_score * 0.5,
        SourceType.FREE_TEXT: 1,  # baseline
    }

    # If multiple high scores, it's mixed
    high_scores = [k for k, v in scores.items() if v > 5]
    if len(high_scores) > 1:
        return SourceType.MIXED

    return max(scores, key=scores.get)


async def _llm_infer_schema(request: SchemaInferenceRequest) -> SchemaInferenceResponse:
    """Use LLM to infer extraction schema from source text."""
    router = ModelRouter()

    system_prompt = """You are a schema inference engine for web data extraction.
Analyze the provided HTML/text content and the research question, then propose a structured extraction schema.

OUTPUT FORMAT (JSON only):
{
  "schema": {
    "fields": [
      {"name": "field_name", "description": "what this field represents", "expected_type": "string|number|boolean|date|array|object", "required": false, "xpath_hint": "optional CSS/XPath", "pattern_hint": "optional regex", "source_type": "table|list|key_value|free_text|mixed"}
    ],
    "source_type": "table|list|key_value|free_text|mixed",
    "confidence": 0.85
  },
  "reasoning": "explanation of how you derived the schema",
  "alternative_schemas": []
}

RULES:
1. Focus on fields relevant to the research question
2. Detect tables: look for <table>, <thead>, <tbody>, <tr>, <td>, <th> structures
3. Detect lists: look for <ul>, <ol>, <li>, repeated similar structures
4. Detect key-value: look for <dl>/<dt>/<dd>, label/value pairs, definition lists
5. For free text, identify key entities, numbers, dates, names
6. Set required=true only for fields critical to answering the question
7. Provide xpath_hint for structured sources (table rows, list items, etc.)
8. Confidence should reflect how clear the structure is
9. Return at most 20 fields
10. Include source_type for each field matching the overall structure"""

    user_prompt = f"""Research Question: {request.question or "Extract all structured data"}

Source URL: {request.source_url or "unknown"}

Source Content (truncated):
{request.source_text[:12000]}

Infer an extraction schema with up to {request.max_fields} fields."""

    try:
        response = await router.chat(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=0.1,
            max_tokens=2000,
        )

        content = response.get("content", "").strip()
        # Clean markdown if present
        content = re.sub(r"^```(?:json)?\s*", "", content)
        content = re.sub(r"\s*```$", "", content).strip()

        parsed = json.loads(content)

        # Build ExtractionSchema from parsed response
        fields = [
            ExtractedFieldDef(**f) for f in parsed.get("schema", {}).get("fields", [])
        ]

        schema = ExtractionSchema(
            fields=fields,
            source_type=SourceType(parsed.get("schema", {}).get("source_type", "free_text")),
            confidence=parsed.get("schema", {}).get("confidence", 0.7),
            domain_pattern=request.source_url,
            source_url=request.source_url,
        )

        alternatives = []
        for alt in parsed.get("alternative_schemas", []):
            alt_fields = [ExtractedFieldDef(**f) for f in alt.get("fields", [])]
            alternatives.append(ExtractionSchema(
                fields=alt_fields,
                source_type=SourceType(alt.get("source_type", "free_text")),
                confidence=alt.get("confidence", 0.5),
            ))

        return SchemaInferenceResponse(
            schema=schema,
            reasoning=parsed.get("reasoning", ""),
            alternative_schemas=alternatives,
        )

    except Exception as e:
        logger.warning(f"LLM schema inference failed: {e}")
        # Fallback to heuristic schema
        return _heuristic_schema_inference(request)


def _heuristic_schema_inference(request: SchemaInferenceRequest) -> SchemaInferenceResponse:
    """Fallback heuristic schema inference when LLM unavailable."""
    source_type = _detect_source_type(request.source_text)
    fields = []

    # Extract potential field names from question
    question_tokens = set(re.findall(r'\b[a-zA-Z]{3,}\b', request.question.lower()))

    # Common field patterns based on source type
    if source_type == SourceType.TABLE:
        # Try to detect table headers from HTML
        headers = _extract_table_headers(request.source_text)
        for h in headers[:request.max_fields]:
            fields.append(ExtractedFieldDef(
                name=h.lower().replace(" ", "_"),
                description=f"Table column: {h}",
                expected_type="string",
                required=False,
                xpath_hint="//table//td",
                source_type=SourceType.TABLE,
            ))

    elif source_type == SourceType.LIST:
        # Generic list item fields
        for token in list(question_tokens)[:request.max_fields]:
            fields.append(ExtractedFieldDef(
                name=token,
                description=f"List item attribute: {token}",
                expected_type="string",
                required=False,
                xpath_hint="//li",
                source_type=SourceType.LIST,
            ))

    elif source_type == SourceType.KEY_VALUE:
        # Try to detect key-value pairs
        pairs = _extract_kv_pairs(request.source_text)
        for k, v in list(pairs.items())[:request.max_fields]:
            fields.append(ExtractedFieldDef(
                name=k.lower().replace(" ", "_"),
                description=f"Key-value pair: {k}",
                expected_type=_guess_type(v),
                required=False,
                source_type=SourceType.KEY_VALUE,
            ))

    else:  # FREE_TEXT or MIXED
        # Extract entities/numbers from question as expected fields
        for token in list(question_tokens)[:request.max_fields]:
            fields.append(ExtractedFieldDef(
                name=token,
                description=f"Extracted from text: {token}",
                expected_type="string",
                required=False,
                source_type=SourceType.FREE_TEXT,
            ))

    # If no fields found, add generic ones
    if not fields:
        fields = [
            ExtractedFieldDef(name="title", description="Page title", expected_type="string", source_type=source_type),
            ExtractedFieldDef(name="content", description="Main content", expected_type="string", source_type=source_type),
        ]

    schema = ExtractionSchema(
        fields=fields[:request.max_fields],
        source_type=source_type,
        confidence=0.5,
        domain_pattern=request.source_url,
        source_url=request.source_url,
    )

    return SchemaInferenceResponse(
        schema=schema,
        reasoning="Heuristic fallback inference (LLM unavailable)",
        alternative_schemas=[],
    )


def _extract_table_headers(html: str) -> List[str]:
    """Extract table headers from HTML."""
    headers = []
    # Look for <th> tags
    th_matches = re.findall(r'<th[^>]*>(.*?)</th>', html, re.IGNORECASE | re.DOTALL)
    for match in th_matches:
        clean = re.sub(r'<[^>]+>', '', match).strip()
        if clean:
            headers.append(clean)
    # Also check first row of tbody if no thead
    if not headers:
        td_matches = re.findall(r'<td[^>]*>(.*?)</td>', html, re.IGNORECASE | re.DOTALL)
        for match in td_matches[:10]:
            clean = re.sub(r'<[^>]+>', '', match).strip()
            if clean:
                headers.append(clean)
    return headers


def _extract_kv_pairs(text: str) -> Dict[str, str]:
    """Extract key-value pairs from text."""
    pairs = {}
    # Pattern: "Key: Value" or "Key = Value" or similar
    kv_patterns = [
        r'(?:^|\n)\s*([A-Za-z][A-Za-z0-9\s\-]{1,40}?)\s*[:=]\s*([^\n]{1,200})',
        r'<dt[^>]*>(.*?)</dt>\s*<dd[^>]*>(.*?)</dd>',
        r'class=["\']key["\'][^>]*>(.*?)<[^>]*>.*?class=["\']value["\'][^>]*>(.*?)<',
    ]
    for pattern in kv_patterns:
        matches = re.findall(pattern, text, re.IGNORECASE | re.DOTALL)
        for k, v in matches:
            clean_k = re.sub(r'<[^>]+>', '', k).strip()
            clean_v = re.sub(r'<[^>]+>', '', v).strip()
            if clean_k and clean_v and len(clean_k) < 50:
                pairs[clean_k] = clean_v
    return pairs


def _guess_type(value: str) -> str:
    """Guess the data type from a string value."""
    value = value.strip()
    if re.match(r'^-?\d+(\.\d+)?$', value):
        return "number"
    if re.match(r'^(true|false|yes|no)$', value, re.IGNORECASE):
        return "boolean"
    if re.match(r'\d{4}-\d{2}-\d{2}', value):
        return "date"
    return "string"


async def infer_schema(
    source_text: str,
    source_url: Optional[str] = None,
    question: str = "",
    max_fields: int = 20,
    use_cache: bool = True,
) -> SchemaInferenceResponse:
    """
    Main entry point for schema inference.
    Uses cache if available, otherwise runs LLM/heuristic inference.
    """
    cache_key = _cache_key(source_url or "", question)

    if use_cache:
        cached = _get_cached_schema(cache_key)
        if cached:
            logger.info(f"Using cached schema for {cache_key}")
            return SchemaInferenceResponse(
                schema=cached,
                reasoning="Retrieved from cache",
                alternative_schemas=[],
            )

    request = SchemaInferenceRequest(
        source_text=source_text,
        source_url=source_url,
        question=question,
        max_fields=max_fields,
    )

    response = await _llm_infer_schema(request)

    if use_cache:
        _cache_schema(cache_key, response.schema)

    return response


def clear_schema_cache() -> None:
    """Clear the schema inference cache."""
    _schema_cache.clear()


def get_cache_stats() -> Dict[str, Any]:
    """Get cache statistics."""
    return {
        "size": len(_schema_cache),
        "keys": list(_schema_cache.keys()),
    }
