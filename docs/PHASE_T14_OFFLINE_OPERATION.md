# Phase T14 — Offline-First & Degraded Operation Specification

## 1. Supported Offline Capabilities (No Internet Required)

Validated offline across `test_e2e_system.py`, `tests/reliability/`, and `test_production_readiness.py`:
- GUI (`JarvisMainWindow`, `JarvisCompanionWindow`) and CLI HUD (`--cli`, `--check`, `--query`) start cleanly offline without cloud keys.
- Local SQLite WAL + FTS5 structured memory search, note management, conversation history, and T11 hash-chained audits operate 100% locally.
- Local deterministic intent/tool execution (`tell_time`, `tell_date`, `system_status`, `save_note`, `retrieve_notes`, `create_reminder`, allowlisted Windows apps) works without Ollama or cloud providers.
- Local T5 Planner, T6 Execution Engine, T7 Persistent Scheduler, and T8 Monitoring Service run locally without network connectivity.
- T3 offline TTS (`pyttsx3` Windows SAPI5) and Faster-Whisper local inference (if local STT weights are cached on disk) function offline; missing hardware/weights degrade cleanly to text mode.

## 2. Degraded Behaviors When Dependencies Fail

| Condition | Graceful Degradation |
| :--- | :--- |
| Internet / Cloud API keys absent | Core runs locally (`mock` or `ollama`); zero unconfigured cloud calls attempted |
| Ollama daemon down / model missing | Falls back transparently to local rule-based `"mock"` responder (`provider_name="mock"`) without hang |
| Integration server unreachable / HTTP error / OAuth expired | `CircuitBreakerManager` opens cleanly after failures; non-idempotent writes do not blindly retry; core assistant unaffected |
| Microphone or speaker missing / disconnected | Text HUD/CLI commands and local tools continue working; audio failures never crash UI |
| `n8n` disabled / unavailable | Disabled by default (`N8N_ENABLED=false`); health/trigger errors remain isolated |

> **Honesty Boundary:** Generative open-ended LLM reasoning without local `Ollama` weights degrades to deterministic rule-based replies (`mock`), and cloud integrations (`OpenAI`, `Groq`, external REST APIs, `edge-tts`) require network connectivity and valid credentials.
