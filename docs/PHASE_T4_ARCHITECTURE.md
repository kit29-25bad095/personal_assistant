# Phase T4: Computer-Use Architecture & Specification

## 1. Architectural Overview

Phase T4 integrates desktop observation, window management, target resolution, and input execution into a modular, testable subsystem under `jarvis/computer/`.

```
+-----------------------------------------------------------------------------------------+
|                                    USER REQUEST                                         |
|                       (Voice / Text / Companion Quick Tray)                             |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                    AgentOrchestrator & ToolRegistry (Phase T1)                          |
|  - desktop_observe, desktop_screenshot, desktop_get_active_window,                      |
|    desktop_list_windows, desktop_focus_window, desktop_move_cursor,                     |
|    desktop_click, desktop_double_click, desktop_scroll, desktop_type_text,               |
|    desktop_press_key, desktop_press_combination, desktop_stop_automation                |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                                   ComputerController                                    |
|                  (Unified Facade for Desktop Automation Subsystems)                     |
+-----------------------------------------------------------------------------------------+
       |                         |                           |                         |
       v                         v                           v                         v
+--------------+       +-------------------+       +-------------------+       +---------------+
|   Desktop    |       |   WindowManager   |       | UITargetResolver  |       | InputCtrl     |
|   Observer   |       |  (Win32 Enum/     |       | (Bounds, Center,  |       | (SendInput,   |
| (QScreen/GDI)|       |   SetForeground)  |       |  Freshness Check) |       |  Safe Cleanup)|
+--------------+       +-------------------+       +-------------------+       +---------------+
                                 |                           |                         |
                                 +-------------+-------------+                         |
                                               |                                       |
                                               v                                       v
                               +---------------------------------------------------------------+
                               |                        ActionExecutor                         |
                               |  1. Transition to OBSERVING / TARGET_RESOLUTION               |
                               |  2. Evaluate ComputerSafetyPolicy (Risk Tiers)                |
                               |  3. Dispatch validated action via InputController             |
                               |  4. Verify outcome via ActionVerifier                         |
                               |  5. Return ComputerActionResult with Evidence                 |
                               +---------------------------------------------------------------+
                                                               |
                                                               v
                               +---------------------------------------------------------------+
                               |                     AutomationStateMachine                    |
                               |      IDLE -> OBSERVING -> EXECUTING -> VERIFYING -> IDLE      |
                               |                 (Emergency Stop -> CANCELLED)                 |
                               +---------------------------------------------------------------+
```

---

## 2. Core Subsystems

### 2.1 ComputerController (`jarvis/computer/computer_controller.py`)
Provides the unified public facade for all desktop automation and observation capabilities. Integrates with existing `SecurityGate` and application allowlists without bypassing confirmation mechanisms.

### 2.2 DesktopObserver & ScreenshotService (`desktop_observer.py`, `screenshot_service.py`)
- Aggregates multi-display layout, visible windows, and active foreground window into an immutable `DesktopObservation`.
- Manages screenshot lifecycle and enforces retention pruning (`max_retained=15`) in temporary storage.

### 2.3 WindowManager (`jarvis/computer/window_manager.py`)
- Employs native `EnumWindows` and `GetForegroundWindow` via `ctypes`.
- Resolves window titles, PIDs, class names, and bounding boxes.
- Restores and foregrounds windows safely before input delivery.

### 2.4 InputController (`jarvis/computer/input_controller.py`)
- Dispatches synthesized mouse movements, clicks, double-clicks, and wheel scrolling via `SendInput`.
- Types arbitrary Unicode text strings without keyboard layout limitations.
- Enforces screen bounds validation, rejecting out-of-bounds clicks before dispatch.
- Provides `release_all_inputs()` to safely unstick held buttons/keys during cancellation.

### 2.5 UITargetResolver (`jarvis/computer/ui_target_resolver.py`)
- Resolves semantic targets and window coordinates into actionable `UITarget` structures with calculated center points.
- Enforces staleness timeouts ($30.0\text{s}$) to avoid acting on outdated screenshots.

### 2.6 ComputerSafetyPolicy (`jarvis/computer/safety_policy.py`)
- Tiers operations into `LOW`, `MEDIUM`, and `HIGH` risk levels.
- Rejects prohibited key sequences (`Ctrl+Alt+Delete`, `Win+L`).
- Locks the engine upon emergency stop until manually cleared.

### 2.7 ActionVerifier (`jarvis/computer/action_verifier.py`)
- Compares prior and subsequent `DesktopObservation` states to generate verification evidence.
- Verifies window foreground changes, cursor coordinates, and character counts.
