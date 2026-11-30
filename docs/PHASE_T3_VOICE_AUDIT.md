# J.A.R.V.I.S. — Phase T3: Voice Subsystem Engineering Audit

**Audit Date:** November 30, 2026  
**Auditor:** Senior Voice Systems & Audio Pipeline Engineer  
**Status:** COMPLETE — ARCHITECTURAL ASSESSMENT  
**Target Environment:** Windows 11 x64, Python 3.12.10, PySide6, Faster-Whisper 1.2.1, sounddevice 0.5.6, pyttsx3 2.99  

---

## 1. Executive Summary

This audit assesses the voice processing pipeline of the existing Personal JARVIS desktop assistant across 20 distinct technical dimensions. The objective is to identify architecture strengths, defects, thread-safety risks, and performance bottlenecks, and establish the engineering roadmap for Phase T3 (Voice Validation, Reliability & Improvement).

---

## 2. 20-Point Technical Assessment

### 1. Wake-Word Implementation (`jarvis/voice/wake_word.py`)
- **Current State:** `WakeWordService` uses pre-compiled regular expressions matching Latin wake phrases ("hey jarvis", "jarvis", "ok jarvis") and multilingual native script equivalents (Tamil: "ஜார்விஸ்", "ஹே ஜார்விஸ்"; Hindi: "जार्विस"; Japanese: "ジャーヴィス"; Telugu, Malayalam, Kannada).
- **Self-Speech Feedback Suppression:** Checks `is_speaking` flag and suppresses detection during assistant speech output.
- **Weaknesses:** Operates primarily on transcribed/text tokens. Does not manage continuous audio streaming listeners, sensitivity thresholds, or microphone state transitions.

### 2. Audio Capture (`jarvis/voice/audio_input.py`)
- **Current State:** `AudioInputWorker` wraps `sounddevice.InputStream` in a background daemon thread (`_record_loop`) streaming 16 kHz mono float32 PCM frames.
- **Defects & Bottlenecks:**
  - Audio queue (`_audio_queue = queue.Queue()`) is completely unbounded, creating a potential memory leak if frames are buffered faster than consumed.
  - No energy calculation or Voice Activity Detection (VAD) endpointing to determine speech onset and pause/silence.
  - Callback does not save to WAV or trigger `on_audio_recorded` automatically.

### 3. Audio Device Handling
- **Current State:** Accepts an optional integer `device_index` in `AudioInputWorker`. Hardware queries handled separately in `jarvis/utils/diagnostics.py` via `sounddevice.query_devices()`.
- **Defects:** Does not validate device availability before stream creation; stream failure on disconnected/invalid device defaults to an unhandled exception or silent thread termination without a structured recovery mechanism.

### 4. Faster-Whisper Configuration (`jarvis/voice/speech_recognition.py`)
- **Current State:** `SpeechRecognizer` configures `model_size="base"`, `device="cpu"`, `compute_type="int8"`. Lazy loading guarded by `threading.Lock()`.
- **Inference Mode:** Calls `WhisperModel.transcribe()` with `beam_size=5` and `vad_filter=True`.
- **Strengths:** Verified runtime compatibility with installed `faster-whisper 1.2.1` and `ctranslate2 4.8.3`.
- **Weaknesses:** Lacks thread-safe inference cancellation or timeout bounds.

### 5. Language Detection (`jarvis/voice/language_detection.py`)
- **Current State:** `LanguageDetectionService` provides multi-signal language analysis:
  - Unicode character range analysis across Tamil (`0x0B80-0x0BFF`), Hindi/Devanagari (`0x0900-0x097F`), Telugu, Malayalam, Kannada, Japanese.
  - Romanized lexicon matching for Tanglish (e.g. `vanakkam`, `enna`, `samacharam`, `solunga`, `nandri`), Hinglish (e.g. `namaste`, `kaise`, `kya`, `haal`, `batao`), Spanish, French, German, Japanese.
  - Whisper model metadata (`info.language`, `info.language_probability`).
- **Verdict:** Highly modular, deterministic, and accurate.

### 6. Language Selection & Policy Management (`jarvis/languages/policies.py`)
- **Current State:** Managed by `LanguagePolicyManager`. Correctly handles user preference overrides, automatic detection with confidence thresholds ($\ge 0.65$), and fallback to English.

### 7. Existing Transcription Logic
- **Current State:** Segments from `transcribe()` are joined into a single string. Text fallback mode (`process_text_fallback`) allows direct text input through the same language analysis pipeline.

### 8. Speech-to-Text Threading
- **Current State:** In `JarvisAssistant.process()`, audio file transcription runs synchronously on the calling thread. In GUI interactions, this could block the main UI thread during heavy model inference.

### 9. TTS Implementation (`jarvis/voice/speech_synthesis.py`)
- **Current State:** `SpeechSynthesizer` supports local `pyttsx3` and Windows SAPI fallback via PowerShell.
- **Strengths:** Uses `threading.Lock()` and background daemon worker threads for non-blocking synthesis.
- **Weaknesses:** PowerShell SAPI fallback creates a subprocess overhead; pyttsx3 voice selection is platform-dependent.

### 10. Audio Playback & Latency
- **Current State:** Uses pyttsx3 synchronous `runAndWait()` inside background worker. Output latency is ~200-400ms for short responses.

### 11. Voice Interruption Logic
- **Current State:** `stop_speaking()` signals `_interrupt_event` and calls `pyttsx3_engine.stop()`.
- **Weaknesses:** Does not distinguish between interrupting speech playback and cancelling ongoing background agent tasks.

### 12. Wake-Word Lifecycle & State Management
- **Current State:** Boolean flags (`is_listening`) are scattered across `AudioInputWorker`, `WakeWordService`, and UI widgets. No centralized voice state machine exists.

### 13. Integration with `JarvisAssistant`
- **Current State:** `JarvisAssistant.process()` cleanly accepts audio paths or text queries, calls `recognizer`, checks wake word, resolves language, evaluates security gates, routes intents, and triggers speech.

### 14. Integration with `AgentOrchestrator`
- **Current State:** `JarvisAssistant` delegates processing directly to `AgentOrchestrator`, ensuring uniform pipeline execution regardless of voice or text input source.

### 15. Integration with PySide6 UI
- **Current State:** Phase T2 introduced `JarvisCompanionWindow` and `CompanionStateManager`. UI connects mic toggles and TTS completion, but lacks direct synchronization with fine-grained voice states (e.g. `RECORDING`, `TRANSCRIBING`).

### 16. Voice Security Gates
- **Current State:** Actions requiring confirmation (`system_shutdown`, `system_restart`, `clean_system_cache`, `clear_memory`) register with `SecurityGate` and return `requires_confirmation=True`.
- **Security Invariant:** Voice transcription must NEVER automatically confirm pending actions without explicit, unambiguous user confirmation speech ("yes", "confirm").

### 17. Error Handling & Recovery
- **Current State:** `SpeechRecognizer` falls back to empty `STTResult` on failure. `SpeechSynthesizer` catches exceptions and ensures `_is_speaking` is reset.

### 18. Existing Test Coverage
- **Current State:** `tests/test_voice.py` tests wake-word regex, native script detection, code-switching lexicons, and text processing. Total test suite is 83 passing unit tests.

### 19. Dependency Versions
- Python: 3.12.10
- `faster-whisper`: 1.2.1
- `ctranslate2`: 4.8.3
- `sounddevice`: 0.5.6
- `numpy`: 2.5.4
- `pyttsx3`: 2.99
- `PySide6`: 6.12.0

### 20. Architectural Weaknesses & Improvement Mandates
1. **No Centralized Voice State Machine:** Need `VoiceStateMachine` coordinating `IDLE`, `WAKE_WORD_DETECTED`, `LISTENING`, `RECORDING`, `TRANSCRIBING`, `PROCESSING`, `SPEAKING`, `INTERRUPTED`, `WAITING_FOR_APPROVAL`, `ERROR`, `RECOVERING`.
2. **Audio Buffer Queue & Memory Leak Protection:** Need bounded queues (`maxsize=200`) and audio frame dropping on overflow.
3. **Voice Activity Detection (VAD) & Energy Endpointing:** Need energy-based VAD in `AudioInputWorker` to calculate real-time RMS for the UI companion and detect end-of-speech silence automatically.
4. **Clean Interruption Decoupling:** Need explicit separation between speech playback interruption and consequential agent task cancellation.
5. **Microphone Device Resilience:** Need safe device enumeration, disconnected device fallback, and clean stream termination.
