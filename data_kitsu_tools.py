#!/usr/bin/env python3
"""
Data Kitsu Tools
================
Copy VFX shot data (EXR, DPX, MOV, TIF, PNG, JPG sequences) listed in a
Kitsu CSV export from a source tree into a destination tree.

LOCAL   : copy the shot folders (and their PLxx variants) from COPY FROM to
          PASTE TO, keeping the folder structure of the source.
PUBLISH : copy only the highest vNN version of each shot into
          PASTE TO/<YYMMDD>/<shot folder> (the date folder is optional).

Requires Python 3.9+ and PySide6. Runs on Windows, macOS and Linux.
"""
from __future__ import annotations

import csv
import difflib
import json
import logging
from logging.handlers import RotatingFileHandler
import datetime as dt
import io
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import (QByteArray, QPointF, QSize, QStandardPaths, Qt, QStringListModel,
                            QThread, QTimer, QUrl, Signal)
from PySide6.QtGui import (QBrush, QColor, QDesktopServices, QIcon, QImage, QKeySequence,
                           QPainter, QPalette, QPen, QShortcut, QTextCharFormat,
                           QPixmap, QPolygonF, QTextCursor)
from PySide6.QtWidgets import QFrame
from PySide6.QtWidgets import QTabWidget, QTextBrowser
import copy_engine
import kitsu_client
import openrv_bridge
import profile_manager
import qc_inspector
import retro_sfx
import shot_import
import studio_dialogs
import updater  # stdlib helper next to this file: GitHub version check and update
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog,
    QGridLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QRadioButton, QScrollArea, QSlider, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget,
    QTreeWidgetItem, QVBoxLayout, QWidget, QWidgetAction, QMenu, QInputDialog, QDialog,
    QToolButton, QSpinBox, QCompleter,
)

APP_NAME = "Data Kitsu Tools"
APP_VERSION = "2.12"
WINDOWS_PATH_LIMIT = 250        # warn above this destination path length (Windows MAX_PATH is 260)
PATH_HISTORY_MAX = 10          # recent COPY FROM / PASTE TO paths kept (shared)
WALLET_BSC = "0x5517244f04a4b769224f1489cd41d3b70171161d"
AUTHOR = "Thomas Thinh Vu"
DONATE_QR = Path(__file__).resolve().parent / "assets" / "donate_qr.png"
# (kind for the icon, text shown, link opened)
CONTACTS = [
    ("artstation", "https://thomasvfx.artstation.com/", "https://thomasvfx.artstation.com/"),
    ("linkedin", "https://www.linkedin.com/in/thinh-vu-376534106/",
     "https://www.linkedin.com/in/thinh-vu-376534106/"),
    ("facebook", "https://www.facebook.com/thinhvuvfx/", "https://www.facebook.com/thinhvuvfx/"),
    ("gmail", "thomasvuvfx@gmail.com", "mailto:thomasvuvfx@gmail.com"),
]
BRAND_COLORS = {"artstation": "#13aff0", "linkedin": "#0a66c2",
                "facebook": "#1877f2", "gmail": "#ea4335"}
BRAND_LETTERS = {"artstation": "A", "linkedin": "in", "facebook": "f"}

BUFFER_SIZE = 8 * 1024 * 1024   # 8 MB chunks: fewer, larger I/O calls
MAX_WORKERS = 4                 # parallel file copies per shot

MODE_LOCAL = "LOCAL"
MODE_PUBLISH = "PUBLISH"

FILE_TYPES = {
    "EXR": (".exr",),
    "DPX": (".dpx",),
    "MOV": (".mov",),
    "TIF/TIFF": (".tif", ".tiff"),
    "PNG": (".png",),
    "JPG": (".jpg", ".jpeg"),
}
LOCAL_TYPE_KEYS = ("EXR", "DPX", "MOV", "TIF/TIFF", "PNG", "JPG")
PUBLISH_TYPE_KEYS = ("EXR", "DPX", "MOV")

SYSTEM_NAMES = {".ds_store", "thumbs.db", "desktop.ini"}
VARIANT_RE = re.compile(r"_(PL\d+)$", re.IGNORECASE)
VERSION_RE = re.compile(r"_v(\d+)$", re.IGNORECASE)
FRAME_RE = re.compile(r"(\d+)\.[^.]+$")
MAX_GAP_RANGE = 100000          # ignore frame gap checks on absurd ranges

# Row colours
C_YELLOW = "#f5d000"
C_RED = "#ff4d4d"
C_BLUE = "#3aa0ff"
C_GREY = "#8a8f98"
C_ORANGE = "#ff9f43"

COLUMNS = 7
# SHOTS LIST columns
COL_NO, COL_SEQ, COL_NAME, COL_VERSION, COL_FRAMES, COL_KITSU, COL_STATUS = range(7)
ROLE_INDEX = int(Qt.ItemDataRole.UserRole) + 1   # shot index stored on top rows
ROLE_PATH = int(Qt.ItemDataRole.UserRole) + 2    # folder path stored on variant rows


def session_file() -> Path:
    """Per-user session file. Windows: %APPDATA%, macOS: ~/Library/Application Support,
    Linux: ~/.local/share (the Qt AppDataLocation for the app name)."""
    base = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppDataLocation)
    root = Path(base) if base else Path.home() / ".data-kitsu-tools"
    return root / "session.json"


# ----------------------------------------------------------------------------
# Data model
# ----------------------------------------------------------------------------
@dataclass
class Unit:
    """One folder that gets copied for a shot (a PL variant or a version)."""
    path: Path
    label: str
    found: int                      # files directly inside the best folder
    gaps: list                      # missing frame numbers
    copy_files: list                # every file to copy (recursive)


@dataclass
class ScanResult:
    mode: str
    units: list
    found: int
    version_text: str
    missing: list
    copied: bool = False            # every file already exists at the destination
    dest: str = ""                  # destination folder that holds the copy
    source: str = ""                # COPY FROM folder that was searched
    hint: str = ""                  # near-miss or parent-folder suggestion when not found
    suggested_folders: list = field(default_factory=list)
    qc_summary: str = ""
    qc_healthy: bool = True
    duplicate_warning: str = ""


@dataclass
class Shot:
    name: str
    frames: int | None              # None = the CSV has no Frames value for this shot
    scan: ScanResult | None = None
    state: str = "new"              # new | scanned | copying | done | partial | error
    done: int = 0
    force_overwrite: bool = False   # set after STOP so the next run overwrites
    force_copy: bool = False        # user chose "Force copy": copy despite a frame mismatch, overwrite
    seq: str = ""                   # Sequence column of the CSV (shown in the SEQ column)
    kitsu_id: str = ""              # Kitsu shot ID when imported from Kitsu
    dept: str = ""                  # "" | "prep" | "comp" when split by department
    kitsu_summary: str = ""         # Short Kitsu task status summary (e.g. Comp:ĐợiCheck)
    hint_version: str = ""          # Version hint (e.g. from pasted Nuke Write node) before SCAN


def frames_text(frames) -> str:
    return "?" if frames is None else str(frames)


def frames_match(found: int, frames) -> bool:
    """True when the file count fits the CSV. Without a CSV count, any count fits."""
    return frames is None or found == frames


# ----------------------------------------------------------------------------
# File-system helpers (pure functions, no GUI)
# ----------------------------------------------------------------------------
class _Stopped(Exception):
    """Raised inside copy_file when the user pressed STOP."""


def is_system_name(name: str) -> bool:
    """True for OS metadata (macOS AppleDouble '._' files, .DS_Store, Thumbs.db...)."""
    return name.startswith("._") or name.lower() in SYSTEM_NAMES


def direct_files(folder: Path, exts, skip_system: bool) -> list:
    """Files directly inside folder (not recursive), filtered by extension."""
    result = []
    try:
        with os.scandir(folder) as it:
            for entry in it:
                if skip_system and is_system_name(entry.name):
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                if exts and os.path.splitext(entry.name)[1].lower() not in exts:
                    continue
                result.append(Path(entry.path))
    except OSError:
        pass
    return sorted(result)


def tree_files(folder: Path, exts, skip_system: bool) -> list:
    """Every matching file under folder, recursively."""
    result = []
    for dirpath, dirnames, filenames in os.walk(folder):
        if skip_system:
            dirnames[:] = [d for d in dirnames if not is_system_name(d)]
        for fname in filenames:
            if skip_system and is_system_name(fname):
                continue
            if exts and os.path.splitext(fname)[1].lower() not in exts:
                continue
            result.append(Path(dirpath) / fname)
    return sorted(result)


REEL_TOKEN_RE = re.compile(r"^r\d+$")          # reel tag such as R1 (lower-cased)
NUMBER_TOKEN_RE = re.compile(r"^(\d+)(\.\d+)?([a-z]?)$")


def name_tokens(name: str, keep_reel: bool = True, strict: bool = False) -> tuple:
    """Split a shot or folder name into tokens that can be compared.

    - "-" and "_" both separate tokens: "010-add02" -> ("10", "add02")
    - strict=False: numbers lose their leading zeros ("010" == "10")
    - strict=True: numbers keep their zeros ("050" != "0050"), used first so that
      two shots written differently in the same CSV never swap folders
    - a single letter after a number is merged: "01 A" / "01_A" -> "1a"
    - keep_reel=False drops the reel tag in position 1 (HHCC_R1_SC04_020 -> HHCC_SC04_020)
    """
    raw = [t for t in re.split(r"[_\-\s]+", name.strip().casefold()) if t]
    tokens = []
    for i, tok in enumerate(raw):
        if i == 1 and not keep_reel and REEL_TOKEN_RE.match(tok) and raw[0].isalpha():
            continue
        m = NUMBER_TOKEN_RE.match(tok)
        if m and not strict:
            tok = str(int(m.group(1))) + (m.group(2) or "") + m.group(3)
        if len(tok) == 1 and tok.isalpha() and tokens and re.fullmatch(r"\d+(\.\d+)?", tokens[-1]):
            tokens[-1] += tok                   # "10" + "a" -> "10a"
            continue
        tokens.append(tok)
    return tuple(tokens)


class ShotIndex:
    """Looks up which shot names a folder belongs to, using the naming rules above.

    A folder belongs to a shot when the shot's tokens are the first tokens of the
    folder name. Rules, in order:
    - the reel tag is compared first; without it, the shot must be the only one
      with that key (HHCC_R1_010 and HHCC_R2_010 both exist, so a folder with no reel
      tag matches nothing)
    - the longest match wins: HHCC_SC07_010_PL01 goes to HHCC_SC07_010_PL01 when
      that shot is in the CSV, and to HHCC_SC07_010 otherwise
    - exact spelling (zeros kept) beats the normalised spelling at the same length
    """

    def __init__(self, names):
        self.tables = {}
        for strict in (True, False):
            for keep_reel in (True, False):
                table = {}
                for name in names:
                    table.setdefault(name_tokens(name, keep_reel, strict), []).append(name)
                self.tables[(strict, keep_reel)] = table

    def match_folder(self, folder_name: str) -> list:
        hits = []                           # (token count, exact spelling, shot name)
        for strict in (True, False):
            for keep_reel in (True, False):
                tokens = name_tokens(folder_name, keep_reel, strict)
                table = self.tables[(strict, keep_reel)]
                for k in range(1, len(tokens) + 1):
                    found = table.get(tokens[:k])
                    if not found or (not keep_reel and len(found) != 1):
                        continue
                    hits.extend((k, strict, shot) for shot in found)
        if not hits:
            return []
        best = max((k, strict) for k, strict, _ in hits)
        return sorted({shot for k, strict, shot in hits if (k, strict) == best})


def folder_matches(folder_name: str, shot_name: str) -> bool:
    """True when a folder belongs to a shot (checked on its own, no other shots)."""
    return bool(ShotIndex([shot_name]).match_folder(folder_name))


def _scan_source_with_dirs(copy_from: Path, names) -> tuple[dict, list[Path]]:
    """Walk the source tree once and return ({shot name: [matching folders]}, all_dirs)."""
    names = list(dict.fromkeys(names))
    index = ShotIndex(names)
    matches = {n: [] for n in names}
    all_dirs: list[Path] = []
    for dirpath, dirnames, _ in os.walk(copy_from):
        dirnames[:] = [d for d in dirnames if not is_system_name(d)]
        for d in dirnames:
            full = Path(dirpath) / d
            all_dirs.append(full)
            for shot in index.match_folder(d):
                matches[shot].append(full)
    return matches, all_dirs


def scan_source(copy_from: Path, names) -> dict:
    """Walk the source tree once and return {shot name: [matching folders]}."""
    matches, _ = _scan_source_with_dirs(copy_from, names)
    return matches


def find_shot_hints(
    missing_names: list[str], copy_from: Path, all_dirs: list[Path]
) -> tuple[dict[str, str], dict[str, list[str]]]:
    """Suggest near-miss folder names in COPY FROM or matches in the parent folder."""
    if not missing_names:
        return {}, {}
    hints: dict[str, str] = {}
    suggested_paths: dict[str, list[str]] = {}

    # 1. Near-miss folder names inside COPY FROM (handles typos like TLR vs TRL)
    by_lower: dict[str, Path] = {}
    for p in all_dirs:
        low = p.name.casefold()
        if low not in by_lower:
            by_lower[low] = p
    dir_keys = list(by_lower.keys())

    still_missing: list[str] = []
    for name in missing_names:
        close = difflib.get_close_matches(name.casefold(), dir_keys, n=2, cutoff=0.72)
        if close:
            suggestions = ", ".join(f"{by_lower[k].name} ({by_lower[k]})" for k in close)
            hints[name] = f"Did you mean: {suggestions}?"
            suggested_paths[name] = [str(by_lower[k]) for k in close]
        else:
            still_missing.append(name)

    # 2. Check parent folder (shallow 2-level walk, skipping copy_from itself)
    parent = copy_from.parent
    if still_missing and parent != copy_from and parent.is_dir():
        idx = ShotIndex(still_missing)
        base_depth = len(parent.parts)
        for dirpath, dirnames, _ in os.walk(parent):
            cur = Path(dirpath)
            if cur == copy_from or copy_from in cur.parents:
                dirnames[:] = []
                continue
            if len(cur.parts) - base_depth >= 2:
                dirnames[:] = []
            else:
                dirnames[:] = [
                    d for d in dirnames
                    if not is_system_name(d) and (cur / d) != copy_from
                ]
            for d in dirnames:
                for shot in idx.match_folder(d):
                    if shot not in hints:
                        hints[shot] = f"Found in parent folder: {cur / d} (try COPY FROM = {parent})"
                        suggested_paths[shot] = [str(cur / d)]
    return hints, suggested_paths


def find_first_folder(root: Path, name: str, names=None):
    """Return the first folder under root that belongs to a shot (used for previews)."""
    index = ShotIndex(names or [name])
    for dirpath, dirnames, _ in os.walk(root):
        dirnames[:] = [d for d in dirnames if not is_system_name(d)]
        for d in dirnames:
            if name in index.match_folder(d):
                return Path(dirpath) / d
    return None


def latest_version(paths):
    """Folder with the highest _vNN suffix, or (None, -1)."""
    best, best_v = None, -1
    for p in paths:
        m = VERSION_RE.search(p.name)
        if m and int(m.group(1)) > best_v:
            best, best_v = p, int(m.group(1))
    return best, best_v


def unit_label(folder: Path, shot_name: str = "") -> str:
    """Short label for the Version column: PL01, v06, -add02 or base."""
    name = folder.name
    m = VARIANT_RE.search(name)
    if m:
        return m.group(1).upper()
    m = VERSION_RE.search(name)
    if m:
        return f"v{int(m.group(1)):02d}"
    if "-" in name:
        return name.rsplit("-", 1)[1]
    return "base"


def frame_gaps(files) -> list:
    """Frame numbers missing between the first and last frame of a sequence."""
    numbers = set()
    for f in files:
        m = FRAME_RE.search(f.name)
        if m:
            numbers.add(int(m.group(1)))
    if len(numbers) < 2:
        return []
    lo, hi = min(numbers), max(numbers)
    if hi - lo > MAX_GAP_RANGE:
        return []
    return [n for n in range(lo, hi + 1) if n not in numbers]


def analyze_shot(name: str, matched, mode: str, exts, skip_system: bool) -> ScanResult:
    """Turn the matched folders of one shot into a ScanResult."""
    direct = {d: direct_files(d, exts, skip_system) for d in matched}

    if mode == MODE_PUBLISH:
        best, _ = latest_version(matched)
        if best is None:
            return ScanResult(mode, [], 0, "-", [])
        files = direct[best]
        unit = Unit(best, unit_label(best, name), len(files), frame_gaps(files),
                    tree_files(best, exts, skip_system))
        return ScanResult(mode, [unit], unit.found, unit.label, unit.gaps)

    # LOCAL: every top-most matched folder is one unit (PL variants, plain folders)
    matched_set = set(matched)
    tops = [p for p in matched if not any(a in matched_set for a in p.parents)]
    units = []
    for top in sorted(tops, key=lambda p: p.name):
        inside = [d for d in matched if d == top or top in d.parents]
        best = max(inside, key=lambda d: len(direct[d]))
        units.append(Unit(top, unit_label(top, name), len(direct[best]),
                          frame_gaps(direct[best]), tree_files(top, exts, skip_system)))
    if not units:
        return ScanResult(mode, [], 0, "-", [])
    best_unit = max(units, key=lambda u: u.found)
    labels = []
    for u in units:
        if u.label not in labels:
            labels.append(u.label)
    return ScanResult(mode, units, best_unit.found, ", ".join(labels), best_unit.gaps)


_DEPT_PREP_RE = re.compile(r"(?:^|[_\-\s])prep(?:[_\-\s]|$)", re.IGNORECASE)
_DEPT_COMP_RE = re.compile(r"(?:^|[_\-\s])comp(?:[_\-\s]|$)", re.IGNORECASE)


def detect_folder_dept(folder_name: str) -> str:
    """Return 'prep', 'comp', or '' based on department token in folder name."""
    if _DEPT_PREP_RE.search(folder_name):
        return "prep"
    if _DEPT_COMP_RE.search(folder_name):
        return "comp"
    return ""


def _with_dept_suffix(version_text: str, dept: str) -> str:
    if not dept or not version_text or version_text == "-":
        return version_text
    tag = f"-{dept}"
    if version_text.endswith(tag):
        return version_text
    return f"{version_text}{tag}"


def _analyze_publish_group(
    name: str,
    matched: list[Path],
    exts,
    skip_system: bool,
    dept: str = "",
) -> list[tuple[str, ScanResult]]:
    """Analyze a PUBLISH group; if highest _vNN appears in multiple locations, emit all of them flagged."""
    best, best_v = latest_version(matched)
    if best is None:
        return [(dept, ScanResult(MODE_PUBLISH, [], 0, "-", []))]

    same_ver_dirs = sorted(
        {
            p: p for p in matched
            if (m := VERSION_RE.search(p.name)) and int(m.group(1)) == best_v
        }.values(),
        key=lambda p: str(p).lower(),
    )
    if len(same_ver_dirs) <= 1:
        res = analyze_shot(name, matched, MODE_PUBLISH, exts, skip_system)
        res.version_text = _with_dept_suffix(res.version_text, dept)
        return [(dept, res)]

    out: list[tuple[str, ScanResult]] = []
    warn = (
        f"Duplicate v{best_v:02d}"
        + (f"-{dept}" if dept else "")
        + f" found in {len(same_ver_dirs)} different locations (possible wrong render path)"
    )
    for idx_d, d in enumerate(same_ver_dirs, start=1):
        files = direct_files(d, exts, skip_system)
        lbl = _with_dept_suffix(unit_label(d, name), dept)
        unit = Unit(d, lbl, len(files), frame_gaps(files), tree_files(d, exts, skip_system))
        res = ScanResult(
            MODE_PUBLISH,
            [unit],
            unit.found,
            f"{lbl} (dup {idx_d}/{len(same_ver_dirs)})",
            unit.gaps,
            duplicate_warning=warn,
        )
        out.append((dept, res))
    return out


def analyze_shot_by_dept(
    name: str,
    matched: list[Path],
    mode: str,
    exts,
    skip_system: bool,
    dept_filter: str = "",
) -> list[tuple[str, ScanResult]]:
    """Analyze a shot's matched folders, splitting into (prep, comp) and flagging duplicate locations."""
    if dept_filter:
        subset = [p for p in matched if detect_folder_dept(p.name) == dept_filter]
        if mode == MODE_PUBLISH:
            return _analyze_publish_group(name, subset or matched, exts, skip_system, dept=dept_filter)
        res = analyze_shot(name, subset or matched, mode, exts, skip_system)
        res.version_text = _with_dept_suffix(res.version_text, dept_filter)
        return [(dept_filter, res)]

    prep_dirs = [p for p in matched if detect_folder_dept(p.name) == "prep"]
    comp_dirs = [p for p in matched if detect_folder_dept(p.name) == "comp"]
    if prep_dirs and comp_dirs:
        if mode == MODE_PUBLISH:
            prep_entries = _analyze_publish_group(name, prep_dirs, exts, skip_system, dept="prep")
            comp_entries = _analyze_publish_group(name, comp_dirs, exts, skip_system, dept="comp")
            if any(r.found > 0 for _, r in prep_entries) and any(r.found > 0 for _, r in comp_entries):
                return prep_entries + comp_entries
        else:
            res_prep = analyze_shot(name, prep_dirs, mode, exts, skip_system)
            res_comp = analyze_shot(name, comp_dirs, mode, exts, skip_system)
            if res_prep.found > 0 and res_comp.found > 0:
                res_prep.version_text = _with_dept_suffix(res_prep.version_text, "prep")
                res_comp.version_text = _with_dept_suffix(res_comp.version_text, "comp")
                return [("prep", res_prep), ("comp", res_comp)]

    if mode == MODE_PUBLISH:
        return _analyze_publish_group(name, matched, exts, skip_system, dept="")
    return [("", analyze_shot(name, matched, mode, exts, skip_system))]


def find_newer_source_shots(
    copy_from: Path,
    paste_to: Path | None,
    dailies: str,
    existing_names: set[str],
    all_src_dirs: list[Path] | None = None,
) -> list[str]:
    """Find shot names in copy_from that have a strictly newer _vNN than on paste_to."""
    if paste_to is None or not paste_to.is_dir():
        return []

    if all_src_dirs is None:
        all_src_dirs = []
        for dp, dns, _ in os.walk(copy_from):
            dns[:] = [d for d in dns if not is_system_name(d)]
            for d in dns:
                all_src_dirs.append(Path(dp) / d)

    src_entries: list[tuple[str, str, int]] = []
    candidate_bases: list[str] = []
    seen_bases: set[str] = set()
    for p in all_src_dirs:
        d = p.name
        mv = VERSION_RE.search(d)
        if not mv:
            continue
        ver = int(mv.group(1))
        dept = detect_folder_dept(d)
        gp = p.parent.name
        if gp and d.lower().startswith(gp.lower() + "_"):
            base = gp
        else:
            base = re.sub(r"(?:_[A-Za-z0-9]+)?_(?:prep|comp)_v\d+$", "", d, flags=re.IGNORECASE)
            base = VERSION_RE.sub("", base)
        if not base or base in existing_names:
            continue
        src_entries.append((base, dept, ver))
        if base not in seen_bases:
            seen_bases.add(base)
            candidate_bases.append(base)

    if not candidate_bases:
        return []

    dst_roots = [paste_to]
    if dailies and (paste_to / dailies).is_dir():
        dst_roots.append(paste_to / dailies)

    idx = ShotIndex(candidate_bases)
    dst_vers: dict[tuple[str, str], int] = {}
    for root in dst_roots:
        for dp, dns, _ in os.walk(root):
            dns[:] = [d for d in dns if not is_system_name(d)]
            for d in dns:
                mv = VERSION_RE.search(d)
                if not mv:
                    continue
                ver = int(mv.group(1))
                dept = detect_folder_dept(d)
                for base in idx.match_folder(d):
                    base_low = base.lower()
                    for key in ((base_low, dept), (base_low, "")):
                        if ver > dst_vers.get(key, -1):
                            dst_vers[key] = ver

    if not dst_vers:
        return []

    newer: list[str] = []
    seen_newer: set[str] = set()
    for base, dept, ver in src_entries:
        if base in seen_newer:
            continue
        dst_v = dst_vers.get((base.lower(), dept), dst_vers.get((base.lower(), ""), -1))
        if 0 < dst_v < ver:
            seen_newer.add(base)
            newer.append(base)
    return newer


def destination_base(unit: Unit, mode: str, copy_from: Path, paste_to: Path, dailies: str) -> Path:
    """Folder on the destination that receives one unit."""
    if mode == MODE_LOCAL:
        return paste_to / unit.path.relative_to(copy_from)
    if dailies:
        return paste_to / dailies / unit.path.name
    return paste_to / unit.path.name


def build_jobs(shot: Shot, mode: str, copy_from: Path, paste_to: Path, dailies: str) -> list:
    """List of (source file, destination file) pairs for one shot."""
    jobs = []
    for unit in shot.scan.units:
        base = destination_base(unit, mode, copy_from, paste_to, dailies)
        for src in unit.copy_files:
            jobs.append((src, base / src.relative_to(unit.path)))
    return jobs


def mark_destination(result: ScanResult, name: str, mode: str, copy_from: Path,
                     paste_to: Path, dailies: str):
    """Flag a shot whose files already exist on the destination.

    The Version column then shows the version found there, e.g. "v02-copied".
    """
    if not result.units:
        return
    labels, first = [], None
    for unit in result.units:
        base = destination_base(unit, mode, copy_from, paste_to, dailies)
        pairs = [(src, base / src.relative_to(unit.path)) for src in unit.copy_files]
        if not pairs or not all(same_size(src, dst) for src, dst in pairs):
            return                          # something is missing: the shot is copied as usual
        first = first or base
        label = unit_label(base, name)
        if label not in labels:
            labels.append(label)
    dept_suffix = ""
    if result.version_text.endswith("-prep"):
        dept_suffix = "-prep"
    elif result.version_text.endswith("-comp"):
        dept_suffix = "-comp"
    result.copied = True
    result.dest = str(first)
    result.version_text = ", ".join(f"{label}{dept_suffix}-copied" for label in labels)


def same_size(src: Path, dst: Path) -> bool:
    """True when dst exists and has the same size as src, i.e. a complete copy."""
    try:
        return dst.stat().st_size == src.stat().st_size
    except OSError:
        return False


def format_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def preflight(plans_jobs: list, paste_to: Path) -> dict:
    """Checks made before a copy starts.

    plans_jobs: list of (jobs, overwrite); jobs is a list of (source, destination).
    """
    need = to_copy = empty = long_paths = leftovers = 0
    for jobs, overwrite in plans_jobs:
        for src, dst in jobs:
            try:
                src_size = src.stat().st_size
            except OSError:
                continue                    # missing source: reported as an error during copy
            if src_size == 0:
                empty += 1
            if overwrite or not same_size(src, dst):
                need += src_size
                to_copy += 1
            if len(str(dst)) > WINDOWS_PATH_LIMIT:
                long_paths += 1
            if dst.with_name(dst.name + ".part").exists():
                leftovers += 1
    target = paste_to
    while not target.exists() and target.parent != target:
        target = target.parent              # nearest folder that exists
    exists = target.exists()
    return {
        "need": need, "to_copy": to_copy, "empty": empty, "long_paths": long_paths,
        "leftovers": leftovers,
        "free": shutil.disk_usage(target).free if exists else None,
        "writable": exists and os.access(target, os.W_OK),
    }


class IoStats:
    """Shared by all copy threads: bytes moved and time with disk I/O in progress."""

    def __init__(self):
        self._lock = threading.Lock()
        self.bytes = 0
        self._busy = 0.0            # finished busy time, seconds
        self._active = 0            # I/O calls running right now
        self._since = 0.0           # start of the current busy stretch

    def begin_io(self):
        with self._lock:
            if self._active == 0:
                self._since = time.monotonic()
            self._active += 1

    def end_io(self, nbytes: int):
        with self._lock:
            self.bytes += nbytes
            self._active -= 1
            if self._active == 0:
                self._busy += time.monotonic() - self._since

    def snapshot(self):
        """(total bytes, total busy seconds, counting a busy stretch still running)."""
        with self._lock:
            busy = self._busy
            if self._active:
                busy += time.monotonic() - self._since
            return self.bytes, busy


def _remove_quiet(path: Path):
    try:
        path.unlink()
    except OSError:
        pass


def copy_file(src: Path, dst: Path, overwrite: bool,
              paused: threading.Event, stop: threading.Event, stats=None) -> str:
    """Copy one file via copy_engine. Returns copied / skipped / stopped."""
    return copy_engine.copy_file(src, dst, overwrite, paused, stop, stats=stats)


# ----------------------------------------------------------------------------
# CSV loading
# ----------------------------------------------------------------------------
def read_text(path: Path) -> str:
    """Decode a CSV exported on any OS (UTF-8 with or without BOM, UTF-16, cp1258)."""
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    for enc in ("utf-8-sig", "cp1258"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


BARE_NAME_RE = re.compile(r"^\d")                 # "010", "0043.5", "010-add02"


def load_csv(path: Path) -> list:
    """Read a Kitsu CSV: Sequence, Name and Frames ('frame' also accepted).

    A Name that is only a number ("010") takes the Sequence as its prefix when the
    Sequence holds a reel/scene tag ("R1_SC03" -> "R1_SC03_010").
    """
    text = read_text(path)
    lines = text.splitlines()
    if not lines:
        raise ValueError("The CSV file is empty.")
    delimiter = ";" if lines[0].count(";") >= lines[0].count(",") else ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    header = [h.strip().lower() for h in rows[0]]
    if "name" not in header:
        raise ValueError('No "Name" column found in this CSV.')
    name_idx = header.index("name")
    seq_idx = header.index("sequence") if "sequence" in header else None
    frames_idx = next((header.index(h) for h in ("frames", "frame") if h in header), None)

    def cell(row, idx):
        return row[idx].strip() if idx is not None and idx < len(row) else ""

    shots, seen = [], set()
    for row in rows[1:]:
        if len(row) <= name_idx:
            continue
        name = row[name_idx].strip()
        seq = cell(row, seq_idx)
        if name and BARE_NAME_RE.match(name) and "_" in seq:
            name = f"{seq}_{name}"
        if not name or name in seen or "/" in name or "\\" in name:
            continue
        seen.add(name)
        frames = None
        raw = cell(row, frames_idx)
        if raw:
            try:
                frames = int(float(raw.replace(",", ".")))
            except ValueError:
                frames = None
        shots.append(Shot(name=name, frames=frames, seq=seq))
    return shots


def shots_from_kitsu(records: list[dict], include_episode_in_seq: bool = False) -> list:
    """Convert Kitsu API shot records into ``Shot`` objects.

    Applies the same Sequence + bare-number Name prefix rule as ``load_csv``
    so shots fetched directly from Kitsu match local folders identically.
    """
    shots, seen = [], set()
    for rec in records:
        if not isinstance(rec, dict):
            continue
        raw_name = str(rec.get("name") or "").strip()
        seq = str(rec.get("sequence") or "").strip()
        ep = str(rec.get("episode") or "").strip()
        if include_episode_in_seq and ep and seq:
            seq_label = f"{ep}_{seq}"
        else:
            seq_label = seq

        name = raw_name
        if name and BARE_NAME_RE.match(name) and "_" in seq_label:
            name = f"{seq_label}_{name}"
        elif name and BARE_NAME_RE.match(name) and "_" in seq:
            name = f"{seq}_{name}"
        if not name or name in seen or "/" in name or "\\" in name:
            continue
        seen.add(name)

        frames_val = rec.get("frames")
        frames = None
        if frames_val is not None:
            try:
                frames = int(frames_val)
            except (TypeError, ValueError):
                frames = None
        kitsu_summary = format_kitsu_task_summary(rec.get("tasks") or {})
        shots.append(
            Shot(
                name=name,
                frames=frames,
                seq=seq_label or ep,
                kitsu_id=str(rec.get("id") or ""),
                kitsu_summary=kitsu_summary,
            )
        )
    return shots


# ----------------------------------------------------------------------------
# Status / colour rules
# ----------------------------------------------------------------------------
def unit_style(found: int, frames, duplicate_warning: str = "") -> dict:
    if duplicate_warning:
        return {"color": C_RED, "bold": True}
    if found == 0:
        return {"color": C_YELLOW}                       # no files after scan
    if not frames_match(found, frames):
        return {"color": C_RED, "bold": True}            # count mismatch, shot skipped
    return {}


def row_style(shot: Shot) -> dict:
    if shot.state == "copying":
        return {"color": C_BLUE, "bold": True}
    if shot.state == "done":
        return {"color": C_GREY, "italic": True, "strike": True}
    if shot.state == "error":
        return {"color": C_RED, "bold": True}
    if shot.state == "partial":
        return {"color": C_ORANGE}
    if shot.force_copy:
        return {}                                        # forced: normal colour, not a mismatch
    if shot.scan is not None and shot.scan.duplicate_warning:
        return {"color": C_RED, "bold": True}
    if shot.scan is not None and shot.scan.copied:
        return {"color": C_YELLOW}                       # already on the destination, skipped
    if shot.scan is not None:
        return unit_style(shot.scan.found, shot.frames, shot.scan.duplicate_warning)
    return {}


def status_text(shot: Shot) -> str:
    if shot.state in ("copying", "done", "partial", "error"):
        return f"{shot.done}/{frames_text(shot.frames)}"
    found = shot.scan.found if shot.scan else 0
    return f"{found}/{frames_text(shot.frames)}"


def shot_problem(shot: Shot):
    """Why a shot is yellow or red: (colour, reason, path), or None when it is fine."""
    if shot.scan is None or shot.force_copy:
        return None
    if shot.state in ("copying", "done", "partial", "error"):
        return None
    scan = shot.scan
    if scan.copied:
        return (C_YELLOW, f"Already on the destination ({scan.version_text}), shot skipped", scan.dest)
    if scan.found == 0:
        reason = "No files found for this shot in COPY FROM"
        if scan.hint:
            reason += f" — {scan.hint}"
        return (C_YELLOW, reason, scan.source)
    if not frames_match(scan.found, shot.frames):
        reason = f"Frame count mismatch: found {scan.found} file(s), CSV Frames = {shot.frames}"
        if scan.missing:
            shown = ", ".join(str(n) for n in scan.missing[:60])
            if len(scan.missing) > 60:
                shown += ", ..."
            reason += f"; missing frames ({len(scan.missing)}): {shown}"
        path = "\n".join(str(u.path) for u in scan.units) or scan.source
        return (C_RED, reason, path)
    if not scan.qc_healthy and scan.qc_summary:
        path = "\n".join(str(u.path) for u in scan.units) or scan.source
        return (C_RED, f"Deep QC failed: {scan.qc_summary}", path)
    if scan.duplicate_warning:
        path = "\n".join(str(u.path) for u in scan.units) or scan.source
        return (C_RED, scan.duplicate_warning, path)
    return None


def apply_style(item: QTreeWidgetItem, style: dict):
    for col in range(COLUMNS):
        if style.get("color"):
            item.setForeground(col, QBrush(QColor(style["color"])))
        else:
            item.setData(col, Qt.ItemDataRole.ForegroundRole, None)
        font = item.font(col)
        font.setBold(bool(style.get("bold")))
        font.setItalic(bool(style.get("italic")))
        font.setStrikeOut(bool(style.get("strike")))
        item.setFont(col, font)


# ----------------------------------------------------------------------------
# Worker threads
# ----------------------------------------------------------------------------
class PreviewWorker(QThread):
    """Looks up the full source folder of the first shot so the preview can show it."""
    found = Signal(str, str, str)           # copy_from, shot name, folder path ("" = none)

    def __init__(self, copy_from: Path, name: str, names=None):
        super().__init__()
        self.copy_from = copy_from
        self.name = name
        self.names = names

    def run(self):
        try:
            path = find_first_folder(self.copy_from, self.name, self.names)
        except OSError:
            path = None
        self.found.emit(str(self.copy_from), self.name, str(path) if path else "")


class ScanWorker(QThread):
    """Scans the source tree in the background so the GUI stays responsive."""
    finished_scan = Signal(object, str)     # (results list, error message)

    def __init__(self, names, copy_from: Path, mode: str, exts, skip_system: bool,
                 paste_to: Path | None = None, dailies: str = "", deep_qc: bool = False,
                 depts: list[str] | None = None, auto_discover_newer: bool = False):
        super().__init__()
        self.names = names
        self.depts = depts or [""] * len(names)
        self.copy_from = copy_from
        self.mode = mode
        self.exts = tuple(exts)
        self.skip_system = skip_system
        self.paste_to = paste_to
        self.dailies = dailies
        self.deep_qc = deep_qc
        self.auto_discover_newer = auto_discover_newer

    def run(self):
        try:
            matched, all_dirs = _scan_source_with_dirs(self.copy_from, self.names)
            newer_names: list[str] = []
            if self.auto_discover_newer:
                newer_names = find_newer_source_shots(
                    self.copy_from, self.paste_to, self.dailies, set(self.names), all_src_dirs=all_dirs
                )
                if newer_names:
                    matched, _ = _scan_source_with_dirs(self.copy_from, list(self.names) + newer_names)

            # Build structured scan entries: (orig_idx_or_None, name, dept, ScanResult, auto_added)
            out_entries = []
            for idx, (name, dept_flt) in enumerate(zip(self.names, self.depts)):
                for dept, result in analyze_shot_by_dept(
                    name, matched[name], self.mode, self.exts, self.skip_system, dept_filter=dept_flt
                ):
                    out_entries.append((idx, name, dept, result, False))

            for name in newer_names:
                for dept, result in analyze_shot_by_dept(
                    name, matched[name], self.mode, self.exts, self.skip_system
                ):
                    if result.found > 0:
                        out_entries.append((None, name, dept, result, True))

            missing_names = [n for _i, n, _d, r, _a in out_entries if r.found == 0]
            hints, suggested_paths = find_shot_hints(missing_names, self.copy_from, all_dirs)
            for _idx, name, _dept, result, _auto in out_entries:
                result.source = str(self.copy_from)
                if result.found == 0:
                    result.hint = hints.get(name, "")
                    result.suggested_folders = suggested_paths.get(name, [])
                elif self.deep_qc and result.units:
                    qc = qc_inspector.inspect_sequence_qc(result.units[0].copy_files)
                    result.qc_healthy = bool(qc.get("healthy", True))
                    result.qc_summary = str(qc.get("summary") or "")
                if self.paste_to is not None:
                    mark_destination(result, name, self.mode, self.copy_from,
                                     self.paste_to, self.dailies)
            self.finished_scan.emit(out_entries, "")
        except Exception as exc:            # report to the GUI instead of crashing
            self.finished_scan.emit([], str(exc))


class CopyWorker(QThread):
    """Copies planned shots using TransferEngine with cross-shot pipelining and 100ms UI snapshots."""
    shot_started = Signal(int, int)         # shot index, file count
    shot_progress = Signal(int, int)        # shot index, files done
    shot_finished = Signal(int, str)        # shot index, done / partial / error
    overall = Signal(int, int)              # files done, files total
    snapshot_updated = Signal(object)       # copy_engine.TransferSnapshot
    file_done = Signal(int, str, int, float, str, str, str, bool)  # shot, file, bytes, seconds, result, error, checksum, verified
    log = Signal(str)

    def __init__(
        self,
        plans,
        io: IoStats | None = None,
        threads: int = MAX_WORKERS,
        *,
        verify: bool = False,
        hash_kind: str = copy_engine.HASH_NONE,
        strict_fsync: bool = False,
        src_root: Path | None = None,
        dst_root: Path | None = None,
        mirror_root: Path | None = None,
        bandwidth_mb_s: float = 0.0,
        journal_path: Path | None = None,
    ):
        super().__init__()
        self.plans = plans
        self.io = io or IoStats()
        self.threads = threads  # 0 = auto from drive topology
        self.verify = verify
        self.hash_kind = hash_kind
        self.strict_fsync = strict_fsync
        self._event_q: deque[tuple[str, tuple]] = deque()
        self._event_lock = threading.Lock()
        self.engine = copy_engine.TransferEngine(
            plans,
            threads=threads,
            verify=verify,
            hash_kind=hash_kind,
            strict_fsync=strict_fsync,
            src_root=src_root,
            dst_root=dst_root,
            mirror_root=mirror_root,
            bandwidth_mb_s=bandwidth_mb_s,
            io_stats=self.io,
            journal_path=journal_path,
            on_shot_started=lambda *a: self._enqueue("shot_started", a),
            on_shot_finished=lambda *a: self._enqueue("shot_finished", a),
            on_file_done=lambda *a: self._enqueue("file_done", a),
            on_log=lambda *a: self._enqueue("log", a),
        )
        self.pause_event = self.engine.pause_event
        self.stop_event = self.engine.stop_event
        self.topology = self.engine.topology

    def _enqueue(self, name: str, args: tuple):
        with self._event_lock:
            self._event_q.append((name, args))

    def _drain_events(self):
        while True:
            with self._event_lock:
                if not self._event_q:
                    break
                name, args = self._event_q.popleft()
            getattr(self, name).emit(*args)

    @property
    def failed_jobs(self):
        return self.engine.failed_jobs

    def run(self):
        done_flag = threading.Event()

        def _exec():
            try:
                self.engine.run()
            finally:
                done_flag.set()

        t = threading.Thread(target=_exec, name="TransferEngineMain", daemon=True)
        t.start()
        while not done_flag.wait(0.1):
            self._drain_events()
            self.snapshot_updated.emit(self.engine.snapshot())
        t.join()
        self._drain_events()
        snap = self.engine.snapshot()
        self.snapshot_updated.emit(snap)
        self.overall.emit(snap.done_files, snap.total_files)


# ----------------------------------------------------------------------------
# Widgets
# ----------------------------------------------------------------------------
def local_paths(mime) -> list:
    if not mime.hasUrls():
        return []
    return [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]


class PathEdit(QLineEdit):
    """Path field: accepts dropped folders and shows recent paths like Explorer's address bar.

    A click on the field opens the recent-path list at once. Typing keeps working:
    the list narrows as you type, Esc closes it.
    """
    committed = Signal(str)                 # a dropped folder was put into the field
    opened = Signal()                       # the user clicked the field (show history)

    def __init__(self, placeholder: str = ""):
        super().__init__()
        self.setAcceptDrops(True)
        self.setPlaceholderText(placeholder)
        self._history = QStringListModel(self)
        self._completer = QCompleter(self._history, self)
        self._completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self._completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self._completer.activated[str].connect(self._on_history_picked)
        self.setCompleter(self._completer)
        # Rows of the history list light up under the mouse
        popup = self._completer.popup()
        popup.setMouseTracking(True)
        popup.viewport().setMouseTracking(True)
        popup.setStyleSheet(
            "QListView::item:hover, QListView::item:selected {"
            " background-color: #3b82f6; color: white; }")

    def set_history(self, paths):
        self._history.setStringList(list(paths))

    def show_history(self):
        """Open the list with every entry (not only the ones matching the text)."""
        if self._history.rowCount() == 0:
            return
        self.setFocus()
        self._completer.setCompletionPrefix("")
        self._completer.complete()

    def _on_history_picked(self, text: str):
        self.setText(text)
        self.committed.emit(text)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self.opened.emit()

    DROP_HOVER_STYLE = "QLineEdit { border: 1.5px dashed #49C5B6; background-color: #1C2A2C; }"

    def _set_drop_hover(self, on: bool):
        self.setStyleSheet(self.DROP_HOVER_STYLE if on else "")

    def dragEnterEvent(self, event):
        if local_paths(event.mimeData()):
            event.acceptProposedAction()
            self._set_drop_hover(True)      # highlight the box while a folder hovers over it
        else:
            event.ignore()

    dragMoveEvent = dragEnterEvent

    def dragLeaveEvent(self, event):
        self._set_drop_hover(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event):
        self._set_drop_hover(False)
        paths = local_paths(event.mimeData())
        if paths:
            p = paths[0]
            self.setText(str(p if p.is_dir() else p.parent))
            self.committed.emit(self.text())
            event.acceptProposedAction()


class ShotTree(QTreeWidget):
    """SHOTS LIST. Accepts dropped folders (new shots) and CSV files (more shots)."""
    dropped = Signal(list)
    deletePressed = Signal()
    spacePressed = Signal()
    emptyClicked = Signal()                 # user clicked the empty-list hint

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self._hint = QLabel("DROP CSV / EXCEL / IMAGE\n(or click to browse, Ctrl+V to paste)", self)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._hint.setStyleSheet(
            "font-size: 20px; font-weight: bold; background: transparent;"
            "border: 2px dashed #7a7f87; border-radius: 6px;")

    def set_hint(self, visible: bool):
        self._hint.setVisible(visible)
        self._place_hint()

    def _place_hint(self):
        self._hint.setGeometry(self.viewport().geometry().adjusted(12, 12, -12, -12))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_hint()

    def mousePressEvent(self, event):
        if self.topLevelItemCount() == 0 and event.button() == Qt.MouseButton.LeftButton:
            self.emptyClicked.emit()
        super().mousePressEvent(event)

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete:
            self.deletePressed.emit()
            return
        if event.key() == Qt.Key.Key_Space:
            self.spacePressed.emit()
            return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event):
        md = event.mimeData()
        if local_paths(md) or (md.hasText() and not md.hasUrls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, event):
        md = event.mimeData()
        paths = local_paths(md)
        if paths:
            self.dropped.emit(paths)
            event.acceptProposedAction()
        elif md.hasText():
            self.dropped.emit([md.text()])
            event.acceptProposedAction()


# ----------------------------------------------------------------------------
# Main window
# ----------------------------------------------------------------------------
# ----------------------------------------------------------------------------
# Long-term records, kept for later performance analysis
# ----------------------------------------------------------------------------
MAX_RUN_FOLDERS = 100                    # older run folders are deleted


LOG_DIR = Path(__file__).resolve().parent / "run_logs"    # inside the project, easy to clean


def data_dir() -> Path:
    """Per-user data folder (session file). Used for run records only if LOG_DIR is not writable."""
    return session_file().parent


def log_dir() -> Path:
    """Folder for the app log, run records and history: LOG_DIR, else the per-user folder."""
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        probe = LOG_DIR / ".write_test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return LOG_DIR
    except OSError:
        return data_dir()


def setup_app_log() -> logging.Logger:
    """Rotating text log of everything shown in the log panel."""
    logger = logging.getLogger("data_kitsu_tools")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        try:
            path = log_dir() / "app.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(path, maxBytes=5 * 1024 * 1024, backupCount=5,
                                          encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s  %(message)s"))
            logger.addHandler(handler)
        except OSError:
            pass                            # logging to file is optional
    return logger


class RunRecorder:
    """One folder per copy run: samples.csv (per second), files.csv (per file),
    summary.json. Each finished run also adds one line to history.csv."""

    SAMPLE_HEADER = ["time", "elapsed_s", "mb_s", "active_pct", "files_done", "threads"]
    FILE_HEADER = ["time", "shot", "file", "bytes", "seconds", "mb_s", "result", "error", "checksum", "verified"]

    def __init__(self, config: dict):
        self.config = dict(config, app_version=APP_VERSION, python=sys.version.split()[0],
                           platform=sys.platform, buffer_mb=BUFFER_SIZE // (1024 * 1024))
        self.t0 = time.time()
        self.dir = log_dir() / "runs" / time.strftime("%Y%m%d_%H%M%S", time.localtime(self.t0))
        self.dir.mkdir(parents=True, exist_ok=True)
        self._samples = open(self.dir / "samples.csv", "w", newline="", encoding="utf-8")
        self._files = open(self.dir / "files.csv", "w", newline="", encoding="utf-8")
        self._sw = csv.writer(self._samples)
        self._sw.writerow(self.SAMPLE_HEADER)
        self._fw = csv.writer(self._files)
        self._fw.writerow(self.FILE_HEADER)
        self.files = 0
        self.bytes = 0
        self.errors = 0
        self.rates: list = []
        self.actives: list = []
        self.shots: list = []
        self._prune()

    @staticmethod
    def _prune():
        runs = sorted((log_dir() / "runs").glob("*"))
        for old in runs[:-MAX_RUN_FOLDERS]:
            shutil.rmtree(old, ignore_errors=True)

    def sample(self, rate: float, active: float, threads: int):
        self.rates.append(rate)
        self.actives.append(active)
        self._sw.writerow([time.strftime("%H:%M:%S"), f"{time.time() - self.t0:.1f}",
                           f"{rate:.2f}", f"{active:.1f}", self.files, threads])
        self._samples.flush()

    def file_done(self, shot: str, src: str, nbytes: int, seconds: float, result: str, error: str,
                  checksum: str = "", verified: bool = False):
        self.files += 1
        if error:
            self.errors += 1
        if result == "copied":
            self.bytes += nbytes
        mbps = nbytes / seconds / 1048576 if (result == "copied" and seconds > 0) else 0.0
        self._fw.writerow([time.strftime("%H:%M:%S"), shot, src, nbytes, f"{seconds:.3f}",
                           f"{mbps:.2f}", result, error, checksum, int(bool(verified))])
        self._files.flush()

    def shot_done(self, name: str, result: str, seconds: float):
        self.shots.append({"shot": name, "result": result, "seconds": round(seconds, 1)})

    def close(self, outcome: str):
        duration = max(time.time() - self.t0, 1e-6)
        avg_rate = self.bytes / duration / 1048576
        peak = max(self.rates, default=0.0)
        active = sum(self.actives) / len(self.actives) if self.actives else 0.0
        c = self.config
        summary = {
            "outcome": outcome,
            "start": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.t0)),
            "duration_s": round(duration, 1), "files": self.files, "errors": self.errors,
            "gb": round(self.bytes / 1024 ** 3, 3), "avg_mb_s": round(avg_rate, 2),
            "peak_mb_s": round(peak, 2), "avg_active_pct": round(active, 1),
            "config": self.config, "shots": self.shots,
        }
        (self.dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                               encoding="utf-8")
        self._samples.close()
        self._files.close()
        history = log_dir() / "history.csv"
        is_new = not history.exists()
        with open(history, "a", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            if is_new:
                w.writerow(["start", "outcome", "duration_s", "mode", "threads", "overwrite",
                            "shots", "files", "errors", "gb", "avg_mb_s", "peak_mb_s",
                            "avg_active_pct", "buffer_mb", "copy_from", "paste_to", "run_folder"])
            w.writerow([summary["start"], outcome, summary["duration_s"], c.get("mode", ""),
                        c.get("threads", ""), c.get("overwrite", ""), c.get("shots", ""),
                        self.files, self.errors, summary["gb"], summary["avg_mb_s"],
                        summary["peak_mb_s"], summary["avg_active_pct"], c.get("buffer_mb", ""),
                        c.get("copy_from", ""), c.get("paste_to", ""), self.dir.name])


class StatCell(QFrame):
    """Titled readout with a 60-second history graph, styled like Task Manager."""

    def __init__(self, title: str, fixed_max: float | None = None):
        super().__init__()
        self._title = title
        self._fixed_max = fixed_max
        self._text = "0"
        self._history = deque([0.0] * 60, maxlen=60)
        self.setMinimumHeight(60)
        self.setMinimumWidth(220)

    def push(self, value: float, text: str):
        self._history.append(value)
        self._text = text
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#3a3f47")))
        painter.setBrush(QColor("#1b1d22"))
        painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 4, 4)

        font = painter.font()
        font.setPointSize(9)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor("#9aa0a8"))
        painter.drawText(12, 20, self._title)
        font.setPointSize(14)
        painter.setFont(font)
        painter.setPen(QColor("#e6e6e6"))
        painter.drawText(12, 50, self._text)

        gx0, gx1 = int(self.width() * 0.52), self.width() - 12
        gy0, gy1 = 10, self.height() - 10
        if gx1 > gx0 + 4 and gy1 > gy0 + 4:
            top = self._fixed_max or max(max(self._history) * 1.15, 1.0)
            step = (gx1 - gx0) / (len(self._history) - 1)
            pts = [QPointF(gx0 + i * step, gy1 - min(v, top) / top * (gy1 - gy0))
                   for i, v in enumerate(self._history)]
            fill = QColor(C_BLUE)
            fill.setAlpha(70)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(fill)
            painter.drawPolygon(QPolygonF(pts + [QPointF(gx1, gy1), QPointF(gx0, gy1)]))
            line = QPen(QColor(C_BLUE))
            line.setWidthF(1.5)
            painter.setPen(line)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPolyline(QPolygonF(pts))
        painter.end()


def brand_icon(kind: str, size: int = 36) -> QIcon:
    """Rounded brand-coloured square with a letter (or an envelope for Gmail)."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(BRAND_COLORS[kind]))
    painter.drawRoundedRect(0.0, 0.0, float(size), float(size), size * 0.22, size * 0.22)
    if kind == "gmail":
        painter.setBrush(QColor("white"))
        painter.drawRoundedRect(size * 0.2, size * 0.3, size * 0.6, size * 0.44, 2.0, 2.0)
        pen = QPen(QColor(BRAND_COLORS[kind]))
        pen.setWidthF(max(1.5, size / 16))
        painter.setPen(pen)
        painter.drawLine(QPointF(size * 0.2, size * 0.3), QPointF(size * 0.5, size * 0.56))
        painter.drawLine(QPointF(size * 0.8, size * 0.3), QPointF(size * 0.5, size * 0.56))
    else:
        font = painter.font()
        font.setBold(True)
        font.setPixelSize(int(size * 0.5))
        painter.setFont(font)
        painter.setPen(QColor("white"))
        painter.drawText(pix.rect(), Qt.AlignmentFlag.AlignCenter, BRAND_LETTERS[kind])
    painter.end()
    return QIcon(pix)


def read_changelog() -> str:
    """Return the 'My Modification update' section of README.md, shown as the change log."""
    readme = Path(__file__).resolve().parent / "README.md"
    try:
        text = readme.read_text(encoding="utf-8")
    except OSError:
        return "The change log could not be read (README.md is missing)."
    match = re.search(r"^## My Modification update[ \t]*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    return match.group(1).strip() if match else "No change log found in README.md."


class UpdateWorker(QThread):
    """Runs the GitHub version check or the update in the background, so the window stays responsive."""

    checked = Signal(object)  # latest version string, or None when GitHub cannot be reached
    updated = Signal(bool)    # True when the update succeeded

    def __init__(self, action: str, latest: str | None = None, parent=None):
        super().__init__(parent)
        self._action = action
        self._latest = latest

    def run(self):
        if self._action == "check":
            self.checked.emit(updater.fetch_latest_version())
        else:
            self.updated.emit(updater.do_update(self._latest))


class AboutDialog(QDialog):
    """Info window with two tabs: About me (contacts, donation, update check) and Change log."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Info")
        self._latest = None  # newer version found on GitHub, waiting for "Update now"
        self._worker = None  # running UpdateWorker, kept alive until it finishes

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)
        tabs = QTabWidget()
        outer.addWidget(tabs)

        # Tab 1: About me
        about_page = QWidget()
        layout = QVBoxLayout(about_page)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)

        name = QLabel(AUTHOR)
        name.setAlignment(Qt.AlignmentFlag.AlignCenter)
        name.setStyleSheet("font-size: 20px; font-weight: bold;")
        layout.addWidget(name)
        role = QLabel("VFX Compositor")
        role.setAlignment(Qt.AlignmentFlag.AlignCenter)
        role.setStyleSheet("font-size: 13px;")
        layout.addWidget(role)

        for kind, text, url in CONTACTS:
            row = QHBoxLayout()
            button = QToolButton()
            button.setIcon(brand_icon(kind))
            button.setIconSize(QSize(36, 36))
            button.setAutoRaise(True)
            button.setToolTip(url)
            button.clicked.connect(lambda _=False, u=url: QDesktopServices.openUrl(QUrl(u)))
            link = QLabel(f'<a href="{url}">{text}</a>')
            link.setOpenExternalLinks(True)
            row.addWidget(button)
            row.addWidget(link, 1)
            layout.addLayout(row)

        layout.addSpacing(10)
        donate = QLabel("Donate: scan with the Binance app")
        donate.setAlignment(Qt.AlignmentFlag.AlignCenter)
        donate.setStyleSheet("font-size: 14px; font-weight: bold;")
        layout.addWidget(donate)
        qr = QLabel()
        qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pix = QPixmap(str(DONATE_QR))
        if pix.isNull():
            qr.setText(f"QR image not found:\n{DONATE_QR}")
        else:
            qr.setPixmap(pix.scaled(QSize(420, 420), Qt.AspectRatioMode.KeepAspectRatio,
                                    Qt.TransformationMode.SmoothTransformation))
        layout.addWidget(qr)

        wallet_title = QLabel("Wallet code (BSC network):")
        wallet_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        wallet_title.setStyleSheet("font-size: 13px; font-weight: bold;")
        layout.addWidget(wallet_title)
        wallet_row = QHBoxLayout()
        wallet = QLineEdit(WALLET_BSC)
        wallet.setReadOnly(True)
        wallet.setCursorPosition(0)
        copy_button = QPushButton("Copy")
        copy_button.setFixedWidth(90)

        def copy_wallet():
            QApplication.clipboard().setText(WALLET_BSC)
            copy_button.setText("Copied")

        copy_button.clicked.connect(copy_wallet)
        wallet_row.addWidget(wallet, 1)
        wallet_row.addWidget(copy_button)
        layout.addLayout(wallet_row)

        layout.addSpacing(10)
        update_row = QHBoxLayout()
        self.update_status = QLabel(f"Current version: {APP_VERSION}")
        self.update_status.setWordWrap(True)
        self.update_button = QPushButton("Check for update")
        self.update_button.setMinimumWidth(160)
        self.update_button.clicked.connect(self._on_update_button)
        update_row.addWidget(self.update_status, 1)
        update_row.addWidget(self.update_button)
        layout.addLayout(update_row)
        layout.addStretch(1)
        tabs.addTab(about_page, "About me")

        # Tab 2: Change log (the README section, rendered as Markdown)
        changelog = QTextBrowser()
        changelog.setOpenExternalLinks(True)
        changelog.setMarkdown(read_changelog())
        tabs.addTab(changelog, "Change log")

        bottom = QHBoxLayout()
        logs = QPushButton("Open log folder")
        logs.clicked.connect(self._open_logs)
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        bottom.addWidget(logs)
        bottom.addStretch(1)
        bottom.addWidget(close)
        outer.addLayout(bottom)

    def done(self, result):
        # Do not close while a background check or update is still running.
        if self._worker is not None and self._worker.isRunning():
            self._worker.wait()
        super().done(result)

    def _on_update_button(self):
        if self._latest:
            answer = QMessageBox.question(
                self, APP_NAME,
                f"Update to version {self._latest}?\nRestart the app after the update finishes.")
            if answer == QMessageBox.StandardButton.Yes:
                self._run_worker("update")
        else:
            self._run_worker("check")

    def _run_worker(self, action: str):
        self.update_button.setEnabled(False)
        self.update_status.setText("Checking GitHub..." if action == "check" else "Updating...")
        self._worker = UpdateWorker(action, self._latest, self)
        self._worker.checked.connect(self._on_checked)
        self._worker.updated.connect(self._on_updated)
        self._worker.start()

    def _on_checked(self, latest):
        self.update_button.setEnabled(True)
        if latest is None:
            self.update_status.setText("Cannot reach GitHub. Check your connection and try again.")
        elif updater.parse_version(latest) <= updater.parse_version(APP_VERSION):
            self.update_status.setText(f"You have the latest version ({APP_VERSION}).")
        else:
            self._latest = latest
            self.update_status.setText(f"Version {latest} is available (you have {APP_VERSION}).")
            self.update_button.setText("Update now")

    def _on_updated(self, ok: bool):
        if ok:
            self.update_status.setText(f"Updated to {self._latest}. Restart Data Kitsu Tools to use it.")
            self.update_button.setText("Updated")  # stays disabled
        else:
            self.update_status.setText("Update failed. Check your connection, or update manually from GitHub.")
            self.update_button.setEnabled(True)

    @staticmethod
    def _open_logs():
        try:
            log_dir().mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(log_dir())))


class KitsuWorker(QThread):
    """Run Kitsu API requests off the GUI thread."""

    finished_ok = Signal(str, object)
    failed = Signal(str, str)

    def __init__(self, client: kitsu_client.KitsuClient, action: str, params: dict | None = None):
        super().__init__()
        self.client = client
        self.action = action
        self.params = params or {}

    def run(self):
        try:
            if self.action == "login":
                url = self.params["url"]
                verify_ssl = self.params.get("verify_ssl", True)
                self.client.set_host(url, verify_ssl=verify_ssl)
                if not self.client.validate_url():
                    raise kitsu_client.KitsuConnectionError(
                        f"Could not find a Kitsu server at {self.client.api_url}."
                    )
                if self.params.get("auth_mode") == "token":
                    self.client.set_token(self.params.get("token", ""))
                    user = self.client.get_current_user()
                    if not user:
                        self.client.set_token(None)
                        raise kitsu_client.KitsuAuthError("Kitsu API token is invalid or expired.")
                else:
                    self.client.login(
                        self.params.get("email", ""),
                        self.params.get("password", ""),
                        totp=self.params.get("totp") or None,
                    )
                    user = self.client.get_current_user() or self.client.user
                projects = self.client.get_projects(open_only=self.params.get("open_only", True))
                self.finished_ok.emit(self.action, {"user": user, "projects": projects})

            elif self.action == "restore":
                self.client.set_host(
                    self.params["url"],
                    verify_ssl=self.params.get("verify_ssl", True),
                )
                self.client.set_token(self.params.get("tokens"))
                user = self.client.get_current_user()
                if not user:
                    self.client.set_token(None)
                    raise kitsu_client.KitsuAuthError("Saved Kitsu session expired.")
                projects = self.client.get_projects(open_only=self.params.get("open_only", True))
                self.finished_ok.emit(self.action, {"user": user, "projects": projects})

            elif self.action == "projects":
                projects = self.client.get_projects(open_only=self.params.get("open_only", True))
                self.finished_ok.emit(self.action, {"projects": projects})

            elif self.action == "hierarchy":
                project_id = self.params["project_id"]
                episodes = self.client.get_episodes(project_id)
                sequences = self.client.get_sequences(project_id)
                try:
                    task_types = [str(t.get("name") or "") for t in self.client.get_task_types(project_id) if t.get("name")]
                except Exception:
                    task_types = []
                try:
                    task_statuses = [str(s.get("name") or "") for s in self.client.get_task_statuses(project_id) if s.get("name")]
                except Exception:
                    task_statuses = []
                self.finished_ok.emit(
                    self.action,
                    {
                        "project_id": project_id,
                        "episodes": episodes,
                        "sequences": sequences,
                        "task_types": task_types,
                        "task_statuses": task_statuses,
                    },
                )

            elif self.action == "shots":
                shots = self.client.get_shots(
                    self.params["project_id"],
                    episode_id=self.params.get("episode_id"),
                    sequence_id=self.params.get("sequence_id"),
                )
                self.finished_ok.emit(self.action, {"shots": shots})

        except Exception as exc:
            self.failed.emit(self.action, str(exc))


class KitsuThumbWorker(QThread):
    """Download shot thumbnails from Kitsu in the background."""

    thumb_ready = Signal(int, bytes)

    def __init__(self, client: kitsu_client.KitsuClient, items: list[tuple[int, str]]):
        super().__init__()
        self.client = client
        self.items = items

    def run(self):
        for idx, thumb_id in self.items:
            if self.isInterruptionRequested():
                return
            data = self.client.download_thumbnail(thumb_id)
            if data:
                self.thumb_ready.emit(idx, data)


def _kitsu_task_status_for(rec: dict, col_name: str) -> str:
    tasks = rec.get("tasks") or {}
    if col_name in tasks:
        return str(tasks[col_name].get("status") or "").strip()
    low = col_name.lower()
    for tname, tinfo in tasks.items():
        if tname.lower() == low:
            return str(tinfo.get("status") or "").strip()
    return ""


def filter_kitsu_record(
    rec: dict,
    *,
    needle: str = "",
    haystack: str = "",
    assignees: set[str] | None = None,
    prep_statuses: set[str] | None = None,
    comp_statuses: set[str] | None = None,
    other_col: str = "",
    other_statuses: set[str] | None = None,
    me_id: str = "",
    me_name: str = "",
) -> bool:
    """Return True if a Kitsu shot record satisfies all active column filters."""
    if needle:
        target = haystack or " ".join(
            [
                str(rec.get("name") or ""),
                str(rec.get("episode") or ""),
                str(rec.get("sequence") or ""),
                ", ".join(rec.get("assignees") or []),
                _kitsu_task_status_for(rec, "Prepare"),
                _kitsu_task_status_for(rec, "Compositing"),
            ]
        ).lower()
        if needle not in target:
            return False

    if assignees:
        rec_assignees = rec.get("assignees") or []
        rec_ids = rec.get("assignee_ids") or []
        matched_assignee = False
        for af in assignees:
            if af == "__NONE__" and not rec_assignees:
                matched_assignee = True
                break
            if af == "__ME__" and (
                (me_id and me_id in rec_ids)
                or (me_name and any(str(a).lower() == me_name for a in rec_assignees))
            ):
                matched_assignee = True
                break
            if af not in ("__NONE__", "__ME__") and af in rec_assignees:
                matched_assignee = True
                break
        if not matched_assignee:
            return False

    if prep_statuses:
        if _kitsu_task_status_for(rec, "Prepare") not in prep_statuses:
            return False

    if comp_statuses:
        if _kitsu_task_status_for(rec, "Compositing") not in comp_statuses:
            return False

    if other_col or other_statuses:
        tasks = rec.get("tasks") or {}
        if other_col:
            st = _kitsu_task_status_for(rec, other_col)
            if other_statuses:
                if st not in other_statuses:
                    return False
            elif other_col not in tasks and not st:
                return False
        elif other_statuses:
            if not any(
                tname.lower() not in ("prepare", "compositing")
                and str(tinfo.get("status") or "").strip() in other_statuses
                for tname, tinfo in tasks.items()
            ):
                return False

    return True


def format_kitsu_task_summary(tasks: dict, preferred_task: str = "") -> str:
    """Build compact Kitsu summary string like 'Comp:ĐợiCheck | Prep:App' from rec['tasks']."""
    if not isinstance(tasks, dict) or not tasks:
        return ""
    items = list(tasks.items())
    pref = (preferred_task or "").strip().lower()
    if pref:
        items.sort(key=lambda kv: (0 if kv[0].strip().lower() == pref else 1, kv[0].lower()))
    parts: list[str] = []
    for tname, tinfo in items:
        if not isinstance(tinfo, dict):
            continue
        st = str(tinfo.get("status_short") or tinfo.get("status") or "").strip()
        if not st:
            continue
        parts.append(f"{tname.strip()[:6]}:{st}")
        if len(parts) >= 3:
            break
    return " | ".join(parts)


def filter_kitsu_quick_records(
    records: list[dict],
    *,
    task_col: str = "",
    statuses: set[str] | None = None,
    assignees: set[str] | None = None,
    me_id: str = "",
    me_name: str = "",
) -> list[dict]:
    """Filter Kitsu shot records by optional task column, status set, and assignee set."""
    wanted_task = (task_col or "").strip().lower()
    wanted_statuses = {s.strip().lower() for s in (statuses or set()) if str(s).strip()}
    wanted_assignees = {str(a).strip() for a in (assignees or set()) if str(a).strip()}
    me_name_low = (me_name or "").strip().lower()

    def _assignee_match(t_assignees: list, t_ids: list) -> bool:
        if not wanted_assignees:
            return True
        a_names_low = {str(a).strip().lower() for a in (t_assignees or []) if str(a).strip()}
        a_ids_str = {str(i).strip() for i in (t_ids or []) if str(i).strip()}
        for af in wanted_assignees:
            if af == "__NONE__" and not a_names_low and not a_ids_str:
                return True
            if af == "__ME__":
                if (me_id and me_id in a_ids_str) or (me_name_low and me_name_low in a_names_low):
                    return True
            elif af.lower() in a_names_low:
                return True
        return False

    def _status_match(tinfo: dict) -> bool:
        if not wanted_statuses:
            return True
        st = str(tinfo.get("status") or "").strip().lower()
        st_short = str(tinfo.get("status_short") or "").strip().lower()
        return (st in wanted_statuses) or (bool(st_short) and st_short in wanted_statuses)

    out: list[dict] = []
    for rec in records:
        if not isinstance(rec, dict):
            continue
        tasks = rec.get("tasks") or {}
        if wanted_task:
            matched_task = None
            for tname, tinfo in tasks.items():
                if tname.strip().lower() == wanted_task:
                    matched_task = tinfo
                    break
            if not isinstance(matched_task, dict):
                continue
            if not _status_match(matched_task):
                continue
            if not _assignee_match(matched_task.get("assignees") or [], matched_task.get("assignee_ids") or []):
                continue
            out.append(rec)
            continue

        # Any Task mode
        if not wanted_statuses and not wanted_assignees:
            out.append(rec)
            continue
        if not wanted_statuses and wanted_assignees:
            if _assignee_match(rec.get("assignees") or [], rec.get("assignee_ids") or []):
                out.append(rec)
            continue
        # When status filter is active, match if ANY task satisfies both status and assignee filter
        if any(
            isinstance(tinfo, dict)
            and _status_match(tinfo)
            and _assignee_match(tinfo.get("assignees") or [], tinfo.get("assignee_ids") or [])
            for tinfo in tasks.values()
        ):
            out.append(rec)
    return out


def _kitsu_status_accent(label: str) -> str:
    low = label.lower()
    if any(k in low for k in ("approv", "done", "final", "ok")):
        return "#4cd964"
    if any(k in low for k in ("retake", "reject", "error", "hold")):
        return "#ff5c5c"
    if any(k in low for k in ("đợi", "wait", "check", "review", "wfa")):
        return "#ff9f43"
    if any(k in low for k in ("wip", "doing", "làm", "progress")):
        return "#3aa0ff"
    return "#8a8f98"


class _KitsuFilterColumn(QFrame):
    """Visual column filter with a header, 'All' reset button, and multi-select status pills."""

    changed = Signal()

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet(
            "_KitsuFilterColumn { background: #23252b; border: 1px solid #353942; border-radius: 5px; }"
        )
        self._buttons: dict[str, QPushButton] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 5, 6, 5)
        root.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setSpacing(4)
        self.lbl_title = QLabel(title)
        self.lbl_title.setStyleSheet("font-weight: bold; font-size: 11px; color: #d8dce3; border: none;")
        self.btn_all = QPushButton("All")
        self.btn_all.setFixedHeight(20)
        self.btn_all.setStyleSheet("font-size: 10px; padding: 1px 7px;")
        self.btn_all.clicked.connect(self.clear_selection)
        hdr.addWidget(self.lbl_title, 1)
        hdr.addWidget(self.btn_all)
        root.addLayout(hdr)

        self.header_extra = QVBoxLayout()
        self.header_extra.setContentsMargins(0, 0, 0, 0)
        self.header_extra.setSpacing(2)
        root.addLayout(self.header_extra)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setFixedHeight(108)
        self.scroll.setStyleSheet("background: transparent; border: none;")

        self._body = QWidget()
        self._body.setStyleSheet("background: transparent;")
        self._body_lay = QVBoxLayout(self._body)
        self._body_lay.setContentsMargins(0, 0, 2, 0)
        self._body_lay.setSpacing(3)
        self._body_lay.addStretch(1)
        self.scroll.setWidget(self._body)
        root.addWidget(self.scroll)
        self._update_all_btn()

    def set_items(self, items: list[tuple[str, str, int]], preserve: set[str] | None = None):
        """Populate pills: list of (label, value, count)."""
        selected = set(preserve) if preserve is not None else self.selected_values()
        while self._body_lay.count() > 1:
            it = self._body_lay.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        self._buttons.clear()

        for label, val, cnt in items:
            text = f"{label} ({cnt})" if cnt >= 0 else label
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setChecked(val in selected)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            accent = _kitsu_status_accent(label)
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 3px 7px; font-size: 11px; "
                f"background: #2b2e36; border: 1px solid #3c404b; border-left: 3px solid {accent}; border-radius: 3px; }}"
                f"QPushButton:hover {{ background: #343842; }}"
                f"QPushButton:checked {{ background: #1f446b; border: 1px solid #4c9aff; border-left: 3px solid {accent}; color: #ffffff; font-weight: bold; }}"
            )
            btn.toggled.connect(self._on_btn_toggled)
            self._buttons[val] = btn
            self._body_lay.insertWidget(self._body_lay.count() - 1, btn)
        self._update_all_btn()

    def selected_values(self) -> set[str]:
        return {val for val, btn in self._buttons.items() if btn.isChecked()}

    def set_selected_values(self, values: set[str]):
        for val, btn in self._buttons.items():
            btn.blockSignals(True)
            btn.setChecked(val in values)
            btn.blockSignals(False)
        self._update_all_btn()

    def clear_selection(self):
        if not self.selected_values():
            return
        self.set_selected_values(set())
        self.changed.emit()

    def _on_btn_toggled(self, _checked: bool):
        self._update_all_btn()
        self.changed.emit()

    def _update_all_btn(self):
        is_all = not self.selected_values()
        self.btn_all.setEnabled(not is_all)
        self.btn_all.setStyleSheet(
            "font-size: 10px; padding: 1px 7px; font-weight: bold; color: #5cd67d;"
            if is_all else "font-size: 10px; padding: 1px 7px;"
        )


class KitsuDialog(QDialog):
    """Connect to a Kitsu server, browse projects/episodes/sequences, and import shots."""

    import_requested = Signal(list, bool, str, str)   # (records, replace, prj_name, prj_id)

    def __init__(self, client: kitsu_client.KitsuClient, config: dict, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Fetch Shots from Kitsu")
        self.resize(1040, 720)
        self.client = client
        self.config = dict(config)
        self._worker: KitsuWorker | None = None
        self._thumb_worker: KitsuThumbWorker | None = None
        self._thumb_cache: dict[str, QIcon] = {}
        self._projects: list[dict] = []
        self._episodes: list[dict] = []
        self._sequences: list[dict] = []
        self._records: list[dict] = []
        self.project_task_types: list[str] = list(self.config.get("task_types") or [])
        self.project_task_statuses: list[str] = list(self.config.get("task_statuses") or [])
        self._build_ui()
        self._load_config()
        if self.client.user and self.client.access_token:
            self._set_connected_state(self.client.user)
            self._start_worker("projects", {"open_only": not self.chk_closed.isChecked()})
        elif self.config.get("url") and self.config.get("session_tokens"):
            self._start_worker(
                "restore",
                {
                    "url": self.config["url"],
                    "verify_ssl": self.chk_ssl.isChecked(),
                    "tokens": self.config["session_tokens"],
                    "open_only": not self.chk_closed.isChecked(),
                },
            )

    def _build_ui(self):
        layout = QVBoxLayout(self)

        # 1. Server & Authentication
        auth_box = QGroupBox("Kitsu Connection")
        ag = QGridLayout(auth_box)

        ag.addWidget(QLabel("Server URL"), 0, 0)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText("https://kitsu.studio.com")
        ag.addWidget(self.url_edit, 0, 1, 1, 3)

        self.chk_ssl = QCheckBox("Verify SSL")
        self.chk_ssl.setChecked(True)
        self.chk_ssl.setToolTip("Uncheck for self-signed studio Kitsu HTTPS certificates.")
        ag.addWidget(self.chk_ssl, 0, 4)

        mode_row = QHBoxLayout()
        self.rb_password = QRadioButton("Email & Password")
        self.rb_token = QRadioButton("API Token")
        self.rb_password.setChecked(True)
        self.rb_password.toggled.connect(self._update_auth_fields)
        mode_row.addWidget(self.rb_password)
        mode_row.addWidget(self.rb_token)
        mode_row.addStretch(1)
        ag.addLayout(mode_row, 1, 1, 1, 4)

        self.lbl_email = QLabel("Email")
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("user@studio.com")
        self.lbl_pass = QLabel("Password")
        self.pass_edit = QLineEdit()
        self.pass_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.lbl_totp = QLabel("2FA Code")
        self.totp_edit = QLineEdit()
        self.totp_edit.setPlaceholderText("Optional")
        self.totp_edit.setMaximumWidth(100)

        ag.addWidget(self.lbl_email, 2, 0)
        ag.addWidget(self.email_edit, 2, 1)
        ag.addWidget(self.lbl_pass, 2, 2)
        ag.addWidget(self.pass_edit, 2, 3)

        totp_row = QHBoxLayout()
        totp_row.addWidget(self.lbl_totp)
        totp_row.addWidget(self.totp_edit)
        ag.addLayout(totp_row, 2, 4)

        self.lbl_token = QLabel("API Token")
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Paste Kitsu access token")
        ag.addWidget(self.lbl_token, 3, 0)
        ag.addWidget(self.token_edit, 3, 1, 1, 4)

        btn_row = QHBoxLayout()
        self.btn_connect = QPushButton("Connect / Sign In")
        self.btn_connect.clicked.connect(self._on_connect)
        self.btn_logout = QPushButton("Sign Out")
        self.btn_logout.clicked.connect(self._on_logout)
        self.btn_logout.setEnabled(False)
        self.status_lbl = QLabel("Not connected")
        self.status_lbl.setStyleSheet("color: #8a8f98;")
        btn_row.addWidget(self.btn_connect)
        btn_row.addWidget(self.btn_logout)
        btn_row.addSpacing(12)
        btn_row.addWidget(self.status_lbl, 1)
        ag.addLayout(btn_row, 4, 0, 1, 5)

        layout.addWidget(auth_box)

        # 2. Project / Episode / Sequence Filter
        filter_box = QGroupBox("Project & Shots")
        fg = QGridLayout(filter_box)

        fg.addWidget(QLabel("Project"), 0, 0)
        self.cmb_project = QComboBox()
        self.cmb_project.currentIndexChanged.connect(self._on_project_changed)
        fg.addWidget(self.cmb_project, 0, 1, 1, 2)

        self.chk_closed = QCheckBox("Include closed")
        self.chk_closed.toggled.connect(self._on_refresh_projects)
        fg.addWidget(self.chk_closed, 0, 3)

        self.btn_refresh = QPushButton("Refresh")
        self.btn_refresh.clicked.connect(self._on_refresh_projects)
        fg.addWidget(self.btn_refresh, 0, 4)

        fg.addWidget(QLabel("Episode"), 1, 0)
        self.cmb_episode = QComboBox()
        self.cmb_episode.currentIndexChanged.connect(self._on_episode_changed)
        fg.addWidget(self.cmb_episode, 1, 1)

        fg.addWidget(QLabel("Sequence"), 1, 2)
        self.cmb_sequence = QComboBox()
        fg.addWidget(self.cmb_sequence, 1, 3)

        self.btn_fetch = QPushButton("Fetch Shots")
        self.btn_fetch.setStyleSheet("font-weight: bold;")
        self.btn_fetch.clicked.connect(self._on_fetch_shots)
        fg.addWidget(self.btn_fetch, 1, 4)

        fg.addWidget(QLabel("Search"), 2, 0)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Filter shots by name, sequence, episode or artist...")
        self.search_edit.textChanged.connect(self._apply_filter)
        fg.addWidget(self.search_edit, 2, 1, 1, 4)

        # Visual Column Filter Matrix (Prepare, Compositing, Assignations, Other Columns)
        cols_row = QHBoxLayout()
        cols_row.setSpacing(6)

        self.flt_prepare = _KitsuFilterColumn("PREPARE")
        self.flt_prepare.changed.connect(self._apply_filter)
        cols_row.addWidget(self.flt_prepare, 1)

        self.flt_compositing = _KitsuFilterColumn("COMPOSITING")
        self.flt_compositing.changed.connect(self._apply_filter)
        cols_row.addWidget(self.flt_compositing, 1)

        self.flt_assignee = _KitsuFilterColumn("ASSIGNATIONS")
        self.flt_assignee.changed.connect(self._apply_filter)
        cols_row.addWidget(self.flt_assignee, 1)

        self.flt_other = _KitsuFilterColumn("OTHER COLUMNS")
        self.cmb_other_col = QComboBox()
        self.cmb_other_col.addItem("Any Column", "")
        self.cmb_other_col.currentIndexChanged.connect(self._on_other_col_changed)
        self.flt_other.header_extra.addWidget(self.cmb_other_col)
        self.flt_other.changed.connect(self._apply_filter)
        cols_row.addWidget(self.flt_other, 1)

        fg.addLayout(cols_row, 3, 0, 1, 5)

        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        self.filter_summary_lbl = QLabel("Showing 0 / 0 shots")
        self.filter_summary_lbl.setStyleSheet("color: #9aa0a8; font-size: 11px;")
        self.btn_clear_filters = QPushButton("Clear Filters")
        self.btn_clear_filters.setFixedHeight(24)
        self.btn_clear_filters.clicked.connect(self._clear_all_filters)

        meta_row.addWidget(self.filter_summary_lbl)
        meta_row.addWidget(self.btn_clear_filters)
        meta_row.addSpacing(10)
        meta_row.addWidget(QLabel("Preset:"))
        self.cmb_filter_preset = QComboBox()
        self.cmb_filter_preset.setMinimumWidth(140)
        self.cmb_filter_preset.addItem("(Select preset)", "")
        self.cmb_filter_preset.currentIndexChanged.connect(self._on_filter_preset_selected)
        self.btn_save_filter_preset = QPushButton("Save")
        self.btn_save_filter_preset.setFixedHeight(24)
        self.btn_save_filter_preset.setToolTip("Save current column filters as a quick preset")
        self.btn_save_filter_preset.clicked.connect(self._save_filter_preset)
        self.btn_del_filter_preset = QPushButton("Del")
        self.btn_del_filter_preset.setFixedHeight(24)
        self.btn_del_filter_preset.setToolTip("Delete selected filter preset")
        self.btn_del_filter_preset.clicked.connect(self._delete_filter_preset)

        meta_row.addWidget(self.cmb_filter_preset)
        meta_row.addWidget(self.btn_save_filter_preset)
        meta_row.addWidget(self.btn_del_filter_preset)
        meta_row.addStretch(1)

        self.chk_thumbs = QCheckBox("Thumbnails")
        self.chk_thumbs.setToolTip("Load shot preview thumbnails from Kitsu")
        self.chk_thumbs.toggled.connect(self._maybe_load_thumbnails)
        meta_row.addWidget(self.chk_thumbs)
        fg.addLayout(meta_row, 4, 0, 1, 5)

        layout.addWidget(filter_box)

        # 3. Shots Preview Tree
        self.shot_tree = QTreeWidget()
        self.shot_tree.setIconSize(QSize(48, 27))
        self.shot_tree.setHeaderLabels([
            "SHOT", "EPISODE", "SEQUENCE", "FRAMES",
            "ASSIGNATIONS", "PREPARE", "COMPOSITING", "INFO",
        ])
        self.shot_tree.setRootIsDecorated(False)
        self.shot_tree.setUniformRowHeights(True)
        self.shot_tree.itemChanged.connect(self._update_selected_count)
        hdr = self.shot_tree.header()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.shot_tree.setColumnWidth(1, 90)
        self.shot_tree.setColumnWidth(2, 100)
        self.shot_tree.setColumnWidth(3, 65)
        self.shot_tree.setColumnWidth(4, 150)
        self.shot_tree.setColumnWidth(5, 105)
        self.shot_tree.setColumnWidth(6, 105)
        self.shot_tree.setColumnWidth(7, 120)
        layout.addWidget(self.shot_tree, 1)

        # 4. Bottom selection + import buttons
        bottom = QHBoxLayout()
        self.btn_sel_all = QPushButton("Select All")
        self.btn_sel_none = QPushButton("Select None")
        self.btn_sel_vis = QPushButton("Select Visible")
        self.btn_sel_all.clicked.connect(lambda: self._set_checks(True, visible_only=False))
        self.btn_sel_none.clicked.connect(lambda: self._set_checks(False, visible_only=False))
        self.btn_sel_vis.clicked.connect(lambda: self._set_checks(True, visible_only=True))
        self.count_lbl = QLabel("0 / 0 selected")
        bottom.addWidget(self.btn_sel_all)
        bottom.addWidget(self.btn_sel_none)
        bottom.addWidget(self.btn_sel_vis)
        bottom.addSpacing(8)
        bottom.addWidget(self.count_lbl)
        bottom.addStretch(1)

        self.btn_batch_kitsu = QPushButton("Batch Kitsu...")
        self.btn_batch_kitsu.setToolTip("Update task status and optional comment for all checked shots in Kitsu")
        self.btn_batch_kitsu.clicked.connect(self._on_batch_kitsu_update)
        self.btn_append = QPushButton("Append to Shot List")
        self.btn_replace = QPushButton("Replace Shot List")
        self.btn_replace.setStyleSheet("font-weight: bold;")
        self.btn_close = QPushButton("Close")
        self.btn_append.clicked.connect(lambda: self._emit_import(replace=False))
        self.btn_replace.clicked.connect(lambda: self._emit_import(replace=True))
        self.btn_close.clicked.connect(self.accept)
        bottom.addWidget(self.btn_batch_kitsu)
        bottom.addWidget(self.btn_append)
        bottom.addWidget(self.btn_replace)
        bottom.addWidget(self.btn_close)
        layout.addLayout(bottom)

        self._update_auth_fields()
        self._set_project_controls_enabled(False)

    def _load_config(self):
        self.url_edit.setText(self.config.get("url", ""))
        self.email_edit.setText(self.config.get("email", ""))
        self.chk_ssl.setChecked(bool(self.config.get("verify_ssl", True)))
        if self.config.get("auth_mode") == "token":
            self.rb_token.setChecked(True)
        else:
            self.rb_password.setChecked(True)
        self._filter_presets: dict[str, dict] = dict(self.config.get("filter_presets") or {})
        self._refresh_filter_presets_combo()

    def export_config(self) -> dict:
        tokens = self.client.get_tokens()
        return {
            "url": self.url_edit.text().strip(),
            "email": self.email_edit.text().strip(),
            "verify_ssl": self.chk_ssl.isChecked(),
            "auth_mode": "token" if self.rb_token.isChecked() else "password",
            "session_tokens": tokens if tokens.get("access_token") else None,
            "project_id": self.cmb_project.currentData() or self.config.get("project_id", ""),
            "episode_id": self.cmb_episode.currentData() or "",
            "sequence_id": self.cmb_sequence.currentData() or "",
            "filter_presets": dict(getattr(self, "_filter_presets", {})),
        }

    def _update_auth_fields(self):
        is_token = self.rb_token.isChecked()
        for w in (self.lbl_email, self.email_edit, self.lbl_pass, self.pass_edit,
                  self.lbl_totp, self.totp_edit):
            w.setVisible(not is_token)
        self.lbl_token.setVisible(is_token)
        self.token_edit.setVisible(is_token)

    def _set_project_controls_enabled(self, enabled: bool):
        for w in (self.cmb_project, self.chk_closed, self.btn_refresh,
                  self.cmb_episode, self.cmb_sequence, self.btn_fetch):
            w.setEnabled(enabled)

    def _set_busy(self, busy: bool, msg: str = ""):
        self.btn_connect.setEnabled(not busy)
        self.btn_fetch.setEnabled(not busy and self.cmb_project.count() > 0)
        self.btn_refresh.setEnabled(not busy and bool(self.client.access_token))
        if msg:
            self.status_lbl.setText(msg)
            self.status_lbl.setStyleSheet("color: #3aa0ff;")

    def _set_connected_state(self, user: dict | None):
        name = ""
        if isinstance(user, dict):
            name = user.get("full_name") or user.get("email") or "User"
        self.status_lbl.setText(f"Connected as {name}" if name else "Connected")
        self.status_lbl.setStyleSheet("color: #5cd67d; font-weight: bold;")
        self.btn_logout.setEnabled(True)
        self._set_project_controls_enabled(True)

    def _start_worker(self, action: str, params: dict | None = None):
        if self._worker is not None and self._worker.isRunning():
            return
        self._set_busy(True, f"Kitsu: {action}...")
        self._worker = KitsuWorker(self.client, action, params)
        self._worker.finished_ok.connect(self._on_worker_ok)
        self._worker.failed.connect(self._on_worker_failed)
        self._worker.start()

    def _on_connect(self):
        url = self.url_edit.text().strip()
        if not url:
            QMessageBox.warning(self, APP_NAME, "Enter the Kitsu server URL first.")
            return
        if self.rb_token.isChecked():
            token = self.token_edit.text().strip()
            if not token:
                QMessageBox.warning(self, APP_NAME, "Enter your Kitsu API token.")
                return
            params = {
                "url": url,
                "verify_ssl": self.chk_ssl.isChecked(),
                "auth_mode": "token",
                "token": token,
                "open_only": not self.chk_closed.isChecked(),
            }
        else:
            email = self.email_edit.text().strip()
            password = self.pass_edit.text()
            if not email or not password:
                QMessageBox.warning(self, APP_NAME, "Enter both Kitsu email and password.")
                return
            params = {
                "url": url,
                "verify_ssl": self.chk_ssl.isChecked(),
                "auth_mode": "password",
                "email": email,
                "password": password,
                "totp": self.totp_edit.text().strip(),
                "open_only": not self.chk_closed.isChecked(),
            }
        self._start_worker("login", params)

    def _on_logout(self):
        self.client.logout()
        self.config["session_tokens"] = None
        self._projects = []
        self._episodes = []
        self._sequences = []
        self._records = []
        self.cmb_project.clear()
        self.cmb_episode.clear()
        self.cmb_sequence.clear()
        self.shot_tree.clear()
        self._update_selected_count()
        self.btn_logout.setEnabled(False)
        self._set_project_controls_enabled(False)
        self.status_lbl.setText("Signed out")
        self.status_lbl.setStyleSheet("color: #8a8f98;")

    def _on_refresh_projects(self):
        if not self.client.access_token:
            return
        self._start_worker("projects", {"open_only": not self.chk_closed.isChecked()})

    def _on_project_changed(self):
        project_id = self.cmb_project.currentData()
        self.cmb_episode.blockSignals(True)
        self.cmb_episode.clear()
        self.cmb_episode.blockSignals(False)
        self.cmb_sequence.clear()
        if project_id:
            self._start_worker("hierarchy", {"project_id": project_id})

    def _on_episode_changed(self):
        ep_id = self.cmb_episode.currentData()
        self.cmb_sequence.clear()
        self.cmb_sequence.addItem("All Sequences", "")
        for seq in self._sequences:
            if ep_id and seq.get("parent_id") != ep_id:
                continue
            self.cmb_sequence.addItem(seq.get("name", ""), seq.get("id", ""))

    def _on_fetch_shots(self):
        project_id = self.cmb_project.currentData()
        if not project_id:
            return
        self._start_worker(
            "shots",
            {
                "project_id": project_id,
                "episode_id": self.cmb_episode.currentData() or None,
                "sequence_id": self.cmb_sequence.currentData() or None,
            },
        )

    def _on_worker_ok(self, action: str, payload: dict):
        self._set_busy(False)
        if action in ("login", "restore"):
            self._set_connected_state(payload.get("user"))
            self._populate_projects(payload.get("projects", []))
        elif action == "projects":
            self._set_connected_state(self.client.user)
            self._populate_projects(payload.get("projects", []))
        elif action == "hierarchy":
            self._set_connected_state(self.client.user)
            self._episodes = payload.get("episodes", [])
            self._sequences = payload.get("sequences", [])
            if payload.get("task_types"):
                self.project_task_types = payload["task_types"]
            if payload.get("task_statuses"):
                self.project_task_statuses = payload["task_statuses"]
            self.cmb_episode.blockSignals(True)
            self.cmb_episode.clear()
            self.cmb_episode.addItem("All Episodes", "")
            for ep in self._episodes:
                self.cmb_episode.addItem(ep.get("name", ""), ep.get("id", ""))
            self.cmb_episode.setEnabled(bool(self._episodes))
            saved_ep = self.config.get("episode_id", "")
            if saved_ep:
                idx = self.cmb_episode.findData(saved_ep)
                if idx >= 0:
                    self.cmb_episode.setCurrentIndex(idx)
            self.cmb_episode.blockSignals(False)
            self._on_episode_changed()
            saved_seq = self.config.get("sequence_id", "")
            if saved_seq:
                idx = self.cmb_sequence.findData(saved_seq)
                if idx >= 0:
                    self.cmb_sequence.setCurrentIndex(idx)
        elif action == "shots":
            self._set_connected_state(self.client.user)
            self._records = payload.get("shots", [])
            self._populate_shots()

    def _on_worker_failed(self, action: str, message: str):
        self._set_busy(False)
        if action == "restore":
            self.status_lbl.setText("Saved session expired — please sign in")
            self.status_lbl.setStyleSheet("color: #ff9f43;")
            return
        self.status_lbl.setText(message)
        self.status_lbl.setStyleSheet("color: #ff4d4d;")

    def _populate_projects(self, projects: list[dict]):
        self._projects = projects
        self.cmb_project.blockSignals(True)
        self.cmb_project.clear()
        for prj in projects:
            self.cmb_project.addItem(prj.get("name", ""), prj.get("id", ""))
        saved_id = self.config.get("project_id", "")
        if saved_id:
            idx = self.cmb_project.findData(saved_id)
            if idx >= 0:
                self.cmb_project.setCurrentIndex(idx)
        self.cmb_project.blockSignals(False)
        self._on_project_changed()

    @staticmethod
    def _task_status_for(rec: dict, col_name: str) -> str:
        tasks = rec.get("tasks") or {}
        wanted = col_name.lower()
        for tname, tinfo in tasks.items():
            if tname.lower() == wanted:
                return str(tinfo.get("status") or tinfo.get("status_short") or "")
        return ""

    def _populate_task_filters(self):
        assignee_counts: dict[str, int] = {}
        prep_counts: dict[str, int] = {}
        comp_counts: dict[str, int] = {}
        other_cols: set[str] = set()
        me_count = 0
        unassigned_count = 0
        me_id = str((self.client.user or {}).get("id") or "")
        me_name = str((self.client.user or {}).get("full_name") or "").lower()

        for rec in self._records:
            rec_assignees = rec.get("assignees") or []
            rec_ids = rec.get("assignee_ids") or []
            if not rec_assignees:
                unassigned_count += 1
            if (me_id and me_id in rec_ids) or (me_name and any(str(a).lower() == me_name for a in rec_assignees)):
                me_count += 1
            for a in rec_assignees:
                if a:
                    sa = str(a)
                    assignee_counts[sa] = assignee_counts.get(sa, 0) + 1
            for tname, tinfo in (rec.get("tasks") or {}).items():
                st = str(tinfo.get("status") or tinfo.get("status_short") or "").strip()
                low = tname.lower()
                if low == "prepare" and st:
                    prep_counts[st] = prep_counts.get(st, 0) + 1
                elif low == "compositing" and st:
                    comp_counts[st] = comp_counts.get(st, 0) + 1
                else:
                    other_cols.add(tname)

        assignee_items = [
            ("Assigned to Me", "__ME__", me_count),
            ("Unassigned", "__NONE__", unassigned_count),
        ]
        assignee_items.extend(
            (a, a, assignee_counts[a]) for a in sorted(assignee_counts, key=str.lower)
        )
        self.flt_assignee.set_items(assignee_items)
        self.flt_prepare.set_items([(s, s, prep_counts[s]) for s in sorted(prep_counts, key=str.lower)])
        self.flt_compositing.set_items([(s, s, comp_counts[s]) for s in sorted(comp_counts, key=str.lower)])

        prev_col = self.cmb_other_col.currentData() or ""
        self.cmb_other_col.blockSignals(True)
        self.cmb_other_col.clear()
        self.cmb_other_col.addItem("Any Column", "")
        for c in sorted(other_cols, key=str.lower):
            self.cmb_other_col.addItem(c, c)
        if prev_col:
            idx = self.cmb_other_col.findData(prev_col)
            if idx >= 0:
                self.cmb_other_col.setCurrentIndex(idx)
        self.cmb_other_col.blockSignals(False)
        self._on_other_col_changed()

    def _on_other_col_changed(self):
        col = self.cmb_other_col.currentData() or ""
        status_counts: dict[str, int] = {}
        for rec in self._records:
            if col:
                st = self._task_status_for(rec, col)
                if st:
                    status_counts[st] = status_counts.get(st, 0) + 1
            else:
                seen_for_rec: set[str] = set()
                for tname, tinfo in (rec.get("tasks") or {}).items():
                    if tname.lower() not in ("prepare", "compositing"):
                        st = str(tinfo.get("status") or "").strip()
                        if st and st not in seen_for_rec:
                            seen_for_rec.add(st)
                            status_counts[st] = status_counts.get(st, 0) + 1
        self.flt_other.set_items([(s, s, status_counts[s]) for s in sorted(status_counts, key=str.lower)])
        self._apply_filter()

    def _clear_all_filters(self):
        self.search_edit.clear()
        self.flt_prepare.set_selected_values(set())
        self.flt_compositing.set_selected_values(set())
        self.flt_assignee.set_selected_values(set())
        self.cmb_other_col.blockSignals(True)
        self.cmb_other_col.setCurrentIndex(0)
        self.cmb_other_col.blockSignals(False)
        self.flt_other.set_selected_values(set())
        self._on_other_col_changed()

    def _refresh_filter_presets_combo(self):
        if not hasattr(self, "cmb_filter_preset"):
            return
        cur = self.cmb_filter_preset.currentData() or ""
        self.cmb_filter_preset.blockSignals(True)
        self.cmb_filter_preset.clear()
        self.cmb_filter_preset.addItem("(Select preset)", "")
        for name in sorted(getattr(self, "_filter_presets", {}), key=str.lower):
            self.cmb_filter_preset.addItem(name, name)
        if cur:
            idx = self.cmb_filter_preset.findData(cur)
            if idx >= 0:
                self.cmb_filter_preset.setCurrentIndex(idx)
        self.cmb_filter_preset.blockSignals(False)

    def _on_filter_preset_selected(self):
        name = self.cmb_filter_preset.currentData() or ""
        preset = getattr(self, "_filter_presets", {}).get(name)
        if not isinstance(preset, dict):
            return
        self.flt_prepare.set_selected_values(set(preset.get("prepare") or []))
        self.flt_compositing.set_selected_values(set(preset.get("compositing") or []))
        self.flt_assignee.set_selected_values(set(preset.get("assignee") or []))
        other_col = str(preset.get("other_col") or "")
        self.cmb_other_col.blockSignals(True)
        idx = self.cmb_other_col.findData(other_col)
        self.cmb_other_col.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_other_col.blockSignals(False)
        self._on_other_col_changed()
        self.flt_other.set_selected_values(set(preset.get("other_statuses") or []))
        self._apply_filter()

    def _save_filter_preset(self):
        name, ok = QInputDialog.getText(self, "Save Filter Preset", "Preset name:")
        name = name.strip() if ok else ""
        if not name:
            return
        self._filter_presets[name] = {
            "prepare": sorted(self.flt_prepare.selected_values()),
            "compositing": sorted(self.flt_compositing.selected_values()),
            "assignee": sorted(self.flt_assignee.selected_values()),
            "other_col": self.cmb_other_col.currentData() or "",
            "other_statuses": sorted(self.flt_other.selected_values()),
        }
        self._refresh_filter_presets_combo()
        idx = self.cmb_filter_preset.findData(name)
        if idx >= 0:
            self.cmb_filter_preset.blockSignals(True)
            self.cmb_filter_preset.setCurrentIndex(idx)
            self.cmb_filter_preset.blockSignals(False)

    def _delete_filter_preset(self):
        name = self.cmb_filter_preset.currentData() or ""
        if not name or name not in self._filter_presets:
            return
        del self._filter_presets[name]
        self._refresh_filter_presets_combo()

    def _populate_shots(self):
        self._populate_task_filters()
        self.shot_tree.blockSignals(True)
        self.shot_tree.clear()
        for idx, rec in enumerate(self._records):
            frames = rec.get("frames")
            info_parts = []
            if rec.get("fps"):
                info_parts.append(f"{rec['fps']} fps")
            if rec.get("resolution"):
                info_parts.append(str(rec["resolution"]))
            assignees_text = ", ".join(rec.get("assignees") or [])
            prep_text = self._task_status_for(rec, "Prepare")
            comp_text = self._task_status_for(rec, "Compositing")
            item = QTreeWidgetItem([
                rec.get("name", ""),
                rec.get("episode", ""),
                rec.get("sequence", ""),
                frames_text(frames),
                assignees_text,
                prep_text,
                comp_text,
                "  ".join(info_parts),
            ])
            other_tip = [
                f"{tname}: {tinfo.get('status', '')}"
                for tname, tinfo in sorted((rec.get("tasks") or {}).items())
            ]
            if other_tip:
                item.setToolTip(0, "\n".join(other_tip))
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(0, Qt.CheckState.Checked)
            item.setData(0, ROLE_INDEX, idx)
            self.shot_tree.addTopLevelItem(item)
        self.shot_tree.blockSignals(False)
        self._apply_filter()
        self._update_selected_count()
        self._maybe_load_thumbnails()

    def _maybe_load_thumbnails(self):
        if self._thumb_worker is not None and self._thumb_worker.isRunning():
            self._thumb_worker.requestInterruption()
            self._thumb_worker.wait(500)
        if not self.chk_thumbs.isChecked() or not self._records:
            return
        pending: list[tuple[int, str]] = []
        for i in range(self.shot_tree.topLevelItemCount()):
            item = self.shot_tree.topLevelItem(i)
            idx = item.data(0, ROLE_INDEX)
            if not isinstance(idx, int) or idx >= len(self._records):
                continue
            tid = str(self._records[idx].get("thumbnail_id") or "")
            if not tid:
                continue
            if tid in self._thumb_cache:
                item.setIcon(0, self._thumb_cache[tid])
            else:
                pending.append((idx, tid))
        if pending:
            self._thumb_worker = KitsuThumbWorker(self.client, pending)
            self._thumb_worker.thumb_ready.connect(self._on_thumb_ready)
            self._thumb_worker.start()

    def _on_thumb_ready(self, rec_idx: int, raw: bytes):
        pm = QPixmap()
        if not pm.loadFromData(raw):
            return
        icon = QIcon(pm.scaled(48, 27, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        if 0 <= rec_idx < len(self._records):
            tid = str(self._records[rec_idx].get("thumbnail_id") or "")
            if tid:
                self._thumb_cache[tid] = icon
        for i in range(self.shot_tree.topLevelItemCount()):
            item = self.shot_tree.topLevelItem(i)
            if item.data(0, ROLE_INDEX) == rec_idx:
                item.setIcon(0, icon)
                break

    def _apply_filter(self):
        needle = self.search_edit.text().strip().lower()
        assignees = self.flt_assignee.selected_values()
        prep_statuses = self.flt_prepare.selected_values()
        comp_statuses = self.flt_compositing.selected_values()
        other_col = self.cmb_other_col.currentData() or ""
        other_statuses = self.flt_other.selected_values()
        me_id = str((self.client.user or {}).get("id") or "")
        me_name = str((self.client.user or {}).get("full_name") or "").lower()

        total_rows = self.shot_tree.topLevelItemCount()
        visible_rows = 0
        for i in range(total_rows):
            item = self.shot_tree.topLevelItem(i)
            idx = item.data(0, ROLE_INDEX)
            rec = self._records[idx] if isinstance(idx, int) and idx < len(self._records) else {}
            haystack = " ".join(item.text(c).lower() for c in (0, 1, 2, 4, 5, 6))
            visible = filter_kitsu_record(
                rec,
                needle=needle,
                haystack=haystack,
                assignees=assignees,
                prep_statuses=prep_statuses,
                comp_statuses=comp_statuses,
                other_col=other_col,
                other_statuses=other_statuses,
                me_id=me_id,
                me_name=me_name,
            )
            item.setHidden(not visible)
            if visible:
                visible_rows += 1

        if hasattr(self, "filter_summary_lbl"):
            self.filter_summary_lbl.setText(f"Showing {visible_rows} / {total_rows} shots")

        # Auto-sync selection to visible (filtered) shots so hidden shots are not imported
        self.shot_tree.blockSignals(True)
        for i in range(total_rows):
            it = self.shot_tree.topLevelItem(i)
            it.setCheckState(0, Qt.CheckState.Unchecked if it.isHidden() else Qt.CheckState.Checked)
        self.shot_tree.blockSignals(False)
        self._update_selected_count()

    def _set_checks(self, checked: bool, visible_only: bool):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.shot_tree.blockSignals(True)
        for i in range(self.shot_tree.topLevelItemCount()):
            item = self.shot_tree.topLevelItem(i)
            if visible_only and item.isHidden():
                continue
            item.setCheckState(0, state)
        self.shot_tree.blockSignals(False)
        self._update_selected_count()

    def _update_selected_count(self, *_):
        total = self.shot_tree.topLevelItemCount()
        visible = 0
        selected = 0
        for i in range(total):
            it = self.shot_tree.topLevelItem(i)
            if not it.isHidden():
                visible += 1
            if it.checkState(0) == Qt.CheckState.Checked:
                selected += 1
        if visible < total:
            self.count_lbl.setText(f"{selected} / {visible} filtered ({total} total)")
        else:
            self.count_lbl.setText(f"{selected} / {total} selected")
        self.btn_batch_kitsu.setEnabled(selected > 0)
        self.btn_append.setEnabled(selected > 0)
        self.btn_replace.setEnabled(selected > 0)

    def _on_batch_kitsu_update(self):
        project_id = self.cmb_project.currentData() or ""
        if not project_id or not self.client.access_token:
            QMessageBox.warning(self, APP_NAME, "Connect to Kitsu and select a project first.")
            return
        checked_recs = []
        for i in range(self.shot_tree.topLevelItemCount()):
            it = self.shot_tree.topLevelItem(i)
            if it.checkState(0) == Qt.CheckState.Checked:
                idx = it.data(0, ROLE_INDEX)
                if isinstance(idx, int) and idx < len(self._records):
                    checked_recs.append(self._records[idx])
        if not checked_recs:
            return
        task_types = sorted({
            tname for rec in self._records for tname in (rec.get("tasks") or {}).keys()
        }, key=str.lower)
        statuses = sorted({
            str(tinfo.get("status") or "").strip()
            for rec in self._records
            for tinfo in (rec.get("tasks") or {}).values()
            if str(tinfo.get("status") or "").strip()
        }, key=str.lower)
        dlg = studio_dialogs.BatchKitsuUpdateDialog(len(checked_recs), task_types, statuses, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        task_col, status_name, comment_text = dlg.values()
        if not task_col or not status_name:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        ok_cnt = 0
        fail_msgs = []
        try:
            for rec in checked_recs:
                sid = str(rec.get("id") or "")
                if not sid:
                    continue
                try:
                    self.client.update_shot_task(
                        project_id=project_id,
                        shot_id=sid,
                        task_type_name=task_col,
                        status_name=status_name,
                        comment=comment_text,
                    )
                    ok_cnt += 1
                except Exception as exc:
                    fail_msgs.append(f"{rec.get('name', sid)}: {exc}")
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self,
            APP_NAME,
            f"Batch updated {ok_cnt} / {len(checked_recs)} shot(s) ({task_col} → {status_name})."
            + ("\n\nErrors:\n" + "\n".join(fail_msgs[:5]) if fail_msgs else ""),
        )
        self._on_fetch_shots()

    def _emit_import(self, replace: bool):
        chosen = []
        for i in range(self.shot_tree.topLevelItemCount()):
            item = self.shot_tree.topLevelItem(i)
            if item.checkState(0) == Qt.CheckState.Checked:
                idx = item.data(0, ROLE_INDEX)
                if isinstance(idx, int) and 0 <= idx < len(self._records):
                    chosen.append(self._records[idx])
        if not chosen:
            return
        prj_name = self.cmb_project.currentText() or "Kitsu"
        prj_id = str(self.cmb_project.currentData() or "")
        self.import_requested.emit(chosen, replace, prj_name, prj_id)
        self.accept()


def resolve_kitsu_targets_for_shot(
    shot_dept: str,
    targets: list[tuple[str, str]],
    smart_dept: bool = True,
) -> list[tuple[str, str]]:
    """Filter/route Kitsu targets based on shot.dept ('prep' / 'comp') when smart_dept is enabled."""
    if not smart_dept or not targets:
        return list(targets)
    dept = (shot_dept or "").strip().lower()
    if dept == "prep":
        prep_targets = [t for t in targets if "prep" in t[0].lower()]
        return prep_targets if prep_targets else list(targets)
    if dept == "comp":
        non_prep = [t for t in targets if "prep" not in t[0].lower()]
        return non_prep if non_prep else list(targets)
    return list(targets)


def keep_only_selected_duplicate(shots: list[Shot], keep_index: int) -> tuple[list[Shot], int]:
    """Remove sibling duplicate Shot rows matching shots[keep_index] and clear duplicate_warning."""
    if not (0 <= keep_index < len(shots)):
        return shots, 0
    chosen = shots[keep_index]
    key = (chosen.name.strip().lower(), chosen.dept.strip().lower())
    kept: list[Shot] = []
    removed = 0
    for idx, s in enumerate(shots):
        s_key = (s.name.strip().lower(), s.dept.strip().lower())
        if idx != keep_index and s_key == key:
            removed += 1
            continue
        if idx == keep_index and s.scan is not None:
            s.scan.duplicate_warning = ""
        kept.append(s)
    return kept, removed


class _CheckableDropdownButton(QPushButton):
    """Multi-select checkable dropdown button using a scrollable QMenu."""

    selectionChanged = Signal()

    def __init__(self, prefix: str, searchable: bool = False, parent=None):
        super().__init__(parent)
        self._prefix = prefix
        self._searchable = searchable
        self._items: list[tuple[str, str]] = []  # (label, value)
        self._selected: set[str] = set()
        self._checks: dict[str, QCheckBox] = {}
        self._menu = QMenu(self)
        self._build_menu()
        self.clicked.connect(self._open_menu)
        self._update_label()

    def _build_menu(self):
        self._menu.clear()
        self._checks.clear()
        panel = QWidget(self._menu)
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(4)

        top = QHBoxLayout()
        btn_all = QPushButton("All (Clear)")
        btn_all.setStyleSheet("font-size: 11px; padding: 2px 8px;")
        btn_all.clicked.connect(self.clear_selection)
        top.addWidget(btn_all)
        lay.addLayout(top)

        self._search = None
        if self._searchable:
            self._search = QLineEdit()
            self._search.setPlaceholderText("Search...")
            self._search.setClearButtonEnabled(True)
            self._search.textChanged.connect(self._apply_search)
            lay.addWidget(self._search)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFixedWidth(220)
        scroll.setMaximumHeight(240)
        body = QWidget()
        self._body_lay = QVBoxLayout(body)
        self._body_lay.setContentsMargins(2, 2, 2, 2)
        self._body_lay.setSpacing(3)
        self._body_lay.addStretch(1)
        scroll.setWidget(body)
        lay.addWidget(scroll)

        wa = QWidgetAction(self._menu)
        wa.setDefaultWidget(panel)
        self._menu.addAction(wa)

    def _open_menu(self):
        if self._search is not None:
            self._search.clear()
            self._search.setFocus()
        self._menu.exec(self.mapToGlobal(self.rect().bottomLeft()))

    def _apply_search(self, text: str):
        needle = (text or "").strip().lower()
        for val, cb in self._checks.items():
            cb.setVisible(not needle or needle in cb.text().lower())

    def set_items(self, items: list[tuple[str, str]]):
        """items: list of (display_label, value)."""
        self._items = list(items)
        while self._body_lay.count() > 1:
            it = self._body_lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.deleteLater()
        self._checks.clear()
        for label, val in self._items:
            cb = QCheckBox(label)
            cb.setChecked(val in self._selected)
            cb.toggled.connect(lambda checked, v=val: self._on_check_toggled(v, checked))
            self._checks[val] = cb
            self._body_lay.insertWidget(self._body_lay.count() - 1, cb)
        self._update_label()

    def _on_check_toggled(self, val: str, checked: bool):
        if checked:
            self._selected.add(val)
        else:
            self._selected.discard(val)
        self._update_label()
        self.selectionChanged.emit()

    def selected_values(self) -> list[str]:
        return [v for _, v in self._items if v in self._selected] + [
            v for v in sorted(self._selected) if all(v != val for _, val in self._items)
        ]

    def set_selected_values(self, values: list[str] | set[str]):
        self._selected = {str(v) for v in (values or []) if str(v)}
        for val, cb in self._checks.items():
            cb.blockSignals(True)
            cb.setChecked(val in self._selected)
            cb.blockSignals(False)
        self._update_label()

    def clear_selection(self):
        self.set_selected_values(set())
        self.selectionChanged.emit()

    def _update_label(self):
        if not self._selected:
            self.setText(f"{self._prefix}: All ▾")
            return
        labels = [lbl for lbl, val in self._items if val in self._selected]
        if not labels:
            labels = sorted(self._selected)
        if len(labels) == 1:
            txt = labels[0]
            if txt == "Assigned to Me":
                txt = "Me"
            elif len(txt) > 12:
                txt = txt[:11] + "…"
            self.setText(f"{self._prefix}: {txt} ▾")
        else:
            self.setText(f"{self._prefix}: {len(labels)} sel ▾")


class KitsuQuickFetchWorker(QThread):
    """Fetch Kitsu project metadata or filtered shot records asynchronously."""

    meta_ready = Signal(list, list, list)            # task_types, statuses, persons
    shots_ready = Signal(list, list, list, list, bool)  # records, task_types, statuses, persons, replace
    failed = Signal(str)

    def __init__(
        self,
        client: kitsu_client.KitsuClient,
        project_id: str,
        *,
        meta_only: bool = False,
        replace: bool = True,
    ):
        super().__init__()
        self.client = client
        self.project_id = project_id
        self.meta_only = meta_only
        self.replace = replace

    def run(self):
        try:
            task_types = self.client.get_task_types(self.project_id)
            statuses = self.client.get_task_statuses(self.project_id)
            persons = self.client.get_persons()
            if self.meta_only:
                self.meta_ready.emit(task_types, statuses, persons)
                return
            records = self.client.get_shots(self.project_id, include_tasks=True)
            self.shots_ready.emit(records, task_types, statuses, persons, self.replace)
        except Exception as exc:
            self.failed.emit(str(exc))


class KitsuSyncWorker(QThread):
    """Fetch Kitsu project shots, task types, statuses, and per-shot task summaries."""

    finished_sync = Signal(list, list, list, dict)  # kshots, task_types, statuses, shot_summaries
    failed = Signal(str)

    def __init__(self, client: kitsu_client.KitsuClient, project_id: str, shot_names: list[str]):
        super().__init__()
        self.client = client
        self.project_id = project_id
        self.shot_names = set(n.strip().lower() for n in shot_names if n.strip())

    def run(self):
        try:
            kshots = self.client.get_shots(self.project_id)
            task_types = self.client.get_task_types(self.project_id)
            statuses = self.client.get_task_statuses(self.project_id)
            tt_by_id = {
                str(tt["id"]): str(tt.get("short_name") or tt.get("name") or "")[:6]
                for tt in task_types
                if tt.get("id")
            }
            st_by_id = {
                str(st["id"]): str(st.get("short_name") or st.get("name") or "")
                for st in statuses
                if st.get("id")
            }
            tasks = self.client.get_project_tasks(self.project_id)
            by_entity: dict[str, list[str]] = {}
            for t in tasks:
                eid = str(t.get("entity_id") or "")
                if not eid:
                    continue
                tt_lbl = tt_by_id.get(str(t.get("task_type_id") or ""), "")
                st_lbl = st_by_id.get(str(t.get("task_status_id") or ""), "")
                if tt_lbl and st_lbl:
                    by_entity.setdefault(eid, []).append(f"{tt_lbl}:{st_lbl}")
            summaries = {eid: " | ".join(parts[:3]) for eid, parts in by_entity.items()}
            self.finished_sync.emit(kshots, task_types, statuses, summaries)
        except Exception as exc:
            self.failed.emit(str(exc))


class KitsuPublishWorker(QThread):
    """Update a shot's Kitsu task status + post path, frame-1 JPG & optional MP4 preview."""

    progress = Signal(str, str)  # log_message, color
    done = Signal(str, str)     # shot_name, log_message
    failed = Signal(str, str)   # shot_name, error_message

    def __init__(
        self,
        client: kitsu_client.KitsuClient,
        project_id: str,
        shot: Shot,
        dest_path: str,
        source_files: list[Path],
        task_type_name: str = "Compositing",
        status_name: str = "ĐợiCheck",
        upload_mp4: bool = True,
        burn_in_slate: bool = False,
        extra_targets: list[tuple[str, str]] | None = None,
    ):
        super().__init__()
        self.client = client
        self.project_id = project_id
        self.shot = shot
        self.dest_path = dest_path
        self.source_files = source_files
        self.task_type_name = task_type_name or "Compositing"
        self.status_name = status_name or "ĐợiCheck"
        self.upload_mp4 = upload_mp4
        self.burn_in_slate = burn_in_slate
        self.extra_targets = list(extra_targets or [])

    def _log(self, msg: str, color: str = ""):
        self.progress.emit(f"[Kitsu {self.shot.name}] {msg}", color)

    def run(self):
        try:
            shot_id = self.shot.kitsu_id
            if not shot_id:
                kitsu_records = self.client.get_shots(self.project_id, include_tasks=False)
                name_to_id: dict[str, str] = {}
                for rec in kitsu_records:
                    rid = str(rec.get("id") or "")
                    if not rid:
                        continue
                    raw_name = str(rec.get("name") or "").strip()
                    if raw_name:
                        name_to_id[raw_name] = rid
                    converted = shots_from_kitsu([rec])
                    if converted and converted[0].name:
                        name_to_id[converted[0].name] = rid

                if self.shot.name in name_to_id:
                    shot_id = name_to_id[self.shot.name]
                elif name_to_id:
                    matched_names = ShotIndex(list(name_to_id.keys())).match_folder(self.shot.name)
                    if len(matched_names) == 1:
                        shot_id = name_to_id[matched_names[0]]
                    elif matched_names:
                        # Prefer longest matching shot name
                        best_name = max(matched_names, key=len)
                        shot_id = name_to_id[best_name]
            if not shot_id:
                raise kitsu_client.KitsuError("Shot not found in Kitsu project.")

            revision: int | None = None
            if self.shot.scan and self.shot.scan.version_text:
                m_ver = re.search(r"v(\d+)", self.shot.scan.version_text, re.IGNORECASE)
                if m_ver:
                    revision = int(m_ver.group(1))

            with tempfile.TemporaryDirectory(prefix="dkt_thumb_") as td:
                td_path = Path(td)
                preview_file: Path | None = None
                preview_kind = ""
                if self.upload_mp4:
                    slate = ""
                    if self.burn_in_slate:
                        ver_txt = self.shot.scan.version_text if self.shot.scan else ""
                        slate = f"{self.shot.name} {ver_txt}".strip()
                    preview_file = shot_import.render_preview_mp4(
                        self.source_files,
                        td_path / f"{self.shot.name}_preview.mp4",
                        burn_in_text=slate,
                        log_cb=self._log,
                    )
                    if preview_file:
                        preview_kind = "MP4 revision"
                    else:
                        self._log("MP4 preview unavailable, falling back to frame-1 JPG...", C_ORANGE)
                if preview_file is None:
                    preview_file = shot_import.capture_first_frame_jpg(
                        self.source_files, td_path / f"{self.shot.name}_frame1.jpg", log_cb=self._log
                    )
                    if preview_file:
                        preview_kind = "JPG revision"

                self._log(f"Publishing {preview_kind or 'comment'} to {self.task_type_name} -> {self.status_name}...")
                self.client.update_shot_task_on_publish(
                    project_id=self.project_id,
                    shot_id=shot_id,
                    dest_path=self.dest_path,
                    task_type_name=self.task_type_name,
                    status_name=self.status_name,
                    preview_path=preview_file,
                    revision=revision,
                )
            rev_note = f" v{revision:02d}" if revision is not None else ""
            extra_str = f" + {preview_kind}{rev_note}" if preview_kind else ""
            updated_cols = [f"{self.task_type_name} -> {self.status_name}"]
            for ex_task, ex_status in self.extra_targets:
                if not ex_task or not ex_status:
                    continue
                if ex_task.strip().lower() == self.task_type_name.strip().lower():
                    continue
                try:
                    self.client.update_shot_task_on_publish(
                        project_id=self.project_id,
                        shot_id=shot_id,
                        dest_path=self.dest_path,
                        task_type_name=ex_task,
                        status_name=ex_status,
                    )
                    updated_cols.append(f"{ex_task} -> {ex_status}")
                except Exception as ex_exc:
                    updated_cols.append(f"{ex_task} skipped ({ex_exc})")
            self.done.emit(
                self.shot.name,
                f"Kitsu updated: {self.shot.name} {', '.join(updated_cols)} (path{extra_str})",
            )
        except Exception as exc:
            self.failed.emit(self.shot.name, f"Kitsu update failed for {self.shot.name}: {exc}")


class ShotImportDialog(QDialog):
    """Interactive column picker when auto-detection cannot identify the shot column."""

    def __init__(self, rows: list[list[str]], detected: dict, source_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Select Columns to Import — {source_name}")
        self.resize(960, 620)
        self.rows = rows
        self.detected = detected
        self.chosen_shots: list = []
        self.replace_mode = True
        self._build_ui()
        self._refresh_preview()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        info = QLabel(
            "Could not auto-detect the Shot Name column with full confidence. "
            "Choose the columns below and verify the preview before importing:"
        )
        info.setWordWrap(True)
        info.setStyleSheet("color: #ff9f43; font-weight: bold;")
        layout.addWidget(info)

        num_cols = max((len(r) for r in self.rows), default=0)
        hdr_row = self.detected.get("header_row")
        col_labels = []
        for c in range(num_cols):
            sample = ""
            if hdr_row is not None and hdr_row < len(self.rows) and c < len(self.rows[hdr_row]):
                sample = self.rows[hdr_row][c].strip()
            if not sample:
                sample = next((r[c].strip() for r in self.rows[:5] if c < len(r) and r[c].strip()), "")
            col_labels.append(f"Col {c + 1}: {sample[:28]}" if sample else f"Col {c + 1}")

        grid = QGridLayout()

        def _make_col_combo(allow_none: bool, default_idx: int) -> QComboBox:
            cmb = QComboBox()
            if allow_none:
                cmb.addItem("(None)", -1)
            for idx, lbl in enumerate(col_labels):
                cmb.addItem(lbl, idx)
            pos = cmb.findData(default_idx)
            if pos >= 0:
                cmb.setCurrentIndex(pos)
            cmb.currentIndexChanged.connect(self._refresh_preview)
            return cmb

        self.cmb_name = _make_col_combo(False, self.detected.get("name_col", 0))
        self.cmb_seq = _make_col_combo(True, self.detected.get("seq_col", -1))
        self.cmb_frames = _make_col_combo(True, self.detected.get("frames_col", -1))
        self.cmb_start = _make_col_combo(True, self.detected.get("start_col", -1))
        self.cmb_end = _make_col_combo(True, self.detected.get("end_col", -1))
        self.spin_header = QSpinBox()
        self.spin_header.setRange(-1, max(0, len(self.rows) - 1))
        self.spin_header.setValue(-1 if hdr_row is None else hdr_row)
        self.spin_header.setSpecialValueText("No header")
        self.spin_header.valueChanged.connect(self._refresh_preview)

        grid.addWidget(QLabel("Shot Name Col *"), 0, 0)
        grid.addWidget(self.cmb_name, 0, 1)
        grid.addWidget(QLabel("Sequence Col"), 0, 2)
        grid.addWidget(self.cmb_seq, 0, 3)
        grid.addWidget(QLabel("Header Row"), 0, 4)
        grid.addWidget(self.spin_header, 0, 5)

        grid.addWidget(QLabel("Frames / Duration Col"), 1, 0)
        grid.addWidget(self.cmb_frames, 1, 1)
        grid.addWidget(QLabel("Start Frame Col"), 1, 2)
        grid.addWidget(self.cmb_start, 1, 3)
        grid.addWidget(QLabel("End Frame Col"), 1, 4)
        grid.addWidget(self.cmb_end, 1, 5)
        layout.addLayout(grid)

        self.table = QTableWidget(len(self.rows), num_cols)
        self.table.setHorizontalHeaderLabels(col_labels)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for r_idx, row in enumerate(self.rows):
            for c_idx in range(num_cols):
                val = row[c_idx] if c_idx < len(row) else ""
                self.table.setItem(r_idx, c_idx, QTableWidgetItem(val))
        self.table.resizeColumnsToContents()
        layout.addWidget(self.table, 1)

        self.preview_lbl = QLabel()
        self.preview_lbl.setWordWrap(True)
        layout.addWidget(self.preview_lbl)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_append = QPushButton("Append to Shot List")
        self.btn_replace = QPushButton("Replace Shot List")
        self.btn_replace.setStyleSheet("font-weight: bold;")
        btn_cancel = QPushButton("Cancel")
        self.btn_append.clicked.connect(lambda: self._finish(False))
        self.btn_replace.clicked.connect(lambda: self._finish(True))
        btn_cancel.clicked.connect(self.reject)
        btns.addWidget(self.btn_append)
        btns.addWidget(self.btn_replace)
        btns.addWidget(btn_cancel)
        layout.addLayout(btns)

    def _current_records(self) -> list[dict]:
        hdr = self.spin_header.value()
        return shot_import.extract_shots_from_table_with_mapping(
            self.rows,
            name_col=self.cmb_name.currentData(),
            seq_col=self.cmb_seq.currentData(),
            frames_col=self.cmb_frames.currentData(),
            start_col=self.cmb_start.currentData(),
            end_col=self.cmb_end.currentData(),
            header_row=None if hdr < 0 else hdr,
        )

    def _refresh_preview(self):
        recs = self._current_records()
        sample = ", ".join(
            f"{r['name']} [{frames_text(r['frames'])}]" for r in recs[:6]
        )
        more = f" ... (+{len(recs) - 6} more)" if len(recs) > 6 else ""
        self.preview_lbl.setText(f"Preview ({len(recs)} shot(s)): {sample}{more}")
        self.btn_append.setEnabled(bool(recs))
        self.btn_replace.setEnabled(bool(recs))

    def _finish(self, replace: bool):
        recs = self._current_records()
        if not recs:
            return
        self.chosen_shots = [
            Shot(name=r["name"], frames=r["frames"], seq=r.get("seq", "")) for r in recs
        ]
        self.replace_mode = replace
        self.accept()


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION} by {AUTHOR}")
        self.resize(1480, 860)
        self.shots: list = []
        self.items: dict = {}
        self.current_mode = MODE_LOCAL
        self.scan_config = None         # (mode, copy_from, exts, skip_system) of last scan
        self.scan_worker = None
        self.worker = None
        self._expanded: set = set()
        self._preview_cache: dict = {}      # (copy_from, shot name) -> Path or None
        self._preview_worker = None
        self.io = IoStats()                     # bytes and busy time from the copy threads
        self._logger = setup_app_log()
        self.recorder: RunRecorder | None = None
        self._shot_started_at = time.time()
        self._io_last = (0, 0.0, time.monotonic())
        self._io_timer = QTimer(self)
        self._io_timer.timeout.connect(self._sample_io)
        self._io_timer.start(1000)
        self._progress_block = None         # log line that is updated while copying
        self._progress_prefix = ""
        self._progress_total = 0
        self._progress_stamp = ""
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.timeout.connect(self._run_preview_search)
        self._scanning = False
        self._running = False
        self._failed_jobs: list = []
        self._shot_started_map: dict[int, float] = {}
        self._kitsu_client = kitsu_client.KitsuClient()
        self._kitsu_config: dict = {}
        self._kitsu_project_id: str = ""
        self._kitsu_pub_workers: list = []
        self._sync_worker = None
        self._quick_fetch_worker = None
        self._project_presets: dict[str, dict] = {}
        self._profile_mgr = profile_manager.ProfileManager()
        self._gemini_api_key: str = ""
        self._openrv_exe: str = ""
        self._rv_fps: float = 24.0
        self._double_click_action: str = "openrv"
        self._mirror_enabled: bool = False
        self._mirror_to: str = ""
        self._bandwidth_mb_s: float = 0.0
        self._skip_system: bool = True
        self._strict_fsync: bool = False
        self._sound_mode: str = "8bit"
        self._sound_volume: int = 70
        self._watch_folder: bool = False
        self._auto_publish_ipc: bool = False
        self._auto_scan_on_add: bool = False
        self._quick_start: bool = False
        self._smart_dept_match: bool = True
        self._tree_filter: str = "all"
        self._sfx = retro_sfx.RetroSfx(self)
        self._build_ui()
        self._update_previews()
        self._update_controls()
        self.refresh_tree()
        if self.restore_session():
            self.log(f"Previous session restored: {len(self.shots)} shot(s)")
        else:
            if self._apply_kitsu_docker_sso() and self._kitsu_project_id:
                self._auto_switch_profile_for_project(self._kitsu_project_id, "")
            self._update_kitsu_badge()
            self.log(f"{APP_NAME} {APP_VERSION} ready. Drop a CSV file to start.")
        self._refresh_profile_combo()
        if self._kitsu_client.access_token and (self._kitsu_project_id or self._kitsu_config.get("project_id")):
            QTimer.singleShot(250, self._refresh_quick_fetch_meta)
        self._autosave = QTimer(self)
        self._autosave.timeout.connect(self.save_session)
        self._autosave.start(20000)         # save every 20 seconds
        self._paste_shortcut = QShortcut(QKeySequence.StandardKey.Paste, self)
        self._paste_shortcut.activated.connect(self.paste_from_clipboard)
        self._palette_shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self._palette_shortcut.activated.connect(self.open_command_palette)
        self._auto_publish_pending = False
        self._watch_sig: tuple[int, int] | None = None
        self._watch_timer = QTimer(self)
        self._watch_timer.timeout.connect(self._on_watch_tick)
        self._ipc_server = None
        self._ipc_port_file = Path(__file__).resolve().parent / ".ipc_port.json"
        self._start_ipc_server()

    # ---------- layout ----------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        outer = QVBoxLayout(central)
        self.v_splitter = QSplitter(Qt.Orientation.Vertical)
        outer.addWidget(self.v_splitter, 1)

        self.h_splitter = QSplitter(Qt.Orientation.Horizontal)
        self.v_splitter.addWidget(self.h_splitter)

        # Left column: profile bar, paths, mode boxes and action buttons
        left_widget = QWidget()
        left = QVBoxLayout(left_widget)
        left.setContentsMargins(0, 0, 4, 0)
        self.h_splitter.addWidget(left_widget)

        prof_bar = QHBoxLayout()
        prof_bar.setSpacing(5)
        lbl_prof = QLabel("PROFILE:")
        lbl_prof.setStyleSheet("font-weight: bold; font-size: 11px; color: #b8bec8;")
        self.cmb_profile = QComboBox()
        self.cmb_profile.setToolTip("Select a saved Project Profile to auto-switch paths & settings")
        self.cmb_profile.currentIndexChanged.connect(self._on_profile_selected)
        self.btn_prof_save = QPushButton("Save")
        self.btn_prof_save.setToolTip("Save current paths & settings into the selected profile")
        self.btn_prof_save.clicked.connect(self._save_active_profile)
        self.btn_prof_new = QPushButton("+ New")
        self.btn_prof_new.setToolTip("Create a new profile from current paths & settings")
        self.btn_prof_new.clicked.connect(self._create_new_profile)
        self.btn_prof_del = QPushButton("Del")
        self.btn_prof_del.setToolTip("Delete the selected profile")
        self.btn_prof_del.clicked.connect(self._delete_active_profile)
        prof_bar.addWidget(lbl_prof)
        prof_bar.addWidget(self.cmb_profile, 1)
        prof_bar.addWidget(self.btn_prof_save)
        prof_bar.addWidget(self.btn_prof_new)
        prof_bar.addWidget(self.btn_prof_del)
        left.addLayout(prof_bar)

        paths_box = QGroupBox("1. Source && Destination")
        grid = QGridLayout(paths_box)
        grid.setSpacing(6)
        self.copy_edit = PathEdit("Drag a source folder here, or type the path")
        self.copy_btn = QPushButton("...")
        self.copy_btn.setFixedWidth(40)
        self.paste_edit = PathEdit("Drag a destination folder here, or type the path")
        self.paste_btn = QPushButton("...")
        self.paste_btn.setFixedWidth(40)
        path_height = self.copy_edit.sizeHint().height() + 8
        for w in (self.copy_edit, self.paste_edit, self.copy_btn, self.paste_btn):
            w.setFixedHeight(path_height)
        self.path_history: list = []        # shared by COPY FROM and PASTE TO, newest first
        self.copy_edit.opened.connect(lambda e=self.copy_edit: self._show_history(e))
        self.paste_edit.opened.connect(lambda e=self.paste_edit: self._show_history(e))
        self.copy_edit.editingFinished.connect(lambda e=self.copy_edit: self.remember_path(e.text()))
        self.paste_edit.editingFinished.connect(lambda e=self.paste_edit: self.remember_path(e.text()))
        self.copy_edit.committed.connect(self.remember_path)
        self.paste_edit.committed.connect(self.remember_path)
        self.copy_preview = QLabel()
        self.paste_preview = QLabel()
        self.disk_space_lbl = QLabel()
        self.disk_space_lbl.setStyleSheet("font-size: 11px; color: #8a8f98;")
        for lab in (self.copy_preview, self.paste_preview):
            lab.setWordWrap(True)
            lab.setStyleSheet("font-size: 11px;")
        grid.addWidget(QLabel("COPY FROM"), 0, 0)
        grid.addWidget(self.copy_edit, 0, 1)
        grid.addWidget(self.copy_btn, 0, 2)
        grid.addWidget(self.copy_preview, 1, 1, 1, 2)
        grid.addWidget(QLabel("PASTE TO"), 2, 0)
        grid.addWidget(self.paste_edit, 2, 1)
        grid.addWidget(self.paste_btn, 2, 2)
        dst_meta = QHBoxLayout()
        dst_meta.setSpacing(8)
        dst_meta.addWidget(self.paste_preview, 1)
        dst_meta.addWidget(self.disk_space_lbl, 0, Qt.AlignmentFlag.AlignRight)
        grid.addLayout(dst_meta, 3, 1, 1, 2)
        self.status_badges_lbl = QLabel("")
        self.status_badges_lbl.setStyleSheet("font-size: 10px; color: #ff9f43;")
        grid.addWidget(self.status_badges_lbl, 4, 1, 1, 2)
        self.btn_swap = QPushButton("⇅")
        self.btn_swap.setFixedSize(36, path_height * 2 + 16)
        self.btn_swap.setStyleSheet("font-size: 16px; font-weight: bold;")
        self.btn_swap.setToolTip("Swap COPY FROM and PASTE TO paths")
        self.btn_swap.clicked.connect(self.swap_paths)
        grid.addWidget(self.btn_swap, 0, 3, 3, 1)
        left.addWidget(paths_box)
        self.copy_edit.textChanged.connect(self._update_previews)
        self.paste_edit.textChanged.connect(self._update_previews)
        self.copy_btn.clicked.connect(lambda: self.browse_dir(self.copy_edit))
        self.paste_btn.clicked.connect(lambda: self.browse_dir(self.paste_edit))

        # Tier 2: Scan & Kitsu Publish (two clean side-by-side boxes)
        row = QHBoxLayout()
        row.setSpacing(10)
        left.addLayout(row)

        scan_box = QGroupBox("2A. Scan && Files")
        sv = QVBoxLayout(scan_box)
        sv.setSpacing(7)
        self.btn_scan = self._mode_button("SCAN")
        self.btn_scan.clicked.connect(lambda: self.start_scan(self._effective_mode()))
        sv.addWidget(self.btn_scan)

        self.chk_dailies = QCheckBox("MAKE DAILIES FOLDER")
        self.chk_dailies.toggled.connect(self._update_previews)
        sv.addWidget(self.chk_dailies)

        self.chk_consistent_path = QCheckBox("Consistent path")
        self.chk_consistent_path.setToolTip(
            "Preserve source folder & subpath structure (like LOCAL mode), "
            "mirroring subpaths from COPY FROM to PASTE TO."
        )
        self.chk_consistent_path.toggled.connect(self._on_consistent_toggled)
        sv.addWidget(self.chk_consistent_path)

        self.chk_deep_qc = QCheckBox("DEEP QC (Headers)")
        self.chk_deep_qc.setToolTip("Validate magic headers, 0-byte frames, and frame ranges during SCAN")
        sv.addWidget(self.chk_deep_qc)

        types_grid = QGridLayout()
        types_grid.setSpacing(5)
        self.scan_checks: dict = {}
        for idx, key in enumerate(LOCAL_TYPE_KEYS):
            cb = QCheckBox(key)
            cb.setChecked(key == "EXR")
            self.scan_checks[key] = cb
            types_grid.addWidget(cb, idx // 2, idx % 2)
        sv.addLayout(types_grid)
        sv.addStretch(1)
        row.addWidget(scan_box, 1)

        kitsu_box = QGroupBox("2B. Kitsu Publish")
        kv = QVBoxLayout(kitsu_box)
        kv.setSpacing(7)
        self.chk_kitsu_publish = QCheckBox("UPDATE KITSU ON PUBLISH")
        self.chk_kitsu_publish.setChecked(True)
        self.chk_kitsu_publish.setToolTip(
            "After PUBLISH, update the selected Kitsu column & status, post destination path, and attach preview."
        )
        self.chk_kitsu_publish.toggled.connect(self._update_kitsu_publish_controls)
        kv.addWidget(self.chk_kitsu_publish)

        mp4_row = QHBoxLayout()
        mp4_row.setSpacing(6)
        self.chk_kitsu_mp4 = QCheckBox("MP4 PREVIEW")
        self.chk_kitsu_mp4.setChecked(True)
        self.chk_kitsu_mp4.setToolTip(
            "Encode published frames/movie to a lightweight MP4 via ffmpeg and upload as official Kitsu preview."
        )
        self.chk_kitsu_burnin = QCheckBox("BURN-IN SLATE")
        self.chk_kitsu_burnin.setToolTip("Overlay shot name, version, and frame counter onto MP4 preview")
        mp4_row.addWidget(self.chk_kitsu_mp4)
        mp4_row.addWidget(self.chk_kitsu_burnin)
        kv.addLayout(mp4_row)

        kitsu_target_row0 = QHBoxLayout()
        kitsu_target_row0.setSpacing(4)
        self.chk_kitsu_target0 = QCheckBox()
        self.chk_kitsu_target0.setChecked(False)
        self.chk_kitsu_target0.setToolTip("Enable/disable updating the Prepare column status on PUBLISH")
        self.chk_kitsu_target0.toggled.connect(self._update_kitsu_publish_controls)
        self.cmb_kitsu_task0 = QComboBox()
        self.cmb_kitsu_task0.setEditable(True)
        self.cmb_kitsu_task0.addItem("Prepare")
        self.cmb_kitsu_task0.setToolTip("Prepare Kitsu task/department column")
        self.cmb_kitsu_status0 = QComboBox()
        self.cmb_kitsu_status0.setEditable(True)
        self.cmb_kitsu_status0.addItems(["Approved", "ĐợiCheck"])
        self.cmb_kitsu_status0.setToolTip("Target Kitsu status for Prepare after PUBLISH")
        kitsu_target_row0.addWidget(self.chk_kitsu_target0)
        kitsu_target_row0.addWidget(self.cmb_kitsu_task0, 1)
        kitsu_target_row0.addWidget(QLabel("→"))
        kitsu_target_row0.addWidget(self.cmb_kitsu_status0, 1)
        kv.addLayout(kitsu_target_row0)

        kitsu_target_row = QHBoxLayout()
        kitsu_target_row.setSpacing(4)
        self.chk_kitsu_target1 = QCheckBox()
        self.chk_kitsu_target1.setChecked(True)
        self.chk_kitsu_target1.setToolTip("Enable/disable updating this Kitsu column status on PUBLISH")
        self.chk_kitsu_target1.toggled.connect(self._update_kitsu_publish_controls)
        self.cmb_kitsu_task = QComboBox()
        self.cmb_kitsu_task.setEditable(True)
        self.cmb_kitsu_task.addItem("Compositing")
        self.cmb_kitsu_task.setToolTip("Target Kitsu task/department column")
        self.cmb_kitsu_status = QComboBox()
        self.cmb_kitsu_status.setEditable(True)
        self.cmb_kitsu_status.addItems(["ĐợiCheck", "Approved"])
        self.cmb_kitsu_status.setToolTip("Target Kitsu status after PUBLISH")
        kitsu_target_row.addWidget(self.chk_kitsu_target1)
        kitsu_target_row.addWidget(self.cmb_kitsu_task, 1)
        kitsu_target_row.addWidget(QLabel("→"))
        kitsu_target_row.addWidget(self.cmb_kitsu_status, 1)
        kv.addLayout(kitsu_target_row)

        kitsu_target_row2 = QHBoxLayout()
        kitsu_target_row2.setSpacing(4)
        self.chk_kitsu_target2 = QCheckBox()
        self.chk_kitsu_target2.setChecked(True)
        self.chk_kitsu_target2.setToolTip("Also update a second Kitsu column (e.g. Rendering) on PUBLISH")
        self.chk_kitsu_target2.toggled.connect(self._update_kitsu_publish_controls)
        self.cmb_kitsu_task2 = QComboBox()
        self.cmb_kitsu_task2.setEditable(True)
        self.cmb_kitsu_task2.addItem("Rendering")
        self.cmb_kitsu_task2.setToolTip("Second target Kitsu task/department column")
        self.cmb_kitsu_status2 = QComboBox()
        self.cmb_kitsu_status2.setEditable(True)
        self.cmb_kitsu_status2.addItems(["ĐợiCheck", "Approved"])
        self.cmb_kitsu_status2.setToolTip("Second target Kitsu status after PUBLISH")
        kitsu_target_row2.addWidget(self.chk_kitsu_target2)
        kitsu_target_row2.addWidget(self.cmb_kitsu_task2, 1)
        kitsu_target_row2.addWidget(QLabel("→"))
        kitsu_target_row2.addWidget(self.cmb_kitsu_status2, 1)
        kv.addLayout(kitsu_target_row2)
        kv.addStretch(1)
        row.addWidget(kitsu_box, 1)

        # Tier 3: Transfer & Actions
        transfer_box = QGroupBox("3. Transfer && Actions")
        tv = QVBoxLayout(transfer_box)
        tv.setSpacing(8)

        opt_row = QHBoxLayout()
        opt_row.setSpacing(10)
        self.chk_skip = QCheckBox("SKIP EXISTING")
        self.chk_skip.setChecked(True)
        self.chk_overwrite = QCheckBox("OVERWRITE")
        self.chk_verify = QCheckBox("VERIFY")
        self.chk_verify.setToolTip("Verify destination checksum after copying each file")
        self.cmb_hash = QComboBox()
        self.cmb_hash.addItems(["CRC32", "BLAKE2b", "SHA256"])
        self.cmb_hash.setToolTip("Checksum algorithm used when VERIFY is enabled")
        self.chk_verify.toggled.connect(lambda _=False: self._update_controls())
        self.chk_auto_threads = QCheckBox("AUTO")
        self.chk_auto_threads.setChecked(True)
        self.chk_auto_threads.setToolTip("Auto-detect same disk / distinct disks / network for optimal threads")
        self.chk_auto_threads.toggled.connect(lambda _=False: self._update_controls())
        self.spin_threads = QSpinBox()
        self.spin_threads.setRange(1, 16)
        self.spin_threads.setValue(MAX_WORKERS)
        self.spin_threads.setToolTip("Parallel file copies when AUTO is unchecked")
        opt_row.addWidget(self.chk_skip)
        opt_row.addWidget(self.chk_overwrite)
        opt_row.addSpacing(6)
        opt_row.addWidget(self.chk_verify)
        opt_row.addWidget(self.cmb_hash)
        opt_row.addStretch(1)
        opt_row.addWidget(QLabel("THR:"))
        opt_row.addWidget(self.chk_auto_threads)
        opt_row.addWidget(self.spin_threads)
        tv.addLayout(opt_row)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_start = self._action_button("START")
        self.btn_pause = self._action_button("PAUSE")
        self.btn_stop = self._action_button("STOP")
        self.btn_dry_run = QPushButton("DRY RUN")
        self.btn_dry_run.setMinimumHeight(44)
        self.btn_dry_run.setToolTip("Simulate copy & Kitsu updates without writing any files")
        self.btn_dry_run.clicked.connect(self.on_dry_run)
        act_row.addWidget(self.btn_start, 2)
        act_row.addWidget(self.btn_pause, 1)
        act_row.addWidget(self.btn_stop, 1)
        act_row.addWidget(self.btn_dry_run, 1)
        tv.addLayout(act_row)

        self.btn_retry_failed = QPushButton("RETRY FAILED (0)")
        self.btn_retry_failed.setMinimumHeight(32)
        self.btn_retry_failed.setVisible(False)
        self.btn_retry_failed.setStyleSheet("font-weight: bold; color: #ff9f43;")
        self.btn_retry_failed.clicked.connect(self.on_retry_failed)
        tv.addWidget(self.btn_retry_failed)
        left.addWidget(transfer_box)
        left.addStretch(1)

        self.chk_skip.toggled.connect(self._on_skip_toggled)
        self.chk_overwrite.toggled.connect(self._on_overwrite_toggled)
        self.btn_start.clicked.connect(self.on_start)
        self.btn_pause.clicked.connect(self.on_pause)
        self.btn_stop.clicked.connect(self.on_stop)
        self.btn_pause.setEnabled(False)
        self.btn_stop.setEnabled(False)

        # Right column: SHOTS LIST
        right_widget = QWidget()
        right = QVBoxLayout(right_widget)
        right.setContentsMargins(4, 0, 0, 0)
        self.h_splitter.addWidget(right_widget)
        self.h_splitter.setStretchFactor(0, 0)
        self.h_splitter.setStretchFactor(1, 1)
        title_row = QHBoxLayout()
        title = QLabel("SHOTS LIST")
        title.setStyleSheet("font-size: 16px; font-weight: bold;")
        title_row.addWidget(title)
        title_row.addStretch(1)
        self.kitsu_status_lbl = QLabel("Kitsu: not connected")
        self.kitsu_status_lbl.setStyleSheet("color: #8a8f98; font-size: 11px;")
        self.btn_kitsu = QPushButton("KITSU...")
        self.btn_kitsu.setMinimumHeight(28)
        self.btn_kitsu.setToolTip("Connect to a Kitsu server and fetch shots directly")
        self.btn_kitsu.clicked.connect(self.open_kitsu_dialog)
        self.btn_sync_kitsu = QPushButton("Sync Kitsu")
        self.btn_sync_kitsu.setMinimumHeight(28)
        self.btn_sync_kitsu.setToolTip("Match local/dropped shots to Kitsu IDs, fill frames & task statuses")
        self.btn_sync_kitsu.clicked.connect(self.sync_kitsu_shots)
        self.btn_radar = QPushButton("RADAR")
        self.btn_radar.setMinimumHeight(28)
        self.btn_radar.setToolTip("Studio Health & Bottleneck Radar")
        self.btn_radar.clicked.connect(self.open_studio_radar)
        self.btn_palette = QPushButton("⌘K")
        self.btn_palette.setFixedWidth(36)
        self.btn_palette.setMinimumHeight(28)
        self.btn_palette.setToolTip("Command Palette (Ctrl+K)")
        self.btn_palette.clicked.connect(self.open_command_palette)
        title_row.addWidget(self.kitsu_status_lbl)
        title_row.addSpacing(8)
        title_row.addWidget(self.btn_kitsu)
        title_row.addWidget(self.btn_sync_kitsu)
        title_row.addWidget(self.btn_radar)
        title_row.addWidget(self.btn_palette)
        right.addLayout(title_row)

        qf_bar = QHBoxLayout()
        qf_bar.setSpacing(5)
        qf_lbl = QLabel("Quick Fetch:")
        qf_lbl.setStyleSheet("font-size: 11px; font-weight: bold; color: #b8bec8;")
        self.cmb_qf_task = QComboBox()
        self.cmb_qf_task.setMinimumHeight(24)
        self.cmb_qf_task.addItem("Any Task", "")
        for _t in ("Compositing", "Prepare", "Rendering"):
            self.cmb_qf_task.addItem(_t, _t)
        self.cmb_qf_task.setToolTip("Optional Kitsu task column to scope Status & Assignment filters")
        self.btn_qf_status = _CheckableDropdownButton("Status", searchable=False)
        self.btn_qf_status.setMinimumHeight(24)
        self.btn_qf_status.setToolTip("Filter Kitsu shots by one or more task statuses")
        self.btn_qf_status.set_items([(s, s) for s in ("WIP", "ĐợiCheck", "Retake", "Approved", "Todo")])
        self.btn_qf_assignee = _CheckableDropdownButton("Assign", searchable=True)
        self.btn_qf_assignee.setMinimumHeight(24)
        self.btn_qf_assignee.setToolTip("Filter Kitsu shots by artist assignment")
        self.btn_qf_assignee.set_items([("Assigned to Me", "__ME__"), ("Unassigned", "__NONE__")])
        self.btn_qf_fetch = QPushButton("⚡ Fetch")
        self.btn_qf_fetch.setMinimumHeight(24)
        self.btn_qf_fetch.setToolTip("Quick-fetch matching Kitsu shots and replace SHOTS LIST")
        self.btn_qf_fetch.clicked.connect(lambda _=False: self.quick_fetch_shots(replace=True))
        self.btn_qf_add = QPushButton("+ Add")
        self.btn_qf_add.setMinimumHeight(24)
        self.btn_qf_add.setToolTip("Quick-fetch matching Kitsu shots and append to SHOTS LIST")
        self.btn_qf_add.clicked.connect(lambda _=False: self.quick_fetch_shots(replace=False))
        self.btn_qf_refresh = QPushButton("↻")
        self.btn_qf_refresh.setFixedWidth(28)
        self.btn_qf_refresh.setMinimumHeight(24)
        self.btn_qf_refresh.setToolTip("Refresh Kitsu Task, Status & Artist choices")
        self.btn_qf_refresh.clicked.connect(self._refresh_quick_fetch_meta)
        qf_bar.addWidget(qf_lbl)
        qf_bar.addWidget(self.cmb_qf_task, 1)
        qf_bar.addWidget(self.btn_qf_status, 1)
        qf_bar.addWidget(self.btn_qf_assignee, 1)
        qf_bar.addWidget(self.btn_qf_fetch)
        qf_bar.addWidget(self.btn_qf_add)
        qf_bar.addWidget(self.btn_qf_refresh)
        right.addLayout(qf_bar)

        filter_bar = QHBoxLayout()
        filter_bar.setSpacing(4)
        self._tree_filter_btns: dict[str, QPushButton] = {}
        for key, label in (
            ("all", "All"),
            ("ready", "Ready"),
            ("mismatch", "Mismatch"),
            ("missing", "Missing"),
            ("done", "Done"),
        ):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setChecked(key == "all")
            btn.setMinimumHeight(24)
            btn.clicked.connect(lambda _=False, k=key: self._set_tree_filter(k))
            self._tree_filter_btns[key] = btn
            filter_bar.addWidget(btn)
        self.tree_search_edit = QLineEdit()
        self.tree_search_edit.setPlaceholderText("Filter shots...")
        self.tree_search_edit.setClearButtonEnabled(True)
        self.tree_search_edit.textChanged.connect(self._apply_tree_filter)
        filter_bar.addWidget(self.tree_search_edit, 1)
        right.addLayout(filter_bar)

        self.tree = ShotTree()
        self.tree.setHeaderLabels(["NO", "SEQ", "NAME", "VERSION", "FRAMES", "KITSU", "STATUS"])
        self.tree.setRootIsDecorated(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setUniformRowHeights(True)
        self.tree.dropped.connect(self.on_tree_dropped)
        self.tree.itemExpanded.connect(self._on_expanded)
        self.tree.itemCollapsed.connect(self._on_collapsed)
        self.tree.itemSelectionChanged.connect(self._update_previews)
        self.tree.itemDoubleClicked.connect(self.on_tree_double_clicked)
        self.tree.spacePressed.connect(self.open_quicklook_selected)
        header = self.tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        self.tree.setColumnWidth(COL_NO, 50)
        self.tree.setColumnWidth(COL_SEQ, 100)
        self.tree.setColumnWidth(COL_NAME, 300)
        self.tree.setColumnWidth(COL_VERSION, 130)
        self.tree.setColumnWidth(COL_FRAMES, 70)
        self.tree.setColumnWidth(COL_KITSU, 125)
        self.tree.setColumnWidth(COL_STATUS, 140)
        right.addWidget(self.tree, 1)

        tree_buttons = QHBoxLayout()
        self.btn_clear = QPushButton("CLEAR")
        self.btn_clear.clicked.connect(self.clear_shots)
        self.btn_info = QPushButton("INFO")
        self.btn_info.clicked.connect(self.show_about)
        self.btn_settings = QPushButton("⚙")
        self.btn_settings.setFixedWidth(36)
        self.btn_settings.setToolTip("Settings (OpenRV path, Bandwidth, Mirror, Audio, Automation, OCR)")
        self.btn_settings.clicked.connect(self.open_settings_dialog)
        self.btn_add = QPushButton("ADD")
        add_menu = QMenu(self.btn_add)
        add_menu.addAction("Fetch from Kitsu...", self.open_kitsu_dialog)
        add_menu.addAction("Import CSV / Excel / Image...", self.browse_csv)
        add_menu.addAction("Paste Screenshot (Ctrl+V)", self.paste_from_clipboard)
        add_menu.addAction("Settings (OpenRV / OCR)...", self.open_settings_dialog)
        add_menu.addSeparator()
        add_menu.addAction("Add shot folder...", self.add_folder_shot)
        add_menu.addAction("Add shot by name...", self.add_named_shot)
        add_menu.addAction("Discover Newer Shots from Disk...", self.discover_newer_shots)
        self.btn_add.setMenu(add_menu)
        self.btn_remove = QPushButton("REMOVE")
        self.btn_remove.clicked.connect(self.remove_selected)
        for b in (self.btn_add, self.btn_remove, self.btn_clear, self.btn_info, self.btn_settings):
            b.setMinimumHeight(34)
            tree_buttons.addWidget(b)
        self.stat_active = StatCell("ACTIVE TIME", fixed_max=100.0)
        self.stat_rate = StatCell("TRANSFER RATE")
        tree_buttons.addSpacing(12)
        tree_buttons.addWidget(self.stat_active, 1)
        tree_buttons.addSpacing(8)
        tree_buttons.addWidget(self.stat_rate, 1)
        right.addLayout(tree_buttons)

        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self.on_tree_context_menu)
        self.tree.deletePressed.connect(self.remove_selected)
        self.tree.emptyClicked.connect(self.browse_csv)

        # Bottom: progress and log
        self.progress = QProgressBar()
        self.progress.setFormat("%v / %m files")
        self.progress.setValue(0)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        self.log_view.setMinimumHeight(80)
        self.v_splitter.addWidget(self.log_view)
        self.v_splitter.setStretchFactor(0, 1)
        self.v_splitter.setStretchFactor(1, 0)
        self.v_splitter.setSizes([680, 140])
        outer.addWidget(self.progress)

    @staticmethod
    def _mode_button(text: str) -> QPushButton:
        button = QPushButton(text)
        button.setMinimumHeight(44)
        button.setStyleSheet("font-size: 14px; font-weight: bold;")
        return button

    @staticmethod
    def _action_button(text: str) -> QPushButton:
        button = QPushButton(text)
        button.setMinimumSize(150, 46)
        button.setStyleSheet("font-size: 14px; font-weight: bold;")
        return button

    def _type_checks(self, keys, layout) -> dict:
        grid = QGridLayout()
        layout.addLayout(grid)
        checks = {}
        for i, key in enumerate(keys):
            cb = QCheckBox(key)
            checks[key] = cb
            grid.addWidget(cb, i // 2, i % 2)
        return checks

    def _on_skip_toggled(self, on: bool):
        if on:
            self.chk_overwrite.setChecked(False)
        elif not self.chk_overwrite.isChecked():
            self.chk_skip.setChecked(True)

    def _on_overwrite_toggled(self, on: bool):
        if on:
            self.chk_skip.setChecked(False)
        elif not self.chk_skip.isChecked():
            self.chk_overwrite.setChecked(True)

    # ---------- helpers ----------
    def log(self, msg: str, color: str | None = None):
        """Append one log line. An optional colour marks the line (yellow / red shots)."""
        document = self.log_view.document()
        cursor = QTextCursor(document)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not document.isEmpty():
            cursor.insertBlock()
        fmt = QTextCharFormat()
        if color:
            fmt.setForeground(QColor(color))
        cursor.setCharFormat(fmt)
        cursor.insertText(f"{time.strftime('%H:%M:%S')}  {msg}")
        self._logger.info(msg)

    def _busy(self) -> bool:
        return self._scanning or self._running

    def _copy_from(self):
        text = self.copy_edit.text().strip().strip('"').strip()
        return Path(text) if text else None

    def _paste_to(self):
        text = self.paste_edit.text().strip().strip('"').strip()
        return Path(text) if text else None

    def _effective_mode(self) -> str:
        return MODE_LOCAL if self.chk_consistent_path.isChecked() else MODE_PUBLISH

    def _update_kitsu_publish_controls(self, *_):
        active = (not self._running) and (not self.chk_consistent_path.isChecked())
        self.chk_kitsu_publish.setEnabled(active)
        sub = active and self.chk_kitsu_publish.isChecked()
        for w in (self.chk_kitsu_mp4, self.chk_kitsu_burnin, self.chk_kitsu_target0, self.chk_kitsu_target1, self.chk_kitsu_target2):
            w.setEnabled(sub)
        sub0 = sub and self.chk_kitsu_target0.isChecked()
        for w in (self.cmb_kitsu_task0, self.cmb_kitsu_status0):
            w.setEnabled(sub0)
        sub1 = sub and self.chk_kitsu_target1.isChecked()
        for w in (self.cmb_kitsu_task, self.cmb_kitsu_status):
            w.setEnabled(sub1)
        sub2 = sub and self.chk_kitsu_target2.isChecked()
        for w in (self.cmb_kitsu_task2, self.cmb_kitsu_status2):
            w.setEnabled(sub2)

    def _on_consistent_toggled(self, checked: bool):
        self.current_mode = MODE_LOCAL if checked else MODE_PUBLISH
        self.chk_dailies.setEnabled(not checked and not self._running)
        self._update_kitsu_publish_controls()
        self._update_previews()

    def _sync_sound_mode(self):
        self._sfx.mode = self._sound_mode
        self._sfx.set_volume(self._sound_volume)

    def _update_status_badges(self):
        badges = []
        if self._mirror_enabled and self._mirror_to.strip():
            badges.append(f"MIRROR → {self._mirror_to}")
        if self._bandwidth_mb_s > 0:
            badges.append(f"LIMIT: {self._bandwidth_mb_s:.0f} MB/s")
        if self._watch_folder:
            badges.append("WATCH: ON")
        if self._auto_publish_ipc:
            badges.append("AUTO-PUB: ON")
        self.status_badges_lbl.setText("   •   ".join(badges))

    def _resolve_openrv_exe(self) -> str:
        exe = (self._openrv_exe or "").strip()
        if exe and os.path.isfile(exe):
            return exe
        found = openrv_bridge.discover_openrv_executables()
        if found:
            self._openrv_exe = found[0]
            return found[0]
        return ""

    def open_settings_dialog(self):
        current = {
            "openrv_exe": self._openrv_exe or self._resolve_openrv_exe(),
            "rv_fps": self._rv_fps,
            "double_click_action": self._double_click_action,
            "mirror_enabled": self._mirror_enabled,
            "mirror_to": self._mirror_to,
            "bandwidth_mb_s": self._bandwidth_mb_s,
            "skip_system": self._skip_system,
            "strict_fsync": self._strict_fsync,
            "sound_mode": self._sound_mode,
            "sound_volume": self._sound_volume,
            "watch_folder": self._watch_folder,
            "auto_publish_ipc": self._auto_publish_ipc,
            "auto_scan_on_add": self._auto_scan_on_add,
            "quick_start": self._quick_start,
            "smart_dept_match": self._smart_dept_match,
            "gemini_api_key": self._gemini_api_key,
        }
        dlg = studio_dialogs.SettingsDialog(current, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        res = dlg.export_settings()
        self._openrv_exe = res["openrv_exe"]
        self._rv_fps = res["rv_fps"]
        self._double_click_action = res["double_click_action"]
        self._mirror_enabled = res["mirror_enabled"]
        self._mirror_to = res["mirror_to"]
        self._bandwidth_mb_s = res["bandwidth_mb_s"]
        self._skip_system = res["skip_system"]
        self._strict_fsync = res["strict_fsync"]
        self._sound_mode = res["sound_mode"]
        self._sound_volume = res["sound_volume"]
        self._auto_publish_ipc = res["auto_publish_ipc"]
        self._auto_scan_on_add = bool(res.get("auto_scan_on_add", False))
        self._quick_start = bool(res.get("quick_start", False))
        self._smart_dept_match = bool(res.get("smart_dept_match", True))
        self._gemini_api_key = res["gemini_api_key"]
        self._sync_sound_mode()
        if res["watch_folder"] != self._watch_folder:
            self._watch_folder = res["watch_folder"]
            self._on_watch_toggled(self._watch_folder)
        self._update_status_badges()
        self.save_session()
        self.log("Settings updated.")

    def _rv_source_for_shot(self, index: int, explicit_path: Path | None = None) -> str:
        shot = self.shots[index]
        if explicit_path is not None:
            files = [f for f in direct_files(explicit_path, (), True)] if explicit_path.is_dir() else [explicit_path]
            return openrv_bridge.build_rv_source_for_folder(explicit_path, files)
        if shot.scan and shot.scan.units:
            u = shot.scan.units[0]
            return openrv_bridge.build_rv_source_for_folder(u.path, u.copy_files)
        folder = self._shot_folder(index)
        if folder is not None:
            return openrv_bridge.build_rv_source_for_folder(folder)
        return ""

    def open_in_rv(self, indices: list[int], explicit_path: Path | None = None):
        rv_exe = self._resolve_openrv_exe()
        if not rv_exe:
            ans = QMessageBox.question(
                self, APP_NAME,
                "OpenRV executable was not found automatically.\nOpen Settings to set the path to rv.exe?",
            )
            if ans == QMessageBox.StandardButton.Yes:
                self.open_settings_dialog()
            return
        sources = []
        for idx in indices:
            if 0 <= idx < len(self.shots):
                src = self._rv_source_for_shot(idx, explicit_path if len(indices) == 1 else None)
                if src:
                    sources.append(src)
        if not sources:
            QMessageBox.information(self, APP_NAME, "No playable files found for the selected shot(s).")
            return
        try:
            openrv_bridge.launch_openrv(rv_exe, sources, fps=self._rv_fps, wipe=False)
            self.log(f"Opened {len(sources)} source(s) in OpenRV.")
        except Exception as exc:
            QMessageBox.warning(self, APP_NAME, f"Could not launch OpenRV:\n{exc}")

    def compare_in_rv(self, index: int):
        rv_exe = self._resolve_openrv_exe()
        if not rv_exe:
            self.open_settings_dialog()
            return
        if not (0 <= index < len(self.shots)):
            return
        shot = self.shots[index]
        src_rv = self._rv_source_for_shot(index)
        _, dst_dir = self._shot_source_and_dest(shot)
        if not src_rv or dst_dir is None or not dst_dir.exists():
            QMessageBox.information(self, APP_NAME, "Both source and destination folders must exist to compare.")
            return
        dst_rv = openrv_bridge.build_rv_source_for_folder(dst_dir)
        try:
            openrv_bridge.launch_openrv(rv_exe, [src_rv, dst_rv], fps=self._rv_fps, wipe=True)
            self.log(f"Opened A/B Wipe Compare in OpenRV: {shot.name}")
        except Exception as exc:
            QMessageBox.warning(self, APP_NAME, f"Could not launch OpenRV:\n{exc}")

    def on_tree_double_clicked(self, item: QTreeWidgetItem, _col: int):
        top = item.parent() or item
        idx = top.data(COL_NAME, ROLE_INDEX)
        if idx is None or not (0 <= idx < len(self.shots)):
            return
        explicit = self._item_path(item) if item.parent() is not None else None
        if self._double_click_action == "quicklook":
            self.open_quicklook(idx, explicit)
        elif self._double_click_action == "source":
            p = explicit or self._shot_folder(idx)
            if p:
                self.open_path(p)
        else:
            self.open_in_rv([idx], explicit_path=explicit)

    def open_quicklook(self, index: int, explicit_path: Path | None = None):
        if not (0 <= index < len(self.shots)):
            return
        shot = self.shots[index]
        if explicit_path is not None:
            folder = explicit_path
            files = direct_files(folder, (), True)
        elif shot.scan and shot.scan.units:
            folder = shot.scan.units[0].path
            files = list(shot.scan.units[0].copy_files)
        else:
            folder = self._shot_folder(index)
            if folder is None:
                return
            files = direct_files(folder, (), True)
        studio_dialogs.QuickLookDialog(shot.name, folder, files, parent=self).exec()

    def open_quicklook_selected(self):
        sel = self.tree.selectedItems()
        if not sel:
            return
        item = sel[0]
        top = item.parent() or item
        idx = top.data(COL_NAME, ROLE_INDEX)
        if idx is not None and 0 <= idx < len(self.shots):
            explicit = self._item_path(item) if item.parent() is not None else None
            self.open_quicklook(idx, explicit)

    def move_shots_to_top(self, indices: list[int]):
        if self._busy() or not indices:
            return
        chosen_set = set(indices)
        top_part = [self.shots[i] for i in indices if 0 <= i < len(self.shots)]
        rest_part = [s for i, s in enumerate(self.shots) if i not in chosen_set]
        self.shots = top_part + rest_part
        self.refresh_tree()
        self._update_previews()
        self.log(f"Moved {len(top_part)} shot(s) to top of queue.")

    def swap_paths(self):
        if self._running:
            return
        src = self.copy_edit.text()
        dst = self.paste_edit.text()
        self.copy_edit.setText(dst)
        self.paste_edit.setText(src)
        self._preview_cache.clear()
        self._update_previews()
        self.log("Swapped COPY FROM and PASTE TO paths.")

    def _selected_exts(self, mode: str) -> tuple:
        exts = set()
        for key, cb in self.scan_checks.items():
            if cb.isChecked():
                exts.update(FILE_TYPES[key])
        return tuple(sorted(exts))      # empty tuple = every file type

    def _current_config(self, mode: str) -> tuple:
        copy_from = self._copy_from()
        return (mode, str(copy_from) if copy_from else "",
                self._selected_exts(mode), self._skip_system)

    @staticmethod
    def _is_inside(child: Path, parent: Path) -> bool:
        child, parent = child.resolve(), parent.resolve()
        return child == parent or parent in child.parents

    @staticmethod
    def _dailies_name() -> str:
        return dt.date.today().strftime("%y%m%d")

    def _update_controls(self):
        busy = self._busy()
        self.btn_scan.setEnabled(not busy)
        self.btn_start.setEnabled(not busy)
        self.btn_pause.setEnabled(self._running)
        self.btn_stop.setEnabled(self._running)
        self.btn_clear.setEnabled(not busy)
        self.btn_remove.setEnabled(not busy)
        self.btn_kitsu.setEnabled(not busy)
        self.btn_add.setEnabled(not self._scanning)
        self.btn_swap.setEnabled(not self._running)
        consistent = self.chk_consistent_path.isChecked()
        for w in (self.copy_edit, self.paste_edit, self.copy_btn, self.paste_btn,
                  self.chk_deep_qc,
                  self.chk_auto_threads, self.chk_verify, self.chk_consistent_path,
                  self.chk_skip, self.chk_overwrite,
                  *self.scan_checks.values()):
            w.setEnabled(not self._running)
        self.btn_dry_run.setEnabled(not busy)
        self.btn_settings.setEnabled(not self._running)
        self.spin_threads.setEnabled(not self._running and not self.chk_auto_threads.isChecked())
        self.cmb_hash.setEnabled(not self._running and self.chk_verify.isChecked())
        self.btn_retry_failed.setVisible(bool(self._failed_jobs))
        self.btn_retry_failed.setEnabled(not busy and bool(self._failed_jobs))
        self.btn_retry_failed.setText(f"RETRY FAILED ({len(self._failed_jobs)})")
        self.chk_dailies.setEnabled(not self._running and not consistent)
        self._update_kitsu_publish_controls()

    # ---------- CSV / Excel / Image and shot list ----------
    def browse_csv(self):
        if self._busy():
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Open Shot List (CSV, Excel, Image)",
            "",
            "Shot Lists (*.csv *.xlsx *.xlsm *.xls *.png *.jpg *.jpeg);;"
            "CSV files (*.csv);;Excel files (*.xlsx *.xlsm *.xls);;"
            "Images (*.png *.jpg *.jpeg);;All files (*)",
        )
        if path:
            self.load_import_path(Path(path), replace=True)

    def browse_dir(self, edit: PathEdit):
        folder = QFileDialog.getExistingDirectory(self, "Select folder", edit.text().strip())
        if folder:
            edit.setText(folder)
            self.remember_path(folder)

    def _show_history(self, edit: PathEdit):
        edit.set_history(self.path_history)
        edit.show_history()

    def remember_path(self, text: str):
        """Put a folder at the top of the shared history (duplicates move up)."""
        text = text.strip().strip('"').strip()
        if not text:
            return
        text = str(Path(text))
        if text in self.path_history:
            self.path_history.remove(text)
        self.path_history.insert(0, text)
        del self.path_history[PATH_HISTORY_MAX:]

    def _apply_loaded_shots(self, new_shots: list, replace: bool, source_desc: str):
        if replace:
            self.shots = new_shots
            self.scan_config = None
            self.current_mode = MODE_LOCAL
            added = len(new_shots)
        else:
            known = {s.name for s in self.shots}
            fresh = [s for s in new_shots if s.name not in known]
            self.shots.extend(fresh)
            added = len(fresh)
        self.log(f"Loaded {added} shot(s) from {source_desc}")
        self.refresh_tree()
        self._update_previews()
        if (
            added > 0
            and self._auto_scan_on_add
            and not self._busy()
            and self._copy_from() is not None
        ):
            QTimer.singleShot(50, lambda: self.start_scan(self._effective_mode()))

    def load_csv_path(self, path: Path, replace: bool):
        self.load_import_path(path, replace=replace)

    def _import_from_table_or_text(
        self,
        rows: list[list[str]],
        text: str,
        replace: bool,
        source_desc: str,
    ):
        if rows:
            info = shot_import.detect_table_columns(rows)
            if info["confident"]:
                recs = shot_import.extract_shots_from_table_with_mapping(
                    rows,
                    name_col=info["name_col"],
                    seq_col=info["seq_col"],
                    frames_col=info["frames_col"],
                    start_col=info["start_col"],
                    end_col=info["end_col"],
                    header_row=info["header_row"],
                )
                if recs:
                    new_shots = [Shot(name=r["name"], frames=r["frames"], seq=r.get("seq", "")) for r in recs]
                    self._apply_loaded_shots(new_shots, replace=replace, source_desc=source_desc)
                    return
            dlg = ShotImportDialog(rows, info, source_desc, parent=self)
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen_shots:
                self._apply_loaded_shots(dlg.chosen_shots, replace=dlg.replace_mode, source_desc=source_desc)
            return

        recs = shot_import.parse_shots_from_text(text)
        if recs:
            new_shots = [Shot(name=r["name"], frames=r["frames"], seq=r.get("seq", "")) for r in recs]
            self._apply_loaded_shots(new_shots, replace=replace, source_desc=source_desc)
            return
        lines = [[ln.strip()] for ln in (text or "").splitlines() if ln.strip()]
        if lines:
            dlg = ShotImportDialog(
                lines,
                {"confident": False, "header_row": None, "name_col": 0, "seq_col": -1,
                 "frames_col": -1, "start_col": -1, "end_col": -1},
                source_desc,
                parent=self,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.chosen_shots:
                self._apply_loaded_shots(dlg.chosen_shots, replace=dlg.replace_mode, source_desc=source_desc)
            return
        raise ValueError("No text or shot names were recognized.")

    def load_import_path(self, path: Path, replace: bool):
        if self._busy():
            self.log("Cannot load a shot list while scanning or copying.")
            return
        ext = path.suffix.lower()
        try:
            if ext == ".csv":
                new_shots = load_csv(path)
                self._apply_loaded_shots(new_shots, replace=replace, source_desc=path.name)
                return
            if ext in (".xlsx", ".xlsm", ".xls"):
                rows = shot_import.read_excel_rows(path)
                self._import_from_table_or_text(rows, "", replace=replace, source_desc=path.name)
                return
            if ext in (".png", ".jpg", ".jpeg"):
                text, rows = shot_import.extract_ocr_data_from_image(
                    path, gemini_api_key=self._gemini_api_key
                )
                self._import_from_table_or_text(rows, text, replace=replace, source_desc=path.name)
                return
            if ext == ".nk":
                nk_text = path.read_text(encoding="utf-8", errors="replace")
                nuke_recs = shot_import.parse_nuke_write_shots(nk_text)
                if not nuke_recs:
                    raise ValueError("No Write node output path found in .nk script.")
                self._import_nuke_write_records(nuke_recs, source_desc=path.name)
                return
            raise ValueError(f"Unsupported file type: {ext}")
        except Exception as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not read {path.name}:\n{exc}")

    def paste_from_clipboard(self, from_tree: bool = False):
        focus = QApplication.focusWidget()
        mime = QApplication.clipboard().mimeData()
        if mime is None:
            return

        if mime.hasImage():
            if self._busy():
                self.log("Cannot import a screenshot while scanning or copying.")
                return
            img = QImage(mime.imageData())
            if img.isNull():
                return
            with tempfile.TemporaryDirectory(prefix="dkt_clip_") as td:
                tmp_png = Path(td) / "clipboard.png"
                if not img.save(str(tmp_png), "PNG"):
                    return
                try:
                    text, rows = shot_import.extract_ocr_data_from_image(
                        tmp_png, gemini_api_key=self._gemini_api_key
                    )
                    self._import_from_table_or_text(
                        rows, text, replace=False, source_desc="Clipboard Screenshot"
                    )
                except Exception as exc:
                    QMessageBox.critical(self, APP_NAME, f"Could not read clipboard image:\n{exc}")
            return

        if not from_tree and isinstance(focus, (QLineEdit, QPlainTextEdit, QSpinBox)):
            is_ro = bool(getattr(focus, "isReadOnly", lambda: False)())
            clip_txt = mime.text() if mime.hasText() else ""
            if not is_ro and not shot_import.parse_nuke_write_shots(clip_txt):
                if hasattr(focus, "paste"):
                    focus.paste()
                return

        if mime.hasUrls():
            paths = [Path(u.toLocalFile()) for u in mime.urls() if u.isLocalFile()]
            if paths:
                self.on_tree_dropped(paths)
                return

        if mime.hasText():
            text = mime.text()
            if not text.strip():
                return
            nuke_recs = shot_import.parse_nuke_write_shots(text)
            if nuke_recs:
                if self._busy():
                    self.log("Cannot import Nuke Write node while scanning or copying.")
                    return
                self._import_nuke_write_records(nuke_recs, source_desc="Nuke Write Node")
                return
            tab_rows = [
                [c.strip() for c in ln.split("\t")]
                for ln in text.splitlines()
                if "\t" in ln and ln.strip()
            ]
            try:
                self._import_from_table_or_text(
                    tab_rows, text, replace=False, source_desc="Clipboard Text"
                )
            except Exception as exc:
                QMessageBox.critical(self, APP_NAME, f"Could not parse clipboard text:\n{exc}")

    def _import_nuke_write_records(self, nuke_recs: list[dict], source_desc: str = "Nuke Write Node"):
        existing_by_name = {s.name: i for i, s in enumerate(self.shots)}
        to_refresh: list[int] = []
        new_shots: list[Shot] = []
        for rec in nuke_recs:
            shot_dir = Path(rec["shot_dir"])
            render_dir = Path(rec.get("render_dir") or rec["shot_dir"])
            frames = rec.get("frames")
            if render_dir.is_dir():
                cnt = len(direct_files(render_dir, (), True))
                if cnt > 0:
                    frames = cnt
            if shot_dir.is_dir():
                if not self.copy_edit.text().strip():
                    self.copy_edit.setText(str(shot_dir.parent))
                if frames is None:
                    direct_cnt = len(direct_files(shot_dir, (), True))
                    if direct_cnt > 0:
                        frames = direct_cnt
                    else:
                        sub_counts = [
                            len(direct_files(Path(dp) / d, (), True))
                            for dp, dns, _ in os.walk(shot_dir)
                            for d in dns
                            if not is_system_name(d)
                        ]
                        best_sub = max(sub_counts, default=0)
                        frames = best_sub if best_sub > 0 else None
            ver_hint = str(rec.get("version") or "")
            dept = str(rec.get("dept") or "")
            if ver_hint and dept and dept not in ver_hint.lower():
                ver_hint = f"{ver_hint}-{dept}"
            idx = existing_by_name.get(rec["name"])
            if idx is not None:
                if ver_hint and not self.shots[idx].hint_version:
                    self.shots[idx].hint_version = ver_hint
                to_refresh.append(idx)
            else:
                new_shots.append(
                    Shot(
                        name=rec["name"],
                        frames=frames,
                        seq=rec.get("seq", ""),
                        dept=dept,
                        hint_version=ver_hint,
                    )
                )
        if to_refresh:
            self.refresh_shots_status(to_refresh)
        if new_shots:
            self._apply_loaded_shots(new_shots, replace=False, source_desc=source_desc)

    def _update_kitsu_badge(self):
        user = self._kitsu_client.user
        if user and self._kitsu_client.access_token:
            name = user.get("full_name") or user.get("email") or "Connected"
            self.kitsu_status_lbl.setText(f"Kitsu: {name}")
            self.kitsu_status_lbl.setStyleSheet("color: #5cd67d; font-size: 11px;")
        elif self._kitsu_config.get("url"):
            self.kitsu_status_lbl.setText("Kitsu: saved server")
            self.kitsu_status_lbl.setStyleSheet("color: #8a8f98; font-size: 11px;")
        else:
            self.kitsu_status_lbl.setText("Kitsu: not connected")
            self.kitsu_status_lbl.setStyleSheet("color: #8a8f98; font-size: 11px;")

    def _populate_kitsu_publish_targets(self, task_types: list[str], task_statuses: list[str]):
        def _refill(cmb: QComboBox, values: list[str], fallback: str):
            cur = cmb.currentText().strip() or fallback
            cmb.blockSignals(True)
            cmb.clear()
            for v in values:
                cmb.addItem(v)
            idx = cmb.findText(cur, Qt.MatchFlag.MatchFixedString)
            if idx >= 0:
                cmb.setCurrentIndex(idx)
            else:
                cmb.setEditText(cur)
            cmb.blockSignals(False)

        if task_types:
            _refill(self.cmb_kitsu_task0, task_types, "Prepare")
            _refill(self.cmb_kitsu_task, task_types, "Compositing")
            _refill(self.cmb_kitsu_task2, task_types, "Rendering")
        if task_statuses:
            statuses_with_approved = list(task_statuses)
            if not any(s.lower() == "approved" for s in statuses_with_approved):
                statuses_with_approved.append("Approved")
            _refill(self.cmb_kitsu_status0, statuses_with_approved, "Approved")
            _refill(self.cmb_kitsu_status, statuses_with_approved, "ĐợiCheck")
            _refill(self.cmb_kitsu_status2, statuses_with_approved, "ĐợiCheck")

    def _save_current_project_preset(self):
        pid = self._kitsu_project_id
        if not pid:
            return
        self._project_presets[pid] = {
            "copy_from": self.copy_edit.text(),
            "paste_to": self.paste_edit.text(),
            "scan_types": [k for k, cb in self.scan_checks.items() if cb.isChecked()],
            "consistent_path": self.chk_consistent_path.isChecked(),
            "dailies": self.chk_dailies.isChecked(),
            "kitsu_publish": self.chk_kitsu_publish.isChecked(),
            "kitsu_upload_mp4": self.chk_kitsu_mp4.isChecked(),
            "kitsu_burnin_slate": self.chk_kitsu_burnin.isChecked(),
            "deep_qc": self.chk_deep_qc.isChecked(),
            "watch_folder": self._watch_folder,
            "auto_publish_ipc": self._auto_publish_ipc,
            "mirror_enabled": self._mirror_enabled,
            "mirror_to": self._mirror_to,
            "kitsu_target0_enabled": self.chk_kitsu_target0.isChecked(),
            "kitsu_task_type0": self.cmb_kitsu_task0.currentText().strip(),
            "kitsu_status0": self.cmb_kitsu_status0.currentText().strip(),
            "kitsu_target1_enabled": self.chk_kitsu_target1.isChecked(),
            "kitsu_task_type": self.cmb_kitsu_task.currentText().strip(),
            "kitsu_status": self.cmb_kitsu_status.currentText().strip(),
            "kitsu_target2_enabled": self.chk_kitsu_target2.isChecked(),
            "kitsu_task_type2": self.cmb_kitsu_task2.currentText().strip(),
            "kitsu_status2": self.cmb_kitsu_status2.currentText().strip(),
        }

    def _apply_project_preset(self, project_id: str, project_name: str = ""):
        preset = self._project_presets.get(project_id)
        if not isinstance(preset, dict):
            return
        if preset.get("copy_from"):
            self.copy_edit.setText(preset["copy_from"])
        if preset.get("paste_to"):
            self.paste_edit.setText(preset["paste_to"])
        if isinstance(preset.get("scan_types"), list):
            for key, cb in self.scan_checks.items():
                cb.setChecked(key in preset["scan_types"])
        if "consistent_path" in preset:
            self.chk_consistent_path.setChecked(bool(preset["consistent_path"]))
        if "dailies" in preset:
            self.chk_dailies.setChecked(bool(preset["dailies"]))
        if "kitsu_publish" in preset:
            self.chk_kitsu_publish.setChecked(bool(preset["kitsu_publish"]))
        if "kitsu_upload_mp4" in preset:
            self.chk_kitsu_mp4.setChecked(bool(preset["kitsu_upload_mp4"]))
        if "watch_folder" in preset:
            wf = bool(preset["watch_folder"])
            if wf != self._watch_folder:
                self._watch_folder = wf
                self._on_watch_toggled(wf)
        if "auto_publish_ipc" in preset:
            self._auto_publish_ipc = bool(preset["auto_publish_ipc"])
        if "mirror_enabled" in preset:
            self._mirror_enabled = bool(preset["mirror_enabled"])
        if "mirror_to" in preset:
            self._mirror_to = str(preset["mirror_to"] or "")
        self._update_status_badges()
        if "kitsu_target0_enabled" in preset:
            self.chk_kitsu_target0.setChecked(bool(preset["kitsu_target0_enabled"]))
        if preset.get("kitsu_task_type0"):
            self.cmb_kitsu_task0.setEditText(preset["kitsu_task_type0"])
        if preset.get("kitsu_status0"):
            self.cmb_kitsu_status0.setEditText(preset["kitsu_status0"])
        if "kitsu_target1_enabled" in preset:
            self.chk_kitsu_target1.setChecked(bool(preset["kitsu_target1_enabled"]))
        if preset.get("kitsu_task_type"):
            self.cmb_kitsu_task.setEditText(preset["kitsu_task_type"])
        if preset.get("kitsu_status"):
            self.cmb_kitsu_status.setEditText(preset["kitsu_status"])
        if "kitsu_target2_enabled" in preset:
            self.chk_kitsu_target2.setChecked(bool(preset["kitsu_target2_enabled"]))
        if preset.get("kitsu_task_type2"):
            self.cmb_kitsu_task2.setEditText(preset["kitsu_task_type2"])
        if preset.get("kitsu_status2"):
            self.cmb_kitsu_status2.setEditText(preset["kitsu_status2"])
        self._update_kitsu_publish_controls()
        self._update_previews()
        if project_name:
            self.log(f"Applied saved preset for Kitsu project: {project_name}")

    # ---------- Project Profiles (2-way Kitsu auto-switch) ----------
    def _refresh_profile_combo(self):
        if not hasattr(self, "cmb_profile"):
            return
        self.cmb_profile.blockSignals(True)
        self.cmb_profile.clear()
        self.cmb_profile.addItem("(No Profile)", "")
        for p in self._profile_mgr.list_profiles():
            label = p.name
            if p.kitsu_project_name and p.kitsu_project_name.lower() != p.name.lower():
                label = f"{p.name} ({p.kitsu_project_name})"
            self.cmb_profile.addItem(label, p.id)
        idx = self.cmb_profile.findData(self._profile_mgr.active_id)
        self.cmb_profile.setCurrentIndex(idx if idx >= 0 else 0)
        self.cmb_profile.blockSignals(False)

    def _snapshot_profile_state(self, name: str = "", kitsu_project_name: str = "") -> dict:
        selected_types = [k for k, cb in self.scan_checks.items() if cb.isChecked()]
        return {
            "name": name,
            "kitsu_project_id": self._kitsu_project_id or str(self._kitsu_config.get("project_id") or ""),
            "kitsu_project_name": kitsu_project_name or str(self._kitsu_config.get("project_name") or ""),
            "copy_from": self.copy_edit.text(),
            "paste_to": self.paste_edit.text(),
            "mirror_enabled": self._mirror_enabled,
            "mirror_to": self._mirror_to,
            "consistent_path": self.chk_consistent_path.isChecked(),
            "dailies": self.chk_dailies.isChecked(),
            "deep_qc": self.chk_deep_qc.isChecked(),
            "scan_types": selected_types,
            "kitsu_targets": [
                {
                    "enabled": self.chk_kitsu_target0.isChecked(),
                    "task": self.cmb_kitsu_task0.currentText().strip(),
                    "status": self.cmb_kitsu_status0.currentText().strip(),
                },
                {
                    "enabled": self.chk_kitsu_target1.isChecked(),
                    "task": self.cmb_kitsu_task.currentText().strip(),
                    "status": self.cmb_kitsu_status.currentText().strip(),
                },
                {
                    "enabled": self.chk_kitsu_target2.isChecked(),
                    "task": self.cmb_kitsu_task2.currentText().strip(),
                    "status": self.cmb_kitsu_status2.currentText().strip(),
                },
            ],
            "upload_mp4": self.chk_kitsu_mp4.isChecked(),
            "burnin_slate": self.chk_kitsu_burnin.isChecked(),
            "overwrite": "always" if self.chk_overwrite.isChecked() else "if_newer",
            "verify": self.chk_verify.isChecked(),
            "hash_kind": self.cmb_hash.currentText(),
            "auto_threads": self.chk_auto_threads.isChecked(),
            "threads": self.spin_threads.value(),
            "bandwidth_mb_s": int(self._bandwidth_mb_s),
            "quick_fetch_task": str(self.cmb_qf_task.currentData() or ""),
            "quick_fetch_statuses": self.btn_qf_status.selected_values(),
            "quick_fetch_assignees": self.btn_qf_assignee.selected_values(),
        }

    def _apply_profile(self, prof: profile_manager.ProjectProfile):
        self._profile_mgr.active_id = prof.id
        self.copy_edit.setText(prof.copy_from)
        self.paste_edit.setText(prof.paste_to)
        self._mirror_enabled = bool(prof.mirror_enabled)
        self._mirror_to = str(prof.mirror_to or "")
        self.chk_consistent_path.setChecked(bool(prof.consistent_path))
        self.chk_dailies.setChecked(bool(prof.dailies))
        self.chk_deep_qc.setChecked(bool(prof.deep_qc))
        if prof.scan_types:
            allowed = {str(t).upper() for t in prof.scan_types}
            for key, cb in self.scan_checks.items():
                cb.setChecked(key.upper() in allowed)
        if isinstance(prof.kitsu_targets, list) and len(prof.kitsu_targets) >= 3:
            rows = prof.kitsu_targets
            self.chk_kitsu_target0.setChecked(bool(rows[0].get("enabled", False)))
            if rows[0].get("task"):
                self.cmb_kitsu_task0.setEditText(str(rows[0]["task"]))
            if rows[0].get("status"):
                self.cmb_kitsu_status0.setEditText(str(rows[0]["status"]))
            self.chk_kitsu_target1.setChecked(bool(rows[1].get("enabled", True)))
            if rows[1].get("task"):
                self.cmb_kitsu_task.setEditText(str(rows[1]["task"]))
            if rows[1].get("status"):
                self.cmb_kitsu_status.setEditText(str(rows[1]["status"]))
            self.chk_kitsu_target2.setChecked(bool(rows[2].get("enabled", True)))
            if rows[2].get("task"):
                self.cmb_kitsu_task2.setEditText(str(rows[2]["task"]))
            if rows[2].get("status"):
                self.cmb_kitsu_status2.setEditText(str(rows[2]["status"]))
        self.chk_kitsu_mp4.setChecked(bool(prof.upload_mp4))
        self.chk_kitsu_burnin.setChecked(bool(prof.burnin_slate))
        if prof.overwrite == "always":
            self.chk_overwrite.setChecked(True)
        else:
            self.chk_skip.setChecked(True)
        self.chk_verify.setChecked(bool(prof.verify))
        idx_hash = self.cmb_hash.findText(str(prof.hash_kind or ""))
        if idx_hash >= 0:
            self.cmb_hash.setCurrentIndex(idx_hash)
        self.chk_auto_threads.setChecked(bool(prof.auto_threads))
        self.spin_threads.setValue(max(1, min(16, int(prof.threads or MAX_WORKERS))))
        self._bandwidth_mb_s = float(prof.bandwidth_mb_s or 0.0)
        if hasattr(self, "cmb_qf_task"):
            idx_qft = self.cmb_qf_task.findData(str(prof.quick_fetch_task or ""))
            if idx_qft >= 0:
                self.cmb_qf_task.setCurrentIndex(idx_qft)
            elif prof.quick_fetch_task:
                self.cmb_qf_task.addItem(prof.quick_fetch_task, prof.quick_fetch_task)
                self.cmb_qf_task.setCurrentIndex(self.cmb_qf_task.count() - 1)
            self.btn_qf_status.set_selected_values(prof.quick_fetch_statuses or [])
            self.btn_qf_assignee.set_selected_values(prof.quick_fetch_assignees or [])
        if prof.kitsu_project_id:
            self._kitsu_project_id = prof.kitsu_project_id
            self._kitsu_config["project_id"] = prof.kitsu_project_id
            if prof.kitsu_project_name:
                self._kitsu_config["project_name"] = prof.kitsu_project_name
        self._refresh_profile_combo()
        self._update_status_badges()
        self._update_previews()
        self._update_controls()
        self._update_kitsu_badge()

    def _auto_switch_profile_for_project(self, project_id: str, project_name: str = "") -> bool:
        prof = self._profile_mgr.find_by_project_id(project_id)
        if prof is not None:
            self._apply_profile(prof)
            self.log(f"Auto-switched profile: {prof.name}", C_BLUE)
            return True
        if project_id:
            self._apply_project_preset(project_id, project_name)
        return False

    def _on_profile_selected(self, _index: int):
        if not hasattr(self, "cmb_profile"):
            return
        pid = str(self.cmb_profile.currentData() or "")
        if not pid:
            self._profile_mgr.active_id = ""
            return
        prof = self._profile_mgr.get(pid)
        if prof is not None:
            self._apply_profile(prof)
            self.log(f"Switched profile: {prof.name}", C_BLUE)
            self.save_session()

    def _save_active_profile(self):
        pid = self._profile_mgr.active_id
        if not pid:
            self._create_new_profile()
            return
        prof = self._profile_mgr.get(pid)
        if not prof:
            self._create_new_profile()
            return
        snap = self._snapshot_profile_state(
            name=prof.name,
            kitsu_project_name=prof.kitsu_project_name or str(self._kitsu_config.get("project_name") or ""),
        )
        self._profile_mgr.update(pid, snap)
        self._refresh_profile_combo()
        self.save_session()
        self.log(f"Saved profile: {prof.name}", C_BLUE)

    def _create_new_profile(self):
        default_name = str(self._kitsu_config.get("project_name") or "").strip() or "New Profile"
        name, ok = QInputDialog.getText(self, "New Profile", "Profile name:", text=default_name)
        if not ok or not name.strip():
            return
        snap = self._snapshot_profile_state(name=name.strip(), kitsu_project_name=default_name)
        prof = self._profile_mgr.create(name.strip(), snap)
        self._refresh_profile_combo()
        self.save_session()
        self.log(f"Created profile: {prof.name}", C_BLUE)

    def _delete_active_profile(self):
        pid = self._profile_mgr.active_id
        if not pid:
            return
        prof = self._profile_mgr.get(pid)
        if not prof:
            return
        ans = QMessageBox.question(self, APP_NAME, f"Delete profile '{prof.name}'?")
        if ans != QMessageBox.StandardButton.Yes:
            return
        self._profile_mgr.delete(pid)
        self._refresh_profile_combo()
        self.save_session()
        self.log(f"Deleted profile: {prof.name}")

    def open_kitsu_dialog(self):
        if self._busy():
            self.log("Wait for the current scan or copy to finish before fetching from Kitsu.")
            return
        self._save_current_project_preset()
        dlg = KitsuDialog(self._kitsu_client, self._kitsu_config, parent=self)
        dlg.import_requested.connect(self._on_kitsu_import)
        dlg.exec()
        self._kitsu_config = dlg.export_config()
        chosen_pid = str(self._kitsu_config.get("project_id") or "")
        if chosen_pid and chosen_pid != self._kitsu_project_id:
            self._kitsu_project_id = chosen_pid
            self._auto_switch_profile_for_project(chosen_pid, str(self._kitsu_config.get("project_name") or ""))
        if dlg.project_task_types or dlg.project_task_statuses:
            self._populate_kitsu_publish_targets(dlg.project_task_types, dlg.project_task_statuses)
            self._populate_quick_fetch_choices(dlg.project_task_types, dlg.project_task_statuses, [])
        self._update_kitsu_badge()
        self.save_session()
        if self._kitsu_client.access_token and (self._kitsu_project_id or self._kitsu_config.get("project_id")):
            self._refresh_quick_fetch_meta()

    def _on_kitsu_import(self, records: list, replace: bool, project_name: str, project_id: str = ""):
        self._save_current_project_preset()
        if project_id:
            self._kitsu_project_id = project_id
            self._auto_switch_profile_for_project(project_id, project_name)
        new_shots = shots_from_kitsu(records)
        self._apply_loaded_shots(new_shots, replace=replace, source_desc=f"Kitsu ({project_name})")

    def on_tree_dropped(self, paths: list):
        if self._scanning:
            self.log("Wait for the scan to finish before adding shots.")
            return
        known = {s.name for s in self.shots}
        for p in paths:
            if isinstance(p, str):
                nuke_recs = shot_import.parse_nuke_write_shots(p)
                if nuke_recs:
                    self._import_nuke_write_records(nuke_recs, source_desc="Dropped Nuke Write")
                else:
                    try:
                        self._import_from_table_or_text([], p, replace=False, source_desc="Dropped Text")
                    except ValueError:
                        pass
                continue
            if p.is_dir():
                if p.name in known:
                    continue
                if not self.copy_edit.text().strip():
                    self.copy_edit.setText(str(p.parent))
                direct_cnt = len(direct_files(p, (), True))
                if direct_cnt > 0:
                    frames: int | None = direct_cnt
                else:
                    sub_counts = [
                        len(direct_files(Path(dp) / d, (), True))
                        for dp, dns, _ in os.walk(p)
                        for d in dns
                        if not is_system_name(d)
                    ]
                    best_sub = max(sub_counts, default=0)
                    frames = best_sub if best_sub > 0 else None
                self.shots.append(Shot(name=p.name, frames=frames))
                known.add(p.name)
                self.log(f"Added shot folder {p.name} ({frames_text(frames)} frames)")
            elif p.suffix.lower() in (".csv", ".xlsx", ".xlsm", ".xls", ".png", ".jpg", ".jpeg", ".nk"):
                self.load_import_path(p, replace=False)
        self.refresh_tree()
        self._update_previews()

    # ---------- add / remove / clear / context menu ----------
    def add_folder_shot(self):
        if self._scanning:
            return
        folder = QFileDialog.getExistingDirectory(self, "Select a shot folder")
        if folder:
            self.on_tree_dropped([Path(folder)])

    def add_named_shot(self):
        if self._scanning:
            return
        name, ok = QInputDialog.getText(self, APP_NAME, "Shot name (e.g. HHCC_SC07_0250):")
        name = name.strip() if ok else ""
        if not name:
            return
        if "/" in name or "\\" in name:
            QMessageBox.warning(self, APP_NAME, "Shot name cannot contain / or \\.")
            return
        if any(s.name == name for s in self.shots):
            self.log(f"Shot {name} is already in the list.")
            return
        frames, ok = QInputDialog.getInt(self, APP_NAME, f"Frames for {name}:", 0, 0, 1000000)
        if not ok:
            return
        self.shots.append(Shot(name=name, frames=frames))
        self.log(f"Added shot {name} ({frames} frames)")
        self.refresh_tree()
        self._update_previews()

    def discover_newer_shots(self):
        if self._busy():
            return
        copy_from = self._copy_from()
        paste_to = self._paste_to()
        if copy_from is None or not copy_from.is_dir():
            QMessageBox.warning(self, APP_NAME, "COPY FROM folder was not found.")
            return
        if paste_to is None or not paste_to.is_dir():
            QMessageBox.warning(self, APP_NAME, "PASTE TO folder was not found.")
            return
        mode = self._effective_mode()
        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        existing = {s.name for s in self.shots}
        newer = find_newer_source_shots(copy_from, paste_to, dailies, existing)
        if not newer:
            QMessageBox.information(self, APP_NAME, "No shots with a newer version than PASTE TO were found.")
            return
        for name in newer:
            self.shots.append(Shot(name=name, frames=None))
        self.log(f"Discovered {len(newer)} shot(s) with newer version than destination: {', '.join(newer)}")
        self.refresh_tree()
        self._update_previews()

    def remove_selected(self):
        if self._busy():
            self.log("Cannot remove shots while scanning or copying.")
            return
        indices = set()
        for item in self.tree.selectedItems():
            owner = item if item.parent() is None else item.parent()
            index = owner.data(COL_NAME, ROLE_INDEX)
            if index is not None:
                indices.add(index)
        if not indices:
            self.log("Select one or more shots first.")
            return
        if len(indices) > 1:
            names = [self.shots[i].name for i in sorted(indices)]
            preview = "\n".join(names[:10]) + ("\n..." if len(names) > 10 else "")
            answer = QMessageBox.question(self, APP_NAME,
                                          f"Remove {len(indices)} shot(s) from the list?\n\n{preview}")
            if answer != QMessageBox.StandardButton.Yes:
                return
        for index in sorted(indices, reverse=True):
            del self.shots[index]
        self.log(f"Removed {len(indices)} shot(s)")
        self.refresh_tree()
        self._update_previews()

    def clear_shots(self):
        """CLEAR: empty the shot list and the log view (the app log file is kept)."""
        if self._busy():
            return
        has_log = bool(self.log_view.toPlainText().strip())
        if not self.shots and not has_log:
            return
        question = "Clear the whole shot list and the log?" if self.shots else "Clear the log?"
        answer = QMessageBox.question(self, APP_NAME, question)
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._sfx.play("clear")
        self.log_view.clear()
        if self.shots:
            self.shots = []
            self.scan_config = None
            self.current_mode = MODE_LOCAL
            self._expanded.clear()
            self.refresh_tree()
            self._update_previews()

    def _sample_io(self):
        """Once a second: transfer rate (MB/s) and active time (%) from the copy threads."""
        now = time.monotonic()
        total_bytes, busy = self.io.snapshot()
        last_bytes, last_busy, last_time = self._io_last
        elapsed = max(now - last_time, 1e-6)
        rate = (total_bytes - last_bytes) / elapsed / (1024 * 1024)
        active = min(100.0, max(0.0, (busy - last_busy) / elapsed * 100.0))
        self._io_last = (total_bytes, busy, now)
        self.stat_active.push(active, f"{active:.0f} %")
        self.stat_rate.push(rate, f"{rate:.1f} MB/s")
        if self.recorder is not None:
            self.recorder.sample(rate, active, self.spin_threads.value())

    def _shot_folder(self, index: int):
        """Full source folder of a shot: from the scan, or from a quick search."""
        shot = self.shots[index]
        if shot.scan and shot.scan.units:
            return shot.scan.units[0].path
        copy_from = self._copy_from()
        if copy_from is None or not copy_from.is_dir():
            return None
        key = (str(copy_from), shot.name)
        if key not in self._preview_cache:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                self._preview_cache[key] = find_first_folder(
                    copy_from, shot.name, [s.name for s in self.shots])
            finally:
                QApplication.restoreOverrideCursor()
        return self._preview_cache[key]

    def _item_path(self, item: QTreeWidgetItem):
        """Folder that a row points to: the variant folder, or the shot's folder."""
        if item.parent() is not None:
            value = item.data(COL_NAME, ROLE_PATH)
            return Path(value) if value else None
        index = item.data(COL_NAME, ROLE_INDEX)
        if index is None or index >= len(self.shots):
            return None
        return self._shot_folder(index)

    def configure_ocr_settings(self):
        key, ok = QInputDialog.getText(
            self,
            "OCR Settings (Gemini Vision)",
            "Optional Gemini API Key for high-accuracy table OCR\n"
            "(leave blank to use RapidOCR / Windows OCR):",
            QLineEdit.EchoMode.Password,
            self._gemini_api_key,
        )
        if ok:
            self._gemini_api_key = key.strip()
            self.save_session()
            state = "saved" if self._gemini_api_key else "cleared (using local OCR)"
            self.log(f"OCR Gemini API key {state}.")

    def _set_tree_filter(self, key: str):
        self._tree_filter = key
        for k, btn in self._tree_filter_btns.items():
            btn.setChecked(k == key)
        self._apply_tree_filter()

    def _shot_matches_tree_filter(self, shot: Shot, needle: str) -> bool:
        if needle:
            hay = f"{shot.seq} {shot.name} {status_text(shot)}".lower()
            if needle not in hay:
                return False
        flt = self._tree_filter
        if flt == "all":
            return True
        if flt == "done":
            return shot.state == "done"
        if flt == "missing":
            return shot.scan is not None and shot.scan.found == 0 and not shot.scan.copied
        if flt == "mismatch":
            return (
                shot.scan is not None
                and shot.scan.found > 0
                and not shot.scan.copied
                and not frames_match(shot.scan.found, shot.frames)
            )
        if flt == "ready":
            return (
                shot.state != "done"
                and shot.scan is not None
                and shot.scan.found > 0
                and not shot.scan.copied
                and (frames_match(shot.scan.found, shot.frames) or shot.force_copy)
            )
        return True

    def _apply_tree_filter(self, *_):
        needle = self.tree_search_edit.text().strip().lower()
        for idx, item in self.items.items():
            if idx < len(self.shots):
                item.setHidden(not self._shot_matches_tree_filter(self.shots[idx], needle))

    def _shot_source_and_dest(self, shot: Shot, src_path: Path | None = None) -> tuple[Path | None, Path | None]:
        """Compute (source_path, destination_path) for a shot or variant."""
        if src_path is None:
            if shot.scan and shot.scan.units:
                src_path = shot.scan.units[0].path
            else:
                copy_from = self._copy_from()
                if copy_from:
                    src_path = self._preview_cache.get((str(copy_from), shot.name))

        paste_to = self._paste_to()
        if paste_to is None:
            return src_path, None

        mode = shot.scan.mode if shot.scan else self._effective_mode()
        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        base = (paste_to / dailies) if (mode == MODE_PUBLISH and dailies) else paste_to
        copy_from = self._copy_from()

        if src_path is not None:
            if mode == MODE_PUBLISH:
                dst_path = base / src_path.name
            elif copy_from is not None:
                try:
                    dst_path = paste_to / src_path.relative_to(copy_from)
                except ValueError:
                    dst_path = paste_to / src_path.name
            else:
                dst_path = paste_to / src_path.name
        else:
            dst_path = base / shot.name
        return src_path, dst_path

    def _add_paste_action(self, menu: QMenu):
        act_paste = menu.addAction("Paste")
        paste_font = act_paste.font()
        paste_font.setBold(True)
        act_paste.setFont(paste_font)
        act_paste.setToolTip("Paste shot list, Nuke Write node, folders, or screenshot from clipboard (Ctrl+V)")
        act_paste.setEnabled(not self._busy())
        act_paste.triggered.connect(lambda _=False: self.paste_from_clipboard(from_tree=True))
        return act_paste

    def on_tree_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        if item is None:
            menu = QMenu(self)
            menu.setToolTipsVisible(True)
            self._add_paste_action(menu)
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return
        if not item.isSelected():
            self.tree.clearSelection()
            item.setSelected(True)
        src_path = self._item_path(item)
        top = item.parent() or item
        index = top.data(COL_NAME, ROLE_INDEX)
        dst_path = None
        if index is not None and index < len(self.shots):
            _, dst_path = self._shot_source_and_dest(self.shots[index], src_path=src_path)

        selected_indices = []
        for sel in self.tree.selectedItems():
            t = sel.parent() or sel
            idx = t.data(COL_NAME, ROLE_INDEX)
            if idx is not None and idx < len(self.shots) and idx not in selected_indices:
                selected_indices.append(idx)
        if not selected_indices and index is not None and index < len(self.shots):
            selected_indices.append(index)

        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        act_refresh = menu.addAction("Refresh Status")
        act_refresh.setToolTip("Reset shot status so it can be copied again")
        act_refresh.setEnabled(bool(selected_indices) and not self._busy())
        act_refresh.triggered.connect(
            lambda _=False, idxs=list(selected_indices): self.refresh_shots_status(idxs)
        )
        menu.addSeparator()
        self._add_paste_action(menu)
        act_rv = menu.addAction(
            f"Open in RV ({len(selected_indices)})" if len(selected_indices) > 1 else "Open in RV"
        )
        rv_font = act_rv.font()
        rv_font.setBold(True)
        act_rv.setFont(rv_font)
        act_rv.triggered.connect(
            lambda _=False, idxs=list(selected_indices), ep=(src_path if len(selected_indices) == 1 and item.parent() is not None else None):
                self.open_in_rv(idxs, explicit_path=ep)
        )
        if len(selected_indices) == 1:
            act_wipe = menu.addAction("Compare in RV (Wipe Source vs Dest)")
            act_wipe.triggered.connect(lambda _=False, i=selected_indices[0]: self.compare_in_rv(i))
            act_ql = menu.addAction("QuickLook Preview (Space)")
            act_ql.triggered.connect(lambda _=False, i=selected_indices[0]: self.open_quicklook(i))
        act_top = menu.addAction("Move to Top (Priority)")
        act_top.setEnabled(not self._busy())
        act_top.triggered.connect(lambda _=False, idxs=list(selected_indices): self.move_shots_to_top(idxs))
        menu.addSeparator()
        act_open_src = menu.addAction("Open Source")
        act_open_dst = menu.addAction("Open Destination")
        act_copy = menu.addAction("Copy path")
        if item.parent() is None and index is not None and index < len(self.shots):
            shot = self.shots[index]
            if shot.scan and shot.scan.suggested_folders:
                for spath in shot.scan.suggested_folders:
                    act_use = menu.addAction(f"Use suggested folder: {Path(spath).name}")
                    act_use.setToolTip(spath)
                    act_use.setEnabled(not self._busy())
                    act_use.triggered.connect(
                        lambda _=False, i=index, p=spath: self.use_suggested_folder(i, p)
                    )
            can_kitsu = bool(
                self._kitsu_client.access_token
                and (self._kitsu_project_id or self._kitsu_config.get("project_id"))
                and not self._busy()
            )
            act_kitsu_notes = menu.addAction("Kitsu Notes & Quick Status...")
            act_kitsu_notes.setEnabled(can_kitsu and bool(shot.kitsu_id))
            act_kitsu_notes.setToolTip(
                "View Kitsu comments, change status, and reply"
                if (can_kitsu and shot.kitsu_id)
                else "Connect to Kitsu and Sync Kitsu ID first"
            )
            act_kitsu_notes.triggered.connect(lambda _=False, i=index: self.open_kitsu_notes_dialog(i))

            act_kitsu_now = menu.addAction(
                f"Update Kitsu Now ({len(selected_indices)})" if len(selected_indices) > 1 else "Update Kitsu Now"
            )
            act_kitsu_now.setEnabled(can_kitsu)
            act_kitsu_now.setToolTip(
                "Update Kitsu task status + comment path + preview without re-copying files"
                if can_kitsu else "Connect to Kitsu and select a project first"
            )
            act_kitsu_now.triggered.connect(
                lambda _=False, idxs=list(selected_indices): [self.update_kitsu_now(i) for i in idxs]
            )
            act_force = menu.addAction("Force copy")
            act_force.setCheckable(True)
            act_force.setChecked(shot.force_copy)
            act_force.setEnabled(shot.scan is not None and shot.scan.found > 0
                                 and shot.state != "done" and not self._busy())
            act_force.setToolTip("Copy even if the frame count differs; existing files are overwritten")
            act_force.triggered.connect(
                lambda checked=False, i=index: self.set_force_copy(i, checked))
            if shot.scan and shot.scan.duplicate_warning:
                act_keep_dup = menu.addAction("Use This Path (Remove Other Dup)")
                act_keep_dup.setEnabled(not self._busy())
                act_keep_dup.triggered.connect(lambda _=False, i=index: self.use_this_duplicate_path(i))
        act_chk_dest = menu.addAction("Check Dest Files")
        act_chk_dest.setEnabled(bool(selected_indices))
        act_chk_dest.triggered.connect(
            lambda _=False, idxs=list(selected_indices): self.check_dest_files(idxs)
        )
        menu.addSeparator()
        act_remove = menu.addAction("Remove")
        act_remove.setEnabled(not self._busy())

        if src_path is None:
            act_open_src.setEnabled(False)
            act_copy.setEnabled(False)
            act_open_src.setToolTip("Source folder not found in COPY FROM")
            act_copy.setToolTip("Source folder not found in COPY FROM")
        if dst_path is None:
            act_open_dst.setEnabled(False)
            act_open_dst.setToolTip("PASTE TO folder is not set")

        act_open_src.triggered.connect(lambda _=False: self.open_path(src_path))
        act_open_dst.triggered.connect(lambda _=False: self.open_dest_path(dst_path))
        act_copy.triggered.connect(lambda _=False: self.copy_path(src_path))
        act_remove.triggered.connect(lambda _=False: self.remove_selected())
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    def _start_recording(self, **config):
        try:
            self.recorder = RunRecorder(config)
            self.log(f"Run record: {self.recorder.dir}")
        except OSError as exc:
            self.recorder = None
            self.log(f"Run record not written: {exc}", C_YELLOW)

    def _finish_recording(self, outcome: str):
        if self.recorder is None:
            return
        try:
            self.recorder.close(outcome)
        except OSError as exc:
            self.log(f"Run record could not be finished: {exc}", C_YELLOW)
        self.recorder = None

    def _on_file_done(self, index: int, src: str, nbytes: int, seconds: float,
                      result: str, error: str, checksum: str = "", verified: bool = False):
        if self.recorder is not None and index < len(self.shots):
            self.recorder.file_done(
                self.shots[index].name, src, nbytes, seconds, result, error,
                checksum=checksum, verified=verified,
            )

    def show_about(self):
        AboutDialog(self).exec()

    def use_suggested_folder(self, index: int, folder_path: str):
        if self._busy() or index >= len(self.shots):
            return
        shot = self.shots[index]
        folder = Path(folder_path)
        if not folder.is_dir():
            QMessageBox.warning(self, APP_NAME, f"Folder not found:\n{folder}")
            return
        mode = self._effective_mode()
        exts = self._selected_exts(mode)
        skip_sys = self._skip_system
        matched = [folder] + [
            Path(dp) / d
            for dp, dns, _ in os.walk(folder)
            for d in dns
            if not is_system_name(d)
        ]
        res = analyze_shot(shot.name, matched, mode, exts, skip_sys)
        copy_from = self._copy_from() or folder.parent
        res.source = str(copy_from)
        paste_to = self._paste_to()
        if paste_to is not None:
            dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
            mark_destination(res, shot.name, mode, copy_from, paste_to, dailies)
        shot.scan = res
        if shot.state not in ("done", "partial"):
            shot.state = "scanned"
        self.refresh_tree()
        self._update_previews()
        self.log(f"Mapped {shot.name} -> {folder}")

    def update_kitsu_now(self, index: int):
        if index >= len(self.shots):
            return
        shot = self.shots[index]
        if not shot.scan or not shot.scan.units:
            folder = self._shot_folder(index)
            if folder is None or not folder.is_dir():
                QMessageBox.warning(self, APP_NAME, f"Source folder for {shot.name} was not found.")
                return
            mode = self._effective_mode()
            exts = self._selected_exts(mode)
            res = analyze_shot(shot.name, [folder], mode, exts, self._skip_system)
            res.source = str(self._copy_from() or folder.parent)
            shot.scan = res
        self._queue_kitsu_publish_update(shot)

    def refresh_shots_status(self, indices: list[int]):
        if self._busy():
            return
        refreshed = []
        for idx in indices:
            if not (0 <= idx < len(self.shots)):
                continue
            shot = self.shots[idx]
            shot.state = "scanned" if shot.scan is not None else "new"
            shot.done = 0
            shot.force_overwrite = False
            if shot.scan is not None and shot.scan.copied:
                shot.scan.copied = False
            self._refresh_row(idx)
            refreshed.append(shot.name)
        if refreshed:
            self._apply_tree_filter()
            self._update_controls()
            preview = ", ".join(refreshed[:5]) + ("..." if len(refreshed) > 5 else "")
            self.log(f"Refreshed status for {len(refreshed)} shot(s): {preview}")

    def set_force_copy(self, index: int, checked: bool):
        shot = self.shots[index]
        shot.force_copy = checked
        self._refresh_row(index)
        state = "on (frame mismatch allowed, files overwritten)" if checked else "off"
        self.log(f"Force copy {state}: {shot.name}")

    def copy_path(self, path: Path):
        QApplication.clipboard().setText(str(path))
        self.log(f"Copied path: {path}")

    def open_path(self, path: Path):
        if not path.exists():
            QMessageBox.warning(self, APP_NAME, f"Folder not found:\n{path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            QMessageBox.warning(self, APP_NAME, f"Could not open:\n{path}")

    def open_dest_path(self, path: Path):
        target = path
        while target is not None and not target.exists():
            parent = target.parent
            if parent == target:
                target = None
                break
            target = parent
        if target is None or not target.exists():
            QMessageBox.warning(self, APP_NAME, f"Destination folder not found:\n{path}")
            return
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, APP_NAME, f"Could not open:\n{target}")

    def refresh_tree(self):
        self.tree.clear()
        self.items = {}
        self.tree.set_hint(not self.shots)
        for i, shot in enumerate(self.shots):
            top = QTreeWidgetItem(self.tree)
            top.setData(COL_NAME, Qt.ItemDataRole.UserRole, shot.name)
            top.setData(COL_NAME, ROLE_INDEX, i)
            self.items[i] = top
            self._fill_top(top, i, shot)
            if shot.scan and len(shot.scan.units) > 1:
                for unit in shot.scan.units:
                    child = QTreeWidgetItem(top)
                    child.setText(COL_NAME, unit.path.name)
                    child.setData(COL_NAME, ROLE_PATH, str(unit.path))
                    child.setText(COL_VERSION, unit.label)
                    child.setText(COL_FRAMES, frames_text(shot.frames))
                    child.setText(COL_STATUS, f"{unit.found}/{frames_text(shot.frames)}")
                    child.setToolTip(COL_STATUS, f"Missing: {unit.gaps[:60]}" if unit.gaps else "")
                    apply_style(child, {"color": C_YELLOW} if shot.scan.copied
                                else unit_style(unit.found, shot.frames))
                top.setExpanded(shot.name in self._expanded)
        self._apply_tree_filter()

    def _fill_top(self, item: QTreeWidgetItem, index: int, shot: Shot):
        item.setText(COL_NO, str(index + 1))
        item.setText(COL_SEQ, shot.seq)
        item.setText(COL_NAME, shot.name)
        item.setText(COL_VERSION, shot.scan.version_text if shot.scan else shot.hint_version)
        item.setText(COL_FRAMES, frames_text(shot.frames))
        item.setText(COL_KITSU, shot.kitsu_summary)
        item.setText(COL_STATUS, status_text(shot))
        src_path, dst_path = self._shot_source_and_dest(shot)
        tip_lines = [
            f"Source: {src_path if src_path else '(not found / not scanned)'}",
            f"Destination: {dst_path if dst_path else '(PASTE TO not set)'}",
        ]
        problem = shot_problem(shot)
        if problem:
            tip_lines.append(problem[1])
        tip = "\n".join(tip_lines)
        for col in range(COLUMNS):
            item.setToolTip(col, tip)
        apply_style(item, row_style(shot))

    def _refresh_row(self, index: int):
        item = self.items.get(index)
        if item is not None and index < len(self.shots):
            self._fill_top(item, index, self.shots[index])
            self._apply_tree_filter()

    def _on_expanded(self, item: QTreeWidgetItem):
        name = item.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if name:
            self._expanded.add(name)

    def _on_collapsed(self, item: QTreeWidgetItem):
        name = item.data(COL_NAME, Qt.ItemDataRole.UserRole)
        if name:
            self._expanded.discard(name)

    # ---------- scan (LOCAL / PUBLISH buttons) ----------
    def start_scan(self, mode: str):
        if self._busy():
            return
        if not self.shots:
            QMessageBox.information(self, APP_NAME, "Load a CSV file first.")
            return
        copy_from = self._copy_from()
        if copy_from is None or not copy_from.is_dir():
            QMessageBox.warning(self, APP_NAME, "COPY FROM folder was not found.")
            return
        config = self._current_config(mode)
        self.current_mode = mode
        self._scanning = True
        self._update_controls()
        self._sfx.play("scan")
        self.log(f"{mode}: scanning {len(self.shots)} shot(s) under {copy_from} ...")
        paste_to = self._paste_to()
        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        # Collapse any prior duplicate rows sharing (name, dept) before re-scanning
        dedup_shots: list[Shot] = []
        seen_keys: set[tuple[str, str]] = set()
        for s in self.shots:
            key = (s.name, s.dept)
            if key in seen_keys and s.scan and s.scan.duplicate_warning:
                continue
            seen_keys.add(key)
            dedup_shots.append(s)
        self.shots = dedup_shots
        self.scan_worker = ScanWorker(
            [s.name for s in self.shots], copy_from,
            mode, config[2], config[3], paste_to, dailies,
            deep_qc=self.chk_deep_qc.isChecked(),
            depts=[s.dept for s in self.shots],
        )
        self.scan_worker.finished_scan.connect(
            lambda results, error, cfg=config: self._on_scan_done(results, error, cfg))
        self.scan_worker.start()

    def _on_scan_done(self, results: list, error: str, config: tuple):
        self._scanning = False
        if error:
            self._auto_publish_pending = False
            self.log(f"Scan failed: {error}")
            QMessageBox.critical(self, APP_NAME, f"Scan failed:\n{error}")
        else:
            new_list: list[Shot] = []
            auto_added: list[str] = []
            split_shots: list[str] = []
            seen_orig: set[int] = set()
            for orig_idx, name, dept, res, is_auto in results:
                if is_auto:
                    s = Shot(name=name, frames=None, scan=res, state="scanned", dept=dept)
                    new_list.append(s)
                    if name not in auto_added:
                        auto_added.append(name)
                    continue
                base = self.shots[orig_idx]
                if orig_idx in seen_orig:
                    # Second department task (x2) for the same shot
                    s = Shot(
                        name=base.name,
                        frames=base.frames,
                        scan=res,
                        state="scanned",
                        force_copy=base.force_copy,
                        seq=base.seq,
                        kitsu_id=base.kitsu_id,
                        dept=dept,
                    )
                    if base.name not in split_shots:
                        split_shots.append(base.name)
                else:
                    seen_orig.add(orig_idx)
                    s = base
                    s.dept = dept
                    s.scan = res
                    # If a newer/uncopied version is on source, re-enable done shot for copy
                    if s.state == "done" and not res.copied and res.found > 0:
                        s.state = "scanned"
                        s.done = 0
                        s.force_overwrite = False
                    elif s.state not in ("done", "partial"):
                        s.state = "scanned"
                new_list.append(s)

            if new_list:
                self.shots = new_list
            if split_shots:
                self.log(f"Split prep + comp tasks for {len(split_shots)} shot(s): {', '.join(split_shots)}")
            if auto_added:
                self.log(f"Auto-added {len(auto_added)} shot(s) with newer version than destination: {', '.join(auto_added)}")

            self.scan_config = config
            copied = sum(1 for s in self.shots if s.scan and s.scan.copied)
            ok = sum(1 for s in self.shots if s.scan and not s.scan.copied
                     and frames_match(s.scan.found, s.frames) and s.scan.found
                     and s.scan.qc_healthy)
            mism = sum(1 for s in self.shots if s.scan and not s.scan.copied
                       and s.scan.found and not frames_match(s.scan.found, s.frames))
            none = sum(1 for s in self.shots if not s.scan or (s.scan.found == 0 and not s.scan.copied))
            self.log(f"Scan done: {ok} ready, {copied} already copied (skipped), "
                     f"{mism} mismatch (skipped), {none} without files")
            for s in self.shots:
                problem = shot_problem(s)
                if problem is None:
                    continue
                colour, reason, path = problem
                tag = "YELLOW" if colour == C_YELLOW else "RED"
                self.log(f"  [{tag}] {s.name}: {reason}", colour)
                for line in path.splitlines():
                    self.log(f"      path: {line}", colour)
        self.refresh_tree()
        self._update_previews()
        self._update_controls()
        if self._auto_publish_pending and not error:
            self._auto_publish_pending = False
            self.on_start(skip_confirm=True)

    # ---------- START / PAUSE / STOP ----------
    def _collect_plans(self, mode: str, copy_from: Path | None, paste_to: Path, dailies: str):
        overwrite_all = self.chk_overwrite.isChecked()
        plans, total, version_diffs = [], 0, []
        for i, shot in enumerate(self.shots):
            if (shot.scan is None or shot.state == "done" or shot.scan.found == 0
                    or (shot.scan.duplicate_warning and not shot.force_copy)
                    or (not shot.scan.qc_healthy and not shot.force_copy)
                    or (not frames_match(shot.scan.found, shot.frames) and not shot.force_copy)
                    or (shot.scan.copied and not (overwrite_all or shot.force_copy))):
                continue
            jobs = build_jobs(shot, mode, copy_from, paste_to, dailies)
            if not jobs:
                continue
            if mode == MODE_PUBLISH and shot.scan.units:
                dst_parent = (paste_to / dailies) if dailies else paste_to
                vdiff = qc_inspector.compare_version_frames(
                    len(jobs), dst_parent, shot.scan.units[0].path.name, shot.name
                )
                if vdiff:
                    version_diffs.append(vdiff)
            plans.append((i, shot.frames, jobs,
                          overwrite_all or shot.force_overwrite or shot.force_copy))
            total += len(jobs)
        return plans, total, overwrite_all, version_diffs

    def on_start(self, skip_confirm: bool = False):
        if self._busy():
            return
        if not self.scan_config or not any(s.scan for s in self.shots):
            if not skip_confirm:
                QMessageBox.information(self, APP_NAME, "Scan first: press SCAN.")
            return
        mode = self.scan_config[0]
        if self._current_config(mode) != self.scan_config:
            if not skip_confirm:
                QMessageBox.warning(self, APP_NAME,
                                    "Settings changed since the last scan.\n"
                                    "Press SCAN again.")
            return
        copy_from = self._copy_from()
        paste_to = self._paste_to()
        if paste_to is None:
            if not skip_confirm:
                QMessageBox.warning(self, APP_NAME, "PASTE TO folder is empty.")
            return
        if self._is_inside(paste_to, copy_from):
            if not skip_confirm:
                QMessageBox.warning(self, APP_NAME, "PASTE TO cannot be inside COPY FROM.")
            return

        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        for used in (copy_from, paste_to):
            if used is not None:
                self.remember_path(str(used))
        plans, total, overwrite_all, version_diffs = self._collect_plans(mode, copy_from, paste_to, dailies)
        if not plans:
            if not skip_confirm:
                QMessageBox.information(self, APP_NAME,
                                        "No shot is ready to copy.\n"
                                        "Shots with mismatched frames, QC failures, or no files are skipped.")
            return

        check = preflight([(p[2], p[3]) for p in plans], paste_to)
        if not check["writable"]:
            if not skip_confirm:
                QMessageBox.warning(self, APP_NAME, f"PASTE TO cannot be written to:\n{paste_to}")
            return
        summary = (f"{check['to_copy']} file(s) to copy, {format_bytes(check['need'])} needed"
                   + (f", {format_bytes(check['free'])} free" if check["free"] is not None else ""))
        if check["free"] is not None and check["need"] > check["free"]:
            if not skip_confirm:
                QMessageBox.warning(self, APP_NAME,
                                    f"Not enough free space on the destination.\n\n{summary}")
            return
        warnings = list(version_diffs)
        if check["empty"]:
            warnings.append(f"{check['empty']} source file(s) are empty (0 bytes)")
        if check["long_paths"]:
            warnings.append(f"{check['long_paths']} destination path(s) are longer than "
                            f"{WINDOWS_PATH_LIMIT} characters and may fail on Windows")
        if check["leftovers"]:
            warnings.append(f"{check['leftovers']} unfinished .part file(s) on the destination "
                            "will be replaced")
        self.log(f"Pre-check: {summary}")
        for warning in warnings:
            self.log(f"Pre-check warning: {warning}", C_YELLOW)
        if not (skip_confirm or self._quick_start):
            extra = "\n\n" + summary + ("\n" + "\n".join(warnings) if warnings else "")
            answer = QMessageBox.question(
                self, APP_NAME,
                f"{mode}: copy {len(plans)} shot(s), {total} file(s)?\n\n"
                f"Mode: {'OVERWRITE' if overwrite_all else 'SKIP existing files'}\n"
                f"To: {paste_to}{os.sep}" + (f"{dailies}{os.sep}" if dailies else "") + extra)
            if answer != QMessageBox.StandardButton.Yes:
                return

        self._launch_copy_worker(plans, total, mode, overwrite_all, dailies, copy_from, paste_to)

    def _mirror_path(self) -> Path | None:
        if not self._mirror_enabled:
            return None
        txt = self._mirror_to_str()
        return Path(txt) if txt else None

    def _mirror_to_str(self) -> str:
        return self._mirror_to.strip().strip('"').strip()

    def on_dry_run(self):
        if self._busy():
            return
        if not self.scan_config or not any(s.scan for s in self.shots):
            QMessageBox.information(self, APP_NAME, "Scan first: press SCAN.")
            return
        mode = self.scan_config[0]
        copy_from = self._copy_from()
        paste_to = self._paste_to()
        if paste_to is None:
            QMessageBox.warning(self, APP_NAME, "PASTE TO folder is empty.")
            return
        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        plans, total, overwrite_all, version_diffs = self._collect_plans(mode, copy_from, paste_to, dailies)
        if not plans:
            QMessageBox.information(self, APP_NAME, "No shot is ready to copy.")
            return
        check = preflight([(p[2], p[3]) for p in plans], paste_to)
        rows = []
        vdiff_map = {}
        for vd in version_diffs:
            for idx, _fr, _jb, _ow in plans:
                if self.shots[idx].name in vd:
                    vdiff_map[self.shots[idx].name] = vd
        for idx, _frames, jobs, _ow in plans:
            s = self.shots[idx]
            sz = sum(src.stat().st_size for src, _ in jobs if src.exists())
            dst_sample = str(jobs[0][1].parent) if jobs else str(paste_to)
            note = vdiff_map.get(s.name, "Ready")
            rows.append({
                "shot": s.name,
                "files": len(jobs),
                "size": format_bytes(sz),
                "dest": dst_sample,
                "note": note,
                "warn": s.name in vdiff_map,
            })
        mirror = self._mirror_path()
        summary = (
            f"Simulation: {len(plans)} shot(s), {total} file(s), "
            f"{format_bytes(check['need'])} needed"
            + (f", Mirror → {mirror}" if mirror else "")
        )
        kitsu_summary = ""
        if mode == MODE_PUBLISH and self.chk_kitsu_publish.isChecked():
            t_list = []
            if self.chk_kitsu_target0.isChecked():
                t_list.append(f"{self.cmb_kitsu_task0.currentText()} → {self.cmb_kitsu_status0.currentText()}")
            if self.chk_kitsu_target1.isChecked():
                t_list.append(f"{self.cmb_kitsu_task.currentText()} → {self.cmb_kitsu_status.currentText()}")
            if self.chk_kitsu_target2.isChecked():
                t_list.append(f"{self.cmb_kitsu_task2.currentText()} → {self.cmb_kitsu_status2.currentText()}")
            if t_list:
                kitsu_summary = "Kitsu updates on finish: " + ", ".join(t_list)
        dlg = studio_dialogs.DryRunDialog(rows, summary, kitsu_summary, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.start_requested:
            self.on_start(skip_confirm=True)

    def open_studio_radar(self):
        studio_dialogs.StudioHealthDialog(self.shots, log_dir() / "history.csv", parent=self).exec()

    def open_command_palette(self):
        entries = [
            ("Scan Shots", "Action", lambda: self.start_scan(self._effective_mode())),
            ("Start Copy", "Action", self.on_start),
            ("Dry-Run Simulation", "Action", self.on_dry_run),
            ("Studio Health & Bottleneck Radar", "Action", self.open_studio_radar),
            ("Connect / Fetch from Kitsu...", "Kitsu", self.open_kitsu_dialog),
            ("Discover Newer Shots from Disk...", "Import", self.discover_newer_shots),
            ("Paste from Clipboard (Ctrl+V)", "Import", self.paste_from_clipboard),
            ("Open Settings (⚙)", "Action", self.open_settings_dialog),
            ("Toggle Watch Folder", "Automation", lambda: (setattr(self, "_watch_folder", not self._watch_folder), self._on_watch_toggled(self._watch_folder), self._update_status_badges())),
            ("Toggle Deep QC", "QC", self.chk_deep_qc.toggle),
            ("Swap COPY FROM / PASTE TO", "Paths", self.swap_paths),
            ("Clear Shot List", "Action", self.clear_shots),
        ]
        for idx, shot in enumerate(self.shots):
            entries.append((f"Jump to shot: {shot.name}", "Shot", lambda i=idx: self._jump_to_shot(i)))
        dlg = studio_dialogs.CommandPaletteDialog(entries, parent=self)
        if dlg.exec() == QDialog.DialogCode.Accepted and callable(dlg.chosen_callback):
            dlg.chosen_callback()

    def _jump_to_shot(self, index: int):
        item = self.items.get(index)
        if item is None:
            return
        self.tree.clearSelection()
        item.setSelected(True)
        self.tree.setCurrentItem(item)
        self.tree.scrollToItem(item)
        self._update_previews()

    def _on_watch_toggled(self, checked: bool):
        if checked:
            self._watch_sig = None
            self._watch_timer.start(5000)
            self.log("Watch Folder enabled (polling every 5s).")
        else:
            self._watch_timer.stop()
            self.log("Watch Folder stopped.")

    def _on_watch_tick(self):
        if self._busy() or not self.shots:
            return
        copy_from = self._copy_from()
        if copy_from is None or not copy_from.is_dir():
            return
        try:
            entries = list(os.scandir(copy_from))
            sig = (len(entries), max((e.stat().st_mtime_ns for e in entries), default=0))
        except OSError:
            return
        if self._watch_sig is None:
            self._watch_sig = sig
            return
        if sig != self._watch_sig:
            self._watch_sig = sig
            self.log("Watch Folder detected changes — rescanning...")
            self.start_scan(self._effective_mode())

    def _launch_copy_worker(self, plans, total: int, mode: str, overwrite_all: bool,
                            dailies: str, copy_from: Path | None, paste_to: Path | None):
        self._failed_jobs = []
        self._shot_started_map.clear()
        self.progress.setRange(0, max(total, 1))
        self.progress.setValue(0)
        self.progress.setFormat("%v / %m files")
        threads = 0 if self.chk_auto_threads.isChecked() else self.spin_threads.value()
        verify = self.chk_verify.isChecked()
        hash_kind = self.cmb_hash.currentText().strip().lower() if verify else copy_engine.HASH_NONE

        self._start_recording(
            mode=mode,
            threads=threads or "auto",
            overwrite=overwrite_all,
            dailies=dailies,
            copy_from=str(copy_from or ""),
            paste_to=str(paste_to or ""),
            shots=len(plans),
            files_planned=total,
            exts=list(self.scan_config[2]) if self.scan_config else [],
            skip_system=self._skip_system,
            verify=verify,
            hash_kind=hash_kind,
        )
        journal_path = (self.recorder.dir / "transfer_journal.jsonl") if self.recorder else None
        mirror_root = self._mirror_path()
        self.worker = CopyWorker(
            plans,
            self.io,
            threads,
            verify=verify,
            hash_kind=hash_kind,
            strict_fsync=self._strict_fsync,
            src_root=copy_from,
            dst_root=paste_to,
            mirror_root=mirror_root,
            bandwidth_mb_s=self._bandwidth_mb_s,
            journal_path=journal_path,
        )
        self.worker.shot_started.connect(self._on_shot_started)
        self.worker.shot_finished.connect(self._on_shot_finished)
        self.worker.snapshot_updated.connect(self._on_snapshot)
        self.worker.log.connect(self.log)
        self.worker.file_done.connect(self._on_file_done)
        self.worker.finished.connect(self._on_worker_finished)
        self._running = True
        self._progress_block = None
        self.btn_pause.setText("PAUSE")
        self._update_controls()
        self._sfx.play("start")
        topo = self.worker.topology
        self.log(
            f"Start {mode}: {len(plans)} shot(s), {total} file(s) "
            f"[topology={topo.kind}, threads={self.worker.engine.threads}"
            + (f", verify={hash_kind.upper()}" if verify else "")
            + "]"
        )
        self.worker.start()

    def on_retry_failed(self):
        if self._busy() or not self._failed_jobs:
            return
        grouped: dict[int, list[tuple[Path, Path]]] = {}
        overwrites: dict[int, bool] = {}
        for fj in self._failed_jobs:
            grouped.setdefault(fj.shot_index, []).append((fj.src, fj.dst))
            overwrites[fj.shot_index] = fj.overwrite or overwrites.get(fj.shot_index, False)
        plans = []
        total = 0
        for idx, jobs in grouped.items():
            if idx < len(self.shots):
                plans.append((idx, self.shots[idx].frames, jobs, overwrites[idx]))
                total += len(jobs)
        if not plans:
            self._failed_jobs = []
            self._update_controls()
            return
        self._launch_copy_worker(
            plans,
            total,
            self.current_mode,
            self.chk_overwrite.isChecked(),
            "",
            self._copy_from(),
            self._paste_to(),
        )

    def on_pause(self):
        if not self._running or self.worker is None:
            return
        self._sfx.play("pause")
        if self.worker.pause_event.is_set():
            self.worker.pause_event.clear()
            self.btn_pause.setText("PAUSE")
            self.log("Resumed")
        else:
            self.worker.pause_event.set()
            self.btn_pause.setText("RESUME")
            self.log("Paused")

    def on_stop(self):
        if not self._running or self.worker is None:
            return
        self._sfx.play("stop")
        self.worker.stop_event.set()
        self.worker.pause_event.clear()
        self.btn_pause.setText("PAUSE")
        self.log("Stopping... the file in progress will be removed and "
                 "the shot re-copied with overwrite on the next START.")

    # ---------- worker callbacks (run in the GUI thread) ----------
    def _set_log_line(self, block, text: str):
        """Replace the text of one log line in place (used for live copy progress)."""
        if block is None or not block.isValid():
            return
        cursor = QTextCursor(block)
        cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
        cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
        cursor.setCharFormat(QTextCharFormat())     # progress text is never coloured
        cursor.insertText(f"{self._progress_stamp}  {text}")

    @staticmethod
    def _format_eta(seconds: float | None) -> str:
        if seconds is None or seconds < 0:
            return "--:--"
        s = int(seconds)
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h:d}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"

    def _on_shot_started(self, index: int, total: int):
        shot = self.shots[index]
        now = time.time()
        self._shot_started_at = now
        self._shot_started_map[index] = now
        shot.state = "copying"
        shot.done = 0
        self._refresh_row(index)
        self._progress_stamp = time.strftime("%H:%M:%S")
        self._progress_prefix = f"Copying {shot.name}"
        self._progress_total = total
        if self._progress_block is None or not self._progress_block.isValid():
            self.log(f"{self._progress_prefix} (0/{total} file(s))")
            self._progress_block = self.log_view.document().lastBlock()
        else:
            self._set_log_line(self._progress_block, f"{self._progress_prefix} (0/{total} file(s))")

    def _on_snapshot(self, snap: copy_engine.TransferSnapshot):
        self.progress.setValue(snap.done_files)
        if snap.reconnecting:
            self.progress.setFormat(f"%v / %m files • RECONNECTING ({snap.reconnect_reason})")
        elif snap.rate_mb_s > 0.05:
            eta_str = self._format_eta(snap.eta_seconds)
            self.progress.setFormat(f"%v / %m files • {snap.rate_mb_s:.1f} MB/s • ETA {eta_str}")
        else:
            self.progress.setFormat("%v / %m files")

        for idx, done in snap.shot_done.items():
            if idx < len(self.shots) and self.shots[idx].done != done:
                self.shots[idx].done = done
                self._refresh_row(idx)

        if self._progress_block is not None and self._progress_block.isValid():
            self._set_log_line(
                self._progress_block,
                f"Progress: {snap.done_files}/{snap.total_files} file(s)"
                + (f" ({snap.failed_count} failed)" if snap.failed_count else ""),
            )

    def _on_shot_finished(self, index: int, result: str):
        shot = self.shots[index]
        if self.recorder is not None:
            started = self._shot_started_map.get(index, self._shot_started_at)
            self.recorder.shot_done(shot.name, result, time.time() - started)
        shot.state = result
        if result == "done":
            shot.force_overwrite = False
        elif result == "partial":
            shot.force_overwrite = True
        self._refresh_row(index)
        if (
            result == "done"
            and self.current_mode == MODE_PUBLISH
            and self.chk_kitsu_publish.isChecked()
            and self._kitsu_client.access_token
        ):
            self._queue_kitsu_publish_update(shot)

    def _queue_kitsu_publish_update(self, shot: Shot):
        project_id = self._kitsu_project_id or self._kitsu_config.get("project_id", "")
        if not project_id:
            self.log(f"Kitsu skip ({shot.name}): no Kitsu project selected.", C_ORANGE)
            return
        if not shot.scan or not shot.scan.units:
            return
        unit = shot.scan.units[0]
        paste_to = self._paste_to()
        if shot.scan.dest:
            dest_path = str(Path(shot.scan.dest) / unit.path.name) if Path(shot.scan.dest).name != unit.path.name else shot.scan.dest
        elif paste_to is not None:
            dailies = self._dailies_name() if self.chk_dailies.isChecked() else ""
            copy_from = self._copy_from() or unit.path.parent
            dest_path = str(destination_base(unit, MODE_PUBLISH, copy_from, paste_to, dailies))
        else:
            return

        targets: list[tuple[str, str]] = []
        if self.chk_kitsu_target0.isChecked():
            t0 = self.cmb_kitsu_task0.currentText().strip()
            s0 = self.cmb_kitsu_status0.currentText().strip()
            if t0 and s0:
                targets.append((t0, s0))
        if self.chk_kitsu_target1.isChecked():
            t1 = self.cmb_kitsu_task.currentText().strip()
            s1 = self.cmb_kitsu_status.currentText().strip()
            if t1 and s1:
                targets.append((t1, s1))
        if self.chk_kitsu_target2.isChecked():
            t2 = self.cmb_kitsu_task2.currentText().strip()
            s2 = self.cmb_kitsu_status2.currentText().strip()
            if t2 and s2:
                targets.append((t2, s2))
        targets = resolve_kitsu_targets_for_shot(shot.dept, targets, self._smart_dept_match)
        if not targets:
            self.log(f"Kitsu skip ({shot.name}): no target status row enabled.", C_ORANGE)
            return

        primary_task, primary_status = targets[0]
        extra_targets = targets[1:]

        worker = KitsuPublishWorker(
            client=self._kitsu_client,
            project_id=project_id,
            shot=shot,
            dest_path=dest_path,
            source_files=list(unit.copy_files),
            task_type_name=primary_task,
            status_name=primary_status,
            upload_mp4=self.chk_kitsu_mp4.isChecked(),
            burn_in_slate=self.chk_kitsu_burnin.isChecked(),
            extra_targets=extra_targets,
        )
        worker.progress.connect(lambda msg, col: self.log(msg, col or None))
        worker.done.connect(lambda _name, msg: self.log(msg))
        worker.failed.connect(lambda _name, msg: self.log(msg, C_ORANGE))
        worker.finished.connect(
            lambda w=worker: self._kitsu_pub_workers.remove(w)
            if w in self._kitsu_pub_workers else None
        )
        self._kitsu_pub_workers.append(worker)
        self.log(
            f"[Kitsu {shot.name}] Queued publish update "
            f"({primary_task} -> {primary_status}, mp4={'on' if self.chk_kitsu_mp4.isChecked() else 'off'})."
        )
        worker.start()

    def _populate_quick_fetch_choices(self, task_types: list, statuses: list, persons: list):
        if not hasattr(self, "cmb_qf_task"):
            return
        cur_task = str(self.cmb_qf_task.currentData() or "")
        tt_names = []
        for tt in (task_types or []):
            name = str(tt.get("name") if isinstance(tt, dict) else tt).strip()
            if name and name not in tt_names:
                tt_names.append(name)
        if tt_names:
            self.cmb_qf_task.blockSignals(True)
            self.cmb_qf_task.clear()
            self.cmb_qf_task.addItem("Any Task", "")
            for name in tt_names:
                self.cmb_qf_task.addItem(name, name)
            idx = self.cmb_qf_task.findData(cur_task)
            if idx >= 0:
                self.cmb_qf_task.setCurrentIndex(idx)
            elif cur_task:
                self.cmb_qf_task.addItem(cur_task, cur_task)
                self.cmb_qf_task.setCurrentIndex(self.cmb_qf_task.count() - 1)
            self.cmb_qf_task.blockSignals(False)

        st_names = []
        for st in (statuses or []):
            name = str(st.get("short_name") or st.get("name") if isinstance(st, dict) else st).strip()
            if isinstance(st, dict) and st.get("name"):
                name = str(st.get("name")).strip()
            if name and name not in st_names:
                st_names.append(name)
        if st_names:
            prev_st = self.btn_qf_status.selected_values()
            self.btn_qf_status.set_items([(s, s) for s in st_names])
            self.btn_qf_status.set_selected_values(prev_st)

        person_names = []
        for p in (persons or []):
            if not isinstance(p, dict):
                continue
            pname = str(p.get("full_name") or f"{p.get('first_name', '')} {p.get('last_name', '')}".strip()).strip()
            if pname and pname not in person_names:
                person_names.append(pname)
        if person_names:
            prev_as = self.btn_qf_assignee.selected_values()
            items = [("Assigned to Me", "__ME__"), ("Unassigned", "__NONE__")]
            items.extend((pn, pn) for pn in sorted(person_names, key=str.lower))
            self.btn_qf_assignee.set_items(items)
            self.btn_qf_assignee.set_selected_values(prev_as)

    def _set_quick_fetch_busy(self, busy: bool):
        if hasattr(self, "btn_qf_fetch"):
            self.btn_qf_fetch.setEnabled(not busy)
            self.btn_qf_add.setEnabled(not busy)
            self.btn_qf_refresh.setEnabled(not busy)

    def _ensure_kitsu_ready(self) -> str:
        if not self._kitsu_client.access_token:
            self._apply_kitsu_docker_sso()
            self._update_kitsu_badge()
        if not self._kitsu_client.access_token:
            QMessageBox.information(self, APP_NAME, "Connect to Kitsu first (click KITSU...).")
            return ""
        pid = self._kitsu_project_id or str(self._kitsu_config.get("project_id") or "")
        if not pid:
            QMessageBox.information(self, APP_NAME, "Select a Kitsu project first (click KITSU... or choose a Profile).")
            return ""
        return pid

    def _refresh_quick_fetch_meta(self):
        if not self._kitsu_client.access_token:
            self._apply_kitsu_docker_sso()
            self._update_kitsu_badge()
        pid = self._kitsu_project_id or str(self._kitsu_config.get("project_id") or "")
        if not (self._kitsu_client.access_token and pid):
            return
        if self._quick_fetch_worker is not None and self._quick_fetch_worker.isRunning():
            return
        self._set_quick_fetch_busy(True)
        w = KitsuQuickFetchWorker(self._kitsu_client, pid, meta_only=True)
        w.meta_ready.connect(self._on_quick_fetch_meta_done)
        w.failed.connect(self._on_quick_fetch_failed)
        self._quick_fetch_worker = w
        w.start()

    def _on_quick_fetch_meta_done(self, task_types: list, statuses: list, persons: list):
        self._set_quick_fetch_busy(False)
        self._populate_quick_fetch_choices(task_types, statuses, persons)
        tt_names = [str(tt.get("name") or "") for tt in task_types if isinstance(tt, dict) and tt.get("name")]
        st_names = [str(st.get("name") or "") for st in statuses if isinstance(st, dict) and st.get("name")]
        if tt_names or st_names:
            self._populate_kitsu_publish_targets(tt_names, st_names)

    def quick_fetch_shots(self, replace: bool = True):
        if self._busy():
            self.log("Wait for the current scan or copy to finish before fetching from Kitsu.")
            return
        pid = self._ensure_kitsu_ready()
        if not pid:
            return
        if self._quick_fetch_worker is not None and self._quick_fetch_worker.isRunning():
            return
        self._set_quick_fetch_busy(True)
        self.log("Quick-fetching shots from Kitsu...")
        w = KitsuQuickFetchWorker(self._kitsu_client, pid, meta_only=False, replace=replace)
        w.shots_ready.connect(self._on_quick_fetch_done)
        w.failed.connect(self._on_quick_fetch_failed)
        self._quick_fetch_worker = w
        w.start()

    def _on_quick_fetch_done(self, records: list, task_types: list, statuses: list, persons: list, replace: bool):
        self._set_quick_fetch_busy(False)
        self._populate_quick_fetch_choices(task_types, statuses, persons)
        task_col = str(self.cmb_qf_task.currentData() or "")
        sel_statuses = set(self.btn_qf_status.selected_values())
        sel_assignees = set(self.btn_qf_assignee.selected_values())
        user = self._kitsu_client.user or {}
        me_id = str(user.get("id") or "")
        me_name = str(user.get("full_name") or "")

        filtered = filter_kitsu_quick_records(
            records,
            task_col=task_col,
            statuses=sel_statuses,
            assignees=sel_assignees,
            me_id=me_id,
            me_name=me_name,
        )
        if not filtered:
            self.log("Quick Fetch: 0 shots matched the selected filters (list unchanged).", C_ORANGE)
            return
        new_shots = shots_from_kitsu(filtered)
        pref = task_col or "Compositing"
        by_id = {str(r.get("id") or ""): r for r in filtered if r.get("id")}
        for s in new_shots:
            rec = by_id.get(s.kitsu_id)
            if rec:
                s.kitsu_summary = format_kitsu_task_summary(rec.get("tasks") or {}, preferred_task=pref)
        prj_name = str(self._kitsu_config.get("project_name") or "Kitsu")
        self._apply_loaded_shots(
            new_shots,
            replace=replace,
            source_desc=f"Quick Fetch ({prj_name}: {len(filtered)} matched)",
        )

    def _on_quick_fetch_failed(self, err: str):
        self._set_quick_fetch_busy(False)
        self.log(f"Quick Fetch failed: {err}", C_ORANGE)

    def sync_kitsu_shots(self):
        if not self._kitsu_client.access_token:
            QMessageBox.information(self, APP_NAME, "Connect to Kitsu first (click KITSU...).")
            return
        project_id = self._kitsu_project_id or str(self._kitsu_config.get("project_id") or "")
        if not project_id:
            QMessageBox.information(self, APP_NAME, "Select a Kitsu project first.")
            return
        if not self.shots:
            QMessageBox.information(self, APP_NAME, "Add shots to SHOTS LIST first.")
            return
        if self._sync_worker is not None and self._sync_worker.isRunning():
            return
        self.btn_sync_kitsu.setEnabled(False)
        self.log("Syncing shots with Kitsu...")
        worker = KitsuSyncWorker(self._kitsu_client, project_id, [s.name for s in self.shots])
        worker.finished_sync.connect(self._on_kitsu_sync_done)
        worker.failed.connect(self._on_kitsu_sync_failed)
        self._sync_worker = worker
        worker.start()

    def _on_kitsu_sync_done(self, kshots: list, task_types: list, statuses: list, summaries: dict):
        self.btn_sync_kitsu.setEnabled(True)
        if task_types or statuses:
            self._populate_kitsu_publish_targets(task_types, statuses)
        by_name = {
            str(ks.get("name") or "").strip().lower(): ks
            for ks in kshots
            if isinstance(ks, dict) and ks.get("name")
        }
        matched = 0
        for s in self.shots:
            ks = by_name.get(s.name.strip().lower())
            if not ks:
                continue
            matched += 1
            if not s.kitsu_id and ks.get("id"):
                s.kitsu_id = str(ks["id"])
            if s.frames is None and ks.get("nb_frames") is not None:
                try:
                    s.frames = int(ks["nb_frames"])
                except (TypeError, ValueError):
                    pass
            if not s.seq and ks.get("sequence_name"):
                s.seq = str(ks["sequence_name"])
            if s.kitsu_id and s.kitsu_id in summaries:
                s.kitsu_summary = summaries[s.kitsu_id]
        self.refresh_tree()
        self.save_session()
        self.log(f"Kitsu sync complete: matched {matched}/{len(self.shots)} shot(s).", C_BLUE)

    def _on_kitsu_sync_failed(self, err: str):
        self.btn_sync_kitsu.setEnabled(True)
        self.log(f"Kitsu sync failed: {err}", C_ORANGE)

    def open_kitsu_notes_dialog(self, index: int):
        if not (0 <= index < len(self.shots)):
            return
        shot = self.shots[index]
        project_id = self._kitsu_project_id or str(self._kitsu_config.get("project_id") or "")
        if not (self._kitsu_client.access_token and project_id and shot.kitsu_id):
            QMessageBox.information(self, APP_NAME, "Connect to Kitsu and Sync Kitsu ID for this shot first.")
            return
        task_types = [self.cmb_kitsu_task0.itemText(i) for i in range(self.cmb_kitsu_task0.count())]
        statuses = [self.cmb_kitsu_status.itemText(i) for i in range(self.cmb_kitsu_status.count())]
        default_task = "Prepare" if shot.dept == "prep" else self.cmb_kitsu_task.currentText().strip() or "Compositing"
        dlg = studio_dialogs.KitsuNotesDialog(
            shot_name=shot.name,
            project_id=project_id,
            shot_id=shot.kitsu_id,
            kitsu_client=self._kitsu_client,
            task_types=task_types,
            statuses=statuses,
            default_task=default_task,
            parent=self,
        )
        dlg.exec()
        if dlg.updated_summary:
            shot.kitsu_summary = dlg.updated_summary
            self._refresh_row(index)
            self.save_session()

    def use_this_duplicate_path(self, index: int):
        self.shots, removed = keep_only_selected_duplicate(self.shots, index)
        self.refresh_tree()
        self.save_session()
        self.log(f"Kept selected duplicate path and removed {removed} sibling row(s).", C_BLUE)

    def check_dest_files(self, indices: list[int]):
        rows = []
        for idx in indices:
            if not (0 <= idx < len(self.shots)):
                continue
            shot = self.shots[idx]
            src_path, dst_path = self._shot_source_and_dest(shot)
            src_files = []
            if shot.scan and shot.scan.units:
                for u in shot.scan.units:
                    src_files.extend(u.copy_files)
            elif src_path and src_path.is_dir():
                src_files = [f for f in direct_files(src_path, (), True)]
            dst_files = []
            if dst_path and dst_path.is_dir():
                dst_files = [f for f in dst_path.rglob("*") if f.is_file()]
            src_bytes = sum(f.stat().st_size for f in src_files if f.exists())
            dst_bytes = sum(f.stat().st_size for f in dst_files if f.exists())
            ok = bool(src_files) and len(dst_files) >= len(src_files) and dst_bytes >= src_bytes
            size_note = f"{format_bytes(src_bytes)} / {format_bytes(dst_bytes)}"
            qc_res = qc_inspector.inspect_sequence_qc(dst_files[:50]) if dst_files else {"summary": "Missing at dest"}
            rows.append(
                {
                    "shot": shot.name,
                    "src_count": len(src_files),
                    "dst_count": len(dst_files),
                    "size_note": size_note,
                    "qc": qc_res.get("summary", "OK"),
                    "dest": str(dst_path) if dst_path else "(PASTE TO not set)",
                    "ok": ok,
                }
            )
        studio_dialogs.DestCheckDialog(rows, parent=self).exec()

    def _on_worker_finished(self):
        stopped = self.worker.stop_event.is_set() if self.worker else False
        self._failed_jobs = list(self.worker.failed_jobs) if self.worker else []
        self._finish_recording("stopped" if stopped else "finished")
        self._running = False
        self.progress.setFormat("%v / %m files")
        if not stopped:
            self._sfx.play("done")
        if stopped:
            self.log("Stopped by user.")
        elif self._failed_jobs:
            self.log(f"Finished with {len(self._failed_jobs)} failed file(s). Click RETRY FAILED to retry.", C_ORANGE)
        else:
            self.log("All shots finished.")
        self.refresh_tree()
        self._update_controls()

    # ---------- session save / restore ----------
    def _collect_session(self) -> dict:
        self._save_current_project_preset()
        selected_types = [k for k, cb in self.scan_checks.items() if cb.isChecked()]
        return {
            "format": 1,
            "app_version": APP_VERSION,
            "copy_from": self.copy_edit.text(),
            "path_history": self.path_history,
            "paste_to": self.paste_edit.text(),
            "current_mode": self.current_mode,
            "consistent_path": self.chk_consistent_path.isChecked(),
            "scan_types": selected_types,
            "local_types": selected_types,
            "publish_types": selected_types,
            "dailies": self.chk_dailies.isChecked(),
            "kitsu_publish": self.chk_kitsu_publish.isChecked(),
            "kitsu_upload_mp4": self.chk_kitsu_mp4.isChecked(),
            "kitsu_burnin_slate": self.chk_kitsu_burnin.isChecked(),
            "deep_qc": self.chk_deep_qc.isChecked(),
            "openrv_exe": self._openrv_exe,
            "rv_fps": self._rv_fps,
            "double_click_action": self._double_click_action,
            "bandwidth_mb_s": self._bandwidth_mb_s,
            "strict_fsync": self._strict_fsync,
            "watch_folder": self._watch_folder,
            "auto_publish_ipc": self._auto_publish_ipc,
            "auto_scan_on_add": self._auto_scan_on_add,
            "quick_start": self._quick_start,
            "smart_dept_match": self._smart_dept_match,
            "mirror_enabled": self._mirror_enabled,
            "mirror_to": self._mirror_to,
            "kitsu_target0_enabled": self.chk_kitsu_target0.isChecked(),
            "kitsu_task_type0": self.cmb_kitsu_task0.currentText().strip(),
            "kitsu_status0": self.cmb_kitsu_status0.currentText().strip(),
            "kitsu_target1_enabled": self.chk_kitsu_target1.isChecked(),
            "kitsu_task_type": self.cmb_kitsu_task.currentText().strip(),
            "kitsu_status": self.cmb_kitsu_status.currentText().strip(),
            "kitsu_target2_enabled": self.chk_kitsu_target2.isChecked(),
            "kitsu_task_type2": self.cmb_kitsu_task2.currentText().strip(),
            "kitsu_status2": self.cmb_kitsu_status2.currentText().strip(),
            "sound_mode": self._sfx.mode,
            "sound_volume": self._sound_volume,
            "h_splitter": self.h_splitter.sizes(),
            "v_splitter": self.v_splitter.sizes(),
            "overwrite": self.chk_overwrite.isChecked(),
            "skip_system": self._skip_system,
            "auto_threads": self.chk_auto_threads.isChecked(),
            "threads": self.spin_threads.value(),
            "verify": self.chk_verify.isChecked(),
            "hash_kind": self.cmb_hash.currentText(),
            "geometry": bytes(self.saveGeometry().toBase64()).decode("ascii"),
            "kitsu": self._kitsu_config,
            "kitsu_project_id": self._kitsu_project_id,
            "project_presets": self._project_presets,
            "profiles": self._profile_mgr.export_state(),
            "quick_fetch_task": str(self.cmb_qf_task.currentData() or "") if hasattr(self, "cmb_qf_task") else "",
            "quick_fetch_statuses": self.btn_qf_status.selected_values() if hasattr(self, "btn_qf_status") else [],
            "quick_fetch_assignees": self.btn_qf_assignee.selected_values() if hasattr(self, "btn_qf_assignee") else [],
            "gemini_api_key": self._gemini_api_key,
            "shots": [
                {"name": s.name, "frames": s.frames, "seq": s.seq, "state": s.state,
                 "done": s.done, "force_overwrite": s.force_overwrite,
                 "force_copy": s.force_copy, "kitsu_id": s.kitsu_id, "dept": s.dept,
                 "kitsu_summary": s.kitsu_summary}
                for s in self.shots
            ],
            "log": self.log_view.toPlainText(),
        }

    def save_session(self):
        try:
            path = session_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(self._collect_session(), ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, path)           # atomic: a crash never leaves a half-written file
        except (OSError, ValueError) as exc:
            self.log(f"Could not save session: {exc}")

    def _apply_kitsu_docker_sso(self) -> bool:
        sso = kitsu_client.probe_kitsu_docker_session()
        if not sso:
            return False
        try:
            self._kitsu_client.set_host(sso["gateway_api_url"], verify_ssl=True)
            self._kitsu_client.set_token(
                {
                    "access_token": sso.get("access_token", ""),
                    "refresh_token": sso.get("refresh_token", ""),
                }
            )
            self._kitsu_client.user = sso.get("user") if isinstance(sso.get("user"), dict) else None
            if sso.get("url"):
                self._kitsu_config["url"] = str(sso["url"])
            if sso.get("active_project_id"):
                self._kitsu_project_id = str(sso["active_project_id"])
            return True
        except Exception:
            return False

    def restore_session(self) -> bool:
        path = session_file()
        if not path.exists():
            return False
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.log(f"Could not read the saved session, starting fresh: {exc}")
            return False

        self.path_history = [str(p) for p in data.get("path_history", []) if p][:PATH_HISTORY_MAX]
        self.copy_edit.setText(data.get("copy_from", ""))
        self.paste_edit.setText(data.get("paste_to", ""))
        saved_types = data.get("scan_types")
        if saved_types is None:
            saved_types = data.get("local_types") or data.get("publish_types") or ["EXR"]
        for key, cb in self.scan_checks.items():
            cb.setChecked(key in saved_types)
        self.chk_dailies.setChecked(bool(data.get("dailies", False)))
        self.chk_kitsu_publish.setChecked(bool(data.get("kitsu_publish", True)))
        self.chk_kitsu_mp4.setChecked(bool(data.get("kitsu_upload_mp4", True)))
        self.chk_kitsu_burnin.setChecked(bool(data.get("kitsu_burnin_slate", False)))
        self.chk_deep_qc.setChecked(bool(data.get("deep_qc", False)))
        self._openrv_exe = str(data.get("openrv_exe") or "")
        self._rv_fps = float(data.get("rv_fps") or 24.0)
        self._double_click_action = str(data.get("double_click_action") or "openrv")
        self._bandwidth_mb_s = float(data.get("bandwidth_mb_s") or 0.0)
        self._strict_fsync = bool(data.get("strict_fsync", False))
        self._auto_publish_ipc = bool(data.get("auto_publish_ipc", False))
        self._auto_scan_on_add = bool(data.get("auto_scan_on_add", False))
        self._quick_start = bool(data.get("quick_start", False))
        self._smart_dept_match = bool(data.get("smart_dept_match", True))
        self._mirror_enabled = bool(data.get("mirror_enabled", False))
        self._mirror_to = str(data.get("mirror_to") or "")
        self._watch_folder = bool(data.get("watch_folder", False))
        if self._watch_folder:
            self._on_watch_toggled(True)
        self.chk_kitsu_target0.setChecked(bool(data.get("kitsu_target0_enabled", False)))
        if data.get("kitsu_task_type0"):
            self.cmb_kitsu_task0.setEditText(str(data["kitsu_task_type0"]))
        if data.get("kitsu_status0"):
            self.cmb_kitsu_status0.setEditText(str(data["kitsu_status0"]))
        self.chk_kitsu_target1.setChecked(bool(data.get("kitsu_target1_enabled", True)))
        if data.get("kitsu_task_type"):
            self.cmb_kitsu_task.setEditText(str(data["kitsu_task_type"]))
        if data.get("kitsu_status"):
            self.cmb_kitsu_status.setEditText(str(data["kitsu_status"]))
        self.chk_kitsu_target2.setChecked(bool(data.get("kitsu_target2_enabled", True)))
        if data.get("kitsu_task_type2"):
            self.cmb_kitsu_task2.setEditText(str(data["kitsu_task_type2"]))
        if data.get("kitsu_status2"):
            self.cmb_kitsu_status2.setEditText(str(data["kitsu_status2"]))
        presets = data.get("project_presets")
        if isinstance(presets, dict):
            self._project_presets = presets
        prof_state = data.get("profiles")
        if isinstance(prof_state, dict):
            self._profile_mgr = profile_manager.ProfileManager(
                profiles=prof_state.get("profiles"),
                active_id=str(prof_state.get("active_id") or ""),
            )
        if self._project_presets:
            self._profile_mgr.migrate_project_presets(self._project_presets)
        self._refresh_profile_combo()
        self._gemini_api_key = str(data.get("gemini_api_key") or "")
        consistent = data.get("consistent_path")
        if consistent is None:
            consistent = (data.get("current_mode", MODE_LOCAL) == MODE_LOCAL)
        self.chk_consistent_path.setChecked(bool(consistent))
        sound_mode = data.get("sound_mode")
        if sound_mode is None:
            sound_mode = "8bit" if data.get("sound", True) else "off"
        self._sound_mode = str(sound_mode)
        self._sound_volume = max(0, min(100, int(data.get("sound_volume", 70))))
        self._sync_sound_mode()
        if isinstance(data.get("h_splitter"), list) and len(data["h_splitter"]) == 2:
            self.h_splitter.setSizes([int(x) for x in data["h_splitter"]])
        if isinstance(data.get("v_splitter"), list) and len(data["v_splitter"]) == 2:
            self.v_splitter.setSizes([int(x) for x in data["v_splitter"]])
        self._skip_system = bool(data.get("skip_system", True))
        self._update_status_badges()
        self.chk_auto_threads.setChecked(bool(data.get("auto_threads", True)))
        self.spin_threads.setValue(int(data.get("threads", MAX_WORKERS)))
        self.chk_verify.setChecked(bool(data.get("verify", False)))
        saved_hash = str(data.get("hash_kind", "CRC32"))
        idx_hash = self.cmb_hash.findText(saved_hash)
        if idx_hash >= 0:
            self.cmb_hash.setCurrentIndex(idx_hash)
        if data.get("overwrite"):
            self.chk_overwrite.setChecked(True)
        else:
            self.chk_skip.setChecked(True)
        self.current_mode = data.get("current_mode", MODE_LOCAL)
        geometry = data.get("geometry")
        if geometry:
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("ascii")))

        shots = []
        for item in data.get("shots", []):
            frames = item.get("frames")
            shot = Shot(name=str(item["name"]),
                        frames=None if frames is None else int(frames),
                        seq=str(item.get("seq", "")),
                        kitsu_id=str(item.get("kitsu_id", "")),
                        dept=str(item.get("dept", "")),
                        kitsu_summary=str(item.get("kitsu_summary", "")))
            state = item.get("state", "new")
            if state == "copying":          # app was closed mid-copy: resume with overwrite
                state = "partial"
            if state in ("done", "partial", "error"):
                shot.state = state
                shot.done = int(item.get("done", 0))
            shot.force_overwrite = bool(item.get("force_overwrite", False)) or state == "partial"
            shot.force_copy = bool(item.get("force_copy", False))
            shots.append(shot)
        self.shots = shots

        log_text = data.get("log", "")
        if log_text:
            self.log_view.setPlainText(log_text)
        kitsu_cfg = data.get("kitsu")
        if isinstance(kitsu_cfg, dict):
            self._kitsu_config = kitsu_cfg
        if not self._apply_kitsu_docker_sso():
            if isinstance(kitsu_cfg, dict) and kitsu_cfg.get("url") and kitsu_cfg.get("session_tokens"):
                try:
                    self._kitsu_client.set_host(
                        kitsu_cfg["url"],
                        verify_ssl=bool(kitsu_cfg.get("verify_ssl", True)),
                    )
                    self._kitsu_client.set_token(kitsu_cfg["session_tokens"])
                except Exception:
                    pass
        if not self._kitsu_project_id:
            self._kitsu_project_id = str(data.get("kitsu_project_id") or self._kitsu_config.get("project_id") or "")
        elif self._profile_mgr.find_by_project_id(self._kitsu_project_id):
            self._auto_switch_profile_for_project(self._kitsu_project_id, "")
        if hasattr(self, "cmb_qf_task"):
            qf_task = str(data.get("quick_fetch_task") or "")
            if qf_task:
                idx_qt = self.cmb_qf_task.findData(qf_task)
                if idx_qt >= 0:
                    self.cmb_qf_task.setCurrentIndex(idx_qt)
                else:
                    self.cmb_qf_task.addItem(qf_task, qf_task)
                    self.cmb_qf_task.setCurrentIndex(self.cmb_qf_task.count() - 1)
            self.btn_qf_status.set_selected_values(data.get("quick_fetch_statuses") or [])
            self.btn_qf_assignee.set_selected_values(data.get("quick_fetch_assignees") or [])
        self._update_kitsu_badge()
        self.refresh_tree()
        self._update_previews()
        return True

    def _start_ipc_server(self):
        try:
            from PySide6.QtNetwork import QHostAddress, QTcpServer
            srv = QTcpServer(self)
            if srv.listen(QHostAddress.SpecialAddress.LocalHost, 0):
                srv.newConnection.connect(self._on_ipc_connection)
                self._ipc_server = srv
                self._ipc_port_file.write_text(
                    json.dumps({"pid": os.getpid(), "port": srv.serverPort()}),
                    encoding="utf-8",
                )
        except Exception:
            self._ipc_server = None

    def _on_ipc_connection(self):
        if self._ipc_server is None:
            return
        while self._ipc_server.hasPendingConnections():
            sock = self._ipc_server.nextPendingConnection()
            sock._buf = bytearray()
            sock.readyRead.connect(lambda s=sock: self._on_ipc_data(s))

    def _on_ipc_data(self, sock):
        sock._buf.extend(bytes(sock.readAll()))
        if b"\n" not in sock._buf:
            return
        try:
            msg = json.loads(bytes(sock._buf).decode("utf-8", errors="replace"))
            shots = msg.get("shots") or []
            if msg.get("action") == "add_shots" and shots:
                QTimer.singleShot(0, lambda items=shots: self.add_external_shots(items))
            sock.write(b"OK\n")
        except Exception as exc:
            sock.write(("ERROR %s\n" % exc).encode("utf-8"))
        sock.flush()
        sock.disconnectFromHost()

    def add_external_shots(self, records: list):
        """Append or refresh shots sent externally (e.g. from JKrender+ Publish)."""
        if self._busy():
            self.log("Cannot import external shots while scanning or copying.", C_ORANGE)
            return
        existing_by_name = {s.name: i for i, s in enumerate(self.shots)}
        to_refresh: list[int] = []
        new_shots: list[Shot] = []

        for rec in records:
            out_path = str(rec.get("output_path") or "").strip()
            parsed_name = ""
            parsed_dir = ""
            if out_path:
                nuke_recs = shot_import.parse_nuke_write_shots(f'Write {{\n file "{out_path}"\n}}')
                if nuke_recs:
                    parsed_name = nuke_recs[0].get("name", "")
                    parsed_dir = nuke_recs[0].get("shot_dir", "")

            name = str(rec.get("name") or parsed_name or "").strip()
            if not name:
                continue
            shot_dir_str = str(rec.get("shot_dir") or parsed_dir or "").strip()
            copy_from_str = str(rec.get("copy_from") or "").strip()
            if not copy_from_str and shot_dir_str:
                copy_from_str = str(Path(shot_dir_str).parent)
            if copy_from_str and not self.copy_edit.text().strip() and os.path.isdir(copy_from_str):
                self.copy_edit.setText(copy_from_str)

            frames = rec.get("frames")
            if frames is not None:
                try:
                    frames = int(frames)
                except (TypeError, ValueError):
                    frames = None

            idx = existing_by_name.get(name)
            if idx is not None:
                to_refresh.append(idx)
            else:
                new_shots.append(Shot(name=name, frames=frames, seq=str(rec.get("seq") or "")))
                existing_by_name[name] = len(self.shots) + len(new_shots) - 1

        if to_refresh:
            self.refresh_shots_status(to_refresh)
        if new_shots:
            self._apply_loaded_shots(new_shots, replace=False, source_desc="JKrender+")

        if self.isMinimized():
            self.showNormal()
        self.raise_()
        self.activateWindow()
        if self._auto_publish_ipc and self._copy_from() and self._paste_to():
            self._auto_publish_pending = True
            self.start_scan(self._effective_mode())

    def closeEvent(self, event):
        for tmr in (self._io_timer, self._autosave, self._preview_timer, self._watch_timer):
            if tmr is not None and tmr.isActive():
                tmr.stop()
        if self._running and self.worker is not None:
            self.worker.stop_event.set()
            self.worker.pause_event.clear()
            self.worker.wait(10000)
        for extra_w in (self.scan_worker, self._preview_worker):
            if extra_w is not None and extra_w.isRunning():
                extra_w.requestInterruption()
                extra_w.quit()
                extra_w.wait(2000)
        for pw in list(self._kitsu_pub_workers):
            if pw.isRunning():
                pw.wait(3000)
        self._finish_recording("closed")
        self.save_session()
        if getattr(self, "_ipc_server", None) is not None:
            try:
                self._ipc_server.close()
            except Exception:
                pass
        try:
            if getattr(self, "_ipc_port_file", None) and self._ipc_port_file.is_file():
                self._ipc_port_file.unlink()
        except OSError:
            pass
        event.accept()

    # ---------- path previews ----------
    def _set_preview(self, label: QLabel, text: str, warning: str = ""):
        if warning:
            label.setText(warning)
            label.setStyleSheet("font-size: 11px; color: #ff4d4d;")
        else:
            label.setText(text)
            label.setStyleSheet("font-size: 11px;")

    def _schedule_preview_search(self):
        self._preview_timer.start(400)      # debounce while the user is typing

    def _preview_shot_index(self) -> int | None:
        selected = self.tree.selectedItems()
        item = selected[0] if selected else self.tree.currentItem()
        if item is not None:
            top = item.parent() or item
            idx = top.data(COL_NAME, ROLE_INDEX)
            if idx is not None and 0 <= idx < len(self.shots):
                return idx
        return None

    def _run_preview_search(self):
        copy_from = self._copy_from()
        if self._busy() or copy_from is None or not copy_from.is_dir() or not self.shots:
            return
        sel_idx = self._preview_shot_index()
        target_shot = self.shots[sel_idx] if sel_idx is not None else self.shots[0]
        key = (str(copy_from), target_shot.name)
        if key in self._preview_cache:
            return
        if self._preview_worker is not None and self._preview_worker.isRunning():
            return                          # the finished worker will trigger the next search
        self._preview_worker = PreviewWorker(copy_from, target_shot.name,
                                             [s.name for s in self.shots])
        self._preview_worker.found.connect(self._on_preview_found)
        self._preview_worker.start()

    def _on_preview_found(self, copy_from_text: str, name: str, path_text: str):
        self._preview_cache[(copy_from_text, name)] = Path(path_text) if path_text else None
        self._update_previews()

    def _update_previews(self, *_):
        copy_from = self._copy_from()
        paste_to = self._paste_to()
        mode = self.current_mode
        dailies = self._dailies_name() if (mode == MODE_PUBLISH and self.chk_dailies.isChecked()) else ""
        sel_idx = self._preview_shot_index()
        if sel_idx is not None:
            target_shot = self.shots[sel_idx]
            sample = target_shot if (target_shot.scan and target_shot.scan.units) else None
            name = target_shot.name
        else:
            sample = next((s for s in self.shots if s.scan and s.scan.units), None)
            name = sample.name if sample else (self.shots[0].name if self.shots else "")

        # Full path of the selected/sample shot folder in the source
        found = None
        src_warn = ""
        selected = self.tree.selectedItems()
        if selected and selected[0].parent() is not None:
            found = self._item_path(selected[0])
        if found is None and sample:
            found = sample.scan.units[0].path
        elif found is None and copy_from and name and copy_from.is_dir():
            key = (str(copy_from), name)
            if key in self._preview_cache:
                found = self._preview_cache[key]
                if found is None:
                    src_warn = f"Folder for {name} not found in COPY FROM"
            else:
                self._schedule_preview_search()

        if copy_from is None:
            src = ""
        elif found is not None:
            src = str(found)
        else:
            src = str(copy_from)
        if copy_from and not copy_from.is_dir():
            src_warn = "Source folder not found"
        self._set_preview(self.copy_preview, src, src_warn)

        # Full destination path of the same shot
        dst, dst_warn = "", ""
        if paste_to is None:
            dst = ""
        elif found is not None and mode == MODE_PUBLISH:
            dst = os.path.join(str(paste_to), dailies, found.name) if dailies \
                else os.path.join(str(paste_to), found.name)
        elif found is not None and copy_from:
            try:
                dst = os.path.join(str(paste_to), str(found.relative_to(copy_from)))
            except ValueError:
                dst = os.path.join(str(paste_to), found.name)
        else:
            tail = name or "<SHOT>"
            dst = os.path.join(str(paste_to), dailies, tail) if dailies \
                else os.path.join(str(paste_to), tail)
        if copy_from and paste_to and self._is_inside(paste_to, copy_from):
            dst_warn = "Destination is inside the source folder"
        self._set_preview(self.paste_preview, dst, dst_warn)

        # S4: Live Disk Free-Space Gauge
        if paste_to is not None:
            anchor = paste_to
            while not anchor.exists() and anchor.parent != anchor:
                anchor = anchor.parent
            if anchor.exists():
                try:
                    usage = shutil.disk_usage(anchor)
                    free_gb = usage.free / (1024 ** 3)
                    pct = (usage.free / usage.total * 100.0) if usage.total else 100.0
                    self.disk_space_lbl.setText(f"Free: {format_bytes(usage.free)}")
                    if free_gb < 10 or pct < 5:
                        self.disk_space_lbl.setStyleSheet("font-size: 11px; font-weight: bold; color: #ff4d4d;")
                    elif free_gb < 50 or pct < 15:
                        self.disk_space_lbl.setStyleSheet("font-size: 11px; font-weight: bold; color: #ff9f43;")
                    else:
                        self.disk_space_lbl.setStyleSheet("font-size: 11px; color: #5cd67d;")
                except OSError:
                    self.disk_space_lbl.setText("")
            else:
                self.disk_space_lbl.setText("")
        else:
            self.disk_space_lbl.setText("")

def _load_shared_theme_tokens() -> dict:
    defaults = {
        "bg_canvas": "#18191D",
        "bg_panel": "#202227",
        "bg_card": "#23262D",
        "bg_input": "#111216",
        "bg_input_focus": "#0C0D11",
        "bg_button": "#262930",
        "bg_button_hover": "#2F333D",
        "border": "#2E3138",
        "border_strong": "#3B404C",
        "accent_primary": "#F3C669",
        "accent_fg": "#18191D",
        "accent_selection": "#0A84FF",
        "accent_secondary": "#49C5B6",
        "text_primary": "#F0F1F4",
        "text_secondary": "#9BA1AE",
        "text_muted": "#6A707E",
    }
    try:
        fp = Path.home() / ".kitsu_docker" / "shared_theme.json"
        if fp.is_file():
            raw = json.loads(fp.read_text(encoding="utf-8"))
            tk = raw.get("tokens") if isinstance(raw, dict) else None
            if isinstance(tk, dict):
                for k, v in tk.items():
                    if k in defaults and isinstance(v, str) and v.startswith("#") and len(v) == 7:
                        defaults[k] = v
    except Exception:
        pass
    return defaults


def _apply_theme_tokens(app: QApplication) -> None:
    t = _load_shared_theme_tokens()
    app.setStyle("Fusion")
    p = QPalette()
    text = QColor(t["text_primary"])
    p.setColor(QPalette.ColorRole.Window, QColor(t["bg_canvas"]))
    p.setColor(QPalette.ColorRole.WindowText, text)
    p.setColor(QPalette.ColorRole.Base, QColor(t["bg_input"]))
    p.setColor(QPalette.ColorRole.AlternateBase, QColor(t["bg_panel"]))
    p.setColor(QPalette.ColorRole.Text, text)
    p.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["text_muted"]))
    p.setColor(QPalette.ColorRole.Button, QColor(t["bg_button"]))
    p.setColor(QPalette.ColorRole.ButtonText, text)
    p.setColor(QPalette.ColorRole.ToolTipBase, QColor(t["bg_panel"]))
    p.setColor(QPalette.ColorRole.ToolTipText, text)
    p.setColor(QPalette.ColorRole.Highlight, QColor(t["accent_selection"]))
    p.setColor(QPalette.ColorRole.HighlightedText, QColor("#FFFFFF"))
    app.setPalette(p)
    check_icon = (Path(__file__).resolve().parent / "assets" / "checkbox_check.png").as_posix()
    app.setStyleSheet(f"""
        QMainWindow, QDialog {{
            background-color: {t["bg_canvas"]};
            color: {t["text_primary"]};
            font-family: "Segoe UI", "Inter", Arial, sans-serif;
        }}
        QWidget {{
            color: {t["text_primary"]};
            font-family: "Segoe UI", "Inter", Arial, sans-serif;
        }}
        QLabel, QCheckBox, QRadioButton {{
            background-color: transparent;
            color: {t["text_primary"]};
        }}
        QCheckBox {{
            spacing: 7px;
        }}
        QCheckBox::indicator {{
            width: 11px;
            height: 11px;
            background-color: {t["bg_input"]};
            border: 1px solid {t["border_strong"]};
            border-top-color: #0B0C10;
            border-radius: 3px;
        }}
        QCheckBox::indicator:hover {{
            border-color: {t["accent_primary"]};
            background-color: {t["bg_input_focus"]};
        }}
        QCheckBox::indicator:checked {{
            background-color: {t["accent_primary"]};
            border: 1px solid {t["accent_primary"]};
            image: url({check_icon});
        }}
        QCheckBox::indicator:disabled {{
            background-color: {t["bg_panel"]};
            border-color: {t["border"]};
        }}
        QGroupBox {{
            background-color: {t["bg_panel"]};
            border: 1px solid {t["border"]};
            border-radius: 10px;
            margin-top: 10px;
            padding: 12px 8px 8px 8px;
            font-weight: 600;
            color: {t["text_secondary"]};
        }}
        QGroupBox::title {{
            subcontrol-origin: margin;
            left: 12px;
            padding: 0 6px;
            background-color: transparent;
            color: {t["text_secondary"]};
        }}
        QLineEdit, QPlainTextEdit, QTextEdit, QComboBox, QSpinBox {{
            background-color: {t["bg_input"]};
            border: 1px solid {t["border"]};
            border-top-color: #0B0C10;
            border-radius: 6px;
            padding: 4px 8px;
            color: {t["text_primary"]};
        }}
        QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {{
            background-color: {t["bg_input_focus"]};
            border: 1px solid {t["accent_primary"]};
        }}
        QPushButton {{
            background-color: {t["bg_button"]};
            border: 1px solid {t["border"]};
            border-radius: 6px;
            padding: 5px 11px;
            color: {t["text_primary"]};
        }}
        QPushButton:hover {{
            background-color: {t["bg_button_hover"]};
            border-color: {t["border_strong"]};
        }}
        QPushButton:checked {{
            background-color: {t["accent_primary"]};
            border-color: {t["accent_primary"]};
            color: {t["accent_fg"]};
            font-weight: 700;
        }}
        QTreeWidget, QTableWidget, QListWidget {{
            background-color: {t["bg_canvas"]};
            alternate-background-color: {t["bg_panel"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            gridline-color: {t["border"]};
        }}
        QTreeWidget::item, QTableWidget::item {{
            border-bottom: 1px solid {t["border"]};
        }}
        QTreeWidget::item:selected, QTableWidget::item:selected {{
            background-color: {t["accent_selection"]};
            color: #FFFFFF;
        }}
        QHeaderView::section {{
            background-color: {t["bg_panel"]};
            color: {t["text_secondary"]};
            border: none;
            border-right: 1px solid {t["border"]};
            border-bottom: 1px solid {t["border"]};
            padding: 5px 8px;
            font-weight: 600;
        }}
        QTabWidget::pane {{
            border: 1px solid {t["border"]};
            border-radius: 8px;
            background-color: {t["bg_panel"]};
        }}
        QTabBar::tab {{
            background-color: {t["bg_button"]};
            color: {t["text_secondary"]};
            border: 1px solid {t["border"]};
            border-radius: 8px;
            padding: 5px 12px;
            margin-right: 4px;
        }}
        QTabBar::tab:selected {{
            background-color: {t["accent_primary"]};
            color: {t["accent_fg"]};
            border-color: {t["accent_primary"]};
            font-weight: 700;
        }}
        QScrollBar:vertical {{ background: {t["bg_canvas"]}; width: 6px; margin: 0; }}
        QScrollBar::handle:vertical {{ background: {t["border_strong"]}; min-height: 24px; border-radius: 3px; }}
        QScrollBar::handle:vertical:hover {{ background: {t["text_muted"]}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar:horizontal {{ background: {t["bg_canvas"]}; height: 6px; margin: 0; }}
        QScrollBar::handle:horizontal {{ background: {t["border_strong"]}; min-width: 24px; border-radius: 3px; }}
        QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {{ width: 0; }}
    """)


def apply_dark_theme(app: QApplication):
    _apply_theme_tokens(app)
    if not hasattr(app, "_kitsu_theme_watcher"):
        try:
            from PySide6.QtCore import QFileSystemWatcher
            theme_dir = Path.home() / ".kitsu_docker"
            theme_file = theme_dir / "shared_theme.json"
            watcher = QFileSystemWatcher(app)
            if theme_dir.is_dir():
                watcher.addPath(str(theme_dir))
            if theme_file.is_file():
                watcher.addPath(str(theme_file))
            deb = QTimer(app)
            deb.setSingleShot(True)
            deb.setInterval(120)
            deb.timeout.connect(lambda: _apply_theme_tokens(app))
            def _on_fs(_path: str) -> None:
                if theme_file.is_file() and str(theme_file) not in watcher.files():
                    watcher.addPath(str(theme_file))
                deb.start()
            watcher.fileChanged.connect(_on_fs)
            watcher.directoryChanged.connect(_on_fs)
            app._kitsu_theme_watcher = watcher
            app._kitsu_theme_deb = deb
        except Exception:
            pass


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    apply_dark_theme(app)
    window = MainWindow()
    window.show()
    if "--add-shots" in sys.argv:
        try:
            idx = sys.argv.index("--add-shots")
            json_path = Path(sys.argv[idx + 1])
            if json_path.is_file():
                data = json.loads(json_path.read_text(encoding="utf-8"))
                shots = data.get("shots") or []
                if shots:
                    QTimer.singleShot(150, lambda items=shots: window.add_external_shots(items))
        except Exception as exc:
            window.log(f"Could not load --add-shots payload: {exc}", C_ORANGE)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
