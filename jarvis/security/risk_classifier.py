"""Semantic unified risk classification across tools, desktop automation, and integrations."""

from __future__ import annotations

import re
from typing import Any, Dict, Optional

from jarvis.security.models import RISK_ORDER, UnifiedRiskLevel

DESTRUCTIVE_PAYLOAD_RE = re.compile(
    r"\b(?:rmdir|del\s+/|format\s+[a-z]:|powershell\s+-enc|drop\s+table|rm\s+-rf|reg\s+delete|shutdown\s+/s)\b",
    re.IGNORECASE,
)

CRITICAL_OP_KEYWORDS = (
    "system_shutdown",
    "system_restart",
    "clear_memory",
    "clean_system_cache",
    "credential",
    "policy_modify",
    "disable_protection",
    "emergency_reset",
    "financial",
    "bulk_delete",
)

HIGH_OP_KEYWORDS = (
    "delete",
    "forget_memory",
    "memory_delete",
    "fs_delete",
    "close_app",
    "app_close",
    "send_email",
    "send_message",
    "integration_disconnect",
    "disconnect",
    "n8n_trigger",
    "mock_destructive",
)

MEDIUM_OP_KEYWORDS = (
    "move",
    "copy",
    "modify",
    "update",
    "click",
    "double_click",
    "type_text",
    "press_key",
    "press_combination",
    "focus",
    "schedule",
)

LOW_OP_KEYWORDS = (
    "create_note",
    "save_note",
    "remember",
    "create_monitor",
    "create_folder",
    "fs_mkdir",
    "fs_create_note",
    "launch",
    "app_launch",
    "open_notepad",
    "open_calculator",
    "create_reminder",
)

READ_ONLY_KEYWORDS = (
    "read",
    "list",
    "search",
    "query",
    "retrieve",
    "find",
    "get",
    "status",
    "discover",
    "observe",
    "screenshot",
    "health",
    "explain",
    "tell_time",
    "tell_date",
    "system_status",
    "snapshot",
    "statistics",
    "desktop_stop_automation",
)


class UnifiedRiskClassifier:
    """Classifies operation risk from actual semantics and arguments — never trusting spoofed low labels."""

    @staticmethod
    def max_risk(a: UnifiedRiskLevel, b: UnifiedRiskLevel) -> UnifiedRiskLevel:
        return a if RISK_ORDER[a] >= RISK_ORDER[b] else b

    @classmethod
    def classify(
        cls,
        *,
        action: str,
        tool_name: str = "",
        arguments: Optional[Dict[str, Any]] = None,
        declared_risk: Optional[UnifiedRiskLevel] = None,
        unknown_operation: bool = False,
    ) -> UnifiedRiskLevel:
        """Compute semantic risk floor; declared low labels cannot downgrade dangerous operations."""
        if unknown_operation:
            base = UnifiedRiskLevel.HIGH
            return cls.max_risk(base, declared_risk) if declared_risk else base

        combined = f"{action} {tool_name}".lower().strip()
        args_text = " ".join(str(v) for v in (arguments or {}).values())

        # Check dangerous payloads inside typed/scripted inputs
        if DESTRUCTIVE_PAYLOAD_RE.search(args_text):
            return UnifiedRiskLevel.CRITICAL

        # Start from declared risk for verified tools (unknown declared_risk defaults HIGH fail-safe)
        semantic = declared_risk if declared_risk is not None else UnifiedRiskLevel.HIGH
        if any(k in combined for k in CRITICAL_OP_KEYWORDS):
            semantic = UnifiedRiskLevel.CRITICAL
        elif any(k in combined for k in HIGH_OP_KEYWORDS):
            semantic = UnifiedRiskLevel.HIGH
        elif any(k in combined for k in MEDIUM_OP_KEYWORDS):
            semantic = cls.max_risk(semantic, UnifiedRiskLevel.MEDIUM)
        elif any(k in combined for k in LOW_OP_KEYWORDS):
            semantic = cls.max_risk(semantic, UnifiedRiskLevel.LOW)
        elif any(k in combined for k in READ_ONLY_KEYWORDS):
            semantic = cls.max_risk(semantic, UnifiedRiskLevel.READ_ONLY)

        # Escalate if bulk deletion or wildcard delete appears in args
        if semantic in (UnifiedRiskLevel.MEDIUM, UnifiedRiskLevel.HIGH) and (
            "*" in args_text and "delete" in combined
        ):
            semantic = UnifiedRiskLevel.CRITICAL

        return semantic
