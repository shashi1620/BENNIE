"""
Domain Profile System for Bennie 2.0
Structured domain profiles with concepts, terminology, tools, standards, and embeddings
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Any
from datetime import datetime
import json


@dataclass(frozen=True)
class DomainProfile:
    """
    Comprehensive profile for a domain containing structured knowledge.

    Fields:
    - concepts: Core concepts and mental models in this domain
    - terminology: Domain-specific vocabulary and definitions
    - principles: Fundamental principles and best practices
    - methods: Common methodologies and approaches
    - tools: Standard tools, frameworks, and platforms
    - standards: Industry standards, protocols, and specifications
    - related_domains: IDs of related domains (for cross-domain reasoning)
    - authoritative_sources: Trusted sources for this domain (URLs, publications)
    - embeddings: Vector embeddings for semantic search (populated by ChromaDB)
    - confidence: Confidence score for profile completeness (0.0-1.0)
    - verification_status: Status of profile verification
    - created_at: Timestamp when profile was created
    - updated_at: Timestamp when profile was last updated
    """
    domain_id: str
    category: str
    name: str
    concepts: tuple = ()
    terminology: tuple = ()
    principles: tuple = ()
    methods: tuple = ()
    tools: tuple = ()
    standards: tuple = ()
    related_domains: tuple = ()
    authoritative_sources: tuple = ()
    embeddings: Optional[List[float]] = None
    confidence: float = 0.0
    verification_status: str = "unverified"  # unverified, partial, verified
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    updated_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())

    def to_dict(self) -> Dict[str, Any]:
        """Convert to dictionary for serialization."""
        return {
            "domain_id": self.domain_id,
            "category": self.category,
            "name": self.name,
            "concepts": list(self.concepts),
            "terminology": list(self.terminology),
            "principles": list(self.principles),
            "methods": list(self.methods),
            "tools": list(self.tools),
            "standards": list(self.standards),
            "related_domains": list(self.related_domains),
            "authoritative_sources": list(self.authoritative_sources),
            "embeddings": self.embeddings,
            "confidence": self.confidence,
            "verification_status": self.verification_status,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "DomainProfile":
        """Create DomainProfile from dictionary."""
        return cls(
            domain_id=data["domain_id"],
            category=data["category"],
            name=data["name"],
            concepts=tuple(data.get("concepts", [])),
            terminology=tuple(data.get("terminology", [])),
            principles=tuple(data.get("principles", [])),
            methods=tuple(data.get("methods", [])),
            tools=tuple(data.get("tools", [])),
            standards=tuple(data.get("standards", [])),
            related_domains=tuple(data.get("related_domains", [])),
            authoritative_sources=tuple(data.get("authoritative_sources", [])),
            embeddings=data.get("embeddings"),
            confidence=data.get("confidence", 0.0),
            verification_status=data.get("verification_status", "unverified"),
            created_at=data.get("created_at", datetime.utcnow().isoformat()),
            updated_at=data.get("updated_at", datetime.utcnow().isoformat()),
        )

    def get_text_for_embedding(self) -> str:
        """Get combined text representation for embedding generation."""
        parts = [
            f"Domain: {self.name}",
            f"Category: {self.category}",
            f"Concepts: {', '.join(self.concepts)}",
            f"Terminology: {', '.join(self.terminology)}",
            f"Principles: {', '.join(self.principles)}",
            f"Methods: {', '.join(self.methods)}",
            f"Tools: {', '.join(self.tools)}",
            f"Standards: {', '.join(self.standards)}",
            f"Related domains: {', '.join(self.related_domains)}",
            f"Sources: {', '.join(self.authoritative_sources)}",
        ]
        return " | ".join(parts)

    def calculate_completeness(self) -> float:
        """Calculate profile completeness score based on populated fields."""
        fields = [
            self.concepts, self.terminology, self.principles,
            self.methods, self.tools, self.standards,
            self.related_domains, self.authoritative_sources
        ]
        populated = sum(1 for f in fields if len(f) > 0)
        return populated / len(fields)


class DomainProfileRegistry:
    """
    Registry for managing domain profiles with ChromaDB integration.

    Provides:
    - In-memory profile storage with persistence
    - Semantic search via ChromaDB embeddings
    - Profile registration, retrieval, and listing
    - Automatic embedding generation and storage
    """

    def __init__(self, chroma_client=None, collection_name: str = "domain_profiles"):
        self._profiles: Dict[str, DomainProfile] = {}
        self._chroma_client = chroma_client
        self._collection_name = collection_name
        self._collection = None
        self._initialized = False

    def _ensure_chroma(self):
        """Lazy initialize ChromaDB connection."""
        if self._initialized or self._chroma_client is None:
            return
        try:
            self._collection = self._chroma_client.get_or_create_collection(
                name=self._collection_name,
                metadata={"description": "Domain profiles for semantic retrieval"}
            )
            self._initialized = True
        except Exception as e:
            # ChromaDB not available - continue with in-memory only
            self._chroma_client = None
            self._initialized = True

    def register_profile(self, profile: DomainProfile) -> bool:
        """
        Register a domain profile.

        Args:
            profile: DomainProfile to register

        Returns:
            True if registered successfully
        """
        # Validate profile
        if not profile.domain_id or not profile.name:
            return False

        # Update timestamp - create new profile with updated timestamp
        data = profile.to_dict()
        data["updated_at"] = datetime.utcnow().isoformat()
        profile = DomainProfile(**data)

        # Store in memory
        self._profiles[profile.domain_id] = profile

        # Store in ChromaDB if available
        self._ensure_chroma()
        if self._collection and profile.embeddings:
            try:
                self._collection.upsert(
                    ids=[profile.domain_id],
                    embeddings=[profile.embeddings],
                    metadatas=[{
                        "domain_id": profile.domain_id,
                        "category": profile.category,
                        "name": profile.name,
                        "confidence": profile.confidence,
                        "verification_status": profile.verification_status,
                        "updated_at": profile.updated_at,
                    }],
                    documents=[profile.get_text_for_embedding()]
                )
            except Exception:
                pass  # ChromaDB error - continue with in-memory

        return True

    def get_profile(self, domain_id: str) -> Optional[DomainProfile]:
        """Get a profile by domain ID."""
        return self._profiles.get(domain_id)

    def get_profile_by_name(self, name: str) -> Optional[DomainProfile]:
        """Get a profile by domain name (case-insensitive)."""
        name_lower = name.lower()
        for profile in self._profiles.values():
            if profile.name.lower() == name_lower:
                return profile
        return None

    def list_profiles(self, category: Optional[str] = None) -> List[DomainProfile]:
        """List all profiles, optionally filtered by category."""
        if category:
            return [p for p in self._profiles.values() if p.category == category]
        return list(self._profiles.values())

    def search_profiles(self, query: str, limit: int = 10, category: Optional[str] = None) -> List[DomainProfile]:
        """
        Search profiles semantically using ChromaDB.

        Falls back to keyword search if ChromaDB unavailable.
        """
        self._ensure_chroma()

        # Try ChromaDB semantic search first
        if self._collection:
            try:
                results = self._collection.query(
                    query_texts=[query],
                    n_results=limit,
                    where={"category": category} if category else None
                )
                domain_ids = results.get("ids", [[]])[0]
                return [self._profiles[did] for did in domain_ids if did in self._profiles]
            except Exception:
                pass  # Fall back to keyword search

        # Fallback: keyword search on profile text
        query_lower = query.lower()
        results = []
        for profile in self._profiles.values():
            if category and profile.category != category:
                continue
            text = profile.get_text_for_embedding().lower()
            if query_lower in text:
                results.append(profile)
        return results[:limit]

    def update_profile_embeddings(self, domain_id: str, embeddings: List[float]) -> bool:
        """Update embeddings for a profile."""
        profile = self._profiles.get(domain_id)
        if not profile:
            return False

        data = profile.to_dict()
        data["embeddings"] = embeddings
        data["updated_at"] = datetime.utcnow().isoformat()
        profile = DomainProfile(**data)
        self._profiles[domain_id] = profile

        # Update ChromaDB
        self._ensure_chroma()
        if self._collection:
            try:
                self._collection.upsert(
                    ids=[domain_id],
                    embeddings=[embeddings],
                    metadatas=[{
                        "domain_id": profile.domain_id,
                        "category": profile.category,
                        "name": profile.name,
                        "confidence": profile.confidence,
                        "verification_status": profile.verification_status,
                        "updated_at": profile.updated_at,
                    }],
                    documents=[profile.get_text_for_embedding()]
                )
            except Exception:
                pass
        return True

    def delete_profile(self, domain_id: str) -> bool:
        """Delete a profile."""
        if domain_id not in self._profiles:
            return False

        del self._profiles[domain_id]

        # Delete from ChromaDB
        self._ensure_chroma()
        if self._collection:
            try:
                self._collection.delete(ids=[domain_id])
            except Exception:
                pass
        return True

    def get_stats(self) -> Dict[str, Any]:
        """Get registry statistics."""
        categories = set(p.category for p in self._profiles.values())
        verified = sum(1 for p in self._profiles.values() if p.verification_status == "verified")
        partial = sum(1 for p in self._profiles.values() if p.verification_status == "partial")

        return {
            "total_profiles": len(self._profiles),
            "categories": len(categories),
            "verified": verified,
            "partial": partial,
            "unverified": len(self._profiles) - verified - partial,
            "chromadb_enabled": self._collection is not None,
        }

    def export_profiles(self) -> List[Dict[str, Any]]:
        """Export all profiles as dictionaries."""
        return [p.to_dict() for p in self._profiles.values()]

    def import_profiles(self, profiles_data: List[Dict[str, Any]]) -> int:
        """Import profiles from list of dictionaries."""
        count = 0
        for data in profiles_data:
            profile = DomainProfile.from_dict(data)
            if self.register_profile(profile):
                count += 1
        return count


# Global registry instance
_global_registry: Optional[DomainProfileRegistry] = None


def get_registry() -> DomainProfileRegistry:
    """Get the global DomainProfileRegistry instance."""
    global _global_registry
    if _global_registry is None:
        _global_registry = DomainProfileRegistry()
    return _global_registry


def set_registry(registry: DomainProfileRegistry):
    """Set the global registry instance."""
    global _global_registry
    _global_registry = registry


def register_profile(profile: DomainProfile) -> bool:
    """Register a profile using the global registry."""
    return get_registry().register_profile(profile)


def get_profile(domain_id: str) -> Optional[DomainProfile]:
    """Get a profile using the global registry."""
    return get_registry().get_profile(domain_id)


def search_profiles(query: str, limit: int = 10, category: Optional[str] = None) -> List[DomainProfile]:
    """Search profiles using the global registry."""
    return get_registry().search_profiles(query, limit, category)