# PHASE T11 MANUAL VALIDATION CHECKLIST
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T11 — Unified Security & Permissions Architecture  

> **Honesty Notice:** None of the 50 live desktop/interactive scenarios below were physically executed in a live interactive GUI/microphone session during automated verification. All 50 scenarios are honestly reported as `NOT TESTED`.

| # | Scenario | Status | Notes |
| :-: | :--- | :---: | :--- |
| 1 | Normal benign voice command executes cleanly | NOT TESTED | Live session pending |
| 2 | High-risk voice command prompts explicit confirmation | NOT TESTED | Live session pending |
| 3 | Critical voice command enforces desktop step-up reauth | NOT TESTED | Live session pending |
| 4 | Vague approval prompts never appear ("Proceed?" absent) | NOT TESTED | Live session pending |
| 5 | Approval dialog shows exact action, risk & resource | NOT TESTED | Live session pending |
| 6 | Approval expiration rejects late execution | NOT TESTED | Live session pending |
| 7 | Approval cancellation aborts safely without side effects | NOT TESTED | Live session pending |
| 8 | Approval replay attempt blocked | NOT TESTED | Live session pending |
| 9 | Argument modification invalidates bound approval | NOT TESTED | Live session pending |
| 10 | Tool substitution invalidates bound approval | NOT TESTED | Live session pending |
| 11 | Desktop automation allowed app launch works | NOT TESTED | Live session pending |
| 12 | Desktop automation blocked key combo rejected | NOT TESTED | Live session pending |
| 13 | Destructive typed shell payload escalated & blocked | NOT TESTED | Live session pending |
| 14 | File read allowed only inside approved roots | NOT TESTED | Live session pending |
| 15 | File `../` traversal rejected | NOT TESTED | Live session pending |
| 16 | Windows Alternate Data Stream (`:stream`) rejected | NOT TESTED | Live session pending |
| 17 | Reserved device filename (`CON`/`NUL`) rejected | NOT TESTED | Live session pending |
| 18 | Symlink/junction escape outside approved root rejected | NOT TESTED | Live session pending |
| 19 | High-risk file deletion requires bound approval | NOT TESTED | Live session pending |
| 20 | Disallowed executable launch rejected | NOT TESTED | Live session pending |
| 21 | PID reuse detected & blocked on monitored apps | NOT TESTED | Live session pending |
| 22 | Scheduled high-risk task re-evaluates permissions at fire time | NOT TESTED | Live session pending |
| 23 | Interactive-only permission denied to background schedule | NOT TESTED | Live session pending |
| 24 | Revoking background grant halts next scheduled dispatch | NOT TESTED | Live session pending |
| 25 | T8 monitoring cannot auto-execute high-risk remediation | NOT TESTED | Live session pending |
| 26 | Triggering `EmergencyStop` halts active tools & desktop | NOT TESTED | Live session pending |
| 27 | EmergencyStop blocks subsequent new task starts | NOT TESTED | Live session pending |
| 28 | Disabled integration tools hidden from `ToolRegistry` | NOT TESTED | Live session pending |
| 29 | Integration disconnect clears stored credentials | NOT TESTED | Live session pending |
| 30 | Integration scope revocation immediately denies tool calls | NOT TESTED | Live session pending |
| 31 | Secret in LLM parameter rejected before tool runs | NOT TESTED | Live session pending |
| 32 | API key/Bearer token redacted from security audit chain | NOT TESTED | Live session pending |
| 33 | Security Center UI opens cleanly from tray (`🔐 SEC`) | NOT TESTED | Live session pending |
| 34 | Security Center UI opens cleanly from HUD (`SECURITY CENTER`) | NOT TESTED | Live session pending |
| 35 | Security Center displays active session & grants | NOT TESTED | Live session pending |
| 36 | Security Center filters denied/blocked events clearly | NOT TESTED | Live session pending |
| 37 | Grant & revoke temporary permission via Security Center UI | NOT TESTED | Live session pending |
| 38 | Revoke pending approval token via Security Center UI | NOT TESTED | Live session pending |
| 39 | Verify audit hash chain integrity button works in UI | NOT TESTED | Live session pending |
| 40 | Export redacted security audits JSON from UI | NOT TESTED | Live session pending |
| 41 | Terminate session revokes grants & pending tokens | NOT TESTED | Live session pending |
| 42 | Offline mode security enforcement remains 100% functional | NOT TESTED | Live session pending |
| 43 | Prompt injection inside T9 retrieved memory neutralized | NOT TESTED | Live session pending |
| 44 | Prompt injection inside external API output neutralized | NOT TESTED | Live session pending |
| 45 | Malicious custom JSON manifest (`python_module`) rejected | NOT TESTED | Live session pending |
| 46 | T6 plan version mismatch blocks stale approval | NOT TESTED | Live session pending |
| 47 | T6 step argument tamper blocks approval consumption | NOT TESTED | Live session pending |
| 48 | Audit chain tamper detection catches modified SQLite row | NOT TESTED | Live session pending |
| 49 | Recovery after restart maintains audit hash chain continuity | NOT TESTED | Live session pending |
| 50 | Shutdown drains all security/execution workers cleanly | NOT TESTED | Live session pending |
