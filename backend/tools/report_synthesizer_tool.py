"""
Report Synthesizer Tool - Generates structured deliverables from research findings.
Supports CSV, JSON, Markdown, PDF, HTML, and Excel formats.
"""
import asyncio
from typing import Any, Dict, List, Optional

from backend.tools.registry import BaseTool
from backend.tools.schemas import BaseToolInput, BaseToolOutput
from backend.deliverables.generator import get_deliverable_generator
from backend.deliverables.schemas import DeliverableSpec, OutputFormat, MissingValuePolicy
from backend.schemas.research import ResearchReport
from backend.research.repository import ResearchRepository


class ReportSynthesizerInput(BaseToolInput):
    """Input for the report synthesizer tool."""
    task_id: str
    format: str = "markdown"  # csv, json, markdown, pdf, html, excel
    missing_value_policy: str = "explicit_missing"  # omit, null, placeholder, explicit_missing
    include_citations: bool = True
    include_contradictions: bool = True
    include_limitations: bool = True
    comparison_table: bool = False  # Generate comparison table when requested
    comparison_fields: Optional[List[str]] = None  # Specific fields to compare


class ReportSynthesizerOutput(BaseToolOutput):
    """Output from the report synthesizer tool."""
    content: str = ""
    format: str = ""
    file_size_bytes: int = 0
    checksum: str = ""
    metadata: Dict[str, Any] = {}


class ReportSynthesizerTool(BaseTool):
    """Tool for synthesizing research findings into structured deliverables."""
    name = "report_synthesizer"
    description = (
        "Synthesizes research findings into structured deliverables "
        "(CSV, JSON, Markdown, PDF, HTML, Excel) with citations, "
        "contradictions, and comparison tables."
    )
    input_schema = ReportSynthesizerInput
    output_schema = ReportSynthesizerOutput
    authorized_specialists = {"research_specialist", "supervisor", "cortex"}
    timeout_seconds = 60.0
    rate_limit_per_minute = 20

    async def execute(
        self,
        params: ReportSynthesizerInput,
        context: Optional[Dict[str, Any]] = None
    ) -> ReportSynthesizerOutput:
        try:
            # Retrieve the research report for this task
            report = await ResearchRepository.get_report(params.task_id)
            if not report:
                return ReportSynthesizerOutput(
                    success=False,
                    error=f"No research report found for task {params.task_id}",
                )

            # Parse format
            try:
                output_format = OutputFormat(params.format.lower())
            except ValueError:
                return ReportSynthesizerOutput(
                    success=False,
                    error=f"Unsupported format: {params.format}. Supported: {[f.value for f in OutputFormat]}",
                )

            # Parse missing value policy
            try:
                mvp = MissingValuePolicy(params.missing_value_policy.lower())
            except ValueError:
                return ReportSynthesizerOutput(
                    success=False,
                    error=f"Unsupported missing value policy: {params.missing_value_policy}",
                )

            # Create deliverable spec
            spec = DeliverableSpec(
                format=output_format,
                missing_value_policy=mvp,
                include_citations=params.include_citations,
                include_contradictions=params.include_contradictions,
                include_limitations=params.include_limitations,
                metadata={
                    "comparison_table": params.comparison_table,
                    "comparison_fields": params.comparison_fields or [],
                },
            )

            # Generate deliverable
            generator = get_deliverable_generator()
            deliverable = await generator.generate(report, spec)

            return ReportSynthesizerOutput(
                success=True,
                content=deliverable.content,
                format=deliverable.format.value,
                file_size_bytes=deliverable.file_size_bytes or 0,
                checksum=deliverable.checksum or "",
                metadata=deliverable.metadata,
            )

        except Exception as exc:
            return ReportSynthesizerOutput(
                success=False,
                error=f"Error generating deliverable: {exc}",
            )