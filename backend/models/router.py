import logging
import os
import time
from typing import Any, Dict, List, Optional

from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer, MemoryPressureLevel
from backend.models.provider import (
    APIModelProvider,
    BaseModelProvider,
    EmbeddingOllamaProvider,
    LocalHeuristicProvider,
    ModelDecision,
    OllamaProvider,
    ProviderHealthStatus,
    VisionOllamaProvider,
    get_embedding_provider,
    get_model_provider,
    get_vision_provider,
)
from backend.safety.security import SecurityGuard
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger(__name__)


class ModelRouter(BaseModelProvider):
    """
    Phase 8 capability- and health-aware model router.
    Keeps original primary (e.g. Ollama qwen2.5:3b) and fallback (LocalHeuristicProvider)
    available side by side with circuit-breaker failover and live telemetry.

    Resource-aware features:
    - Deterministic-first routing for simple tasks
    - Dynamic context window based on memory pressure
    - Model LRU eviction integration
    - Provider health checks and telemetry
    """

    def __init__(
        self,
        primary: Optional[BaseModelProvider] = None,
        fallback: Optional[BaseModelProvider] = None,
        policy: Optional[str] = None,
        circuit_failure_threshold: int = 2,
        deterministic_first: Optional[bool] = None,
    ):
        self.primary = primary
        self.fallback = fallback or LocalHeuristicProvider()
        self.policy = (policy or os.getenv("BENNIE_MODEL_ROUTING_POLICY", "auto")).lower()
        self.circuit_failure_threshold = circuit_failure_threshold
        self.consecutive_primary_failures = 0
        self.consecutive_fallback_uses = 0
        self.circuit_open = False
        self.stats: Dict[str, Any] = {
            "calls_by_provider": {},
            "fallbacks_triggered": 0,
            "last_selected_provider": None,
            "last_route_reason": None,
            "avg_primary_latency_ms": 0.0,
            "_primary_samples": 0,
            "deterministic_routes": 0,
            "context_window_adjustments": 0,
            "model_evictions": 0,
            "provider_health_checks": 0,
            "provider_unhealthy_count": 0,
        }

        # Resource enforcer integration for model LRU tracking
        self.resource_enforcer = get_resource_enforcer()
        self.deterministic_first = deterministic_first if deterministic_first is not None else settings.resource_deterministic_first

        # Register shed handlers for model management
        self._shed_handlers_registered = False

        # Telemetry
        self._tracer = get_tracer("bennie.models.router")

        # Vision and embedding providers (initialized lazily)
        self._vision_provider: Optional[VisionOllamaProvider] = None
        self._embedding_provider: Optional[EmbeddingOllamaProvider] = None

    @property
    def model_name(self) -> str:
        if self.primary is not None and self.policy != "fallback_only" and not self.circuit_open:
            return str(getattr(self.primary, "model_name", type(self.primary).__name__))
        return str(getattr(self.fallback, "model_name", "deterministic_local_heuristic"))

    def configure(
        self,
        policy: Optional[str] = None,
        reset_circuit: bool = False,
        primary: Optional[BaseModelProvider] = None,
    ) -> Dict[str, Any]:
        if policy in ("auto", "primary_only", "fallback_only"):
            self.policy = policy
        if primary is not None:
            self.primary = primary
        if reset_circuit:
            self.consecutive_primary_failures = 0
            self.circuit_open = False
        return self.get_status()

    async def _check_provider_health(self) -> Dict[str, ProviderHealthStatus]:
        """Check health of all configured providers."""
        health_results = {}

        if self.primary and hasattr(self.primary, 'health_check'):
            health = await self.primary.health_check()
            health_results[type(self.primary).__name__] = health
            self.stats["provider_health_checks"] += 1
            if not health.is_healthy:
                self.stats["provider_unhealthy_count"] += 1

        if self.fallback and hasattr(self.fallback, 'health_check'):
            health = await self.fallback.health_check()
            health_results[type(self.fallback).__name__] = health
            self.stats["provider_health_checks"] += 1
            if not health.is_healthy:
                self.stats["provider_unhealthy_count"] += 1

        return health_results

    def get_status(self) -> Dict[str, Any]:
        primary_health = getattr(self.primary, 'health', None) if self.primary else None
        fallback_health = getattr(self.fallback, 'health', None) if self.fallback else None

        return {
            "policy": self.policy,
            "primary_provider": type(self.primary).__name__ if self.primary else None,
            "primary_model": getattr(self.primary, "model_name", None) if self.primary else None,
            "primary_health": primary_health.model_dump() if primary_health else None,
            "fallback_provider": type(self.fallback).__name__,
            "fallback_model": getattr(self.fallback, "model_name", "deterministic_local_heuristic"),
            "fallback_health": fallback_health.model_dump() if fallback_health else None,
            "circuit_open": self.circuit_open,
            "consecutive_primary_failures": self.consecutive_primary_failures,
            "consecutive_fallback_uses": self.consecutive_fallback_uses,
            "calls_by_provider": dict(self.stats["calls_by_provider"]),
            "fallbacks_triggered": self.stats["fallbacks_triggered"],
            "last_selected_provider": self.stats["last_selected_provider"],
            "last_route_reason": self.stats["last_route_reason"],
            "avg_primary_latency_ms": round(self.stats["avg_primary_latency_ms"], 2),
            "deterministic_routes": self.stats["deterministic_routes"],
            "context_window_adjustments": self.stats["context_window_adjustments"],
            "model_evictions": self.stats["model_evictions"],
            "provider_health_checks": self.stats["provider_health_checks"],
            "provider_unhealthy_count": self.stats["provider_unhealthy_count"],
            "deterministic_first_enabled": self.deterministic_first,
        }

    def _record_call(self, label: str, reason: str) -> None:
        self.stats["calls_by_provider"][label] = self.stats["calls_by_provider"].get(label, 0) + 1
        self.stats["last_selected_provider"] = label
        self.stats["last_route_reason"] = reason

    def _estimate_complexity(self, dom_summary: str, history: List[Dict[str, Any]], step_index: int) -> str:
        """
        Estimate task complexity for deterministic-first routing.

        Returns: 'simple' | 'moderate' | 'complex'
        """
        # Simple tasks: short DOM, early steps, simple action patterns
        # Empty DOM is not "simple" - requires primary to analyze
        dom_length = len(dom_summary)
        history_length = len(history)

        if dom_length == 0:
            return "moderate"
        if dom_length < 500 and history_length < 3 and step_index < 5:
            return "simple"
        if dom_length < 2000 and history_length < 10 and step_index < 15:
            return "moderate"
        return "complex"

    def _get_dynamic_context_window(self, pressure_level: MemoryPressureLevel) -> int:
        """
        Calculate dynamic context window based on memory pressure.
        Higher pressure = smaller context window.
        """
        min_tokens = settings.resource_model_context_min_tokens
        max_tokens = settings.resource_model_context_max_tokens

        if pressure_level == MemoryPressureLevel.LOW:
            return max_tokens
        elif pressure_level == MemoryPressureLevel.MEDIUM:
            return max_tokens // 2
        elif pressure_level == MemoryPressureLevel.HIGH:
            return max_tokens // 4
        else:  # CRITICAL
            return min_tokens

    async def _maybe_evict_model(self, pressure_level: MemoryPressureLevel) -> None:
        """Evict LRU model if memory pressure is high and LRU eviction is enabled."""
        if not settings.resource_model_lru_eviction:
            return

        if pressure_level in (MemoryPressureLevel.HIGH, MemoryPressureLevel.CRITICAL):
            evicted = await self.resource_enforcer.evict_lru_model()
            if evicted:
                self.stats["model_evictions"] += 1

    async def _register_shed_handlers(self) -> None:
        """Register shed handlers with resource enforcer for model management."""
        if self._shed_handlers_registered:
            return

        async def model_shed_handler(level: MemoryPressureLevel):
            """Handle model resource shedding based on pressure level."""
            if level == MemoryPressureLevel.MEDIUM:
                # MEDIUM: Log and track - context window reduction happens dynamically
                logger.warning(f"ModelRouter shed handler: MEDIUM pressure - reducing context windows")

            elif level == MemoryPressureLevel.HIGH:
                # HIGH: Evict LRU model
                logger.warning(f"ModelRouter shed handler: HIGH pressure - evicting LRU model")
                evicted = await self.resource_enforcer.evict_lru_model()
                if evicted:
                    self.stats["model_evictions"] += 1
                    logger.warning(f"ModelRouter shed handler: Evicted LRU model {evicted}")
                else:
                    logger.warning(f"ModelRouter shed handler: No LRU model to evict")

            elif level == MemoryPressureLevel.CRITICAL:
                # CRITICAL: Evict all models if possible
                logger.error(f"ModelRouter shed handler: CRITICAL pressure - emergency model cleanup")
                # Try to evict multiple models
                for _ in range(3):
                    evicted = await self.resource_enforcer.evict_lru_model()
                    if evicted:
                        self.stats["model_evictions"] += 1
                        logger.error(f"ModelRouter shed handler: Evicted model {evicted}")
                    else:
                        break

        await self.resource_enforcer.register_shed_handler("model_router", model_shed_handler)
        self._shed_handlers_registered = True

    async def decide_next_action(
        self,
        goal: str,
        current_url: str,
        dom_summary: str,
        history: List[Dict[str, Any]],
        step_index: int,
        retry_count: int = 0,
        memory_context: Optional[List[str]] = None,
        page_text_snippet: str = "",
    ) -> ModelDecision:
        # WASP Instruction Hierarchy: Sanitize untrusted webpage content before model consumption
        # System prompt and goal are TRUSTED; webpage content is UNTRUSTED
        safe_page_text = page_text_snippet
        safe_dom_summary = dom_summary

        # Scan for prompt injection in webpage content
        is_suspicious, pattern = SecurityGuard.inspect_untrusted_text(page_text_snippet)
        if is_suspicious:
            self._record_call("security_guard", f"prompt_injection_blocked: {pattern}")
            safe_page_text = "[BLOCKED: Prompt injection detected in page text]"

        is_suspicious_dom, pattern_dom = SecurityGuard.inspect_untrusted_text(dom_summary)
        if is_suspicious_dom:
            self._record_call("security_guard", f"prompt_injection_blocked_dom: {pattern_dom}")
            safe_dom_summary = "[BLOCKED: Prompt injection detected in DOM]"

        # Check resource pressure for dynamic context window and model eviction
        pressure_level = self.resource_enforcer.get_memory_pressure_level()

        # Register shed handlers on first use
        await self._register_shed_handlers()

        # Maybe evict LRU model under pressure
        await self._maybe_evict_model(pressure_level)

        # Get dynamic context window based on pressure
        context_window = self._get_dynamic_context_window(pressure_level)
        if context_window != settings.resource_model_context_max_tokens:
            self.stats["context_window_adjustments"] += 1

        # Prefer Ollama for reasoning tasks - check if primary is Ollama and task is reasoning
        is_reasoning_task = self._is_reasoning_task(goal, history, step_index)
        prefer_ollama = (
            self.primary is not None
            and hasattr(self.primary, 'provider_name')
            and 'ollama' in getattr(self.primary, 'provider_name', '').lower()
            and is_reasoning_task
        )

        # Deterministic-first routing: use LocalHeuristicProvider for simple tasks
        # Skip deterministic-first if circuit is open (primary known unhealthy) or prefer_ollama
        if self.deterministic_first and self.primary is not None and not self.circuit_open and not prefer_ollama:
            complexity = self._estimate_complexity(safe_dom_summary, history, step_index)
            if complexity == "simple":
                self.stats["deterministic_routes"] += 1
                self.stats["fallbacks_triggered"] += 1
                self.consecutive_fallback_uses += 1
                if self.consecutive_fallback_uses >= self.circuit_failure_threshold:
                    self.circuit_open = True
                self._record_call(type(self.fallback).__name__, f"deterministic_first: complexity={complexity}")
                return await self.fallback.decide_next_action(
                    goal=goal,
                    current_url=current_url,
                    dom_summary=safe_dom_summary,
                    history=history,
                    step_index=step_index,
                    retry_count=retry_count,
                    memory_context=memory_context,
                    page_text_snippet=safe_page_text,
                )

        use_fallback_directly = (
            self.primary is None
            or self.policy == "fallback_only"
            or (self.policy == "auto" and self.circuit_open)
            or (self.policy == "auto" and retry_count >= 2)
        )
        if use_fallback_directly:
            reason = (
                "no_primary_configured"
                if self.primary is None
                else f"policy={self.policy}, circuit_open={self.circuit_open}, retry={retry_count}"
            )
            if self.primary is not None and self.policy == "auto":
                self.stats["fallbacks_triggered"] += 1
            self.consecutive_fallback_uses += 1
            if self.consecutive_fallback_uses >= self.circuit_failure_threshold:
                self.circuit_open = True
            self._record_call(type(self.fallback).__name__, reason)
            return await self._call_with_telemetry(
                self.fallback, goal, current_url, safe_dom_summary, history,
                step_index, retry_count, memory_context, safe_page_text,
                provider_label=type(self.fallback).__name__
            )

        # Check primary health before use (if it has health_check)
        if hasattr(self.primary, 'health_check'):
            health = await self.primary.health_check()
            if not health.is_healthy:
                logger.warning(f"Primary provider {type(self.primary).__name__} unhealthy: {health.last_error}")
                self.circuit_open = True
                self.stats["fallbacks_triggered"] += 1
                self._record_call(type(self.fallback).__name__, f"primary_unhealthy: {health.last_error}")
                return await self._call_with_telemetry(
                    self.fallback, goal, current_url, safe_dom_summary, history,
                    step_index, retry_count, memory_context, safe_page_text,
                    provider_label=type(self.fallback).__name__
                )

        # Call primary with telemetry
        return await self._call_with_telemetry(
            self.primary, goal, current_url, safe_dom_summary, history,
            step_index, retry_count, memory_context, safe_page_text,
            provider_label=type(self.primary).__name__
        )

    def _is_reasoning_task(self, goal: str, history: List[Dict[str, Any]], step_index: int) -> bool:
        """Determine if task requires reasoning/planning (vs simple navigation)."""
        goal_lower = goal.lower()
        # Planning/reasoning keywords
        reasoning_keywords = [
            "plan", "analyze", "compare", "research", "evaluate", "decide",
            "strategy", "reason", "think", "understand", "investigate",
            "find best", "compare options", "which", "what is", "how to"
        ]
        if any(kw in goal_lower for kw in reasoning_keywords):
            return True
        # Complex multi-step tasks
        if step_index > 3 and len(history) > 2:
            return True
        return False

    async def _call_with_telemetry(
        self,
        provider: BaseModelProvider,
        goal: str,
        current_url: str,
        dom_summary: str,
        history: List[Dict[str, Any]],
        step_index: int,
        retry_count: int,
        memory_context: Optional[List[str]],
        page_text_snippet: str,
        provider_label: str
    ) -> ModelDecision:
        """Call provider with telemetry recording."""
        with self._tracer.start_as_current_span("model_router_decide") as span:
            span.set_attribute("bennie.router.provider", provider_label)
            span.set_attribute("bennie.router.policy", self.policy)
            span.set_attribute("bennie.router.circuit_open", self.circuit_open)
            span.set_attribute("bennie.step.index", step_index)
            span.set_attribute("bennie.step.retry_count", retry_count)

            provider_model = getattr(provider, 'model_name', 'unknown')
            span.set_attribute("bennie.model.name", provider_model)

            t0 = time.perf_counter()
            try:
                decision = await provider.decide_next_action(
                    goal=goal,
                    current_url=current_url,
                    dom_summary=dom_summary,
                    history=history,
                    step_index=step_index,
                    retry_count=retry_count,
                    memory_context=memory_context,
                    page_text_snippet=page_text_snippet,
                )
                dt_ms = (time.perf_counter() - t0) * 1000.0

                # Update stats
                self.stats["calls_by_provider"][provider_label] = self.stats["calls_by_provider"].get(provider_label, 0) + 1
                self.stats["last_selected_provider"] = provider_label
                self.stats["last_route_reason"] = "success"

                if provider is self.primary:
                    n = self.stats["_primary_samples"]
                    self.stats["avg_primary_latency_ms"] = ((self.stats["avg_primary_latency_ms"] * n) + dt_ms) / (n + 1)
                    self.stats["_primary_samples"] = n + 1
                    self.consecutive_primary_failures = 0
                    self.consecutive_fallback_uses = 0
                    self.circuit_open = False

                span.set_attribute("bennie.router.latency_ms", dt_ms)
                span.set_attribute("bennie.router.action", decision.action.value)
                span.set_status(StatusCode.OK)

                return decision
            except Exception as exc:
                dt_ms = (time.perf_counter() - t0) * 1000.0
                self.consecutive_primary_failures += 1
                if self.consecutive_primary_failures >= self.circuit_failure_threshold:
                    self.circuit_open = True

                span.set_attribute("bennie.router.error", str(exc))
                span.set_attribute("bennie.router.latency_ms", dt_ms)
                span.set_status(StatusCode.ERROR, description=str(exc))

                if provider is self.primary and self.policy != "primary_only":
                    self.stats["fallbacks_triggered"] += 1
                    self._record_call(type(self.fallback).__name__, f"primary_error_fallback: {exc}")
                    return await self._call_with_telemetry(
                        self.fallback, goal, current_url, dom_summary, history,
                        step_index, retry_count, memory_context, page_text_snippet,
                        provider_label=type(self.fallback).__name__
                    )
                raise

    async def chat(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.0,
        max_tokens: int = 200,
    ) -> Dict[str, Any]:
        """
        Chat completion using the primary provider (Ollama).
        Delegates to the primary provider's chat endpoint.
        """
        if self.primary is None:
            # Fallback to local heuristic for simple responses
            return {
                "content": "Calculation completed using local reasoning.",
                "model": "local_heuristic",
                "provider": "LocalHeuristicProvider"
            }

        # Use primary provider's chat capability
        # OllamaProvider uses /api/chat, APIModelProvider uses /chat/completions
        if hasattr(self.primary, 'api_base') and hasattr(self.primary, 'model_name'):
            import httpx
            api_base = self.primary.api_base
            model_name = self.primary.model_name
            api_key = getattr(self.primary, 'api_key', '')

            headers = {"Content-Type": "application/json"}
            if api_key:
                headers["Authorization"] = f"Bearer {api_key}"

            payload = {
                "model": model_name,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }

            # Determine the correct endpoint and payload based on provider type
            # OllamaProvider (and its subclasses) use /api/chat with "stream": false
            # APIModelProvider uses /chat/completions (OpenAI-compatible)
            is_ollama = type(self.primary).__name__ in ("OllamaProvider", "VisionOllamaProvider")
            endpoint = "/api/chat" if is_ollama else "/chat/completions"
            if is_ollama:
                payload["stream"] = False

            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(f"{api_base}{endpoint}", headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                try:
                    if is_ollama:
                        # Ollama returns: {"message": {"content": "..."}, "done": true}
                        content = data["message"]["content"]
                    else:
                        # OpenAI-compatible returns: {"choices": [{"message": {"content": "..."}}]}
                        content = data["choices"][0]["message"]["content"]
                    return {
                        "content": content,
                        "model": model_name,
                        "provider": type(self.primary).__name__
                    }
                except (KeyError, IndexError, TypeError) as exc:
                    raise ValueError(f"Malformed provider envelope: {exc}") from exc

        # Fallback
        return {
            "content": "Calculation completed using local reasoning.",
            "model": "local_heuristic",
            "provider": "LocalHeuristicProvider"
        }


_GLOBAL_ROUTER: Optional[ModelRouter] = None


def get_routed_model_provider() -> ModelRouter:
    """Returns process-wide ModelRouter wrapping configured primary (e.g. qwen2.5:3b) + LocalHeuristicProvider."""
    global _GLOBAL_ROUTER
    if _GLOBAL_ROUTER is not None:
        return _GLOBAL_ROUTER

    # Use the factory function from provider.py to get the appropriate primary provider
    primary = get_model_provider()

    # If primary is LocalHeuristicProvider (i.e., no Ollama/api configured), use it as fallback too
    if isinstance(primary, LocalHeuristicProvider):
        _GLOBAL_ROUTER = ModelRouter(primary=None, fallback=LocalHeuristicProvider())
    else:
        _GLOBAL_ROUTER = ModelRouter(primary=primary, fallback=LocalHeuristicProvider())

    return _GLOBAL_ROUTER


def get_vision_model_provider() -> Optional[VisionOllamaProvider]:
    """Get vision-specific model provider."""
    return get_vision_provider()


def get_embedding_model_provider() -> Optional[EmbeddingOllamaProvider]:
    """Get embedding-specific model provider."""
    return get_embedding_provider()