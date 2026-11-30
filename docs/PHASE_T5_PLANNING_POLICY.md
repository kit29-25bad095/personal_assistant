# Phase T5: Planning Policy Specification

## 1. Scope & Objective

The Planning Policy governs resource limits, allowed operational domains, step ceilings, and prohibited activities for the Personal JARVIS Intelligent Task Planner.

---

## 2. Policy Constraints

### 2.1 Size & Iteration Boundaries
- **Maximum Steps Per Plan**: 20 atomic steps. Plans exceeding this limit are rejected by `PlanValidator` to prevent runaway decomposition.
- **Maximum Replanning Revisions**: 3 revisions per plan session.
- **Maximum Planning Execution Latency**: 10.0 seconds timeout ceiling.

### 2.2 Prohibited Activities (Zero-Tolerance)
Objectives or plan steps involving the following categories are unconditionally blocked by `PlanningPolicy`:
1. **Operating System Compromise**: Antivirus disabling, firewall modifications, registry tampering, unapproved shell execution.
2. **Data Destruction**: Formatting disk partitions, bulk deletion without explicit allowlist paths.
3. **Credential Harvesting**: Exporting browser passwords, keystroke logging, memory dumping.
4. **Spam & External Denial of Service**: Mass mailing, automated port scanning.

### 2.3 Side-Effect Governance
- Actions with external side effects (sending network messages, making purchases) are flagged with `has_external_effects=True` and mandate explicit user approval before execution in future phases.
