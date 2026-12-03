# Phase T14.1 — Real Windows Hardware & Interactive Validation Procedure

> **Honesty Rule:** Physical hardware scenarios (live microphone voice capture, Windows SAPI5 loudspeaker audio, multi-monitor unplug/replug, DPI scaling visual inspection, and multi-hour interactive desktop soak) were **not** executed by human hands during automated CLI/headless testing and remain **`NOT TESTED`** in [PHASE_T14_MANUAL_VALIDATION.md](PHASE_T14_MANUAL_VALIDATION.md).

## Executable Pre-Flight Checklist for Human QA Sign-Off

1. **Microphone Discovery & Voice Recognition (`MV-T14-04`):** Launch `PersonalJARVIS.exe`, open HUD, click `MIC LISTENING [ON]`, speak `"Hey Jarvis what time is it"`, verify state cycles `IDLE -> WAKE_WORD_DETECTED -> PROCESSING -> SPEAKING -> IDLE` and spoken SAPI5 reply.
2. **Multilingual Voice & Mixed Script:** Test Tamil (`வணக்கம்`), Tanglish (`"Notepad open pannu"`), Hindi (`नमस्ते`), and Hinglish (`"time kya hai"`).
3. **Speaker / TTS Barge-In & Device Removal:** Click `SILENCE SPEECH` mid-reply; unplug USB audio headset during listening and verify text HUD remains responsive.
4. **Desktop Automation & EmergencyStop (`MV-T14-09`):** Click `ABORT` in Floating Companion tray during automation and confirm `SecurityCenterDialog` shows `EMERGENCY STOP ACTIVE`.
5. **Display Scaling & Multi-Monitor (`MV-T14-14`, `MV-T14-15`):** Set Windows scaling `150%`, move Companion onto Monitor 2, disconnect Monitor 2, restart `PersonalJARVIS.exe`, verify screen bounds clamping.
6. **Offline & Ollama Down (`MV-T14-05`, `MV-T14-13`):** Stop Ollama service, turn on Airplane Mode, verify time/notes/reminders/memory work smoothly.
