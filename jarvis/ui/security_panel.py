"""PySide6 Centralized Security Center UI for Phase T11."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class SecurityCenterDialog(QDialog):
    """Unified Security Center for viewing session state, permissions, bound approvals, and chained audits."""

    def __init__(
        self,
        authorization_service: Any,
        *,
        execution_manager: Optional[Any] = None,
        integration_service: Optional[Any] = None,
        diagnostics_provider: Optional[Callable[[], Dict[str, Any]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.auth = authorization_service
        self.execution_manager = execution_manager
        self.integration_service = integration_service
        self.diagnostics_provider = diagnostics_provider
        self.setWindowTitle("JARVIS // UNIFIED SECURITY CENTER")
        self.resize(1040, 680)
        self._apply_theme()
        self._build_ui()
        self._load_data()

    def _apply_theme(self) -> None:
        self.setStyleSheet(
            """
            QDialog {
                background-color: #08101a;
                color: #e0f7fa;
                font-family: 'Segoe UI', Arial;
            }
            QTabWidget::pane {
                border: 1px solid #142c44;
                background-color: #0c1624;
            }
            QTabBar::tab {
                background-color: #09131f;
                color: #78909c;
                padding: 8px 14px;
                border: 1px solid #142c44;
                border-bottom: none;
                margin-right: 2px;
            }
            QTabBar::tab:selected {
                background-color: #0c1624;
                color: #00e5ff;
                font-weight: bold;
            }
            QTableWidget {
                background-color: #0a1420;
                color: #e0f7fa;
                gridline-color: #142c44;
                border: none;
                font-size: 12px;
            }
            QHeaderView::section {
                background-color: #0f1f33;
                color: #00e5ff;
                padding: 6px;
                border: 1px solid #142c44;
                font-weight: bold;
            }
            QTextEdit {
                background-color: #0d1a29;
                border: 1px solid #1a4369;
                border-radius: 4px;
                color: #e0f7fa;
                padding: 8px;
            }
            QPushButton {
                background-color: #0e2233;
                border: 1px solid #00e5ff;
                border-radius: 4px;
                color: #00e5ff;
                padding: 6px 12px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #143754; }
            QPushButton#dangerBtn { border-color: #ff5252; color: #ff5252; }
            QPushButton#dangerBtn:hover { background-color: #3e1616; }
            """
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        top = QHBoxLayout()
        title = QLabel("UNIFIED SECURITY & AUTHORIZATION CENTER")
        title.setStyleSheet("color: #00e5ff; font-weight: bold; font-size: 15px;")
        top.addWidget(title)
        top.addStretch()
        self.lbl_status_badge = QLabel("POLICY: ACTIVE")
        self.lbl_status_badge.setStyleSheet("color: #00e676; font-weight: bold; font-size: 12px;")
        top.addWidget(self.lbl_status_badge)
        layout.addLayout(top)

        self.tabs = QTabWidget()

        # Tab 1: Overview & Diagnostics
        tab_ov = QWidget()
        ov_layout = QVBoxLayout(tab_ov)
        self.overview_text = QTextEdit()
        self.overview_text.setReadOnly(True)
        ov_layout.addWidget(self.overview_text)

        ctrl_row = QHBoxLayout()
        for label, slot, obj in (
            ("VERIFY AUDIT CHAIN", self._verify_chain, ""),
            ("STEP-UP REAUTH", self._reauthenticate_session, ""),
            ("EXPORT AUDITS", self._export_audits, ""),
            ("TERMINATE SESSION", self._terminate_session, "dangerBtn"),
            ("REFRESH", self._load_data, ""),
        ):
            btn = QPushButton(label)
            if obj:
                btn.setObjectName(obj)
            btn.clicked.connect(slot)
            ctrl_row.addWidget(btn)
        ctrl_row.addStretch()
        ov_layout.addLayout(ctrl_row)
        self.tabs.addTab(tab_ov, "Security Overview")

        # Tab 2: Permissions & Pending Approvals
        tab_perms = QWidget()
        perms_layout = QVBoxLayout(tab_perms)
        p_top = QHBoxLayout()
        p_top.addWidget(QLabel("Active Permission Grants (Session / Temporary / Background):"))
        p_top.addStretch()
        btn_grant = QPushButton("+ GRANT TEMP PERMISSION")
        btn_grant.clicked.connect(self._grant_temp_permission)
        btn_rev = QPushButton("REVOKE GRANT")
        btn_rev.setObjectName("dangerBtn")
        btn_rev.clicked.connect(self._revoke_selected_grant)
        p_top.addWidget(btn_grant)
        p_top.addWidget(btn_rev)
        perms_layout.addLayout(p_top)

        self.grants_table = QTableWidget(0, 5)
        self.grants_table.setHorizontalHeaderLabels(
            ["Grant ID", "Session", "Scope", "Resource", "Background Allowed"]
        )
        self.grants_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.grants_table.setSelectionBehavior(QTableWidget.SelectRows)
        perms_layout.addWidget(self.grants_table)

        a_top = QHBoxLayout()
        a_top.addWidget(QLabel("Pending Single-Use Bound Approvals:"))
        a_top.addStretch()
        btn_rev_tok = QPushButton("REVOKE TOKEN")
        btn_rev_tok.setObjectName("dangerBtn")
        btn_rev_tok.clicked.connect(self._revoke_selected_token)
        a_top.addWidget(btn_rev_tok)
        perms_layout.addLayout(a_top)

        self.approvals_table = QTableWidget(0, 5)
        self.approvals_table.setHorizontalHeaderLabels(
            ["Token ID", "Tool", "Action", "Risk", "Resource"]
        )
        self.approvals_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.approvals_table.setSelectionBehavior(QTableWidget.SelectRows)
        perms_layout.addWidget(self.approvals_table)
        self.tabs.addTab(tab_perms, "Permissions & Approvals")

        # Tab 3: Hash-Chained Audit Log & Denials
        tab_audit = QWidget()
        au_layout = QVBoxLayout(tab_audit)
        au_top = QHBoxLayout()
        au_top.addWidget(QLabel("Tamper-Evident Security Event Chain:"))
        au_top.addStretch()
        self.chk_denials_only = QCheckBox("Show Denials / Blocked Only")
        self.chk_denials_only.stateChanged.connect(self._load_audits)
        au_top.addWidget(self.chk_denials_only)
        au_layout.addLayout(au_top)

        self.audit_table = QTableWidget(0, 7)
        self.audit_table.setHorizontalHeaderLabels(
            ["Seq", "Decision", "Risk", "Subject", "Tool / Action", "Reason / Details", "Entry Hash"]
        )
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        au_layout.addWidget(self.audit_table)
        self.tabs.addTab(tab_audit, "Security Events & Denials")

        # Tab 4: Unified System Diagnostics (Phase T12 — added when diagnostics_provider is supplied)
        if self.diagnostics_provider is not None:
            tab_diag = QWidget()
            diag_layout = QVBoxLayout(tab_diag)
            self.diag_text = QTextEdit()
            self.diag_text.setReadOnly(True)
            diag_layout.addWidget(self.diag_text)
            diag_btn_row = QHBoxLayout()
            btn_refresh_diag = QPushButton("REFRESH DIAGNOSTICS")
            btn_refresh_diag.clicked.connect(self._load_data)
            diag_btn_row.addWidget(btn_refresh_diag)
            diag_btn_row.addStretch()
            diag_layout.addLayout(diag_btn_row)
            self.tabs.addTab(tab_diag, "System Diagnostics")

        layout.addWidget(self.tabs)

    def _load_data(self) -> None:
        ov = self.auth.get_security_overview("default")
        if ov["emergency_stopped"]:
            self.lbl_status_badge.setText("EMERGENCY STOP ACTIVE")
            self.lbl_status_badge.setStyleSheet("color: #ff5252; font-weight: bold;")
        else:
            self.lbl_status_badge.setText("POLICY ENGINE: ENFORCING")
            self.lbl_status_badge.setStyleSheet("color: #00e676; font-weight: bold;")

        active_tasks = 0
        if self.execution_manager and hasattr(self.execution_manager, "_active_threads"):
            active_tasks = len(self.execution_manager._active_threads)

        intg_summary = "N/A"
        if self.integration_service is not None:
            items = self.integration_service.list_integrations()
            intg_summary = f"{len(items)} registered"

        self.overview_text.setPlainText(
            f"Policy Engine Active: {ov['policy_engine_enabled']}\n"
            f"EmergencyStop Triggered: {ov['emergency_stopped']}\n"
            f"Active Session: {ov['session_id']} (Active={ov['session_active']}, Step-Up Reauth={ov['reauthenticated']})\n"
            f"Active Permission Grants: {ov['active_grants_count']}\n"
            f"Pending Bound Approvals: {ov['pending_approvals_count']}\n"
            f"Recent Denials/Blocks: {ov['recent_denials_count']}\n"
            f"Active Background Execution Threads: {active_tasks}\n"
            f"Connected Integrations: {intg_summary}\n"
            f"Audit Hash Chain Intact: {ov['audit_chain_intact']} — {ov['audit_chain_status']}\n"
        )

        # Grants table
        grants = self.auth.permissions.list_grants()
        self.grants_table.setRowCount(len(grants))
        for row, g in enumerate(grants):
            self.grants_table.setItem(row, 0, QTableWidgetItem(g.grant_id))
            self.grants_table.setItem(row, 1, QTableWidgetItem(g.session_id))
            self.grants_table.setItem(row, 2, QTableWidgetItem(g.scope))
            self.grants_table.setItem(row, 3, QTableWidgetItem(g.resource_pattern))
            self.grants_table.setItem(row, 4, QTableWidgetItem("YES" if g.allow_background else "NO"))

        # Pending approvals
        pending = self.auth.approvals.list_pending()
        self.approvals_table.setRowCount(len(pending))
        for row, tok in enumerate(pending):
            self.approvals_table.setItem(row, 0, QTableWidgetItem(tok.token_id))
            self.approvals_table.setItem(row, 1, QTableWidgetItem(tok.tool_id))
            self.approvals_table.setItem(row, 2, QTableWidgetItem(tok.action))
            self.approvals_table.setItem(row, 3, QTableWidgetItem(tok.risk_level.value))
            self.approvals_table.setItem(row, 4, QTableWidgetItem(tok.resource or "*"))

        self._load_audits()
        self._load_diagnostics()

    def _load_diagnostics(self) -> None:
        if not hasattr(self, "diag_text"):
            return
        if self.diagnostics_provider is None:
            self.diag_text.setPlainText(
                "Unified System Diagnostics provider not attached for this dialog session."
            )
            return
        try:
            snap = self.diagnostics_provider()
        except Exception as exc:
            self.diag_text.setPlainText(f"Diagnostics query error: {exc}")
            return

        subs = snap.get("subsystems", {})
        lines = [
            f"Lifecycle State: {snap.get('lifecycle_state', 'UNKNOWN')} (Uptime: {snap.get('uptime_seconds', 0)}s)",
            f"Offline Mode: {snap.get('offline_mode', True)} | Degraded Reasons: {', '.join(snap.get('degraded_reasons', [])) or 'None'}",
            f"Correlation ID: {snap.get('correlation_id', 'none')}",
            "",
            "--- Subsystem Health Matrix ---",
        ]
        for key, val in subs.items():
            lines.append(f"[{key.upper()}]: {val}")
        errs = snap.get("recent_errors", [])
        lines.append("")
        lines.append(f"Recent Normalized Errors ({len(errs)}):")
        for err in errs[-10:]:
            lines.append(
                f"  - [{err.get('timestamp')}] {err.get('subsystem')} ({err.get('code')}): {err.get('message')}"
            )
        self.diag_text.setPlainText("\n".join(lines))

    def _load_audits(self) -> None:
        audits = self.auth.repository.list_audits(limit=120)
        if self.chk_denials_only.isChecked():
            audits = [
                a for a in audits if a["policy_decision"] in ("DENY", "EMERGENCY_STOP", "REQUIRE_APPROVAL", "REQUIRE_REAUTHENTICATION")
            ]
        self.audit_table.setRowCount(len(audits))
        for row, ev in enumerate(audits):
            self.audit_table.setItem(row, 0, QTableWidgetItem(str(ev["seq"])))
            self.audit_table.setItem(row, 1, QTableWidgetItem(ev["policy_decision"]))
            self.audit_table.setItem(row, 2, QTableWidgetItem(ev["risk_level"]))
            self.audit_table.setItem(row, 3, QTableWidgetItem(ev["subject"]))
            self.audit_table.setItem(row, 4, QTableWidgetItem(f"{ev['tool']}/{ev['action']}"))
            self.audit_table.setItem(row, 5, QTableWidgetItem(ev["failure_reason"] or ev["execution_result"]))
            self.audit_table.setItem(row, 6, QTableWidgetItem(ev["entry_hash"][:16] + "..."))

    def _verify_chain(self) -> None:
        ok, msg = self.auth.repository.verify_audit_chain()
        if ok:
            QMessageBox.information(self, "Audit Chain Verified", msg)
        else:
            QMessageBox.critical(self, "Audit Tampering Detected", msg)
        self._load_data()

    def _reauthenticate_session(self) -> None:
        self.auth.sessions.mark_reauthenticated("default", via_voice_only=False)
        QMessageBox.information(self, "Step-Up Granted", "Desktop session reauthenticated for 120 seconds.")
        self._load_data()

    def _terminate_session(self) -> None:
        if QMessageBox.question(
            self,
            "Terminate Session",
            "Terminate active session permissions and revoke all pending approval tokens?",
            QMessageBox.Yes | QMessageBox.No,
        ) == QMessageBox.Yes:
            self.auth.revoke_session("default", reason="User terminated via Security Center")
            self.auth.sessions.create_session("default", "local_user")
            self._load_data()

    def _grant_temp_permission(self) -> None:
        scope, ok = QInputDialog.getText(self, "Grant Temporary Scope", "Enter permission scope (e.g. files.read):")
        if ok and scope.strip():
            self.auth.permissions.grant_permission(
                session_id="default",
                scope=scope.strip(),
                allow_background=False,
                ttl_seconds=300.0,
            )
            self._load_data()

    def _revoke_selected_grant(self) -> None:
        row = self.grants_table.currentRow()
        if row < 0:
            return
        gid = self.grants_table.item(row, 0).text().strip()
        self.auth.permissions.revoke_grant(gid, reason="Revoked in Security Center")
        self._load_data()

    def _revoke_selected_token(self) -> None:
        row = self.approvals_table.currentRow()
        if row < 0:
            return
        tid = self.approvals_table.item(row, 0).text().strip()
        self.auth.approvals.revoke_token(tid, reason="Revoked in Security Center")
        self._load_data()

    def _export_audits(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "Export Security Audits", "jarvis_security_audits.json", "JSON (*.json)")
        if not path:
            return
        payload = self.auth.repository.export_redacted_json(limit=200)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(payload)
        QMessageBox.information(self, "Export Complete", f"Redacted security audits saved to {path}.")
