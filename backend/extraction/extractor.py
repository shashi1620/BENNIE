"""
Extraction module with generic extraction logic.
Moves extraction from ResearchPipeline.inspect_source_sentences() to dedicated Extractor class.
Implements generic schema inference for unfamiliar source types using LLM-based attribute discovery.
Adds support for extracting structured data (tables, lists, key-value pairs) from any HTML source.
Implements missing value preservation (explicit null/undefined tracking).
Adds adaptive extraction strategies based on source type detection.
"""

import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Tuple

from backend.core.config import settings
from backend.extraction.schema_inference import infer_schema
from backend.extraction.schemas import (
    ExtractionResult,
    ExtractionSchema,
    ExtractedField,
    ExtractedFieldDef,
    KeyValueData,
    ListData,
    SchemaInferenceRequest,
    SourceType,
    TableData,
)
from backend.models.router import ModelRouter
from backend.research.search_providers import clean_research_query
from backend.schemas.research import ResearchSource

logger = logging.getLogger(__name__)


class Extractor:
    """
    Dedicated extraction engine for structured data from web sources.
    Supports multiple extraction strategies: LLM-based, heuristic, regex, XPath.
    Tracks missing values explicitly and provides confidence scoring.
    """

    def __init__(
        self,
        llm_model: Optional[str] = None,
        timeout_s: float = 30.0,
        emit_fn=None,
    ):
        self.llm_model = llm_model or getattr(settings, "extraction_llm_model", "qwen2.5:3b")
        self.timeout_s = timeout_s
        self.emit_fn = emit_fn
        self.router = ModelRouter()

    async def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.emit_fn:
            try:
                await self.emit_fn(event_type, payload)
            except Exception:
                pass

    async def extract(
        self,
        source: ResearchSource,
        schema: Optional[ExtractionSchema] = None,
        question: str = "",
    ) -> ExtractionResult:
        """
        Extract structured data from a research source using the provided or inferred schema.

        Args:
            source: ResearchSource with raw_excerpt content
            schema: Optional pre-defined extraction schema
            question: Research question to guide extraction

        Returns:
            ExtractionResult with fields, missing_fields tracking, and confidence
        """
        start_time = time.time()

        if not source.raw_excerpt:
            return ExtractionResult(
                fields=[],
                raw_text="",
                source_url=source.url,
                schema_used=schema or ExtractionSchema(),
                missing_fields=[],
                extraction_confidence=0.0,
                warnings=["Source has no raw excerpt content"],
            )

        # Infer schema if not provided
        if schema is None:
            await self._emit("extraction.schema_inference.started", {"source_url": source.url})
            inference_response = await infer_schema(
                source_text=source.raw_excerpt,
                source_url=source.url,
                question=question,
            )
            schema = inference_response.schema
            await self._emit("extraction.schema_inference.completed", {
                "source_url": source.url,
                "field_count": len(schema.fields),
                "confidence": schema.confidence,
            })

        # Extract fields based on source type
        await self._emit("extraction.started", {"source_url": source.url, "schema_fields": len(schema.fields)})

        fields = await self._extract_fields(source, schema, question)

        # Identify missing fields
        expected_field_names = {f.name for f in schema.fields if f.required}
        found_field_names = {f.name for f in fields if not f.is_missing}
        missing_fields = list(expected_field_names - found_field_names)

        # Mark missing required fields explicitly
        for field_def in schema.fields:
            if field_def.required and field_def.name not in found_field_names:
                fields.append(ExtractedField(
                    name=field_def.name,
                    value=None,
                    confidence=0.0,
                    source_span=None,
                    is_missing=True,
                    source_type=field_def.source_type,
                    extraction_method="schema_inference",
                ))

        # Calculate overall confidence
        if fields:
            valid_fields = [f for f in fields if not f.is_missing]
            extraction_confidence = sum(f.confidence for f in valid_fields) / len(valid_fields) if valid_fields else 0.0
        else:
            extraction_confidence = 0.0

        duration_ms = (time.time() - start_time) * 1000

        result = ExtractionResult(
            fields=fields,
            raw_text=source.raw_excerpt,
            source_url=source.url,
            schema_used=schema,
            missing_fields=missing_fields,
            extraction_confidence=extraction_confidence,
            extraction_duration_ms=duration_ms,
        )

        await self._emit("extraction.completed", {
            "source_url": source.url,
            "fields_extracted": len([f for f in fields if not f.is_missing]),
            "fields_missing": len(missing_fields),
            "confidence": extraction_confidence,
            "duration_ms": duration_ms,
        })

        return result

    async def _extract_fields(
        self,
        source: ResearchSource,
        schema: ExtractionSchema,
        question: str,
    ) -> List[ExtractedField]:
        """Extract fields using strategy appropriate for source type."""
        fields = []
        source_type = schema.source_type

        if source_type == SourceType.TABLE:
            tables = self.extract_tables(source.raw_excerpt)
            fields.extend(self._extract_from_tables(tables, schema, source.url))
        elif source_type == SourceType.LIST:
            lists = self.extract_lists(source.raw_excerpt)
            fields.extend(self._extract_from_lists(lists, schema, source.url))
        elif source_type == SourceType.KEY_VALUE:
            kv_data = self.extract_key_values(source.raw_excerpt)
            fields.extend(self._extract_from_key_values(kv_data, schema, source.url))
        elif source_type == SourceType.MIXED:
            # Try all strategies and merge
            tables = self.extract_tables(source.raw_excerpt)
            lists = self.extract_lists(source.raw_excerpt)
            kv_data = self.extract_key_values(source.raw_excerpt)
            fields.extend(self._extract_from_tables(tables, schema, source.url))
            fields.extend(self._extract_from_lists(lists, schema, source.url))
            fields.extend(self._extract_from_key_values(kv_data, schema, source.url))
        else:
            # FREE_TEXT - use LLM-based extraction
            fields.extend(await self._llm_extract_free_text(source, schema, question))

        # Deduplicate fields by name, keeping highest confidence
        field_map: Dict[str, ExtractedField] = {}
        for f in fields:
            if f.name not in field_map or f.confidence > field_map[f.name].confidence:
                field_map[f.name] = f

        return list(field_map.values())

    async def _llm_extract_free_text(
        self,
        source: ResearchSource,
        schema: ExtractionSchema,
        question: str,
    ) -> List[ExtractedField]:
        """Use LLM to extract fields from free text."""
        if not schema.fields:
            return []

        field_descriptions = "\n".join([
            f"- {f.name}: {f.description or f.name} (type: {f.expected_type}, required: {f.required})"
            for f in schema.fields
        ])

        system_prompt = f"""You are a structured data extractor. Extract the specified fields from the source text.
Return ONLY valid JSON with this format:
{{
  "fields": [
    {{"name": "field_name", "value": "extracted value", "confidence": 0.9, "source_span": "relevant text snippet", "extraction_method": "llm"}}
  ]
}}

Rules:
1. Only extract fields defined in the schema
2. confidence: 0.0-1.0 based on certainty
3. source_span: the exact text from source that supports this extraction
4. If a field cannot be found, include it with value: null, confidence: 0.0, source_span: null, extraction_method: "llm"
5. For required fields not found, still include with null value
6. Match expected_type when possible (number, boolean, date, etc.)"""

        user_prompt = f"""Research Question: {question}

Schema Fields:
{field_descriptions}

Source Text:
{source.raw_excerpt[:12000]}

Extract all schema fields from this source."""

        try:
            response = await self.router.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
                max_tokens=2000,
            )

            content = response.get("content", "").strip()
            content = re.sub(r"^```(?:json)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content).strip()

            parsed = json.loads(content)

            fields = []
            for f_data in parsed.get("fields", []):
                field = ExtractedField(
                    name=f_data.get("name", ""),
                    value=f_data.get("value"),
                    confidence=float(f_data.get("confidence", 0.0)),
                    source_span=f_data.get("source_span"),
                    is_missing=f_data.get("value") is None,
                    source_type=SourceType.FREE_TEXT,
                    extraction_method=f_data.get("extraction_method", "llm"),
                )
                fields.append(field)

            return fields

        except Exception as e:
            logger.warning(f"LLM free text extraction failed: {e}")
            return self._heuristic_extract_free_text(source, schema)

    def _heuristic_extract_free_text(
        self,
        source: ResearchSource,
        schema: ExtractionSchema,
    ) -> List[ExtractedField]:
        """Fallback heuristic extraction from free text."""
        fields = []
        text = source.raw_excerpt

        for field_def in schema.fields:
            # Try pattern hint if available
            value = None
            confidence = 0.0
            source_span = None

            if field_def.pattern_hint:
                match = re.search(field_def.pattern_hint, text, re.IGNORECASE)
                if match:
                    value = match.group(0)
                    confidence = 0.6
                    source_span = match.group(0)

            # Try to find field name in text
            if value is None:
                # Look for "field_name: value" patterns
                patterns = [
                    rf'{re.escape(field_def.name)}[:\s]+([^\n,;.]+)',
                    rf'{re.escape(field_def.description or "")}[:\s]+([^\n,;.]+)',
                ]
                for pattern in patterns:
                    match = re.search(pattern, text, re.IGNORECASE)
                    if match:
                        value = match.group(1).strip()
                        confidence = 0.4
                        source_span = match.group(0)
                        break

            fields.append(ExtractedField(
                name=field_def.name,
                value=value,
                confidence=confidence,
                source_span=source_span,
                is_missing=value is None,
                source_type=SourceType.FREE_TEXT,
                extraction_method="heuristic",
            ))

        return fields

    def extract_tables(self, html: str) -> List[TableData]:
        """Extract structured tables from HTML."""
        tables = []

        # Find all table elements
        table_pattern = re.compile(r'<table[^>]*>(.*?)</table>', re.IGNORECASE | re.DOTALL)
        for table_match in table_pattern.finditer(html):
            table_html = table_match.group(1)

            # Extract headers
            headers = []
            th_pattern = re.compile(r'<th[^>]*>(.*?)</th>', re.IGNORECASE | re.DOTALL)
            for th_match in th_pattern.finditer(table_html):
                clean = re.sub(r'<[^>]+>', '', th_match.group(1)).strip()
                if clean:
                    headers.append(clean)

            # If no headers, try first row
            if not headers:
                first_row = re.search(r'<tr[^>]*>(.*?)</tr>', table_html, re.IGNORECASE | re.DOTALL)
                if first_row:
                    td_pattern = re.compile(r'<td[^>]*>(.*?)</td>', re.IGNORECASE | re.DOTALL)
                    for td_match in td_pattern.finditer(first_row.group(1)):
                        clean = re.sub(r'<[^>]+>', '', td_match.group(1)).strip()
                        if clean:
                            headers.append(clean)

            # Extract rows
            rows = []
            tr_pattern = re.compile(r'<tr[^>]*>(.*?)</tr>', re.IGNORECASE | re.DOTALL)
            for tr_match in tr_pattern.finditer(table_html):
                row_html = tr_match.group(1)
                td_pattern = re.compile(r'<td[^>]*>(.*?)</td>', re.IGNORECASE | re.DOTALL)
                row = []
                for td_match in td_pattern.finditer(row_html):
                    clean = re.sub(r'<[^>]+>', '', td_match.group(1)).strip()
                    row.append(clean)
                if row and len(row) == len(headers):
                    rows.append(row)
                elif row and not headers:
                    headers = [f"col_{i}" for i in range(len(row))]
                    rows.append(row)

            if headers and rows:
                tables.append(TableData(
                    headers=headers,
                    rows=rows,
                    confidence=0.8,
                    source_span=table_match.group(0)[:500],
                ))

        return tables

    def extract_lists(self, html: str) -> List[ListData]:
        """Extract structured lists from HTML."""
        lists = []

        # Find ul/ol lists
        list_pattern = re.compile(r'<(ul|ol)[^>]*>(.*?)</\1>', re.IGNORECASE | re.DOTALL)
        for list_match in list_pattern.finditer(html):
            list_html = list_match.group(2)

            items = []
            li_pattern = re.compile(r'<li[^>]*>(.*?)</li>', re.IGNORECASE | re.DOTALL)
            for li_match in li_pattern.finditer(list_html):
                item_text = re.sub(r'<[^>]+>', '', li_match.group(1)).strip()
                if item_text:
                    # Try to parse structured content within list item
                    item = {"text": item_text}

                    # Look for nested key-value in list item
                    kv_pairs = self._extract_kv_from_text(item_text)
                    item.update(kv_pairs)

                    items.append(item)

            if items:
                lists.append(ListData(
                    items=items,
                    confidence=0.7,
                    source_span=list_match.group(0)[:500],
                ))

        return lists

    def extract_key_values(self, html: str) -> List[KeyValueData]:
        """Extract key-value pairs from HTML."""
        kv_results = []

        # Strategy 1: Definition lists <dl><dt><dd>
        dl_pattern = re.compile(r'<dl[^>]*>(.*?)</dl>', re.IGNORECASE | re.DOTALL)
        for dl_match in dl_pattern.finditer(html):
            dl_html = dl_match.group(1)
            pairs = {}

            dt_pattern = re.compile(r'<dt[^>]*>(.*?)</dt>', re.IGNORECASE | re.DOTALL)
            dd_pattern = re.compile(r'<dd[^>]*>(.*?)</dd>', re.IGNORECASE | re.DOTALL)

            dts = [re.sub(r'<[^>]+>', '', m.group(1)).strip() for m in dt_pattern.finditer(dl_html)]
            dds = [re.sub(r'<[^>]+>', '', m.group(1)).strip() for m in dd_pattern.finditer(dl_html)]

            for dt, dd in zip(dts, dds):
                if dt and dd:
                    pairs[dt] = dd

            if pairs:
                kv_results.append(KeyValueData(
                    pairs=pairs,
                    confidence=0.85,
                    source_span=dl_match.group(0)[:500],
                ))

        # Strategy 2: Common key-value patterns in text
        text_content = re.sub(r'<[^>]+>', ' ', html)
        kv_pairs = self._extract_kv_from_text(text_content)
        if kv_pairs:
            kv_results.append(KeyValueData(
                pairs=kv_pairs,
                confidence=0.5,
                source_span=text_content[:500],
            ))

        return kv_results

    def _extract_kv_from_text(self, text: str) -> Dict[str, Any]:
        """Extract key-value pairs from plain text."""
        pairs = {}

        # Pattern: "Key: Value" or "Key = Value"
        kv_pattern = re.compile(
            r'(?:^|\n)\s*([A-Za-z][A-Za-z0-9\s\-]{1,40}?)\s*[:=]\s*([^\n]{1,200})',
            re.MULTILINE
        )
        for match in kv_pattern.finditer(text):
            key = match.group(1).strip()
            value = match.group(2).strip()
            if key and value and len(key) < 50:
                # Try to convert value to appropriate type
                pairs[key] = self._convert_value(value)

        return pairs

    def _convert_value(self, value: str) -> Any:
        """Convert string value to appropriate Python type."""
        value = value.strip()
        # Number
        if re.match(r'^-?\d+$', value):
            return int(value)
        if re.match(r'^-?\d+\.\d+$', value):
            return float(value)
        # Boolean
        if value.lower() in ("true", "false", "yes", "no"):
            return value.lower() in ("true", "yes")
        return value

    def _extract_from_tables(
        self,
        tables: List[TableData],
        schema: ExtractionSchema,
        source_url: str,
    ) -> List[ExtractedField]:
        """Extract schema fields from table data."""
        fields = []

        for table in tables:
            # Map schema fields to table columns
            header_lower = [h.lower() for h in table.headers]

            for field_def in schema.fields:
                if field_def.source_type not in (SourceType.TABLE, SourceType.MIXED):
                    continue

                # Try to match field name to header
                col_idx = None
                field_name_lower = field_def.name.lower()

                for i, header in enumerate(header_lower):
                    if field_name_lower in header or header in field_name_lower:
                        col_idx = i
                        break

                if col_idx is not None and col_idx < len(table.headers):
                    # Extract values from this column
                    values = [row[col_idx] for row in table.rows if col_idx < len(row)]
                    if values:
                        # For now, take first non-empty value
                        value = next((v for v in values if v), None)
                        if value:
                            fields.append(ExtractedField(
                                name=field_def.name,
                                value=value,
                                confidence=0.8,
                                source_span=f"Table column '{table.headers[col_idx]}': {value}",
                                is_missing=False,
                                source_type=SourceType.TABLE,
                                extraction_method="table_column",
                            ))

        return fields

    def _extract_from_lists(
        self,
        lists: List[ListData],
        schema: ExtractionSchema,
        source_url: str,
    ) -> List[ExtractedField]:
        """Extract schema fields from list data."""
        fields = []

        for list_data in lists:
            for field_def in schema.fields:
                if field_def.source_type not in (SourceType.LIST, SourceType.MIXED):
                    continue

                field_name_lower = field_def.name.lower()

                # Look for field in list items
                for item in list_data.items:
                    if isinstance(item, dict):
                        for key, value in item.items():
                            if field_name_lower in key.lower() or key.lower() in field_name_lower:
                                fields.append(ExtractedField(
                                    name=field_def.name,
                                    value=value,
                                    confidence=0.7,
                                    source_span=f"List item '{key}': {value}",
                                    is_missing=False,
                                    source_type=SourceType.LIST,
                                    extraction_method="list_item",
                                ))
                                break

        return fields

    def _extract_from_key_values(
        self,
        kv_data: List[KeyValueData],
        schema: ExtractionSchema,
        source_url: str,
    ) -> List[ExtractedField]:
        """Extract schema fields from key-value data."""
        fields = []

        for kv in kv_data:
            for field_def in schema.fields:
                if field_def.source_type not in (SourceType.KEY_VALUE, SourceType.MIXED):
                    continue

                field_name_lower = field_def.name.lower()

                for key, value in kv.pairs.items():
                    if field_name_lower in key.lower() or key.lower() in field_name_lower:
                        fields.append(ExtractedField(
                            name=field_def.name,
                            value=value,
                            confidence=0.85,
                            source_span=f"Key-value '{key}': {value}",
                            is_missing=False,
                            source_type=SourceType.KEY_VALUE,
                            extraction_method="key_value",
                        ))
                        break

        return fields

    async def infer_schema(
        self,
        source: ResearchSource,
        question: str,
    ) -> ExtractionSchema:
        """Infer extraction schema for a source."""
        response = await infer_schema(
            source_text=source.raw_excerpt or "",
            source_url=source.url,
            question=question,
        )
        return response.schema


async def extract_from_source(
    source: ResearchSource,
    schema: Optional[ExtractionSchema] = None,
    question: str = "",
    emit_fn=None,
) -> ExtractionResult:
    """Convenience function for single-source extraction."""
    extractor = Extractor(emit_fn=emit_fn)
    return await extractor.extract(source, schema, question)
