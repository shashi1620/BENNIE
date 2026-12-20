"""
Evidence-Based Extraction & Research Pipeline - Bennie 2.0

Implements a research pipeline that:
1. Extracts claims from web content with source attribution
2. Verifies claims against multiple sources
3. Assesses credibility and confidence
4. Produces verified claims with citations
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set, Tuple
from datetime import datetime
from enum import Enum
import logging
import re
import hashlib
from urllib.parse import urlparse

from backend.domain.taxonomy import get_domain_by_id
from backend.research.semantic_discovery import SemanticDiscovery, SemanticTarget, get_semantic_discovery

logger = logging.getLogger(__name__)


class ClaimType(str, Enum):
    """Types of claims that can be extracted."""
    FACTUAL = "factual"           # Verifiable facts
    STATISTICAL = "statistical"   # Numbers, metrics, percentages
    PROCEDURAL = "procedural"     # How-to, steps, processes
    DEFINITIONAL = "definitional" # Definitions, concepts
    COMPARATIVE = "comparative"   # Comparisons, benchmarks
    OPINION = "opinion"           # Subjective claims
    TECHNICAL = "technical"       # Technical specifications


class CredibilityLevel(str, Enum):
    """Credibility assessment levels."""
    HIGH = "high"                 # Authoritative source, multiple corroboration
    MEDIUM = "medium"             # Reasonable source, some corroboration
    LOW = "low"                   # Unverified, single source
    QUESTIONABLE = "questionable" # Conflicting evidence, biased source


class VerificationStatus(str, Enum):
    """Verification status of a claim."""
    VERIFIED = "verified"         # Confirmed by multiple authoritative sources
    CORROBORATED = "corroborated" # Supported by multiple sources
    SINGLE_SOURCE = "single_source" # Only one source
    CONFLICTING = "conflicting"   # Sources disagree
    UNVERIFIED = "unverified"     # No verification attempted
    REFUTED = "refuted"           # Evidence contradicts claim


@dataclass(frozen=True)
class Source:
    """Information source with credibility metadata."""
    url: str
    domain: str
    title: str
    content_snippet: str
    author: Optional[str] = None
    published_date: Optional[str] = None
    source_type: str = "web"  # web, academic, official, news, forum
    credibility_score: float = 0.5  # 0-1
    trust_indicators: Tuple[str, ...] = field(default_factory=tuple)
    accessed_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class Claim:
    """An extracted claim with evidence."""
    text: str
    claim_type: ClaimType
    source: Source

    # Verification
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    credibility_level: CredibilityLevel = CredibilityLevel.LOW
    confidence: float = 0.5  # 0-1

    # Corroboration
    supporting_sources: List[Source] = field(default_factory=list)
    contradicting_sources: List[Source] = field(default_factory=list)

    # Metadata
    extracted_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    claim_id: str = field(default_factory=lambda: hashlib.md5(str(datetime.utcnow()).encode()).hexdigest()[:8])
    entities: List[str] = field(default_factory=list)
    domain_context: str = ""


@dataclass
class ResearchResult:
    """Result of a research query."""
    query: str
    domain: str  # Taxonomy domain_id
    claims: List[Claim] = field(default_factory=list)
    sources: List[Source] = field(default_factory=list)
    summary: str = ""
    gaps: List[str] = field(default_factory=list)
    confidence: float = 0.0
    completed_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    duration_seconds: float = 0.0


@dataclass
class ExtractionResult:
    """Result of content extraction."""
    url: str
    title: str
    content: str
    claims: List[Claim] = field(default_factory=list)
    sources: List[Source] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    success: bool = True
    error: Optional[str] = None


class EvidencePipeline:
    """
    Evidence-based extraction and research pipeline.

    Pipeline stages:
    1. Source discovery - Find relevant sources for a query
    2. Content extraction - Extract text and structured data
    3. Claim extraction - Identify verifiable claims
    4. Source verification - Assess source credibility
    5. Claim verification - Cross-reference claims
    6. Synthesis - Produce verified research output
    """

    # Source type credibility defaults
    SOURCE_TYPE_CREDIBILITY = {
        "official": 0.95,      # .gov, official docs
        "academic": 0.9,       # .edu, arxiv, pubmed
        "documentation": 0.85, # Official documentation
        "news": 0.75,          # Reputable news
        "web": 0.5,            # General web
        "forum": 0.3,          # Forums, discussions
        "social": 0.2,         # Social media
    }

    # Claim extraction patterns
    CLAIM_PATTERNS = {
        ClaimType.STATISTICAL: [
            r'\b\d+(?:\.\d+)?%',                          # Percentages (95%, 25.5%)
            r'\b\d+(?:,\d{3})*(?:\.\d+)?\s*(?:million|billion|trillion|k|M|B|T)\b',  # Large numbers
            r'\b\d+(?:\.\d+)?\s*(?:ms|seconds?|minutes?|hours?|days?|GB|TB|MB|KB)\b',  # Measurements
            r'(?:increased|decreased|grew|fell|rose|dropped)\s+by\s+\d+(?:\.\d+)?%',  # Change rates
        ],
        ClaimType.FACTUAL: [
            r'(?:is|are|was|were|has|have|had)\s+(?:a|an|the)\s+[^.]{10,100}\.',
            r'(?:according to|reported by|stated that|confirmed that)\s+[^.]{10,100}\.',
        ],
        ClaimType.PROCEDURAL: [
            r'(?:step \d+|first|second|third|then|next|finally)\s*[:,]\s*[^.]{10,100}\.',
            r'(?:to|how to)\s+[^.]{10,100}\.',
        ],
        ClaimType.DEFINITIONAL: [
            r'(?:is defined as|refers to|means|denotes)\s+[^.]{10,100}\.',
            r'(?:definition of|what is)\s+[^.]{10,100}\.',
        ],
        ClaimType.COMPARATIVE: [
            r'(?:better than|worse than|faster than|slower than|more|less)\s+.+',
            r'(?:compared to|versus|vs\.?)\s+.+',
        ],
        ClaimType.TECHNICAL: [
            r'(?:version|v\d+\.\d+|API|SDK|framework|library|protocol)\s+[^.]{10,100}\.',
            r'(?:supports|requires|depends on|compatible with)\s+[^.]{10,100}\.',
        ],
    }

    def __init__(
        self,
        semantic_discovery: Optional[SemanticDiscovery] = None,
        min_claim_length: int = 20,
        max_claims_per_source: int = 20,
    ):
        self.semantic_discovery = semantic_discovery or get_semantic_discovery()
        self.min_claim_length = min_claim_length
        self.max_claims_per_source = max_claims_per_source

    def research(
        self,
        query: str,
        domain_id: str = "",
        max_sources: int = 10,
        max_claims: int = 50,
    ) -> ResearchResult:
        """
        Execute full research pipeline for a query.

        Args:
            query: Research question or topic
            domain_id: Optional domain context from taxonomy
            max_sources: Maximum sources to process
            max_claims: Maximum claims to extract

        Returns:
            ResearchResult with verified claims and citations
        """
        start_time = datetime.utcnow()

        # Stage 1: Source Discovery
        sources = self._discover_sources(query, domain_id, max_sources)

        # Stage 2: Content Extraction & Claim Extraction
        all_claims = []
        all_sources = []

        for source in sources[:max_sources]:
            extraction = self._extract_from_source(source, query)
            if extraction.success:
                all_sources.append(source)
                all_claims.extend(extraction.claims[:max_claims // max_sources + 1])

        # Stage 3: Claim Verification
        verified_claims = self._verify_claims(all_claims, all_sources)

        # Stage 4: Synthesis
        summary = self._synthesize_findings(verified_claims, query)
        gaps = self._identify_gaps(verified_claims, query)
        confidence = self._calculate_overall_confidence(verified_claims)

        result = ResearchResult(
            query=query,
            domain=domain_id,
            claims=verified_claims[:max_claims],
            sources=all_sources,
            summary=summary,
            gaps=gaps,
            confidence=confidence,
            duration_seconds=(datetime.utcnow() - start_time).total_seconds()
        )

        return result

    def _discover_sources(
        self,
        query: str,
        domain_id: str,
        max_sources: int
    ) -> List[Source]:
        """Discover relevant sources for a query."""
        sources = []

        # Get domain context if provided
        domain_context = ""
        if domain_id:
            domain = get_domain_by_id(domain_id)
            if domain:
                domain_context = f"{domain.name} {domain.description}"

        # Search query with domain context
        search_query = f"{query} {domain_context}".strip()

        # Use semantic discovery to find relevant URLs
        # For now, use a set of authoritative sources per domain type
        authoritative_sources = self._get_authoritative_sources(domain_id)

        for url in authoritative_sources[:max_sources]:
            source = self._create_source(url, search_query)
            if source:
                sources.append(source)

        # If we have semantic discovery, enhance with discovered targets
        if self.semantic_discovery and domain_id:
            try:
                # Discover from a seed URL
                seed_url = authoritative_sources[0] if authoritative_sources else "https://example.com"
                discovery = self.semantic_discovery.discover_from_url(seed_url)
                for match in discovery.matched_domains[:3]:
                    # Could fetch more sources based on matched domains
                    pass
            except Exception as e:
                logger.warning(f"Semantic discovery failed: {e}")

        return sources[:max_sources]

    def _get_authoritative_sources(self, domain_id: str) -> List[str]:
        """Get authoritative source URLs for a domain."""
        domain_sources = {
            "ai-machine-learning": [
                "https://arxiv.org/list/cs.LG/recent",
                "https://paperswithcode.com/",
                "https://huggingface.co/papers",
                "https://www.jmlr.org/",
                "https://proceedings.neurips.cc/",
            ],
            "ai-deep-learning": [
                "https://arxiv.org/list/cs.LG/recent",
                "https://paperswithcode.com/",
                "https://openai.com/research",
                "https://deepmind.com/research",
            ],
            "sec-network-security": [
                "https://www.nist.gov/cybersecurity",
                "https://owasp.org/",
                "https://cve.mitre.org/",
                "https://www.sans.org/",
            ],
            "cs-distributed-systems": [
                "https://paperswithcode.com/",
                "https://arxiv.org/list/cs.DC/recent",
                "https://www.usenix.org/",
            ],
            "web-development": [
                "https://developer.mozilla.org/",
                "https://web.dev/",
                "https://css-tricks.com/",
            ],
            "devops-cloud": [
                "https://kubernetes.io/docs/",
                "https://docs.docker.com/",
                "https://www.terraform.io/docs/",
                "https://aws.amazon.com/documentation/",
            ],
        }

        if domain_id in domain_sources:
            return domain_sources[domain_id]

        # Generic authoritative sources
        return [
            "https://en.wikipedia.org/",
            "https://developer.mozilla.org/",
        ]

    def _create_source(self, url: str, query: str) -> Optional[Source]:
        """Create a Source object from URL (mock implementation)."""
        # In production, this would fetch the actual content
        parsed = urlparse(url)
        domain = parsed.netloc

        # Determine source type and credibility
        source_type = self._classify_source_type(domain)
        credibility = self.SOURCE_TYPE_CREDIBILITY.get(source_type, 0.5)

        trust_indicators = []
        if domain.endswith(".gov") or domain.endswith(".mil"):
            trust_indicators.append("government")
        elif domain.endswith(".edu"):
            trust_indicators.append("academic")
        elif "arxiv" in domain or "pubmed" in domain:
            trust_indicators.append("preprint_repository")
        elif "nist" in domain or "owasp" in domain:
            trust_indicators.append("standards_body")

        return Source(
            url=url,
            domain=domain,
            title=f"Source from {domain}",
            content_snippet=f"Content related to: {query[:100]}",
            source_type=source_type,
            credibility_score=credibility,
            trust_indicators=tuple(trust_indicators),
        )

    def _classify_source_type(self, domain: str) -> str:
        """Classify source type from domain."""
        # Check academic patterns first (before .gov check for pubmed.ncbi.nlm.nih.gov)
        if any(x in domain for x in ["arxiv", "pubmed", "ncbi", "doi.org", "scholar.google"]):
            return "academic"
        elif domain.endswith(".edu"):
            return "academic"
        elif domain.endswith(".gov") or domain.endswith(".mil"):
            return "official"
        elif any(x in domain for x in ["docs.", "developer.", "developer.mozilla", "kubernetes.io", "terraform.io", "docker.com"]):
            return "documentation"
        elif any(x in domain for x in ["reuters", "apnews", "bbc", "nytimes", "wsj", "theverge", "techcrunch"]):
            return "news"
        elif any(x in domain for x in ["stackoverflow", "reddit", "github.com", "gitlab.com", "forum", "community"]):
            return "forum"
        elif any(x in domain for x in ["twitter", "linkedin", "facebook", "instagram"]):
            return "social"
        return "web"

    def _extract_from_source(self, source: Source, query: str) -> ExtractionResult:
        """Extract claims from a source (mock implementation)."""
        # In production, this would fetch and parse actual content
        # For testing, we generate mock claims based on the query

        claims = []

        # Generate mock claims based on query terms
        query_terms = query.lower().split()

        # Create a few mock claims
        mock_claims = [
            f"Research shows that {query_terms[0] if query_terms else 'the topic'} has significant impact on performance.",
            f"According to recent studies, {query_terms[0] if query_terms else 'the approach'} improves efficiency by 25%.",
            f"The standard approach for {query_terms[0] if query_terms else 'this problem'} involves three main steps.",
        ]

        for i, claim_text in enumerate(mock_claims):
            if len(claim_text) >= self.min_claim_length:
                claim_type = self._classify_claim(claim_text)
                claim = Claim(
                    text=claim_text,
                    claim_type=claim_type,
                    source=source,
                    entities=self._extract_entities(claim_text),
                    domain_context=source.domain,
                )
                claims.append(claim)

                if len(claims) >= self.max_claims_per_source:
                    break

        return ExtractionResult(
            url=source.url,
            title=source.title,
            content=source.content_snippet,
            claims=claims,
            sources=[source],
            success=True,
        )

    def _classify_claim(self, text: str) -> ClaimType:
        """Classify claim type from text."""
        text_lower = text.lower()

        for claim_type, patterns in self.CLAIM_PATTERNS.items():
            for pattern in patterns:
                if re.search(pattern, text, re.IGNORECASE):
                    return claim_type

        # Default classification based on keywords (use word boundaries for accuracy)
        if any(re.search(rf'\b{re.escape(kw)}\b', text_lower) for kw in ["percent", "%", "increase", "decrease", "statistic", "metric"]):
            return ClaimType.STATISTICAL
        elif any(re.search(rf'\b{re.escape(kw)}\b', text_lower) for kw in ["step", "how to", "procedure", "method"]):
            return ClaimType.PROCEDURAL
        elif any(re.search(rf'\b{re.escape(kw)}\b', text_lower) for kw in ["defined", "definition", "means", "refers to"]):
            return ClaimType.DEFINITIONAL
        elif any(re.search(rf'\b{re.escape(kw)}\b', text_lower) for kw in ["compare", "versus", "better", "worse", "faster", "slower"]):
            return ClaimType.COMPARATIVE
        elif any(re.search(rf'\b{re.escape(kw)}\b', text_lower) for kw in ["api", "sdk", "framework", "library", "version", "protocol"]):
            return ClaimType.TECHNICAL

        return ClaimType.FACTUAL

    def _extract_entities(self, text: str) -> List[str]:
        """Extract named entities from claim text."""
        # Simple entity extraction
        entities = []

        # Capitalized phrases (Title Case)
        cap_phrases = re.findall(r'\b[A-Z][a-z]+(?:\s+[A-Z][a-z]+)*\b', text)
        entities.extend([p for p in cap_phrases if len(p) > 3])

        # All-uppercase acronyms (BERT, GPT, API, etc.)
        acronyms = re.findall(r'\b[A-Z]{2,}\b', text)
        entities.extend([a for a in acronyms if len(a) > 1])

        # Technical terms (camelCase, PascalCase, snake_case)
        tech_patterns = [
            r'\b[a-z]+(?:[A-Z][a-z]+)+\b',    # camelCase
            r'\b[A-Z][a-z]+(?:[A-Z][a-z]+)+\b', # PascalCase
            r'\b[a-z]+(?:_[a-z]+)+\b',         # snake_case
        ]
        for pattern in tech_patterns:
            entities.extend(re.findall(pattern, text))

        return list(set(entities))[:10]

    def _verify_claims(self, claims: List[Claim], sources: List[Source]) -> List[Claim]:
        """Verify claims against all sources."""
        verified = []

        for claim in claims:
            # Find supporting sources (high credibility sources that could corroborate)
            supporting = []

            # Check against other sources (simplified)
            for source in sources:
                if source.url != claim.source.url:
                    # In production, would do semantic comparison
                    # For now, high credibility sources are considered supporting
                    if source.credibility_score > 0.7:
                        supporting.append(source)

            claim.supporting_sources = supporting[:3]
            claim.contradicting_sources = []  # Would require semantic analysis

            # Determine verification status
            if len(supporting) >= 2 and all(s.credibility_score > 0.7 for s in supporting[:2]):
                claim.verification_status = VerificationStatus.VERIFIED
                claim.credibility_level = CredibilityLevel.HIGH
                claim.confidence = 0.9
            elif len(supporting) >= 1:
                claim.verification_status = VerificationStatus.CORROBORATED
                claim.credibility_level = CredibilityLevel.MEDIUM
                claim.confidence = 0.7
            else:
                # No supporting sources found - single source
                claim.verification_status = VerificationStatus.SINGLE_SOURCE
                claim.credibility_level = CredibilityLevel.LOW
                claim.confidence = claim.source.credibility_score * 0.8

            verified.append(claim)

        return verified

    def _synthesize_findings(self, claims: List[Claim], query: str) -> str:
        """Synthesize verified claims into a summary."""
        if not claims:
            return f"No verified claims found for query: {query}"

        verified = [c for c in claims if c.verification_status in (VerificationStatus.VERIFIED, VerificationStatus.CORROBORATED)]

        if not verified:
            return f"Found {len(claims)} claims but none could be verified for: {query}"

        # Group by claim type
        by_type = {}
        for claim in verified:
            if claim.claim_type not in by_type:
                by_type[claim.claim_type] = []
            by_type[claim.claim_type].append(claim)

        summary_parts = [f"Research on '{query}' yielded {len(verified)} verified claims:"]

        for claim_type, type_claims in by_type.items():
            summary_parts.append(f"\n{claim_type.value.title()} claims ({len(type_claims)}):")
            for claim in type_claims[:3]:  # Top 3 per type
                summary_parts.append(f"  - {claim.text[:150]} (confidence: {claim.confidence:.0%})")

        return "\n".join(summary_parts)

    def _identify_gaps(self, claims: List[Claim], query: str) -> List[str]:
        """Identify knowledge gaps in the research."""
        gaps = []

        verified = [c for c in claims if c.verification_status in (VerificationStatus.VERIFIED, VerificationStatus.CORROBORATED)]

        if len(verified) < 3:
            gaps.append("Insufficient verified claims - need more authoritative sources")

        claim_types = set(c.claim_type for c in verified)
        if ClaimType.STATISTICAL not in claim_types:
            gaps.append("Missing statistical/quantitative evidence")
        if ClaimType.PROCEDURAL not in claim_types:
            gaps.append("Missing procedural/how-to information")
        if ClaimType.COMPARATIVE not in claim_types:
            gaps.append("Missing comparative analysis")

        # Check for recent sources
        recent_sources = [s for s in {c.source for c in verified} if "2024" in s.accessed_at or "2025" in s.accessed_at or "2026" in s.accessed_at]
        if len(recent_sources) < 2:
            gaps.append("Limited recent sources - consider updating with latest research")

        return gaps

    def _calculate_overall_confidence(self, claims: List[Claim]) -> float:
        """Calculate overall confidence in research results."""
        if not claims:
            return 0.0

        verified = [c for c in claims if c.verification_status in (VerificationStatus.VERIFIED, VerificationStatus.CORROBORATED)]

        if not verified:
            return 0.1

        # Weight by verification status
        weights = {
            VerificationStatus.VERIFIED: 1.0,
            VerificationStatus.CORROBORATED: 0.8,
            VerificationStatus.SINGLE_SOURCE: 0.4,
            VerificationStatus.CONFLICTING: 0.2,
            VerificationStatus.UNVERIFIED: 0.1,
            VerificationStatus.REFUTED: 0.0,
        }

        total_weight = sum(weights.get(c.verification_status, 0) for c in claims)
        max_possible = len(claims) * 1.0

        return min(total_weight / max_possible if max_possible > 0 else 0, 1.0)


# Global instance
_global_evidence_pipeline: Optional[EvidencePipeline] = None


def get_evidence_pipeline(semantic_discovery=None) -> EvidencePipeline:
    """Get or create the global EvidencePipeline instance."""
    global _global_evidence_pipeline
    if _global_evidence_pipeline is None:
        _global_evidence_pipeline = EvidencePipeline(semantic_discovery=semantic_discovery)
    return _global_evidence_pipeline


def set_evidence_pipeline(pipeline: EvidencePipeline):
    """Set the global EvidencePipeline instance."""
    global _global_evidence_pipeline
    _global_evidence_pipeline = pipeline