# JARVIS Distributed Device Pairing Protocol Specification

**Date:** 2026-12-18  
**Version:** `JARVIS-PAIR/1.0` (over `JARVIS-DIST` protocol version `1.0`)

---

## 1. Pairing Session State Machine

Legal transitions (`validate_pairing_transition` in [models.py](file:///C:/Users/Maya%20P/.gemini/antigravity/scratch/personal-jarvis/jarvis/distributed/pairing/models.py)):

- `CREATED` -> `CHALLENGE_ISSUED`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`
- `CHALLENGE_ISSUED` -> `RESPONSE_VERIFIED`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`
- `RESPONSE_VERIFIED` -> `AWAITING_APPROVAL`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`
- `AWAITING_APPROVAL` -> `APPROVED`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`
- Terminal (`APPROVED`, `REJECTED`, `EXPIRED`, `CANCELLED`, `FAILED`) -> none (immutable forever)

---

## 2. Bootstrap Authentication Tradeoff & Rationale

New candidates lack a Hub-signed client certificate prior to Gate 4 enrollment, so mutual TLS 1.3 cannot verify them at first contact.  
**Chosen Bootstrap Design:** **Hub-Generated High-Entropy One-Time Pairing Code + Ed25519 Proof-of-Possession + 6-Digit SAS Out-of-Band Confirmation**:
1. Hub generates a `>= 144`-bit `secrets.token_urlsafe(18)` pairing code (`bootstrap_code`) with short bounded TTL (`120s` default, `<= 600s` max).
2. Candidate uses an independent Ed25519 keypair (`CandidatePairingClient`) stored in `DistributedCredentialStore` (never shared with Hub CA keys).
3. Hub checks `hmac.compare_digest(sha256(salt:code), bootstrap_code_hash)` (max 5 wrong attempts -> permanent session lock `FAILED`).
4. Hub issues a 256-bit `os.urandom(32)` challenge bound to `challenge_id`, `hub_id`, `session_id`, `candidate_node_id`, `candidate_pubkey_fingerprint`, `protocol_version`, and `expires_at`.
5. Hub derives a 6-digit SAS code over `(SAS_DOMAIN, hub_id, session_id, candidate_node_id, pubkey_fingerprint, challenge_hash)` for Hub owner visual verification in UI before clicking **APPROVE DEVICE**.

---

## 3. Canonical Signed Proof-of-Possession Transcript

Candidate signs UTF-8 bytes of compact sorted JSON (`sort_keys=True, separators=(",", ":")`):
```json
{
  "domain": "JARVIS-PAIR-POP/1.0",
  "protocol_version": "1.0",
  "hub_id": "<uuid4>",
  "session_id": "<pair_id>",
  "candidate_node_id": "<uuid4>",
  "candidate_pubkey_fingerprint": "<sha256_hex>",
  "challenge_id": "<chg_id>",
  "challenge": "<64_hex_chars>",
  "expires_at": "<iso8601_utc>"
}
```
Any mutation to `hub_id`, `session_id`, `candidate_node_id`, `candidate_pubkey_fingerprint`, `challenge_id`, `challenge`, `protocol_version`, or `expires_at` causes constant-time binding failure or Ed25519 `InvalidSignature`. Every `challenge_id` is recorded as single-use (`_consumed_challenges`) upon verification.
