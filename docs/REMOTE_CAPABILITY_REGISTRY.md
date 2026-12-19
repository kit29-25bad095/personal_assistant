# Worker-Side Remote Capability Registry (`RemoteCapabilityRegistry`)

## 1. Strict Catalog Model

Implemented in `jarvis/distributed/execution/capability_registry.py`, `RemoteCapabilityRegistry` ensures a worker **never** executes arbitrary commands, shell strings, PowerShell, dynamic `eval`/`exec`, or dynamically supplied code.

Every capability is declared as an explicit `RemoteCapabilitySpec`:
- `capability_id` (validated slug, checked against `FORBIDDEN_REMOTE_CAPABILITY_NAMES` and forbidden substrings `shell`, `powershell`, `pwsh`, `arbitrary_exec`, `eval`, `exec`, `python_code`, `script_exec`, `write_file`, `delete_file`, `move_file`, `registry`)
- `name`, `description`, `version`
- `input_schema` (strictly typed `str | int | float | bool | list | dict`, min/max numeric and length bounds, allowed enum values, no unexpected keys allowed)
- `output_schema`
- `risk_level` (`UnifiedRiskLevel`)
- `required_permissions`, `allowed_resource_scope`
- `timeout_seconds`, `max_output_bytes`
- `requires_approval`, `is_idempotent`, `supports_cancellation`, `has_external_effects`
- Explicit local Python `handler(arguments, RemoteExecutionContext)` and `enabled` flag

Duplicate registrations, invalid schema types, missing required fields, code injection patterns (`__import__`, `eval(`, `exec(`, `subprocess.*`, `os.system`, `<script`), and callable argument values raise `RemoteCapabilityError` / `RemoteTaskValidationError`.

## 2. Initial Safe Capabilities (`build_default_safe_capabilities`)

| Capability ID | Risk | Idempotent | Cancellable | Side Effects | Security Controls |
| --- | --- | --- | --- | --- | --- |
| `worker.get_status` | `READ_ONLY` | Yes | No | No | Returns node ID, name, OS, app version, connection/lease/`EmergencyStop` state, enabled capability list; strips secrets/keys/usernames. |
| `worker.get_resource_snapshot` | `READ_ONLY` | Yes | No | No | Reuses T8 `SystemMetricsCollector` for bounded CPU/memory/disk health snapshot. |
| `worker.list_allowed_files` | `READ_ONLY` | Yes | Yes | No | Reuses T11 `validate_approved_path`; skips symlinks & Windows reparse points (`0x0400`); bounds `max_depth <= 3` and `max_results <= 50`; excludes credential filenames; returns metadata only. |
| `worker.read_allowed_file` | `READ_ONLY` | Yes | Yes | No | Read-only UTF-8 read inside `allowed_roots`; canonicalized & symlink-free; extension allowlist; blocks `.env`, `.pem`, `.key`, `*secret*`, `*credential*`, `*password*`, `*token*`; max `3072` bytes; `redact_text` applied; audited. |
| `worker.show_notification` | `LOW` | No | No | Yes | Bounded title (`<=64`) & text (`<=240`); blocks HTML tags (`<`, `>`) & URL schemes (`http:`, `https:`, `file:`, `ms-settings:`, `javascript:`); dispatches via T8 `NotificationDispatcher` or bounded callback. |
