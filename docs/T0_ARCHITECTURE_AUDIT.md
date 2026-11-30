# PHASE T0 ARCHITECTURE AUDIT
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Date:** November 30, 2026  

---

## 1. Architectural Overview & Component Map

The Personal J.A.R.V.I.S. codebase follows a clean, layered architectural pattern designed to isolate concerns, enforce security boundaries, and provide responsive asynchronous interactions on Windows 11.

```
+-----------------------------------------------------------------------------------+
|                                 USER INTERFACES                                   |
|   +---------------------------------------+   +-------------------------------+   |
|   |         PySide6 Companion UI          |   |     Voice Interaction I/O     |   |
|   |  - ArcReactorWidget (Vector HUD)      |   |  - AudioInputWorker (RMS/VAD) |   |
|   |  - JarvisCompanionWindow (HUD Overlay)|   |  - VoiceStateMachine (11 St.) |   |
|   |  - QuickActionTray (Fast Controls)    |   |  - SpeechRecognizer (Whisper) |   |
|   |  - CompanionStateManager              |   |  - SpeechSynthesizer (TTS)    |   |
|   +---------------------------------------+   +-------------------------------+   |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                             ORCHESTRATION & PLANNING                              |
|   +---------------------------------------+   +-------------------------------+   |
|   |            JarvisAssistant            |   |          TaskPlanner          |   |
|   |  - Facade coordinator                 |   |  - ObjectiveParser            |   |
|   |  - Mode transitions                   |   |  - PlanBuilder                |   |
|   |  - Session lifetime management        |   |  - DependencyResolver (DAG)   |   |
|   +---------------------------------------+   |  - PlanValidator              |   |
|                       |                       |  - Replanner                  |   |
|                       v                       +-------------------------------+   |
|   +---------------------------------------+                                       |
|   |           AgentOrchestrator           |<------------------+                   |
|   |  - Intent classification              |                   |                   |
|   |  - LLM synthesis (Ollama)             |                   |                   |
|   |  - Tool invocation coordination       |                   |                   |
|   +---------------------------------------+                   |                   |
+---------------------------------------------------------------|-------------------+
         |                                |                     |
         v                                v                     |
+----------------------------------+  +-------------------------|-------------------+
|         CONTEXT BUILDER          |  |                    TOOL REGISTRY            |
|  - System telemetry (CPU/RAM/Bat)|  |  - Tool definitions & validation            |
|  - Active window observation     |  |  - Schema generation                        |
|  - Conversational memory window  |  |  - Execution dispatch & permission check    |
|  - Overdue reminders retrieval   |  +---------------------------------------------+
+----------------------------------+         |                    |
                                             v                    v
+---------------------------------------------------+  +----------------------------+
|            COMPUTER-USE AUTOMATION                |  |    SERVICES & MEMORY       |
|  - ComputerController (Coordination facade)       |  |  - SQLiteDatabase (WAL)    |
|  - DesktopObserver (Win32 window monitor)         |  |  - NoteManager             |
|  - ScreenshotService (Bounded visual capture)     |  |  - ReminderScheduler       |
|  - InputController (Win32 mouse/keyboard)         |  |  - SecurityGate (2-Stage)  |
|  - UITargetResolver (Fuzzy UI element match)      |  |  - SystemMonitor           |
|  - ComputerSafetyPolicy (Bounds, rate limits)     |  |  - Standard Tools          |
|  - EmergencyStop (Global killswitch hook)         |  +----------------------------+
+---------------------------------------------------+
```

---

## 2. Deep Component Responsibilities

### 2.1 Core Services (`jarvis.core`)
- **`config.py`**: Holds configuration models (`JarvisConfig`, `CompanionConfig`, `ComputerSafetyPolicy`) with robust fallback defaults and dataclass immutability where applicable.
- **`assistant.py`**: Serves as the central high-level coordinator. Bridges user input (voice/text), routes requests through `AgentOrchestrator`, schedules reminders, queries memory, and communicates status back to the UI.
- **`models.py`**: Encapsulates common domain entities (`Message`, `CommandResult`, `ToolMetadata`, `Reminder`, `Note`).

### 2.2 Agent Architecture (`jarvis.agent`)
- **`orchestrator.py`**: Manages the conversational reasoning loop. Uses `ContextBuilder` to formulate the prompt, queries Ollama, detects tool invocation patterns or planner handoffs, executes validated tools via `ToolRegistry`, and produces the final synthesized response.
- **`registry.py`**: Acts as a decoupled tool catalog. Features strict validation of tool functions, auto-generation of metadata schemas, parameter type inspection, and permission enforcement.
- **`context.py`**: Gathers multi-modal real-time context: hardware load metrics (CPU, RAM, disk, battery), active window title/class, short-term conversational history, and active reminders.

### 2.3 Task Planner (`jarvis.planner`)
- **`TaskPlanner`**: Provides the top-level API for goal-oriented planning.
- **`ObjectiveParser`**: Categorizes user goals into structured intents (`APP_AUTOMATION`, `INSPECTION`, `FILE_ORGANIZATION`, `NOTE_TAKING`, `RESEARCH_WORKFLOW`, `REMINDER`).
- **`PlanBuilder`**: Translates classified objectives into concrete task nodes (`PlanTask`) with parameters and expected outputs.
- **`DependencyResolver`**: Validates the directed acyclic graph (DAG) of tasks, detects circular dependencies, computes topological sort order, and identifies parallel execution stages.
- **`PlanValidator`**: Checks pre-conditions, verifies required tool availability, evaluates overall plan risk, and ensures compliance with safety gates.
- **`Replanner`**: Dynamically adjusts existing plans upon task failure, inserting fallback tasks or pruning dependent tasks while preserving execution history.

### 2.4 Computer-Use Engine (`jarvis.computer`)
- **`ComputerController`**: Single point of entry for desktop interaction. Validates every command against `ComputerSafetyPolicy` and `SecurityGate` before touching physical input drivers.
- **`DesktopObserver` & `WindowManager`**: Uses `win32gui`, `win32process`, and `win32con` to enumerate top-level windows, track foreground focus, capture window geometry, and restore/minimize application frames.
- **`ScreenshotService`**: High-performance visual capture with bounding rectangle clipping and downscaling to reduce memory pressure.
- **`InputController`**: Low-level mouse movement, clicking, dragging, typing, and key combination presses via Win32 `SendInput` / `ctypes` simulation.
- **`UITargetResolver`**: Heuristic element location matching by title, class name, role, or coordinate proximity.
- **`EmergencyStop`**: Instantly halts all ongoing automation routines via a global escape hook or software interrupt.

### 2.5 Voice Pipeline (`jarvis.voice`)
- **`VoiceStateMachine`**: Eliminates race conditions with an explicit 11-state transition model (`UNINITIALIZED`, `IDLE`, `WAKE_WORD_LISTENING`, `WAKE_WORD_DETECTED`, `LISTENING`, `VAD_ACTIVE`, `TRANSCRIBING`, `PROCESSING`, `SPEAKING`, `MUTED`, `ERROR`).
- **`AudioInputWorker`**: Captures mic input in chunks, calculates RMS amplitude for UI reactivity, performs voice activity detection (VAD), and pushes audio to bounded queues.
- **`SpeechRecognizer`**: Manages local Faster-Whisper inference with fallback and multilingual support (English, Tanglish, Hinglish targets).
- **`SpeechSynthesizer`**: Wraps `pyttsx3` with an asynchronous worker thread, supporting clean interruption and cancellation.

### 2.6 Persistence & Automation (`jarvis.memory`, `jarvis.automation`)
- **`database.py`**: SQLite database configured with Write-Ahead Logging (`PRAGMA journal_mode=WAL`) and thread-safe connection pooling for zero-lock contention.
- **`notes.py`**: Note creation, tag querying, searching, and archival.
- **`reminders.py`**: Atomic reminder polling, background scheduling, and automatic overdue reminder recovery upon startup.
- **`permissions.py`**: Two-stage affirmative confirmation gate for sensitive system actions.
- **`system.py`**: Hardware telemetry polling via `psutil`.

---

## 3. Threading Model and Asynchrony

To guarantee that the PySide6 UI thread never drops below 60 FPS:
1. **Audio Capture:** Runs on an independent QThread (`AudioInputWorker`), emitting RMS signals via Qt signals.
2. **Speech Transcription:** Executed in background worker threads without blocking audio capture.
3. **Speech Synthesis:** Operates in an asynchronous queue worker with cooperative cancellation flags.
4. **Desktop Automation:** Multi-step plans run in worker threads, communicating progress through Qt signals/events while monitoring the `EmergencyStop` event.
5. **Database Access:** Managed with connection per thread or thread-safe transaction locks with SQLite WAL.

---

## 4. Modularity and Coupling Assessment

- **Coupling Rating:** Low to Moderate (Well-Decoupled).
- **Component Cohesion:** High.
- **Cross-Layer Dependencies:**
  - `jarvis.core` does not depend on `jarvis.ui`.
  - `jarvis.agent` interacts with tools through abstract `ToolRegistry` interfaces.
  - `jarvis.computer` does not import `jarvis.ui`, ensuring automation can run headlessly.
  - `jarvis.planner` outputs pure data structures (`Plan`, `PlanTask`) independent of execution engine.
