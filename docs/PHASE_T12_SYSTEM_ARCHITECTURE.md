# Phase T12 — Integrated System Architecture

## 1. Unified Architecture Overview

Phase T12 consolidates all Personal J.A.R.V.I.S. subsystems (Phases T0–T11) under one coherent runtime topology coordinated by `JarvisAssistant` (`jarvis/core/assistant.py`), supervised by `LifecycleTracker` and `SingleInstanceGuard` (`jarvis/core/lifecycle.py`), and gated fail-closed through `CentralAuthorizationService` (`jarvis/security/authorization_service.py`) and `EmergencyStop` (`jarvis/computer/emergency_stop.py`).

```
+-------------------------------------------------------------------+
|                   Entrypoints (main.py / PySide6)                 |
|  SingleInstanceGuard (--allow-multiple) | CLI (--check/--query)   |
|  JarvisMainWindow  <--->  JarvisCompanionWindow (+ActionTray)     |
|  Unified System Diagnostics Tab (SecurityCenterDialog Tab 4)      |
+---------------------------------+---------------------------------+
                                  |
                                  v
+-------------------------------------------------------------------+
|         JarvisAssistant + LifecycleTracker + CorrelationScope     |
|   States: INITIALIZING -> READY <-> DEGRADED -> STOPPING -> STOPPED|
+-------------------------------------------------------------------+
        |                 |                    |               |
        v                 v                    v               v
  [T3 Voice & NLU]  [T1/T2 Orchestrator]  [T5 Planner]   [T11 Security]
  Wake / STT / TTS  ContextBuilder (T9)   TaskPlanner    PolicyEngine
  VoiceStateMachine Providers (Ollama /                  ApprovalTokens
                    Groq / OpenAI / Mock)                AuditHashChain
        |                 |                    |               ^
        v                 v                    v               |
  [T4 Computer]     [T10 Integrations]    [T6 Execution]-------+
  SafetyPolicy <====== EmergencyStop =====> ExecutionManager    |
  (Bidirectional)   LocalFS / Apps / Win   ExecutionAuthorizer  |
                    REST / n8n (off)            ^               |
                                                |               |
                    [T8 Monitoring] <---- [T7 Scheduler]--------+
                    System / App / Exec   SchedulerService
                    NotificationDispatcher -> HUD / Companion UI
```

## 2. Key Cross-Subsystem Ownership & Boundaries

- **Single Coordinator (`JarvisAssistant`):** Initializes database, memory, security, voice, providers, planner, execution manager, scheduler, monitoring, integrations, and orchestrator in deterministic dependency order.
- **Unified Authorization (`CentralAuthorizationService`):** Owns `SecurityPolicyEngine`, `UnifiedRiskClassifier`, `UnifiedApprovalManager`, `SecurityPermissionManager`, `SessionSecurityManager`, and SHA-256 hash-chained `SecurityRepository`. Enforces policy across `ToolRegistry`, `ExecutionAuthorizer`, `ScheduleDispatcher`, `IntegrationExecutionAdapter`, and `ComputerSafetyPolicy`.
- **Unified Emergency Stop:** `assistant.emergency_stop` checks `computer.safety_policy.is_emergency_stopped` and propagates triggers directly back into `computer.emergency_stop()`, ensuring bidirectional lock across T4, T6, T7, T8, T10, and T11.
- **Session Context & Provenance:** `AgentOrchestrator.process()` passes `session_id` into `ContextBuilder.assemble_context()`, which enforces XML escaping and `<retrieved_persistent_memory>` untrusted data boundaries.
- **Observable Diagnostics:** `collect_system_diagnostics()` computes a consolidated read-only health matrix rendered in CLI (`main.py --check`) and PySide6 UI (`SecurityCenterDialog -> System Diagnostics`).
