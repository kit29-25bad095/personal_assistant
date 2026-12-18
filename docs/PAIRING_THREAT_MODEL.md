# Phase T15.4 — Device Pairing Threat Model

**Date:** 2026-12-18  
**Scope:** Bootstrap, Challenge-Response, Approval, Revocation, and Controlled Discovery

| Threat ID | Threat Scenario | Enforced Gate 4 Mitigation |
| :--- | :--- | :--- |
| **TH-PAIR-01** | Rogue LAN device auto-enrolling or impersonating already-discovered peer | Discovery stays disabled by default (`enabled=False`) and forces `trust_state=UNTRUSTED`; remote initiation strictly requires Hub invitation + 144-bit bootstrap code hash + explicit Hub owner UI approval. |
| **TH-PAIR-02** | Brute-forcing the pairing bootstrap code | Per-session `attempt_count >= 5` permanently transitions session to `FAILED`; per-candidate sliding window rate limit (`PairingRateLimitError`); max concurrent active invitations capped at `4`. |
| **TH-PAIR-03** | MITM substituting candidate public key between challenge and approval | Pubkey fingerprint locked at `request_challenge()`; any key change fails session (`FAILED`); 6-digit SAS hash binds `(hub_id, session_id, node_id, pubkey_fp, challenge_hash)` for human visual match. |
| **TH-PAIR-04** | Replay of captured signed response or reuse of old challenge | Single-use `_consumed_challenges` set blocks duplicate `challenge_id`; terminal state guard blocks reuse after `APPROVED`/`REJECTED`/`EXPIRED`/`CANCELLED`/`FAILED`. |
| **TH-PAIR-05** | Privilege escalation (`requested_role='hub'`) or forbidden remote shell caps | `PairingInitiationRequest` rejects any role != `'worker'`; capabilities validated against `FORBIDDEN_REMOTE_CAPABILITY_NAMES` (`shell`, `powershell`, `cmd`, `eval`, etc.). |
| **TH-PAIR-06** | Approval via voice spoofing or during `EmergencyStop` | `approve_pairing()` blocks `is_voice_only=True`, checks `EmergencyStop.is_triggered`, enforces T11 `CentralAuthorizationService` single-use bound approval token, then updates `DeviceRegistry` BEFORE calling `LocalCertificateAuthority`. |
| **TH-PAIR-07** | Secret/key leakage in SQLite `pairing_sessions` | Only salted SHA-256 `bootstrap_code_hash`, `challenge_hash`, and public key/fingerprint are persisted; private keys remain exclusively in `DistributedCredentialStore`. |
| **TH-PAIR-08** | UDP discovery packet flood / DoS or wildcard exposure | `DiscoveryConfig` blocks `0.0.0.0`/`::` & public IPs, drops frames `> 2048` bytes before parsing, bounds candidate table to `16`, and enforces per-source rate limits. |

## Residual Limitations
1. Physical human out-of-band SAS comparison across two distinct devices over real LAN/Wi-Fi was not physically executed (simulated deterministically in unit tests).
2. Live Windows Credential Manager writes (`CredWriteW`) were mocked via `_MockVault` in CI tests to keep the host user vault clean.
