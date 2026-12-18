# Phase T15.4 — Device Pairing Security Review

**Date:** 2026-12-18  
**Verifier Checklist Against Gate 4 Requirements**

1. **Zero Automatic Trust:** Verified candidates in `CREATED`, `CHALLENGE_ISSUED`, `RESPONSE_VERIFIED`, `AWAITING_APPROVAL`, and `DiscoveredDeviceCandidate` always return `verify_registration(..., require_trusted=True) -> False` until `approve_pairing()` completes.
2. **Pre-Approval T11 & EmergencyStop Integration:** `PairingService.approve_pairing()` rejects active `EmergencyStop`, rejects `is_voice_only=True` or `workflow_confirmed=False`, rejects non-interactive/worker actors, issues & consumes a T11 bound `UnifiedApprovalToken` (`distributed.pair_approve`), and records the action in `security_audit_chain`.
3. **Strict Certificate Sequencing:** `LocalCertificateAuthority.issue_device_certificate` runs ONLY after `DeviceRegistry.update_trust_status(..., DeviceTrustState.TRUSTED)` commits cleanly; rejected/cancelled/expired/emergency-blocked sessions produce zero certificates (`ca.get_public_certificate(nid) is None`).
4. **Revocation Integrity:** Revoked candidates (`DeviceRevokedError`) are denied both at invitation creation (`create_pairing_invitation`) and at challenge initiation (`request_challenge`), and `invalidate_for_revoked_node()` cancels any active sessions on revocation.
5. **No Plaintext Secret Persistence:** Audited SQLite dump assertions confirm `bootstrap_code`, raw `challenge`, and `PRIVATE KEY` never appear anywhere inside `pairing_sessions` or audit rows.
6. **Clean Shutdown:** `PairingService.stop()` marks `self._stopped = True` and transitions all active sessions (`CREATED`/`CHALLENGE_ISSUED`/`RESPONSE_VERIFIED`/`AWAITING_APPROVAL`) to `CANCELLED`.
