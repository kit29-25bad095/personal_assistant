# Phase T14 — Logging, Diagnostics & Local Privacy Policy

## 1. Structured Rotating Logging (`jarvis/utils/logging_config.py`)

- **Handler:** `RotatingFileHandler` writing UTF-8 logs (`maxBytes=5_000_000`, `backupCount=5`, bounding active log footprint to <= ~30 MB).
- **Format:** `[%(asctime)s] [%(levelname)s] [%(name)s]: %(message)s` (`YYYY-MM-DD HH:MM:SS`).
- **Correlation Tracking:** Request, plan, and execution pipelines bind unique `correlation_id` values via `correlation_scope` (`jarvis/core/lifecycle.py`), surfaced in `AssistantResult.metadata`, normalized error records, and T10 integration outcomes.

## 2. Automated Secret Redaction (`SensitiveDataFilter`)

Filters BOTH formatted log message text (`record.msg`) AND positional/mapping log arguments (`record.args`) before emission:
- HTTP `Bearer <token>` credentials -> `Bearer [REDACTED]`
- Provider & VCS token prefixes: `sk-*`, `gsk_*`, `ghp_*`, `glpat-*`, `xox[bp]-*` -> `[REDACTED]`
- Key/value secrets (`api_key=...`, `password=...`, `token=...`, `secret=...`, `authorization=...`, `refresh_token=...`)

## 3. User-Initiated Diagnostic Export (`--export-diagnostics`)

- Command: `.\.venv\Scripts\python.exe main.py --export-diagnostics path\diag.json`
- **Included:** Build version/commit metadata, redacted config (`to_redacted_dict()`), subsystem health snapshot (`lifecycle_state`, DB/scheduler/monitoring/tool/audit status, recent normalized errors), and secret-redacted T11 security audit summary.
- **Excluded / Never Auto-Uploaded:** Plaintext API/OAuth secrets, full chat histories, restricted persistent memories, and zero background telemetry uploads.
