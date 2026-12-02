# PHASE T10 MANUAL VALIDATION CHECKLIST
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T10 — Tool Ecosystem & Integrations  

> **Honesty Notice:** None of the 40 interactive live desktop/hardware scenarios below were physically executed in a live interactive GUI/voice/networked desktop session during this engineering run. All items are recorded honestly as `NOT TESTED`.

| # | Scenario | Status | Notes |
| :-: | :--- | :---: | :--- |
| 1 | Discover allowlisted local desktop applications | NOT TESTED | Live session pending |
| 2 | Launch allowlisted Windows application via tool | NOT TESTED | Live session pending |
| 3 | Check running application status and PID | NOT TESTED | Live session pending |
| 4 | Focus running approved window to foreground | NOT TESTED | Live session pending |
| 5 | Reject non-allowlisted application launch/close | NOT TESTED | Live session pending |
| 6 | Close running allowlisted app with HIGH approval | NOT TESTED | Live session pending |
| 7 | List files in approved workspace directory | NOT TESTED | Live session pending |
| 8 | Search for latest report in project folder | NOT TESTED | Live session pending |
| 9 | Read approved UTF-8 text file safely | NOT TESTED | Live session pending |
| 10 | Create folder and note inside approved directory | NOT TESTED | Live session pending |
| 11 | Reject `../` path traversal file access | NOT TESTED | Live session pending |
| 12 | Reject absolute path access outside approved roots | NOT TESTED | Live session pending |
| 13 | Delete approved file with bound HIGH approval | NOT TESTED | Live session pending |
| 14 | Read live Windows battery/AC/disk/uptime snapshot | NOT TESTED | Live session pending |
| 15 | Install declarative custom REST integration JSON | NOT TESTED | Live session pending |
| 16 | Reject custom manifest containing `python_module`/`code` | NOT TESTED | Live session pending |
| 17 | Grant integration permission scope via UI | NOT TESTED | Live session pending |
| 18 | Revoke integration permission scope via UI | NOT TESTED | Live session pending |
| 19 | Store API key in Windows Credential Manager | NOT TESTED | Live session pending |
| 20 | Verify UI masks stored credentials never printing tokens | NOT TESTED | Live session pending |
| 21 | Connect external REST API with real health probe | NOT TESTED | Live session pending |
| 22 | Reject invalid API key / HTTP 401 cleanly | NOT TESTED | Live session pending |
| 23 | Disconnect integration via UI & revoke/clear creds | NOT TESTED | Live session pending |
| 24 | Handle expired OAuth credentials cleanly | NOT TESTED | Live session pending |
| 25 | Verify assistant remains operational completely offline | NOT TESTED | Live session pending |
| 26 | Trigger per-tool rate limit / `Retry-After` handling | NOT TESTED | Live session pending |
| 27 | Verify read timeout triggers bounded idempotent retry | NOT TESTED | Live session pending |
| 28 | Verify POST timeout produces `UNKNOWN_OUTCOME` without retry | NOT TESTED | Live session pending |
| 29 | Verify circuit breaker opens on consecutive failures | NOT TESTED | Live session pending |
| 30 | Verify circuit breaker recovers `HALF_OPEN -> CLOSED` | NOT TESTED | Live session pending |
| 31 | Verify user approval fails if arguments change | NOT TESTED | Live session pending |
| 32 | Verify expired approval token rejection | NOT TESTED | Live session pending |
| 33 | Verify single-use approval replay rejection | NOT TESTED | Live session pending |
| 34 | Trigger `EmergencyStop` halting integration execution | NOT TESTED | Live session pending |
| 35 | Disable & re-enable integration hiding/restoring tools | NOT TESTED | Live session pending |
| 36 | Probe optional local n8n health via voice/UI | NOT TESTED | Live session pending |
| 37 | Voice command: "Show my connected integrations" | NOT TESTED | Live session pending |
| 38 | Voice command: "Disconnect the ... integration" + confirm | NOT TESTED | Live session pending |
| 39 | UI async health check responsiveness during slow network | NOT TESTED | Live session pending |
| 40 | Restart persistence of integration states, metrics & audits | NOT TESTED | Live session pending |
