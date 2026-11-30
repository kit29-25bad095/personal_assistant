"""Resolves semantic UI targets, buttons, and coordinates with staleness detection."""

from __future__ import annotations

import logging
import time
from typing import List, Optional, Tuple

from jarvis.computer.exceptions import AmbiguousTargetError, StaleTargetError, TargetResolutionError
from jarvis.computer.models import DesktopObservation, ScreenBounds, UITarget, WindowInfo

logger = logging.getLogger("jarvis.computer.ui_target_resolver")


class UITargetResolver:
    """Discovers interactive UI targets across Windows accessibility, window metadata & coordinates."""

    def __init__(self, stale_timeout_seconds: float = 30.0) -> None:
        self.stale_timeout_seconds = stale_timeout_seconds

    def resolve_target(
        self,
        target_name_or_query: str,
        observation: DesktopObservation,
        expected_window_title: Optional[str] = None,
    ) -> UITarget:
        """Resolve a named UI element within the active desktop observation."""
        self._validate_observation_freshness(observation)

        query = target_name_or_query.strip().lower()

        # 1. Target matching visible window title
        if expected_window_title:
            matching_win = None
            for w in observation.visible_windows:
                if expected_window_title.lower() in w.title.lower():
                    matching_win = w
                    break
            if matching_win:
                center_x = matching_win.bounds.x + matching_win.bounds.width // 2
                center_y = matching_win.bounds.y + matching_win.bounds.height // 2
                return UITarget(
                    target_id=f"win_{matching_win.hwnd}",
                    name=matching_win.title,
                    target_type="window",
                    bounds=matching_win.bounds,
                    center_point=(center_x, center_y),
                    window_hwnd=matching_win.hwnd,
                    confidence=0.95,
                    source="metadata",
                    observation_timestamp=observation.timestamp,
                )

        # 2. Match active window client center
        if query in ("active_window", "foreground", "current_window", "app"):
            if not observation.active_window:
                raise TargetResolutionError("No active foreground window found in observation.")
            w = observation.active_window
            cx = w.bounds.x + w.bounds.width // 2
            cy = w.bounds.y + w.bounds.height // 2
            return UITarget(
                target_id=f"win_{w.hwnd}",
                name=w.title,
                target_type="window",
                bounds=w.bounds,
                center_point=(cx, cy),
                window_hwnd=w.hwnd,
                confidence=1.0,
                source="metadata",
                observation_timestamp=observation.timestamp,
            )

        # 3. Match any visible window by query substring
        candidates: List[WindowInfo] = []
        for w in observation.visible_windows:
            if query in w.title.lower():
                candidates.append(w)

        if len(candidates) == 1:
            win = candidates[0]
            cx = win.bounds.x + win.bounds.width // 2
            cy = win.bounds.y + win.bounds.height // 2
            return UITarget(
                target_id=f"win_{win.hwnd}",
                name=win.title,
                target_type="window",
                bounds=win.bounds,
                center_point=(cx, cy),
                window_hwnd=win.hwnd,
                confidence=0.9,
                source="metadata",
                observation_timestamp=observation.timestamp,
            )
        elif len(candidates) > 1:
            titles = [c.title for c in candidates[:3]]
            raise AmbiguousTargetError(f"Multiple window targets match '{target_name_or_query}': {titles}")

        raise TargetResolutionError(
            f"Unable to resolve UI target '{target_name_or_query}' in current desktop state. Request fresh observation."
        )

    def resolve_coordinates(
        self,
        x: int,
        y: int,
        observation: DesktopObservation,
        expected_window_hwnd: Optional[int] = None,
    ) -> UITarget:
        """Resolve and validate raw (x, y) coordinates against display geometry and window bounds."""
        self._validate_observation_freshness(observation)

        # Check if coordinates lie inside any connected display
        in_display = any(d.bounds.contains(x, y) for d in observation.displays)
        if not in_display and observation.displays:
            disp = observation.displays[0]
            if not disp.bounds.contains(x, y):
                raise TargetResolutionError(f"Coordinates ({x}, {y}) fall outside display bounds.")

        # If an expected window HWND is specified, verify point resides inside window rect
        if expected_window_hwnd:
            win_match = next((w for w in observation.visible_windows if w.hwnd == expected_window_hwnd), None)
            if win_match and not win_match.bounds.contains(x, y):
                raise StaleTargetError(
                    f"Target window {expected_window_hwnd} has moved; coordinates ({x}, {y}) are outside bounds {win_match.bounds}."
                )

        return UITarget(
            target_id=f"coord_{x}_{y}",
            name=f"Point({x}, {y})",
            target_type="coordinate",
            bounds=ScreenBounds(x=x - 2, y=y - 2, width=4, height=4),
            center_point=(x, y),
            window_hwnd=expected_window_hwnd,
            confidence=1.0,
            source="coordinate",
            observation_timestamp=observation.timestamp,
        )

    def _validate_observation_freshness(self, observation: DesktopObservation) -> None:
        """Enforce strict staleness boundaries to avoid acting on obsolete screenshots."""
        age = time.time() - observation.timestamp
        if age > self.stale_timeout_seconds:
            raise StaleTargetError(
                f"Observation is stale ({age:.1f}s old > limit {self.stale_timeout_seconds}s). Fresh capture required."
            )
