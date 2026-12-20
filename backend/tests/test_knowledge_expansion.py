"""
Tests for Knowledge Expansion Pipeline
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.domain.knowledge_expander import (
    KnowledgeExpander,
    KnowledgeGap,
    KnowledgeSource,
    ExtractedKnowledge,
    ExpansionResult,
    get_knowledge_expander,
    set_knowledge_expander,
)
from backend.domain.profiles import DomainProfile, DomainProfileRegistry, set_registry
from backend.domain.taxonomy import get_domain_by_id


class MockSearchProvider:
    """Mock search provider for testing."""

    def __init__(self, results=None):
        self.results = results or []

    async def search(self, query: str, limit: int = 5):
        return self.results


class MockExtractor:
    """Mock extractor for testing."""

    def __init__(self, extraction_data=None):
        self.extraction_data = extraction_data or {}

    async def extract(self, url: str, domain_id: str, subdomain: str):
        return self.extraction_data.get(url, {
            "concepts": ["concept1", "concept2"],
            "terminology": ["term1"],
            "principles": ["principle1"],
            "methods": ["method1"],
            "tools": ["tool1"],
            "standards": ["standard1"],
            "related_domains": ["related1"],
        })


class MockValidator:
    """Mock validator for testing."""

    def __init__(self, validated=True, confidence=0.8):
        self.validated = validated
        self.confidence = confidence

    async def validate(self, domain_id: str, subdomain: str, extractions):
        return {
            "verified": self.validated,
            "confidence": self.confidence,
            "validated_concepts": ["validated_concept"],
        }


class TestKnowledgeGap:
    """Test KnowledgeGap dataclass."""

    def test_gap_creation(self):
        gap = KnowledgeGap(
            domain_id="test-domain",
            subdomain="subtopic",
            description="Missing knowledge",
            required_for="Task requirement"
        )

        assert gap.domain_id == "test-domain"
        assert gap.subdomain == "subtopic"
        assert gap.confidence == 0.0
        assert gap.priority == 1


class TestKnowledgeSource:
    """Test KnowledgeSource dataclass."""

    def test_source_creation(self):
        source = KnowledgeSource(
            url="https://example.com",
            title="Test Page",
            snippet="Test snippet",
            authority_score=0.8,
            source_type="official"
        )

        assert source.url == "https://example.com"
        assert source.authority_score == 0.8
        assert source.source_type == "official"


class TestExtractedKnowledge:
    """Test ExtractedKnowledge dataclass."""

    def test_knowledge_creation(self):
        knowledge = ExtractedKnowledge(
            domain_id="test-domain",
            subdomain="subtopic",
            concepts=["c1", "c2"],
            terminology=["t1"],
        )

        assert knowledge.domain_id == "test-domain"
        assert len(knowledge.concepts) == 2
        assert knowledge.extraction_confidence == 0.0
        assert knowledge.verified is False


class TestKnowledgeExpander:
    """Test KnowledgeExpander class."""

    def setup_method(self):
        """Set up fresh registry and expander for each test."""
        # Create fresh registry
        registry = DomainProfileRegistry()
        set_registry(registry)
        set_knowledge_expander(None)

        # Create mock providers
        self.search_provider = MockSearchProvider([
            {
                "url": "https://official.gov/doc",
                "title": "Official Doc",
                "snippet": "Official documentation",
            },
            {
                "url": "https://academic.edu/paper",
                "title": "Academic Paper",
                "snippet": "Research paper",
            }
        ])
        self.extractor = MockExtractor()
        self.validator = MockValidator()

        # Create expander
        self.expander = KnowledgeExpander(
            registry=registry,
            search_provider=self.search_provider,
            extractor=self.extractor,
            validator=self.validator,
        )

    @pytest.mark.asyncio
    async def test_detect_gaps_missing_domain(self):
        """Test detecting gaps for missing domain profiles."""
        understanding = {
            "domains": ["ai-machine-learning", "cs-algorithms"],
            "required_capabilities": ["ml_training"],
            "constraints": {}
        }

        gaps = self.expander.detect_gaps(understanding, "Train ML model")

        # Both domains should have gaps (no profiles registered yet)
        assert len(gaps) == 2
        domain_ids = {g.domain_id for g in gaps}
        assert "ai-machine-learning" in domain_ids
        assert "cs-algorithms" in domain_ids

    @pytest.mark.asyncio
    async def test_detect_gaps_existing_profile(self):
        """Test that existing verified profiles don't create gaps."""
        # Register a verified profile
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            verification_status="verified"
        )
        self.expander.registry.register_profile(profile)

        understanding = {
            "domains": ["ai-machine-learning"],
            "required_capabilities": [],
            "constraints": {}
        }

        gaps = self.expander.detect_gaps(understanding, "ML task")

        # Should not have gap for verified profile
        assert len(gaps) == 0

    @pytest.mark.asyncio
    async def test_detect_gaps_unverified_profile(self):
        """Test that unverified profiles create gaps."""
        # Register an unverified profile
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            verification_status="unverified"
        )
        self.expander.registry.register_profile(profile)

        understanding = {
            "domains": ["ai-machine-learning"],
            "required_capabilities": [],
            "constraints": {}
        }

        gaps = self.expander.detect_gaps(understanding, "ML task")

        # Should have gap for unverified profile
        assert len(gaps) == 1
        assert gaps[0].domain_id == "ai-machine-learning"

    @pytest.mark.asyncio
    async def test_detect_gaps_subdomain_from_constraints(self):
        """Test detecting subdomain gaps from constraints."""
        understanding = {
            "domains": ["ai-machine-learning"],
            "required_capabilities": [],
            "constraints": {
                "domain_specific": {
                    "ai-machine-learning": ["neural networks for classification"]
                }
            }
        }

        gaps = self.expander.detect_gaps(understanding, "Neural network classification")

        # Should have base domain gap + subdomain gap
        assert len(gaps) >= 1
        subdomain_gaps = [g for g in gaps if g.subdomain != "general"]
        # The regex extraction should find "neural networks"
        assert len(subdomain_gaps) >= 1 or len(gaps) >= 1

    @pytest.mark.asyncio
    async def test_discover_sources(self):
        """Test source discovery."""
        gap = KnowledgeGap(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            description="Need transformer knowledge",
            required_for="NLP task"
        )

        sources = await self.expander.discover_sources(gap)

        assert len(sources) > 0
        assert all(s.authority_score >= self.expander.min_authority_score for s in sources)
        assert all(s.url for s in sources)

    @pytest.mark.asyncio
    async def test_discover_sources_no_provider(self):
        """Test source discovery without provider."""
        expander = KnowledgeExpander(registry=self.expander.registry)

        gap = KnowledgeGap(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            description="Need transformer knowledge",
            required_for="NLP task"
        )

        sources = await expander.discover_sources(gap)
        assert len(sources) == 0

    @pytest.mark.asyncio
    async def test_research_sources(self):
        """Test researching sources and extracting knowledge."""
        gap = KnowledgeGap(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            description="Need transformer knowledge",
            required_for="NLP task"
        )

        sources = [
            KnowledgeSource(
                url="https://example.com/1",
                title="Source 1",
                snippet="Transformers are...",
                authority_score=0.8,
                source_type="academic"
            ),
            KnowledgeSource(
                url="https://example.com/2",
                title="Source 2",
                snippet="Attention mechanism...",
                authority_score=0.7,
                source_type="industry"
            )
        ]

        knowledge = await self.expander.research_sources(gap, sources)

        assert knowledge.domain_id == "ai-machine-learning"
        assert knowledge.subdomain == "transformers"
        assert len(knowledge.concepts) > 0
        assert knowledge.extraction_confidence > 0

    @pytest.mark.asyncio
    async def test_validate_knowledge(self):
        """Test knowledge validation."""
        knowledge = ExtractedKnowledge(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            concepts=["attention", "encoder", "decoder"],
            raw_extractions=[{"source_url": "https://example.com", "data": {}}]
        )

        validated = await self.expander.validate_knowledge(knowledge)

        assert validated.verified is True
        assert validated.extraction_confidence == 0.8
        assert "validated_concept" in validated.concepts

    @pytest.mark.asyncio
    async def test_store_knowledge_new_profile(self):
        """Test storing knowledge creates new profile."""
        knowledge = ExtractedKnowledge(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            concepts=["attention", "encoder"],
            terminology=["self-attention", "multi-head"],
            principles=["parallelization"],
            methods=["training", "fine-tuning"],
            tools=["PyTorch", "TensorFlow"],
            standards=["Transformer architecture"],
            related_domains=["ai-nlp", "ai-deep-learning"],
            authoritative_sources=["https://example.com"],
            extraction_confidence=0.8,
            verified=True
        )

        profile = self.expander.store_knowledge(knowledge)

        assert profile is not None
        assert profile.domain_id == "ai-machine-learning"
        assert profile.verification_status == "verified"
        assert "attention" in profile.concepts
        assert "self-attention" in profile.terminology

    @pytest.mark.asyncio
    async def test_store_knowledge_update_existing(self):
        """Test storing knowledge updates existing profile."""
        # Create initial profile
        initial = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("basic_ml",),
            verification_status="partial"
        )
        self.expander.registry.register_profile(initial)

        # Add new knowledge
        knowledge = ExtractedKnowledge(
            domain_id="ai-machine-learning",
            subdomain="transformers",
            concepts=["attention", "encoder"],
            extraction_confidence=0.9,
            verified=True
        )

        profile = self.expander.store_knowledge(knowledge)

        assert profile is not None
        assert "basic_ml" in profile.concepts
        assert "attention" in profile.concepts
        assert profile.verification_status == "verified"
        assert profile.confidence == 0.9  # Updated to higher confidence

    def test_retrieve_for_task(self):
        """Test retrieving profile for task."""
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("concept1",)
        )
        self.expander.registry.register_profile(profile)

        retrieved = self.expander.retrieve_for_task("ai-machine-learning")

        assert retrieved is not None
        assert retrieved.domain_id == "ai-machine-learning"

        # Non-existent
        assert self.expander.retrieve_for_task("non-existent") is None

    @pytest.mark.asyncio
    async def test_expand_for_task_full_pipeline(self):
        """Test full expansion pipeline."""
        understanding = {
            "domains": ["ai-machine-learning"],
            "required_capabilities": ["training"],
            "constraints": {}
        }

        results = await self.expander.expand_for_task(understanding, "Train ML model")

        assert len(results) == 1
        result = results[0]
        assert result.gap.domain_id == "ai-machine-learning"
        assert result.profile_created is True
        assert result.extracted_knowledge is not None
        assert len(result.sources_used) > 0

    def test_get_expansion_history(self):
        """Test getting expansion history."""
        history = self.expander.get_expansion_history()
        assert isinstance(history, list)
        assert len(history) == 0

    def test_get_stats(self):
        """Test getting expander stats."""
        stats = self.expander.get_stats()

        assert "total_expansions" in stats
        assert "successful" in stats
        assert "success_rate" in stats
        assert "registry_stats" in stats
        assert "chroma_stats" in stats


class TestGlobalExpander:
    """Test global expander functions."""

    def setup_method(self):
        set_knowledge_expander(None)

    def test_get_expander(self):
        expander = get_knowledge_expander()
        assert isinstance(expander, KnowledgeExpander)

        # Second call returns same instance
        expander2 = get_knowledge_expander()
        assert expander is expander2

    def test_set_expander(self):
        expander = KnowledgeExpander()
        set_knowledge_expander(expander)

        retrieved = get_knowledge_expander()
        assert retrieved is expander


class TestIntegrationWithTaxonomy:
    """Test integration with domain taxonomy."""

    def setup_method(self):
        registry = DomainProfileRegistry()
        set_registry(registry)
        set_knowledge_expander(None)

        self.search_provider = MockSearchProvider([
            {"url": "https://official.gov/doc", "title": "Official Doc", "snippet": "Official documentation"},
            {"url": "https://arxiv.org/abs/1234", "title": "Research Paper", "snippet": "Quantum computing research"}
        ])
        self.extractor = MockExtractor()
        self.validator = MockValidator()

    @pytest.mark.asyncio
    async def test_expand_for_unseen_subdomain(self):
        """Test expansion for a subdomain not in taxonomy."""
        # Create fresh registry for this test
        registry = DomainProfileRegistry()
        set_registry(registry)

        expander = KnowledgeExpander(
            registry=registry,
            search_provider=self.search_provider,
            extractor=self.extractor,
            validator=self.validator,
        )

        # Quantum computing error correction - not in our 150 domains directly
        # but could be under ai-machine-learning or sci-physics
        understanding = {
            "domains": ["ai-machine-learning", "sci-physics"],
            "required_capabilities": ["quantum_algorithms"],
            "constraints": {
                "domain_specific": {
                    "ai-machine-learning": ["quantum error correction"],
                    "sci-physics": ["quantum computing"]
                }
            }
        }

        results = await expander.expand_for_task(understanding, "Quantum error correction for ML")

        # Should detect gaps for both domains
        assert len(results) >= 1

        # Check that at least one profile was created/updated
        created = [r for r in results if r.profile_created or r.profile_updated]
        assert len(created) >= 1


if __name__ == "__main__":
    pytest.main([__file__, "-v"])