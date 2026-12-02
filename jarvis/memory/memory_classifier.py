"""Deterministic and optional local-AI-assisted memory classification."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from jarvis.memory.memory_policy import MemoryPolicy
from jarvis.memory.models import MemoryCategory, PrivacyClassification


@dataclass
class ClassificationResult:
    """Typed classification outcome for candidate memory text."""

    category: MemoryCategory
    privacy: PrivacyClassification
    title: str
    project_id: str = ""
    entity: str = ""
    tags: List[str] = field(default_factory=list)
    is_temporary: bool = False
    temp_ttl_hours: Optional[int] = None
    importance: float = 0.6
    structured_data: Dict[str, Any] = field(default_factory=dict)


class MemoryClassifier:
    """Classifies inputs into the JARVIS memory taxonomy without trusting raw LLM output blindly."""

    PREF_RE = re.compile(
        r"\b(?:prefer|preference|favorite|favourite|i\s+like\s+my|concise|short\s+answers|"
        r"dark\s+mode|formatting|style|workflow\s+preference)\b",
        re.IGNORECASE,
    )
    WORKFLOW_RE = re.compile(
        r"\b(?:workflow|procedure|steps\s+to|how\s+to|runbook|checklist|playbook)\b",
        re.IGNORECASE,
    )
    PROJECT_RE = re.compile(
        r"\b(?:project|architecture|tech\s+stack|repository|repo|milestone|blocker|"
        r"jarvis|microservice|codebase|sprint|deployment)\b",
        re.IGNORECASE,
    )
    TASK_RE = re.compile(
        r"\b(?:task|todo|deadline|due\s+by|scheduled\s+task|follow[\s\-]?up|pending\s+action)\b",
        re.IGNORECASE,
    )
    TEMP_RE = re.compile(
        r"\b(?:for\s+today|temporarily|temp\s+note|this\s+session|right\s+now|"
        r"for\s+the\s+next\s+\d+\s+(?:hour|hours|minute|minutes|day|days))\b",
        re.IGNORECASE,
    )
    PROFILE_RE = re.compile(
        r"\b(?:my\s+name\s+is|i\s+am\s+a|i\s+work\s+(?:at|as|on)|my\s+role\s+is|my\s+timezone)\b",
        re.IGNORECASE,
    )
    EPISODIC_RE = re.compile(
        r"\b(?:yesterday|last\s+week|completed|failed|troubleshoot|fixed|resolved|"
        r"discussed|incident|alert\s+triggered)\b",
        re.IGNORECASE,
    )
    PROJECT_NAME_RE = re.compile(
        r"(?:project\s+(?:named\s+|called\s+)?([A-Za-z0-9_\-]{2,40})|\b(JARVIS|Personal\s+JARVIS)\b)",
        re.IGNORECASE,
    )

    def __init__(self, policy: Optional[MemoryPolicy] = None) -> None:
        self.policy = policy or MemoryPolicy()

    def classify(
        self,
        text: str,
        explicit_category: Optional[MemoryCategory] = None,
        explicit_title: Optional[str] = None,
        explicit_project: Optional[str] = None,
        explicit_tags: Optional[List[str]] = None,
    ) -> ClassificationResult:
        """Determine category, privacy tier, project association, tags, and temporary flags."""
        clean = (text or "").strip()
        is_temp = bool(self.TEMP_RE.search(clean))
        ttl_hours: Optional[int] = None
        if is_temp:
            ttl_hours = self.policy.config.default_temp_ttl_hours
            hr_match = re.search(r"next\s+(\d+)\s+hour", clean, re.IGNORECASE)
            if hr_match:
                ttl_hours = max(1, min(720, int(hr_match.group(1))))

        # Resolve category deterministically unless explicitly overridden
        if explicit_category is not None:
            category = explicit_category
        elif self.policy.contains_sensitive_attributes(clean):
            category = MemoryCategory.RESTRICTED
        elif is_temp:
            category = MemoryCategory.TEMPORARY
        elif self.WORKFLOW_RE.search(clean):
            category = MemoryCategory.PROCEDURAL
        elif self.PREF_RE.search(clean):
            category = MemoryCategory.PREFERENCE
        elif self.PROJECT_RE.search(clean):
            category = MemoryCategory.PROJECT
        elif self.PROFILE_RE.search(clean):
            category = MemoryCategory.PROFILE
        elif self.TASK_RE.search(clean):
            category = MemoryCategory.TASK
        elif self.EPISODIC_RE.search(clean):
            category = MemoryCategory.EPISODIC
        else:
            category = MemoryCategory.PROJECT if explicit_project else MemoryCategory.PROFILE

        privacy = self.policy.normalize_privacy(category, None, clean)

        project_id = (explicit_project or "").strip()
        if not project_id:
            pm = self.PROJECT_NAME_RE.search(clean)
            if pm:
                raw_name = (pm.group(1) or pm.group(2) or "").strip()
                if raw_name.lower() not in ("is", "the", "a", "my", "this", "architecture", "status"):
                    project_id = raw_name.lower().replace(" ", "_")

        title = (explicit_title or "").strip()
        if not title:
            first_line = clean.splitlines()[0] if clean else "Memory Entry"
            # Strip leading command verbs for cleaner memory titles
            trimmed = re.sub(
                r"^(?:remember\s+(?:that\s+)?|save\s+(?:this\s+)?(?:memory|workflow|preference)\s*:?\s*)",
                "",
                first_line,
                flags=re.IGNORECASE,
            ).strip()
            base = trimmed or first_line
            title = (base[:72] + "...") if len(base) > 75 else base

        tags = list(dict.fromkeys([t.strip().lower() for t in (explicit_tags or []) if t.strip()]))
        if project_id and project_id not in tags:
            tags.append(project_id)
        if category.value.lower() not in tags:
            tags.append(category.value.lower())

        importance = 0.75 if category in (MemoryCategory.PROJECT, MemoryCategory.PREFERENCE, MemoryCategory.PROCEDURAL) else 0.55
        if is_temp:
            importance = 0.40

        structured_data: Dict[str, Any] = {}
        pref_kv = self._extract_preference_kv(clean)
        if pref_kv:
            structured_data.update(pref_kv)

        return ClassificationResult(
            category=category,
            privacy=privacy,
            title=title or "Untitled Memory",
            project_id=project_id,
            entity=project_id,
            tags=tags,
            is_temporary=(category == MemoryCategory.TEMPORARY or is_temp),
            temp_ttl_hours=ttl_hours,
            importance=importance,
            structured_data=structured_data,
        )

    @staticmethod
    def _extract_preference_kv(text: str) -> Dict[str, str]:
        lower = text.lower()
        kv: Dict[str, str] = {}
        if "short answer" in lower or "concise" in lower or "brief" in lower:
            kv["preference_key"] = "response_length"
            kv["preference_value"] = "short"
        elif "detailed answer" in lower or "verbose" in lower or "in-depth" in lower:
            kv["preference_key"] = "response_length"
            kv["preference_value"] = "detailed"
        if "dark mode" in lower or "dark theme" in lower:
            kv["ui_theme"] = "dark"
        elif "light mode" in lower or "light theme" in lower:
            kv["ui_theme"] = "light"
        return kv
