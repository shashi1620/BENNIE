"""
Tests for Domain Taxonomy
Validates 150 domains across 15 categories
"""

import pytest
from backend.domain.taxonomy import (
    DOMAIN_TAXONOMY,
    CATEGORY_DOMAINS,
    CATEGORY_METADATA,
    get_domain_by_id,
    get_domains_by_category,
    get_all_categories,
    get_category_metadata,
    search_domains,
    get_domain_count,
    get_category_count,
)


class TestDomainTaxonomy:
    """Test the domain taxonomy structure and counts."""

    def test_total_domain_count(self):
        """Verify exactly 150 domains exist."""
        assert get_domain_count() == 150

    def test_total_category_count(self):
        """Verify exactly 15 categories exist."""
        assert get_category_count() == 15

    def test_all_categories_present(self):
        """Verify all 15 expected categories are present."""
        expected_categories = {
            "computer-science-it",
            "software-engineering",
            "ai-data-science",
            "cybersecurity-networking",
            "electrical-electronics-engineering",
            "mechanical-automotive-engineering",
            "civil-engineering-architecture",
            "science-mathematics",
            "medicine-healthcare",
            "business-management",
            "finance-economics-accounting",
            "law-governance-public-policy",
            "education-research",
            "marketing-media-communication",
            "agriculture-environment-energy",
        }
        actual_categories = set(get_all_categories())
        assert actual_categories == expected_categories

    def test_category_domain_counts(self):
        """Verify each category has 10 domains."""
        for category in get_all_categories():
            domains = get_domains_by_category(category)
            assert len(domains) == 10, f"Category {category} has {len(domains)} domains, expected 10"

    def test_domain_ids_unique(self):
        """Verify all domain IDs are unique."""
        domain_ids = list(DOMAIN_TAXONOMY.keys())
        assert len(domain_ids) == len(set(domain_ids))

    def test_domain_structure(self):
        """Verify each domain has required fields."""
        for domain in DOMAIN_TAXONOMY.values():
            assert domain.id
            assert domain.name
            assert domain.category
            assert domain.category in CATEGORY_DOMAINS
            # description can be empty but should be string
            assert isinstance(domain.description, str)
            # keywords should be tuple
            assert isinstance(domain.keywords, tuple)

    def test_get_domain_by_id(self):
        """Test domain lookup by ID."""
        domain = get_domain_by_id("cs-algorithms")
        assert domain is not None
        assert domain.id == "cs-algorithms"
        assert domain.name == "Algorithms & Data Structures"
        assert domain.category == "computer-science-it"

        # Non-existent domain
        assert get_domain_by_id("non-existent") is None

    def test_get_domains_by_category(self):
        """Test domain retrieval by category."""
        cs_domains = get_domains_by_category("computer-science-it")
        assert len(cs_domains) == 10
        assert all(d.category == "computer-science-it" for d in cs_domains)

        # Non-existent category
        assert get_domains_by_category("non-existent") == []

    def test_get_category_metadata(self):
        """Test category metadata retrieval."""
        meta = get_category_metadata("computer-science-it")
        assert meta is not None
        assert meta["name"] == "Computer Science and IT"
        assert meta["icon"] == "cpu"

        assert get_category_metadata("non-existent") is None

    def test_search_domains(self):
        """Test domain search functionality."""
        # Search by name
        results = search_domains("machine learning")
        assert len(results) > 0
        assert any("machine learning" in d.name.lower() for d in results)

        # Search by keyword
        results = search_domains("algorithms")
        assert len(results) > 0

        # Search by partial name
        results = search_domains("computer")
        assert len(results) > 0

        # Non-matching query
        results = search_domains("xyzqwerty")
        assert len(results) == 0

    def test_search_limit(self):
        """Test search result limiting."""
        results = search_domains("engineering", limit=5)
        assert len(results) <= 5

    def test_category_domain_ids_mapping(self):
        """Test CATEGORY_DOMAINS mapping."""
        for category, domain_ids in CATEGORY_DOMAINS.items():
            assert len(domain_ids) == 10
            for did in domain_ids:
                assert did in DOMAIN_TAXONOMY
                assert DOMAIN_TAXONOMY[did].category == category

    def test_specific_domains_exist(self):
        """Test that key domains from each category exist."""
        key_domains = {
            "computer-science-it": ["cs-algorithms", "cs-programming-languages", "cs-distributed-systems"],
            "software-engineering": ["se-software-design", "se-testing-qa", "se-devops"],
            "ai-data-science": ["ai-machine-learning", "ai-deep-learning", "ai-nlp"],
            "cybersecurity-networking": ["sec-network-security", "sec-application-security", "sec-cryptography"],
            "electrical-electronics-engineering": ["ee-circuit-design", "ee-embedded-systems", "ee-signal-processing"],
            "mechanical-automotive-engineering": ["me-mechanics-materials", "me-thermodynamics", "me-robotics"],
            "civil-engineering-architecture": ["ce-structural-engineering", "ce-geotechnical", "ce-construction-management"],
            "science-mathematics": ["sci-physics", "sci-chemistry", "sci-mathematics"],
            "medicine-healthcare": ["med-clinical-medicine", "med-biomedical-engineering", "med-health-informatics"],
            "business-management": ["biz-strategy", "biz-operations", "biz-marketing"],
            "finance-economics-accounting": ["fin-corporate-finance", "fin-investments", "fin-fintech"],
            "law-governance-public-policy": ["law-corporate", "law-intellectual-property", "law-contracts"],
            "education-research": ["edu-pedagogy", "edu-curriculum", "edu-edtech"],
            "marketing-media-communication": ["mar-digital-marketing", "mar-brand-management", "mar-consumer-behavior"],
            "agriculture-environment-energy": ["ag-agronomy", "ag-soil-science", "ag-climate-science"],
        }

        for category, domain_ids in key_domains.items():
            for did in domain_ids:
                domain = get_domain_by_id(did)
                assert domain is not None, f"Domain {did} not found"
                assert domain.category == category, f"Domain {did} has wrong category"


class TestDomainTaxonomyIntegration:
    """Integration tests for taxonomy usage."""

    def test_cross_category_search(self):
        """Search should find domains across categories."""
        results = search_domains("security")
        categories = {d.category for d in results}
        # Should find in cybersecurity and possibly others
        assert "cybersecurity-networking" in categories

    def test_category_metadata_completeness(self):
        """All categories should have metadata."""
        for category in get_all_categories():
            meta = get_category_metadata(category)
            assert meta is not None
            assert "name" in meta
            assert "icon" in meta
            assert meta["name"]
            assert meta["icon"]

    def test_no_duplicate_names_within_category(self):
        """Domain names should be unique within a category."""
        for category in get_all_categories():
            domains = get_domains_by_category(category)
            names = [d.name for d in domains]
            assert len(names) == len(set(names)), f"Duplicate names in {category}"


if __name__ == "__main__":
    pytest.main([__file__, "-v"])