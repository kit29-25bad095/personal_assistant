"""Command Registry defining supported intents, parameters, and sensitive markers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional


@dataclass
class IntentDefinition:
    """Specification of an executable internal intent."""

    name: str
    description: str
    is_sensitive: bool = False
    requires_confirmation: bool = False
    allowed_params: List[str] = field(default_factory=list)


class CommandRegistry:
    """Registry of all canonical actions supported by JARVIS."""

    INTENTS: Dict[str, IntentDefinition] = {
        "open_notepad": IntentDefinition(
            name="open_notepad",
            description="Open Microsoft Notepad text editor",
            is_sensitive=False,
        ),
        "open_calculator": IntentDefinition(
            name="open_calculator",
            description="Open Windows Calculator",
            is_sensitive=False,
        ),
        "open_website": IntentDefinition(
            name="open_website",
            description="Open a configured web URL in the browser",
            is_sensitive=False,
            allowed_params=["url"],
        ),
        "tell_time": IntentDefinition(
            name="tell_time",
            description="Report the current local time",
            is_sensitive=False,
        ),
        "tell_date": IntentDefinition(
            name="tell_date",
            description="Report today's date and day of week",
            is_sensitive=False,
        ),
        "save_note": IntentDefinition(
            name="save_note",
            description="Save a new user note into persistent memory",
            is_sensitive=False,
            allowed_params=["content", "title", "tags"],
        ),
        "retrieve_notes": IntentDefinition(
            name="retrieve_notes",
            description="List or search persistent user notes",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "create_reminder": IntentDefinition(
            name="create_reminder",
            description="Create a scheduled task reminder",
            is_sensitive=False,
            allowed_params=["message", "remind_at", "delay_minutes"],
        ),
        "list_reminders": IntentDefinition(
            name="list_reminders",
            description="List pending scheduled reminders",
            is_sensitive=False,
        ),
        "cancel_reminder": IntentDefinition(
            name="cancel_reminder",
            description="Cancel a scheduled reminder by its ID",
            is_sensitive=False,
            allowed_params=["reminder_id"],
        ),
        "translate_text": IntentDefinition(
            name="translate_text",
            description="Translate text to target language",
            is_sensitive=False,
            allowed_params=["text", "target_language"],
        ),
        "change_language": IntentDefinition(
            name="change_language",
            description="Change the preferred response language",
            is_sensitive=False,
            allowed_params=["language_code"],
        ),
        "stop_speaking": IntentDefinition(
            name="stop_speaking",
            description="Interrupt active speech synthesis",
            is_sensitive=False,
        ),
        "stop_listening": IntentDefinition(
            name="stop_listening",
            description="Pause wake-word detection and microphone listening",
            is_sensitive=False,
        ),
        "system_status": IntentDefinition(
            name="system_status",
            description="Display live system vitals and subsystem health",
            is_sensitive=False,
        ),
        "system_shutdown": IntentDefinition(
            name="system_shutdown",
            description="Schedule a system shutdown",
            is_sensitive=True,
            requires_confirmation=True,
        ),
        "system_restart": IntentDefinition(
            name="system_restart",
            description="Schedule a system reboot",
            is_sensitive=True,
            requires_confirmation=True,
        ),
        "clear_memory": IntentDefinition(
            name="clear_memory",
            description="Clear session conversation memory",
            is_sensitive=True,
            requires_confirmation=True,
        ),
        "show_help": IntentDefinition(
            name="show_help",
            description="Show list of supported commands and capabilities",
            is_sensitive=False,
        ),
        "start_developer_agent": IntentDefinition(
            name="start_developer_agent",
            description="Start the local Aider coding developer assistant",
            is_sensitive=False,
            allowed_params=["task"],
        ),
        "clean_system_cache": IntentDefinition(
            name="clean_system_cache",
            description="Purge temporary Windows files and cache",
            is_sensitive=True,
            requires_confirmation=True,
        ),
        "create_schedule": IntentDefinition(
            name="create_schedule",
            description="Create a persistent one-time or recurring task schedule",
            is_sensitive=False,
            allowed_params=["raw_query", "timezone_name"],
        ),
        "list_schedules": IntentDefinition(
            name="list_schedules",
            description="List persistent one-time and recurring scheduled tasks",
            is_sensitive=False,
        ),
        "pause_schedule": IntentDefinition(
            name="pause_schedule",
            description="Pause a matching scheduled task",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "resume_schedule": IntentDefinition(
            name="resume_schedule",
            description="Resume or enable a paused/disabled scheduled task",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "disable_schedule": IntentDefinition(
            name="disable_schedule",
            description="Disable a scheduled task",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "cancel_schedule": IntentDefinition(
            name="cancel_schedule",
            description="Cancel/delete a scheduled task",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "create_monitor": IntentDefinition(
            name="create_monitor",
            description="Create a proactive system metric or application monitor",
            is_sensitive=False,
            allowed_params=["raw_query"],
        ),
        "list_alerts": IntentDefinition(
            name="list_alerts",
            description="List recent or active proactive monitoring alerts",
            is_sensitive=False,
        ),
        "pause_monitor": IntentDefinition(
            name="pause_monitor",
            description="Pause an active monitor",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "resume_monitor": IntentDefinition(
            name="resume_monitor",
            description="Resume monitoring or enable a paused monitor",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "disable_monitor": IntentDefinition(
            name="disable_monitor",
            description="Disable an existing monitor",
            is_sensitive=False,
            allowed_params=["query"],
        ),
        "explain_alert": IntentDefinition(
            name="explain_alert",
            description="Provide grounded AI advisory explanation for an alert",
            is_sensitive=False,
            allowed_params=["alert_id"],
        ),
        "scheduler_health_summary": IntentDefinition(
            name="scheduler_health_summary",
            description="Summarize scheduled tasks status and recent failures",
            is_sensitive=False,
        ),
        "remember_memory": IntentDefinition(
            name="remember_memory",
            description="Store a persistent structured user fact, preference, project memory, or workflow",
            is_sensitive=False,
            allowed_params=["content", "category", "project_id", "title"],
        ),
        "query_memory": IntentDefinition(
            name="query_memory",
            description="Retrieve and search persistent structured memories across categories and projects",
            is_sensitive=False,
            allowed_params=["query", "category", "project_id"],
        ),
        "update_memory_nl": IntentDefinition(
            name="update_memory_nl",
            description="Update an existing structured memory record",
            is_sensitive=False,
            allowed_params=["target_hint", "content", "query"],
        ),
        "forget_memory": IntentDefinition(
            name="forget_memory",
            description="Delete a persistent memory matching the user's request",
            is_sensitive=True,
            requires_confirmation=True,
            allowed_params=["target_hint", "query"],
        ),
        "explain_used_memories": IntentDefinition(
            name="explain_used_memories",
            description="Inspect the retrieved memories used to ground the previous response",
            is_sensitive=False,
        ),
        "integrations_list": IntentDefinition(
            name="integrations_list",
            description="List installed/connected local and optional external integrations",
            is_sensitive=False,
        ),
        "integration_health_check": IntentDefinition(
            name="integration_health_check",
            description="Probe health and connection state of a configured integration or local service",
            is_sensitive=False,
            allowed_params=["target"],
        ),
        "integration_disconnect": IntentDefinition(
            name="integration_disconnect",
            description="Disconnect an integration and clear stored credentials",
            is_sensitive=True,
            requires_confirmation=True,
            allowed_params=["target"],
        ),
        "integration_explain_failure": IntentDefinition(
            name="integration_explain_failure",
            description="Explain why a configured integration failed using verified error diagnostics",
            is_sensitive=False,
            allowed_params=["target"],
        ),
        "local_folder_find": IntentDefinition(
            name="local_folder_find",
            description="Find matching files in the approved workspace/project folder",
            is_sensitive=False,
            allowed_params=["target"],
        ),
    }

    @classmethod
    def get(cls, intent_name: str) -> Optional[IntentDefinition]:
        return cls.INTENTS.get(intent_name)

    @classmethod
    def is_sensitive(cls, intent_name: str) -> bool:
        defin = cls.get(intent_name)
        return defin.requires_confirmation if defin else False
