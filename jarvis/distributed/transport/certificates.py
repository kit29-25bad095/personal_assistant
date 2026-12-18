"""Offline Hub Certificate Authority & In-Memory Device Certificate Lifecycle (Phase T15 Gate 3)."""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from jarvis.distributed.exceptions import (
    CertificateAuthorityError,
    CertificateExpiredError,
    CertificateRevokedError,
    CertificateValidationError,
    PrivateKeyStorageError,
)
from jarvis.distributed.identity.models import (
    DeviceCredentialMetadata,
    DeviceTrustState,
    NodeRole,
    is_valid_device_uuid,
    utc_now_iso,
)
from jarvis.distributed.registry import DeviceRegistry
from jarvis.integrations.credential_store import DistributedCredentialStore
from jarvis.integrations.exceptions import CredentialStoreError

logger = logging.getLogger("jarvis.distributed.transport.certificates")

DEFAULT_CA_VALIDITY_DAYS = 1825  # ~5 years for local Hub Root CA
DEFAULT_DEVICE_VALIDITY_DAYS = 90
NODE_URN_PREFIX = "urn:jarvis:node:"
_CERT_PEM_HEADER = b"-----BEGIN CERTIFICATE-----"
_PRIVATE_KEY_MARKERS = (b"PRIVATE KEY", b"EC PARAMETERS", b"OPENSSH")


def _assert_public_cert_pem(pem_bytes: bytes) -> None:
    if _CERT_PEM_HEADER not in pem_bytes:
        raise CertificateValidationError("Invalid X.509 PEM certificate payload.")
    for marker in _PRIVATE_KEY_MARKERS:
        if marker in pem_bytes:
            raise PrivateKeyStorageError(
                "Security violation: private key material detected in public certificate buffer."
            )


def certificate_fingerprint_sha256(cert: x509.Certificate) -> str:
    """Return canonical lowercase hex SHA-256 fingerprint of DER-encoded X.509 certificate."""
    der = cert.public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest()


def extract_node_id_from_certificate(cert: x509.Certificate) -> str:
    """Extract and strictly validate bound device UUIDv4 from CN and URI SAN."""
    cn_attrs = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    if len(cn_attrs) != 1:
        raise CertificateValidationError("Certificate must contain exactly one Subject CN.")
    cn_node_id = str(cn_attrs[0].value).strip()
    if not is_valid_device_uuid(cn_node_id):
        raise CertificateValidationError(
            f"Certificate Subject CN '{cn_node_id}' is not a valid canonical device UUIDv4."
        )

    try:
        san_ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound as exc:
        raise CertificateValidationError("Certificate missing required SubjectAlternativeName extension.") from exc

    uris = san_ext.get_values_for_type(x509.UniformResourceIdentifier)
    expected_urn = f"{NODE_URN_PREFIX}{cn_node_id}"
    if expected_urn not in uris:
        raise CertificateValidationError(
            f"Certificate SAN missing bound node URI '{expected_urn}'."
        )
    return cn_node_id


def _load_private_key_from_store(
    cred_store: DistributedCredentialStore,
    hub_id: str,
    node_id: str,
    secret_kind: str,
) -> ed25519.Ed25519PrivateKey:
    try:
        raw_pem = cred_store.get_node_secret(hub_id, node_id, secret_kind)
    except CredentialStoreError as exc:
        raise PrivateKeyStorageError(f"Failed reading '{secret_kind}' from secure store: {exc}") from exc
    if not raw_pem:
        raise PrivateKeyStorageError(
            f"Private key '{secret_kind}' missing for node '{node_id}' in '{cred_store.backend_name}'."
        )
    try:
        key_obj = serialization.load_pem_private_key(raw_pem.encode("ascii"), password=None)
    except Exception as exc:
        raise PrivateKeyStorageError(f"Corrupted private key '{secret_kind}' for node '{node_id}'.") from exc
    if not isinstance(key_obj, ed25519.Ed25519PrivateKey):
        raise PrivateKeyStorageError("Expected Ed25519 private key in distributed credential store.")
    return key_obj


def _store_private_key_in_store(
    cred_store: DistributedCredentialStore,
    hub_id: str,
    node_id: str,
    secret_kind: str,
    private_key: ed25519.Ed25519PrivateKey,
) -> str:
    pem_str = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    try:
        ref = cred_store.store_node_secret(hub_id, node_id, secret_kind, pem_str)
    except CredentialStoreError as exc:
        raise PrivateKeyStorageError(
            f"Refusing to persist private key without secure backend '{cred_store.backend_name}': {exc}"
        ) from exc
    return ref.target_name


@dataclass
class InMemoryDeviceIdentityBundle:
    """Ephemeral in-memory TLS credential material assembled solely inside trusted RAM (never serialized to JSON)."""

    hub_id: str
    node_id: str
    role: NodeRole
    certificate: x509.Certificate
    private_key: ed25519.Ed25519PrivateKey
    trusted_ca_certificates: Tuple[x509.Certificate, ...]
    fingerprint_sha256: str

    def __repr__(self) -> str:
        return (
            f"InMemoryDeviceIdentityBundle(hub_id={self.hub_id!r}, node_id={self.node_id!r}, "
            f"role={self.role.value!r}, fingerprint={self.fingerprint_sha256[:12]}...)"
        )


@dataclass(frozen=True)
class CARotationPlan:
    """Structured CA rotation metadata supporting zero-downtime trust bundle transitions."""

    active_ca_fingerprint: str
    previous_ca_fingerprint: Optional[str]
    rotated_at: str
    requires_worker_reissue: bool


class LocalCertificateAuthority:
    """Offline Ed25519 local Root CA integrated with DeviceRegistry & DistributedCredentialStore."""

    CA_SECRET_KIND = "hub_ca_key"
    NODE_KEY_KIND = "mtls_client_key"

    def __init__(
        self,
        *,
        hub_id: str,
        registry: DeviceRegistry,
        credential_store: DistributedCredentialStore,
        cert_dir: Optional[Path | str] = None,
        ca_validity_days: int = DEFAULT_CA_VALIDITY_DAYS,
        device_validity_days: int = DEFAULT_DEVICE_VALIDITY_DAYS,
    ) -> None:
        if not is_valid_device_uuid(hub_id):
            raise CertificateAuthorityError(f"Hub CA requires canonical UUIDv4 hub_id, got '{hub_id}'.")
        self.hub_id = hub_id
        self.registry = registry
        self.credential_store = credential_store
        self.cert_dir = Path(cert_dir).resolve() if cert_dir is not None else None
        if self.cert_dir is not None:
            self.cert_dir.mkdir(parents=True, exist_ok=True)
        self.ca_validity_days = max(30, int(ca_validity_days))
        self.device_validity_days = max(1, int(device_validity_days))

        self._ca_cert: Optional[x509.Certificate] = None
        self._previous_ca_certs: List[x509.Certificate] = []
        self._public_certs_by_node: Dict[str, x509.Certificate] = {}
        self._revoked_fingerprints: set[str] = set()
        self._rotation_history: List[CARotationPlan] = []

    @property
    def ca_certificate(self) -> x509.Certificate:
        if self._ca_cert is None:
            raise CertificateAuthorityError("Hub CA has not been initialized.")
        return self._ca_cert

    @property
    def trusted_ca_bundle(self) -> Tuple[x509.Certificate, ...]:
        if self._ca_cert is None:
            raise CertificateAuthorityError("Hub CA has not been initialized.")
        return tuple([self._ca_cert, *self._previous_ca_certs])

    @property
    def rotation_history(self) -> Tuple[CARotationPlan, ...]:
        return tuple(self._rotation_history)

    def _save_public_cert(self, filename: str, cert: x509.Certificate) -> None:
        pem = cert.public_bytes(serialization.Encoding.PEM)
        _assert_public_cert_pem(pem)
        if self.cert_dir is not None:
            target = self.cert_dir / filename
            target.write_bytes(pem)

    def _load_public_cert(self, filename: str) -> Optional[x509.Certificate]:
        if self.cert_dir is None:
            return None
        target = self.cert_dir / filename
        if not target.is_file():
            return None
        pem = target.read_bytes()
        _assert_public_cert_pem(pem)
        return x509.load_pem_x509_certificate(pem)

    def initialize_or_load_ca(self, *, now: Optional[datetime] = None) -> x509.Certificate:
        """Create a new local Hub CA or reload existing CA cert + protected CA key from OS store."""
        self.credential_store.require_available()

        existing_ca = self._ca_cert or self._load_public_cert("hub_ca.crt.pem")
        existing_key = None
        if self.credential_store.has_node_secret(self.hub_id, self.hub_id, self.CA_SECRET_KIND):
            existing_key = _load_private_key_from_store(
                self.credential_store, self.hub_id, self.hub_id, self.CA_SECRET_KIND
            )

        if existing_ca is not None and existing_key is not None:
            # Confirm CA key matches CA public certificate
            if (
                existing_ca.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
                == existing_key.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
            ):
                self._ca_cert = existing_ca
                self.validate_ca_certificate(existing_ca, now=now)
                return existing_ca

        ca_key = ed25519.Ed25519PrivateKey.generate()
        cur = now or datetime.now(timezone.utc)
        subject = x509.Name(
            [
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Personal JARVIS Local"),
                x509.NameAttribute(NameOID.COMMON_NAME, f"JARVIS-Hub-CA-{self.hub_id[:8]}"),
            ]
        )
        ca_cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(ca_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(cur - timedelta(minutes=2))
            .not_valid_after(cur + timedelta(days=self.ca_validity_days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
                critical=False,
            )
            .sign(ca_key, None)
        )
        _store_private_key_in_store(
            self.credential_store, self.hub_id, self.hub_id, self.CA_SECRET_KIND, ca_key
        )
        self._ca_cert = ca_cert
        self._save_public_cert("hub_ca.crt.pem", ca_cert)
        logger.info(
            f"Initialized local Hub CA fingerprint={certificate_fingerprint_sha256(ca_cert)[:16]}..."
        )
        return ca_cert

    def validate_ca_certificate(
        self,
        cert: x509.Certificate,
        *,
        now: Optional[datetime] = None,
    ) -> None:
        cur = now or datetime.now(timezone.utc)
        if cur < cert.not_valid_before_utc or cur > cert.not_valid_after_utc:
            raise CertificateExpiredError("CA certificate is outside its valid lifetime.")
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
        except x509.ExtensionNotFound as exc:
            raise CertificateValidationError("CA certificate missing BasicConstraints.") from exc
        if not bc.ca:
            raise CertificateValidationError("Certificate is not marked as CA (cA=False).")
        if cert.issuer != cert.subject:
            raise CertificateValidationError("Local root CA must be self-issued.")
        pub = cert.public_key()
        if not isinstance(pub, ed25519.Ed25519PublicKey):
            raise CertificateValidationError("Unsupported CA public key type; expected Ed25519.")
        try:
            pub.verify(cert.signature, cert.tbs_certificate_bytes)
        except InvalidSignature as exc:
            raise CertificateValidationError("CA self-signature verification failed.") from exc

    def rotate_ca(self, *, keep_previous_overlap: bool = True, now: Optional[datetime] = None) -> CARotationPlan:
        """Rotate Hub Root CA keypair cleanly while preserving optional overlap bundle for existing workers."""
        prev_cert = self.ca_certificate
        prev_fp = certificate_fingerprint_sha256(prev_cert)
        if keep_previous_overlap:
            self._previous_ca_certs = [prev_cert, *self._previous_ca_certs[:1]]
        else:
            self._previous_ca_certs = []

        self._ca_cert = None
        # Force fresh CA creation inside CredentialStore + public cert dir
        if self.cert_dir is not None and (self.cert_dir / "hub_ca.crt.pem").exists():
            (self.cert_dir / "hub_ca.crt.pem").unlink()
        new_cert = self.initialize_or_load_ca(now=now)
        new_fp = certificate_fingerprint_sha256(new_cert)
        plan = CARotationPlan(
            active_ca_fingerprint=new_fp,
            previous_ca_fingerprint=prev_fp if keep_previous_overlap else None,
            rotated_at=utc_now_iso(),
            requires_worker_reissue=True,
        )
        self._rotation_history.append(plan)
        self.registry._audit(
            actor="hub_user",
            node_id=self.hub_id,
            action="ca.rotate",
            decision="ALLOW",
            execution_result="ROTATED",
            reason=f"new_fp={new_fp[:12]} overlap={keep_previous_overlap}",
            risk_level="HIGH",
        )
        return plan

    def issue_device_certificate(
        self,
        node_id: str,
        *,
        dns_names: Sequence[str] = ("localhost",),
        ip_addresses: Sequence[str] = ("127.0.0.1", "::1"),
        validity_days: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> x509.Certificate:
        """Issue an Ed25519 X.509 certificate strictly for an explicitly TRUSTED registered device."""
        ok, reg_reason = self.registry.verify_registration(node_id, require_trusted=True)
        if not ok:
            self.registry._audit(
                actor="hub_ca",
                node_id=node_id if is_valid_device_uuid(node_id) else "invalid",
                action="cert.issue",
                decision="DENY",
                execution_result="BLOCKED",
                reason=reg_reason,
                risk_level="HIGH",
            )
            raise CertificateValidationError(f"Certificate issuance denied: {reg_reason}")

        dev = self.registry.get_device(node_id)
        if dev is None or dev.is_revoked:
            raise CertificateRevokedError(f"Device '{node_id}' is missing or revoked.")

        ca_cert = self.ca_certificate
        ca_key = _load_private_key_from_store(
            self.credential_store, self.hub_id, self.hub_id, self.CA_SECRET_KIND
        )

        # Mark prior active device certs superseded in metadata on reissue
        prior_active = self.registry.list_credential_metadata(node_id, include_revoked=False)
        for old in prior_active:
            if old.credential_kind == "mtls_device_cert" and old.fingerprint_sha256:
                self._revoked_fingerprints.add(old.fingerprint_sha256)

        dev_key = ed25519.Ed25519PrivateKey.generate()
        cur = now or datetime.now(timezone.utc)
        days = int(validity_days if validity_days is not None else self.device_validity_days)
        expires_dt = cur + timedelta(days=days)

        eku = (
            ExtendedKeyUsageOID.SERVER_AUTH
            if dev.role == NodeRole.HUB
            else ExtendedKeyUsageOID.CLIENT_AUTH
        )
        san_entries: List[x509.GeneralName] = [
            x509.UniformResourceIdentifier(f"{NODE_URN_PREFIX}{dev.node_id}"),
        ]
        for dns in dns_names:
            clean_dns = (dns or "").strip()
            if clean_dns:
                san_entries.append(x509.DNSName(clean_dns))
        for ip_raw in ip_addresses:
            clean_ip = (ip_raw or "").strip()
            if clean_ip:
                san_entries.append(x509.IPAddress(ipaddress.ip_address(clean_ip)))

        subject = x509.Name(
            [
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Personal JARVIS Node"),
                x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, dev.role.value),
                x509.NameAttribute(NameOID.COMMON_NAME, dev.node_id),
            ]
        )
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(ca_cert.subject)
            .public_key(dev_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(cur - timedelta(minutes=2))
            .not_valid_after(expires_dt)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.ExtendedKeyUsage([eku]), critical=False)
            .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(dev_key.public_key()),
                critical=False,
            )
        )
        try:
            aki = x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
                ca_cert.extensions.get_extension_for_class(x509.SubjectKeyIdentifier).value
            )
            builder = builder.add_extension(aki, critical=False)
        except x509.ExtensionNotFound:
            pass

        cert = builder.sign(ca_key, None)
        fp = certificate_fingerprint_sha256(cert)
        target_name = _store_private_key_in_store(
            self.credential_store, self.hub_id, dev.node_id, self.NODE_KEY_KIND, dev_key
        )
        self._public_certs_by_node[dev.node_id] = cert
        self._save_public_cert(f"{dev.node_id}.crt.pem", cert)

        meta = DeviceCredentialMetadata(
            cred_id=f"cert_{uuid.uuid4().hex[:12]}",
            node_id=dev.node_id,
            credential_kind="mtls_device_cert",
            credential_target=target_name,
            backend_name=self.credential_store.backend_name,
            fingerprint_sha256=fp,
            issued_at=cur.isoformat(),
            expires_at=expires_dt.isoformat(),
            revoked=False,
        )
        self.registry.record_credential_metadata(meta)
        self.registry._audit(
            actor="hub_ca",
            node_id=dev.node_id,
            action="cert.issue",
            decision="ALLOW",
            execution_result="ISSUED",
            reason=f"role={dev.role.value}, fp={fp[:12]}...",
            risk_level="MEDIUM",
        )
        return cert

    def renew_device_certificate(
        self,
        node_id: str,
        *,
        dns_names: Sequence[str] = ("localhost",),
        ip_addresses: Sequence[str] = ("127.0.0.1", "::1"),
        validity_days: Optional[int] = None,
        now: Optional[datetime] = None,
    ) -> x509.Certificate:
        """Issue a renewed device certificate & mark superseded active cert metadata revoked."""
        prior = self.registry.list_credential_metadata(node_id, include_revoked=False)
        new_cert = self.issue_device_certificate(
            node_id,
            dns_names=dns_names,
            ip_addresses=ip_addresses,
            validity_days=validity_days,
            now=now,
        )
        new_fp = certificate_fingerprint_sha256(new_cert)
        # Mark superseded records cleanly inside SQLite metadata
        now_iso = utc_now_iso()
        with self.registry._lock, self.registry.db._lock:
            conn = self.registry.db.get_connection()
            try:
                with conn:
                    conn.execute(
                        """
                        UPDATE node_credentials_metadata
                        SET revoked = 1, revoked_at = ?
                        WHERE node_id = ? AND credential_kind = 'mtls_device_cert' AND fingerprint_sha256 != ?
                        """,
                        (now_iso, node_id, new_fp),
                    )
            finally:
                conn.close()
        for old in prior:
            if old.fingerprint_sha256 and old.fingerprint_sha256 != new_fp:
                self._revoked_fingerprints.add(old.fingerprint_sha256)
        return new_cert

    def revoke_device_certificate(self, node_id: str, *, reason: str = "Certificate revoked") -> None:
        """Revoke device identity & all its issued certificates fail-closed."""
        for meta in self.registry.list_credential_metadata(node_id, include_revoked=True):
            if meta.fingerprint_sha256:
                self._revoked_fingerprints.add(meta.fingerprint_sha256)
        self._public_certs_by_node.pop(node_id, None)
        if self.cert_dir is not None:
            cert_file = self.cert_dir / f"{node_id}.crt.pem"
            if cert_file.exists():
                cert_file.unlink()
        self.registry.revoke_device(
            node_id,
            actor="hub_ca",
            reason=reason,
            credential_store=self.credential_store,
            hub_id=self.hub_id,
        )

    def get_public_certificate(self, node_id: str) -> Optional[x509.Certificate]:
        if node_id in self._public_certs_by_node:
            return self._public_certs_by_node[node_id]
        loaded = self._load_public_cert(f"{node_id}.crt.pem")
        if loaded is not None:
            self._public_certs_by_node[node_id] = loaded
        return loaded

    def load_in_memory_identity_bundle(self, node_id: str) -> InMemoryDeviceIdentityBundle:
        """Assemble certificate + in-memory private key strictly from OS credential store (zero disk key files)."""
        ok, reason = self.registry.verify_registration(node_id, require_trusted=True)
        if not ok:
            raise CertificateValidationError(f"Cannot load credentials for untrusted/revoked node '{node_id}': {reason}")
        dev = self.registry.get_device(node_id)
        assert dev is not None
        cert = self.get_public_certificate(node_id)
        if cert is None:
            raise CertificateValidationError(f"No issued public certificate found for node '{node_id}'.")
        self.verify_device_certificate(cert, expected_node_id=node_id, expected_role=dev.role)
        priv_key = _load_private_key_from_store(
            self.credential_store, self.hub_id, node_id, self.NODE_KEY_KIND
        )
        return InMemoryDeviceIdentityBundle(
            hub_id=self.hub_id,
            node_id=dev.node_id,
            role=dev.role,
            certificate=cert,
            private_key=priv_key,
            trusted_ca_certificates=self.trusted_ca_bundle,
            fingerprint_sha256=certificate_fingerprint_sha256(cert),
        )

    def verify_device_certificate(
        self,
        cert: x509.Certificate,
        *,
        expected_node_id: Optional[str] = None,
        expected_role: Optional[NodeRole] = None,
        now: Optional[datetime] = None,
    ) -> str:
        """Strictly validate CA chain, expiry, EKU, node binding, fingerprint, and DeviceRegistry state."""
        cur = now or datetime.now(timezone.utc)
        fp = certificate_fingerprint_sha256(cert)

        if fp in self._revoked_fingerprints:
            raise CertificateRevokedError(f"Certificate fingerprint '{fp[:12]}...' is revoked.")

        # 1. Verify BasicConstraints cA=False
        try:
            bc = cert.extensions.get_extension_for_class(x509.BasicConstraints).value
            if bc.ca:
                raise CertificateValidationError("Leaf device certificate cannot assert BasicConstraints ca=True.")
        except x509.ExtensionNotFound as exc:
            raise CertificateValidationError("Device certificate missing BasicConstraints.") from exc

        # 2. Verify validity dates
        if cur < cert.not_valid_before_utc or cur > cert.not_valid_after_utc:
            raise CertificateExpiredError(
                f"Device certificate expired or not yet valid (now={cur.isoformat()})."
            )

        # 3. Verify cryptographic issuer signature against trusted CA bundle
        matched_ca: Optional[x509.Certificate] = None
        for ca_candidate in self.trusted_ca_bundle:
            if cert.issuer != ca_candidate.subject:
                continue
            try:
                pub = ca_candidate.public_key()
                if not isinstance(pub, ed25519.Ed25519PublicKey):
                    continue
                pub.verify(cert.signature, cert.tbs_certificate_bytes)
                matched_ca = ca_candidate
                break
            except InvalidSignature:
                continue
        if matched_ca is None:
            raise CertificateValidationError("Certificate signature or issuer rejected by local Hub CA.")

        self.validate_ca_certificate(matched_ca, now=cur)

        # 4. Node UUID binding check
        cert_node_id = extract_node_id_from_certificate(cert)
        if expected_node_id is not None and cert_node_id != expected_node_id:
            raise CertificateValidationError(
                f"Certificate-to-node mismatch: cert='{cert_node_id}', expected='{expected_node_id}'."
            )

        # 5. Registry authority & revocation enforcement
        ok, reg_reason = self.registry.verify_registration(cert_node_id, require_trusted=True)
        if not ok:
            if "revoked" in reg_reason.lower():
                raise CertificateRevokedError(reg_reason)
            raise CertificateValidationError(reg_reason)

        dev = self.registry.get_device(cert_node_id)
        assert dev is not None

        # 6. Extended Key Usage alignment with Role
        role_check = expected_role or dev.role
        required_eku = (
            ExtendedKeyUsageOID.SERVER_AUTH
            if role_check == NodeRole.HUB
            else ExtendedKeyUsageOID.CLIENT_AUTH
        )
        try:
            eku_ext = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        except x509.ExtensionNotFound as exc:
            raise CertificateValidationError("Device certificate missing ExtendedKeyUsage.") from exc
        if required_eku not in eku_ext:
            raise CertificateValidationError(
                f"Certificate EKU does not permit role '{role_check.value}'."
            )

        # 7. Active fingerprint check in v4 SQLite metadata
        active_metas = [
            m
            for m in self.registry.list_credential_metadata(cert_node_id, include_revoked=False)
            if m.credential_kind == "mtls_device_cert"
        ]
        if not any(m.fingerprint_sha256 == fp for m in active_metas):
            raise CertificateRevokedError(
                f"Certificate fingerprint '{fp[:12]}...' is not active in registry metadata for '{cert_node_id}'."
            )
        return cert_node_id
