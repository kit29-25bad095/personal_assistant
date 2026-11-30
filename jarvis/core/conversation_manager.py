"""Session conversation manager handling context memory and translation support."""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from jarvis.languages.registry import LanguageRegistry
from jarvis.memory.repository import MemoryRepository

logger = logging.getLogger("jarvis.core.conversation_manager")


class ConversationManager:
    """Coordinates session context, memory repository logging, and translations."""

    def __init__(self, repository: MemoryRepository, session_id: str = "default") -> None:
        self.repository = repository
        self.session_id = session_id

    def record_user_message(
        self,
        content: str,
        language: str = "en",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self.repository.add_message(
            role="user",
            content=content,
            session_id=self.session_id,
            language=language,
            metadata=metadata,
        )

    def record_assistant_message(
        self,
        content: str,
        language: str = "en",
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        return self.repository.add_message(
            role="assistant",
            content=content,
            session_id=self.session_id,
            language=language,
            metadata=metadata,
        )

    def get_recent_history(self, limit: int = 10) -> List[Dict[str, Any]]:
        return self.repository.get_conversation_history(
            session_id=self.session_id, limit=limit
        )

    def clear_session(self) -> int:
        return self.repository.clear_conversation(session_id=self.session_id)
