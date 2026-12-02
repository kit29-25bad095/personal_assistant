"""Multilingual Natural-Language Parser for Persistent Memory Commands (Phase T9)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from jarvis.memory.models import MemoryCategory


@dataclass
class ParsedMemoryCommand:
    """Structured action parsed from English, Tanglish, Hinglish, Tamil, or Hindi queries."""

    intent: str  # remember_memory | query_memory | update_memory | forget_memory | explain_used_memories
    content: str = ""
    query: str = ""
    category: Optional[MemoryCategory] = None
    project_id: str = ""
    target_hint: str = ""
    params: Dict[str, Any] = field(default_factory=dict)


def parse_memory_command(text: str) -> Optional[ParsedMemoryCommand]:
    """Parse natural-language memory requests into validated commands."""
    clean = (text or "").strip()
    if not clean:
        return None
    lower = clean.lower()

    # 1. Explain memories used to answer ("Show the memories you used to answer")
    if re.search(
        r"\b(?:show|list|which|what)\s+(?:the\s+)?memor(?:y|ies)\s+(?:did\s+you\s+use|you\s+used|used)\b",
        clean,
        re.IGNORECASE,
    ):
        return ParsedMemoryCommand(intent="explain_used_memories", query=clean)

    # 2. Remember / store fact / workflow / preference
    rem_match = re.match(
        r"^(?:please\s+)?(?:remember(?:\s+that)?|memorize|store\s+(?:this\s+)?memory|ஞாபகம்\s*வை|याद\s*रखो)[:\s]+(.+)$",
        clean,
        re.IGNORECASE,
    )
    if rem_match:
        body = rem_match.group(1).strip()
        if not body:
            return None
        explicit_cat: Optional[MemoryCategory] = None
        if re.search(r"\b(?:this\s+)?workflow\b|\bprocedure\b", body, re.IGNORECASE):
            explicit_cat = MemoryCategory.PROCEDURAL
        elif re.search(r"\bprefer|preference|short\s+answers|concise\b", body, re.IGNORECASE):
            explicit_cat = MemoryCategory.PREFERENCE
        return ParsedMemoryCommand(
            intent="remember_memory",
            content=body,
            category=explicit_cat,
        )

    # 3. Update existing memory ("Update my project status memory: ...")
    upd_match = re.match(
        r"^(?:please\s+)?update\s+(?:my\s+)?(.+?)\s+memory(?:\s*(?:to|with|:)\s*(.+))?$",
        clean,
        re.IGNORECASE,
    )
    if upd_match:
        target = upd_match.group(1).strip()
        new_content = (upd_match.group(2) or "").strip()
        return ParsedMemoryCommand(
            intent="update_memory",
            target_hint=target,
            content=new_content,
            query=target,
        )

    # 4. Forget / delete memory ("Forget this project preference", "Forget my ...")
    fgt_match = re.match(
        r"^(?:please\s+)?(?:forget|remove\s+memory|delete\s+memory)\s+(?:about\s+|of\s+|that\s+)?(.+)$",
        clean,
        re.IGNORECASE,
    )
    if fgt_match:
        target = fgt_match.group(1).strip()
        return ParsedMemoryCommand(
            intent="forget_memory",
            target_hint=target,
            query=target,
        )

    # 5. Query / retrieve project, episodic, scheduled-task, or previous session memories
    if re.search(
        r"\b(?:what\s+do\s+you\s+remember\s+about|"
        r"what\s+was\s+the\s+architecture\s+of|"
        r"show\s+(?:me\s+)?(?:my\s+)?(?:project\s+memor(?:y|ies)|relevant\s+memor(?:y|ies)|all\s+memor(?:y|ies))|"
        r"what\s+did\s+we\s+discuss\s+previously|"
        r"find\s+my\s+previous\s+.+?|"
        r"my\s+memor(?:y|ies))\b",
        clean,
        re.IGNORECASE,
    ):
        cat: Optional[MemoryCategory] = None
        proj = ""
        search_q = clean

        if "project" in lower:
            cat = MemoryCategory.PROJECT
        if "scheduled task" in lower or "schedule" in lower:
            cat = MemoryCategory.TASK
            search_q = "scheduled task"
        elif "troubleshoot" in lower:
            cat = MemoryCategory.EPISODIC
            search_q = "troubleshooting"
        elif "previous session" in lower or "previously" in lower:
            search_q = re.sub(
                r"^(?:what\s+did\s+we\s+discuss\s+previously\s*(?:about)?|show\s+(?:the\s+)?relevant\s+memories\s+from\s+my\s+previous\s+session)\s*",
                "",
                clean,
                flags=re.IGNORECASE,
            ).strip()

        about_match = re.search(
            r"(?:remember\s+about|architecture\s+of|previously\s+about)\s+(?:my\s+)?(.+?)[?.!]*$",
            clean,
            re.IGNORECASE,
        )
        if about_match:
            topic = about_match.group(1).strip()
            search_q = topic
            if "jarvis" in topic.lower():
                proj = "jarvis"
            elif "project" not in topic.lower() or "projects" not in topic.lower():
                pass

        if search_q.lower() in ("my projects", "projects", "show my project memories", "my project memories"):
            cat = MemoryCategory.PROJECT
            search_q = ""

        return ParsedMemoryCommand(
            intent="query_memory",
            query=search_q,
            category=cat,
            project_id=proj,
        )

    return None
