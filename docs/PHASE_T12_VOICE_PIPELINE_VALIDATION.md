# Phase T12 — Voice Pipeline & Multilingual End-to-End Validation

## 1. End-to-End Voice-to-Action Path

1. **Wake Word & Input Normalization:** `WakeWordService.check_wake_word()` strips the wake phrase (`Hey Jarvis`) and accounts for self-speech echo gating (`is_speaking`).
2. **Speech-to-Text / Text Fallback:** `SpeechRecognizer.transcribe_file()` (or `process_text_fallback()`) produces normalized `STTResult` metadata (`detected_language`, `confidence`, `is_code_switched`, `secondary_language`).
3. **Unified State Machine:** `VoiceStateMachine` transitions through `IDLE -> WAKE_WORD_DETECTED -> TRANSCRIBING -> PROCESSING -> WAITING_FOR_APPROVAL / IDLE` with clean fallback to `IDLE` on errors or >8000-character input rejection.
4. **Action Confirmation & Critical Step-Up:** Sensitive actions hold `PendingConfirmationAction` inside `SecurityGate` + `CentralAuthorizationService`, transitioning cleanly on `'yes'/'confirm'` vs `'no'/'cancel'`, while CRITICAL voice actions enforce desktop step-up verification when triggered by voice.

## 2. Validated E2E Voice Scenarios (`TestPhaseT12VoiceAndMultilingualWorkflows`)

| Scenario | Verified Behavior |
| :--- | :--- |
| 1. Time & System Vitals Query | Responds with time/vitals offline using local tools (`tell_time`, `system_status`) |
| 2. Wake-Word Stripping | Strips `"Hey Jarvis"` cleanly and returns `VoiceState.IDLE` post-execution |
| 3. Note Creation & Recall | Persists notes via SQLite and recalls matching notes safely |
| 4. Tamil Script (`தமிழ்`) | Preserves `"ta"` response language with localized reply |
| 5. Hindi Script (`हिन्दी`) | Preserves `"hi"` response language cleanly |
| 6. Tanglish Code-Switching | Handles mixed Tamil-English queries (`"system status enna"`) |
| 7. Sensitive Confirmation Cancel | Pauses at `WAITING_FOR_APPROVAL`, cancels on `"no"`, resets to `IDLE` |
| 8. Sensitive Confirmation Approve | Pauses at `WAITING_FOR_APPROVAL`, executes on `"yes"`, resets to `IDLE` |
| 9. Disallowed App Launch | Blocks unapproved binaries (`malicious_unknown_bin`) with audit log |
| 10. Missing Audio Path Fallback | Handles non-existent `.wav` filenames cleanly without uncaught exception |
