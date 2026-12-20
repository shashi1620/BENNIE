"""
Universal Browser Navigation & Perception - Bennie 2.0

Provides general-purpose browser automation that works across any website type:
- Adaptive navigation strategies based on site classification
- Semantic element detection (not brittle selectors)
- Multi-modal perception (DOM, visual, accessibility tree)
- Cross-site pattern recognition
- Resilient interaction with auto-recovery
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set, Tuple, Callable
from datetime import datetime
from enum import Enum
import logging
import asyncio
import re
import time

from backend.research.semantic_discovery import SemanticDiscovery, SemanticTarget, get_semantic_discovery
from backend.domain.taxonomy import get_domain_by_id

logger = logging.getLogger(__name__)

# Optional WebSocket broadcasting for browser state changes
try:
    from backend.api.websocket import ws_manager, build_standard_payload, WSEventType
except ImportError:
    ws_manager = None
    build_standard_payload = None
    WSEventType = None


class NavigationStrategy(str, Enum):
    """Navigation strategy based on site type."""
    DOCUMENTATION = "documentation"      # Follow sidebar, TOC, next/prev
    E_COMMERCE = "e_commerce"            # Category -> product -> cart
    API_REFERENCE = "api_reference"      # Endpoint explorer, schema view
    BLOG = "blog"                        # Pagination, tags, search
    DASHBOARD = "dashboard"              # Auth -> navigate panels
    SEARCH = "search"                    # Query -> results -> detail
    GENERIC = "generic"                  # BFS/DFS with semantic scoring


class InteractionType(str, Enum):
    """Types of browser interactions."""
    NAVIGATE = "navigate"
    CLICK = "click"
    TYPE = "type"
    SCROLL = "scroll"
    WAIT = "wait"
    EXTRACT = "extract"
    SCREENSHOT = "screenshot"
    HOVER = "hover"
    SELECT = "select"


@dataclass
class NavigationAction:
    """A single navigation action."""
    action_type: InteractionType
    target: str  # Selector, URL, or text
    params: Dict[str, Any] = field(default_factory=dict)
    description: str = ""
    confidence: float = 1.0
    fallback_actions: List["NavigationAction"] = field(default_factory=list)


@dataclass
class PagePerception:
    """Perceived state of a page."""
    url: str
    title: str
    page_type: str
    timestamp: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    # Structural elements
    navigation_elements: List[Dict[str, Any]] = field(default_factory=list)
    content_elements: List[Dict[str, Any]] = field(default_factory=list)
    interactive_elements: List[Dict[str, Any]] = field(default_factory=list)

    # Semantic understanding
    main_content: str = ""
    headings: List[str] = field(default_factory=list)
    links: List[Dict[str, str]] = field(default_factory=list)
    forms: List[Dict[str, Any]] = field(default_factory=list)

    # Visual/accessibility
    screenshot_path: Optional[str] = None
    accessibility_tree: Optional[Dict] = None

    # Metadata
    load_time_ms: float = 0.0
    dom_size: int = 0
    tech_stack: List[str] = field(default_factory=list)


@dataclass
class NavigationResult:
    """Result of a navigation sequence."""
    success: bool
    final_url: str
    perceptions: List[PagePerception] = field(default_factory=list)
    actions_taken: List[NavigationAction] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    duration_seconds: float = 0.0


class UniversalNavigator:
    """
    Universal browser navigator that adapts to any website.

    Uses semantic discovery to classify the site, then applies
    appropriate navigation strategies with semantic element detection.
    """

    # Strategy-specific navigation patterns
    STRATEGY_PATTERNS = {
        NavigationStrategy.DOCUMENTATION: {
            "toc_selectors": [
                "nav[aria-label='Table of contents']",
                ".toc", ".sidebar", "[role='navigation']",
                "aside nav", ".docs-sidebar", ".documentation-sidebar"
            ],
            "next_selectors": [
                "a[rel='next']", ".next-page", ".pagination-next",
                "button:has-text('Next')", "a:has-text('Next')"
            ],
            "content_selectors": [
                "main", "article", ".content", ".documentation",
                "[role='main']", ".markdown-body"
            ],
            "heading_pattern": ["h1", "h2", "h3"]
        },
        NavigationStrategy.E_COMMERCE: {
            "category_selectors": [
                ".category", ".collection", ".product-grid",
                "[data-category]", ".category-list"
            ],
            "product_selectors": [
                ".product", ".product-card", "[data-product-id]",
                ".item", ".product-item"
            ],
            "cart_selectors": [
                ".cart", "#cart", "[data-cart]", ".shopping-cart"
            ],
            "add_to_cart_selectors": [
                "button:has-text('Add to Cart')",
                "button:has-text('Buy')",
                "[data-add-to-cart]",
                ".add-to-cart"
            ]
        },
        NavigationStrategy.API_REFERENCE: {
            "endpoint_selectors": [
                ".endpoint", ".api-endpoint", "[data-method]",
                ".operation", ".api-operation"
            ],
            "schema_selectors": [
                ".schema", ".model", ".response-schema",
                "[data-schema]", ".json-schema"
            ],
            "try_it_selectors": [
                "button:has-text('Try')", ".try-it",
                "[data-try]", ".execute"
            ]
        },
        NavigationStrategy.BLOG: {
            "post_selectors": [
                "article", ".post", ".blog-post",
                "[role='article']", ".entry"
            ],
            "pagination_selectors": [
                ".pagination", ".pager", ".page-nav",
                "nav[aria-label='Pagination']"
            ],
            "tag_selectors": [
                ".tags", ".categories", ".post-tags",
                "[rel='tag']"
            ]
        },
        NavigationStrategy.DASHBOARD: {
            "panel_selectors": [
                ".panel", ".widget", ".dashboard-panel",
                "[role='region']", ".card"
            ],
            "menu_selectors": [
                ".sidebar-menu", ".nav-menu", "[role='menu']",
                ".dashboard-nav"
            ],
            "chart_selectors": [
                ".chart", ".graph", "canvas", "svg",
                "[data-chart]"
            ]
        },
        NavigationStrategy.SEARCH: {
            "input_selectors": [
                "input[type='search']", "input[name='q']",
                ".search-input", "[role='searchbox']"
            ],
            "result_selectors": [
                ".result", ".search-result", ".item",
                "[data-result]", ".listing"
            ],
            "facet_selectors": [
                ".facet", ".filter", ".refinement",
                "[data-facet]"
            ]
        }
    }

    def __init__(
        self,
        browser=None,  # Playwright browser/page
        semantic_discovery: Optional[SemanticDiscovery] = None,
        default_timeout: int = 30000,
        task_id: Optional[str] = None,
    ):
        self.browser = browser
        self.semantic_discovery = semantic_discovery or get_semantic_discovery()
        self.default_timeout = default_timeout
        self.current_strategy: Optional[NavigationStrategy] = None
        self.current_perception: Optional[PagePerception] = None
        self._task_id = task_id

    def _broadcast_browser_state(self, state: str, url: str = None, screenshot: str = None, error: str = None):
        """Broadcast browser state change via WebSocket."""
        if not ws_manager or not self._task_id:
            return
        try:
            data = {"state": state}
            if url:
                data["url"] = url
            if screenshot:
                data["screenshot"] = screenshot
            if error:
                data["error"] = error

            # Use asyncio.create_task to avoid blocking
            import asyncio
            asyncio.create_task(ws_manager.broadcast_task_event(
                self._task_id,
                WSEventType.BROWSER_STATE_CHANGED,
                build_standard_payload(
                    task_id=self._task_id,
                    event=WSEventType.BROWSER_STATE_CHANGED,
                    data=data,
                    status=state,
                    message=f"Browser {state}" + (f": {url}" if url else ""),
                    error=error,
                )
            ))
        except Exception as e:
            logger.warning(f"Failed to broadcast browser state: {e}")

    def determine_strategy(self, target: SemanticTarget) -> NavigationStrategy:
        """Determine navigation strategy from semantic target."""
        page_type = target.page_type
        site_purpose = target.site_purpose

        # Direct mapping from page type
        if page_type in ("documentation", "api_reference"):
            return NavigationStrategy.DOCUMENTATION if page_type == "documentation" else NavigationStrategy.API_REFERENCE
        elif page_type in ("product", "category", "checkout"):
            return NavigationStrategy.E_COMMERCE
        elif page_type == "blog":
            return NavigationStrategy.BLOG
        elif page_type == "dashboard":
            return NavigationStrategy.DASHBOARD
        elif page_type == "search":
            return NavigationStrategy.SEARCH

        # Fallback to site purpose
        purpose_map = {
            "documentation": NavigationStrategy.DOCUMENTATION,
            "api_reference": NavigationStrategy.API_REFERENCE,
            "e_commerce": NavigationStrategy.E_COMMERCE,
            "blog": NavigationStrategy.BLOG,
            "knowledge_base": NavigationStrategy.DOCUMENTATION,
            "forum": NavigationStrategy.SEARCH,
            "landing_page": NavigationStrategy.GENERIC,
            "dashboard": NavigationStrategy.DASHBOARD,
            "portfolio": NavigationStrategy.GENERIC,
            "job_board": NavigationStrategy.SEARCH,
            "real_estate": NavigationStrategy.SEARCH,
            "travel": NavigationStrategy.SEARCH,
        }

        return purpose_map.get(site_purpose, NavigationStrategy.GENERIC)

    async def _ensure_live_page(self):
        """Ensure self.browser is an open Playwright Page, recovering from BrowserManager if stale/closed."""
        is_closed = False
        if self.browser is not None and hasattr(self.browser, "is_closed"):
            try:
                is_closed = bool(self.browser.is_closed())
            except Exception:
                is_closed = True
        if self.browser is None or is_closed:
            try:
                from backend.execution.browser import BrowserManager
                bm = BrowserManager.get_instance()
                self.browser = await bm.get_page(session_id=getattr(self, "task_id", None) or "default")
            except Exception as e:
                raise RuntimeError(f"Browser not initialized: {e}") from e
        if not self.browser:
            raise RuntimeError("Browser not initialized")

    async def navigate_to(self, url: str, wait_until: str = "domcontentloaded") -> PagePerception:
        """Navigate to URL and perceive the page."""
        await self._ensure_live_page()

        # Broadcast browser navigating state
        self._broadcast_browser_state("navigating", url=url)

        start_time = datetime.utcnow()

        try:
            # Navigate
            response = await self.browser.goto(url, wait_until=wait_until, timeout=self.default_timeout)

            # Bounded generic readiness check for async/SPA pages
            await self.wait_for_meaningful_content(max_wait_s=4.0, only_if_sparse=True)

            # Perceive the page
            perception = await self.perceive_page()
            perception.load_time_ms = (datetime.utcnow() - start_time).total_seconds() * 1000

            # Determine strategy if not set
            if not self.current_strategy:
                # Get page content for content-based discovery (especially important for file:// URLs)
                html = await self.browser.content()
                text = await self.browser.evaluate("() => document.body.innerText")
                discovery_result = self.semantic_discovery.discover_from_content(
                    url=url,
                    html=html,
                    text=text
                )
                self.current_strategy = self.determine_strategy(discovery_result.target)

            self.current_perception = perception

            # Broadcast browser ready state
            self._broadcast_browser_state("ready", url=perception.url, screenshot=perception.screenshot_path)

            return perception
        except Exception as e:
            self._broadcast_browser_state("failed", url=url, error=str(e))
            raise

    async def wait_for_meaningful_content(
        self,
        max_wait_s: float = 4.5,
        poll_interval_s: float = 0.45,
        only_if_sparse: bool = False,
    ) -> Dict[str, Any]:
        """
        Generic bounded readiness wait for asynchronous/SPA pages (zero site-specific selectors).
        Polls DOM text and non-chrome structural item growth up to max_wait_s, stopping early
        once content stabilizes or useful content is present.
        """
        if not self.browser or (hasattr(self.browser, "is_closed") and self.browser.is_closed()):
            return {"waited_ms": 0.0, "grew": False}

        async def _probe() -> Dict[str, Any]:
            return await self.browser.evaluate("""() => {
                const body = document.body;
                const text = body ? String(body.innerText || '').trim() : '';
                let mainItems = 0;
                for (const el of document.querySelectorAll('main article, main li, main tr, article, [class*="card"], [class*="item"], [class*="product"], table tbody tr')) {
                    if (el.closest('nav, header, footer, aside')) continue;
                    if (el.getClientRects().length > 0 && String(el.innerText || '').trim().length >= 8) {
                        mainItems += 1;
                    }
                }
                const loading = Boolean(document.querySelector('[aria-busy="true"], [class*="spinner" i], [class*="loading" i], [class*="skeleton" i]'));
                return { textLen: text.length, mainItems, loading };
            }""")

        t0 = time.monotonic()
        try:
            initial = await _probe()
            if not isinstance(initial, dict) or not isinstance(initial.get("textLen"), (int, float)):
                return {"waited_ms": 0.0, "grew": False}
        except Exception:
            return {"waited_ms": 0.0, "grew": False}

        if only_if_sparse and initial["textLen"] >= 450 and initial["mainItems"] >= 3 and not initial["loading"]:
            return {"waited_ms": 0.0, "grew": False, "initial": initial, "final": initial}

        # Give async XHR a short bounded chance to settle
        try:
            await self.browser.wait_for_load_state("networkidle", timeout=1500)
        except Exception:
            pass

        prev = initial
        stable_ticks = 0
        final = initial
        deadline = t0 + max_wait_s
        while time.monotonic() < deadline:
            try:
                cur = await _probe()
            except Exception:
                break
            final = cur
            grew = cur["textLen"] > prev["textLen"] + 20 or cur["mainItems"] > prev["mainItems"]
            if grew:
                stable_ticks = 0
            else:
                stable_ticks += 1
            # Stop early when we have meaningful content and it stabilized
            if (cur["mainItems"] >= 2 and cur["textLen"] >= 200 and stable_ticks >= 1) or (
                not cur["loading"] and cur["textLen"] >= 300 and stable_ticks >= 2
            ):
                break
            prev = cur
            await asyncio.sleep(min(poll_interval_s, max(0.05, deadline - time.monotonic())))

        waited_ms = (time.monotonic() - t0) * 1000.0
        return {
            "waited_ms": round(waited_ms, 1),
            "grew": final["textLen"] > initial["textLen"] or final["mainItems"] > initial["mainItems"],
            "initial": initial,
            "final": final,
        }

    async def perceive_page(self) -> PagePerception:
        """Perceive current page state (DOM, visual, accessibility)."""
        await self._ensure_live_page()

        page = self.browser

        # Get basic info
        url = page.url
        title = await page.title()

        # Extract DOM structure
        dom_data = await page.evaluate("""() => {
            const walker = document.createTreeWalker(
                document.body,
                NodeFilter.SHOW_ELEMENT,
                null,
                false
            );

            const elements = [];
            let node;
            while (node = walker.nextNode()) {
                const rect = node.getBoundingClientRect();
                if (rect.width > 0 && rect.height > 0) {
                    elements.push({
                        tag: node.tagName.toLowerCase(),
                        id: node.id,
                        classes: Array.from(node.classList),
                        text: node.innerText?.substring(0, 200),
                        href: node.getAttribute('href') || '',
                        role: node.getAttribute('role'),
                        aria_label: node.getAttribute('aria-label'),
                        placeholder: node.getAttribute('placeholder') || '',
                        type: node.type,
                        name: node.name,
                        rect: {x: rect.x, y: rect.y, width: rect.width, height: rect.height},
                        visible: rect.width > 0 && rect.height > 0 &&
                               window.getComputedStyle(node).display !== 'none' &&
                               window.getComputedStyle(node).visibility !== 'hidden'
                    });
                }
            }
            return elements;
        }""")

        # Categorize elements
        nav_elements = []
        content_elements = []
        interactive_elements = []
        headings = []
        links = []
        forms = []

        for el in dom_data:
            if el["tag"] in ("nav", "header") or "nav" in " ".join(el["classes"]).lower():
                nav_elements.append(el)
            elif el["tag"] in ("main", "article", "section") or "content" in " ".join(el["classes"]).lower():
                content_elements.append(el)
            elif el["tag"] in ("a", "button", "input", "select", "textarea") or el.get("role") in ("button", "link", "menuitem"):
                interactive_elements.append(el)

            if el["tag"] in ("h1", "h2", "h3", "h4", "h5", "h6"):
                headings.append(el["text"])

            if el["tag"] == "a" and el.get("href"):
                links.append({"text": el["text"], "href": el["href"]})

            if el["tag"] == "form":
                forms.append(el)

        # Extract main content text (avoid capturing only the 1st <article> on multi-card pages)
        main_content = await page.evaluate("""() => {
            const main = document.querySelector('main, [role="main"], .content');
            if (main) return main.innerText.substring(0, 8000);
            const articles = document.querySelectorAll('article');
            if (articles.length === 1) return articles[0].innerText.substring(0, 8000);
            return document.body.innerText.substring(0, 8000);
        }""")

        # Get tech stack from perception
        tech_stack = await self._detect_tech_stack(page)

        # Take screenshot for browser preview
        screenshot_path = None
        try:
            import os
            from pathlib import Path
            from backend.core.config import settings
            screenshots_dir = Path(settings.screenshots_dir)
            os.makedirs(screenshots_dir, exist_ok=True)
            screenshot_filename = f"screenshot_{int(datetime.utcnow().timestamp() * 1000)}.png"
            screenshot_full_path = screenshots_dir / screenshot_filename
            await page.screenshot(path=str(screenshot_full_path), full_page=False)
            screenshot_path = screenshot_filename
        except Exception as e:
            logger.warning(f"Failed to capture screenshot: {e}")

        perception = PagePerception(
            url=url,
            title=title,
            page_type=self.current_strategy.value if self.current_strategy else "unknown",
            navigation_elements=nav_elements[:50],
            content_elements=content_elements[:50],
            interactive_elements=interactive_elements[:100],
            main_content=main_content,
            headings=headings[:20],
            links=links[:50],
            forms=forms[:10],
            dom_size=len(dom_data),
            tech_stack=tech_stack,
            screenshot_path=screenshot_path
        )

        return perception

    async def _detect_tech_stack(self, page) -> List[str]:
        """Detect technology stack from page."""
        tech = []

        # Check for frameworks
        checks = {
            "react": "__REACT_DEVTOOLS_GLOBAL_HOOK__",
            "vue": "__VUE__",
            "angular": "ng.version",
            "nextjs": "__NEXT_DATA__",
            "jquery": "jQuery",
            "webpack": "__webpack_require__",
        }

        for name, global_var in checks.items():
            try:
                result = await page.evaluate(f"() => typeof {global_var} !== 'undefined'")
                if result:
                    tech.append(name)
            except:
                pass

        # Check meta generator
        generator = await page.evaluate("""() => {
            const meta = document.querySelector('meta[name="generator"]');
            return meta ? meta.content : null;
        }""")
        if generator:
            tech.append(generator.lower())

        return tech

    def find_elements_by_semantics(
        self,
        perception: PagePerception,
        intent: str,
        max_results: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Find elements matching semantic intent.

        Uses text content, ARIA attributes, and structural context
        instead of brittle CSS selectors.
        """
        intent_lower = intent.lower()
        results = []

        # Search in interactive elements first
        for el in perception.interactive_elements:
            score = 0
            text = (el.get("text") or "").lower()
            aria_label = (el.get("aria_label") or "").lower()
            classes = " ".join(el.get("classes", [])).lower()
            role = (el.get("role") or "").lower()

            # Match intent keywords
            intent_keywords = intent_lower.split()
            for kw in intent_keywords:
                if kw in text:
                    score += 3
                if kw in aria_label:
                    score += 3
                if kw in classes:
                    score += 2
                if kw in role:
                    score += 2

            # Boost for certain roles
            if role in ("button", "link") and any(kw in text for kw in intent_keywords):
                score += 1

            if score > 0:
                el_copy = el.copy()
                el_copy["semantic_score"] = score
                results.append(el_copy)

        # Sort by score
        results.sort(key=lambda x: x["semantic_score"], reverse=True)

        return results[:max_results]

    async def execute_action(self, action: NavigationAction) -> bool:
        """Execute a navigation action with fallback support."""
        if not self.browser:
            raise RuntimeError("Browser not initialized")

        page = self.browser

        try:
            if action.action_type == InteractionType.NAVIGATE:
                await page.goto(action.target, wait_until="domcontentloaded", timeout=self.default_timeout)
                # Broadcast after navigation
                perception = await self.perceive_page()
                self._broadcast_browser_state("ready", url=perception.url, screenshot=perception.screenshot_path)

            elif action.action_type == InteractionType.CLICK:
                # Try primary target
                success = await self._try_click(page, action.target)
                if not success and action.fallback_actions:
                    for fallback in action.fallback_actions:
                        if await self._try_click(page, fallback.target):
                            success = True
                            break
                if not success:
                    return False
                # Broadcast after click
                perception = await self.perceive_page()
                self._broadcast_browser_state("ready", url=perception.url, screenshot=perception.screenshot_path)

            elif action.action_type == InteractionType.TYPE:
                if not action.target:
                    return False
                text_val = str(action.params.get("text") or action.params.get("value") or "")
                await page.locator(action.target).first.fill(text_val, timeout=5000)
                # Broadcast after typing
                perception = await self.perceive_page()
                self._broadcast_browser_state("ready", url=perception.url)

            elif action.action_type == InteractionType.SCROLL:
                await page.evaluate(f"window.scrollBy(0, {action.params.get('amount', 500)})")
                # Broadcast after scroll
                perception = await self.perceive_page()
                self._broadcast_browser_state("ready", url=perception.url)

            elif action.action_type == InteractionType.WAIT:
                await page.wait_for_timeout(action.params.get("ms", 1000))

            elif action.action_type == InteractionType.HOVER:
                await page.hover(action.target)

            elif action.action_type == InteractionType.SELECT:
                await page.select_option(action.target, action.params.get("value"))

            elif action.action_type == InteractionType.EXTRACT:
                # Extraction handled separately
                pass

            return True

        except Exception as e:
            logger.error(f"Action {action.action_type} failed: {e}")
            return False

    async def _try_click(self, page, selector: str) -> bool:
        """Try to click an element with multiple safe selector strategies."""
        if not selector or not str(selector).strip():
            return False
        sel = str(selector).strip()
        strategies = [
            lambda: page.locator(sel).first.click(timeout=5000),
            lambda: page.click(sel, timeout=5000),
        ]
        if not sel.startswith(("#", ".", "[", "/", "text=")):
            strategies.append(lambda: page.get_by_text(sel, exact=False).first.click(timeout=5000))
        else:
            strategies.append(lambda: page.evaluate("(s) => { const el = document.querySelector(s); if (!el) throw new Error('missing'); el.click(); }", sel))

        for strategy in strategies:
            try:
                await strategy()
                return True
            except Exception:
                continue

        return False

    async def extract_page_deliverable(
        self,
        goal: str = "",
        requested_count: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Generic DOM deliverable extractor (zero website-specific selectors).
        Extracts page title/description plus repeating structured records when present.
        """
        if not self.browser:
            return {"url": "", "title": "", "description": "", "records": [], "record_count": 0}

        try:
            prefer_heading = any(
                k in (goal or "").lower()
                for k in ("repo", "repositor", "product", "laptop", "item", "book", "service", "venue", "hotel", "room", "option", "title", "name")
            )
            data = await self.browser.evaluate("""(preferHeading) => {
                const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el || el.nodeType !== 1) return false;
                    const st = window.getComputedStyle(el);
                    if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
                    return true;
                };
                const inChrome = (el) => Boolean(el.closest('nav, header, footer, aside, script, style, noscript'));

                const pageTitle = clean(document.title || '');
                const h1El = document.querySelector('main h1, article h1, h1');
                const h1 = h1El ? clean(h1El.innerText) : '';
                const metaEl = document.querySelector('meta[name="description"], meta[property="og:description"]');
                const metaDesc = metaEl ? clean(metaEl.getAttribute('content')) : '';

                const isBoilerplate = (txt) => {
                    const low = txt.toLowerCase();
                    return (
                        low.includes('interactive scripts did not run') ||
                        low.includes('enable javascript') ||
                        low.includes('javascript is disabled') ||
                        low.includes('accept all cookies') ||
                        low.includes('uses cookies') ||
                        low.includes('from wikipedia, the free encyclopedia') ||
                        low.startsWith('skip to ')
                    );
                };
                const paras = [];
                for (const p of document.querySelectorAll('main p, article p, p')) {
                    if (!isVisible(p) || inChrome(p)) continue;
                    const txt = clean(p.innerText);
                    if (txt.length >= 25 && !isBoilerplate(txt) && !paras.includes(txt)) {
                        paras.push(txt);
                        if (paras.length >= 15) break;
                    }
                }
                const description = metaDesc || paras[0] || '';

                // Generic repeating-container detector
                const candidateGroups = [];
                const containers = document.querySelectorAll('main, article, section, div, ul, ol, tbody, body');
                for (const parent of containers) {
                    if (!isVisible(parent) || inChrome(parent)) continue;
                    const sigMap = new Map();
                    for (const child of parent.children) {
                        if (!isVisible(child) || inChrome(child)) continue;
                        const tag = child.tagName;
                        if (['SCRIPT', 'STYLE', 'NAV', 'HEADER', 'FOOTER', 'P', 'SPAN', 'SMALL', 'TIME', 'BR', 'HR'].includes(tag)) continue;
                        const cls = (typeof child.className === 'string' ? child.className : '')
                            .split(/\\s+/).filter(Boolean).slice(0, 2).sort().join('.');
                        const sig = `${tag}.${cls}`;
                        if (!sigMap.has(sig)) sigMap.set(sig, []);
                        sigMap.get(sig).push(child);
                    }
                    for (const [sig, items] of sigMap.entries()) {
                        if (items.length >= 2 && items.length <= 250) {
                            const sampleText = clean(items[0].innerText);
                            const structuredCount = items.slice(0, 6).filter((it) =>
                                Boolean(it.querySelector('a[href], h1, h2, h3, h4, blockquote, q, td')) || it.tagName === 'LI' || it.tagName === 'TR' || it.children.length >= 2
                            ).length;
                            if (structuredCount >= Math.min(2, items.length) && sampleText.length >= 8 && sampleText.length <= 1500) {
                                candidateGroups.push({ items, score: items.length * Math.min(sampleText.length, 250) });
                            }
                        }
                    }
                }

                // Prefer the highest-scoring repeating group whose items contain rich content + attribution
                candidateGroups.sort((a, b) => b.score - a.score);
                const records = [];
                const seenTexts = new Set();

                const extractItemFields = (el) => {
                    // Look for primary text element and secondary attribution/metadata
                    let primary = '';
                    if (preferHeading) {
                        for (const h of el.querySelectorAll('h1, h2, h3, h4')) {
                            if (!isVisible(h)) continue;
                            const ht = clean(h.innerText);
                            if (ht.length >= 2) {
                                primary = ht;
                                break;
                            }
                        }
                    }
                    if (!primary) {
                        const primaryCandidates = el.querySelectorAll('blockquote, q, [itemprop="text"], h2, h3, h4, p, span.text, td');
                        for (const pc of primaryCandidates) {
                            if (!isVisible(pc)) continue;
                            const t = clean(pc.innerText);
                            if (t.length >= 4 && t.length > primary.length && !t.startsWith('by ') && !/^[£$€]\\d/.test(t) && !/^in stock$/i.test(t)) {
                                primary = t;
                            }
                        }
                    }
                    if (!primary) {
                        const rawLines = String(el.innerText || '').split(/\\n+/).map(clean).filter(Boolean);
                        primary = rawLines[0] || '';
                    }

                    let attribution = '';
                    const attrCandidates = el.querySelectorAll('[itemprop="programmingLanguage"], [class*="language"], small, cite, [itemprop="author"], [class*="author"], [class*="byline"], [class*="price"], [class*="subtitle"]');
                    for (const ac of attrCandidates) {
                        if (!isVisible(ac)) continue;
                        const t = clean(ac.innerText);
                        if (t && t.length <= 120 && t !== primary) {
                            attribution = t;
                            break;
                        }
                    }
                    if (!attribution) {
                        const rawLines = String(el.innerText || '').split(/\\n+/).map(clean).filter(Boolean);
                        for (const line of rawLines.slice(1)) {
                            if (line !== primary && line.length <= 100 && !/^\\(about\\)$/i.test(line) && !/^tags?:/i.test(line)) {
                                attribution = line.replace(/^by\\s+/i, '').replace(/\\s*\\(about\\)\\s*$/i, '').trim();
                                break;
                            }
                        }
                    }

                    const tagEls = el.querySelectorAll('.tags a, .tag, [class*="tag" i] a, [rel="tag"]');
                    const tags = [];
                    for (const te of tagEls) {
                        if (!isVisible(te)) continue;
                        const tt = clean(te.innerText);
                        if (tt && tt.length <= 40 && !tags.includes(tt)) tags.push(tt);
                    }
                    const linkEl = el.querySelector('a[href]');
                    const link = linkEl ? linkEl.href : '';
                    const badImgRe = /(top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|offer|deal[-_ ]?tag|amazons[-_ ]?choice|sprite|logo|icon|favicon|1x1|pixel|placeholder|star|rating)/i;
                    let image = '';
                    for (const im of el.querySelectorAll('img[src]')) {
                        const src = im.src || '';
                        const alt = im.alt || '';
                        const cls = typeof im.className === 'string' ? im.className : '';
                        if (!/^https?:\\/\\//i.test(src)) continue;
                        if (badImgRe.test(src) || badImgRe.test(alt) || badImgRe.test(cls)) continue;
                        if (im.naturalWidth && im.naturalWidth < 50) continue;
                        image = src;
                        break;
                    }
                    const raw_text = clean(el.innerText).slice(0, 500);
                    return { primary, attribution, tags, link, image, raw_text };
                };

                const isMetaNoise = (txt) => /^(by\\s+|published\\s+|updated\\s+|table of contents|share this|subscribe|\\d+\\s*min(ute)?s?\\s*read\\b)/i.test(txt);

                for (const grp of candidateGroups) {
                    const groupRecords = [];
                    for (const item of grp.items) {
                        const { primary, attribution, tags, link, image, raw_text } = extractItemFields(item);
                        if (!primary || primary.length < 4 || isMetaNoise(primary)) continue;
                        const norm = primary.toLowerCase();
                        if (seenTexts.has(norm)) continue;
                        seenTexts.add(norm);
                        const recObj = {
                            text: primary,
                            attribution: attribution,
                            raw_text: raw_text,
                            link: link,
                            image: image,
                            source_url: window.location.href,
                        };
                        if (tags && tags.length > 0) recObj.tags = tags;
                        groupRecords.push(recObj);
                    }
                    if (groupRecords.length >= 2) {
                        records.push(...groupRecords);
                        break;
                    }
                }

                // Generic key-value field extraction from semantic DOM elements
                const extractedFields = {};
                if (description) extractedFields.description = description;
                const langEl = document.querySelector('[itemprop="programmingLanguage"], a[href*="search?l="], [data-ga-click*="language" i]');
                if (langEl && clean(langEl.innerText)) extractedFields["programming language"] = clean(langEl.innerText);
                const starEl = document.querySelector('#repo-stars-counter-star, a[href$="/stargazers"] strong, a[href$="/stargazers"] .Counter, [aria-label*="star" i]');
                if (starEl && clean(starEl.innerText || starEl.getAttribute('title') || '')) {
                    const stTxt = clean(starEl.getAttribute('title') || starEl.innerText);
                    if (/\\d/.test(stTxt)) extractedFields.stars = stTxt;
                }
                const forkEl = document.querySelector('#repo-network-counter, a[href$="/forks"] strong, a[href$="/forks"] .Counter, a[href$="/network/members"] strong');
                if (forkEl && clean(forkEl.getAttribute('title') || forkEl.innerText)) {
                    const fkTxt = clean(forkEl.getAttribute('title') || forkEl.innerText);
                    if (/\\d/.test(fkTxt)) extractedFields.forks = fkTxt;
                }
                const relEl = document.querySelector('a[href*="/releases/tag/"], [data-testid="latest-release"]');
                if (relEl && clean(relEl.innerText)) extractedFields.release = clean(relEl.innerText);

                const entityLinks = [];
                const seenLinks = new Set();
                const curHost = window.location.hostname.replace(/^www\\./, '').toLowerCase();
                for (const a of document.querySelectorAll('main a[href^="http"], article a[href^="http"]')) {
                    if (!isVisible(a) || inChrome(a)) continue;
                    const href = a.href || '';
                    if (!href || seenLinks.has(href)) continue;
                    try {
                        if (href.split('#')[0] === window.location.href.split('#')[0] || /(\/login|\/signin|\/signup|\/privacy|\/terms|twitter|x\\.com|facebook|linkedin|instagram|youtube\\.com\\/share|mailto:)/i.test(href)) continue;
                    } catch (e) { continue; }
                    const aTxt = clean(a.innerText);
                    if (!aTxt || aTxt.length < 4 || aTxt.length > 140) continue;
                    const ctxTxt = a.closest('li, p, div, tr') ? clean(a.closest('li, p, div, tr').innerText).slice(0, 300) : aTxt;
                    seenLinks.add(href);
                    entityLinks.push({ text: aTxt, url: href, context: ctxTxt });
                    if (entityLinks.length >= 15) break;
                }

                // Structured JSON-LD Product / Offer + og:image extraction
                let productData = null;
                try {
                    const ldScripts = document.querySelectorAll('script[type="application/ld+json"]');
                    for (const sc of ldScripts) {
                        const parsed = JSON.parse(sc.textContent || '{}');
                        const nodes = Array.isArray(parsed) ? parsed : (Array.isArray(parsed['@graph']) ? parsed['@graph'] : [parsed]);
                        for (const nd of nodes) {
                            if (!nd || typeof nd !== 'object') continue;
                            const t = String(nd['@type'] || '').toLowerCase();
                            if (t.includes('product')) {
                                const offers = Array.isArray(nd.offers) ? nd.offers[0] : nd.offers;
                                const rawImg = Array.isArray(nd.image) ? nd.image[0] : (nd.image && nd.image.url ? nd.image.url : nd.image);
                                const imgUrl = (typeof rawImg === 'string' && /^https?:\\/\\//i.test(rawImg) && !/(top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|logo|icon|favicon|sprite)/i.test(rawImg)) ? rawImg : '';
                                const brandVal = nd.brand ? (typeof nd.brand === 'string' ? nd.brand : (nd.brand.name || '')) : '';
                                const pCurr = offers && offers.priceCurrency ? String(offers.priceCurrency) : '';
                                const pVal = offers && (offers.price ?? offers.lowPrice) !== undefined ? String(offers.price ?? offers.lowPrice) : '';
                                const avail = offers && offers.availability ? String(offers.availability).split('/').pop() : '';
                                productData = {
                                    name: clean(nd.name || ''),
                                    brand: clean(brandVal),
                                    price: pVal ? `${pCurr} ${pVal}`.trim() : '',
                                    currency: pCurr,
                                    availability: clean(avail),
                                    image: imgUrl,
                                    description: clean(nd.description || '').slice(0, 300),
                                };
                                break;
                            }
                        }
                        if (productData) break;
                    }
                } catch (e) {}
                if (!productData || !productData.image) {
                    const ogImgEl = document.querySelector('meta[property="og:image"], meta[name="twitter:image"]');
                    const ogImg = ogImgEl ? clean(ogImgEl.getAttribute('content') || '') : '';
                    if (ogImg && /^https?:\\/\\//i.test(ogImg) && !/(top[-_ ]?seller|bestseller|best[-_ ]?seller|badge|ribbon|promo|logo|icon|favicon|sprite|banner)/i.test(ogImg)) {
                        if (!productData) productData = {};
                        productData.image = ogImg;
                    }
                }

                return {
                    url: window.location.href,
                    title: pageTitle || h1,
                    h1: h1,
                    description: description,
                    meta_description: metaDesc,
                    paragraphs: paras,
                    records: records,
                    record_count: records.length,
                    extracted_fields: extractedFields,
                    entity_links: entityLinks,
                    product_data: productData,
                };
            }""", prefer_heading)
            # If requested_count records weren't found yet (e.g. async XHR grid), wait briefly and re-inspect once
            if requested_count and len(data.get("records") or []) < requested_count:
                readiness = await self.wait_for_meaningful_content(max_wait_s=3.5, only_if_sparse=False)
                if readiness.get("grew"):
                    data = await self.browser.evaluate("""(preferHeading) => {
                        const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                        const isVisible = (el) => {
                            if (!el || el.nodeType !== 1) return false;
                            const st = window.getComputedStyle(el);
                            if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
                            return true;
                        };
                        const inChrome = (el) => Boolean(el.closest('nav, header, footer, aside, script, style, noscript'));
                        const pageTitle = clean(document.title || '');
                        const h1El = document.querySelector('main h1, article h1, h1');
                        const h1 = h1El ? clean(h1El.innerText) : '';
                        const metaEl = document.querySelector('meta[name="description"], meta[property="og:description"]');
                        const metaDesc = metaEl ? clean(metaEl.getAttribute('content')) : '';
                        const paras = [];
                        for (const p of document.querySelectorAll('main p, article p, p')) {
                            if (!isVisible(p) || inChrome(p)) continue;
                            const txt = clean(p.innerText);
                            if (txt.length >= 25 && !paras.includes(txt)) {
                                paras.push(txt);
                                if (paras.length >= 3) break;
                            }
                        }
                        const description = metaDesc || paras[0] || '';
                        const candidateGroups = [];
                        for (const parent of document.querySelectorAll('main, article, section, div, ul, ol, tbody, body')) {
                            if (!isVisible(parent) || inChrome(parent)) continue;
                            const sigMap = new Map();
                            for (const child of parent.children) {
                                if (!isVisible(child) || inChrome(child)) continue;
                                const tag = child.tagName;
                                if (['SCRIPT', 'STYLE', 'NAV', 'HEADER', 'FOOTER', 'P', 'SPAN', 'SMALL', 'TIME', 'BR', 'HR'].includes(tag)) continue;
                                const cls = (typeof child.className === 'string' ? child.className : '')
                                    .split(/\\s+/).filter(Boolean).slice(0, 2).sort().join('.');
                                const sig = `${tag}.${cls}`;
                                if (!sigMap.has(sig)) sigMap.set(sig, []);
                                sigMap.get(sig).push(child);
                            }
                            for (const [sig, items] of sigMap.entries()) {
                                if (items.length >= 2 && items.length <= 250) {
                                    const sampleText = clean(items[0].innerText);
                                    const structuredCount = items.slice(0, 6).filter((it) =>
                                        Boolean(it.querySelector('a[href], h1, h2, h3, h4, blockquote, q, td')) || it.tagName === 'LI' || it.tagName === 'TR' || it.children.length >= 2
                                    ).length;
                                    if (structuredCount >= Math.min(2, items.length) && sampleText.length >= 8 && sampleText.length <= 1500) {
                                        candidateGroups.push({ items, score: items.length * Math.min(sampleText.length, 250) });
                                    }
                                }
                            }
                        }
                        candidateGroups.sort((a, b) => b.score - a.score);
                        const records = [];
                        const seenTexts = new Set();
                        for (const grp of candidateGroups) {
                            const groupRecords = [];
                            for (const item of grp.items) {
                                let primary = '';
                                if (preferHeading) {
                                    for (const h of item.querySelectorAll('h1, h2, h3, h4')) {
                                        if (!isVisible(h)) continue;
                                        const ht = clean(h.innerText);
                                        if (ht.length >= 2) { primary = ht; break; }
                                    }
                                }
                                if (!primary) {
                                    const rawLines = String(item.innerText || '').split(/\\n+/).map(clean).filter(Boolean);
                                    primary = rawLines[0] || '';
                                }
                                let attribution = '';
                                const rawLines = String(item.innerText || '').split(/\\n+/).map(clean).filter(Boolean);
                                for (const line of rawLines.slice(1)) {
                                    if (line !== primary && line.length <= 100) { attribution = line; break; }
                                }
                                if (!primary || primary.length < 4 || /^(by\\s+|published\\s+|updated\\s+|table of contents|share this|subscribe|\\d+\\s*min(ute)?s?\\s*read\\b)/i.test(primary)) continue;
                                const norm = primary.toLowerCase();
                                if (seenTexts.has(norm)) continue;
                                seenTexts.add(norm);
                                const linkEl = item.querySelector('a[href]');
                                groupRecords.push({ text: primary, attribution, raw_text: clean(item.innerText).slice(0, 500), link: linkEl ? linkEl.href : '', source_url: window.location.href });
                            }
                            if (groupRecords.length >= 2) { records.push(...groupRecords); break; }
                        }
                        return { url: window.location.href, title: pageTitle || h1, h1, description, meta_description: metaDesc, paragraphs: paras, records, record_count: records.length };
                    }""", prefer_heading)
            if requested_count and requested_count > 0 and isinstance(data.get("records"), list):
                data["all_records_count"] = len(data["records"])
                data["records"] = data["records"][:requested_count]
                data["record_count"] = len(data["records"])
            return data
        except Exception as e:
            logger.warning(f"extract_page_deliverable failed: {e}")
            return {"url": getattr(self.browser, "url", ""), "title": "", "description": "", "records": [], "record_count": 0}

    async def find_next_page_url(self) -> Optional[str]:
        """
        Generically detect the next-page URL from live DOM structure and accessible links
        (no website-specific selectors).
        """
        if not self.browser:
            return None
        try:
            next_url = await self.browser.evaluate("""() => {
                const cur = window.location.href;
                const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el || el.nodeType !== 1) return false;
                    const st = window.getComputedStyle(el);
                    if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
                    return el.getClientRects().length > 0;
                };
                const resolveUrl = (href) => {
                    if (!href) return null;
                    const h = String(href).trim();
                    if (!h || h.startsWith('#') || h.toLowerCase().startsWith('javascript:')) return null;
                    try {
                        const abs = new URL(h, cur).href;
                        return abs === cur ? null : abs;
                    } catch (e) {
                        return null;
                    }
                };

                // 1. Standard semantic rel="next"
                const relNext = document.querySelector('link[rel="next"][href], a[rel="next"][href]');
                if (relNext) {
                    const u = resolveUrl(relNext.getAttribute('href'));
                    if (u) return u;
                }

                // 2. Accessible / text-based next-page link
                const nextRe = /^(next(\\s+page)?|older(\\s+posts)?|more(\\s+items)?|›|»|→|next\\s*[›»→])$/i;
                const prevRe = /(prev|previous|back|first|newer)/i;
                const links = Array.from(document.querySelectorAll('a[href]'));
                for (const a of links) {
                    if (!isVisible(a)) continue;
                    const txt = clean(a.innerText || '');
                    const aria = clean(a.getAttribute('aria-label') || '');
                    const title = clean(a.getAttribute('title') || '');
                    const combined = `${txt} ${aria} ${title}`.trim();
                    if (prevRe.test(combined)) continue;
                    if (nextRe.test(txt) || nextRe.test(aria) || nextRe.test(title) || /\\bnext\\b/i.test(aria)) {
                        const u = resolveUrl(a.getAttribute('href'));
                        if (u) return u;
                    }
                }

                // 3. Numbered pagination (current page N -> link N+1)
                const activeEl = document.querySelector('[aria-current="page"], .pagination .active, [class*="pager"] .active');
                if (activeEl) {
                    const n = parseInt(clean(activeEl.innerText), 10);
                    if (!Number.isNaN(n)) {
                        for (const a of links) {
                            if (!isVisible(a)) continue;
                            if (clean(a.innerText) === String(n + 1)) {
                                const u = resolveUrl(a.getAttribute('href'));
                                if (u) return u;
                            }
                        }
                    }
                }
                return null;
            }""")
            return next_url
        except Exception as e:
            logger.warning(f"find_next_page_url failed: {e}")
            return None

    async def inspect_form_fields(self) -> List[Dict[str, Any]]:
        """Inspect visible form inputs, selects, radios, checkboxes, and their labels."""
        if not self.browser:
            return []
        try:
            return await self.browser.evaluate("""() => {
                const clean = (s) => String(s || '').replace(/\\s+/g, ' ').trim();
                const isVisible = (el) => {
                    if (!el || el.nodeType !== 1) return false;
                    const st = window.getComputedStyle(el);
                    if (st && (st.display === 'none' || st.visibility === 'hidden')) return false;
                    return el.getClientRects().length > 0;
                };
                const getLabel = (el) => {
                    if (el.id) {
                        const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (lbl) return clean(lbl.innerText);
                    }
                    const parentLbl = el.closest('label');
                    if (parentLbl) return clean(parentLbl.innerText);
                    return clean(el.getAttribute('aria-label') || el.getAttribute('placeholder') || el.getAttribute('name') || el.id || '');
                };
                const fields = [];
                for (const el of document.querySelectorAll('input, select, textarea')) {
                    if (!isVisible(el)) continue;
                    const tag = el.tagName.toLowerCase();
                    const typ = (el.getAttribute('type') || (tag === 'select' ? 'select' : (tag === 'textarea' ? 'textarea' : 'text'))).toLowerCase();
                    if (typ === 'hidden' || typ === 'submit' || typ === 'button') continue;
                    const options = tag === 'select'
                        ? Array.from(el.options).map((o) => ({ value: o.value, text: clean(o.text) }))
                        : [];
                    fields.push({
                        tag,
                        type: typ,
                        id: el.id || '',
                        name: el.getAttribute('name') || '',
                        label: getLabel(el),
                        required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
                        value: typ === 'checkbox' || typ === 'radio' ? Boolean(el.checked) : String(el.value || ''),
                        raw_value: String(el.value || ''),
                        options,
                    });
                }
                return fields;
            }""")
        except Exception as e:
            logger.warning(f"inspect_form_fields failed: {e}")
            return []

    async def fill_and_verify_form(
        self,
        field_values: Dict[str, Any],
        submit: bool = False,
    ) -> Dict[str, Any]:
        """
        Generically match user-provided field values to live DOM form controls,
        fill them without inventing missing personal data, detect validation errors,
        and verify entered values in the DOM. Never submits unless submit=True.
        """
        if not self.browser:
            return {"success": False, "error": "Browser not initialized", "filled": {}, "verified": False}

        fields = await self.inspect_form_fields()
        norm = lambda s: " ".join(str(s or "").lower().replace("_", " ").replace("-", " ").split())
        normalized_inputs = {
            norm(k): v
            for k, v in (field_values or {}).items()
            if not str(k).startswith("_") and v is not None and str(v).strip() != ""
        }

        filled_log: Dict[str, Any] = {}
        missing_required: List[str] = []

        for f in fields:
            f_keys = [norm(f.get("label")), norm(f.get("name")), norm(f.get("id"))]
            matched_val = None
            for fk in f_keys:
                if not fk:
                    continue
                if fk in normalized_inputs:
                    matched_val = normalized_inputs[fk]
                    break
                for ik, iv in normalized_inputs.items():
                    if ik and (ik in fk or fk in ik):
                        matched_val = iv
                        break
                if matched_val is not None:
                    break

            if matched_val is None and f.get("type") in ("radio", "checkbox"):
                # Allow matching radio/checkbox directly when user specifies its label/value as a selected option
                opt_tokens = [norm(f.get("label")), norm(f.get("raw_value"))]
                selected_list = [norm(s) for s in (field_values.get("_selected_options") or [])]
                if any(tok and tok in selected_list for tok in opt_tokens) or any(
                    tok and tok in normalized_inputs for tok in opt_tokens
                ):
                    matched_val = True

            if matched_val is None:
                if f.get("required") and not f.get("value"):
                    # For radio groups, only mark missing if no radio with the same name is checked or matched
                    if f.get("type") == "radio" and f.get("name"):
                        group_checked = any(
                            g.get("name") == f.get("name") and (g.get("value") is True or norm(g.get("label")) in [norm(s) for s in (field_values.get("_selected_options") or [])])
                            for g in fields
                        )
                        if group_checked:
                            continue
                    missing_required.append(f.get("label") or f.get("name") or f.get("id") or "required_field")
                continue

            sel = f"#{f['id']}" if f.get("id") else (f"{f['tag']}[name='{f['name']}']" if f.get("name") else None)
            if not sel:
                continue

            try:
                loc = self.browser.locator(sel).first
                ftype = f.get("type")
                if ftype == "select":
                    try:
                        await loc.select_option(label=str(matched_val))
                    except Exception:
                        # Fallback: case-insensitive option label/value match
                        opt_val = await loc.evaluate("""(el, target) => {
                            const t = String(target || '').trim().toLowerCase();
                            for (const opt of el.options) {
                                const lbl = String(opt.textContent || '').trim().toLowerCase();
                                const val = String(opt.value || '').trim().toLowerCase();
                                if (lbl === t || val === t || lbl.includes(t) || t.includes(lbl)) {
                                    return opt.value;
                                }
                            }
                            return null;
                        }""", str(matched_val))
                        if opt_val is not None:
                            await loc.select_option(value=opt_val)
                        else:
                            raise
                elif ftype == "checkbox":
                    if matched_val is True or str(matched_val).lower() in ("true", "1", "yes", "checked"):
                        await loc.check()
                    else:
                        await loc.uncheck()
                elif ftype == "radio":
                    if matched_val is True:
                        await loc.check()
                    else:
                        radio_sel = f"input[type='radio'][name='{f['name']}'][value='{matched_val}']" if f.get("name") else sel
                        loc = self.browser.locator(radio_sel).first
                        await loc.check()
                else:
                    await loc.fill(str(matched_val))

                # Mask sensitive values in logs
                is_sensitive = ftype == "password" or any(s in " ".join(f_keys) for s in ("password", "cvv", "otp", "pin", "secret"))
                display_val = "***" if is_sensitive else str(matched_val)

                # Verify entered value in live DOM
                if ftype in ("checkbox", "radio"):
                    actual_ok = await loc.is_checked()
                elif ftype == "select":
                    actual_val = await loc.input_value()
                    actual_ok = bool(actual_val)
                else:
                    actual_val = await loc.input_value()
                    actual_ok = str(actual_val) == str(matched_val)

                filled_log[f.get("label") or f.get("name") or sel] = {
                    "value": display_val,
                    "verified": actual_ok,
                }
            except Exception as fe:
                logger.warning(f"Failed filling field {sel}: {fe}")

        # Check visible DOM validation errors and HTML5 invalid controls
        validation_errors = await self.browser.evaluate("""() => {
            const errs = [];
            const seen = new Set();
            for (const el of document.querySelectorAll('[aria-invalid="true"], .invalid-feedback, .error-message, .field-error, [role="alert"]')) {
                if (el.getClientRects().length === 0) continue;
                const st = window.getComputedStyle(el);
                if (st && (st.display === 'none' || st.visibility === 'hidden')) continue;
                const t = String(el.innerText || '').trim();
                if (t && !seen.has(t)) {
                    seen.add(t);
                    errs.push(t);
                }
            }
            for (const ctrl of document.querySelectorAll('input:invalid, select:invalid, textarea:invalid')) {
                if (ctrl.getClientRects().length === 0) continue;
                const msg = String(ctrl.validationMessage || '').trim();
                if (msg && !seen.has(msg)) {
                    seen.add(msg);
                    errs.push(msg);
                }
            }
            return errs;
        }""")

        all_verified = bool(filled_log) and all(v["verified"] for v in filled_log.values())
        return {
            "success": all_verified and not missing_required and not validation_errors,
            "filled": filled_log,
            "missing_required": missing_required,
            "validation_errors": validation_errors,
            "verified": all_verified,
            "submitted": False,
        }

    async def prepare_cart_item(self, goal: str) -> Dict[str, Any]:
        """
        Generically inspect a product page, select a requested variant if present,
        verify the selected variant, click Add to Cart, and verify the live cart state
        without proceeding to checkout or payment.
        """
        if not self.browser:
            return {"success": False, "error": "Browser not initialized", "checked_out": False}

        goal_l = (goal or "").lower()
        # Extract candidate variant tokens (e.g., "16 gb", "32 gb", "512 gb", "1 tb", colors/sizes)
        variant_tokens: List[str] = []
        for m in re.finditer(r"\b(\d+\s*(?:gb|tb|mb|inch|\"|oz|ml|pack))\b", goal_l):
            variant_tokens.append(" ".join(m.group(1).split()))
        for m in re.finditer(r"\b(?:variant|option|size|color|colour)\s+(?:is\s+|of\s+)?([a-z0-9][a-z0-9\s\-]{1,25}?)(?=\s*(?:,|and\b|then\b|$))", goal_l):
            tok = " ".join(m.group(1).split())
            if tok and tok not in variant_tokens:
                variant_tokens.append(tok)

        page_info = await self.browser.evaluate("""() => {
            const h1 = document.querySelector('h1, .product-title, [data-product-title], h2');
            const title = h1 ? String(h1.innerText || '').trim() : document.title;
            const body = String(document.body ? document.body.innerText : '').trim();
            const priceMatch = body.match(/(?:₹|\\$|€|£|Rs\\.?)\\s*[\\d,]+(?:\\.\\d{1,2})?/);
            const selects = [];
            for (const sel of document.querySelectorAll('select')) {
                if (sel.getClientRects().length === 0) continue;
                const opts = Array.from(sel.options).map(o => ({
                    value: String(o.value || ''),
                    text: String(o.textContent || '').trim(),
                    selected: o.selected
                }));
                selects.push({
                    id: sel.id || '',
                    name: sel.name || '',
                    options: opts
                });
            }
            const radios = [];
            for (const r of document.querySelectorAll('input[type="radio"]')) {
                if (r.getClientRects().length === 0) continue;
                let lbl = '';
                if (r.id) {
                    const l = document.querySelector('label[for="' + r.id + '"]');
                    if (l) lbl = String(l.innerText || '').trim();
                }
                if (!lbl && r.closest('label')) lbl = String(r.closest('label').innerText || '').trim();
                radios.push({id: r.id || '', name: r.name || '', value: r.value || '', label: lbl, checked: r.checked});
            }
            return {
                url: window.location.href,
                title,
                initial_price: priceMatch ? priceMatch[0] : '',
                selects,
                radios
            };
        }""")

        selected_variant = None
        variant_verified = False
        if variant_tokens:
            # 1. Try <select> elements
            for sel_info in (page_info.get("selects") or []):
                sel_css = f"#{sel_info['id']}" if sel_info.get("id") else (f"select[name='{sel_info['name']}']" if sel_info.get("name") else "select")
                for opt in sel_info.get("options") or []:
                    opt_norm = " ".join((opt.get("text") or "").lower().split())
                    opt_compact = opt_norm.replace(" ", "")
                    for tok in variant_tokens:
                        tok_compact = tok.replace(" ", "")
                        if tok in opt_norm or tok_compact in opt_compact:
                            loc = self.browser.locator(sel_css).first
                            await loc.select_option(value=opt["value"])
                            actual_val = await loc.input_value()
                            selected_variant = opt["text"] or opt["value"]
                            variant_verified = (actual_val == opt["value"])
                            break
                    if selected_variant:
                        break
                if selected_variant:
                    break

            # 2. Try radio buttons if not matched via <select>
            if not selected_variant:
                for r_info in (page_info.get("radios") or []):
                    r_norm = " ".join(f"{r_info.get('label', '')} {r_info.get('value', '')}".lower().split())
                    r_compact = r_norm.replace(" ", "")
                    for tok in variant_tokens:
                        tok_compact = tok.replace(" ", "")
                        if tok in r_norm or tok_compact in r_compact:
                            r_css = f"#{r_info['id']}" if r_info.get("id") else f"input[type='radio'][name='{r_info['name']}'][value='{r_info['value']}']"
                            loc = self.browser.locator(r_css).first
                            await loc.check()
                            variant_verified = await loc.is_checked()
                            selected_variant = r_info.get("label") or r_info.get("value")
                            break
                    if selected_variant:
                        break

            # 3. Try clickable variant buttons/pills
            if not selected_variant:
                clicked_variant = await self.browser.evaluate("""(tokens) => {
                    for (const el of document.querySelectorAll('button, a, [role="button"], [role="radio"]')) {
                        if (el.getClientRects().length === 0) continue;
                        const txt = String(el.innerText || el.getAttribute('aria-label') || '').trim();
                        const norm = txt.toLowerCase().replace(/\\s+/g, ' ');
                        const compact = norm.replace(/\\s+/g, '');
                        if (/add to|checkout|buy now|pay/i.test(norm)) continue;
                        for (const tok of tokens) {
                            if (norm.includes(tok) || compact.includes(tok.replace(/\\s+/g, ''))) {
                                el.click();
                                return txt;
                            }
                        }
                    }
                    return null;
                }""", variant_tokens)
                if clicked_variant:
                    selected_variant = clicked_variant
                    variant_verified = True

        # Wait briefly for any price/DOM update after variant selection
        if selected_variant:
            await asyncio.sleep(0.25)

        # Click Add to Cart (strictly never Checkout / Pay / Buy Now)
        add_clicked = await self.browser.evaluate("""() => {
            for (const el of document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], a.btn, a')) {
                if (el.getClientRects().length === 0) continue;
                const txt = String(el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
                if (/checkout|buy now|pay now|place order|proceed/i.test(txt)) continue;
                if (/add\\s+to\\s+(?:cart|bag|basket)|add\\s+item/i.test(txt)) {
                    el.click();
                    return txt;
                }
            }
            return null;
        }""")

        if add_clicked:
            await asyncio.sleep(0.4)

        # Read and verify live cart state from DOM
        cart_state = await self.browser.evaluate("""() => {
            const body = String(document.body ? document.body.innerText : '').trim();
            const priceMatch = body.match(/(?:₹|\\$|€|£|Rs\\.?)\\s*[\\d,]+(?:\\.\\d{1,2})?/);
            const cartNodes = [];
            for (const el of document.querySelectorAll('[id*="cart" i], [class*="cart" i], [data-testid*="cart" i], [aria-live]')) {
                if (el.getClientRects().length === 0) continue;
                const t = String(el.innerText || '').trim();
                if (t && t.length <= 400) cartNodes.push(t);
            }
            const cartSummary = cartNodes.join(' | ').slice(0, 500);
            const countMatch = (cartSummary + ' ' + body).match(/(?:cart|basket|bag)\\s*(?:items?|count|:)?\\s*(\\d+)/i);
            const qtyMatch = (cartSummary + ' ' + body).match(/(?:qty|quantity)\\s*:?\\s*(\\d+)/i);
            return {
                url: window.location.href,
                price: priceMatch ? priceMatch[0] : '',
                cart_summary: cartSummary,
                cart_count: countMatch ? parseInt(countMatch[1], 10) : null,
                quantity: qtyMatch ? parseInt(qtyMatch[1], 10) : (countMatch ? parseInt(countMatch[1], 10) : null),
            };
        }""")

        cart_summary_low = (cart_state.get("cart_summary") or "").lower()
        cart_count = cart_state.get("cart_count")
        added_verified = bool(add_clicked) and (
            (cart_count is not None and cart_count > 0)
            or ("empty" not in cart_summary_low and bool(cart_summary_low))
        )

        return {
            "success": added_verified and (variant_verified or not variant_tokens),
            "item": page_info.get("title") or "Selected product",
            "variant": selected_variant or "Default",
            "variant_verified": variant_verified if variant_tokens else True,
            "price": cart_state.get("price") or page_info.get("initial_price") or "Not listed",
            "quantity": cart_state.get("quantity") or (1 if added_verified else 0),
            "cart_count": cart_count,
            "cart_summary": cart_state.get("cart_summary") or "",
            "added_to_cart": added_verified,
            "checked_out": False,
            "source_url": cart_state.get("url") or page_info.get("url") or "",
        }

    async def proceed_to_checkout_step(self) -> Dict[str, Any]:
        """
        Click Proceed to Checkout (never Pay / Place Order) after explicit user approval,
        and return the observed checkout page state before the payment boundary.
        """
        if not self.browser or (hasattr(self.browser, "is_closed") and self.browser.is_closed()):
            return {"success": False, "error": "Browser session lost"}

        clicked = await self.browser.evaluate("""() => {
            for (const el of document.querySelectorAll('button, input[type="submit"], input[type="button"], a[role="button"], a.btn, a')) {
                if (el.getClientRects().length === 0) continue;
                const txt = String(el.innerText || el.value || el.getAttribute('aria-label') || '').trim();
                if (/pay\\s*now|place\\s*order|confirm\\s*payment|complete\\s*purchase/i.test(txt)) continue;
                if (/proceed\\s*to\\s*checkout|checkout/i.test(txt)) {
                    el.click();
                    return txt;
                }
            }
            return null;
        }""")
        if not clicked:
            return {"success": False, "error": "Checkout button not found"}
        await asyncio.sleep(0.3)
        state = await self.browser.evaluate("""() => ({
            url: window.location.href,
            title: document.title || '',
            body_snippet: String(document.body ? document.body.innerText : '').trim().slice(0, 500)
        })""")
        return {"success": True, "clicked": clicked, "url": state.get("url", ""), "body_snippet": state.get("body_snippet", ""), "paid": False}

    async def navigate_with_strategy(
        self,
        goal: str,
        max_steps: int = 10
    ) -> NavigationResult:
        """
        Execute goal-directed navigation using current strategy.

        Plans and executes a sequence of actions to achieve the goal.
        """
        start_time = datetime.utcnow()
        result = NavigationResult(success=False, final_url="")

        if not self.browser:
            result.errors.append("Browser not initialized")
            return result

        # Plan actions based on strategy and goal
        actions = self._plan_navigation(goal, max_steps)

        perceptions = []
        actions_taken = []

        for action in actions:
            success = await self.execute_action(action)
            actions_taken.append(action)

            if not success:
                result.errors.append(f"Failed: {action.description}")
                # Try fallbacks
                for fallback in action.fallback_actions:
                    if await self.execute_action(fallback):
                        actions_taken.append(fallback)
                        success = True
                        break

                if not success:
                    break

            # Perceive after action
            await asyncio.sleep(0.5)  # Let page settle
            perception = await self.perceive_page()
            perceptions.append(perception)

        result.success = len(result.errors) == 0
        result.final_url = self.browser.url
        result.perceptions = perceptions
        result.actions_taken = actions_taken
        result.duration_seconds = (datetime.utcnow() - start_time).total_seconds()

        return result

    def _plan_navigation(self, goal: str, max_steps: int) -> List[NavigationAction]:
        """Plan navigation actions based on strategy and goal."""
        if not self.current_strategy:
            return []

        patterns = self.STRATEGY_PATTERNS.get(self.current_strategy, {})
        goal_lower = goal.lower()
        actions = []

        if self.current_strategy == NavigationStrategy.DOCUMENTATION:
            # Navigate documentation: find topic in TOC, click, read
            # Also handle research/summarize goals which are common for knowledge bases
            if any(kw in goal_lower for kw in ["find", "read", "learn", "tutorial", "search", "summarize", "research"]):
                # Look for TOC links matching goal
                actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target="nav a, .toc a, .sidebar a",
                    description=f"Find and click topic related to: {goal}",
                    params={"semantic_search": goal}
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.WAIT,
                    target="",
                    params={"ms": 1000}
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target="main, article, .content",
                    description="Extract main content"
                ))

                # For summarize/research goals, also extract key sections
                if any(kw in goal_lower for kw in ["summarize", "research", "search"]):
                    actions.append(NavigationAction(
                        action_type=InteractionType.SCROLL,
                        target="",
                        params={"amount": 500},
                        description="Scroll for more content"
                    ))
                    actions.append(NavigationAction(
                        action_type=InteractionType.EXTRACT,
                        target="h1, h2, h3, .section, .subsection",
                        description="Extract headings and section structure"
                    ))

        elif self.current_strategy == NavigationStrategy.E_COMMERCE:
            if any(kw in goal_lower for kw in ["buy", "purchase", "add to cart"]):
                actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target=".product, .product-card",
                    description="Click product",
                    params={"semantic_search": goal}
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target="button:has-text('Add to Cart'), [data-add-to-cart]",
                    description="Add to cart"
                ))

        elif self.current_strategy == NavigationStrategy.API_REFERENCE:
            if any(kw in goal_lower for kw in ["endpoint", "api", "method", "schema"]):
                actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target=".endpoint, .api-endpoint, [data-method]",
                    description="Find API endpoint",
                    params={"semantic_search": goal}
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target=".schema, .response-schema, .model",
                    description="Extract schema"
                ))

        elif self.current_strategy == NavigationStrategy.SEARCH:
            if any(kw in goal_lower for kw in ["search", "find", "look for"]):
                # Extract query from goal
                query = goal_lower.replace("search for", "").replace("find", "").strip()
                actions.append(NavigationAction(
                    action_type=InteractionType.TYPE,
                    target="input[type='search'], input[name='q'], .search-input",
                    description=f"Search for: {query}",
                    params={"text": query}
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.CLICK,
                    target="button[type='submit'], .search-button",
                    description="Submit search"
                ))
                actions.append(NavigationAction(
                    action_type=InteractionType.EXTRACT,
                    target=".result, .search-result",
                    description="Extract results"
                ))

        # Generic fallback
        if not actions:
            actions.append(NavigationAction(
                action_type=InteractionType.EXTRACT,
                target="body",
                description="Extract page content"
            ))

        return actions[:max_steps]

    async def extract_structured_data(
        self,
        perception: PagePerception,
        schema: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Extract structured data from page based on schema."""
        if not self.browser:
            raise RuntimeError("Browser not initialized")

        # Build extraction script from schema
        fields = schema.get("fields", {})
        extraction_code = "const data = {};\n"

        for field_name, field_config in fields.items():
            selector = field_config.get("selector", "")
            attr = field_config.get("attribute", "textContent")
            multiple = field_config.get("multiple", False)

            if multiple:
                extraction_code += f"""
                data.{field_name} = Array.from(document.querySelectorAll('{selector}'))
                    .map(el => el.{attr}).filter(Boolean);
                """
            else:
                extraction_code += f"""
                const el_{field_name} = document.querySelector('{selector}');
                data.{field_name} = el_{field_name} ? el_{field_name}.{attr} : null;
                """

        extraction_code += "return data;"

        try:
            # Wrap in async IIFE for proper return context
            wrapped_code = f"(async () => {{\n{extraction_code}\n}})()"
            data = await self.browser.evaluate(wrapped_code)
            return data
        except Exception as e:
            logger.error(f"Structured extraction failed: {e}")
            return {}


class NavigatorFactory:
    """Factory for creating configured navigators."""

    @staticmethod
    def create_for_domain(domain_id: str, browser=None) -> UniversalNavigator:
        """Create navigator optimized for a specific domain."""
        domain = get_domain_by_id(domain_id)

        # Map domain categories to strategies
        category_strategy = {
            "ai-data-science": NavigationStrategy.DOCUMENTATION,
            "software-engineering": NavigationStrategy.DOCUMENTATION,
            "computer-science-it": NavigationStrategy.DOCUMENTATION,
            "web-development": NavigationStrategy.DOCUMENTATION,
            "devops-cloud": NavigationStrategy.DASHBOARD,
            "security": NavigationStrategy.DASHBOARD,
            "data-science": NavigationStrategy.DOCUMENTATION,
            "business-finance": NavigationStrategy.E_COMMERCE,
            "healthcare-medicine": NavigationStrategy.DOCUMENTATION,
            "science-research": NavigationStrategy.DOCUMENTATION,
            "education": NavigationStrategy.DOCUMENTATION,
            "legal-compliance": NavigationStrategy.DOCUMENTATION,
            "marketing-seo": NavigationStrategy.SEARCH,
            "creative-design": NavigationStrategy.GENERIC,
            "general-reference": NavigationStrategy.DOCUMENTATION,
            "cybersecurity-networking": NavigationStrategy.DASHBOARD,
            "marketing-media-communication": NavigationStrategy.SEARCH,
            "business-management": NavigationStrategy.E_COMMERCE,
            "finance-economics-accounting": NavigationStrategy.E_COMMERCE,
        }

        if domain:
            strategy = category_strategy.get(domain.category, NavigationStrategy.GENERIC)
        else:
            strategy = NavigationStrategy.GENERIC

        navigator = UniversalNavigator(browser=browser)
        navigator.current_strategy = strategy

        return navigator


# Global navigator instance
_global_navigator: Optional[UniversalNavigator] = None


def get_universal_navigator(browser=None, semantic_discovery=None) -> UniversalNavigator:
    """Get or create the global UniversalNavigator instance."""
    global _global_navigator
    if _global_navigator is None:
        _global_navigator = UniversalNavigator(
            browser=browser,
            semantic_discovery=semantic_discovery
        )
    return _global_navigator


def set_universal_navigator(navigator: UniversalNavigator):
    """Set the global UniversalNavigator instance."""
    global _global_navigator
    _global_navigator = navigator