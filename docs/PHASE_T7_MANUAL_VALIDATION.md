# PHASE T7 MANUAL VALIDATION PROTOCOL & LIVE DESKTOP CHECKLIST
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T7 — Advanced Persistent Scheduler  
**Date:** December 1, 2026  

---

## 1. Live Desktop Validation Rule

> [!IMPORTANT]
> Automated tests with fake clocks and mock handlers do not constitute live interactive Windows 11 validation. Every manual scenario below must remain marked `NOT TESTED` until physically executed on the live desktop and verified with observed evidence.

---

## 2. Manual Validation Matrix

| ID | Scenario | Expected Live Behavior | Status |
| :---: | :--- | :--- | :---: |
| **MAN-T7-01** | Create a one-time reminder | Schedule appears in `SchedulerMonitorDialog` with `ACTIVE` status and local target time. | **NOT TESTED** |
| **MAN-T7-02** | Verify one-time trigger at intended time | At scheduled time, reminder fires TTS/notification alert and marks schedule `COMPLETED`. | **NOT TESTED** |
| **MAN-T7-03** | Create a daily recurring reminder | Daily schedule persists with `next_run_utc` and updates to next day after execution. | **NOT TESTED** |
| **MAN-T7-04** | Create a weekly recurring schedule | Weekly / specific weekdays checkboxes persist and skip non-matching days. | **NOT TESTED** |
| **MAN-T7-05** | Edit an existing schedule | Editing name, time, or recurrence updates version in DB and refreshes next run in UI. | **NOT TESTED** |
| **MAN-T7-06** | Pause and resume a schedule | Paused schedule skips firing; resuming recalculates valid future time. | **NOT TESTED** |
| **MAN-T7-07** | Disable and enable a schedule | Disabled schedule cannot dispatch; enabling restores `ACTIVE` state. | **NOT TESTED** |
| **MAN-T7-08** | Delete a schedule | Confirmation prompt appears; confirming deletes schedule and occurrence history cleanly. | **NOT TESTED** |
| **MAN-T7-09** | Restart JARVIS and verify persistence | Close and relaunch app; all persisted schedules remain intact in table. | **NOT TESTED** |
| **MAN-T7-10** | Verify missed schedule after restart (`RUN_ONCE_AFTER_MISSED`) | Stop app past due time, restart; runs once cleanly without burst. | **NOT TESTED** |
| **MAN-T7-11** | Verify `SKIP_MISSED` | Stop app past due time, restart; missed slot marked `SKIPPED` and advances to next future slot. | **NOT TESTED** |
| **MAN-T7-12** | Verify bounded catch-up (`CATCH_UP_BOUNDED`) | Simulate multi-interval outage; executes up to configured bound (`<= 5`), skips excess. | **NOT TESTED** |
| **MAN-T7-13** | Verify duplicate-trigger prevention | Repeated clock ticks or concurrent checks never dispatch an occurrence twice. | **NOT TESTED** |
| **MAN-T7-14** | Verify approval requirements | Scheduled sensitive action pauses T6 task in `WAITING_FOR_APPROVAL` requiring user click/confirm. | **NOT TESTED** |
| **MAN-T7-15** | Verify HIGH-risk restrictions / CRITICAL rejection | Attempting CRITICAL schedule (e.g. shutdown) is rejected; HIGH risk cannot auto-run unattended. | **NOT TESTED** |
| **MAN-T7-16** | Verify Emergency Stop | Clicking `"🛑 ABORT"` halts active scheduler dispatch and T6 automation immediately. | **NOT TESTED** |
| **MAN-T7-17** | Verify T6 execution linkage | Occurrence history row shows linked `t6_task_id` matching entry in Execution Monitor. | **NOT TESTED** |
| **MAN-T7-18** | Verify execution history | Selecting a schedule populates occurrence history table with timestamps, states, outcomes. | **NOT TESTED** |
| **MAN-T7-19** | Verify timezone behavior | Scheduling in `America/New_York` vs `Asia/Kolkata` displays converted local clock accurately. | **NOT TESTED** |
| **MAN-T7-20** | Verify DST behavior | Changing simulated/system clock across DST shift preserves wall-clock hour without double fire. | **NOT TESTED** |
| **MAN-T7-21** | Verify shutdown and restart recovery | Killing app during dispatch marks occurrence `UNKNOWN_OUTCOME` without blind replay. | **NOT TESTED** |
| **MAN-T7-22** | Verify UI responsiveness | Arc Reactor HUD stays responsive and 60 FPS while scheduler polls and dispatches in background. | **NOT TESTED** |
| **MAN-T7-23** | Verify scheduling through voice | Speaking `"Every weekday at 8 AM, remind me to check my emails"` creates schedule and confirms summary. | **NOT TESTED** |
| **MAN-T7-24** | Verify ambiguous voice scheduling asks for clarification | Speaking `"Schedule opening notepad"` prompts user for date/time rather than guessing. | **NOT TESTED** |
| **MAN-T7-25** | Verify disabled schedules never execute | Waiting past next run time for a `DISABLED` schedule produces zero executions or T6 tasks. | **NOT TESTED** |
