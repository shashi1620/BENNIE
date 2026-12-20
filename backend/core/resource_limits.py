"""
Resource Enforcement Layer for M1 8GB Unified Memory Target.

Provides hard limits, memory pressure detection, and shed handlers
for graceful degradation under resource constraints.
"""
import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable, Awaitable, Dict, List, Optional, Literal

from backend.core.resource_monitor import M1ResourceMonitor, ResourceSnapshot, MemoryPressureLevel

logger = logging.getLogger("bennie.core.resource_limits")


class EnforcementAction(str, Enum):
    """Possible enforcement actions."""
    ALLOW = "allow"
    REJECT = "reject"
    SHED = "shed"
    THROTTLE = "throttle"


@dataclass
class ResourceLimitsConfig:
    """Configuration for all hard resource limits."""
    # Process limits
    max_process_rss_mb: int = 6000

    # Redis limits
    max_redis_mb: int = 500

    # ChromaDB limits
    max_chromadb_mb: int = 1000
    max_vectors: int = 100000

    # Browser limits
    max_browser_contexts: int = 3
    max_tabs_per_context: int = 5
    max_screenshot_size_mb: float = 1.0
    screenshot_format: str = "jpeg"
    screenshot_quality: int = 75
    viewport_max_width: int = 1280
    viewport_max_height: int = 800
    max_js_heap_mb: int = 500
    context_ttl_seconds: int = 3600

    # Perception limits
    perception_frequency: int = 3  # Run vision every N steps
    screenshot_sampling_interval: int = 5  # Capture screenshot every N steps

    # Task limits
    max_concurrent_tasks: int = 3
    max_steps_before_checkpoint: int = 10

    # Model limits
    model_context_min_tokens: int = 50
    model_context_max_tokens: int = 4000

    # Worker limits
    worker_max_memory_mb: int = 6000
    task_memory_limit_mb: int = 2000

    # Database pool limits
    db_pool_max_size: int = 5
    db_pool_timeout: int = 30

    # Feature flags
    enable_resource_enforcement: bool = True
    deterministic_first: bool = True
    vision_gating: bool = True
    model_lru_eviction: bool = True

    # Model memory estimates (in MB)
    model_memory_estimates: Dict[str, int] = field(default_factory=lambda: {
        "qwen2.5:3b": 2048,
        "qwen2.5vl:3b": 2048,
        "nomic-embed-text": 512,
        "qwen2.5:1.5b": 1024,
    })

    @classmethod
    def from_env(cls) -> "ResourceLimitsConfig":
        """Create config from environment variables with defaults."""
        return cls(
            max_process_rss_mb=int(os.getenv("RESOURCE_MAX_RSS_MB", "6000")),
            max_redis_mb=int(os.getenv("RESOURCE_MAX_REDIS_MB", "500")),
            max_chromadb_mb=int(os.getenv("RESOURCE_MAX_CHROMADB_MB", "1000")),
            max_browser_contexts=int(os.getenv("RESOURCE_MAX_BROWSER_CONTEXTS", "3")),
            max_tabs_per_context=int(os.getenv("RESOURCE_MAX_TABS_PER_CONTEXT", "5")),
            max_screenshot_size_mb=float(os.getenv("RESOURCE_MAX_SCREENSHOT_MB", "1.0")),
            perception_frequency=int(os.getenv("RESOURCE_PERCEPTION_FREQUENCY", "3")),
            screenshot_sampling_interval=int(os.getenv("RESOURCE_SCREENSHOT_INTERVAL", "5")),
            max_concurrent_tasks=int(os.getenv("RESOURCE_MAX_CONCURRENT_TASKS", "3")),
            worker_max_memory_mb=int(os.getenv("RESOURCE_WORKER_MAX_MB", "6000")),
            task_memory_limit_mb=int(os.getenv("RESOURCE_TASK_LIMIT_MB", "2000")),
            db_pool_max_size=int(os.getenv("RESOURCE_DB_POOL_MAX", "5")),
            model_context_min_tokens=int(os.getenv("RESOURCE_MODEL_CTX_MIN", "50")),
            model_context_max_tokens=int(os.getenv("RESOURCE_MODEL_CTX_MAX", "4000")),
            enable_resource_enforcement=os.getenv("RESOURCE_ENABLE_ENFORCEMENT", "true").lower() in ("true", "1", "yes"),
            deterministic_first=os.getenv("RESOURCE_DETERMINISTIC_FIRST", "true").lower() in ("true", "1", "yes"),
            vision_gating=os.getenv("RESOURCE_VISION_GATING", "true").lower() in ("true", "1", "yes"),
            model_lru_eviction=os.getenv("RESOURCE_MODEL_LRU", "true").lower() in ("true", "1", "yes"),
        )


@dataclass
class EnforcementResult:
    """Result of resource enforcement check."""
    allowed: bool
    reason: str
    pressure_level: MemoryPressureLevel
    current_usage: ResourceSnapshot
    limits: ResourceLimitsConfig
    action: EnforcementAction = EnforcementAction.ALLOW


# Global config instance
_GLOBAL_CONFIG: Optional[ResourceLimitsConfig] = None


def get_resource_limits_config() -> ResourceLimitsConfig:
    """Get or create global resource limits configuration."""
    global _GLOBAL_CONFIG
    if _GLOBAL_CONFIG is None:
        _GLOBAL_CONFIG = ResourceLimitsConfig.from_env()
    return _GLOBAL_CONFIG


def set_resource_limits_config(config: ResourceLimitsConfig) -> None:
    """Set global resource limits configuration (for testing)."""
    global _GLOBAL_CONFIG
    _GLOBAL_CONFIG = config


class M1ResourceEnforcer(M1ResourceMonitor):
    """
    Extends M1ResourceMonitor with enforcement capabilities.

    Adds:
    - Hard limit enforcement with EnforcementResult
    - Memory pressure level calculation
    - Shed handler registry for modules to register cleanup callbacks
    - Integration with task runner, browser manager, model router, memory systems
    """

    # Pressure thresholds as fraction of max_process_rss_mb
    PRESSURE_THRESHOLDS = {
        MemoryPressureLevel.LOW: 0.5,      # < 50% of max (3GB)
        MemoryPressureLevel.MEDIUM: 0.75,  # < 75% of max (4.5GB)
        MemoryPressureLevel.HIGH: 0.9,     # < 90% of max (5.4GB)
        MemoryPressureLevel.CRITICAL: 1.0, # >= 100% of max (6GB)
    }

    def __init__(self, config: Optional[ResourceLimitsConfig] = None):
        self.config = config or get_resource_limits_config()
        self._shed_handlers: Dict[str, Callable[[MemoryPressureLevel], Awaitable[None]]] = {}
        self._handler_lock = asyncio.Lock()
        self._last_snapshot: Optional[ResourceSnapshot] = None
        self._snapshot_lock = asyncio.Lock()

        # Track resident models for LRU eviction
        self._resident_models: List[str] = []
        self._model_access_times: Dict[str, float] = {}
        self._model_lock = asyncio.Lock()

        # Track browser contexts for LRU eviction
        self._browser_contexts: Dict[str, Dict[str, Any]] = {}  # session_id -> {created, last_access, tabs}
        self._browser_lock = asyncio.Lock()

    def get_memory_pressure_level(self) -> MemoryPressureLevel:
        """
        Calculate memory pressure level based on current process RSS.

        Returns:
            MemoryPressureLevel: 'low' | 'medium' | 'high' | 'critical'
        """
        rss_mb = self.get_process_memory_mb()
        max_rss = self.config.max_process_rss_mb
        ratio = rss_mb / max_rss if max_rss > 0 else 0

        if ratio >= self.PRESSURE_THRESHOLDS[MemoryPressureLevel.CRITICAL]:
            return MemoryPressureLevel.CRITICAL
        elif ratio >= self.PRESSURE_THRESHOLDS[MemoryPressureLevel.HIGH]:
            return MemoryPressureLevel.HIGH
        elif ratio >= self.PRESSURE_THRESHOLDS[MemoryPressureLevel.MEDIUM]:
            return MemoryPressureLevel.MEDIUM
        else:
            return MemoryPressureLevel.LOW

    async def get_full_snapshot_async(self) -> ResourceSnapshot:
        """Get complete resource snapshot with pressure level (async version)."""
        # Call parent classmethod directly with our instance's config
        snapshot = await M1ResourceMonitor.get_full_snapshot(
            max_rss_mb=self.config.max_process_rss_mb,
            browser_contexts_active=0,  # Will be updated below
            tabs_active=0,
            resident_models=None,
            db_connections_active=0,
            ollama_url=os.getenv("BENNIE_OLLAMA_URL", "http://127.0.0.1:11434"),
        )

        # Update with enforcer-tracked browser contexts and models
        async with self._browser_lock:
            browser_contexts_active = len(self._browser_contexts)
            tabs_active = sum(len(ctx.get("tabs", {})) for ctx in self._browser_contexts.values())

        async with self._model_lock:
            resident_models = list(self._resident_models)

        # DB connections (would need integration with postgres.py)
        db_connections_active = 0  # Placeholder

        # Return updated snapshot with enforcer data
        return ResourceSnapshot(
            timestamp=snapshot.timestamp,
            process_rss_mb=snapshot.process_rss_mb,
            redis_mb=snapshot.redis_mb,
            chromadb_mb=snapshot.chromadb_mb,
            ollama_models_mb=snapshot.ollama_models_mb,
            available_mb=snapshot.available_mb,
            pressure_level=snapshot.pressure_level,
            browser_contexts_active=browser_contexts_active,
            tabs_active=tabs_active,
            resident_models=resident_models,
            db_connections_active=db_connections_active,
        )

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

    def enforce_limits(self) -> EnforcementResult:
        """
        Check all resource limits and return enforcement result.

        This is the main entry point for enforcement checks (sync version).
        For full snapshot with Ollama models, use async version.
        """
        # Use sync snapshot for quick checks
        proc_mb = self.get_process_memory_mb()
        pressure_level = self.get_memory_pressure_level()

        # Build current usage snapshot (sync version)
        redis_info = {"connected": False, "used_memory_human": "0B"}
        chroma_info = self.get_chromadb_footprint()

        current_usage = ResourceSnapshot(
            timestamp=time.time(),
            process_rss_mb=proc_mb,
            redis_mb=0.0,
            chromadb_mb=chroma_info.get("total_mb", 0.0),
            ollama_models_mb=0.0,  # Sync version can't query Ollama
            available_mb=max(0, 8192 - proc_mb),
            pressure_level=pressure_level,
            browser_contexts_active=0,
            tabs_active=0,
            resident_models=[],
            db_connections_active=0,
        )

        # Check hard limits
        if proc_mb > self.config.max_process_rss_mb:
            return EnforcementResult(
                allowed=False,
                reason=f"Process RSS {proc_mb:.1f}MB exceeds limit {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=current_usage,
                limits=self.config,
                action=EnforcementAction.REJECT,
            )

        if current_usage.chromadb_mb > self.config.max_chromadb_mb:
            return EnforcementResult(
                allowed=False,
                reason=f"ChromaDB {current_usage.chromadb_mb:.1f}MB exceeds limit {self.config.max_chromadb_mb}MB",
                pressure_level=pressure_level,
                current_usage=current_usage,
                limits=self.config,
                action=EnforcementAction.SHED,
            )

        # Check browser limits
        # (async checks would need to be done separately)

        # Determine action based on pressure level
        if pressure_level == MemoryPressureLevel.CRITICAL:
            return EnforcementResult(
                allowed=False,
                reason=f"Critical memory pressure: RSS {proc_mb:.1f}MB / {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=current_usage,
                limits=self.config,
                action=EnforcementAction.SHED,
            )
        elif pressure_level == MemoryPressureLevel.HIGH:
            return EnforcementResult(
                allowed=True,
                reason=f"High memory pressure: RSS {proc_mb:.1f}MB / {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=current_usage,
                limits=self.config,
                action=EnforcementAction.THROTTLE,
            )

        return EnforcementResult(
            allowed=True,
            reason="Within limits",
            pressure_level=pressure_level,
            current_usage=current_usage,
            limits=self.config,
            action=EnforcementAction.ALLOW,
        )

    async def enforce_limits_async(self) -> EnforcementResult:
        """
        Check all resource limits with full async snapshot including Ollama models.
        This is the main entry point for enforcement checks with complete telemetry.
        """
        snapshot = await self.get_full_snapshot_async()
        pressure_level = snapshot.pressure_level
        proc_mb = snapshot.process_rss_mb

        # Check hard limits
        if proc_mb > self.config.max_process_rss_mb:
            return EnforcementResult(
                allowed=False,
                reason=f"Process RSS {proc_mb:.1f}MB exceeds limit {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.REJECT,
            )

        if snapshot.chromadb_mb > self.config.max_chromadb_mb:
            return EnforcementResult(
                allowed=False,
                reason=f"ChromaDB {snapshot.chromadb_mb:.1f}MB exceeds limit {self.config.max_chromadb_mb}MB",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.SHED,
            )

        # Check browser limits
        if snapshot.browser_contexts_active > self.config.max_browser_contexts:
            return EnforcementResult(
                allowed=False,
                reason=f"Browser contexts {snapshot.browser_contexts_active} exceeds limit {self.config.max_browser_contexts}",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.REJECT,
            )

        # Determine action based on pressure level with total memory (process + ollama)
        total_mb = proc_mb + snapshot.ollama_models_mb
        if pressure_level == MemoryPressureLevel.CRITICAL:
            return EnforcementResult(
                allowed=False,
                reason=f"Critical memory pressure: total {total_mb:.1f}MB (process {proc_mb:.1f}MB + ollama {snapshot.ollama_models_mb:.1f}MB) / {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.SHED,
            )
        elif pressure_level == MemoryPressureLevel.HIGH:
            return EnforcementResult(
                allowed=True,
                reason=f"High memory pressure: total {total_mb:.1f}MB (process {proc_mb:.1f}MB + ollama {snapshot.ollama_models_mb:.1f}MB) / {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.THROTTLE,
            )
        elif pressure_level == MemoryPressureLevel.MEDIUM:
            return EnforcementResult(
                allowed=True,
                reason=f"Medium memory pressure: total {total_mb:.1f}MB (process {proc_mb:.1f}MB + ollama {snapshot.ollama_models_mb:.1f}MB) / {self.config.max_process_rss_mb}MB",
                pressure_level=pressure_level,
                current_usage=snapshot,
                limits=self.config,
                action=EnforcementAction.THROTTLE,
            )

        return EnforcementResult(
            allowed=True,
            reason=f"Within limits: total {total_mb:.1f}MB / {self.config.max_process_rss_mb}MB",
            pressure_level=pressure_level,
            current_usage=snapshot,
            limits=self.config,
            action=EnforcementAction.ALLOW,
        )

    def should_shed_load(self) -> bool:
        """Check if load shedding should be triggered."""
        return self.get_memory_pressure_level() in (MemoryPressureLevel.HIGH, MemoryPressureLevel.CRITICAL)

    async def register_shed_handler(
        self,
        name: str,
        handler: Callable[[MemoryPressureLevel], Awaitable[None]]
    ) -> None:
        """Register a shed handler callback for a module."""
        async with self._handler_lock:
            self._shed_handlers[name] = handler
            logger.debug(f"Registered shed handler: {name}")

    async def unregister_shed_handler(self, name: str) -> None:
        """Unregister a shed handler."""
        async with self._handler_lock:
            self._shed_handlers.pop(name, None)
            logger.debug(f"Unregistered shed handler: {name}")

    async def trigger_shed_handlers(self, level: MemoryPressureLevel) -> None:
        """Call all registered shed handlers with the current pressure level."""
        async with self._handler_lock:
            handlers = dict(self._shed_handlers)

        for name, handler in handlers.items():
            try:
                logger.info(f"Triggering shed handler '{name}' for pressure level: {level.value}")
                await handler(level)
            except Exception as e:
                logger.error(f"Shed handler '{name}' failed: {e}")

    # --- Model tracking for LRU eviction ---

    async def track_model_load(self, model_name: str) -> None:
        """Track a model as loaded (resident in memory)."""
        async with self._model_lock:
            if model_name not in self._resident_models:
                self._resident_models.append(model_name)
            self._model_access_times[model_name] = time.time()
            logger.debug(f"Model loaded: {model_name}, resident: {self._resident_models}")

    async def track_model_access(self, model_name: str) -> None:
        """Update last access time for a model."""
        async with self._model_lock:
            self._model_access_times[model_name] = time.time()

    async def track_model_unload(self, model_name: str) -> None:
        """Track a model as unloaded."""
        async with self._model_lock:
            if model_name in self._resident_models:
                self._resident_models.remove(model_name)
            self._model_access_times.pop(model_name, None)
            logger.debug(f"Model unloaded: {model_name}, resident: {self._resident_models}")

    async def get_resident_models(self) -> List[str]:
        """Get list of currently resident models."""
        async with self._model_lock:
            return list(self._resident_models)

    async def get_lru_model(self) -> Optional[str]:
        """Get the least recently used model."""
        async with self._model_lock:
            if not self._model_access_times:
                return None
            return min(self._model_access_times.items(), key=lambda x: x[1])[0]

    async def evict_lru_model(self) -> Optional[str]:
        """Evict the least recently used model and return its name."""
        lru_model = await self.get_lru_model()
        if lru_model:
            await self.track_model_unload(lru_model)
            logger.info(f"Evicted LRU model: {lru_model}")
            return lru_model
        return None

    # --- Browser context tracking for LRU eviction ---

    async def track_context_create(self, session_id: str) -> bool:
        """Track browser context creation. Returns False if limit exceeded."""
        async with self._browser_lock:
            if len(self._browser_contexts) >= self.config.max_browser_contexts:
                # Try to evict LRU context
                lru_session = min(
                    self._browser_contexts.items(),
                    key=lambda x: x[1]["last_access"]
                )[0]
                await self._evict_context_internal(lru_session)

            self._browser_contexts[session_id] = {
                "created": time.time(),
                "last_access": time.time(),
                "tabs": {},
            }
            logger.debug(f"Browser context created: {session_id}, total: {len(self._browser_contexts)}")
            return True

    async def track_context_access(self, session_id: str) -> None:
        """Update last access time for a browser context."""
        async with self._browser_lock:
            if session_id in self._browser_contexts:
                self._browser_contexts[session_id]["last_access"] = time.time()

    async def track_tab_create(self, session_id: str, tab_index: int) -> bool:
        """Track tab creation within a context. Returns False if limit exceeded."""
        async with self._browser_lock:
            ctx = self._browser_contexts.get(session_id)
            if not ctx:
                return False

            if len(ctx["tabs"]) >= self.config.max_tabs_per_context:
                return False

            ctx["tabs"][tab_index] = {"created": time.time()}
            return True

    async def track_context_close(self, session_id: str) -> None:
        """Track browser context closure."""
        async with self._browser_lock:
            self._browser_contexts.pop(session_id, None)
            logger.debug(f"Browser context closed: {session_id}, remaining: {len(self._browser_contexts)}")

    async def _evict_context_internal(self, session_id: str) -> None:
        """Internal method to evict a browser context (must hold browser_lock)."""
        ctx = self._browser_contexts.pop(session_id, None)
        if ctx:
            logger.info(f"Evicted LRU browser context: {session_id}")
            # Note: actual browser cleanup would be triggered via shed handler

    async def get_lru_context(self) -> Optional[str]:
        """Get the least recently used browser context session ID."""
        async with self._browser_lock:
            if not self._browser_contexts:
                return None
            return min(
                self._browser_contexts.items(),
                key=lambda x: x[1]["last_access"]
            )[0]

    # --- Screenshot compression utility ---

    def compress_screenshot(self, image_data: bytes, format: str = "jpeg", quality: int = 75) -> bytes:
        """
        Compress screenshot to reduce memory footprint.

        Args:
            image_data: Raw image bytes (PNG typically)
            format: Output format ('jpeg' or 'webp')
            quality: JPEG/WebP quality (1-100)

        Returns:
            Compressed image bytes
        """
        try:
            from PIL import Image
            import io

            # Open image from bytes
            img = Image.open(io.BytesIO(image_data))

            # Resize if exceeds viewport limits
            max_w = self.config.viewport_max_width
            max_h = self.config.viewport_max_height
            if img.width > max_w or img.height > max_h:
                img.thumbnail((max_w, max_h), Image.Resampling.LANCZOS)

            # Convert to RGB if needed (for JPEG)
            if format == "jpeg" and img.mode in ("RGBA", "LA", "P"):
                background = Image.new("RGB", img.size, (255, 255, 255))
                if img.mode == "P":
                    img = img.convert("RGBA")
                background.paste(img, mask=img.split()[-1] if img.mode in ("RGBA", "LA") else None)
                img = background

            # Save compressed
            output = io.BytesIO()
            if format == "webp":
                img.save(output, format="WEBP", quality=quality, method=6)
            else:
                img.save(output, format="JPEG", quality=quality, optimize=True)

            compressed = output.getvalue()

            # Log compression ratio
            ratio = len(compressed) / len(image_data) if image_data else 0
            logger.debug(f"Screenshot compressed: {len(image_data)} -> {len(compressed)} bytes ({ratio:.1%})")

            return compressed

        except Exception as e:
            logger.warning(f"Screenshot compression failed, returning original: {e}")
            return image_data

    def get_screenshot_limits(self) -> Dict[str, Any]:
        """Get current screenshot size limits and format settings."""
        return {
            "max_size_mb": self.config.max_screenshot_size_mb,
            "format": self.config.screenshot_format,
            "quality": self.config.screenshot_quality,
            "viewport_max_width": self.config.viewport_max_width,
            "viewport_max_height": self.config.viewport_max_height,
        }

    # --- Context window adjustment utility ---

    def calculate_context_window(self, max_tokens: Optional[int] = None, min_tokens: Optional[int] = None) -> int:
        """
        Calculate dynamic context window based on memory pressure.

        Args:
            max_tokens: Maximum context tokens (default from config)
            min_tokens: Minimum context tokens (default from config)

        Returns:
            Adjusted context window size in tokens
        """
        pressure = self.get_memory_pressure_level()
        max_t = max_tokens or self.config.model_context_max_tokens
        min_t = min_tokens or self.config.model_context_min_tokens

        if pressure == MemoryPressureLevel.LOW:
            return max_t
        elif pressure == MemoryPressureLevel.MEDIUM:
            return max(min_t, max_t // 2)
        elif pressure == MemoryPressureLevel.HIGH:
            return max(min_t, max_t // 4)
        else:  # CRITICAL
            return min_t

    # --- Integration helpers ---

    async def check_task_admission(self) -> EnforcementResult:
        """Check if a new task can be admitted based on current resource state."""
        return self.enforce_limits()

    async def evaluate_pressure_and_shed(self) -> EnforcementResult:
        """
        Evaluate memory pressure and trigger appropriate shed handlers.

        This is the main entry point for the pressure policy. It:
        1. Gets the full resource snapshot
        2. Determines pressure level
        3. Triggers shed handlers based on pressure level
        4. Returns enforcement result with actions taken

        Pressure level actions:
        - LOW: No shed handlers, just monitor
        - MEDIUM: Trigger THROTTLE handlers (reduce context windows, compress screenshots)
        - HIGH: Trigger THROTTLE + SHED handlers (evict LRU browser context, reduce model context)
        - CRITICAL: Trigger all shed handlers (evict LRU model, close browser contexts, emergency cleanup)
        """
        snapshot = await self.get_full_snapshot_async()
        pressure_level = snapshot.pressure_level

        # Store snapshot for reference
        async with self._snapshot_lock:
            self._last_snapshot = snapshot

        # Trigger shed handlers based on pressure level
        if pressure_level == MemoryPressureLevel.MEDIUM:
            # MEDIUM: Throttle - reduce context windows, enable screenshot compression
            await self.trigger_shed_handlers(pressure_level)
            # Also trigger specific throttling handlers
            await self._apply_medium_pressure_mitigations()

        elif pressure_level == MemoryPressureLevel.HIGH:
            # HIGH: Throttle + Shed - evict LRU browser context, reduce model context
            await self.trigger_shed_handlers(pressure_level)
            await self._apply_high_pressure_mitigations()

        elif pressure_level == MemoryPressureLevel.CRITICAL:
            # CRITICAL: All shed handlers - evict LRU model, close browser contexts
            await self.trigger_shed_handlers(pressure_level)
            await self._apply_critical_pressure_mitigations()

        # Return enforcement result
        total_mb = snapshot.process_rss_mb + snapshot.ollama_models_mb
        return EnforcementResult(
            allowed=pressure_level != MemoryPressureLevel.CRITICAL,
            reason=f"Pressure level: {pressure_level.value}, total memory: {total_mb:.1f}MB",
            pressure_level=pressure_level,
            current_usage=snapshot,
            limits=self.config,
            action=self._pressure_to_action(pressure_level),
        )

    def _pressure_to_action(self, level: MemoryPressureLevel) -> EnforcementAction:
        """Map pressure level to enforcement action."""
        if level == MemoryPressureLevel.CRITICAL:
            return EnforcementAction.SHED
        elif level in (MemoryPressureLevel.HIGH, MemoryPressureLevel.MEDIUM):
            return EnforcementAction.THROTTLE
        return EnforcementAction.ALLOW

    async def _apply_medium_pressure_mitigations(self) -> None:
        """Apply mitigations for MEDIUM pressure level."""
        # Reduce context windows for models
        logger.info("MEDIUM pressure: Reducing model context windows")

        # Screenshot compression is already handled by BrowserManager when capturing
        # Dynamic context window adjustment will be picked up by ModelRouter

    async def _apply_high_pressure_mitigations(self) -> None:
        """Apply mitigations for HIGH pressure level."""
        logger.warning("HIGH pressure: Evicting LRU browser context and reducing resources")

        # Evict LRU browser context
        lru_context = await self.get_lru_context()
        if lru_context:
            logger.warning(f"HIGH pressure: Evicting LRU browser context {lru_context}")
            await self._evict_context_internal(lru_context)
            # Note: Actual browser cleanup triggered via shed handler registered by BrowserManager

        # Reduce model context windows more aggressively
        # This will be picked up by ModelRouter on next request

    async def _apply_critical_pressure_mitigations(self) -> None:
        """Apply mitigations for CRITICAL pressure level."""
        logger.error("CRITICAL pressure: Emergency resource shedding")

        # Evict LRU model
        lru_model = await self.get_lru_model()
        if lru_model:
            logger.error(f"CRITICAL pressure: Evicting LRU model {lru_model}")
            await self.evict_lru_model()
            # Note: Actual model unload triggered via shed handler registered by ModelRouter

        # Evict all browser contexts if needed
        async with self._browser_lock:
            for session_id in list(self._browser_contexts.keys()):
                logger.error(f"CRITICAL pressure: Force closing browser context {session_id}")
                await self._evict_context_internal(session_id)

        # Reduce model context to absolute minimum
        # This will be picked up by ModelRouter

    async def check_browser_admission(self, session_id: str) -> EnforcementResult:
        """Check if a new browser context/tab can be created."""
        async with self._browser_lock:
            contexts = len(self._browser_contexts)
            tabs = sum(len(ctx.get("tabs", {})) for ctx in self._browser_contexts.values())

            if contexts >= self.config.max_browser_contexts:
                return EnforcementResult(
                    allowed=False,
                    reason=f"Max browser contexts ({self.config.max_browser_contexts}) reached",
                    pressure_level=self.get_memory_pressure_level(),
                    current_usage=await self.get_full_snapshot_async(),
                    limits=self.config,
                    action=EnforcementAction.REJECT,
                )

            ctx = self._browser_contexts.get(session_id)
            if ctx and len(ctx.get("tabs", {})) >= self.config.max_tabs_per_context:
                return EnforcementResult(
                    allowed=False,
                    reason=f"Max tabs per context ({self.config.max_tabs_per_context}) reached",
                    pressure_level=self.get_memory_pressure_level(),
                    current_usage=await self.get_full_snapshot_async(),
                    limits=self.config,
                    action=EnforcementAction.REJECT,
                )

        return EnforcementResult(
            allowed=True,
            reason="Browser resources available",
            pressure_level=self.get_memory_pressure_level(),
            current_usage=await self.get_full_snapshot_async(),
            limits=self.config,
            action=EnforcementAction.ALLOW,
        )


# Global enforcer instance
_GLOBAL_ENFORCER: Optional[M1ResourceEnforcer] = None


def get_resource_enforcer() -> M1ResourceEnforcer:
    """Get or create global resource enforcer."""
    global _GLOBAL_ENFORCER
    if _GLOBAL_ENFORCER is None:
        _GLOBAL_ENFORCER = M1ResourceEnforcer()
    return _GLOBAL_ENFORCER


def set_resource_enforcer(enforcer: M1ResourceEnforcer) -> None:
    """Set global resource enforcer (for testing)."""
    global _GLOBAL_ENFORCER
    _GLOBAL_ENFORCER = enforcer