"""
Data Privacy and Sensitive Information Redaction Engine for Bennie 2.0.
Ensures execution traces, journal records, tool parameters, DOM excerpts,
and API responses never expose credentials, tokens, PII, internal paths, or confidential data.
"""
import json
import os
import re
from typing import Any, Dict, List, Optional, Set
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

SENSITIVE_KEYS: Set[str] = {
    # Auth & Tokens
    "token",
    "access_token",
    "id_token",
    "refresh_token",
    "auth",
    "auth_token",
    "authorization",
    "key",
    "api_key",
    "apikey",
    "password",
    "passwd",
    "pwd",
    "secret",
    "sig",
    "signature",
    "cookie",
    "cookies",
    "session",
    "session_id",
    "sid",
    "credentials",
    "x-bennie-owner-token",
    # Financial & PII
    "card",
    "card_number",
    "credit_card",
    "ssn",
    "cvv",
    "cvc",
    "pin",
    "account_number",
    "bank_account",
    # DOM, Page Content, Browser Storage
    "dom",
    "dom_extract",
    "dom_text",
    "html",
    "page_content",
    "page_source",
    "page_html",
    "outer_html",
    "inner_html",
    "screenshot",
    "screenshot_path",
    "screenshot_reference",
    "storage_state",
    "local_storage",
    "session_storage",
    # Form data
    "form_data",
    "form_values",
    "form_input",
    "input_values",
    # Raw prompts & models
    "raw_prompt",
    "raw_response",
    "system_prompt",
    "internal_path",
}

# Regex patterns for free-form string scrubbing
BEARER_PATTERN = re.compile(r"Bearer\s+([A-Za-z0-9_\-\.\~]+)", re.IGNORECASE)
PASSWORD_INPUT_PATTERN = re.compile(
    r'(<input[^>]*type=["\']password["\'][^>]*value=["\'])([^"\']+)(["\'])', re.IGNORECASE
)
EMAIL_PATTERN = re.compile(
    r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"
)
PHONE_PATTERN = re.compile(
    r"(?:\+?\d{1,3}[-.\s]?)?(?:\(?\d{2,4}\)?[-.\s]?)\d{3,4}[-.\s]?\d{4}\b"
)
ACCOUNT_NUMBER_PATTERN = re.compile(
    r"\b(?:\d[ -]*?){13,16}\b"
)
LOCAL_PATH_PATTERN = re.compile(
    r"(?<![a-zA-Z0-9+.-]:)/(?:Users|home|var|tmp|private|root|etc|opt|usr|app|Volumes)/[^\s\'\"<>\(\)]+"
)


def redact_url(url: Optional[str]) -> Optional[str]:
    """Redacts sensitive query parameters from URLs and masks local file paths."""
    if not url or not isinstance(url, str):
        return url
    try:
        parsed = urlparse(url)
        # Redact query parameters
        if parsed.query:
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            redacted_pairs = []
            for k, v in pairs:
                if k.lower() in SENSITIVE_KEYS:
                    redacted_pairs.append((k, "[REDACTED]"))
                else:
                    redacted_pairs.append((k, redact_string(v)))
            new_query = urlencode(redacted_pairs)
            parsed = parsed._replace(query=new_query)
        # Redact file scheme paths
        if parsed.scheme == "file":
            return "file://[REDACTED_LOCAL_PATH]"
        return urlunparse(parsed)
    except Exception:
        return url


def redact_string(val: Optional[str]) -> Optional[str]:
    """Scans and masks inline credentials, passwords, emails, phones, account numbers, and local paths."""
    if not val or not isinstance(val, str):
        return val
    # 1. Mask bearer tokens
    s = BEARER_PATTERN.sub(r"Bearer [REDACTED]", val)
    # 2. Mask HTML password inputs
    s = PASSWORD_INPUT_PATTERN.sub(r"\1[REDACTED]\3", s)
    # 3. Mask email addresses
    s = EMAIL_PATTERN.sub(r"[REDACTED_EMAIL]", s)
    # 4. Mask phone numbers
    s = PHONE_PATTERN.sub(r"[REDACTED_PHONE]", s)
    # 5. Mask credit card / account numbers
    s = ACCOUNT_NUMBER_PATTERN.sub(r"[REDACTED_ACCOUNT]", s)
    # 6. Mask internal local filesystem paths
    s = LOCAL_PATH_PATTERN.sub(r"[REDACTED_LOCAL_PATH]", s)
    # 7. Mask URLs if embedded
    if "http://" in s or "https://" in s:
        # Replace URLs with redacted equivalents
        def _replace_embedded_url(match):
            return redact_url(match.group(0))
        s = re.sub(r"https?://[^\s'\"<>]+", _replace_embedded_url, s)
    return s


def sanitize_dict_or_json(data: Any, max_string_len: int = 1024) -> Any:
    """Recursively redacts sensitive keys and values in nested dictionaries or lists."""
    if isinstance(data, dict):
        sanitized = {}
        for k, v in data.items():
            k_str = str(k).lower()
            if k_str in SENSITIVE_KEYS:
                sanitized[k] = "[REDACTED]"
            elif isinstance(v, (dict, list)):
                sanitized[k] = sanitize_dict_or_json(v, max_string_len)
            elif isinstance(v, str):
                if "<html" in v.lower() or "<body" in v.lower() or "<div" in v.lower():
                    sanitized[k] = "[DOM_CONTENT_OMITTED_FOR_PRIVACY]"
                elif "http://" in v or "https://" in v:
                    sanitized[k] = redact_url(v)
                else:
                    v_clean = redact_string(v)
                    if len(v_clean) > max_string_len:
                        v_clean = v_clean[:max_string_len] + "... [TRUNCATED]"
                    sanitized[k] = v_clean
            else:
                sanitized[k] = v
        return sanitized
    elif isinstance(data, list):
        return [sanitize_dict_or_json(item, max_string_len) for item in data]
    elif isinstance(data, str):
        if "<html" in data.lower() or "<body" in data.lower() or "<div" in data.lower():
            return "[DOM_CONTENT_OMITTED_FOR_PRIVACY]"
        if "http://" in data or "https://" in data:
            return redact_url(data)
        v_clean = redact_string(data)
        if len(v_clean) > max_string_len:
            v_clean = v_clean[:max_string_len] + "... [TRUNCATED]"
        return v_clean
    else:
        return data


def filter_dict_allowlist(data: Any, allowed_keys: Set[str]) -> Dict[str, Any]:
    """Strictly filters a dictionary to an explicit allowlist of keys, applying recursive sanitization."""
    if not isinstance(data, dict):
        return {}
    filtered = {}
    for k in allowed_keys:
        if k in data:
            filtered[k] = sanitize_dict_or_json(data[k])
    return filtered


def sanitize_tool_payload(payload: Any, max_chars: int = 512) -> Any:
    """
    Sanitizes tool action inputs and outputs.
    Guarantees raw DOM, HTML, passwords, form values, and storage are never serialized.
    Returns structured safe summary metadata.
    """
    if payload is None:
        return None
    if isinstance(payload, str):
        stripped = payload.strip()
        # Parse JSON if stringified JSON
        if (stripped.startswith("{") and stripped.endswith("}")) or (stripped.startswith("[") and stripped.endswith("]")):
            try:
                parsed = json.loads(payload)
                return sanitize_tool_payload(parsed, max_chars)
            except Exception:
                pass
        # If payload looks like raw HTML/DOM, replace with summary
        lowered = payload.lower()
        if "<html" in lowered or "<body" in lowered or "<div" in lowered:
            return "[DOM_CONTENT_OMITTED_FOR_PRIVACY]"
        if "http://" in payload or "https://" in payload:
            return redact_url(payload)
        s = redact_string(payload)
        if len(s) > max_chars:
            return s[:max_chars] + "... [TRUNCATED]"
        return s
    if isinstance(payload, dict):
        clean_dict = {}
        for k, v in payload.items():
            k_lower = str(k).lower()
            if k_lower in SENSITIVE_KEYS:
                clean_dict[k] = "[REDACTED]"
            elif isinstance(v, str) and ("<html" in v.lower() or "<body" in v.lower() or "<div" in v.lower()):
                clean_dict[k] = "[DOM_CONTENT_OMITTED_FOR_PRIVACY]"
            elif isinstance(v, str) and ("http://" in v or "https://" in v):
                clean_dict[k] = redact_url(v)
            else:
                clean_dict[k] = sanitize_tool_payload(v, max_chars=max_chars)
        return clean_dict
    if isinstance(payload, list):
        return [sanitize_tool_payload(item, max_chars) for item in payload[:50]]
    return payload
