"""
Tests for Domain Profiles and ChromaDB Integration
"""

import pytest
from backend.domain.profiles import (
    DomainProfile,
    DomainProfileRegistry,
    get_registry,
    set_registry,
    register_profile,
    get_profile,
    search_profiles,
)
from backend.domain.chroma_integration import (
    DomainChromaMemory,
    OllamaEmbeddingProvider,
    get_domain_chroma_memory,
    set_domain_chroma_memory,
)
from backend.domain.taxonomy import get_domain_by_id


class TestDomainProfile:
    """Test DomainProfile dataclass."""

    def test_profile_creation(self):
        """Test creating a domain profile."""
        profile = DomainProfile(
            domain_id="test-domain",
            category="test-category",
            name="Test Domain",
            concepts=("concept1", "concept2"),
            terminology=("term1", "term2"),
            principles=("principle1",),
            methods=("method1",),
            tools=("tool1",),
            standards=("standard1",),
            related_domains=("related1",),
            authoritative_sources=("https://example.com",),
            confidence=0.8,
            verification_status="verified"
        )

        assert profile.domain_id == "test-domain"
        assert profile.category == "test-category"
        assert profile.name == "Test Domain"
        assert len(profile.concepts) == 2
        assert profile.confidence == 0.8
        assert profile.verification_status == "verified"

    def test_profile_defaults(self):
        """Test default values."""
        profile = DomainProfile(
            domain_id="test",
            category="cat",
            name="Test"
        )

        assert profile.concepts == ()
        assert profile.confidence == 0.0
        assert profile.verification_status == "unverified"
        assert profile.embeddings is None

    def test_profile_to_dict(self):
        """Test serialization to dictionary."""
        profile = DomainProfile(
            domain_id="test",
            category="cat",
            name="Test",
            concepts=("a", "b"),
        )

        data = profile.to_dict()
        assert data["domain_id"] == "test"
        assert data["concepts"] == ["a", "b"]
        assert "created_at" in data
        assert "updated_at" in data

    def test_profile_from_dict(self):
        """Test deserialization from dictionary."""
        data = {
            "domain_id": "test",
            "category": "cat",
            "name": "Test",
            "concepts": ["a", "b"],
            "confidence": 0.9,
            "verification_status": "partial",
        }

        profile = DomainProfile.from_dict(data)
        assert profile.domain_id == "test"
        assert profile.concepts == ("a", "b")
        assert profile.confidence == 0.9
        assert profile.verification_status == "partial"

    def test_profile_get_text_for_embedding(self):
        """Test text generation for embeddings."""
        profile = DomainProfile(
            domain_id="test",
            category="cat",
            name="Test Domain",
            concepts=("concept1",),
            terminology=("term1",),
        )

        text = profile.get_text_for_embedding()
        assert "Test Domain" in text
        assert "concept1" in text
        assert "term1" in text
        assert "cat" in text

    def test_profile_calculate_completeness(self):
        """Test completeness calculation."""
        # Empty profile
        empty = DomainProfile(domain_id="e", category="c", name="E")
        assert empty.calculate_completeness() == 0.0

        # Full profile
        full = DomainProfile(
            domain_id="f", category="c", name="F",
            concepts=("c",), terminology=("t",), principles=("p",),
            methods=("m",), tools=("t",), standards=("s",),
            related_domains=("r",), authoritative_sources=("a",)
        )
        assert full.calculate_completeness() == 1.0

        # Half profile
        half = DomainProfile(
            domain_id="h", category="c", name="H",
            concepts=("c",), terminology=("t",), principles=("p",),
            methods=("m",), tools=(), standards=(),
            related_domains=(), authoritative_sources=()
        )
        assert half.calculate_completeness() == 0.5


class TestDomainProfileRegistry:
    """Test DomainProfileRegistry."""

    def setup_method(self):
        """Create fresh registry for each test."""
        self.registry = DomainProfileRegistry()

    def test_register_profile(self):
        """Test registering a profile."""
        profile = DomainProfile(
            domain_id="test-1",
            category="test",
            name="Test Domain 1",
            concepts=("concept1",),
        )

        result = self.registry.register_profile(profile)
        assert result is True

        retrieved = self.registry.get_profile("test-1")
        assert retrieved is not None
        assert retrieved.domain_id == "test-1"
        assert retrieved.name == "Test Domain 1"

    def test_register_invalid_profile(self):
        """Test rejecting invalid profiles."""
        # Missing domain_id
        profile = DomainProfile(domain_id="", category="c", name="N")
        assert self.registry.register_profile(profile) is False

        # Missing name
        profile = DomainProfile(domain_id="x", category="c", name="")
        assert self.registry.register_profile(profile) is False

    def test_get_profile(self):
        """Test retrieving a profile."""
        profile = DomainProfile(domain_id="get-test", category="c", name="Get Test")
        self.registry.register_profile(profile)

        retrieved = self.registry.get_profile("get-test")
        assert retrieved is not None
        assert retrieved.domain_id == "get-test"

        # Non-existent
        assert self.registry.get_profile("non-existent") is None

    def test_get_profile_by_name(self):
        """Test retrieving by name."""
        profile = DomainProfile(domain_id="name-test", category="c", name="Unique Name")
        self.registry.register_profile(profile)

        retrieved = self.registry.get_profile_by_name("Unique Name")
        assert retrieved is not None
        assert retrieved.domain_id == "name-test"

        # Case insensitive
        retrieved = self.registry.get_profile_by_name("unique name")
        assert retrieved is not None

    def test_list_profiles(self):
        """Test listing profiles."""
        self.registry.register_profile(DomainProfile(domain_id="a", category="cat1", name="A"))
        self.registry.register_profile(DomainProfile(domain_id="b", category="cat1", name="B"))
        self.registry.register_profile(DomainProfile(domain_id="c", category="cat2", name="C"))

        all_profiles = self.registry.list_profiles()
        assert len(all_profiles) == 3

        cat1_profiles = self.registry.list_profiles(category="cat1")
        assert len(cat1_profiles) == 2

        cat2_profiles = self.registry.list_profiles(category="cat2")
        assert len(cat2_profiles) == 1

    def test_search_profiles_keyword(self):
        """Test keyword search (fallback)."""
        self.registry.register_profile(DomainProfile(
            domain_id="ml-1", category="ai", name="Machine Learning",
            concepts=("neural networks", "training"), terminology=("epoch", "batch")
        ))
        self.registry.register_profile(DomainProfile(
            domain_id="web-1", category="se", name="Web Development",
            concepts=("http", "rest"), terminology=("api", "endpoint")
        ))

        results = self.registry.search_profiles("neural")
        assert len(results) == 1
        assert results[0].domain_id == "ml-1"

        results = self.registry.search_profiles("api")
        assert len(results) == 1
        assert results[0].domain_id == "web-1"

        results = self.registry.search_profiles("nonexistent")
        assert len(results) == 0

    def test_search_profiles_with_category_filter(self):
        """Test search with category filter."""
        self.registry.register_profile(DomainProfile(domain_id="a1", category="cat1", name="Alpha"))
        self.registry.register_profile(DomainProfile(domain_id="b1", category="cat2", name="Beta"))

        results = self.registry.search_profiles("Alpha", category="cat1")
        assert len(results) == 1
        assert results[0].domain_id == "a1"

        results = self.registry.search_profiles("Alpha", category="cat2")
        assert len(results) == 0

        # Search for "Beta" in cat2
        results = self.registry.search_profiles("Beta", category="cat2")
        assert len(results) == 1
        assert results[0].domain_id == "b1"

    def test_update_embeddings(self):
        """Test updating profile embeddings."""
        profile = DomainProfile(domain_id="embed-test", category="c", name="Embed Test")
        self.registry.register_profile(profile)

        embeddings = [0.1, 0.2, 0.3, 0.4, 0.5]
        result = self.registry.update_profile_embeddings("embed-test", embeddings)
        assert result is True

        updated = self.registry.get_profile("embed-test")
        assert updated.embeddings == embeddings

    def test_delete_profile(self):
        """Test deleting a profile."""
        profile = DomainProfile(domain_id="delete-test", category="c", name="Delete Test")
        self.registry.register_profile(profile)

        assert self.registry.get_profile("delete-test") is not None

        result = self.registry.delete_profile("delete-test")
        assert result is True
        assert self.registry.get_profile("delete-test") is None

        # Delete non-existent
        assert self.registry.delete_profile("non-existent") is False

    def test_get_stats(self):
        """Test registry statistics."""
        self.registry.register_profile(DomainProfile(domain_id="v1", category="c1", name="V1", verification_status="verified"))
        self.registry.register_profile(DomainProfile(domain_id="p1", category="c1", name="P1", verification_status="partial"))
        self.registry.register_profile(DomainProfile(domain_id="u1", category="c2", name="U1", verification_status="unverified"))

        stats = self.registry.get_stats()
        assert stats["total_profiles"] == 3
        assert stats["categories"] == 2
        assert stats["verified"] == 1
        assert stats["partial"] == 1
        assert stats["unverified"] == 1

    def test_export_import_profiles(self):
        """Test export and import."""
        self.registry.register_profile(DomainProfile(
            domain_id="exp-1", category="c", name="Export 1",
            concepts=("concept1",), confidence=0.9
        ))
        self.registry.register_profile(DomainProfile(
            domain_id="exp-2", category="c", name="Export 2",
            terminology=("term1",), confidence=0.5
        ))

        exported = self.registry.export_profiles()
        assert len(exported) == 2

        # Create new registry and import
        new_registry = DomainProfileRegistry()
        count = new_registry.import_profiles(exported)
        assert count == 2
        assert new_registry.get_profile("exp-1") is not None
        assert new_registry.get_profile("exp-2") is not None


class TestGlobalRegistry:
    """Test global registry functions."""

    def setup_method(self):
        """Reset global registry."""
        set_registry(DomainProfileRegistry())

    def test_global_functions(self):
        """Test global register/get/search."""
        register_profile(DomainProfile(domain_id="global-1", category="c", name="Global 1"))

        profile = get_profile("global-1")
        assert profile is not None
        assert profile.domain_id == "global-1"

        results = search_profiles("Global")
        assert len(results) == 1
        assert results[0].domain_id == "global-1"


class TestDomainChromaMemory:
    """Test ChromaDB integration (mocked)."""

    def test_chroma_memory_initialization(self):
        """Test ChromaMemory initialization without client."""
        memory = DomainChromaMemory()
        # Should not crash even without chromadb installed
        assert memory._collection is None
        assert memory._initialized is False

    def test_ollama_embedding_provider(self):
        """Test OllamaEmbeddingProvider creation."""
        provider = OllamaEmbeddingProvider(model="test-model", base_url="http://test:11434")
        assert provider.model == "test-model"
        assert provider.base_url == "http://test:11434"

    def test_get_domain_chroma_memory(self):
        """Test global chroma memory getter."""
        memory = get_domain_chroma_memory()
        assert isinstance(memory, DomainChromaMemory)

        # Second call returns same instance
        memory2 = get_domain_chroma_memory()
        assert memory is memory2


class TestIntegrationWithTaxonomy:
    """Test integration with domain taxonomy."""

    def setup_method(self):
        """Create fresh registry."""
        self.registry = DomainProfileRegistry()

    def test_create_profiles_for_all_domains(self):
        """Test creating profiles for taxonomy domains."""
        from backend.domain.taxonomy import DOMAIN_TAXONOMY, get_all_categories

        # Create basic profiles for a few domains
        for domain_id, domain in list(DOMAIN_TAXONOMY.items())[:5]:
            profile = DomainProfile(
                domain_id=domain.id,
                category=domain.category,
                name=domain.name,
                concepts=domain.keywords if domain.keywords else (),
            )
            self.registry.register_profile(profile)

        assert len(self.registry.list_profiles()) == 5

        # Verify they can be retrieved by domain_id
        for domain_id, domain in list(DOMAIN_TAXONOMY.items())[:5]:
            profile = self.registry.get_profile(domain_id)
            assert profile is not None
            assert profile.name == domain.name
            assert profile.category == domain.category

    def test_cross_domain_search(self):
        """Test searching across related domains."""
        # Register profiles from different categories
        self.registry.register_profile(DomainProfile(
            domain_id="cs-ml", category="computer-science-it", name="Machine Learning CS",
            concepts=("algorithms", "neural networks", "training")
        ))
        self.registry.register_profile(DomainProfile(
            domain_id="ai-ml", category="ai-data-science", name="Machine Learning AI",
            concepts=("deep learning", "neural networks", "models")
        ))
        self.registry.register_profile(DomainProfile(
            domain_id="se-ml", category="software-engineering", name="ML Engineering",
            concepts=("mlops", "deployment", "monitoring")
        ))

        # Search for neural networks - should find CS and AI
        results = self.registry.search_profiles("neural networks")
        domain_ids = {r.domain_id for r in results}
        assert "cs-ml" in domain_ids
        assert "ai-ml" in domain_ids
        # se-ml doesn't mention neural networks explicitly

        # Search with category filter
        results = self.registry.search_profiles("neural", category="ai-data-science")
        assert len(results) == 1
        assert results[0].domain_id == "ai-ml"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])