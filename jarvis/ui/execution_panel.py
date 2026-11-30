"""Execution Monitor and Control dialog for Desktop Companion."""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.execution.execution_manager import ExecutionManager
from jarvis.execution.execution_models import TaskExecutionRecord, TaskState

logger = logging.getLogger("jarvis.ui.execution_panel")


class ExecutionMonitorDialog(QDialog):
    """Real-time desktop task execution monitor with pause, resume, cancel, and approval controls."""

    def __init__(self, execution_manager: ExecutionManager, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.manager = execution_manager
        self.setWindowTitle("J.A.R.V.I.S. — Task Execution Monitor")
        self.resize(780, 520)
        self.setStyleSheet(
            """
            QDialog {
                background-color: #060c14;
                color: #e0f7fa;
                font-family: 'Segoe UI', sans-serif;
            }
            QLabel {
                color: #00e5ff;
                font-size: 13px;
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
                padding: 6px 12px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #005577;
                color: #ffffff;
            }
            QProgressBar {
                background-color: #0d1b2a;
                border: 1px solid #005577;
                border-radius: 4px;
                text-align: center;
                color: #ffffff;
            }
            QProgressBar::chunk {
                background-color: #00e5ff;
                border-radius: 3px;
            }
            """
        )

        layout = QVBoxLayout(self)

        # Title & Status Header
        header_layout = QHBoxLayout()
        self.title_label = QLabel("ACTIVE EXECUTION TASKS")
        font = QFont("Segoe UI", 12, QFont.Bold)
        self.title_label.setFont(font)
        header_layout.addWidget(self.title_label)

        header_layout.addStretch()

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self.refresh_tasks)
        header_layout.addWidget(self.btn_refresh)
        layout.addLayout(header_layout)

        # Tasks Table
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels([
            "Task ID", "Title", "State", "Progress", "Current Step", "Updated"
        ])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.table.itemSelectionChanged.connect(self.on_task_selected)
        layout.addWidget(self.table)

        # Details Panel
        self.details_label = QLabel("Task Details & Steps:")
        layout.addWidget(self.details_label)

        self.details_text = QTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setMaximumHeight(120)
        layout.addWidget(self.details_text)

        # Action Buttons
        btn_layout = QHBoxLayout()
        self.btn_pause = QPushButton("Pause")
        self.btn_pause.clicked.connect(self.on_pause_clicked)
        btn_layout.addWidget(self.btn_pause)

        self.btn_resume = QPushButton("Resume")
        self.btn_resume.clicked.connect(self.on_resume_clicked)
        btn_layout.addWidget(self.btn_resume)

        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.clicked.connect(self.on_cancel_clicked)
        btn_layout.addWidget(self.btn_cancel)

        self.btn_approve = QPushButton("Approve Pending")
        self.btn_approve.setStyleSheet("background-color: #004d26; color: #00e676; border: 1px solid #00e676;")
        self.btn_approve.clicked.connect(self.on_approve_clicked)
        btn_layout.addWidget(self.btn_approve)

        self.btn_reject = QPushButton("Reject Pending")
        self.btn_reject.setStyleSheet("background-color: #4d1300; color: #ff5252; border: 1px solid #ff5252;")
        self.btn_reject.clicked.connect(self.on_reject_clicked)
        btn_layout.addWidget(self.btn_reject)

        layout.addLayout(btn_layout)

        # Auto-refresh timer
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.refresh_tasks)
        self.timer.start()

        self.refresh_tasks()

    def refresh_tasks(self) -> None:
        """Reload tasks from SQLite repository."""
        tasks = self.manager.list_tasks(limit=25)
        self.table.setRowCount(len(tasks))

        for row, t in enumerate(tasks):
            self.table.setItem(row, 0, QTableWidgetItem(t.task_id))
            self.table.setItem(row, 1, QTableWidgetItem(t.title[:40]))
            self.table.setItem(row, 2, QTableWidgetItem(t.state.value))
            self.table.setItem(row, 3, QTableWidgetItem(f"{t.progress_percentage:.0f}%"))
            self.table.setItem(row, 4, QTableWidgetItem(t.current_step_id or "—"))
            self.table.setItem(row, 5, QTableWidgetItem(str(int(t.updated_at))))

    def _get_selected_task_id(self) -> Optional[str]:
        row = self.table.currentRow()
        if row >= 0:
            item = self.table.item(row, 0)
            if item:
                return item.text()
        return None

    def on_task_selected(self) -> None:
        task_id = self._get_selected_task_id()
        if not task_id:
            return
        task = self.manager.get_task_status(task_id)
        if not task:
            return
        steps = self.manager.get_task_steps(task_id)
        step_lines = [f"• [{s.sequence}] {s.step_id}: {s.title} ({s.state.value})" for s in steps]
        details = (
            f"Objective: {task.objective}\n"
            f"Status: {task.state.value} | Progress: {task.progress_percentage:.1f}%\n"
            f"Pending Approval Token: {task.pending_approval_token or 'None'}\n"
            f"Error / Outcome: {task.error_message or task.final_outcome or 'N/A'}\n\n"
            f"Plan Steps:\n" + "\n".join(step_lines)
        )
        self.details_text.setText(details)

    def on_pause_clicked(self) -> None:
        task_id = self._get_selected_task_id()
        if task_id:
            self.manager.pause_task(task_id)
            self.refresh_tasks()

    def on_resume_clicked(self) -> None:
        task_id = self._get_selected_task_id()
        if task_id:
            self.manager.resume_task(task_id)
            self.refresh_tasks()

    def on_cancel_clicked(self) -> None:
        task_id = self._get_selected_task_id()
        if task_id:
            self.manager.cancel_task(task_id)
            self.refresh_tasks()

    def on_approve_clicked(self) -> None:
        task_id = self._get_selected_task_id()
        if not task_id:
            return
        task = self.manager.get_task_status(task_id)
        if task and task.pending_approval_token:
            self.manager.approve_action(task.pending_approval_token)
            self.refresh_tasks()

    def on_reject_clicked(self) -> None:
        task_id = self._get_selected_task_id()
        if not task_id:
            return
        task = self.manager.get_task_status(task_id)
        if task and task.pending_approval_token:
            self.manager.reject_action(task.pending_approval_token)
            self.refresh_tasks()
