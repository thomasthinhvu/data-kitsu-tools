"""Studio dialogs for Data Kitsu Tools: Batch Kitsu Update, Dry-Run Simulation,
Command Palette (Ctrl+K), and Studio Health & Bottleneck Radar.
"""
from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)


class BatchKitsuUpdateDialog(QDialog):
    """Prompt for Task Type, Status, and optional Comment to batch-update selected Kitsu shots."""

    def __init__(
        self,
        shot_count: int,
        task_types: list[str],
        statuses: list[str],
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(f"Batch Update Kitsu ({shot_count} shot(s))")
        self.resize(420, 240)

        lay = QVBoxLayout(self)
        form = QFormLayout()

        self.cmb_task = QComboBox()
        self.cmb_task.setEditable(True)
        for t in (task_types or ["Prepare", "Compositing", "Rendering"]):
            self.cmb_task.addItem(t)

        self.cmb_status = QComboBox()
        self.cmb_status.setEditable(True)
        st_list = list(statuses or ["WIP", "ĐợiCheck", "Approved"])
        if not any(s.lower() == "approved" for s in st_list):
            st_list.append("Approved")
        for s in st_list:
            self.cmb_status.addItem(s)

        self.comment_edit = QPlainTextEdit()
        self.comment_edit.setPlaceholderText("Optional comment posted to every selected shot...")
        self.comment_edit.setFixedHeight(72)

        form.addRow("Task Column:", self.cmb_task)
        form.addRow("Target Status:", self.cmb_status)
        form.addRow("Comment:", self.comment_edit)
        lay.addLayout(form)

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def values(self) -> tuple[str, str, str]:
        return (
            self.cmb_task.currentText().strip(),
            self.cmb_status.currentText().strip(),
            self.comment_edit.toPlainText().strip(),
        )


class DryRunDialog(QDialog):
    """Preview planned copy operations, disk space, mirror paths, and Kitsu updates without writing."""

    def __init__(self, rows: list[dict], summary_text: str, kitsu_summary: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Dry-Run Simulation (No Files Modified)")
        self.resize(940, 480)
        self.start_requested = False

        lay = QVBoxLayout(self)
        lbl = QLabel(summary_text)
        lbl.setStyleSheet("font-weight: bold; font-size: 12px;")
        lay.addWidget(lbl)

        if kitsu_summary:
            klbl = QLabel(kitsu_summary)
            klbl.setStyleSheet("color: #5cd67d; font-size: 11px;")
            lay.addWidget(klbl)

        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(["Shot", "Files", "Size", "Destination", "Notes / Warnings"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 170)
        table.setColumnWidth(1, 65)
        table.setColumnWidth(2, 85)
        table.setColumnWidth(3, 330)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        for r, item in enumerate(rows):
            table.setItem(r, 0, QTableWidgetItem(item["shot"]))
            table.setItem(r, 1, QTableWidgetItem(str(item["files"])))
            table.setItem(r, 2, QTableWidgetItem(item["size"]))
            table.setItem(r, 3, QTableWidgetItem(item["dest"]))
            note_item = QTableWidgetItem(item["note"])
            if item.get("warn"):
                note_item.setForeground(Qt.GlobalColor.yellow)
            table.setItem(r, 4, note_item)
        lay.addWidget(table, 1)

        btns = QHBoxLayout()
        btns.addStretch(1)
        btn_run = QPushButton("Proceed to START")
        btn_run.setStyleSheet("font-weight: bold;")
        btn_run.clicked.connect(self._on_proceed)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(btn_run)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

    def _on_proceed(self):
        self.start_requested = True
        self.accept()


class CommandPaletteDialog(QDialog):
    """Ctrl+K quick command & shot jumper palette."""

    def __init__(self, entries: list[tuple[str, str, object]], parent=None):
        """entries: list of (label, category, callback)."""
        super().__init__(parent)
        self.setWindowTitle("Command Palette (Ctrl+K)")
        self.resize(520, 360)
        self._entries = entries
        self.chosen_callback = None

        lay = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Type a command or shot name...")
        self.search.textChanged.connect(self._refilter)
        lay.addWidget(self.search)

        self.list_widget = QListWidget()
        self.list_widget.itemActivated.connect(self._activate)
        lay.addWidget(self.list_widget, 1)

        self._refilter("")
        self.search.setFocus()

    def _refilter(self, text: str):
        needle = text.strip().lower()
        self.list_widget.clear()
        for label, category, cb in self._entries:
            if needle and needle not in label.lower() and needle not in category.lower():
                continue
            it = QListWidgetItem(f"[{category}]  {label}")
            it.setData(Qt.ItemDataRole.UserRole, cb)
            self.list_widget.addItem(it)
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(0)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            cur = self.list_widget.currentItem()
            if cur is not None:
                self._activate(cur)
                return
        elif event.key() == Qt.Key.Key_Down and self.search.hasFocus():
            self.list_widget.setFocus()
        super().keyPressEvent(event)

    def _activate(self, item: QListWidgetItem):
        self.chosen_callback = item.data(Qt.ItemDataRole.UserRole)
        self.accept()


class StudioHealthDialog(QDialog):
    """Studio Health & Bottleneck Radar: shot readiness & historical transfer throughput."""

    def __init__(self, shots: list, history_csv: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Studio Health & Bottleneck Radar")
        self.resize(740, 440)
        lay = QVBoxLayout(self)

        # Shot readiness breakdown
        total = len(shots)
        ready = mismatch = missing = done = error = 0
        for s in shots:
            if s.state == "done":
                done += 1
            elif s.state == "error":
                error += 1
            elif s.scan is None or s.scan.found == 0:
                missing += 1
            elif s.frames is not None and s.scan.found != s.frames and not s.force_copy:
                mismatch += 1
            else:
                ready += 1

        lbl_shots = QLabel(
            f"Current Shot List ({total} total):  "
            f"Ready={ready}  |  Done={done}  |  Mismatch={mismatch}  |  Missing={missing}  |  Error={error}"
        )
        lbl_shots.setStyleSheet("font-weight: bold; font-size: 12px;")
        lay.addWidget(lbl_shots)

        # Historical runs table
        runs: list[dict] = []
        if history_csv.is_file():
            try:
                with open(history_csv, "r", encoding="utf-8") as f:
                    runs = list(csv.DictReader(f))
            except OSError:
                runs = []

        total_gb = sum(float(r.get("gb") or 0) for r in runs)
        avg_rates = [float(r.get("avg_mb_s") or 0) for r in runs if float(r.get("avg_mb_s") or 0) > 0]
        mean_rate = sum(avg_rates) / len(avg_rates) if avg_rates else 0.0
        peak_rate = max((float(r.get("peak_mb_s") or 0) for r in runs), default=0.0)

        lbl_hist = QLabel(
            f"Transfer History ({len(runs)} runs):  "
            f"Total Moved={total_gb:.2f} GB  |  Mean Speed={mean_rate:.1f} MB/s  |  Peak={peak_rate:.1f} MB/s"
        )
        lbl_hist.setStyleSheet("color: #3aa0ff; font-size: 11px;")
        lay.addWidget(lbl_hist)

        recent = list(reversed(runs[-30:]))
        table = QTableWidget(len(recent), 7)
        table.setHorizontalHeaderLabels(
            ["Start", "Outcome", "Mode", "Files", "Errors", "GB", "Avg MB/s"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for r, row in enumerate(recent):
            for c, key in enumerate(("start", "outcome", "mode", "files", "errors", "gb", "avg_mb_s")):
                table.setItem(r, c, QTableWidgetItem(str(row.get(key, ""))))
        lay.addWidget(table, 1)

        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignRight)
