# PHASE T11 THREAT MODEL (STRIDE)
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T11 — Unified Security & Permissions Architecture  

---

## 1. Protected Assets & Trust Boundaries
- **Assets:** Local Windows 11 filesystem & processes, OS Credential Manager secrets (`API_KEY`, OAuth tokens, webhook secrets), SQLite WAL memory/schedules/audits, T4 desktop automation inputs, external integration endpoints.
- **Trust Boundaries:** User UI/Voice input (untrusted STT until confirmed), AI LLM outputs & retrieved memory/external API responses (untrusted data), Background T7/T8 automation vs Interactive User Session, Custom Declarative Plugin Manifests vs Main Python Process.

## 2. STRIDE Matrix
| Threat Category | Attack Scenario | Mitigation Implemented | Residual Risk |
| :--- | :--- | :--- | :--- |
| **Spoofing** | Wake-word / voice STT replay pretending to authorize CRITICAL operations | Voice alone cannot pass `CRITICAL` step-up (`via_voice_only=True` rejected); requires desktop confirmation & session active check | OS user account physically unlocked |
| **Tampering** | Modifying `tool_input` arguments, tool ID, plan version, or audit log rows after approval | SHA-256 `canonical_args_digest`, plan/task/session binding in `UnifiedApprovalToken` & `ExecutionAuthorizer`; SHA-256 audit hash chain | Local SQLite DB file writable by same OS user |
| **Repudiation** | Disputing why a sensitive operation ran or failed | Hash-chained `security_audit_chain` recording subject, tool, decision, approval ref, correlation ID | Clock skew on host OS |
| **Information Disclosure** | Leaking API keys/tokens into logs, UI, errors, T9 memory, or LLM prompts | `secret_detection.redact_data`, OS Credential Manager isolation, UI masking, T9 secret filter | User manually pasting secret into unmonitored terminal |
| **Denial of Service** | Failing external integration or infinite loop blocking assistant | `CircuitBreakerManager`, `IntegrationRateLimiter`, bounded thread pools, `EmergencyStop` | Host resource exhaustion outside JARVIS |
| **Elevation of Privilege** | Indirect prompt injection in memory/API triggering destructive tools, `../`/ADS/symlink escape, scheduled job inheriting user scopes | Untrusted data XML boundary neutralization, AI argument injection block, `validate_approved_path()`, `allow_background=False` scope isolation | Bugs inside OS allowlisted applications themselves |
