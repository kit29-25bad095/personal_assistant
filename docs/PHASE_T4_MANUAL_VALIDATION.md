# Phase T4: Windows Desktop Manual Validation Checklist

## 1. Scope & Objective

While automated unit tests verify subsystem boundaries, coordinate math, and mock execution flows, this checklist provides the manual verification protocol for testing live Windows desktop interactions on an interactive user session.

---

## 2. Desktop Observation & Screenshots

- [ ] **Live Fullscreen Screenshot**:
  - Run `assistant.computer.capture_screenshot()`.
  - Verify that the resulting PNG file opens cleanly in Windows Photos and matches the visible desktop.
- [ ] **Multi-Monitor Layout**:
  - Run `assistant.computer.get_displays()`.
  - Verify reported monitor counts and resolutions match Windows Display Settings.
- [ ] **Active Window Inspection**:
  - Focus Notepad or Calculator.
  - Run `assistant.computer.get_active_window()`.
  - Confirm the title, HWND, and window bounds correspond to the active application.

---

## 3. Input Synthesis & Window Control

- [ ] **Window Focus**:
  - Minimize Notepad.
  - Execute `assistant.computer.focus_window("Notepad")`.
  - Verify Notepad is un-minimized and brought to the foreground.
- [ ] **Cursor Positioning**:
  - Execute `assistant.computer.move_cursor(500, 300)`.
  - Confirm the physical mouse cursor moves to $(500, 300)$.
- [ ] **Text Typing**:
  - Focus an empty Notepad window.
  - Execute `assistant.computer.type_text("Hello from JARVIS Computer-Use Engine")`.
  - Verify the text appears in Notepad without missing keystrokes.
- [ ] **Key Combinations**:
  - In Notepad, execute `assistant.computer.press_combination(["ctrl", "a"])`.
  - Verify all text is selected.

---

## 4. Emergency Stop & Safety Guardrails

- [ ] **Companion Tray Emergency Stop**:
  - Open the Quick Action Tray in the floating companion window.
  - Click the Emergency Stop button (`🛑`).
  - Verify that `assistant.computer.safety_policy.is_emergency_stopped` is `True`.
  - Verify that subsequent click/type commands are rejected with an authorization error.
- [ ] **Prohibited Sequence Rejection**:
  - Attempt `assistant.computer.press_combination(["ctrl", "alt", "delete"])`.
  - Verify the action is rejected immediately without locking the computer.
