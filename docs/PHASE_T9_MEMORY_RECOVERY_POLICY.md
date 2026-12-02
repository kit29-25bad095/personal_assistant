# PHASE T9 RECOVERY & RESTART POLICY
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T9 — Persistent Memory Evolution  

---

## 1. Crash & Restart Resilience
- **SQLite WAL Durability:** All memory tables (`memories`, `memories_fts`, `memory_versions`, `memory_conflicts`, `memory_embeddings`, `memory_audit_events`) run inside `DatabaseManager` with `PRAGMA journal_mode = WAL;` and `PRAGMA foreign_keys = ON;`.
- **Idempotent Initialization:** On startup, `MemoryService.start()` initializes tables/indexes idempotently, executes a bounded expiration sweep (`run_retention_sweep()`), and runs idempotent legacy note migration (`source_ref="note:<id>"`) without duplicating prior entries.
- **Version History Recovery:** Every edit or conflict resolution creates an immutable snapshot in `memory_versions`, preserving prior confirmed values (`version`, `previous_version_id`).
- **Conflict Queue Persistence:** Unresolved contradictions persist in `memory_conflicts` (`status = 'OPEN'`) across restarts until the user picks `KEEP_EXISTING`, `ACCEPT_CANDIDATE`, or `KEEP_BOTH`.
- **Clean Shutdown (`MemoryService.stop()`):** Invoked first in `JarvisAssistant.stop()` before monitoring/scheduler/TTS/computer teardown; drains the bounded background `ThreadPoolExecutor(max_workers=1)` and clears the in-memory embedding cache cleanly.
