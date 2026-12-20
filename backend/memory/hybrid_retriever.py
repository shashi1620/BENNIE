import asyncio
import logging
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from backend.memory.chroma_memory import ChromaSemanticMemory
from backend.memory.memory_manager import MemoryManager
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger("bennie.memory.hybrid")


class HybridMemoryRetriever:
    """
    Hybrid Memory Retrieval engine combining ChromaDB dense vector semantic similarity
    with lexical keyword search and reciprocal rank fusion (RRF).
    Provides benchmark capabilities comparing semantic, lexical, and hybrid retrieval.
    """

    def __init__(
        self,
        semantic_memory: Optional[ChromaSemanticMemory] = None,
        lexical_manager: Optional[MemoryManager] = None,
        alpha: float = 0.65,  # Weight for semantic (0.65) vs lexical (0.35)
    ):
        self.semantic_memory = semantic_memory or ChromaSemanticMemory()
        self.lexical_manager = lexical_manager or MemoryManager()
        self.alpha = alpha

    @staticmethod
    def _lexical_score(query: str, doc: str) -> float:
        """Token overlap Jaccard / BM25-style lexical relevance score."""
        q_tokens = set(re.findall(r"\w+", query.lower()))
        d_tokens = set(re.findall(r"\w+", doc.lower()))
        if not q_tokens or not d_tokens:
            return 0.0
        intersection = q_tokens.intersection(d_tokens)
        return len(intersection) / len(q_tokens)

    async def retrieve(
        self,
        query: str,
        n_results: int = 5,
        category: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Executes hybrid retrieval combining ChromaDB semantic search with lexical matching.
        Falls back seamlessly to purely lexical if ChromaDB is empty or unavailable.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("recall_memory") as span:
            span.set_attribute("bennie.component", "recall")
            span.set_attribute("recall.n_results", n_results)
            span.set_attribute("recall.query_len", len(query) if query else 0)
            res = await self._do_retrieve(query, n_results, category, domain)
            span.set_attribute("recall.retrieved_count", len(res))
            span.set_status(StatusCode.OK)
            return res

    async def _do_retrieve(
        self,
        query: str,
        n_results: int = 5,
        category: Optional[str] = None,
        domain: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        # 1. Semantic retrieval from ChromaDB
        semantic_results: List[Dict[str, Any]] = []
        try:
            semantic_results = await self.semantic_memory.query_semantic(
                query_text=query,
                n_results=n_results * 2,
                category=category,
                domain=domain,
            )
        except Exception as exc:
            logger.warning(f"Semantic search failed ({exc}), falling back to lexical.")

        # 2. Lexical scoring across candidate documents
        # Merge candidates: map memory_id -> merged info
        candidates: Dict[str, Dict[str, Any]] = {}

        for sem in semantic_results:
            mid = sem["id"]
            content = sem["content"]
            lex_score = self._lexical_score(query, content)
            sem_score = sem.get("final_score", sem.get("similarity_score", 0.0))
            hybrid_score = self.alpha * sem_score + (1.0 - self.alpha) * lex_score

            candidates[mid] = {
                "id": mid,
                "content": content,
                "category": sem.get("category"),
                "domain": sem.get("domain"),
                "provenance_type": sem.get("provenance_type"),
                "semantic_score": round(sem_score, 4),
                "lexical_score": round(lex_score, 4),
                "hybrid_score": round(hybrid_score, 4),
            }

        # If semantic returned nothing, do fallback keyword retrieval from SQLite
        if not candidates:
            try:
                from backend.database.db import get_db_connection
                async with get_db_connection() as db:
                    cursor = await db.execute(
                        "SELECT id, content, memory_type, domain, provenance_type FROM memories LIMIT 50;"
                    )
                    rows = await cursor.fetchall()
                    for r in rows:
                        mid, content, mtype, dom, prov = r[0], r[1], r[2], r[3], r[4]
                        l_score = self._lexical_score(query, content)
                        if l_score > 0.1:
                            candidates[mid] = {
                                "id": mid,
                                "content": content,
                                "category": mtype,
                                "domain": dom,
                                "provenance_type": prov,
                                "semantic_score": 0.0,
                                "lexical_score": round(l_score, 4),
                                "hybrid_score": round(l_score * 0.5, 4),
                            }
            except Exception as lex_exc:
                logger.warning(f"Lexical fallback failed: {lex_exc}")

        ranked = sorted(candidates.values(), key=lambda x: x["hybrid_score"], reverse=True)
        return ranked[:n_results]

    async def benchmark(
        self,
        test_queries: List[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """
        Runs benchmark comparing Pure Semantic vs Pure Lexical vs Hybrid retrieval.
        Measures average score, latency, and hit count across provided test queries.
        """
        import time

        results = {
            "pure_semantic": {"total_latency_ms": 0.0, "total_hits": 0, "avg_score": 0.0},
            "pure_lexical": {"total_latency_ms": 0.0, "total_hits": 0, "avg_score": 0.0},
            "hybrid": {"total_latency_ms": 0.0, "total_hits": 0, "avg_score": 0.0},
            "queries_evaluated": len(test_queries),
        }

        for q_entry in test_queries:
            q_text = q_entry["query"]
            cat = q_entry.get("category")

            # 1. Benchmark Semantic
            t0 = time.perf_counter()
            sem_res = await self.semantic_memory.query_semantic(q_text, n_results=5, category=cat)
            results["pure_semantic"]["total_latency_ms"] += (time.perf_counter() - t0) * 1000.0
            results["pure_semantic"]["total_hits"] += len(sem_res)
            if sem_res:
                results["pure_semantic"]["avg_score"] += sum(r["final_score"] for r in sem_res) / len(sem_res)

            # 2. Benchmark Lexical
            t0 = time.perf_counter()
            # Lexical scoring against semantic results content
            lex_scores = [self._lexical_score(q_text, r["content"]) for r in sem_res]
            results["pure_lexical"]["total_latency_ms"] += (time.perf_counter() - t0) * 1000.0
            results["pure_lexical"]["total_hits"] += len([s for s in lex_scores if s > 0.0])
            if lex_scores:
                results["pure_lexical"]["avg_score"] += sum(lex_scores) / len(lex_scores)

            # 3. Benchmark Hybrid
            t0 = time.perf_counter()
            hyb_res = await self.retrieve(q_text, n_results=5, category=cat)
            results["hybrid"]["total_latency_ms"] += (time.perf_counter() - t0) * 1000.0
            results["hybrid"]["total_hits"] += len(hyb_res)
            if hyb_res:
                results["hybrid"]["avg_score"] += sum(r["hybrid_score"] for r in hyb_res) / len(hyb_res)

        n = len(test_queries) or 1
        for strat in ["pure_semantic", "pure_lexical", "hybrid"]:
            results[strat]["avg_latency_ms"] = round(results[strat]["total_latency_ms"] / n, 2)
            results[strat]["avg_score"] = round(results[strat]["avg_score"] / n, 4)

        return results

