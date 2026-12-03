"""OS-backed Credential Storage (Windows Credential Manager) & Secret Redaction."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import json
import logging
import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

from jarvis.integrations.exceptions import CredentialStoreError, CredentialStoreUnavailableError

logger = logging.getLogger("jarvis.integrations.credential_store")

SENSITIVE_KEY_WORDS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "access_token",
    "refresh_token",
    "authorization",
    "client_secret",
    "credential",
    "private_key",
    "code_verifier",
    "passphrase",
    "client_key",
    "signing_key",
    "hmac_key",
)

HEADER_TOKEN_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9\-_\.=]+", re.IGNORECASE)


def redact_secrets_recursive(obj: Any) -> Any:
    """Recursively scrub credentials, tokens, and Authorization headers from logs/audits."""
    if isinstance(obj, dict):
        out: Dict[str, Any] = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(w in kl for w in SENSITIVE_KEY_WORDS):
                out[k] = "[REDACTED]"
            else:
                out[k] = redact_secrets_recursive(v)
        return out
    if isinstance(obj, list):
        return [redact_secrets_recursive(x) for x in obj]
    if isinstance(obj, str):
        return HEADER_TOKEN_RE.sub(r"\1[REDACTED]", obj)
    return obj


def mask_credential_preview(value: str) -> str:
    """Return a heavily masked non-secret preview (never full token)."""
    if not value:
        return "<unset>"
    if len(value) <= 6:
        return "******"
    return f"{value[:2]}****{value[-2:]} (len={len(value)})"


class CredentialBackend(ABC):
    """Abstract secure backend for integration secrets."""

    @property
    @abstractmethod
    def backend_name(self) -> str:
        ...

    @abstractmethod
    def is_available(self) -> bool:
        ...

    @abstractmethod
    def write_secret(self, target: str, secret_value: str) -> None:
        ...

    @abstractmethod
    def read_secret(self, target: str) -> Optional[str]:
        ...

    @abstractmethod
    def delete_secret(self, target: str) -> bool:
        ...


class WindowsCredentialManagerBackend(CredentialBackend):
    """Native Win32 Windows Credential Manager via advapi32.dll (zero external packages)."""

    CRED_TYPE_GENERIC = 1
    CRED_PERSIST_LOCAL_MACHINE = 2

    def __init__(self) -> None:
        self._advapi = None
        if os.name == "nt":
            try:
                self._advapi = ctypes.WinDLL("advapi32.dll", use_last_error=True)
            except Exception as exc:
                logger.debug(f"Could not load advapi32.dll: {exc}")

    @property
    def backend_name(self) -> str:
        return "WindowsCredentialManager"

    def is_available(self) -> bool:
        return os.name == "nt" and self._advapi is not None

    def _ensure_structs(self):
        class FILETIME(ctypes.Structure):
            _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

        class CREDENTIAL_ATTRIBUTE(ctypes.Structure):
            _fields_ = [
                ("Keyword", wintypes.LPWSTR),
                ("Flags", wintypes.DWORD),
                ("ValueSize", wintypes.DWORD),
                ("Value", ctypes.POINTER(ctypes.c_ubyte)),
            ]

        class CREDENTIALW(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.POINTER(CREDENTIAL_ATTRIBUTE)),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        return CREDENTIALW

    def write_secret(self, target: str, secret_value: str) -> None:
        if not self.is_available():
            raise CredentialStoreUnavailableError(
                "Windows Credential Manager (advapi32) is unavailable on this platform."
            )
        CREDENTIALW = self._ensure_structs()
        blob_bytes = secret_value.encode("utf-16-le")
        buf = (ctypes.c_ubyte * len(blob_bytes))(*blob_bytes)
        cred = CREDENTIALW()
        cred.Flags = 0
        cred.Type = self.CRED_TYPE_GENERIC
        cred.TargetName = target
        cred.Comment = "JARVIS Integration Credential"
        cred.CredentialBlobSize = len(blob_bytes)
        cred.CredentialBlob = buf
        cred.Persist = self.CRED_PERSIST_LOCAL_MACHINE
        cred.UserName = "jarvis"

        self._advapi.CredWriteW.argtypes = [ctypes.POINTER(CREDENTIALW), wintypes.DWORD]
        self._advapi.CredWriteW.restype = wintypes.BOOL
        ok = self._advapi.CredWriteW(ctypes.byref(cred), 0)
        if not ok:
            err = ctypes.get_last_error()
            raise CredentialStoreError(f"CredWriteW failed for '{target}' with Win32 error {err}.")

    def read_secret(self, target: str) -> Optional[str]:
        if not self.is_available():
            raise CredentialStoreUnavailableError("Windows Credential Manager is unavailable.")
        CREDENTIALW = self._ensure_structs()
        p_cred = ctypes.POINTER(CREDENTIALW)()
        self._advapi.CredReadW.argtypes = [
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(CREDENTIALW)),
        ]
        self._advapi.CredReadW.restype = wintypes.BOOL
        self._advapi.CredFree.argtypes = [ctypes.c_void_p]

        ok = self._advapi.CredReadW(target, self.CRED_TYPE_GENERIC, 0, ctypes.byref(p_cred))
        if not ok:
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return None
            raise CredentialStoreError(f"CredReadW failed for '{target}' with Win32 error {err}.")
        try:
            size = p_cred.contents.CredentialBlobSize
            raw = ctypes.string_at(p_cred.contents.CredentialBlob, size)
            return raw.decode("utf-16-le")
        finally:
            self._advapi.CredFree(p_cred)

    def delete_secret(self, target: str) -> bool:
        if not self.is_available():
            raise CredentialStoreUnavailableError("Windows Credential Manager is unavailable.")
        self._advapi.CredDeleteW.argtypes = [wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
        self._advapi.CredDeleteW.restype = wintypes.BOOL
        ok = self._advapi.CredDeleteW(target, self.CRED_TYPE_GENERIC, 0)
        if not ok:
            err = ctypes.get_last_error()
            if err == 1168:  # ERROR_NOT_FOUND
                return False
            raise CredentialStoreError(f"CredDeleteW failed for '{target}' with Win32 error {err}.")
        return True


class UnavailableCredentialBackend(CredentialBackend):
    """Fail-safe backend used to test/handle missing OS credential storage without leaking to plaintext."""

    @property
    def backend_name(self) -> str:
        return "Unavailable"

    def is_available(self) -> bool:
        return False

    def write_secret(self, target: str, secret_value: str) -> None:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")

    def read_secret(self, target: str) -> Optional[str]:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")

    def delete_secret(self, target: str) -> bool:
        raise CredentialStoreUnavailableError("No secure OS credential backend is available.")


class EphemeralTestCredentialBackend(CredentialBackend):
    """In-memory-only backend strictly for isolated automated tests (never written to disk)."""

    def __init__(self) -> None:
        self._store: Dict[str, str] = {}

    @property
    def backend_name(self) -> str:
        return "EphemeralMemoryTestOnly"

    def is_available(self) -> bool:
        return True

    def write_secret(self, target: str, secret_value: str) -> None:
        self._store[target] = secret_value

    def read_secret(self, target: str) -> Optional[str]:
        return self._store.get(target)

    def delete_secret(self, target: str) -> bool:
        return self._store.pop(target, None) is not None


class CredentialManager:
    """High-level scoped credential store ensuring secrets stay outside configs, logs, and AI prompts."""

    TARGET_PREFIX = "JARVIS_INTEGRATION"

    def __init__(self, backend: Optional[CredentialBackend] = None) -> None:
        self.backend = backend or WindowsCredentialManagerBackend()

    def _target(self, integration_id: str, key: str) -> str:
        return f"{self.TARGET_PREFIX}:{integration_id}:{key}"

    @property
    def is_secure_store_available(self) -> bool:
        return self.backend.is_available()

    def store_credential(self, integration_id: str, key: str, value: str) -> None:
        if not value or not value.strip():
            raise CredentialStoreError("Credential value cannot be empty.")
        self.backend.write_secret(self._target(integration_id, key), value.strip())
        logger.info(f"Stored credential '{key}' for integration '{integration_id}' via {self.backend.backend_name}.")

    def get_credential(self, integration_id: str, key: str) -> Optional[str]:
        return self.backend.read_secret(self._target(integration_id, key))

    def has_credential(self, integration_id: str, key: str) -> bool:
        try:
            return self.get_credential(integration_id, key) is not None
        except CredentialStoreError:
            return False

    def rotate_credential(self, integration_id: str, key: str, new_value: str) -> None:
        self.store_credential(integration_id, key, new_value)
        logger.info(f"Rotated credential '{key}' for integration '{integration_id}'.")

    def delete_credential(self, integration_id: str, key: str) -> bool:
        deleted = self.backend.delete_secret(self._target(integration_id, key))
        if deleted:
            logger.info(f"Deleted credential '{key}' for integration '{integration_id}'.")
        return deleted

    def store_oauth_bundle(self, integration_id: str, token_payload: Dict[str, Any]) -> None:
        serialized = json.dumps(token_payload, ensure_ascii=False)
        self.store_credential(integration_id, "oauth_bundle", serialized)

    def get_oauth_bundle(self, integration_id: str) -> Optional[Dict[str, Any]]:
        raw = self.get_credential(integration_id, "oauth_bundle")
        if not raw:
            return None
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else None
        except json.JSONDecodeError:
            return None

    def clear_all_for_integration(self, integration_id: str) -> None:
        for key in ("api_key", "oauth_bundle", "webhook_secret", "client_secret"):
            try:
                self.delete_credential(integration_id, key)
            except CredentialStoreError:
                pass


_CRED_SCOPE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def validate_credential_scope(value: str, field_name: str) -> str:
    """Validate hub/node credential scope segments so targets remain unambiguous and bounded."""
    clean = (value or "").strip()
    if not clean or ".." in clean or not _CRED_SCOPE_RE.fullmatch(clean):
        raise CredentialStoreError(
            f"Invalid {field_name} for distributed credential target: must match [A-Za-z0-9._-]{{1,64}}."
        )
    return clean


@dataclass(frozen=True)
class DistributedCredentialRef:
    """Safe, secret-free pointer to a distributed credential stored in an OS backend."""

    hub_id: str
    node_id: str
    secret_kind: str
    target_name: str
    backend_name: str
    stored_at: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "hub_id": self.hub_id,
            "node_id": self.node_id,
            "secret_kind": self.secret_kind,
            "target_name": self.target_name,
            "backend_name": self.backend_name,
            "stored_at": self.stored_at,
        }

    def __repr__(self) -> str:
        return (
            f"DistributedCredentialRef(hub_id={self.hub_id!r}, node_id={self.node_id!r}, "
            f"secret_kind={self.secret_kind!r}, target_name={self.target_name!r}, "
            f"backend_name={self.backend_name!r})"
        )


class DistributedCredentialStore:
    """Scoped, fail-closed OS credential manager wrapper for distributed node secrets (Gate 2/3 contract).

    Secrets and private key material stay inside the OS-backed CredentialBackend
    (Windows Credential Manager by default) and NEVER fall back to plaintext files or SQLite.
    """

    TARGET_PREFIX = "JARVIS_DISTRIBUTED"
    MAX_SECRET_CHARS = 65536
    SUPPORTED_SECRET_KINDS: Tuple[str, ...] = (
        "device_private_key",
        "mtls_client_key",
        "hub_ca_key",
        "session_hmac_key",
        "pairing_secret",
        "node_auth_token",
    )

    def __init__(self, backend: Optional[CredentialBackend] = None) -> None:
        self.backend: CredentialBackend = backend or WindowsCredentialManagerBackend()

    @property
    def backend_name(self) -> str:
        return self.backend.backend_name

    @property
    def is_secure_store_available(self) -> bool:
        try:
            return bool(self.backend.is_available())
        except Exception:
            return False

    def require_available(self) -> None:
        """Fail closed whenever no secure OS-backed credential backend is active."""
        if not self.is_secure_store_available:
            raise CredentialStoreUnavailableError(
                f"Distributed secure credential backend '{self.backend.backend_name}' is unavailable; "
                "plaintext fallback is disabled."
            )

    @classmethod
    def build_target(cls, hub_id: str, node_id: str, secret_kind: str) -> str:
        safe_hub = validate_credential_scope(hub_id, "hub_id")
        safe_node = validate_credential_scope(node_id, "node_id")
        clean_kind = (secret_kind or "").strip()
        if clean_kind not in cls.SUPPORTED_SECRET_KINDS:
            raise CredentialStoreError(
                f"Unsupported distributed secret_kind '{clean_kind}'."
            )
        return f"{cls.TARGET_PREFIX}:{safe_hub}:{safe_node}:{clean_kind}"

    def store_node_secret(
        self,
        hub_id: str,
        node_id: str,
        secret_kind: str,
        secret_value: str,
    ) -> DistributedCredentialRef:
        self.require_available()
        target = self.build_target(hub_id, node_id, secret_kind)
        if not isinstance(secret_value, str) or not secret_value.strip():
            raise CredentialStoreError("Distributed secret value cannot be empty.")
        if len(secret_value) > self.MAX_SECRET_CHARS:
            raise CredentialStoreError(
                f"Distributed secret exceeds maximum allowed length ({self.MAX_SECRET_CHARS} chars)."
            )
        try:
            self.backend.write_secret(target, secret_value)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Failed writing distributed secret '{secret_kind}' for node '{node_id}'."
            ) from exc
        logger.info(
            f"Stored distributed credential kind='{secret_kind}' node='{node_id}' "
            f"via backend='{self.backend.backend_name}'."
        )
        return DistributedCredentialRef(
            hub_id=hub_id.strip(),
            node_id=node_id.strip(),
            secret_kind=secret_kind.strip(),
            target_name=target,
            backend_name=self.backend.backend_name,
            stored_at=datetime.now(timezone.utc).isoformat(),
        )

    def get_node_secret(self, hub_id: str, node_id: str, secret_kind: str) -> Optional[str]:
        self.require_available()
        target = self.build_target(hub_id, node_id, secret_kind)
        try:
            return self.backend.read_secret(target)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Failed reading distributed secret '{secret_kind}' for node '{node_id}'."
            ) from exc

    def has_node_secret(self, hub_id: str, node_id: str, secret_kind: str) -> bool:
        return self.get_node_secret(hub_id, node_id, secret_kind) is not None

    def update_node_secret(
        self,
        hub_id: str,
        node_id: str,
        secret_kind: str,
        new_secret_value: str,
    ) -> DistributedCredentialRef:
        ref = self.store_node_secret(hub_id, node_id, secret_kind, new_secret_value)
        logger.info(f"Updated distributed credential kind='{secret_kind}' node='{node_id}'.")
        return ref

    def delete_node_secret(self, hub_id: str, node_id: str, secret_kind: str) -> bool:
        self.require_available()
        target = self.build_target(hub_id, node_id, secret_kind)
        try:
            deleted = self.backend.delete_secret(target)
        except CredentialStoreError:
            raise
        except Exception as exc:
            raise CredentialStoreError(
                f"Failed deleting distributed secret '{secret_kind}' for node '{node_id}'."
            ) from exc
        if deleted:
            logger.info(f"Deleted distributed credential kind='{secret_kind}' node='{node_id}'.")
        return deleted

    def clear_all_node_secrets(self, hub_id: str, node_id: str) -> int:
        self.require_available()
        removed = 0
        for kind in self.SUPPORTED_SECRET_KINDS:
            if self.delete_node_secret(hub_id, node_id, kind):
                removed += 1
        return removed
