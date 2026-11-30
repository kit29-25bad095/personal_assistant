"""Multilingual objective interpretation and goal decomposition parser."""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional

from jarvis.languages.registry import LanguageRegistry
from jarvis.planner.models import ParsedObjective

logger = logging.getLogger("jarvis.planner.objective_parser")


class ObjectiveParser:
    """Interprets raw natural-language goals into structured ParsedObjective contracts."""

    # Common compound goal conjunctions
    CONJUNCTION_PATTERN = re.compile(r"\b(?:and then|and also|and|then|after that|aduthu|pinpu|aur|phir)\b", re.IGNORECASE)

    # Known application entities
    APP_PATTERNS = {
        "notepad": ["notepad", "text editor", "நோட்பேட்"],
        "calculator": ["calculator", "calc", "கணக்கீடு", "கால்குலேட்டர்"],
        "browser": ["browser", "chrome", "msedge", "edge", "உலாவி"],
        "explorer": ["explorer", "files", "folder", "downloads", "documents", "கோப்புகள்"],
    }

    def parse(
        self,
        raw_objective: str,
        context: Optional[Dict[str, Any]] = None,
        language_code: str = "en",
        is_code_switched: bool = False,
    ) -> ParsedObjective:
        """Parse user input into structured objective representations."""
        clean = (raw_objective or "").strip()
        if not clean:
            return ParsedObjective(
                raw_objective="",
                normalized_objective="",
                detected_intent="empty",
                is_ambiguous=True,
                ambiguity_reasons=["Objective cannot be empty."],
            )

        entities: List[str] = []
        lower = clean.lower()

        # Identify application entities
        for app_canonical, keywords in self.APP_PATTERNS.items():
            for kw in keywords:
                if kw in lower:
                    if app_canonical not in entities:
                        entities.append(app_canonical)
                    break

        # Check for ambiguity
        ambiguities: List[str] = []
        missing_info: List[str] = []

        if lower in ("do it", "fix this", "open", "save", "run", "make plan"):
            ambiguities.append("Goal is too vague. Target application or content not specified.")
            missing_info.append("target_specification")

        # Detect primary intent
        intent = self._detect_primary_intent(lower)

        # Expected outcome derivation
        outcome = self._derive_expected_outcome(lower, entities)

        return ParsedObjective(
            raw_objective=clean,
            normalized_objective=clean,
            detected_intent=intent,
            target_entities=entities,
            user_constraints=[],
            expected_outcome=outcome,
            is_ambiguous=len(ambiguities) > 0,
            ambiguity_reasons=ambiguities,
            missing_information=missing_info,
            language_code=language_code,
            is_code_switched=is_code_switched,
            confidence=0.9 if not ambiguities else 0.4,
        )

    def _detect_primary_intent(self, text: str) -> str:
        # Check inspection keywords first so "Check whether Notepad is open" is state_inspection
        if any(w in text for w in ("check", "status", "list", "is open", "show")):
            return "state_inspection"
        if any(w in text for w in ("note", "meeting", "write", "type", "jot down", "குறிப்பு")):
            return "document_creation"
        if any(w in text for w in ("organize", "sort", "move", "clean")):
            return "file_management"
        if any(w in text for w in ("research", "search", "lookup", "find out")):
            return "web_research"
        if any(w in text for w in ("remind", "reminder", "alarm")):
            return "reminder_scheduling"
        if any(w in text for w in ("open", "launch", "start")):
            return "app_launch"
        return "general_task"

    def _derive_expected_outcome(self, text: str, entities: List[str]) -> str:
        if "save" in text and "documents" in text:
            return "Document successfully created, formatted, and saved in Documents directory."
        if "check" in text or "is open" in text:
            return "Verification summary of open application windows reported to user."
        if entities:
            return f"Action successfully coordinated with {', '.join(entities)}."
        return "Requested user objective fulfilled and verified."
