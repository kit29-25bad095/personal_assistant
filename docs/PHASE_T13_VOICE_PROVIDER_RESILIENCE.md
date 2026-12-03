# Phase T13 — Voice, AI Provider & Integration Network Resilience

## 1. Voice Pipeline Resilience (`test_voice_resilience.py`)

- **Hardware / Audio Failures:** Missing microphone, `OSError` on `start_recording`, and `RuntimeError` on `synthesizer.speak` never crash text interactions or leave `VoiceStateMachine` stuck outside `IDLE`.
- **STT Timeout Hardening (`DEFECT-T13-006`):** `JarvisAssistant._process_with_correlation()` catches `transcribe_file` exceptions, logs normalized `STT_TRANSCRIBE_ERROR`, restores `VoiceState.IDLE`, and informs the user that text mode remains operational.
- **Empty Transcript & Echo Gating:** Empty transcripts execute zero tools; `"Hey Jarvis"` while `is_speaking=True` suppresses self-echo re-triggering cleanly.
- **Multilingual Continuity:** Tamil (`ta`), Hindi (`hi`), and Tanglish code-switched prompts degrade and execute deterministically without external models.

## 2. AI Provider & Local HTTP Fault Resilience (`test_provider_resilience.py`)

- **Ollama Failures:** Timeout (`TimeoutError`), connection unreachable, and invalid empty `LLMResponse` fall back seamlessly to local rule-based `"mock"` without falling back silently to unconfigured cloud APIs.
- **Local Loopback HTTP Fault Server Validation:**
  - HTTP `400`, `401`, `403`, `429`, malformed JSON, empty body, and slow timeout returned structured failures without app crash.
  - Non-idempotent `POST` timeouts stopped after `<= 1` attempt (`UNKNOWN_OUTCOME`/failure without blind retry).
  - Consecutive `HTTP 500` faults tripped `CircuitBreakerManager` cleanly to `CircuitState.OPEN`.
  - Refused closed loopback port handled safely with structured error.
