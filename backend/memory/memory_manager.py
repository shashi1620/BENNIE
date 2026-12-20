import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import aiosqlite

from backend.core.config import settings
from backend.database.db import get_db_connection
from backend.memory.embeddings import (
    BaseEmbeddingProvider,
    OllamaEmbeddingProvider,
    OpenAIEmbeddingProvider,
    cosine_similarity,
    get_embedding_provider,
)
from backend.memory.sanitizer import MemorySanitizer
from backend.schemas.memory import (
    MemoryCategory,
    MemoryCreateRequest,
    MemoryRecord,
    MemoryRetrievalRequest,
    MemoryRetrievalResponse,
    ProvenanceType,
    RetrievedMemory,
)

STOPWORDS: Set[str] = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "he", "in", "is", "it", "its", "of", "on", "or", "that", "the", "to",
    "was", "were", "will", "with", "this", "what", "which", "when", "where",
    "how", "into", "about", "user", "task", "website", "page", "policy",
}

COMPOUND_SPLITS: Dict[str, Tuple[str, ...]] = {
    "airfare": ("air", "fare", "flight"),
    "autocomplete": ("auto", "complete"),
    "dropdown": ("drop", "down"),
    "checkout": ("check", "out"),
    "nonstop": ("non", "stop"),
    "onetrust": ("one", "trust"),
}

CONCEPT_EQUIVALENTS: Dict[str, Tuple[str, ...]] = {
    "airfare": ("flight", "airline", "fare"),
    "seat": ("seat", "seating"),
    "refund": ("refund", "refundable"),
    "cost": ("price", "pricing", "fare"),
    "price": ("cost", "pricing"),
    "browser": ("chromium", "playwright"),
    "instruct": ("guide", "doc", "manual"),
    "doc": ("document", "instruct", "note"),
}

CATEGORY_INTENT_CUES: Dict[str, Set[str]] = {
    MemoryCategory.USER_PREFERENCE.value: {"prefer", "alway", "avoid", "format", "unit", "preferenc", "rule"},
    MemoryCategory.FAILURE_RECOVERY.value: {"timeout", "error", "fail", "stale", "redirect", "popup", "modal", "block", "429", "fall", "recov"},
    MemoryCategory.PROCEDURAL_KNOWLEDGE.value: {"wait", "click", "dropdown", "scroll", "befor", "step", "select", "button", "tab", "trigger"},
    MemoryCategory.TASK_HISTORY.value: {"book", "compar", "download", "submit", "retriev", "extract", "confirm", "receipt", "verifi"},
    MemoryCategory.WEBSITE_OBSERVATION.value: {"layout", "dom", "viewport", "banner", "paywall", "pagin", "url"},
}

SENSITIVE_KEY_TERMS = (
    "password", "passwd", "pwd", "passphrase", "token", "cookie", "secret", "api_key", "apikey", "auth", "session", "credential"
)
SENSITIVE_QUERY_KEYS = {
    "token", "access_token", "refresh_token", "id_token", "auth", "api_key", "apikey",
    "key", "password", "passwd", "pwd", "secret", "session", "session_id", "cookie",
    "jwt", "sig", "signature", "code", "phpsessid", "jsessionid",
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _to_iso(dt: datetime) -> str:
    return dt.isoformat()


def _parse_iso(ts: Optional[str]) -> Optional[datetime]:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def _stem_token(tok: str) -> str:
    """Lightweight deterministic morphological normalizer preserving base stems >= 3 chars."""
    w = tok.lower()
    if w.isdigit() or len(w) <= 3:
        return w
    for suffix, repl in (
        ("ations", ""),
        ("ation", ""),
        ("ments", ""),
        ("ment", ""),
        ("abilities", ""),
        ("ability", ""),
        ("ities", "y"),
        ("iness", "y"),
        ("ies", "y"),
        ("ied", "y"),
        ("able", ""),
        ("ible", ""),
        ("ing", ""),
        ("ers", ""),
        ("ed", ""),
        ("es", ""),
        ("s", ""),
    ):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)] + repl
            break
    if w.endswith("e") and len(w) >= 5 and w not in ("price", "fare", "note", "code", "role", "tabl", "file"):
        w = w[:-1]
    return w


def _tokenize(text: str) -> List[str]:
    """Tokenizes and stems text into normalized tokens while splitting compounds."""
    raw = re.findall(r"[a-z0-9]+", text.lower())
    out: List[str] = []
    for tok in raw:
        if len(tok) < 2 or tok in STOPWORDS:
            continue
        stemmed = _stem_token(tok)
        out.append(stemmed)
        if tok in COMPOUND_SPLITS:
            for part in COMPOUND_SPLITS[tok]:
                p_stem = _stem_token(part)
                if p_stem not in out:
                    out.append(p_stem)
    return out


def _expand_query_tokens(tokens: List[str]) -> Tuple[Set[str], Set[str]]:
    """Returns (primary_tokens, expanded_synonym_tokens) for query matching."""
    primary = set(tokens)
    expanded: Set[str] = set()
    for t in tokens:
        for syn in CONCEPT_EQUIVALENTS.get(t, ()):
            s = _stem_token(syn)
            if s not in primary:
                expanded.add(s)
    return primary, expanded


def _bigrams(tokens: List[str]) -> Set[Tuple[str, str]]:
    if len(tokens) < 2:
        return set()
    return {(tokens[i], tokens[i + 1]) for i in range(len(tokens) - 1)}


class MemoryManager:
    """Local-first SQLite persistent memory manager with redaction, freshness, and honest retrieval."""

    def __init__(self, embedding_provider: Optional[BaseEmbeddingProvider] = None):
        self._explicit_embedding_provider = embedding_provider

    def _get_embedding_provider(self) -> BaseEmbeddingProvider:
        if self._explicit_embedding_provider is not None:
            return self._explicit_embedding_provider
        return get_embedding_provider()

    def _is_remote_embedding_blocked(self, provider: BaseEmbeddingProvider) -> bool:
        return isinstance(provider, OpenAIEmbeddingProvider) and not settings.allow_remote_memory_context

    async def _ensure_embedding_ready(self, provider: BaseEmbeddingProvider) -> bool:
        if self._is_remote_embedding_blocked(provider):
            return False
        if isinstance(provider, OllamaEmbeddingProvider) and provider._verified_available is None:
            await provider.check_availability()
        return provider.is_available()

    @staticmethod
    def _extract_domain(url: Optional[str]) -> Optional[str]:
        if not url:
            return None
        try:
            parsed = urlparse(url)
            host = (parsed.netloc or "").lower()
            if ":" in host:
                host = host.split(":", 1)[0]
            return host or None
        except Exception:
            return None

    @staticmethod
    def _sanitize_url(url: Optional[str]) -> Optional[str]:
        if not url:
            return None
        redacted = MemorySanitizer.redact(url)
        try:
            parsed = urlparse(redacted)
            netloc = parsed.netloc
            if "@" in netloc:
                # Strip userinfo credentials (user:pass@host)
                netloc = netloc.split("@", 1)[1]
            new_query = parsed.query
            if parsed.query:
                filtered_q = []
                for k, v in parse_qsl(parsed.query, keep_blank_values=True):
                    if k.lower() in SENSITIVE_QUERY_KEYS or any(t in k.lower() for t in SENSITIVE_KEY_TERMS):
                        filtered_q.append((k, "[REDACTED]"))
                    else:
                        filtered_q.append((k, MemorySanitizer.redact(v)))
                new_query = urlencode(filtered_q)
            new_frag = parsed.fragment
            if parsed.fragment and ("=" in parsed.fragment or any(t in parsed.fragment.lower() for t in SENSITIVE_KEY_TERMS)):
                filtered_f = []
                for k, v in parse_qsl(parsed.fragment, keep_blank_values=True):
                    if k.lower() in SENSITIVE_QUERY_KEYS or any(t in k.lower() for t in SENSITIVE_KEY_TERMS):
                        filtered_f.append((k, "[REDACTED]"))
                    else:
                        filtered_f.append((k, MemorySanitizer.redact(v)))
                new_frag = urlencode(filtered_f) if filtered_f else MemorySanitizer.redact(parsed.fragment)
            redacted = urlunparse(parsed._replace(netloc=netloc, query=new_query, fragment=new_frag))
        except Exception:
            pass
        return redacted

    @classmethod
    def _sanitize_value(cls, val: Any, reasons: List[str]) -> Any:
        if isinstance(val, str):
            has_sec, matched = MemorySanitizer.inspect_sensitive_data(val)
            if has_sec:
                reasons.extend(matched)
            return MemorySanitizer.redact(val)
        if isinstance(val, dict):
            sub_clean, sub_reasons = cls._sanitize_metadata(val)
            reasons.extend(sub_reasons)
            return sub_clean
        if isinstance(val, list):
            return [cls._sanitize_value(item, reasons) for item in val]
        return val

    @classmethod
    def _sanitize_metadata(cls, metadata: Dict[str, Any]) -> Tuple[Dict[str, Any], List[str]]:
        cleaned: Dict[str, Any] = {}
        redacted_reasons: List[str] = []
        for k, v in (metadata or {}).items():
            key_lower = str(k).lower()
            if any(term in key_lower for term in SENSITIVE_KEY_TERMS):
                cleaned[k] = "[REDACTED_SENSITIVE_KEY]"
                redacted_reasons.append(f"key:{key_lower}")
                continue
            cleaned[k] = cls._sanitize_value(v, redacted_reasons)
        return cleaned, sorted(set(redacted_reasons))

    @staticmethod
    def _is_stale(expires_at: Optional[str], now: Optional[datetime] = None) -> bool:
        if not expires_at:
            return False
        exp_dt = _parse_iso(expires_at)
        if not exp_dt:
            return False
        ref_now = now or _utc_now()
        return ref_now >= exp_dt

    def _row_to_record(self, row: aiosqlite.Row, now: Optional[datetime] = None) -> MemoryRecord:
        expires_at = row["expires_at"]
        is_stale = self._is_stale(expires_at, now=now)
        metadata: Dict[str, Any] = {}
        if row["metadata_json"]:
            try:
                metadata = json.loads(row["metadata_json"])
            except Exception:
                metadata = {}
        try:
            cat = MemoryCategory(row["memory_type"])
        except (ValueError, TypeError):
            cat = MemoryCategory.USER_PREFERENCE
        try:
            prov = ProvenanceType(row["provenance_type"] or "inferred")
        except (ValueError, TypeError):
            prov = ProvenanceType.INFERRED
        return MemoryRecord(
            id=row["id"],
            category=cat,
            content=row["content"],
            summary=row["summary"],
            source_task_id=row["source_task_id"],
            provenance_type=prov,
            source_url=row["source_url"],
            domain=row["domain"],
            confidence=float(row["confidence"] if row["confidence"] is not None else 1.0),
            sensitivity=row["sensitivity"] or "normal",
            verified=bool(row["verified"]),
            freshness_ttl_hours=row["freshness_ttl_hours"],
            expires_at=expires_at,
            embedding_model=row["embedding_model"],
            metadata=metadata,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            is_stale=is_stale,
        )

    async def store_memory(self, req: MemoryCreateRequest) -> MemoryRecord:
        """Stores a sanitized memory record in SQLite with provenance and freshness metadata."""
        if req.category == MemoryCategory.PROCEDURAL_KNOWLEDGE and not req.verified:
            raise ValueError("Unverified workflows cannot be stored as procedural_knowledge.")

        has_sec_content, sec_content = MemorySanitizer.inspect_sensitive_data(req.content)
        clean_content = MemorySanitizer.redact(req.content)

        clean_summary: Optional[str] = None
        sec_summary: List[str] = []
        if req.summary:
            has_sec_sum, sec_summary = MemorySanitizer.inspect_sensitive_data(req.summary)
            clean_summary = MemorySanitizer.redact(req.summary)
            has_sec_content = has_sec_content or has_sec_sum

        clean_url = self._sanitize_url(req.source_url)
        domain = (req.domain or self._extract_domain(clean_url) or "").lower() or None
        clean_meta, sec_meta = self._sanitize_metadata(req.metadata)

        redacted_patterns = sorted(set(sec_content + sec_summary + sec_meta))
        sensitivity = "normal"
        if redacted_patterns or (clean_url != req.source_url):
            sensitivity = "redacted"
            clean_meta["redacted_patterns"] = redacted_patterns or ["sensitive_url_param"]

        now_dt = _utc_now()
        now_iso = _to_iso(now_dt)

        ttl_hours = req.freshness_ttl_hours
        if req.category == MemoryCategory.WEBSITE_OBSERVATION and ttl_hours is None:
            ttl_hours = settings.website_memory_ttl_hours

        expires_at: Optional[str] = None
        if ttl_hours is not None:
            expires_at = _to_iso(now_dt + timedelta(hours=ttl_hours))

        # Generate embedding strictly from sanitized content when a non-blocked provider is active
        provider = self._get_embedding_provider()
        embedding_json: Optional[str] = None
        embedding_model: Optional[str] = None
        if await self._ensure_embedding_ready(provider):
            embed_input = f"{req.category.value}: {clean_summary or clean_content}"
            if domain:
                embed_input = f"[{domain}] {embed_input}"
            vec = await provider.embed(embed_input)
            if vec:
                embedding_json = json.dumps(vec)
                embedding_model = provider.model_name

        mem_id = f"mem_{uuid.uuid4().hex[:12]}"
        async with get_db_connection() as db:
            await db.execute(
                """
                INSERT INTO memories (
                    id, memory_type, content, summary, source_task_id, provenance_type,
                    source_url, domain, confidence, sensitivity, verified,
                    freshness_ttl_hours, expires_at, embedding_json, embedding_model,
                    metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mem_id,
                    req.category.value,
                    clean_content,
                    clean_summary,
                    req.source_task_id,
                    req.provenance_type.value,
                    clean_url,
                    domain,
                    float(req.confidence),
                    sensitivity,
                    1 if req.verified else 0,
                    ttl_hours,
                    expires_at,
                    embedding_json,
                    embedding_model,
                    json.dumps(clean_meta),
                    now_iso,
                    now_iso,
                ),
            )
            await db.commit()

            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM memories WHERE id = ?", (mem_id,)) as cursor:
                row = await cursor.fetchone()
        return self._row_to_record(row, now=now_dt)

    async def store_procedural_memory(
        self,
        task_id: str,
        workflow_summary: str,
        domain: Optional[str],
        source_url: Optional[str],
        verified: bool,
        task_succeeded: bool,
        confidence: float = 0.9,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[MemoryRecord]:
        """Stores procedural knowledge ONLY when execution succeeded and was independently verified."""
        if not (verified and task_succeeded):
            return None
        req = MemoryCreateRequest(
            category=MemoryCategory.PROCEDURAL_KNOWLEDGE,
            content=workflow_summary,
            summary=workflow_summary[:180],
            provenance_type=ProvenanceType.VERIFIED_EXECUTION,
            source_task_id=task_id,
            source_url=source_url,
            domain=domain,
            confidence=confidence,
            verified=True,
            metadata=metadata or {},
        )
        return await self.store_memory(req)

    async def retrieve_memories(self, req: MemoryRetrievalRequest) -> MemoryRetrievalResponse:
        """
        Retrieves relevant memories using semantic cosine similarity if an embedding provider
        is available and matching embeddings exist; otherwise uses transparent lexical fallback.
        Never fabricates semantic similarity scores.
        """
        now_dt = _utc_now()
        where_clauses: List[str] = []
        params: List[Any] = []

        if req.categories:
            placeholders = ",".join("?" for _ in req.categories)
            where_clauses.append(f"memory_type IN ({placeholders})")
            params.extend(c.value for c in req.categories)

        if req.domain:
            where_clauses.append("LOWER(domain) = ?")
            params.append(req.domain.lower())

        sql = "SELECT * FROM memories"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        sql += " ORDER BY created_at DESC"

        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, tuple(params)) as cursor:
                rows = await cursor.fetchall()

        provider = self._get_embedding_provider()
        emb_ready = await self._ensure_embedding_ready(provider)
        query_vec: Optional[List[float]] = None
        if emb_ready and req.query.strip():
            query_vec = await provider.embed(req.query)

        raw_query_toks = _tokenize(req.query)
        query_tokens, expanded_query_tokens = _expand_query_tokens(raw_query_toks)
        query_bigrams = _bigrams(raw_query_toks)
        query_lower = req.query.lower().strip()
        req_domain = req.domain.lower() if req.domain else None

        # Precompute corpus token frequencies (IDF) across fresh records so ubiquitous tags don't drown rare matches
        prepared: List[Tuple[Any, MemoryRecord, str, List[str]]] = []
        df_counts: Dict[str, int] = {}
        for row in rows:
            record = self._row_to_record(row, now=now_dt)
            if record.is_stale and not req.include_stale:
                continue
            mem_text = " ".join(
                filter(None, [record.content, record.summary or "", record.domain or "", record.category.value])
            )
            mem_tok_list = _tokenize(mem_text)
            for tok in set(mem_tok_list):
                df_counts[tok] = df_counts.get(tok, 0) + 1
            prepared.append((row, record, mem_text, mem_tok_list))

        corpus_n = max(1, len(prepared))

        def _idf(tok: str) -> float:
            df = df_counts.get(tok, 0)
            # Down-weight ubiquitous tokens appearing in >= 60% of candidate memories (e.g., shared batch tags)
            if corpus_n >= 4 and df / corpus_n >= 0.60:
                return 0.15
            return math.log(1.0 + corpus_n / (1.0 + df))

        total_query_idf = sum(_idf(t) for t in query_tokens) or 1.0
        inferred_cats: Set[str] = {
            cat_val
            for cat_val, cues in CATEGORY_INTENT_CUES.items()
            if query_tokens & cues
        }

        scored: List[RetrievedMemory] = []
        used_semantic_any = False
        used_lexical_any = False
        incompatible_vectors_skipped = 0

        for row, record, mem_text, mem_tok_list in prepared:
            source_label = record.source_task_id or record.domain or "direct_entry"
            provenance_label = record.provenance_type.value

            # Attempt genuine semantic ranking only if both query and stored embedding match active model & dimension
            row_vec: Optional[List[float]] = None
            incompatible_reason: Optional[str] = None
            if row["embedding_json"] and query_vec is not None:
                try:
                    parsed_vec = json.loads(row["embedding_json"])
                    if row["embedding_model"] != provider.model_name:
                        incompatible_vectors_skipped += 1
                        incompatible_reason = (
                            f"incompatible_vector_skipped(stored_model={row['embedding_model']}, active_model={provider.model_name})"
                        )
                    elif not isinstance(parsed_vec, list) or len(parsed_vec) != len(query_vec):
                        incompatible_vectors_skipped += 1
                        dim_stored = len(parsed_vec) if isinstance(parsed_vec, list) else "invalid"
                        incompatible_reason = (
                            f"incompatible_vector_dimension_skipped(stored_dim={dim_stored}, active_dim={len(query_vec)})"
                        )
                    else:
                        row_vec = [float(x) for x in parsed_vec]
                except Exception:
                    incompatible_vectors_skipped += 1
                    incompatible_reason = "corrupted_stored_vector_skipped"

            if row_vec is not None and query_vec is not None:
                sim = cosine_similarity(query_vec, row_vec)
                used_semantic_any = True
                score = round(max(0.0, min(1.0, sim)), 4)
                if req_domain and record.domain == req_domain and score < 0.05:
                    continue
                if score <= 0.05 and not (req_domain and record.domain == req_domain):
                    continue
                reason_parts = [
                    f"Semantic cosine similarity={score:.4f} (model={provider.model_name})",
                    f"category={record.category.value}",
                    f"provenance={provenance_label}",
                    f"source={source_label}",
                ]
                if record.is_stale:
                    reason_parts.append("WARNING: stale_website_observation")
                scored.append(
                    RetrievedMemory(
                        memory=record,
                        score=score,
                        retrieval_method="semantic_embedding",
                        selection_reason="; ".join(reason_parts),
                        is_stale=record.is_stale,
                    )
                )
                continue

            # Improved lexical fallback: IDF-weighted normalized stems, bigrams, category intent, recency, explicit preference
            mem_tokens = set(mem_tok_list)
            matched_primary = sorted(query_tokens & mem_tokens)
            matched_expanded = sorted((expanded_query_tokens & mem_tokens) - set(matched_primary))
            matched_tokens = matched_primary + matched_expanded

            if query_tokens:
                primary_idf_hit = sum(_idf(t) for t in matched_primary)
                expanded_idf_hit = sum(_idf(t) * 0.55 for t in matched_expanded)
                overlap_score = min(1.0, (primary_idf_hit + expanded_idf_hit) / total_query_idf)
                coverage_ratio = (primary_idf_hit + expanded_idf_hit) / total_query_idf
            else:
                overlap_score = 0.0
                coverage_ratio = 0.0

            mem_bigrams = _bigrams(mem_tok_list)
            matched_bigrams = query_bigrams & mem_bigrams
            exact_substr = bool(query_lower and len(query_lower) >= 4 and query_lower in mem_text.lower())
            phrase_bonus = 0.16 if exact_substr else (0.12 * (len(matched_bigrams) / len(query_bigrams)) if query_bigrams else 0.0)
            domain_bonus = 0.20 if (req_domain and record.domain and req_domain == record.domain.lower()) else 0.0

            # Suppress noise-only matches where only ubiquitous/incidental tokens match
            significant_hits = [
                t for t in matched_tokens
                if corpus_n < 4 or (df_counts.get(t, 0) / corpus_n) < 0.60
            ]
            if query_tokens and not significant_hits and domain_bonus == 0.0 and not exact_substr:
                continue
            if query_tokens and len(query_tokens) >= 2 and coverage_ratio < 0.14 and domain_bonus == 0.0 and not matched_bigrams:
                continue
            if len(significant_hits) == 1 and coverage_ratio < 0.22 and domain_bonus == 0.0 and len(query_tokens) >= 4:
                sig_idf = _idf(significant_hits[0])
                if sig_idf < 1.8:
                    continue

            category_bonus = 0.06 if (record.category.value in inferred_cats and significant_hits) else 0.0
            pref_bonus = 0.20 if (
                (record.category == MemoryCategory.USER_PREFERENCE or record.provenance_type == ProvenanceType.EXPLICIT_USER)
                and significant_hits
            ) else 0.0

            created_dt = _parse_iso(record.created_at)
            age_days = max(0.0, (now_dt - created_dt).total_seconds() / 86400.0) if created_dt else 30.0
            recency_bonus = 0.03 * math.exp(-age_days / 30.0) if significant_hits else 0.0

            raw_score = overlap_score * 0.68 + phrase_bonus + domain_bonus + category_bonus + pref_bonus + recency_bonus
            if record.is_stale:
                raw_score *= 0.45
            score = round(min(1.0, raw_score), 4)

            if score <= 0.0:
                continue

            reason_bits: List[str] = []
            if matched_tokens:
                reason_bits.append(f"lexical tokens={matched_tokens[:6]}")
            if exact_substr or matched_bigrams:
                reason_bits.append("phrase match")
            if category_bonus > 0:
                reason_bits.append(f"category={record.category.value}")
            if domain_bonus > 0:
                reason_bits.append(f"domain={record.domain}")
            reason_bits.append(f"provenance={provenance_label}")
            reason_bits.append(f"source={source_label}")
            if record.is_stale:
                reason_bits.append("WARNING: stale_website_observation")
            if incompatible_reason:
                reason_bits.append(incompatible_reason)

            used_lexical_any = True
            scored.append(
                RetrievedMemory(
                    memory=record,
                    score=score,
                    retrieval_method="lexical_fallback",
                    selection_reason="; ".join(reason_bits),
                    is_stale=record.is_stale,
                )
            )

        # Rank descending by score, then verified status, then recency
        scored.sort(
            key=lambda item: (item.score, 1 if item.memory.verified else 0, item.memory.created_at),
            reverse=True,
        )

        # Prune weak lexical tail items well below top match so returned precision stays high without losing strong recall
        if scored and not emb_ready:
            top_score = scored[0].score
            if top_score >= 0.45:
                min_keep = max(0.15, round(top_score * 0.24, 4))
                scored = [item for item in scored if item.score >= min_keep]

        # Near-duplicate suppression so Top-K stays diverse and high-precision
        deduped_results: List[RetrievedMemory] = []
        selected_token_sets: List[Tuple[MemoryCategory, Set[str]]] = []
        for item in scored:
            item_toks = set(_tokenize(item.memory.content))
            is_dup = False
            for sel_cat, sel_toks in selected_token_sets:
                if sel_cat == item.memory.category and item_toks and sel_toks:
                    jacc = len(item_toks & sel_toks) / len(item_toks | sel_toks)
                    if jacc >= 0.85:
                        is_dup = True
                        break
            if not is_dup:
                deduped_results.append(item)
                selected_token_sets.append((item.memory.category, item_toks))
            if len(deduped_results) >= req.limit:
                break

        top_results = deduped_results[: req.limit]

        returned_methods = {r.retrieval_method for r in top_results}
        if returned_methods == {"semantic_embedding"}:
            overall_method = "semantic_embedding"
        elif "semantic_embedding" in returned_methods and "lexical_fallback" in returned_methods:
            overall_method = "mixed_semantic_and_lexical_fallback"
        elif used_semantic_any and not used_lexical_any:
            overall_method = "semantic_embedding"
        else:
            overall_method = "lexical_fallback"
        return MemoryRetrievalResponse(
            query=req.query,
            embedding_available=emb_ready,
            embedding_model=provider.model_name if emb_ready else None,
            retrieval_method=overall_method,
            incompatible_vectors_skipped=incompatible_vectors_skipped,
            results=top_results,
        )

    async def retrieve_for_model(
        self,
        query: str,
        model_is_remote: bool,
        categories: Optional[List[MemoryCategory]] = None,
        domain: Optional[str] = None,
        limit: int = 5,
    ) -> MemoryRetrievalResponse:
        """
        Privacy gate: refuses to return local memories for prompt injection into a remote LLM
        unless settings.allow_remote_memory_context is explicitly enabled.
        """
        if model_is_remote and not settings.allow_remote_memory_context:
            return MemoryRetrievalResponse(
                query=query,
                embedding_available=False,
                embedding_model=None,
                retrieval_method="blocked_remote_privacy_policy",
                results=[],
            )
        return await self.retrieve_memories(
            MemoryRetrievalRequest(
                query=query,
                categories=categories,
                domain=domain,
                limit=limit,
                include_stale=False,
            )
        )

    async def list_memories(
        self,
        category: Optional[MemoryCategory] = None,
        domain: Optional[str] = None,
        include_stale: bool = True,
        limit: int = 100,
    ) -> List[MemoryRecord]:
        now_dt = _utc_now()
        where_clauses: List[str] = []
        params: List[Any] = []
        if category:
            where_clauses.append("memory_type = ?")
            params.append(category.value)
        if domain:
            where_clauses.append("LOWER(domain) = ?")
            params.append(domain.lower())

        sql = "SELECT * FROM memories"
        if where_clauses:
            sql += " WHERE " + " AND ".join(where_clauses)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, tuple(params)) as cursor:
                rows = await cursor.fetchall()

        records = [self._row_to_record(r, now=now_dt) for r in rows]
        if not include_stale:
            records = [r for r in records if not r.is_stale]
        return records

    async def get_memory(self, memory_id: str) -> Optional[MemoryRecord]:
        async with get_db_connection() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)) as cursor:
                row = await cursor.fetchone()
        if not row:
            return None
        return self._row_to_record(row)

    async def delete_memory(self, memory_id: str) -> bool:
        async with get_db_connection() as db:
            cursor = await db.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            await db.commit()
            return cursor.rowcount > 0

    async def clear_memories(self, category: Optional[MemoryCategory] = None) -> int:
        async with get_db_connection() as db:
            if category:
                cursor = await db.execute("DELETE FROM memories WHERE memory_type = ?", (category.value,))
            else:
                cursor = await db.execute("DELETE FROM memories")
            await db.commit()
            return cursor.rowcount

