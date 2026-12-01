"""Bounded recurrence calculation, validation, and calendar-safe occurrence generation."""

from __future__ import annotations

import calendar
import logging
import re
from datetime import datetime, time, timedelta, timezone
from typing import List, Optional, Tuple

from jarvis.scheduler.exceptions import InvalidRecurrenceError
from jarvis.scheduler.models import RecurrenceFrequency, RecurrenceRule
from jarvis.scheduler.timezone_service import TimezoneService

logger = logging.getLogger("jarvis.scheduler.recurrence")

TIME_OF_DAY_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)(?::([0-5]\d))?$")
SUPPORTED_INTERVAL_UNITS = {"minutes", "hours", "days", "weeks"}


class RecurrenceEngine:
    """Validates bounded recurrence definitions and computes next occurrence instants."""

    def __init__(self, min_interval_seconds: int = 60, max_scan_occurrences: int = 100) -> None:
        self.min_interval_seconds = max(1, min_interval_seconds)
        self.max_scan_occurrences = max(1, max_scan_occurrences)

    @staticmethod
    def parse_time_of_day(time_str: str) -> time:
        """Parse 'HH:MM' or 'HH:MM:SS' strictly."""
        clean = (time_str or "").strip()
        match = TIME_OF_DAY_RE.match(clean)
        if not match:
            raise InvalidRecurrenceError(
                f"Invalid time_of_day '{time_str}'. Expected 'HH:MM' or 'HH:MM:SS' (24-hour)."
            )
        hour = int(match.group(1))
        minute = int(match.group(2))
        second = int(match.group(3) or 0)
        return time(hour, minute, second)

    def validate_rule(self, rule: RecurrenceRule, timezone_name: str = "UTC") -> None:
        """Validate recurrence bounds, weekdays, interval units, and timezone."""
        # Validate timezone first
        TimezoneService.get_tzinfo(timezone_name)

        if rule.interval < 1:
            raise InvalidRecurrenceError(f"Recurrence interval must be >= 1, got {rule.interval}.")

        if rule.max_executions is not None and rule.max_executions < 1:
            raise InvalidRecurrenceError(
                f"Recurrence max_executions must be >= 1, got {rule.max_executions}."
            )

        self.parse_time_of_day(rule.time_of_day)

        if rule.frequency == RecurrenceFrequency.DAILY:
            if rule.interval > 365:
                raise InvalidRecurrenceError("Daily recurrence interval cannot exceed 365 days.")

        elif rule.frequency in (RecurrenceFrequency.WEEKLY, RecurrenceFrequency.SPECIFIC_WEEKDAYS):
            if rule.interval > 52:
                raise InvalidRecurrenceError("Weekly recurrence interval cannot exceed 52 weeks.")
            if rule.frequency == RecurrenceFrequency.SPECIFIC_WEEKDAYS and not rule.weekdays:
                raise InvalidRecurrenceError("SPECIFIC_WEEKDAYS recurrence requires at least one weekday (0..6).")
            for wd in rule.weekdays:
                if wd < 0 or wd > 6:
                    raise InvalidRecurrenceError(f"Invalid weekday {wd}; expected integer 0 (Mon) through 6 (Sun).")

        elif rule.frequency == RecurrenceFrequency.MONTHLY:
            if rule.interval > 24:
                raise InvalidRecurrenceError("Monthly recurrence interval cannot exceed 24 months.")
            if rule.day_of_month is not None and (rule.day_of_month < 1 or rule.day_of_month > 31):
                raise InvalidRecurrenceError(f"Invalid day_of_month {rule.day_of_month}; expected 1..31.")

        elif rule.frequency == RecurrenceFrequency.INTERVAL:
            unit = rule.interval_unit.lower().strip()
            if unit not in SUPPORTED_INTERVAL_UNITS:
                raise InvalidRecurrenceError(
                    f"Unsupported interval_unit '{rule.interval_unit}'. Allowed: {sorted(SUPPORTED_INTERVAL_UNITS)}."
                )
            unit_seconds = {
                "minutes": 60,
                "hours": 3600,
                "days": 86400,
                "weeks": 604800,
            }[unit]
            total_sec = rule.interval * unit_seconds
            if total_sec < self.min_interval_seconds:
                raise InvalidRecurrenceError(
                    f"Interval duration ({total_sec}s) violates minimum allowed ({self.min_interval_seconds}s)."
                )
            if total_sec > 365 * 86400:
                raise InvalidRecurrenceError("Interval duration cannot exceed 365 days.")

    def compute_next_occurrence(
        self,
        rule: RecurrenceRule,
        timezone_name: str,
        after_utc: datetime,
        execution_count: int = 0,
        inclusive: bool = False,
    ) -> Optional[datetime]:
        """Compute the next valid UTC datetime strictly after (or >= if inclusive) after_utc."""
        self.validate_rule(rule, timezone_name)

        if rule.max_executions is not None and execution_count >= rule.max_executions:
            return None

        if after_utc.tzinfo is None:
            after_utc = after_utc.replace(tzinfo=timezone.utc)
        else:
            after_utc = after_utc.astimezone(timezone.utc)

        if rule.end_date_utc is not None and after_utc.timestamp() > rule.end_date_utc:
            return None

        target_wall_time = self.parse_time_of_day(rule.time_of_day)
        tz = TimezoneService.get_tzinfo(timezone_name)
        after_local = after_utc.astimezone(tz)

        candidate_utc: Optional[datetime] = None

        if rule.frequency == RecurrenceFrequency.INTERVAL:
            unit = rule.interval_unit.lower().strip()
            kwargs = {unit: rule.interval}
            delta = timedelta(**kwargs)
            candidate_utc = after_utc if inclusive else (after_utc + delta)

        elif rule.frequency == RecurrenceFrequency.DAILY:
            base_date = after_local.date()
            for step in range(0, 400):
                cand_date = base_date + timedelta(days=step * rule.interval)
                resolved = TimezoneService.resolve_local_datetime(
                    datetime.combine(cand_date, target_wall_time),
                    timezone_name,
                    nonexistent_policy="shift_forward",
                    ambiguous_fold=0,
                )
                if self._matches_after(resolved.utc_datetime, after_utc, inclusive):
                    # Guard against executing a second time on same local date across DST fall-back
                    if not inclusive and resolved.local_datetime.date() == after_local.date() and (
                        after_local.time().replace(tzinfo=None) >= target_wall_time
                    ):
                        continue
                    candidate_utc = resolved.utc_datetime
                    break

        elif rule.frequency in (RecurrenceFrequency.WEEKLY, RecurrenceFrequency.SPECIFIC_WEEKDAYS):
            allowed_weekdays = set(rule.weekdays) if rule.weekdays else {after_local.weekday()}
            base_date = after_local.date()
            # Scan forward week-by-week/day-by-day up to ~2 years
            for day_offset in range(0, 750):
                cand_date = base_date + timedelta(days=day_offset)
                if cand_date.weekday() not in allowed_weekdays:
                    continue
                if rule.frequency == RecurrenceFrequency.WEEKLY and rule.interval > 1:
                    weeks_diff = (cand_date - base_date).days // 7
                    if weeks_diff % rule.interval != 0:
                        continue
                resolved = TimezoneService.resolve_local_datetime(
                    datetime.combine(cand_date, target_wall_time),
                    timezone_name,
                    nonexistent_policy="shift_forward",
                    ambiguous_fold=0,
                )
                if self._matches_after(resolved.utc_datetime, after_utc, inclusive):
                    candidate_utc = resolved.utc_datetime
                    break

        elif rule.frequency == RecurrenceFrequency.MONTHLY:
            desired_dom = rule.day_of_month or after_local.day
            year = after_local.year
            month = after_local.month
            for idx in range(0, 60):
                total_months = (year * 12 + (month - 1)) + idx * rule.interval
                cand_year = total_months // 12
                cand_month = (total_months % 12) + 1
                days_in_month = calendar.monthrange(cand_year, cand_month)[1]
                actual_dom = min(desired_dom, days_in_month)
                cand_date = datetime(cand_year, cand_month, actual_dom).date()
                resolved = TimezoneService.resolve_local_datetime(
                    datetime.combine(cand_date, target_wall_time),
                    timezone_name,
                    nonexistent_policy="shift_forward",
                    ambiguous_fold=0,
                )
                if self._matches_after(resolved.utc_datetime, after_utc, inclusive):
                    candidate_utc = resolved.utc_datetime
                    break

        if candidate_utc is None:
            return None

        if rule.end_date_utc is not None and candidate_utc.timestamp() > rule.end_date_utc:
            return None

        return candidate_utc

    @staticmethod
    def _matches_after(cand_utc: datetime, after_utc: datetime, inclusive: bool) -> bool:
        return cand_utc >= after_utc if inclusive else cand_utc > after_utc

    def generate_missed_occurrences(
        self,
        rule: RecurrenceRule,
        timezone_name: str,
        first_due_utc: datetime,
        up_to_utc: datetime,
        current_execution_count: int = 0,
    ) -> Tuple[List[datetime], Optional[datetime]]:
        """Generate missed occurrence instants up to up_to_utc and return the next future instant.

        Returns:
            (list_of_missed_utc_datetimes, next_future_utc_or_none)
        """
        if first_due_utc.tzinfo is None:
            first_due_utc = first_due_utc.replace(tzinfo=timezone.utc)
        if up_to_utc.tzinfo is None:
            up_to_utc = up_to_utc.replace(tzinfo=timezone.utc)

        missed: List[datetime] = []
        cursor: Optional[datetime] = first_due_utc
        exec_count = current_execution_count

        while cursor is not None and cursor <= up_to_utc and len(missed) < self.max_scan_occurrences:
            if rule.max_executions is not None and exec_count >= rule.max_executions:
                cursor = None
                break
            if rule.end_date_utc is not None and cursor.timestamp() > rule.end_date_utc:
                cursor = None
                break

            missed.append(cursor)
            exec_count += 1
            cursor = self.compute_next_occurrence(
                rule=rule,
                timezone_name=timezone_name,
                after_utc=cursor,
                execution_count=exec_count,
                inclusive=False,
            )

        # If max_scan hit while still in past, jump cleanly past up_to_utc without unbounded loop
        if cursor is not None and cursor <= up_to_utc:
            cursor = self.compute_next_occurrence(
                rule=rule,
                timezone_name=timezone_name,
                after_utc=up_to_utc,
                execution_count=exec_count,
                inclusive=False,
            )

        return missed, cursor
