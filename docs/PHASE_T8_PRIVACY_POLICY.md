# PHASE T8 PRIVACY POLICY & DATA BOUNDARIES
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T8 — Proactive Monitoring & Intelligence  
**Date:** December 1, 2026  

---

## 1. Non-Invasive Local-First Data Guarantees

1. **Zero Keylogging & Zero Passive Screenshots:** The monitoring subsystem does not hook keyboard inputs, capture continuous desktop images, or inspect user files.
2. **Zero Packet Payload Inspection:** Network monitoring checks only OS interface availability (`psutil.net_if_stats()`) and local socket presence; zero network traffic payloads or URLs are captured.
3. **Explicit Opt-In & Blocklist for App Monitoring:** Monitoring applications requires `opt_in_confirmed=True` and passes both the user allowlist and a mandatory privacy blocklist excluding password managers and security software (`keepass`, `1password`, `bitwarden`, `lsass`, `defender`, `msmpeng`, etc.).
4. **Local-Only Notifications:** Alerts dispatch exclusively via local PySide6 HUD/companion signals and local TTS (`pyttsx3`), respecting quiet hours and global rate limits (`<= 10/min`). No cloud push services are used.
5. **Bounded Retention:** Raw metric time-series are kept in-memory only; SQLite alerts are capped via `prune_old_alerts(max_alert_history=500)`.
6. **Full User Control:** Monitors can be inspected, edited, paused, disabled, or permanently deleted (with child alerts) at any time via UI or voice.
