"""
Domain-Aware Cortex Integration for Bennie 2.0

Wraps the CortexPlanner to use domain profiles for:
- Semantic task understanding with domain context
- Required capabilities extraction from domain profiles
- Risk indicators from domain knowledge
- Cross-domain reasoning for multi-domain tasks
- Tool selection based on domain standards/tools
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any, Set
from datetime import datetime
import logging

from backend.domain.profiles import DomainProfile, DomainProfileRegistry, get_registry, get_profile, search_profiles
from backend.domain.knowledge_expander import KnowledgeExpander, get_knowledge_expander, KnowledgeGap
from backend.planning.cortex import CortexPlanner
from backend.planning.schemas import TaskUnderstanding, IntentType
from backend.domain.taxonomy import get_domain_by_id, get_domains_by_category, search_domains

logger = logging.getLogger(__name__)


@dataclass
class DomainContext:
    """Domain-specific context for planning."""
    domain_id: str
    profile: Optional[DomainProfile] = None
    relevant_concepts: List[str] = field(default_factory=list)
    relevant_terminology: List[str] = field(default_factory=list)
    relevant_principles: List[str] = field(default_factory=list)
    relevant_methods: List[str] = field(default_factory=list)
    relevant_tools: List[str] = field(default_factory=list)
    relevant_standards: List[str] = field(default_factory=list)
    authoritative_sources: List[str] = field(default_factory=list)
    related_domains: List[str] = field(default_factory=list)
    confidence: float = 0.0


@dataclass
class EnhancedUnderstanding:
    """Task understanding enriched with domain intelligence."""
    original: TaskUnderstanding
    domain_contexts: Dict[str, DomainContext] = field(default_factory=dict)
    cross_domain_insights: List[str] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    risk_indicators: List[str] = field(default_factory=list)
    recommended_tools: List[str] = field(default_factory=list)
    expected_deliverables: List[str] = field(default_factory=list)
    knowledge_gaps: List[KnowledgeGap] = field(default_factory=list)


class DomainAwareCortex:
    """
    Cortex planner enhanced with domain intelligence.

    Uses domain profiles to:
    1. Enrich task understanding with domain-specific concepts, tools, standards
    2. Identify cross-domain relationships for multi-domain tasks
    3. Extract required capabilities from domain profiles
    4. Identify risk indicators based on domain knowledge
    5. Recommend tools based on domain standards
    6. Detect knowledge gaps and trigger expansion
    """

    def __init__(
        self,
        cortex_planner: Optional[CortexPlanner] = None,
        registry: Optional[DomainProfileRegistry] = None,
        knowledge_expander: Optional[KnowledgeExpander] = None,
        enable_auto_expansion: bool = True,
        max_domains_per_task: int = 5
    ):
        self.cortex_planner = cortex_planner or CortexPlanner()
        self.registry = registry or get_registry()
        self.knowledge_expander = knowledge_expander or get_knowledge_expander()
        self.enable_auto_expansion = enable_auto_expansion
        self.max_domains_per_task = max_domains_per_task

    def _build_domain_context(self, domain_id: str, task_description: str) -> DomainContext:
        """Build domain context from profile."""
        profile = self.registry.get_profile(domain_id)
        domain = get_domain_by_id(domain_id)

        if not domain:
            return DomainContext(domain_id=domain_id, confidence=0.0)

        if not profile:
            # No profile yet - return basic context from taxonomy
            return DomainContext(
                domain_id=domain_id,
                confidence=0.2,
                relevant_concepts=list(domain.keywords) if domain.keywords else [],
                authoritative_sources=[],
            )

        # Extract relevant information based on task
        task_lower = task_description.lower()

        # Filter concepts/terminology by relevance to task
        relevant_concepts = [c for c in profile.concepts if any(w in task_lower for w in c.lower().split())]
        if not relevant_concepts:
            relevant_concepts = list(profile.concepts)[:10]

        relevant_terminology = [t for t in profile.terminology if any(w in task_lower for w in t.lower().split())]
        if not relevant_terminology:
            relevant_terminology = list(profile.terminology)[:10]

        return DomainContext(
            domain_id=domain_id,
            profile=profile,
            relevant_concepts=relevant_concepts,
            relevant_terminology=relevant_terminology,
            relevant_principles=list(profile.principles)[:5],
            relevant_methods=list(profile.methods)[:5],
            relevant_tools=list(profile.tools)[:5],
            relevant_standards=list(profile.standards)[:5],
            authoritative_sources=list(profile.authoritative_sources)[:5],
            related_domains=list(profile.related_domains)[:5],
            confidence=profile.confidence
        )

    def _find_cross_domain_insights(self, domain_contexts: Dict[str, DomainContext]) -> List[str]:
        """Find insights from cross-domain relationships."""
        insights = []
        domain_ids = list(domain_contexts.keys())

        for i, domain_id1 in enumerate(domain_ids):
            ctx1 = domain_contexts[domain_id1]
            for domain_id2 in domain_ids[i+1:]:
                ctx2 = domain_contexts[domain_id2]

                # Check for explicit relationships
                if domain_id2 in ctx1.related_domains:
                    insights.append(f"{ctx1.profile.name if ctx1.profile else domain_id1} relates to {ctx2.profile.name if ctx2.profile else domain_id2} (explicit relationship)")

                # Check for shared concepts
                shared_concepts = set(ctx1.relevant_concepts) & set(ctx2.relevant_concepts)
                if shared_concepts:
                    insights.append(f"Shared concepts between {domain_id1} and {domain_id2}: {', '.join(list(shared_concepts)[:3])}")

                # Check for shared tools
                shared_tools = set(ctx1.relevant_tools) & set(ctx2.relevant_tools)
                if shared_tools:
                    insights.append(f"Common tools between {domain_id1} and {domain_id2}: {', '.join(list(shared_tools)[:3])}")

        return insights

    def _extract_capabilities_from_domains(self, domain_contexts: Dict[str, DomainContext]) -> List[str]:
        """Extract required capabilities from domain profiles."""
        capabilities = set()

        for ctx in domain_contexts.values():
            if ctx.profile:
                # Methods imply capabilities
                capabilities.update(ctx.relevant_methods)
                # Tools imply capabilities
                capabilities.update([f"use_{tool.lower().replace(' ', '_')}" for tool in ctx.relevant_tools])
                # Standards imply compliance capabilities
                capabilities.update([f"comply_with_{std.lower().replace(' ', '_')}" for std in ctx.relevant_standards])

        return list(capabilities)[:20]

    def _extract_risk_indicators(self, domain_contexts: Dict[str, DomainContext], task_description: str) -> List[str]:
        """Extract risk indicators from domain knowledge."""
        risks = []
        task_lower = task_description.lower()

        risk_keywords = {
            "security": ["security", "vulnerability", "attack", "breach", "exploit", "penetration"],
            "compliance": ["compliance", "regulation", "gdpr", "hipaa", "pci", "audit"],
            "financial": ["payment", "transaction", "billing", "financial", "money", "currency"],
            "data_privacy": ["personal data", "pii", "privacy", "data protection", "consent"],
            "availability": ["uptime", "availability", "sla", "downtime", "outage"],
            "performance": ["performance", "latency", "throughput", "scalability", "load"],
            "legal": ["legal", "contract", "liability", "terms", "agreement"],
        }

        for risk_type, keywords in risk_keywords.items():
            if any(kw in task_lower for kw in keywords):
                risks.append(f"{risk_type}_risk")

        # Domain-specific risks
        for ctx in domain_contexts.values():
            if ctx.profile and ctx.profile.verification_status == "unverified":
                risks.append(f"unverified_domain_knowledge:{ctx.domain_id}")

            # Check for high-risk standards
            for std in ctx.relevant_standards:
                std_lower = std.lower()
                if any(kw in std_lower for kw in ["safety", "critical", "medical", "aviation", "nuclear"]):
                    risks.append(f"high_stakes_standard:{std}")

        return list(set(risks))

    def _recommend_tools(self, domain_contexts: Dict[str, DomainContext]) -> List[str]:
        """Recommend tools based on domain profiles."""
        tools = set()

        for ctx in domain_contexts.values():
            tools.update(ctx.relevant_tools)

        return list(tools)[:15]

    def _predict_deliverables(self, domain_contexts: Dict[str, DomainContext], task_description: str) -> List[str]:
        """Predict expected deliverables based on domain and task."""
        deliverables = set()
        task_lower = task_description.lower()

        # Task-type based deliverables
        if any(kw in task_lower for kw in ["research", "investigate", "analyze", "study"]):
            deliverables.add("research_report")
            deliverables.add("evidence_summary")
            deliverables.add("source_bibliography")

        if any(kw in task_lower for kw in ["compare", "evaluate", "benchmark", "assess"]):
            deliverables.add("comparison_matrix")
            deliverables.add("evaluation_report")

        if any(kw in task_lower for kw in ["implement", "build", "create", "develop", "code"]):
            deliverables.add("implementation_plan")
            deliverables.add("code_artifacts")
            deliverables.add("test_results")

        if any(kw in task_lower for kw in ["monitor", "track", "observe", "measure"]):
            deliverables.add("monitoring_dashboard")
            deliverables.add("metrics_report")

        # Domain-specific deliverables
        for ctx in domain_contexts.values():
            if ctx.profile:
                for method in ctx.relevant_methods:
                    if "report" in method.lower():
                        deliverables.add(f"{method}_report")
                    if "analysis" in method.lower():
                        deliverables.add(f"{method}_analysis")

        return list(deliverables)[:10]

    async def understand_task(self, task_description: str, context: Optional[Dict[str, Any]] = None) -> EnhancedUnderstanding:
        """
        Enhanced task understanding with domain intelligence.

        This is the main entry point - replaces CortexPlanner.understand_and_plan
        """
        # Get base understanding from Cortex
        base_understanding = await self.cortex_planner.understand_and_plan(
            instruction=task_description,
            target_url=context.get("target_url") if context else None
        )

        # Get domain contexts for identified domains (use target_entities as domains)
        domain_contexts = {}
        for domain_id in base_understanding.target_entities[:self.max_domains_per_task]:
            domain_contexts[domain_id] = self._build_domain_context(domain_id, task_description)

        # Find cross-domain insights
        cross_domain_insights = self._find_cross_domain_insights(domain_contexts)

        # Extract capabilities, risks, tools, deliverables
        required_capabilities = self._extract_capabilities_from_domains(domain_contexts)
        risk_indicators = self._extract_risk_indicators(domain_contexts, task_description)
        recommended_tools = self._recommend_tools(domain_contexts)
        expected_deliverables = self._predict_deliverables(domain_contexts, task_description)

        # Detect knowledge gaps
        knowledge_gaps = []
        if self.enable_auto_expansion:
            known_domains = [d for d, ctx in domain_contexts.items() if ctx.profile and ctx.profile.verification_status == "verified"]
            gaps = self.knowledge_expander.detect_gaps(
                {
                    "domains": base_understanding.target_entities,
                    "required_capabilities": required_capabilities,
                    "constraints": {
                        "domain_specific": {}
                    },
                },
                task_description,
                known_domains
            )
            knowledge_gaps = gaps

        return EnhancedUnderstanding(
            original=base_understanding,
            domain_contexts=domain_contexts,
            cross_domain_insights=cross_domain_insights,
            required_capabilities=required_capabilities,
            risk_indicators=risk_indicators,
            recommended_tools=recommended_tools,
            expected_deliverables=expected_deliverables,
            knowledge_gaps=knowledge_gaps
        )

    async def expand_knowledge(self, understanding: EnhancedUnderstanding, task_goal: str) -> List[Any]:
        """
        Expand knowledge for detected gaps.

        Returns list of ExpansionResults.
        """
        if not self.enable_auto_expansion or not understanding.knowledge_gaps:
            return []

        known_domains = [d for d, ctx in understanding.domain_contexts.items()
                         if ctx.profile and ctx.profile.verification_status == "verified"]

        results = await self.knowledge_expander.expand_for_task(
            {
                "domains": understanding.original.target_entities,
                "required_capabilities": understanding.required_capabilities,
                "constraints": {
                    "domain_specific": {}
                },
            },
            task_goal,
            known_domains
        )

        # Update domain contexts with new knowledge
        for result in results:
            if result.profile_created or result.profile_updated:
                profile = self.registry.get_profile(result.gap.domain_id)
                if profile:
                    understanding.domain_contexts[result.gap.domain_id] = self._build_domain_context(
                        result.gap.domain_id, task_goal
                    )

        return results

    async def plan_with_domains(
        self,
        task_description: str,
        context: Optional[Dict[str, Any]] = None,
        auto_expand: bool = True
    ) -> Any:
        """
        Full planning pipeline with domain intelligence.

        1. Understand task with domain context
        2. Expand knowledge for gaps
        3. Generate plan with domain-informed capabilities, risks, tools
        """
        # Step 1: Enhanced understanding
        understanding = await self.understand_task(task_description, context)

        # Step 2: Expand knowledge if needed
        if auto_expand and understanding.knowledge_gaps:
            await self.expand_knowledge(understanding, task_description)

        # Step 3: Create enhanced plan using Cortex
        # Convert enhanced understanding to format Cortex expects
        enhanced_context = context or {}
        enhanced_context.update({
            "domain_contexts": {d: ctx.__dict__ for d, ctx in understanding.domain_contexts.items()},
            "cross_domain_insights": understanding.cross_domain_insights,
            "required_capabilities": understanding.required_capabilities,
            "risk_indicators": understanding.risk_indicators,
            "recommended_tools": understanding.recommended_tools,
            "expected_deliverables": understanding.expected_deliverables,
        })

        plan = await self.cortex_planner.create_plan(task_description, enhanced_context)

        # Augment plan with domain intelligence
        if hasattr(plan, 'metadata'):
            plan.metadata['domain_intelligence'] = {
                'domains_analyzed': list(understanding.domain_contexts.keys()),
                'cross_domain_insights': understanding.cross_domain_insights,
                'knowledge_gaps_resolved': len([g for g in understanding.knowledge_gaps if g.domain_id in understanding.domain_contexts]),
                'recommended_tools': understanding.recommended_tools,
                'risk_indicators': understanding.risk_indicators,
                'expected_deliverables': understanding.expected_deliverables,
            }

        return plan

    def get_domain_summary(self, domain_id: str) -> Dict[str, Any]:
        """Get summary of domain knowledge for UI display."""
        profile = self.registry.get_profile(domain_id)
        domain = get_domain_by_id(domain_id)

        if not domain:
            return {"error": f"Unknown domain: {domain_id}"}

        if not profile:
            return {
                "domain_id": domain_id,
                "name": domain.name,
                "category": domain.category,
                "description": domain.description,
                "has_profile": False,
                "keywords": list(domain.keywords),
            }

        return {
            "domain_id": domain_id,
            "name": domain.name,
            "category": domain.category,
            "description": domain.description,
            "has_profile": True,
            "verification_status": profile.verification_status,
            "confidence": profile.confidence,
            "concepts_count": len(profile.concepts),
            "terminology_count": len(profile.terminology),
            "tools_count": len(profile.tools),
            "standards_count": len(profile.standards),
            "authoritative_sources_count": len(profile.authoritative_sources),
            "related_domains": list(profile.related_domains),
            "top_concepts": list(profile.concepts)[:5],
            "top_tools": list(profile.tools)[:5],
        }

    def search_relevant_domains(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        """Search for domains relevant to a query."""
        # Search taxonomy
        taxonomy_results = search_domains(query, limit=limit * 2)

        # Search profiles
        profile_results = search_profiles(query, limit=limit * 2)

        # Combine and deduplicate
        seen = set()
        combined = []

        for domain in taxonomy_results:
            if domain.id not in seen:
                seen.add(domain.id)
                profile = self.registry.get_profile(domain.id)
                combined.append({
                    "domain_id": domain.id,
                    "name": domain.name,
                    "category": domain.category,
                    "description": domain.description,
                    "has_profile": profile is not None,
                    "verification_status": profile.verification_status if profile else "none",
                    "match_score": "high" if query.lower() in domain.name.lower() else "medium"
                })

        for profile in profile_results:
            if profile.domain_id not in seen:
                seen.add(profile.domain_id)
                domain = get_domain_by_id(profile.domain_id)
                combined.append({
                    "domain_id": profile.domain_id,
                    "name": profile.name,
                    "category": domain.category if domain else profile.category,
                    "description": domain.description if domain else "",
                    "has_profile": True,
                    "verification_status": profile.verification_status,
                    "match_score": "high"
                })

        return combined[:limit]


# Global instance
_global_domain_cortex: Optional[DomainAwareCortex] = None


def get_domain_aware_cortex(
    cortex_planner=None,
    registry=None,
    knowledge_expander=None,
    enable_auto_expansion: bool = True
) -> DomainAwareCortex:
    """Get or create the global DomainAwareCortex instance."""
    global _global_domain_cortex
    if _global_domain_cortex is None:
        _global_domain_cortex = DomainAwareCortex(
            cortex_planner=cortex_planner,
            registry=registry,
            knowledge_expander=knowledge_expander,
            enable_auto_expansion=enable_auto_expansion
        )
    return _global_domain_cortex


def set_domain_aware_cortex(cortex: DomainAwareCortex):
    """Set the global DomainAwareCortex instance."""
    global _global_domain_cortex
    _global_domain_cortex = cortex