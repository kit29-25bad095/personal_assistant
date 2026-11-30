"""Controlled Windows mouse and keyboard input synthesis with safe cleanup."""

from __future__ import annotations

import ctypes
import logging
import time
from ctypes import wintypes
from typing import Dict, List, Optional, Set, Tuple

from jarvis.computer.exceptions import CoordinatesOutOfBoundsError, InputExecutionError
from jarvis.computer.models import ScreenBounds

logger = logging.getLogger("jarvis.computer.input_controller")


# Win32 INPUT structures and constants
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

# Mouse flags
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_ABSOLUTE = 0x8000

# Keyboard flags
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

# Virtual key map for common keys
VK_MAP: Dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "delete": 0x2E,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "win": 0x5B,
    "windows": 0x5B,
    "f1": 0x70,
    "f2": 0x71,
    "f3": 0x72,
    "f4": 0x73,
    "f5": 0x74,
    "f6": 0x75,
    "f7": 0x76,
    "f8": 0x77,
    "f9": 0x78,
    "f10": 0x79,
    "f11": 0x7A,
    "f12": 0x7B,
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


class InputController:
    """Safe, bounded mouse and keyboard synthesis using Windows SendInput API."""

    def __init__(self, screen_bounds: Optional[ScreenBounds] = None) -> None:
        self.user32 = ctypes.windll.user32
        self.screen_bounds = screen_bounds or self._get_primary_screen_bounds()
        self._pressed_keys: Set[int] = set()
        self._mouse_down_buttons: Set[str] = set()

    def _get_primary_screen_bounds(self) -> ScreenBounds:
        w = max(1, self.user32.GetSystemMetrics(0))
        h = max(1, self.user32.GetSystemMetrics(1))
        return ScreenBounds(x=0, y=0, width=w, height=h)

    def validate_coordinates(self, x: int, y: int) -> None:
        """Reject coordinate targets lying outside display boundaries."""
        if not self.screen_bounds.contains(x, y):
            raise CoordinatesOutOfBoundsError(
                f"Coordinates ({x}, {y}) exceed screen bounds {self.screen_bounds.width}x{self.screen_bounds.height}."
            )

    def move_cursor(self, x: int, y: int, smooth: bool = False) -> None:
        """Position mouse cursor with bounds verification."""
        self.validate_coordinates(x, y)
        success = self.user32.SetCursorPos(x, y)
        if not success:
            raise InputExecutionError(f"SetCursorPos failed for coordinates ({x}, {y}).")

    def click(self, x: Optional[int] = None, y: Optional[int] = None, button: str = "left") -> None:
        """Click mouse button at current or specified position."""
        if x is not None and y is not None:
            self.move_cursor(x, y)

        btn = button.lower()
        if btn == "left":
            down_flag, up_flag = MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP
        elif btn == "right":
            down_flag, up_flag = MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP
        elif btn == "middle":
            down_flag, up_flag = MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP
        else:
            raise InputExecutionError(f"Unsupported mouse button: '{button}'")

        self._send_mouse_event(down_flag)
        self._mouse_down_buttons.add(btn)
        time.sleep(0.05)
        self._send_mouse_event(up_flag)
        self._mouse_down_buttons.discard(btn)

    def double_click(self, x: Optional[int] = None, y: Optional[int] = None) -> None:
        """Perform a double left-click."""
        self.click(x, y, button="left")
        time.sleep(0.08)
        self.click(button="left")

    def scroll(self, amount: int) -> None:
        """Scroll vertical mouse wheel."""
        # WHEEL_DELTA is 120 per notch in Windows
        delta = amount * 120
        self._send_mouse_event(MOUSEEVENTF_WHEEL, data=delta)

    def type_text(self, text: str, delay_between_keys: float = 0.01) -> None:
        """Synthesize text typing via Unicode keyboard events."""
        clean = text or ""
        if len(clean) > 2000:
            raise InputExecutionError("Typing string exceeds maximum allowable length of 2000 characters.")

        for char in clean:
            # Keydown Unicode
            inp_down = INPUT(type=INPUT_KEYBOARD)
            inp_down.u.ki = KEYBDINPUT(wVk=0, wScan=ord(char), dwFlags=KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
            self._send_inputs([inp_down])

            # Keyup Unicode
            inp_up = INPUT(type=INPUT_KEYBOARD)
            inp_up.u.ki = KEYBDINPUT(wVk=0, wScan=ord(char), dwFlags=KEYEVENTF_UNICODE | KEYEVENTF_KEYUP, time=0, dwExtraInfo=0)
            self._send_inputs([inp_up])

            if delay_between_keys > 0:
                time.sleep(delay_between_keys)

    def press_key(self, key_name: str) -> None:
        """Press and release a single named key."""
        vk = self._resolve_vk(key_name)
        self._send_key_event(vk, key_up=False)
        self._pressed_keys.add(vk)
        time.sleep(0.04)
        self._send_key_event(vk, key_up=True)
        self._pressed_keys.discard(vk)

    def press_combination(self, keys: List[str]) -> None:
        """Press a sequence of modifier and trigger keys (e.g., ['ctrl', 'c'])."""
        vks = [self._resolve_vk(k) for k in keys]
        try:
            # Press all in sequence
            for vk in vks:
                self._send_key_event(vk, key_up=False)
                self._pressed_keys.add(vk)
                time.sleep(0.02)
            time.sleep(0.05)
        finally:
            # Release all in reverse sequence
            for vk in reversed(vks):
                self._send_key_event(vk, key_up=True)
                self._pressed_keys.discard(vk)
                time.sleep(0.01)

    def release_all_inputs(self) -> None:
        """Emergency safe release of any held mouse buttons or keys."""
        logger.info("Executing emergency release of all synthesized input keys and mouse buttons.")
        # 1. Release mouse buttons
        for btn in list(self._mouse_down_buttons):
            if btn == "left":
                self._send_mouse_event(MOUSEEVENTF_LEFTUP)
            elif btn == "right":
                self._send_mouse_event(MOUSEEVENTF_RIGHTUP)
            elif btn == "middle":
                self._send_mouse_event(MOUSEEVENTF_MIDDLEUP)
        self._mouse_down_buttons.clear()

        # 2. Release keyboard keys
        for vk in list(self._pressed_keys):
            try:
                self._send_key_event(vk, key_up=True)
            except Exception:
                pass
        self._pressed_keys.clear()

    def _resolve_vk(self, key_name: str) -> int:
        norm = key_name.strip().lower()
        if norm in VK_MAP:
            return VK_MAP[norm]
        if len(norm) == 1 and norm.isalnum():
            return ord(norm.upper())
        raise InputExecutionError(f"Unknown or unmapped keyboard key name: '{key_name}'.")

    def _send_mouse_event(self, flags: int, data: int = 0) -> None:
        inp = INPUT(type=INPUT_MOUSE)
        inp.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=data, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send_inputs([inp])

    def _send_key_event(self, vk: int, key_up: bool) -> None:
        flags = KEYEVENTF_KEYUP if key_up else 0
        inp = INPUT(type=INPUT_KEYBOARD)
        inp.u.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
        self._send_inputs([inp])

    def _send_inputs(self, inputs: List[INPUT]) -> None:
        n = len(inputs)
        arr = (INPUT * n)(*inputs)
        sent = self.user32.SendInput(n, arr, ctypes.sizeof(INPUT))
        if sent != n:
            logger.debug(f"SendInput sent {sent}/{n} inputs.")
