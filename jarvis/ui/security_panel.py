"""PySide6 Centralized Security Center UI for Phase T11."""

from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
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
        device_registry: Optional[Any] = None,
        pairing_service: Optional[Any] = None,
        sync_policy_engine: Optional[Any] = None,
        sync_repository: Optional[Any] = None,
        distributed_scheduler_engine: Optional[Any] = None,
        distributed_schedule_repository: Optional[Any] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.auth = authorization_service
        self.execution_manager = execution_manager
        self.integration_service = integration_service
        self.diagnostics_provider = diagnostics_provider
        self.device_registry = device_registry
        self.pairing_service = pairing_service
        self.sync_policy_engine = sync_policy_engine
        self.sync_repository = sync_repository
        self.distributed_scheduler_engine = distributed_scheduler_engine
        self.distributed_schedule_repository = distributed_schedule_repository or (
            distributed_scheduler_engine.repository if distributed_scheduler_engine is not None else None
        )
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

        # Tab 5: Distributed Device Pairing & Trust (Phase T15 Gate 4)
        if self.device_registry is not None or self.pairing_service is not None:
            tab_pair = QWidget()
            pair_layout = QVBoxLayout(tab_pair)
            pair_top = QHBoxLayout()
            pair_top.addWidget(QLabel("Pending Device Pairing Requests (Awaiting Explicit Hub Approval):"))
            pair_top.addStretch()
            btn_pair_appr = QPushButton("APPROVE DEVICE")
            btn_pair_appr.clicked.connect(self._approve_selected_pairing)
            btn_pair_rej = QPushButton("REJECT")
            btn_pair_rej.setObjectName("dangerBtn")
            btn_pair_rej.clicked.connect(self._reject_selected_pairing)
            btn_pair_can = QPushButton("CANCEL")
            btn_pair_can.clicked.connect(self._cancel_selected_pairing)
            pair_top.addWidget(btn_pair_appr)
            pair_top.addWidget(btn_pair_rej)
            pair_top.addWidget(btn_pair_can)
            pair_layout.addLayout(pair_top)

            self.pairing_table = QTableWidget(0, 8)
            self.pairing_table.setHorizontalHeaderLabels(
                ["Session ID", "Device Name", "Candidate ID", "Fingerprint", "SAS Code", "Role & Caps", "Expires", "State"]
            )
            self.pairing_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            self.pairing_table.setSelectionBehavior(QTableWidget.SelectRows)
            pair_layout.addWidget(self.pairing_table)

            dev_top = QHBoxLayout()
            dev_top.addWidget(QLabel("Registered Distributed Nodes:"))
            dev_top.addStretch()
            btn_dev_rev = QPushButton("REVOKE NODE")
            btn_dev_rev.setObjectName("dangerBtn")
            btn_dev_rev.clicked.connect(self._revoke_selected_node)
            dev_top.addWidget(btn_dev_rev)
            pair_layout.addLayout(dev_top)

            self.nodes_table = QTableWidget(0, 5)
            self.nodes_table.setHorizontalHeaderLabels(
                ["Node ID", "Name", "Role", "Trust State", "Connection"]
            )
            self.nodes_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            self.nodes_table.setSelectionBehavior(QTableWidget.SelectRows)
            pair_layout.addWidget(self.nodes_table)
            self.tabs.addTab(tab_pair, "Device Pairing & Trust")

        if self.sync_policy_engine is not None or self.sync_repository is not None:
            tab_sync = QWidget()
            sync_layout = QVBoxLayout(tab_sync)
            sync_top = QHBoxLayout()
            sync_top.addWidget(QLabel("Selective Sync Controls (Default-Deny; opt-in per device & category):"))
            sync_top.addStretch()
            btn_sync_rev = QPushButton("REVOKE DEVICE SYNC")
            btn_sync_rev.setObjectName("dangerBtn")
            btn_sync_rev.clicked.connect(self._revoke_selected_sync)
            sync_top.addWidget(btn_sync_rev)
            sync_layout.addLayout(sync_top)

            self.sync_policy_table = QTableWidget(0, 5)
            self.sync_policy_table.setHorizontalHeaderLabels(
                ["Device ID", "Name", "Sync Enabled", "Permitted Categories", "Policy Ver / Revoked"]
            )
            self.sync_policy_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            self.sync_policy_table.setSelectionBehavior(QTableWidget.SelectRows)
            sync_layout.addWidget(self.sync_policy_table)

            sync_layout.addWidget(QLabel("Pending Synchronization Conflicts:"))
            self.sync_conflicts_table = QTableWidget(0, 4)
            self.sync_conflicts_table.setHorizontalHeaderLabels(
                ["Conflict ID", "Record ID", "Category", "Conflict Reason"]
            )
            self.sync_conflicts_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            sync_layout.addWidget(self.sync_conflicts_table)
            self.tabs.addTab(tab_sync, "Selective Sync")

        if self.distributed_scheduler_engine is not None or self.distributed_schedule_repository is not None:
            tab_dsched = QWidget()
            ds_layout = QVBoxLayout(tab_dsched)
            ds_form = QHBoxLayout()
            self.txt_sched_name = QLineEdit()
            self.txt_sched_name.setPlaceholderText("Schedule Name")
            self.cbo_sched_worker = QComboBox()
            self.cbo_sched_worker.currentIndexChanged.connect(self._on_sched_worker_changed)
            self.cbo_sched_cap = QComboBox()
            self.cbo_sched_cap.currentIndexChanged.connect(self._update_sched_approval_hint)
            self.cbo_sched_type = QComboBox()
            self.cbo_sched_type.addItems(["ONE_TIME", "RECURRING"])
            self.txt_sched_time = QLineEdit()
            self.txt_sched_time.setPlaceholderText("ISO Datetime (YYYY-MM-DD HH:MM) or HH:MM")
            self.txt_sched_tz = QLineEdit("UTC")
            self.cbo_sched_misfire = QComboBox()
            self.cbo_sched_misfire.addItems(["SKIP", "RUN_ONCE", "EXPIRE"])
            for w in (
                self.txt_sched_name,
                self.cbo_sched_worker,
                self.cbo_sched_cap,
                self.cbo_sched_type,
                self.txt_sched_time,
                self.txt_sched_tz,
                self.cbo_sched_misfire,
            ):
                ds_form.addWidget(w)
            ds_layout.addLayout(ds_form)

            ds_actions = QHBoxLayout()
            self.lbl_sched_approval = QLabel("Approval Policy: Select trusted worker & capability")
            ds_actions.addWidget(self.lbl_sched_approval)
            ds_actions.addStretch()
            btn_ds_create = QPushButton("CREATE SCHEDULE")
            btn_ds_create.clicked.connect(self._create_distributed_schedule)
            btn_ds_pause = QPushButton("PAUSE")
            btn_ds_pause.clicked.connect(self._pause_selected_distributed_schedule)
            btn_ds_resume = QPushButton("RESUME")
            btn_ds_resume.clicked.connect(self._resume_selected_distributed_schedule)
            btn_ds_cancel = QPushButton("CANCEL")
            btn_ds_cancel.setObjectName("dangerBtn")
            btn_ds_cancel.clicked.connect(self._cancel_selected_distributed_schedule)
            for b in (btn_ds_create, btn_ds_pause, btn_ds_resume, btn_ds_cancel):
                ds_actions.addWidget(b)
            ds_layout.addLayout(ds_actions)

            self.dist_sched_table = QTableWidget(0, 7)
            self.dist_sched_table.setHorizontalHeaderLabels(
                ["Schedule ID", "Name", "Worker ID", "Capability", "Status", "Next Run (UTC / TZ)", "Approval"]
            )
            self.dist_sched_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            self.dist_sched_table.setSelectionBehavior(QTableWidget.SelectRows)
            self.dist_sched_table.itemSelectionChanged.connect(self._load_selected_schedule_history)
            ds_layout.addWidget(self.dist_sched_table)

            ds_layout.addWidget(QLabel("Distributed Execution & Audit History:"))
            self.dist_history_table = QTableWidget(0, 5)
            self.dist_history_table.setHorizontalHeaderLabels(
                ["Timestamp", "Event / Occurrence", "Outcome", "Actor", "Details"]
            )
            self.dist_history_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
            ds_layout.addWidget(self.dist_history_table)
            self.tabs.addTab(tab_dsched, "Distributed Scheduling")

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
        self._load_pairing_and_devices()
        self._load_sync_controls()
        self._load_distributed_schedules()

    def _load_pairing_and_devices(self) -> None:
        if hasattr(self, "pairing_table") and self.pairing_service is not None:
            pending = self.pairing_service.list_awaiting_approval()
            self.pairing_table.setRowCount(len(pending))
            for row, s in enumerate(pending):
                info = s.to_inspection_dict()
                caps_txt = f"{info['requested_role']}: {', '.join(info['requested_capabilities']) or 'none'}"
                self.pairing_table.setItem(row, 0, QTableWidgetItem(info["session_id"]))
                self.pairing_table.setItem(row, 1, QTableWidgetItem(info["candidate_display_name"]))
                self.pairing_table.setItem(row, 2, QTableWidgetItem(info["candidate_node_id"]))
                self.pairing_table.setItem(row, 3, QTableWidgetItem(info["candidate_pubkey_fingerprint"][:16] + "..."))
                self.pairing_table.setItem(row, 4, QTableWidgetItem(info["sas_verification_code"]))
                self.pairing_table.setItem(row, 5, QTableWidgetItem(caps_txt))
                self.pairing_table.setItem(row, 6, QTableWidgetItem(info["expires_at"]))
                self.pairing_table.setItem(row, 7, QTableWidgetItem(info["state"]))
        if hasattr(self, "nodes_table") and self.device_registry is not None:
            nodes = self.device_registry.list_devices(include_revoked=True)
            self.nodes_table.setRowCount(len(nodes))
            for row, d in enumerate(nodes):
                self.nodes_table.setItem(row, 0, QTableWidgetItem(d.node_id))
                self.nodes_table.setItem(row, 1, QTableWidgetItem(d.metadata.display_name))
                self.nodes_table.setItem(row, 2, QTableWidgetItem(d.role.value))
                self.nodes_table.setItem(row, 3, QTableWidgetItem(d.trust_state.value))
                self.nodes_table.setItem(row, 4, QTableWidgetItem(d.connection_state.value))

    def _approve_selected_pairing(self) -> None:
        if not hasattr(self, "pairing_table") or self.pairing_service is None:
            return
        row = self.pairing_table.currentRow()
        if row < 0:
            return
        sid = self.pairing_table.item(row, 0).text().strip()
        dev_name = self.pairing_table.item(row, 1).text().strip()
        cand_id = self.pairing_table.item(row, 2).text().strip()
        fp = self.pairing_table.item(row, 3).text().strip()
        sas = self.pairing_table.item(row, 4).text().strip()
        caps = self.pairing_table.item(row, 5).text().strip()
        confirm_msg = (
            f"Approve pairing for device '{dev_name}'?\n\n"
            f"Node ID: {cand_id}\nFingerprint: {fp}\nSAS Code: {sas}\n"
            f"Role & Capabilities: {caps}\n\n"
            "Verify SAS matches the candidate device before granting TRUSTED certificate."
        )
        if QMessageBox.question(self, "Approve Device Pairing", confirm_msg, QMessageBox.Yes | QMessageBox.No) != QMessageBox.Yes:
            return
        try:
            self.pairing_service.approve_pairing(sid, actor="hub_user", workflow_confirmed=True)
            QMessageBox.information(self, "Device Approved", f"Device '{dev_name}' is now TRUSTED.")
        except Exception as exc:
            QMessageBox.critical(self, "Pairing Approval Blocked", str(exc))
        self._load_data()

    def _reject_selected_pairing(self) -> None:
        if not hasattr(self, "pairing_table") or self.pairing_service is None:
            return
        row = self.pairing_table.currentRow()
        if row < 0:
            return
        sid = self.pairing_table.item(row, 0).text().strip()
        try:
            self.pairing_service.reject_pairing(sid, actor="hub_user", reason="Rejected in Security Center UI")
        except Exception as exc:
            QMessageBox.critical(self, "Pairing Reject Error", str(exc))
        self._load_data()

    def _cancel_selected_pairing(self) -> None:
        if not hasattr(self, "pairing_table") or self.pairing_service is None:
            return
        row = self.pairing_table.currentRow()
        if row < 0:
            return
        sid = self.pairing_table.item(row, 0).text().strip()
        try:
            self.pairing_service.cancel_pairing(sid, actor="hub_user", reason="Cancelled in Security Center UI")
        except Exception as exc:
            QMessageBox.critical(self, "Pairing Cancel Error", str(exc))
        self._load_data()

    def _revoke_selected_node(self) -> None:
        if not hasattr(self, "nodes_table") or self.device_registry is None:
            return
        row = self.nodes_table.currentRow()
        if row < 0:
            return
        nid = self.nodes_table.item(row, 0).text().strip()
        try:
            self.device_registry.revoke_device(nid, actor="hub_user", reason="Revoked via Security Center")
            if self.pairing_service is not None:
                self.pairing_service.invalidate_for_revoked_node(nid)
        except Exception as exc:
            QMessageBox.critical(self, "Revoke Error", str(exc))
        self._load_data()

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

    def _load_sync_controls(self) -> None:
        if hasattr(self, "sync_policy_table") and self.device_registry is not None and self.sync_policy_engine is not None:
            nodes = self.device_registry.list_devices(include_revoked=False)
            self.sync_policy_table.setRowCount(len(nodes))
            for row, d in enumerate(nodes):
                pol = self.sync_policy_engine.get_policy(d.node_id)
                cats = ", ".join(c.value for c in pol.allowed_categories) or "NONE (DENY)"
                self.sync_policy_table.setItem(row, 0, QTableWidgetItem(d.node_id))
                self.sync_policy_table.setItem(row, 1, QTableWidgetItem(d.metadata.display_name))
                self.sync_policy_table.setItem(row, 2, QTableWidgetItem("ENABLED" if pol.enabled else "DISABLED"))
                self.sync_policy_table.setItem(row, 3, QTableWidgetItem(cats))
                self.sync_policy_table.setItem(row, 4, QTableWidgetItem(f"v{pol.policy_version} / {'YES' if pol.revoked else 'NO'}"))

        if hasattr(self, "sync_conflicts_table") and self.sync_repository is not None:
            from jarvis.distributed.sync.sync_models import SyncConflictStatus

            confs = self.sync_repository.list_conflicts(status=SyncConflictStatus.PENDING_USER_REVIEW, limit=50)
            self.sync_conflicts_table.setRowCount(len(confs))
            for row, c in enumerate(confs):
                self.sync_conflicts_table.setItem(row, 0, QTableWidgetItem(c.conflict_id))
                self.sync_conflicts_table.setItem(row, 1, QTableWidgetItem(c.record_id))
                self.sync_conflicts_table.setItem(row, 2, QTableWidgetItem(c.category.value))
                self.sync_conflicts_table.setItem(row, 3, QTableWidgetItem(c.conflict_reason[:120]))

    def _revoke_selected_sync(self) -> None:
        if not hasattr(self, "sync_policy_table") or self.sync_policy_engine is None:
            return
        row = self.sync_policy_table.currentRow()
        if row < 0:
            return
        did = self.sync_policy_table.item(row, 0).text().strip()
        self.sync_policy_engine.revoke_device_sync(
            device_id=did,
            actor="hub_user",
            reason="Revoked in Unified Security Center",
        )
        self._load_data()

    def _load_distributed_schedules(self) -> None:
        if not hasattr(self, "dist_sched_table") or self.distributed_schedule_repository is None:
            return
        if self.device_registry is not None and hasattr(self, "cbo_sched_worker"):
            prev_worker = self.cbo_sched_worker.currentData()
            self.cbo_sched_worker.blockSignals(True)
            self.cbo_sched_worker.clear()
            for dev in self.device_registry.list_devices(include_revoked=False):
                if getattr(dev.trust_state, "value", "") == "TRUSTED" and getattr(dev.role, "value", "") == "worker":
                    self.cbo_sched_worker.addItem(f"{dev.metadata.display_name} ({dev.node_id[:8]}...)", dev.node_id)
            if prev_worker:
                idx = self.cbo_sched_worker.findData(prev_worker)
                if idx >= 0:
                    self.cbo_sched_worker.setCurrentIndex(idx)
            self.cbo_sched_worker.blockSignals(False)
            self._on_sched_worker_changed()

        from datetime import datetime, timezone

        rows = self.distributed_schedule_repository.list_schedules(limit=100)
        self.dist_sched_table.setRowCount(len(rows))
        for r_idx, s in enumerate(rows):
            next_txt = (
                datetime.fromtimestamp(s.next_run_utc, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                if s.next_run_utc is not None
                else "NONE"
            )
            self.dist_sched_table.setItem(r_idx, 0, QTableWidgetItem(s.schedule_id))
            self.dist_sched_table.setItem(r_idx, 1, QTableWidgetItem(s.name))
            self.dist_sched_table.setItem(r_idx, 2, QTableWidgetItem(s.target_worker_id))
            self.dist_sched_table.setItem(r_idx, 3, QTableWidgetItem(s.capability_id))
            self.dist_sched_table.setItem(r_idx, 4, QTableWidgetItem(s.status.value))
            self.dist_sched_table.setItem(r_idx, 5, QTableWidgetItem(f"{next_txt} ({s.timezone_name})"))
            self.dist_sched_table.setItem(r_idx, 6, QTableWidgetItem("REQUIRED" if s.requires_approval else s.declared_risk.value))
        self._load_selected_schedule_history()

    def _on_sched_worker_changed(self) -> None:
        if not hasattr(self, "cbo_sched_worker") or self.device_registry is None:
            return
        self.cbo_sched_cap.blockSignals(True)
        self.cbo_sched_cap.clear()
        wid = self.cbo_sched_worker.currentData()
        if wid:
            dev = self.device_registry.get_device(wid)
            if dev is not None:
                for cap in dev.capabilities:
                    self.cbo_sched_cap.addItem(f"{cap.name} [{cap.risk_tier}]", (cap.name, cap.risk_tier, cap.requires_local_approval))
        self.cbo_sched_cap.blockSignals(False)
        self._update_sched_approval_hint()

    def _update_sched_approval_hint(self) -> None:
        if not hasattr(self, "lbl_sched_approval"):
            return
        data = self.cbo_sched_cap.currentData()
        if not data:
            self.lbl_sched_approval.setText("Approval Policy: Select a TRUSTED worker and capability.")
            return
        cap_name, risk_tier, req_local = data
        need = risk_tier in ("MEDIUM", "HIGH", "CRITICAL") or bool(req_local)
        self.lbl_sched_approval.setText(
            f"Capability: {cap_name} | Risk: {risk_tier} | Explicit Dispatch Approval: {'REQUIRED' if need else 'POLICY-EVALUATED'}"
        )

    def _load_selected_schedule_history(self) -> None:
        if not hasattr(self, "dist_history_table") or self.distributed_schedule_repository is None:
            return
        row = self.dist_sched_table.currentRow()
        self.dist_history_table.setRowCount(0)
        if row < 0:
            return
        sid = self.dist_sched_table.item(row, 0).text().strip()
        hist = self.distributed_schedule_repository.list_history(sid, limit=50)
        self.dist_history_table.setRowCount(len(hist))
        for idx, h in enumerate(hist):
            self.dist_history_table.setItem(idx, 0, QTableWidgetItem(str(h.get("created_at", ""))))
            self.dist_history_table.setItem(idx, 1, QTableWidgetItem(f"{h.get('event_type', '')} ({h.get('occurrence_id', '')})"))
            self.dist_history_table.setItem(idx, 2, QTableWidgetItem(str(h.get("outcome", ""))))
            self.dist_history_table.setItem(idx, 3, QTableWidgetItem(str(h.get("actor", ""))))
            self.dist_history_table.setItem(idx, 4, QTableWidgetItem(str(h.get("details", ""))[:120]))

    def _create_distributed_schedule(self) -> None:
        if self.distributed_scheduler_engine is None:
            return
        wid = self.cbo_sched_worker.currentData()
        cap_data = self.cbo_sched_cap.currentData()
        if not wid or not cap_data:
            QMessageBox.warning(self, "Missing Selection", "Explicit trusted worker and capability are required.")
            return
        cap_name = cap_data[0]
        from datetime import datetime
        from jarvis.distributed.scheduling.schedule_models import DistributedMisfirePolicy
        from jarvis.scheduler.models import RecurrenceFrequency, RecurrenceRule, ScheduleType

        try:
            stype = ScheduleType(self.cbo_sched_type.currentText().strip())
            tz_name = self.txt_sched_tz.text().strip() or "UTC"
            misfire = DistributedMisfirePolicy(self.cbo_sched_misfire.currentText().strip())
            name = self.txt_sched_name.text().strip() or f"Remote {cap_name}"
            time_txt = self.txt_sched_time.text().strip()
            if stype == ScheduleType.ONE_TIME:
                run_dt = datetime.fromisoformat(time_txt)
                self.distributed_scheduler_engine.create_schedule(
                    name=name,
                    target_worker_id=wid,
                    capability_id=cap_name,
                    schedule_type=ScheduleType.ONE_TIME,
                    run_at=run_dt,
                    timezone_name=tz_name,
                    misfire_policy=misfire,
                    caller_role="HUB",
                )
            else:
                rule = RecurrenceRule(frequency=RecurrenceFrequency.DAILY, time_of_day=time_txt or "09:00")
                self.distributed_scheduler_engine.create_schedule(
                    name=name,
                    target_worker_id=wid,
                    capability_id=cap_name,
                    schedule_type=ScheduleType.RECURRING,
                    recurrence_rule=rule,
                    timezone_name=tz_name,
                    misfire_policy=misfire,
                    caller_role="HUB",
                )
            self._load_data()
        except Exception as exc:
            QMessageBox.critical(self, "Schedule Creation Rejected", str(exc))

    def _pause_selected_distributed_schedule(self) -> None:
        if self.distributed_scheduler_engine is None:
            return
        row = self.dist_sched_table.currentRow()
        if row < 0:
            return
        sid = self.dist_sched_table.item(row, 0).text().strip()
        try:
            self.distributed_scheduler_engine.pause_schedule(sid, actor="hub_user", caller_role="HUB")
            self._load_data()
        except Exception as exc:
            QMessageBox.critical(self, "Pause Rejected", str(exc))

    def _resume_selected_distributed_schedule(self) -> None:
        if self.distributed_scheduler_engine is None:
            return
        row = self.dist_sched_table.currentRow()
        if row < 0:
            return
        sid = self.dist_sched_table.item(row, 0).text().strip()
        try:
            self.distributed_scheduler_engine.resume_schedule(sid, actor="hub_user", caller_role="HUB")
            self._load_data()
        except Exception as exc:
            QMessageBox.critical(self, "Resume Rejected", str(exc))

    def _cancel_selected_distributed_schedule(self) -> None:
        if self.distributed_scheduler_engine is None:
            return
        row = self.dist_sched_table.currentRow()
        if row < 0:
            return
        sid = self.dist_sched_table.item(row, 0).text().strip()
        try:
            self.distributed_scheduler_engine.cancel_schedule(sid, actor="hub_user", caller_role="HUB")
            self._load_data()
        except Exception as exc:
            QMessageBox.critical(self, "Cancel Rejected", str(exc))
