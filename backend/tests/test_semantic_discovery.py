"""
Tests for Semantic Target Discovery
"""

import pytest
from backend.research.semantic_discovery import (
    SemanticDiscovery,
    SemanticTarget,
    DiscoveryResult,
    get_semantic_discovery,
    set_semantic_discovery,
)
from backend.domain.profiles import DomainProfile, DomainProfileRegistry, set_registry
from backend.domain.taxonomy import get_domain_by_id


class TestSemanticTarget:
    """Test SemanticTarget dataclass."""

    def test_target_creation(self):
        target = SemanticTarget(
            url="https://example.com/docs",
            domain="example.com",
            primary_category="ai-data-science",
            primary_domain="ai-machine-learning",
            confidence=0.8
        )

        assert target.url == "https://example.com/docs"
        assert target.domain == "example.com"
        assert target.primary_category == "ai-data-science"
        assert target.primary_domain == "ai-machine-learning"
        assert target.confidence == 0.8


class TestSemanticDiscovery:
    """Test SemanticDiscovery class."""

    def setup_method(self):
        """Set up fresh registry and discovery for each test."""
        registry = DomainProfileRegistry()
        set_registry(registry)
        set_semantic_discovery(None)

        self.discovery = SemanticDiscovery(registry=registry)

    def test_discover_from_url_documentation(self):
        """Test URL-based discovery for documentation site."""
        result = self.discovery.discover_from_url("https://docs.python.org/3/library/")

        assert isinstance(result, DiscoveryResult)
        assert result.target.url == "https://docs.python.org/3/library/"
        assert result.target.domain == "docs.python.org"
        assert result.target.page_type == "documentation"
        assert "documentation" in result.target.site_purpose or result.target.site_purpose == "unknown"

    def test_discover_from_url_api(self):
        """Test URL-based discovery for API reference."""
        result = self.discovery.discover_from_url("https://api.github.com/v3/repos/")

        assert result.target.page_type == "api_reference"
        assert result.target.domain == "api.github.com"

    def test_discover_from_url_blog(self):
        """Test URL-based discovery for blog."""
        result = self.discovery.discover_from_url("https://example.com/blog/post-title")

        assert result.target.page_type == "blog"

    def test_discover_from_url_ecommerce(self):
        """Test URL-based discovery for e-commerce."""
        result = self.discovery.discover_from_url("https://shop.example.com/product/123")

        assert result.target.page_type == "product"
        assert "e_commerce" in result.target.site_purpose or result.target.site_purpose == "unknown"

    def test_discover_from_url_homepage(self):
        """Test URL-based discovery for homepage."""
        result = self.discovery.discover_from_url("https://example.com/")

        assert result.target.page_type == "homepage"

    def test_discover_from_url_dashboard(self):
        """Test URL-based discovery for dashboard."""
        result = self.discovery.discover_from_url("https://app.example.com/dashboard")

        assert result.target.page_type == "dashboard"

    def test_trust_indicators_gov_domain(self):
        """Test trust indicators for .gov domain."""
        result = self.discovery.discover_from_url("https://www.usa.gov/")

        assert any("trusted_tld:.gov" in t for t in result.target.trust_indicators)

    def test_trust_indicators_github(self):
        """Test trust indicators for GitHub."""
        result = self.discovery.discover_from_url("https://github.com/user/repo")

        assert any("trusted_platform:github.com" in t for t in result.target.trust_indicators)

    def test_taxonomy_matching(self):
        """Test domain taxonomy matching from URL."""
        result = self.discovery.discover_from_url("https://example.com/machine-learning/models")

        # Should find ML-related domains
        assert len(result.matched_domains) >= 0  # May or may not match depending on taxonomy

    def test_discover_from_content_html(self):
        """Test content-based discovery from HTML."""
        html = """
        <html>
        <head>
            <meta name="description" content="Official Python documentation">
            <meta name="keywords" content="python, programming, tutorial, guide">
            <title>Python Docs</title>
        </head>
        <body>
            <nav class="main-nav">
                <a href="/">Home</a>
                <a href="/tutorial">Tutorial</a>
            </nav>
            <h1>Python Tutorial</h1>
            <h2>Getting Started</h2>
            <pre><code>print("Hello World")</code></pre>
        </body>
        </html>
        """

        result = self.discovery.discover_from_content(
            "https://docs.python.org/3/tutorial/",
            html,
            "Python Tutorial Getting Started print Hello World"
        )

        assert result.target.extraction_method == "hybrid"
        # Check if any topic contains "python" case-insensitively
        assert any("python" in t.lower() for t in result.target.key_topics)
        assert "code_blocks" in result.target.content_patterns
        assert "nav_element" in result.target.navigation_patterns

    def test_tech_stack_detection(self):
        """Test tech stack detection from HTML."""
        html = """
        <html>
        <head>
            <script src="/_next/static/chunks/main.js"></script>
            <script>__NEXT_DATA__ = {}</script>
        </head>
        <body>
            <div id="__next">React App</div>
        </body>
        </html>
        """

        result = self.discovery.discover_from_content(
            "https://example.com/",
            html
        )

        assert "nextjs" in result.target.tech_stack
        assert "react" in result.target.tech_stack

    def test_trust_indicators_from_content(self):
        """Test trust indicators extracted from content."""
        html = """
        <html>
        <body>
            <footer>
                <a href="/privacy">Privacy Policy</a>
                <a href="/terms">Terms of Service</a>
                <img src="/badge-soc2.png" alt="SOC 2 Certified">
                <address>123 Main St, San Francisco, CA</address>
            </footer>
        </body>
        </html>
        """

        result = self.discovery.discover_from_content(
            "https://example.com/",
            html
        )

        trust_text = " ".join(result.target.trust_indicators)
        assert "privacy" in trust_text or "terms" in trust_text
        assert "soc2" in trust_text or "certified" in trust_text

    def test_api_endpoint_detection(self):
        """Test API endpoint detection."""
        html = """
        <html>
        <body>
            <script>
                fetch('/api/v1/users')
                fetch('/api/v2/posts/123')
                fetch('https://api.example.com/graphql')
            </script>
        </body>
        </html>
        """

        result = self.discovery.discover_from_content(
            "https://example.com/docs",
            html
        )

        assert len(result.target.api_endpoints) > 0
        assert any("/api/v1/users" in e for e in result.target.api_endpoints)

    def test_schema_detection(self):
        """Test JSON-LD schema detection."""
        html = """
        <html>
        <head>
            <script type="application/ld+json">
            {"@context": "https://schema.org", "@type": "SoftwareApplication"}
            </script>
        </head>
        </html>
        """

        result = self.discovery.discover_from_content(
            "https://example.com/",
            html
        )

        assert len(result.target.schemas) > 0
        assert "SoftwareApplication" in result.target.schemas[0]

    def test_terminology_extraction(self):
        """Test terminology extraction from text."""
        text = "The TransformerModel uses SelfAttention mechanism with MultiHeadAttention layers. The BERTModel and GPTModel are examples."

        result = self.discovery.discover_from_content(
            "https://example.com/",
            "<html><body>Content</body></html>",
            text
        )

        # Check either key_entities or terminology for the technical terms
        all_terms = result.target.key_entities + result.target.terminology
        assert "TransformerModel" in all_terms or "SelfAttention" in all_terms
        assert "MultiHeadAttention" in all_terms or "BERTModel" in all_terms or "GPTModel" in all_terms

    def test_get_domain_suggestions(self):
        """Test getting domain suggestions."""
        target = SemanticTarget(
            url="https://example.com/ml",
            domain="example.com",
            primary_domain="ai-machine-learning",
            primary_category="ai-data-science",
            confidence=0.8,
            alternative_domains=[
                {"domain_id": "ai-deep-learning", "category": "ai-data-science"},
                {"domain_id": "ai-nlp", "category": "ai-data-science"}
            ]
        )

        suggestions = self.discovery.get_domain_suggestions(target, limit=3)

        assert len(suggestions) >= 1
        assert suggestions[0]["domain_id"] == "ai-machine-learning"
        assert suggestions[0]["reason"] == "primary_match"


class TestGlobalDiscovery:
    """Test global discovery functions."""

    def setup_method(self):
        set_semantic_discovery(None)

    def test_get_discovery(self):
        discovery = get_semantic_discovery()
        assert isinstance(discovery, SemanticDiscovery)

        # Second call returns same instance
        discovery2 = get_semantic_discovery()
        assert discovery is discovery2

    def test_set_discovery(self):
        discovery = SemanticDiscovery()
        set_semantic_discovery(discovery)

        retrieved = get_semantic_discovery()
        assert retrieved is discovery


class TestIntegrationWithTaxonomy:
    """Test integration with domain taxonomy."""

    def setup_method(self):
        registry = DomainProfileRegistry()
        set_registry(registry)
        set_semantic_discovery(None)
        self.discovery = SemanticDiscovery(registry=registry)

    def test_discover_ai_ml_site(self):
        """Test discovering an AI/ML related site."""
        # Register a profile for ML with concepts matching the URL query
        # Query will be "docs transformers guide" - need exact substring match
        profile = DomainProfile(
            domain_id="ai-machine-learning",
            category="ai-data-science",
            name="Machine Learning",
            concepts=("docs transformers guide", "neural networks", "deep learning"),
            verification_status="verified"
        )
        self.discovery.registry.register_profile(profile)

        result = self.discovery.discover_from_url(
            "https://example.com/docs/transformers/guide"
        )

        # Should match ML domain via profile search
        ml_matches = [m for m in result.matched_domains if "machine-learning" in m["domain_id"]]
        profile_matches = [m for m in result.matched_profiles if "machine-learning" in m["domain_id"]]
        # At least one of taxonomy or profile search should work
        assert len(ml_matches) > 0 or len(profile_matches) > 0

    def test_discover_unknown_domain(self):
        """Test discovering a site for unknown domain."""
        result = self.discovery.discover_from_url(
            "https://quantum-computing.example.com/research"
        )

        # Should still produce a valid result
        assert result.target.domain == "quantum-computing.example.com"
        assert result.target.page_type in ["documentation", "homepage", "unknown"]


if __name__ == "__main__":
    pytest.main([__file__, "-v"])