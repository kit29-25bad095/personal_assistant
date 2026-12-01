"""Natural-language scheduling parser supporting one-time, recurring, and multilingual expressions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional

from jarvis.scheduler.models import (
    MissedRunPolicyType,
    RecurrenceFrequency,
    RecurrenceRule,
    ScheduleType,
)
from jarvis.scheduler.timezone_service import TimezoneService

WEEKDAY_MAP = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}


@dataclass
class NaturalScheduleParseResult:
    """Structured parse output for voice/chat schedule creation requests."""
    is_valid: bool
    is_ambiguous: bool = False
    clarification_prompt: Optional[str] = None
    error_message: Optional[str] = None
    schedule_type: ScheduleType = ScheduleType.ONE_TIME
    name: str = ""
    objective: str = ""
    action_type: str = "reminder"  # "reminder" or "plan"
    run_at_local: Optional[datetime] = None
    recurrence_rule: Optional[RecurrenceRule] = None
    timezone_name: str = "LOCAL"
    display_summary: str = ""


def _parse_clock_time(text: str) -> Optional[time]:
    """Extract 'at HH:MM AM/PM' or 'HH AM/PM' or morning/evening/night cues cleanly."""
    m = re.search(
        r"(?:at\s+)?\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b",
        text,
        re.IGNORECASE,
    )
    if m:
        hr = int(m.group(1))
        mn = int(m.group(2) or 0)
        ampm = m.group(3).lower()
        if hr < 1 or hr > 12 or mn > 59:
            return None
        if ampm == "pm" and hr < 12:
            hr += 12
        elif ampm == "am" and hr == 12:
            hr = 0
        return time(hr, mn)

    m24 = re.search(r"\bat\s+([01]?\d|2[0-3]):([0-5]\d)\b", text, re.IGNORECASE)
    if m24:
        return time(int(m24.group(1)), int(m24.group(2)))

    # Tamil / Hindi time expressions: e.g. "8 மணிக்கு", "8 बजे"
    m_indic = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(?:மணிக்கு|बजे|ku)\b", text, re.IGNORECASE)
    if m_indic:
        hr = int(m_indic.group(1))
        mn = int(m_indic.group(2) or 0)
        if 0 <= hr <= 23 and 0 <= mn <= 59:
            if any(w in text.lower() for w in ("மாலை", "இரவு", "शाम", "रात", "evening", "night")) and hr < 12:
                hr += 12
            return time(hr, mn)

    if re.search(r"\bmorning\b|காலை|सुबह", text, re.IGNORECASE):
        return time(9, 0)
    if re.search(r"\bevening\b|மாலை|शाम", text, re.IGNORECASE):
        return time(18, 0)
    return None


def _clean_objective(text: str) -> str:
    """Extract clean objective / task description after stripping schedule timing clauses."""
    cleaned = text.strip()
    strip_patterns = [
        r"\bevery\s+(?:day|daily|weekday|weekdays|weekend|weekends|week|month|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
        r"\b(?:தினமும்|रोज़|daily|weekly|monthly)\b",
        r"\btomorrow(?:\s+morning|\s+evening)?\b",
        r"\bnext\s+(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday|week|month)\b",
        r"\bon\s+\d{4}-\d{2}-\d{2}\b",
        r"\bat\s+\d{1,2}(?::\d{2})?\s*(?:am|pm)?\b",
        r"\b\d{1,2}(?::\d{2})?\s*(?:am|pm)\b",
        r"\b\d{1,2}(?::\d{2})?\s*(?:மணிக்கு|बजे|ku)\b",
        r"^(?:please\s+)?(?:schedule(?:\s+a\s+task)?(?:\s+to)?|remind\s+me(?:\s+to)?|set\s+a\s+schedule(?:\s+for|\s+to)?)\b",
        r"\bremind\s+me(?:\s+to)?\b",
    ]
    for pat in strip_patterns:
        cleaned = re.sub(pat, " ", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"[,:;]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def parse_natural_schedule(
    text: str,
    timezone_name: str = "LOCAL",
    reference_utc: Optional[datetime] = None,
) -> NaturalScheduleParseResult:
    """Parse natural-language recurring or one-time scheduling requests safely.

    Never invents missing date/time; asks for clarification on ambiguous input.
    """
    raw = (text or "").strip()
    if not raw:
        return NaturalScheduleParseResult(
            is_valid=False,
            is_ambiguous=True,
            clarification_prompt="What task would you like to schedule, and when should it run?",
        )

    canonical_tz = TimezoneService.normalize_timezone_name(timezone_name)
    tz = TimezoneService.get_tzinfo(canonical_tz)
    now_utc = reference_utc or datetime.now(timezone.utc)
    now_local = now_utc.astimezone(tz)

    lower = raw.lower()
    is_plan_action = any(
        kw in lower for kw in ("open ", "launch ", "run ", "execute ", "check ", "start ", "task plan")
    )
    action_type = "plan" if is_plan_action else "reminder"

    wall_time = _parse_clock_time(raw)

    # 1. Recurring patterns
    is_daily = bool(re.search(r"\b(?:every\s+day|daily)\b|தினமும்|रोज़", lower))
    is_weekday = bool(re.search(r"\bevery\s+weekday(?:s)?\b", lower))
    is_weekend = bool(re.search(r"\bevery\s+weekend(?:s)?\b", lower))
    is_monthly = bool(re.search(r"\b(?:every\s+month|monthly)\b", lower))
    every_day_match = re.search(
        r"\bevery\s+(monday|mon|tuesday|tue|tues|wednesday|wed|thursday|thu|thurs|friday|fri|saturday|sat|sunday|sun)\b",
        lower,
    )

    if is_daily or is_weekday or is_weekend or is_monthly or every_day_match:
        if wall_time is None:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What time of day should this recurring schedule run? (e.g., 'at 8 AM' or 'at 18:00')",
            )

        objective = _clean_objective(raw)
        if not objective:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What task or reminder should run on this recurring schedule?",
            )

        time_str = wall_time.strftime("%H:%M")
        if is_weekday:
            rule = RecurrenceRule(
                frequency=RecurrenceFrequency.SPECIFIC_WEEKDAYS,
                weekdays=[0, 1, 2, 3, 4],
                time_of_day=time_str,
            )
            desc = f"Every weekday at {wall_time.strftime('%I:%M %p').lstrip('0')}"
        elif is_weekend:
            rule = RecurrenceRule(
                frequency=RecurrenceFrequency.SPECIFIC_WEEKDAYS,
                weekdays=[5, 6],
                time_of_day=time_str,
            )
            desc = f"Every weekend at {wall_time.strftime('%I:%M %p').lstrip('0')}"
        elif every_day_match:
            wd_name = every_day_match.group(1)
            wd_idx = WEEKDAY_MAP[wd_name]
            rule = RecurrenceRule(
                frequency=RecurrenceFrequency.WEEKLY,
                weekdays=[wd_idx],
                time_of_day=time_str,
            )
            desc = f"Every {wd_name.capitalize()} at {wall_time.strftime('%I:%M %p').lstrip('0')}"
        elif is_monthly:
            dom_match = re.search(r"\bon\s+(?:the\s+)?(\d{1,2})(?:st|nd|rd|th)?\b", lower)
            dom = int(dom_match.group(1)) if dom_match else now_local.day
            rule = RecurrenceRule(
                frequency=RecurrenceFrequency.MONTHLY,
                day_of_month=min(max(dom, 1), 31),
                time_of_day=time_str,
            )
            desc = f"Monthly on day {rule.day_of_month} at {wall_time.strftime('%I:%M %p').lstrip('0')}"
        else:
            rule = RecurrenceRule(
                frequency=RecurrenceFrequency.DAILY,
                time_of_day=time_str,
            )
            desc = f"Every day at {wall_time.strftime('%I:%M %p').lstrip('0')}"

        return NaturalScheduleParseResult(
            is_valid=True,
            schedule_type=ScheduleType.RECURRING,
            name=objective[:50],
            objective=objective,
            action_type=action_type,
            recurrence_rule=rule,
            timezone_name=canonical_tz,
            display_summary=desc,
        )

    # 2. One-time specific ISO date: YYYY-MM-DD
    iso_date_match = re.search(r"\b(\d{4}-\d{2}-\d{2})\b", raw)
    if iso_date_match:
        if wall_time is None:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt=f"What time on {iso_date_match.group(1)} should this task run?",
            )
        try:
            target_date = datetime.strptime(iso_date_match.group(1), "%Y-%m-%d").date()
        except ValueError:
            return NaturalScheduleParseResult(
                is_valid=False,
                error_message=f"Invalid calendar date '{iso_date_match.group(1)}'.",
            )
        target_naive = datetime.combine(target_date, wall_time)
        objective = _clean_objective(raw)
        if not objective:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What task would you like to schedule?",
            )
        return NaturalScheduleParseResult(
            is_valid=True,
            schedule_type=ScheduleType.ONE_TIME,
            name=objective[:50],
            objective=objective,
            action_type=action_type,
            run_at_local=target_naive,
            timezone_name=canonical_tz,
            display_summary=f"On {target_date.isoformat()} at {wall_time.strftime('%I:%M %p').lstrip('0')}",
        )

    # 3. "next <weekday>" e.g. "next Monday", "next Friday at 5 PM"
    next_wd_match = re.search(
        r"\bnext\s+(monday|mon|tuesday|tue|tues|wednesday|wed|thursday|thu|thurs|friday|fri|saturday|sat|sunday|sun)\b",
        lower,
    )
    if next_wd_match:
        wd_name = next_wd_match.group(1)
        target_wd = WEEKDAY_MAP[wd_name]
        if wall_time is None:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt=f"What time next {wd_name.capitalize()} should I schedule this?",
            )
        days_ahead = (target_wd - now_local.weekday()) % 7
        if days_ahead == 0:
            days_ahead = 7
        target_date = (now_local + timedelta(days=days_ahead)).date()
        target_naive = datetime.combine(target_date, wall_time)
        objective = _clean_objective(raw)
        if not objective:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What task should I schedule?",
            )
        return NaturalScheduleParseResult(
            is_valid=True,
            schedule_type=ScheduleType.ONE_TIME,
            name=objective[:50],
            objective=objective,
            action_type=action_type,
            run_at_local=target_naive,
            timezone_name=canonical_tz,
            display_summary=f"Next {wd_name.capitalize()} ({target_date.isoformat()}) at {wall_time.strftime('%I:%M %p').lstrip('0')}",
        )

    # 4. "tomorrow ..."
    if re.search(r"\btomorrow\b", lower):
        if wall_time is None:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What time tomorrow should I schedule this task? (e.g. 'tomorrow at 9 AM')",
            )
        target_date = (now_local + timedelta(days=1)).date()
        target_naive = datetime.combine(target_date, wall_time)
        objective = _clean_objective(raw)
        if not objective:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What task should I schedule for tomorrow?",
            )
        return NaturalScheduleParseResult(
            is_valid=True,
            schedule_type=ScheduleType.ONE_TIME,
            name=objective[:50],
            objective=objective,
            action_type=action_type,
            run_at_local=target_naive,
            timezone_name=canonical_tz,
            display_summary=f"Tomorrow at {wall_time.strftime('%I:%M %p').lstrip('0')}",
        )

    # 5. Today at <time>
    if wall_time is not None:
        target_naive = datetime.combine(now_local.date(), wall_time)
        resolved = TimezoneService.resolve_local_datetime(target_naive, canonical_tz)
        if resolved.utc_datetime <= now_utc:
            return NaturalScheduleParseResult(
                is_valid=False,
                error_message=(
                    f"The requested time ({wall_time.strftime('%I:%M %p').lstrip('0')}) has already passed today. "
                    f"Please specify a future date/time or say 'tomorrow at ...'."
                ),
            )
        objective = _clean_objective(raw)
        if not objective:
            return NaturalScheduleParseResult(
                is_valid=False,
                is_ambiguous=True,
                clarification_prompt="What task would you like to schedule?",
            )
        return NaturalScheduleParseResult(
            is_valid=True,
            schedule_type=ScheduleType.ONE_TIME,
            name=objective[:50],
            objective=objective,
            action_type=action_type,
            run_at_local=target_naive,
            timezone_name=canonical_tz,
            display_summary=f"Today at {wall_time.strftime('%I:%M %p').lstrip('0')}",
        )

    # 6. Ambiguous / missing date & time -> NEVER invent a schedule time!
    return NaturalScheduleParseResult(
        is_valid=False,
        is_ambiguous=True,
        clarification_prompt=(
            "When should this schedule run? Please specify an exact date/time or recurrence "
            "(e.g., 'every weekday at 8 AM' or 'tomorrow at 9 AM')."
        ),
    )
