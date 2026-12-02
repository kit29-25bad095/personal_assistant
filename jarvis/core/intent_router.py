"""Multilingual Intent Router mapping cross-lingual queries to canonical actions."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from jarvis.core.command_registry import CommandRegistry

logger = logging.getLogger("jarvis.core.intent_router")


@dataclass
class RoutedIntent:
    """Canonical intent resolved from natural language."""

    name: str
    confidence: float
    parameters: Dict[str, Any] = field(default_factory=dict)
    matched_phrase: str = ""
    is_sensitive: bool = False
    requires_confirmation: bool = False


class IntentRouter:
    """Routes multilingual natural language queries to canonical internal actions."""

    # Multilingual matching patterns
    PATTERNS = [
        # 1. Open Notepad (English, Tamil, German, Hindi, Japanese, French, Spanish)
        (
            re.compile(
                r"\b(?:open|launch|start|öffne|ouvre|abre|খোলো|खोलो|திற|துவக்கு)\s+notepad\b|"
                r"notepad\s+(?:open\s+pannu|खोलो|திற)|"
                r"நோட்பேடை?\s*திற|"
                r"नोटपैड\s*खोलो|"
                r"メモ帳\s*(?:を)?開いて",
                re.IGNORECASE,
            ),
            "open_notepad",
            {},
        ),
        # 2. Open Calculator
        (
            re.compile(
                r"\b(?:open|launch|start|öffne|ouvre|abre)\s+(?:calc|calculator|rechner|calculatrice|calculadora)\b|"
                r"calculator\s+(?:open\s+pannu|खोलो|திற)|"
                r"கால்குலேட்டரை?\s*திற|"
                r"कैलकुलेटर\s*खोलो|"
                r"電卓\s*(?:を)?開いて",
                re.IGNORECASE,
            ),
            "open_calculator",
            {},
        ),
        # 3. Time Query
        (
            re.compile(
                r"\b(?:what\s+time|current\s+time|tell\s+time|wie\s+spät|quelle\s+heure|qué\s+hora)\b|"
                r"நேரம்\s*(?:என்ன|சொல்லு)|"
                r"समय\s*(?:क्या\s*है|बताओ)|"
                r"今何時",
                re.IGNORECASE,
            ),
            "tell_time",
            {},
        ),
        # 4. Date Query
        (
            re.compile(
                r"\b(?:what\s+date|today'?s\s+date|welches\s+datum|quelle\s+date|qué\s+fecha)\b|"
                r"தேதி\s*(?:என்ன|சொல்லு)|"
                r"तारीख\s*(?:क्या\s*है|बताओ)|"
                r"今日の日付",
                re.IGNORECASE,
            ),
            "tell_date",
            {},
        ),
        # 5. Stop Speaking
        (
            re.compile(
                r"\b(?:stop\s+speaking|shut\s+up|silence|be\s+quiet|halt\s+den\s+mund|tais-toi|silencio)\b|"
                r"பேசுவதை\s*நிறுத்து|"
                r"बोलना\s*बंद\s*करो|"
                r"静かに",
                re.IGNORECASE,
            ),
            "stop_speaking",
            {},
        ),
        # 6. System Status / Vitals
        (
            re.compile(
                r"\b(?:system\s+status|vitals|health\s+check|systemstatus|état\s+du\s+système)\b|"
                r"நிலை\s*அறிக்கை|"
                r"सिस्टम\s*स्थिति",
                re.IGNORECASE,
            ),
            "system_status",
            {},
        ),
        # 7. Sensitive Action: Shutdown
        (
            re.compile(
                r"\b(?:shutdown\s+system|shut\s+down|turn\s+off\s+pc|herunterfahren|éteindre)\b|"
                r"கம்ப்யூட்டரை\s*நிறுத்து|"
                r"சிஸ்டத்தை\s*நிறுத்து|"
                r"सिस्टम\s*बंद\s*करो",
                re.IGNORECASE,
            ),
            "system_shutdown",
            {},
        ),
        # 8. Sensitive Action: Restart
        (
            re.compile(
                r"\b(?:restart\s+system|reboot\s+pc|neustarten|redémarrer)\b|"
                r"மீண்டும்\s*துவக்கு|"
                r"सिस्टम\s*रीस्टार्ट\s*करो",
                re.IGNORECASE,
            ),
            "system_restart",
            {},
        ),
        # 9. Sensitive Action: Clear Memory
        (
            re.compile(
                r"\b(?:clear\s+memory|wipe\s+conversation|delete\s+history)\b|"
                r"நினைவகத்தை\s*அழி|"
                r"मेमोरी\s*साफ़\s*करो",
                re.IGNORECASE,
            ),
            "clear_memory",
            {},
        ),
        # 10. Help
        (
            re.compile(r"\b(?:help|hilfe|aide|ayuda|உதவி|मदद|ヘルプ)\b", re.IGNORECASE),
            "show_help",
            {},
        ),
        # 11. Clean System Cache
        (
            re.compile(
                r"\b(?:clean\s+cache|purge\s+cache|clean\s+system|clear\s+temp|system\s+clean)\b|"
                r"கேச்\s*அழி|"
                r"கணினியை\s*சுத்தம்\s*செய்|"
                r"कैश\s*साफ़\s*करो",
                re.IGNORECASE,
            ),
            "clean_system_cache",
            {},
        ),
        # 12. Developer / Coding Assistant
        (
            re.compile(
                r"\b(?:start\s+developer|launch\s+aider|open\s+developer|start\s+coding|coding\s+agent)\b|"
                r"டெவலப்பர்\s*திற|"
                r"கோடிங்\s*செய்",
                re.IGNORECASE,
            ),
            "start_developer_agent",
            {},
        ),
    ]

    def route(self, text: str) -> Optional[RoutedIntent]:
        """Classify user text into a canonical intent if matched."""
        if not text or not text.strip():
            return None

        clean = text.strip()

        # Check Save Note: "take a note: ...", "save note: ...", "குறிப்பு எடு: ..."
        note_match = re.match(
            r"^(?:take\s+a\s+note|save\s+note|note\s+this\s+down|note|குறிப்பு\s*எடு|नोट\s*लिखो)[:\s]+(.*)$",
            clean,
            re.IGNORECASE,
        )
        if note_match:
            content = note_match.group(1).strip()
            if content:
                return RoutedIntent(
                    name="save_note",
                    confidence=0.95,
                    parameters={"content": content},
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )

        # Check Phase T9 Structured Memory Intents (before schedule/fallback routes)
        from jarvis.memory.nl_memory import parse_memory_command
        mem_cmd = parse_memory_command(clean)
        if mem_cmd is not None:
            if mem_cmd.intent == "remember_memory":
                return RoutedIntent(
                    name="remember_memory",
                    confidence=0.96,
                    parameters={
                        "content": mem_cmd.content,
                        "category": mem_cmd.category.value if mem_cmd.category else "",
                    },
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )
            elif mem_cmd.intent == "query_memory":
                return RoutedIntent(
                    name="query_memory",
                    confidence=0.95,
                    parameters={
                        "query": mem_cmd.query,
                        "category": mem_cmd.category.value if mem_cmd.category else "",
                        "project_id": mem_cmd.project_id,
                    },
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )
            elif mem_cmd.intent == "update_memory":
                return RoutedIntent(
                    name="update_memory_nl",
                    confidence=0.94,
                    parameters={
                        "target_hint": mem_cmd.target_hint,
                        "content": mem_cmd.content,
                        "query": mem_cmd.query,
                    },
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )
            elif mem_cmd.intent == "forget_memory":
                return RoutedIntent(
                    name="forget_memory",
                    confidence=0.95,
                    parameters={
                        "target_hint": mem_cmd.target_hint,
                        "query": mem_cmd.query,
                    },
                    matched_phrase=clean,
                    is_sensitive=True,
                    requires_confirmation=True,
                )
            elif mem_cmd.intent == "explain_used_memories":
                return RoutedIntent(
                    name="explain_used_memories",
                    confidence=0.96,
                    parameters={},
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )

        # Check Phase T10 Integration Ecosystem Intents
        from jarvis.integrations.nl_integrations import parse_integration_command
        int_cmd = parse_integration_command(clean)
        if int_cmd is not None:
            is_disc = int_cmd.intent == "integration_disconnect"
            return RoutedIntent(
                name=int_cmd.intent,
                confidence=0.95,
                parameters={"target": int_cmd.target} if int_cmd.target else {},
                matched_phrase=clean,
                is_sensitive=is_disc,
                requires_confirmation=is_disc,
            )

        # Check Monitoring Alerts Queries: "what alerts do i have", "show recent system alerts", "list alerts"
        if re.search(
            r"\b(?:what\s+alerts\s+do\s+i\s+have|show\s+(?:recent\s+)?(?:system\s+)?alerts|list\s+alerts|my\s+alerts)\b",
            clean,
            re.IGNORECASE,
        ):
            return RoutedIntent(
                name="list_alerts",
                confidence=0.96,
                parameters={},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Explain Alert: "explain this alert", "explain alert alt_..."
        exp_match = re.search(r"\bexplain\s+(?:this\s+)?alert(?:\s+(alt_[a-zA-Z0-9]+))?\b", clean, re.IGNORECASE)
        if exp_match:
            return RoutedIntent(
                name="explain_alert",
                confidence=0.95,
                parameters={"alert_id": exp_match.group(1) or ""},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Scheduler Health Summary: "what happened to my scheduled tasks"
        if re.search(r"\bwhat\s+happened\s+to\s+my\s+scheduled\s+tasks\b", clean, re.IGNORECASE):
            return RoutedIntent(
                name="scheduler_health_summary",
                confidence=0.95,
                parameters={},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Pause/Resume/Disable Monitor: "pause the memory monitor", "resume monitoring", "disable my battery monitor"
        mon_ctrl_match = re.match(
            r"^(pause|resume|enable|disable)\s+(?:the\s+|my\s+)?(?:(.+?)\s+)?(?:monitor|monitoring)\s*$",
            clean,
            re.IGNORECASE,
        )
        if mon_ctrl_match:
            verb = mon_ctrl_match.group(1).lower()
            target_desc = (mon_ctrl_match.group(2) or "").strip()
            action_name = {
                "pause": "pause_monitor",
                "resume": "resume_monitor",
                "enable": "resume_monitor",
                "disable": "disable_monitor",
            }[verb]
            return RoutedIntent(
                name=action_name,
                confidence=0.95,
                parameters={"query": target_desc, "raw_query": clean},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Create Monitor: "monitor my CPU usage", "alert me if my disk space becomes low", "tell me if this app stops responding"
        if (
            re.search(
                r"^(?:please\s+)?(?:monitor|watch)\b|"
                r"\balert\s+me\s+(?:if|when)\b|"
                r"\btell\s+me\s+if\s+.+?\s+(?:stops\s+responding|freezes|crashes|exits)\b",
                clean,
                re.IGNORECASE,
            )
        ):
            return RoutedIntent(
                name="create_monitor",
                confidence=0.95,
                parameters={"raw_query": clean},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check List Scheduled Tasks: "show my scheduled tasks", "list schedules", "my scheduled tasks"
        if re.search(
            r"\b(?:show|list|view|get)\s+(?:my\s+)?(?:scheduled\s+tasks|schedules|scheduled\s+jobs)\b|"
            r"^my\s+scheduled\s+tasks\b",
            clean,
            re.IGNORECASE,
        ):
            return RoutedIntent(
                name="list_schedules",
                confidence=0.96,
                parameters={},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Pause/Resume/Disable/Cancel Schedule: "pause my daily reminder", "disable my morning task", "cancel my weekly task"
        sched_ctrl_match = re.match(
            r"^(pause|resume|enable|disable|cancel|delete)\s+(?:my\s+)?(.+?(?:schedule|task|reminder))\s*$",
            clean,
            re.IGNORECASE,
        )
        if sched_ctrl_match and not re.search(r"\breminder\s+(?:#\s*)?\d+\b", clean, re.IGNORECASE):
            verb = sched_ctrl_match.group(1).lower()
            target_desc = sched_ctrl_match.group(2).strip()
            action_name = {
                "pause": "pause_schedule",
                "resume": "resume_schedule",
                "enable": "resume_schedule",
                "disable": "disable_schedule",
                "cancel": "cancel_schedule",
                "delete": "cancel_schedule",
            }[verb]
            return RoutedIntent(
                name=action_name,
                confidence=0.94,
                parameters={"query": target_desc, "raw_query": clean},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Recurring or Explicit Scheduled Task:
        # e.g. "Every weekday at 8 AM, remind me...", "Open my notes every Sunday at 6 PM", "Schedule this task for next Friday"
        if (
            re.search(
                r"\bevery\s+(?:day|daily|weekday|weekdays|weekend|weekends|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
                r"தினமும்|रोज़|"
                r"^(?:please\s+)?schedule\b",
                clean,
                re.IGNORECASE,
            )
        ):
            return RoutedIntent(
                name="create_schedule",
                confidence=0.95,
                parameters={"raw_query": clean},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Retrieve Notes: "show notes", "list notes", "my notes", "குறிப்புகளை காட்டு"
        if re.search(r"\b(?:show\s+notes|list\s+notes|my\s+notes|meine\s+notizen)\b|குறிப்புகளை\s*காட்டு|नोट्स\s*दिखाओ", clean, re.IGNORECASE):
            return RoutedIntent(
                name="retrieve_notes",
                confidence=0.95,
                parameters={},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Cancel Reminder: "cancel reminder 12", "delete reminder #5"
        cancel_match = re.search(
            r"\b(?:cancel|delete|remove|dismiss)\s+reminder\s+(?:#\s*)?(\d+)\b|"
            r"நினைவூட்டல்\s+(?:#\s*)?(\d+)\s*(?:ரத்து\s*செய்|அழி)|"
            r"रिमाइंडर\s+(\d+)\s*रद्द\s*करो",
            clean,
            re.IGNORECASE,
        )
        if cancel_match:
            rid_str = next(g for g in cancel_match.groups() if g is not None)
            return RoutedIntent(
                name="cancel_reminder",
                confidence=0.95,
                parameters={"reminder_id": int(rid_str)},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Create Reminder: "remind me to call John in 15 minutes", "remind me tomorrow at 9 AM to attend meeting"
        remind_match = re.match(
            r"^(?:remind\s+me(?:\s+to)?|set\s+a\s+reminder(?:\s+for|\s+to)?|reminder|நினைவூட்டு|याद\s*दिलाओ)[:\s]+(.*)$",
            clean,
            re.IGNORECASE,
        )
        if remind_match:
            remind_body = remind_match.group(1).strip()
            if remind_body:
                return RoutedIntent(
                    name="create_reminder",
                    confidence=0.95,
                    parameters={"raw_query": clean, "body": remind_body},
                    matched_phrase=clean,
                    is_sensitive=False,
                    requires_confirmation=False,
                )

        # Check List Reminders: "show reminders", "list reminders", "my reminders", "what reminders do i have"
        if re.search(r"\b(?:show\s+reminders|list\s+reminders|my\s+reminders|pending\s+reminders|what\s+reminders\s+do\s+i\s+have)\b|நினைவூட்டல்களை\s*காட்டு|रिमाइंडर\s*दिखाओ", clean, re.IGNORECASE):
            return RoutedIntent(
                name="list_reminders",
                confidence=0.95,
                parameters={},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Open Website: "open website https://...", "open google.com", "browse to ..."
        url_match = re.search(r"\b(?:open\s+(?:website|url|site)|browse\s+to)\s+([a-zA-Z0-9\.\-:/]+)", clean, re.IGNORECASE)
        if url_match:
            target_url = url_match.group(1).strip()
            return RoutedIntent(
                name="open_website",
                confidence=0.90,
                parameters={"url": target_url},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Translation Request: "translate X to German", "translate hello to Japanese"
        trans_match = re.search(
            r"\btranslate\s+[\"']?(.+?)[\"']?\s+to\s+([a-zA-Z]+)\b",
            clean,
            re.IGNORECASE,
        )
        if trans_match:
            phrase = trans_match.group(1).strip()
            target_lang_name = trans_match.group(2).strip().lower()
            return RoutedIntent(
                name="translate_text",
                confidence=0.92,
                parameters={"text": phrase, "target_language": target_lang_name},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Check Coding / Developer task: "code a python function...", "write code for..."
        code_match = re.match(r"^(?:code|write\s+code\s+for|dev\s+task)[:\s]+(.*)$", clean, re.IGNORECASE)
        if code_match:
            task = code_match.group(1).strip()
            return RoutedIntent(
                name="start_developer_agent",
                confidence=0.92,
                parameters={"task": task},
                matched_phrase=clean,
                is_sensitive=False,
                requires_confirmation=False,
            )

        # Disambiguate interrogative questions from imperative commands
        is_question = bool(
            re.match(
                r"^(?:how\s+(?:to|do\s+i|can\s+i)|why\s+(?:does|is|should)|what\s+is\s+the\s+purpose\s+of|explain\s+how)\b",
                clean,
                re.IGNORECASE,
            )
        )
        if is_question:
            return None

        # Match regex tables
        for pattern, intent_name, base_params in self.PATTERNS:
            if pattern.search(clean):
                defin = CommandRegistry.get(intent_name)
                req_conf = defin.requires_confirmation if defin else False
                return RoutedIntent(
                    name=intent_name,
                    confidence=0.92,
                    parameters=dict(base_params),
                    matched_phrase=clean,
                    is_sensitive=req_conf,
                    requires_confirmation=req_conf,
                )

        return None
