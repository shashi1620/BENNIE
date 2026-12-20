"""
Phoenix Self-Healing Module — Bennie 2.0.
Autonomous error classification, alternative strategy selection, state rollback, and learning from failures.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from backend.core.config import settings
from backend.database.repository import TaskRepository
from backend.schemas.enums import ActionType, RiskLevel, VerificationStatus
from backend.schemas.verification import VerificationResult
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

logger = logging.getLogger(__name__)


# ==================== WORKSTREAM B: Circuit Breaker for Repeated Failures ====================

@dataclass
class CircuitBreakerState:
    """State of a circuit breaker for a specific error category."""
    category: ErrorCategory
    failure_count: int = 0
    last_failure_time: float = 0.0
    is_open: bool = False  # True = circuit open (blocking further attempts)
    opened_at: Optional[float] = None
    half_open_attempts: int = 0  # Attempts allowed in half-open state

    # Configuration
    failure_threshold: int = 3  # Number of failures before opening circuit
    recovery_timeout: float = 60.0  # Seconds before attempting half-open
    half_open_max_attempts: int = 2  # Max attempts in half-open before closing/opening


class CircuitBreaker:
    """
    Circuit breaker pattern for repeated failure categories.

    When the same error category fails 3 times (configurable), the circuit opens
    and signals a replan is needed rather than continuing to retry.

    States:
    - CLOSED: Normal operation, failures counted
    - OPEN: Circuit tripped, signals replan needed
    - HALF_OPEN: Testing if issue is resolved (limited attempts)
    """

    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout: float = 60.0,
        half_open_max_attempts: int = 2,
    ):
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.half_open_max_attempts = half_open_max_attempts
        self.circuits: Dict[ErrorCategory, CircuitBreakerState] = {}
        self.tracer = get_tracer("bennie")

    def _get_or_create_state(self, category: ErrorCategory) -> CircuitBreakerState:
        """Get or create circuit breaker state for a category."""
        if category not in self.circuits:
            self.circuits[category] = CircuitBreakerState(
                category=category,
                failure_threshold=self.failure_threshold,
                recovery_timeout=self.recovery_timeout,
                half_open_max_attempts=self.half_open_max_attempts,
            )
        return self.circuits[category]

    def record_failure(self, category: ErrorCategory) -> bool:
        """
        Record a failure for the given category.
        Returns True if circuit should open (replan needed), False otherwise.
        """
        state = self._get_or_create_state(category)
        now = time.time()

        with self.tracer.start_as_current_span("circuit_breaker_record_failure") as span:
            span.set_attribute("bennie.component", "phoenix")
            span.set_attribute("phoenix.circuit.category", category.value)
            span.set_attribute("phoenix.circuit.failure_count", state.failure_count + 1)

            # Reset failure count if enough time has passed (recovery window)
            if state.last_failure_time > 0 and (now - state.last_failure_time) > self.recovery_timeout * 2:
                state.failure_count = 0
                state.is_open = False
                state.half_open_attempts = 0
                state.opened_at = None
                span.set_attribute("phoenix.circuit.reset", True)

            state.failure_count += 1
            state.last_failure_time = now

            # Check if circuit should open
            if state.failure_count >= self.failure_threshold and not state.is_open:
                state.is_open = True
                state.opened_at = now
                span.set_attribute("phoenix.circuit.opened", True)
                span.set_status(StatusCode.OK)
                return True  # Signal replan needed

            span.set_status(StatusCode.OK)
            return False

    def record_success(self, category: ErrorCategory):
        """Record a success for the given category, potentially closing the circuit."""
        state = self._get_or_create_state(category)

        with self.tracer.start_as_current_span("circuit_breaker_record_success") as span:
            span.set_attribute("bennie.component", "phoenix")
            span.set_attribute("phoenix.circuit.category", category.value)

            if state.is_open:
                # In half-open state, success closes the circuit
                state.half_open_attempts += 1
                if state.half_open_attempts >= self.half_open_max_attempts:
                    state.is_open = False
                    state.failure_count = 0
                    state.half_open_attempts = 0
                    state.opened_at = None
                    span.set_attribute("phoenix.circuit.closed", True)
            else:
                # Normal success, gradually reduce failure count
                state.failure_count = max(0, state.failure_count - 1)

            span.set_status(StatusCode.OK)

    def is_open(self, category: ErrorCategory) -> bool:
        """Check if circuit is open for a category."""
        state = self._get_or_create_state(category)

        if not state.is_open:
            return False

        # Check if recovery timeout has passed (transition to half-open)
        if state.opened_at and (time.time() - state.opened_at) > self.recovery_timeout:
            state.is_open = False  # Will be treated as half-open
            state.half_open_attempts = 0
            return False  # Allow attempt in half-open

        return True

    def get_state(self, category: ErrorCategory) -> Dict[str, Any]:
        """Get current state of a circuit breaker."""
        state = self._get_or_create_state(category)
        return {
            "category": state.category.value,
            "failure_count": state.failure_count,
            "is_open": state.is_open,
            "opened_at": state.opened_at,
            "last_failure_time": state.last_failure_time,
            "half_open_attempts": state.half_open_attempts,
        }

    def get_all_states(self) -> Dict[str, Any]:
        """Get states of all circuit breakers."""
        return {cat.value: self.get_state(cat) for cat in self.circuits}

    def should_replan(self, category: ErrorCategory) -> bool:
        """Check if a replan is needed for this category."""
        return self.is_open(category)


# Back to PhoenixHealer with circuit breaker integration

class ErrorCategory(str, Enum):
    """Classification of execution errors for targeted recovery."""
    NAVIGATION_FAILED = "navigation_failed"
    ELEMENT_NOT_FOUND = "element_not_found"
    ELEMENT_STALE = "element_stale"
    ELEMENT_OCCLUDED = "element_occluded"
    TIMEOUT = "timeout"
    NETWORK_ERROR = "network_error"
    MODAL_BLOCKING = "modal_blocking"
    PROMPT_INJECTION = "prompt_injection"
    AEGIS_CONSTRAINT = "aegis_constraint"
    VERIFICATION_FAILED = "verification_failed"
    GOAL_MISMATCH = "goal_mismatch"
    CAPTCHA_DETECTED = "captcha_detected"
    UNKNOWN = "unknown"


class RecoveryStrategy(str, Enum):
    """Available recovery strategies."""
    REGROUND_AND_RETRY = "reground_and_retry"
    ALTERNATIVE_SELECTOR = "alternative_selector"
    COORDINATE_CLICK = "coordinate_click"
    SCROLL_INTO_VIEW = "scroll_into_view"
    DISMISS_MODALS = "dismiss_modals"
    WAIT_AND_RETRY = "wait_and_retry"
    NAVIGATE_ALTERNATIVE = "navigate_alternative"
    EXTRACT_AND_FINISH = "extract_and_finish"
    REPLAN_WITH_HINT = "replan_with_hint"
    ESCALATE = "escalate"


@dataclass
class ErrorContext:
    """Context captured at point of failure for analysis."""
    error_category: ErrorCategory
    action_type: ActionType
    selector: str
    target_text: str
    url: str
    page_title: str
    error_message: str
    action_params: Dict[str, Any]
    step_history: List[Dict[str, Any]]
    dom_fingerprint: str
    screenshot_hash: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    attempt_number: int = 1


@dataclass
class RecoveryAttempt:
    """Record of a recovery attempt."""
    strategy: RecoveryStrategy
    success: bool
    details: Dict[str, Any]
    duration_ms: float
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class StateSnapshot:
    """Serializable browser state for rollback."""
    url: str
    title: str
    scroll_position: Dict[str, int]
    viewport: Dict[str, int]
    cookies: List[Dict[str, Any]]
    local_storage: Dict[str, str]
    session_storage: Dict[str, str]
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PhoenixHealer:
    """
    Autonomous self-healing system for browser automation failures.

    Capabilities:
    - Error classification with contextual analysis
    - Strategy selection based on error type and history
    - State rollback to known-good checkpoints
    - Learning from failures to improve future decisions
    - Circuit breaker for repeated failure categories (3 strikes → replan)
    """

    def __init__(self, task_id: str, browser_manager: Any, max_recovery_attempts: int = 3):
        self.task_id = task_id
        self.browser_manager = browser_manager
        self.max_recovery_attempts = max_recovery_attempts
        self.recovery_history: List[RecoveryAttempt] = []
        self.state_snapshots: List[StateSnapshot] = []
        self.error_patterns: Dict[str, int] = {}  # Pattern -> count
        self.successful_strategies: Dict[ErrorCategory, List[RecoveryStrategy]] = {}
        self.tracer = get_tracer("bennie")

        # Circuit breaker for repeated failures
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=3,
            recovery_timeout=60.0,
            half_open_max_attempts=2,
        )

    async def classify_error(
        self,
        action_type: ActionType,
        selector: str,
        target_text: str,
        url: str,
        page_title: str,
        error_message: str,
        action_params: Dict[str, Any],
        step_history: List[Dict[str, Any]],
        dom_fingerprint: str = "",
        screenshot_hash: str = "",
    ) -> ErrorContext:
        """Classify the error based on context and error message."""
        error_lower = error_message.lower()
        category = ErrorCategory.UNKNOWN

        # Navigation errors
        if action_type == ActionType.NAVIGATE:
            if any(kw in error_lower for kw in ["timeout", "timed out", "navigation timeout"]):
                category = ErrorCategory.TIMEOUT
            elif any(kw in error_lower for kw in ["net::", "network", "dns", "connection refused", "econnrefused"]):
                category = ErrorCategory.NETWORK_ERROR
            elif any(kw in error_lower for kw in ["blocked", "ssrf", "private", "localhost", "127.0.0.1"]):
                category = ErrorCategory.AEGIS_CONSTRAINT
            else:
                category = ErrorCategory.NAVIGATION_FAILED

        # Click/Interaction errors
        elif action_type in (ActionType.CLICK, ActionType.HOVER, ActionType.FILL, ActionType.TYPE, ActionType.SELECT):
            if any(kw in error_lower for kw in ["stale", "detached", "not attached", "no longer"]):
                category = ErrorCategory.ELEMENT_STALE
            elif any(kw in error_lower for kw in ["occluded", "covered", "intercepted", "overlapping", "not clickable", "element click intercepted"]):
                category = ErrorCategory.ELEMENT_OCCLUDED
            elif any(kw in error_lower for kw in ["not found", "no element", "selector", "no node", "does not exist"]):
                category = ErrorCategory.ELEMENT_NOT_FOUND
            elif any(kw in error_lower for kw in ["timeout", "timed out"]):
                category = ErrorCategory.TIMEOUT
            else:
                category = ErrorCategory.ELEMENT_NOT_FOUND

        # Verification/Goal errors
        elif "verification" in error_lower or "goal" in error_lower or "mismatch" in error_lower:
            category = ErrorCategory.VERIFICATION_FAILED
            if "goal" in error_lower or "mismatch" in error_lower:
                category = ErrorCategory.GOAL_MISMATCH

        # Security errors
        elif any(kw in error_lower for kw in ["injection", "prompt injection", "security guard", "aegis", "constraint", "blocked by aegis"]):
            category = ErrorCategory.AEGIS_CONSTRAINT
        elif any(kw in error_lower for kw in ["modal", "dialog", "alert", "popup", "overlay"]):
            category = ErrorCategory.MODAL_BLOCKING
        # CAPTCHA/OTP detection
        elif any(kw in error_lower for kw in ["captcha", "recaptcha", "hcaptcha", "turnstile", "verify you are human", "not a robot", "i am not a robot", "2fa", "two.factor", "otp", "one.time.password", "authenticator", "code sent", "verification code"]):
            category = ErrorCategory.CAPTCHA_DETECTED

        # Track error pattern for learning
        pattern_key = f"{category.value}:{action_type.value}"
        self.error_patterns[pattern_key] = self.error_patterns.get(pattern_key, 0) + 1

        # Record failure in circuit breaker
        replan_needed = self.circuit_breaker.record_failure(category)
        if replan_needed:
            logger.warning(f"Circuit breaker OPENED for {category.value} after 3 failures - replan needed")

        return ErrorContext(
            error_category=category,
            action_type=action_type,
            selector=selector,
            target_text=target_text,
            url=url,
            page_title=page_title,
            error_message=error_message,
            action_params=action_params,
            step_history=step_history,
            dom_fingerprint=dom_fingerprint,
            screenshot_hash=screenshot_hash,
        )

    def select_recovery_strategy(self, context: ErrorContext) -> List[RecoveryStrategy]:
        """Select ordered recovery strategies based on error category and history."""
        strategies = []

        # Check if we have learned successful strategies for this error type
        learned = self.successful_strategies.get(context.error_category, [])

        # Base strategies by error category
        if context.error_category == ErrorCategory.ELEMENT_NOT_FOUND:
            strategies = [
                RecoveryStrategy.REGROUND_AND_RETRY,
                RecoveryStrategy.ALTERNATIVE_SELECTOR,
                RecoveryStrategy.SCROLL_INTO_VIEW,
                RecoveryStrategy.COORDINATE_CLICK,
                RecoveryStrategy.WAIT_AND_RETRY,
            ]
        elif context.error_category == ErrorCategory.ELEMENT_STALE:
            strategies = [
                RecoveryStrategy.REGROUND_AND_RETRY,
                RecoveryStrategy.WAIT_AND_RETRY,
                RecoveryStrategy.ALTERNATIVE_SELECTOR,
            ]
        elif context.error_category == ErrorCategory.ELEMENT_OCCLUDED:
            strategies = [
                RecoveryStrategy.DISMISS_MODALS,
                RecoveryStrategy.SCROLL_INTO_VIEW,
                RecoveryStrategy.COORDINATE_CLICK,
                RecoveryStrategy.REGROUND_AND_RETRY,
            ]
        elif context.error_category == ErrorCategory.TIMEOUT:
            strategies = [
                RecoveryStrategy.WAIT_AND_RETRY,
                RecoveryStrategy.DISMISS_MODALS,
                RecoveryStrategy.REGROUND_AND_RETRY,
            ]
        elif context.error_category == ErrorCategory.NETWORK_ERROR:
            strategies = [
                RecoveryStrategy.WAIT_AND_RETRY,
                RecoveryStrategy.NAVIGATE_ALTERNATIVE,
            ]
        elif context.error_category == ErrorCategory.MODAL_BLOCKING:
            strategies = [
                RecoveryStrategy.DISMISS_MODALS,
                RecoveryStrategy.REGROUND_AND_RETRY,
            ]
        elif context.error_category == ErrorCategory.VERIFICATION_FAILED:
            strategies = [
                RecoveryStrategy.REGROUND_AND_RETRY,
                RecoveryStrategy.EXTRACT_AND_FINISH,
            ]
        elif context.error_category == ErrorCategory.GOAL_MISMATCH:
            strategies = [
                RecoveryStrategy.REPLAN_WITH_HINT,
                RecoveryStrategy.EXTRACT_AND_FINISH,
            ]
        elif context.error_category == ErrorCategory.AEGIS_CONSTRAINT:
            strategies = [
                RecoveryStrategy.EXTRACT_AND_FINISH,
                RecoveryStrategy.REPLAN_WITH_HINT,
            ]
        elif context.error_category == ErrorCategory.CAPTCHA_DETECTED:
            # CAPTCHA/OTP challenges cannot be automatically solved
            # Signal replan with hint for human intervention or alternative approach
            strategies = [
                RecoveryStrategy.REPLAN_WITH_HINT,
                RecoveryStrategy.EXTRACT_AND_FINISH,
            ]
        else:
            strategies = [
                RecoveryStrategy.REGROUND_AND_RETRY,
                RecoveryStrategy.WAIT_AND_RETRY,
                RecoveryStrategy.EXTRACT_AND_FINISH,
            ]

        # Prepend learned successful strategies
        for s in learned:
            if s not in strategies:
                strategies.insert(0, s)

        # Filter out already-attempted strategies in this recovery cycle
        attempted = {ra.strategy for ra in self.recovery_history if not ra.success}
        strategies = [s for s in strategies if s not in attempted]

        return strategies[:self.max_recovery_attempts]

    async def capture_state_snapshot(self, page: Any) -> StateSnapshot:
        """Capture current browser state for potential rollback."""
        try:
            scroll = await page.evaluate("() => ({ x: window.scrollX, y: window.scrollY })")
            viewport = await page.evaluate("() => ({ width: window.innerWidth, height: window.innerHeight })")
            cookies = await page.context.cookies()
            local_storage = await page.evaluate("() => { const obj = {}; for (let i = 0; i < localStorage.length; i++) { const k = localStorage.key(i); obj[k] = localStorage.getItem(k); } return obj; }")
            session_storage = await page.evaluate("() => { const obj = {}; for (let i = 0; i < sessionStorage.length; i++) { const k = sessionStorage.key(i); obj[k] = sessionStorage.getItem(k); } return obj; }")

            snapshot = StateSnapshot(
                url=page.url,
                title=await page.title(),
                scroll_position={"x": scroll["x"], "y": scroll["y"]},
                viewport={"width": viewport["width"], "height": viewport["height"]},
                cookies=cookies,
                local_storage=local_storage,
                session_storage=session_storage,
            )
            self.state_snapshots.append(snapshot)
            # Keep only last 5 snapshots
            if len(self.state_snapshots) > 5:
                self.state_snapshots = self.state_snapshots[-5:]
            return snapshot
        except Exception as e:
            logger.warning(f"Failed to capture state snapshot: {e}")
            return StateSnapshot(
                url=page.url,
                title=await page.title(),
                scroll_position={"x": 0, "y": 0},
                viewport={"width": 1280, "height": 800},
                cookies=[],
                local_storage={},
                session_storage={},
            )

    async def rollback_to_snapshot(self, page: Any, snapshot: StateSnapshot) -> bool:
        """Rollback browser to a previous state snapshot."""
        try:
            # Navigate back to the URL
            await page.goto(snapshot.url, wait_until="domcontentloaded", timeout=settings.navigation_timeout_ms)

            # Restore scroll position
            await page.evaluate(f"window.scrollTo({snapshot.scroll_position['x']}, {snapshot.scroll_position['y']})")

            # Restore cookies
            if snapshot.cookies:
                await page.context.add_cookies(snapshot.cookies)

            # Restore localStorage
            for key, value in snapshot.local_storage.items():
                await page.evaluate(f"localStorage.setItem('{key}', '{value}')")

            # Restore sessionStorage
            for key, value in snapshot.session_storage.items():
                await page.evaluate(f"sessionStorage.setItem('{key}', '{value}')")

            return True
        except Exception as e:
            logger.warning(f"Rollback failed: {e}")
            return False

    async def execute_recovery(
        self,
        page: Any,
        context: ErrorContext,
        strategy: RecoveryStrategy,
        elements: List[Any],
        dom_summary: str,
        goal: str,
    ) -> Tuple[bool, Dict[str, Any]]:
        """Execute a specific recovery strategy."""
        t0 = time.perf_counter()
        details = {"strategy": strategy.value}

        try:
            if strategy == RecoveryStrategy.REGROUND_AND_RETRY:
                # Re-extract DOM and re-resolve target
                from backend.grounding.grounder import GroundingResolver
                from backend.perception.dom_extractor import DOMExtractor

                fresh_elements = await DOMExtractor.extract_interactive_elements(page)
                target = type('obj', (object,), {
                    'element_id': None,
                    'selector': context.selector,
                    'text': context.target_text,
                })()
                resolved, new_selector, _ = GroundingResolver.resolve_target(target, fresh_elements)
                details["new_selector"] = new_selector
                details["elements_found"] = len(fresh_elements)
                success = resolved is not None and new_selector != context.selector

            elif strategy == RecoveryStrategy.ALTERNATIVE_SELECTOR:
                # Try alternative selectors based on target text
                from backend.grounding.grounder import GroundingResolver
                from backend.perception.dom_extractor import DOMExtractor

                fresh_elements = await DOMExtractor.extract_interactive_elements(page)
                # Try text-based matching
                for el in fresh_elements:
                    if context.target_text.lower() in (el.text or "").lower() or \
                       context.target_text.lower() in (el.name or "").lower() or \
                       context.target_text.lower() in (el.placeholder or "").lower():
                        target = type('obj', (object,), {
                            'element_id': el.id,
                            'selector': "",
                            'text': context.target_text,
                        })()
                        resolved, new_selector, _ = GroundingResolver.resolve_target(target, fresh_elements)
                        if resolved:
                            details["new_selector"] = new_selector
                            details["matched_element"] = el.id
                            success = True
                            break
                else:
                    success = False
                    details["reason"] = "No alternative element matched target text"

            elif strategy == RecoveryStrategy.COORDINATE_CLICK:
                # Use visual coordinates if available
                coords = context.action_params.get("_bbox")
                if coords and "x" in coords and "y" in coords:
                    from backend.execution.primitives import BrowserPrimitives
                    res = await BrowserPrimitives.click_coordinates(
                        page,
                        coords["x"],
                        coords["y"],
                        expected_selector=context.selector or None,
                        expected_text=context.target_text or None,
                        captured_scroll_x=coords.get("scroll_x"),
                        captured_scroll_y=coords.get("scroll_y"),
                        verify_target=True,
                    )
                    success = res.get("success", False)
                    details["coordinate_result"] = res
                else:
                    success = False
                    details["reason"] = "No coordinates available for coordinate click"

            elif strategy == RecoveryStrategy.SCROLL_INTO_VIEW:
                # Scroll element into view and retry
                from backend.execution.primitives import BrowserPrimitives
                res = await BrowserPrimitives.scroll(page, direction="down", amount=500)
                await page.wait_for_timeout(500)
                details["scrolled"] = True
                success = True  # Scroll itself succeeds; next action will retry

            elif strategy == RecoveryStrategy.DISMISS_MODALS:
                from backend.execution.primitives import BrowserPrimitives
                await BrowserPrimitives.dismiss_common_modals(page)
                await page.wait_for_timeout(300)
                details["dismissed_modals"] = True
                success = True

            elif strategy == RecoveryStrategy.WAIT_AND_RETRY:
                await page.wait_for_timeout(2000)
                details["waited_ms"] = 2000
                success = True

            elif strategy == RecoveryStrategy.NAVIGATE_ALTERNATIVE:
                # Try to find alternative URL from page links
                from backend.perception.dom_extractor import DOMExtractor
                fresh_elements = await DOMExtractor.extract_interactive_elements(page)
                link_elements = [el for el in fresh_elements if el.tag == "a" and el.attributes.get("href")]
                if link_elements:
                    # Pick first relevant link
                    alt_url = link_elements[0].attributes.get("href")
                    from backend.execution.primitives import BrowserPrimitives
                    res = await BrowserPrimitives.navigate(page, alt_url)
                    success = res.get("success", False)
                    details["alternative_url"] = alt_url
                else:
                    success = False
                    details["reason"] = "No alternative navigation targets found"

            elif strategy == RecoveryStrategy.EXTRACT_AND_FINISH:
                # Extract available page content and finish
                from backend.execution.primitives import BrowserPrimitives
                text = await BrowserPrimitives.extract_text(page)
                details["extracted_length"] = len(text)
                details["snippet"] = text[:500]
                success = len(text) > 100

            elif strategy == RecoveryStrategy.REPLAN_WITH_HINT:
                # Signal need for replanning with recovery hint
                details["recovery_hint"] = f"Failed {context.action_type.value} on '{context.target_text}': {context.error_message}. Consider alternative approach."
                success = True  # Strategy itself succeeds (signals replan)

            else:
                success = False
                details["reason"] = f"Unknown strategy: {strategy}"

        except Exception as e:
            success = False
            details["error"] = str(e)
            logger.warning(f"Recovery strategy {strategy} failed: {e}")

        duration = (time.perf_counter() - t0) * 1000.0
        attempt = RecoveryAttempt(
            strategy=strategy,
            success=success,
            details=details,
            duration_ms=duration,
        )
        self.recovery_history.append(attempt)

        # Learn from successful strategies
        if success and strategy != RecoveryStrategy.REPLAN_WITH_HINT:
            if context.error_category not in self.successful_strategies:
                self.successful_strategies[context.error_category] = []
            if strategy not in self.successful_strategies[context.error_category]:
                self.successful_strategies[context.error_category].append(strategy)

            # Record success in circuit breaker
            self.circuit_breaker.record_success(context.error_category)

        return success, details

    async def attempt_healing(
        self,
        page: Any,
        context: ErrorContext,
        elements: List[Any],
        dom_summary: str,
        goal: str,
        emit_fn: Optional[Callable] = None,
    ) -> Tuple[bool, Optional[Dict[str, Any]], Optional[RecoveryStrategy]]:
        """
        Attempt to heal from an error using progressive strategies.
        Returns (success, details, strategy_used).

        Args:
            emit_fn: Optional async function to emit WebSocket events (task_id, event_type, data)
        """
        with self.tracer.start_as_current_span("phoenix_healing") as span:
            span.set_attribute("bennie.component", "phoenix")
            span.set_attribute("phoenix.error_category", context.error_category.value)
            span.set_attribute("phoenix.action_type", context.action_type.value)

            # Check circuit breaker before attempting recovery
            if self.circuit_breaker.is_open(context.error_category):
                span.set_attribute("phoenix.circuit_breaker_open", True)
                span.set_status(StatusCode.ERROR, "Circuit breaker open - replan required")

                # Emit circuit breaker open event
                if emit_fn:
                    try:
                        await emit_fn("phoenix.circuit_breaker_open", {
                            "category": context.error_category.value,
                            "circuit_state": self.circuit_breaker.get_state(context.error_category),
                            "healing_report": self.get_healing_report(),
                        })
                    except Exception:
                        pass

                return False, None, None

            strategies = self.select_recovery_strategy(context)
            span.set_attribute("phoenix.strategies_planned", len(strategies))

            # Capture state before attempting recovery
            snapshot = await self.capture_state_snapshot(page)

            for strategy in strategies:
                span.add_event(f"attempting_recovery", {"strategy": strategy.value})

                success, details = await self.execute_recovery(
                    page, context, strategy, elements, dom_summary, goal
                )

                # Emit phoenix.healing_report in real-time for each attempt
                if emit_fn:
                    try:
                        healing_report = self.get_healing_report()
                        healing_report["current_attempt"] = {
                            "strategy": strategy.value,
                            "success": success,
                            "details": details,
                            "error_category": context.error_category.value,
                            "action_type": context.action_type.value,
                        }
                        # Include recovery_hint when REPLAN_WITH_HINT strategy used
                        if strategy == RecoveryStrategy.REPLAN_WITH_HINT and details.get("recovery_hint"):
                            healing_report["recovery_hint"] = details["recovery_hint"]

                        await emit_fn("phoenix.healing_report", healing_report)
                    except Exception as e:
                        # Don't let WebSocket emission failures break healing
                        pass

                if success and strategy != RecoveryStrategy.REPLAN_WITH_HINT:
                    span.set_status(StatusCode.OK)
                    span.set_attribute("phoenix.recovery_success", True)
                    span.set_attribute("phoenix.strategy_used", strategy.value)

                    # Emit recovery succeeded event
                    if emit_fn:
                        try:
                            await emit_fn("phoenix.recovery_succeeded", {
                                "strategy": strategy.value,
                                "details": details,
                                "error_category": context.error_category.value,
                                "healing_report": self.get_healing_report(),
                            })
                        except Exception:
                            pass
                    return True, details, strategy

                elif success and strategy == RecoveryStrategy.REPLAN_WITH_HINT:
                    # Special case: signals need for replanning
                    span.set_status(StatusCode.OK)
                    span.set_attribute("phoenix.replan_needed", True)

                    # Emit replan requested event with recovery_hint
                    if emit_fn:
                        try:
                            await emit_fn("phoenix.replan_requested", {
                                "recovery_hint": details.get("recovery_hint"),
                                "error_category": context.error_category.value,
                                "healing_report": self.get_healing_report(),
                            })
                        except Exception:
                            pass
                    return True, details, strategy

                # Strategy failed, try rollback before next attempt
                if self.state_snapshots:
                    await self.rollback_to_snapshot(page, snapshot)

            span.set_status(StatusCode.ERROR, "All recovery strategies exhausted")
            span.set_attribute("phoenix.recovery_success", False)

            # Emit final healing report on exhaustion
            if emit_fn:
                try:
                    await emit_fn("phoenix.healing_report", {
                        **self.get_healing_report(),
                        "exhausted": True,
                        "final_error_category": context.error_category.value,
                    })
                except Exception:
                    pass

            return False, None, None

    def get_healing_report(self) -> Dict[str, Any]:
        """Generate a report of healing attempts for telemetry."""
        return {
            "task_id": self.task_id,
            "total_attempts": len(self.recovery_history),
            "successful_recoveries": sum(1 for ra in self.recovery_history if ra.success),
            "error_patterns": self.error_patterns,
            "learned_strategies": {
                cat.value: [s.value for s in strats]
                for cat, strats in self.successful_strategies.items()
            },
            "circuit_breakers": self.circuit_breaker.get_all_states(),
            "recovery_history": [
                {
                    "strategy": ra.strategy.value,
                    "success": ra.success,
                    "duration_ms": ra.duration_ms,
                    "timestamp": ra.timestamp,
                    "details": ra.details,
                }
                for ra in self.recovery_history
            ],
        }

    def get_circuit_breaker_status(self) -> Dict[str, Any]:
        """Get current circuit breaker status for all categories."""
        return self.circuit_breaker.get_all_states()

    def is_circuit_open(self, category: ErrorCategory) -> bool:
        """Check if circuit breaker is open for a category."""
        return self.circuit_breaker.is_open(category)


# Global instance per task
_phoenix_healers: Dict[str, PhoenixHealer] = {}


def get_phoenix_healer(task_id: str, browser_manager: Any = None) -> PhoenixHealer:
    """Get or create Phoenix healer for a task."""
    if task_id not in _phoenix_healers:
        if browser_manager is None:
            from backend.execution.browser import BrowserManager
            browser_manager = BrowserManager.get_instance()
        _phoenix_healers[task_id] = PhoenixHealer(task_id, browser_manager)
    return _phoenix_healers[task_id]


def clear_phoenix_healer(task_id: str):
    """Clear Phoenix healer after task completion."""
    _phoenix_healers.pop(task_id, None)