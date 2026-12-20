"""
File operation tools for local file generation (CSV, JSON, etc.).
"""
import csv
import json
import io
from typing import Any, Dict, List, Optional, Set

from backend.models.router import get_routed_model_provider
from backend.tools.registry import BaseTool
from backend.tools.schemas import BaseToolInput, BaseToolOutput


class FileOperationInput(BaseToolInput):
    """Input for file operation tool."""
    instruction: str
    output_formats: List[str] = ["csv"]
    context: Optional[str] = None


class FileOperationOutput(BaseToolOutput):
    """Output from file operation tool."""
    files: Dict[str, str] = {}  # format -> content
    format: str = ""
    explanation: Optional[str] = None


class FileOperationTool(BaseTool):
    """Tool for generating structured files (CSV, JSON, etc.) from natural language instructions."""
    name = "file_operation"
    description = "Generates structured data files (CSV, JSON, etc.) from natural language instructions."
    input_schema = FileOperationInput
    output_schema = FileOperationOutput
    authorized_specialists: Set[str] = {"cortex", "striker", "research_specialist"}
    timeout_seconds: float = 60.0
    rate_limit_per_minute: int = 20

    async def execute(self, params: FileOperationInput, context: Optional[Dict[str, Any]] = None) -> FileOperationOutput:
        instruction = params.instruction
        output_formats = params.output_formats or ["csv"]
        context_str = params.context or ""

        # Use LLM to generate content from instruction
        try:
            provider = get_routed_model_provider()

            # Build prompt based on output formats
            format_list = ", ".join(output_formats)
            has_text_only = all(f.lower() in ["txt", "text", "text_file", "summary"] for f in output_formats)

            if has_text_only:
                # For text files, ask for plain text output
                prompt = f"""Generate content for the following instruction:
{instruction}

Output format: plain text
{f"Context: {context_str}" if context_str else ""}

Return only the plain text content - no JSON, no markdown, no extra formatting."""
                system_prompt = "You are a content generator. Create the requested text content based on the instruction. Return only plain text."
            else:
                # For structured formats (CSV, JSON), ask for JSON
                prompt = f"""Generate structured data for the following instruction:
{instruction}

Output formats requested: {format_list}
{f"Context: {context_str}" if context_str else ""}

Return a JSON object with the data structure. For CSV, provide an array of objects with consistent keys.
For JSON, provide the structured data object.
Only return valid JSON - no markdown, no extra text."""
                system_prompt = "You are a data generator. Create realistic sample data based on the instruction. Return only valid JSON."

            response = await provider.chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt}
                ],
                temperature=0.3,
                max_tokens=2000
            )

            result_text = response.get("content", "").strip()

            # Parse the generated data
            if has_text_only:
                # For text format, use the raw text directly
                # But handle case where LLM returns JSON despite being asked for plain text
                extracted_text = result_text

                # Try to extract text from JSON in the response
                def extract_text_from_json_response(text: str) -> Optional[str]:
                    """Extract text content from a JSON response string."""
                    import re

                    # Remove markdown fences
                    clean = re.sub(r'^```(?:json)?\s*', '', text.strip())
                    clean = re.sub(r'\s*```$', '', clean)

                    # Strategy 1: Try parsing as JSON directly
                    try:
                        parsed = json.loads(clean)
                        if isinstance(parsed, dict):
                            # Look for text_file key first
                            if "text_file" in parsed and isinstance(parsed["text_file"], str):
                                return parsed["text_file"]
                            # Fallback: first long string value
                            for v in parsed.values():
                                if isinstance(v, str) and len(v) > 10:
                                    return v
                    except json.JSONDecodeError:
                        pass

                    # Strategy 2: Regex extraction for "text_file" key (handles escaped chars in JSON string)
                    # Pattern matches: "text_file": "value with escaped chars like \n, \t, etc."
                    tf_match = re.search(r'"text_file"\s*:\s*"((?:[^"\\]|\\.)*)"', clean)
                    if tf_match:
                        # The regex captures the JSON string value with escape sequences intact
                        # json.loads will properly decode them
                        try:
                            # Wrap in quotes to make it a valid JSON string for parsing
                            json_str = '"' + tf_match.group(1) + '"'
                            return json.loads(json_str)
                        except json.JSONDecodeError:
                            # Fallback: manual unescape for common sequences
                            extracted = tf_match.group(1)
                            return (extracted
                                .replace('\\n', '\n')
                                .replace('\\r', '\r')
                                .replace('\\t', '\t')
                                .replace('\\"', '"')
                                .replace("\\'", "'")
                                .replace('\\\\', '\\'))

                    # Strategy 3: Find JSON object by balancing braces and parse
                    brace_count = 0
                    start_idx = -1
                    for i, ch in enumerate(clean):
                        if ch == '{':
                            if brace_count == 0:
                                start_idx = i
                            brace_count += 1
                        elif ch == '}':
                            if brace_count > 0:
                                brace_count -= 1
                                if brace_count == 0 and start_idx >= 0:
                                    json_str = clean[start_idx:i+1]
                                    try:
                                        parsed = json.loads(json_str)
                                        if isinstance(parsed, dict):
                                            if "text_file" in parsed and isinstance(parsed["text_file"], str):
                                                return parsed["text_file"]
                                            for v in parsed.values():
                                                if isinstance(v, str) and len(v) > 10:
                                                    return v
                                    except json.JSONDecodeError:
                                        pass
                                    break
                    return None

                try:
                    extracted = extract_text_from_json_response(result_text)
                    if extracted is not None:
                        extracted_text = extracted
                except Exception:
                    pass  # Use original text on any error

                generated_data = extracted_text
                data_list = [{"content": extracted_text}]  # Wrap for _generate_text
            else:
                try:
                    generated_data = json.loads(result_text)
                except json.JSONDecodeError:
                    # Try to extract JSON from response
                    import re
                    json_match = re.search(r'\{.*\}|\[.*\]', result_text, re.DOTALL)
                    if json_match:
                        generated_data = json.loads(json_match.group())
                    else:
                        raise ValueError(f"Failed to parse generated data: {result_text[:200]}")

                # Ensure data is a list for CSV - extract list from common dict keys
                if isinstance(generated_data, dict):
                    # Try to find a list in common keys
                    list_keys = ["data", "employees", "items", "rows", "records", "results", "output"]
                    data_list = None
                    for key in list_keys:
                        if key in generated_data and isinstance(generated_data[key], list):
                            data_list = generated_data[key]
                            break
                    if data_list is None:
                        # Fallback: use the dict as a single row
                        data_list = [generated_data]
                elif isinstance(generated_data, list):
                    data_list = generated_data
                else:
                    data_list = [{"value": str(generated_data)}]

            # Generate files for each requested format
            files = {}

            for fmt in output_formats:
                fmt_lower = fmt.lower()
                if fmt_lower == "csv":
                    files["csv"] = self._generate_csv(data_list)
                elif fmt_lower == "json":
                    files["json"] = json.dumps(generated_data, indent=2, ensure_ascii=False)
                elif fmt_lower in ["txt", "text", "text_file", "summary"]:
                    files[fmt_lower] = self._generate_text(data_list) if not has_text_only else extracted_text
                else:
                    files[fmt_lower] = json.dumps(generated_data, indent=2)

            primary_format = output_formats[0].lower() if output_formats else "csv"
            primary_content = files.get(primary_format, files.get("csv", ""))

            return FileOperationOutput(
                success=True,
                files=files,
                format=primary_format,
                content=primary_content,
                explanation=f"Generated {len(data_list)} rows of data in {', '.join(output_formats)} format(s)",
                data={
                    "files": files,
                    "row_count": len(data_list) if isinstance(data_list, list) else 1,
                    "formats": output_formats
                }
            )

        except Exception as exc:
            return FileOperationOutput(
                success=False,
                error=f"File generation failed: {exc}",
                data={}
            )

    def _generate_csv(self, data_list: List[Dict[str, Any]]) -> str:
        """Generate CSV content from list of dictionaries."""
        if not data_list:
            return ""

        output = io.StringIO()
        # Get all unique keys from all rows
        fieldnames = set()
        for row in data_list:
            if isinstance(row, dict):
                fieldnames.update(row.keys())
        fieldnames = sorted(fieldnames)

        writer = csv.DictWriter(output, fieldnames=fieldnames)
        writer.writeheader()

        for row in data_list:
            if isinstance(row, dict):
                writer.writerow(row)
            else:
                writer.writerow({"value": str(row)})

        return output.getvalue()

    def _generate_text(self, data_list: List[Dict[str, Any]]) -> str:
        """Generate plain text representation."""
        lines = []
        for i, row in enumerate(data_list, 1):
            if isinstance(row, dict):
                lines.append(f"Row {i}:")
                for key, value in row.items():
                    lines.append(f"  {key}: {value}")
            else:
                lines.append(f"Row {i}: {row}")
            lines.append("")
        return "\n".join(lines)