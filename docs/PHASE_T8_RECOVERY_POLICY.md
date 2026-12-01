# PHASE T8 RECOVERY & NOISE-CONTROL POLICY
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T8 — Proactive Monitoring & Intelligence  
**Date:** December 1, 2026  

---

## 1. Restart Recovery (`MonitoringRecoveryManager`)
- Upon startup, `recover_state()` reads `monitor_dedup_state` for unresolved conditions (`resolved = 0`) and restores active `dedup_key` entries and `last_notified_at` cooldown timestamps in `CooldownManager`.
- Result: Restarting J.A.R.V.I.S. while CPU/RAM remains high will **not** trigger duplicate alerts or bypass active cooldown windows.
- Monitors interrupted in `RECOVERING` state are reconciled cleanly to `ACTIVE`.

## 2. Noise Control & Hysteresis
1. **Sustained Duration Windows:** Transient spikes below `duration_seconds` reset automatically without triggering alerts.
2. **Hysteresis Recovery:** Monitors clear only after crossing `threshold - hysteresis` (for `GT`/`GTE`) or `threshold + hysteresis` (for `LT`/`LTE`), preventing boundary flapping.
3. **Cooldown & Global Rate Limits:** Per-monitor cooldown suppresses rapid re-alerts after recovery; global ceiling (`10/min`) aggregates excess alerts cleanly.
4. **Quiet Hours:** Configured `HH:MM` windows suppress voice alerts and low-severity popups without losing persistent alert history.
