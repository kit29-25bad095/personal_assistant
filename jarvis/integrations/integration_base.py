"""Provider-neutral adapter interfaces, OAuth2 PKCE flow, and external REST adapter."""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode, urlparse

import requests

from jarvis.integrations.credential_store import CredentialManager, redact_secrets_recursive
from jarvis.integrations.exceptions import (
    IntegrationError,
    InvalidProviderResponseError,
    ManifestValidationError,
    ProviderUnavailableError,
)
from jarvis.integrations.models import (
    AuthType,
    ErrorCategory,
    HealthReport,
    IntegrationManifest,
    IntegrationState,
    NormalizedExecutionOutcome,
)

logger = logging.getLogger("jarvis.integrations.base")

ALLOWED_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def validate_redirect_uri(redirect_uri: str) -> str:
    """Restrict OAuth2 redirect URIs strictly to loopback HTTP addresses."""
    parsed = urlparse((redirect_uri or "").strip())
    if parsed.scheme not in ("http", "https"):
        raise ManifestValidationError(f"Unsupported OAuth redirect scheme '{parsed.scheme}'.")
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_LOOPBACK_HOSTS:
        raise ManifestValidationError(
            f"OAuth redirect URI host '{host}' rejected; only loopback redirect URIs are permitted."
        )
    return redirect_uri.strip()


class OAuth2PKCEHelper:
    """RFC 7636 PKCE + state-validated OAuth 2.0 helper without secret logging."""

    def __init__(self) -> None:
        self._pending_states: Dict[str, Dict[str, str]] = {}
        self._lock = threading.Lock()

    def begin_authorization(
        self,
        *,
        integration_id: str,
        auth_url: str,
        client_id: str,
        redirect_uri: str,
        scopes: List[str],
    ) -> Tuple[str, str, str]:
        """Generate PKCE verifier/challenge, state token, and full authorization URL."""
        safe_redirect = validate_redirect_uri(redirect_uri)
        code_verifier = secrets.token_urlsafe(48)
        digest = hashlib.sha256(code_verifier.encode("ascii")).digest()
        code_challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
        state = secrets.token_urlsafe(24)

        with self._lock:
            self._pending_states[state] = {
                "integration_id": integration_id,
                "code_verifier": code_verifier,
                "redirect_uri": safe_redirect,
                "client_id": client_id,
            }

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": safe_redirect,
            "scope": " ".join(scopes),
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        sep = "&" if "?" in auth_url else "?"
        return f"{auth_url}{sep}{urlencode(params)}", state, code_challenge

    def exchange_code(
        self,
        *,
        integration_id: str,
        token_url: str,
        code: str,
        state: str,
        timeout_seconds: float = 8.0,
    ) -> Dict[str, Any]:
        """Validate OAuth state and exchange authorization code for tokens."""
        with self._lock:
            pending = self._pending_states.pop(state, None)
        if not pending or pending.get("integration_id") != integration_id:
            raise IntegrationError("OAuth state validation failed or mismatched integration_id.")

        payload = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending["redirect_uri"],
            "client_id": pending["client_id"],
            "code_verifier": pending["code_verifier"],
        }
        try:
            resp = requests.post(token_url, data=payload, timeout=timeout_seconds)
        except requests.exceptions.Timeout as exc:
            raise IntegrationError(f"OAuth token exchange timed out: {exc}") from exc
        except requests.exceptions.RequestException as exc:
            raise ProviderUnavailableError(f"OAuth endpoint unreachable: {exc}") from exc

        if resp.status_code != 200:
            raise IntegrationError(f"OAuth token exchange failed with HTTP {resp.status_code}.")
        try:
            token_data = resp.json()
        except Exception as exc:
            raise InvalidProviderResponseError("Malformed JSON returned from OAuth token endpoint.") from exc

        if not isinstance(token_data, dict) or not token_data.get("access_token"):
            raise InvalidProviderResponseError("OAuth token response missing required 'access_token'.")
        if "expires_in" in token_data and isinstance(token_data["expires_in"], (int, float)):
            token_data["expires_at"] = time.time() + float(token_data["expires_in"])
        return token_data

    def refresh_token(
        self,
        *,
        token_url: str,
        client_id: str,
        refresh_token: str,
        timeout_seconds: float = 8.0,
    ) -> Dict[str, Any]:
        """Exchange refresh_token for an updated access token."""
        if not refresh_token:
            raise IntegrationError("No refresh_token stored for token refresh.")
        try:
            resp = requests.post(
                token_url,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                },
                timeout=timeout_seconds,
            )
        except requests.exceptions.RequestException as exc:
            raise ProviderUnavailableError(f"OAuth refresh endpoint unreachable: {exc}") from exc
        if resp.status_code != 200:
            raise IntegrationError(f"Token refresh failed with HTTP {resp.status_code}.")
        data = resp.json()
        if not isinstance(data, dict) or not data.get("access_token"):
            raise InvalidProviderResponseError("Refresh response missing 'access_token'.")
        if "expires_in" in data and isinstance(data["expires_in"], (int, float)):
            data["expires_at"] = time.time() + float(data["expires_in"])
        if not data.get("refresh_token"):
            data["refresh_token"] = refresh_token
        return data

    def revoke_token(
        self,
        *,
        revoke_url: str,
        token: str,
        timeout_seconds: float = 6.0,
    ) -> bool:
        """Best-effort RFC 7009 token revocation during disconnect."""
        if not revoke_url or not token:
            return False
        try:
            resp = requests.post(revoke_url, data={"token": token}, timeout=timeout_seconds)
            return resp.status_code in (200, 204)
        except Exception:
            return False


class BaseIntegrationAdapter(ABC):
    """Contract implemented by local and external integration adapters."""

    @property
    @abstractmethod
    def manifest(self) -> IntegrationManifest:
        ...

    @abstractmethod
    def test_connection(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        ...

    @abstractmethod
    def health_check(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> HealthReport:
        ...

    @abstractmethod
    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        ...

    def disconnect(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> bool:
        """Optional explicit provider disconnection / token revocation hook."""
        if credentials is not None:
            credentials.clear_all_for_integration(self.manifest.integration_id)
        return True


class RestApiIntegrationAdapter(BaseIntegrationAdapter):
    """Provider-neutral REST API integration supporting API_KEY and OAUTH2_PKCE cleanly."""

    def __init__(
        self,
        manifest_spec: IntegrationManifest,
        *,
        health_endpoint: str = "/health",
        endpoint_map: Optional[Dict[str, Tuple[str, str]]] = None,
        oauth_helper: Optional[OAuth2PKCEHelper] = None,
    ) -> None:
        self._manifest = manifest_spec
        self.health_endpoint = health_endpoint
        # Maps capability_id -> (HTTP_METHOD, path_template)
        self.endpoint_map = endpoint_map or {}
        self.oauth_helper = oauth_helper or OAuth2PKCEHelper()

    @property
    def manifest(self) -> IntegrationManifest:
        return self._manifest

    def _build_auth_headers(self, credentials: Optional[CredentialManager]) -> Dict[str, str]:
        if credentials is None:
            return {}
        if self._manifest.auth_type == AuthType.API_KEY:
            key = credentials.get_credential(self._manifest.integration_id, "api_key")
            if key:
                return {"Authorization": f"Bearer {key}"}
        elif self._manifest.auth_type == AuthType.OAUTH2_PKCE:
            bundle = credentials.get_oauth_bundle(self._manifest.integration_id)
            if bundle and bundle.get("access_token"):
                return {"Authorization": f"Bearer {bundle['access_token']}"}
        elif self._manifest.auth_type == AuthType.WEBHOOK_SECRET:
            sec = credentials.get_credential(self._manifest.integration_id, "webhook_secret")
            if sec:
                return {"X-JARVIS-Secret": sec}
        return {}

    def test_connection(
        self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None
    ) -> HealthReport:
        t0 = time.time()
        base_url = str(config.get("base_url") or "").rstrip("/")
        if not base_url:
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.CONFIGURED,
                message="Missing required 'base_url' configuration.",
            )
        if self._manifest.auth_type in (AuthType.API_KEY, AuthType.OAUTH2_PKCE) and not self._build_auth_headers(
            credentials
        ):
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.ERROR,
                message="Missing required credentials in secure credential store.",
            )

        url = f"{base_url}{self.health_endpoint}"
        try:
            resp = requests.get(
                url,
                headers=self._build_auth_headers(credentials),
                timeout=min(self._manifest.default_timeout_seconds, 5.0),
            )
            ms = (time.time() - t0) * 1000.0
            if resp.status_code in (200, 204):
                return HealthReport(
                    integration_id=self._manifest.integration_id,
                    healthy=True,
                    state=IntegrationState.CONNECTED,
                    message=f"Connected successfully (HTTP {resp.status_code}).",
                    latency_ms=ms,
                )
            if resp.status_code in (401, 403):
                return HealthReport(
                    integration_id=self._manifest.integration_id,
                    healthy=False,
                    state=IntegrationState.ERROR,
                    message=f"Authentication rejected (HTTP {resp.status_code}).",
                    latency_ms=ms,
                )
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.DEGRADED,
                message=f"Provider health check returned HTTP {resp.status_code}.",
                latency_ms=ms,
            )
        except requests.exceptions.Timeout:
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.ERROR,
                message="Provider connection probe timed out.",
                latency_ms=(time.time() - t0) * 1000.0,
            )
        except requests.exceptions.RequestException as exc:
            return HealthReport(
                integration_id=self._manifest.integration_id,
                healthy=False,
                state=IntegrationState.DISCONNECTED,
                message=f"Provider unreachable: {redact_secrets_recursive(str(exc))}",
                latency_ms=(time.time() - t0) * 1000.0,
            )

    def health_check(
        self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None
    ) -> HealthReport:
        return self.test_connection(config, credentials)

    def execute_capability(
        self,
        capability_id: str,
        arguments: Dict[str, Any],
        *,
        config: Dict[str, Any],
        credentials: Optional[CredentialManager] = None,
        cancel_event: Optional[threading.Event] = None,
        idempotency_key: Optional[str] = None,
    ) -> NormalizedExecutionOutcome:
        t0 = time.time()
        cap = next((c for c in self._manifest.capabilities if c.capability_id == capability_id), None)
        if not cap:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.INVALID_REQUEST,
                error_message=f"Unknown capability '{capability_id}'.",
            )

        base_url = str(config.get("base_url") or "").rstrip("/")
        if not base_url:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.INVALID_REQUEST,
                error_message="Integration 'base_url' is not configured.",
            )

        if cancel_event and cancel_event.is_set():
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.EMERGENCY_STOP,
                error_message="Operation cancelled before network dispatch.",
            )

        method, path = self.endpoint_map.get(capability_id, ("GET" if cap.operation_category == "read" else "POST", f"/{capability_id}"))
        headers = {"Accept": "application/json", **self._build_auth_headers(credentials)}
        if self._manifest.auth_type in (AuthType.API_KEY, AuthType.OAUTH2_PKCE) and "Authorization" not in headers:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.AUTHENTICATION_FAILURE,
                error_message="Missing required credentials in secure store.",
            )
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{base_url}{path}"
        timeout = (min(3.0, cap.timeout_seconds), cap.timeout_seconds)
        try:
            if method.upper() == "GET":
                resp = requests.get(url, params=arguments, headers=headers, timeout=timeout)
            else:
                resp = requests.request(method.upper(), url, json=arguments, headers=headers, timeout=timeout)
            ms = (time.time() - t0) * 1000.0

            if resp.status_code in (401, 403):
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.AUTHENTICATION_FAILURE
                    if resp.status_code == 401
                    else ErrorCategory.PERMISSION_DENIED,
                    error_message=f"Provider rejected request (HTTP {resp.status_code}).",
                    duration_ms=ms,
                )
            if resp.status_code == 429:
                retry_after = 5.0
                try:
                    retry_after = float(resp.headers.get("Retry-After", "5"))
                except ValueError:
                    pass
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.RATE_LIMITED,
                    error_message=f"Provider rate-limited request (Retry-After={retry_after}s).",
                    duration_ms=ms,
                    metadata={"retry_after_seconds": retry_after},
                )
            if resp.status_code >= 500:
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.PROVIDER_UNAVAILABLE,
                    error_message=f"Provider server error HTTP {resp.status_code}.",
                    duration_ms=ms,
                )
            if resp.status_code >= 400:
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_REQUEST,
                    error_message=f"Provider client error HTTP {resp.status_code}.",
                    duration_ms=ms,
                )

            try:
                data = resp.json()
            except Exception:
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_RESPONSE,
                    error_message="Provider returned invalid or non-JSON response payload.",
                    duration_ms=ms,
                )

            if not isinstance(data, (dict, list)):
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.INVALID_RESPONSE,
                    error_message="Provider response JSON must be an object or list.",
                    duration_ms=ms,
                )

            return NormalizedExecutionOutcome(
                success=True,
                output=data,
                duration_ms=ms,
                metadata={"status_code": resp.status_code},
            )
        except (requests.exceptions.ReadTimeout, requests.exceptions.Timeout):
            ms = (time.time() - t0) * 1000.0
            # Side-effecting write/delete/message timeout after sending body has UNKNOWN_OUTCOME!
            if cap.has_external_effects or method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
                return NormalizedExecutionOutcome(
                    success=False,
                    output=None,
                    error_category=ErrorCategory.UNKNOWN_OUTCOME,
                    error_message="Request timed out after dispatch; remote side-effect outcome is UNKNOWN.",
                    is_unknown_outcome=True,
                    is_verified=False,
                    duration_ms=ms,
                )
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.TIMEOUT,
                error_message="Read request timed out.",
                duration_ms=ms,
            )
        except requests.exceptions.ConnectionError as exc:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.NETWORK_UNAVAILABLE,
                error_message=f"Network unavailable or connection refused: {exc}",
                duration_ms=(time.time() - t0) * 1000.0,
            )
        except Exception as exc:
            return NormalizedExecutionOutcome(
                success=False,
                output=None,
                error_category=ErrorCategory.OPERATION_FAILED,
                error_message=redact_secrets_recursive(str(exc)),
                duration_ms=(time.time() - t0) * 1000.0,
            )

    def disconnect(self, config: Dict[str, Any], credentials: Optional[CredentialManager] = None) -> bool:
        if credentials is not None and self._manifest.auth_type == AuthType.OAUTH2_PKCE:
            bundle = credentials.get_oauth_bundle(self._manifest.integration_id) or {}
            revoke_url = str(config.get("revoke_url") or "")
            if revoke_url and bundle.get("access_token"):
                self.oauth_helper.revoke_token(revoke_url=revoke_url, token=bundle["access_token"])
        return super().disconnect(config, credentials)
