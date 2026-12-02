"""Integrated Phase T9 Memory, Conflicts, Diagnostics, Notes, and Audit UI Dialog."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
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


class MemoryEditorDialog(QDialog):
    """Create or edit a structured persistent memory via MemoryService."""

    def __init__(
        self,
        title_value: str = "",
        content_value: str = "",
        category_value: str = "PROJECT",
        project_value: str = "",
        tags_value: str = "",
        is_edit: bool = False,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("EDIT MEMORY" if is_edit else "NEW PERSISTENT MEMORY")
        self.resize(520, 400)
        self.setStyleSheet(
            "QDialog { background-color: #08101a; color: #e0f7fa; font-family: 'Segoe UI', Arial; }"
            "QLineEdit, QTextEdit, QComboBox { background-color: #0d1a29; border: 1px solid #1a4369; color: #e0f7fa; padding: 5px; }"
            "QPushButton { background-color: #0e2233; border: 1px solid #00e5ff; color: #00e5ff; padding: 6px 14px; font-weight: bold; }"
        )
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self.cmb_category = QComboBox()
        self.cmb_category.addItems(
            ["PROFILE", "PREFERENCE", "PROJECT", "EPISODIC", "TASK", "PROCEDURAL", "TEMPORARY", "RESTRICTED"]
        )
        idx = self.cmb_category.findText(category_value.upper())
        if idx >= 0:
            self.cmb_category.setCurrentIndex(idx)

        self.edt_title = QLineEdit(title_value)
        self.edt_project = QLineEdit(project_value)
        self.edt_tags = QLineEdit(tags_value)
        self.txt_content = QTextEdit(content_value)
        self.chk_confirm = QCheckBox("Mark as User-Confirmed Fact")
        self.chk_confirm.setChecked(True)
        self.chk_consent = QCheckBox("Explicit User Consent (required if RESTRICTED/sensitive)")

        form.addRow("Category:", self.cmb_category)
        form.addRow("Title:", self.edt_title)
        form.addRow("Project ID:", self.edt_project)
        form.addRow("Tags (comma):", self.edt_tags)
        form.addRow("Content:", self.txt_content)
        form.addRow("", self.chk_confirm)
        form.addRow("", self.chk_consent)
        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        btn_cancel = QPushButton("CANCEL")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("SAVE MEMORY")
        btn_ok.clicked.connect(self.accept)
        btns.addWidget(btn_cancel)
        btns.addWidget(btn_ok)
        layout.addLayout(btns)


class MemoryPanelDialog(QDialog):
    """Comprehensive Memory Management, Diagnostics, Notes, and Audit dialog."""

    def __init__(self, assistant, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.assistant = assistant
        self.memory_service = getattr(assistant, "memory_service", None)
        self.setWindowTitle("JARVIS // PERSISTENT MEMORY & KNOWLEDGE ENGINE")
        self.resize(980, 660)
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
            QLineEdit, QComboBox, QTextEdit {
                background-color: #0d1a29;
                border: 1px solid #1a4369;
                border-radius: 4px;
                color: #e0f7fa;
                padding: 5px 8px;
            }
            QPushButton {
                background-color: #0e2233;
                border: 1px solid #00e5ff;
                border-radius: 4px;
                color: #00e5ff;
                padding: 5px 10px;
                font-weight: bold;
            }
            QPushButton:hover { background-color: #143754; }
            QPushButton#dangerBtn { border-color: #ff5252; color: #ff5252; }
            QPushButton#dangerBtn:hover { background-color: #3e1616; }
            """
        )

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()

        # ---------------------------------------------------------------------
        # Tab 1: Structured Memories (Phase T9 Primary Dashboard)
        # ---------------------------------------------------------------------
        mem_tab = QWidget()
        mem_layout = QVBoxLayout(mem_tab)

        filter_bar = QHBoxLayout()
        self.mem_search_input = QLineEdit()
        self.mem_search_input.setPlaceholderText("Search memories semantically & lexically...")
        self.mem_search_input.textChanged.connect(self._refresh_structured_memories)
        filter_bar.addWidget(self.mem_search_input, stretch=2)

        self.cmb_cat_filter = QComboBox()
        self.cmb_cat_filter.addItems(
            ["ALL", "PROFILE", "PREFERENCE", "PROJECT", "EPISODIC", "TASK", "PROCEDURAL", "TEMPORARY", "RESTRICTED"]
        )
        self.cmb_cat_filter.currentTextChanged.connect(self._refresh_structured_memories)
        filter_bar.addWidget(self.cmb_cat_filter)

        self.edt_proj_filter = QLineEdit()
        self.edt_proj_filter.setPlaceholderText("Project ID...")
        self.edt_proj_filter.setFixedWidth(130)
        self.edt_proj_filter.textChanged.connect(self._refresh_structured_memories)
        filter_bar.addWidget(self.edt_proj_filter)

        self.chk_show_restricted = QCheckBox("Restricted")
        self.chk_show_restricted.stateChanged.connect(self._refresh_structured_memories)
        filter_bar.addWidget(self.chk_show_restricted)

        btn_add_mem = QPushButton("+ NEW")
        btn_add_mem.clicked.connect(self._add_structured_memory)
        filter_bar.addWidget(btn_add_mem)
        mem_layout.addLayout(filter_bar)

        splitter = QSplitter(Qt.Vertical)
        self.mem_table = QTableWidget(0, 7)
        self.mem_table.setHorizontalHeaderLabels(
            ["ID", "Category", "Title", "Provenance", "Conf", "Status", "Updated"]
        )
        self.mem_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.mem_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.mem_table.itemSelectionChanged.connect(self._on_memory_selected)
        splitter.addWidget(self.mem_table)

        detail_box = QWidget()
        detail_layout = QVBoxLayout(detail_box)
        self.mem_detail_view = QTextEdit()
        self.mem_detail_view.setReadOnly(True)
        self.mem_detail_view.setPlaceholderText("Select a memory record above to inspect full provenance, timestamps, version, and relations.")
        detail_layout.addWidget(self.mem_detail_view)

        actions_row = QHBoxLayout()
        for label, slot, obj_name in (
            ("CONFIRM", self._confirm_selected_memory, ""),
            ("REJECT", self._reject_selected_memory, ""),
            ("EDIT", self._edit_selected_memory, ""),
            ("ARCHIVE", self._archive_selected_memory, ""),
            ("DELETE", self._delete_selected_memory, "dangerBtn"),
            ("EXPORT JSON", self._export_memories, ""),
            ("IMPORT JSON", self._import_memories, ""),
        ):
            btn = QPushButton(label)
            if obj_name:
                btn.setObjectName(obj_name)
            btn.clicked.connect(slot)
            actions_row.addWidget(btn)
        actions_row.addStretch()
        detail_layout.addLayout(actions_row)
        splitter.addWidget(detail_box)
        splitter.setSizes([300, 220])
        mem_layout.addWidget(splitter)

        self.tabs.addTab(mem_tab, "Structured Memories")

        # ---------------------------------------------------------------------
        # Tab 2: Conflicts & Consolidation
        # ---------------------------------------------------------------------
        conf_tab = QWidget()
        conf_layout = QVBoxLayout(conf_tab)
        conf_top = QHBoxLayout()
        conf_top.addWidget(QLabel("Open Conflicting Facts & Consolidation:"))
        conf_top.addStretch()
        btn_consolidate = QPushButton("RUN CONSOLIDATION")
        btn_consolidate.clicked.connect(self._run_consolidation)
        conf_top.addWidget(btn_consolidate)
        conf_layout.addLayout(conf_top)

        self.conflicts_table = QTableWidget(0, 5)
        self.conflicts_table.setHorizontalHeaderLabels(
            ["Conflict ID", "Existing Memory", "Candidate", "Reason", "Status"]
        )
        self.conflicts_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.conflicts_table.setSelectionBehavior(QTableWidget.SelectRows)
        conf_layout.addWidget(self.conflicts_table)

        conf_btns = QHBoxLayout()
        for label, decision in (
            ("KEEP EXISTING", "KEEP_EXISTING"),
            ("ACCEPT CANDIDATE", "ACCEPT_CANDIDATE"),
            ("KEEP BOTH", "KEEP_BOTH"),
        ):
            b = QPushButton(label)
            b.clicked.connect(lambda _=False, d=decision: self._resolve_selected_conflict(d))
            conf_btns.addWidget(b)
        conf_btns.addStretch()
        conf_layout.addLayout(conf_btns)

        self.tabs.addTab(conf_tab, "Conflicts & Consolidation")

        # ---------------------------------------------------------------------
        # Tab 3: Diagnostics & Retention
        # ---------------------------------------------------------------------
        diag_tab = QWidget()
        diag_layout = QVBoxLayout(diag_tab)
        diag_top = QHBoxLayout()
        diag_top.addWidget(QLabel("Memory Statistics, Embedding Diagnostics & Retention:"))
        diag_top.addStretch()
        btn_ret = QPushButton("RUN RETENTION SWEEP")
        btn_ret.clicked.connect(self._run_retention)
        diag_top.addWidget(btn_ret)
        diag_layout.addLayout(diag_top)

        self.diag_text = QTextEdit()
        self.diag_text.setReadOnly(True)
        diag_layout.addWidget(self.diag_text)
        self.tabs.addTab(diag_tab, "Diagnostics & Stats")

        # ---------------------------------------------------------------------
        # Legacy Tabs 4-6 (Preserved backward compatibility)
        # ---------------------------------------------------------------------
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

        audit_widget = QWidget()
        audit_layout = QVBoxLayout(audit_widget)
        audit_layout.addWidget(QLabel("Security execution logs and confirmation audits:"))
        self.audit_table = QTableWidget(0, 5)
        self.audit_table.setHorizontalHeaderLabels(["Type", "Command", "Status", "Confirmed", "Time"])
        self.audit_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        audit_layout.addWidget(self.audit_table)
        self.tabs.addTab(audit_widget, "Security Audit Log")

        layout.addWidget(self.tabs)

    # -------------------------------------------------------------------------
    # Data Loading
    # -------------------------------------------------------------------------

    def _load_data(self) -> None:
        self._refresh_structured_memories()
        self._refresh_conflicts()
        self._refresh_diagnostics()
        self._search_notes("")

        history = self.assistant.memory.get_conversation_history(limit=50)
        self.conv_table.setRowCount(len(history))
        for row, item in enumerate(history):
            self.conv_table.setItem(row, 0, QTableWidgetItem(item["role"].upper()))
            self.conv_table.setItem(row, 1, QTableWidgetItem(item["content"][:100]))
            self.conv_table.setItem(row, 2, QTableWidgetItem(item["language"]))
            self.conv_table.setItem(row, 3, QTableWidgetItem(item["timestamp"][:19]))

        audits = self.assistant.memory.get_audit_logs(limit=50)
        self.audit_table.setRowCount(len(audits))
        for row, item in enumerate(audits):
            self.audit_table.setItem(row, 0, QTableWidgetItem(item["action_type"]))
            self.audit_table.setItem(row, 1, QTableWidgetItem(item["command"][:50]))
            self.audit_table.setItem(row, 2, QTableWidgetItem(item["status"]))
            self.audit_table.setItem(row, 3, QTableWidgetItem("YES" if item["confirmed_by_user"] else "NO"))
            self.audit_table.setItem(row, 4, QTableWidgetItem(item["timestamp"][:19]))

    def _refresh_structured_memories(self) -> None:
        if self.memory_service is None:
            self.mem_table.setRowCount(0)
            return
        from jarvis.memory.memory_provenance import format_provenance_badge
        from jarvis.memory.models import MemoryCategory, MemoryQuery

        q_text = self.mem_search_input.text().strip()
        cat_txt = self.cmb_cat_filter.currentText()
        cat = None if cat_txt == "ALL" else MemoryCategory(cat_txt)
        proj = self.edt_proj_filter.text().strip() or None
        inc_res = self.chk_show_restricted.isChecked()

        if q_text:
            scored, _ = self.memory_service.search(
                MemoryQuery(
                    text=q_text,
                    categories=[cat] if cat else None,
                    project_id=proj,
                    include_restricted=inc_res,
                    include_archived=True,
                    top_k=50,
                )
            )
            items = [s.record for s in scored]
        else:
            items = self.memory_service.list_memories(
                category=cat,
                project_id=proj,
                include_restricted=inc_res,
                limit=100,
            )

        self.mem_table.setRowCount(len(items))
        for row, rec in enumerate(items):
            self.mem_table.setItem(row, 0, QTableWidgetItem(rec.memory_id))
            self.mem_table.setItem(row, 1, QTableWidgetItem(rec.category.value))
            self.mem_table.setItem(row, 2, QTableWidgetItem(rec.title))
            self.mem_table.setItem(row, 3, QTableWidgetItem(format_provenance_badge(rec)))
            self.mem_table.setItem(row, 4, QTableWidgetItem(f"{rec.confidence:.2f}"))
            self.mem_table.setItem(row, 5, QTableWidgetItem(rec.status.value))
            self.mem_table.setItem(row, 6, QTableWidgetItem(rec.updated_at[:19]))
        if items:
            self.mem_table.selectRow(0)

    def _selected_memory_id(self) -> Optional[str]:
        row = self.mem_table.currentRow()
        if row < 0:
            return None
        item = self.mem_table.item(row, 0)
        return item.text().strip() if item else None

    def _on_memory_selected(self) -> None:
        mid = self._selected_memory_id()
        if not mid or self.memory_service is None:
            return
        try:
            rec = self.memory_service.get_memory(mid, touch_access=False)
            versions = self.memory_service.get_versions(mid)
            from jarvis.memory.memory_provenance import format_provenance_badge

            detail = (
                f"ID: {rec.memory_id} | Version: v{rec.version} (Versions stored: {len(versions)})\n"
                f"Category: {rec.category.value} | Status: {rec.status.value} | Privacy: {rec.privacy.value}\n"
                f"Provenance: {format_provenance_badge(rec)} | Confidence: {rec.confidence:.2f} | Confirmation: {rec.confirmation_status.value}\n"
                f"Source Ref: {rec.source_ref or 'N/A'} | Project: {rec.project_id or 'N/A'}\n"
                f"Created: {rec.created_at} | Updated: {rec.updated_at} | Expires: {rec.expires_at or 'None'}\n"
                f"Tags: {', '.join(rec.tags) or 'None'} | Related IDs: {', '.join(rec.related_memory_ids) or 'None'}\n"
                f"------------------------------------------------------------\n"
                f"{rec.content}"
            )
            self.mem_detail_view.setPlainText(detail)
        except Exception as exc:
            self.mem_detail_view.setPlainText(f"Unable to load details: {exc}")

    # -------------------------------------------------------------------------
    # Structured Memory Actions (via MemoryService only)
    # -------------------------------------------------------------------------

    def _add_structured_memory(self) -> None:
        if self.memory_service is None:
            return
        from jarvis.memory.models import MemoryCategory, SourceType

        dlg = MemoryEditorDialog(parent=self)
        if not dlg.exec():
            return
        cat = MemoryCategory(dlg.cmb_category.currentText())
        tags = [t.strip() for t in dlg.edt_tags.text().split(",") if t.strip()]
        confirmed = dlg.chk_confirm.isChecked()
        res = self.memory_service.remember(
            dlg.txt_content.toPlainText().strip(),
            title=dlg.edt_title.text().strip() or None,
            category=cat,
            project_id=dlg.edt_project.text().strip() or None,
            tags=tags or None,
            source="ui",
            source_type=SourceType.USER_CONFIRMED if confirmed else SourceType.EXPLICIT_USER_STATEMENT,
            confirm=confirmed,
            explicit_restricted_consent=dlg.chk_consent.isChecked(),
        )
        if not res.stored and res.rejected_reason:
            QMessageBox.warning(self, "Memory Policy Blocked", res.rejected_reason)
        elif res.conflict:
            QMessageBox.information(self, "Conflict Detected", res.conflict.reason)
        self._load_data()

    def _edit_selected_memory(self) -> None:
        mid = self._selected_memory_id()
        if not mid or self.memory_service is None:
            return
        rec = self.memory_service.get_memory(mid, touch_access=False)
        dlg = MemoryEditorDialog(
            title_value=rec.title,
            content_value=rec.content,
            category_value=rec.category.value,
            project_value=rec.project_id,
            tags_value=", ".join(rec.tags),
            is_edit=True,
            parent=self,
        )
        if not dlg.exec():
            return
        from jarvis.memory.models import MemoryCategory

        try:
            self.memory_service.update_memory(
                mid,
                title=dlg.edt_title.text().strip(),
                content=dlg.txt_content.toPlainText().strip(),
                category=MemoryCategory(dlg.cmb_category.currentText()),
                project_id=dlg.edt_project.text().strip(),
                tags=[t.strip() for t in dlg.edt_tags.text().split(",") if t.strip()],
                confirm_override=dlg.chk_confirm.isChecked(),
            )
            self._load_data()
        except Exception as exc:
            QMessageBox.warning(self, "Update Failed", str(exc))

    def _confirm_selected_memory(self) -> None:
        mid = self._selected_memory_id()
        if mid and self.memory_service:
            self.memory_service.confirm_memory(mid)
            self._load_data()

    def _reject_selected_memory(self) -> None:
        mid = self._selected_memory_id()
        if mid and self.memory_service:
            self.memory_service.reject_memory(mid)
            self._load_data()

    def _archive_selected_memory(self) -> None:
        mid = self._selected_memory_id()
        if mid and self.memory_service:
            self.memory_service.archive_memory(mid)
            self._load_data()

    def _delete_selected_memory(self) -> None:
        mid = self._selected_memory_id()
        if not mid or self.memory_service is None:
            return
        reply = QMessageBox.question(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete memory '{mid}' and its associated embeddings/history?",
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            self.memory_service.delete_memory(mid)
            self.mem_detail_view.clear()
            self._load_data()

    def _export_memories(self) -> None:
        if self.memory_service is None:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export Memories JSON", "jarvis_memories.json", "JSON (*.json)")
        if not path:
            return
        data = self.memory_service.export_memories(include_restricted=False)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(data)
        QMessageBox.information(self, "Export Complete", f"Memories exported to {path}.")

    def _import_memories(self) -> None:
        if self.memory_service is None:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import Memories JSON", "", "JSON (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fh:
                rep = self.memory_service.import_memories(fh.read())
            QMessageBox.information(
                self,
                "Import Summary",
                f"Imported: {rep.imported_count}\nSkipped duplicates: {rep.skipped_duplicates}\nRejected: {rep.rejected_count}",
            )
            self._load_data()
        except Exception as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    # -------------------------------------------------------------------------
    # Conflicts & Diagnostics
    # -------------------------------------------------------------------------

    def _refresh_conflicts(self) -> None:
        if self.memory_service is None:
            return
        conflicts = self.memory_service.list_conflicts(status="OPEN", limit=50)
        self.conflicts_table.setRowCount(len(conflicts))
        for row, c in enumerate(conflicts):
            self.conflicts_table.setItem(row, 0, QTableWidgetItem(c.conflict_id))
            self.conflicts_table.setItem(row, 1, QTableWidgetItem(c.existing_memory_id))
            self.conflicts_table.setItem(row, 2, QTableWidgetItem(f"{c.candidate_title}: {c.candidate_content[:60]}"))
            self.conflicts_table.setItem(row, 3, QTableWidgetItem(c.reason))
            self.conflicts_table.setItem(row, 4, QTableWidgetItem(c.status))

    def _resolve_selected_conflict(self, decision: str) -> None:
        row = self.conflicts_table.currentRow()
        if row < 0 or self.memory_service is None:
            return
        cid = self.conflicts_table.item(row, 0).text().strip()
        self.memory_service.resolve_conflict(cid, decision)
        self._load_data()

    def _run_consolidation(self) -> None:
        if self.memory_service is None:
            return
        rep = self.memory_service.consolidate()
        QMessageBox.information(
            self,
            "Consolidation Complete",
            f"Scanned: {rep.scanned_count}\nDuplicates superseded: {rep.duplicates_merged}\n"
            f"Relations linked: {rep.relations_linked}\nProject summaries updated: {rep.project_summaries_updated}",
        )
        self._load_data()

    def _run_retention(self) -> None:
        if self.memory_service is None:
            return
        res = self.memory_service.run_retention_sweep()
        QMessageBox.information(
            self,
            "Retention Sweep",
            f"Expired: {res.expired_count}\nArchived: {res.archived_count}\nEmbeddings pruned: {res.embeddings_pruned}",
        )
        self._load_data()

    def _refresh_diagnostics(self) -> None:
        if self.memory_service is None:
            return
        st = self.memory_service.get_statistics()
        used, last_diag = self.memory_service.get_last_used_memories()
        used_lines = "\n".join(
            f"  - [{s.record.memory_id}] {s.record.title} (score={s.total_score:.2f})"
            for s in used
        ) or "  None recorded in this session yet."
        self.diag_text.setPlainText(
            f"Total Memories: {st.total_memories}\n"
            f"Active: {st.active_memories} | Candidates: {st.candidate_memories} | Archived: {st.archived_memories} | Expired: {st.expired_memories}\n"
            f"Restricted: {st.restricted_memories} | Open Conflicts: {st.open_conflicts} | Stored Embeddings: {st.embedded_count}\n"
            f"Categories: {st.by_category}\n"
            f"Source Types: {st.by_source_type}\n"
            f"FTS5 Index Available: {st.fts_available}\n"
            f"Local Semantic Provider: {'READY (' + st.semantic_model + ')' if st.semantic_available else 'FALLBACK'}\n"
            f"Semantic Status Detail: {st.semantic_status_message}\n"
            f"\nLast Context Retrieval:\n{used_lines}\n"
        )

    # -------------------------------------------------------------------------
    # Legacy Notes, Conversations & Security Audits
    # -------------------------------------------------------------------------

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
