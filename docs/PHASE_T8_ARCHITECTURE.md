# PHASE T8 ARCHITECTURE SPECIFICATION
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T8 — Proactive Monitoring & Intelligence  
**Date:** December 1, 2026  

---

## 1. Subsystem Topology (`jarvis/monitoring/`)

```
+---------------------------------------------------------------------------------------------------+
|                                   UI & VOICE INTERFACES                                           |
|   +-----------------------------------------+     +-------------------------------------------+   |
|   | PySide6 Dashboard (monitoring_panel.py) |     | Voice / Chat (intent_router / nl_monitor) |   |
|   | - Live Metrics Bar (incl. UNAVAILABLE)  |     | - "Monitor my CPU", "What alerts do I    |   |
|   | - Monitor Editor & Lifecycle Controls   |     |   have?", "Explain this alert"            |   |
|   | - Alert Center + Advisory Analysis      |     | - Clarifies ambiguous targets/thresholds  |
|   +-----------------------------------------+     +-------------------------------------------+   |
+---------------------------------------------------------------------------------------------------+
                                                  |
                                                  v
+---------------------------------------------------------------------------------------------------+
|                                      MonitoringService                                            |
|  - create/edit/pause/resume/disable/delete monitors | ack/dismiss/explain alerts | start/stop     |
+---------------------------------------------------------------------------------------------------+
                                                  |
          +---------------------------------------+---------------------------------------+
          |                                       |                                       |
          v                                       v                                       v
+---------------------+                 +-------------------+                 +---------------------+
|  MonitoringEngine   |                 |   MonitorPolicy   |                 |  ProactiveAdvisor   |
| - Bounded Poll Loop |                 | - Max 40 monitors |                 | - Observed Facts vs |
| - T6/T7 Event Sub   |                 | - Min 2s sample   |                 |   Inferred Root     |
| - Backpressure Q    |                 | - App Opt-In +    |                 | - Optional T5 Plan  |
| - Exception Isol.   |                 |   Privacy Block   |                 |   (Review Only)     |
+---------------------+                 +-------------------+                 +---------------------+
          |                                                                               ^
          +------------------------+----------------------------+                         |
          |                        |                            |                         |
          v                        v                            v                         |
+-------------------+   +---------------------+    +-----------------------+              |
| SystemMetrics     |   | ProcessMonitor      |    | ConditionEvaluator    |              |
| - CPU, RAM, Disk  |   | - Opt-in apps only  |    | - Duration window     |              |
| - Battery, Uptime |   | - PID + create_time |    | - Hysteresis recovery |              |
| - Network Iface   |   | - Win32 WM_NULL hang|    | - Sensor unavailable  |              |
+-------------------+   +---------------------+    +-----------------------+              |
                                                                |                         |
                                                                v                         |
+-----------------------------------------------------------------------------------------+
|                 AlertManager -> AlertDeduplicator -> CooldownManager -> Notifier        |
|  - Dedup keys prevent alert storms | Quiet hours | Global rate limit + aggregation      |
|  - Local HUD, Companion & Voice notifications | Persisted recovery & dedup state        |
+-----------------------------------------------------------------------------------------+
                                                  |
                                                  v
+-----------------------------------------------------------------------------------------+
|                               MonitorRepository (SQLite WAL)                            |
|  - monitors | monitor_alerts (bounded retention) | monitor_dedup_state | monitor_events |
+-----------------------------------------------------------------------------------------+
```

---

## 2. Explicit State Machines

### 2.1 `MonitorState`
- `ACTIVE` ↔ `PAUSED` / `DISABLED`
- `ACTIVE` → `TRIGGERED` → `RECOVERING` → `ACTIVE`
- `ACTIVE` / `TRIGGERED` / `RECOVERING` → `ERROR` → `ACTIVE` / `PAUSED` / `DISABLED`

### 2.2 `AlertState`
- `DETECTED` → `PENDING_NOTIFICATION` → `NOTIFIED` → `ACKNOWLEDGED` / `RESOLVED` / `DISMISSED`
- `DETECTED` / `PENDING_NOTIFICATION` → `SUPPRESSED` → `RESOLVED` / `DISMISSED`
- Terminal states: `RESOLVED`, `DISMISSED`
