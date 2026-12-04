"""Deep Frame & Header QC inspector and Smart Version Compare for Data Kitsu Tools."""
from __future__ import annotations

import os
import re
from pathlib import Path

FRAME_NUM_RE = re.compile(r"(\d+)\.[^.]+$")
VERSION_TAG_RE = re.compile(r"_v(\d+)$", re.IGNORECASE)


def inspect_file_header(path: Path) -> tuple[bool, str]:
    """Validate file size > 0 and container/image magic header bytes.

    Returns (is_valid, reason_if_invalid).
    """
    try:
        size = path.stat().st_size
    except OSError as exc:
        return False, f"unreadable ({exc})"
    if size == 0:
        return False, "0-byte empty file"

    ext = path.suffix.lower()
    try:
        with open(path, "rb") as f:
            head = f.read(32)
    except OSError as exc:
        return False, f"read error ({exc})"

    if ext == ".exr":
        if not head.startswith(b"\x76\x2f\x31\x01"):
            return False, "invalid EXR magic header"
    elif ext == ".dpx":
        if not (head.startswith(b"SDPX") or head.startswith(b"XPDS")):
            return False, "invalid DPX magic header"
    elif ext == ".png":
        if not head.startswith(b"\x89PNG\r\n\x1a\n"):
            return False, "invalid PNG header"
    elif ext in (".jpg", ".jpeg"):
        if not head.startswith(b"\xff\xd8\xff"):
            return False, "invalid JPEG header"
    elif ext in (".tif", ".tiff"):
        if not (head.startswith(b"II*\x00") or head.startswith(b"MM\x00*")):
            return False, "invalid TIFF header"
    elif ext == ".mov":
        # QuickTime / ISO BMFF usually has 'ftyp', 'moov', 'mdat', or 'wide' at offset 4
        if len(head) < 8 or head[4:8] not in (b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"):
            return False, "invalid MOV atom header"
    return True, ""


def inspect_sequence_qc(files: list[Path], expected_frames: int | None = None) -> dict:
    """Run deep QC across a list of sequence/movie files.

    Returns dict with keys: total, valid, zero_bytes, corrupt, missing_frames,
    frame_range, healthy, summary.
    """
    zero_bytes: list[Path] = []
    corrupt: list[tuple[Path, str]] = []
    frame_nums: list[int] = []

    for f in files:
        ok, reason = inspect_file_header(f)
        if not ok:
            if "0-byte" in reason:
                zero_bytes.append(f)
            else:
                corrupt.append((f, reason))
        m = FRAME_NUM_RE.search(f.name)
        if m:
            frame_nums.append(int(m.group(1)))

    missing_frames: list[int] = []
    frame_range = ""
    if frame_nums:
        lo, hi = min(frame_nums), max(frame_nums)
        frame_range = f"{lo}-{hi}"
        if hi - lo <= 100000:
            present = set(frame_nums)
            missing_frames = [n for n in range(lo, hi + 1) if n not in present]

    total = len(files)
    healthy = (
        total > 0
        and not zero_bytes
        and not corrupt
        and not missing_frames
        and (expected_frames is None or total == expected_frames)
    )

    parts = []
    if frame_range:
        parts.append(f"range {frame_range}")
    if zero_bytes:
        parts.append(f"{len(zero_bytes)} zero-byte")
    if corrupt:
        parts.append(f"{len(corrupt)} corrupt header")
    if missing_frames:
        shown = ", ".join(str(n) for n in missing_frames[:8])
        if len(missing_frames) > 8:
            shown += ", ..."
        parts.append(f"{len(missing_frames)} missing [{shown}]")
    if expected_frames is not None and total != expected_frames:
        parts.append(f"count {total} != expected {expected_frames}")

    return {
        "total": total,
        "valid": total - len(zero_bytes) - len(corrupt),
        "zero_bytes": zero_bytes,
        "corrupt": corrupt,
        "missing_frames": missing_frames,
        "frame_range": frame_range,
        "healthy": healthy,
        "summary": "; ".join(parts) if parts else "OK",
    }


def compare_version_frames(src_count: int, dst_parent: Path, new_folder_name: str, shot_name: str) -> str | None:
    """Compare new version frame count against an existing previous version on destination."""
    if not dst_parent.is_dir() or src_count <= 0:
        return None
    m_new = VERSION_TAG_RE.search(new_folder_name)
    new_ver = int(m_new.group(1)) if m_new else None
    prefix = shot_name.lower()

    best_prev_ver = -1
    best_prev_dir: Path | None = None
    try:
        with os.scandir(dst_parent) as it:
            for entry in it:
                if not entry.is_dir():
                    continue
                if not entry.name.lower().startswith(prefix):
                    continue
                if entry.name == new_folder_name:
                    continue
                mv = VERSION_TAG_RE.search(entry.name)
                ver = int(mv.group(1)) if mv else 0
                if new_ver is not None and ver >= new_ver:
                    continue
                if ver > best_prev_ver:
                    best_prev_ver = ver
                    best_prev_dir = Path(entry.path)
    except OSError:
        return None

    if best_prev_dir is None:
        return None

    prev_count = 0
    try:
        with os.scandir(best_prev_dir) as it:
            for entry in it:
                if entry.is_file(follow_symlinks=False) and not entry.name.startswith("._"):
                    prev_count += 1
    except OSError:
        return None

    if prev_count > 0 and prev_count != src_count:
        return (
            f"Version diff for {shot_name}: {new_folder_name} has {src_count} file(s) "
            f"vs {best_prev_dir.name} on destination ({prev_count} file(s))"
        )
    return None
