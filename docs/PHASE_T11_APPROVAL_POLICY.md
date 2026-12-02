# PHASE T11 APPROVAL & CONFIRMATION POLICY
**Project:** Personal J.A.R.V.I.S.  
**Phase:** T11 — Unified Security & Permissions Architecture  

---

## 1. Context-Bound Single-Use Approvals (`UnifiedApprovalManager`)
Every approval token (`uappr_...`) binds to:
- `session_id`, `subject_id`
- `tool_id`, `integration_id`, `action`
- `args_hash` (`canonical_args_digest(arguments)`)
- `resource`, `risk_level`
- `plan_id`, `plan_version`, `task_id`
- `created_at`, `expires_at`, `consumed`, `revoked`

## 2. Enforced Security Properties
- Prevents replay (`consumed=True`), argument tampering (`args_hash`), tool/integration/task/plan-version/session substitution, expired usage, revoked tokens, and unrelated task inheritance.
- Human confirmation prompts explicitly state action, risk level, target resource, and irreversibility warning (`format_clear_confirmation_prompt`).
- Voice triggers for `CRITICAL` actions mandate desktop step-up verification (`REQUIRE_REAUTHENTICATION`).
