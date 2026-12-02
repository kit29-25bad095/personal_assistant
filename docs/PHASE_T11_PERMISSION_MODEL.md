# PHASE T11 PERMISSION MODEL
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T11 — Unified Security & Permissions Architecture  

---

## 1. Five-Tier Unified Risk Taxonomy (`UnifiedRiskLevel`)
1. `READ_ONLY`: System vitals, approved directory listing, memory search, integration health.
2. `LOW`: Note creation, approved folder creation, allowlisted app launch.
3. `MEDIUM`: Approved file moves, settings updates, UI input click/type (escalated if payload dangerous).
4. `HIGH`: File deletion (`fs_delete`), memory deletion (`forget_memory`/`memory_delete`), external side effects, closing apps, disconnecting integrations, unrecognized/unknown operations.
5. `CRITICAL`: OS shutdown/restart, memory wipe, system cache purge, credential/policy mutations, wildcard bulk deletions, destructive shell payloads.

## 2. Session & Background Scope Isolation
- `SecurityPermissionManager` distinguishes interactive session grants (`allow_background=False`) from explicitly approved background grants (`allow_background=True`), with optional temporary TTL expiration and instant revocation.
- `monitoring_advisory` subjects (T8) are blocked from executing `MEDIUM`, `HIGH`, or `CRITICAL` operations automatically.
