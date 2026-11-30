"""Privacy-aware logging configuration for JARVIS."""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Optional


class SensitiveDataFilter(logging.Filter):
    """Filters API keys, authorization tokens, and private secrets from logs."""

    PATTERNS = [
        (re.compile(r"(Bearer\s+)[a-zA-Z0-9_\-\.]{10,}", re.IGNORECASE), r"\1[REDACTED]"),
        (re.compile(r"sk-[a-zA-Z0-9_\-]{15,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"gsk_[a-zA-Z0-9_\-]{15,}", re.IGNORECASE), "[REDACTED]"),
        (re.compile(r"((?:api[_\-\s]?key|password|token|secret)\s*[:=]\s*)[^\s,;]+", re.IGNORECASE), r"\1[REDACTED]"),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            msg = record.msg
            for pattern, repl in self.PATTERNS:
                msg = pattern.sub(repl, msg)
            record.msg = msg
        return True


def setup_logging(
    log_level: int = logging.INFO,
    log_file: Optional[Path | str] = None,
) -> logging.Logger:
    """Configure structured, privacy-preserving logging."""
    logger = logging.getLogger("jarvis")
    logger.setLevel(log_level)

    # Avoid duplicate handlers on re-init
    if logger.handlers:
        return logger

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    privacy_filter = SensitiveDataFilter()

    # Console Handler
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(formatter)
    console_handler.addFilter(privacy_filter)
    logger.addHandler(console_handler)

    # Optional File Handler
    if log_file:
        log_path = Path(log_file)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(str(log_path), encoding="utf-8")
        file_handler.setFormatter(formatter)
        file_handler.addFilter(privacy_filter)
        logger.addHandler(file_handler)

    return logger
