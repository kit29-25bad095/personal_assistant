# PHASE T8 SECURITY REVIEW & GOVERNANCE
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T8 — Proactive Monitoring & Intelligence  
**Date:** December 1, 2026  

---

## 1. Security Boundary Enforcement

1. **Monitoring Is Not Authorization:** Detecting an alert condition never authorizes process termination, file deletion, system reboot, shell commands, or bypassing T5/T6 approval gates.
2. **Process Control Boundaries:** `ProcessMonitor` uses read-only `psutil.process_iter` and non-destructive Win32 `WM_NULL` (`SendMessageTimeoutW`) probes; no termination/kill APIs exist in `jarvis/monitoring/`.
3. **AI Boundary Containment:** `ProactiveAdvisor` outputs strictly read-only `AdvisorySuggestion` objects with `is_advisory_only=True`. Even under `PREPARE_PLAN_FOR_REVIEW`, plans pass T5 `TaskPlanner` & `PlanValidator` and await user confirmation—never auto-dispatched to T6.
4. **Prohibited Objectives & Metrics:** `MonitorPolicy` blocks destructive instructions (`shutdown`, `format`, `kill process`, `disable defender`, `dump credentials`) and rejects unauthorized custom metrics (`keystrokes_per_minute`, etc.).
5. **EmergencyStop Precedence:** `MonitoringEngine.tick()` checks `EmergencyStop.is_stopped()` at entry; active halts immediately pause all monitoring evaluation.
6. **Event Redaction:** All event metadata and alert records pass through `redact_sensitive_data()` before SQLite commit.
