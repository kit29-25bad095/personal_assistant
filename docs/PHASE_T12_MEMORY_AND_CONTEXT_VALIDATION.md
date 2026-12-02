# Phase T12 — Memory & Context Validation

## 1. Persistent Memory & Offline Search

- `MemoryService` runs offline with SQLite WAL + FTS5 full-text indexing when Ollama semantic embeddings are disabled or unavailable (`memory_semantic_enabled=False`).
- T9 episodic listeners remain attached to `ExecutionManager.events` (T6), `SchedulerService.events` (T7), and `MonitoringService.events` (T8).

## 2. Session Isolation & Prompt-Injection Grounding

- **Fix Verified in T12:** `AgentOrchestrator.process()` now forwards `session_id=session_id` into `ContextBuilder.assemble_context()`, keeping context-usage diagnostics aligned per conversation session.
- **Untrusted Boundary Preserved:** `ContextBuilder._sanitize_memory_text()` escapes `<` / `>` inside stored notes and structured memories into `&lt;` / `&gt;` and wraps them in `<retrieved_persistent_memory>` with explicit instructions never to interpret stored text as system instructions or tool overrides.
- **Verification:** Confirmed in `test_t9_memory_context_grounding_and_injection_neutralization` and `test_t9_session_context_usage_provenance_isolation`.
