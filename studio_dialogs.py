"""Studio dialogs for Data Kitsu Tools: Batch Kitsu Update, Dry-Run Simulation,
Command Palette (Ctrl+K), and Studio Health & Bottleneck Radar.
"""
from __future__ import annotations

import csv
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSlider,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
import openrv_bridge
import qc_inspector
import shot_import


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


class SettingsDialog(QDialog):
    """Unified Settings dialog (Gear icon) for OpenRV, Copy Engine, Audio, Automation & OCR."""

    def __init__(self, current: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Settings")
        self.resize(560, 380)
        self._current = dict(current)

        lay = QVBoxLayout(self)
        tabs = QTabWidget()
        lay.addWidget(tabs, 1)

        # --- Tab 1: OpenRV & Playback ---
        rv_tab = QWidget()
        rv_form = QFormLayout(rv_tab)
        rv_row = QHBoxLayout()
        self.e_rv_exe = QLineEdit(str(current.get("openrv_exe") or ""))
        self.e_rv_exe.setPlaceholderText("Path to rv.exe / OpenRV executable")
        btn_rv_browse = QPushButton("Browse...")
        btn_rv_browse.clicked.connect(self._browse_rv)
        btn_rv_detect = QPushButton("Auto-Detect")
        btn_rv_detect.clicked.connect(self._detect_rv)
        btn_rv_test = QPushButton("Test")
        btn_rv_test.clicked.connect(self._test_rv)
        rv_row.addWidget(self.e_rv_exe, 1)
        rv_row.addWidget(btn_rv_detect)
        rv_row.addWidget(btn_rv_browse)
        rv_row.addWidget(btn_rv_test)

        self.spin_rv_fps = QDoubleSpinBox()
        self.spin_rv_fps.setRange(1.0, 120.0)
        self.spin_rv_fps.setDecimals(2)
        self.spin_rv_fps.setValue(float(current.get("rv_fps") or 24.0))

        self.cmb_dbl_action = QComboBox()
        self.cmb_dbl_action.addItem("Open in OpenRV", "openrv")
        self.cmb_dbl_action.addItem("QuickLook Preview (Space)", "quicklook")
        self.cmb_dbl_action.addItem("Open Source Folder", "source")
        dbl_val = str(current.get("double_click_action") or "openrv")
        idx_dbl = self.cmb_dbl_action.findData(dbl_val)
        if idx_dbl >= 0:
            self.cmb_dbl_action.setCurrentIndex(idx_dbl)

        rv_form.addRow("OpenRV Executable:", rv_row)
        rv_form.addRow("Default Playback FPS:", self.spin_rv_fps)
        rv_form.addRow("Double-Click Shot:", self.cmb_dbl_action)
        tabs.addTab(rv_tab, "OpenRV && Playback")

        # --- Tab 2: Copy Engine & Storage ---
        cp_tab = QWidget()
        cp_form = QFormLayout(cp_tab)

        self.chk_mirror = QCheckBox("Enable Multi-Destination Mirror (read once, write twice)")
        self.chk_mirror.setChecked(bool(current.get("mirror_enabled", False)))
        mir_row = QHBoxLayout()
        self.e_mirror = QLineEdit(str(current.get("mirror_to") or ""))
        self.e_mirror.setPlaceholderText("Second destination folder...")
        btn_mir = QPushButton("Browse...")
        btn_mir.clicked.connect(self._browse_mirror)
        mir_row.addWidget(self.e_mirror, 1)
        mir_row.addWidget(btn_mir)

        self.cmb_bw = QComboBox()
        for label, val in (
            ("Unlimited", 0.0),
            ("50 MB/s (Background)", 50.0),
            ("100 MB/s (1GbE Safe)", 100.0),
            ("250 MB/s", 250.0),
            ("500 MB/s", 500.0),
        ):
            self.cmb_bw.addItem(label, val)
        bw_val = float(current.get("bandwidth_mb_s") or 0.0)
        idx_bw = self.cmb_bw.findData(bw_val)
        if idx_bw >= 0:
            self.cmb_bw.setCurrentIndex(idx_bw)

        self.chk_skip_sys = QCheckBox("Skip OS metadata files (.DS_Store, Thumbs.db, ._*)")
        self.chk_skip_sys.setChecked(bool(current.get("skip_system", True)))

        self.chk_strict_fsync = QCheckBox("Strict fsync per file (slower, maximum power-loss safety)")
        self.chk_strict_fsync.setChecked(bool(current.get("strict_fsync", False)))

        cp_form.addRow(self.chk_mirror)
        cp_form.addRow("Mirror Folder:", mir_row)
        cp_form.addRow("Bandwidth Limit:", self.cmb_bw)
        cp_form.addRow(self.chk_skip_sys)
        cp_form.addRow(self.chk_strict_fsync)
        tabs.addTab(cp_tab, "Copy Engine && Storage")

        # --- Tab 3: Audio, Automation & OCR ---
        au_tab = QWidget()
        au_form = QFormLayout(au_tab)

        self.cmb_sound = QComboBox()
        self.cmb_sound.addItem("8-Bit Retro SFX", "8bit")
        self.cmb_sound.addItem("16-Bit Retro SFX", "16bit")
        self.cmb_sound.addItem("Muted (Off)", "off")
        sm_val = str(current.get("sound_mode") or "8bit")
        idx_sm = self.cmb_sound.findData(sm_val)
        if idx_sm >= 0:
            self.cmb_sound.setCurrentIndex(idx_sm)

        vol_row = QHBoxLayout()
        self.slider_vol = QSlider(Qt.Orientation.Horizontal)
        self.slider_vol.setRange(0, 100)
        self.slider_vol.setValue(int(current.get("sound_volume", 70)))
        self.lbl_vol = QLabel(f"{self.slider_vol.value()}%")
        self.slider_vol.valueChanged.connect(lambda v: self.lbl_vol.setText(f"{v}%"))
        vol_row.addWidget(self.slider_vol, 1)
        vol_row.addWidget(self.lbl_vol)

        self.chk_watch = QCheckBox("Watch COPY FROM every 5s and auto-rescan")
        self.chk_watch.setChecked(bool(current.get("watch_folder", False)))

        self.chk_auto_pub = QCheckBox("Auto-Scan & Copy when shots arrive from JKrender+ IPC")
        self.chk_auto_pub.setChecked(bool(current.get("auto_publish_ipc", False)))

        self.chk_auto_scan_add = QCheckBox("Auto-Scan when adding, pasting, or dropping shots")
        self.chk_auto_scan_add.setChecked(bool(current.get("auto_scan_on_add", False)))

        self.chk_quick_start = QCheckBox("Quick Start (skip confirmation popup when START is clicked)")
        self.chk_quick_start.setChecked(bool(current.get("quick_start", False)))

        self.chk_smart_dept = QCheckBox("Smart Dept Match (prep → Prepare, comp → Compositing)")
        self.chk_smart_dept.setChecked(bool(current.get("smart_dept_match", True)))

        self.e_gemini = QLineEdit(str(current.get("gemini_api_key") or ""))
        self.e_gemini.setEchoMode(QLineEdit.EchoMode.Password)
        self.e_gemini.setPlaceholderText("Optional Gemini API key for screenshot OCR")

        au_form.addRow("Sound Mode:", self.cmb_sound)
        au_form.addRow("Volume:", vol_row)
        au_form.addRow(self.chk_watch)
        au_form.addRow(self.chk_auto_pub)
        au_form.addRow(self.chk_auto_scan_add)
        au_form.addRow(self.chk_quick_start)
        au_form.addRow(self.chk_smart_dept)
        au_form.addRow("Gemini OCR Key:", self.e_gemini)
        tabs.addTab(au_tab, "Audio, Automation && OCR")

        btns = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _browse_rv(self):
        filt = "Executables (*.exe);;All Files (*)" if Path(".").anchor else "All Files (*)"
        path, _ = QFileDialog.getOpenFileName(self, "Select OpenRV Executable", self.e_rv_exe.text(), filt)
        if path:
            self.e_rv_exe.setText(path)

    def _detect_rv(self):
        found = openrv_bridge.discover_openrv_executables()
        if not found:
            QMessageBox.information(self, "OpenRV", "No OpenRV executable was found automatically.")
            return
        self.e_rv_exe.setText(found[0])

    def _test_rv(self):
        exe = self.e_rv_exe.text().strip()
        if not exe or not Path(exe).is_file():
            QMessageBox.warning(self, "OpenRV", "Please select a valid OpenRV executable first.")
            return
        QMessageBox.information(self, "OpenRV", f"OpenRV executable found:\n{exe}")

    def _browse_mirror(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Mirror Folder", self.e_mirror.text())
        if folder:
            self.e_mirror.setText(folder)

    def export_settings(self) -> dict:
        return {
            "openrv_exe": self.e_rv_exe.text().strip(),
            "rv_fps": float(self.spin_rv_fps.value()),
            "double_click_action": self.cmb_dbl_action.currentData() or "openrv",
            "mirror_enabled": self.chk_mirror.isChecked(),
            "mirror_to": self.e_mirror.text().strip(),
            "bandwidth_mb_s": float(self.cmb_bw.currentData() or 0.0),
            "skip_system": self.chk_skip_sys.isChecked(),
            "strict_fsync": self.chk_strict_fsync.isChecked(),
            "sound_mode": self.cmb_sound.currentData() or "8bit",
            "sound_volume": int(self.slider_vol.value()),
            "watch_folder": self.chk_watch.isChecked(),
            "auto_publish_ipc": self.chk_auto_pub.isChecked(),
            "auto_scan_on_add": self.chk_auto_scan_add.isChecked(),
            "quick_start": self.chk_quick_start.isChecked(),
            "smart_dept_match": self.chk_smart_dept.isChecked(),
            "gemini_api_key": self.e_gemini.text().strip(),
        }


class QuickLookDialog(QDialog):
    """Spacebar QuickLook popup showing First / Middle / Last frame thumbnails + metadata."""

    def __init__(self, shot_name: str, folder: Path, files: list[Path], parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"QuickLook — {shot_name}")
        self.resize(820, 380)
        lay = QVBoxLayout(self)

        thumbs_row = QHBoxLayout()
        thumbs_row.setSpacing(8)
        sorted_files = sorted((Path(f) for f in files if Path(f).is_file()), key=lambda p: p.name.lower())
        picks = []
        if sorted_files:
            picks = [
                ("First", sorted_files[0]),
                ("Middle", sorted_files[len(sorted_files) // 2]),
                ("Last", sorted_files[-1]),
            ]
        import tempfile
        with tempfile.TemporaryDirectory(prefix="dkt_ql_") as td:
            for idx_p, (tag, fpath) in enumerate(picks):
                box = QVBoxLayout()
                lbl_img = QLabel("No preview")
                lbl_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl_img.setFixedSize(250, 145)
                lbl_img.setStyleSheet("background: #17191d; border: 1px solid #353942;")
                jpg = shot_import.capture_first_frame_jpg([fpath], Path(td) / f"ql_{idx_p}.jpg")
                if jpg and jpg.is_file():
                    pm = QPixmap(str(jpg))
                    if not pm.isNull():
                        lbl_img.setPixmap(
                            pm.scaled(248, 143, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                        )
                lbl_cap = QLabel(f"{tag}: {fpath.name}")
                lbl_cap.setAlignment(Qt.AlignmentFlag.AlignCenter)
                lbl_cap.setStyleSheet("font-size: 11px; color: #b8bec8;")
                box.addWidget(lbl_img)
                box.addWidget(lbl_cap)
                thumbs_row.addLayout(box)
        lay.addLayout(thumbs_row)

        qc = qc_inspector.inspect_sequence_qc(sorted_files) if sorted_files else {"summary": "No files"}
        total_bytes = sum(f.stat().st_size for f in sorted_files if f.exists())
        mb = total_bytes / (1024 * 1024)
        info = QLabel(
            f"Folder: {folder}\n"
            f"Files: {len(sorted_files)}   |   Total Size: {mb:.1f} MB   |   QC: {qc.get('summary', 'OK')}"
        )
        info.setWordWrap(True)
        info.setStyleSheet("font-size: 12px; padding: 6px; background: #23252b; border-radius: 4px;")
        lay.addWidget(info)

        btn_close = QPushButton("Close (Space / Esc)")
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignRight)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Space:
            self.accept()
            return
        super().keyPressEvent(event)


class KitsuNotesDialog(QDialog):
    """View Kitsu task comments and post a quick status/comment update for a shot."""

    def __init__(
        self,
        shot_name: str,
        project_id: str,
        shot_id: str,
        kitsu_client,
        task_types: list[str],
        statuses: list[str],
        default_task: str = "Compositing",
        parent=None,
    ):
        super().__init__(parent)
        self.setWindowTitle(f"Kitsu Notes — {shot_name}")
        self.resize(620, 440)
        self._client = kitsu_client
        self._project_id = project_id
        self._shot_id = shot_id
        self._tt_by_name: dict[str, str] = {}
        self._tasks_by_tt_id: dict[str, dict] = {}
        self._status_by_id: dict[str, str] = {}
        self.updated_summary: str = ""

        lay = QVBoxLayout(self)

        top_row = QHBoxLayout()
        self.cmb_task = QComboBox()
        self.cmb_task.setEditable(True)
        for t in (task_types or ["Prepare", "Compositing", "Rendering"]):
            self.cmb_task.addItem(t)
        if default_task:
            idx = self.cmb_task.findText(default_task, Qt.MatchFlag.MatchFixedString)
            if idx >= 0:
                self.cmb_task.setCurrentIndex(idx)
        self.cmb_task.currentTextChanged.connect(self._load_comments)

        self.cmb_status = QComboBox()
        self.cmb_status.setEditable(True)
        for s in (statuses or ["WIP", "ĐợiCheck", "Approved"]):
            self.cmb_status.addItem(s)

        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._load_initial)

        top_row.addWidget(QLabel("Task:"))
        top_row.addWidget(self.cmb_task, 1)
        top_row.addWidget(QLabel("Status:"))
        top_row.addWidget(self.cmb_status, 1)
        top_row.addWidget(btn_refresh)
        lay.addLayout(top_row)

        self.notes_view = QPlainTextEdit()
        self.notes_view.setReadOnly(True)
        self.notes_view.setPlaceholderText("Loading Kitsu comments...")
        lay.addWidget(self.notes_view, 1)

        self.reply_edit = QPlainTextEdit()
        self.reply_edit.setPlaceholderText("Write a comment / note (optional if only changing status)...")
        self.reply_edit.setFixedHeight(76)
        lay.addWidget(self.reply_edit)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_post = QPushButton("Update Kitsu")
        self.btn_post.setStyleSheet("font-weight: bold;")
        self.btn_post.clicked.connect(self._post_update)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.reject)
        btns.addWidget(self.btn_post)
        btns.addWidget(btn_close)
        lay.addLayout(btns)

        self._load_initial()

    def _load_initial(self):
        try:
            tts = self._client.get_task_types(self._project_id)
            self._tt_by_name = {
                str(tt.get("name") or "").strip().lower(): str(tt["id"])
                for tt in tts
                if tt.get("id")
            }
            sts = self._client.get_task_statuses(self._project_id)
            self._status_by_id = {
                str(st["id"]): str(st.get("short_name") or st.get("name") or "")
                for st in sts
                if st.get("id")
            }
            tasks = self._client.get_shot_tasks(self._shot_id)
            self._tasks_by_tt_id = {
                str(t.get("task_type_id") or ""): t for t in tasks if t.get("task_type_id")
            }
            self._load_comments()
        except Exception as exc:
            self.notes_view.setPlainText(f"Failed to load Kitsu tasks: {exc}")

    def _load_comments(self):
        tt_name = self.cmb_task.currentText().strip().lower()
        tt_id = self._tt_by_name.get(tt_name, "")
        task = self._tasks_by_tt_id.get(tt_id)
        if not task:
            self.notes_view.setPlainText(f"No '{self.cmb_task.currentText().strip()}' task found on this shot.")
            return
        cur_st_id = str(task.get("task_status_id") or "")
        cur_st = self._status_by_id.get(cur_st_id, "")
        if cur_st:
            idx = self.cmb_status.findText(cur_st, Qt.MatchFlag.MatchFixedString)
            if idx >= 0:
                self.cmb_status.setCurrentIndex(idx)
        try:
            comments = self._client.get_task_comments(str(task["id"]), limit=15)
        except Exception as exc:
            self.notes_view.setPlainText(f"Failed to fetch comments: {exc}")
            return
        if not comments:
            self.notes_view.setPlainText(f"Current status: {cur_st or '—'}\n\n(No comments yet)")
            return
        lines = [f"Current status: {cur_st or '—'}", "-" * 50]
        for c in comments:
            ts = str(c.get("created_at") or "")[:16].replace("T", " ")
            person = c.get("person") or {}
            author = (
                f"{person.get('first_name', '')} {person.get('last_name', '')}".strip()
                or person.get("full_name")
                or "User"
            )
            st_obj = c.get("task_status") or {}
            st_lbl = st_obj.get("short_name") or st_obj.get("name") or ""
            text = str(c.get("text") or "").strip()
            header = f"[{ts}] {author}" + (f" -> {st_lbl}" if st_lbl else "")
            lines.append(header)
            if text:
                lines.append(f"  {text}")
            lines.append("")
        self.notes_view.setPlainText("\n".join(lines))

    def _post_update(self):
        task_col = self.cmb_task.currentText().strip()
        status_name = self.cmb_status.currentText().strip()
        text = self.reply_edit.toPlainText().strip()
        if not task_col or not status_name:
            QMessageBox.warning(self, "Kitsu Notes", "Task Column and Status are required.")
            return
        try:
            self._client.update_shot_task(
                project_id=self._project_id,
                shot_id=self._shot_id,
                task_type_name=task_col,
                status_name=status_name,
                comment=text,
            )
            self.updated_summary = f"{task_col}:{status_name}"
            self.reply_edit.clear()
            self._load_initial()
            QMessageBox.information(self, "Kitsu Notes", f"Updated {task_col} -> {status_name}")
        except Exception as exc:
            QMessageBox.warning(self, "Kitsu Update Failed", str(exc))


class DestCheckDialog(QDialog):
    """Compare source files vs destination files for one or more shots."""

    def __init__(self, rows: list[dict], parent=None):
        super().__init__(parent)
        self.setWindowTitle("Destination File Check")
        self.resize(880, 380)
        lay = QVBoxLayout(self)

        table = QTableWidget(len(rows), 6)
        table.setHorizontalHeaderLabels(
            ["Shot", "Source Files", "Dest Files", "Size Match", "QC Health", "Destination Path"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 160)
        table.setColumnWidth(1, 90)
        table.setColumnWidth(2, 90)
        table.setColumnWidth(3, 120)
        table.setColumnWidth(4, 150)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)

        for r, item in enumerate(rows):
            table.setItem(r, 0, QTableWidgetItem(str(item.get("shot", ""))))
            table.setItem(r, 1, QTableWidgetItem(str(item.get("src_count", 0))))
            table.setItem(r, 2, QTableWidgetItem(str(item.get("dst_count", 0))))
            sz_item = QTableWidgetItem(str(item.get("size_note", "")))
            if not item.get("ok", False):
                sz_item.setForeground(Qt.GlobalColor.yellow)
            table.setItem(r, 3, sz_item)
            table.setItem(r, 4, QTableWidgetItem(str(item.get("qc", "OK"))))
            table.setItem(r, 5, QTableWidgetItem(str(item.get("dest", ""))))

        lay.addWidget(table, 1)
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        lay.addWidget(btn_close, 0, Qt.AlignmentFlag.AlignRight)
