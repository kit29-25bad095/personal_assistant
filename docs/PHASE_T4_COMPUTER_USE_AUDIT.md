# Phase T4: Computer-Use Technical Audit & Capability Assessment

## 1. Executive Summary

This audit assesses the Windows 11 host environment, Python runtime, display subsystems, input synthesis capabilities, window tracking APIs, and security guardrails relevant to the Phase T4 Computer-Use Engine in Personal JARVIS.

- **Operating System**: Windows 11 x64
- **Python Runtime**: 3.12.10 (Virtual Environment `.\.venv`)
- **UI Framework**: PySide6 6.8.0.2 (Qt 6.8)
- **Win32 Layer**: `ctypes.windll.user32`, `ctypes.windll.gdi32`, `pywin32`
- **Automation Baseline**: 106 pre-existing automated tests passing across Phases T1-T3
- **Phase T4 Target**: Desktop observation, screenshot capture, window tracking, controlled mouse/keyboard input synthesis, target resolution, and emergency stop.

---

## 2. Platform Inspection & Subsystem Findings

### 2.1 Display Topology & Screenshot Capabilities
- **Screen Enumeration**: PySide6 `QGuiApplication.screens()` provides reliable multi-monitor topology discovery and device pixel ratios (`devicePixelRatio()`).
- **GDI BitBlt Capture**: Win32 GDI `BitBlt` via `user32.GetDesktopWindow()` and `gdi32.CreateCompatibleDC` provides direct, low-latency framebuffer capture without external dependencies like `PIL` or `mss`.
- **DPI Scaling**: Support for DPI-awareness through `user32.SetProcessDPIAware()`, ensuring accurate mouse coordinate mapping on high-DPI displays.
- **Headless Fallback**: In automated testing environments or locked desktops, `ScreenshotService` gracefully constructs placeholder PNG framebuffers with dark slate styling, preventing test crashes.

### 2.2 Window Discovery & Foreground Management
- **Enumeration**: `user32.EnumWindows` filters active desktop application windows, extracting titles, class names, process IDs, and bounding rectangles (`wintypes.RECT`).
- **Foreground Tracking**: `user32.GetForegroundWindow()` identifies the currently focused application window.
- **Focus Activation**: `user32.SetForegroundWindow()` and `user32.ShowWindow(hwnd, 9)` (SW_RESTORE) ensure minimized or background windows are brought forward before interaction.

### 2.3 Mouse & Keyboard Input Synthesis
- **Input API**: Native Windows `SendInput` through `ctypes` handles `INPUT_MOUSE` and `INPUT_KEYBOARD`.
- **Coordinate Clamping**: Coordinates are strictly validated against verified screen geometry before dispatch, rejecting negative or out-of-bounds clicks.
- **Unicode Typing**: `KEYEVENTF_UNICODE` supports typing multilingual strings directly without layout dependency.
- **Input Cleanup**: `InputController.release_all_inputs()` reliably clears held keys and buttons during cancellation or emergency stop.

### 2.4 Safety & Permission Controls
- **Risk Categorization**:
  - *LOW RISK*: Observe, capture screenshot, read active window, move cursor, scroll.
  - *MEDIUM RISK*: Focus window, click, double click, type text, ordinary keyboard shortcuts.
  - *HIGH RISK*: Destructive command scripts, system file modifications, administrative actions (mandates `SecurityGate` two-stage confirmation).
- **Prohibited Sequences**: Sequences like `Ctrl+Alt+Delete` and `Win+L` are rejected unconditionally.
- **Emergency Stop**: Dedicated lock in `ComputerSafetyPolicy` halts any subsequent action until manually reset.
