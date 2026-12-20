"""
Autonomous Knowledge Expansion Pipeline for Bennie 2.0

When a task requires unfamiliar knowledge:
1. Identify knowledge gap from Cortex understanding
2. Discover authoritative sources via search
3. Research and extract structured information
4. Validate extracted claims
5. Store as DomainProfile in registry + ChromaDB
6. Retrieve for use in same task execution
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Any, Callable
from datetime import datetime
import logging
import asyncio
import hashlib

from backend.domain.profiles import DomainProfile, DomainProfileRegistry, get_registry
from backend.domain.chroma_integration import DomainChromaMemory, get_domain_chroma_memory, OllamaEmbeddingProvider
from backend.domain.taxonomy import get_domain_by_id, get_domains_by_category, search_domains

logger = logging.getLogger(__name__)


@dataclass
class KnowledgeGap:
    """Represents an identified knowledge gap."""
    domain_id: str
    subdomain: str  # Specific sub-topic within domain
    description: str
    required_for: str  # What task/goal this is needed for
    confidence: float = 0.0  # How confident we are this gap exists
    priority: int = 1  # 1=high, 2=medium, 3=low


@dataclass
class KnowledgeSource:
    """Represents a discovered knowledge source."""
    url: str
    title: str
    snippet: str
    authority_score: float  # 0.0-1.0
    source_type: str  # "official", "academic", "industry", "community", "unknown"
    discovered_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())


@dataclass
class ExtractedKnowledge:
    """Structured knowledge extracted from sources."""
    domain_id: str
    subdomain: str
    concepts: List[str] = field(default_factory=list)
    terminology: List[str] = field(default_factory=list)
    principles: List[str] = field(default_factory=list)
    methods: List[str] = field(default_factory=list)
    tools: List[str] = field(default_factory=list)
    standards: List[str] = field(default_factory=list)
    related_domains: List[str] = field(default_factory=list)
    authoritative_sources: List[str] = field(default_factory=list)
    raw_extractions: List[Dict[str, Any]] = field(default_factory=list)
    extraction_confidence: float = 0.0
    verified: bool = False


@dataclass
class ExpansionResult:
    """Result of knowledge expansion for a gap."""
    gap: KnowledgeGap
    profile_created: bool = False
    profile_updated: bool = False
    sources_used: List[KnowledgeSource] = field(default_factory=list)
    extracted_knowledge: Optional[ExtractedKnowledge] = None
    errors: List[str] = field(default_factory=list)
    duration_seconds: float = 0.0


class KnowledgeExpander:
    """
    Autonomous knowledge expansion pipeline.

    Flow:
    1. detect_gaps(understanding) -> List[KnowledgeGap]
    2. discover_sources(gap) -> List[KnowledgeSource]
    3. research_sources(sources) -> ExtractedKnowledge
    4. validate_knowledge(extracted) -> ExtractedKnowledge (with verified flag)
    5. store_knowledge(extracted) -> DomainProfile
    6. retrieve_for_task(domain_id) -> DomainProfile
    """

    def __init__(
        self,
        registry: Optional[DomainProfileRegistry] = None,
        chroma_memory: Optional[DomainChromaMemory] = None,
        search_provider: Optional[Callable] = None,
        extractor: Optional[Callable] = None,
        validator: Optional[Callable] = None,
        embedding_provider: Optional[OllamaEmbeddingProvider] = None,
        max_sources_per_gap: int = 5,
        min_authority_score: float = 0.5,
    ):
        self.registry = registry or get_registry()
        self.chroma_memory = chroma_memory or get_domain_chroma_memory()
        self.search_provider = search_provider
        self.extractor = extractor
        self.validator = validator
        self.embedding_provider = embedding_provider or OllamaEmbeddingProvider()
        self.max_sources_per_gap = max_sources_per_gap
        self.min_authority_score = min_authority_score

        # Initialize ChromaDB
        self.chroma_memory.initialize()

        # Track expansion history
        self._expansion_history: List[ExpansionResult] = []

    def detect_gaps(
        self,
        understanding: Dict[str, Any],
        task_goal: str,
        known_domains: Optional[List[str]] = None
    ) -> List[KnowledgeGap]:
        """
        Detect knowledge gaps from Cortex understanding.

        Args:
            understanding: Cortex understanding output with domains, intent, constraints
            task_goal: Original task description
            known_domains: List of domain IDs we already have profiles for

        Returns:
            List of KnowledgeGap objects
        """
        gaps = []
        known_domains = known_domains or []

        # Get required domains from understanding
        required_domains = understanding.get("domains", [])
        required_capabilities = understanding.get("required_capabilities", [])

        for domain_id in required_domains:
            # Check if we have a profile for this domain
            if domain_id not in known_domains:
                profile = self.registry.get_profile(domain_id)
                if not profile or profile.verification_status == "unverified":
                    gap = KnowledgeGap(
                        domain_id=domain_id,
                        subdomain="general",
                        description=f"Missing or unverified profile for {domain_id}",
                        required_for=f"Task requires {domain_id} knowledge: {task_goal}",
                        confidence=0.9,
                        priority=1
                    )
                    gaps.append(gap)

        # Check for subdomain-specific gaps from constraints
        constraints = understanding.get("constraints", {})
        domain_constraints = constraints.get("domain_specific", {})

        for domain_id, domain_constraints_list in domain_constraints.items():
            for constraint in domain_constraints_list:
                # Look for specific subdomain mentions
                subdomain = self._extract_subdomain(constraint, domain_id)
                if subdomain:
                    profile = self.registry.get_profile(domain_id)
                    has_subdomain = profile and subdomain.lower() in " ".join(profile.concepts).lower()

                    if not has_subdomain:
                        gap = KnowledgeGap(
                            domain_id=domain_id,
                            subdomain=subdomain,
                            description=f"Subdomain '{subdomain}' needed for constraint: {constraint}",
                            required_for=task_goal,
                            confidence=0.7,
                            priority=2
                        )
                        gaps.append(gap)

        # Deduplicate gaps
        seen = set()
        unique_gaps = []
        for gap in gaps:
            key = (gap.domain_id, gap.subdomain)
            if key not in seen:
                seen.add(key)
                unique_gaps.append(gap)

        # Sort by priority and confidence
        unique_gaps.sort(key=lambda g: (g.priority, -g.confidence))

        logger.info(f"Detected {len(unique_gaps)} knowledge gaps for task")
        return unique_gaps

    def _extract_subdomain(self, text: str, domain_id: str) -> Optional[str]:
        """Extract specific subdomain from constraint text."""
        # Simple heuristic: look for domain-relevant terms
        domain = get_domain_by_id(domain_id)
        if not domain:
            return None

        text_lower = text.lower()
        for keyword in domain.keywords:
            if keyword.lower() in text_lower:
                return keyword

        # Check for specific patterns
        import re
        # Look for "X in Y" or "X for Y" patterns
        patterns = [
            r"(?:in|for|on|about|related to)\s+([a-zA-Z\s]+)",
            r"([a-zA-Z\s]+)\s+(?:specific|particular|specialized)",
        ]
        for pattern in patterns:
            matches = re.findall(pattern, text_lower)
            for match in matches:
                match = match.strip()
                if len(match) > 3 and len(match) < 50:
                    return match

        return None

    async def discover_sources(self, gap: KnowledgeGap) -> List[KnowledgeSource]:
        """
        Discover authoritative sources for a knowledge gap.

        Uses search provider to find relevant sources, ranks by authority.
        """
        if not self.search_provider:
            logger.warning("No search provider configured, cannot discover sources")
            return []

        domain = get_domain_by_id(gap.domain_id)
        if not domain:
            return []

        # Build search queries
        queries = [
            f"{gap.subdomain} {domain.name}",
            f"{domain.name} {gap.subdomain} best practices",
            f"{domain.name} {gap.subdomain} standards",
        ]

        all_sources = []
        for query in queries:
            try:
                results = await self.search_provider.search(query, limit=self.max_sources_per_gap)
                for result in results:
                    source = KnowledgeSource(
                        url=result.get("url", ""),
                        title=result.get("title", ""),
                        snippet=result.get("snippet", ""),
                        authority_score=self._calculate_authority(result),
                        source_type=self._classify_source_type(result.get("url", ""))
                    )
                    if source.authority_score >= self.min_authority_score:
                        all_sources.append(source)
            except Exception as e:
                logger.error(f"Search failed for query '{query}': {e}")

        # Deduplicate by URL
        seen_urls = set()
        unique_sources = []
        for source in all_sources:
            if source.url not in seen_urls:
                seen_urls.add(source.url)
                unique_sources.append(source)

        # Sort by authority score
        unique_sources.sort(key=lambda s: -s.authority_score)

        logger.info(f"Discovered {len(unique_sources)} sources for gap {gap.domain_id}/{gap.subdomain}")
        return unique_sources[:self.max_sources_per_gap]

    def _calculate_authority(self, result: Dict[str, Any]) -> float:
        """Calculate authority score for a search result."""
        url = result.get("url", "").lower()
        score = 0.3  # Base score

        # Official domains
        official_tlds = [".gov", ".edu", ".mil"]
        for tld in official_tlds:
            if tld in url:
                score += 0.3
                break

        # Known authoritative domains
        authoritative_domains = [
            "wikipedia.org", "github.com", "stackoverflow.com",
            "ieee.org", "acm.org", "arxiv.org", "nature.com",
            "sciencedirect.com", "springer.com", "elsevier.com",
            "aws.amazon.com", "cloud.google.com", "azure.microsoft.com",
            "kubernetes.io", "docker.com", "terraform.io",
            "python.org", "nodejs.org", "rust-lang.org", "go.dev",
            "react.dev", "vuejs.org", "angular.io",
            "postgresql.org", "mongodb.com", "redis.io",
            "nginx.org", "apache.org", "linuxfoundation.org"
        ]
        for auth_domain in authoritative_domains:
            if auth_domain in url:
                score += 0.2
                break

        # HTTPS
        if url.startswith("https://"):
            score += 0.1

        return min(score, 1.0)

    def _classify_source_type(self, url: str) -> str:
        """Classify source type from URL."""
        url_lower = url.lower()

        if any(tld in url_lower for tld in [".gov", ".mil"]):
            return "official"
        elif ".edu" in url_lower or any(d in url_lower for d in ["arxiv.org", "pubmed", "ieee.org", "acm.org"]):
            return "academic"
        elif any(d in url_lower for d in ["aws.amazon.com", "cloud.google.com", "azure.microsoft.com", "kubernetes.io", "docker.com"]):
            return "industry"
        elif any(d in url_lower for d in ["github.com", "stackoverflow.com", "reddit.com", "medium.com", "dev.to"]):
            return "community"
        else:
            return "unknown"

    async def research_sources(
        self,
        gap: KnowledgeGap,
        sources: List[KnowledgeSource]
    ) -> ExtractedKnowledge:
        """
        Research sources and extract structured knowledge.

        Uses extractor callback to fetch and extract from each source.
        """
        if not self.extractor:
            logger.warning("No extractor configured, returning empty knowledge")
            return ExtractedKnowledge(domain_id=gap.domain_id, subdomain=gap.subdomain)

        all_extractions = []
        all_concepts = set()
        all_terminology = set()
        all_principles = set()
        all_methods = set()
        all_tools = set()
        all_standards = set()
        all_related = set()
        all_sources = set()

        for source in sources:
            try:
                # Extract from source
                extraction = await self.extractor.extract(source.url, gap.domain_id, gap.subdomain)

                if extraction:
                    all_extractions.append({
                        "source_url": source.url,
                        "source_title": source.title,
                        "authority": source.authority_score,
                        "data": extraction
                    })

                    # Aggregate extracted fields
                    all_concepts.update(extraction.get("concepts", []))
                    all_terminology.update(extraction.get("terminology", []))
                    all_principles.update(extraction.get("principles", []))
                    all_methods.update(extraction.get("methods", []))
                    all_tools.update(extraction.get("tools", []))
                    all_standards.update(extraction.get("standards", []))
                    all_related.update(extraction.get("related_domains", []))
                    all_sources.add(source.url)

            except Exception as e:
                logger.error(f"Extraction failed for {source.url}: {e}")

        # Calculate confidence based on number of sources and their authority
        total_authority = sum(s.authority_score for s in sources)
        avg_authority = total_authority / len(sources) if sources else 0
        source_count_factor = min(len(sources) / 3.0, 1.0)
        confidence = (avg_authority * 0.7 + source_count_factor * 0.3)

        knowledge = ExtractedKnowledge(
            domain_id=gap.domain_id,
            subdomain=gap.subdomain,
            concepts=list(all_concepts)[:20],  # Limit to top 20
            terminology=list(all_terminology)[:20],
            principles=list(all_principles)[:15],
            methods=list(all_methods)[:15],
            tools=list(all_tools)[:15],
            standards=list(all_standards)[:10],
            related_domains=list(all_related)[:10],
            authoritative_sources=list(all_sources),
            raw_extractions=all_extractions,
            extraction_confidence=confidence
        )

        logger.info(f"Extracted knowledge for {gap.domain_id}/{gap.subdomain}: confidence={confidence:.2f}")
        return knowledge

    async def validate_knowledge(self, knowledge: ExtractedKnowledge) -> ExtractedKnowledge:
        """
        Validate extracted knowledge using validator callback.

        Cross-checks claims against multiple sources, checks for contradictions.
        """
        if not self.validator or not knowledge.raw_extractions:
            knowledge.verified = False
            return knowledge

        try:
            validation_result = await self.validator.validate(
                knowledge.domain_id,
                knowledge.subdomain,
                knowledge.raw_extractions
            )

            knowledge.verified = validation_result.get("verified", False)
            knowledge.extraction_confidence = validation_result.get("confidence", knowledge.extraction_confidence)

            # Add validated fields if provided
            if "validated_concepts" in validation_result:
                knowledge.concepts = validation_result["validated_concepts"]
            if "validated_terminology" in validation_result:
                knowledge.terminology = validation_result["validated_terminology"]

        except Exception as e:
            logger.error(f"Validation failed: {e}")
            knowledge.verified = False

        return knowledge

    def store_knowledge(self, knowledge: ExtractedKnowledge) -> DomainProfile:
        """
        Store validated knowledge as DomainProfile in registry and ChromaDB.

        Creates new profile or updates existing one.
        """
        domain = get_domain_by_id(knowledge.domain_id)
        if not domain:
            logger.error(f"Unknown domain: {knowledge.domain_id}")
            return None

        # Check if profile exists
        existing = self.registry.get_profile(knowledge.domain_id)

        if existing:
            # Update existing profile with new knowledge
            profile = DomainProfile(
                domain_id=knowledge.domain_id,
                category=domain.category,
                name=domain.name,
                concepts=tuple(set(existing.concepts) | set(knowledge.concepts)),
                terminology=tuple(set(existing.terminology) | set(knowledge.terminology)),
                principles=tuple(set(existing.principles) | set(knowledge.principles)),
                methods=tuple(set(existing.methods) | set(knowledge.methods)),
                tools=tuple(set(existing.tools) | set(knowledge.tools)),
                standards=tuple(set(existing.standards) | set(knowledge.standards)),
                related_domains=tuple(set(existing.related_domains) | set(knowledge.related_domains)),
                authoritative_sources=tuple(set(existing.authoritative_sources) | set(knowledge.authoritative_sources)),
                confidence=max(existing.confidence, knowledge.extraction_confidence),
                verification_status="verified" if knowledge.verified else "partial",
                updated_at=datetime.utcnow().isoformat()
            )
            profile_created = False
        else:
            # Create new profile
            profile = DomainProfile(
                domain_id=knowledge.domain_id,
                category=domain.category,
                name=domain.name,
                concepts=tuple(knowledge.concepts),
                terminology=tuple(knowledge.terminology),
                principles=tuple(knowledge.principles),
                methods=tuple(knowledge.methods),
                tools=tuple(knowledge.tools),
                standards=tuple(knowledge.standards),
                related_domains=tuple(knowledge.related_domains),
                authoritative_sources=tuple(knowledge.authoritative_sources),
                confidence=knowledge.extraction_confidence,
                verification_status="verified" if knowledge.verified else "partial"
            )
            profile_created = True

        # Generate embeddings
        if self.embedding_provider:
            try:
                embeddings = self.embedding_provider.embed(profile.get_text_for_embedding())
                if embeddings:
                    self.registry.update_profile_embeddings(knowledge.domain_id, embeddings)
                    # Also store in ChromaDB
                    self.chroma_memory.add_profile(
                        domain_id=knowledge.domain_id,
                        category=domain.category,
                        name=domain.name,
                        text=profile.get_text_for_embedding(),
                        embeddings=embeddings
                    )
            except Exception as e:
                logger.error(f"Embedding generation failed: {e}")

        # Register/update in registry
        self.registry.register_profile(profile)

        logger.info(f"{'Created' if profile_created else 'Updated'} profile for {knowledge.domain_id}")
        return profile

    def retrieve_for_task(self, domain_id: str) -> Optional[DomainProfile]:
        """Retrieve domain profile for task execution."""
        return self.registry.get_profile(domain_id)

    async def expand_for_task(
        self,
        understanding: Dict[str, Any],
        task_goal: str,
        known_domains: Optional[List[str]] = None
    ) -> List[ExpansionResult]:
        """
        Full knowledge expansion pipeline for a task.

        This is the main entry point - call this from Cortex/TaskRunner
        when a task requires domain knowledge we don't have.
        """
        start_time = datetime.utcnow()
        results = []

        # 1. Detect gaps
        gaps = self.detect_gaps(understanding, task_goal, known_domains)

        if not gaps:
            logger.info("No knowledge gaps detected")
            return results

        # 2. Process each gap
        for gap in gaps:
            gap_start = datetime.utcnow()
            result = ExpansionResult(gap=gap)

            try:
                # Discover sources
                sources = await self.discover_sources(gap)
                result.sources_used = sources

                if not sources:
                    result.errors.append("No authoritative sources found")
                    results.append(result)
                    continue

                # Research and extract
                knowledge = await self.research_sources(gap, sources)

                # Validate
                knowledge = await self.validate_knowledge(knowledge)

                # Check if profile exists before storing
                profile_exists = self.registry.get_profile(knowledge.domain_id) is not None
                was_unverified = False
                if profile_exists:
                    existing = self.registry.get_profile(knowledge.domain_id)
                    was_unverified = existing.verification_status == "unverified"

                # Store
                profile = self.store_knowledge(knowledge)
                if profile:
                    result.profile_created = not profile_exists or was_unverified
                    result.profile_updated = profile_exists and not was_unverified
                    result.extracted_knowledge = knowledge
                else:
                    result.errors.append("Failed to store knowledge")

            except Exception as e:
                result.errors.append(f"Expansion failed: {str(e)}")
                logger.error(f"Knowledge expansion failed for {gap.domain_id}: {e}")

            result.duration_seconds = (datetime.utcnow() - gap_start).total_seconds()
            results.append(result)
            self._expansion_history.append(result)

        total_duration = (datetime.utcnow() - start_time).total_seconds()
        logger.info(f"Knowledge expansion completed in {total_duration:.2f}s: {len(results)} gaps processed")

        return results

    def get_expansion_history(self) -> List[ExpansionResult]:
        """Get history of all expansions."""
        return self._expansion_history

    def get_stats(self) -> Dict[str, Any]:
        """Get expander statistics."""
        total = len(self._expansion_history)
        successful = sum(1 for r in self._expansion_history if r.profile_created or r.profile_updated)

        return {
            "total_expansions": total,
            "successful": successful,
            "success_rate": successful / total if total > 0 else 0,
            "registry_stats": self.registry.get_stats(),
            "chroma_stats": self.chroma_memory.get_collection_stats(),
        }


# Global instance
_global_expander: Optional[KnowledgeExpander] = None


def get_knowledge_expander(
    registry=None,
    chroma_memory=None,
    search_provider=None,
    extractor=None,
    validator=None,
    embedding_provider=None
) -> KnowledgeExpander:
    """Get or create the global KnowledgeExpander instance."""
    global _global_expander
    if _global_expander is None:
        _global_expander = KnowledgeExpander(
            registry=registry,
            chroma_memory=chroma_memory,
            search_provider=search_provider,
            extractor=extractor,
            validator=validator,
            embedding_provider=embedding_provider
        )
    return _global_expander


def set_knowledge_expander(expander: KnowledgeExpander):
    """Set the global KnowledgeExpander instance."""
    global _global_expander
    _global_expander = expander