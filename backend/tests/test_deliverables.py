"""
Tests for Deliverable Generation - Multi-format output generation.
"""

import json
import pytest
import base64
import csv
import io

from backend.deliverables.schemas import (
    DeliverableSpec,
    OutputFormat,
    MissingValuePolicy,
    CSVRenderOptions,
    JSONRenderOptions,
    MarkdownRenderOptions,
    PDFRenderOptions,
    HTMLRenderOptions,
    ExcelRenderOptions,
    RenderedDeliverable,
    ValidationResult,
)
from backend.deliverables.generator import ConcreteDeliverableGenerator, get_deliverable_generator
from backend.schemas.research import (
    ResearchReport,
    ResearchSource,
    ResearchClaim,
    SourceExcerpt,
    ContradictionRecord,
    ClaimStatus,
    EvidenceSupportType,
    ResearchSourceStatus,
)


def create_sample_report() -> ResearchReport:
    """Create a sample research report for testing."""
    sources = [
        ResearchSource(
            id="src_1",
            task_id="test_task",
            url="https://example.com/paper1",
            title="Transformer Architecture Paper",
            domain="example.com",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt="Transformers use self-attention mechanisms...",
            retrieved_at="2024-01-01T00:00:00Z",
        ),
        ResearchSource(
            id="src_2",
            task_id="test_task",
            url="https://example.com/paper2",
            title="Multi-Head Attention Study",
            domain="example.com",
            status=ResearchSourceStatus.RETRIEVED,
            raw_excerpt="Multi-head attention allows parallel processing...",
            retrieved_at="2024-01-01T01:00:00Z",
        ),
        ResearchSource(
            id="src_3",
            task_id="test_task",
            url="https://failed.com/paper3",
            title="Failed Retrieval",
            domain="failed.com",
            status=ResearchSourceStatus.FAILED,
            error_message="Timeout",
            retrieved_at="2024-01-01T02:00:00Z",
        ),
    ]

    claims = [
        ResearchClaim(
            id="claim_1",
            task_id="test_task",
            claim_text="Transformers use self-attention mechanisms for sequence processing",
            topic_key="transformer_architecture",
            support_type=EvidenceSupportType.DIRECT_EVIDENCE,
            verification_status=ClaimStatus.VERIFIED,
            supporting_source_ids=["src_1"],
            contradicting_source_ids=[],
            excerpts=[
                SourceExcerpt(
                    source_id="src_1",
                    url="https://example.com/paper1",
                    title="Transformer Architecture Paper",
                    retrieved_at="2024-01-01T00:00:00Z",
                    excerpt="Transformers use self-attention mechanisms to process sequences",
                    support_type=EvidenceSupportType.DIRECT_EVIDENCE,
                )
            ],
            created_at="2024-01-01T03:00:00Z",
        ),
        ResearchClaim(
            id="claim_2",
            task_id="test_task",
            claim_text="Multi-head attention improves model performance",
            topic_key="attention_mechanism",
            support_type=EvidenceSupportType.INFERENCE,
            verification_status=ClaimStatus.PARTIALLY_SUPPORTED,
            supporting_source_ids=["src_2"],
            contradicting_source_ids=[],
            excerpts=[
                SourceExcerpt(
                    source_id="src_2",
                    url="https://example.com/paper2",
                    title="Multi-Head Attention Study",
                    retrieved_at="2024-01-01T01:00:00Z",
                    excerpt="Multi-head attention allows the model to attend to different positions",
                    support_type=EvidenceSupportType.INFERENCE,
                )
            ],
            created_at="2024-01-01T03:00:00Z",
        ),
    ]

    contradictions = [
        ContradictionRecord(
            topic_key="performance_claim",
            description="Conflicting claims about attention performance",
            claim_a_text="Multi-head attention improves performance",
            claim_b_text="Single-head attention performs equally well",
            source_a_id="src_2",
            source_a_url="https://example.com/paper2",
            source_a_title="Multi-Head Attention Study",
            source_b_id="src_3",
            source_b_url="https://another.com/paper3",
            source_b_title="Single-Head Performance Analysis",
        ),
    ]

    return ResearchReport(
        id="report_1",
        task_id="test_task",
        research_question="How do transformer architectures work?",
        search_queries=["transformer architecture", "self-attention mechanism", "multi-head attention"],
        sources=sources,
        claims=claims,
        contradictions=contradictions,
        limitations=["Only 2 sources retrieved", "Limited to English papers"],
        summary_markdown="# Summary\nTransformers use self-attention...",
        metrics={"distinct_websites_inspected": 2, "total_sources": 3},
        generated_at="2024-01-01T04:00:00Z",
    )


class TestDeliverableSpec:
    """Test DeliverableSpec configuration."""

    def test_default_spec(self):
        """Test default deliverable spec."""
        spec = DeliverableSpec(format=OutputFormat.MARKDOWN)
        assert spec.format == OutputFormat.MARKDOWN
        assert spec.missing_value_policy == MissingValuePolicy.EXPLICIT_MISSING
        assert spec.include_citations is True
        assert spec.include_contradictions is True
        assert spec.include_limitations is True

    def test_custom_spec(self):
        """Test custom deliverable spec."""
        spec = DeliverableSpec(
            format=OutputFormat.CSV,
            missing_value_policy=MissingValuePolicy.OMIT,
            include_citations=False,
            include_contradictions=False,
            include_limitations=False,
        )
        assert spec.format == OutputFormat.CSV
        assert spec.missing_value_policy == MissingValuePolicy.OMIT
        assert spec.include_citations is False


class TestConcreteDeliverableGenerator:
    """Test the ConcreteDeliverableGenerator implementation."""

    def setup_method(self):
        """Set up fresh generator for each test."""
        self.generator = ConcreteDeliverableGenerator()
        self.report = create_sample_report()

    def test_get_supported_formats(self):
        """Test that all formats are supported."""
        formats = self.generator.get_supported_formats()
        assert OutputFormat.CSV in formats
        assert OutputFormat.JSON in formats
        assert OutputFormat.MARKDOWN in formats
        assert OutputFormat.PDF in formats
        assert OutputFormat.HTML in formats
        assert OutputFormat.EXCEL in formats

    @pytest.mark.asyncio
    async def test_generate_csv(self):
        """Test CSV generation."""
        spec = DeliverableSpec(format=OutputFormat.CSV)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.CSV
        assert deliverable.source_report_id == self.report.id
        assert deliverable.file_size_bytes > 0
        assert deliverable.checksum is not None
        assert deliverable.content

        # Parse CSV content
        reader = csv.DictReader(io.StringIO(deliverable.content))
        rows = list(reader)
        assert len(rows) == 2  # Two claims
        assert "claim_id" in rows[0]
        assert "claim_text" in rows[0]
        assert "verification_status" in rows[0]

    @pytest.mark.asyncio
    async def test_generate_csv_omit_policy(self):
        """Test CSV generation with OMIT policy."""
        spec = DeliverableSpec(
            format=OutputFormat.CSV,
            missing_value_policy=MissingValuePolicy.OMIT,
        )
        deliverable = await self.generator.generate(self.report, spec)
        assert deliverable.content  # Should still generate content

    @pytest.mark.asyncio
    async def test_generate_json(self):
        """Test JSON generation."""
        spec = DeliverableSpec(format=OutputFormat.JSON)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.JSON
        assert deliverable.content

        # Parse JSON content
        data = json.loads(deliverable.content)
        assert data["report_id"] == self.report.id
        assert data["research_question"] == self.report.research_question
        assert len(data["claims"]) == 2
        assert len(data["sources"]) == 3
        assert len(data["contradictions"]) == 1

    @pytest.mark.asyncio
    async def test_generate_json_without_citations(self):
        """Test JSON generation without citations."""
        spec = DeliverableSpec(
            format=OutputFormat.JSON,
            include_citations=False,
            include_contradictions=False,
        )
        deliverable = await self.generator.generate(self.report, spec)

        data = json.loads(deliverable.content)
        assert "excerpt" not in data["sources"][0]
        assert data["contradictions"] == []

    @pytest.mark.asyncio
    async def test_generate_markdown(self):
        """Test Markdown generation."""
        spec = DeliverableSpec(format=OutputFormat.MARKDOWN)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.MARKDOWN
        assert deliverable.content

        content = deliverable.content
        assert "Research Report:" in content
        assert self.report.research_question in content
        assert "## Claims" in content
        assert "## Contradictions" in content
        assert "## Sources" in content
        assert "Transformers use self-attention" in content

    @pytest.mark.asyncio
    async def test_generate_markdown_without_limitations(self):
        """Test Markdown generation without limitations."""
        spec = DeliverableSpec(
            format=OutputFormat.MARKDOWN,
            include_limitations=False,
        )
        deliverable = await self.generator.generate(self.report, spec)
        content = deliverable.content
        assert "Limitations" not in content

    @pytest.mark.asyncio
    async def test_generate_html(self):
        """Test HTML generation."""
        spec = DeliverableSpec(format=OutputFormat.HTML)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.HTML
        assert deliverable.content

        content = deliverable.content
        assert "<!DOCTYPE html>" in content
        assert "<html" in content
        assert self.report.research_question in content
        assert "<style>" in content
        assert "Research Report:" in content

    @pytest.mark.asyncio
    async def test_generate_pdf(self):
        """Test PDF generation (base64 encoded)."""
        spec = DeliverableSpec(format=OutputFormat.PDF)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.PDF
        assert deliverable.content

        # Verify it's valid base64
        pdf_bytes = base64.b64decode(deliverable.content)
        assert pdf_bytes.startswith(b"%PDF")  # PDF magic number
        assert deliverable.metadata.get("encoding") == "base64"
        assert deliverable.metadata.get("mime_type") == "application/pdf"

    @pytest.mark.asyncio
    async def test_generate_excel(self):
        """Test Excel generation (base64 encoded)."""
        spec = DeliverableSpec(format=OutputFormat.EXCEL)
        deliverable = await self.generator.generate(self.report, spec)

        assert isinstance(deliverable, RenderedDeliverable)
        assert deliverable.format == OutputFormat.EXCEL
        assert deliverable.content

        # Verify it's valid base64
        excel_bytes = base64.b64decode(deliverable.content)
        assert excel_bytes.startswith(b"PK")  # ZIP/Excel magic number
        assert deliverable.metadata.get("encoding") == "base64"

    @pytest.mark.asyncio
    async def test_generate_all_formats(self):
        """Test generating all supported formats."""
        for fmt in OutputFormat:
            spec = DeliverableSpec(format=fmt)
            deliverable = await self.generator.generate(self.report, spec)
            assert deliverable.format == fmt
            assert deliverable.content
            assert deliverable.file_size_bytes > 0

    def test_validate_output_json_valid(self):
        """Test JSON validation with valid output."""
        spec = DeliverableSpec(format=OutputFormat.JSON)
        deliverable = RenderedDeliverable(
            content=json.dumps({"claim_id": "1", "claim_text": "test"}),
            format=OutputFormat.JSON,
        )

        # Mock expected schema with required fields
        class MockField:
            def __init__(self, name, required):
                self.name = name
                self.required = required

        class MockSchema:
            fields = [MockField("claim_id", True), MockField("claim_text", True)]

        result = self.generator.validate_output(deliverable, MockSchema())
        assert result.is_valid is True
        assert len(result.errors) == 0

    def test_validate_output_json_missing_required(self):
        """Test JSON validation with missing required fields."""
        spec = DeliverableSpec(format=OutputFormat.JSON)
        deliverable = RenderedDeliverable(
            content=json.dumps({"claim_text": "test"}),  # Missing claim_id
            format=OutputFormat.JSON,
        )

        class MockField:
            def __init__(self, name, required):
                self.name = name
                self.required = required

        class MockSchema:
            fields = [MockField("claim_id", True), MockField("claim_text", True)]

        result = self.generator.validate_output(deliverable, MockSchema())
        assert result.is_valid is False
        assert "claim_id" in result.missing_required_fields

    def test_validate_output_csv(self):
        """Test CSV validation."""
        csv_content = "claim_id,claim_text\n1,test claim"
        deliverable = RenderedDeliverable(
            content=csv_content,
            format=OutputFormat.CSV,
        )

        class MockField:
            def __init__(self, name, required):
                self.name = name
                self.required = required

        class MockSchema:
            fields = [MockField("claim_id", True), MockField("claim_text", True)]

        result = self.generator.validate_output(deliverable, MockSchema())
        assert result.is_valid is True

    def test_validate_output_no_schema(self):
        """Test validation without schema."""
        deliverable = RenderedDeliverable(
            content="test content",
            format=OutputFormat.MARKDOWN,
        )
        result = self.generator.validate_output(deliverable, None)
        assert result.is_valid is True
        assert result.errors == []


class TestRenderOptions:
    """Test render options for each format."""

    def test_csv_options(self):
        """Test CSV render options."""
        opts = CSVRenderOptions(
            delimiter=";",
            include_header=False,
            quote_char="'",
            missing_value="N/A",
        )
        assert opts.delimiter == ";"
        assert opts.include_header is False
        assert opts.missing_value == "N/A"

    def test_json_options(self):
        """Test JSON render options."""
        opts = JSONRenderOptions(
            indent=4,
            sort_keys=False,
            missing_value="MISSING",
        )
        assert opts.indent == 4
        assert opts.sort_keys is False

    def test_markdown_options(self):
        """Test Markdown render options."""
        opts = MarkdownRenderOptions(
            table_format="grid",
            include_toc=False,
            citation_style="author-date",
        )
        assert opts.table_format == "grid"
        assert opts.include_toc is False

    def test_pdf_options(self):
        """Test PDF render options."""
        opts = PDFRenderOptions(
            page_size="Letter",
            font_size=12,
            include_toc=False,
        )
        assert opts.page_size == "Letter"
        assert opts.font_size == 12

    def test_html_options(self):
        """Test HTML render options."""
        opts = HTMLRenderOptions(
            theme="dark",
            include_css=False,
            table_sortable=False,
        )
        assert opts.theme == "dark"
        assert opts.include_css is False

    def test_excel_options(self):
        """Test Excel render options."""
        opts = ExcelRenderOptions(
            sheet_name="Data",
            freeze_header=False,
            column_width=30,
        )
        assert opts.sheet_name == "Data"
        assert opts.freeze_header is False


class TestGlobalInstance:
    """Test global instance function."""

    def test_get_deliverable_generator(self):
        """Test global instance retrieval."""
        gen1 = get_deliverable_generator()
        gen2 = get_deliverable_generator()
        assert gen1 is gen2  # Singleton
        assert isinstance(gen1, ConcreteDeliverableGenerator)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])