"""Privacy-aware, rotating logging and redacted diagnostic export utilities for JARVIS."""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any, Dict, Optional

from jarvis.__version__ import get_build_info


def redact_sensitive_text(text: str) -> str:
    """Redact API keys, GitHub/GitLab/Slack tokens, Bearer headers, and secret assignments."""
    msg = str(text or "")
    for pattern, repl in SensitiveDataFilter.PATTERNS:
        msg = pattern.sub(repl, msg)
    return msg


class SensitiveDataFilter(logging.Filter):
    """Filters API keys, authorization tokens, and private secrets from log records."""

    PATTERNS = [
        (re.compile(r"(Bearer\s+)[a-zA-Z0-9_\-\.]{8,}", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"sk-[a-zA-Z0-9_\-]{12,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"gsk_[a-zA-Z0-9_\-]{12,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"ghp_[a-zA-Z0-9]{16,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"glpat-[a-zA-Z0-9_\-]{12,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"xox[bp]-[a-zA-Z0-9\-]{12,}", re.IGNORECASE), "[REDACTED]"),
        (
            re.compile(
                r"((?:api[_\-\s]?key|password|token|secret|authorization|refresh_token)\s*[:=]\s*)[^\s,;'\"]+",
                re.IGNORECASE,
            ),
            r"\1[REDACTED]",
        ),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_sensitive_text(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: (redact_sensitive_text(v) if isinstance(v, str) else v)
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    redact_sensitive_text(a) if isinstance(a, str) else a for a in record.args
                )
        return True


def setup_logging(
    log_level: int = logging.INFO,
    log_file: Optional[Path | str] = None,
    *,
    max_bytes: int = 5_000_000,
    backup_count: int = 5,
    force_reconfigure: bool = False,
) -> logging.Logger:
    """Configure structured, rotating, privacy-preserving logging."""
    logger = logging.getLogger("jarvis")
    logger.setLevel(log_level)

    if force_reconfigure and logger.handlers:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass

    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    privacy_filter = SensitiveDataFilter()

    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(privacy_filter)
    logger.addHandler(console_handler)

    if log_file:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            str(log_path),
            maxBytes=max(65536, int(max_bytes)),
            backupCount=max(1, int(backup_count)),
            encoding="utf-8",
        )
        file_handler.setFormatter(formatter)
        file_handler.addFilter(privacy_filter)
        logger.addHandler(file_handler)

    return logger


def export_diagnostic_bundle(assistant: Any, dest_path: Path | str) -> Path:
    """Write a user-initiated, secret-redacted diagnostic bundle without restricted memory contents."""
    target = Path(dest_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    snap: Dict[str, Any] = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "build": get_build_info(),
        "config": assistant.config.to_redacted_dict() if hasattr(assistant.config, "to_redacted_dict") else {},
        "diagnostics": assistant.get_system_diagnostics(probe_providers=False)
        if hasattr(assistant, "get_system_diagnostics")
        else {},
        "security_audits_redacted": (
            json.loads(assistant.authorization_service.repository.export_redacted_json(limit=50))
            if getattr(assistant, "authorization_service", None)
            else []
        ),
    }
    serialized = redact_sensitive_text(json.dumps(snap, indent=2, default=str))
    target.write_text(serialized, encoding="utf-8")
    return target
