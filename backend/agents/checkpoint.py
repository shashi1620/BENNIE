import base64
import json
import logging
import os
import pickle
from typing import Any, Dict, Optional, Tuple

import redis
from langgraph.checkpoint.base import (
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    RunnableConfig,
)
from langgraph.checkpoint.memory import MemorySaver

logger = logging.getLogger("bennie.agents.checkpoint")

DEFAULT_CHECKPOINT_REDIS_URL = os.getenv(
    "BENNIE_CHECKPOINT_REDIS_URL",
    os.getenv("BENNIE_REDIS_URL", "redis://localhost:6379/0"),
)


class RedisSaver(MemorySaver):
    """
    Durable LangGraph checkpoint saver backed by Redis with automatic recovery across process restarts.
    Inherits from MemorySaver for in-memory execution efficiency and mirrors checkpoints to Redis.
    Checkpoints default to persistent (no TTL), ensuring immunity from silent volatile-lru eviction.
    Falls back gracefully to in-memory if Redis is offline or reaches maxmemory OOM.
    """

    def __init__(self, redis_url: Optional[str] = None, ttl_seconds: Optional[int] = None):
        super().__init__()
        self.redis_url = redis_url or DEFAULT_CHECKPOINT_REDIS_URL
        self.ttl_seconds = ttl_seconds
        self._redis_client: Optional[redis.Redis] = None
        self._redis_available = False
        self._init_redis()

    def _init_redis(self) -> None:
        try:
            self._redis_client = redis.from_url(
                self.redis_url,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
            )
            self._redis_client.ping()
            self._redis_available = True
            logger.info(f"RedisSaver connected to Redis at {self.redis_url}")
        except Exception as exc:
            self._redis_available = False
            logger.warning(f"RedisSaver cannot connect to Redis ({exc}). Operating in memory-only mode.")

    @property
    def is_durable(self) -> bool:
        """Returns True if checkpoints are durably stored in Redis, False if volatile in-memory fallback."""
        return bool(self._redis_available)

    @property
    def checkpoint_mode(self) -> str:
        """Returns 'durable_redis' or 'volatile_memory'."""
        return "durable_redis" if self._redis_available else "volatile_memory"

    def _redis_key(self, thread_id: str) -> str:
        return f"bennie:langgraph:checkpoint:{thread_id}"

    def _load_thread_from_redis(self, thread_id: str) -> None:
        """Hydrates in-memory storage from Redis for the given thread if available."""
        if not self._redis_available or not self._redis_client:
            return
        try:
            raw = self._redis_client.get(self._redis_key(thread_id))
            if raw:
                data = pickle.loads(raw)
                storage_data = data.get("storage", {})
                blobs_data = data.get("blobs", {})
                writes_data = data.get("writes", {})

                # Merge into in-memory storage
                if thread_id in storage_data:
                    self.storage[thread_id] = storage_data[thread_id]
                for k, v in blobs_data.items():
                    self.blobs[k] = v
                for k, v in writes_data.items():
                    self.writes[k] = v
                logger.debug(f"Hydrated checkpoints for thread '{thread_id}' from Redis.")
        except Exception as exc:
            logger.warning(f"Failed to load checkpoints from Redis for thread '{thread_id}': {exc}")

    def _sync_thread_to_redis(self, thread_id: str) -> None:
        """Mirrors thread state to Redis. Immune to volatile-lru eviction if ttl_seconds is None."""
        if not self._redis_available or not self._redis_client:
            return
        try:
            payload = {
                "storage": {thread_id: self.storage.get(thread_id, {})},
                "blobs": {k: v for k, v in self.blobs.items() if k[0] == thread_id},
                "writes": {k: v for k, v in self.writes.items() if k[0] == thread_id},
            }
            raw = pickle.dumps(payload)
            if self.ttl_seconds is not None:
                self._redis_client.set(self._redis_key(thread_id), raw, ex=self.ttl_seconds)
            else:
                self._redis_client.set(self._redis_key(thread_id), raw)
        except Exception as exc:
            logger.warning(f"Failed to persist checkpoint to Redis for thread '{thread_id}' (possible maxmemory OOM or network error): {exc}")

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        res = super().put(config, checkpoint, metadata, new_versions)
        thread_id = config["configurable"]["thread_id"]
        self._sync_thread_to_redis(thread_id)
        return res

    def get_tuple(self, config: RunnableConfig) -> Optional[CheckpointTuple]:
        thread_id = config["configurable"]["thread_id"]
        # If thread not present in memory, attempt hydration from Redis
        if thread_id not in self.storage:
            self._load_thread_from_redis(thread_id)
        return super().get_tuple(config)

    def delete_thread_checkpoints(self, thread_id: str) -> None:
        """Deletes checkpoint records for a thread in both memory and Redis."""
        self.storage.pop(thread_id, None)
        if self._redis_available and self._redis_client:
            try:
                self._redis_client.delete(self._redis_key(thread_id))
            except Exception as exc:
                logger.warning(f"Failed to delete Redis checkpoints for thread '{thread_id}': {exc}")


_global_checkpoint_saver: Optional[RedisSaver] = None


def get_checkpoint_saver() -> RedisSaver:
    global _global_checkpoint_saver
    if _global_checkpoint_saver is None:
        _global_checkpoint_saver = RedisSaver()
    return _global_checkpoint_saver


def get_checkpoint_status() -> Dict[str, Any]:
    saver = get_checkpoint_saver()
    return {
        "is_durable": saver.is_durable,
        "checkpoint_mode": saver.checkpoint_mode,
        "redis_url": saver.redis_url if saver.is_durable else None,
        "description": "Durable Redis Checkpointer" if saver.is_durable else "Volatile In-Memory Fallback Checkpointer",
    }
