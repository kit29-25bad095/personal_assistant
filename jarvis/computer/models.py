"""Data contracts and models for Personal JARVIS Computer-Use Engine."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


class ActionRiskLevel(str, Enum):
    """Risk tiers governing authorization and verification requirements."""
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ComputerActionType(str, Enum):
    """Supported atomic desktop interaction actions."""
    OBSERVE = "OBSERVE"
    SCREENSHOT = "SCREENSHOT"
    GET_ACTIVE_WINDOW = "GET_ACTIVE_WINDOW"
    LIST_WINDOWS = "LIST_WINDOWS"
    FOCUS_WINDOW = "FOCUS_WINDOW"
    MOVE_CURSOR = "MOVE_CURSOR"
    CLICK = "CLICK"
    DOUBLE_CLICK = "DOUBLE_CLICK"
    SCROLL = "SCROLL"
    TYPE_TEXT = "TYPE_TEXT"
    PRESS_KEY = "PRESS_KEY"
    PRESS_COMBINATION = "PRESS_COMBINATION"
    EMERGENCY_STOP = "EMERGENCY_STOP"


@dataclass
class ScreenBounds:
    """Screen or window bounding box in pixels."""
    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px <= self.right and self.y <= py <= self.bottom


@dataclass
class DisplayInfo:
    """Metadata describing a connected monitor or virtual display."""
    index: int
    name: str
    bounds: ScreenBounds
    is_primary: bool
    scale_factor: float = 1.0


@dataclass
class WindowInfo:
    """Metadata describing an application window on Windows desktop."""
    hwnd: int
    title: str
    class_name: str
    process_id: int
    process_name: str
    bounds: ScreenBounds
    is_active: bool
    is_minimized: bool
    is_visible: bool


@dataclass
class DesktopObservation:
    """Immutable snapshot of the current Windows desktop state."""
    timestamp: float = field(default_factory=time.time)
    displays: List[DisplayInfo] = field(default_factory=list)
    active_window: Optional[WindowInfo] = None
    visible_windows: List[WindowInfo] = field(default_factory=list)
    screenshot_path: Optional[Path] = None
    screenshot_width: int = 0
    screenshot_height: int = 0
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class UITarget:
    """Resolved interactive element target."""
    target_id: str
    name: str
    target_type: str  # e.g., 'button', 'input_field', 'window', 'coordinate'
    bounds: ScreenBounds
    center_point: Tuple[int, int]
    window_hwnd: Optional[int] = None
    confidence: float = 1.0
    source: str = "uia"  # 'uia', 'metadata', 'coordinate', 'vision'
    observation_timestamp: float = field(default_factory=time.time)


@dataclass
class ComputerActionRequest:
    """Structured request for a desktop interaction."""
    action_type: ComputerActionType
    target: Optional[UITarget] = None
    coordinates: Optional[Tuple[int, int]] = None
    text_content: Optional[str] = None
    key_name: Optional[str] = None
    key_combination: Optional[List[str]] = None
    scroll_amount: Optional[int] = None
    window_title: Optional[str] = None
    risk_level: ActionRiskLevel = ActionRiskLevel.LOW
    timeout_seconds: float = 10.0
    reason: str = ""
    timestamp: float = field(default_factory=time.time)


@dataclass
class ComputerActionResult:
    """Detailed outcome of an executed desktop action with evidence."""
    success: bool
    action_type: ComputerActionType
    message: str
    verified: bool = False
    verification_evidence: Optional[str] = None
    prior_observation: Optional[DesktopObservation] = None
    subsequent_observation: Optional[DesktopObservation] = None
    latency_seconds: float = 0.0
    error: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)
