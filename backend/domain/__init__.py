"""
Domain Intelligence System for Bennie 2.0
Provides 150+ domain taxonomy, domain profiles with selectors/heuristics,
ChromaDB integration for semantic memory, and Cortex integration for domain-aware planning.
"""

from backend.domain.taxonomy import DOMAIN_TAXONOMY, get_domain_by_id, get_domains_by_category, get_all_categories, get_category_metadata, search_domains, get_domain_count, get_category_count
from backend.domain.profiles import DomainProfile, DomainProfileRegistry, get_profile, register_profile, search_profiles, get_registry, set_registry
from backend.domain.chroma_integration import DomainChromaMemory, get_domain_chroma_memory, set_domain_chroma_memory, OllamaEmbeddingProvider

__all__ = [
    "DOMAIN_TAXONOMY",
    "get_domain_by_id",
    "get_domains_by_category",
    "get_all_categories",
    "get_category_metadata",
    "search_domains",
    "get_domain_count",
    "get_category_count",
    "DomainProfile",
    "DomainProfileRegistry",
    "get_profile",
    "register_profile",
    "search_profiles",
    "get_registry",
    "set_registry",
    "DomainChromaMemory",
    "get_domain_chroma_memory",
    "set_domain_chroma_memory",
    "OllamaEmbeddingProvider",
]