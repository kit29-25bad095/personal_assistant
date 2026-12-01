"""Timezone resolution, Windows compatibility, and DST transition handling."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from typing import Dict, List, Optional, Tuple

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError:  # pragma: no cover
    ZoneInfo = None  # type: ignore
    ZoneInfoNotFoundError = Exception  # type: ignore

from jarvis.scheduler.exceptions import TimezoneResolutionError

logger = logging.getLogger("jarvis.scheduler.timezone")


# Windows timezone identifier -> canonical IANA timezone name
WINDOWS_TO_IANA_MAP: Dict[str, str] = {
    "UTC": "UTC",
    "Coordinated Universal Time": "UTC",
    "GMT Standard Time": "Europe/London",
    "Greenwich Standard Time": "Atlantic/Reykjavik",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "Central European Standard Time": "Europe/Warsaw",
    "E. Europe Standard Time": "Europe/Chisinau",
    "FLE Standard Time": "Europe/Kiev",
    "Russian Standard Time": "Europe/Moscow",
    "Turkey Standard Time": "Europe/Istanbul",
    "Arabian Standard Time": "Asia/Dubai",
    "India Standard Time": "Asia/Kolkata",
    "Sri Lanka Standard Time": "Asia/Colombo",
    "Bangladesh Standard Time": "Asia/Dhaka",
    "SE Asia Standard Time": "Asia/Bangkok",
    "Singapore Standard Time": "Asia/Singapore",
    "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "Cen. Australia Standard Time": "Australia/Adelaide",
    "W. Australia Standard Time": "Australia/Perth",
    "New Zealand Standard Time": "Pacific/Auckland",
    "Eastern Standard Time": "America/New_York",
    "US Eastern Standard Time": "America/Indiana/Indianapolis",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "US Mountain Standard Time": "America/Phoenix",
    "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu",
    "Atlantic Standard Time": "America/Halifax",
    "Newfoundland Standard Time": "America/St_Johns",
    "SA Eastern Standard Time": "America/Cayenne",
    "E. South America Standard Time": "America/Sao_Paulo",
}


def _nth_weekday_of_month(year: int, month: int, weekday: int, nth: int) -> datetime:
    """Return midnight datetime for nth (1-based) weekday (0=Mon..6=Sun) in month."""
    first = datetime(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = 1 + offset + (nth - 1) * 7
    return datetime(year, month, day)


def _last_weekday_of_month(year: int, month: int, weekday: int) -> datetime:
    """Return midnight datetime for the last weekday (0=Mon..6=Sun) in month."""
    if month == 12:
        next_month = datetime(year + 1, 1, 1)
    else:
        next_month = datetime(year, month + 1, 1)
    last_day = next_month - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


class _BuiltinDSTZone(tzinfo):
    """Deterministic rule-based DST timezone fallback when system/pip tzdata is absent."""

    def __init__(
        self,
        name: str,
        std_hours: float,
        std_abbr: str,
        dst_abbr: str = "",
        rule: str = "NONE",  # "NONE", "US", "EU", "AU"
    ) -> None:
        self._name = name
        self._std_offset = timedelta(hours=std_hours)
        self._std_abbr = std_abbr
        self._dst_abbr = dst_abbr or std_abbr
        self._rule = rule
        self._dst_delta = timedelta(hours=1) if rule != "NONE" else timedelta(0)

    def _local_bounds(self, year: int) -> Optional[Tuple[datetime, datetime]]:
        """Return (spring_start_local_std, fall_back_local_std) naive wall bounds."""
        if self._rule == "US":
            # US DST: 2nd Sun Mar 02:00 -> 1st Sun Nov 02:00 DST (01:00 EST)
            start = _nth_weekday_of_month(year, 3, 6, 2) + timedelta(hours=2)
            end = _nth_weekday_of_month(year, 11, 6, 1) + timedelta(hours=1)
            return start, end
        if self._rule == "EU":
            # EU DST: Last Sun Mar 01:00 UTC -> Last Sun Oct 01:00 UTC
            start_utc = _last_weekday_of_month(year, 3, 6) + timedelta(hours=1)
            end_utc = _last_weekday_of_month(year, 10, 6) + timedelta(hours=1)
            return start_utc + self._std_offset, end_utc + self._std_offset
        if self._rule == "AU":
            # AU DST (Southern Hemisphere): 1st Sun Oct 02:00 -> 1st Sun Apr 03:00 DST (02:00 std)
            start = _nth_weekday_of_month(year, 10, 6, 1) + timedelta(hours=2)
            end = _nth_weekday_of_month(year, 4, 6, 1) + timedelta(hours=2)
            return start, end
        return None

    def _utc_bounds(self, year: int) -> Optional[Tuple[datetime, datetime]]:
        bounds = self._local_bounds(year)
        if not bounds:
            return None
        start_std, end_std = bounds
        return start_std - self._std_offset, end_std - self._std_offset

    def _is_dst_local(self, dt: datetime) -> bool:
        if self._rule == "NONE":
            return False
        bounds = self._local_bounds(dt.year)
        if not bounds:
            return False
        start_std, end_std = bounds
        naive = dt.replace(tzinfo=None)
        fold = getattr(dt, "fold", 0)

        if self._rule in ("US", "EU"):
            # Gap [start_std, start_std + 1h): fold=0 is pre-jump (False), fold=1 is post-jump (True)
            if start_std <= naive < (start_std + self._dst_delta):
                return fold == 1
            # Ambiguous [end_std, end_std + 1h): fold=0 is first pass (True), fold=1 is second pass (False)
            if end_std <= naive < (end_std + self._dst_delta):
                return fold == 0
            return (start_std + self._dst_delta) <= naive < end_std
        else:
            # Southern Hemisphere (Oct -> Apr): DST if naive >= start_std or naive < end_std
            if start_std <= naive < (start_std + self._dst_delta):
                return fold == 1
            if end_std <= naive < (end_std + self._dst_delta):
                return fold == 0
            return naive >= (start_std + self._dst_delta) or naive < end_std

    def utcoffset(self, dt: Optional[datetime]) -> timedelta:
        if dt is None:
            return self._std_offset
        return self._std_offset + (self._dst_delta if self._is_dst_local(dt) else timedelta(0))

    def dst(self, dt: Optional[datetime]) -> timedelta:
        if dt is None:
            return timedelta(0)
        return self._dst_delta if self._is_dst_local(dt) else timedelta(0)

    def tzname(self, dt: Optional[datetime]) -> str:
        if dt is not None and self._is_dst_local(dt):
            return self._dst_abbr
        return self._std_abbr

    def fromutc(self, dt: datetime) -> datetime:
        if dt.tzinfo is not self:
            raise ValueError("fromutc: dt.tzinfo is not self")
        utc_naive = dt.replace(tzinfo=None)
        bounds = self._utc_bounds(utc_naive.year)
        if not bounds:
            return (utc_naive + self._std_offset).replace(tzinfo=self, fold=0)

        start_utc, end_utc = bounds
        if self._rule in ("US", "EU"):
            is_dst = start_utc <= utc_naive < end_utc
            in_fold = end_utc <= utc_naive < (end_utc + self._dst_delta)
        else:
            is_dst = utc_naive >= start_utc or utc_naive < end_utc
            in_fold = end_utc <= utc_naive < (end_utc + self._dst_delta)

        offset = self._std_offset + (self._dst_delta if is_dst else timedelta(0))
        return (utc_naive + offset).replace(tzinfo=self, fold=1 if in_fold else 0)

    def __repr__(self) -> str:
        return f"_BuiltinDSTZone({self._name!r})"


_BUILTIN_ZONES: Dict[str, tzinfo] = {
    "UTC": timezone.utc,
    "GMT": timezone.utc,
    "Etc/UTC": timezone.utc,
    "America/New_York": _BuiltinDSTZone("America/New_York", -5, "EST", "EDT", "US"),
    "America/Indiana/Indianapolis": _BuiltinDSTZone("America/Indiana/Indianapolis", -5, "EST", "EDT", "US"),
    "America/Chicago": _BuiltinDSTZone("America/Chicago", -6, "CST", "CDT", "US"),
    "America/Denver": _BuiltinDSTZone("America/Denver", -7, "MST", "MDT", "US"),
    "America/Phoenix": _BuiltinDSTZone("America/Phoenix", -7, "MST", "MST", "NONE"),
    "America/Los_Angeles": _BuiltinDSTZone("America/Los_Angeles", -8, "PST", "PDT", "US"),
    "America/Anchorage": _BuiltinDSTZone("America/Anchorage", -9, "AKST", "AKDT", "US"),
    "Pacific/Honolulu": _BuiltinDSTZone("Pacific/Honolulu", -10, "HST", "HST", "NONE"),
    "America/Halifax": _BuiltinDSTZone("America/Halifax", -4, "AST", "ADT", "US"),
    "America/St_Johns": _BuiltinDSTZone("America/St_Johns", -3.5, "NST", "NDT", "US"),
    "America/Sao_Paulo": _BuiltinDSTZone("America/Sao_Paulo", -3, "BRT", "BRT", "NONE"),
    "Europe/London": _BuiltinDSTZone("Europe/London", 0, "GMT", "BST", "EU"),
    "Europe/Berlin": _BuiltinDSTZone("Europe/Berlin", 1, "CET", "CEST", "EU"),
    "Europe/Paris": _BuiltinDSTZone("Europe/Paris", 1, "CET", "CEST", "EU"),
    "Europe/Warsaw": _BuiltinDSTZone("Europe/Warsaw", 1, "CET", "CEST", "EU"),
    "Europe/Budapest": _BuiltinDSTZone("Europe/Budapest", 1, "CET", "CEST", "EU"),
    "Europe/Moscow": _BuiltinDSTZone("Europe/Moscow", 3, "MSK", "MSK", "NONE"),
    "Europe/Istanbul": _BuiltinDSTZone("Europe/Istanbul", 3, "TRT", "TRT", "NONE"),
    "Asia/Dubai": _BuiltinDSTZone("Asia/Dubai", 4, "GST", "GST", "NONE"),
    "Asia/Kolkata": _BuiltinDSTZone("Asia/Kolkata", 5.5, "IST", "IST", "NONE"),
    "Asia/Colombo": _BuiltinDSTZone("Asia/Colombo", 5.5, "IST", "IST", "NONE"),
    "Asia/Dhaka": _BuiltinDSTZone("Asia/Dhaka", 6, "BDT", "BDT", "NONE"),
    "Asia/Bangkok": _BuiltinDSTZone("Asia/Bangkok", 7, "ICT", "ICT", "NONE"),
    "Asia/Singapore": _BuiltinDSTZone("Asia/Singapore", 8, "SGT", "SGT", "NONE"),
    "Asia/Shanghai": _BuiltinDSTZone("Asia/Shanghai", 8, "CST", "CST", "NONE"),
    "Asia/Tokyo": _BuiltinDSTZone("Asia/Tokyo", 9, "JST", "JST", "NONE"),
    "Asia/Seoul": _BuiltinDSTZone("Asia/Seoul", 9, "KST", "KST", "NONE"),
    "Australia/Sydney": _BuiltinDSTZone("Australia/Sydney", 10, "AEST", "AEDT", "AU"),
    "Australia/Adelaide": _BuiltinDSTZone("Australia/Adelaide", 9.5, "ACST", "ACDT", "AU"),
    "Australia/Perth": _BuiltinDSTZone("Australia/Perth", 8, "AWST", "AWST", "NONE"),
    "Pacific/Auckland": _BuiltinDSTZone("Pacific/Auckland", 12, "NZST", "NZDT", "AU"),
}


@dataclass
class ResolvedLocalDateTime:
    """Result of resolving a naive wall-clock datetime in a target timezone."""
    utc_datetime: datetime
    local_datetime: datetime
    canonical_timezone: str
    is_ambiguous: bool = False
    is_nonexistent: bool = False
    was_adjusted: bool = False
    adjustment_reason: Optional[str] = None


class TimezoneService:
    """Provides timezone resolution, validation, UTC conversion, and DST edge handling."""

    @staticmethod
    def get_system_local_tzinfo() -> tzinfo:
        """Dynamically fetch current OS local tzinfo (never cached stale across OS TZ changes)."""
        return datetime.now().astimezone().tzinfo or timezone.utc

    @staticmethod
    def get_system_local_timezone_name() -> str:
        """Best-effort resolution of OS local timezone to a canonical IANA/UTC name."""
        local_dt = datetime.now().astimezone()
        tzname = local_dt.tzname() or ""
        if tzname in WINDOWS_TO_IANA_MAP:
            return WINDOWS_TO_IANA_MAP[tzname]
        if tzname in _BUILTIN_ZONES:
            return tzname
        # Map well-known abbreviations by offset when Windows reports abbreviated names
        offset = local_dt.utcoffset()
        if offset == timedelta(hours=5, minutes=30):
            return "Asia/Kolkata"
        if offset == timedelta(0):
            return "UTC"
        return "LOCAL"

    @classmethod
    def list_supported_timezones(cls) -> List[str]:
        """List supported canonical timezone identifiers for UI dropdowns and validation."""
        zones = set(_BUILTIN_ZONES.keys())
        if ZoneInfo is not None:
            try:
                import zoneinfo
                avail = zoneinfo.available_timezones()
                if avail:
                    zones.update(avail)
            except Exception:
                pass
        return ["LOCAL"] + sorted(zones)

    @classmethod
    def normalize_timezone_name(cls, tz_name: Optional[str]) -> str:
        """Normalize IANA, Windows, or LOCAL timezone strings to canonical identifier."""
        if not tz_name or not tz_name.strip():
            raise TimezoneResolutionError("Timezone identifier cannot be empty.")

        clean = tz_name.strip()
        if clean.upper() in ("LOCAL", "SYSTEM"):
            return "LOCAL"
        if clean.upper() in ("UTC", "Z", "ETC/UTC"):
            return "UTC"
        if clean in WINDOWS_TO_IANA_MAP:
            return WINDOWS_TO_IANA_MAP[clean]
        # Case-insensitive match against builtin keys or Windows map
        lower_clean = clean.lower()
        for win_name, iana_name in WINDOWS_TO_IANA_MAP.items():
            if win_name.lower() == lower_clean:
                return iana_name
        for iana in _BUILTIN_ZONES:
            if iana.lower() == lower_clean:
                return iana
        return clean

    @classmethod
    def get_tzinfo(cls, tz_name: str) -> tzinfo:
        """Resolve canonical or Windows timezone identifier into a Python tzinfo object."""
        canonical = cls.normalize_timezone_name(tz_name)
        if canonical == "LOCAL":
            return cls.get_system_local_tzinfo()
        if canonical == "UTC":
            return timezone.utc

        # Prefer Python's built-in ZoneInfo if tzdata is present
        if ZoneInfo is not None:
            try:
                return ZoneInfo(canonical)
            except Exception:
                pass

        # Fallback to deterministic built-in DST timezone definitions
        if canonical in _BUILTIN_ZONES:
            return _BUILTIN_ZONES[canonical]

        raise TimezoneResolutionError(f"Unknown or unsupported timezone identifier: '{tz_name}'.")

    @classmethod
    def resolve_local_datetime(
        cls,
        naive_local: datetime,
        tz_name: str,
        nonexistent_policy: str = "shift_forward",  # "shift_forward" or "reject"
        ambiguous_fold: int = 0,  # 0 (first occurrence) or 1 (second occurrence) or -1 (reject)
    ) -> ResolvedLocalDateTime:
        """Convert a naive wall-clock datetime in tz_name to canonical UTC, handling DST transitions."""
        if naive_local.tzinfo is not None:
            naive_local = naive_local.replace(tzinfo=None)

        canonical = cls.normalize_timezone_name(tz_name)
        tz = cls.get_tzinfo(canonical)

        dt0 = naive_local.replace(tzinfo=tz, fold=0)
        dt1 = naive_local.replace(tzinfo=tz, fold=1)

        utc0 = dt0.astimezone(timezone.utc)
        utc1 = dt1.astimezone(timezone.utc)

        rt0 = utc0.astimezone(tz)
        rt1 = utc1.astimezone(tz)

        roundtrip0_matches = rt0.replace(tzinfo=None) == naive_local
        roundtrip1_matches = rt1.replace(tzinfo=None) == naive_local

        # Case 1: Nonexistent local time (Spring-forward gap)
        if not roundtrip0_matches and not roundtrip1_matches:
            if nonexistent_policy == "reject":
                raise TimezoneResolutionError(
                    f"Local time '{naive_local.isoformat()}' does not exist in timezone '{canonical}' due to DST spring-forward."
                )
            # Shift forward cleanly using pre-gap standard interpretation round-tripped into DST
            shifted_local = rt0
            shifted_utc = shifted_local.astimezone(timezone.utc)
            return ResolvedLocalDateTime(
                utc_datetime=shifted_utc,
                local_datetime=shifted_local,
                canonical_timezone=canonical,
                is_ambiguous=False,
                is_nonexistent=True,
                was_adjusted=True,
                adjustment_reason=(
                    f"Nonexistent DST spring-forward time {naive_local.strftime('%H:%M')} adjusted forward to "
                    f"{shifted_local.strftime('%H:%M %Z')}."
                ),
            )

        # Case 2: Ambiguous local time (Fall-back overlap)
        if utc0 != utc1 and roundtrip0_matches and roundtrip1_matches:
            if ambiguous_fold not in (0, 1):
                raise TimezoneResolutionError(
                    f"Local time '{naive_local.isoformat()}' is ambiguous in timezone '{canonical}' due to DST fall-back."
                )
            chosen_utc = utc0 if ambiguous_fold == 0 else utc1
            chosen_local = chosen_utc.astimezone(tz)
            return ResolvedLocalDateTime(
                utc_datetime=chosen_utc,
                local_datetime=chosen_local,
                canonical_timezone=canonical,
                is_ambiguous=True,
                is_nonexistent=False,
                was_adjusted=False,
                adjustment_reason=f"Ambiguous DST fall-back time resolved deterministically with fold={ambiguous_fold}.",
            )

        # Case 3: Unambiguous valid local time
        return ResolvedLocalDateTime(
            utc_datetime=utc0,
            local_datetime=rt0,
            canonical_timezone=canonical,
            is_ambiguous=False,
            is_nonexistent=False,
            was_adjusted=False,
        )

    @classmethod
    def utc_to_local(cls, utc_timestamp: float, tz_name: str) -> datetime:
        """Convert a canonical UTC epoch float to an aware datetime in tz_name."""
        tz = cls.get_tzinfo(tz_name)
        utc_dt = datetime.fromtimestamp(utc_timestamp, tz=timezone.utc)
        return utc_dt.astimezone(tz)
