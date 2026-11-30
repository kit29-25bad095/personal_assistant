# J.A.R.V.I.S. — Phase T2: Desktop Companion Evolution Architecture Notes

**Document Status:** Approved Architecture Plan  
**Target Subsystem:** Desktop Companion UI & State Engine (`jarvis/ui/`)  
**Base Test Baseline:** 69 passing unit tests  

---

## 1. Executive Summary

Phase T2 evolves the existing Arc Reactor HUD from a single monolithic window into a dual-mode, persistent desktop AI companion:
1. **Compact Floating Companion (`JarvisCompanionWindow`)**: A lightweight, frameless, draggable, transparent holographic desktop widget displaying the Arc Reactor core, state pill, and expandable Quick Action Tray.
2. **Expanded Holographic HUD (`JarvisMainWindow`)**: The full multi-panel diagnostic interface with chat history, vitals, and conversation scroll area.
3. **Seamless Mode Toggle**: Users can toggle effortlessly between the compact companion and the full HUD without restarting or losing state.

All state transitions are strictly governed by a centralized, thread-safe, 9-state companion state machine reflecting genuine assistant events.

---

## 2. Companion State Machine Architecture

### 2.1 State Definitions (`CompanionState`)
The controller defines 9 explicit states:
- `IDLE`: Normal standby state, ready for user interaction.
- `LISTENING`: Active microphone listening for speech or wake-word.
- `THINKING`: Assistant query processing, intent routing, or LLM reasoning.
- `WORKING`: Executing approved tools or background operations.
- `SPEAKING`: Text-to-speech audio synthesis actively playing.
- `ALERT`: Urgent alert (e.g. overdue reminder, system warning).
- `WAITING_FOR_APPROVAL`: Security confirmation gate active, awaiting user confirmation.
- `ERROR`: Failure or execution error encountered.
- `SLEEPING`: Low-power minimized or dormant state.

### 2.2 State Transition Matrix
```
IDLE <--> LISTENING <--> THINKING <--> WORKING <--> SPEAKING <--> IDLE
  |           |            |             |              |
  +-----------+------------+-------------+--------------+
                           |
                     WAITING_FOR_APPROVAL <--> WORKING / IDLE
                           |
                         ALERT <--> IDLE
                           |
                         ERROR <--> IDLE
                           |
                        SLEEPING <--> IDLE
```
- **Thread Safety:** State transitions invoked from background threads (e.g. audio worker, scheduler, synthesizer) emit Qt Signals to the main thread, eliminating thread-affinity violations.
- **State Restoration:** Temporary states (`ALERT`, `ERROR`) revert to `IDLE` after configurable timeouts unless a persistent state is active.

---

## 3. Visual Treatment & Arc Reactor Evolution

The vector-drawn `ArcReactorWidget` is extended to support distinct visual treatments for each state:

| State | Primary Color | Secondary Color | Animation Behavior |
| :--- | :--- | :--- | :--- |
| `IDLE` | Cyan (`#00e5ff`) | Dim Cyan (`#005577`) | Slow rotation (1.2 deg/tick), calm breathing pulse |
| `LISTENING` | Emerald Green (`#00e676`) | Soft Green (`#004d26`) | Concentric acoustic rings, responsive to voice state |
| `THINKING` | Gold / Amber (`#ffb300`) | Deep Gold (`#ff8f00`) | Rapid counter-rotating segmented rings (3.5 deg/tick) |
| `WORKING` | Deep Cyan (`#00b0ff`) | Electric Blue (`#2979ff`) | Rhythmic stepping segmented rotation |
| `SPEAKING` | Electric Cyan (`#00e5ff`) | White Glow (`#ffffff`) | Dynamic harmonic amplitude oscillation |
| `ALERT` | Orange / Coral (`#ff6d00`) | Deep Red (`#bf360c`) | Pulsing outer beacon brackets |
| `WAITING_FOR_APPROVAL`| Crimson Alert (`#ff1744`)| Dark Red (`#8a0000`) | Pulsing warning brackets, paused rotation, hazard halo |
| `ERROR` | Glitch Coral (`#ff3d00`) | Maroon (`#4a1010`) | Asymmetric static ring, staccato pulse |
| `SLEEPING` | Very Dim Teal (`#003344`) | Charcoal (`#06090e`) | 0.25x speed drift, low-energy core glow |

### CPU & Motion Optimization
- Animation QTimer automatically pauses when the widget is hidden or minimized (`setVisible(False)`, `hideEvent`).
- Supports `reduced_motion` configuration: disables rotation and renders static vector geometry with subtle glow.

---

## 4. Floating Companion Window Design

### 4.1 Window Attributes
- Frameless window: `Qt.FramelessWindowHint | Qt.WindowSystemMenuHint`
- Transparent background: `setAttribute(Qt.WA_TranslucentBackground, True)`
- Non-activating focus: Avoids stealing keyboard focus when showing alerts.
- Drag-and-drop movement with mouse tracking.
- Position persistence: Saved in SQLite settings via `MemoryRepository`.
- Monitor-aware clamping: Verifies coordinates against `QGuiApplication.screens()` geometry on startup.

### 4.2 Quick Action Tray
Accessible via hover or toggle button on the companion:
1. **Mic Toggle** (Listening ON/OFF)
2. **Silence Speech** (Stops TTS instantly)
3. **System Vitals** (Telemetry popup)
4. **Quick Notes** (View/create notes)
5. **Reminders** (View pending reminders)
6. **Expand to Full HUD** (Opens full holographic chat interface)
7. **Settings** (Settings dialog)
8. **Emergency Abort** (Silences speech and cancels pending actions)

---

## 5. Implementation Roadmap for Phase T2
- **Step 1:** Create `jarvis/ui/companion_state.py` (State enum, StateManager with Qt signals and transition logic).
- **Step 2:** Evolve `jarvis/ui/hud_widget.py` to support all 9 states and performance optimizations.
- **Step 3:** Create `jarvis/ui/companion_window.py` (Floating companion with drag, clamping, tray, and state binding).
- **Step 4:** Integrate with `JarvisMainWindow` and `JarvisAssistant`.
- **Step 5:** Write comprehensive unit and integration tests (`tests/test_companion_state.py`, `tests/test_companion_window.py`).
- **Step 6:** Execute regression test suite (verifying $\ge 69$ tests passing).
- **Step 7:** Compile Phase T2 reports and closure deliverables.
