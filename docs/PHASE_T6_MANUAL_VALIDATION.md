# PHASE T6 MANUAL VALIDATION PROTOCOL & LIVE DESKTOP CHECKLIST
**Project:** Personal J.A.R.V.I.S.  
**Repository:** `https://github.com/kit29-25bad095/personal_assistant`  
**Workspace:** `C:\Users\Maya P\.gemini\antigravity\scratch\personal-jarvis`  
**Phase:** T6 — Durable Autonomous Task Execution Engine  
**Date:** December 1, 2026  

---

## 1. Live Desktop Validation Scope & Rule

> [!IMPORTANT]
> In accordance with engineering governance rules, automated unit/integration tests **do not** substitute for live physical desktop validation. Every test item below represents a live interactive test case on the user's Windows 11 desktop and must remain marked `NOT TESTED` until physically exercised in an interactive session.

---

## 2. Interactive Desktop Test Matrix

| ID | Category | Scenario / Action Description | Pre-conditions | Expected Live Behavior | Status |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **MAN-T6-01** | Plan Execution | Plan multi-step task: "Check Notepad and take a meeting note" | J.A.R.V.I.S. HUD running | Task created, steps executed sequentially, progress bar reaches 100%, note saved in SQLite. | **NOT TESTED** |
| **MAN-T6-02** | UI Monitor | Open Execution Monitor from Companion action tray | Click "⚡ TASKS" button in tray | `ExecutionMonitorDialog` opens showing current and historical tasks with live status. | **NOT TESTED** |
| **MAN-T6-03** | Live Pause | Trigger pause mid-execution on multi-step plan | Task in `RUNNING` state | Task state changes to `PAUSED`, worker suspends execution without killing thread. | **NOT TESTED** |
| **MAN-T6-04** | Live Resume | Trigger resume on a paused task | Task in `PAUSED` state | Task re-validates plan, transitions to `RUNNING`, and completes remaining steps. | **NOT TESTED** |
| **MAN-T6-05** | Live Cancel | Cancel active running task | Task in `RUNNING` or `PAUSED` | Task transitions to `CANCELLED`, dependent steps aborted, cancellation persisted in SQLite. | **NOT TESTED** |
| **MAN-T6-06** | Approval Prompt | Execute high-risk step requiring affirmative user confirmation | Step with `requires_approval=True` | Execution pauses in `WAITING_FOR_APPROVAL`, prompt displays action details, consequence, and token. | **NOT TESTED** |
| **MAN-T6-07** | Approval Grant | Click "Approve Pending" in Execution Monitor | Task in `WAITING_FOR_APPROVAL` | Approval token consumed, task transitions to `QUEUED` -> `RUNNING`, step executes successfully. | **NOT TESTED** |
| **MAN-T6-08** | Approval Reject | Click "Reject Pending" in Execution Monitor | Task in `WAITING_FOR_APPROVAL` | Approval marked `REJECTED`, task transitions to `FAILED` with rejection rationale. | **NOT TESTED** |
| **MAN-T6-09** | Crash Recovery | Terminate Python process mid-task via Task Manager and restart J.A.R.V.I.S. | Task actively executing in worker | Upon application restart, task is safely reconciled to `PAUSED` with checkpoint recovery log. | **NOT TESTED** |
| **MAN-T6-10** | Emergency Stop | Press global hotkey or click "🛑 ABORT" in action tray during desktop automation | Automation plan actively moving cursor or typing | `EmergencyStop` triggers instantly, worker halts, held keys released, safety policy locked. | **NOT TESTED** |
| **MAN-T6-11** | Allowlist Enforce | Attempt plan targeting unapproved process (`malware.exe`) | App not in `allowed_apps` | Safety policy immediately blocks execution with `POLICY_VIOLATION`. | **NOT TESTED** |
| **MAN-T6-12** | Voice Trigger | Voice command: "Execute my meeting plan" | Microphone active | Voice recognition transcribes intent, routes to `JarvisAssistant.execute_plan()`. | **NOT TESTED** |
