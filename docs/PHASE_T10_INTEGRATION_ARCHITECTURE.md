# PHASE T10 INTEGRATION ARCHITECTURE
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T10 — Tool Ecosystem & Integrations  

---

## 1. Architecture Diagram
```
User / Voice / T5 Planner / T6 Execution / PySide6 UI
                         │
                         ▼
               ToolRegistry (jarvis/agent/tool_registry.py)
                         │
                         ▼
       IntegrationService (jarvis/integrations/integration_service.py)
        ├─ IntegrationRegistry (lifecycle states + manifest validator + tool sync)
        ├─ IntegrationExecutionAdapter (deadline, breaker, rate limit, retries, audit)
        ├─ IntegrationPermissionManager (scopes + single-use BoundApproval tokens)
        ├─ CredentialManager (Windows Credential Manager via Win32 advapi32)
        ├─ IntegrationRepository (SQLite WAL state, metrics & redacted audit events)
        └─ Adapters:
             ├─ local.windows_apps (discover, status, launch, focus, HIGH-approved close)
             ├─ local.filesystem (root-jailed list/search/read/write/mkdir/move/HIGH-delete)
             ├─ local.windows_system (vitals, battery, disk, uptime, T8 alerts count)
             ├─ local.n8n_service (wraps existing N8nClient cleanly; disabled by default)
             └─ RestApiIntegrationAdapter + OAuth2PKCEHelper (API_KEY / OAUTH2_PKCE)
```

---

## 2. Custom Plugin & Future Sandboxing Boundary (Stage 9)
- Current T10 declarative custom plugins are loaded exclusively through `ManifestValidator.from_json()`, which rejects `python_module`, `entrypoint`, `code`, `script`, `eval`, and `exec` fields — zero arbitrary Python code runs inside the main process.
- **Planned Future Out-of-Process Plugin Sandbox (Not Implemented in T10):** Any third-party code plugins in future phases should run in an isolated subprocess over structured JSON-RPC/stdio IPC with OS job-object memory/CPU caps, explicit filesystem/network allowlists, and strict timeouts.
