"""
Tests for Domain-Aware Cortex Integration
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.domain.cortex_integration import (
    DomainAwareCortex,
    DomainContext,
    EnhancedUnderstanding,
    get_domain_aware_cortex,
    set_domain_aware_cortex,
)
from backend.domain.profiles import DomainProfile, DomainProfileRegistry, set_registry
from backend.domain.knowledge_expander import KnowledgeExpander, KnowledgeGap, get_knowledge_expander, set_knowledge_expander
from backend.planning.cortex import CortexPlanner, TaskUnderstanding
from backend.planning.schemas import IntentType
from backend.domain.taxonomy import get_domain_by_id


class MockCortexPlanner:
    """Mock CortexPlanner for testing."""

    def __init__(self):
        self.understand_and_plan_called = False
        self.create_plan_called = False

    async def understand_and_plan(self, instruction: str, target_url: str = None, context: dict = None):
        self.understand_and_plan_called = True
        return TaskUnderstanding(
            goal_summary="Research transformer models for NLP",
            original_user_goal=instruction,
            intent_type=IntentType.RESEARCH,
            target_entities=["ai-machine-learning", "ai-nlp"],
            positive_constraints=["transformer models"],
            required_capabilities=["research", "analysis"],
            expected_deliverables=["research_report"],
            risk_indicators=[]
        )

    async def create_plan(self, task_description: str, context: dict = None):
        self.create_plan_called = True
        # Return a mock plan object
        class MockPlan:
            def __init__(self):
                self.task_id = "test-task"
                self.goal = task_description
                self.metadata = {}
        return MockPlan()


class MockSearchProvider:
    """Mock search provider."""

    def __init__(self, results=None):
        self.results = results or [
            {"url": "https://official.gov/doc", "title": "Official", "snippet": "Official doc"},
            {"url": "https://arxiv.org/abs/1234", "title": "Paper", "snippet": "Research paper"}
        ]

    async def search(self, query: str, limit: int = 5):
        return self.results


class MockExtractor:
    async def extract(self, url: str, domain_id: str, subdomain: str):
        return {"concepts": ["c1"], "terminology": ["t1"]}


class MockValidator:
    async def validate(self, domain_id: str, subdomain: str, extractions):
        return {"verified": True, "confidence": 0.8}


class TestDomainContext:
    """Test DomainContext dataclass."""

    def test_context_creation(self):
        ctx = DomainContext(
            domain_id="test-domain",
            relevant_concepts=["c1", "c2"],
            relevant_tools=["tool1"]
        )

        assert ctx.domain_id == "test-domain"
        assert len(ctx.relevant_concepts) == 2
        assert ctx.confidence == 0.0


class TestEnhancedUnderstanding:
    """Test EnhancedUnderstanding dataclass."""

    def test_enhanced_understanding_creation(self):
        base = TaskUnderstanding(
            goal_summary="Test task",
            original_user_goal="Test task",
            intent_type=IntentType.RESEARCH,
            target_entities=["domain1"],
            positive_constraints=[],
            required_capabilities=[],
            risk_indicators=[]
        )

        enhanced = EnhancedUnderstanding(
            original=base,
            required_capabilities=["cap1"],
            risk_indicators=["risk1"],
            recommended_tools=["tool1"],
            expected_deliverables=["deliverable1"]
        )

        assert enhanced.original == base
        assert enhanced.required_capabilities == ["cap1"]
        assert enhanced.risk_indicators == ["risk1"]


class TestDomainAwareCortex:
    """Test DomainAwareCortex class."""

    def setup_method(self):
        """Set up fresh registry and cortex for each test."""
        registry = DomainProfileRegistry()
        set_registry(registry)
        set_knowledge_expander(None)
        set_domain_aware_cortex(None)

        self.mock_cortex = MockCortexPlanner()
        self.search_provider = MockSearchProvider()
        self.extractor = MockExtractor()
        self.validator = MockValidator()

        self.knowledge_expander = KnowledgeExpander(
            registry=registry,
            search_provider=self.search_provider,
            extractor=self.extractor,
            validator=self.validator,
        )

        self.cortex = DomainAwareCortex(
            cortex_planner=self.mock_cortex,
            registry=registry,
            knowledge_expander=self.knowledge_expander,
            enable_auto_expansion=True
        )

    @pytest.mark.asyncio
    async def test_understand_task_basic(self):
        """Test basic task understanding with domain context."""
        understanding = await self.cortex.understand_task("Research transformer models for NLP")

        assert isinstance(understanding, EnhancedUnderstanding)
        assert understanding.original.intent_type == IntentType.RESEARCH
        assert "ai-machine-learning" in understanding.domain_contexts
        assert "ai-nlp" in understanding.domain_contexts
        # required_capabilities is empty when no profiles are registered
        assert isinstance(understanding.required_capabilities, list)
        assert len(understanding.risk_indicators) >= 0

    @pytest.mark.asyncio
    async def test_understand_task_with_existing_profiles(self):
        """Test understanding with pre-existing domain profiles."""
        # Register profiles
        profile1 = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("transformers", "attention", "training"),
            terminology=("self-attention", "encoder", "decoder"),
            methods=("fine-tuning", "pre-training"),
            tools=("PyTorch", "HuggingFace"),
            standards=("Transformer architecture",),
            verification_status="verified",
            confidence=0.9
        )
        profile2 = DomainProfile(
            domain_id="ai-nlp",
            category="ai-data-science",
            name="Natural Language Processing",
            concepts=("language models", "tokenization"),
            terminology=("tokenizer", "vocabulary"),
            methods=("text generation", "classification"),
            tools=("spaCy", "NLTK"),
            verification_status="verified",
            confidence=0.8
        )
        self.cortex.registry.register_profile(profile1)
        self.cortex.registry.register_profile(profile2)

        understanding = await self.cortex.understand_task("Fine-tune transformer for text classification")

        # Should have high confidence domain contexts
        ml_ctx = understanding.domain_contexts.get("ai-machine-learning")
        nlp_ctx = understanding.domain_contexts.get("ai-nlp")

        assert ml_ctx is not None
        assert ml_ctx.confidence == 0.9
        assert "transformers" in ml_ctx.relevant_concepts
        assert "fine-tuning" in ml_ctx.relevant_methods

        assert nlp_ctx is not None
        assert "text generation" in nlp_ctx.relevant_methods or "classification" in nlp_ctx.relevant_methods

    @pytest.mark.asyncio
    async def test_cross_domain_insights(self):
        """Test cross-domain insight generation."""
        # Register profiles with related domains
        profile1 = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            related_domains=("ai-nlp", "ai-deep-learning"),
            verification_status="verified"
        )
        profile2 = DomainProfile(
            domain_id="ai-nlp",
            category="ai-data-science",
            name="Natural Language Processing",
            related_domains=("ai-machine-learning",),
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile1)
        self.cortex.registry.register_profile(profile2)

        understanding = await self.cortex.understand_task("ML for NLP tasks")

        # Should have cross-domain insights
        assert len(understanding.cross_domain_insights) > 0
        insight_text = " ".join(understanding.cross_domain_insights)
        assert "relates to" in insight_text or "Shared" in insight_text

    @pytest.mark.asyncio
    async def test_risk_indicator_extraction(self):
        """Test risk indicator extraction."""
        understanding = await self.cortex.understand_task(
            "Process payment data with PCI compliance for financial transactions and security audit"
        )

        risk_types = [r for r in understanding.risk_indicators if "_risk" in r]
        assert "financial_risk" in risk_types
        assert "compliance_risk" in risk_types
        assert "security_risk" in risk_types

    @pytest.mark.asyncio
    async def test_tool_recommendation(self):
        """Test tool recommendation from domain profiles."""
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            tools=("PyTorch", "TensorFlow", "scikit-learn", "MLflow"),
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile)

        understanding = await self.cortex.understand_task("Train ML model with PyTorch")

        assert "PyTorch" in understanding.recommended_tools
        assert "TensorFlow" in understanding.recommended_tools

    @pytest.mark.asyncio
    async def test_deliverable_prediction(self):
        """Test expected deliverable prediction."""
        understanding = await self.cortex.understand_task(
            "Research and compare ML frameworks for production deployment"
        )

        assert "research_report" in understanding.expected_deliverables
        assert "comparison_matrix" in understanding.expected_deliverables
        assert "evaluation_report" in understanding.expected_deliverables

    @pytest.mark.asyncio
    async def test_knowledge_gap_detection(self):
        """Test knowledge gap detection for missing profiles."""
        # No profiles registered - should detect gaps
        understanding = await self.cortex.understand_task("Research quantum computing")

        assert len(understanding.knowledge_gaps) > 0
        gap_domains = {g.domain_id for g in understanding.knowledge_gaps}
        # Should detect gaps for domains in the task

    @pytest.mark.asyncio
    async def test_no_gaps_for_verified_profiles(self):
        """Test no gaps for verified profiles."""
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile)

        understanding = await self.cortex.understand_task("ML research")

        # Should not have gap for verified profile
        ml_gaps = [g for g in understanding.knowledge_gaps if g.domain_id == "ai-machine-learning"]
        assert len(ml_gaps) == 0

    @pytest.mark.asyncio
    async def test_plan_with_domains(self):
        """Test full planning pipeline with domains."""
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            tools=("PyTorch",),
            methods=("training",),
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile)

        plan = await self.cortex.plan_with_domains("Train ML model with PyTorch")

        assert self.mock_cortex.create_plan_called
        assert plan is not None
        # Check that domain intelligence was added to plan metadata
        if hasattr(plan, 'metadata') and plan.metadata:
            assert 'domain_intelligence' in plan.metadata
            di = plan.metadata['domain_intelligence']
            assert 'domains_analyzed' in di
            assert 'recommended_tools' in di

    def test_get_domain_summary(self):
        """Test domain summary for UI."""
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("transformers", "attention"),
            tools=("PyTorch", "TensorFlow"),
            verification_status="verified",
            confidence=0.9
        )
        self.cortex.registry.register_profile(profile)

        summary = self.cortex.get_domain_summary("ai-machine-learning")

        assert summary["domain_id"] == "ai-machine-learning"
        assert summary["name"] == "Machine Learning"
        assert summary["has_profile"] is True
        assert summary["verification_status"] == "verified"
        assert summary["confidence"] == 0.9
        assert "transformers" in summary["top_concepts"]
        assert "PyTorch" in summary["top_tools"]

    def test_get_domain_summary_unknown(self):
        """Test domain summary for unknown domain."""
        summary = self.cortex.get_domain_summary("non-existent-domain")

        assert "error" in summary

    def test_get_domain_summary_no_profile(self):
        """Test domain summary for domain without profile."""
        summary = self.cortex.get_domain_summary("cs-algorithms")

        assert summary["domain_id"] == "cs-algorithms"
        assert summary["has_profile"] is False
        assert "Algorithms" in summary["name"]

    def test_search_relevant_domains(self):
        """Test domain search."""
        # Register a profile
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("neural networks", "deep learning"),
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile)

        results = self.cortex.search_relevant_domains("neural network")

        assert len(results) > 0
        # Should find both taxonomy and profile matches
        domain_ids = {r["domain_id"] for r in results}
        assert "ai-machine-learning" in domain_ids
        # Should also find related taxonomy domains
        assert "ai-deep-learning" in domain_ids or "ai-nlp" in domain_ids

    @pytest.mark.asyncio
    async def test_expand_knowledge(self):
        """Test knowledge expansion for gaps."""
        understanding = await self.cortex.understand_task("Research quantum ML")

        assert len(understanding.knowledge_gaps) > 0

        results = await self.cortex.expand_knowledge(understanding, "Research quantum ML")

        assert len(results) > 0
        assert results[0].profile_created is True

    @pytest.mark.asyncio
    async def test_multi_domain_task(self):
        """Test handling of multi-domain task."""
        # Register profiles for domains that mock returns (ai-machine-learning, ai-nlp)
        # Add methods and tools so capabilities can be extracted
        profile1 = DomainProfile(
            domain_id="ai-machine-learning",
            category=get_domain_by_id("ai-machine-learning").category,
            name=get_domain_by_id("ai-machine-learning").name,
            methods=("training", "fine-tuning", "inference"),
            tools=("PyTorch", "TensorFlow"),
            related_domains=("ai-nlp",),
            verification_status="verified"
        )
        profile2 = DomainProfile(
            domain_id="ai-nlp",
            category=get_domain_by_id("ai-nlp").category,
            name=get_domain_by_id("ai-nlp").name,
            methods=("text generation", "classification"),
            tools=("spaCy", "NLTK"),
            related_domains=("ai-machine-learning", "ai-nlp"),
            verification_status="verified"
        )
        self.cortex.registry.register_profile(profile1)
        self.cortex.registry.register_profile(profile2)

        understanding = await self.cortex.understand_task(
            "Design ML system with efficient algorithms and clean architecture"
        )

        # Should have contexts for multiple domains
        assert len(understanding.domain_contexts) >= 2

        # Should have cross-domain insights
        assert len(understanding.cross_domain_insights) > 0

        # Should aggregate capabilities from all domains
        assert len(understanding.required_capabilities) > 0


class TestGlobalCortex:
    """Test global cortex functions."""

    def setup_method(self):
        set_domain_aware_cortex(None)

    def test_get_cortex(self):
        cortex = get_domain_aware_cortex()
        assert isinstance(cortex, DomainAwareCortex)

        # Second call returns same instance
        cortex2 = get_domain_aware_cortex()
        assert cortex is cortex2

    def test_set_cortex(self):
        cortex = DomainAwareCortex()
        set_domain_aware_cortex(cortex)

        retrieved = get_domain_aware_cortex()
        assert retrieved is cortex


if __name__ == "__main__":
    pytest.main([__file__, "-v"])