# PHASE T8 MANUAL VALIDATION PROTOCOL (35 SCENARIOS)
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T8 — Proactive Monitoring & Intelligence  
**Date:** December 1, 2026  

---

> [!IMPORTANT]
> Automated tests using synthetic metrics and offscreen Qt do not constitute live physical Windows 11 validation. All 35 live scenarios below remain marked `NOT TESTED` until physically executed and verified on desktop.

| # | Scenario | Expected Live Behavior | Status |
| :---: | :--- | :--- | :---: |
| 1 | CPU monitoring | Dashboard displays live CPU% and evaluates configured threshold. | **NOT TESTED** |
| 2 | Memory monitoring | Dashboard displays live RAM% and free GB accurately. | **NOT TESTED** |
| 3 | Disk monitoring | Dashboard displays C: drive free GB and evaluates low-disk threshold. | **NOT TESTED** |
| 4 | Battery monitoring | Displays battery% & charging state on laptop, or `UNAVAILABLE` cleanly on desktop. | **NOT TESTED** |
| 5 | Network monitoring | Displays `ONLINE` / `OFFLINE` reflecting adapter state without packet capture. | **NOT TESTED** |
| 6 | Threshold configuration | Editing threshold in `MonitorEditorDialog` persists version bump & applies immediately. | **NOT TESTED** |
| 7 | Sustained threshold | Short CPU spike below duration window produces no alert; sustained load triggers once. | **NOT TESTED** |
| 8 | Cooldown | Immediate re-breach inside cooldown window suppresses repeat notification. | **NOT TESTED** |
| 9 | Alert deduplication | Ongoing sustained breach emits 1 alert instead of spamming every sample interval. | **NOT TESTED** |
| 10 | Recovery notification | Condition dropping past hysteresis resolves alert and notifies recovery. | **NOT TESTED** |
| 11 | Application monitoring | Opted-in allowlisted app (`notepad`) tracks running state cleanly. | **NOT TESTED** |
| 12 | Application termination detection | Closing monitored `notepad.exe` raises termination alert. | **NOT TESTED** |
| 13 | Unresponsive application detection | Hung GUI window triggers `WM_NULL` timeout (`UNRESPONSIVE`) alert cleanly. | **NOT TESTED** |
| 14 | Scheduled task failure detection | Failing T7 scheduled task raises linked `ALERT` in Monitoring Dashboard. | **NOT TESTED** |
| 15 | Execution failure detection | Failing T6 execution task raises linked `ALERT` with `related_task_id`. | **NOT TESTED** |
| 16 | Alert acknowledgement | Clicking `Acknowledge` updates alert state to `ACKNOWLEDGED`. | **NOT TESTED** |
| 17 | Alert dismissal | Clicking `Dismiss` resolves active dedup lock and sets status `DISMISSED`. | **NOT TESTED** |
| 18 | Monitor pause | Pausing stops sampling for that monitor without losing definition. | **NOT TESTED** |
| 19 | Monitor resume | Resuming restores `ACTIVE` sampling cleanly. | **NOT TESTED** |
| 20 | Monitor disable | Disabling sets `enabled=False` and stops evaluation across restarts. | **NOT TESTED** |
| 21 | Monitor enable | Enabling restores evaluation cleanly. | **NOT TESTED** |
| 22 | Monitor deletion | Confirmation prompt appears; confirming deletes monitor and child alerts. | **NOT TESTED** |
| 23 | Restart recovery | Restarting JARVIS preserves monitors, alerts, active dedup state, and cooldowns. | **NOT TESTED** |
| 24 | Notification rate limiting | Rapid simultaneous triggers cap notifications at global limit. | **NOT TESTED** |
| 25 | Notification aggregation | Excess triggers aggregate cleanly without flooding UI/TTS. | **NOT TESTED** |
| 26 | Voice notification | Voice alert speaks only when `voice_alert=True`, outside quiet hours, and idle. | **NOT TESTED** |
| 27 | Quiet hours | Triggers inside configured `HH:MM` quiet hours suppress TTS speech cleanly. | **NOT TESTED** |
| 28 | AI explanation | `AI Advisory Explanation` shows observed facts separate from inferred explanation. | **NOT TESTED** |
| 29 | AI recommendation | Suggested actions remain advisory; no auto-kill or auto-deletion happens. | **NOT TESTED** |
| 30 | Approval-required action | Any `PREPARE_PLAN_FOR_REVIEW` plan awaits explicit user approval before T6 execution. | **NOT TESTED** |
| 31 | EmergencyStop | Triggering `ABORT` halts monitoring engine evaluations immediately. | **NOT TESTED** |
| 32 | UI responsiveness | Companion & Main HUD remain responsive while background monitoring samples. | **NOT TESTED** |
| 33 | Monitoring shutdown | Exiting JARVIS stops sampling & worker pool cleanly without SQLite locks. | **NOT TESTED** |
| 34 | Monitoring startup | Launching JARVIS loads monitors and restores dedup/cooldown state cleanly. | **NOT TESTED** |
| 35 | Resource consumption | Background `JarvisProactiveMonitor` thread maintains minimal CPU & memory footprint. | **NOT TESTED** |
