# Phase T15.3 — Transport & Protocol Security Review

**Date:** 2026-12-18  
**Scope:** Gate 3 Threat Mitigation & Verification Matrix

---

## 1. Security Properties Verified

| Attack / Risk | Mitigation Enforced |
| :--- | :--- |
| **Plaintext Private-Key Leakage on Disk** | `pyOpenSSL` in-memory `SSL.Context` consumes `Ed25519PrivateKey` & `x509.Certificate` directly from RAM via `DistributedCredentialStore`; zero disk/temp key files; public PEM saver aborts on `PRIVATE KEY` markers. |
| **TLS Downgrade / Weak Cipher Suites** | `TLS1_3_VERSION` pinned min=max; compression and session tickets disabled; cipher negotiated verified as `TLSv1.3` (`TLS_AES_256_GCM_SHA384`). |
| **Trust-on-First-Use / Unpaired Node Certs** | `issue_device_certificate` strictly requires `DeviceRegistry.verify_registration(..., require_trusted=True)`. Unknown or `UNTRUSTED` UUIDs fail closed and log `cert.issue -> DENY`. |
| **Cross-CA / Missing Cert / Role Spoofing** | Strict `VERIFY_PEER | VERIFY_FAIL_IF_NO_PEER_CERT` + EKU verification (`SERVER_AUTH` vs `CLIENT_AUTH`) + CN/SAN node UUID binding checks reject rogue CAs, anonymous clients, and server impersonation. |
| **Mid-Session Compromise After Handshake** | `assert_peer_still_trusted()` checks `DeviceRegistry` + fingerprint validity on established channels before/after frame reads and via `enforce_revocation_for_node()`; zero messages accepted post-revocation. |
| **Replay / Frame Flood / Payload Code Injection** | 4-byte length prefix checked (`<= 262,144` bytes) prior to payload allocation; `BoundedReplayProtector` enforces nonce + `message_id` uniqueness + monotonic `sequence_no`; prohibited keys/code patterns rejected before dispatch. |
| **Unauthorized Listener Exposure** | Listener disabled by default (`enabled=False`), binds loopback (`127.0.0.1`), blocks `0.0.0.0`/`::`/public IPs, and gates LAN interfaces on explicit authorization. |
| **Tamper-Evident Audit Chain** | All cert issuances, CA rotations, handshakes, limit drops, rejections, and session revocations append to T11 `security_audit_chain` (`verify_audit_chain() == True`). |

---

## 2. Explicit Scope Boundaries & Residual Limitations

1. **Physical vs. Loopback Transport Validation:** Automated tests verified full mTLS 1.3 communication over Windows `127.0.0.1` loopback sockets across concurrent client threads. Physical two-device Wi-Fi/LAN testing (including firewall traversal and physical clock drift across Windows hosts) remains deferred to multi-device hardware acceptance testing.
2. **Windows Credential Manager Physical Vault Calls:** Isolated CI runs mocked `CredentialBackend` (`_MockVaultBackend` / `EphemeralTestCredentialBackend`) to avoid mutating the host Windows user vault; `UnavailableCredentialBackend` fail-closed behavior and default `WindowsCredentialManagerBackend` selection are verified.
3. **Gate 4+ Features Intentionally Deferred:** Pairing challenges, LAN discovery, remote task execution, and memory sync remain absent in Gate 3.
