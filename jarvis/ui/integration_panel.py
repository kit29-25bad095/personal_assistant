"""PySide6 Integration Ecosystem Manager UI for Phase T10."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class IntegrationManagerDialog(QDialog):
    """Dashboard for managing local and optional external integrations safely without blocking UI."""

    _health_check_completed = Signal(object)

    def __init__(self, integration_service, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.service = integration_service
        self.setWindowTitle("JARVIS // TOOL ECOSYSTEM & INTEGRATIONS")
        self.resize(1020, 680)
        self._health_check_completed.connect(self._on_async_health_result)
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
                padding: 6px;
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
        hdr = QLabel("EXTENSIBLE TOOL ECOSYSTEM & INTEGRATIONS")
        hdr.setStyleSheet("color: #00e5ff; font-weight: bold; font-size: 15px;")
        top.addWidget(hdr)
        top.addStretch()
        self.lbl_cred_status = QLabel(
            f"Credential Store: {self.service.credentials.backend.backend_name}"
        )
        self.lbl_cred_status.setStyleSheet("color: #80deea; font-size: 12px;")
        top.addWidget(self.lbl_cred_status)
        layout.addLayout(top)

        self.tabs = QTabWidget()

        # Tab 1: Integrations Overview & Controls
        tab_overview = QWidget()
        ov_layout = QVBoxLayout(tab_overview)
        splitter = QSplitter(Qt.Vertical)

        self.intg_table = QTableWidget(0, 7)
        self.intg_table.setHorizontalHeaderLabels(
            ["ID", "Display Name", "State", "Health", "Network", "Auth", "Last Success"]
        )
        self.intg_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.intg_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.intg_table.itemSelectionChanged.connect(self._on_integration_selected)
        splitter.addWidget(self.intg_table)

        det_box = QWidget()
        det_layout = QVBoxLayout(det_box)
        self.detail_view = QTextEdit()
        self.detail_view.setReadOnly(True)
        det_layout.addWidget(self.detail_view)

        btn_row = QHBoxLayout()
        for label, handler, obj in (
            ("TEST HEALTH", self._test_health_async, ""),
            ("ENABLE", self._enable_selected, ""),
            ("DISABLE", self._disable_selected, "dangerBtn"),
            ("DISCONNECT", self._disconnect_selected, "dangerBtn"),
            ("GRANT SCOPE", self._grant_scope, ""),
            ("REVOKE SCOPE", self._revoke_scope, "dangerBtn"),
            ("SET API KEY", self._set_api_key, ""),
            ("REFRESH", self._load_data, ""),
        ):
            b = QPushButton(label)
            if obj:
                b.setObjectName(obj)
            b.clicked.connect(handler)
            btn_row.addWidget(b)
        btn_row.addStretch()
        det_layout.addLayout(btn_row)
        splitter.addWidget(det_box)
        splitter.setSizes([280, 250])
        ov_layout.addWidget(splitter)
        self.tabs.addTab(tab_overview, "Integrations")

        # Tab 2: Capabilities & Metrics
        tab_caps = QWidget()
        caps_layout = QVBoxLayout(tab_caps)
        self.caps_table = QTableWidget(0, 7)
        self.caps_table.setHorizontalHeaderLabels(
            ["Tool Name", "Integration", "Category", "Risk", "Calls", "Failures", "Avg ms"]
        )
        self.caps_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        caps_layout.addWidget(self.caps_table)
        self.tabs.addTab(tab_caps, "Capabilities & Metrics")

        # Tab 3: Audit History
        tab_audit = QWidget()
        audit_layout = QVBoxLayout(tab_audit)
        self.audit_table = QTableWidget(0, 6)
        self.audit_table.setHorizontalHeaderLabels(
            ["Integration", "Tool", "Operation", "Auth", "Status", "Error Category"]
        )
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        audit_layout.addWidget(self.audit_table)
        self.tabs.addTab(tab_audit, "Audit History")

        layout.addWidget(self.tabs)

    def _load_data(self) -> None:
        items = self.service.list_integrations()
        self.intg_table.setRowCount(len(items))
        for row, (manifest, status) in enumerate(items):
            self.intg_table.setItem(row, 0, QTableWidgetItem(manifest.integration_id))
            self.intg_table.setItem(row, 1, QTableWidgetItem(manifest.display_name))
            self.intg_table.setItem(row, 2, QTableWidgetItem(status.state.value))
            self.intg_table.setItem(row, 3, QTableWidgetItem(status.health_status))
            self.intg_table.setItem(row, 4, QTableWidgetItem(manifest.network_requirement.value))
            self.intg_table.setItem(row, 5, QTableWidgetItem(manifest.auth_type.value))
            self.intg_table.setItem(row, 6, QTableWidgetItem((status.last_success_at or "Never")[:19]))

        if items:
            self.intg_table.selectRow(0)

        # Capabilities & metrics
        metrics_map = {m.tool_name: m for m in self.service.get_metrics()}
        cap_rows = []
        for manifest, _st in items:
            for cap in manifest.capabilities:
                cap_rows.append((manifest.integration_id, cap, metrics_map.get(cap.tool_name)))
        self.caps_table.setRowCount(len(cap_rows))
        for row, (iid, cap, met) in enumerate(cap_rows):
            self.caps_table.setItem(row, 0, QTableWidgetItem(cap.tool_name))
            self.caps_table.setItem(row, 1, QTableWidgetItem(iid))
            self.caps_table.setItem(row, 2, QTableWidgetItem(cap.operation_category))
            self.caps_table.setItem(row, 3, QTableWidgetItem(cap.risk_level.value))
            self.caps_table.setItem(row, 4, QTableWidgetItem(str(met.total_calls if met else 0)))
            self.caps_table.setItem(row, 5, QTableWidgetItem(str(met.failure_count if met else 0)))
            self.caps_table.setItem(row, 6, QTableWidgetItem(str(met.avg_duration_ms if met else 0.0)))

        # Audit history
        audits = self.service.get_audit_events(limit=100)
        self.audit_table.setRowCount(len(audits))
        for row, ev in enumerate(audits):
            self.audit_table.setItem(row, 0, QTableWidgetItem(ev["integration_id"]))
            self.audit_table.setItem(row, 1, QTableWidgetItem(ev["tool_id"]))
            self.audit_table.setItem(row, 2, QTableWidgetItem(ev["operation_category"]))
            self.audit_table.setItem(row, 3, QTableWidgetItem(ev["authorization_result"]))
            self.audit_table.setItem(row, 4, QTableWidgetItem(ev["execution_status"]))
            self.audit_table.setItem(row, 5, QTableWidgetItem(ev["error_category"]))

    def _selected_id(self) -> Optional[str]:
        row = self.intg_table.currentRow()
        if row < 0:
            return None
        item = self.intg_table.item(row, 0)
        return item.text().strip() if item else None

    def _on_integration_selected(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        manifest = self.service.registry.get_manifest(iid)
        snap = self.service.get_diagnostics_snapshot(iid)
        has_api = self.service.credentials.has_credential(iid, "api_key")
        has_oauth = self.service.credentials.has_credential(iid, "oauth_bundle")
        cred_state = "Configured (Masked)" if (has_api or has_oauth) else "None Stored"
        text = (
            f"Integration: {manifest.display_name} ({iid}) v{manifest.version}\n"
            f"Provider: {manifest.provider} | Offline Capable: {manifest.offline_capable}\n"
            f"State: {snap['state']} | Health: {snap['health_status']} | Circuit Breaker: {snap['circuit_state']}\n"
            f"Rate Usage (60s): {snap['rate_usage']} | Credentials: {cred_state}\n"
            f"Required Permissions: {', '.join(manifest.required_permissions) or 'None'}\n"
            f"Granted Scopes: {', '.join(snap['granted_scopes']) or 'None'}\n"
            f"Last Error ({snap['last_error_category']}): {snap['last_error'] or 'None'}\n"
            f"Metrics: {', '.join(snap['metrics']) or 'No executions yet'}"
        )
        self.detail_view.setPlainText(text)

    def _test_health_async(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        self.detail_view.append("\nRunning asynchronous health probe...")
        self.service.run_health_check_async(iid, callback=lambda rep: self._health_check_completed.emit(rep))

    def _on_async_health_result(self, report) -> None:
        self._load_data()
        QMessageBox.information(
            self,
            "Health Check Result",
            f"Integration: {report.integration_id}\nHealthy: {report.healthy}\nState: {report.state.value}\n{report.message}",
        )

    def _enable_selected(self) -> None:
        iid = self._selected_id()
        if iid:
            self.service.enable_integration(iid)
            self._load_data()

    def _disable_selected(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        if QMessageBox.question(
            self, "Confirm Disable", f"Disable integration '{iid}' and hide its tools?", QMessageBox.Yes | QMessageBox.No
        ) == QMessageBox.Yes:
            self.service.disable_integration(iid)
            self._load_data()

    def _disconnect_selected(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        if QMessageBox.question(
            self,
            "Confirm Disconnect",
            f"Disconnect '{iid}' and clear stored credentials?",
            QMessageBox.Yes | QMessageBox.No,
        ) == QMessageBox.Yes:
            self.service.disconnect_integration(iid, clear_credentials=True)
            self._load_data()

    def _grant_scope(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        manifest = self.service.registry.get_manifest(iid)
        scope, ok = QInputDialog.getItem(
            self, "Grant Least-Privilege Scope", "Scope:", manifest.required_permissions, 0, False
        )
        if ok and scope:
            if QMessageBox.question(
                self, "Confirm Permission Grant", f"Grant scope '{scope}' to '{iid}'?", QMessageBox.Yes | QMessageBox.No
            ) == QMessageBox.Yes:
                self.service.grant_scope(iid, scope)
                self._load_data()

    def _revoke_scope(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        granted = self.service.permissions.get_granted_scopes(iid)
        if not granted:
            QMessageBox.information(self, "No Scopes", "No scopes are currently granted.")
            return
        scope, ok = QInputDialog.getItem(self, "Revoke Scope", "Granted Scope:", granted, 0, False)
        if ok and scope:
            self.service.revoke_scope(iid, scope)
            self._load_data()

    def _set_api_key(self) -> None:
        iid = self._selected_id()
        if not iid:
            return
        val, ok = QInputDialog.getText(self, "Store API Key Securely", "Enter API Key (stored in OS Credential Manager):")
        if ok and val.strip():
            try:
                self.service.credentials.store_credential(iid, "api_key", val.strip())
                self._load_data()
            except Exception as exc:
                QMessageBox.warning(self, "Credential Storage Failed", str(exc))
