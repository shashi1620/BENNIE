import base64
import re
from typing import List, Tuple
from urllib.parse import unquote

SENSITIVE_PATTERNS: List[Tuple[str, str]] = [
    ("password_assignment", r'(?i)(?:["\']?(?:password|passwd|pwd|passphrase)["\']?\s*[:=]\s*(?:"[^"\']{3,}"|\'[^"\']{3,}\'|[^\s"\',;}]{3,}))'),
    ("bearer_token", r'(?i)\b(?:Bearer|Basic)\s+[A-Za-z0-9\-._~+/]+=*'),
    ("jwt_token", r'\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b'),
    ("api_key", r'\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{14,}|AIza[0-9A-Za-z\-_]{20,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|xoxb-[A-Za-z0-9-]{14,})\b'),
    ("api_key_assignment", r'(?i)(?:["\']?(?:x-api-key|api_key|apikey|secret_key|client_secret)["\']?\s*[:=]\s*(?:"[^"\']{6,}"|\'[^"\']{6,}\'|[^\s"\',;}]{6,}))'),
    ("cookie_header", r'(?i)\b(?:Set-Cookie|Cookie)\s*:\s*[^\n]+'),
    ("session_token", r'(?i)(?:["\']?(?:session_id|auth_token|access_token|refresh_token|id_token|csrf_token|PHPSESSID|JSESSIONID|connect\.sid)["\']?\s*[:=]\s*(?:"[^"\']{4,}"|\'[^"\']{4,}\'|[^\s"\';&}]{4,}))'),
    ("urlencoded_secret", r'(?i)(?:password|passwd|pwd|token|access_token|api_key|secret|session_id)(?:%3D|%3A)[^&\s]+'),
    ("credit_card", r'\b(?:\d{4}[ -]?){3}\d{4}\b'),
]

_BASE64_CANDIDATE_RE = re.compile(r'\b[A-Za-z0-9+/]{16,}={0,2}\b')
_DECODED_SECRET_HINT_RE = re.compile(r'(?i)(?:password|passwd|api_key|secret|bearer|session_id|access_token|sk-[a-z0-9]{10,})')


def _find_encoded_secret_spans(text: str) -> List[str]:
    spans: List[str] = []
    for match in _BASE64_CANDIDATE_RE.finditer(text):
        token = match.group(0)
        try:
            padded = token + "=" * (-len(token) % 4)
            decoded = base64.b64decode(padded, validate=True).decode("utf-8", errors="ignore")
            if decoded and _DECODED_SECRET_HINT_RE.search(decoded):
                spans.append(token)
        except Exception:
            continue
    return spans


class MemorySanitizer:
    @staticmethod
    def inspect_sensitive_data(text: str) -> Tuple[bool, List[str]]:
        """Checks whether text contains restricted secrets, URL-encoded tokens, or encoded payloads."""
        if not text:
            return False, []
        matched_types: List[str] = []
        decoded_url = unquote(text)
        for label, pattern in SENSITIVE_PATTERNS:
            if re.search(pattern, text) or (decoded_url != text and re.search(pattern, decoded_url)):
                matched_types.append(label)
        if _find_encoded_secret_spans(text):
            matched_types.append("encoded_secret")
        # Detect whitespace-fragmented known key prefixes (e.g., "s k - ... " or split Bearer)
        collapsed = re.sub(r'(?<=\b[A-Za-z0-9_-])\s+(?=[A-Za-z0-9_-])', "", text)
        if collapsed != text:
            for label in ("api_key", "jwt_token", "bearer_token"):
                pat = dict(SENSITIVE_PATTERNS)[label]
                if re.search(pat, collapsed) and "fragmented_secret" not in matched_types:
                    matched_types.append("fragmented_secret")
        return len(matched_types) > 0, sorted(set(matched_types))

    @staticmethod
    def redact(text: str) -> str:
        """Redacts any detected sensitive patterns before persistence, embedding, or logging."""
        if not text:
            return text
        cleaned = text
        for label, pattern in SENSITIVE_PATTERNS:
            cleaned = re.sub(pattern, f"[REDACTED_{label.upper()}]", cleaned)
        for encoded_tok in _find_encoded_secret_spans(cleaned):
            cleaned = cleaned.replace(encoded_tok, "[REDACTED_ENCODED_SECRET]")
        # Collapse whitespace-split credential prefixes if they reconstruct known API keys/JWTs
        collapsed = re.sub(r'(?<=\b[A-Za-z0-9_-])\s+(?=[A-Za-z0-9_-])', "", cleaned)
        if collapsed != cleaned:
            for label in ("api_key", "jwt_token"):
                pat = dict(SENSITIVE_PATTERNS)[label]
                if re.search(pat, collapsed):
                    cleaned = re.sub(r'(?i)(?:[a-z0-9_-]\s+){8,}[a-z0-9_-]+', "[REDACTED_FRAGMENTED_SECRET]", cleaned)
        return cleaned
