# PHASE T9 PERSISTENT MEMORY ARCHITECTURE
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T9 — Persistent Memory Evolution  

---

## 1. Architectural Overview
Phase T9 extends `jarvis/memory/` modularly inside the existing SQLite WAL `DatabaseManager` (`data/jarvis.db`) while keeping `MemoryRepository` backward compatible for T0–T8 features (`notes`, `conversations`, `reminders`, `settings`, `audit_log`).

```
JarvisAssistant / UI / Orchestrator / ToolRegistry
                     │
                     ▼
              MemoryService (jarvis/memory/memory_service.py)
        ┌────────────┼────────────┬──────────────┬───────────────┐
        ▼            ▼            ▼              ▼               ▼
 MemoryExtractor  MemoryRetriever MemoryConsolidator ExpirationMgr Portability
 (Classifier +    (FTS5 + Lexical + (Dedup + Links +  (TTL + Archival (Export/
  Policy Checks)   Local Ollama Emb) Project Summary)  + Cleanup)     Import)
        │            │            │              │               │
        └────────────┴────────────┴──────┬───────┴───────────────┘
                                         ▼
                 StructuredMemoryRepository (jarvis/memory/memory_repository.py)
                    ├─ memories (indexed taxonomy, provenance, versioning)
                    ├─ memories_fts (SQLite FTS5 virtual table)
                    ├─ memory_versions (immutable history snapshots)
                    ├─ memory_conflicts (confirmed fact protection)
                    ├─ memory_embeddings (local float32 BLOB cache)
                    └─ memory_audit_events (redacted audit log)
```

---

## 2. Memory Taxonomy (`MemoryCategory`)
- `PROFILE`: Long-term personal facts/work context (consent & privacy governed).
- `PREFERENCE`:Formatting, response length, workflow preferences.
- `PROJECT`: Architecture, stack, milestones, blockers, decisions grouped by `project_id`.
- `EPISODIC`: Observed events, troubleshooting outcomes, monitoring summaries.
- `TASK`: Task references and outcomes linked to authoritative T6/T7 IDs (`source_ref="t6:<id>"` / `"t7:<id>"`).
- `PROCEDURAL`: User-approved workflows/runbooks (still gated by T4/T5/T6 authorization).
- `TEMPORARY`: Session/short-lived entries with explicit UTC `expires_at`.
- `RESTRICTED`: Sensitive entries requiring explicit user consent; excluded from default search and default export.

---

## 3. Provenance & Grounded Confidence
Confidence is deterministically anchored to `SourceType` and `ConfirmationStatus` (`jarvis/memory/memory_provenance.py`), preventing AI models from inflating confidence on speculative inferences (`AI_INFERENCE <= 0.55`, `AI_SUMMARY <= 0.68`, `USER_CONFIRMED = 0.98`). Every retrieved record displays an explicit provenance badge (`CONFIRMED`, `USER-STATED`, `OBSERVED`, `IMPORTED NOTE`, `AI SUMMARY (UNCONFIRMED)`, `AI INFERENCE (UNCONFIRMED)`).
