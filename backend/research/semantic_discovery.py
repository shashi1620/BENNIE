"""
Semantic Target Discovery for Unknown Websites - Bennie 2.0

Given an unknown website URL, discovers:
1. Site purpose/category (e.g., e-commerce, documentation, blog, API reference)
2. Domain classification from our 150-domain taxonomy
3. Key entities, topics, and terminology used
4. Navigation structure and content patterns
5. Authoritative signals (trust indicators, certifications)
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Any
from datetime import datetime
from urllib.parse import urlparse
import logging
import re

from backend.domain.taxonomy import search_domains, get_domain_by_id, get_domains_by_category
from backend.domain.profiles import DomainProfileRegistry, get_registry, search_profiles
from backend.domain.chroma_integration import DomainChromaMemory, get_domain_chroma_memory

logger = logging.getLogger(__name__)


@dataclass
class SemanticTarget:
    """Discovered semantic information about a target website."""
    url: str
    domain: str  # Base domain (e.g., "example.com")

    # Classification
    primary_category: str = ""  # Our taxonomy category
    primary_domain: str = ""    # Our taxonomy domain_id
    confidence: float = 0.0

    # Alternative classifications
    alternative_domains: List[Dict[str, Any]] = field(default_factory=list)

    # Extracted semantics
    site_purpose: str = ""           # e.g., "API documentation", "E-commerce store"
    key_topics: List[str] = field(default_factory=list)
    key_entities: List[str] = field(default_factory=list)
    terminology: List[str] = field(default_factory=list)

    # Structural signals
    page_type: str = ""              # "homepage", "docs", "blog", "product", "api"
    navigation_patterns: List[str] = field(default_factory=list)
    content_patterns: List[str] = field(default_factory=list)

    # Authority signals
    trust_indicators: List[str] = field(default_factory=list)
    certifications: List[str] = field(default_factory=list)
    author_info: List[str] = field(default_factory=list)

    # Technical signals
    tech_stack: List[str] = field(default_factory=list)
    api_endpoints: List[str] = field(default_factory=list)
    schemas: List[str] = field(default_factory=list)

    # Metadata
    discovered_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    extraction_method: str = "heuristic"  # "heuristic", "llm", "hybrid"


@dataclass
class DiscoveryResult:
    """Result of semantic discovery process."""
    target: SemanticTarget
    matched_domains: List[Dict[str, Any]] = field(default_factory=list)
    matched_profiles: List[Dict[str, Any]] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)
    duration_seconds: float = 0.0


class SemanticDiscovery:
    """
    Discovers semantic information about unknown websites.

    Uses multiple signals:
    1. URL analysis (domain, path patterns, TLD)
    2. HTML/content analysis (meta tags, headings, structure)
    3. Domain taxonomy matching
    4. Profile semantic search (ChromaDB)
    5. Heuristic pattern matching
    """

    # Common site purpose patterns
    PURPOSE_PATTERNS = {
        "documentation": [
            r"/docs?/", r"/documentation/", r"/guide/", r"/tutorial/",
            r"/reference/", r"/api/", r"/sdk/", r"readme", r"getting.started"
        ],
        "api_reference": [
            r"/api/", r"/v\d+/", r"/rest/", r"/graphql/", r"/swagger/",
            r"/openapi/", r"/endpoints/", r"/methods/"
        ],
        "e_commerce": [
            r"/product/", r"/shop/", r"/cart/", r"/checkout/", r"/buy/",
            r"/category/", r"/collection/", r"add.to.cart", r"price"
        ],
        "blog": [
            r"/blog/", r"/post/", r"/article/", r"/news/", r"/press/",
            r"author", r"published", r"comment"
        ],
        "knowledge_base": [
            r"/kb/", r"/knowledge/", r"/help/", r"/support/", r"/faq/",
            r"/solutions/", r"/articles/"
        ],
        "forum": [
            r"/forum/", r"/community/", r"/discussion/", r"/thread/",
            r"/topic/", r"stackoverflow", r"reddit"
        ],
        "landing_page": [
            r"^/$", r"/home/", r"hero", r"cta", r"signup", r"pricing",
            r"features", r"testimonial"
        ],
        "dashboard": [
            r"/dashboard/", r"/app/", r"/admin/", r"/panel/",
            r"/analytics/", r"/metrics/", r"/reports/"
        ],
        "portfolio": [
            r"/portfolio/", r"/work/", r"/projects/", r"/showcase/",
            r"/case.study/"
        ],
        "job_board": [
            r"/jobs/", r"/careers/", r"/positions/", r"/hiring/",
            r"/apply/"
        ],
        "real_estate": [
            r"/listing/", r"/property/", r"/rent/", r"/buy/",
            r"/real.estate/", r"mls"
        ],
        "travel": [
            r"/flight/", r"/hotel/", r"/booking/", r"/destination/",
            r"/travel/", r"/vacation/"
        ],
    }

    # Trust indicator patterns
    TRUST_PATTERNS = {
        "ssl": ["https://", "ssl", "tls", "secure"],
        "certifications": ["iso", "soc2", "gdpr", "hipaa", "pci", "fedramp"],
        "badges": ["trustpilot", "bbb", "verified", "certified", "badge"],
        "legal": ["privacy", "terms", "cookie", "compliance", "legal"],
        "contact": ["contact", "address", "phone", "email", "support"],
        "about": ["about", "company", "team", "mission", "values"],
    }

    # Tech stack detection patterns
    TECH_PATTERNS = {
        "react": ["react", "_react", "reactdom", "createElement"],
        "vue": ["vue", "vuejs", "__vue__", "createApp"],
        "angular": ["angular", "ng-", "ngVersion"],
        "nextjs": ["nextjs", "__NEXT_DATA__", "_next/"],
        "django": ["csrfmiddlewaretoken", "django"],
        "rails": ["rails", "authenticity_token"],
        "wordpress": ["wp-", "wordpress", "wp-content", "wp-includes"],
        "shopify": ["shopify", "shopifycdn"],
        "cloudflare": ["cloudflare", "__cf_"],
        "aws": ["aws", "amazonaws", "cloudfront"],
        "gcp": ["googleapis", "gstatic", "firebase"],
        "azure": ["azure", "microsoftonline"],
        "kubernetes": ["kubernetes", "k8s", "kubectl"],
        "docker": ["docker", "containerd"],
    }

    def __init__(
        self,
        registry: Optional[DomainProfileRegistry] = None,
        chroma_memory: Optional[DomainChromaMemory] = None,
    ):
        self.registry = registry or get_registry()
        self.chroma_memory = chroma_memory or get_domain_chroma_memory()

        # Initialize ChromaDB
        try:
            self.chroma_memory.initialize()
        except Exception as e:
            logger.warning(f"ChromaDB initialization failed: {e}")

    def discover_from_url(self, url: str) -> DiscoveryResult:
        """
        Discover semantic information from URL alone (no fetching).

        Fast, lightweight analysis based on URL patterns.
        """
        start_time = datetime.utcnow()
        result = DiscoveryResult(target=SemanticTarget(url=url, domain=self._extract_domain(url)))

        try:
            # Analyze URL structure
            parsed = urlparse(url)
            path = parsed.path.lower()
            domain = parsed.netloc.lower()

            # Detect page type from URL
            result.target.page_type = self._detect_page_type(path, domain)

            # Detect site purpose from URL
            result.target.site_purpose = self._detect_site_purpose(path, domain)

            # Detect trust indicators from domain
            result.target.trust_indicators = self._detect_trust_from_domain(domain)

            # Match against taxonomy
            matched = self._match_taxonomy_from_url(path, domain)
            result.matched_domains = matched

            # Set primary classification
            if matched:
                best = matched[0]
                result.target.primary_domain = best["domain_id"]
                result.target.primary_category = best["category"]
                result.target.confidence = best.get("match_score", 0.5)
                result.target.alternative_domains = matched[1:4]

            # Match against profiles
            profile_matches = self._match_profiles_from_url(path, domain)
            result.matched_profiles = profile_matches

        except Exception as e:
            result.errors.append(f"URL analysis failed: {str(e)}")
            logger.error(f"URL analysis failed for {url}: {e}")

        result.duration_seconds = (datetime.utcnow() - start_time).total_seconds()
        return result

    def discover_from_content(
        self,
        url: str,
        html: str,
        text: str = "",
        metadata: Optional[Dict[str, Any]] = None
    ) -> DiscoveryResult:
        """
        Discover semantic information from fetched page content.

        Deeper analysis using HTML structure and text content.
        """
        start_time = datetime.utcnow()

        # Start with URL-based discovery
        result = self.discover_from_url(url)
        result.target.extraction_method = "hybrid"

        try:
            # Extract structured data from HTML
            self._extract_from_html(result.target, html, metadata or {})

            # Extract from text content
            if text:
                self._extract_from_text(result.target, text)

            # Re-match with enhanced signals
            enhanced_matches = self._match_with_enhanced_signals(result.target)
            result.matched_domains = enhanced_matches

            if enhanced_matches:
                best = enhanced_matches[0]
                result.target.primary_domain = best["domain_id"]
                result.target.primary_category = best["category"]
                result.target.confidence = min(best.get("match_score", 0.5) + 0.2, 1.0)
                result.target.alternative_domains = enhanced_matches[1:4]

            # Update profile matches
            result.matched_profiles = self._match_profiles_enhanced(result.target, result.matched_profiles)

        except Exception as e:
            result.errors.append(f"Content analysis failed: {str(e)}")
            logger.error(f"Content analysis failed for {url}: {e}")

        result.duration_seconds = (datetime.utcnow() - start_time).total_seconds()
        return result

    def _extract_domain(self, url: str) -> str:
        """Extract base domain from URL."""
        parsed = urlparse(url)
        domain = parsed.netloc.lower()
        # Remove www prefix
        if domain.startswith("www."):
            domain = domain[4:]
        return domain

    def _detect_page_type(self, path: str, domain: str) -> str:
        """Detect page type from URL path and domain."""
        path = path.lower()
        domain_lower = domain.lower()

        if path in ("", "/"):
            return "homepage"
        # Check path patterns
        elif any(p in path for p in ["/docs", "/documentation", "/guide", "/tutorial", "/reference", "/manual"]):
            return "documentation"
        elif any(p in path for p in ["/api", "/v1/", "/v2/", "/v3/", "/v4/", "/rest", "/graphql", "/swagger", "/openapi"]):
            return "api_reference"
        elif any(p in path for p in ["/blog", "/post", "/article", "/news", "/press"]):
            return "blog"
        elif any(p in path for p in ["/product", "/shop", "/item", "/goods"]):
            return "product"
        elif any(p in path for p in ["/category", "/collection", "/browse", "/catalog"]):
            return "category"
        elif any(p in path for p in ["/cart", "/checkout", "/payment", "/basket"]):
            return "checkout"
        elif any(p in path for p in ["/dashboard", "/app", "/admin", "/panel", "/console"]):
            return "dashboard"
        elif any(p in path for p in ["/search", "/find", "/query"]):
            return "search"
        elif any(p in path for p in ["/login", "/signin", "/register", "/signup", "/auth"]):
            return "auth"
        elif any(p in path for p in ["/about", "/company", "/team", "/mission"]):
            return "about"
        elif any(p in path for p in ["/contact", "/support", "/help", "/faq"]):
            return "contact"
        elif any(p in path for p in ["/pricing", "/plans", "/billing", "/subscribe"]):
            return "pricing"
        # Check domain patterns for documentation sites
        elif "docs." in domain_lower or "doc." in domain_lower or "developer." in domain_lower:
            return "documentation"
        elif "api." in domain_lower:
            return "api_reference"
        elif "blog." in domain_lower:
            return "blog"
        elif "shop." in domain_lower or "store." in domain_lower:
            return "product"
        elif "app." in domain_lower or "dashboard." in domain_lower:
            return "dashboard"
        else:
            return "unknown"

    def _detect_site_purpose(self, path: str, domain: str) -> str:
        """Detect overall site purpose from URL patterns."""
        scores = {}
        for purpose, patterns in self.PURPOSE_PATTERNS.items():
            score = 0
            for pattern in patterns:
                if re.search(pattern, path, re.IGNORECASE):
                    score += 1
            if score > 0:
                scores[purpose] = score

        if scores:
            return max(scores, key=scores.get)
        return "unknown"

    def _detect_trust_from_domain(self, domain: str) -> List[str]:
        """Detect trust indicators from domain."""
        indicators = []

        # HTTPS
        if domain.startswith("https://") or "https" in domain:
            indicators.append("https")

        # Known trustworthy TLDs
        trustworthy_tlds = [".gov", ".edu", ".mil", ".org"]
        for tld in trustworthy_tlds:
            if domain.endswith(tld):
                indicators.append(f"trusted_tld:{tld}")
                break

        # Known platforms
        trusted_platforms = [
            "github.com", "gitlab.com", "stackoverflow.com",
            "wikipedia.org", "arxiv.org", "pubmed.ncbi.nlm.nih.gov",
            "aws.amazon.com", "cloud.google.com", "azure.microsoft.com",
            "kubernetes.io", "docker.com", "terraform.io"
        ]
        for platform in trusted_platforms:
            if platform in domain:
                indicators.append(f"trusted_platform:{platform}")
                break

        return indicators

    def _match_taxonomy_from_url(self, path: str, domain: str) -> List[Dict[str, Any]]:
        """Match URL against domain taxonomy."""
        # Build search query from URL components
        query_parts = []

        # Extract keywords from path
        path_keywords = re.findall(r"/([a-z-]+)", path)
        query_parts.extend([k for k in path_keywords if len(k) > 2])

        # Extract from domain
        domain_parts = domain.replace(".", " ").split()
        query_parts.extend(domain_parts)

        query = " ".join(query_parts)

        if not query.strip():
            return []

        # Search taxonomy
        results = search_domains(query, limit=10)

        matches = []
        for domain_obj in results:
            matches.append({
                "domain_id": domain_obj.id,
                "name": domain_obj.name,
                "category": domain_obj.category,
                "description": domain_obj.description,
                "match_score": "high" if query.lower() in domain_obj.name.lower() else "medium"
            })

        return matches

    def _match_profiles_from_url(self, path: str, domain: str) -> List[Dict[str, Any]]:
        """Match URL against domain profiles."""
        query_parts = []
        path_keywords = re.findall(r"/([a-z-]+)", path)
        query_parts.extend([k for k in path_keywords if len(k) > 2])

        query = " ".join(query_parts)
        if not query.strip():
            return []

        results = search_profiles(query, limit=10)

        matches = []
        for profile in results:
            matches.append({
                "domain_id": profile.domain_id,
                "name": profile.name,
                "category": profile.category,
                "verification_status": profile.verification_status,
                "confidence": profile.confidence
            })

        return matches

    def _extract_from_html(
        self,
        target: SemanticTarget,
        html: str,
        metadata: Dict[str, Any]
    ):
        """Extract semantic signals from HTML."""
        html_lower = html.lower()

        # Meta tags
        meta_patterns = {
            "description": r'<meta[^>]*name=["\']description["\'][^>]*content=["\']([^"\']+)',
            "keywords": r'<meta[^>]*name=["\']keywords["\'][^>]*content=["\']([^"\']+)',
            "og_type": r'<meta[^>]*property=["\']og:type["\'][^>]*content=["\']([^"\']+)',
            "og_title": r'<meta[^>]*property=["\']og:title["\'][^>]*content=["\']([^"\']+)',
            "twitter_card": r'<meta[^>]*name=["\']twitter:card["\'][^>]*content=["\']([^"\']+)',
        }

        for key, pattern in meta_patterns.items():
            matches = re.findall(pattern, html, re.IGNORECASE)
            if matches:
                if key == "keywords":
                    target.keywords = [k.strip() for k in matches[0].split(",")]
                elif key == "description":
                    target.site_purpose = matches[0][:200]

        # Headings - extract key topics
        heading_matches = re.findall(r'<h[1-3][^>]*>([^<]+)</h[1-3]>', html, re.IGNORECASE)
        target.key_topics = [h.strip() for h in heading_matches[:10] if len(h.strip()) > 2]

        # Content-based page type and site purpose detection
        self._classify_from_content(target, html_lower, heading_matches)

        # Navigation patterns
        nav_patterns = [
            (r'<nav[^>]*>.*?</nav>', "nav_element"),
            (r'<header[^>]*>.*?</header>', "header"),
            (r'class=["\'][^"\']*nav[^"\']*', "nav_class"),
            (r'id=["\'][^"\']*nav[^"\']*', "nav_id"),
            (r'<a[^>]*href=["\'][^"\']*["\'][^>]*>([^<]+)</a>', "link"),
        ]

        for pattern, pattern_type in nav_patterns:
            if re.search(pattern, html, re.IGNORECASE | re.DOTALL):
                target.navigation_patterns.append(pattern_type)

        # Content patterns
        content_indicators = {
            "code_blocks": r'<pre[^>]*>.*?</pre>',
            "tables": r'<table[^>]*>.*?</table>',
            "forms": r'<form[^>]*>.*?</form>',
            "lists": r'<ul[^>]*>.*?</ul>',
            "cards": r'class=["\'][^"\']*card[^"\']*',
            "grid": r'class=["\'][^"\']*grid[^"\']*',
        }

        for name, pattern in content_indicators.items():
            if re.search(pattern, html, re.IGNORECASE | re.DOTALL):
                target.content_patterns.append(name)

        # Tech stack detection
        for tech, patterns in self.TECH_PATTERNS.items():
            for pattern in patterns:
                if pattern.lower() in html_lower:
                    target.tech_stack.append(tech)
                    break

        # Trust indicators from content
        for category, patterns in self.TRUST_PATTERNS.items():
            for pattern in patterns:
                if pattern.lower() in html_lower:
                    target.trust_indicators.append(f"{category}:{pattern}")
                    break

        # API endpoints
        api_patterns = [
            r'/api/v\d+/[^"\'\s<>]+',
            r'/rest/[^"\'\s<>]+',
            r'/graphql',
            r'https?://[^"\'\s<>]+/api/',
        ]
        for pattern in api_patterns:
            matches = re.findall(pattern, html)
            target.api_endpoints.extend(matches[:5])

        # JSON-LD / Schema.org
        schema_matches = re.findall(
            r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>([^<]+)</script>',
            html, re.IGNORECASE | re.DOTALL
        )
        target.schemas = schema_matches[:3]

    def _classify_from_content(self, target: SemanticTarget, html_lower: str, headings: List[str]):
        """Classify page type and site purpose from content."""
        # Combine headings and visible text for classification
        heading_text = " ".join(headings).lower()

        # Knowledge base / documentation indicators
        kb_indicators = [
            "knowledge base", "knowledge_base", "kb", "documentation", "docs",
            "guide", "tutorial", "reference", "manual", "wiki", "help center",
            "support", "faq", "articles", "solutions"
        ]

        # Research/academic indicators
        research_indicators = [
            "research", "paper", "study", "empirical", "analysis", "findings",
            "methodology", "experiment", "survey", "literature review"
        ]

        # E-commerce indicators
        ecommerce_indicators = [
            "product", "price", "cart", "buy", "purchase", "checkout",
            "add to cart", "shop", "store", "order"
        ]

        # Blog indicators
        blog_indicators = [
            "blog", "post", "article", "published", "author", "comment",
            "category", "tag", "archive"
        ]

        # API reference indicators
        api_indicators = [
            "api", "endpoint", "rest", "graphql", "swagger", "openapi",
            "schema", "method", "parameter", "response"
        ]

        # Dashboard indicators
        dashboard_indicators = [
            "dashboard", "analytics", "metrics", "report", "chart", "graph",
            "panel", "widget", "monitor"
        ]

        # Check for knowledge base
        if any(ind in heading_text or ind in html_lower for ind in kb_indicators):
            target.page_type = "documentation"
            target.site_purpose = "knowledge_base"
        # Check for research content
        elif any(ind in heading_text or ind in html_lower for ind in research_indicators):
            target.page_type = "documentation"
            target.site_purpose = "knowledge_base"
        # Check for e-commerce
        elif any(ind in heading_text or ind in html_lower for ind in ecommerce_indicators):
            target.page_type = "product"
            target.site_purpose = "e_commerce"
        # Check for blog
        elif any(ind in heading_text or ind in html_lower for ind in blog_indicators):
            target.page_type = "blog"
            target.site_purpose = "blog"
        # Check for API reference
        elif any(ind in heading_text or ind in html_lower for ind in api_indicators):
            target.page_type = "api_reference"
            target.site_purpose = "api_reference"
        # Check for dashboard
        elif any(ind in heading_text or ind in html_lower for ind in dashboard_indicators):
            target.page_type = "dashboard"
            target.site_purpose = "dashboard"

    def _extract_from_text(self, target: SemanticTarget, text: str):
        """Extract semantic signals from text content."""
        # Extract key terms (capitalized phrases, technical terms)
        # Simple heuristic: find repeated important words
        words = re.findall(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b', text)
        word_freq = {}
        for word in words:
            if len(word) > 3 and word.lower() not in {"the", "and", "for", "with", "this", "that"}:
                word_freq[word] = word_freq.get(word, 0) + 1

        # Top frequent terms
        target.key_entities = sorted(word_freq, key=word_freq.get, reverse=True)[:15]

        # Extract terminology (camelCase, PascalCase, snake_case, UPPER_CASE)
        term_patterns = [
            r'\b[a-z]+(?:[A-Z][a-z]+)+\b',   # camelCase
            r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b', # PascalCase (TransformerModel)
            r'\b[a-z]+(?:_[a-z]+)+\b',       # snake_case
            r'\b[A-Z]{2,}(?:_[A-Z]{2,})*\b',  # UPPER_SNAKE
        ]
        for pattern in term_patterns:
            matches = re.findall(pattern, text)
            target.terminology.extend(matches[:10])

        target.terminology = list(set(target.terminology))[:20]

    def _match_with_enhanced_signals(self, target: SemanticTarget) -> List[Dict[str, Any]]:
        """Match against taxonomy using enhanced signals from content."""
        # Build comprehensive query
        query_parts = []

        if target.site_purpose:
            query_parts.append(target.site_purpose)
        query_parts.extend(target.key_topics[:5])
        query_parts.extend(target.key_entities[:5])
        query_parts.extend(target.terminology[:5])

        query = " ".join(query_parts)

        if not query.strip():
            return []  # Fall back to URL-only matches

        # Search taxonomy
        results = search_domains(query, limit=10)

        matches = []
        for domain_obj in results:
            matches.append({
                "domain_id": domain_obj.id,
                "name": domain_obj.name,
                "category": domain_obj.category,
                "description": domain_obj.description,
                "match_score": "high"
            })

        return matches

    def _match_profiles_enhanced(self, target: SemanticTarget, existing_matches: List[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
        """Match against profiles using enhanced signals."""
        query_parts = []
        query_parts.extend(target.key_topics[:5])
        query_parts.extend(target.key_entities[:5])
        query_parts.extend(target.terminology[:5])

        query = " ".join(query_parts)
        if not query.strip():
            return existing_matches or []

        results = search_profiles(query, limit=10)

        matches = []
        for profile in results:
            matches.append({
                "domain_id": profile.domain_id,
                "name": profile.name,
                "category": profile.category,
                "verification_status": profile.verification_status,
                "confidence": profile.confidence
            })

        return matches

    def get_domain_suggestions(self, target: SemanticTarget, limit: int = 5) -> List[Dict[str, Any]]:
        """Get domain suggestions for a discovered target."""
        suggestions = []

        # Primary match
        if target.primary_domain:
            domain = get_domain_by_id(target.primary_domain)
            if domain:
                profile = self.registry.get_profile(target.primary_domain)
                suggestions.append({
                    "domain_id": target.primary_domain,
                    "name": domain.name,
                    "category": domain.category,
                    "confidence": target.confidence,
                    "has_profile": profile is not None,
                    "verification_status": profile.verification_status if profile else "none",
                    "reason": "primary_match"
                })

        # Alternative matches
        for alt in target.alternative_domains[:limit-1]:
            domain = get_domain_by_id(alt["domain_id"])
            if domain:
                profile = self.registry.get_profile(alt["domain_id"])
                suggestions.append({
                    "domain_id": alt["domain_id"],
                    "name": domain.name,
                    "category": domain.category,
                    "confidence": 0.5,
                    "has_profile": profile is not None,
                    "verification_status": profile.verification_status if profile else "none",
                    "reason": "alternative_match"
                })

        return suggestions[:limit]


# Global instance
_global_discovery: Optional[SemanticDiscovery] = None


def get_semantic_discovery(
    registry=None,
    chroma_memory=None
) -> SemanticDiscovery:
    """Get or create the global SemanticDiscovery instance."""
    global _global_discovery
    if _global_discovery is None:
        _global_discovery = SemanticDiscovery(
            registry=registry,
            chroma_memory=chroma_memory
        )
    return _global_discovery


def set_semantic_discovery(discovery: SemanticDiscovery):
    """Set the global SemanticDiscovery instance."""
    global _global_discovery
    _global_discovery = discovery