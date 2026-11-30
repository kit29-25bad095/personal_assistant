# Phase T3: Voice Architecture & Pipeline Specification

## 1. Architectural Overview

Phase T3 elevates Personal JARVIS's voice pipeline from fragmented event triggers into an integrated, deterministic, real-time voice subsystem.

```
+-----------------------------------------------------------------------------------------+
|                                    USER SPEECH INPUT                                    |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|              AudioInputWorker (Bounded Ring Buffer, maxsize=300, 16kHz Mono)             |
|  - Real-time RMS Audio Energy Extraction (chunk-by-chunk)                               |
|  - Continuous Streaming to Arc Reactor Waveform via set_audio_level_callback             |
|  - Energy-based Voice Activity Detection (VAD) (threshold: 0.015)                       |
|  - Silence Endpointing (1.2s timeout auto-cut) & Hard Max Duration Guard (20s)         |
+-----------------------------------------------------------------------------------------+
                                             | (Exports temp WAV)
                                             v
+-----------------------------------------------------------------------------------------+
|                                    VoiceStateMachine                                    |
|   IDLE -> WAKE_WORD_DETECTED -> LISTENING -> RECORDING -> TRANSCRIBING -> PROCESSING    |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                    SpeechRecognizer (Faster-Whisper int8 / tiny-base)                    |
|  - Thread-safe single-instance model mutex                                              |
|  - Sanity check against missing/empty files                                             |
|  - Multi-Signal Language & Code-Switching Detection (Tamil, Hindi, Hinglish, Tanglish)  |
|  - Synchronous & Asynchronous non-blocking transcription APIs                          |
+-----------------------------------------------------------------------------------------+
                                             |
                                             v
+-----------------------------------------------------------------------------------------+
|                  AgentOrchestrator & ContextBuilder (Phase T1 Architecture)             |
|  - Prompt sanitization and bounds check (8000 max chars)                                |
|  - System vitals & persistent memory grounding                                          |
|  - Two-Stage Security Confirmation Gate for sensitive tools/intents                     |
+-----------------------------------------------------------------------------------------+
                                             |
                   +-------------------------+-------------------------+
                   |                                                   |
      [Direct Answer / Result]                            [Sensitive / Destructive]
                   |                                                   |
                   v                                                   v
+-------------------------------------+             +-------------------------------------+
|        VoiceStateMachine:           |             |         VoiceStateMachine:          |
|              SPEAKING               |             |        WAITING_FOR_APPROVAL         |
+-------------------------------------+             +-------------------------------------+
                   |                                                   |
                   v                                                   v
+-------------------------------------+             +-------------------------------------+
|  SpeechSynthesizer (TTS Engine)     |             | SecurityGate Confirmation Flow      |
|  - Sentence boundary segmentation   |             | (Requires explicit YES/NO)          |
|  - Non-blocking async playback      |             +-------------------------------------+
|  - Immediate stop_speaking() halt   |
|  - Decoupled from agent task state  |
+-------------------------------------+
                   |
     +-------------+-------------+
     |                           |
[Completed]                [User Interrupt]
     |                           |
     v                           v
+------------------+       +------------------+
|   VoiceState:    |       |   VoiceState:    |
|      IDLE        |       |   INTERRUPTED    |
+------------------+       +------------------+
                                 |
                                 v
                           +------------------+
                           |   VoiceState:    |
                           |    LISTENING     |
                           +------------------+
```

---

## 2. Voice State Machine Lifecycle

The voice subsystem is governed by a thread-safe `VoiceStateMachine` (`jarvis/voice/state_machine.py`) with 11 distinct operational states:

1. **`IDLE`**: Baseline standby state. Listening worker or wake-word service monitors the audio stream.
2. **`WAKE_WORD_DETECTED`**: Wake-phrase ("jarvis") recognized in incoming speech buffer.
3. **`LISTENING`**: Microphone is open, awaiting user utterance or speech onset.
4. **`RECORDING`**: Audio frames actively accumulating in bounded memory buffer.
5. **`TRANSCRIBING`**: Buffered audio sent to Faster-Whisper for inference.
6. **`PROCESSING`**: Agent reasoning, tool routing, and LLM generation executing.
7. **`SPEAKING`**: Text-to-speech engine streaming audio playback to user.
8. **`INTERRUPTED`**: Active speech playback halted by user barge-in or manual action.
9. **`WAITING_FOR_APPROVAL`**: Dangerous or sensitive command halted pending two-stage security authorization.
10. **`ERROR`**: Failure state capturing audio capture errors or STT failures.
11. **`RECOVERING`**: Automatic self-healing transition returning pipeline safely to `IDLE`.

---

## 3. Audio Streaming & VAD Endpointing

### Bounded Memory Buffer
To prevent memory exhaustion during long desktop sessions, `AudioInputWorker` employs a bounded queue (`maxsize=300`). If queue pressure exceeds the ceiling, oldest unread frames are dropped gracefully under a try-catch pattern.

### Real-Time RMS Level Callback
Microphone frames (1024 float32 samples) undergo continuous Root-Mean-Square calculation:
$$\text{RMS} = \sqrt{\frac{1}{N}\sum_{i=1}^N x_i^2}$$
Normalized audio levels ($0.0 \dots 1.0$) stream directly to the `JarvisCompanionWindow` and `ArcReactorWidget` via `set_audio_level_callback()`, driving real reactive waveforms.

### Dual-Stage Endpointing
1. **Silence Timeout**: After speech onset is flagged, silence lasting $\ge 1.2\text{s}$ triggers automatic endpointing.
2. **Hard Ceiling**: Uninterrupted speech is capped at $20.0\text{s}$ to prevent runaway audio captures.

---

## 4. Prompt Interruption & Task Decoupling

A critical architectural guarantee enforced in Phase T3:
- **Speech playback is strictly an I/O presentation layer.**
- Halting speech via `stop_speaking()` halts audio playback immediately via SAPI / pyttsx3 process signals.
- **Task Decoupling**: Stopping speech playback **never cancels, halts, or rolls back** database transactions, reminder creation, or tool executions that were already committed by the Agent Orchestrator.
