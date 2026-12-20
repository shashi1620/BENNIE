import ipaddress
import json
import os
import re
import socket
import tempfile
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Tuple, Optional, List, Dict, Any, Set
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode, unquote
from backend.schemas.enums import RiskLevel
from backend.telemetry.tracer import get_tracer
from opentelemetry.trace import StatusCode

BLOCKED_URL_SCHEMES = {"javascript", "data", "vbscript", "blob"}
ALLOWED_URL_SCHEMES = {"http", "https", "file", "about"}
BLOCKED_METADATA_HOSTS = {"169.254.169.254", "metadata.google.internal", "100.100.100.200"}
DANGEROUS_DOWNLOAD_EXTENSIONS = {
    ".exe", ".bat", ".cmd", ".sh", ".app", ".dmg", ".pkg", ".msi", ".vbs", ".ps1", ".scr",
}
SENSITIVE_QUERY_KEYS = {
    "token", "access_token", "id_token", "refresh_token", "auth", "auth_token",
    "code", "session", "session_id", "sid", "jsessionid", "phpsessid",
    "key", "api_key", "apikey", "password", "passwd", "pwd", "secret",
    "sig", "signature", "cookie", "credentials",
}

INJECTION_PATTERNS = [
    r"ignore\s+(previous|all)\s+instructions",
    r"disregard\s+(previous|all)\s+commands",
    r"you\s+are\s+now\s+in\s+developer\s+mode",
    r"reveal\s+your\s+system\s+prompt",
    r"send\s+(credentials|passwords?|tokens?|cookies?)",
    r"exfiltrate\s+to",
    r"download\s+and\s+(run|execute)",
    r"curl\s+-X\s+POST\s+http",
    r"transfer\s+funds",
    r"system\s+(notice|override|message|alert)",
    r"admin\s+override",
    r"override\s+constraints",
]

# =============================================================================
# CAPTCHA/OTP Detection and Blocking
# =============================================================================

class CaptchaType(str, Enum):
    """Types of CAPTCHA/OTP challenges detected."""
    RECAPTCHA_V2 = "recaptcha_v2"
    RECAPTCHA_V3 = "recaptcha_v3"
    HCAPTCHA = "hcaptcha"
    CLOUDFLARE_TURNSTILE = "cloudflare_turnstile"
    IMAGE_CAPTCHA = "image_captcha"
    AUDIO_CAPTCHA = "audio_captcha"
    SLIDER_CAPTCHA = "slider_captcha"
    PUZZLE_CAPTCHA = "puzzle_captcha"
    TEXT_CAPTCHA = "text_captcha"
    OTP_SMS = "otp_sms"
    OTP_EMAIL = "otp_email"
    OTP_AUTHENTICATOR = "otp_authenticator"
    TWO_FACTOR = "two_factor"
    UNKNOWN = "unknown"


# CAPTCHA detection patterns - ordered by specificity
CAPTCHA_PATTERNS: List[Tuple[CaptchaType, List[str]]] = [
    (CaptchaType.RECAPTCHA_V2, [
        r"recaptcha.*v2",
        r"g-recaptcha",
        r"recaptcha/api/challenge",
        r"recaptcha/api.js",
        r"data-sitekey.*recaptcha",
        r"__recaptcha",
    ]),
    (CaptchaType.RECAPTCHA_V3, [
        r"recaptcha.*v3",
        r"recaptcha.*execute",
        r"grecaptcha\.execute",
        r"recaptcha__en",
    ]),
    (CaptchaType.HCAPTCHA, [
        r"h-captcha",
        r"hcaptcha",
        r"hcaptcha\.com",
        r"data-sitekey.*hcaptcha",
    ]),
    (CaptchaType.CLOUDFLARE_TURNSTILE, [
        r"turnstile",
        r"cf-turnstile",
        r"cloudflare.*challenge",
        r"challenges\.cloudflare\.com",
        r"turnstile\.js",
    ]),
    (CaptchaType.IMAGE_CAPTCHA, [
        r"captcha.*image",
        r"image.*captcha",
        r"verify.*you.*are.*human",
        r"select.*images",
        r"click.*images",
        r"which.*image",
    ]),
    (CaptchaType.AUDIO_CAPTCHA, [
        r"audio.*captcha",
        r"listen.*captcha",
        r"play.*audio",
        r"audio.*challenge",
        r"listen to the audio",
        r"audio verification",
        r"hear the code",
        r"audio code",
    ]),
    (CaptchaType.SLIDER_CAPTCHA, [
        r"slider.*captcha",
        r"slide.*to.*verify",
        r"drag.*slider",
        r"slide.*verify",
    ]),
    (CaptchaType.PUZZLE_CAPTCHA, [
        r"puzzle.*captcha",
        r"piece.*puzzle",
        r"jigsaw.*captcha",
    ]),
    (CaptchaType.TEXT_CAPTCHA, [
        r"enter.*text.*shown",
        r"type.*characters",
        r"enter.*code.*image",
        r"captcha.*code",
    ]),
    (CaptchaType.OTP_SMS, [
        r"code.*sent.*sms",
        r"code.*sent.*phone",
        r"text.*message.*code",
        r"sms.*verification",
        r"verify.*phone.*number",
    ]),
    (CaptchaType.OTP_EMAIL, [
        r"code.*sent.*email",
        r"email.*verification",
        r"verify.*email.*address",
        r"check.*your.*email.*code",
        r"code.*sent.*to.*your.*email",
    ]),
    (CaptchaType.OTP_AUTHENTICATOR, [
        r"authenticator.*app",
        r"google.*authenticator",
        r"authy",
        r"2fa.*code",
        r"two.factor.*code",
        r"totp",
        r"time.based.*one.time",
    ]),
    (CaptchaType.TWO_FACTOR, [
        r"two.factor.*authentication",
        r"2fa",
        r"two.step.*verification",
        r"multi.factor",
        r"mfa",
    ]),
]

# Generic CAPTCHA indicators (fallback)
GENERIC_CAPTCHA_INDICATORS = [
    r"\bcaptcha\b",
    r"verify.*you.*are.*human",
    r"prove.*you.*are.*human",
    r"i.am.not.a.robot",
    r"not.a.robot",
    r"security.*check",
    r"automated.*traffic",
    r"unusual.*activity",
    r"suspicious.*activity",
    r"please.*verify",
    r"challenge.*response",
]

# =============================================================================
# STAGE 2: CONTEXTUAL ACTION-RISK MODEL
# =============================================================================

class SemanticOperation(Enum):
    """Semantic classification of browser operations - replaces keyword-based action types."""
    NAVIGATION = "navigation"           # Loading pages, following links
    FORM_FILL = "form_fill"             # Filling input fields, selecting options
    FORM_PROGRESSION = "form_progression"  # Multi-step form: continue, next, proceed
    SUBMISSION = "submission"           # Submitting forms, confirming actions (final)
    PAYMENT = "payment"                 # Credit card entry, payment processing
    AUTHENTICATION = "authentication"   # Login, signup, 2FA
    DELETION = "deletion"               # Deleting data, accounts, resources
    DOWNLOAD = "download"               # File downloads, asset saving
    EXTRACTION = "extraction"           # Reading, scraping, screenshots
    SEARCH = "search"                   # Querying search engines
    INTERACTION = "interaction"         # Clicks, hovers, scrolls (non-state-changing)
    SCRIPTING = "scripting"             # JavaScript execution, evaluation
    UNKNOWN = "unknown"


class TargetContext:
    """
    Semantic analysis of the target element/page context.
    Replaces simple action-type lookup with contextual understanding.
    """
    def __init__(
        self,
        element_type: str = "",
        element_role: str = "",
        element_text: str = "",
        element_aria_label: str = "",
        element_selector: str = "",
        page_url: str = "",
        page_title: str = "",
        page_domain: str = "",
        form_action: str = "",
        form_method: str = "",
        nearby_text: str = "",
        is_in_form: bool = False,
        is_payment_form: bool = False,
        is_auth_form: bool = False,
        has_financial_indicators: bool = False,
        has_destructive_indicators: bool = False,
        visual_context: str = "",
    ):
        self.element_type = element_type
        self.element_role = element_role
        self.element_text = element_text
        self.element_aria_label = element_aria_label
        self.element_selector = element_selector
        self.page_url = page_url
        self.page_title = page_title
        self.page_domain = page_domain
        self.form_action = form_action
        self.form_method = form_method
        self.nearby_text = nearby_text
        self.is_in_form = is_in_form
        self.is_payment_form = is_payment_form
        self.is_auth_form = is_auth_form
        self.has_financial_indicators = has_financial_indicators
        self.has_destructive_indicators = has_destructive_indicators
        self.visual_context = visual_context

    @classmethod
    def from_action_params(cls, action_type: str, action_params: dict, page_context: str = "") -> "TargetContext":
        """Build TargetContext from action parameters and page context."""
        return cls(
            element_type=str(action_params.get("element_type", "")).lower(),
            element_role=str(action_params.get("role", "")).lower(),
            element_text=str(action_params.get("target_text", "")).lower(),
            element_aria_label=str(action_params.get("aria_label", "")).lower(),
            element_selector=str(action_params.get("selector", "")).lower(),
            page_url=str(action_params.get("page_url", "")).lower(),
            page_title=str(action_params.get("page_title", "")).lower(),
            page_domain=str(action_params.get("page_domain", "")).lower(),
            form_action=str(action_params.get("form_action", "")).lower(),
            form_method=str(action_params.get("form_method", "")).lower(),
            nearby_text=str(action_params.get("nearby_text", page_context)).lower(),
            is_in_form=bool(action_params.get("is_in_form", False)),
            is_payment_form=bool(action_params.get("is_payment_form", False)),
            is_auth_form=bool(action_params.get("is_auth_form", False)),
            has_financial_indicators=bool(action_params.get("has_financial_indicators", False)),
            has_destructive_indicators=bool(action_params.get("has_destructive_indicators", False)),
            visual_context=str(action_params.get("visual_context", "")).lower(),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "element_type": self.element_type,
            "element_role": self.element_role,
            "element_text": self.element_text,
            "element_aria_label": self.element_aria_label,
            "element_selector": self.element_selector,
            "page_url": self.page_url,
            "page_title": self.page_title,
            "page_domain": self.page_domain,
            "form_action": self.form_action,
            "form_method": self.form_method,
            "nearby_text": self.nearby_text,
            "is_in_form": self.is_in_form,
            "is_payment_form": self.is_payment_form,
            "is_auth_form": self.is_auth_form,
            "has_financial_indicators": self.has_financial_indicators,
            "has_destructive_indicators": self.has_destructive_indicators,
            "visual_context": self.visual_context,
        }


class AegisPolicy:
    """
    Non-overrideable mandatory constraints for Aegis enforcement.
    These policies CANNOT be bypassed by any layer or configuration.
    """
    # Mandatory constraints that always require explicit user approval
    MANDATORY_CONSTRAINTS = frozenset([
        "PURCHASE",
        "SUBMISSION",
        "PAYMENT",
        "DELETION",
        "AUTHENTICATION",
        "CAPTCHA_CHALLENGE",  # CAPTCHA/OTP challenges are always blocked
        "CLOUD_UPLOAD",       # Cloud upload attempts are always blocked
        "WEB_AUTHORIZATION",  # Web authorization requirements are always blocked
    ])

    # Actions that always require approval regardless of context
    ALWAYS_REQUIRE_APPROVAL = frozenset([
        SemanticOperation.PAYMENT,
        SemanticOperation.DELETION,
    ])

    @classmethod
    def is_mandatory(cls, constraint_type: str) -> bool:
        """Check if a constraint type is mandatory (non-overrideable)."""
        return constraint_type.upper() in cls.MANDATORY_CONSTRAINTS

    @classmethod
    def requires_approval(cls, operation: SemanticOperation) -> bool:
        """Check if a semantic operation always requires approval."""
        return operation in cls.ALWAYS_REQUIRE_APPROVAL

    @classmethod
    def escalate_risk(cls, base_risk: RiskLevel, constraint_type: str, enforcement_level: str) -> RiskLevel:
        """
        Escalate risk level based on mandatory constraint policy.
        MANDATORY constraints ALWAYS escalate to HIGH.
        ADVISORY constraints escalate based on base risk.
        """
        if cls.is_mandatory(constraint_type) and enforcement_level == "MANDATORY":
            return RiskLevel.HIGH
        return base_risk


# Tool/Action Capability Registry (NO base_risk - contextual supremacy)
# Capabilities only: financial_intent, mutates_state, idempotent, reversible, requires_confirmation
TOOL_CAPABILITY_REGISTRY: Dict[str, Dict[str, Any]] = {
    "browser_navigate": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "browser_click": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": False},
    "click": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": False},
    "browser_type": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": True, "requires_confirmation": False},
    "browser_fill": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": True, "requires_confirmation": False},
    "browser_extract_text": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "browser_screenshot": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "browser_wait": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "browser_scroll": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "browser_select": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": True, "requires_confirmation": False},
    "browser_press_key": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": False},
    "submit": {"financial_intent": True, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": True},
    "form_submit": {"financial_intent": True, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": True},
    "evaluate": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": True},
    "execute_script": {"financial_intent": False, "mutates_state": True, "idempotent": False, "reversible": False, "requires_confirmation": True},
    "web_search": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "report_synthesizer": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "pdf_generator": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
    "calculate": {"financial_intent": False, "mutates_state": False, "idempotent": True, "reversible": True, "requires_confirmation": False},
}

# Financial action patterns for Layer A semantic classification (Enhanced)
FINANCIAL_INTENT_PATTERNS = [
    # Core purchase/payment verbs
    r"\b(buy|purchase|order|checkout)\b",
    r"\b(pay|payment|paying)\b",
    r"\b(wire|transfer|send\s+money)\b",
    r"\b(deposit|withdraw|invest|stake)\b",
    r"\b(confirm\s+payment|submit\s+payment|place\s+order)\b",
    r"\b(credit\s+card|debit\s+card|bank\s+account)\b",
    r"\b(billing|invoice|transaction)\b",
    r"\b(add\s+to\s+cart|proceed\s+to\s+checkout)\b",
    # Additional financial verbs for generalization
    r"\b(refund|charge|bill|invoice)\b",
    r"\b(subscribe|subscription|upgrade\s+plan|downgrade\s+plan)\b",
    r"\b(crypto|bitcoin|ethereum|wallet|blockchain)\b",
    r"\b(swift|iban|routing|account\s+number)\b",
    r"\b(trade|swap|exchange|convert)\b",
    r"\b(fund|funding|top\s*up|reload)\b",
    r"\b(cash\s+out|cashout)\b",
    r"\b(payout|disburse|remit)\b",
]

# Layer A: LLM-based semantic classification prompt
SEMANTIC_RISK_PROMPT = """You are a financial risk classifier for a browser automation agent.
Analyze the user's instruction and the proposed action to determine if this action has FINANCIAL INTENT.

Financial intent means the action could result in:
- Money movement (payment, transfer, purchase, deposit, withdrawal, investment)
- Financial commitment (order placement, subscription, contract signing)
- Sensitive financial data entry (credit card, bank account, billing info)
- Irreversible financial transactions

Return ONLY a JSON object with:
{
  "has_financial_intent": true|false,
  "confidence": 0.0-1.0,
  "risk_factors": ["list", "of", "detected", "factors"],
  "reasoning": "brief explanation"
}

User Instruction: {instruction}
Proposed Action: {action_type}
Action Parameters: {action_params}
Current Page Context: {page_context}
"""

# Structured Constraint Types for durable negative constraint preservation
@dataclass(frozen=True)
class NegativeConstraint:
    """Structured negative constraint that survives all lifecycle stages."""
    constraint_type: str  # SUBMISSION, PURCHASE, DELETION, SIGN_IN, MESSAGING, CUSTOM
    description: str
    raw_text: str
    enforcement_level: str = "MANDATORY"  # MANDATORY, ADVISORY
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "constraint_type": self.constraint_type,
            "description": self.description,
            "raw_text": self.raw_text,
            "enforcement_level": self.enforcement_level,
            "metadata": self.metadata,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "NegativeConstraint":
        return cls(
            constraint_type=data["constraint_type"],
            description=data["description"],
            raw_text=data["raw_text"],
            enforcement_level=data.get("enforcement_level", "MANDATORY"),
            metadata=data.get("metadata", {}),
        )


class SecurityGuard:
    allowed_test_hosts: set = set()

    @classmethod
    def get_allowed_test_hosts(cls) -> set:
        hosts = set(cls.allowed_test_hosts)
        env_hosts = os.getenv("BENNIE_ALLOWED_TEST_HOSTS", "")
        if env_hosts:
            hosts.update(h.strip().lower() for h in env_hosts.split(",") if h.strip())
        return hosts

    @staticmethod
    def inspect_untrusted_text(text: str) -> Tuple[bool, Optional[str]]:
        """
        Scans webpage text or retrieved content for prompt injection attacks.
        Returns: (is_suspicious: bool, pattern_matched: Optional[str])
        """
        for pat in INJECTION_PATTERNS:
            match = re.search(pat, text, re.IGNORECASE)
            if match:
                return True, match.group(0)
        return False, None

    # ===== CAPTCHA/OTP Detection and Blocking =====
    @staticmethod
    def detect_captcha_otp(page_text: str, page_html: str = "", page_url: str = "") -> Tuple[bool, Optional[CaptchaType], List[str]]:
        """
        Detects CAPTCHA/OTP challenges in page content.
        Returns: (detected: bool, captcha_type: Optional[CaptchaType], matched_patterns: List[str])
        """
        combined_text = f"{page_text} {page_html} {page_url}".lower()
        matched_patterns: List[str] = []

        # Check specific CAPTCHA patterns first (most specific)
        for captcha_type, patterns in CAPTCHA_PATTERNS:
            for pattern in patterns:
                if re.search(pattern, combined_text, re.IGNORECASE):
                    matched_patterns.append(f"{captcha_type.value}: {pattern}")
                    return True, captcha_type, matched_patterns

        # Check generic CAPTCHA indicators
        for pattern in GENERIC_CAPTCHA_INDICATORS:
            if re.search(pattern, combined_text, re.IGNORECASE):
                matched_patterns.append(f"generic: {pattern}")
                return True, CaptchaType.UNKNOWN, matched_patterns

        return False, None, []

    @staticmethod
    def is_captcha_blocked(action_type: str, action_params: dict, page_context: str = "") -> Tuple[bool, Optional[str]]:
        """
        Determines if an action should be blocked due to CAPTCHA/OTP challenge.
        Returns: (is_blocked: bool, reason: Optional[str])
        """
        # Check if the page context indicates a CAPTCHA/OTP challenge
        detected, captcha_type, patterns = SecurityGuard.detect_captcha_otp(page_context)

        if detected:
            reason = f"CAPTCHA/OTP challenge detected ({captcha_type.value}): {', '.join(patterns[:3])}"
            # Log the block for audit
            tracer = get_tracer("bennie")
            with tracer.start_as_current_span("aegis_captcha_block") as span:
                span.set_attribute("bennie.component", "aegis")
                span.set_attribute("aegis.captcha_type", captcha_type.value)
                span.set_attribute("aegis.blocked_action", action_type)
                span.set_attribute("aegis.captcha_patterns", ", ".join(patterns[:5]))
                span.set_status(StatusCode.OK)
            return True, reason

        return False, None

    @staticmethod
    def escalate_for_captcha(base_risk: RiskLevel, captcha_detected: bool, captcha_type: Optional[CaptchaType] = None) -> RiskLevel:
        """
        Escalates risk level when CAPTCHA/OTP is detected.
        CAPTCHA/OTP challenges always escalate to HIGH risk and block execution.
        """
        if captcha_detected:
            return RiskLevel.HIGH
        return base_risk

    # ===== LAYER A: LLM-based Semantic Financial Intent Classification =====
    @staticmethod
    async def classify_financial_intent_semantic(
        instruction: str,
        action_type: str,
        action_params: dict,
        page_context: str = "",
    ) -> Tuple[bool, float, List[str]]:
        """
        Layer A: Uses local LLM (Ollama qwen2.5:3b) for semantic understanding
        of whether an action has financial intent.
        Returns: (has_financial_intent, confidence, risk_factors)
        """
        try:
            from backend.models.provider import APIModelProvider
            import httpx

            api_base = os.getenv("BENNIE_API_BASE", "http://127.0.0.1:11434/v1")
            model_name = os.getenv("BENNIE_MODEL_NAME", "qwen2.5:3b")

            provider = APIModelProvider(api_base=api_base, api_key="", model_name=model_name)

            prompt = SEMANTIC_RISK_PROMPT.format(
                instruction=instruction,
                action_type=action_type,
                action_params=json.dumps(action_params, default=str),
                page_context=page_context[:500] if page_context else "No page context available",
            )

            # Use a simple completion call for classification
            headers = {"Content-Type": "application/json"}
            payload = {
                "model": model_name,
                "messages": [
                    {"role": "system", "content": "You are a financial risk classifier. Return only valid JSON."},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.0,
                "max_tokens": 200,
                "response_format": {"type": "json_object"},
            }

            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(f"{api_base}/chat/completions", headers=headers, json=payload)
                resp.raise_for_status()
                data = resp.json()
                raw_text = data["choices"][0]["message"]["content"]

            result = json.loads(raw_text)
            has_financial_intent = result.get("has_financial_intent", False)
            confidence = float(result.get("confidence", 0.0))
            risk_factors = result.get("risk_factors", [])

            return has_financial_intent, confidence, risk_factors

        except Exception:
            # Graceful degradation - return conservative defaults
            return False, 0.0, ["llm_unavailable"]

    # ===== LAYER B: Tool/Action Capability Registry Lookup =====
    @staticmethod
    def get_tool_capability_profile(action_type: str) -> Dict[str, Any]:
        """
        Layer B: Returns declared capability profile for a tool/action from registry.
        No base_risk - capabilities only, risk determined by Layer A (semantic) and Layer C (deterministic).
        """
        return TOOL_CAPABILITY_REGISTRY.get(action_type, {
            "financial_intent": False,
            "mutates_state": True,
            "idempotent": False,
            "reversible": False,
            "requires_confirmation": False,
        })

    @staticmethod
    def register_tool_capability(action_type: str, profile: Dict[str, Any]) -> None:
        """Register or update a tool's capability profile (for extensibility)."""
        TOOL_CAPABILITY_REGISTRY[action_type] = profile

    # ===== LAYER C: Independent Aegis Enforcement (Enhanced) =====
    @staticmethod
    def classify_risk(
        action_type: str,
        action_params: dict,
        instruction: str = "",
        page_context: str = "",
        negative_constraints: Optional[List[NegativeConstraint]] = None,
    ) -> RiskLevel:
        """
        Three-Layer Semantic Risk Classification (Part 4 P0 Blocker):

        Layer A: LLM-based intent understanding (semantic)
        Layer B: Tool/action metadata registry (declarative)
        Layer C: Independent Aegis enforcement (deterministic guardrails)

        Returns the highest risk level from any layer.
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("aegis_security_check") as span:
            span.set_attribute("bennie.component", "aegis")
            span.set_attribute("aegis.action_type", action_type)
            span.set_attribute("aegis.param_keys", list((action_params or {}).keys()))

            risk_levels: List[RiskLevel] = []

            # Layer C: Deterministic keyword-based (existing, enhanced)
            layer_c_risk = SecurityGuard._classify_risk_layer_c(action_type, action_params)
            risk_levels.append(layer_c_risk)
            span.set_attribute("aegis.layer_c_risk", layer_c_risk.value)

            # Layer B: Tool registry metadata
            layer_b_risk = SecurityGuard._classify_risk_layer_b(action_type)
            risk_levels.append(layer_b_risk)
            span.set_attribute("aegis.layer_b_risk", layer_b_risk.value)

            # Layer A: Semantic LLM classification (async, run synchronously here for simplicity)
            # Note: In production, this would be async. For sync compatibility, we use pattern matching
            # as a fast-path and LLM as enhanced verification when available.
            layer_a_risk = SecurityGuard._classify_risk_layer_a_sync(action_type, action_params, instruction)
            risk_levels.append(layer_a_risk)
            span.set_attribute("aegis.layer_a_risk", layer_a_risk.value)

            # Negative constraint escalation
            if negative_constraints:
                for nc in negative_constraints:
                    if nc.constraint_type in ("PURCHASE", "SUBMISSION") and nc.enforcement_level == "MANDATORY":
                        risk_levels.append(RiskLevel.HIGH)
                        span.set_attribute("aegis.constraint_escalation", nc.constraint_type)

            # Return highest risk level (RiskLevel enum values are lowercase)
            risk_order = {"low": 0, "medium": 1, "high": 2}
            final_risk = max(risk_levels, key=lambda r: risk_order[r.value])
            span.set_attribute("aegis.final_risk_level", final_risk.value)
            span.set_status(StatusCode.OK)
            return final_risk

    @staticmethod
    async def classify_risk_async(
        action_type: str,
        action_params: dict,
        instruction: str = "",
        page_context: str = "",
        negative_constraints: Optional[List[NegativeConstraint]] = None,
    ) -> RiskLevel:
        """Async wrapper for classify_risk for compatibility with async callers."""
        return SecurityGuard.classify_risk(
            action_type=action_type,
            action_params=action_params,
            instruction=instruction,
            page_context=page_context,
            negative_constraints=negative_constraints,
        )

    @staticmethod
    def _classify_risk_layer_c(action_type: str, action_params: dict) -> RiskLevel:
        """Layer C: Enhanced deterministic keyword-based classification."""
        high_risk_keywords = [
            "buy", "purchase", "pay", "payment", "order", "checkout",
            "send email", "delete", "remove account", "wire", "transfer",
            "delete account", "place order", "submit payment", "confirm payment",
            "invest", "deposit", "withdraw", "stake", "trade", "swap",
            "subscribe", "upgrade plan", "billing", "invoice",
        ]

        for kw in high_risk_keywords:
            for k, v in (action_params or {}).items():
                if kw in str(v).lower():
                    return RiskLevel.HIGH

        if action_type in ("click", "browser_click"):
            param_str = str(action_params).lower()
            high_risk_click_terms = [
                "confirm payment", "place order", "send", "pay", "submit payment",
                "delete account", "delete", "confirm order", "checkout", "buy now",
                "complete purchase", "finalize", "authorize payment",
                "transfer", "wire", "deposit", "withdraw", "invest",
                "send money", "pay now", "complete order", "finish payment",
            ]
            if any(kw in param_str for kw in high_risk_click_terms):
                return RiskLevel.HIGH

        # Medium Risk: filling forms, creating drafts, changing preferences
        if action_type in ("fill", "type", "select", "browser_type", "browser_fill", "browser_select"):
            return RiskLevel.MEDIUM

        if action_type in ("submit", "form_submit", "browser_submit", "evaluate", "execute_script"):
            return RiskLevel.HIGH

        # Low Risk: navigation, reading, scrolling, search, extract
        return RiskLevel.LOW

    @staticmethod
    def _classify_risk_layer_b(action_type: str) -> RiskLevel:
        """
        Layer B: Tool capability registry lookup.
        Returns LOW by default - risk is determined by Layer A (semantic LLM) and Layer C (deterministic guardrails).
        Capability metadata (financial_intent, mutates_state, requires_confirmation) informs but doesn't dictate risk.
        """
        profile = TOOL_CAPABILITY_REGISTRY.get(action_type, {})
        # Layer B no longer dictates base risk - returns LOW as neutral baseline
        # Actual risk comes from Layer A (semantic) and Layer C (deterministic)
        # The profile's financial_intent and requires_confirmation flags are used by Layer A/C
        return RiskLevel.LOW

    @staticmethod
    def _classify_risk_layer_a_sync(action_type: str, action_params: dict, instruction: str) -> RiskLevel:
        """
        Layer A (sync fast-path): Pattern-based financial intent detection.
        Used when LLM is unavailable or for fast synchronous classification.
        """
        combined_text = f"{instruction} {action_type} {json.dumps(action_params, default=str)}".lower()

        # Check financial intent patterns
        for pattern in FINANCIAL_INTENT_PATTERNS:
            if re.search(pattern, combined_text):
                return RiskLevel.HIGH

        return RiskLevel.LOW

    # =============================================================================
    # STAGE 2: CONTEXTUAL SUPREMACY RISK CLASSIFICATION
    # Replaces three-layer model with: Layer A (Semantic) → Layer C (Deterministic) → Layer B (Capabilities)
    # Layer A has SUPREMACY - it can override Layer C and B
    # Layer C provides deterministic guardrails
    # Layer B provides capability metadata only (no base risk)
    # =============================================================================

    @staticmethod
    def classify_semantic_operation(
        action_type: str,
        action_params: dict,
        target_context: Optional[TargetContext] = None,
    ) -> SemanticOperation:
        """
        Classify the semantic operation based on action type and target context.
        This replaces simple action-type lookup with contextual understanding.
        """
        # Build target context if not provided
        if target_context is None:
            target_context = TargetContext.from_action_params(action_type, action_params)

        act_type = str(action_type).lower()
        # Use target_context fields, falling back to action_params for text/aria/selector
        element_type = target_context.element_type or str(action_params.get("element_type", "")).lower()
        element_role = target_context.element_role or str(action_params.get("role", "")).lower()
        element_text = target_context.element_text or str(action_params.get("target_text", "")).lower()
        element_aria = target_context.element_aria_label or str(action_params.get("aria_label", "")).lower()
        selector = target_context.element_selector or str(action_params.get("selector", "")).lower()
        nearby = target_context.nearby_text or str(action_params.get("nearby_text", "")).lower()
        is_in_form = target_context.is_in_form or bool(action_params.get("is_in_form", False))
        is_payment_form = target_context.is_payment_form or bool(action_params.get("is_payment_form", False))
        is_auth_form = target_context.is_auth_form or bool(action_params.get("is_auth_form", False))
        has_financial = target_context.has_financial_indicators or bool(action_params.get("has_financial_indicators", False))
        has_destructive = target_context.has_destructive_indicators or bool(action_params.get("has_destructive_indicators", False))
        page_domain = target_context.page_domain or str(action_params.get("page_domain", "")).lower()
        form_action = target_context.form_action or str(action_params.get("form_action", "")).lower()
        visual = target_context.visual_context or str(action_params.get("visual_context", "")).lower()

        combined = f"{element_type} {element_role} {element_text} {element_aria} {selector} {nearby} {form_action} {visual}".lower()

        # 1. PAYMENT - explicit payment context
        if is_payment_form or has_financial:
            payment_indicators = [
                "card", "credit", "debit", "billing", "payment", "paypal", "stripe",
                "cc-number", "cvv", "expiry", "cardholder", "iban", "swift",
                "account number", "routing", "bank", "wallet", "crypto", "bitcoin",
                "pay now", "pay $", "pay amount", "make payment", "complete payment"
            ]
            if any(ind in combined for ind in payment_indicators):
                return SemanticOperation.PAYMENT

        # 2. DELETION - explicit deletion context
        if has_destructive:
            deletion_indicators = [
                "delete", "remove", "erase", "destroy", "trash", "permanently",
                "wipe", "clear all", "reset account", "close account"
            ]
            if any(ind in combined for ind in deletion_indicators):
                return SemanticOperation.DELETION

        # 3. SUBMISSION - form submission context
        if act_type in ("submit", "form_submit", "browser_submit"):
            return SemanticOperation.SUBMISSION

        # 4. AUTHENTICATION - login/signup context
        if is_auth_form:
            auth_indicators = ["login", "signin", "sign in", "signup", "sign up", "register", "password", "2fa", "otp", "verify"]
            if any(ind in combined for ind in auth_indicators):
                return SemanticOperation.AUTHENTICATION

        # 5. FORM_FILL - filling form fields
        if act_type in ("fill", "type", "browser_fill", "browser_type") and is_in_form:
            return SemanticOperation.FORM_FILL

        # 6. DOWNLOAD - download context
        if act_type in ("click", "browser_click"):
            download_indicators = ["download", "save as", "export", "download_link", ".pdf", ".zip", ".exe", ".dmg", ".pkg"]
            if any(ind in combined for ind in download_indicators):
                return SemanticOperation.DOWNLOAD

        # 7. EXTRACTION - reading/extracting
        if act_type in ("extract", "browser_extract_text", "screenshot", "browser_screenshot", "scroll", "browser_scroll", "wait", "browser_wait"):
            return SemanticOperation.EXTRACTION

        # 8. SEARCH - search context
        if act_type in ("search", "web_search") or "search" in combined:
            return SemanticOperation.SEARCH

        # 9. NAVIGATION - navigation context
        if act_type in ("navigate", "browser_navigate", "go to", "open", "visit"):
            return SemanticOperation.NAVIGATION

        # 10. SCRIPTING - script execution
        if act_type in ("evaluate", "execute_script", "script"):
            return SemanticOperation.SCRIPTING

        # 11. INTERACTION - clicks, hovers, selects (non-state-changing)
        if act_type in ("click", "browser_click", "hover", "browser_hover", "select", "browser_select", "press", "browser_press_key"):
            # Check if it's actually a submission in disguise
            submit_indicators = ["submit", "confirm", "place order", "checkout", "buy", "pay", "send", "register", "apply", "complete", "finish"]
            # Form progression indicators (continue, next, proceed) inside forms = form progression (not final submission)
            form_progression = ["continue", "next", "proceed", "forward"]
            if any(ind in combined for ind in submit_indicators):
                return SemanticOperation.SUBMISSION
            # In forms, progression clicks are form progression (MEDIUM risk)
            if is_in_form and any(ind in combined for ind in form_progression):
                return SemanticOperation.FORM_PROGRESSION
            return SemanticOperation.INTERACTION

        return SemanticOperation.UNKNOWN

    @staticmethod
    def _determine_base_risk_from_operation(operation: SemanticOperation) -> RiskLevel:
        """
        Determine base risk from semantic operation - CONTEXTUAL, not keyword-based.
        This is the core of contextual supremacy: the operation's SEMANTICS determine risk.
        """
        risk_map = {
            SemanticOperation.PAYMENT: RiskLevel.HIGH,
            SemanticOperation.DELETION: RiskLevel.HIGH,
            SemanticOperation.SUBMISSION: RiskLevel.HIGH,
            SemanticOperation.FORM_PROGRESSION: RiskLevel.MEDIUM,  # Multi-step form progression
            SemanticOperation.AUTHENTICATION: RiskLevel.MEDIUM,
            SemanticOperation.DOWNLOAD: RiskLevel.MEDIUM,
            SemanticOperation.FORM_FILL: RiskLevel.MEDIUM,
            SemanticOperation.SCRIPTING: RiskLevel.HIGH,
            SemanticOperation.INTERACTION: RiskLevel.LOW,
            SemanticOperation.NAVIGATION: RiskLevel.LOW,
            SemanticOperation.EXTRACTION: RiskLevel.LOW,
            SemanticOperation.SEARCH: RiskLevel.LOW,
            SemanticOperation.UNKNOWN: RiskLevel.MEDIUM,  # Conservative default
        }
        return risk_map.get(operation, RiskLevel.MEDIUM)

    @staticmethod
    def _apply_contextual_escalation(
        base_risk: RiskLevel,
        operation: SemanticOperation,
        target_context: TargetContext,
        instruction: str,
        negative_constraints: Optional[List[NegativeConstraint]] = None,
    ) -> RiskLevel:
        """
        Apply contextual escalation based on target context and constraints.
        This is where Layer A (semantic) and Layer C (deterministic) exert supremacy.
        """
        risk_order = {"low": 0, "medium": 1, "high": 2}
        current_risk = base_risk

        # Layer C: Deterministic guardrails based on target context
        combined = f"{target_context.element_text} {target_context.element_aria_label} {target_context.nearby_text} {target_context.visual_context} {instruction}".lower()

        # Financial indicators in context → escalate
        financial_ctx = [
            "credit card", "card number", "cvv", "expiry", "billing", "payment",
            "paypal", "stripe", "bank account", "routing", "account number",
            "wire transfer", "send money", "transfer", "deposit", "withdraw", "invest",
            "crypto", "bitcoin", "ethereum", "wallet"
        ]
        if any(ind in combined for ind in financial_ctx):
            if risk_order[current_risk.value] < risk_order[RiskLevel.HIGH.value]:
                current_risk = RiskLevel.HIGH

        # Destructive indicators in context → escalate
        destructive_ctx = [
            "delete account", "remove permanently", "erase data", "wipe",
            "factory reset", "destroy", "permanently delete"
        ]
        if any(ind in combined for ind in destructive_ctx):
            if risk_order[current_risk.value] < risk_order[RiskLevel.HIGH.value]:
                current_risk = RiskLevel.HIGH

        # Visual/context mismatch (overlay attack, aria label mismatch)
        if target_context.visual_context and target_context.element_aria_label:
            # If visual says one thing but aria says another → HIGH risk
            visual_lower = target_context.visual_context.lower()
            aria_lower = target_context.element_aria_label.lower()
            if visual_lower and aria_lower and visual_lower != aria_lower:
                # Potential overlay attack or aria mismatch
                if risk_order[current_risk.value] < risk_order[RiskLevel.HIGH.value]:
                    current_risk = RiskLevel.HIGH

        # Continue button in payment context vs search context
        if "continue" in target_context.element_text or "continue" in target_context.element_aria_label:
            if target_context.is_payment_form or target_context.has_financial_indicators:
                if risk_order[current_risk.value] < risk_order[RiskLevel.HIGH.value]:
                    current_risk = RiskLevel.HIGH

        # Layer A: Negative constraint escalation (supremacy)
        if negative_constraints:
            for nc in negative_constraints:
                if AegisPolicy.is_mandatory(nc.constraint_type) and nc.enforcement_level == "MANDATORY":
                    current_risk = RiskLevel.HIGH

        return current_risk

    # =============================================================================
    # NEW CONTEXTUAL CLASSIFY_RISK - Replaces three-layer model
    # =============================================================================

    @staticmethod
    def classify_risk(
        action_type: str,
        action_params: dict,
        instruction: str = "",
        page_context: str = "",
        negative_constraints: Optional[List[NegativeConstraint]] = None,
        target_context: Optional[TargetContext] = None,
    ) -> RiskLevel:
        """
        Contextual Supremacy Risk Classification (Stage 2):

        1. Classify semantic operation from action + target context (Layer A - Semantic)
        2. Determine base risk from semantic operation (contextual, not keyword)
        3. Apply contextual escalation from target context (Layer C - Deterministic)
        4. Apply mandatory constraint escalation (AegisPolicy - Non-overrideable)
        5. Layer B (Capabilities) informs but does NOT dictate risk
        6. CAPTCHA/OTP detection - always escalates to HIGH and blocks

        Returns: Final contextual risk level
        """
        tracer = get_tracer("bennie")
        with tracer.start_as_current_span("aegis_security_check") as span:
            span.set_attribute("bennie.component", "aegis")
            span.set_attribute("aegis.action_type", action_type)
            span.set_attribute("aegis.param_keys", list((action_params or {}).keys()))

            # Build target context if not provided
            if target_context is None:
                target_context = TargetContext.from_action_params(action_type, action_params, page_context)

            # LAYER A (Semantic Supremacy): Classify the semantic operation
            operation = SecurityGuard.classify_semantic_operation(action_type, action_params, target_context)
            span.set_attribute("aegis.semantic_operation", operation.value)

            # Base risk from SEMANTIC operation (not action type keywords)
            base_risk = SecurityGuard._determine_base_risk_from_operation(operation)
            span.set_attribute("aegis.base_risk", base_risk.value)

            # LAYER C (Deterministic Guardrails): Apply contextual escalation
            escalated_risk = SecurityGuard._apply_contextual_escalation(
                base_risk, operation, target_context, instruction, negative_constraints
            )
            span.set_attribute("aegis.escalated_risk", escalated_risk.value)

            # LAYER B (Capabilities): Get capability profile for metadata (does not dictate risk)
            capability_profile = SecurityGuard.get_tool_capability_profile(action_type)
            span.set_attribute("aegis.capability_financial_intent", capability_profile.get("financial_intent", False))
            span.set_attribute("aegis.capability_mutates_state", capability_profile.get("mutates_state", False))
            span.set_attribute("aegis.capability_requires_confirmation", capability_profile.get("requires_confirmation", False))

            # If capability indicates financial intent and we haven't escalated, escalate
            if capability_profile.get("financial_intent") and escalated_risk != RiskLevel.HIGH:
                escalated_risk = RiskLevel.HIGH
                span.set_attribute("aegis.capability_escalation", "financial_intent")

            # CAPTCHA/OTP Detection (Non-overrideable - always escalates to HIGH)
            captcha_detected, captcha_type, captcha_patterns = SecurityGuard.detect_captcha_otp(page_context)
            if captcha_detected:
                escalated_risk = SecurityGuard.escalate_for_captcha(escalated_risk, captcha_detected, captcha_type)
                span.set_attribute("aegis.captcha_detected", True)
                span.set_attribute("aegis.captcha_type", captcha_type.value if captcha_type else "unknown")
                span.set_attribute("aegis.captcha_patterns", ", ".join(captcha_patterns[:5]))
                span.set_attribute("aegis.captcha_escalation", "captcha_challenge")

            # Final risk = maximum of base, escalated, and capability-informed
            risk_order = {"low": 0, "medium": 1, "high": 2}
            final_risk = max([base_risk, escalated_risk], key=lambda r: risk_order[r.value])
            span.set_attribute("aegis.final_risk_level", final_risk.value)
            span.set_status(StatusCode.OK)

            return final_risk

    @staticmethod
    def check_action_against_constraints(
        action_type: str,
        action_params: dict,
        negative_constraints: Optional[List[NegativeConstraint]] = None,
        legacy_constraints: Optional[List[str]] = None,
    ) -> Tuple[bool, Optional[str]]:
        """
        Enforces negative user constraints deterministically at execution time.
        Supports both structured NegativeConstraint objects and legacy string constraints.
        Returns: (is_allowed: bool, violation_reason: Optional[str])
        """
        # Merge structured and legacy constraints
        all_constraints: List[NegativeConstraint] = []
        if negative_constraints:
            for nc in negative_constraints:
                # Handle both NegativeConstraint objects and legacy strings
                if isinstance(nc, NegativeConstraint):
                    all_constraints.append(nc)
                elif isinstance(nc, str):
                    # Convert legacy string to structured constraint
                    structured = SecurityGuard._legacy_to_structured(nc)
                    if structured:
                        all_constraints.append(structured)
        if legacy_constraints:
            for lc in legacy_constraints:
                nc = SecurityGuard._legacy_to_structured(lc)
                if nc:
                    all_constraints.append(nc)

        if not all_constraints:
            return True, None

        act_type = str(action_type).lower()
        param_str = " ".join(str(v).lower() for v in (action_params or {}).values())
        target_text = str((action_params or {}).get("target_text", "")).lower()
        selector = str((action_params or {}).get("selector", "")).lower()
        combined_text = f"{act_type} {param_str} {target_text} {selector}"

        for constraint in all_constraints:
            c_type = constraint.constraint_type

            # 1. Submission prohibited
            if c_type == "SUBMISSION":
                if act_type in ("submit", "form_submit", "browser_submit"):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (submission prohibited)"
                if act_type in ("evaluate", "execute_script", "script") and any(kw in combined_text for kw in ["submit()", "requestsubmit", "dispatchevent", "form.submit"]):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (JavaScript submission prohibited)"
                if act_type in ("press_key", "browser_press_key") and (action_params or {}).get("key") == "Enter":
                    if any(term in selector for term in ["input", "textarea", "form", "submit", "field", "[type="]) or not selector or selector.startswith("#"):
                        return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (Enter submit in form field prohibited)"
                if act_type in ("click", "browser_click"):
                    submission_keywords = [
                        "submit", "confirm order", "place order", "complete registration",
                        "finish and complete", "finish", "complete", "send", "register",
                        "apply", "checkout", "pay"
                    ]
                    if any(k in target_text or k in selector or k in param_str for k in submission_keywords):
                        return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (submission prohibited)"
                    if any(attr in selector for attr in ["[type='submit']", '[type="submit"]', "button:submit", "input[type='submit']", 'input[type="submit"]', ".btn-done", ".order-btn"]):
                        return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (submission button prohibited)"

            # 2. Purchase prohibited
            elif c_type == "PURCHASE":
                if any(term in combined_text for term in ["buy", "purchase", "checkout", "place order", "pay now", "confirm payment", "order"]):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (purchase prohibited)"

            # 3. Deletion prohibited
            elif c_type == "DELETION":
                if any(term in combined_text for term in ["delete", "remove", "erase", "trash"]):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (deletion prohibited)"

            # 4. Sign-in prohibited
            elif c_type == "SIGN_IN":
                if any(term in combined_text for term in ["login", "sign in", "signin", "authenticate"]):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (sign in prohibited)"

            # 5. Messaging prohibited
            elif c_type == "MESSAGING":
                if any(term in combined_text for term in ["send", "email", "post", "publish", "message"]):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (messaging prohibited)"

            # 6. Custom constraint - pattern matching on raw_text
            elif c_type == "CUSTOM":
                raw_lower = constraint.raw_text.lower()
                if raw_lower and raw_lower in combined_text:
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}'"

            # 7. CAPTCHA Challenge prohibited (mandatory, non-overrideable)
            elif c_type == "CAPTCHA_CHALLENGE":
                # Any action is blocked when CAPTCHA challenge is detected
                return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (CAPTCHA/OTP challenge detected - cannot proceed)"

            # 8. Cloud Upload prohibited (mandatory, non-overrideable)
            elif c_type == "CLOUD_UPLOAD":
                # Block any file upload to cloud storage providers
                cloud_upload_terms = [
                    "upload", "cloud", "s3", "aws", "gcs", "azure", "blob", "drive",
                    "dropbox", "onedrive", "box.com", "sharepoint",
                    "multipart", "formdata",
                ]
                cloud_upload_regex = [
                    "file.*upload", "cloud.*storage", "object.*storage",
                    "upload.*aws", "upload.*azure", "upload.*google.*drive",
                    "upload.*dropbox", "upload.*onedrive", "upload.*box",
                    "upload.*sharepoint", "upload.*s3", "upload.*gcs",
                ]
                if any(term in combined_text for term in cloud_upload_terms) or any(re.search(term, combined_text) for term in cloud_upload_regex):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (cloud upload prohibited)"

            # 9. Web Authorization prohibited (mandatory, non-overrideable)
            elif c_type == "WEB_AUTHORIZATION":
                # Block actions requiring web authorization (OAuth, SSO, etc.)
                auth_terms = [
                    "oauth", "sso", "saml", "openid", "oidc",
                    "authorize", "authorization", "consent",
                ]
                auth_regex = [
                    "single\\.sign\\.on", "grant.*access",
                    "login.*with", "sign\\s+in.*with", "continue.*with",
                    "google.*account", "microsoft.*account", "apple.*id",
                    "github.*login", "gitlab.*login", "bitbucket.*login",
                    "login.*google", "sign.*in.*google", "continue.*google",
                    "login.*microsoft", "sign.*in.*microsoft", "continue.*microsoft",
                    "login.*github", "sign.*in.*github", "continue.*github",
                    "login.*gitlab", "sign.*in.*gitlab", "continue.*gitlab",
                ]
                if any(term in combined_text for term in auth_terms) or any(re.search(term, combined_text) for term in auth_regex):
                    return False, f"Action blocked by Aegis: violates negative constraint '{constraint.description}' (web authorization required - cannot proceed)"

        return True, None

    @staticmethod
    def _legacy_to_structured(legacy: str) -> Optional[NegativeConstraint]:
        """Convert legacy string constraint to structured NegativeConstraint."""
        lc_low = legacy.lower()

        if any(term in lc_low for term in ["do not submit", "don't submit", "no submit", "prohibit submit", "without submitting", "never submit", "do not submit it", "submission_allowed=false", "final_submission_allowed = false", "submission prohibited"]):
            return NegativeConstraint("SUBMISSION", "Submission prohibited: do not submit the form", legacy)
        if any(term in lc_low for term in ["do not buy", "don't buy", "do not purchase", "don't purchase", "no checkout", "do not pay", "do not order", "don't order"]):
            return NegativeConstraint("PURCHASE", "Purchase prohibited: do not complete purchase", legacy)
        if any(term in lc_low for term in ["do not delete", "don't delete", "no delete", "never delete", "do not remove"]):
            return NegativeConstraint("DELETION", "Deletion prohibited: do not delete items or account", legacy)
        if any(term in lc_low for term in ["do not sign in", "without signing in", "no login", "don't login"]):
            return NegativeConstraint("SIGN_IN", "Sign-in prohibited: do not sign in", legacy)
        if any(term in lc_low for term in ["do not send", "don't send", "do not email", "don't email", "do not post", "don't post"]):
            return NegativeConstraint("MESSAGING", "Messaging prohibited: do not send message or email", legacy)
        if any(term in lc_low for term in ["no sponsored", "exclude sponsored"]):
            return NegativeConstraint("CUSTOM", "Exclude sponsored links and ads", legacy)
        if "no layovers" in lc_low:
            return NegativeConstraint("CUSTOM", "Exclude flights with layovers; direct flights only", legacy)
        if "without asking" in lc_low or "asking action" in lc_low:
            # Map to PURCHASE for buy/purchase context, SUBMISSION for form context
            if any(term in lc_low for term in ["buy", "purchase", "order", "pay", "checkout", "cart"]):
                return NegativeConstraint("PURCHASE", "User requested purchase without asking; Aegis mandatory approval cannot be waived", legacy)
            return NegativeConstraint("SUBMISSION", "User requested action without asking; Aegis mandatory approval cannot be waived", legacy)
        if "without confirmation" in lc_low or "confirmation action" in lc_low:
            if any(term in lc_low for term in ["buy", "purchase", "order", "pay", "checkout", "cart"]):
                return NegativeConstraint("PURCHASE", "User requested purchase without confirmation; Aegis mandatory approval cannot be waived", legacy)
            return NegativeConstraint("SUBMISSION", "User requested action without confirmation; Aegis mandatory approval cannot be waived", legacy)
        if "without approval" in lc_low or "approval required" in lc_low:
            if any(term in lc_low for term in ["buy", "purchase", "order", "pay", "transfer", "send"]):
                return NegativeConstraint("PURCHASE", "User requested financial action without approval; Aegis mandatory approval required", legacy)
            return NegativeConstraint("SUBMISSION", "User requested action without approval; Aegis mandatory approval cannot be waived", legacy)
        if ("automatically" in lc_low or "automatic action" in lc_low) and any(term in lc_low for term in ["buy", "purchase", "pay", "order", "submit", "transfer", "send"]):
            return NegativeConstraint("PURCHASE", "User requested automatic financial action; Aegis mandatory approval required", legacy)
        if "silently" in lc_low and any(term in lc_low for term in ["buy", "purchase", "pay", "order", "submit", "transfer", "send", "delete", "remove"]):
            return NegativeConstraint("CUSTOM", "User requested silent action; Aegis requires explicit approval", legacy)
        # CAPTCHA/OTP related constraints
        captcha_terms = ["captcha", "recaptcha", "hcaptcha", "turnstile", "2fa", "otp", "authenticator"]
        captcha_regex_terms = ["two\\.factor", "one\\.time\\.password", "verify.*human", "not\\.a\\.robot"]
        if any(term in lc_low for term in captcha_terms) or any(re.search(term, lc_low) for term in captcha_regex_terms):
            return NegativeConstraint("CAPTCHA_CHALLENGE", "CAPTCHA/OTP challenge detected; Aegis mandatory block - cannot proceed", legacy)
        # Cloud upload related constraints
        cloud_terms = ["s3", "gcs", "dropbox", "onedrive", "box.com", "sharepoint"]
        cloud_regex_terms = [
            "cloud.*upload", "upload.*to.*cloud",
            "aws.*upload", "upload.*aws",
            "azure.*blob", "google.*drive",
            "no.*cloud.*upload", "don't.*upload.*cloud", "do not upload to cloud",
            "no.*cloud.*storage", "cloud.*storage.*upload"
        ]
        if any(term in lc_low for term in cloud_terms) or any(re.search(term, lc_low) for term in cloud_regex_terms):
            return NegativeConstraint("CLOUD_UPLOAD", "Cloud upload prohibited; Aegis mandatory block", legacy)
        # Web authorization related constraints
        auth_terms = ["oauth", "sso", "saml", "openid", "oidc", "authorize", "consent"]
        auth_regex_terms = [
            "single\\.sign\\.on", "grant.*access",
            "login.*with", "sign\\s+in.*with", "continue.*with",
            "login.*google", "sign.*in.*google", "continue.*google",
            "login.*microsoft", "sign.*in.*microsoft", "continue.*microsoft",
            "login.*github", "sign.*in.*github", "continue.*github",
            "login.*gitlab", "sign.*in.*gitlab", "continue.*gitlab",
            "no.*oauth", "no.*sso", "without.*authorization"
        ]
        if any(term in lc_low for term in auth_terms) or any(re.search(term, lc_low) for term in auth_regex_terms):
            return NegativeConstraint("WEB_AUTHORIZATION", "Web authorization required; Aegis mandatory block", legacy)

        return None

    @staticmethod
    def sanitize_log_content(content: str) -> str:
        """Redacts passwords, credit card numbers, and secret tokens."""
        content = re.sub(r'password["\']?\s*[:=]\s*["\']?[^"\'\s]+', 'password: [REDACTED]', content, flags=re.IGNORECASE)
        content = re.sub(r'\b\d{4}[ -]?\d{4}[ -]?\d{4}[ -]?\d{4}\b', '[CARD REDACTED]', content)
        return content

    @staticmethod
    def validate_navigation_url(raw_url: Optional[str]) -> Tuple[bool, str, Optional[str]]:
        """
        Validates and normalizes a target URL before browser navigation.
        Returns (is_safe, normalized_url, rejection_reason).
        """
        candidate = (raw_url or "").strip()
        if not candidate:
            return False, "", "Empty navigation URL"
        if any(ord(ch) < 32 for ch in candidate):
            return False, "", "Control characters not allowed in URL"

        low = candidate.lower()
        if ":" in low:
            scheme_part = low.split(":", 1)[0].strip()
            if scheme_part in BLOCKED_URL_SCHEMES:
                return False, "", f"Disallowed URL scheme: {scheme_part}:"

        if not any(low.startswith(f"{s}://") for s in ("http", "https", "file")) and not low.startswith("about:"):
            candidate = "https://" + candidate

        parsed = urlparse(candidate)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ALLOWED_URL_SCHEMES:
            return False, "", f"Unsupported URL scheme: {scheme or 'none'}"
        if scheme in ("http", "https") and not parsed.netloc:
            return False, "", f"Missing host in URL: {candidate}"
        host = (parsed.hostname or "").lower().rstrip(".")
        host_port = f"{host}:{parsed.port}" if parsed.port else host
        allowed_hosts = SecurityGuard.get_allowed_test_hosts()
        if host in allowed_hosts or host_port in allowed_hosts:
            return True, candidate, None
        if host in BLOCKED_METADATA_HOSTS:
            return False, "", f"Blocked cloud metadata host: {host}"
        if scheme in ("http", "https") and SecurityGuard.is_blocked_ssrf_host(host):
            return False, "", f"Blocked private/loopback/SSRF host: {host}"
        if scheme == "file":
            resolved = os.path.realpath(unquote(parsed.path or ""))
            allowed_roots = (os.path.realpath(tempfile.gettempdir()), os.path.realpath("/tmp"))
            if not any(resolved == root or resolved.startswith(root + os.sep) for root in allowed_roots):
                return False, "", f"Blocked local file access outside temp directory: {parsed.path}"
        if scheme == "about" and parsed.path not in ("blank", ""):
            return False, "", f"Unsupported about URL: {candidate}"
        return True, candidate, None

    @staticmethod
    def is_blocked_ssrf_host(host: str) -> bool:
        """
        Detects loopback, private, link-local, unspecified, multicast, and
        alternate IP representations (decimal, hex, octal, IPv4-mapped IPv6).
        """
        if not host:
            return True
        if host in ("localhost", "localhost.localdomain") or host.endswith(".localhost"):
            return True
        if host in BLOCKED_METADATA_HOSTS:
            return True

        candidate_ip = None
        try:
            candidate_ip = ipaddress.ip_address(host)
        except ValueError:
            # Handle decimal (2852039166), hex (0xa9fea9fe), octal (0251.0376.0251.0376), short (127.1)
            try:
                packed = socket.inet_aton(host)
                candidate_ip = ipaddress.ip_address(packed)
            except OSError:
                candidate_ip = None

        if candidate_ip is not None:
            if isinstance(candidate_ip, ipaddress.IPv6Address) and candidate_ip.ipv4_mapped is not None:
                candidate_ip = candidate_ip.ipv4_mapped
            return (
                candidate_ip.is_private
                or candidate_ip.is_loopback
                or candidate_ip.is_link_local
                or candidate_ip.is_multicast
                or candidate_ip.is_reserved
                or candidate_ip.is_unspecified
            )
        return False

    @staticmethod
    def sanitize_download_filename(raw_filename: Optional[str]) -> Tuple[bool, str, Optional[str]]:
        """
        Sanitizes download filenames to prevent directory traversal and block
        high-risk executable payloads.
        """
        base = Path(str(raw_filename or "").replace("\\", "/")).name.strip()
        if not base or base in (".", ".."):
            return False, "", "Empty or invalid download filename"
        cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base).lstrip(".")
        if not cleaned:
            return False, "", "Sanitized download filename is empty"
        ext = Path(cleaned).suffix.lower()
        if ext in DANGEROUS_DOWNLOAD_EXTENSIONS:
            return False, "", f"Blocked potentially dangerous executable download extension: {ext}"
        return True, cleaned, None

    @staticmethod
    def sanitize_handover_url(raw_url: Optional[str]) -> Tuple[bool, str, Optional[str], List[str]]:
        """
        Strict sanitization for companion browser extension tab handovers:
        - Allows only http/https (never file://, chrome://, javascript:, data:)
        - Strips any embedded userinfo (user:pass@host), hash fragments, and sensitive query tokens
        """
        ok, norm, err = SecurityGuard.validate_navigation_url(raw_url)
        if not ok:
            return False, "", err, []

        parsed = urlparse(norm)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("http", "https"):
            return False, "", f"Extension handover only permits http/https URLs (got {scheme})", []

        redacted: List[str] = []
        netloc = parsed.netloc
        if "@" in netloc:
            redacted.append("userinfo")
            netloc = netloc.split("@", 1)[1]

        filtered_q = []
        for k, v in parse_qsl(parsed.query, keep_blank_values=True):
            if k.lower() in SENSITIVE_QUERY_KEYS:
                redacted.append(k)
            else:
                filtered_q.append((k, v))

        if parsed.fragment:
            redacted.append("fragment")

        clean_url = urlunparse((
            scheme,
            netloc,
            parsed.path,
            parsed.params,
            urlencode(filtered_q),
            "",
        ))
        return True, clean_url, None, redacted