import json
import logging
import os
import time
from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

import redis.asyncio as aioredis
from redis.exceptions import ConnectionError, TimeoutError

from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer

logger = logging.getLogger("bennie.memory.redis")

DEFAULT_REDIS_URL = os.getenv("BENNIE_REDIS_URL", "redis://localhost:6379/0")
DEFAULT_TTL_SECONDS = int(os.getenv("BENNIE_REDIS_TTL_S", "3600"))


class RedisWorkingMemory:
    """
    Manages short-term working memory for active LangGraph executions using Redis,
    with automatic TTLs, execution-scoped keys, cross-task isolation,
    graceful fallback to in-memory storage upon disconnection,
    and LRU eviction with memory limits.
    """

    # Shared in-memory fallback dictionary with expiration tracking: key -> (value, expire_at)
    _shared_fallback: Dict[str, Tuple[Any, Optional[float]]] = {}
    # LRU tracking for fallback: key -> last_access_time
    _fallback_access_times: Dict[str, float] = {}

    def __init__(
        self,
        redis_url: Optional[str] = None,
        default_ttl: int = DEFAULT_TTL_SECONDS,
        max_memory_mb: Optional[int] = None,
    ):
        self.redis_url = redis_url or DEFAULT_REDIS_URL
        self.default_ttl = default_ttl
        self._client: Optional[aioredis.Redis] = None
        self._is_connected = False
        self._local_fallback = self._shared_fallback

        # Resource-aware configuration
        self.max_memory_mb = max_memory_mb or getattr(settings, "resource_max_redis_mb", 500)
        self._fallback_max_size = 1000  # Max entries in fallback
        self.resource_enforcer = get_resource_enforcer()

    def _update_access_time(self, key: str) -> None:
        """Update access time for LRU tracking."""
        self._fallback_access_times[key] = time.time()

    def _evict_lru_fallback(self, count: int = 1) -> int:
        """Evict least recently used entries from fallback storage."""
        if not self._fallback_access_times:
            return 0

        # Sort by access time (oldest first)
        sorted_keys = sorted(self._fallback_access_times.items(), key=lambda x: x[1])
        evicted = 0
        for key, _ in sorted_keys[:count]:
            self._local_fallback.pop(key, None)
            self._fallback_access_times.pop(key, None)
            evicted += 1

        return evicted

    def _check_fallback_size(self) -> None:
        """Check fallback size and evict LRU entries if over limit."""
        if len(self._local_fallback) >= self._fallback_max_size:
            # Evict 10% of entries
            evict_count = max(1, self._fallback_max_size // 10)
            self._evict_lru_fallback(evict_count)

    async def _get_redis_memory_usage(self) -> float:
        """Get current Redis memory usage in MB."""
        client = await self._get_client()
        if not client:
            return 0.0

        try:
            info = await client.info(section="memory")
            used_memory = info.get("used_memory", 0)
            return round(used_memory / (1024 * 1024), 2)
        except Exception:
            return 0.0

    async def _maybe_evict_redis_lru(self) -> None:
        """Evict LRU keys from Redis if memory exceeds limit."""
        if not self._is_connected:
            return

        current_mb = await self._get_redis_memory_usage()
        if current_mb > self.max_memory_mb:
            # Try to evict some keys - we can't easily do LRU in Redis without additional tracking
            # For now, we'll delete expired keys and log a warning
            client = await self._get_client()
            if client:
                try:
                    # Scan for and delete some expired keys
                    deleted = 0
                    async for key in client.scan_iter(match="bennie:task:*:state", count=100):
                        # Check TTL and delete if expired or near expiry
                        ttl = await client.ttl(key)
                        if ttl <= 0:
                            await client.delete(key)
                            deleted += 1
                            if deleted >= 10:
                                break
                    logger.warning(f"Redis memory {current_mb}MB exceeds limit {self.max_memory_mb}MB, evicted {deleted} keys")
                except Exception as e:
                    logger.warning(f"Failed to evict Redis LRU keys: {e}")

    async def _get_client(self) -> Optional[aioredis.Redis]:
        if self._client is None:
            try:
                self._client = aioredis.from_url(
                    self.redis_url,
                    decode_responses=True,
                    socket_timeout=2.0,
                    socket_connect_timeout=2.0,
                )
                await self._client.ping()
                self._is_connected = True
                logger.info(f"Connected to Redis working memory at {self.redis_url}")
            except Exception as exc:
                self._is_connected = False
                logger.warning(f"Redis unavailable ({exc}). Using in-memory working memory fallback.")
                return None
        return self._client

    async def ping(self) -> bool:
        """Health check probing Redis connection."""
        try:
            client = await self._get_client()
            if client:
                res = await client.ping()
                self._is_connected = bool(res)
                return self._is_connected
        except Exception:
            self._is_connected = False
        return False

    def _task_key(self, task_id: str, suffix: str) -> str:
        """Namespaces keys by task ID to prevent cross-task leakage."""
        return f"bennie:task:{task_id}:{suffix}"

    # --- Task State & Context ---

    async def set_task_state(self, task_id: str, state: Dict[str, Any], ttl: Optional[int] = None) -> None:
        key = self._task_key(task_id, "state")
        exp = ttl or self.default_ttl
        serialized = json.dumps(state)

        client = await self._get_client()
        if client:
            try:
                await client.set(key, serialized, ex=exp)
                # Check Redis memory and evict if needed
                await self._maybe_evict_redis_lru()
                return
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        # In-memory fallback
        self._local_fallback[key] = (serialized, time.time() + exp)
        self._update_access_time(key)
        self._check_fallback_size()

    async def get_task_state(self, task_id: str) -> Optional[Dict[str, Any]]:
        key = self._task_key(task_id, "state")

        client = await self._get_client()
        if client:
            try:
                val = await client.get(key)
                if val:
                    return json.loads(val)
                return None
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        # In-memory fallback
        item = self._local_fallback.get(key)
        if item:
            val, exp = item
            if exp is None or time.time() < exp:
                self._update_access_time(key)
                return json.loads(val)
            else:
                self._local_fallback.pop(key, None)
                self._fallback_access_times.pop(key, None)
        return None

    # --- Subtask Outputs & Specialist Intermediate Results ---

    async def store_subtask_output(self, task_id: str, subtask_id: str, output: Dict[str, Any]) -> None:
        key = self._task_key(task_id, f"subtask:{subtask_id}")
        serialized = json.dumps(output)

        client = await self._get_client()
        if client:
            try:
                await client.set(key, serialized, ex=self.default_ttl)
                await client.sadd(self._task_key(task_id, "subtasks_set"), subtask_id)
                await client.expire(self._task_key(task_id, "subtasks_set"), self.default_ttl)
                await self._maybe_evict_redis_lru()
                return
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        self._local_fallback[key] = (serialized, time.time() + self.default_ttl)
        self._update_access_time(key)
        self._check_fallback_size()

    async def get_subtask_output(self, task_id: str, subtask_id: str) -> Optional[Dict[str, Any]]:
        key = self._task_key(task_id, f"subtask:{subtask_id}")

        client = await self._get_client()
        if client:
            try:
                val = await client.get(key)
                if val:
                    return json.loads(val)
                return None
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        item = self._local_fallback.get(key)
        if item:
            val, exp = item
            if exp is None or time.time() < exp:
                self._update_access_time(key)
                return json.loads(val)
            else:
                self._local_fallback.pop(key, None)
                self._fallback_access_times.pop(key, None)
        return None

    # --- Retry Counters ---

    async def increment_retry(self, task_id: str, subtask_id: str) -> int:
        key = self._task_key(task_id, f"retry:{subtask_id}")

        client = await self._get_client()
        if client:
            try:
                count = await client.incr(key)
                await client.expire(key, self.default_ttl)
                return count
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        curr, exp = self._local_fallback.get(key, ("0", time.time() + self.default_ttl))
        new_val = int(curr) + 1
        self._local_fallback[key] = (str(new_val), time.time() + self.default_ttl)
        self._update_access_time(key)
        self._check_fallback_size()
        return new_val

    async def get_retry_count(self, task_id: str, subtask_id: str) -> int:
        key = self._task_key(task_id, f"retry:{subtask_id}")

        client = await self._get_client()
        if client:
            try:
                val = await client.get(key)
                return int(val) if val else 0
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        curr, _ = self._local_fallback.get(key, ("0", None))
        if key in self._local_fallback:
            self._update_access_time(key)
        return int(curr)

    # --- Distributed Locks ---

    async def acquire_lock(self, lock_name: str, timeout_s: float = 10.0) -> bool:
        key = f"bennie:lock:{lock_name}"

        client = await self._get_client()
        if client:
            try:
                res = await client.set(key, "1", nx=True, ex=int(timeout_s))
                return bool(res)
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        # In-memory lock fallback
        now = time.time()
        existing = self._local_fallback.get(key)
        if existing and existing[1] and now < existing[1]:
            return False
        self._local_fallback[key] = ("1", now + timeout_s)
        self._update_access_time(key)
        self._check_fallback_size()
        return True

    async def release_lock(self, lock_name: str) -> None:
        key = f"bennie:lock:{lock_name}"

        client = await self._get_client()
        if client:
            try:
                await client.delete(key)
                return
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        self._local_fallback.pop(key, None)

    # --- Cancellation & Pending Approvals ---

    async def set_cancellation_signal(self, task_id: str) -> None:
        key = self._task_key(task_id, "cancel")

        client = await self._get_client()
        if client:
            try:
                await client.set(key, "1", ex=self.default_ttl)
                return
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        self._local_fallback[key] = ("1", time.time() + self.default_ttl)

    async def is_cancelled(self, task_id: str) -> bool:
        key = self._task_key(task_id, "cancel")

        client = await self._get_client()
        if client:
            try:
                val = await client.get(key)
                return val == "1"
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        item = self._local_fallback.get(key)
        return item is not None and item[0] == "1"

    async def set_pending_approval(self, task_id: str, approval_data: Dict[str, Any]) -> None:
        key = self._task_key(task_id, "pending_approval")
        serialized = json.dumps(approval_data)

        client = await self._get_client()
        if client:
            try:
                await client.set(key, serialized, ex=self.default_ttl)
                return
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        self._local_fallback[key] = (serialized, time.time() + self.default_ttl)

    async def get_pending_approval(self, task_id: str) -> Optional[Dict[str, Any]]:
        key = self._task_key(task_id, "pending_approval")

        client = await self._get_client()
        if client:
            try:
                val = await client.get(key)
                if val:
                    return json.loads(val)
                return None
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        item = self._local_fallback.get(key)
        if item:
            val, exp = item
            if exp is None or time.time() < exp:
                return json.loads(val)
        return None

    # --- User-Scoped Cleanup & Deletion Propagation ---

    async def clear_task_memory(self, task_id: str) -> int:
        """Deletes all Redis keys associated with a task."""
        deleted_count = 0
        prefix = f"bennie:task:{task_id}:*"

        client = await self._get_client()
        if client:
            try:
                keys = await client.keys(prefix)
                if keys:
                    deleted_count = await client.delete(*keys)
            except (ConnectionError, TimeoutError):
                self._is_connected = False

        # Clear in-memory fallback
        local_keys = [k for k in self._local_fallback if k.startswith(f"bennie:task:{task_id}:")]
        for k in local_keys:
            self._local_fallback.pop(k, None)
            deleted_count += 1

        return deleted_count

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
            self._is_connected = False
