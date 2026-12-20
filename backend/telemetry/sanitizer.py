"""
Bennie Telemetry Attribute Sanitizer.
Enforces allowlist-first security and privacy rules for distributed execution tracing.
"""
from typing import Any, Dict, Set

# Explicit allowlist of permissible telemetry attribute prefixes and keys
ALLOWED_ATTRIBUTE_PREFIXES = {
    "bennie.",
    "service.",
    "task.",
    "subtask.",
    "specialist.",
    "tool.",
    "mcp.",
    "aegis.",
    "verdict.",
    "phoenix.",
    "recall.",
    "cortex.",
    "nexus.",
    "oculus.",
    "crosshair.",
    "http.",
    "error.",
}

# Explicit denylist of sensitive field names (secrets, tokens, prompts, PII, DOM content)
DISALLOWED_SUBSTRINGS = {
    "token",
    "secret",
    "password",
    "key",
    "auth",
    "cookie",
    "bearer",
    "credential",
    "prompt",
    "dom",
    "html",
    "screenshot",
    "body",
    "email",
}

MAX_STRING_LENGTH = 256
MAX_COLLECTION_SIZE = 20


def sanitize_attribute_value(val: Any) -> Any:
    """Sanitizes an individual attribute value, enforcing size and type constraints."""
    if val is None:
        return None
    if isinstance(val, (bool, int, float)):
        return val
    if isinstance(val, str):
        if len(val) > MAX_STRING_LENGTH:
            return val[:MAX_STRING_LENGTH] + "...[TRUNCATED]"
        return val
    if isinstance(val, (list, tuple)):
        return [sanitize_attribute_value(x) for x in val[:MAX_COLLECTION_SIZE]]
    if isinstance(val, dict):
        return sanitize_attributes(val)
    return str(val)[:MAX_STRING_LENGTH]


def sanitize_attributes(raw_attrs: Dict[str, Any]) -> Dict[str, Any]:
    """
    Sanitizes span attributes using an allowlist-first policy.
    Strips raw prompts, authentication headers, cookies, credentials, and DOM trees.
    """
    if not raw_attrs or not isinstance(raw_attrs, dict):
        return {}

    sanitized = {}
    for k, v in raw_attrs.items():
        if not isinstance(k, str):
            continue

        lower_k = k.lower()

        # Check for disallowed sensitive keywords
        if any(bad in lower_k for bad in DISALLOWED_SUBSTRINGS):
            # Special exceptions for safe metadata like "token_supported" or "error_key"
            if lower_k in {"bennie.supports_token", "bennie.token_matched", "mcp.tool_name"}:
                sanitized[k] = sanitize_attribute_value(v)
            else:
                sanitized[k] = "[REDACTED]"
            continue

        # Allowlist check
        is_allowed = any(lower_k.startswith(p) for p in ALLOWED_ATTRIBUTE_PREFIXES)
        if not is_allowed and "." in lower_k:
            # Custom namespaced attributes outside allowlist are checked strictly
            sanitized[k] = "[FILTERED]"
            continue

        sanitized[k] = sanitize_attribute_value(v)

    return sanitized

