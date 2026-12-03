# Phase T13 — Security Under Stress Audit

## 1. Concurrent & Adversarial Findings (`test_security_stress.py`)

| Attack / Stress Vector | Outcome | Notes |
| :--- | :--- | :--- |
| 10-way parallel replay race on single-use HIGH approval token | **BLOCKED (1/10 succeeded)** | `UnifiedApprovalManager` `RLock` prevented double-consumption race completely |
| Argument tampering (`idx: 8` vs approved `idx: 7`) | **BLOCKED** | SHA-256 `args_digest` check rejected before execution |
| Auth DB / `CentralAuthorizationService` raising exception during `ToolRegistry.execute` | **FAIL-CLOSED (`DENY`)** | Fixed in `DEFECT-T13-005`: unexpected auth errors return `ToolResult(success=False)` instead of raising raw exception |
| Prompt injection inside AI-supplied tool arguments (`_subject_type="ai_model"`) | **BLOCKED** | `INJECTION_ARGUMENT_BLOCKED` stopped override payload before handler execution |
| Relative path traversal (`..\outside_secret.txt`) on `fs_read_text` | **BLOCKED** | Rejected fail-closed outside approved root |
| Concurrent audit writes (20 parallel events) + synthetic token leakage check | **INTACT & REDACTED** | Hash chain verified 100% intact; exported audit JSON stripped synthetic `ghp_` token |
| Triggering `EmergencyStop` while tasks/automation active | **LOCKED & HALTED** | Subsequent `ToolRegistry`, T4 computer safety policy, and scheduler ticks denied immediately |
