"""
Visual Perception Provider for Bennie 2.0 — Oculus Module.
Uses Ollama qwen2.5vl:3b for screenshot analysis and visual grounding.

Resource-aware features:
- Vision gating via perception_frequency (run every N steps)
- Screenshot downsampling with JPEG/WebP compression
- Configurable cache TTL
- DOM-first execution, vision only when needed
- Visual verification of action outcomes
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from dataclasses import dataclass, field

import httpx
from playwright.async_api import Page
from backend.core.config import settings
from backend.core.resource_limits import get_resource_enforcer, MemoryPressureLevel
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger(__name__)


@dataclass
class VisionAnalysisResult:
    """Structured result from vision analysis."""
    elements: List[Dict[str, Any]]
    page_summary: str
    visual_state: str  # clean|cluttered|modal_open|loading|error|overlay_detected
    confidence: float = 1.0
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
    overlay_elements: List[Dict[str, Any]] = field(default_factory=list)
    actionable_elements: List[Dict[str, Any]] = field(default_factory=list)
    lazy_load_detected: bool = False
    scroll_position: Dict[str, int] = field(default_factory=dict)


@dataclass
class VerificationResult:
    """Result of post-action visual verification."""
    success: bool
    expected_change: str
    observed_change: str
    confidence: float
    before_hash: str
    after_hash: str
    diff_regions: List[Dict[str, Any]] = field(default_factory=list)

# Vision model prompt for screenshot analysis
VISION_SYSTEM_PROMPT = """You are Bennie's visual perception system (Oculus).
Analyze the screenshot and DOM context to identify interactive elements for web automation.

Return ONLY JSON with this schema:
{
  "elements": [
    {
      "id": "unique_string_id",
      "type": "button|link|input|select|textarea|checkbox|radio|image|text|other",
      "bbox": {"x": 0, "y": 0, "width": 0, "height": 0},
      "text": "visible text content",
      "role": "aria role if detectable",
      "confidence": 0.95,
      "actionable": true,
      "description": "human-readable description for grounding",
      "accessible_name": "computed accessible name",
      "states": {"disabled": false, "readonly": false, "required": false, "expanded": false, "selected": false, "checked": false}
    }
  ],
  "page_summary": "brief description of page type and key content",
  "visual_state": "clean|cluttered|modal_open|loading|error|overlay_detected",
  "overlay_elements": [
    {
      "id": "unique_string_id",
      "type": "modal|toast|cookie_banner|popup|overlay",
      "bbox": {"x": 0, "y": 0, "width": 0, "height": 0},
      "text": "visible text",
      "dismissible": true,
      "dismiss_selector": "suggested selector to dismiss"
    }
  ],
  "actionable_elements": ["element_ids that are primary actions"],
  "lazy_load_detected": false,
  "scroll_position": {"x": 0, "y": 0, "max_y": 0}
}

Rules:
- Only return elements VISIBLE in the screenshot
- BBox coordinates are relative to viewport (0-1280 x 0-800 default)
- actionable=true only for clickable/tappable/typeable elements
- confidence: your certainty this element exists and is interactive
- description should help Crosshair match with DOM elements
- accessible_name: compute from aria-label, aria-labelledby, label, title, placeholder, or text content
- states: include ARIA states and HTML states
- overlay_elements: identify modals, toasts, cookie banners, popups that may obstruct interaction
- lazy_load_detected: true if content appears to be loading below fold
- scroll_position: current scroll position and max scroll
"""

VISION_USER_PROMPT_TEMPLATE = """Analyze this screenshot for web automation.

Goal: {goal}
Current URL: {url}
Page Title: {title}

DOM Context (top interactive elements):
{dom_summary}

Identify all actionable elements visible in the screenshot. Focus on:
1. Buttons, links, inputs, selects, textareas
2. Elements matching the goal keywords
3. Navigation elements (menus, tabs, pagination)
4. Form fields and submission controls
5. Overlays/modals/cookie banners that may need dismissal
6. Lazy loading indicators (spinners, skeleton loaders, "Load more" buttons)

Return JSON only."""

# Prompt for post-action verification
VERIFICATION_PROMPT = """Compare these two screenshots to verify the outcome of an action.

Action: {action}
Target: {target}
Expected Outcome: {expected}

Before screenshot (left): Previous state
After screenshot (right): Current state

Return ONLY JSON:
{
  "success": true/false,
  "expected_change": "what was expected to happen",
  "observed_change": "what actually happened",
  "confidence": 0.95,
  "diff_regions": [
    {"bbox": {"x":0,"y":0,"width":0,"height":0}, "change_type": "appeared|disappeared|changed|scrolled"}
  ]
}

Change types: appeared (new element), disappeared (element gone), changed (text/state modified), scrolled (page scrolled)"""


class VisionProvider:
    """
    Visual perception using qwen2.5vl:3b via Ollama.
    Provides screenshot-based element detection for visual grounding.

    Resource-aware features:
    - Vision gating via perception_frequency (run every N steps)
    - Screenshot downsampling with JPEG/WebP compression (adaptive quality)
    - Configurable cache TTL for availability checks
    - DOM-first execution, vision only when needed
    - Post-action visual verification
    - Overlay/modal detection and dismissal guidance
    """

    def __init__(
        self,
        ollama_url: Optional[str] = None,
        model_name: str = "qwen2.5vl:3b",
        timeout_s: float = 90.0,
    ):
        self.ollama_url = (ollama_url or getattr(settings, "ollama_url", "http://127.0.0.1:11434")).rstrip("/")
        self.model_name = model_name
        self.timeout_s = timeout_s
        self._available = None
        self._availability_cache: Optional[Tuple[bool, float]] = None  # (available, timestamp)

        # Resource-aware configuration
        self.resource_enforcer = get_resource_enforcer()
        self._cache_ttl = getattr(settings, "resource_vision_cache_ttl", 30.0)
        self._screenshot_format = getattr(settings, "resource_screenshot_format", "jpeg")
        self._screenshot_quality = getattr(settings, "resource_screenshot_quality", 75)
        self._max_screenshot_mb = getattr(settings, "resource_max_screenshot_mb", 1.0)

        # Vision gating
        self._perception_frequency = getattr(settings, "resource_perception_frequency", 3)
        self._vision_gating_enabled = getattr(settings, "resource_vision_gating", True)

        # DOM-first execution tracking
        self._last_dom_element_count = 0
        self._last_grounding_confidence = 1.0
        self._consecutive_dom_failures = 0

        # Shed handler registration
        self._shed_handlers_registered = False

        # Screenshot history for verification
        self._screenshot_history: Dict[str, Tuple[bytes, float]] = {}  # session_id -> (bytes, timestamp)
        self._max_history_size = 10

    def _should_run_vision(self, step_count: int) -> bool:
        """
        Determine if vision should run based on perception_frequency.
        Vision runs every N steps where N = resource_perception_frequency.
        """
        if not self._vision_gating_enabled:
            return True
        perception_frequency = getattr(settings, "resource_perception_frequency", 3)
        if perception_frequency <= 0:
            return False
        return (step_count % perception_frequency) == 0

    def should_use_vision_fallback(
        self,
        dom_element_count: int,
        grounding_confidence: float,
        phoenix_signal: Optional[str] = None
    ) -> Tuple[bool, List[str]]:
        """
        Determine if vision fallback should be used based on DOM-first policy.

        Returns (should_use_vision, reasons)
        """
        reasons = []

        # Track DOM state
        self._last_dom_element_count = dom_element_count
        self._last_grounding_confidence = grounding_confidence

        # Low grounding confidence
        if grounding_confidence < 0.6:
            reasons.append(f"low_grounding_confidence({grounding_confidence:.2f})")

        # Few DOM elements
        if dom_element_count < 3:
            reasons.append(f"few_dom_elements({dom_element_count})")

        # Phoenix signal
        if phoenix_signal == "visual_recovery_needed":
            reasons.append("phoenix_visual_recovery_needed")

        # Consecutive DOM failures
        if self._consecutive_dom_failures >= 2:
            reasons.append(f"consecutive_dom_failures({self._consecutive_dom_failures})")

        # No interactive elements found but page has content
        if dom_element_count == 0:
            reasons.append("no_dom_elements")

        should_use = len(reasons) > 0
        return should_use, reasons

    def record_dom_failure(self) -> None:
        """Record a DOM extraction/grounding failure."""
        self._consecutive_dom_failures += 1

    def record_dom_success(self) -> None:
        """Record a successful DOM extraction/grounding."""
        self._consecutive_dom_failures = 0

    async def check_availability(self) -> bool:
        """Check if vision model is available with configurable TTL caching."""
        import time
        now = time.time()
        # Return cached result if within TTL
        if self._availability_cache is not None:
            cached_available, cached_time = self._availability_cache
            if now - cached_time < self._cache_ttl:
                return cached_available

        # Cache expired or not set, perform fresh check
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.get(f"{self.ollama_url}/api/tags")
                if resp.status_code == 200:
                    models = resp.json().get("models", [])
                    self._available = any(m.get("name", "").startswith("qwen2.5vl") for m in models)
                else:
                    self._available = False
        except Exception:
            self._available = False

        self._availability_cache = (self._available, now)
        return self._available

    async def _register_shed_handlers(self) -> None:
        """Register shed handlers with resource enforcer for vision model management."""
        if self._shed_handlers_registered:
            return

        async def vision_shed_handler(level: MemoryPressureLevel):
            """Handle vision resource shedding based on pressure level."""
            if level == MemoryPressureLevel.MEDIUM:
                # MEDIUM: Reduce screenshot quality, increase gating
                logger.warning(f"VisionProvider shed handler: MEDIUM pressure - reducing screenshot quality")
                self._screenshot_quality = min(self._screenshot_quality, 60)

            elif level == MemoryPressureLevel.HIGH:
                # HIGH: Further reduce quality, increase gating frequency
                logger.warning(f"VisionProvider shed handler: HIGH pressure - aggressive compression and gating")
                self._screenshot_quality = min(self._screenshot_quality, 40)
                # Increase perception frequency to run less often
                # Note: actual frequency is read from settings, we could override dynamically

            elif level == MemoryPressureLevel.CRITICAL:
                # CRITICAL: Disable vision entirely to save memory
                logger.error(f"VisionProvider shed handler: CRITICAL pressure - disabling vision")
                self._available = False
                self._availability_cache = (False, time.time())

        await self.resource_enforcer.register_shed_handler("vision_provider", vision_shed_handler)
        self._shed_handlers_registered = True

    async def _capture_optimized_screenshot(self, page: Page) -> bytes:
        """Capture screenshot with adaptive compression based on memory pressure."""
        pressure_level = self.resource_enforcer.get_memory_pressure_level()

        # Adjust quality based on pressure
        quality = self._screenshot_quality
        fmt = self._screenshot_format

        if pressure_level == MemoryPressureLevel.HIGH:
            quality = min(quality, 50)
            fmt = "jpeg"
        elif pressure_level == MemoryPressureLevel.CRITICAL:
            quality = min(quality, 30)
            fmt = "jpeg"

        screenshot_bytes = await page.screenshot(
            full_page=False,
            type=fmt,
            quality=quality
        )

        # Resize oversized screenshots (max width 640px) to cut VLM token count & M1 8GB swap
        scale_x = 1.0
        scale_y = 1.0
        try:
            from PIL import Image
            import io
            img = Image.open(io.BytesIO(screenshot_bytes))
            if img.width > 640:
                new_h = max(1, int(img.height * (640.0 / img.width)))
                scale_x = img.width / 640.0
                scale_y = img.height / float(new_h)
                img = img.resize((640, new_h), Image.Resampling.LANCZOS)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, format="JPEG", quality=min(quality, 55))
                screenshot_bytes = buf.getvalue()
        except Exception:
            pass
        self._last_scale = (scale_x, scale_y)

        # Apply resource enforcer compression if still too large
        screenshot_mb = len(screenshot_bytes) / (1024 * 1024)
        if screenshot_mb > self._max_screenshot_mb:
            compressed = self.resource_enforcer.compress_screenshot(
                screenshot_bytes,
                format=fmt,
                quality=quality
            )
            return compressed

        return screenshot_bytes

    async def warmup(self) -> Dict[str, Any]:
        """Optional preflight warm-up for qwen2.5vl:3b on 8GB M1."""
        t0 = time.perf_counter()
        try:
            if not await self.check_availability():
                return {"warmed": False, "error": "qwen2.5vl:3b not available"}
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                try:
                    await client.post(
                        f"{self.ollama_url}/api/generate",
                        json={"model": getattr(settings, "model_name", "qwen2.5:3b"), "keep_alive": 0},
                        timeout=2.0,
                    )
                except Exception:
                    pass
                r = await client.post(
                    f"{self.ollama_url}/api/chat",
                    json={
                        "model": self.model_name,
                        "messages": [{"role": "user", "content": "Reply OK"}],
                        "stream": False,
                        "keep_alive": "120s",
                        "options": {"num_predict": 4, "num_ctx": 256},
                    },
                )
                r.raise_for_status()
            return {"warmed": True, "latency_s": round(time.perf_counter() - t0, 2), "model": self.model_name}
        except Exception as e:
            return {"warmed": False, "latency_s": round(time.perf_counter() - t0, 2), "error": str(e)}

    async def locate_target(self, page: Page, target_description: str) -> Dict[str, Any]:
        """
        Fast single-target visual grounding using qwen2.5vl:3b.
        Returns viewport-scaled bbox {x, y, width, height} and latency_ms.
        """
        t0 = time.perf_counter()
        try:
            if not await self.check_availability():
                return {"found": False, "error": "Vision model qwen2.5vl:3b not available", "latency_ms": 0.0}
            screenshot_bytes = await self._capture_optimized_screenshot(page)
            sx, sy = getattr(self, "_last_scale", (1.0, 1.0))
            from PIL import Image
            import io as _io
            img = Image.open(_io.BytesIO(screenshot_bytes))
            img_w, img_h = img.size
            b64 = base64.b64encode(screenshot_bytes).decode("utf-8")
            prompt = (
                f"Locate '{target_description}' in this {img_w}x{img_h} UI screenshot. "
                'Reply ONLY JSON: {"bbox":{"x":0,"y":0,"width":0,"height":0}}'
            )
            async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                try:
                    await client.post(
                        f"{self.ollama_url}/api/generate",
                        json={"model": getattr(settings, "model_name", "qwen2.5:3b"), "keep_alive": 0},
                        timeout=2.0,
                    )
                except Exception:
                    pass
                resp = await client.post(
                    f"{self.ollama_url}/api/chat",
                    json={
                        "model": self.model_name,
                        "messages": [{"role": "user", "content": prompt, "images": [b64]}],
                        "stream": False,
                        "keep_alive": "90s",
                        "options": {"temperature": 0.0, "num_predict": 80, "num_ctx": 1024},
                    },
                )
                resp.raise_for_status()
                raw = resp.json().get("message", {}).get("content", "").strip()

            import re
            m_obj = re.search(r"\{[\s\S]*\}", raw)
            if not m_obj:
                return {"found": False, "error": f"No JSON in vision output: {raw[:80]}", "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
            parsed = json.loads(m_obj.group(0))
            box = None
            if isinstance(parsed.get("bbox"), dict):
                b = parsed["bbox"]
                if float(b.get("width", 0)) > 0 and float(b.get("height", 0)) > 0:
                    box = {
                        "x": float(b["x"]) * sx,
                        "y": float(b["y"]) * sy,
                        "width": float(b["width"]) * sx,
                        "height": float(b["height"]) * sy,
                    }
            elif isinstance(parsed.get("bbox_2d"), list) and len(parsed["bbox_2d"]) == 4:
                x1, y1, x2, y2 = [float(v) for v in parsed["bbox_2d"]]
                if x2 > x1 and y2 > y1:
                    # Qwen2.5-VL bbox_2d is already in ~0..1000 / viewport space; do not double-scale by sx/sy
                    box = {"x": x1, "y": y1, "width": (x2 - x1), "height": (y2 - y1)}
            if not box:
                return {"found": False, "error": "Vision returned empty bbox", "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
            return {"found": True, "bbox": box, "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as exc:
            return {"found": False, "error": f"{type(exc).__name__}: {exc}", "latency_ms": round((time.perf_counter() - t0) * 1000, 1)}

    async def analyze_screenshot(
        self,
        page: Page,
        goal: str,
        dom_summary: str = "",
        page_title: str = "",
        step_count: int = 0,
    ) -> VisionAnalysisResult:
        """
        Capture screenshot and analyze with vision model.
        Returns structured VisionAnalysisResult for visual grounding.

        Args:
            page: Playwright page
            goal: Task goal/instruction
            dom_summary: DOM summary for context
            page_title: Page title
            step_count: Current step count for vision gating
        """
        # Vision gating: check if we should run vision at this step
        if not self._should_run_vision(step_count):
            return VisionAnalysisResult(
                elements=[],
                page_summary="",
                visual_state="unknown",
                error="Vision gated: perception_frequency not met"
            )

        # Register shed handlers on first use
        await self._register_shed_handlers()

        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("oculus_vision_analysis") as span:
            span.set_attribute("bennie.component", "oculus")
            span.set_attribute("bennie.vision.model", self.model_name)
            span.set_attribute("bennie.vision.step_count", step_count)

            try:
                # Check availability
                if not await self.check_availability():
                    span.set_status(StatusCode.ERROR, "Vision model not available")
                    return VisionAnalysisResult(
                        elements=[],
                        page_summary="",
                        visual_state="unknown",
                        error="Vision model qwen2.5vl:3b not available"
                    )

                # Capture optimized screenshot
                screenshot_bytes = await self._capture_optimized_screenshot(page)

                # Store for potential verification
                session_id = getattr(page, "_bennie_session_id", "default")
                self._screenshot_history[session_id] = (screenshot_bytes, time.time())
                # Trim history
                if len(self._screenshot_history) > self._max_history_size:
                    oldest = min(self._screenshot_history.items(), key=lambda x: x[1][1])
                    del self._screenshot_history[oldest[0]]

                screenshot_b64 = base64.b64encode(screenshot_bytes).decode("utf-8")

                # Prepare prompt
                user_content = VISION_USER_PROMPT_TEMPLATE.format(
                    goal=goal,
                    url=page.url,
                    title=page_title,
                    dom_summary=dom_summary[:1500] if dom_summary else "No DOM context",
                )

                payload = {
                    "model": self.model_name,
                    "messages": [
                        {"role": "system", "content": VISION_SYSTEM_PROMPT},
                        {
                            "role": "user",
                            "content": user_content,
                            "images": [screenshot_b64],
                        },
                    ],
                    "stream": False,
                    "keep_alive": "20s",
                    "options": {"temperature": 0.1, "num_predict": 256, "num_ctx": 1024},
                }

                async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                    # Evict text model (qwen2.5:3b) on 8GB M1 before loading qwen2.5vl:3b to avoid swap thrash
                    try:
                        await client.post(
                            f"{self.ollama_url}/api/generate",
                            json={"model": getattr(settings, "model_name", "qwen2.5:3b"), "keep_alive": 0},
                            timeout=2.0,
                        )
                    except Exception:
                        pass
                    resp = await client.post(f"{self.ollama_url}/api/chat", json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    raw_text = data.get("message", {}).get("content", "").strip()

                # Parse JSON response
                cleaned = raw_text
                if cleaned.startswith("```"):
                    import re
                    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
                    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

                result = json.loads(cleaned)

                # Validate structure
                if not isinstance(result, dict) or "elements" not in result:
                    span.set_status(StatusCode.ERROR, "Invalid vision response structure")
                    return VisionAnalysisResult(
                        elements=[],
                        page_summary="",
                        visual_state="unknown",
                        error="Invalid vision response structure"
                    )

                # Build structured result
                elements = result.get("elements", [])
                overlay_elements = result.get("overlay_elements", [])
                actionable_ids = set(result.get("actionable_elements", []))

                # Mark actionable elements
                for el in elements:
                    el["actionable"] = el.get("id") in actionable_ids or el.get("actionable", False)

                # Extract actionable elements
                actionable_elements = [el for el in elements if el.get("actionable")]

                vision_result = VisionAnalysisResult(
                    elements=elements,
                    page_summary=result.get("page_summary", ""),
                    visual_state=result.get("visual_state", "unknown"),
                    confidence=0.9,  # Default, could be computed
                    metadata={
                        "model": self.model_name,
                        "timestamp": time.time(),
                        "screenshot_hash": hashlib.sha256(screenshot_bytes).hexdigest()[:16],
                        "viewport": {"width": 1280, "height": 800},
                    },
                    overlay_elements=overlay_elements,
                    actionable_elements=actionable_elements,
                    lazy_load_detected=result.get("lazy_load_detected", False),
                    scroll_position=result.get("scroll_position", {})
                )

                span.set_attribute("oculus.elements_found", len(elements))
                span.set_attribute("oculus.overlays_found", len(overlay_elements))
                span.set_attribute("oculus.actionable_found", len(actionable_elements))
                span.set_attribute("oculus.visual_state", vision_result.visual_state)
                span.set_status(StatusCode.OK)
                return vision_result

            except httpx.TimeoutException:
                span.set_status(StatusCode.ERROR, "Vision model timeout")
                return VisionAnalysisResult(
                    elements=[],
                    page_summary="",
                    visual_state="unknown",
                    error="Vision model timeout"
                )
            except json.JSONDecodeError as e:
                span.set_status(StatusCode.ERROR, f"Vision JSON parse error: {e}")
                return VisionAnalysisResult(
                    elements=[],
                    page_summary="",
                    visual_state="unknown",
                    error=f"Vision JSON parse error: {e}"
                )
            except Exception as exc:
                span.set_status(StatusCode.ERROR, description=str(exc))
                return VisionAnalysisResult(
                    elements=[],
                    page_summary="",
                    visual_state="unknown",
                    error=f"Vision analysis failed: {exc}"
                )

    async def verify_action_outcome(
        self,
        page: Page,
        action: str,
        target: str,
        expected_outcome: str,
        before_screenshot: bytes,
        step_count: int = 0
    ) -> VerificationResult:
        """
        Verify action outcome by comparing before/after screenshots.
        """
        if not self._should_run_vision(step_count):
            return VerificationResult(
                success=False,
                expected_change=expected_outcome,
                observed_change="Vision gated",
                confidence=0.0,
                before_hash="",
                after_hash=""
            )

        await self._register_shed_handlers()

        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("oculus_visual_verification") as span:
            span.set_attribute("bennie.component", "oculus")
            span.set_attribute("bennie.vision.verification", True)

            try:
                if not await self.check_availability():
                    return VerificationResult(
                        success=False,
                        expected_change=expected_outcome,
                        observed_change="Vision model not available",
                        confidence=0.0,
                        before_hash="",
                        after_hash=""
                    )

                # Capture after screenshot
                after_screenshot = await self._capture_optimized_screenshot(page)

                # Prepare comparison prompt
                before_b64 = base64.b64encode(before_screenshot).decode("utf-8")
                after_b64 = base64.b64encode(after_screenshot).decode("utf-8")

                user_content = VERIFICATION_PROMPT.format(
                    action=action,
                    target=target,
                    expected=expected_outcome
                )

                payload = {
                    "model": self.model_name,
                    "messages": [
                        {"role": "system", "content": "You are Bennie's visual verification system. Compare before/after screenshots to verify action outcomes."},
                        {
                            "role": "user",
                            "content": user_content,
                            "images": [before_b64, after_b64],
                        },
                    ],
                    "stream": False,
                    "options": {"temperature": 0.1, "num_predict": 1024},
                }

                async with httpx.AsyncClient(timeout=self.timeout_s) as client:
                    resp = await client.post(f"{self.ollama_url}/api/chat", json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                    raw_text = data.get("message", {}).get("content", "").strip()

                # Parse JSON response
                cleaned = raw_text
                if cleaned.startswith("```"):
                    import re
                    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
                    cleaned = re.sub(r"\s*```$", "", cleaned).strip()

                result = json.loads(cleaned)

                before_hash = hashlib.sha256(before_screenshot).hexdigest()[:16]
                after_hash = hashlib.sha256(after_screenshot).hexdigest()[:16]

                verification = VerificationResult(
                    success=result.get("success", False),
                    expected_change=result.get("expected_change", expected_outcome),
                    observed_change=result.get("observed_change", "Unknown"),
                    confidence=result.get("confidence", 0.5),
                    before_hash=before_hash,
                    after_hash=after_hash,
                    diff_regions=result.get("diff_regions", [])
                )

                span.set_attribute("bennie.verification.success", verification.success)
                span.set_attribute("bennie.verification.confidence", verification.confidence)
                span.set_status(StatusCode.OK)
                return verification

            except Exception as exc:
                span.set_status(StatusCode.ERROR, description=str(exc))
                return VerificationResult(
                    success=False,
                    expected_change=expected_outcome,
                    observed_change=f"Verification failed: {exc}",
                    confidence=0.0,
                    before_hash="",
                    after_hash=""
                )

    async def find_element_by_description(
        self,
        page: Page,
        goal: str,
        target_description: str,
        dom_summary: str = "",
        page_title: str = "",
        step_count: int = 0,
    ) -> Optional[Dict[str, Any]]:
        """
        Find a specific element by natural language description.
        Returns the best matching visual element.
        """
        result = await self.analyze_screenshot(page, goal, dom_summary, page_title, step_count)

        if not result.elements:
            return None

        target_lower = target_description.lower()
        best_match = None
        best_score = 0

        for elem in result.elements:
            # Score based on text, description, type match
            score = 0
            elem_text = (elem.get("text") or "").lower()
            elem_desc = (elem.get("description") or "").lower()
            elem_type = elem.get("type", "")
            elem_accessible = (elem.get("accessible_name") or "").lower()

            if target_lower in elem_text:
                score += 10
            if target_lower in elem_desc:
                score += 8
            if target_lower in elem_accessible:
                score += 9
            # Type matching
            if "button" in target_lower and elem_type == "button":
                score += 5
            if "link" in target_lower and elem_type == "link":
                score += 5
            if "input" in target_lower and elem_type in ("input", "textarea"):
                score += 5
            if "select" in target_lower and elem_type == "select":
                score += 5
            if "checkbox" in target_lower and elem_type == "checkbox":
                score += 5

            if score > best_score:
                best_score = score
                best_match = elem

        if best_match and best_score > 0:
            return best_match

        return None

    def get_screenshot_for_verification(self, session_id: str = "default") -> Optional[bytes]:
        """Get the last captured screenshot for a session."""
        if session_id in self._screenshot_history:
            return self._screenshot_history[session_id][0]
        return None


# Global instance
_vision_provider: Optional[VisionProvider] = None


def get_vision_provider() -> VisionProvider:
    """Get or create global vision provider."""
    global _vision_provider
    if _vision_provider is None:
        _vision_provider = VisionProvider()
    return _vision_provider