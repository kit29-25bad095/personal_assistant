# Phase T14 — Production Configuration Guide

## 1. Environment Modes (`JARVIS_ENV`)

`JarvisConfig` (`jarvis/config.py`) separates three explicit runtime modes:

- `development` (default when running from source): resolves runtime database into `<cwd>/data/jarvis.db` unless `JARVIS_DB_PATH` or `JARVIS_DATA_DIR` is specified.
- `test`: isolated test directory support (`JARVIS_DATA_DIR`) ensuring real user databases are never modified.
- `production` (default automatically when packaged via PyInstaller `sys.frozen=True`, or when `JARVIS_ENV=production`): resolves persistent data into `%LOCALAPPDATA%\PersonalJARVIS` (`config/`, `data/`, `logs/`, `backups/`, `tmp/`, `models/`).

## 2. Startup Validation & Safety Checks (`JarvisConfig.validate`)

Executed automatically in `main.py` before initializing subsystems (`--validate-config` prints full JSON diagnostics):

- Rejects invalid `environment`, `llm_provider`, `tts_engine`, or language codes.
- Rejects out-of-range numeric settings (`whisper_sample_rate` outside `8000..192000`, `tts_volume` outside `0.0..1.0`, `tts_rate <= 0`, negative timeouts or TTLs).
- Validates URL schemes (`http://` or `https://`) for `OLLAMA_BASE_URL`, `OPENAI_BASE_URL`, and `N8N_BASE_URL`.
- **Production Security Lock:** Blocks `environment="production"` with `require_confirmation=False` unless `JARVIS_ALLOW_UNSAFE_NO_CONFIRMATION="true"` is set explicitly.
- Checks missing credentials if `llm_provider="openai"` or `"groq"` is explicitly chosen.

## 3. Secret Hygiene

- API keys and webhook secrets live only in `.env` (or OS environment / credential store), never committed to source control.
- `.env.example` contains placeholder values only.
- `JarvisConfig.to_redacted_dict()` masks `openai_api_key`, `groq_api_key`, and `n8n_webhook_secret` with `"[REDACTED]"` before logging or exporting diagnostic bundles.
