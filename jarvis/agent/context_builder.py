"""Context Builder assembling dialogue history, persistent memory, telemetry, and tools."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from jarvis.languages.registry import LanguageInfo, LanguageRegistry
from jarvis.core.conversation_manager import ConversationManager
from jarvis.memory.repository import MemoryRepository
from jarvis.utils.diagnostics import get_system_vitals

logger = logging.getLogger("jarvis.agent.context_builder")


@dataclass
class AssembledContext:
    """Consolidated context package prepared for agent reasoning and execution."""

    system_prompt: str
    dialogue_history: List[Dict[str, Any]]
    retrieved_notes: List[Dict[str, Any]]
    system_vitals: Dict[str, Any]
    target_language: str
    language_info: LanguageInfo
    available_tools_prompt: str


class ContextBuilder:
    """Assembles structured, injection-resistant context for the agent reasoning engine."""

    def __init__(
        self,
        memory: MemoryRepository,
        conv_manager: Optional[Any] = None,
    ) -> None:
        self.memory = memory
        self.conv_manager = conv_manager

    def assemble_context(
        self,
        user_query: str,
        target_language: str = "en",
        dialogue_limit: int = 6,
        tool_catalog_prompt: str = "",
    ) -> AssembledContext:
        """Construct full structured context for a user request."""
        lang_info = LanguageRegistry.get_or_fallback(target_language)
        vitals = get_system_vitals()

        # 1. Retrieve recent dialogue history
        history: List[Dict[str, Any]] = []
        if self.conv_manager and hasattr(self.conv_manager, "get_recent_history"):
            history = self.conv_manager.get_recent_history(limit=dialogue_limit)

        # 2. Retrieve relevant notes from persistent memory (grounding)
        retrieved_notes: List[Dict[str, Any]] = []
        query_words = [w.strip() for w in user_query.split() if len(w.strip()) > 3]
        for word in query_words[:4]:
            for note in self.memory.search_notes(word):
                if note["id"] not in [n["id"] for n in retrieved_notes]:
                    retrieved_notes.append(note)
                    if len(retrieved_notes) >= 3:
                        break
            if len(retrieved_notes) >= 3:
                break

        # 3. Assemble structured system prompt with clear XML boundaries
        system_prompt = self._build_system_prompt(
            lang_info=lang_info,
            target_language=target_language,
            vitals=vitals,
            notes=retrieved_notes,
            tool_catalog=tool_catalog_prompt,
        )

        return AssembledContext(
            system_prompt=system_prompt,
            dialogue_history=history,
            retrieved_notes=retrieved_notes,
            system_vitals=vitals,
            target_language=target_language,
            language_info=lang_info,
            available_tools_prompt=tool_catalog_prompt,
        )

    def _build_system_prompt(
        self,
        lang_info: LanguageInfo,
        target_language: str,
        vitals: Dict[str, Any],
        notes: List[Dict[str, Any]],
        tool_catalog: str,
    ) -> str:
        parts = [
            f"<system_identity>\n"
            f"You are J.A.R.V.I.S., an advanced autonomous personal AI agent for Windows 11.\n"
            f"You are sophisticated, articulate, precise, and proactive.\n"
            f"Primary Language: {lang_info.display_name} (Code: {target_language}).\n"
            f"Respond naturally. If the user uses code-switching (e.g. Tamil-English Tanglish or Hindi-English Hinglish),\n"
            f"mirror their conversational style comfortably while remaining concise and clear.\n"
            f"</system_identity>\n",
            f"<system_telemetry>\n"
            f"Platform: {vitals.get('os', 'Windows 11')} | CPU: {vitals.get('cpu_percent', 0)}% | "
            f"RAM Free: {vitals.get('memory_free_gb', 0)} GB | Disk Free: {vitals.get('disk_free_gb', 0)} GB\n"
            f"</system_telemetry>\n",
        ]

        if notes:
            notes_lines = [f"• [{n['title']}]: {n['content']}" for n in notes]
            parts.append(
                f"<retrieved_persistent_memory>\n"
                f"The following verified facts and notes were retrieved from user memory:\n"
                + "\n".join(notes_lines)
                + f"\n</retrieved_persistent_memory>\n"
            )

        if tool_catalog:
            parts.append(
                f"<available_tools>\n"
                f"{tool_catalog}\n"
                f"</available_tools>\n"
            )

        parts.append(
            f"<instructions>\n"
            f"1. Prioritize verified facts from retrieved persistent memory.\n"
            f"2. Never fabricate actions or state outcomes.\n"
            f"3. Keep responses direct, elegant, and action-oriented.\n"
            f"</instructions>"
        )

        return "\n".join(parts)
