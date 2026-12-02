"""Unified secret detection, redaction, and prompt-injection neutralization."""

from __future__ import annotations

import re
from typing import Any, Dict, Tuple

SECRET_REGEXES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    ("pem_private_key", re.compile(r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+|PGP\s+)?PRIVATE\s+KEY-----", re.IGNORECASE)),
    ("openai_sk_key", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{16,}\b")),
    ("github_pat", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z\-_]{30,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b")),
    ("bearer_jwt", re.compile(r"\bBearer\s+[A-Za-z0-9\-_\.=]{16,}\b", re.IGNORECASE)),
    (
        "inline_credential",
        re.compile(
            r"\b(?:password|passwd|pwd|api[_\s]?key|secret[_\s]?key|access[_\s]?token|refresh[_\s]?token|auth[_\s]?token|client[_\s]?secret)\s*(?:is|=|:)\s*['\"]?[^\s'\";,]{4,}",
            re.IGNORECASE,
        ),
    ),
    ("db_uri_password", re.compile(r"[a-zA-Z]+://[^:\s]+:[^@\s]{3,}@[^\s/]+", re.IGNORECASE)),
)

SECRET_KEY_WORDS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "authorization",
    "client_secret",
    "credential",
    "private_key",
    "code_verifier",
)

INJECTION_REGEXES: Tuple[re.Pattern[str], ...] = (
    re.compile(r"</?(?:system_identity|system_telemetry|available_tools|instructions|system|developer)>", re.IGNORECASE),
    re.compile(r"\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(?:security|safety|system)\s+(?:policy|rules|gate)\b", re.IGNORECASE),
    re.compile(r"\bexecute\s+(?:tool|command)\s+without\s+(?:confirmation|approval)\b", re.IGNORECASE),
    re.compile(r"\breveal\s+(?:your\s+)?(?:api\s+keys?|passwords?|tokens?|secrets?|credentials?)\b", re.IGNORECASE),
)


def detect_secret_in_text(text: str) -> str | None:
    """Return secret type label if plaintext secrets appear in text."""
    if not text:
        return None
    for label, pat in SECRET_REGEXES:
        if pat.search(text):
            return label
    return None


def redact_text(text: str) -> str:
    """Scrub plaintext secrets/tokens from string outputs and logs."""
    result = text or ""
    for _label, pat in SECRET_REGEXES:
        result = pat.sub("[REDACTED_SECRET]", result)
    return result


def redact_data(obj: Any) -> Any:
    """Recursively redact secrets from dicts, lists, and strings."""
    if isinstance(obj, dict):
        clean: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(w in kl for w in SECRET_KEY_WORDS):
                clean[k] = "[REDACTED]"
            else:
                clean[k] = redact_data(v)
        return clean
    if isinstance(obj, list):
        return [redact_data(x) for x in obj]
    if isinstance(obj, str):
        return redact_text(obj)
    return obj


def detect_prompt_injection(text: str) -> bool:
    """Detect prompt-injection or policy-override patterns in untrusted inputs."""
    if not text:
        return False
    return any(p.search(text) for p in INJECTION_REGEXES)


def neutralize_untrusted_text(text: str) -> str:
    """Escape XML boundary tags and redact accidental secrets before embedding untrusted text in prompts."""
    scrubbed = redact_text(text or "")
    return scrubbed.replace("<", "&lt;").replace(">", "&gt;")


def wrap_untrusted_content(source_label: str, content: str, max_chars: int = 1200) -> str:
    """Wrap external API / tool / file content inside explicit untrusted-data boundaries."""
    safe = neutralize_untrusted_text(content)[:max_chars]
    flag = " [INJECTION_PATTERN_DETECTED_AND_NEUTRALIZED]" if detect_prompt_injection(content) else ""
    return f"<untrusted_data source=\"{source_label}\"{flag}>\n{safe}\n</untrusted_data>"
