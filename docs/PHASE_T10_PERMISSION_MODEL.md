# PHASE T10 PERMISSION & APPROVAL MODEL
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T10 — Tool Ecosystem & Integrations  

---

## 1. Dual-Layer Authorization
1. **Integration & Capability Scopes (`APPROVED_PERMISSIONS`):**
   - `READ_ONLY`: `apps.discover`, `apps.status`, `files.list`, `files.read`, `system.read`, `service.health`, `external.read`
   - `LOW`: `apps.launch`, `files.write`, `files.mkdir`
   - `MEDIUM`: `files.move`, `service.trigger`, `external.write`
   - `HIGH` / `CRITICAL`: `apps.close`, `files.delete`, `external.delete`, `external.message`
2. **Bound Single-Use Approvals (`BoundApproval`):**
   - Required whenever `capability.requires_approval=True` or `risk_level in {HIGH, CRITICAL}`.
   - SHA-256 hash locks approval to `(integration_id, tool_id, action, arguments, session_id, user_identity)` with finite TTL (`120s` default) and immediate single-use consumption (`consumed=True`).
   - Natural-language `integration_disconnect` also gates credential teardown through existing `SecurityGate` confirmation (`requires_confirmation=True`).
