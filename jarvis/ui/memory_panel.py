"""Memory and Audit Management Dialog for JARVIS."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)


class MemoryPanelDialog(QDialog):
    """Memory manager dialog for browsing notes, conversations, and audit logs."""

    def __init__(self, assistant, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.setWindowTitle("JARVIS // PERSISTENT MEMORY & SECURITY AUDIT")
        self.resize(750, 520)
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
                padding: 8px 16px;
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
            QLineEdit {
                background-color: #0d1a29;
                border: 1px solid #1a4369;
                border-radius: 4px;
                color: #e0f7fa;
                padding: 6px 10px;
            }
            QPushButton {
                background-color: #0e2233;
                border: 1px solid #00e5ff;
                border-radius: 4px;
                color: #00e5ff;
                padding: 6px 14px;
                font-weight: bold;
            }
            QPushButton:hover {
                background-color: #143754;
            }
            QPushButton#dangerBtn {
                border-color: #ff5252;
                color: #ff5252;
            }
            QPushButton#dangerBtn:hover {
                background-color: #3e1616;
            }
            """
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)

        self.tabs = QTabWidget()

        # Tab 1: Notes Management
        notes_widget = QWidget()
        notes_layout = QVBoxLayout(notes_widget)

        search_box = QHBoxLayout()
        self.notes_search = QLineEdit()
        self.notes_search.setPlaceholderText("Search notes by title, content, or tag...")
        self.notes_search.textChanged.connect(self._search_notes)
        search_box.addWidget(self.notes_search)

        btn_del_note = QPushButton("DELETE SELECTED")
        btn_del_note.setObjectName("dangerBtn")
        btn_del_note.clicked.connect(self._delete_selected_note)
        search_box.addWidget(btn_del_note)
        notes_layout.addLayout(search_box)

        self.notes_table = QTableWidget(0, 4)
        self.notes_table.setHorizontalHeaderLabels(["ID", "Title", "Content Preview", "Date"])
        self.notes_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.notes_table.setSelectionBehavior(QTableWidget.SelectRows)
        notes_layout.addWidget(self.notes_table)

        self.tabs.addTab(notes_widget, "Persistent Notes")

        # Tab 2: Conversation Logs
        conv_widget = QWidget()
        conv_layout = QVBoxLayout(conv_widget)

        conv_top = QHBoxLayout()
        conv_top.addWidget(QLabel("Recent session conversations:"))
        conv_top.addStretch()

        btn_clear_conv = QPushButton("CLEAR SESSION HISTORY")
        btn_clear_conv.setObjectName("dangerBtn")
        btn_clear_conv.clicked.connect(self._clear_conversation_history)
        conv_top.addWidget(btn_clear_conv)
        conv_layout.addLayout(conv_top)

        self.conv_table = QTableWidget(0, 4)
        self.conv_table.setHorizontalHeaderLabels(["Role", "Content", "Lang", "Timestamp"])
        self.conv_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        conv_layout.addWidget(self.conv_table)

        self.tabs.addTab(conv_widget, "Conversation History")

        # Tab 3: Security Audit Log
        audit_widget = QWidget()
        audit_layout = QVBoxLayout(audit_widget)
        audit_layout.addWidget(QLabel("Security execution logs and confirmation audits:"))

        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(["Type", "Command", "Status", "Confirmed", "Time"])
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        audit_layout.addWidget(self.audit_table)

        self.tabs.addTab(audit_widget, "Security Audit Log")

        layout.addWidget(self.tabs)

    def _load_data(self) -> None:
        self._search_notes("")

        # Load conversations
        history = self.assistant.memory.get_conversation_history(limit=50)
        self.conv_table.setRowCount(len(history))
        for row, item in enumerate(history):
            self.conv_table.setItem(row, 0, QTableWidgetItem(item["role"].upper()))
            self.conv_table.setItem(row, 1, QTableWidgetItem(item["content"][:100]))
            self.conv_table.setItem(row, 2, QTableWidgetItem(item["language"]))
            self.conv_table.setItem(row, 3, QTableWidgetItem(item["timestamp"][:19]))

        # Load audits
        audits = self.assistant.memory.get_audit_logs(limit=50)
        self.audit_table.setRowCount(len(audits))
        for row, item in enumerate(audits):
            self.audit_table.setItem(row, 0, QTableWidgetItem(item["action_type"]))
            self.audit_table.setItem(row, 1, QTableWidgetItem(item["command"][:50]))
            self.audit_table.setItem(row, 2, QTableWidgetItem(item["status"]))
            self.audit_table.setItem(row, 3, QTableWidgetItem("YES" if item["confirmed_by_user"] else "NO"))
            self.audit_table.setItem(row, 4, QTableWidgetItem(item["timestamp"][:19]))

    def _search_notes(self, query: str) -> None:
        notes = (
            self.assistant.memory.search_notes(query)
            if query.strip()
            else self.assistant.memory.list_notes(limit=50)
        )
        self.notes_table.setRowCount(len(notes))
        for row, note in enumerate(notes):
            self.notes_table.setItem(row, 0, QTableWidgetItem(str(note["id"])))
            self.notes_table.setItem(row, 1, QTableWidgetItem(note["title"]))
            self.notes_table.setItem(row, 2, QTableWidgetItem(note["content"][:80]))
            self.notes_table.setItem(row, 3, QTableWidgetItem(note["updated_at"][:19]))

    def _delete_selected_note(self) -> None:
        selected = self.notes_table.currentRow()
        if selected < 0:
            return
        note_id_item = self.notes_table.item(selected, 0)
        if not note_id_item:
            return
        note_id = int(note_id_item.text())
        self.assistant.memory.delete_note(note_id)
        self._search_notes(self.notes_search.text())

    def _clear_conversation_history(self) -> None:
        reply = QMessageBox.question(
            self,
            "Confirm Clear History",
            "Are you sure you want to delete all stored conversation history?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.assistant.conv_manager.clear_session()
            self._load_data()
