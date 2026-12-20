"""
Resource Monitor for M1 8GB Unified Memory Target.

Provides read-only telemetry for process RSS, Redis memory, ChromaDB storage,
and Ollama model memory usage.
Separated from enforcement layer (M1ResourceEnforcer) for clean separation of concerns.
"""
import asyncio
import logging
import os
import resource
import time
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx

logger = logging.getLogger("bennie.core.resource_monitor")


class MemoryPressureLevel(str, Enum):
    """Memory pressure levels based on RSS thresholds."""
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


@dataclass
class ResourceSnapshot:
    """Immutable snapshot of system resource usage at a point in time."""
    timestamp: float
    process_rss_mb: float
    redis_mb: float
    chromadb_mb: float
    ollama_models_mb: float
    available_mb: float
    pressure_level: MemoryPressureLevel
    browser_contexts_active: int
    tabs_active: int
    resident_models: List[str]
    db_connections_active: int


class M1ResourceMonitor:
    """
    Monitors real resource utilization on Apple Silicon (M1) hardware:
    Process RSS, Redis memory allocation, ChromaDB persistent storage footprint,
    and Ollama model memory usage.

    This class provides READ-ONLY telemetry. For enforcement, use M1ResourceEnforcer.
    """

    # Pressure thresholds as fraction of max_process_rss_mb (default 6000MB)
    PRESSURE_THRESHOLDS = {
        MemoryPressureLevel.LOW: 0.5,      # < 50% of max (3GB)
        MemoryPressureLevel.MEDIUM: 0.75,  # < 75% of max (4.5GB)
        MemoryPressureLevel.HIGH: 0.9,     # < 90% of max (5.4GB)
        MemoryPressureLevel.CRITICAL: 1.0, # >= 100% of max (6GB)
    }

    DEFAULT_MAX_RSS_MB = 6000

    # Ollama model memory estimates (MB) - used when actual memory not available
    OLLAMA_MODEL_ESTIMATES = {
        "qwen2.5:3b": 2048,
        "qwen2.5vl:3b": 3200,
        "nomic-embed-text": 512,
        "qwen2.5:1.5b": 1024,
    }

    @staticmethod
    def get_process_memory_mb() -> float:
        """Returns the process maximum resident set size (RSS) in megabytes."""
        # On macOS, ru_maxrss is in bytes
        rusage = resource.getrusage(resource.RUSAGE_SELF)
        rss_bytes = rusage.ru_maxrss
        return round(rss_bytes / (1024.0 * 1024.0), 2)

    @staticmethod
    async def get_redis_memory_info(redis_url: Optional[str] = None) -> Dict[str, Any]:
        """Queries Redis server for real memory usage and fragmentation."""
        import redis.asyncio as aioredis
        url = redis_url or os.getenv("BENNIE_REDIS_URL", "redis://localhost:6379/0")
        try:
            client = aioredis.from_url(url, decode_responses=True)
            info = await client.info(section="memory")
            await client.aclose()
            return {
                "connected": True,
                "used_memory_human": info.get("used_memory_human", "0B"),
                "used_memory_peak_human": info.get("used_memory_peak_human", "0B"),
                "mem_fragmentation_ratio": info.get("mem_fragmentation_ratio", 1.0),
                "maxmemory_human": info.get("maxmemory_human", "unlimited"),
            }
        except Exception as exc:
            return {"connected": False, "error": str(exc)}

    @staticmethod
    def get_chromadb_footprint(chroma_dir: Optional[Path] = None) -> Dict[str, Any]:
        """Calculates total disk storage utilized by local persistent ChromaDB."""
        target = chroma_dir or Path("data/chromadb")
        if not target.exists():
            return {"exists": False, "total_mb": 0.0, "file_count": 0}

        total_bytes = 0
        file_count = 0
        for p in target.glob("**/*"):
            if p.is_file():
                total_bytes += p.stat().st_size
                file_count += 1

        return {
            "exists": True,
            "path": str(target),
            "total_mb": round(total_bytes / (1024.0 * 1024.0), 2),
            "file_count": file_count,
        }

    @classmethod
    async def get_ollama_models_memory(cls, ollama_url: Optional[str] = None) -> Dict[str, Any]:
        """
        Query Ollama for currently loaded models and their memory usage.

        Returns dict with:
        - loaded_models: List of model names currently in memory
        - total_mb: Estimated total memory used by loaded models
        - models_detail: List of {name, size_mb, loaded} for each model
        """
        url = (ollama_url or os.getenv("BENNIE_OLLAMA_URL", "http://127.0.0.1:11434")).rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{url}/api/tags")
                if resp.status_code != 200:
                    return {"connected": False, "error": f"HTTP {resp.status_code}", "total_mb": 0.0, "loaded_models": []}

                models_data = resp.json().get("models", [])

                # Check which models are currently loaded using /api/ps
                loaded_resp = await client.get(f"{url}/api/ps")
                loaded_names = set()
                if loaded_resp.status_code == 200:
                    loaded_models = loaded_resp.json().get("models", [])
                    loaded_names = {m.get("name", "").split(":")[0] for m in loaded_models}

                total_mb = 0.0
                models_detail = []
                loaded_models_list = []

                for m in models_data:
                    name = m.get("name", "")
                    size_bytes = m.get("size", 0)
                    size_mb = round(size_bytes / (1024.0 * 1024.0), 2)
                    base_name = name.split(":")[0] if ":" in name else name
                    is_loaded = base_name in loaded_names or name in loaded_names

                    if is_loaded:
                        # Use actual size from Ollama, fallback to estimate
                        actual_mb = size_mb if size_mb > 0 else cls.OLLAMA_MODEL_ESTIMATES.get(name, 0)
                        total_mb += actual_mb
                        loaded_models_list.append(name)

                    models_detail.append({
                        "name": name,
                        "size_mb": size_mb,
                        "loaded": is_loaded,
                    })

                return {
                    "connected": True,
                    "total_mb": total_mb,
                    "loaded_models": loaded_models_list,
                    "models_detail": models_detail,
                }
        except Exception as exc:
            logger.debug(f"Ollama memory query failed: {exc}")
            return {"connected": False, "error": str(exc), "total_mb": 0.0, "loaded_models": []}

    @classmethod
    def get_memory_pressure_level(cls, max_rss_mb: Optional[int] = None) -> MemoryPressureLevel:
        """
        Calculate memory pressure level based on current process RSS.

        Args:
            max_rss_mb: Maximum RSS threshold in MB (default: 6000MB for M1 8GB)

        Returns:
            MemoryPressureLevel: 'low' | 'medium' | 'high' | 'critical'
        """
        rss_mb = cls.get_process_memory_mb()
        max_rss = max_rss_mb or cls.DEFAULT_MAX_RSS_MB
        ratio = rss_mb / max_rss if max_rss > 0 else 0

        if ratio >= cls.PRESSURE_THRESHOLDS[MemoryPressureLevel.CRITICAL]:
            return MemoryPressureLevel.CRITICAL
        elif ratio >= cls.PRESSURE_THRESHOLDS[MemoryPressureLevel.HIGH]:
            return MemoryPressureLevel.HIGH
        elif ratio >= cls.PRESSURE_THRESHOLDS[MemoryPressureLevel.MEDIUM]:
            return MemoryPressureLevel.MEDIUM
        else:
            return MemoryPressureLevel.LOW

    @classmethod
    def _parse_memory_human(cls, human: str) -> float:
        """Parse human-readable memory string to MB."""
        human = human.strip().upper()
        if human.endswith("GB") or human.endswith("G"):
            return float(human[:-2].strip()) * 1024
        elif human.endswith("MB") or human.endswith("M"):
            return float(human[:-2].strip())
        elif human.endswith("KB") or human.endswith("K"):
            return float(human[:-2].strip()) / 1024
        elif human.endswith("B"):
            return float(human[:-1].strip()) / (1024 * 1024)
        return 0.0

    @classmethod
    async def get_full_snapshot(
        cls,
        max_rss_mb: Optional[int] = None,
        browser_contexts_active: int = 0,
        tabs_active: int = 0,
        resident_models: Optional[List[str]] = None,
        db_connections_active: int = 0,
        ollama_url: Optional[str] = None,
    ) -> ResourceSnapshot:
        """
        Aggregates unified memory telemetry across all storage layers.

        Args:
            max_rss_mb: Maximum RSS threshold for pressure calculation
            browser_contexts_active: Number of active browser contexts
            tabs_active: Total number of active tabs across all contexts
            resident_models: List of currently loaded model names (deprecated, use ollama query)
            db_connections_active: Number of active database connections
            ollama_url: Ollama API URL for querying loaded models

        Returns:
            ResourceSnapshot with complete telemetry
        """
        proc_mb = cls.get_process_memory_mb()
        redis_info = await cls.get_redis_memory_info()
        chroma_info = cls.get_chromadb_footprint()
        ollama_info = await cls.get_ollama_models_memory(ollama_url)

        redis_mb = 0.0
        if redis_info.get("connected"):
            used = redis_info.get("used_memory_human", "0B")
            redis_mb = cls._parse_memory_human(used)

        chromadb_mb = chroma_info.get("total_mb", 0.0)
        ollama_models_mb = ollama_info.get("total_mb", 0.0)

        # Available memory (8GB total - process RSS - ollama models)
        total_system_mb = 8192  # M1 8GB unified memory
        available_mb = max(0, total_system_mb - proc_mb - ollama_models_mb)

        # Use ollama loaded models if resident_models not explicitly provided
        if resident_models is None:
            resident_models = ollama_info.get("loaded_models", [])

        pressure_level = cls.get_memory_pressure_level(max_rss_mb)

        return ResourceSnapshot(
            timestamp=time.time(),
            process_rss_mb=proc_mb,
            redis_mb=redis_mb,
            chromadb_mb=chromadb_mb,
            ollama_models_mb=ollama_models_mb,
            available_mb=available_mb,
            pressure_level=pressure_level,
            browser_contexts_active=browser_contexts_active,
            tabs_active=tabs_active,
            resident_models=resident_models,
            db_connections_active=db_connections_active,
        )

    # Backward compatibility - returns dict format
    @classmethod
    async def get_full_snapshot_dict(cls) -> Dict[str, Any]:
        """Legacy method returning dict format for backward compatibility."""
        proc_mb = cls.get_process_memory_mb()
        redis_info = await cls.get_redis_memory_info()
        chroma_info = cls.get_chromadb_footprint()
        ollama_info = await cls.get_ollama_models_memory()

        return {
            "process_rss_mb": proc_mb,
            "redis_memory": redis_info,
            "chroma_storage": chroma_info,
            "ollama_models": ollama_info,
            "hardware_target": "MacBook Air M1 (8GB Unified Memory)",
            "concurrency_policy": "Bounded 1-2 workers, lazy service startup",
        }