# PHASE T11 UNIFIED SECURITY ARCHITECTURE
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T11 — Unified Security & Permissions Architecture  

---

## 1. Central Enforcement Topology (`jarvis/security/`)
```
AgentOrchestrator ──┐
ToolRegistry ───────┤
ExecutionAuthorizer ┼──▶ CentralAuthorizationService ──▶ SecurityPolicyEngine (Fail-Closed)
ScheduleDispatcher ─┤         │                            ├─ EmergencyStop Check
ComputerSafetyPolicy┤         │                            ├─ SessionSecurityManager
IntegrationAdapter ─┘         │                            ├─ Secret & Injection Guard
                              │                            ├─ UnifiedRiskClassifier
                              │                            ├─ SecurityPermissionManager
                              │                            └─ UnifiedApprovalManager
                              ▼
                     SecurityRepository (SQLite WAL: security_audit_chain w/ SHA-256 hash links)
```

## 2. Deterministic Policy Outcomes (`SecurityDecisionType`)
- `ALLOW`, `DENY`, `REQUIRE_APPROVAL`, `REQUIRE_REAUTHENTICATION`, `DEFER`, `EMERGENCY_STOP`.
- Fail-closed guarantees: disabling or raising inside `SecurityPolicyEngine` returns `DENY` (`FAIL_CLOSED_UNAVAILABLE` / `FAIL_CLOSED_EXCEPTION`), never allowing privileged actions through on error.
