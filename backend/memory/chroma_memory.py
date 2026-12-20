import hashlib
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import chromadb
from chromadb.config import Settings

from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer
from backend.memory.embeddings import BaseEmbeddingProvider, OllamaEmbeddingProvider
from backend.memory.sanitizer import MemorySanitizer

logger = logging.getLogger("bennie.memory.chroma")

DEFAULT_CHROMA_DIR = Path("data/chromadb")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class LocalDeterministicEmbeddingProvider(BaseEmbeddingProvider):
    """
    Fast, lightweight, deterministic local embedding generator for M1 Mac.
    Produces 768-dimensional normalized vectors when Ollama or external models are offline.
    """

    def __init__(self, dim: int = 768):
        self.dim = dim

    async def get_embedding(self, text: str) -> List[float]:
        tokens = re.findall(r"\w+", text.lower())
        vec = [0.0] * self.dim
        if not tokens:
            return vec

        for idx, tok in enumerate(tokens):
            h = int(hashlib.sha256(tok.encode("utf-8")).hexdigest(), 16)
            pos = h % self.dim
            weight = 1.0 / (1.0 + math.log(1 + idx))
            vec[pos] += weight

        # L2 normalize
        norm = math.sqrt(sum(x * x for x in vec))
        if norm > 0:
            vec = [x / norm for x in vec]
        return vec


class ChromaSemanticMemory:
    """
    Persistent Semantic Memory engine backed by ChromaDB.
    Enforces secret sanitization, provenance tracking, importance scoring,
    freshness decay, duplicate detection, and user-scoped deletion propagation.

    Resource-aware features:
    - Size cap with max_vectors and max_chromadb_mb
    - Compaction job for cleanup
    - Importance threshold for filtering
    - LRU eviction integration
    """

    def __init__(
        self,
        persist_directory: Optional[Path] = None,
        embedding_provider: Optional[BaseEmbeddingProvider] = None,
        max_vectors: Optional[int] = None,
        max_chromadb_mb: Optional[int] = None,
        importance_threshold: Optional[float] = None,
    ):
        self.persist_directory = persist_directory or DEFAULT_CHROMA_DIR
        self.persist_directory.mkdir(parents=True, exist_ok=True)

        self.client = chromadb.PersistentClient(
            path=str(self.persist_directory),
            settings=Settings(anonymized_telemetry=False, is_persistent=True),
        )
        self.collection = self.client.get_or_create_collection(
            name="bennie_semantic_memory",
            metadata={"description": "Bennie 2.0 Semantic Long-Term Memory"},
        )

        self.primary_embedder = embedding_provider or OllamaEmbeddingProvider(model_name="nomic-embed-text")
        self.fallback_embedder = LocalDeterministicEmbeddingProvider(dim=768)

        # Resource-aware configuration
        self.max_vectors = max_vectors or getattr(settings, "resource_max_vectors", 100000)
        self.max_chromadb_mb = max_chromadb_mb or getattr(settings, "resource_max_chromadb_mb", 1000)
        self.importance_threshold = importance_threshold or 0.3
        self.resource_enforcer = get_resource_enforcer()

    async def _embed(self, text: str) -> List[float]:
        try:
            emb = await self.primary_embedder.get_embedding(text)
            if emb and any(v != 0.0 for v in emb):
                return emb
        except Exception as exc:
            logger.debug(f"Primary embedding failed ({exc}). Using deterministic fallback.")
        return await self.fallback_embedder.get_embedding(text)

    async def add_memory(
        self,
        memory_id: str,
        content: str,
        category: str = "general_knowledge",
        source_task_id: Optional[str] = None,
        domain: Optional[str] = None,
        provenance_type: str = "inferred",
        importance_score: float = 0.5,
        freshness_ttl_hours: Optional[int] = 72,
        metadata: Optional[Dict[str, Any]] = None,
        user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Sanitizes and indexes memory in ChromaDB with metadata filtering attributes.
        Detects near-duplicates and consolidates them.
        """
        # 1. Secret and credential scrubbing
        is_sensitive, findings = MemorySanitizer.inspect_sensitive_data(content)
        sanitized_content = MemorySanitizer.redact(content) if is_sensitive else content

        # 2. Embedding calculation
        embedding = await self._embed(sanitized_content)

        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(hours=freshness_ttl_hours)).isoformat() if freshness_ttl_hours else None

        meta = metadata or {}
        assigned_user = user_id or meta.get("user_id", "local_user")
        meta.update({
            "user_id": assigned_user,
            "category": category,
            "source_task_id": source_task_id or "",
            "domain": domain or "",
            "provenance_type": provenance_type,
            "importance_score": float(importance_score),
            "created_at": _utc_now_iso(),
            "expires_at": expires_at or "",
            "access_count": 0,
            "last_accessed_at": _utc_now_iso(),
            "is_redacted": is_sensitive,
        })

        # 3. Duplicate detection check via vector distance within the same user scope
        if self.collection.count() > 0:
            existing = self.collection.query(
                query_embeddings=[embedding],
                n_results=1,
                where={"user_id": assigned_user},
            )
            if existing and existing["distances"] and existing["distances"][0]:
                dist = existing["distances"][0][0]
                # If distance < 0.05, it's a near-duplicate
                if dist < 0.05:
                    dup_id = existing["ids"][0][0]
                    logger.info(f"Consolidating duplicate memory '{memory_id}' into existing '{dup_id}' (distance {dist:.4f})")
                    return {
                        "id": dup_id,
                        "status": "CONSOLIDATED",
                        "distance": dist,
                        "content": sanitized_content,
                    }

        # 4. Check size limits before insertion
        await self._enforce_size_limits()

        # 5. Insert into ChromaDB collection
        # Flatten metadata for Chroma compatibility (strings, ints, floats, bools)
        flat_meta = {k: v for k, v in meta.items() if isinstance(v, (str, int, float, bool))}
        self.collection.upsert(
            ids=[memory_id],
            embeddings=[embedding],
            documents=[sanitized_content],
            metadatas=[flat_meta],
        )

        return {
            "id": memory_id,
            "status": "INSERTED",
            "content": sanitized_content,
            "category": category,
            "importance": importance_score,
            "expires_at": expires_at,
        }

    async def _enforce_size_limits(self) -> None:
        """Enforce vector count and disk size limits by evicting LRU/low-importance entries."""
        current_count = self.collection.count()

        # Check vector count limit
        if current_count >= self.max_vectors:
            await self._evict_lru_vectors(current_count - self.max_vectors + 100)

        # Check disk size limit
        disk_mb = await self._get_disk_size_mb()
        if disk_mb > self.max_chromadb_mb:
            # Evict proportionally more to get under limit
            excess_ratio = disk_mb / self.max_chromadb_mb
            evict_count = int(current_count * (excess_ratio - 1.0) * 1.5) + 100
            await self._evict_lru_vectors(evict_count)

    async def _get_disk_size_mb(self) -> float:
        """Get current ChromaDB disk size in MB."""
        try:
            disk_bytes = sum(f.stat().st_size for f in self.persist_directory.glob("**/*") if f.is_file())
            return round(disk_bytes / (1024 * 1024), 2)
        except Exception:
            return 0.0

    async def _evict_lru_vectors(self, count: int) -> int:
        """
        Evict least recently used / lowest importance vectors.
        Uses access_count, last_accessed_at, and importance_score for scoring.
        """
        if count <= 0:
            return 0

        try:
            # Get all vectors with metadata
            all_data = self.collection.get(include=["metadatas"])
            if not all_data or not all_data.get("ids"):
                return 0

            ids = all_data["ids"]
            metas = all_data.get("metadatas", [])

            if len(ids) != len(metas):
                return 0

            # Score each vector: lower score = more evictable
            # Score = importance * 0.5 + recency * 0.3 + access_frequency * 0.2
            now = datetime.now(timezone.utc)
            scored = []

            for idx, (mid, meta) in enumerate(zip(ids, metas)):
                importance = float(meta.get("importance_score", 0.5))
                access_count = int(meta.get("access_count", 0))
                last_accessed = meta.get("last_accessed_at", "")

                recency_weight = 1.0
                if last_accessed:
                    try:
                        la_dt = datetime.fromisoformat(last_accessed)
                        hours_old = max(0.0, (now - la_dt).total_seconds() / 3600.0)
                        recency_weight = math.exp(-0.01 * hours_old)
                    except ValueError:
                        pass

                # Normalize access_count (assuming max ~100)
                access_weight = min(1.0, access_count / 100.0)

                # Lower score = more evictable
                score = (importance * 0.5) + (recency_weight * 0.3) + (access_weight * 0.2)
                scored.append((score, mid))

            # Sort by score ascending (lowest first = most evictable)
            scored.sort(key=lambda x: x[0])

            # Evict the lowest scoring vectors
            to_evict = [mid for _, mid in scored[:count]]
            if to_evict:
                self.collection.delete(ids=to_evict)
                logger.info(f"Evicted {len(to_evict)} LRU/low-importance vectors from ChromaDB")
                return len(to_evict)

            return 0
        except Exception as e:
            logger.warning(f"Failed to evict LRU vectors: {e}")
            return 0

    async def compact(self, min_importance: Optional[float] = None) -> Dict[str, Any]:
        """
        Compaction job: remove expired memories and those below importance threshold.

        Args:
            min_importance: Minimum importance score to keep (default: self.importance_threshold)

        Returns:
            Dict with stats about compaction
        """
        threshold = min_importance if min_importance is not None else self.importance_threshold
        now = datetime.now(timezone.utc)

        try:
            all_data = self.collection.get(include=["metadatas", "documents"])
            if not all_data or not all_data.get("ids"):
                return {"removed_expired": 0, "removed_low_importance": 0, "total_removed": 0}

            ids = all_data["ids"]
            metas = all_data.get("metadatas", [])
            docs = all_data.get("documents", [])

            expired_ids = []
            low_importance_ids = []

            for mid, meta, doc in zip(ids, metas, docs):
                # Check expiration
                expires_at_str = meta.get("expires_at", "")
                if expires_at_str:
                    try:
                        exp_dt = datetime.fromisoformat(expires_at_str)
                        if exp_dt < now:
                            expired_ids.append(mid)
                            continue
                    except ValueError:
                        pass

                # Check importance threshold
                importance = float(meta.get("importance_score", 0.5))
                if importance < threshold:
                    low_importance_ids.append(mid)

            # Delete expired
            if expired_ids:
                self.collection.delete(ids=expired_ids)

            # Delete low importance
            if low_importance_ids:
                self.collection.delete(ids=low_importance_ids)

            total_removed = len(expired_ids) + len(low_importance_ids)
            logger.info(f"ChromaDB compaction: removed {len(expired_ids)} expired, {len(low_importance_ids)} low-importance vectors")

            return {
                "removed_expired": len(expired_ids),
                "removed_low_importance": len(low_importance_ids),
                "total_removed": total_removed,
                "remaining_vectors": self.collection.count(),
                "disk_size_mb": await self._get_disk_size_mb(),
            }
        except Exception as e:
            logger.warning(f"ChromaDB compaction failed: {e}")
            return {"error": str(e)}

    async def query_semantic(
        self,
        query_text: str,
        n_results: int = 5,
        category: Optional[str] = None,
        domain: Optional[str] = None,
        min_score: float = 0.1,
    ) -> List[Dict[str, Any]]:
        """
        Performs semantic similarity retrieval with metadata filtering,
        recency decay weighting, and expiration checks.

        Updates access tracking for LRU eviction.
        """
        if self.collection.count() == 0:
            return []

        query_embedding = await self._embed(query_text)

        # Build where filter
        where_filter = None
        if category and domain:
            where_filter = {"$and": [{"category": category}, {"domain": domain}]}
        elif category:
            where_filter = {"category": category}
        elif domain:
            where_filter = {"domain": domain}

        results = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=min(n_results * 2, self.collection.count()),
            where=where_filter,
        )

        retrieved: List[Dict[str, Any]] = []
        if not results or not results["ids"] or not results["ids"][0]:
            return []

        ids = results["ids"][0]
        docs = results["documents"][0] if results["documents"] else []
        metas = results["metadatas"][0] if results["metadatas"] else []
        distances = results["distances"][0] if results["distances"] else []

        now = datetime.now(timezone.utc)
        now_iso = _utc_now_iso()

        # Track accessed IDs for batch update
        accessed_ids = []

        for mid, doc, meta, dist in zip(ids, docs, metas, distances):
            # Check expiration
            expires_at_str = meta.get("expires_at", "")
            if expires_at_str:
                try:
                    exp_dt = datetime.fromisoformat(expires_at_str)
                    if exp_dt < now:
                        continue  # Expired
                except ValueError:
                    pass

            # Cosine similarity roughly: 1.0 - (dist / 2) for normalized vectors
            sim = max(0.0, 1.0 - (dist / 2.0))

            # Recency decay: lambda = 0.005 per hour
            recency_weight = 1.0
            created_at_str = meta.get("created_at", "")
            if created_at_str:
                try:
                    c_dt = datetime.fromisoformat(created_at_str)
                    hours_old = max(0.0, (now - c_dt).total_seconds() / 3600.0)
                    recency_weight = math.exp(-0.005 * hours_old)
                except ValueError:
                    pass

            importance = float(meta.get("importance_score", 0.5))
            final_score = (sim * 0.7 + importance * 0.15) * recency_weight

            if final_score >= min_score:
                retrieved.append({
                    "id": mid,
                    "content": doc,
                    "category": meta.get("category"),
                    "domain": meta.get("domain"),
                    "provenance_type": meta.get("provenance_type"),
                    "similarity_score": round(sim, 4),
                    "recency_weight": round(recency_weight, 4),
                    "importance_score": importance,
                    "final_score": round(final_score, 4),
                })
                accessed_ids.append(mid)

        # Sort by final score descending and slice
        retrieved.sort(key=lambda x: x["final_score"], reverse=True)
        final_results = retrieved[:n_results]

        # Update access tracking for retrieved memories
        if accessed_ids:
            await self._update_access_tracking(accessed_ids)

        return final_results

    async def _update_access_tracking(self, memory_ids: List[str]) -> None:
        """Update access_count and last_accessed_at for retrieved memories."""
        try:
            now_iso = _utc_now_iso()
            for mid in memory_ids:
                rec = self.collection.get(ids=[mid], include=["metadatas"])
                if rec and rec.get("metadatas") and rec["metadatas"]:
                    meta = rec["metadatas"][0]
                    access_count = int(meta.get("access_count", 0)) + 1
                    flat_meta = {k: v for k, v in meta.items() if isinstance(v, (str, int, float, bool))}
                    flat_meta["access_count"] = access_count
                    flat_meta["last_accessed_at"] = now_iso
                    self.collection.update(ids=[mid], metadatas=[flat_meta])
        except Exception as e:
            logger.debug(f"Failed to update access tracking: {e}")

    def delete_memory(self, memory_id: str, user_id: Optional[str] = None) -> bool:
        """Deletes a single memory record from ChromaDB, validating user ownership if provided."""
        try:
            if user_id:
                rec = self.collection.get(ids=[memory_id])
                if not rec or not rec.get("ids") or len(rec["ids"]) == 0:
                    return False
                metas = rec.get("metadatas", [])
                if metas and metas[0] and metas[0].get("user_id") not in [user_id, "local_user"]:
                    logger.warning(f"Unauthorized deletion attempt of memory '{memory_id}' by user '{user_id}'")
                    return False
            self.collection.delete(ids=[memory_id])
            return True
        except Exception as exc:
            logger.warning(f"Error deleting memory '{memory_id}' from ChromaDB: {exc}")
            return False

    def delete_user_memories(self, user_id: Optional[str] = "local_user", task_ids: Optional[List[str]] = None) -> int:
        """
        Deletes all memories for a specific user from ChromaDB without touching other users.
        Filters strictly by metadata user_id (defaults to 'local_user') and/or user's task_ids.
        """
        target_user = user_id or "local_user"
        if not target_user.strip():
            logger.warning("delete_user_memories called with empty user_id. Aborting.")
            return 0
        deleted_count = 0
        try:
            ids_to_del: Set[str] = set()

            # 1. Direct metadata match on user_id
            user_records = self.collection.get(where={"user_id": target_user})
            if user_records and user_records.get("ids"):
                ids_to_del.update(user_records["ids"])

            # 2. Associated task IDs
            if task_ids:
                for tid in task_ids:
                    t_recs = self.collection.get(where={"source_task_id": tid})
                    if t_recs and t_recs.get("ids"):
                        ids_to_del.update(t_recs["ids"])

            if ids_to_del:
                self.collection.delete(ids=list(ids_to_del))
                deleted_count = len(ids_to_del)
                logger.info(f"Deleted {deleted_count} vectors for user '{user_id}' from ChromaDB.")
            return deleted_count
        except Exception as exc:
            logger.warning(f"Error during ChromaDB user deletion for user '{user_id}': {exc}")
            return 0

    def get_stats(self) -> Dict[str, Any]:
        """Returns statistics on semantic memory collection and disk footprint."""
        count = self.collection.count()
        disk_bytes = sum(f.stat().st_size for f in self.persist_directory.glob("**/*") if f.is_file())
        return {
            "total_vectors": count,
            "persist_directory": str(self.persist_directory),
            "disk_size_kb": round(disk_bytes / 1024.0, 2),
        }
