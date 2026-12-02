# PHASE T9 PRIVACY POLICY
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T9 — Persistent Memory Evolution  

---

## 1. Data Governance Principles
- **Local-First Only:** Persistent memories, FTS indexes, and cached vector embeddings live exclusively in local SQLite (`data/jarvis.db`). Cloud sync or external transmission is disabled by default.
- **No Unbounded Raw Transcript Hoarding:** Structured extraction stores concise classified facts and provenance metadata rather than blindly indexing every raw conversational utterance as confirmed knowledge.
- **No Silent Capture of Sensitive Attributes:** `MemoryPolicy.contains_sensitive_attributes()` flags SSNs, Aadhaar/PAN, passport numbers, credit cards/CVVs, banking numbers, PINs, and medical records. Silent `AI_INFERENCE`, `AI_SUMMARY`, `SYSTEM_EVENT`, and `TASK_RESULT` paths are blocked from storing `RESTRICTED` records without explicit user consent.
- **Default Exclusion of Restricted Records:** Standard context retrieval (`ContextBuilder`), `memory_search`, and `memory_export` enforce `include_restricted=False` by default. Exporting or reading restricted memories requires explicit unlock parameters.
- **Immediate User Erasure:** Deleting a memory via UI, tool, or confirmed NL command (`forget ...`) executes immediate database erasure including FTS5 and embedding rows rather than soft-hiding deleted records.
