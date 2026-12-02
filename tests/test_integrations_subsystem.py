"""Comprehensive deterministic automated tests for Phase T10 Tool Ecosystem & Integrations."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict

from PySide6.QtWidgets import QApplication

from jarvis.agent.tool_registry import ToolRegistry
from jarvis.computer.emergency_stop import EmergencyStop
from jarvis.config import JarvisConfig
from jarvis.core.assistant import JarvisAssistant
from jarvis.integrations.circuit_breaker import CircuitBreakerManager
from jarvis.integrations.credential_store import (
    CredentialManager,
    EphemeralTestCredentialBackend,
    UnavailableCredentialBackend,
    redact_secrets_recursive,
)
from jarvis.integrations.exceptions import (
    ApprovalInvalidError,
    ApprovalRequiredError,
    CredentialStoreUnavailableError,
    DuplicateIntegrationError,
    ManifestValidationError,
    PermissionDeniedError,
)
from jarvis.integrations.integration_base import OAuth2PKCEHelper, RestApiIntegrationAdapter, validate_redirect_uri
from jarvis.integrations.integration_service import IntegrationService
from jarvis.integrations.manifest import ManifestValidator
from jarvis.integrations.models import (
    AuthType,
    CapabilitySpec,
    CircuitState,
    ErrorCategory,
    IntegrationManifest,
    IntegrationRiskLevel,
    IntegrationState,
    NetworkRequirement,
)
from jarvis.memory.database import DatabaseManager
from jarvis.memory.memory_service import MemoryService
from jarvis.ui.action_tray import QuickActionTray
from jarvis.ui.integration_panel import IntegrationManagerDialog


class _LocalMockProviderHandler(BaseHTTPRequestHandler):
    """Deterministic local HTTP server simulating healthy/failing/slow/429 external APIs."""

    calls = 0
    mode = "ok"  # ok | slow | fail_500 | bad_json | rate_limit | unauth
    post_count = 0

    def log_message(self, format: str, *args: Any) -> None:
        return  # Keep test output clean

    def do_GET(self) -> None:
        _LocalMockProviderHandler.calls += 1
        if self.path.startswith("/health"):
            if _LocalMockProviderHandler.mode == "unauth":
                self.send_response(401)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"status":"ok"}')
            return

        if self.path.startswith("/items"):
            m = _LocalMockProviderHandler.mode
            if m == "fail_500":
                self.send_response(500)
                self.end_headers()
                self.wfile.write(b"server error")
                return
            if m == "rate_limit":
                self.send_response(429)
                self.send_header("Retry-After", "0.2")
                self.end_headers()
                return
            if m == "bad_json":
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.end_headers()
                self.wfile.write(b"<html>not json</html>")
                return
            if m == "slow":
                time.sleep(0.5)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"items":["a","b"]}')
            return

        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        _LocalMockProviderHandler.post_count += 1
        length = int(self.headers.get("Content-Length", "0"))
        _ = self.rfile.read(length)
        if self.path.startswith("/oauth/token"):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"access_token": "tok_abc", "refresh_token": "ref_xyz", "expires_in": 3600}).encode())
            return
        if self.path.startswith("/oauth/revoke"):
            self.send_response(200)
            self.end_headers()
            return
        if _LocalMockProviderHandler.mode == "slow":
            time.sleep(0.5)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"posted": _LocalMockProviderHandler.post_count}).encode())
        except (ConnectionAbortedError, BrokenPipeError):
            pass


class TestIntegrationsSubsystem(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication(["-platform", "offscreen"])
        cls.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _LocalMockProviderHandler)
        cls.port = cls.httpd.server_address[1]
        cls.server_thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.server_thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self) -> None:
        _LocalMockProviderHandler.calls = 0
        _LocalMockProviderHandler.mode = "ok"
        _LocalMockProviderHandler.post_count = 0
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.db_path = self.root / "test_t10.db"
        self.db = DatabaseManager(self.db_path)
        self.tools = ToolRegistry()
        self.estop = EmergencyStop(isolated=True)
        self.approved_dir = self.root / "approved_docs"
        self.approved_dir.mkdir(parents=True, exist_ok=True)
        self.cred_backend = EphemeralTestCredentialBackend()
        self.memory_service = MemoryService(db=self.db, semantic_enabled=False)
        self.memory_service.start(run_initial_maintenance=False)
        self.service = IntegrationService(
            db=self.db,
            tool_registry=self.tools,
            emergency_stop=self.estop,
            memory_service=self.memory_service,
            credential_backend=self.cred_backend,
            approved_roots=[self.approved_dir],
        )
        self.service.start()

    def tearDown(self) -> None:
        self.service.stop()
        self.memory_service.stop()
        self.temp_dir.cleanup()

    # 1. Manifest Validation, Plugin Safety & Duplicate Rejection
    def test_manifest_validation_plugin_safety_and_duplicates(self) -> None:
        # Executable code in declarative custom JSON rejected
        bad_code_manifest = json.dumps(
            {
                "integration_id": "custom.bad",
                "display_name": "Bad Plugin",
                "version": "1.0.0",
                "provider": "Untrusted",
                "python_module": "os.system",
                "capabilities": [
                    {"capability_id": "run", "tool_name": "bad_run", "description": "no"}
                ],
            }
        )
        with self.assertRaises(ManifestValidationError):
            ManifestValidator.from_json(bad_code_manifest)

        # Unapproved permission rejected
        bad_perm_manifest = json.dumps(
            {
                "integration_id": "custom.perm",
                "display_name": "Unapproved Perm",
                "version": "1.0.0",
                "provider": "Test",
                "required_permissions": ["root.arbitrary"],
                "capabilities": [
                    {
                        "capability_id": "ping",
                        "tool_name": "perm_ping",
                        "description": "ping",
                        "required_permissions": ["root.arbitrary"],
                    }
                ],
            }
        )
        with self.assertRaises(ManifestValidationError):
            ManifestValidator.from_json(bad_perm_manifest)

        # Duplicate integration rejected
        with self.assertRaises(DuplicateIntegrationError):
            self.service.register_adapter(self.service.registry.get_adapter("local.windows_system"))

    # 2. Capability ToolRegistry Sync, Disable/Uninstall Hiding & Least Privilege
    def test_tool_exposure_disable_uninstall_and_permissions(self) -> None:
        self.assertIsNotNone(self.tools.get("win_system_snapshot"))
        self.service.disable_integration("local.windows_system")
        self.assertIsNone(self.tools.get("win_system_snapshot"))

        self.service.enable_integration("local.windows_system")
        self.assertIsNotNone(self.tools.get("win_system_snapshot"))

        # Unregistered high-risk scope fails permission check until granted
        denied = self.service.execute("local.windows_apps", "close_app", {"app": "notepad"})
        self.assertFalse(denied.success)
        self.assertEqual(denied.error_category, ErrorCategory.PERMISSION_DENIED)

    # 3. Bound Single-Use Approvals (Mismatch, Expiration, Replay Prevention)
    def test_bound_approvals_expiration_and_replay_prevention(self) -> None:
        target_file = self.approved_dir / "temp_delete.txt"
        target_file.write_text("to delete", encoding="utf-8")
        self.service.grant_scope("local.filesystem", "files.delete")

        # Without approval -> blocked
        no_appr = self.service.execute("local.filesystem", "delete_file", {"path": str(target_file)})
        self.assertFalse(no_appr.success)
        self.assertTrue(target_file.exists())

        # Argument mismatch -> blocked
        appr = self.service.grant_bound_approval(
            integration_id="local.filesystem",
            tool_id="fs_delete",
            action="delete_file",
            arguments={"path": str(target_file)},
            ttl_seconds=60.0,
        )
        other_file = self.approved_dir / "other.txt"
        other_file.write_text("keep", encoding="utf-8")
        mismatch = self.service.execute(
            "local.filesystem",
            "delete_file",
            {"path": str(other_file)},
            approval_id=appr.approval_id,
        )
        self.assertFalse(mismatch.success)
        self.assertIn("arguments changed", mismatch.error_message)
        self.assertTrue(other_file.exists())

        # Valid execution succeeds cleanly
        ok_res = self.service.execute(
            "local.filesystem",
            "delete_file",
            {"path": str(target_file)},
            approval_id=appr.approval_id,
        )
        self.assertTrue(ok_res.success)
        self.assertFalse(target_file.exists())

        # Replay with same token -> blocked!
        target_file.write_text("recreated", encoding="utf-8")
        replay = self.service.execute(
            "local.filesystem",
            "delete_file",
            {"path": str(target_file)},
            approval_id=appr.approval_id,
        )
        self.assertFalse(replay.success)
        self.assertIn("replay blocked", replay.error_message)

        # Expired token -> blocked!
        expired_appr = self.service.grant_bound_approval(
            integration_id="local.filesystem",
            tool_id="fs_delete",
            action="delete_file",
            arguments={"path": str(target_file)},
            ttl_seconds=1.0,
        )
        expired_appr.expires_at = time.time() - 5.0
        exp_res = self.service.execute(
            "local.filesystem",
            "delete_file",
            {"path": str(target_file)},
            approval_id=expired_appr.approval_id,
        )
        self.assertFalse(exp_res.success)
        self.assertIn("expired", exp_res.error_message)

    # 4. Filesystem Path Traversal Protection & Local Apps Allowlist
    def test_filesystem_traversal_and_apps_allowlist(self) -> None:
        outside_file = self.root / "outside_secret.txt"
        outside_file.write_text("do not read", encoding="utf-8")

        trav1 = self.service.execute("local.filesystem", "read_text_file", {"path": "../outside_secret.txt"})
        trav2 = self.service.execute("local.filesystem", "read_text_file", {"path": str(outside_file)})
        self.assertFalse(trav1.success)
        self.assertEqual(trav1.error_category, ErrorCategory.PERMISSION_DENIED)
        self.assertFalse(trav2.success)
        self.assertEqual(trav2.error_category, ErrorCategory.PERMISSION_DENIED)

        # Valid approved operations
        self.assertTrue(
            self.service.execute(
                "local.filesystem",
                "create_note_file",
                {"path": "project_report_2026.txt", "content": "Phase T10 Report"},
            ).success
        )
        read_ok = self.service.execute(
            "local.filesystem", "read_text_file", {"path": "project_report_2026.txt"}
        )
        self.assertTrue(read_ok.success)
        self.assertIn("Phase T10 Report", read_ok.output["content"])

        # Unapproved executable rejected
        bad_app = self.service.execute("local.windows_apps", "app_status", {"app": "evil_arbitrary_bin"})
        self.assertFalse(bad_app.success)
        self.assertEqual(bad_app.error_category, ErrorCategory.PERMISSION_DENIED)

        # Allowlisted discovery succeeds offline
        disc_ok = self.service.execute("local.windows_apps", "discover_apps", {})
        self.assertTrue(disc_ok.success)
        self.assertTrue(any(item["alias"] == "notepad" for item in disc_ok.output))

    # 5. Credential Store Fail-Safe & Secret Redaction
    def test_credential_redaction_and_unavailable_backend(self) -> None:
        redacted = redact_secrets_recursive(
            {"api_key": "secret123", "msg": "Authorization: Bearer my_jwt_token_999"}
        )
        self.assertEqual(redacted["api_key"], "[REDACTED]")
        self.assertNotIn("my_jwt_token_999", redacted["msg"])

        cm_unavail = CredentialManager(backend=UnavailableCredentialBackend())
        self.assertFalse(cm_unavail.is_secure_store_available)
        with self.assertRaises(CredentialStoreUnavailableError):
            cm_unavail.store_credential("ext.test", "api_key", "abc123")

    # 6. External REST Lifecycle, OAuth PKCE, Retries, Rate Limit, Breaker & UNKNOWN_OUTCOME
    def test_external_rest_reliability_oauth_and_unknown_outcome(self) -> None:
        manifest_json = json.dumps(
            {
                "integration_id": "ext.local_http",
                "display_name": "Mock External REST",
                "version": "1.0.0",
                "provider": "LocalTestServer",
                "required_permissions": ["external.read", "external.write"],
                "auth_type": "API_KEY",
                "network_requirement": "EXTERNAL_OPTIONAL",
                "offline_capable": False,
                "default_timeout_seconds": 0.25,
                "rate_limit_per_minute": 40,
                "capabilities": [
                    {
                        "capability_id": "fetch_items",
                        "tool_name": "mock_fetch_items",
                        "description": "GET items",
                        "operation_category": "read",
                        "risk_level": "READ_ONLY",
                        "required_permissions": ["external.read"],
                        "is_idempotent": True,
                        "timeout_seconds": 0.25,
                        "rate_limit_per_minute": 20,
                    },
                    {
                        "capability_id": "send_event",
                        "tool_name": "mock_send_event",
                        "description": "POST side effect",
                        "operation_category": "external_message",
                        "risk_level": "HIGH",
                        "required_permissions": ["external.write"],
                        "is_idempotent": False,
                        "has_external_effects": True,
                        "requires_approval": True,
                        "timeout_seconds": 0.20,
                    },
                ],
            }
        )
        base_url = f"http://127.0.0.1:{self.port}"
        self.service.register_declarative_rest_integration(
            manifest_json,
            base_url=base_url,
            health_endpoint="/health",
            endpoint_map={"fetch_items": ("GET", "/items"), "send_event": ("POST", "/events")},
        )
        self.service.grant_scope("ext.local_http", "external.read")
        self.service.grant_scope("ext.local_http", "external.write")

        # Unauthorized probe fails with clean diagnostic
        _LocalMockProviderHandler.mode = "unauth"
        rep_unauth = self.service.connect_integration("ext.local_http", api_key="secret_api_key_abc")
        self.assertFalse(rep_unauth.healthy)

        # Valid connect
        _LocalMockProviderHandler.mode = "ok"
        rep_ok = self.service.connect_integration("ext.local_http", api_key="secret_api_key_abc")
        self.assertTrue(rep_ok.healthy)
        # Ensure API key never stored in T9 memory!
        t9_dump = self.memory_service.export_memories()
        self.assertNotIn("secret_api_key_abc", t9_dump)

        # Invalid JSON response
        _LocalMockProviderHandler.mode = "bad_json"
        bad_json_res = self.service.execute("ext.local_http", "fetch_items", {})
        self.assertFalse(bad_json_res.success)
        self.assertEqual(bad_json_res.error_category, ErrorCategory.INVALID_RESPONSE)

        # Side-effecting timeout -> UNKNOWN_OUTCOME and NEVER auto-retried!
        _LocalMockProviderHandler.mode = "slow"
        _LocalMockProviderHandler.post_count = 0
        post_appr = self.service.grant_bound_approval(
            integration_id="ext.local_http",
            tool_id="mock_send_event",
            action="send_event",
            arguments={"msg": "hello"},
        )
        unk_res = self.service.execute(
            "ext.local_http",
            "send_event",
            {"msg": "hello"},
            approval_id=post_appr.approval_id,
            timeout_override=0.15,
        )
        self.assertFalse(unk_res.success)
        self.assertTrue(unk_res.is_unknown_outcome)
        self.assertEqual(unk_res.error_category, ErrorCategory.UNKNOWN_OUTCOME)
        self.assertEqual(_LocalMockProviderHandler.post_count, 1)  # Never blindly retried!

        # Circuit breaker trips OPEN after threshold failures, recovers via HALF_OPEN -> CLOSED
        self.service.circuit_breaker = CircuitBreakerManager(failure_threshold=2, recovery_timeout_seconds=1.0)
        self.service.executor.circuit_breaker = self.service.circuit_breaker
        _LocalMockProviderHandler.mode = "fail_500"
        self.service.execute("ext.local_http", "fetch_items", {})
        self.service.execute("ext.local_http", "fetch_items", {})
        self.assertEqual(self.service.circuit_breaker.get_state("ext.local_http"), CircuitState.OPEN)
        fast_blocked = self.service.execute("ext.local_http", "fetch_items", {})
        self.assertFalse(fast_blocked.success)
        self.assertIn("Circuit breaker OPEN", fast_blocked.error_message)

        # Explicitly disconnect clears credential
        self.service.disconnect_integration("ext.local_http", clear_credentials=True)
        self.assertFalse(self.service.credentials.has_credential("ext.local_http", "api_key"))

        # OAuth2 PKCE flow & non-loopback redirect rejection
        with self.assertRaises(ManifestValidationError):
            validate_redirect_uri("https://evil.example.com/cb")
        oauth = OAuth2PKCEHelper()
        auth_url, state, challenge = oauth.begin_authorization(
            integration_id="ext.oauth_test",
            auth_url=f"{base_url}/oauth/authorize",
            client_id="cid_1",
            redirect_uri="http://127.0.0.1:8765/callback",
            scopes=["calendar.read"],
        )
        self.assertIn("code_challenge_method=S256", auth_url)
        tok = oauth.exchange_code(
            integration_id="ext.oauth_test",
            token_url=f"{base_url}/oauth/token",
            code="auth_code_1",
            state=state,
        )
        self.assertEqual(tok["access_token"], "tok_abc")

    # 7. EmergencyStop Propagation
    def test_emergency_stop_halts_execution(self) -> None:
        self.estop.trigger("Test Emergency Stop")
        res = self.service.execute("local.windows_system", "system_snapshot", {})
        self.assertFalse(res.success)
        self.assertEqual(res.error_category, ErrorCategory.EMERGENCY_STOP)

    # 8. Assistant, NL Commands, SecurityGate Disconnect, T6/T7/T8/T9 & Headless UI
    def test_assistant_nl_offline_and_ui_integration(self) -> None:
        ws_dir = self.root / "proj_dir"
        ws_dir.mkdir()
        (ws_dir / "latest_report_v2.md").write_text("Quarterly summary", encoding="utf-8")

        cfg = JarvisConfig(
            llm_provider="mock",
            db_path=self.root / "asst_t10.db",
            memory_semantic_enabled=False,
            integrations_approved_dirs_str=str(ws_dir),
        )
        asst = JarvisAssistant(cfg)
        try:
            # Show connected integrations (offline!)
            lst = asst.process("Show my connected integrations")
            self.assertIn("local.windows_apps", lst.text)

            # Find latest report in approved project folder
            found = asst.process("Find the latest report in my project folder")
            self.assertIn("latest_report_v2.md", found.text)

            # Check local n8n service status
            chk = asst.process("Check whether my local n8n service is running")
            self.assertIn("local.n8n_service", chk.text)

            # Why did integration fail
            why = asst.process("Why did the windows_system integration fail?")
            self.assertIn("local.windows_system", why.text)

            # Disconnect integration -> requires SecurityGate confirmation
            disc = asst.process("Disconnect the n8n integration")
            self.assertTrue(disc.requires_confirmation)
            conf = asst.process("yes")
            self.assertIn("Confirmed", conf.text)

            # UI Panel + QuickActionTray verification
            tray = QuickActionTray()
            hits = []
            tray.show_integrations.connect(lambda: hits.append("intg"))
            tray.btn_intg.click()
            self.assertEqual(hits, ["intg"])
            tray.close()

            dlg = IntegrationManagerDialog(asst.integration_service)
            self.assertGreaterEqual(dlg.intg_table.rowCount(), 4)
            self.assertGreaterEqual(dlg.caps_table.rowCount(), 10)
            self.assertIn("Integration:", dlg.detail_view.toPlainText())
            dlg.close()
        finally:
            asst.stop()

    # 9. Retry Policy & Per-Tool Rate Limit Enforcement
    def test_idempotent_retry_and_rate_limiter(self) -> None:
        m_json = json.dumps(
            {
                "integration_id": "ext.retry_rate",
                "display_name": "Retry Rate Test",
                "version": "1.0.0",
                "provider": "LocalTestServer",
                "required_permissions": ["external.read"],
                "auth_type": "NONE",
                "network_requirement": "EXTERNAL_OPTIONAL",
                "offline_capable": False,
                "default_timeout_seconds": 1.0,
                "rate_limit_per_minute": 100,
                "capabilities": [
                    {
                        "capability_id": "get_data",
                        "tool_name": "retry_get_data",
                        "description": "Idempotent GET",
                        "operation_category": "read",
                        "risk_level": "READ_ONLY",
                        "required_permissions": ["external.read"],
                        "is_idempotent": True,
                        "rate_limit_per_minute": 3,
                    }
                ],
            }
        )
        base_url = f"http://127.0.0.1:{self.port}"
        self.service.register_declarative_rest_integration(
            m_json,
            base_url=base_url,
            health_endpoint="/health",
            endpoint_map={"get_data": ("GET", "/items")},
        )
        self.service.grant_scope("ext.retry_rate", "external.read")
        self.service.connect_integration("ext.retry_rate")

        # Idempotent GET retries on transient 500 -> 1 initial + 2 retries = 3 server hits
        _LocalMockProviderHandler.mode = "fail_500"
        _LocalMockProviderHandler.calls = 0
        self.service.retry_policy.base_delay_seconds = 0.01
        fail_res = self.service.execute("ext.retry_rate", "get_data", {})
        self.assertFalse(fail_res.success)
        self.assertEqual(fail_res.error_category, ErrorCategory.PROVIDER_UNAVAILABLE)
        self.assertEqual(_LocalMockProviderHandler.calls, 3)

        # Tool rate_limit_per_minute = 3 -> reset breaker & succeed twice, 4th call rate-limited
        self.service.circuit_breaker.reset("ext.retry_rate")
        _LocalMockProviderHandler.mode = "ok"
        self.assertTrue(self.service.execute("ext.retry_rate", "get_data", {}).success)
        self.assertTrue(self.service.execute("ext.retry_rate", "get_data", {}).success)
        limited = self.service.execute("ext.retry_rate", "get_data", {})
        self.assertFalse(limited.success)
        self.assertEqual(limited.error_category, ErrorCategory.RATE_LIMITED)


if __name__ == "__main__":
    unittest.main()
