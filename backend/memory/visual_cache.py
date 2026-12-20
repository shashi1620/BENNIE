"""
Visual Action Cache — Bennie 2.0 Memory Module.
Uses perceptual hashing (pHash) to cache action results based on visual state.
Deduplicates repeated actions on visually identical pages.
"""
import asyncio
import hashlib
import json
import logging
import sqlite3
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

from backend.core.config import settings
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger(__name__)

CACHE_DB_PATH = Path(settings.temp_dir) / "visual_action_cache.db"
PHASH_SIZE = 8  # 8x8 = 64 bits
PHASH_THRESHOLD = 5  # Hamming distance threshold for "same" visual state


@dataclass
class VisualCacheEntry:
    """Single cached action result tied to visual state."""
    cache_key: str          # pHash of screenshot
    action_type: str        # click, fill, navigate, etc.
    action_params: Dict[str, Any]  # Parameters used
    target_selector: str    # CSS selector or text selector
    target_text: str        # Text content of target element
    url: str                # Page URL
    page_title: str         # Page title
    screenshot_hash: str    # Full SHA256 of screenshot
    result_success: bool    # Whether action succeeded
    result_data: Dict[str, Any]    # Action result (snippet, etc.)
    created_at: float       # Unix timestamp
    last_accessed: float    # Unix timestamp
    access_count: int       # Number of cache hits
    domain: str             # Domain for isolation


class VisualActionCache:
    """
    Perceptual hash-based visual action cache.
    Stores action results keyed by visual page state (pHash).
    """

    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or CACHE_DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._cache = {}  # In-memory LRU cache for hot entries

    def _init_db(self):
        """Initialize SQLite database with schema."""
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS visual_action_cache (
                    cache_key TEXT PRIMARY KEY,
                    action_type TEXT NOT NULL,
                    action_params TEXT NOT NULL,
                    target_selector TEXT,
                    target_text TEXT,
                    url TEXT NOT NULL,
                    page_title TEXT,
                    screenshot_hash TEXT NOT NULL,
                    result_success INTEGER NOT NULL,
                    result_data TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    last_accessed REAL NOT NULL,
                    access_count INTEGER DEFAULT 0,
                    domain TEXT NOT NULL
                )
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_cache_domain_url
                ON visual_action_cache(domain, url)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_cache_created
                ON visual_action_cache(created_at)
            """)
            conn.execute("""
                CREATE INDEX IF NOT EXISTS idx_cache_access
                ON visual_action_cache(last_accessed)
            """)

    def _compute_phash(self, image_bytes: bytes) -> str:
        """
        Compute perceptual hash (pHash) of image.
        Returns 64-bit hash as hex string.
        """
        try:
            img = Image.open(io.BytesIO(image_bytes))
            # Convert to grayscale and resize to PHASH_SIZE x PHASH_SIZE
            img = img.convert('L').resize((PHASH_SIZE, PHASH_SIZE), Image.Resampling.LANCZOS)
            pixels = np.array(img, dtype=np.float32)

            # DCT
            dct = np.fft.fft2(pixels)
            dct = np.fft.fftshift(dct)

            # Take low-frequency components (top-left 8x8)
            low_freq = dct[:PHASH_SIZE, :PHASH_SIZE]
            med = np.median(np.abs(low_freq))

            # Generate hash bits
            bits = (np.abs(low_freq) > med).astype(int)
            hash_int = 0
            for bit in bits.flatten():
                hash_int = (hash_int << 1) | bit

            return format(hash_int, '016x')  # 64 bits = 16 hex chars
        except Exception as e:
            logger.warning(f"pHash computation failed: {e}")
            # Fallback to simple hash
            return hashlib.md5(image_bytes).hexdigest()[:16]

    def _hamming_distance(self, hash1: str, hash2: str) -> int:
        """Compute Hamming distance between two hex hashes."""
        try:
            h1 = int(hash1, 16)
            h2 = int(hash2, 16)
            return bin(h1 ^ h2).count('1')
        except Exception:
            return 64  # Max distance

    def _extract_domain(self, url: str) -> str:
        """Extract domain from URL."""
        try:
            from urllib.parse import urlparse
            return urlparse(url).netloc.lower().replace('www.', '')
        except Exception:
            return 'unknown'

    async def get_cached_result(
        self,
        screenshot_bytes: bytes,
        action_type: str,
        target_selector: str = "",
        target_text: str = "",
        url: str = "",
        page_title: str = "",
        action_params: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """
        Look up cached action result for visually similar page state.
        Returns cached result if visual state matches (within threshold).
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("visual_cache_lookup") as span:
            span.set_attribute("bennie.component", "recall")
            span.set_attribute("bennie.cache.action_type", action_type)

            try:
                phash = self._compute_phash(screenshot_bytes)
                screenshot_hash = hashlib.sha256(screenshot_bytes).hexdigest()
                domain = self._extract_domain(url)

                # Check in-memory cache first
                if phash in self._cache:
                    entry = self._cache[phash]
                    if self._matches_entry(entry, action_type, target_selector, target_text, action_params):
                        span.set_attribute("bennie.cache.hit", True)
                        span.set_attribute("bennie.cache.source", "memory")
                        entry.access_count += 1
                        entry.last_accessed = time.time()
                        return entry.result_data

                # Check database for exact or similar pHash
                with sqlite3.connect(self.db_path) as conn:
                    conn.row_factory = sqlite3.Row
                    cursor = conn.execute(
                        """SELECT * FROM visual_action_cache
                           WHERE domain = ? AND action_type = ?
                           ORDER BY last_accessed DESC LIMIT 50""",
                        (domain, action_type)
                    )

                    best_match = None
                    best_distance = PHASH_THRESHOLD + 1

                    for row in cursor.fetchall():
                        db_phash = row['cache_key']
                        distance = self._hamming_distance(phash, db_phash)

                        if distance <= PHASH_THRESHOLD:
                            # Check if action params match
                            entry_params = json.loads(row['action_params'])
                            if self._params_match(action_params or {}, entry_params):
                                if distance < best_distance:
                                    best_distance = distance
                                    best_match = row

                    if best_match:
                        # Update access stats
                        conn.execute(
                            """UPDATE visual_action_cache
                               SET last_accessed = ?, access_count = access_count + 1
                               WHERE cache_key = ?""",
                            (time.time(), best_match['cache_key'])
                        )
                        conn.commit()

                        # Load into memory cache
                        entry = VisualCacheEntry(
                            cache_key=best_match['cache_key'],
                            action_type=best_match['action_type'],
                            action_params=json.loads(best_match['action_params']),
                            target_selector=best_match['target_selector'] or '',
                            target_text=best_match['target_text'] or '',
                            url=best_match['url'],
                            page_title=best_match['page_title'] or '',
                            screenshot_hash=best_match['screenshot_hash'],
                            result_success=bool(best_match['result_success']),
                            result_data=json.loads(best_match['result_data']),
                            created_at=best_match['created_at'],
                            last_accessed=time.time(),
                            access_count=best_match['access_count'] + 1,
                            domain=best_match['domain'],
                        )
                        self._cache[phash] = entry

                        span.set_attribute("bennie.cache.hit", True)
                        span.set_attribute("bennie.cache.source", "database")
                        span.set_attribute("bennie.cache.distance", best_distance)
                        return entry.result_data

                span.set_attribute("bennie.cache.hit", False)
                return None

            except Exception as exc:
                span.set_status(StatusCode.ERROR, description=str(exc))
                logger.warning(f"Visual cache lookup failed: {exc}")
                return None

    def _matches_entry(
        self,
        entry: VisualCacheEntry,
        action_type: str,
        target_selector: str,
        target_text: str,
        action_params: Optional[Dict[str, Any]],
    ) -> bool:
        """Check if cache entry matches current action context."""
        if entry.action_type != action_type:
            return False
        if target_selector and entry.target_selector != target_selector:
            return False
        if target_text and entry.target_text != target_text:
            return False
        return self._params_match(action_params or {}, entry.action_params)

    def _params_match(self, params1: Dict[str, Any], params2: Dict[str, Any]) -> bool:
        """Compare action parameters for cache matching."""
        # Normalize: ignore timestamp, session-specific values
        ignore_keys = {'timestamp', 'session_id', '_bbox', 'scroll_x', 'scroll_y'}
        p1 = {k: v for k, v in params1.items() if k not in ignore_keys}
        p2 = {k: v for k, v in params2.items() if k not in ignore_keys}
        return p1 == p2

    async def store_result(
        self,
        screenshot_bytes: bytes,
        action_type: str,
        target_selector: str,
        target_text: str,
        url: str,
        page_title: str,
        action_params: Dict[str, Any],
        result_data: Dict[str, Any],
        result_success: bool,
    ) -> None:
        """Store action result in visual cache."""
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("visual_cache_store") as span:
            span.set_attribute("bennie.component", "recall")
            span.set_attribute("bennie.cache.action_type", action_type)

            try:
                phash = self._compute_phash(screenshot_bytes)
                screenshot_hash = hashlib.sha256(screenshot_bytes).hexdigest()
                domain = self._extract_domain(url)
                now = time.time()

                entry = VisualCacheEntry(
                    cache_key=phash,
                    action_type=action_type,
                    action_params=action_params,
                    target_selector=target_selector,
                    target_text=target_text,
                    url=url,
                    page_title=page_title,
                    screenshot_hash=screenshot_hash,
                    result_success=result_success,
                    result_data=result_data,
                    created_at=now,
                    last_accessed=now,
                    access_count=0,
                    domain=domain,
                )

                # Store in memory cache
                self._cache[phash] = entry

                # Store in database
                with sqlite3.connect(self.db_path) as conn:
                    conn.execute(
                        """INSERT OR REPLACE INTO visual_action_cache
                           (cache_key, action_type, action_params, target_selector, target_text,
                            url, page_title, screenshot_hash, result_success, result_data,
                            created_at, last_accessed, access_count, domain)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            entry.cache_key,
                            entry.action_type,
                            json.dumps(entry.action_params),
                            entry.target_selector,
                            entry.target_text,
                            entry.url,
                            entry.page_title,
                            entry.screenshot_hash,
                            1 if entry.result_success else 0,
                            json.dumps(entry.result_data),
                            entry.created_at,
                            entry.last_accessed,
                            entry.access_count,
                            entry.domain,
                        )
                    )
                    conn.commit()

                # Limit memory cache size
                if len(self._cache) > 500:
                    # Remove oldest entries
                    sorted_entries = sorted(
                        self._cache.items(),
                        key=lambda x: x[1].last_accessed
                    )
                    for key, _ in sorted_entries[:100]:
                        del self._cache[key]

                span.set_status(StatusCode.OK)

            except Exception as exc:
                span.set_status(StatusCode.ERROR, description=str(exc))
                logger.warning(f"Visual cache store failed: {exc}")

    async def clear_domain(self, domain: str) -> int:
        """Clear all cache entries for a domain."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM visual_action_cache WHERE domain = ?",
                (domain.lower(),)
            )
            conn.commit()
            deleted = cursor.rowcount

        # Clear from memory cache
        keys_to_delete = [k for k, v in self._cache.items() if v.domain == domain.lower()]
        for k in keys_to_delete:
            del self._cache[k]

        return deleted

    async def cleanup_old(self, max_age_days: int = 30) -> int:
        """Remove cache entries older than max_age_days."""
        cutoff = time.time() - (max_age_days * 86400)
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute(
                "DELETE FROM visual_action_cache WHERE created_at < ?",
                (cutoff,)
            )
            conn.commit()
            return cursor.rowcount

    def get_stats(self) -> Dict[str, Any]:
        """Get cache statistics."""
        with sqlite3.connect(self.db_path) as conn:
            cursor = conn.execute("SELECT COUNT(*) as count FROM visual_action_cache")
            total = cursor.fetchone()[0]

            cursor = conn.execute(
                "SELECT domain, COUNT(*) as count FROM visual_action_cache GROUP BY domain"
            )
            by_domain = {row[0]: row[1] for row in cursor.fetchall()}

            cursor = conn.execute(
                "SELECT action_type, COUNT(*) as count FROM visual_action_cache GROUP BY action_type"
            )
            by_action = {row[0]: row[1] for row in cursor.fetchall()}

        return {
            "total_entries": total,
            "memory_cache_size": len(self._cache),
            "by_domain": by_domain,
            "by_action_type": by_action,
            "db_path": str(self.db_path),
        }


# Import io for pHash computation
import io

# Global instance
_visual_cache: Optional[VisualActionCache] = None


def get_visual_cache() -> VisualActionCache:
    """Get or create global visual action cache."""
    global _visual_cache
    if _visual_cache is None:
        _visual_cache = VisualActionCache()
    return _visual_cache