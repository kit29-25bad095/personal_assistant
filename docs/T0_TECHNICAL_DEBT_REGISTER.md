# Phase T0: Consolidated Technical Debt & Risk Register

## 1. Overview

This register tracks all identified architectural limitations, security gaps, reliability risks, and technical debt uncovered during the Phase T0 Retrospective Closure Audit.

---

## 2. Risk & Debt Classification Matrix

| Issue ID | Category | Severity | Description | Affected Component | Risk / Consequence | Recommended Remediation | Status |
| :--- | :--- | :---: | :--- | :--- | :--- | :--- | :---: |
| **DEBT-001** | Test Isolation | **LOW** | Tests triggering `emergency_stop()` leave `safety_policy.is_emergency_stopped` asserted across assistant instances unless manually reset. | `jarvis.computer.safety_policy` | Subsequent tests or assistant calls log harmless "SafetyPolicy locked" notice. | Explicitly invoke `safety_policy.reset_emergency_stop()` in `assistant.stop()`. | **RESOLVED** |
| **DEBT-002** | Test Baseline | **LOW** | Initial Phase T0 baseline run records were not persisted to Git before Phase T1 was committed. | `docs/` | Historical pre-T1 commit cannot be independently verified via test logs. | Formally record `HISTORICAL BASELINE UNAVAILABLE` and anchor on verifiable 146-test suite. | **DOCUMENTED** |
| **DEBT-003** | AI Provider | **MEDIUM** | When local Ollama daemon is unreachable, `JarvisAssistant` falls back to `LocalRuleBasedProvider` (mock mode). | `jarvis.ai.local_provider` | Unconfigured or offline Ollama limits reasoning to regex-based intents. | Provide explicit GUI toast notification when running in offline mock fallback. | **TRACKED (T6+)** |
| **DEBT-004** | Computer Use | **MEDIUM** | Headless CI or locked Windows sessions cannot capture native GDI bitblt framebuffers. | `jarvis.computer.screenshot_service` | Visual observation degrades to generated dark slate placeholder PNG. | Retain placeholder fallback for headless environments; require unlocked interactive session for live control. | **VERIFIED** |
| **DEBT-005** | Security Policy | **LOW** | Allowed application names are configured via comma-delimited string in environment. | `jarvis.config` | Case sensitivity or malformed names could block legitimate app launching. | Normalized via `allowed_app_names` property in `JarvisConfig`. | **RESOLVED** |
| **DEBT-006** | Task Planning | **LOW** | Autonomous multi-step plan execution is not implemented in T5. | `jarvis.planner` | Plans can be generated, validated, and reviewed, but require Phase T6 engine to execute. | Implement durable autonomous task execution in Phase T6 as scheduled. | **PLANNED (T6)** |
