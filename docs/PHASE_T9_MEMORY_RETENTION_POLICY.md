# PHASE T9 MEMORY RETENTION & EXPIRATION POLICY
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T9 — Persistent Memory Evolution  

---

## 1. Category-Specific Retention Rules (`MemoryExpirationManager`)
| Category | Default Retention | Automated Sweep Action | Confirmed Record Rule |
| :--- | :--- | :--- | :--- |
| `TEMPORARY` | `memory_temp_ttl_hours` (24h default, configurable per entry) | Transitions to `EXPIRED` and deletes cached embedding | Expires according to explicit TTL |
| `EPISODIC` | `memory_episodic_archive_days` (90d default) | Transitions unconfirmed aged entries to `ARCHIVED` | Preserved if explicitly confirmed |
| `PROJECT` | Indefinite while project active | Manual archive/delete only | Never auto-deleted solely for age |
| `PROFILE` | Indefinite with user control | Manual edit/delete only | Protected from age purge |
| `PREFERENCE` | Indefinite with user control | Manual edit/delete/conflict resolution | Protected from silent overwrite |
| `PROCEDURAL` | Indefinite with user control | Manual archive/delete only | Protected from age purge |
| `TASK` | Linked to T6/T7 `source_ref` | Updated in-place on linked T6/T7 events | Historical ref retained |
| `RESTRICTED` | User-managed | Immediate hard delete on user request; never auto-promoted | Strict opt-in access |

## 2. Capacity Bounds
- Hard capacity guard: `MemoryPolicyConfig.max_memories = 5000` (configurable).
- Retention sweeps prune expired temporary embeddings immediately and log counts in `memory_audit_events`.
