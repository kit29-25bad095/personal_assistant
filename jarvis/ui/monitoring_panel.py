"""Proactive Monitoring Dashboard & Alert Center UI for Personal JARVIS (Phase T8)."""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.execution.execution_manager import ExecutionManager
from jarvis.monitoring.models import (
    AlertSeverity,
    ConditionOperator,
    MonitorDefinition,
    MonitorType,
)
from jarvis.monitoring.monitor_policy import SUPPORTED_SYSTEM_METRICS
from jarvis.monitoring.monitoring_service import MonitoringService
from jarvis.scheduler.scheduler_service import SchedulerService

logger = logging.getLogger("jarvis.ui.monitoring_panel")

MON_STYLESHEET = """
QDialog {
    background-color: #060c14;
    color: #e0f7fa;
    font-family: 'Segoe UI', sans-serif;
}
QLabel {
    color: #00e5ff;
    font-size: 12px;
}
QFrame#metricCard {
    background-color: #0b1622;
    border: 1px solid #005577;
    border-radius: 6px;
    padding: 6px;
}
QLineEdit, QComboBox, QDoubleSpinBox, QTextEdit {
    background-color: #0d1b2a;
    color: #e0f7fa;
    border: 1px solid #005577;
    border-radius: 4px;
    padding: 4px 6px;
}
QTableWidget {
    background-color: #0d1b2a;
    color: #e0f7fa;
    gridline-color: #1b2a47;
    border: 1px solid #005577;
    border-radius: 4px;
}
QHeaderView::section {
    background-color: #112233;
    color: #00e5ff;
    padding: 4px;
    border: 1px solid #1b2a47;
}
QPushButton {
    background-color: #003344;
    color: #00e5ff;
    border: 1px solid #00aacc;
    border-radius: 4px;
    padding: 5px 10px;
    font-weight: bold;
}
QPushButton:hover {
    background-color: #005577;
    color: #ffffff;
}
QCheckBox {
    color: #e0f7fa;
}
"""


class MonitorEditorDialog(QDialog):
    """Form dialog for creating or editing a proactive monitor safely."""

    def __init__(
        self,
        monitoring_service: MonitoringService,
        existing: Optional[MonitorDefinition] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.monitoring = monitoring_service
        self.existing = existing
        self.saved_monitor: Optional[MonitorDefinition] = None
        self.setWindowTitle(f"Edit Monitor [{existing.monitor_id}]" if existing else "Create Proactive Monitor")
        self.resize(480, 560)
        self.setStyleSheet(MON_STYLESHEET)
        self._build_ui()
        if existing:
            self._populate(existing)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.input_name = QLineEdit()
        self.input_name.setPlaceholderText("e.g., High RAM Monitor")
        form.addRow("Monitor Name:", self.input_name)

        self.combo_type = QComboBox()
        self.combo_type.addItems([t.value for t in MonitorType])
        self.combo_type.currentTextChanged.connect(self._on_type_changed)
        form.addRow("Monitor Type:", self.combo_type)

        self.combo_metric = QComboBox()
        self.combo_metric.addItems(sorted(SUPPORTED_SYSTEM_METRICS) + ["app_running", "app_responsive", "task_failure", "waiting_for_approval"])
        form.addRow("Metric:", self.combo_metric)

        self.input_target = QLineEdit()
        self.input_target.setPlaceholderText("App name (e.g. notepad) if APPLICATION")
        form.addRow("Target:", self.input_target)

        self.combo_op = QComboBox()
        self.combo_op.addItems([o.value for o in ConditionOperator])
        form.addRow("Operator:", self.combo_op)

        self.spin_threshold = QDoubleSpinBox()
        self.spin_threshold.setRange(0.0, 100000.0)
        self.spin_threshold.setValue(85.0)
        form.addRow("Threshold:", self.spin_threshold)

        self.spin_duration = QDoubleSpinBox()
        self.spin_duration.setRange(0.0, 3600.0)
        self.spin_duration.setValue(10.0)
        form.addRow("Sustained Duration (s):", self.spin_duration)

        self.spin_hysteresis = QDoubleSpinBox()
        self.spin_hysteresis.setRange(0.0, 100.0)
        self.spin_hysteresis.setValue(5.0)
        form.addRow("Hysteresis Band:", self.spin_hysteresis)

        self.spin_cooldown = QDoubleSpinBox()
        self.spin_cooldown.setRange(0.0, 86400.0)
        self.spin_cooldown.setValue(300.0)
        form.addRow("Cooldown (s):", self.spin_cooldown)

        self.combo_severity = QComboBox()
        self.combo_severity.addItems([s.value for s in AlertSeverity])
        self.combo_severity.setCurrentText(AlertSeverity.MEDIUM.value)
        form.addRow("Severity:", self.combo_severity)

        self.input_quiet_start = QLineEdit()
        self.input_quiet_start.setPlaceholderText("Optional HH:MM (e.g. 22:00)")
        form.addRow("Quiet Hours Start:", self.input_quiet_start)

        self.input_quiet_end = QLineEdit()
        self.input_quiet_end.setPlaceholderText("Optional HH:MM (e.g. 07:00)")
        form.addRow("Quiet Hours End:", self.input_quiet_end)

        self.chk_voice = QCheckBox("Enable Voice Alerts (Respects Quiet Hours)")
        form.addRow("", self.chk_voice)

        self.chk_opt_in = QCheckBox("Confirm Explicit Application Monitoring Opt-In")
        form.addRow("", self.chk_opt_in)

        layout.addLayout(form)

        btns = QHBoxLayout()
        self.btn_save = QPushButton("Save Monitor")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_save)
        layout.addLayout(btns)
        self._on_type_changed(self.combo_type.currentText())

    def _on_type_changed(self, mtype: str) -> None:
        is_app = mtype == MonitorType.APPLICATION.value
        self.input_target.setEnabled(is_app)
        self.chk_opt_in.setEnabled(is_app)

    def _populate(self, m: MonitorDefinition) -> None:
        self.input_name.setText(m.name)
        self.combo_type.setCurrentText(m.monitor_type.value)
        self.combo_metric.setCurrentText(m.metric)
        self.input_target.setText(m.target)
        self.combo_op.setCurrentText(m.operator.value)
        if m.threshold is not None:
            self.spin_threshold.setValue(m.threshold)
        self.spin_duration.setValue(m.duration_seconds)
        self.spin_hysteresis.setValue(m.hysteresis)
        self.spin_cooldown.setValue(m.cooldown_seconds)
        self.combo_severity.setCurrentText(m.severity.value)
        if m.quiet_hours_start:
            self.input_quiet_start.setText(m.quiet_hours_start)
        if m.quiet_hours_end:
            self.input_quiet_end.setText(m.quiet_hours_end)
        self.chk_voice.setChecked(m.voice_alert)
        self.chk_opt_in.setChecked(m.opt_in_confirmed)

    def _on_save(self) -> None:
        try:
            q_s = self.input_quiet_start.text().strip() or None
            q_e = self.input_quiet_end.text().strip() or None
            if self.existing:
                self.saved_monitor = self.monitoring.edit_monitor(
                    self.existing.monitor_id,
                    name=self.input_name.text().strip(),
                    threshold=self.spin_threshold.value(),
                    duration_seconds=self.spin_duration.value(),
                    cooldown_seconds=self.spin_cooldown.value(),
                    hysteresis=self.spin_hysteresis.value(),
                    severity=AlertSeverity(self.combo_severity.currentText()),
                    voice_alert=self.chk_voice.isChecked(),
                    quiet_hours_start=q_s or "",
                    quiet_hours_end=q_e or "",
                )
            else:
                self.saved_monitor = self.monitoring.create_monitor(
                    name=self.input_name.text().strip(),
                    monitor_type=MonitorType(self.combo_type.currentText()),
                    metric=self.combo_metric.currentText(),
                    operator=ConditionOperator(self.combo_op.currentText()),
                    threshold=self.spin_threshold.value(),
                    target=self.input_target.text().strip(),
                    duration_seconds=self.spin_duration.value(),
                    hysteresis=self.spin_hysteresis.value(),
                    cooldown_seconds=self.spin_cooldown.value(),
                    severity=AlertSeverity(self.combo_severity.currentText()),
                    voice_alert=self.chk_voice.isChecked(),
                    quiet_hours_start=q_s,
                    quiet_hours_end=q_e,
                    opt_in_confirmed=self.chk_opt_in.isChecked(),
                )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Validation Error", str(exc))


class MonitoringDashboardDialog(QDialog):
    """Proactive System, Application, Execution & Scheduler Monitoring Dashboard."""

    refresh_requested = Signal()

    def __init__(
        self,
        monitoring_service: MonitoringService,
        scheduler_service: Optional[SchedulerService] = None,
        execution_manager: Optional[ExecutionManager] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.monitoring = monitoring_service
        self.scheduler = scheduler_service
        self.execution_manager = execution_manager
        self.setWindowTitle("J.A.R.V.I.S. — Proactive Monitoring & Alert Center")
        self.resize(980, 680)
        self.setStyleSheet(MON_STYLESHEET)

        self.refresh_requested.connect(self.refresh_all)
        self.monitoring.engine.register_status_listener(lambda _info: self.refresh_requested.emit())

        self._build_ui()
        self.timer = QTimer(self)
        self.timer.setInterval(3000)
        self.timer.timeout.connect(self.refresh_all)
        self.timer.start()
        self.refresh_all()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        # Header & Live Metrics Summary Bar
        hdr = QHBoxLayout()
        title = QLabel("PROACTIVE MONITORING & INTELLIGENCE CENTER")
        title.setFont(QFont("Segoe UI", 12, QFont.Bold))
        hdr.addWidget(title)
        hdr.addStretch()

        self.btn_new_mon = QPushButton("+ New Monitor")
        self.btn_new_mon.clicked.connect(self.on_create_monitor)
        hdr.addWidget(self.btn_new_mon)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh_all)
        hdr.addWidget(self.btn_refresh)
        layout.addLayout(hdr)

        metrics_card = QFrame()
        metrics_card.setObjectName("metricCard")
        m_layout = QHBoxLayout(metrics_card)
        self.lbl_cpu = QLabel("CPU: —")
        self.lbl_ram = QLabel("RAM: —")
        self.lbl_disk = QLabel("Disk Free: —")
        self.lbl_batt = QLabel("Battery: —")
        self.lbl_net = QLabel("Network: —")
        for lbl in (self.lbl_cpu, self.lbl_ram, self.lbl_disk, self.lbl_batt, self.lbl_net):
            lbl.setStyleSheet("color: #80deea; font-weight: bold;")
            m_layout.addWidget(lbl)
        layout.addWidget(metrics_card)

        # Monitors Table
        layout.addWidget(QLabel("Configured Monitors:"))
        self.mon_table = QTableWidget(0, 7)
        self.mon_table.setHorizontalHeaderLabels([
            "Monitor ID", "Name", "Type", "Metric / Target", "Observed", "State", "Severity"
        ])
        self.mon_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.mon_table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.mon_table)

        mon_ctrl = QHBoxLayout()
        self.btn_edit = QPushButton("Edit")
        self.btn_edit.clicked.connect(self.on_edit_monitor)
        mon_ctrl.addWidget(self.btn_edit)

        self.btn_pause = QPushButton("Pause")
        self.btn_pause.clicked.connect(self.on_pause_monitor)
        mon_ctrl.addWidget(self.btn_pause)

        self.btn_resume = QPushButton("Resume / Enable")
        self.btn_resume.clicked.connect(self.on_resume_monitor)
        mon_ctrl.addWidget(self.btn_resume)

        self.btn_disable = QPushButton("Disable")
        self.btn_disable.clicked.connect(self.on_disable_monitor)
        mon_ctrl.addWidget(self.btn_disable)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setStyleSheet("background-color: #4d1300; color: #ff5252; border: 1px solid #ff5252;")
        self.btn_delete.clicked.connect(self.on_delete_monitor)
        mon_ctrl.addWidget(self.btn_delete)
        layout.addLayout(mon_ctrl)

        # Alerts Table
        layout.addWidget(QLabel("Alerts & Recovery History:"))
        self.alert_table = QTableWidget(0, 6)
        self.alert_table.setHorizontalHeaderLabels([
            "Alert ID", "Severity", "Title", "Observed", "Status", "Linked Task / Sched"
        ])
        self.alert_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.alert_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.alert_table.itemSelectionChanged.connect(self.on_alert_selected)
        layout.addWidget(self.alert_table)

        alert_ctrl = QHBoxLayout()
        self.btn_ack = QPushButton("Acknowledge")
        self.btn_ack.clicked.connect(self.on_ack_alert)
        alert_ctrl.addWidget(self.btn_ack)

        self.btn_dismiss = QPushButton("Dismiss")
        self.btn_dismiss.clicked.connect(self.on_dismiss_alert)
        alert_ctrl.addWidget(self.btn_dismiss)

        self.btn_explain = QPushButton("AI Advisory Explanation")
        self.btn_explain.clicked.connect(self.on_explain_alert)
        alert_ctrl.addWidget(self.btn_explain)
        layout.addLayout(alert_ctrl)

        # AI Advisory Output Panel (explicitly marks Advisory vs Observed)
        self.advisory_text = QTextEdit()
        self.advisory_text.setReadOnly(True)
        self.advisory_text.setMaximumHeight(110)
        layout.addWidget(self.advisory_text)

    def refresh_all(self) -> None:
        self._refresh_metrics()
        self._refresh_monitors()
        self._refresh_alerts()

    def _refresh_metrics(self) -> None:
        samples = self.monitoring.get_current_system_metrics()
        def _fmt(key: str, suffix: str = "") -> str:
            s = samples.get(key)
            if not s or not s.available or s.value is None:
                return "UNAVAILABLE"
            return f"{s.value}{suffix}"

        self.lbl_cpu.setText(f"CPU: {_fmt('cpu_percent', '%')}")
        self.lbl_ram.setText(f"RAM: {_fmt('memory_percent', '%')}")
        self.lbl_disk.setText(f"Disk Free: {_fmt('disk_free_gb', ' GB')}")
        self.lbl_batt.setText(f"Battery: {_fmt('battery_percent', '%')}")
        net_s = samples.get("network_connected")
        net_txt = "UNAVAILABLE" if (not net_s or not net_s.available) else ("ONLINE" if net_s.value else "OFFLINE")
        self.lbl_net.setText(f"Network: {net_txt}")

    def _refresh_monitors(self) -> None:
        mons = self.monitoring.list_monitors(limit=100)
        self.mon_table.setRowCount(len(mons))
        for r, m in enumerate(mons):
            self.mon_table.setItem(r, 0, QTableWidgetItem(m.monitor_id))
            self.mon_table.setItem(r, 1, QTableWidgetItem(m.name[:40]))
            self.mon_table.setItem(r, 2, QTableWidgetItem(m.monitor_type.value))
            target_disp = f"{m.metric} ({m.target})" if m.target else m.metric
            self.mon_table.setItem(r, 3, QTableWidgetItem(target_disp))
            self.mon_table.setItem(r, 4, QTableWidgetItem(m.last_observed_value or "—"))
            self.mon_table.setItem(r, 5, QTableWidgetItem(m.state.value))
            self.mon_table.setItem(r, 6, QTableWidgetItem(m.severity.value))

    def _refresh_alerts(self) -> None:
        alerts = self.monitoring.list_alerts(limit=100)
        self.alert_table.setRowCount(len(alerts))
        for r, a in enumerate(alerts):
            self.alert_table.setItem(r, 0, QTableWidgetItem(a.alert_id))
            self.alert_table.setItem(r, 1, QTableWidgetItem(a.severity.value))
            self.alert_table.setItem(r, 2, QTableWidgetItem(a.title[:50]))
            self.alert_table.setItem(r, 3, QTableWidgetItem(a.observed_value or "—"))
            self.alert_table.setItem(r, 4, QTableWidgetItem(f"{a.status.value}{' (RECOVERED)' if a.is_recovered else ''}"))
            link = a.related_task_id or a.related_schedule_id or "—"
            self.alert_table.setItem(r, 5, QTableWidgetItem(link))

    def _selected_monitor_id(self) -> Optional[str]:
        r = self.mon_table.currentRow()
        if r >= 0 and self.mon_table.item(r, 0):
            return self.mon_table.item(r, 0).text()
        return None

    def _selected_alert_id(self) -> Optional[str]:
        r = self.alert_table.currentRow()
        if r >= 0 and self.alert_table.item(r, 0):
            return self.alert_table.item(r, 0).text()
        return None

    def on_create_monitor(self) -> None:
        dlg = MonitorEditorDialog(self.monitoring, parent=self)
        if dlg.exec():
            self.refresh_all()

    def on_edit_monitor(self) -> None:
        mid = self._selected_monitor_id()
        if not mid:
            return
        mon = self.monitoring.get_monitor(mid)
        dlg = MonitorEditorDialog(self.monitoring, existing=mon, parent=self)
        if dlg.exec():
            self.refresh_all()

    def on_pause_monitor(self) -> None:
        mid = self._selected_monitor_id()
        if mid:
            try:
                self.monitoring.pause_monitor(mid)
                self._refresh_monitors()
            except Exception as exc:
                QMessageBox.warning(self, "Error", str(exc))

    def on_resume_monitor(self) -> None:
        mid = self._selected_monitor_id()
        if mid:
            try:
                self.monitoring.resume_monitor(mid)
                self._refresh_monitors()
            except Exception as exc:
                QMessageBox.warning(self, "Error", str(exc))

    def on_disable_monitor(self) -> None:
        mid = self._selected_monitor_id()
        if mid:
            try:
                self.monitoring.disable_monitor(mid)
                self._refresh_monitors()
            except Exception as exc:
                QMessageBox.warning(self, "Error", str(exc))

    def on_delete_monitor(self) -> None:
        mid = self._selected_monitor_id()
        if not mid:
            return
        ans = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Delete monitor '{mid}' and its associated alerts?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            self.monitoring.delete_monitor(mid)
            self.refresh_all()

    def on_alert_selected(self) -> None:
        aid = self._selected_alert_id()
        if not aid:
            return
        a = self.monitoring.repository.get_alert(aid)
        if a:
            self.advisory_text.setText(
                f"OBSERVED ALERT [{a.alert_id}]: {a.title} | Observed={a.observed_value} | Expected={a.expected_condition}\n"
                f"AI ADVISORY EXPLANATION: {a.ai_explanation or 'Click AI Advisory Explanation to analyze.'}\n"
                f"SUGGESTED ACTIONS (Advisory Only): {a.ai_recommendation or 'None'}"
            )

    def on_ack_alert(self) -> None:
        aid = self._selected_alert_id()
        if aid:
            try:
                self.monitoring.acknowledge_alert(aid)
                self._refresh_alerts()
            except Exception as exc:
                QMessageBox.warning(self, "Error", str(exc))

    def on_dismiss_alert(self) -> None:
        aid = self._selected_alert_id()
        if aid:
            try:
                self.monitoring.dismiss_alert(aid)
                self._refresh_alerts()
            except Exception as exc:
                QMessageBox.warning(self, "Error", str(exc))

    def on_explain_alert(self) -> None:
        aid = self._selected_alert_id()
        if not aid:
            return
        adv = self.monitoring.explain_alert(aid, prepare_plan=True)
        facts = "\n".join(f"• {f}" for f in adv.observed_facts)
        sugg = "\n".join(f"• {s}" for s in adv.suggested_actions)
        self.advisory_text.setText(
            f"OBSERVED FACTS:\n{facts}\n\n"
            f"AI ADVISORY EXPLANATION:\n{adv.inferred_explanation}\n\n"
            f"RECOMMENDATIONS (Advisory Only - Approval Required for Execution):\n{sugg}"
        )
