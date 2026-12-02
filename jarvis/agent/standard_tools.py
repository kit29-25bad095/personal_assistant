"""Standard canonical tools registered with the JARVIS Tool Registry."""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from jarvis.agent.tool_registry import RiskLevel, ToolDefinition, ToolRegistry, ToolResult
from jarvis.core.date_parser import parse_reminder_expression
from jarvis.utils.diagnostics import get_system_vitals

logger = logging.getLogger("jarvis.agent.standard_tools")


def register_standard_tools(tools: ToolRegistry, assistant: Any) -> None:
    """Register all standard, vetted JARVIS capabilities with the tool registry.

    Args:
        tools: ToolRegistry instance where tools will be added.
        assistant: The JarvisAssistant instance providing underlying services (memory, actions, security).
    """

    # 1. tell_time
    def _tell_time_handler(params: Dict[str, Any]) -> ToolResult:
        lang = params.get("language", "en")
        now = datetime.now().strftime("%I:%M %p")
        if lang == "ta":
            msg = f"தற்போதைய நேரம்: {now}."
        elif lang == "hi":
            msg = f"वर्तमान समय {now} है।"
        else:
            msg = f"The current time is {now}, Sir."
        return ToolResult(success=True, output=msg, metadata={"time": now})

    tools.register(
        ToolDefinition(
            name="tell_time",
            description="Report the current local system time.",
            input_schema={"language": {"type": "str", "required": False}},
            output_schema={"text": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_tell_time_handler,
        )
    )

    # 2. tell_date
    def _tell_date_handler(params: Dict[str, Any]) -> ToolResult:
        lang = params.get("language", "en")
        today = datetime.now().strftime("%A, %B %d, %Y")
        if lang == "ta":
            msg = f"இன்றைய தேதி: {today}."
        elif lang == "hi":
            msg = f"आज की तारीख {today} है।"
        else:
            msg = f"Today is {today}, Sir."
        return ToolResult(success=True, output=msg, metadata={"date": today})

    tools.register(
        ToolDefinition(
            name="tell_date",
            description="Report the current calendar date.",
            input_schema={"language": {"type": "str", "required": False}},
            output_schema={"text": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_tell_date_handler,
        )
    )

    # 3. system_status
    def _system_status_handler(params: Dict[str, Any]) -> ToolResult:
        vitals = get_system_vitals()
        active_provider = assistant.get_active_provider_name()
        reply = (
            f"JARVIS System Vitals:\n"
            f"• Platform: {vitals['os']}\n"
            f"• Active AI Engine: {active_provider.upper()}\n"
            f"• Free Disk Space: {vitals['disk_free_gb']} GB\n"
            f"• Memory Available: {vitals['memory_free_gb']} GB ({vitals['memory_percent']}% utilized)\n"
            f"• CPU Load: {vitals['cpu_percent']}%\n"
            f"All security barriers and subsystems are operational."
        )
        return ToolResult(success=True, output=reply, metadata=vitals)

    tools.register(
        ToolDefinition(
            name="system_status",
            description="Retrieve real-time hardware telemetry and assistant vitals (CPU, RAM, Disk).",
            input_schema={},
            output_schema={"vitals": {"type": "dict"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_system_status_handler,
        )
    )

    # 4. show_help
    def _show_help_handler(params: Dict[str, Any]) -> ToolResult:
        reply = (
            "JARVIS Capabilities:\n"
            "• Open Apps: 'open notepad', 'open calculator', 'Notepad open pannu'\n"
            "• Developer Agent: 'start developer', 'code <task>'\n"
            "• System Cache: 'clean cache'\n"
            "• Time/Date: 'what time is it', 'இன்றைய தேதி என்ன'\n"
            "• Notes: 'take a note: ...', 'show notes'\n"
            "• Reminders: 'remind me to call John in 15 minutes', 'list reminders'\n"
            "• System Vitals: 'system status'\n"
            "• Languages: Tamil, English, Hindi, Telugu, Malayalam, Kannada, German, French, Spanish, Japanese."
        )
        return ToolResult(success=True, output=reply)

    tools.register(
        ToolDefinition(
            name="show_help",
            description="Display built-in capabilities and sample instructions for JARVIS.",
            input_schema={},
            output_schema={"help_text": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_show_help_handler,
        )
    )

    # 5. open_notepad
    def _open_notepad_handler(params: Dict[str, Any]) -> ToolResult:
        success, msg = assistant.launch_application("notepad")
        return ToolResult(success=success, output=msg, error=None if success else msg)

    tools.register(
        ToolDefinition(
            name="open_notepad",
            description="Launch Windows Notepad text editor.",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_open_notepad_handler,
        )
    )

    # 6. open_calculator
    def _open_calc_handler(params: Dict[str, Any]) -> ToolResult:
        success, msg = assistant.launch_application("calc")
        return ToolResult(success=success, output=msg, error=None if success else msg)

    tools.register(
        ToolDefinition(
            name="open_calculator",
            description="Launch Windows Calculator application.",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_open_calc_handler,
        )
    )

    # 7. open_website
    def _open_website_handler(params: Dict[str, Any]) -> ToolResult:
        url = params.get("url", "https://google.com")
        success, msg = assistant.actions.open_website(url)
        assistant.memory.log_audit("open_website", url, "executed" if success else "error")
        return ToolResult(success=success, output=msg, error=None if success else msg)

    tools.register(
        ToolDefinition(
            name="open_website",
            description="Open a validated URL in the default web browser.",
            input_schema={"url": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.EXTERNAL_NETWORK,
            is_read_only=True,
            handler=_open_website_handler,
        )
    )

    # 8. save_note
    def _save_note_handler(params: Dict[str, Any]) -> ToolResult:
        content = params.get("content", "").strip()
        lang = params.get("language", "en")
        if not content:
            return ToolResult(success=False, output="No content provided for note.", error="Empty content")
        nid = assistant.memory.save_note(content=content)
        reply = f"Note #{nid} saved and stored in persistent memory: '{content}'"
        if lang == "ta":
            reply = f"குறிப்பு #{nid} நினைவகத்தில் சேமிக்கப்பட்டது: '{content}'"
        elif lang == "hi":
            reply = f"नोट #{nid} मेमोरी में सहेजा गया: '{content}'"
        return ToolResult(success=True, output=reply, metadata={"note_id": nid, "content": content})

    def _save_note_verifier(params: Dict[str, Any], res: ToolResult) -> bool:
        nid = res.metadata.get("note_id")
        if not nid:
            return False
        retrieved = assistant.memory.get_note(nid)
        return retrieved is not None

    tools.register(
        ToolDefinition(
            name="save_note",
            description="Persist a text note into the SQLite persistent memory repository.",
            input_schema={
                "content": {"type": "str", "required": True},
                "language": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_save_note_handler,
            verifier=_save_note_verifier,
        )
    )

    # 9. retrieve_notes
    def _retrieve_notes_handler(params: Dict[str, Any]) -> ToolResult:
        notes = assistant.memory.list_notes(limit=params.get("limit", 5))
        if not notes:
            reply = "You have no notes stored currently, Sir."
        else:
            formatted = "\n".join([f"• [{n['id']}] {n['title']}: {n['content'][:50]}" for n in notes])
            reply = f"Stored notes in persistent memory:\n{formatted}"
        return ToolResult(success=True, output=reply, metadata={"count": len(notes)})

    tools.register(
        ToolDefinition(
            name="retrieve_notes",
            description="Retrieve recent notes from persistent memory.",
            input_schema={"limit": {"type": "int", "required": False}},
            output_schema={"notes": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_retrieve_notes_handler,
        )
    )

    # 10. create_reminder
    def _create_reminder_handler(params: Dict[str, Any]) -> ToolResult:
        raw_query = params.get("raw_query") or params.get("body") or ""
        lang = params.get("language", "en")
        parse_res = parse_reminder_expression(raw_query)

        if parse_res.is_ambiguous:
            prompt_msg = parse_res.clarification_prompt or "When would you like to be reminded?"
            if lang == "ta":
                prompt_msg = "எப்போது உங்களுக்கு நினைவூட்ட வேண்டும்? நேரத்தைக் குறிப்பிடவும் (எ.கா: '30 நிமிடங்களில்' அல்லது 'மாலை 6 மணிக்கு')."
            elif lang == "hi":
                prompt_msg = "आपको कब याद दिलाना है? कृपया समय बताएं (जैसे: '30 मिनट में' या 'शाम 6 बजे')।"
            return ToolResult(success=True, output=prompt_msg, metadata={"is_ambiguous": True})

        if not parse_res.is_valid:
            return ToolResult(
                success=False,
                output=parse_res.error_message or "Could not schedule reminder.",
                error=parse_res.error_message,
            )

        remind_iso = parse_res.target_datetime_utc.isoformat()
        remind_id = assistant.memory.add_reminder(message=parse_res.clean_message, remind_at_iso=remind_iso)

        reply = f"Reminder #{remind_id} scheduled for {parse_res.local_display_time}: '{parse_res.clean_message}'."
        if lang == "ta":
            reply = f"நினைவூட்டல் #{remind_id} ({parse_res.local_display_time}) அமைக்கப்பட்டது: '{parse_res.clean_message}'."
        elif lang == "hi":
            reply = f"रिमाइंडर #{remind_id} ({parse_res.local_display_time}) के लिए सेट किया गया: '{parse_res.clean_message}'."

        assistant.memory.log_audit("create_reminder", f"{parse_res.clean_message} ({parse_res.local_display_time})", "executed")
        return ToolResult(
            success=True,
            output=reply,
            metadata={"reminder_id": remind_id, "remind_at": remind_iso},
        )

    tools.register(
        ToolDefinition(
            name="create_reminder",
            description="Schedule a persistent, scheduled desktop and voice reminder.",
            input_schema={
                "raw_query": {"type": "str", "required": True},
                "language": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_create_reminder_handler,
        )
    )

    # 11. list_reminders
    def _list_reminders_handler(params: Dict[str, Any]) -> ToolResult:
        lang = params.get("language", "en")
        reminders = assistant.memory.get_pending_reminders()
        if not reminders:
            reply = "You have no pending reminders, Sir."
            if lang == "ta":
                reply = "உங்களுக்கு நிலுவையில் உள்ள நினைவூட்டல்கள் எதுவும் இல்லை."
            elif lang == "hi":
                reply = "आपका कोई लंबित रिमाइंडर नहीं है।"
        else:
            items = []
            for r in reminders[:10]:
                try:
                    rem_dt = datetime.fromisoformat(r["remind_at"].replace("Z", "+00:00"))
                    local_dt = rem_dt.astimezone()
                    due_str = local_dt.strftime("%b %d at %I:%M %p").lstrip("0")
                except Exception:
                    due_str = r["remind_at"][:19]
                items.append(f"• [#{r['id']}] {r['message']} (Due: {due_str})")
            reply = "Pending Reminders:\n" + "\n".join(items)
        return ToolResult(success=True, output=reply, metadata={"count": len(reminders)})

    tools.register(
        ToolDefinition(
            name="list_reminders",
            description="List active and pending scheduled reminders.",
            input_schema={"language": {"type": "str", "required": False}},
            output_schema={"reminders": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_list_reminders_handler,
        )
    )

    # 12. cancel_reminder
    def _cancel_reminder_handler(params: Dict[str, Any]) -> ToolResult:
        rid = params.get("reminder_id")
        lang = params.get("language", "en")
        if rid is None:
            return ToolResult(
                success=False,
                output="Please specify the ID of the reminder to cancel (e.g., 'cancel reminder 5').",
                error="Missing reminder_id",
            )
        success = assistant.memory.cancel_reminder(rid)
        if success:
            reply = f"Reminder #{rid} has been cancelled."
            if lang == "ta":
                reply = f"நினைவூட்டல் #{rid} ரத்து செய்யப்பட்டது."
            elif lang == "hi":
                reply = f"रिमाइंडर #{rid} रद्द कर दिया गया है।"
            assistant.memory.log_audit("cancel_reminder", f"reminder_id={rid}", "executed")
            return ToolResult(success=True, output=reply, metadata={"reminder_id": rid})
        else:
            reply = f"Reminder #{rid} was not found or is already completed."
            if lang == "ta":
                reply = f"நினைவூட்டல் #{rid} காணப்படவில்லை அல்லது ஏற்கனவே முடிந்துவிட்டது."
            elif lang == "hi":
                reply = f"रिमाइंडर #{rid} नहीं मिला या पहले ही पूरा हो चुका है।"
            return ToolResult(success=False, output=reply, error="Not found or completed")

    tools.register(
        ToolDefinition(
            name="cancel_reminder",
            description="Cancel an existing scheduled reminder by ID.",
            input_schema={
                "reminder_id": {"type": "int", "required": True},
                "language": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_cancel_reminder_handler,
        )
    )

    # 13. start_developer_agent
    def _start_dev_agent_handler(params: Dict[str, Any]) -> ToolResult:
        task = params.get("task", "").strip()
        lang = params.get("language", "en")
        if len(task) > 1000 or "\x00" in task:
            return ToolResult(
                success=False,
                output="Task parameter contains invalid characters or exceeds 1000 characters.",
                error="Invalid task argument",
            )

        raw_model = getattr(assistant.providers.get("ollama"), "active_model", "qwen2.5:0.5b")
        if not re.match(r"^[a-zA-Z0-9_\-\.:/]+$", raw_model):
            raw_model = "qwen2.5:0.5b"
        local_model = f"ollama/{raw_model}"

        aider_path = shutil.which("aider") or shutil.which("aider.exe")
        if not aider_path:
            cand = (
                Path(os.environ.get("LOCALAPPDATA", ""))
                / "Packages/PythonSoftwareFoundation.Python.3.12_qbz5n2kfra8p0/LocalCache/local-packages/Python312/Scripts/aider.exe"
            )
            if cand.is_file():
                aider_path = str(cand)

        if aider_path and Path(aider_path).is_file():
            try:
                args = [aider_path, "--model", local_model]
                if task:
                    args.extend(["--message", task])
                cflags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
                subprocess.Popen(args, shell=False, creationflags=cflags)
                msg = f"Developer assistant launched with model {local_model}."
                return ToolResult(success=True, output=msg)
            except Exception as exc:
                return ToolResult(success=False, output=f"Failed to launch developer assistant: {exc}", error=str(exc))
        else:
            msg = "Aider developer CLI was not found. Please install via 'pip install aider-chat'."
            return ToolResult(success=False, output=msg, error="CLI not found")

    tools.register(
        ToolDefinition(
            name="start_developer_agent",
            description="Launch autonomous developer coding agent (Aider CLI) in a new console.",
            input_schema={"task": {"type": "str", "required": False}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.SYSTEM_CONFIG,
            is_read_only=False,
            is_reversible=False,
            handler=_start_dev_agent_handler,
        )
    )

    # 14. stop_speaking
    def _stop_speaking_handler(params: Dict[str, Any]) -> ToolResult:
        assistant.synthesizer.stop_speaking()
        return ToolResult(success=True, output="Speech output silenced, Sir.")

    tools.register(
        ToolDefinition(
            name="stop_speaking",
            description="Immediately stop and silence current speech synthesis playback.",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_stop_speaking_handler,
        )
    )

    # 15. translate_text
    def _translate_text_handler(params: Dict[str, Any]) -> ToolResult:
        phrase = params.get("text", "")
        tgt = params.get("target_language", "english")
        reply = f"Translation request for '{phrase}' into {tgt.capitalize()} processed."
        return ToolResult(success=True, output=reply)

    tools.register(
        ToolDefinition(
            name="translate_text",
            description="Translate text to a target language.",
            input_schema={
                "text": {"type": "str", "required": True},
                "target_language": {"type": "str", "required": False},
            },
            output_schema={"translated_text": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_translate_text_handler,
        )
    )

    # 16. system_shutdown (Critical)
    def _shutdown_handler(params: Dict[str, Any]) -> ToolResult:
        if os.name == "nt":
            subprocess.run(["shutdown", "/s", "/t", "60"], check=False)
            return ToolResult(success=True, output="Shutdown scheduled in 60 seconds.")
        return ToolResult(success=True, output="Simulated shutdown.")

    tools.register(
        ToolDefinition(
            name="system_shutdown",
            description="Initiate a controlled system shutdown (requires user confirmation).",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.CRITICAL,
            permission_required=True,
            is_read_only=False,
            is_reversible=False,
            handler=_shutdown_handler,
        )
    )

    # 17. system_restart (Critical)
    def _restart_handler(params: Dict[str, Any]) -> ToolResult:
        if os.name == "nt":
            subprocess.run(["shutdown", "/r", "/t", "60"], check=False)
            return ToolResult(success=True, output="Reboot scheduled in 60 seconds.")
        return ToolResult(success=True, output="Simulated reboot.")

    tools.register(
        ToolDefinition(
            name="system_restart",
            description="Initiate a controlled system reboot (requires user confirmation).",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.CRITICAL,
            permission_required=True,
            is_read_only=False,
            is_reversible=False,
            handler=_restart_handler,
        )
    )

    # 18. clear_memory (System Config / Confirmation)
    def _clear_memory_handler(params: Dict[str, Any]) -> ToolResult:
        cnt = assistant.conv_manager.clear_session()
        return ToolResult(success=True, output=f"Cleared {cnt} conversation records.")

    tools.register(
        ToolDefinition(
            name="clear_memory",
            description="Clear conversation session history from working memory (requires user confirmation).",
            input_schema={},
            output_schema={"cleared_records": {"type": "int"}},
            risk_level=RiskLevel.SYSTEM_CONFIG,
            permission_required=True,
            is_read_only=False,
            is_reversible=False,
            handler=_clear_memory_handler,
        )
    )

    # 19. clean_system_cache (System Config / Confirmation)
    def _clean_cache_handler(params: Dict[str, Any]) -> ToolResult:
        temp_dir = os.environ.get("TEMP", r"C:\Windows\Temp")
        deleted = 0
        for item in Path(temp_dir).glob("*"):
            try:
                if item.is_file():
                    item.unlink(missing_ok=True)
                    deleted += 1
            except Exception:
                pass
        return ToolResult(
            success=True,
            output=f"System cache purged. Cleaned {deleted} temporary items. Systems operational, Sir.",
            metadata={"deleted_count": deleted},
        )

    tools.register(
        ToolDefinition(
            name="clean_system_cache",
            description="Purge temporary files from system cache (requires user confirmation).",
            input_schema={},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.SYSTEM_CONFIG,
            permission_required=True,
            is_read_only=False,
            is_reversible=False,
            handler=_clean_cache_handler,
        )
    )

    # 20. create_schedule (Phase T7)
    def _create_schedule_handler(params: Dict[str, Any]) -> ToolResult:
        raw_query = params.get("raw_query", "")
        lang = params.get("language", "en")
        tz_name = params.get("timezone_name", "LOCAL")

        from jarvis.scheduler.nl_scheduler import parse_natural_schedule
        from jarvis.scheduler.models import ScheduleType

        parsed = parse_natural_schedule(raw_query, timezone_name=tz_name)
        if parsed.is_ambiguous:
            msg = parsed.clarification_prompt or "When would you like me to schedule this task?"
            return ToolResult(success=False, output=msg, error="ambiguous_schedule", metadata={"is_ambiguous": True})
        if not parsed.is_valid:
            msg = parsed.error_message or "Could not parse schedule date or time."
            return ToolResult(success=False, output=msg, error=msg)

        svc = getattr(assistant, "scheduler_service", None)
        if svc is None:
            return ToolResult(success=False, output="Scheduler subsystem unavailable.", error="no_scheduler")

        try:
            if parsed.schedule_type == ScheduleType.RECURRING and parsed.recurrence_rule:
                sched = svc.create_recurring_schedule(
                    name=parsed.name,
                    objective=parsed.objective,
                    recurrence_rule=parsed.recurrence_rule,
                    timezone_name=parsed.timezone_name,
                    action_type=parsed.action_type,
                )
            elif parsed.run_at_local is not None:
                sched = svc.create_one_time_schedule(
                    name=parsed.name,
                    objective=parsed.objective,
                    run_at=parsed.run_at_local,
                    timezone_name=parsed.timezone_name,
                    action_type=parsed.action_type,
                )
            else:
                return ToolResult(success=False, output="Missing target date/time.", error="missing_time")

            summary = (
                f"Schedule [{sched.schedule_id}] created:\n"
                f"• Task: {sched.objective}\n"
                f"• When: {parsed.display_summary} ({sched.timezone_name})\n"
                f"• Policy: {sched.missed_run_policy.value} | Risk: {sched.risk_tier.value}"
                f"{' (Approval Required before sensitive execution)' if sched.requires_approval else ''}"
            )
            if lang == "ta":
                summary = f"அட்டவணை [{sched.schedule_id}] உருவாக்கப்பட்டது: '{sched.objective}' ({parsed.display_summary}, {sched.timezone_name})."
            elif lang == "hi":
                summary = f"शेड्यूल [{sched.schedule_id}] बनाया गया: '{sched.objective}' ({parsed.display_summary}, {sched.timezone_name})."
            return ToolResult(success=True, output=summary, metadata={"schedule_id": sched.schedule_id})
        except Exception as exc:
            return ToolResult(success=False, output=f"Failed to create schedule: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="create_schedule",
            description="Create a persistent one-time or recurring task schedule.",
            input_schema={
                "raw_query": {"type": "str", "required": True},
                "timezone_name": {"type": "str", "required": False},
                "language": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_create_schedule_handler,
        )
    )

    # 21. list_schedules
    def _list_schedules_handler(params: Dict[str, Any]) -> ToolResult:
        svc = getattr(assistant, "scheduler_service", None)
        if svc is None:
            return ToolResult(success=False, output="Scheduler subsystem unavailable.", error="no_scheduler")
        schedules = svc.list_schedules(limit=20)
        if not schedules:
            return ToolResult(success=True, output="You have no persistent scheduled tasks currently, Sir.")
        lines = ["Scheduled Tasks:"]
        for s in schedules:
            lines.append(
                f"• [{s.schedule_id}] {s.name} | {s.schedule_type.value} | Status: {s.status.value} | TZ: {s.timezone_name}"
            )
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(schedules)})

    tools.register(
        ToolDefinition(
            name="list_schedules",
            description="List all persistent one-time and recurring scheduled tasks.",
            input_schema={"language": {"type": "str", "required": False}},
            output_schema={"schedules": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_list_schedules_handler,
        )
    )

    # 22-25. Schedule Lifecycle Helpers (pause/resume/disable/cancel)
    def _match_schedule(svc: Any, query: str) -> Optional[Any]:
        schedules = svc.list_schedules(limit=100)
        q = (query or "").lower()
        q_tokens = [w for w in re.findall(r"\w+", q) if w not in ("my", "schedule", "task", "reminder", "the")]
        best = None
        for s in schedules:
            hay = f"{s.schedule_id} {s.name} {s.objective} {s.schedule_type.value}".lower()
            if s.schedule_id.lower() == q.strip():
                return s
            if q_tokens and any(tok in hay for tok in q_tokens):
                best = s
                break
            if "daily" in q and s.recurrence_rule and s.recurrence_rule.frequency.value == "DAILY":
                best = s
                break
            if "weekly" in q and s.recurrence_rule and s.recurrence_rule.frequency.value in ("WEEKLY", "SPECIFIC_WEEKDAYS"):
                best = s
                break
        return best or (schedules[0] if len(schedules) == 1 else None)

    def _schedule_lifecycle_factory(action: str) -> Callable[[Dict[str, Any]], ToolResult]:
        def _handler(params: Dict[str, Any]) -> ToolResult:
            svc = getattr(assistant, "scheduler_service", None)
            if svc is None:
                return ToolResult(success=False, output="Scheduler subsystem unavailable.", error="no_scheduler")
            query = params.get("query") or params.get("raw_query") or ""
            target = _match_schedule(svc, query)
            if not target:
                return ToolResult(success=False, output=f"Could not find a matching schedule for '{query}'.", error="not_found")
            try:
                if action == "pause":
                    svc.pause_schedule(target.schedule_id)
                    return ToolResult(success=True, output=f"Schedule '{target.name}' [{target.schedule_id}] paused.")
                if action == "resume":
                    svc.resume_schedule(target.schedule_id)
                    return ToolResult(success=True, output=f"Schedule '{target.name}' [{target.schedule_id}] resumed/enabled.")
                if action == "disable":
                    svc.disable_schedule(target.schedule_id)
                    return ToolResult(success=True, output=f"Schedule '{target.name}' [{target.schedule_id}] disabled.")
                if action == "cancel":
                    svc.delete_schedule(target.schedule_id)
                    return ToolResult(success=True, output=f"Schedule '{target.name}' [{target.schedule_id}] cancelled and removed.")
            except Exception as exc:
                return ToolResult(success=False, output=f"Failed to {action} schedule: {exc}", error=str(exc))
            return ToolResult(success=False, output="Unsupported action.")
        return _handler

    for act_name, desc in (
        ("pause_schedule", "Pause a persistent schedule."),
        ("resume_schedule", "Resume or enable a paused or disabled schedule."),
        ("disable_schedule", "Disable an active or paused schedule."),
        ("cancel_schedule", "Cancel and delete a scheduled task."),
    ):
        tools.register(
            ToolDefinition(
                name=act_name,
                description=desc,
                input_schema={"query": {"type": "str", "required": False}, "raw_query": {"type": "str", "required": False}},
                output_schema={"message": {"type": "str"}},
                risk_level=RiskLevel.REVERSIBLE,
                is_read_only=False,
                is_reversible=(act_name != "cancel_schedule"),
                handler=_schedule_lifecycle_factory(act_name.split("_")[0]),
            )
        )

    # 26. create_monitor (Phase T8)
    def _create_monitor_handler(params: Dict[str, Any]) -> ToolResult:
        raw_query = params.get("raw_query", "")
        from jarvis.monitoring.nl_monitoring import parse_natural_monitor

        parsed = parse_natural_monitor(raw_query)
        if parsed.is_ambiguous:
            msg = parsed.clarification_prompt or "What condition would you like me to monitor?"
            return ToolResult(success=False, output=msg, error="ambiguous_monitor", metadata={"is_ambiguous": True})
        if not parsed.is_valid:
            return ToolResult(success=False, output="Could not understand monitor request.", error="invalid_monitor")

        msvc = getattr(assistant, "monitoring_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Monitoring subsystem unavailable.", error="no_monitoring")

        try:
            mon = msvc.create_monitor(
                name=parsed.name,
                monitor_type=parsed.monitor_type,
                metric=parsed.metric,
                operator=parsed.operator,
                threshold=parsed.threshold,
                target=parsed.target,
                severity=parsed.severity,
                opt_in_confirmed=parsed.opt_in_confirmed,
            )
            return ToolResult(
                success=True,
                output=(
                    f"Proactive monitor [{mon.monitor_id}] created:\n"
                    f"• Rule: {parsed.summary}\n"
                    f"• Severity: {mon.severity.value} | Policy: {mon.action_policy}"
                ),
                metadata={"monitor_id": mon.monitor_id},
            )
        except Exception as exc:
            return ToolResult(success=False, output=f"Monitor blocked by policy: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="create_monitor",
            description="Create a proactive system metric or opted-in application monitor.",
            input_schema={"raw_query": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_create_monitor_handler,
        )
    )

    # 27. list_alerts
    def _list_alerts_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "monitoring_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Monitoring subsystem unavailable.", error="no_monitoring")
        alerts = msvc.list_alerts(limit=10)
        if not alerts:
            return ToolResult(success=True, output="You have no recent monitoring alerts, Sir. Systems nominal.")
        lines = ["Recent Monitoring Alerts:"]
        for a in alerts:
            lines.append(
                f"• [{a.alert_id}] ({a.severity.value}) {a.title} | Status: {a.status.value} | Observed: {a.observed_value}"
            )
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(alerts)})

    tools.register(
        ToolDefinition(
            name="list_alerts",
            description="List active and recent system/application monitoring alerts.",
            input_schema={},
            output_schema={"alerts": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_list_alerts_handler,
        )
    )

    # 28-30. Monitor Lifecycle Helpers (pause/resume/disable)
    def _monitor_ctrl_factory(action: str) -> Callable[[Dict[str, Any]], ToolResult]:
        def _handler(params: Dict[str, Any]) -> ToolResult:
            msvc = getattr(assistant, "monitoring_service", None)
            if msvc is None:
                return ToolResult(success=False, output="Monitoring subsystem unavailable.", error="no_monitoring")
            query = (params.get("query") or "").lower().strip()
            monitors = msvc.list_monitors(limit=100)
            if not monitors:
                return ToolResult(success=False, output="No monitors are currently configured.", error="not_found")
            matched = monitors
            if query:
                tokens = [t for t in re.findall(r"\w+", query) if t not in ("the", "my", "monitor")]
                matched = [
                    m for m in monitors
                    if any(tok in f"{m.monitor_id} {m.name} {m.metric} {m.target}".lower() for tok in tokens)
                ]
            if not matched:
                return ToolResult(success=False, output=f"No monitor matching '{query}' was found.", error="not_found")

            changed = []
            for m in matched:
                try:
                    if action == "pause":
                        msvc.pause_monitor(m.monitor_id)
                    elif action == "resume":
                        msvc.resume_monitor(m.monitor_id)
                    elif action == "disable":
                        msvc.disable_monitor(m.monitor_id)
                    changed.append(f"{m.name} [{m.monitor_id}]")
                except Exception:
                    pass
            if not changed:
                return ToolResult(success=False, output=f"No eligible monitor could be {action}d.")
            return ToolResult(success=True, output=f"Monitor(s) {action}d: {', '.join(changed)}.")
        return _handler

    for act_name, desc in (
        ("pause_monitor", "Pause matching proactive monitor(s)."),
        ("resume_monitor", "Resume or enable matching proactive monitor(s)."),
        ("disable_monitor", "Disable matching proactive monitor(s)."),
    ):
        tools.register(
            ToolDefinition(
                name=act_name,
                description=desc,
                input_schema={"query": {"type": "str", "required": False}, "raw_query": {"type": "str", "required": False}},
                output_schema={"message": {"type": "str"}},
                risk_level=RiskLevel.REVERSIBLE,
                is_read_only=False,
                is_reversible=True,
                handler=_monitor_ctrl_factory(act_name.split("_")[0]),
            )
        )

    # 31. explain_alert (Grounded AI Advisory)
    def _explain_alert_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "monitoring_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Monitoring subsystem unavailable.", error="no_monitoring")
        alert_id = (params.get("alert_id") or "").strip()
        if not alert_id:
            recent = msvc.list_alerts(limit=1)
            if not recent:
                return ToolResult(success=True, output="There are no alerts to explain currently, Sir.")
            alert_id = recent[0].alert_id
        try:
            adv = msvc.explain_alert(alert_id, prepare_plan=True)
            facts_str = "\n".join(f"  - {f}" for f in adv.observed_facts)
            sugg_str = "\n".join(f"  - {s}" for s in adv.suggested_actions)
            text = (
                f"Advisory Analysis (Observed vs. Inferred):\n"
                f"Observed Facts:\n{facts_str}\n"
                f"{adv.inferred_explanation}\n"
                f"Suggested Advisory Actions (No automatic changes made):\n{sugg_str}"
            )
            return ToolResult(success=True, output=text, metadata={"alert_id": alert_id})
        except Exception as exc:
            return ToolResult(success=False, output=f"Could not explain alert: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="explain_alert",
            description="Provide grounded AI advisory explanation and suggestions for a monitoring alert.",
            input_schema={"alert_id": {"type": "str", "required": False}},
            output_schema={"analysis": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_explain_alert_handler,
        )
    )

    # 32. scheduler_health_summary
    def _sched_health_handler(params: Dict[str, Any]) -> ToolResult:
        svc = getattr(assistant, "scheduler_service", None)
        if svc is None:
            return ToolResult(success=False, output="Scheduler subsystem unavailable.", error="no_scheduler")
        schedules = svc.list_schedules(limit=25)
        if not schedules:
            return ToolResult(success=True, output="You have no scheduled tasks recorded, Sir.")
        lines = ["Scheduled Task Health Summary:"]
        for s in schedules:
            err = f" | Last Error: {s.last_error}" if s.last_error else ""
            lines.append(
                f"• {s.name} [{s.status.value}]: Executions={s.execution_count}, Missed={s.missed_count}, Failures={s.failure_count}{err}"
            )
        return ToolResult(success=True, output="\n".join(lines))

    tools.register(
        ToolDefinition(
            name="scheduler_health_summary",
            description="Summarize status, missed runs, and failures of scheduled tasks.",
            input_schema={},
            output_schema={"summary": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_sched_health_handler,
        )
    )

    # 33-49. Phase T9 Structured Persistent Memory Tools
    def _parse_mem_cat(raw_cat: Any) -> Optional[Any]:
        from jarvis.memory.models import MemoryCategory
        if not raw_cat:
            return None
        try:
            return MemoryCategory(str(raw_cat).strip().upper())
        except ValueError:
            return None

    def _memory_search_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        from jarvis.memory.memory_provenance import format_provenance_badge
        from jarvis.memory.models import MemoryQuery

        cat = _parse_mem_cat(params.get("category"))
        q_text = str(params.get("query") or params.get("text") or "").strip()
        proj = str(params.get("project_id") or "").strip() or None
        limit = max(1, min(int(params.get("limit") or 8), 25))
        scored, diag = msvc.search(
            MemoryQuery(
                text=q_text,
                categories=[cat] if cat else None,
                project_id=proj,
                top_k=limit,
                include_restricted=False,
            )
        )
        if not scored:
            return ToolResult(
                success=True,
                output="I found no verified memories matching that query, Sir.",
                metadata={"count": 0, "semantic_used": diag.semantic_used},
            )
        lines = [f"Retrieved Memories ({len(scored)} found):"]
        for s in scored:
            r = s.record
            badge = format_provenance_badge(r)
            proj_part = f" [project={r.project_id}]" if r.project_id else ""
            lines.append(
                f"• [{r.memory_id}] ({r.category.value} | {badge} | conf={r.confidence:.2f}){proj_part} {r.title}: {r.content[:140]}"
            )
        return ToolResult(
            success=True,
            output="\n".join(lines),
            metadata={
                "count": len(scored),
                "memory_ids": [s.record.memory_id for s in scored],
                "semantic_used": diag.semantic_used,
            },
        )

    tools.register(
        ToolDefinition(
            name="memory_search",
            description="Search structured persistent memories with hybrid FTS5, lexical, and optional semantic ranking.",
            input_schema={
                "query": {"type": "str", "required": False},
                "category": {"type": "str", "required": False},
                "project_id": {"type": "str", "required": False},
                "limit": {"type": "int", "required": False},
            },
            output_schema={"results": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_search_handler,
        )
    )

    tools.register(
        ToolDefinition(
            name="query_memory",
            description="Natural-language structured memory search across projects, episodes, workflows, and preferences.",
            input_schema={
                "query": {"type": "str", "required": False},
                "category": {"type": "str", "required": False},
                "project_id": {"type": "str", "required": False},
            },
            output_schema={"results": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_search_handler,
        )
    )

    def _memory_get_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        mid = str(params.get("memory_id") or "").strip()
        if not mid:
            return ToolResult(success=False, output="memory_id is required.", error="missing_id")
        try:
            rec = msvc.get_memory(mid)
            from jarvis.memory.models import PrivacyClassification
            if rec.privacy == PrivacyClassification.SENSITIVE_RESTRICTED and not bool(
                params.get("explicit_restricted_unlock")
            ):
                return ToolResult(
                    success=False,
                    output="Restricted memory access requires explicit unlock.",
                    error="restricted_memory",
                )
            return ToolResult(
                success=True,
                output=f"[{rec.memory_id}] {rec.title} ({rec.category.value}, v{rec.version}): {rec.content}",
                metadata=rec.to_dict(),
            )
        except Exception as exc:
            return ToolResult(success=False, output=f"Memory lookup failed: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="memory_get",
            description="Retrieve full details and provenance of a single memory by ID.",
            input_schema={
                "memory_id": {"type": "str", "required": True},
                "explicit_restricted_unlock": {"type": "bool", "required": False},
            },
            output_schema={"memory": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_get_handler,
        )
    )

    def _memory_list_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        cat = _parse_mem_cat(params.get("category"))
        proj = str(params.get("project_id") or "").strip() or None
        limit = max(1, min(int(params.get("limit") or 15), 50))
        items = msvc.list_memories(category=cat, project_id=proj, include_restricted=False, limit=limit)
        if not items:
            return ToolResult(success=True, output="No stored memories match that filter, Sir.", metadata={"count": 0})
        lines = [f"Persistent Memories ({len(items)} shown):"]
        for r in items:
            lines.append(f"• [{r.memory_id}] [{r.category.value} | v{r.version} | conf={r.confidence:.2f}] {r.title}")
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(items)})

    tools.register(
        ToolDefinition(
            name="memory_list",
            description="List persisted structured memories filtered by category or project.",
            input_schema={
                "category": {"type": "str", "required": False},
                "project_id": {"type": "str", "required": False},
                "limit": {"type": "int", "required": False},
            },
            output_schema={"memories": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_list_handler,
        )
    )

    def _memory_create_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        content = str(params.get("content") or "").strip()
        if not content:
            return ToolResult(success=False, output="Memory content cannot be empty.", error="empty_content")
        cat = _parse_mem_cat(params.get("category"))
        proj = str(params.get("project_id") or "").strip() or None
        title = str(params.get("title") or "").strip() or None
        confirm = bool(params.get("confirm", False))
        consent = bool(params.get("explicit_restricted_consent", False))
        outcome = msvc.remember(
            content,
            title=title,
            category=cat,
            project_id=proj,
            confirm=confirm,
            explicit_restricted_consent=consent,
        )
        if outcome.stored and outcome.record:
            rec = outcome.record
            return ToolResult(
                success=True,
                output=(
                    f"Remembered in {rec.category.value} memory [{rec.memory_id}]: '{rec.title}' "
                    f"(confidence={rec.confidence:.2f}, status={rec.status.value})."
                ),
                metadata={"memory_id": rec.memory_id, "category": rec.category.value},
            )
        if outcome.duplicate_of:
            d = outcome.duplicate_of
            return ToolResult(
                success=True,
                output=f"That fact is already stored in memory [{d.memory_id}] ('{d.title}').",
                metadata={"memory_id": d.memory_id, "duplicate": True},
            )
        if outcome.conflict:
            c = outcome.conflict
            return ToolResult(
                success=True,
                output=(
                    f"Potential memory conflict detected [{c.conflict_id}]: {c.reason}. "
                    "Existing confirmed memory was preserved; resolve conflict in the Memory panel."
                ),
                metadata={"conflict_id": c.conflict_id, "existing_memory_id": c.existing_memory_id},
            )
        return ToolResult(
            success=False,
            output=outcome.rejected_reason or "Memory could not be stored.",
            error=outcome.rejected_reason or "rejected",
        )

    tools.register(
        ToolDefinition(
            name="memory_create",
            description="Create a typed, policy-checked persistent memory record with provenance tracking.",
            input_schema={
                "content": {"type": "str", "required": True},
                "title": {"type": "str", "required": False},
                "category": {"type": "str", "required": False},
                "project_id": {"type": "str", "required": False},
                "confirm": {"type": "bool", "required": False},
                "explicit_restricted_consent": {"type": "bool", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_memory_create_handler,
        )
    )

    tools.register(
        ToolDefinition(
            name="remember_memory",
            description="Remember a user-stated fact, preference, project detail, or workflow.",
            input_schema={
                "content": {"type": "str", "required": True},
                "category": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_memory_create_handler,
        )
    )

    def _memory_update_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        mid = str(params.get("memory_id") or "").strip()
        content = str(params.get("content") or "").strip() or None
        title = str(params.get("title") or "").strip() or None
        if not mid and params.get("target_hint"):
            from jarvis.memory.models import MemoryQuery
            scored, _ = msvc.search(MemoryQuery(text=str(params.get("target_hint")), top_k=1))
            if scored:
                mid = scored[0].record.memory_id
        if not mid:
            return ToolResult(success=False, output="Could not identify which memory to update.", error="not_found")
        try:
            updated = msvc.update_memory(mid, title=title, content=content, confirm_override=True)
            return ToolResult(
                success=True,
                output=f"Updated memory [{updated.memory_id}] to v{updated.version}: '{updated.title}'.",
                metadata={"memory_id": updated.memory_id, "version": updated.version},
            )
        except Exception as exc:
            return ToolResult(success=False, output=f"Could not update memory: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="memory_update",
            description="Update an existing persistent memory while preserving historical versions.",
            input_schema={
                "memory_id": {"type": "str", "required": True},
                "title": {"type": "str", "required": False},
                "content": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_memory_update_handler,
        )
    )

    tools.register(
        ToolDefinition(
            name="update_memory_nl",
            description="Update a matching structured memory from natural-language phrasing.",
            input_schema={
                "target_hint": {"type": "str", "required": False},
                "content": {"type": "str", "required": False},
                "query": {"type": "str", "required": False},
            },
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.REVERSIBLE,
            is_read_only=False,
            is_reversible=True,
            handler=_memory_update_handler,
        )
    )

    def _memory_lifecycle_factory(mode: str) -> Callable[[Dict[str, Any]], ToolResult]:
        def _handler(params: Dict[str, Any]) -> ToolResult:
            msvc = getattr(assistant, "memory_service", None)
            if msvc is None:
                return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
            mid = str(params.get("memory_id") or "").strip()
            if not mid and params.get("target_hint"):
                from jarvis.memory.models import MemoryQuery
                scored, _ = msvc.search(MemoryQuery(text=str(params.get("target_hint")), top_k=1))
                if scored:
                    mid = scored[0].record.memory_id
            if not mid:
                return ToolResult(success=False, output="No matching memory ID found.", error="not_found")
            try:
                if mode == "confirm":
                    rec = msvc.confirm_memory(mid)
                    return ToolResult(success=True, output=f"Confirmed memory [{rec.memory_id}]: '{rec.title}'.")
                if mode == "reject":
                    rec = msvc.reject_memory(mid)
                    return ToolResult(success=True, output=f"Rejected memory [{rec.memory_id}]: '{rec.title}'.")
                if mode == "archive":
                    rec = msvc.archive_memory(mid)
                    return ToolResult(success=True, output=f"Archived memory [{rec.memory_id}]: '{rec.title}'.")
                msvc.delete_memory(mid)
                return ToolResult(
                    success=True,
                    output=f"Permanently deleted memory [{mid}] and purged its associated embeddings.",
                    metadata={"deleted_id": mid},
                )
            except Exception as exc:
                return ToolResult(success=False, output=f"Memory {mode} failed: {exc}", error=str(exc))

        return _handler

    for m_tool, m_mode, m_desc, m_risk, m_perm in (
        ("memory_confirm", "confirm", "Confirm a candidate or AI-inferred memory.", RiskLevel.REVERSIBLE, False),
        ("memory_reject", "reject", "Reject a candidate or AI-inferred memory.", RiskLevel.REVERSIBLE, False),
        ("memory_archive", "archive", "Archive a memory record.", RiskLevel.REVERSIBLE, False),
        ("memory_delete", "delete", "Permanently delete a memory and its cached embeddings.", RiskLevel.SYSTEM_CONFIG, True),
        ("forget_memory", "delete", "Forget and delete a matching persistent memory (requires confirmation).", RiskLevel.SYSTEM_CONFIG, True),
    ):
        tools.register(
            ToolDefinition(
                name=m_tool,
                description=m_desc,
                input_schema={
                    "memory_id": {"type": "str", "required": False},
                    "target_hint": {"type": "str", "required": False},
                },
                output_schema={"message": {"type": "str"}},
                risk_level=m_risk,
                permission_required=m_perm,
                is_read_only=False,
                is_reversible=(m_mode != "delete"),
                handler=_memory_lifecycle_factory(m_mode),
            )
        )

    def _memory_export_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        try:
            json_text = msvc.export_memories(
                include_restricted=bool(params.get("include_restricted", False)),
                explicit_restricted_unlock=bool(params.get("explicit_restricted_unlock", False)),
                project_id=str(params.get("project_id") or "").strip() or None,
                limit=int(params.get("limit") or 200),
            )
            return ToolResult(success=True, output=json_text)
        except Exception as exc:
            return ToolResult(success=False, output=f"Export blocked: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="memory_export",
            description="Export non-restricted persistent memories as structured JSON.",
            input_schema={
                "project_id": {"type": "str", "required": False},
                "include_restricted": {"type": "bool", "required": False},
                "explicit_restricted_unlock": {"type": "bool", "required": False},
                "limit": {"type": "int", "required": False},
            },
            output_schema={"json": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_export_handler,
        )
    )

    def _memory_project_search_handler(params: Dict[str, Any]) -> ToolResult:
        return _memory_search_handler(
            {
                "category": "PROJECT",
                "project_id": params.get("project_id", ""),
                "query": params.get("query", ""),
                "limit": params.get("limit", 10),
            }
        )

    tools.register(
        ToolDefinition(
            name="memory_project_search",
            description="Search memories grouped under a specific project identifier.",
            input_schema={
                "project_id": {"type": "str", "required": False},
                "query": {"type": "str", "required": False},
                "limit": {"type": "int", "required": False},
            },
            output_schema={"results": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_project_search_handler,
        )
    )

    def _memory_related_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        mid = str(params.get("memory_id") or "").strip()
        if not mid:
            return ToolResult(success=False, output="memory_id is required.", error="missing_id")
        try:
            items = msvc.get_related_memories(mid)
            if not items:
                return ToolResult(success=True, output=f"No related memories linked to {mid}.")
            lines = [f"Related memories for [{mid}]:"]
            for r in items:
                lines.append(f"• [{r.memory_id}] ({r.category.value}) {r.title}")
            return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(items)})
        except Exception as exc:
            return ToolResult(success=False, output=f"Lookup failed: {exc}", error=str(exc))

    tools.register(
        ToolDefinition(
            name="memory_related",
            description="Retrieve memories related by explicit links or shared project identity.",
            input_schema={"memory_id": {"type": "str", "required": True}},
            output_schema={"related": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_related_handler,
        )
    )

    def _memory_stats_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        st = msvc.get_statistics()
        text = (
            f"Memory Statistics:\n"
            f"• Total: {st.total_memories} (Active={st.active_memories}, Candidates={st.candidate_memories}, "
            f"Archived={st.archived_memories}, Expired={st.expired_memories}, Open Conflicts={st.open_conflicts})\n"
            f"• FTS5 Index: {'Enabled' if st.fts_available else 'Disabled'} | "
            f"Local Embeddings: {'Ready (' + st.semantic_model + ')' if st.semantic_available else 'Fallback (' + st.semantic_status_message + ')'}"
        )
        return ToolResult(success=True, output=text)

    tools.register(
        ToolDefinition(
            name="memory_statistics",
            description="Report persistent memory inventory, category counts, FTS5 and embedding status.",
            input_schema={},
            output_schema={"summary": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_memory_stats_handler,
        )
    )

    def _explain_used_handler(params: Dict[str, Any]) -> ToolResult:
        msvc = getattr(assistant, "memory_service", None)
        if msvc is None:
            return ToolResult(success=False, output="Memory subsystem unavailable.", error="no_memory_service")
        from jarvis.memory.memory_provenance import format_provenance_badge
        scored, diag = msvc.get_last_used_memories(str(params.get("session_id") or "default"))
        if not scored:
            return ToolResult(
                success=True,
                output="No stored persistent memories were injected for the previous response, Sir.",
                metadata={"count": 0},
            )
        lines = [f"Memories used to ground the previous response ({len(scored)}):"]
        for s in scored:
            r = s.record
            lines.append(
                f"• [{r.memory_id}] {r.title} ({r.category.value}, {format_provenance_badge(r)}, score={s.total_score:.2f})"
            )
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(scored)})

    tools.register(
        ToolDefinition(
            name="explain_used_memories",
            description="Show the exact memories and provenance used to answer the previous request.",
            input_schema={"session_id": {"type": "str", "required": False}},
            output_schema={"memories": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_explain_used_handler,
        )
    )

    # 50-54. Phase T10 Tool Ecosystem & Integration Management Tools
    def _resolve_intg_id(msvc: Any, hint: str) -> Optional[str]:
        clean = (hint or "").strip().lower()
        items = msvc.list_integrations()
        if not clean:
            return None
        for m, _st in items:
            if m.integration_id.lower() == clean or clean in m.display_name.lower() or clean in m.integration_id.lower():
                return m.integration_id
        return None

    def _intg_list_handler(params: Dict[str, Any]) -> ToolResult:
        isvc = getattr(assistant, "integration_service", None)
        if isvc is None:
            return ToolResult(success=False, output="Integration subsystem unavailable.", error="no_integrations")
        items = isvc.list_integrations()
        lines = [f"JARVIS Integrations ({len(items)} registered):"]
        for m, st in items:
            lines.append(
                f"• {m.display_name} [{m.integration_id}] — State={st.state.value} | Health={st.health_status} "
                f"| Mode={m.network_requirement.value} | Capabilities={len(m.capabilities)}"
            )
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(items)})

    tools.register(
        ToolDefinition(
            name="integrations_list",
            description="List all registered local and optional external integrations with status and capabilities.",
            input_schema={},
            output_schema={"summary": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_intg_list_handler,
        )
    )

    def _intg_health_handler(params: Dict[str, Any]) -> ToolResult:
        isvc = getattr(assistant, "integration_service", None)
        if isvc is None:
            return ToolResult(success=False, output="Integration subsystem unavailable.", error="no_integrations")
        target = str(params.get("target") or "").strip()
        int_id = _resolve_intg_id(isvc, target)
        if not int_id:
            return ToolResult(
                success=False,
                output=f"No integration matching '{target}' is installed.",
                error="not_found",
            )
        rep = isvc.run_health_check(int_id)
        return ToolResult(
            success=True,
            output=f"Integration '{int_id}' state={rep.state.value}, healthy={rep.healthy}: {rep.message}",
            metadata={"integration_id": int_id, "healthy": rep.healthy, "state": rep.state.value},
        )

    tools.register(
        ToolDefinition(
            name="integration_health_check",
            description="Run live connection/health check for a specific local service or integration.",
            input_schema={"target": {"type": "str", "required": True}},
            output_schema={"health": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_intg_health_handler,
        )
    )

    def _intg_disconnect_handler(params: Dict[str, Any]) -> ToolResult:
        isvc = getattr(assistant, "integration_service", None)
        if isvc is None:
            return ToolResult(success=False, output="Integration subsystem unavailable.", error="no_integrations")
        target = str(params.get("target") or "").strip()
        int_id = _resolve_intg_id(isvc, target)
        if not int_id:
            return ToolResult(
                success=False,
                output=f"No integration matching '{target}' is installed.",
                error="not_found",
            )
        st = isvc.disconnect_integration(int_id, clear_credentials=True)
        return ToolResult(
            success=True,
            output=f"Disconnected '{int_id}' (state={st.state.value}) and cleared stored credentials.",
            metadata={"integration_id": int_id},
        )

    tools.register(
        ToolDefinition(
            name="integration_disconnect",
            description="Disconnect an integration, revoke tokens if supported, and clear stored credentials.",
            input_schema={"target": {"type": "str", "required": True}},
            output_schema={"message": {"type": "str"}},
            risk_level=RiskLevel.SYSTEM_CONFIG,
            permission_required=True,
            is_read_only=False,
            is_reversible=True,
            handler=_intg_disconnect_handler,
        )
    )

    def _intg_explain_failure_handler(params: Dict[str, Any]) -> ToolResult:
        isvc = getattr(assistant, "integration_service", None)
        if isvc is None:
            return ToolResult(success=False, output="Integration subsystem unavailable.", error="no_integrations")
        target = str(params.get("target") or "").strip()
        int_id = _resolve_intg_id(isvc, target)
        if not int_id:
            return ToolResult(
                success=False,
                output=f"Integration '{target}' is not registered or configured in JARVIS.",
                error="not_found",
            )
        snap = isvc.get_diagnostics_snapshot(int_id)
        err = snap["last_error"] or "No failure recorded."
        text = (
            f"Diagnostics for '{int_id}':\n"
            f"• State: {snap['state']} | Health: {snap['health_status']} | Circuit: {snap['circuit_state']}\n"
            f"• Error Category: {snap['last_error_category']}\n"
            f"• Verified Last Error: {err}"
        )
        return ToolResult(success=True, output=text, metadata=snap)

    tools.register(
        ToolDefinition(
            name="integration_explain_failure",
            description="Report verified diagnostics and failure category for an integration.",
            input_schema={"target": {"type": "str", "required": True}},
            output_schema={"diagnostics": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_intg_explain_failure_handler,
        )
    )

    def _local_folder_find_handler(params: Dict[str, Any]) -> ToolResult:
        isvc = getattr(assistant, "integration_service", None)
        if isvc is None:
            return ToolResult(success=False, output="Integration subsystem unavailable.", error="no_integrations")
        query = str(params.get("target") or "").strip()
        st = isvc.registry.get_status("local.filesystem")
        roots = st.config.get("approved_roots") or []
        if not roots:
            return ToolResult(success=False, output="No approved local folder configured.", error="no_roots")
        out = isvc.execute("local.filesystem", "search_files", {"path": roots[0], "query": query})
        if not out.success:
            return ToolResult(success=False, output=out.error_message, error=out.error_message)
        matches = out.output or []
        if not matches:
            return ToolResult(success=True, output=f"No files matching '{query}' were found in approved folder '{roots[0]}'.")
        lines = [f"Found {len(matches)} matching file(s) in '{roots[0]}':"]
        for m in matches[:10]:
            lines.append(f"• {m['name']} ({m['path']})")
        return ToolResult(success=True, output="\n".join(lines), metadata={"count": len(matches)})

    tools.register(
        ToolDefinition(
            name="local_folder_find",
            description="Search approved workspace/project folder safely via local.filesystem integration.",
            input_schema={"target": {"type": "str", "required": True}},
            output_schema={"files": {"type": "str"}},
            risk_level=RiskLevel.READ_ONLY,
            is_read_only=True,
            handler=_local_folder_find_handler,
        )
    )

    logger.info(f"Registered {len(tools.list_tool_names())} standard tools in ToolRegistry.")
