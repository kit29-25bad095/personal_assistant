"""Schedule Management UI Dialogs for Personal JARVIS (Phase T7)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import List, Optional

from PySide6.QtCore import QDate, QTime, Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.execution.execution_manager import ExecutionManager
from jarvis.scheduler.models import (
    MissedRunPolicyType,
    RecurrenceFrequency,
    RecurrenceRule,
    ScheduleOccurrence,
    ScheduleRecord,
    ScheduleState,
    ScheduleType,
)
from jarvis.scheduler.scheduler_service import SchedulerService
from jarvis.scheduler.timezone_service import TimezoneService

logger = logging.getLogger("jarvis.ui.scheduler_panel")

DIALOG_STYLESHEET = """
QDialog {
    background-color: #060c14;
    color: #e0f7fa;
    font-family: 'Segoe UI', sans-serif;
}
QLabel {
    color: #00e5ff;
    font-size: 12px;
}
QLineEdit, QComboBox, QDateEdit, QTimeEdit, QSpinBox, QTextEdit {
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
    padding: 6px 10px;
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


class ScheduleEditorDialog(QDialog):
    """Form dialog for creating or editing a persistent one-time or recurring schedule."""

    def __init__(
        self,
        scheduler_service: SchedulerService,
        existing_schedule: Optional[ScheduleRecord] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.scheduler = scheduler_service
        self.existing = existing_schedule
        self.saved_schedule: Optional[ScheduleRecord] = None

        self.setWindowTitle(
            f"Edit Schedule [{existing_schedule.schedule_id}]"
            if existing_schedule
            else "Create Persistent Schedule"
        )
        self.resize(520, 540)
        self.setStyleSheet(DIALOG_STYLESHEET)
        self._build_ui()
        if existing_schedule:
            self._populate_existing(existing_schedule)

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.input_name = QLineEdit()
        self.input_name.setPlaceholderText("e.g., Morning Note Check")
        form.addRow("Schedule Name:", self.input_name)

        self.input_objective = QLineEdit()
        self.input_objective.setPlaceholderText("e.g., Check my notes and summarize status")
        form.addRow("Objective / Task:", self.input_objective)

        self.combo_action_type = QComboBox()
        self.combo_action_type.addItems(["plan", "reminder"])
        form.addRow("Execution Mode:", self.combo_action_type)

        self.combo_type = QComboBox()
        self.combo_type.addItems([ScheduleType.ONE_TIME.value, ScheduleType.RECURRING.value])
        self.combo_type.currentTextChanged.connect(self._on_type_changed)
        form.addRow("Schedule Type:", self.combo_type)

        # One-time date + time
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        form.addRow("Run Date:", self.date_edit)

        self.time_edit = QTimeEdit(QTime.currentTime().addSecs(300))
        self.time_edit.setDisplayFormat("HH:mm")
        form.addRow("Run Time (Wall Clock):", self.time_edit)

        # Recurrence options
        self.combo_freq = QComboBox()
        self.combo_freq.addItems([f.value for f in RecurrenceFrequency])
        self.combo_freq.currentTextChanged.connect(self._on_freq_changed)
        form.addRow("Recurrence Frequency:", self.combo_freq)

        self.spin_interval = QSpinBox()
        self.spin_interval.setRange(1, 365)
        self.spin_interval.setValue(1)
        form.addRow("Interval:", self.spin_interval)

        self.combo_interval_unit = QComboBox()
        self.combo_interval_unit.addItems(["days", "hours", "minutes", "weeks"])
        form.addRow("Interval Unit:", self.combo_interval_unit)

        self.spin_dom = QSpinBox()
        self.spin_dom.setRange(1, 31)
        self.spin_dom.setValue(1)
        form.addRow("Day of Month (Monthly):", self.spin_dom)

        # Weekday checkboxes
        wd_box = QWidget()
        wd_layout = QHBoxLayout(wd_box)
        wd_layout.setContentsMargins(0, 0, 0, 0)
        self.weekday_checks: List[QCheckBox] = []
        for idx, lbl in enumerate(["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]):
            cb = QCheckBox(lbl)
            wd_layout.addWidget(cb)
            self.weekday_checks.append(cb)
        form.addRow("Weekdays:", wd_box)

        # Timezone & Missed-run policy
        self.combo_tz = QComboBox()
        self.combo_tz.addItems(TimezoneService.list_supported_timezones())
        form.addRow("Timezone:", self.combo_tz)

        self.combo_missed = QComboBox()
        self.combo_missed.addItems([p.value for p in MissedRunPolicyType])
        form.addRow("Missed-Run Policy:", self.combo_missed)

        self.spin_max_catch_up = QSpinBox()
        self.spin_max_catch_up.setRange(1, 5)
        self.spin_max_catch_up.setValue(3)
        form.addRow("Max Catch-Up Bound:", self.spin_max_catch_up)

        layout.addLayout(form)

        # Save / Cancel
        btns = QHBoxLayout()
        self.btn_save = QPushButton("Save Schedule")
        self.btn_save.clicked.connect(self._on_save)
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.reject)
        btns.addStretch()
        btns.addWidget(self.btn_cancel)
        btns.addWidget(self.btn_save)
        layout.addLayout(btns)

        self._on_type_changed(self.combo_type.currentText())

    def _on_type_changed(self, sched_type: str) -> None:
        is_rec = sched_type == ScheduleType.RECURRING.value
        self.date_edit.setEnabled(not is_rec)
        self.combo_freq.setEnabled(is_rec)
        self.spin_interval.setEnabled(is_rec)
        self._on_freq_changed(self.combo_freq.currentText())

    def _on_freq_changed(self, freq: str) -> None:
        is_rec = self.combo_type.currentText() == ScheduleType.RECURRING.value
        is_wd = is_rec and freq in (
            RecurrenceFrequency.WEEKLY.value,
            RecurrenceFrequency.SPECIFIC_WEEKDAYS.value,
        )
        is_mon = is_rec and freq == RecurrenceFrequency.MONTHLY.value
        is_int = is_rec and freq == RecurrenceFrequency.INTERVAL.value
        for cb in self.weekday_checks:
            cb.setEnabled(is_wd)
        self.spin_dom.setEnabled(is_mon)
        self.combo_interval_unit.setEnabled(is_int)

    def _populate_existing(self, s: ScheduleRecord) -> None:
        self.input_name.setText(s.name)
        self.input_objective.setText(s.objective)
        idx_act = self.combo_action_type.findText(s.action_type)
        if idx_act >= 0:
            self.combo_action_type.setCurrentIndex(idx_act)
        self.combo_type.setCurrentText(s.schedule_type.value)
        idx_tz = self.combo_tz.findText(s.timezone_name)
        if idx_tz >= 0:
            self.combo_tz.setCurrentIndex(idx_tz)
        self.combo_missed.setCurrentText(s.missed_run_policy.value)
        self.spin_max_catch_up.setValue(max(1, min(5, s.max_catch_up)))

        if s.next_run_utc:
            local_dt = TimezoneService.utc_to_local(s.next_run_utc, s.timezone_name)
            self.date_edit.setDate(QDate(local_dt.year, local_dt.month, local_dt.day))
            self.time_edit.setTime(QTime(local_dt.hour, local_dt.minute))

        if s.recurrence_rule:
            r = s.recurrence_rule
            self.combo_freq.setCurrentText(r.frequency.value)
            self.spin_interval.setValue(r.interval)
            self.combo_interval_unit.setCurrentText(r.interval_unit)
            if r.day_of_month:
                self.spin_dom.setValue(r.day_of_month)
            for idx, cb in enumerate(self.weekday_checks):
                cb.setChecked(idx in r.weekdays)
            hh, mm = [int(x) for x in r.time_of_day.split(":")[:2]]
            self.time_edit.setTime(QTime(hh, mm))

    def _on_save(self) -> None:
        name = self.input_name.text().strip()
        objective = self.input_objective.text().strip()
        tz_name = self.combo_tz.currentText()
        missed_policy = MissedRunPolicyType(self.combo_missed.currentText())
        sched_type = ScheduleType(self.combo_type.currentText())
        action_type = self.combo_action_type.currentText()

        qdate = self.date_edit.date()
        qtime = self.time_edit.time()
        naive_dt = datetime(qdate.year(), qdate.month(), qdate.day(), qtime.hour(), qtime.minute())
        time_str = f"{qtime.hour():02d}:{qtime.minute():02d}"

        try:
            if sched_type == ScheduleType.ONE_TIME:
                if self.existing:
                    self.saved_schedule = self.scheduler.edit_schedule(
                        self.existing.schedule_id,
                        name=name,
                        objective=objective,
                        timezone_name=tz_name,
                        run_at=naive_dt,
                        missed_run_policy=missed_policy,
                    )
                else:
                    self.saved_schedule = self.scheduler.create_one_time_schedule(
                        name=name,
                        objective=objective,
                        run_at=naive_dt,
                        timezone_name=tz_name,
                        action_type=action_type,
                        missed_run_policy=missed_policy,
                    )
            else:
                freq = RecurrenceFrequency(self.combo_freq.currentText())
                selected_wds = [i for i, cb in enumerate(self.weekday_checks) if cb.isChecked()]
                rule = RecurrenceRule(
                    frequency=freq,
                    interval=self.spin_interval.value(),
                    interval_unit=self.combo_interval_unit.currentText(),
                    weekdays=selected_wds,
                    day_of_month=self.spin_dom.value() if freq == RecurrenceFrequency.MONTHLY else None,
                    time_of_day=time_str,
                )
                if self.existing:
                    self.saved_schedule = self.scheduler.edit_schedule(
                        self.existing.schedule_id,
                        name=name,
                        objective=objective,
                        timezone_name=tz_name,
                        recurrence_rule=rule,
                        missed_run_policy=missed_policy,
                        max_catch_up=self.spin_max_catch_up.value(),
                    )
                else:
                    self.saved_schedule = self.scheduler.create_recurring_schedule(
                        name=name,
                        objective=objective,
                        recurrence_rule=rule,
                        timezone_name=tz_name,
                        action_type=action_type,
                        missed_run_policy=missed_policy,
                        max_catch_up=self.spin_max_catch_up.value(),
                    )
            self.accept()
        except Exception as exc:
            QMessageBox.warning(self, "Invalid Schedule", str(exc))


class SchedulerMonitorDialog(QDialog):
    """Persistent Advanced Schedule Management & History Monitor UI."""

    refresh_requested = Signal()

    def __init__(
        self,
        scheduler_service: SchedulerService,
        execution_manager: Optional[ExecutionManager] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.scheduler = scheduler_service
        self.execution_manager = execution_manager
        self.setWindowTitle("J.A.R.V.I.S. — Advanced Persistent Scheduler")
        self.resize(920, 620)
        self.setStyleSheet(DIALOG_STYLESHEET)

        self.refresh_requested.connect(self.refresh_schedules)
        self.scheduler.engine.register_status_listener(lambda _info: self.refresh_requested.emit())

        self._build_ui()
        self.timer = QTimer(self)
        self.timer.setInterval(2500)
        self.timer.timeout.connect(self.refresh_schedules)
        self.timer.start()
        self.refresh_schedules()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        # Header
        hdr = QHBoxLayout()
        title = QLabel("PERSISTENT TASK & REMINDER SCHEDULER")
        title.setFont(QFont("Segoe UI", 12, QFont.Bold))
        hdr.addWidget(title)
        hdr.addStretch()

        self.btn_create = QPushButton("+ New Schedule")
        self.btn_create.clicked.connect(self.on_create_clicked)
        hdr.addWidget(self.btn_create)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh_schedules)
        hdr.addWidget(self.btn_refresh)
        layout.addLayout(hdr)

        # Schedules Table
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels([
            "ID", "Name", "Type", "State", "Timezone", "Next Run (Local)", "Execs / Miss", "Risk / Approval"
        ])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.itemSelectionChanged.connect(self.on_schedule_selected)
        layout.addWidget(self.table)

        # Controls Row
        ctrl = QHBoxLayout()
        self.btn_edit = QPushButton("Edit")
        self.btn_edit.clicked.connect(self.on_edit_clicked)
        ctrl.addWidget(self.btn_edit)

        self.btn_pause = QPushButton("Pause")
        self.btn_pause.clicked.connect(self.on_pause_clicked)
        ctrl.addWidget(self.btn_pause)

        self.btn_resume = QPushButton("Resume / Enable")
        self.btn_resume.clicked.connect(self.on_resume_clicked)
        ctrl.addWidget(self.btn_resume)

        self.btn_disable = QPushButton("Disable")
        self.btn_disable.clicked.connect(self.on_disable_clicked)
        ctrl.addWidget(self.btn_disable)

        self.btn_delete = QPushButton("Delete")
        self.btn_delete.setStyleSheet("background-color: #4d1300; color: #ff5252; border: 1px solid #ff5252;")
        self.btn_delete.clicked.connect(self.on_delete_clicked)
        ctrl.addWidget(self.btn_delete)
        layout.addLayout(ctrl)

        # Details + Occurrence History
        self.details_label = QLabel("Schedule Details & Associated T6 Execution:")
        layout.addWidget(self.details_label)
        self.details_text = QTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setMaximumHeight(110)
        layout.addWidget(self.details_text)

        hist_label = QLabel("Occurrence Execution History:")
        layout.addWidget(hist_label)
        self.history_table = QTableWidget(0, 6)
        self.history_table.setHorizontalHeaderLabels([
            "Occurrence ID", "Scheduled Local", "State", "T6 Task ID", "Approval / Missed", "Outcome / Error"
        ])
        self.history_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        layout.addWidget(self.history_table)

    def refresh_schedules(self) -> None:
        schedules = self.scheduler.list_schedules(limit=100)
        self.table.setRowCount(len(schedules))
        for row, s in enumerate(schedules):
            self.table.setItem(row, 0, QTableWidgetItem(s.schedule_id))
            self.table.setItem(row, 1, QTableWidgetItem(s.name[:40]))
            self.table.setItem(row, 2, QTableWidgetItem(s.schedule_type.value))
            self.table.setItem(row, 3, QTableWidgetItem(s.status.value))
            self.table.setItem(row, 4, QTableWidgetItem(s.timezone_name))

            if s.next_run_utc:
                try:
                    local_dt = TimezoneService.utc_to_local(s.next_run_utc, s.timezone_name)
                    next_str = local_dt.strftime("%Y-%m-%d %H:%M %Z")
                except Exception:
                    next_str = str(int(s.next_run_utc))
            else:
                next_str = "—"
            self.table.setItem(row, 5, QTableWidgetItem(next_str))
            self.table.setItem(row, 6, QTableWidgetItem(f"{s.execution_count} / {s.missed_count}"))
            appr_flag = "APPROVAL" if s.requires_approval else "AUTO"
            self.table.setItem(row, 7, QTableWidgetItem(f"{s.risk_tier.value} ({appr_flag})"))

    def _selected_schedule_id(self) -> Optional[str]:
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                return item.text()
        return None

    def on_schedule_selected(self) -> None:
        sid = self._selected_schedule_id()
        if not sid:
            return
        try:
            sched = self.scheduler.get_schedule(sid)
        except Exception:
            return

        rec_desc = (
            f"{sched.recurrence_rule.frequency.value} @ {sched.recurrence_rule.time_of_day}"
            if sched.recurrence_rule
            else "One-time"
        )
        t6_info = "None"
        if sched.last_execution_id and self.execution_manager:
            t6 = self.execution_manager.get_task_status(sched.last_execution_id)
            if t6:
                t6_info = f"{t6.task_id} [{t6.state.value}] (Approval Token: {t6.pending_approval_token or 'None'})"

        self.details_text.setText(
            f"Objective: {sched.objective}\n"
            f"Status: {sched.status.value} | Type: {rec_desc} | Missed Policy: {sched.missed_run_policy.value}\n"
            f"Last T6 Task: {t6_info}\n"
            f"Last Error: {sched.last_error or 'None'}"
        )

        history = self.scheduler.get_schedule_history(sid, limit=25)
        self.history_table.setRowCount(len(history))
        for r, occ in enumerate(history):
            self.history_table.setItem(r, 0, QTableWidgetItem(occ.occurrence_id))
            self.history_table.setItem(r, 1, QTableWidgetItem(occ.scheduled_local_iso[:19]))
            self.history_table.setItem(r, 2, QTableWidgetItem(occ.state.value))
            self.history_table.setItem(r, 3, QTableWidgetItem(occ.t6_task_id or "—"))
            flags = []
            if occ.approval_required:
                flags.append(f"Appr:{occ.approval_token or 'Pending'}")
            if occ.is_missed:
                flags.append("MISSED")
            self.history_table.setItem(r, 4, QTableWidgetItem(", ".join(flags) if flags else "OK"))
            self.history_table.setItem(r, 5, QTableWidgetItem(occ.error_message or occ.outcome_summary or "—"))

    def on_create_clicked(self) -> None:
        dlg = ScheduleEditorDialog(self.scheduler, parent=self)
        if dlg.exec():
            self.refresh_schedules()

    def on_edit_clicked(self) -> None:
        sid = self._selected_schedule_id()
        if not sid:
            return
        sched = self.scheduler.get_schedule(sid)
        dlg = ScheduleEditorDialog(self.scheduler, existing_schedule=sched, parent=self)
        if dlg.exec():
            self.refresh_schedules()
            self.on_schedule_selected()

    def on_pause_clicked(self) -> None:
        sid = self._selected_schedule_id()
        if sid:
            try:
                self.scheduler.pause_schedule(sid)
                self.refresh_schedules()
            except Exception as exc:
                QMessageBox.warning(self, "Action Failed", str(exc))

    def on_resume_clicked(self) -> None:
        sid = self._selected_schedule_id()
        if sid:
            try:
                self.scheduler.resume_schedule(sid)
                self.refresh_schedules()
            except Exception as exc:
                QMessageBox.warning(self, "Action Failed", str(exc))

    def on_disable_clicked(self) -> None:
        sid = self._selected_schedule_id()
        if sid:
            try:
                self.scheduler.disable_schedule(sid)
                self.refresh_schedules()
            except Exception as exc:
                QMessageBox.warning(self, "Action Failed", str(exc))

    def on_delete_clicked(self) -> None:
        sid = self._selected_schedule_id()
        if not sid:
            return
        reply = QMessageBox.question(
            self,
            "Confirm Delete",
            f"Permanently delete schedule '{sid}' and its occurrence history?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.scheduler.delete_schedule(sid)
            self.refresh_schedules()
            self.details_text.clear()
            self.history_table.setRowCount(0)
