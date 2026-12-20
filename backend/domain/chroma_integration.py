"""
ChromaDB Integration for Domain Profiles
Provides semantic search and embedding management for domain intelligence
"""

from typing import Optional, List, Dict, Any, Tuple
import logging

logger = logging.getLogger(__name__)


class DomainChromaMemory:
    """
    ChromaDB-backed semantic memory for domain profiles.

    Handles:
    - Embedding generation (via external provider)
    - Vector storage and retrieval
    - Semantic search with filtering
    - Collection management
    """

    def __init__(
        self,
        client=None,
        collection_name: str = "domain_profiles",
        embedding_provider=None,
        persist_directory: Optional[str] = None
    ):
        self._client = client
        self._collection_name = collection_name
        self._embedding_provider = embedding_provider
        self._persist_directory = persist_directory
        self._collection = None
        self._initialized = False

    def initialize(self) -> bool:
        """Initialize ChromaDB connection and collection."""
        if self._initialized:
            return True

        try:
            if self._client is None:
                import chromadb
                if self._persist_directory:
                    self._client = chromadb.PersistentClient(path=self._persist_directory)
                else:
                    self._client = chromadb.Client()

            self._collection = self._client.get_or_create_collection(
                name=self._collection_name,
                metadata={"description": "Domain profiles for semantic retrieval"}
            )
            self._initialized = True
            logger.info(f"ChromaDB initialized with collection: {self._collection_name}")
            return True
        except ImportError:
            logger.warning("chromadb not installed - semantic search disabled")
            return False
        except Exception as e:
            logger.error(f"ChromaDB initialization failed: {e}")
            return False

    def _ensure_initialized(self):
        """Ensure ChromaDB is initialized."""
        if not self._initialized:
            self.initialize()

    def add_profile(
        self,
        domain_id: str,
        category: str,
        name: str,
        text: str,
        embeddings: Optional[List[float]] = None,
        metadata: Optional[Dict[str, Any]] = None
    ) -> bool:
        """Add or update a domain profile in ChromaDB."""
        self._ensure_initialized()
        if not self._collection:
            return False

        try:
            # Generate embeddings if not provided
            if embeddings is None and self._embedding_provider:
                embeddings = self._embedding_provider.embed(text)

            if embeddings is None:
                logger.warning(f"No embeddings available for {domain_id}")
                return False

            meta = metadata or {}
            meta.update({
                "domain_id": domain_id,
                "category": category,
                "name": name,
            })

            self._collection.upsert(
                ids=[domain_id],
                embeddings=[embeddings],
                metadatas=[meta],
                documents=[text]
            )
            return True
        except Exception as e:
            logger.error(f"Failed to add profile {domain_id}: {e}")
            return False

    def search(
        self,
        query: str,
        limit: int = 10,
        category: Optional[str] = None,
        min_similarity: float = 0.0
    ) -> List[Dict[str, Any]]:
        """
        Semantic search for domain profiles.

        Returns list of dicts with: domain_id, category, name, text, similarity, metadata
        """
        self._ensure_initialized()
        if not self._collection:
            return []

        try:
            where = {"category": category} if category else None

            results = self._collection.query(
                query_texts=[query],
                n_results=limit,
                where=where
            )

            # Format results
            formatted = []
            ids = results.get("ids", [[]])[0]
            documents = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]

            for i, doc_id in enumerate(ids):
                similarity = 1.0 - distances[i] if distances else 0.0
                if similarity >= min_similarity:
                    formatted.append({
                        "domain_id": doc_id,
                        "category": metadatas[i].get("category", ""),
                        "name": metadatas[i].get("name", ""),
                        "text": documents[i],
                        "similarity": similarity,
                        "metadata": metadatas[i],
                    })

            return formatted
        except Exception as e:
            logger.error(f"ChromaDB search failed: {e}")
            return []

    def search_by_embedding(
        self,
        embeddings: List[float],
        limit: int = 10,
        category: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Search using pre-computed embeddings."""
        self._ensure_initialized()
        if not self._collection:
            return []

        try:
            where = {"category": category} if category else None

            results = self._collection.query(
                query_embeddings=[embeddings],
                n_results=limit,
                where=where
            )

            formatted = []
            ids = results.get("ids", [[]])[0]
            documents = results.get("documents", [[]])[0]
            metadatas = results.get("metadatas", [[]])[0]
            distances = results.get("distances", [[]])[0]

            for i, doc_id in enumerate(ids):
                similarity = 1.0 - distances[i] if distances else 0.0
                formatted.append({
                    "domain_id": doc_id,
                    "category": metadatas[i].get("category", ""),
                    "name": metadatas[i].get("name", ""),
                    "text": documents[i],
                    "similarity": similarity,
                    "metadata": metadatas[i],
                })

            return formatted
        except Exception as e:
            logger.error(f"ChromaDB embedding search failed: {e}")
            return []

    def get_profile(self, domain_id: str) -> Optional[Dict[str, Any]]:
        """Get a specific profile by ID."""
        self._ensure_initialized()
        if not self._collection:
            return None

        try:
            results = self._collection.get(ids=[domain_id])
            if results and results.get("ids") and results["ids"][0]:
                return {
                    "domain_id": results["ids"][0],
                    "text": results["documents"][0] if results.get("documents") else "",
                    "metadata": results["metadatas"][0] if results.get("metadatas") else {},
                    "embeddings": results["embeddings"][0] if results.get("embeddings") else None,
                }
        except Exception as e:
            logger.error(f"Failed to get profile {domain_id}: {e}")
        return None

    def delete_profile(self, domain_id: str) -> bool:
        """Delete a profile from ChromaDB."""
        self._ensure_initialized()
        if not self._collection:
            return False

        try:
            self._collection.delete(ids=[domain_id])
            return True
        except Exception as e:
            logger.error(f"Failed to delete profile {domain_id}: {e}")
            return False

    def list_profiles(self, category: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        """List profiles, optionally filtered by category."""
        self._ensure_initialized()
        if not self._collection:
            return []

        try:
            where = {"category": category} if category else None
            results = self._collection.get(
                where=where,
                limit=limit
            )

            formatted = []
            ids = results.get("ids", [])
            documents = results.get("documents", [])
            metadatas = results.get("metadatas", [])

            for i, doc_id in enumerate(ids):
                formatted.append({
                    "domain_id": doc_id,
                    "category": metadatas[i].get("category", "") if metadatas else "",
                    "name": metadatas[i].get("name", "") if metadatas else "",
                    "text": documents[i] if documents else "",
                    "metadata": metadatas[i] if metadatas else {},
                })

            return formatted
        except Exception as e:
            logger.error(f"Failed to list profiles: {e}")
            return []

    def get_collection_stats(self) -> Dict[str, Any]:
        """Get collection statistics."""
        self._ensure_initialized()
        if not self._collection:
            return {"initialized": False, "count": 0}

        try:
            count = self._collection.count()
            return {
                "initialized": True,
                "collection_name": self._collection_name,
                "count": count,
            }
        except Exception as e:
            logger.error(f"Failed to get stats: {e}")
            return {"initialized": True, "error": str(e)}

    def reset_collection(self) -> bool:
        """Reset (delete and recreate) the collection."""
        self._ensure_initialized()
        if not self._client:
            return False

        try:
            self._client.delete_collection(name=self._collection_name)
            self._collection = self._client.get_or_create_collection(
                name=self._collection_name,
                metadata={"description": "Domain profiles for semantic retrieval"}
            )
            return True
        except Exception as e:
            logger.error(f"Failed to reset collection: {e}")
            return False


class EmbeddingProvider:
    """
    Abstract base for embedding providers.
    Implement embed() method for your provider (Ollama, OpenAI, etc.)
    """

    def embed(self, text: str) -> List[float]:
        """Generate embeddings for text. Override in subclass."""
        raise NotImplementedError

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Generate embeddings for multiple texts. Override for batch support."""
        return [self.embed(text) for text in texts]


class OllamaEmbeddingProvider(EmbeddingProvider):
    """Embedding provider using Ollama (e.g., nomic-embed-text)."""

    def __init__(self, model: str = "nomic-embed-text", base_url: str = "http://localhost:11434"):
        self.model = model
        self.base_url = base_url
        self._session = None

    def _get_session(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def embed(self, text: str) -> List[float]:
        """Generate embedding via Ollama API."""
        try:
            session = self._get_session()
            response = session.post(
                f"{self.base_url}/api/embeddings",
                json={"model": self.model, "prompt": text},
                timeout=30
            )
            response.raise_for_status()
            data = response.json()
            return data.get("embedding", [])
        except Exception as e:
            logger.error(f"Ollama embedding failed: {e}")
            return []

    def embed_batch(self, texts: List[str]) -> List[List[float]]:
        """Batch embed via Ollama (sequential for now)."""
        return [self.embed(text) for text in texts]


# Global instance
_global_chroma_memory: Optional[DomainChromaMemory] = None


def get_domain_chroma_memory(
    client=None,
    collection_name: str = "domain_profiles",
    embedding_provider=None,
    persist_directory: Optional[str] = None
) -> DomainChromaMemory:
    """Get or create the global DomainChromaMemory instance."""
    global _global_chroma_memory
    if _global_chroma_memory is None:
        _global_chroma_memory = DomainChromaMemory(
            client=client,
            collection_name=collection_name,
            embedding_provider=embedding_provider,
            persist_directory=persist_directory
        )
    return _global_chroma_memory


def set_domain_chroma_memory(memory: DomainChromaMemory):
    """Set the global DomainChromaMemory instance."""
    global _global_chroma_memory
    _global_chroma_memory = memory