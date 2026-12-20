"""
Concrete implementation of DeliverableGenerator for multi-format output generation.
Supports CSV, JSON, Markdown, PDF, HTML, and Excel formats.
"""

import base64
import csv
import hashlib
import json
import io
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import markdown2
from openpyxl import Workbook
from openpyxl.styles import Font, Alignment, PatternFill, Border, Side
from openpyxl.utils import get_column_letter
from pydantic import BaseModel
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import inch, cm
from reportlab.lib.colors import HexColor
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.lib.enums import TA_LEFT, TA_CENTER

from backend.deliverables.schemas import (
    CSVRenderOptions,
    DeliverableGenerator,
    DeliverableSpec,
    ExcelRenderOptions,
    HTMLRenderOptions,
    JSONRenderOptions,
    MarkdownRenderOptions,
    MissingValuePolicy,
    OutputFormat,
    PDFRenderOptions,
    RenderedDeliverable,
    ValidationResult,
)
from backend.schemas.research import ResearchReport, ResearchSource, ResearchClaim, ContradictionRecord


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _handle_missing_value(value: Any, policy: MissingValuePolicy, placeholder: str = "NOT_FOUND") -> Any:
    """Apply missing value policy to a value."""
    if value is None or value == "":
        if policy == MissingValuePolicy.OMIT:
            return "__OMIT__"
        elif policy == MissingValuePolicy.NULL:
            return None
        elif policy == MissingValuePolicy.PLACEHOLDER:
            return placeholder
        elif policy == MissingValuePolicy.EXPLICIT_MISSING:
            return "NOT_FOUND"
    return value


def _flatten_dict(d: Dict[str, Any], parent_key: str = "", sep: str = ".") -> Dict[str, Any]:
    """Flatten nested dictionary with dot notation."""
    items = []
    for k, v in d.items():
        new_key = f"{parent_key}{sep}{k}" if parent_key else k
        if isinstance(v, dict):
            items.extend(_flatten_dict(v, new_key, sep=sep).items())
        else:
            items.append((new_key, v))
    return dict(items)


class ConcreteDeliverableGenerator(DeliverableGenerator):
    """Concrete implementation of DeliverableGenerator supporting all output formats."""

    def get_supported_formats(self) -> List[OutputFormat]:
        return [
            OutputFormat.CSV,
            OutputFormat.JSON,
            OutputFormat.MARKDOWN,
            OutputFormat.PDF,
            OutputFormat.HTML,
            OutputFormat.EXCEL,
        ]

    async def generate(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate deliverable from research report based on spec format."""
        if spec.format == OutputFormat.CSV:
            return await self._generate_csv(report, spec)
        elif spec.format == OutputFormat.JSON:
            return await self._generate_json(report, spec)
        elif spec.format == OutputFormat.MARKDOWN:
            return await self._generate_markdown(report, spec)
        elif spec.format == OutputFormat.PDF:
            return await self._generate_pdf(report, spec)
        elif spec.format == OutputFormat.HTML:
            return await self._generate_html(report, spec)
        elif spec.format == OutputFormat.EXCEL:
            return await self._generate_excel(report, spec)
        else:
            raise ValueError(f"Unsupported format: {spec.format}")

    def validate_output(self, deliverable: RenderedDeliverable, expected_schema: Optional[Any] = None) -> ValidationResult:
        """Validate deliverable output against expected schema."""
        errors = []
        warnings = []
        missing_required = []
        extra_fields = []

        if expected_schema and hasattr(expected_schema, "fields"):
            required_fields = {f.name for f in expected_schema.fields if f.required}
            if deliverable.format in (OutputFormat.JSON, OutputFormat.CSV):
                try:
                    if deliverable.format == OutputFormat.JSON:
                        data = json.loads(deliverable.content)
                    else:
                        # For CSV, parse first row as headers
                        reader = csv.DictReader(io.StringIO(deliverable.content))
                        data = list(reader)
                        if data:
                            data = data[0]  # Check first row
                        else:
                            data = {}

                    if isinstance(data, list):
                        data = data[0] if data else {}

                    found_fields = set(data.keys()) if isinstance(data, dict) else set()
                    missing_required = list(required_fields - found_fields)
                    extra_fields = list(found_fields - required_fields)

                    if missing_required:
                        errors.append(f"Missing required fields: {missing_required}")

                except Exception as e:
                    errors.append(f"Validation parsing error: {e}")

        return ValidationResult(
            is_valid=len(errors) == 0,
            errors=errors,
            warnings=warnings,
            missing_required_fields=missing_required,
            extra_fields=extra_fields,
        )

    def _prepare_rows(self, report: ResearchReport, spec: DeliverableSpec) -> List[Dict[str, Any]]:
        """Prepare data rows from report for structured formats (CSV, Excel, JSON)."""
        rows = []

        # Add claims as primary rows
        for claim in report.claims:
            row = {
                "claim_id": claim.id,
                "claim_text": claim.claim_text,
                "verification_status": claim.verification_status.value if hasattr(claim.verification_status, "value") else str(claim.verification_status),
                "supporting_sources": len(claim.supporting_source_ids),
                "contradicting_sources": len(claim.contradicting_source_ids),
            }

            # Add source URLs from supporting sources
            source_urls = []
            for source_id in claim.supporting_source_ids:
                src = next((s for s in report.sources if s.id == source_id), None)
                if src:
                    source_urls.append(src.url)
            row["source_urls"] = "; ".join(source_urls)

            # Apply missing value policy
            for key, value in row.items():
                row[key] = _handle_missing_value(value, spec.missing_value_policy)

            rows.append(row)

        return rows

    async def _generate_csv(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate CSV deliverable."""
        rows = self._prepare_rows(report, spec)

        if not rows:
            content = ""
        else:
            output = io.StringIO()
            fieldnames = list(rows[0].keys())
            writer = csv.DictWriter(output, fieldnames=fieldnames)
            writer.writeheader()

            for row in rows:
                # Handle OMIT policy
                filtered_row = {k: v for k, v in row.items() if v != "__OMIT__"}
                writer.writerow(filtered_row)

            content = output.getvalue()

        return RenderedDeliverable(
            content=content,
            format=OutputFormat.CSV,
            metadata={"row_count": len(rows), "source_report_id": report.id},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(content.encode("utf-8")),
            checksum=_sha256(content),
        )

    async def _generate_json(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate JSON deliverable."""
        data = {
            "report_id": report.id,
            "research_question": report.research_question,
            "generated_at": report.generated_at,
            "metrics": report.metrics,
            "limitations": report.limitations,
            "claims": [],
            "sources": [],
            "contradictions": [],
        }

        # Add claims
        for claim in report.claims:
            claim_data = {
                "id": claim.id,
                "claim_text": claim.claim_text,
                "verification_status": claim.verification_status.value if hasattr(claim.verification_status, "value") else str(claim.verification_status),
                "supporting_sources": len(claim.supporting_source_ids),
                "contradicting_sources": len(claim.contradicting_source_ids),
                "excerpts": [
                    {
                        "source_id": e.source_id,
                        "excerpt": e.excerpt,
                        "support_type": e.support_type.value if hasattr(e.support_type, "value") else str(e.support_type),
                    }
                    for e in claim.excerpts
                ],
            }
            data["claims"].append(claim_data)

        # Add sources
        for source in report.sources:
            source_data = {
                "id": source.id,
                "url": source.url,
                "title": source.title,
                "status": source.status.value if hasattr(source.status, "value") else str(source.status),
                "domain": source.domain,
                "retrieved_at": source.retrieved_at,
            }
            if spec.include_citations and source.raw_excerpt:
                source_data["excerpt"] = source.raw_excerpt[:500]
            data["sources"].append(source_data)

        # Add contradictions
        if spec.include_contradictions:
            for contra in report.contradictions:
                contra_data = {
                    "topic_key": contra.topic_key,
                    "description": contra.description,
                    "claim_a_text": contra.claim_a_text,
                    "claim_b_text": contra.claim_b_text,
                    "source_a_id": contra.source_a_id,
                    "source_a_url": contra.source_a_url,
                    "source_a_title": contra.source_a_title,
                    "source_b_id": contra.source_b_id,
                    "source_b_url": contra.source_b_url,
                    "source_b_title": contra.source_b_title,
                }
                data["contradictions"].append(contra_data)

        content = json.dumps(data, indent=2, ensure_ascii=False, default=str)

        return RenderedDeliverable(
            content=content,
            format=OutputFormat.JSON,
            metadata={"claim_count": len(report.claims), "source_count": len(report.sources), "source_report_id": report.id},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(content.encode("utf-8")),
            checksum=_sha256(content),
        )

    async def _generate_markdown(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate Markdown deliverable."""
        lines = [
            f"# Research Report: {report.research_question}",
            "",
            f"**Report ID:** {report.id}",
            f"**Generated:** {report.generated_at}",
            f"**Sources Inspected:** {report.metrics.get('distinct_websites_inspected', 0)} distinct websites",
            f"**Claims Extracted:** {len(report.claims)}",
            f"**Contradictions Found:** {len(report.contradictions)}",
            "",
        ]

        if spec.include_limitations and report.limitations:
            lines.append("## Limitations")
            for lim in report.limitations:
                lines.append(f"- {lim}")
            lines.append("")

        # Claims
        lines.append("## Claims")
        for i, claim in enumerate(report.claims, 1):
            status = claim.verification_status.value if hasattr(claim.verification_status, "value") else str(claim.verification_status)
            lines.append(f"### {i}. {claim.claim_text}")
            lines.append(f"- **Status:** {status}")
            lines.append(f"- **Supporting Sources:** {len(claim.supporting_source_ids)}")
            lines.append(f"- **Contradicting Sources:** {len(claim.contradicting_source_ids)}")
            lines.append(f"- **Excerpts:** {len(claim.excerpts)}")

            if spec.include_citations:
                for excerpt in claim.excerpts:
                    src = next((s for s in report.sources if s.id == excerpt.source_id), None)
                    if src:
                        lines.append(f"  - [{src.title}]({src.url})")
            lines.append("")

        # Contradictions
        if spec.include_contradictions and report.contradictions:
            lines.append("## Contradictions")
            for i, contra in enumerate(report.contradictions, 1):
                lines.append(f"### {i}. {contra.description} ({contra.topic_key})")
                lines.append(f"- **Source A:** [{contra.source_a_title}]({contra.source_a_url})")
                lines.append(f"  - Claim: {contra.claim_a_text}")
                lines.append(f"- **Source B:** [{contra.source_b_title}]({contra.source_b_url})")
                lines.append(f"  - Claim: {contra.claim_b_text}")
                lines.append("")

        # Sources
        if spec.include_citations:
            lines.append("## Sources")
            for src in report.sources:
                if src.status.value == "RETRIEVED" if hasattr(src.status, "value") else src.status == "RETRIEVED":
                    lines.append(f"- [{src.title}]({src.url}) ({src.domain})")
            lines.append("")

        content = "\n".join(lines)

        return RenderedDeliverable(
            content=content,
            format=OutputFormat.MARKDOWN,
            metadata={"source_report_id": report.id},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(content.encode("utf-8")),
            checksum=_sha256(content),
        )

    async def _generate_html(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate HTML deliverable."""
        md_content = await self._generate_markdown(report, spec)
        html_content = markdown2.markdown(
            md_content.content,
            extras=["tables", "toc", "fenced-code-blocks", "header-ids"]
        )

        # Wrap in full HTML document
        full_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Research Report: {report.research_question}</title>
    <style>
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; line-height: 1.6; max-width: 900px; margin: 0 auto; padding: 20px; }}
        h1 {{ color: #1a1a2e; border-bottom: 2px solid #4472C4; padding-bottom: 10px; }}
        h2 {{ color: #2d2d44; margin-top: 30px; }}
        h3 {{ color: #3d3d5c; }}
        a {{ color: #4472C4; }}
        table {{ border-collapse: collapse; width: 100%; margin: 15px 0; }}
        th, td {{ border: 1px solid #ddd; padding: 8px; text-align: left; }}
        th {{ background-color: #4472C4; color: white; }}
        tr:nth-child(even) {{ background-color: #f2f2f2; }}
        code {{ background: #f4f4f4; padding: 2px 4px; border-radius: 3px; }}
        pre {{ background: #f4f4f4; padding: 15px; border-radius: 5px; overflow-x: auto; }}
        .metadata {{ background: #f8f9fa; padding: 15px; border-radius: 5px; margin-bottom: 20px; }}
    </style>
</head>
<body>
{html_content}
</body>
</html>"""

        return RenderedDeliverable(
            content=full_html,
            format=OutputFormat.HTML,
            metadata={"source_report_id": report.id},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(full_html.encode("utf-8")),
            checksum=_sha256(full_html),
        )

    async def _generate_pdf(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate PDF deliverable using reportlab."""
        # Create PDF using reportlab
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            rightMargin=2*cm,
            leftMargin=2*cm,
            topMargin=2*cm,
            bottomMargin=2*cm
        )

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            'CustomTitle',
            parent=styles['Title'],
            fontSize=18,
            textColor=HexColor('#1a1a2e'),
            spaceAfter=12,
            borderWidth=1,
            borderColor=HexColor('#4472C4'),
            borderPadding=8,
        )
        heading2_style = ParagraphStyle(
            'CustomHeading2',
            parent=styles['Heading2'],
            fontSize=14,
            textColor=HexColor('#2d2d44'),
            spaceBefore=20,
            spaceAfter=10,
        )
        heading3_style = ParagraphStyle(
            'CustomHeading3',
            parent=styles['Heading3'],
            fontSize=12,
            textColor=HexColor('#3d3d5c'),
            spaceBefore=12,
            spaceAfter=6,
        )
        normal_style = ParagraphStyle(
            'CustomNormal',
            parent=styles['Normal'],
            fontSize=10,
            leading=14,
            textColor=HexColor('#1a1a2e'),
        )
        link_style = ParagraphStyle(
            'LinkStyle',
            parent=normal_style,
            textColor=HexColor('#4472C4'),
        )

        story = []

        # Title
        story.append(Paragraph(f"Research Report: {report.research_question}", title_style))
        story.append(Spacer(1, 12))

        # Metadata
        meta_data = [
            ["Report ID", report.id],
            ["Generated", report.generated_at],
            ["Sources Inspected", str(report.metrics.get('distinct_websites_inspected', 0)) + " distinct websites"],
            ["Claims Extracted", str(len(report.claims))],
            ["Contradictions Found", str(len(report.contradictions))],
        ]
        meta_table = Table(meta_data, colWidths=[3*cm, 12*cm])
        meta_table.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (0, -1), HexColor('#f8f9fa')),
            ('TEXTCOLOR', (0, 0), (-1, -1), HexColor('#1a1a2e')),
            ('FONTNAME', (0, 0), (-1, -1), 'Helvetica'),
            ('FONTSIZE', (0, 0), (-1, -1), 9),
            ('ALIGN', (0, 0), (-1, -1), 'LEFT'),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.5, HexColor('#ddd')),
            ('TOPPADDING', (0, 0), (-1, -1), 6),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 6),
            ('LEFTPADDING', (0, 0), (-1, -1), 8),
        ]))
        story.append(meta_table)
        story.append(Spacer(1, 20))

        # Limitations
        if spec.include_limitations and report.limitations:
            story.append(Paragraph("Limitations", heading2_style))
            for lim in report.limitations:
                story.append(Paragraph(f"• {lim}", normal_style))
            story.append(Spacer(1, 12))

        # Claims
        story.append(Paragraph("Claims", heading2_style))
        for i, claim in enumerate(report.claims, 1):
            status = claim.verification_status.value if hasattr(claim.verification_status, "value") else str(claim.verification_status)
            story.append(Paragraph(f"{i}. {claim.claim_text}", heading3_style))
            story.append(Paragraph(f"<b>Status:</b> {status}", normal_style))
            story.append(Paragraph(f"<b>Supporting Sources:</b> {len(claim.supporting_source_ids)}", normal_style))
            story.append(Paragraph(f"<b>Contradicting Sources:</b> {len(claim.contradicting_source_ids)}", normal_style))
            story.append(Paragraph(f"<b>Excerpts:</b> {len(claim.excerpts)}", normal_style))

            if spec.include_citations:
                for excerpt in claim.excerpts:
                    src = next((s for s in report.sources if s.id == excerpt.source_id), None)
                    if src:
                        story.append(Paragraph(f"  • <a href='{src.url}'>{src.title}</a> ({src.domain})", link_style))
            story.append(Spacer(1, 8))

        # Contradictions
        if spec.include_contradictions and report.contradictions:
            story.append(Paragraph("Contradictions", heading2_style))
            for i, contra in enumerate(report.contradictions, 1):
                story.append(Paragraph(f"{i}. {contra.description} ({contra.topic_key})", heading3_style))
                story.append(Paragraph(f"<b>Source A:</b> <a href='{contra.source_a_url}'>{contra.source_a_title}</a>", normal_style))
                story.append(Paragraph(f"  Claim: {contra.claim_a_text}", normal_style))
                story.append(Paragraph(f"<b>Source B:</b> <a href='{contra.source_b_url}'>{contra.source_b_title}</a>", normal_style))
                story.append(Paragraph(f"  Claim: {contra.claim_b_text}", normal_style))
                story.append(Spacer(1, 8))

        # Sources
        if spec.include_citations:
            story.append(Paragraph("Sources", heading2_style))
            for src in report.sources:
                src_status = src.status.value if hasattr(src.status, "value") else str(src.status)
                if src_status == "RETRIEVED":
                    story.append(Paragraph(f"• <a href='{src.url}'>{src.title}</a> ({src.domain})", link_style))

        doc.build(story)
        pdf_bytes = buffer.getvalue()
        content_b64 = base64.b64encode(pdf_bytes).decode("ascii")

        return RenderedDeliverable(
            content=content_b64,
            format=OutputFormat.PDF,
            metadata={"source_report_id": report.id, "encoding": "base64", "mime_type": "application/pdf"},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(pdf_bytes),
            checksum=_sha256(content_b64),
        )

    async def _generate_excel(self, report: ResearchReport, spec: DeliverableSpec) -> RenderedDeliverable:
        """Generate Excel deliverable using openpyxl."""
        rows = self._prepare_rows(report, spec)

        wb = Workbook()
        ws = wb.active
        ws.title = "Research Claims"

        # Styles
        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="4472C4", end_color="4472C4", fill_type="solid")
        header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        thin_border = Border(
            left=Side(style="thin"),
            right=Side(style="thin"),
            top=Side(style="thin"),
            bottom=Side(style="thin")
        )

        if rows:
            # Write headers
            fieldnames = list(rows[0].keys())
            for col_idx, header in enumerate(fieldnames, 1):
                cell = ws.cell(row=1, column=col_idx, value=header.replace("_", " ").title())
                cell.font = header_font
                cell.fill = header_fill
                cell.alignment = header_alignment
                cell.border = thin_border

            # Write data rows
            for row_idx, row in enumerate(rows, 2):
                for col_idx, field in enumerate(fieldnames, 1):
                    value = row.get(field, "")
                    # Handle OMIT policy
                    if value == "__OMIT__":
                        value = ""
                    cell = ws.cell(row=row_idx, column=col_idx, value=value)
                    cell.border = thin_border
                    cell.alignment = Alignment(wrap_text=True, vertical="top")

            # Auto-adjust column widths
            for col_idx, field in enumerate(fieldnames, 1):
                max_length = len(field.replace("_", " ").title())
                for row_idx in range(2, len(rows) + 2):
                    cell_value = str(ws.cell(row=row_idx, column=col_idx).value or "")
                    max_length = max(max_length, len(cell_value))
                ws.column_dimensions[get_column_letter(col_idx)].width = min(max_length + 2, 50)
        else:
            ws.cell(row=1, column=1, value="No data available")

        # Add metadata sheet
        ws_meta = wb.create_sheet("Metadata")
        meta_data = [
            ("Report ID", report.id),
            ("Research Question", report.research_question),
            ("Generated", report.generated_at),
            ("Sources Inspected", report.metrics.get('distinct_websites_inspected', 0)),
            ("Claims Extracted", len(report.claims)),
            ("Contradictions Found", len(report.contradictions)),
        ]
        for row_idx, (key, value) in enumerate(meta_data, 1):
            ws_meta.cell(row=row_idx, column=1, value=key).font = Font(bold=True)
            ws_meta.cell(row=row_idx, column=2, value=str(value))

        # Save to bytes
        output = io.BytesIO()
        wb.save(output)
        excel_bytes = output.getvalue()
        content_b64 = base64.b64encode(excel_bytes).decode("ascii")

        return RenderedDeliverable(
            content=content_b64,
            format=OutputFormat.EXCEL,
            metadata={"source_report_id": report.id, "encoding": "base64", "mime_type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
            generated_at=_utc_now_iso(),
            source_report_id=report.id,
            file_size_bytes=len(excel_bytes),
            checksum=_sha256(content_b64),
        )


# Global instance
_global_deliverable_generator: Optional[ConcreteDeliverableGenerator] = None


def get_deliverable_generator() -> ConcreteDeliverableGenerator:
    """Get singleton deliverable generator instance."""
    global _global_deliverable_generator
    if _global_deliverable_generator is None:
        _global_deliverable_generator = ConcreteDeliverableGenerator()
    return _global_deliverable_generator