"""Backwards-compatibility re-export for jarvis.assistant."""

from jarvis.core.assistant import AssistantResult, JarvisAssistant, AssistantResult as AssistantResponse
from jarvis.automation.permissions import PendingConfirmationAction as PendingAction

__all__ = ["JarvisAssistant", "AssistantResult", "AssistantResponse", "PendingAction"]
