# Phase T12 — Lifecycle, Recovery & Startup/Shutdown Semantics

## 1. Canonical Lifecycle State Machine (`jarvis/core/lifecycle.py`)

`LifecycleTracker` enforces explicit thread-safe transitions:

- `INITIALIZING`: Subsystem constructors running inside `JarvisAssistant.__init__`.
- `READY`: All core subsystems wired cleanly; `process()`, `plan()`, and `execute_plan()` enabled.
- `DEGRADED`: Optional external services (Ollama, STT engine, cloud keys) unavailable; rule-based/FTS5 offline mode active.
- `STOPPING`: Shutdown initiated under `_stop_lock`; new `process()`, `plan()`, and `execute_plan()` requests are cleanly rejected (`action_executed="lifecycle_rejected"` / `RuntimeError`).
- `STOPPED`: Terminal idempotent state; subsequent calls to `assistant.stop()` return immediately without error or duplicate hardware/thread cleanup.

## 2. Ordered Shutdown Sequence (`JarvisAssistant.stop`)

1. `IntegrationService.stop(timeout=3.0)` — halts worker pools and integration adapter background activity.
2. `MemoryService.stop(timeout=3.0)` — stops background memory maintenance/archiving.
3. `MonitoringService.stop(timeout=3.0)` — halts proactive condition polling and event workers.
4. `SchedulerService.stop(timeout=3.0)` & `ReminderScheduler.stop()` — halts due-schedule dispatching safely.
5. `ExecutionManager.stop(timeout=2.0)` — pauses active `ExecutionEngine` instances and joins running async task threads.
6. `AudioInputWorker.stop_recording()` & `SpeechSynthesizer.stop_speaking()` & `VoiceStateMachine.force_state(VoiceState.IDLE)`.
7. `ComputerController.emergency_stop()` & `ScreenshotService.cleanup_all()`.
8. Transitions `LifecycleTracker` to `LifecycleState.STOPPED` inside `finally`.

## 3. Single-Instance Guard & Clean Exit

- `SingleInstanceGuard` (`data/jarvis.instance.lock`) uses non-blocking OS-level file locking (`msvcrt.locking` on Windows, `fcntl.flock` on POSIX) so accidental double-launches of the desktop GUI exit cleanly with message unless `--allow-multiple` is passed.
- `main.py` wraps all modes (`--check`, `--query`, `--cli`, `--gui`) in `try ... finally: assistant.stop()` (and `instance_guard.release()`).
- Both `JarvisMainWindow.closeEvent` and `JarvisCompanionWindow.closeEvent` unregister their registered notification callbacks (`assistant.unregister_notification_listener`) before calling idempotent `assistant.stop()`.

## 4. Crash & Restart Recovery Continuity

- `ExecutionManager.__init__` invokes `recover_interrupted_tasks()` at startup to reconcile previously interrupted `RUNNING` tasks rather than leaving orphaned active states.
- `SchedulerEngine.start()` invokes `recover_on_startup()` to reconcile interrupted occurrences and apply configured `MissedRunPolicyType` rules (`SKIP_MISSED`, `RUN_ONCE_AFTER_MISSED`, `CATCH_UP_BOUNDED`).
- `MonitoringService` reloads persisted monitor rules from SQLite WAL storage cleanly across restarts.
