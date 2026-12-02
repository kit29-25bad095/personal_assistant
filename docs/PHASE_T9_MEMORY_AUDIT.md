# PHASE T9 PRE-IMPLEMENTATION MEMORY AUDIT
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Branch / Baseline Commit:** `main` @ `ae523ae`  
**Baseline Test Run:** `.\.venv\Scripts\python.exe -m unittest discover tests -v` -> **195 tests in 56.879s (`OK`)**  

---

## 1. Existing Memory Capabilities Identified Before T9
- `jarvis/memory/database.py` (`DatabaseManager`, `SCHEMA_VERSION = 2`): SQLite WAL persistence with `threading.Lock`, foreign keys enabled, managing `schema_meta`, `conversations`, `notes`, `settings`, `reminders`, and `audit_log`.
- `jarvis/memory/repository.py` (`MemoryRepository`): CRUD operations for conversation history, flat notes (`save_note`, `search_notes`, `list_notes`, `get_note`, `delete_note`), settings, reminders, and security audit logs.
- `jarvis/agent/context_builder.py`: Assembled recent conversation turns + up to 3 keyword-matched notes into `<retrieved_persistent_memory>`.
- `jarvis/ui/memory_panel.py`: Provided `MemoryPanelDialog` displaying `Persistent Notes`, `Conversation History`, and `Security Audit Log`.
- `jarvis/ai/local_provider.py`: Offline `LocalRuleBasedProvider` and HTTP `OllamaProvider` (`http://localhost:11434/api/tags`, `/api/chat`). No embedding client existed prior to T9.

---

## 2. Technical Debt & Gaps Identified
1. **No Memory Taxonomy:** All user notes were stored in an untyped flat `notes` table without distinguishing profile, preference, project, episodic, task, procedural, temporary, or restricted records.
2. **Missing Provenance & Evidence-Grounded Confidence:** No source classification (`EXPLICIT_USER_STATEMENT`, `USER_CONFIRMED`, `IMPORTED_NOTE`, `TASK_RESULT`, `SYSTEM_EVENT`, `AI_INFERENCE`, `AI_SUMMARY`, `USER_APPROVED_WORKFLOW`) and no mechanism preventing unconfirmed AI guesses from surfacing as verified facts.
3. **No Secret / Credential Scanning:** Plaintext API keys, passwords, tokens, or private keys could previously be persisted verbatim inside notes.
4. **Weak Lexical Retrieval (`LIKE`):** `search_notes` used substring `LIKE` without FTS5 ranking, project grouping, recency weighting, character budgets, or optional local embeddings.
5. **Prompt-Injection Exposure in ContextBuilder:** Retrieved notes were injected directly into XML tags without escaping boundary tags (`<`, `>`) or instructing the model to treat memory strictly as passive untrusted data.
6. **No Versioning, Conflict Resolution, Consolidation, or TTL Expiration:** Edits/overwrites had no version snapshots, no conflict queue protecting confirmed facts, and no temporary memory expiration.
7. **Isolated T6/T7/T8 Subsystems:** Execution (`execution_events`), Scheduler (`schedule_events`), and Monitoring (`monitoring_events`) did not link concise task/alert references into long-term episodic memory.
