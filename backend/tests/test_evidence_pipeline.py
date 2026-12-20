"""
Tests for Evidence-Based Extraction & Research Pipeline
"""

import pytest
from backend.research.evidence_pipeline import (
    EvidencePipeline,
    Claim,
    ClaimType,
    Source,
    CredibilityLevel,
    VerificationStatus,
    ResearchResult,
    ExtractionResult,
    get_evidence_pipeline,
    set_evidence_pipeline,
)


class TestClaimType:
    """Test ClaimType enum."""

    def test_claim_type_values(self):
        assert ClaimType.FACTUAL.value == "factual"
        assert ClaimType.STATISTICAL.value == "statistical"
        assert ClaimType.PROCEDURAL.value == "procedural"
        assert ClaimType.DEFINITIONAL.value == "definitional"
        assert ClaimType.COMPARATIVE.value == "comparative"
        assert ClaimType.OPINION.value == "opinion"
        assert ClaimType.TECHNICAL.value == "technical"


class TestCredibilityLevel:
    """Test CredibilityLevel enum."""

    def test_credibility_values(self):
        assert CredibilityLevel.HIGH.value == "high"
        assert CredibilityLevel.MEDIUM.value == "medium"
        assert CredibilityLevel.LOW.value == "low"
        assert CredibilityLevel.QUESTIONABLE.value == "questionable"


class TestVerificationStatus:
    """Test VerificationStatus enum."""

    def test_verification_values(self):
        assert VerificationStatus.VERIFIED.value == "verified"
        assert VerificationStatus.CORROBORATED.value == "corroborated"
        assert VerificationStatus.SINGLE_SOURCE.value == "single_source"
        assert VerificationStatus.CONFLICTING.value == "conflicting"
        assert VerificationStatus.UNVERIFIED.value == "unverified"
        assert VerificationStatus.REFUTED.value == "refuted"


class TestSource:
    """Test Source dataclass."""

    def test_source_creation(self):
        source = Source(
            url="https://example.com/article",
            domain="example.com",
            title="Test Article",
            content_snippet="Test content",
            source_type="web",
            credibility_score=0.8,
            trust_indicators=["https", "reputable"],
        )

        assert source.url == "https://example.com/article"
        assert source.domain == "example.com"
        assert source.credibility_score == 0.8
        assert "https" in source.trust_indicators


class TestClaim:
    """Test Claim dataclass."""

    def test_claim_creation(self):
        source = Source(
            url="https://example.com",
            domain="example.com",
            title="Test",
            content_snippet="Content",
        )

        claim = Claim(
            text="Test claim about machine learning",
            claim_type=ClaimType.FACTUAL,
            source=source,
            confidence=0.9,
        )

        assert claim.text == "Test claim about machine learning"
        assert claim.claim_type == ClaimType.FACTUAL
        assert claim.confidence == 0.9
        assert claim.verification_status == VerificationStatus.UNVERIFIED
        assert claim.claim_id is not None


class TestEvidencePipeline:
    """Test EvidencePipeline class."""

    def setup_method(self):
        """Set up fresh pipeline for each test."""
        set_evidence_pipeline(None)
        self.pipeline = EvidencePipeline()

    def test_pipeline_creation(self):
        """Test pipeline initialization."""
        assert self.pipeline is not None
        assert self.pipeline.min_claim_length == 20
        assert self.pipeline.max_claims_per_source == 20

    def test_classify_source_type_official(self):
        """Test source type classification for official sources."""
        assert self.pipeline._classify_source_type("nist.gov") == "official"
        assert self.pipeline._classify_source_type("whitehouse.gov") == "official"
        assert self.pipeline._classify_source_type("defense.mil") == "official"

    def test_classify_source_type_academic(self):
        """Test source type classification for academic sources."""
        assert self.pipeline._classify_source_type("mit.edu") == "academic"
        assert self.pipeline._classify_source_type("stanford.edu") == "academic"
        assert self.pipeline._classify_source_type("arxiv.org") == "academic"
        assert self.pipeline._classify_source_type("pubmed.ncbi.nlm.nih.gov") == "academic"

    def test_classify_source_type_documentation(self):
        """Test source type classification for documentation."""
        assert self.pipeline._classify_source_type("docs.python.org") == "documentation"
        assert self.pipeline._classify_source_type("developer.mozilla.org") == "documentation"
        assert self.pipeline._classify_source_type("kubernetes.io") == "documentation"
        assert self.pipeline._classify_source_type("terraform.io") == "documentation"

    def test_classify_source_type_news(self):
        """Test source type classification for news."""
        assert self.pipeline._classify_source_type("reuters.com") == "news"
        assert self.pipeline._classify_source_type("bbc.com") == "news"
        assert self.pipeline._classify_source_type("techcrunch.com") == "news"

    def test_classify_source_type_forum(self):
        """Test source type classification for forums."""
        assert self.pipeline._classify_source_type("stackoverflow.com") == "forum"
        assert self.pipeline._classify_source_type("reddit.com") == "forum"
        assert self.pipeline._classify_source_type("github.com") == "forum"

    def test_classify_source_type_social(self):
        """Test source type classification for social media."""
        assert self.pipeline._classify_source_type("twitter.com") == "social"
        assert self.pipeline._classify_source_type("linkedin.com") == "social"
        assert self.pipeline._classify_source_type("facebook.com") == "social"

    def test_classify_source_type_web(self):
        """Test source type classification for general web."""
        assert self.pipeline._classify_source_type("example.com") == "web"
        assert self.pipeline._classify_source_type("blog.example.com") == "web"

    def test_create_source(self):
        """Test source creation."""
        source = self.pipeline._create_source("https://arxiv.org/abs/2301.00001", "machine learning")

        assert source is not None
        assert source.url == "https://arxiv.org/abs/2301.00001"
        assert source.domain == "arxiv.org"
        assert source.source_type == "academic"
        assert source.credibility_score == 0.9
        assert "academic" in source.trust_indicators or "preprint_repository" in source.trust_indicators

    def test_classify_claim_statistical(self):
        """Test claim classification for statistical claims."""
        claim_text = "Performance increased by 25% over the baseline"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.STATISTICAL

        claim_text = "The model achieves 95% accuracy on the test set"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.STATISTICAL

        claim_text = "Training time reduced by 50% compared to previous version"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.STATISTICAL

    def test_classify_claim_procedural(self):
        """Test claim classification for procedural claims."""
        claim_text = "Step 1: Initialize the model with random weights"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.PROCEDURAL

        claim_text = "How to train a neural network: first prepare data, then define architecture"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.PROCEDURAL

    def test_classify_claim_definitional(self):
        """Test claim classification for definitional claims."""
        claim_text = "Machine learning is defined as a field of study that gives computers the ability to learn"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.DEFINITIONAL

        claim_text = "The term 'overfitting' refers to when a model learns training data too well"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.DEFINITIONAL

    def test_classify_claim_comparative(self):
        """Test claim classification for comparative claims."""
        claim_text = "Transformer models are better than RNNs for long sequences"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.COMPARATIVE

        claim_text = "Compared to BERT, GPT uses decoder-only architecture"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.COMPARATIVE

    def test_classify_claim_technical(self):
        """Test claim classification for technical claims."""
        claim_text = "The API version 2.1 supports batch processing"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.TECHNICAL

        claim_text = "PyTorch framework requires CUDA for GPU acceleration"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.TECHNICAL

    def test_classify_claim_factual_default(self):
        """Test default factual classification."""
        claim_text = "The conference was held in San Francisco in 2023"
        claim_type = self.pipeline._classify_claim(claim_text)
        assert claim_type == ClaimType.FACTUAL

    def test_extract_entities(self):
        """Test entity extraction from claims."""
        text = "TransformerModel uses AttentionMechanism for sequence processing"
        entities = self.pipeline._extract_entities(text)

        assert "TransformerModel" in entities
        assert "AttentionMechanism" in entities

        text = "The BERT model and GPT model are both transformers"
        entities = self.pipeline._extract_entities(text)
        assert "BERT" in entities or "GPT" in entities

    def test_extract_from_source(self):
        """Test extraction from a source."""
        source = Source(
            url="https://arxiv.org/abs/2301.00001",
            domain="arxiv.org",
            title="Test Paper",
            content_snippet="Machine learning research paper",
            source_type="academic",
            credibility_score=0.9,
        )

        result = self.pipeline._extract_from_source(source, "machine learning transformers")

        assert result.success is True
        assert len(result.claims) > 0
        assert result.url == source.url

        # Check claims have proper structure
        for claim in result.claims:
            assert claim.text is not None
            assert len(claim.text) >= self.pipeline.min_claim_length
            assert claim.claim_type is not None
            assert claim.source == source
            assert claim.confidence > 0

    def test_verify_claims(self):
        """Test claim verification."""
        # Create sources with different credibility
        high_cred_source = Source(
            url="https://arxiv.org/1",
            domain="arxiv.org",
            title="High Cred",
            content_snippet="Content",
            source_type="academic",
            credibility_score=0.9,
        )

        low_cred_source = Source(
            url="https://blog.example.com/1",
            domain="blog.example.com",
            title="Low Cred",
            content_snippet="Content",
            source_type="web",
            credibility_score=0.3,
        )

        claim = Claim(
            text="Transformers improve performance by 25% over RNNs",
            claim_type=ClaimType.STATISTICAL,
            source=high_cred_source,
        )

        verified = self.pipeline._verify_claims([claim], [high_cred_source, low_cred_source])

        assert len(verified) == 1
        verified_claim = verified[0]
        assert verified_claim.verification_status in [
            VerificationStatus.VERIFIED,
            VerificationStatus.CORROBORATED,
            VerificationStatus.SINGLE_SOURCE,
        ]
        assert verified_claim.confidence > 0

    def test_synthesize_findings(self):
        """Test findings synthesis."""
        source = Source(
            url="https://example.com",
            domain="example.com",
            title="Test",
            content_snippet="Content",
            credibility_score=0.8,
        )

        claims = [
            Claim(
                text="Transformers improve performance by 25%",
                claim_type=ClaimType.STATISTICAL,
                source=source,
                verification_status=VerificationStatus.VERIFIED,
                confidence=0.9,
            ),
            Claim(
                text="The attention mechanism enables parallel processing",
                claim_type=ClaimType.TECHNICAL,
                source=source,
                verification_status=VerificationStatus.CORROBORATED,
                confidence=0.7,
            ),
        ]

        summary = self.pipeline._synthesize_findings(claims, "transformer performance")

        assert "transformer performance" in summary.lower()
        assert "verified claims" in summary.lower()
        assert "statistical" in summary.lower()
        assert "technical" in summary.lower()

    def test_identify_gaps(self):
        """Test gap identification."""
        source = Source(
            url="https://example.com",
            domain="example.com",
            title="Test",
            content_snippet="Content",
            credibility_score=0.8,
        )

        # Only factual claims - should identify gaps
        claims = [
            Claim(
                text="This is a factual claim about something",
                claim_type=ClaimType.FACTUAL,
                source=source,
                verification_status=VerificationStatus.VERIFIED,
                confidence=0.9,
            ),
        ]

        gaps = self.pipeline._identify_gaps(claims, "test query")

        assert len(gaps) > 0
        gap_text = " ".join(gaps).lower()
        assert "statistical" in gap_text or "procedural" in gap_text or "comparative" in gap_text

    def test_calculate_overall_confidence(self):
        """Test overall confidence calculation."""
        source = Source(
            url="https://example.com",
            domain="example.com",
            title="Test",
            content_snippet="Content",
            credibility_score=0.8,
        )

        # All verified claims
        claims = [
            Claim(
                text="Verified claim 1",
                claim_type=ClaimType.FACTUAL,
                source=source,
                verification_status=VerificationStatus.VERIFIED,
                confidence=0.9,
            ),
            Claim(
                text="Corroborated claim 2",
                claim_type=ClaimType.FACTUAL,
                source=source,
                verification_status=VerificationStatus.CORROBORATED,
                confidence=0.7,
            ),
        ]

        confidence = self.pipeline._calculate_overall_confidence(claims)
        assert confidence > 0.7

        # Unverified claims
        unverified_claims = [
            Claim(
                text="Unverified claim",
                claim_type=ClaimType.FACTUAL,
                source=source,
                verification_status=VerificationStatus.UNVERIFIED,
                confidence=0.1,
            ),
        ]

        low_confidence = self.pipeline._calculate_overall_confidence(unverified_claims)
        assert low_confidence < 0.5

    def test_research_pipeline(self):
        """Test full research pipeline."""
        result = self.pipeline.research(
            query="transformer architecture attention mechanism",
            domain_id="ai-machine-learning",
            max_sources=3,
            max_claims=10,
        )

        assert isinstance(result, ResearchResult)
        assert result.query == "transformer architecture attention mechanism"
        assert result.domain == "ai-machine-learning"
        assert len(result.claims) > 0
        assert len(result.sources) > 0
        assert result.summary != ""
        assert result.confidence >= 0
        assert result.duration_seconds >= 0

    def test_research_with_unknown_domain(self):
        """Test research with unknown domain."""
        result = self.pipeline.research(
            query="general topic",
            domain_id="non-existent",
            max_sources=2,
        )

        assert isinstance(result, ResearchResult)
        assert result.domain == "non-existent"
        assert len(result.sources) > 0


class TestGlobalPipeline:
    """Test global pipeline functions."""

    def setup_method(self):
        set_evidence_pipeline(None)

    def test_get_pipeline(self):
        pipeline = get_evidence_pipeline()
        assert isinstance(pipeline, EvidencePipeline)

        pipeline2 = get_evidence_pipeline()
        assert pipeline is pipeline2

    def test_set_pipeline(self):
        pipeline = EvidencePipeline()
        set_evidence_pipeline(pipeline)

        retrieved = get_evidence_pipeline()
        assert retrieved is pipeline


class TestSourceTypeCredibility:
    """Test source type credibility mapping."""

    def test_credibility_ordering(self):
        pipeline = EvidencePipeline()

        # Official should be highest
        assert pipeline.SOURCE_TYPE_CREDIBILITY["official"] > pipeline.SOURCE_TYPE_CREDIBILITY["academic"]

        # Academic should be higher than documentation
        assert pipeline.SOURCE_TYPE_CREDIBILITY["academic"] > pipeline.SOURCE_TYPE_CREDIBILITY["documentation"]

        # Documentation higher than news
        assert pipeline.SOURCE_TYPE_CREDIBILITY["documentation"] > pipeline.SOURCE_TYPE_CREDIBILITY["news"]

        # News higher than web
        assert pipeline.SOURCE_TYPE_CREDIBILITY["news"] > pipeline.SOURCE_TYPE_CREDIBILITY["web"]

        # Web higher than forum
        assert pipeline.SOURCE_TYPE_CREDIBILITY["web"] > pipeline.SOURCE_TYPE_CREDIBILITY["forum"]

        # Forum higher than social
        assert pipeline.SOURCE_TYPE_CREDIBILITY["forum"] > pipeline.SOURCE_TYPE_CREDIBILITY["social"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])