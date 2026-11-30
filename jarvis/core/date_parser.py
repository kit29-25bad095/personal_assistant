"""Natural language date and time parsing for JARVIS reminders.

Supports relative intervals, clock times, calendar offsets, local timezone conversion,
and handles ambiguous or past times with clear explanations.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Optional


@dataclass
class ReminderParseResult:
    """Outcome of parsing a reminder natural language expression."""

    is_valid: bool
    target_datetime_utc: Optional[datetime] = None
    local_display_time: str = ""
    clean_message: str = ""
    error_message: Optional[str] = None
    is_ambiguous: bool = False
    clarification_prompt: Optional[str] = None


def get_local_timezone() -> timezone:
    """Return the system local timezone."""
    local_tz = datetime.now().astimezone().tzinfo
    return local_tz if isinstance(local_tz, timezone) else timezone.utc


def parse_reminder_expression(
    text: str,
    reference_dt: Optional[datetime] = None,
) -> ReminderParseResult:
    """Parse user reminder query into structured target UTC timestamp and clean task description.

    Handles:
    - Relative intervals: 'in 15 minutes', 'in 2 hours', 'in 30 secs', 'in 1 day'
    - Specific times today: 'at 5 PM', 'at 17:30', 'at 9:00 am'
    - Specific times tomorrow: 'tomorrow at 9 AM', 'tomorrow at 18:00'
    - Next day generic: 'tomorrow' (defaults to 09:00 AM)
    - Ambiguous requests: 'remind me to call John' (missing time)
    - Past requests: 'at 10 AM' when current time is 4 PM
    """
    clean = text.strip()
    if not clean:
        return ReminderParseResult(
            is_valid=False,
            error_message="Reminder text is empty.",
            is_ambiguous=True,
            clarification_prompt="What would you like to be reminded about, and when?",
        )

    # Establish baseline local reference datetime
    local_tz = get_local_timezone()
    now_local = reference_dt.astimezone(local_tz) if reference_dt else datetime.now(local_tz)

    # 1. Check relative interval: "in X minutes/hours/seconds/days"
    rel_match = re.search(
        r"\bin\s+(\d+)\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?|days?)\b",
        clean,
        re.IGNORECASE,
    )
    if rel_match:
        qty = int(rel_match.group(1))
        unit = rel_match.group(2).lower()
        if "sec" in unit:
            delta = timedelta(seconds=qty)
        elif "hour" in unit or "hr" in unit:
            delta = timedelta(hours=qty)
        elif "day" in unit:
            delta = timedelta(days=qty)
        else:
            delta = timedelta(minutes=qty)

        target_local = now_local + delta
        target_utc = target_local.astimezone(timezone.utc)
        task_msg = re.sub(rel_match.re, "", clean, count=1).strip()
        task_msg = _sanitize_task_message(task_msg)

        if not task_msg:
            return ReminderParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What should I remind you about?",
            )

        return ReminderParseResult(
            is_valid=True,
            target_datetime_utc=target_utc,
            local_display_time=target_local.strftime("%I:%M %p").lstrip("0"),
            clean_message=task_msg,
        )

    # 2. Check "tomorrow at <time>" or standalone "tomorrow"
    tmw_time_match = re.search(
        r"\btomorrow\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        clean,
        re.IGNORECASE,
    )
    if tmw_time_match:
        hour = int(tmw_time_match.group(1))
        minute = int(tmw_time_match.group(2) or 0)
        ampm = (tmw_time_match.group(3) or "").lower()
        hour = _normalize_hour(hour, ampm)

        tmw_date = (now_local + timedelta(days=1)).date()
        target_local = datetime.combine(tmw_date, time(hour, minute), tzinfo=local_tz)
        target_utc = target_local.astimezone(timezone.utc)

        task_msg = re.sub(tmw_time_match.re, "", clean, count=1).strip()
        task_msg = _sanitize_task_message(task_msg)
        if not task_msg:
            return ReminderParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What should I remind you about tomorrow?",
            )

        return ReminderParseResult(
            is_valid=True,
            target_datetime_utc=target_utc,
            local_display_time=f"Tomorrow at {target_local.strftime('%I:%M %p').lstrip('0')}",
            clean_message=task_msg,
        )

    # Standalone "tomorrow"
    tmw_standalone_match = re.search(r"\btomorrow\b", clean, re.IGNORECASE)
    if tmw_standalone_match:
        # Default to 09:00 AM next day
        tmw_date = (now_local + timedelta(days=1)).date()
        target_local = datetime.combine(tmw_date, time(9, 0), tzinfo=local_tz)
        target_utc = target_local.astimezone(timezone.utc)
        task_msg = re.sub(r"\btomorrow\b", "", clean, count=1, flags=re.IGNORECASE).strip()
        task_msg = _sanitize_task_message(task_msg)
        return ReminderParseResult(
            is_valid=True,
            target_datetime_utc=target_utc,
            local_display_time="Tomorrow at 9:00 AM",
            clean_message=task_msg or "Reminder",
        )

    # 3. Check "at <time>" for today: e.g. "at 6 PM", "at 18:30"
    at_time_match = re.search(
        r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b",
        clean,
        re.IGNORECASE,
    )
    if at_time_match:
        hour = int(at_time_match.group(1))
        minute = int(at_time_match.group(2) or 0)
        ampm = (at_time_match.group(3) or "").lower()
        hour = _normalize_hour(hour, ampm)

        target_local = datetime.combine(now_local.date(), time(hour, minute), tzinfo=local_tz)

        # Check if requested time today has already passed
        if target_local <= now_local:
            return ReminderParseResult(
                is_valid=False,
                error_message=(
                    f"The requested time ({target_local.strftime('%I:%M %p').lstrip('0')}) "
                    f"has already passed today. Please specify a future time or say 'tomorrow at ...'."
                ),
                is_ambiguous=False,
            )

        target_utc = target_local.astimezone(timezone.utc)
        task_msg = re.sub(at_time_match.re, "", clean, count=1).strip()
        task_msg = _sanitize_task_message(task_msg)
        if not task_msg:
            return ReminderParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What should I remind you about?",
            )

        return ReminderParseResult(
            is_valid=True,
            target_datetime_utc=target_utc,
            local_display_time=f"Today at {target_local.strftime('%I:%M %p').lstrip('0')}",
            clean_message=task_msg,
        )

    # 4. No time pattern found -> Ambiguous request
    clean_body = _sanitize_task_message(clean)
    return ReminderParseResult(
        is_valid=False,
        is_ambiguous=True,
        clean_message=clean_body,
        clarification_prompt=(
            f"When would you like to be reminded about '{clean_body}'? "
            f"Please specify a time or interval (e.g., 'in 30 minutes' or 'at 6 PM')."
        ),
    )


def _normalize_hour(hour: int, ampm: str) -> int:
    """Normalize 12-hour or 24-hour hour value."""
    if ampm == "pm" and hour < 12:
        return hour + 12
    if ampm == "am" and hour == 12:
        return 0
    return min(max(hour, 0), 23)


def _sanitize_task_message(msg: str) -> str:
    """Strip leading command prefixes like 'remind me to', 'set a reminder to'."""
    patterns = [
        r"^(?:remind\s+me(?:\s+to)?|set\s+a\s+reminder(?:\s+to|\s+for)?|reminder|நினைவூட்டு|याद\s*दिलाओ)[:\s]*",
        r"^to\s+",
        r"[\s,\.:;]+$",
    ]
    res = msg.strip()
    for p in patterns:
        res = re.sub(p, "", res, flags=re.IGNORECASE).strip()
    return res
