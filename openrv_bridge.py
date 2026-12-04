"""OpenRV discovery, sequence pattern formatting, and playback/wipe launcher."""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

MOVIE_EXTS = {".mov", ".mp4", ".m4v", ".avi", ".mkv"}
IMAGE_EXTS = {".exr", ".dpx", ".png", ".jpg", ".jpeg", ".tif", ".tiff"}
_SEQ_FRAME_RE = re.compile(r"^(.*?)(\d+)(\.[^.]+)$")


def _jkrender_saved_openrv() -> str:
    """Read saved OpenRV path from JKrender+ settings if available."""
    for base in (
        Path.home() / ".jkrender_settings.json",
        Path(os.environ.get("APPDATA", "")) / "JKrender" / "settings.json",
        Path(os.environ.get("LOCALAPPDATA", "")) / "JKrender" / "settings.json",
    ):
        try:
            if base.is_file():
                data = json.loads(base.read_text(encoding="utf-8"))
                p = str(data.get("openrv_executable") or "").strip()
                if p and os.path.isfile(p):
                    return p
        except Exception:
            pass
    return ""


def discover_openrv_executables() -> list[str]:
    """Discover installed OpenRV / ShotGrid RV executables across platforms."""
    candidates: list[str] = []
    jk_saved = _jkrender_saved_openrv()
    if jk_saved:
        candidates.append(jk_saved)

    for env_key in ("OPENRV_EXE", "RV_EXE"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(val)
    rv_home = os.environ.get("RV_HOME", "").strip()
    if rv_home:
        candidates.append(os.path.join(rv_home, "bin", "rv.exe" if sys.platform == "win32" else "rv"))

    if sys.platform == "win32":
        for pattern in (
            r"C:\OpenRV*\bin\rv.exe",
            r"C:\Program Files\OpenRV*\bin\rv.exe",
            r"C:\Program Files\ShotGrid\RV*\bin\rv.exe",
            r"C:\Program Files\Autodesk\RV*\bin\rv.exe",
            r"C:\Program Files\Tweak\RV*\bin\rv.exe",
        ):
            candidates.extend(sorted(glob.glob(pattern), reverse=True))
        for exe_name in ("rv.exe", "openrv.exe"):
            found = shutil.which(exe_name)
            if found:
                candidates.append(found)
    elif sys.platform == "darwin":
        candidates.extend(sorted(glob.glob("/Applications/*RV*.app/Contents/MacOS/RV"), reverse=True))
        for exe_name in ("rv", "openrv"):
            found = shutil.which(exe_name)
            if found:
                candidates.append(found)
    else:
        candidates.extend(sorted(glob.glob("/usr/local/*rv*/bin/rv"), reverse=True))
        candidates.extend(sorted(glob.glob("/opt/*rv*/bin/rv"), reverse=True))
        for exe_name in ("rv", "openrv"):
            found = shutil.which(exe_name)
            if found:
                candidates.append(found)

    valid: list[str] = []
    seen: set[str] = set()
    for p in candidates:
        norm = os.path.normpath(p)
        if norm not in seen and os.path.isfile(norm):
            seen.add(norm)
            valid.append(norm)
    return valid


def build_rv_source_for_folder(folder: Path, files: list[Path] | None = None) -> str:
    """Format a shot folder or file list into an OpenRV-playable source string."""
    if files is None and folder.is_dir():
        files = sorted(
            (Path(e.path) for e in os.scandir(folder) if e.is_file(follow_symlinks=False)),
            key=lambda p: p.name.lower(),
        )
    files = [Path(f) for f in (files or []) if not Path(f).name.startswith("._")]
    if not files:
        return str(folder)

    movies = [f for f in files if f.suffix.lower() in MOVIE_EXTS]
    if movies:
        return str(movies[0])

    imgs = [f for f in files if f.suffix.lower() in IMAGE_EXTS]
    if not imgs:
        return str(files[0])

    parsed: list[tuple[str, str, int, str]] = []
    for f in imgs:
        m = _SEQ_FRAME_RE.match(f.name)
        if m:
            parsed.append((m.group(1), m.group(2), int(m.group(2)), m.group(3)))

    if not parsed:
        return str(imgs[0])

    prefix, digits, _, ext = parsed[0]
    same_seq = [p for p in parsed if p[0] == prefix and p[3].lower() == ext.lower()]
    if len(same_seq) == 1:
        return str(imgs[0])

    nums = [p[2] for p in same_seq]
    lo, hi = min(nums), max(nums)
    pad = len(digits)
    hashes = "#" * pad if pad == 4 else "@" * pad
    parent = imgs[0].parent
    return str(parent / f"{prefix}{lo}-{hi}{hashes}{ext}")


def launch_openrv(
    rv_exe: str,
    sources: list[str],
    fps: float = 24.0,
    wipe: bool = False,
) -> subprocess.Popen:
    """Launch OpenRV with the given sources (playlist or A/B wipe compare)."""
    if not rv_exe or not os.path.isfile(rv_exe):
        raise FileNotFoundError("OpenRV executable not found.")
    clean_sources = [s for s in sources if s]
    if not clean_sources:
        raise ValueError("No playable source paths provided.")

    cmd = [rv_exe, "-fps", str(int(round(max(1.0, fps))))]
    if wipe and len(clean_sources) >= 2:
        cmd.append("-wipe")
    cmd.append("-play")
    cmd.extend(clean_sources)

    kwargs: dict = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0x00000008)
        )
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)
