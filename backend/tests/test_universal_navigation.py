"""
Tests for Universal Browser Navigation & Perception
"""

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.execution.universal_navigator import (
    UniversalNavigator,
    NavigationStrategy,
    InteractionType,
    NavigationAction,
    PagePerception,
    NavigationResult,
    NavigatorFactory,
    get_universal_navigator,
    set_universal_navigator,
)
from backend.execution.browser import BrowserManager, BrowserConfig, get_browser_manager, close_browser_manager
from backend.research.semantic_discovery import SemanticTarget, get_semantic_discovery, set_semantic_discovery
from backend.domain.profiles import DomainProfile, DomainProfileRegistry, set_registry
from backend.domain.taxonomy import get_domain_by_id


class MockPage:
    """Mock Playwright page for testing."""

    def __init__(self, url="https://example.com/", title="Test Page"):
        self.url = url
        self._title = title
        self._content = ""
        self._elements = []

    async def goto(self, url, wait_until="networkidle", timeout=30000):
        self.url = url
        return MagicMock(status=200)

    async def title(self):
        return self._title

    async def evaluate(self, script):
        # Return mock DOM data
        if "TreeWalker" in script:
            return [
                {"tag": "nav", "id": "main-nav", "classes": ["navigation"], "text": "Home Docs API", "href": None, "role": "navigation", "aria_label": "Main navigation", "type": None, "name": None, "rect": {"x": 0, "y": 0, "width": 200, "height": 50}, "visible": True},
                {"tag": "main", "id": "main-content", "classes": ["content"], "text": "Welcome to the documentation", "href": None, "role": "main", "aria_label": None, "type": None, "name": None, "rect": {"x": 0, "y": 50, "width": 800, "height": 600}, "visible": True},
                {"tag": "a", "id": "doc-link", "classes": ["doc-link"], "text": "Getting Started", "href": "/docs/getting-started", "role": "link", "aria_label": "Getting Started guide", "type": None, "name": None, "rect": {"x": 100, "y": 100, "width": 150, "height": 30}, "visible": True},
                {"tag": "h1", "id": "heading", "classes": [], "text": "Documentation", "href": None, "role": "heading", "aria_label": None, "type": None, "name": None, "rect": {"x": 100, "y": 150, "width": 300, "height": 40}, "visible": True},
                {"tag": "button", "id": "btn", "classes": ["btn", "primary"], "text": "Click Me", "href": None, "role": "button", "aria_label": "Submit button", "type": "button", "name": "submit", "rect": {"x": 100, "y": 200, "width": 100, "height": 40}, "visible": True},
            ]
        elif "innerText" in script:
            return "Welcome to the documentation. Getting Started guide."
        elif "typeof" in script:
            return False
        elif "meta" in script:
            return None
        return None

    async def click(self, selector, timeout=5000):
        pass

    async def fill(self, selector, text):
        pass

    async def hover(self, selector):
        pass

    async def select_option(self, selector, value):
        pass

    async def wait_for_timeout(self, ms):
        pass

    async def content(self):
        return "<html><body>Welcome to the documentation. Getting Started guide.</body></html>"

    async def screenshot(self, **kwargs):
        return b"fake-screenshot-data"

    def locator(self, selector):
        mock_locator = MagicMock()
        mock_locator.first.click = AsyncMock()
        return mock_locator


class TestNavigationStrategy:
    """Test NavigationStrategy enum."""

    def test_strategy_values(self):
        assert NavigationStrategy.DOCUMENTATION.value == "documentation"
        assert NavigationStrategy.E_COMMERCE.value == "e_commerce"
        assert NavigationStrategy.API_REFERENCE.value == "api_reference"
        assert NavigationStrategy.BLOG.value == "blog"
        assert NavigationStrategy.DASHBOARD.value == "dashboard"
        assert NavigationStrategy.SEARCH.value == "search"
        assert NavigationStrategy.GENERIC.value == "generic"


class TestNavigationAction:
    """Test NavigationAction dataclass."""

    def test_action_creation(self):
        action = NavigationAction(
            action_type=InteractionType.CLICK,
            target=".button",
            description="Click button",
            confidence=0.9
        )

        assert action.action_type == InteractionType.CLICK
        assert action.target == ".button"
        assert action.description == "Click button"
        assert action.confidence == 0.9


class TestPagePerception:
    """Test PagePerception dataclass."""

    def test_perception_creation(self):
        perception = PagePerception(
            url="https://example.com/",
            title="Test",
            page_type="documentation",
            headings=["H1", "H2"],
            links=[{"text": "Link", "href": "/link"}]
        )

        assert perception.url == "https://example.com/"
        assert perception.page_type == "documentation"
        assert len(perception.headings) == 2


class TestUniversalNavigator:
    """Test UniversalNavigator class."""

    def setup_method(self):
        """Set up fresh navigator for each test."""
        set_universal_navigator(None)
        set_semantic_discovery(None)
        set_registry(DomainProfileRegistry())

        self.mock_page = MockPage()
        self.navigator = UniversalNavigator(browser=self.mock_page)

    def test_determine_strategy_documentation(self):
        """Test strategy determination for documentation site."""
        target = SemanticTarget(
            url="https://docs.example.com/guide",
            domain="docs.example.com",
            page_type="documentation",
            site_purpose="documentation"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.DOCUMENTATION

    def test_determine_strategy_ecommerce(self):
        """Test strategy determination for e-commerce site."""
        target = SemanticTarget(
            url="https://shop.example.com/product/123",
            domain="shop.example.com",
            page_type="product",
            site_purpose="e_commerce"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.E_COMMERCE

    def test_determine_strategy_api(self):
        """Test strategy determination for API reference."""
        target = SemanticTarget(
            url="https://api.example.com/v1/users",
            domain="api.example.com",
            page_type="api_reference",
            site_purpose="api_reference"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.API_REFERENCE

    def test_determine_strategy_blog(self):
        """Test strategy determination for blog."""
        target = SemanticTarget(
            url="https://blog.example.com/post/123",
            domain="blog.example.com",
            page_type="blog",
            site_purpose="blog"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.BLOG

    def test_determine_strategy_dashboard(self):
        """Test strategy determination for dashboard."""
        target = SemanticTarget(
            url="https://app.example.com/dashboard",
            domain="app.example.com",
            page_type="dashboard",
            site_purpose="dashboard"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.DASHBOARD

    def test_determine_strategy_search(self):
        """Test strategy determination for search."""
        target = SemanticTarget(
            url="https://example.com/search?q=test",
            domain="example.com",
            page_type="search",
            site_purpose="unknown"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.SEARCH

    def test_determine_strategy_generic_fallback(self):
        """Test generic fallback for unknown site."""
        target = SemanticTarget(
            url="https://unknown.example.com/",
            domain="unknown.example.com",
            page_type="unknown",
            site_purpose="unknown"
        )

        strategy = self.navigator.determine_strategy(target)
        assert strategy == NavigationStrategy.GENERIC

    @pytest.mark.asyncio
    async def test_navigate_to(self):
        """Test navigation to URL."""
        perception = await self.navigator.navigate_to("https://example.com/docs")

        assert isinstance(perception, PagePerception)
        assert perception.url == "https://example.com/docs"
        assert perception.title == "Test Page"
        assert self.navigator.current_strategy == NavigationStrategy.DOCUMENTATION

    @pytest.mark.asyncio
    async def test_perceive_page(self):
        """Test page perception."""
        await self.navigator.navigate_to("https://example.com/")
        perception = await self.navigator.perceive_page()

        assert isinstance(perception, PagePerception)
        assert perception.url == "https://example.com/"
        assert len(perception.navigation_elements) > 0
        assert len(perception.content_elements) > 0
        assert len(perception.interactive_elements) > 0
        assert len(perception.headings) > 0
        assert len(perception.links) > 0
        assert "documentation" in perception.main_content.lower()

    def test_find_elements_by_semantics(self):
        """Test semantic element finding."""
        perception = PagePerception(
            url="https://example.com/",
            title="Test",
            page_type="documentation",
            interactive_elements=[
                {"tag": "a", "text": "Getting Started", "href": "/docs/getting-started", "classes": ["doc-link"], "role": "link", "aria_label": "Getting Started guide", "visible": True},
                {"tag": "button", "text": "Submit", "href": None, "classes": ["btn", "primary"], "role": "button", "aria_label": "Submit button", "visible": True},
                {"tag": "a", "text": "API Reference", "href": "/api", "classes": ["nav-link"], "role": "link", "aria_label": "API Reference", "visible": True},
            ]
        )

        results = self.navigator.find_elements_by_semantics(perception, "getting started")

        assert len(results) > 0
        assert results[0]["semantic_score"] > 0
        assert "getting started" in results[0]["text"].lower()

    def test_find_elements_semantic_scoring(self):
        """Test semantic scoring ranks relevant elements higher."""
        perception = PagePerception(
            url="https://example.com/",
            title="Test",
            page_type="documentation",
            interactive_elements=[
                {"tag": "a", "text": "Contact Us", "href": "/contact", "classes": [], "role": "link", "aria_label": "", "visible": True},
                {"tag": "a", "text": "Getting Started Guide", "href": "/guide", "classes": ["guide"], "role": "link", "aria_label": "Getting Started", "visible": True},
                {"tag": "button", "text": "Start Now", "href": None, "classes": ["cta"], "role": "button", "aria_label": "Get Started", "visible": True},
            ]
        )

        results = self.navigator.find_elements_by_semantics(perception, "getting started")

        assert len(results) >= 2
        # "Getting Started Guide" should score higher than "Start Now"
        assert results[0]["text"] == "Getting Started Guide"

    @pytest.mark.asyncio
    async def test_execute_action_navigate(self):
        """Test execute navigate action."""
        action = NavigationAction(
            action_type=InteractionType.NAVIGATE,
            target="https://example.com/new-page",
            description="Navigate to new page"
        )

        success = await self.navigator.execute_action(action)
        assert success is True
        assert self.mock_page.url == "https://example.com/new-page"

    @pytest.mark.asyncio
    async def test_execute_action_click(self):
        """Test execute click action."""
        action = NavigationAction(
            action_type=InteractionType.CLICK,
            target=".button",
            description="Click button"
        )

        success = await self.navigator.execute_action(action)
        assert success is True

    @pytest.mark.asyncio
    async def test_execute_action_type(self):
        """Test execute type action."""
        action = NavigationAction(
            action_type=InteractionType.TYPE,
            target="input[name='q']",
            description="Type search query",
            params={"text": "test query"}
        )

        success = await self.navigator.execute_action(action)
        assert success is True

    def test_plan_navigation_documentation(self):
        """Test navigation planning for documentation."""
        self.navigator.current_strategy = NavigationStrategy.DOCUMENTATION

        actions = self.navigator._plan_navigation("Find getting started tutorial", max_steps=5)

        assert len(actions) > 0
        assert actions[0].action_type == InteractionType.CLICK
        assert "topic" in actions[0].description.lower()

    def test_plan_navigation_ecommerce(self):
        """Test navigation planning for e-commerce."""
        self.navigator.current_strategy = NavigationStrategy.E_COMMERCE

        actions = self.navigator._plan_navigation("Buy wireless headphones", max_steps=5)

        assert len(actions) > 0
        assert any(a.action_type == InteractionType.CLICK for a in actions)

    def test_plan_navigation_search(self):
        """Test navigation planning for search."""
        self.navigator.current_strategy = NavigationStrategy.SEARCH

        actions = self.navigator._plan_navigation("Search for Python tutorials", max_steps=5)

        assert len(actions) > 0
        assert actions[0].action_type == InteractionType.TYPE
        assert "python" in actions[0].params.get("text", "").lower()

    def test_plan_navigation_api_reference(self):
        """Test navigation planning for API reference."""
        self.navigator.current_strategy = NavigationStrategy.API_REFERENCE

        actions = self.navigator._plan_navigation("Find user authentication endpoint", max_steps=5)

        assert len(actions) > 0
        assert any(a.action_type == InteractionType.CLICK for a in actions)
        assert any(a.action_type == InteractionType.EXTRACT for a in actions)


class TestNavigatorFactory:
    """Test NavigatorFactory."""

    def setup_method(self):
        set_registry(DomainProfileRegistry())

    def test_create_for_ai_domain(self):
        """Test creating navigator for AI domain."""
        navigator = NavigatorFactory.create_for_domain("ai-machine-learning")

        assert navigator.current_strategy == NavigationStrategy.DOCUMENTATION

    def test_create_for_devops_domain(self):
        """Test creating navigator for DevOps/security domain."""
        # Use a valid domain from cybersecurity-networking category which maps to DASHBOARD
        navigator = NavigatorFactory.create_for_domain("sec-cloud-security")

        assert navigator.current_strategy == NavigationStrategy.DASHBOARD

    def test_create_for_marketing_domain(self):
        """Test creating navigator for marketing domain."""
        # Use a valid domain from marketing-media-communication category
        navigator = NavigatorFactory.create_for_domain("mar-digital-marketing")

        assert navigator.current_strategy == NavigationStrategy.SEARCH

    def test_create_for_unknown_domain(self):
        """Test creating navigator for unknown domain."""
        navigator = NavigatorFactory.create_for_domain("non-existent")

        assert navigator.current_strategy == NavigationStrategy.GENERIC


class TestGlobalNavigator:
    """Test global navigator functions."""

    def setup_method(self):
        set_universal_navigator(None)

    def test_get_navigator(self):
        navigator = get_universal_navigator()
        assert isinstance(navigator, UniversalNavigator)

        navigator2 = get_universal_navigator()
        assert navigator is navigator2

    def test_set_navigator(self):
        navigator = UniversalNavigator()
        set_universal_navigator(navigator)

        retrieved = get_universal_navigator()
        assert retrieved is navigator


class TestBrowserManager:
    """Test BrowserManager."""

    def setup_method(self):
        import asyncio
        asyncio.run(close_browser_manager())

    def test_browser_config(self):
        config = BrowserConfig(headless=False, browser_type="firefox")

        assert config.headless is False
        assert config.browser_type == "firefox"
        assert config.viewport == {"width": 1280, "height": 720}

    def test_browser_manager_creation(self):
        manager = BrowserManager()

        assert manager.config is not None
        assert not manager.is_initialized

    @pytest.mark.asyncio
    async def test_browser_manager_initialize(self):
        """Test browser manager initialization."""
        manager = BrowserManager()

        # Should initialize successfully when playwright is available
        # If playwright is not installed, it will raise RuntimeError
        try:
            await manager.initialize()
            assert manager.is_initialized is True
            await manager.close()
        except RuntimeError as e:
            # Playwright not installed - this is expected in some environments
            assert "Playwright not installed" in str(e)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])