from typing import List, Dict, Any, Tuple, Optional, Literal, Set
from dataclasses import dataclass, field
from playwright.async_api import Page, ElementHandle
from backend.schemas.observation import DOMElement
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode
import hashlib
import json
import re
import time
from collections import Counter
from urllib.parse import urlparse


@dataclass
class Region:
    """Represents a semantic region of the page."""
    name: str  # header, sidebar, main, footer, etc.
    selector: str
    bbox: Dict[str, float]
    element_ids: List[int] = field(default_factory=list)


@dataclass
class ContentArea:
    """Represents a content area with specific semantic meaning."""
    area_type: str  # article_list, product_grid, search_results, form, etc.
    selector: str
    bbox: Dict[str, float]
    element_count: int
    confidence: float


@dataclass
class NavigationPattern:
    """Represents a detected navigation pattern."""
    pattern_type: Literal['pagination', 'category_menu', 'faceted_search', 'infinite_scroll', 'view_all', 'load_more']
    selector: str
    confidence: float
    next_page_indicator: Optional[str] = None
    max_pages_detected: Optional[int] = None


@dataclass
class MutationObserverConfig:
    """Configuration for mutation observer on dynamic regions."""
    selector: str
    attributes: List[str] = field(default_factory=lambda: ["childList", "subtree", "attributes"])
    description: str = ""


@dataclass
class StaleElementInfo:
    """Information about a stale element for recovery."""
    original_selector: str
    original_text: str
    original_bbox: Dict[str, float]
    last_seen: float
    candidate_selectors: List[str] = field(default_factory=list)
    recovery_attempts: int = 0


@dataclass
class AccessibilityNode:
    """Represents a node in the accessibility tree."""
    role: str
    name: str
    description: Optional[str] = None
    children: List["AccessibilityNode"] = field(default_factory=list)
    bbox: Optional[Dict[str, float]] = None
    element_id: Optional[int] = None


@dataclass
class PageStructure:
    """Complete semantic page structure analysis."""
    navigation_patterns: List[NavigationPattern] = field(default_factory=list)
    interactive_regions: List[Region] = field(default_factory=list)
    content_areas: List[ContentArea] = field(default_factory=list)
    mutation_observers: List[MutationObserverConfig] = field(default_factory=list)
    trust_score: float = 1.0  # 0-1, how stable the structure appears
    accessibility_tree: Optional[AccessibilityNode] = None
    lazy_load_indicators: List[str] = field(default_factory=list)
    spa_navigation_detected: bool = False


@dataclass
class InspectionResult:
    """Result of pre-action element inspection."""
    is_safe_to_interact: bool
    element_state: Dict[str, Any]  # visible, enabled, stable, not_obscured
    warnings: List[str] = field(default_factory=list)
    suggested_adjustments: List[str] = field(default_factory=list)
    overlay_elements: List[DOMElement] = field(default_factory=list)
    confidence: float = 1.0


class DOMExtractor:
    EXTRACT_JS = """
() => {
    const isVisible = (elem) => {
        if (!elem) return false;
        const style = window.getComputedStyle(elem);
        if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
        const rect = elem.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    };

    const getAccessibleName = (el) => {
        // Priority order for accessible name computation
        // 1. aria-labelledby
        const labelledBy = el.getAttribute('aria-labelledby');
        if (labelledBy) {
            const labelEl = document.getElementById(labelledBy);
            if (labelEl) return (labelEl.innerText || labelEl.textContent || '').trim();
        }
        // 2. aria-label
        const ariaLabel = el.getAttribute('aria-label');
        if (ariaLabel) return ariaLabel.trim();
        // 3. Associated label element
        if (el.id) {
            const label = document.querySelector(`label[for="${el.id}"]`);
            if (label) return (label.innerText || label.textContent || '').trim();
        }
        // 4. Parent label
        const parentLabel = el.closest('label');
        if (parentLabel && parentLabel !== el) {
            const text = (parentLabel.innerText || parentLabel.textContent || '').trim();
            const elText = (el.innerText || el.textContent || '').trim();
            return text.replace(elText, '').trim();
        }
        // 5. title attribute
        const title = el.getAttribute('title');
        if (title) return title.trim();
        // 6. name attribute
        const name = el.getAttribute('name');
        if (name) return name.trim();
        // 7. placeholder for inputs
        const placeholder = el.getAttribute('placeholder');
        if (placeholder) return placeholder.trim();
        // 8. Inner text content
        return (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ').substring(0, 120);
    };

    const getSemanticRole = (el) => {
        // Explicit role attribute takes precedence
        const explicitRole = el.getAttribute('role');
        if (explicitRole) return explicitRole;

        // Implicit roles based on tag and attributes
        const tag = el.tagName.toLowerCase();
        switch (tag) {
            case 'a': return el.hasAttribute('href') ? 'link' : 'button';
            case 'button': return 'button';
            case 'input': {
                const type = (el.getAttribute('type') || 'text').toLowerCase();
                if (['checkbox', 'radio'].includes(type)) return type;
                return 'textbox';
            }
            case 'textarea': return 'textbox';
            case 'select': return 'combobox';
            case 'img': return 'img';
            case 'form': return 'form';
            case 'nav': return 'navigation';
            case 'main': return 'main';
            case 'header': return 'banner';
            case 'footer': return 'contentinfo';
            case 'aside': return 'complementary';
            case 'section': return 'region';
            case 'article': return 'article';
            default: return tag;
        }
    };

    const isInteractive = (el) => {
        const tag = el.tagName.toLowerCase();
        const role = el.getAttribute('role') || '';

        // Standard interactive elements
        if (['a', 'button', 'input', 'textarea', 'select'].includes(tag)) return true;
        if (el.hasAttribute('href')) return true;

        // ARIA interactive roles
        const interactiveRoles = [
            'button', 'link', 'checkbox', 'radio', 'menuitem', 'menuitemcheckbox',
            'menuitemradio', 'option', 'tab', 'textbox', 'searchbox', 'spinbutton',
            'slider', 'scrollbar', 'treeitem', 'gridcell', 'columnheader', 'rowheader'
        ];
        if (interactiveRoles.includes(role)) return true;

        // tabindex indicates focusable
        if (el.hasAttribute('tabindex')) {
            const tabIndex = parseInt(el.getAttribute('tabindex'), 10);
            if (!isNaN(tabIndex) && tabIndex >= 0) return true;
        }

        // onclick or other event handlers
        if (el.onclick || el.getAttribute('onclick')) return true;

        return false;
    };

    const interactiveSelectors = [
        'a[href]', 'button', 'input', 'textarea', 'select',
        '[role="button"]', '[role="link"]', '[role="textbox"]',
        '[role="checkbox"]', '[role="radio"]', '[role="menuitem"]',
        '[role="tab"]', '[role="option"]', '[role="slider"]',
        '[role="combobox"]', '[role="listbox"]', '[role="treeitem"]',
        '[tabindex="0"]', '[onclick]', '[data-action]'
    ];

    const elements = [];
    let idCounter = 1;
    const candidates = document.querySelectorAll(interactiveSelectors.join(', '));

    candidates.forEach((el) => {
        if (!isVisible(el)) return;
        if (!isInteractive(el)) return;

        // assign temporary attribute
        el.setAttribute('data-bennie-id', idCounter);

        const rect = el.getBoundingClientRect();
        const text = (el.innerText || el.textContent || '').trim().replace(/\\s+/g, ' ').substring(0, 120);
        const accessibleName = getAccessibleName(el);
        const role = getSemanticRole(el);
        const value = el.value || '';
        const placeholder = el.getAttribute('placeholder') || '';
        const href = el.getAttribute('href') || '';
        const ariaDescribedBy = el.getAttribute('aria-describedby') || '';
        const ariaExpanded = el.getAttribute('aria-expanded') || '';
        const ariaControls = el.getAttribute('aria-controls') || '';
        const ariaHasPopup = el.getAttribute('aria-haspopup') || '';
        const ariaLevel = el.getAttribute('aria-level') || '';
        const ariaSelected = el.getAttribute('aria-selected') || '';
        const ariaChecked = el.getAttribute('aria-checked') || '';
        const ariaDisabled = el.getAttribute('aria-disabled') || '';
        const ariaRequired = el.getAttribute('aria-required') || '';
        const ariaInvalid = el.getAttribute('aria-invalid') || '';
        const disabled = el.disabled || el.hasAttribute('disabled');
        const readonly = el.readOnly || el.hasAttribute('readonly');
        const required = el.required || el.hasAttribute('required');

        elements.push({
            id: idCounter,
            tag: el.tagName.toLowerCase(),
            role: role,
            name: accessibleName,
            text: text,
            value: value,
            placeholder: placeholder,
            href: href,
            selector: `[data-bennie-id="${idCounter}"]`,
            bbox: {
                x: Math.round(rect.left + rect.width / 2),
                y: Math.round(rect.top + rect.height / 2),
                left: Math.round(rect.left),
                top: Math.round(rect.top),
                width: Math.round(rect.width),
                height: Math.round(rect.height),
                scroll_x: Math.round(window.scrollX || 0),
                scroll_y: Math.round(window.scrollY || 0),
                vw: window.innerWidth || 0,
                vh: window.innerHeight || 0
            },
            aria: {
                describedby: ariaDescribedBy,
                expanded: ariaExpanded,
                controls: ariaControls,
                haspopup: ariaHasPopup,
                level: ariaLevel,
                selected: ariaSelected,
                checked: ariaChecked,
                disabled: ariaDisabled,
                required: ariaRequired,
                invalid: ariaInvalid
            },
            states: {
                disabled: disabled,
                readonly: readonly,
                required: required
            }
        });
        idCounter++;
    });

    return elements;
}
"""

    @staticmethod
    async def get_dom_fingerprint(page: Page) -> str:
        """Lightweight DOM state signature for detecting whether page content mutated."""
        try:
            sig = await page.evaluate(
                """() => {
                    const bodyLen = document.body ? (document.body.innerText || '').length : 0;
                    const elCount = document.querySelectorAll('a,button,input,textarea,select').length;
                    const scrollH = document.body ? document.body.scrollHeight : 0;
                    return `${location.href}|${document.title}|${bodyLen}|${elCount}|${scrollH}`;
                }"""
            )
            return str(sig or page.url)
        except Exception:
            return page.url

    @staticmethod
    async def extract_interactive_elements(page: Page) -> List[DOMElement]:
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("oculus_perception") as span:
            span.set_attribute("bennie.component", "oculus")
            try:
                raw_elements = await page.evaluate(DOMExtractor.EXTRACT_JS)
                # Filter to DOMElement fields, preserving extra data in bbox or custom attr
                elements = []
                for e in raw_elements[:150]:  # Bound context
                    # Create DOMElement with core fields
                    dom_elem = DOMElement(
                        id=e.get("id", 0),
                        tag=e.get("tag", "div"),
                        role=e.get("role", ""),
                        name=e.get("name", ""),
                        text=e.get("text", ""),
                        value=e.get("value", ""),
                        placeholder=e.get("placeholder", ""),
                        href=e.get("href", ""),
                        is_interactive=True,
                        selector=e.get("selector", ""),
                        bbox=e.get("bbox", {})
                    )
                    # Store ARIA and state info in bbox for later access
                    if "aria" in e or "states" in e:
                        if dom_elem.bbox is None:
                            dom_elem.bbox = {}
                        dom_elem.bbox["_aria"] = e.get("aria", {})
                        dom_elem.bbox["_states"] = e.get("states", {})
                    elements.append(dom_elem)
                span.set_attribute("oculus.element_count", len(elements))
                span.set_status(StatusCode.OK)
                return elements
            except Exception as exc:
                span.set_status(StatusCode.ERROR, description=str(exc))
                return []

    @staticmethod
    async def extract_accessibility_tree(page: Page) -> Optional[AccessibilityNode]:
        """Extract the accessibility tree for semantic understanding."""
        try:
            tree_data = await page.evaluate(
                """() => {
                    const buildTree = (node, maxDepth = 4, depth = 0) => {
                        if (depth > maxDepth) return null;
                        const role = node.getAttribute?.('role') || node.tagName?.toLowerCase();
                        const name = node.getAttribute?.('aria-label') ||
                                     node.getAttribute?.('title') ||
                                     (node.innerText || '').trim().substring(0, 80);
                        if (!name && !['document', 'application', 'main', 'navigation', 'banner', 'contentinfo', 'complementary', 'region', 'article'].includes(role)) {
                            return null;
                        }
                        const rect = node.getBoundingClientRect?.();
                        const bbox = rect && rect.width > 0 && rect.height > 0 ? {
                            x: Math.round(rect.left + rect.width / 2),
                            y: Math.round(rect.top + rect.height / 2),
                            left: Math.round(rect.left),
                            top: Math.round(rect.top),
                            width: Math.round(rect.width),
                            height: Math.round(rect.height)
                        } : null;

                        const children = [];
                        if (node.children) {
                            for (const child of node.children) {
                                const childTree = buildTree(child, maxDepth, depth + 1);
                                if (childTree) children.push(childTree);
                            }
                        }
                        return { role, name, bbox, children };
                    };
                    return buildTree(document.documentElement);
                }"""
            )
            if tree_data:
                return DOMExtractor._dict_to_accessibility_node(tree_data)
            return None
        except Exception:
            return None

    @staticmethod
    def _dict_to_accessibility_node(data: Dict) -> AccessibilityNode:
        """Convert dict from JS to AccessibilityNode."""
        return AccessibilityNode(
            role=data.get("role", ""),
            name=data.get("name", ""),
            bbox=data.get("bbox"),
            children=[DOMExtractor._dict_to_accessibility_node(c) for c in data.get("children", [])]
        )

    @staticmethod
    def format_dom_summary(
        elements: List[DOMElement],
        max_elements: int = 45,
        max_chars: int = 1600,
        goal: str = "",
    ) -> str:
        """
        Formats compact DOM elements for model context:
        - prioritizes inputs/selects/textareas and unique buttons while capping repeated
          identical action buttons (e.g., 20x 'Add to basket') at 2 so content links remain visible
        - optionally promotes links matching meaningful keywords from the goal
        """
        import re
        from collections import Counter

        form_controls = [e for e in elements if e.tag in ("input", "textarea", "select")]
        buttons = [e for e in elements if e.tag == "button"]
        links = [e for e in elements if e.tag not in ("input", "textarea", "select", "button")]

        # Cap identical repeated button/link labels (preserving up to 2 occurrences)
        label_counts: Counter = Counter()
        deduped_buttons: List[DOMElement] = []
        for e in buttons:
            key = (e.tag, (e.text or e.name or "").strip().lower())
            if key[1] and label_counts[key] >= 2:
                continue
            label_counts[key] += 1
            deduped_buttons.append(e)

        # Promote links whose text/name/href match meaningful goal words above generic nav chrome
        stop_words = {
            "open", "navigate", "into", "from", "with", "that", "this", "page", "site",
            "website", "first", "listing", "extract", "find", "and", "the", "for", "category",
        }
        goal_terms = {
            w for w in re.findall(r"[a-z0-9]{3,}", (goal or "").lower()) if w not in stop_words
        }
        if goal_terms:
            def _link_priority(el: DOMElement) -> int:
                hay = f"{el.text} {el.name} {el.href}".lower()
                return -sum(1 for t in goal_terms if t in hay)
            links = sorted(links, key=_link_priority)

        # Reserve budget for form controls + deduped buttons (up to 15), leaving room for content links
        controls = (form_controls + deduped_buttons)[:18]
        remaining_slots = max(10, max_elements - len(controls))
        ordered = controls + links[:remaining_slots]

        lines: List[str] = []
        total_len = 0
        for e in ordered:
            desc = f"[@id={e.id}] <{e.tag}>"
            if e.role and e.role != e.tag:
                desc += f" role={e.role}"
            if e.name:
                desc += f" name='{e.name[:40]}'"
            if e.placeholder:
                desc += f" placeholder='{e.placeholder[:40]}'"
            if e.text:
                desc += f" text='{e.text[:50]}'"
            if e.value:
                desc += f" val='{e.value[:30]}'"
            if total_len + len(desc) + 1 > max_chars:
                break
            lines.append(desc)
            total_len += len(desc) + 1
        return "\n".join(lines)

    # ==================== NEW METHODS FOR WORKSTREAM B ====================

    @staticmethod
    async def analyze_page_structure(page: Page, elements: List[DOMElement]) -> PageStructure:
        """
        Analyze semantic page structure to identify navigation patterns,
        interactive regions, content areas, and mutation observer configs.
        """
        try:
            structure_data = await page.evaluate(
                """(elements) => {
                    const results = {
                        navigationPatterns: [],
                        interactiveRegions: [],
                        contentAreas: [],
                        mutationObservers: []
                    };

                    // Helper to get element center and bbox
                    const getRect = (el) => {
                        const rect = el.getBoundingClientRect();
                        return {
                            x: Math.round(rect.left + rect.width / 2),
                            y: Math.round(rect.top + rect.height / 2),
                            left: Math.round(rect.left),
                            top: Math.round(rect.top),
                            width: Math.round(rect.width),
                            height: Math.round(rect.height)
                        };
                    };

                    // 1. Detect Navigation Patterns
                    // Pagination
                    const paginationSelectors = [
                        'nav[aria-label*="pagination" i]', 'nav.pagination', '.pagination',
                        '[role="navigation"] a[href*="page"]', 'a[rel="next"]', 'a[rel="prev"]',
                        'button:has-text("Next")', 'button:has-text("Previous")',
                        'a:has-text("Next")', 'a:has-text("Previous")',
                        '.page-numbers a', '.pager a', '[data-testid*="pagination"]'
                    ];
                    for (const sel of paginationSelectors) {
                        const els = document.querySelectorAll(sel);
                        if (els.length > 0) {
                            let nextIndicator = null;
                            let maxPages = null;
                            // Try to find page numbers
                            const pageLinks = document.querySelectorAll('a[href*="page"], .page-number, [aria-label*="page" i]');
                            if (pageLinks.length > 0) {
                                const pageNums = Array.from(pageLinks).map(l => {
                                    const m = (l.textContent || l.href || '').match(/page[=\/]?(\\d+)|^(\\d+)$/i);
                                    return m ? parseInt(m[1] || m[2], 10) : null;
                                }).filter(n => n);
                                if (pageNums.length) maxPages = Math.max(...pageNums);
                            }
                            const nextEl = document.querySelector('a[rel="next"], button:has-text("Next"), a:has-text("Next")');
                            if (nextEl) nextIndicator = nextEl.getAttribute('href') || nextEl.textContent?.trim();
                            results.navigationPatterns.push({
                                patternType: 'pagination',
                                selector: sel,
                                confidence: 0.85,
                                nextPageIndicator: nextIndicator,
                                maxPagesDetected: maxPages
                            });
                            break;
                        }
                    }

                    // Load More / View All
                    const loadMoreSelectors = [
                        'button:has-text("Load More" i)', 'button:has-text("Show More" i)',
                        'a:has-text("Load More" i)', 'a:has-text("Show More" i)',
                        '[data-testid*="load-more" i]', '.load-more', '#load-more'
                    ];
                    for (const sel of loadMoreSelectors) {
                        const els = document.querySelectorAll(sel);
                        if (els.length > 0) {
                            results.navigationPatterns.push({
                                patternType: 'load_more',
                                selector: sel,
                                confidence: 0.9,
                                nextPageIndicator: null,
                                maxPagesDetected: null
                            });
                            break;
                        }
                    }

                    const viewAllSelectors = [
                        'a:has-text("View All" i)', 'button:has-text("View All" i)',
                        'a[href*="view-all" i]', 'a[href*="all" i]'
                    ];
                    for (const sel of viewAllSelectors) {
                        const els = document.querySelectorAll(sel);
                        if (els.length > 0) {
                            results.navigationPatterns.push({
                                patternType: 'view_all',
                                selector: sel,
                                confidence: 0.85,
                                nextPageIndicator: els[0].getAttribute('href'),
                                maxPagesDetected: null
                            });
                            break;
                        }
                    }

                    // Category Menu
                    const categorySelectors = [
                        'nav[aria-label*="category" i]', 'nav[aria-label*="menu" i]',
                        '.category-menu', '.sidebar-menu', '.category-list',
                        '[role="navigation"] ul', '[role="listbox"]',
                        'aside nav', '.facets', '.filters'
                    ];
                    for (const sel of categorySelectors) {
                        const els = document.querySelectorAll(sel);
                        if (els.length > 0) {
                            results.navigationPatterns.push({
                                patternType: 'category_menu',
                                selector: sel,
                                confidence: 0.8,
                                nextPageIndicator: null,
                                maxPagesDetected: null
                            });
                            break;
                        }
                    }

                    // Faceted Search
                    const facetSelectors = [
                        '[aria-label*="filter" i]', '[aria-label*="facet" i]',
                        '.facets', '.filters', '.filter-panel', '.refinement',
                        'input[type="checkbox"][name*="facet" i]',
                        'input[type="checkbox"][name*="filter" i]'
                    ];
                    for (const sel of facetSelectors) {
                        const els = document.querySelectorAll(sel);
                        if (els.length >= 2) { // Multiple facets = faceted search
                            results.navigationPatterns.push({
                                patternType: 'faceted_search',
                                selector: sel,
                                confidence: 0.85,
                                nextPageIndicator: null,
                                maxPagesDetected: null
                            });
                            break;
                        }
                    }

                    // Infinite Scroll
                    const hasInfiniteScroll = document.querySelector('[data-infinite-scroll]') ||
                        document.querySelector('.infinite-scroll') ||
                        (window.innerHeight + window.scrollY >= document.body.offsetHeight - 500);
                    if (hasInfiniteScroll) {
                        results.navigationPatterns.push({
                            patternType: 'infinite_scroll',
                            selector: 'window',
                            confidence: 0.7,
                            nextPageIndicator: null,
                            maxPagesDetected: null
                        });
                    }

                    // 2. Detect Interactive Regions
                    const regionSelectors = {
                        'header': 'header, [role="banner"], .header, #header',
                        'navigation': 'nav[role="navigation"], [role="navigation"], .nav, .navbar',
                        'sidebar': 'aside, [role="complementary"], .sidebar, .side-nav',
                        'main': 'main, [role="main"], .main, #main, #content',
                        'footer': 'footer, [role="contentinfo"], .footer, #footer',
                        'search': '[role="search"], .search-form, form[action*="search" i]'
                    };
                    for (const [name, selector] of Object.entries(regionSelectors)) {
                        const els = document.querySelectorAll(selector);
                        if (els.length > 0) {
                            const el = els[0];
                            const rect = getRect(el);
                            // Find element IDs in this region
                            const regionElementIds = elements
                                .filter(e => {
                                    const elem = document.querySelector(`[data-bennie-id="${e.id}"]`);
                                    if (!elem) return false;
                                    const elemRect = elem.getBoundingClientRect();
                                    return !(elemRect.right < rect.left || elemRect.left > rect.left + rect.width ||
                                             elemRect.bottom < rect.top || elemRect.top > rect.top + rect.height);
                                })
                                .map(e => e.id);
                            results.interactiveRegions.push({
                                name: name,
                                selector: selector,
                                bbox: rect,
                                elementIds: regionElementIds
                            });
                        }
                    }

                    // 3. Detect Content Areas
                    const contentAreaSelectors = {
                        'article_list': 'article, .post, .entry, .blog-post, .news-item',
                        'product_grid': '.product, .product-card, .item-card, [data-product-id], .product-grid',
                        'search_results': '.search-result, .result-item, [data-result-id], .search-results li',
                        'list': 'ul > li, ol > li, .list-item, .item',
                        'table': 'table tbody tr, .data-table tr',
                        'form': 'form',
                        'card_grid': '.card, .card-grid > div'
                    };
                    for (const [areaType, selector] of Object.entries(contentAreaSelectors)) {
                        const els = document.querySelectorAll(selector);
                        if (els.length >= 3) { // At least 3 items = likely a content area
                            const el = els[0];
                            const rect = getRect(el.parentElement || el);
                            results.contentAreas.push({
                                areaType: areaType,
                                selector: selector,
                                bbox: rect,
                                elementCount: els.length,
                                confidence: Math.min(0.9, 0.5 + els.length * 0.05)
                            });
                        }
                    }

                    // 4. Mutation Observer Configs for dynamic regions
                    const dynamicRegions = [
                        { selector: 'main, [role="main"], .content', description: 'Main content area' },
                        { selector: '.product-grid, .search-results, .list', description: 'Dynamic content list' },
                        { selector: '[role="feed"], [role="list"]', description: 'Feed or list' }
                    ];
                    for (const region of dynamicRegions) {
                        const el = document.querySelector(region.selector);
                        if (el) {
                            results.mutationObservers.push({
                                selector: region.selector,
                                attributes: ["childList", "subtree", "attributes"],
                                description: region.description
                            });
                        }
                    }

                    return results;
                }""",
                [{"id": e.id, "selector": e.selector, "bbox": e.bbox} for e in elements]
            )

            # Convert to PageStructure
            nav_patterns = [
                NavigationPattern(
                    pattern_type=np["patternType"],
                    selector=np["selector"],
                    confidence=np["confidence"],
                    next_page_indicator=np.get("nextPageIndicator"),
                    max_pages_detected=np.get("maxPagesDetected")
                )
                for np in structure_data.get("navigationPatterns", [])
            ]

            regions = [
                Region(
                    name=r["name"],
                    selector=r["selector"],
                    bbox=r["bbox"],
                    element_ids=r.get("elementIds", [])
                )
                for r in structure_data.get("interactiveRegions", [])
            ]

            content_areas = [
                ContentArea(
                    area_type=ca["areaType"],
                    selector=ca["selector"],
                    bbox=ca["bbox"],
                    element_count=ca["elementCount"],
                    confidence=ca["confidence"]
                )
                for ca in structure_data.get("contentAreas", [])
            ]

            mutation_observers = [
                MutationObserverConfig(
                    selector=mo["selector"],
                    attributes=mo.get("attributes", ["childList", "subtree", "attributes"]),
                    description=mo.get("description", "")
                )
                for mo in structure_data.get("mutationObservers", [])
            ]

            # Calculate trust score based on structure stability indicators
            trust_score = 1.0
            if len(nav_patterns) == 0:
                trust_score *= 0.8
            if len(regions) < 2:
                trust_score *= 0.7
            if len(content_areas) == 0:
                trust_score *= 0.8

            # Extract accessibility tree
            accessibility_tree = await DOMExtractor.extract_accessibility_tree(page)

            # Detect lazy loading indicators
            lazy_load_indicators = await DOMExtractor._detect_lazy_loading(page)

            # Detect SPA navigation
            spa_detected = await DOMExtractor._detect_spa_navigation(page)

            return PageStructure(
                navigation_patterns=nav_patterns,
                interactive_regions=regions,
                content_areas=content_areas,
                mutation_observers=mutation_observers,
                trust_score=max(0.1, trust_score),
                accessibility_tree=accessibility_tree,
                lazy_load_indicators=lazy_load_indicators,
                spa_navigation_detected=spa_detected
            )

        except Exception as exc:
            # Return minimal structure on error
            return PageStructure(trust_score=0.5)

    @staticmethod
    async def _detect_lazy_loading(page: Page) -> List[str]:
        """Detect lazy loading patterns on the page."""
        try:
            indicators = await page.evaluate(
                """() => {
                    const indicators = [];
                    // IntersectionObserver usage
                    const scripts = Array.from(document.querySelectorAll('script'));
                    const hasIntersectionObserver = scripts.some(s =>
                        s.textContent?.includes('IntersectionObserver') ||
                        s.src?.includes('lazy')
                    );
                    if (hasIntersectionObserver) indicators.push('intersection_observer');

                    // loading="lazy" attributes
                    const lazyImages = document.querySelectorAll('img[loading="lazy"], iframe[loading="lazy"]');
                    if (lazyImages.length > 0) indicators.push('native_lazy_loading');

                    // Data-src / data-srcset patterns
                    const dataSrcElements = document.querySelectorAll('[data-src], [data-srcset], [data-lazy]');
                    if (dataSrcElements.length > 0) indicators.push('data_src_pattern');

                    // Class-based lazy loading
                    const lazyClasses = document.querySelectorAll('.lazy, .lazyload, [class*="lazy"]');
                    if (lazyClasses.length > 0) indicators.push('lazy_class');

                    // Infinite scroll containers
                    const scrollContainers = document.querySelectorAll('[data-infinite-scroll], .infinite-scroll, [id*="infinite"]');
                    if (scrollContainers.length > 0) indicators.push('infinite_scroll_container');

                    return indicators;
                }"""
            )
            return indicators or []
        except Exception:
            return []

    @staticmethod
    async def _detect_spa_navigation(page: Page) -> bool:
        """Detect if the page is a Single Page Application."""
        try:
            is_spa = await page.evaluate(
                """() => {
                    // Check for common SPA frameworks
                    const hasReact = !!window.React || document.querySelector('[data-reactroot], [data-react]');
                    const hasVue = !!window.Vue || document.querySelector('[data-vue], [v-app]');
                    const hasAngular = !!window.angular || document.querySelector('[ng-app], [ng-controller]');
                    const hasNext = !!window.__NEXT_DATA__ || document.querySelector('#__next');
                    const hasNuxt = !!window.__NUXT__ || document.querySelector('#__nuxt');
                    const hasSvelte = document.querySelector('[data-svelte]');

                    // Check for client-side routing indicators
                    const hasRouter = window.history?.pushState &&
                                     (window.location.pathname !== document.querySelector('base')?.href);

                    return hasReact || hasVue || hasAngular || hasNext || hasNuxt || hasSvelte || hasRouter;
                }"""
            )
            return bool(is_spa)
        except Exception:
            return False

    # ==================== STALE ELEMENT RECOVERY ====================

    @staticmethod
    async def register_stale_element(
        session_id: str,
        element_id: int,
        selector: str,
        text: str,
        bbox: Dict[str, float],
        stale_cache: Dict[str, Dict[int, StaleElementInfo]]
    ) -> None:
        """Register a stale element for potential recovery."""
        if session_id not in stale_cache:
            stale_cache[session_id] = {}

        # Generate candidate selectors for recovery
        candidates = DOMExtractor._generate_recovery_candidates(selector, text, bbox)

        stale_cache[session_id][element_id] = StaleElementInfo(
            original_selector=selector,
            original_text=text,
            original_bbox=bbox,
            last_seen=time.time(),
            candidate_selectors=candidates,
            recovery_attempts=0
        )

    @staticmethod
    def _generate_recovery_candidates(selector: str, text: str, bbox: Dict[str, float]) -> List[str]:
        """Generate candidate selectors for stale element recovery."""
        candidates = []

        # Text-based selector
        if text and len(text.strip()) > 2:
            clean_text = text.strip()[:50].replace('"', '\\"')
            candidates.append(f'button:has-text("{clean_text}")')
            candidates.append(f'a:has-text("{clean_text}")')
            candidates.append(f'[role="button"]:has-text("{clean_text}")')

        # Attribute-based from original selector
        if selector.startswith('[data-bennie-id="'):
            # Can't recover by ID, use text/role
            pass
        elif 'id="' in selector:
            id_match = re.search(r'id="([^"]+)"', selector)
            if id_match:
                candidates.append(f'#{id_match.group(1)}')

        # Role + text combination
        if text:
            candidates.append(f'[role="button"]:has-text("{text[:30]}")')
            candidates.append(f'[role="link"]:has-text("{text[:30]}")')

        return candidates[:10]  # Limit candidates

    @staticmethod
    async def recover_stale_element(
        page: Page,
        stale_info: StaleElementInfo,
        max_attempts: int = 3
    ) -> Optional[Dict[str, Any]]:
        """Attempt to recover a stale element using candidate selectors."""
        for candidate in stale_info.candidate_selectors:
            try:
                loc = page.locator(candidate).first
                if await loc.count() > 0:
                    # Verify it's the right element
                    is_visible = await loc.is_visible(timeout=1000)
                    if is_visible:
                        box = await loc.bounding_box()
                        if box:
                            # Check if position is reasonable (near original)
                            orig_x = stale_info.original_bbox.get("x", 0)
                            orig_y = stale_info.original_bbox.get("y", 0)
                            new_x = box["x"] + box["width"] / 2
                            new_y = box["y"] + box["height"] / 2
                            distance = ((new_x - orig_x) ** 2 + (new_y - orig_y) ** 2) ** 0.5

                            if distance < 200:  # Within 200px of original position
                                stale_info.recovery_attempts += 1
                                return {
                                    "recovered": True,
                                    "selector": candidate,
                                    "bbox": box,
                                    "distance": distance,
                                    "attempts": stale_info.recovery_attempts
                                }
            except Exception:
                continue

        # Fallback: try elementFromPoint at original position
        try:
            orig_x = stale_info.original_bbox.get("x", 0)
            orig_y = stale_info.original_bbox.get("y", 0)
            result = await page.evaluate(
                """({x, y}) => {
                    const el = document.elementFromPoint(x, y);
                    if (!el) return null;
                    const rect = el.getBoundingClientRect();
                    return {
                        tag: el.tagName.toLowerCase(),
                        text: (el.innerText || '').trim().substring(0, 100),
                        bbox: {x: rect.left, y: rect.top, width: rect.width, height: rect.height}
                    };
                }""",
                {"x": orig_x, "y": orig_y}
            )
            if result and result.get("text"):
                return {
                    "recovered": True,
                    "selector": "elementFromPoint",
                    "bbox": result["bbox"],
                    "method": "elementFromPoint_fallback"
                }
        except Exception:
            pass

        return {"recovered": False}

    # ==================== RE-GROUNDING ====================

    @staticmethod
    async def reground_elements(
        page: Page,
        previous_elements: List[DOMElement],
        threshold: float = 0.7
    ) -> Tuple[List[DOMElement], List[Dict[str, Any]]]:
        """
        Re-ground elements after navigation or DOM mutation.
        Returns (fresh_elements, grounding_changes) where grounding_changes
        tracks which elements were matched, moved, added, or removed.
        """
        fresh_elements = await DOMExtractor.extract_interactive_elements(page)
        changes = []

        # Build lookup maps
        fresh_by_text = {}
        fresh_by_role = {}
        for fe in fresh_elements:
            key = (fe.text or "").strip().lower()
            if key:
                fresh_by_text.setdefault(key, []).append(fe)
            role_key = fe.role or fe.tag
            fresh_by_role.setdefault(role_key, []).append(fe)

        matched_ids = set()

        for prev in previous_elements:
            prev_text = (prev.text or "").strip().lower()
            prev_role = prev.role or prev.tag
            prev_bbox = prev.bbox or {}
            prev_x = prev_bbox.get("x", 0)
            prev_y = prev_bbox.get("y", 0)

            best_match = None
            best_score = 0

            # Try text match first
            candidates = fresh_by_text.get(prev_text, [])
            if not candidates and prev_text:
                # Fuzzy text match
                for text_key, elements in fresh_by_text.items():
                    if prev_text in text_key or text_key in prev_text:
                        candidates.extend(elements)

            # Also check by role
            if not candidates:
                candidates = fresh_by_role.get(prev_role, [])

            for cand in candidates:
                if cand.id in matched_ids:
                    continue
                cand_text = (cand.text or "").strip().lower()
                cand_bbox = cand.bbox or {}
                cand_x = cand_bbox.get("x", 0)
                cand_y = cand_bbox.get("y", 0)

                # Score based on text similarity and spatial proximity
                text_score = 1.0 if cand_text == prev_text else 0.5 if prev_text and prev_text in cand_text else 0
                spatial_score = 1.0
                if prev_x and prev_y and cand_x and cand_y:
                    distance = ((cand_x - prev_x) ** 2 + (cand_y - prev_y) ** 2) ** 0.5
                    spatial_score = max(0, 1.0 - distance / 500)  # Decay over 500px

                score = (text_score * 0.7) + (spatial_score * 0.3)

                if score > best_score and score >= threshold:
                    best_score = score
                    best_match = cand

            if best_match:
                matched_ids.add(best_match.id)
                changes.append({
                    "type": "matched",
                    "previous_id": prev.id,
                    "new_id": best_match.id,
                    "score": best_score,
                    "moved": abs((best_match.bbox or {}).get("x", 0) - prev_x) > 50 or
                             abs((best_match.bbox or {}).get("y", 0) - prev_y) > 50
                })
            else:
                changes.append({
                    "type": "removed",
                    "previous_id": prev.id,
                    "text": prev_text,
                    "role": prev_role
                })

        # Find new elements
        for fe in fresh_elements:
            if fe.id not in matched_ids:
                changes.append({
                    "type": "added",
                    "new_id": fe.id,
                    "text": fe.text,
                    "role": fe.role
                })

        return fresh_elements, changes

    # ==================== SPA NAVIGATION HANDLING ====================

    @staticmethod
    async def wait_for_spa_navigation(page: Page, timeout: int = 10000) -> Dict[str, Any]:
        """Wait for SPA navigation to complete (route change without full reload)."""
        try:
            result = await page.evaluate(
                """({timeout}) => {
                    return new Promise((resolve) => {
                        const startUrl = location.href;
                        const startTime = Date.now();

                        const checkNavigation = () => {
                            if (location.href !== startUrl) {
                                resolve({ navigated: true, from: startUrl, to: location.href });
                                return;
                            }
                            if (Date.now() - startTime > timeout) {
                                resolve({ navigated: false, reason: 'timeout' });
                                return;
                            }
                            setTimeout(checkNavigation, 100);
                        };

                        // Listen for history changes
                        const originalPushState = history.pushState;
                        const originalReplaceState = history.replaceState;
                        history.pushState = function(...args) {
                            originalPushState.apply(this, args);
                            setTimeout(checkNavigation, 50);
                        };
                        history.replaceState = function(...args) {
                            originalReplaceState.apply(this, args);
                            setTimeout(checkNavigation, 50);
                        };
                        window.addEventListener('popstate', checkNavigation);

                        checkNavigation();
                    });
                }""",
                {"timeout": timeout}
            )
            return result
        except Exception as e:
            return {"navigated": False, "error": str(e)}

    @staticmethod
    async def wait_for_lazy_content(page: Page, container_selector: str = "main", timeout: int = 8000) -> Dict[str, Any]:
        """Wait for lazy-loaded content to appear in a container."""
        try:
            result = await page.evaluate(
                """({containerSelector, timeout}) => {
                    return new Promise((resolve) => {
                        const container = document.querySelector(containerSelector);
                        if (!container) {
                            resolve({ loaded: false, reason: 'container_not_found' });
                            return;
                        }

                        const startTime = Date.now();
                        let lastChildCount = container.children.length;
                        let stableCount = 0;

                        const observer = new MutationObserver(() => {
                            const currentCount = container.children.length;
                            if (currentCount > lastChildCount) {
                                lastChildCount = currentCount;
                                stableCount = 0;
                            } else {
                                stableCount++;
                            }
                        });
                        observer.observe(container, { childList: true, subtree: true });

                        const check = () => {
                            if (Date.now() - startTime > timeout) {
                                observer.disconnect();
                                resolve({ loaded: true, final_count: lastChildCount, reason: 'timeout' });
                                return;
                            }
                            if (stableCount >= 10) { // 10 * 200ms = 2s stable
                                observer.disconnect();
                                resolve({ loaded: true, final_count: lastChildCount, reason: 'stable' });
                                return;
                            }
                            setTimeout(check, 200);
                        };
                        check();
                    });
                }""",
                {"containerSelector": container_selector, "timeout": timeout}
            )
            return result
        except Exception as e:
            return {"loaded": False, "error": str(e)}

    @staticmethod
    async def get_dom_fingerprint(page: Page) -> str:
        """Enhanced DOM state signature including text content hashes of key regions,
        ARIA live region changes, and mutation observer snapshot comparison."""
        try:
            sig = await page.evaluate(
                """() => {
                    // Core fingerprint
                    const bodyLen = document.body ? (document.body.innerText || '').length : 0;
                    const elCount = document.querySelectorAll('a,button,input,textarea,select').length;
                    const scrollH = document.body ? document.body.scrollHeight : 0;

                    // Text content hashes of key regions
                    const regionHashes = {};
                    const keyRegions = [
                        {name: 'main', selector: 'main, [role="main"], .main, #main, #content'},
                        {name: 'content', selector: '.content, .posts, .products, .search-results, article'},
                        {name: 'sidebar', selector: 'aside, [role="complementary"], .sidebar'},
                        {name: 'header', selector: 'header, [role="banner"], .header'},
                        {name: 'footer', selector: 'footer, [role="contentinfo"], .footer'}
                    ];

                    for (const region of keyRegions) {
                        const el = document.querySelector(region.selector);
                        if (el) {
                            const text = (el.innerText || '').trim();
                            // Simple hash of text content
                            let hash = 0;
                            for (let i = 0; i < text.length; i++) {
                                hash = ((hash << 5) - hash) + text.charCodeAt(i);
                                hash |= 0;
                            }
                            regionHashes[region.name] = hash.toString(16);
                        }
                    }

                    // ARIA live region hashes
                    const liveRegions = document.querySelectorAll('[aria-live], [role="status"], [role="alert"], [role="log"]');
                    const liveHashes = Array.from(liveRegions).map((el, i) => {
                        const text = (el.innerText || '').trim();
                        let hash = 0;
                        for (let j = 0; j < text.length; j++) {
                            hash = ((hash << 5) - hash) + text.charCodeAt(j);
                            hash |= 0;
                        }
                        return `live${i}:${hash.toString(16)}`;
                    }).join('|');

                    // Mutation observer snapshot (if available)
                    let mutationSnapshot = '';
                    if (window.__bennie_mutation_observer) {
                        const records = window.__bennie_mutation_observer.takeRecords();
                        mutationSnapshot = records.map(r => `${r.type}:${r.target.tagName}`).join('|');
                    }

                    return `${location.href}|${document.title}|${bodyLen}|${elCount}|${scrollH}` +
                           `|regions:${JSON.stringify(regionHashes)}` +
                           `|live:${liveHashes}` +
                           `|mutations:${mutationSnapshot}`;
                }"""
            )
            return str(sig or page.url)
        except Exception:
            return page.url

    @staticmethod
    async def inspect_before_interact(
        page: Page,
        selector: str,
        expected_text: Optional[str] = None,
        expected_role: Optional[str] = None
    ) -> InspectionResult:
        """
        Validates element state, visibility, enablement, overlay occlusion,
        and context before committing to action.
        """
        try:
            inspection = await page.evaluate(
                """({selector, expectedText, expectedRole}) => {
                    const results = {
                        isSafeToInteract: true,
                        elementState: {},
                        warnings: [],
                        suggestedAdjustments: [],
                        overlayElements: [],
                        confidence: 1.0
                    };

                    // Find target element
                    let target = document.querySelector(selector);
                    if (!target) {
                        // Try data-bennie-id
                        target = document.querySelector(`[data-bennie-id="${selector.replace('[data-bennie-id="', '').replace('"]', '')}"]`);
                    }
                    if (!target && expectedText) {
                        // Try finding by text
                        const all = document.querySelectorAll('a,button,input,textarea,select,[role="button"],[role="link"]');
                        for (const el of all) {
                            if ((el.innerText || '').includes(expectedText)) {
                                target = el;
                                break;
                            }
                        }
                    }

                    if (!target) {
                        results.isSafeToInteract = false;
                        results.warnings.push(`Element not found: ${selector}`);
                        results.confidence = 0.0;
                        return results;
                    }

                    // Check visibility
                    const style = window.getComputedStyle(target);
                    const rect = target.getBoundingClientRect();
                    const isVisible = style.display !== 'none' &&
                                      style.visibility !== 'hidden' &&
                                      style.opacity !== '0' &&
                                      rect.width > 0 && rect.height > 0 &&
                                      rect.top < window.innerHeight && rect.bottom > 0 &&
                                      rect.left < window.innerWidth && rect.right > 0;

                    // Check enabled state
                    const isEnabled = !target.disabled &&
                                     !target.hasAttribute('disabled') &&
                                     style.pointerEvents !== 'none';

                    // Check stable (not animating/transitioning)
                    const isStable = !style.animationName ||
                                     style.animationName === 'none' ||
                                     !style.transitionProperty ||
                                     style.transitionProperty === 'none';

                    // Check overlay occlusion
                    const centerX = rect.left + rect.width / 2;
                    const centerY = rect.top + rect.height / 2;
                    const hitElement = document.elementFromPoint(centerX, centerY);
                    const isOccluded = hitElement !== target && !target.contains(hitElement);

                    // Find overlay elements (modals, toasts, cookie banners)
                    const overlaySelectors = [
                        '[role="dialog"]', '[role="alertdialog"]', '.modal', '.overlay',
                        '.toast', '.notification', '.cookie-banner', '.cookie-consent',
                        '[aria-modal="true"]', '.popup', '.popover'
                    ];
                    const overlays = [];
                    for (const sel of overlaySelectors) {
                        const els = document.querySelectorAll(sel);
                        for (const el of els) {
                            const elStyle = window.getComputedStyle(el);
                            if (elStyle.display !== 'none' && elStyle.visibility !== 'hidden' && elStyle.opacity !== '0') {
                                const elRect = el.getBoundingClientRect();
                                if (elRect.width > 0 && elRect.height > 0) {
                                    // Check if overlay covers target
                                    const covers = !(elRect.right < rect.left || elRect.left > rect.right ||
                                                     elRect.bottom < rect.top || elRect.top > rect.bottom);
                                    if (covers) {
                                        overlays.push({
                                            tag: el.tagName.toLowerCase(),
                                            selector: sel,
                                            text: (el.innerText || '').trim().substring(0, 100),
                                            bbox: {x: elRect.left, y: elRect.top, width: elRect.width, height: elRect.height}
                                        });
                                    }
                                }
                            }
                        }
                    }

                    // Text/role validation
                    let textMatch = true;
                    let roleMatch = true;
                    if (expectedText) {
                        const targetText = (target.innerText || target.textContent || target.value || '').trim().toLowerCase();
                        textMatch = targetText.includes(expectedText.toLowerCase());
                        if (!textMatch) {
                            results.warnings.push(`Text mismatch: expected "${expectedText}", got "${targetText.substring(0, 50)}"`);
                        }
                    }
                    if (expectedRole) {
                        const targetRole = target.getAttribute('role') || target.tagName.toLowerCase();
                        roleMatch = targetRole.toLowerCase() === expectedRole.toLowerCase();
                        if (!roleMatch) {
                            results.warnings.push(`Role mismatch: expected "${expectedRole}", got "${targetRole}"`);
                        }
                    }

                    results.elementState = {
                        visible: isVisible,
                        enabled: isEnabled,
                        stable: isStable,
                        not_obscured: !isOccluded,
                        text_match: textMatch,
                        role_match: roleMatch,
                        bbox: {x: rect.left, y: rect.top, width: rect.width, height: rect.height},
                        tag: target.tagName.toLowerCase(),
                        id: target.getAttribute('data-bennie-id')
                    };

                    if (!isVisible) {
                        results.isSafeToInteract = false;
                        results.warnings.push('Element is not visible');
                        results.suggestedAdjustments.push('Scroll into view or wait for visibility');
                    }
                    if (!isEnabled) {
                        results.isSafeToInteract = false;
                        results.warnings.push('Element is disabled');
                        results.suggestedAdjustments.push('Wait for element to become enabled');
                    }
                    if (isOccluded) {
                        results.isSafeToInteract = false;
                        results.warnings.push('Element is occluded by another element');
                        results.suggestedAdjustments.push('Dismiss overlay or scroll to reveal');
                    }
                    if (!isStable) {
                        results.warnings.push('Element appears to be animating/transitioning');
                        results.suggestedAdjustments.push('Wait for animation to complete');
                        results.confidence *= 0.7;
                    }
                    if (!textMatch && expectedText) {
                        results.confidence *= 0.5;
                    }
                    if (!roleMatch && expectedRole) {
                        results.confidence *= 0.7;
                    }

                    // Add overlay elements to results
                    for (const ov of overlays) {
                        results.overlayElements.push({
                            id: 0, // placeholder
                            tag: ov.tag,
                            role: ov.tag,
                            name: '',
                            text: ov.text,
                            value: '',
                            placeholder: '',
                            href: '',
                            selector: ov.selector,
                            bbox: ov.bbox
                        });
                    }

                    return results;
                }""",
                {
                    "selector": selector,
                    "expectedText": expected_text or "",
                    "expectedRole": expected_role or ""
                }
            )

            # Convert overlay elements to DOMElement
            overlay_elements = []
            for ov in inspection.get("overlayElements", []):
                try:
                    overlay_elements.append(DOMElement(
                        id=ov.get("id", 0),
                        tag=ov.get("tag", "div"),
                        role=ov.get("role", "dialog"),
                        name=ov.get("name", ""),
                        text=ov.get("text", ""),
                        value=ov.get("value", ""),
                        placeholder=ov.get("placeholder", ""),
                        href=ov.get("href", ""),
                        selector=ov.get("selector", ""),
                        bbox=ov.get("bbox", {})
                    ))
                except Exception:
                    pass

            return InspectionResult(
                is_safe_to_interact=inspection.get("isSafeToInteract", False),
                element_state=inspection.get("elementState", {}),
                warnings=inspection.get("warnings", []),
                suggested_adjustments=inspection.get("suggestedAdjustments", []),
                overlay_elements=overlay_elements,
                confidence=inspection.get("confidence", 1.0)
            )

        except Exception as exc:
            return InspectionResult(
                is_safe_to_interact=False,
                element_state={},
                warnings=[f"Inspection failed: {exc}"],
                suggested_adjustments=["Retry inspection"],
                overlay_elements=[],
                confidence=0.0
            )

