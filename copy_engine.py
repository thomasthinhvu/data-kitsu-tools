"""High-throughput, crash-resilient file transfer engine for Data Kitsu Tools.

Combines techniques from copy-commando (drive topology detection, bounded
buffer pooling, preallocation, Windows long-path support, on-the-fly CRC32)
and Code Sector TeraCopy (dynamic buffer sizing, transient error retries,
disconnect/reconnect barrier, optional checksum verification, crash-safe
append-only journal, and cross-shot sliding-window scheduling).

This module has zero Qt dependencies so it can be unit-tested headless.
"""
from __future__ import annotations

import concurrent.futures
import ctypes
import errno as errno_mod
import hashlib
import json
import os
import queue
import shutil
import sys
import threading
import time
import zlib
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional


# ---------------------------------------------------------------------------
# Constants & Exceptions
# ---------------------------------------------------------------------------
KB = 1024
MB = 1024 * 1024

SMALL_FILE_THRESHOLD = 1 * MB
LARGE_FILE_THRESHOLD = 32 * MB
DEFAULT_POOL_MAX_BYTES = 256 * MB
PIPELINE_QUEUE_DEPTH = 4
DEFAULT_RETRY_DELAYS = (0.5, 1.5, 3.0)
DEFAULT_RECONNECT_POLL_S = 2.0

HASH_NONE = "none"
HASH_CRC32 = "crc32"
HASH_BLAKE2B = "blake2b"
HASH_SHA256 = "sha256"
HASH_KINDS = (HASH_NONE, HASH_CRC32, HASH_BLAKE2B, HASH_SHA256)

# Windows error codes for transient lock / network disconnect
_WIN_TRANSIENT_ERRORS = {
    32,    # ERROR_SHARING_VIOLATION
    33,    # ERROR_LOCK_VIOLATION
    121,   # ERROR_SEM_TIMEOUT
    170,   # ERROR_BUSY
}
_WIN_DISCONNECT_ERRORS = {
    53,    # ERROR_BAD_NETPATH
    55,    # ERROR_DEV_NOT_EXIST
    64,    # ERROR_NETNAME_DELETED
    67,    # ERROR_BAD_NET_NAME
    1222,  # ERROR_NO_NETWORK
    1231,  # ERROR_NETWORK_UNREACHABLE
}
_POSIX_TRANSIENT_ERRNOS = {
    errno_mod.EBUSY,
    errno_mod.EAGAIN,
    errno_mod.EINTR,
    getattr(errno_mod, "ETIMEDOUT", 110),
}
_POSIX_DISCONNECT_ERRNOS = {
    errno_mod.ENODEV,
    getattr(errno_mod, "ENETUNREACH", 101),
    getattr(errno_mod, "EHOSTDOWN", 112),
    getattr(errno_mod, "EHOSTUNREACH", 113),
    getattr(errno_mod, "ESTALE", 116),
}


class StoppedError(Exception):
    """Raised internally when a transfer is cancelled via stop_event."""


class ChecksumMismatchError(IOError):
    """Raised when destination verification hash does not match source hash."""


# ---------------------------------------------------------------------------
# Windows Long-Path & Preallocation Helpers
# ---------------------------------------------------------------------------
def win_long_path(path: Path | str, force: bool = False) -> str:
    """Return a Windows extended-length path (\\\\?\\ or \\\\?\\UNC\\) when needed."""
    raw = os.fspath(path)
    if sys.platform != "win32":
        return raw
    if raw.startswith("\\\\?\\"):
        return raw
    abs_path = os.path.abspath(raw)
    if not force and len(abs_path) < 240:
        return abs_path
    if abs_path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_path[2:]
    return "\\\\?\\" + abs_path


def _ensure_parent_dir(dst: Path) -> None:
    parent = dst.parent
    lp = win_long_path(parent)
    if not os.path.isdir(lp):
        os.makedirs(lp, exist_ok=True)


def _remove_quiet(path: Path | str) -> None:
    for p in (os.fspath(path), win_long_path(path, force=True)):
        try:
            os.unlink(p)
            return
        except FileNotFoundError:
            return
        except OSError:
            pass


def preallocate_file(file_obj, size: int) -> bool:
    """Preallocate destination file space to reduce fragmentation and fail fast on ENOSPC."""
    if size <= 0:
        return True
    try:
        fd = file_obj.fileno()
    except Exception:
        return False

    if sys.platform == "win32":
        try:
            import msvcrt

            handle = msvcrt.get_osfhandle(fd)
            kernel32 = ctypes.windll.kernel32
            li_size = ctypes.c_longlong(size)
            if not kernel32.SetFilePointerEx(
                ctypes.c_void_p(handle), li_size, None, 0
            ):
                return False
            ok = bool(kernel32.SetEndOfFile(ctypes.c_void_p(handle)))
            # Reset file pointer back to start
            kernel32.SetFilePointerEx(
                ctypes.c_void_p(handle), ctypes.c_longlong(0), None, 0
            )
            return ok
        except Exception:
            return False

    if hasattr(os, "posix_fallocate"):
        try:
            os.posix_fallocate(fd, 0, size)
            return True
        except OSError:
            return False
    return False


# ---------------------------------------------------------------------------
# Drive Topology Detection (copy-commando style)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class DriveTopology:
    kind: str                   # "same_disk" | "distinct_disks" | "network"
    src_id: str                 # disk number / st_dev / "network"
    dst_id: str
    recommended_threads: int
    use_async_pipeline: bool
    buffer_profile: str         # "local" | "network"


def _win_is_network_path(path: Path) -> bool:
    s = os.fspath(path)
    if s.startswith("\\\\") and not s.startswith("\\\\?\\"):
        return True
    if s.startswith("\\\\?\\UNC\\"):
        return True
    drive = os.path.splitdrive(os.path.abspath(s))[0]
    if not drive:
        return False
    try:
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(drive + "\\")
        return drive_type == 4  # DRIVE_REMOTE
    except Exception:
        return False


def _win_physical_disk_number(path: Path) -> Optional[int]:
    """Query IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS for the physical disk index."""
    drive = os.path.splitdrive(os.path.abspath(os.fspath(path)))[0]
    if not drive or not drive.endswith(":"):
        return None
    volume_path = f"\\\\.\\{drive}"
    GENERIC_READ = 0
    FILE_SHARE_READ_WRITE = 0x00000003
    OPEN_EXISTING = 3
    IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS = 0x00560000
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateFileW(
        volume_path,
        GENERIC_READ,
        FILE_SHARE_READ_WRITE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )
    if handle == INVALID_HANDLE_VALUE or not handle:
        return None
    try:
        # VOLUME_DISK_EXTENTS: DWORD NumberOfDiskExtents + padding + DISK_EXTENT (DWORD DiskNumber, LARGE_INTEGER StartingOffset, LARGE_INTEGER ExtentLength)
        buf = ctypes.create_string_buffer(64)
        returned = ctypes.c_ulong(0)
        ok = kernel32.DeviceIoControl(
            ctypes.c_void_p(handle),
            IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS,
            None,
            0,
            buf,
            len(buf),
            ctypes.byref(returned),
            None,
        )
        if not ok:
            return None
        num_extents = int.from_bytes(buf.raw[0:4], "little")
        if num_extents < 1:
            return None
        # On 64-bit Windows, DISK_EXTENT starts at offset 8 due to 8-byte alignment of LARGE_INTEGER
        offset = 8 if ctypes.sizeof(ctypes.c_void_p) == 8 else 4
        disk_number = int.from_bytes(buf.raw[offset:offset + 4], "little")
        return disk_number
    except Exception:
        return None
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(handle))


def _existing_anchor(path: Path) -> Path:
    cur = path
    while not cur.exists() and cur.parent != cur:
        cur = cur.parent
    return cur


def detect_drive_topology(src_root: Path, dst_root: Path) -> DriveTopology:
    """Detect whether source and destination are on the same disk, distinct disks, or network."""
    if sys.platform == "win32":
        if _win_is_network_path(src_root) or _win_is_network_path(dst_root):
            return DriveTopology(
                kind="network",
                src_id="net" if _win_is_network_path(src_root) else "local",
                dst_id="net" if _win_is_network_path(dst_root) else "local",
                recommended_threads=8,
                use_async_pipeline=True,
                buffer_profile="network",
            )
        d_src = _win_physical_disk_number(src_root)
        d_dst = _win_physical_disk_number(dst_root)
        if d_src is not None and d_dst is not None:
            if d_src == d_dst:
                return DriveTopology(
                    kind="same_disk",
                    src_id=f"disk{d_src}",
                    dst_id=f"disk{d_dst}",
                    recommended_threads=2,
                    use_async_pipeline=False,
                    buffer_profile="local",
                )
            return DriveTopology(
                kind="distinct_disks",
                src_id=f"disk{d_src}",
                dst_id=f"disk{d_dst}",
                recommended_threads=4,
                use_async_pipeline=True,
                buffer_profile="local",
            )

    # POSIX / fallback: compare st_dev of nearest existing ancestors
    try:
        s_dev = os.stat(_existing_anchor(src_root)).st_dev
        d_dev = os.stat(_existing_anchor(dst_root)).st_dev
        if s_dev == d_dev:
            return DriveTopology(
                kind="same_disk",
                src_id=f"dev{s_dev}",
                dst_id=f"dev{d_dev}",
                recommended_threads=2,
                use_async_pipeline=False,
                buffer_profile="local",
            )
        return DriveTopology(
            kind="distinct_disks",
            src_id=f"dev{s_dev}",
            dst_id=f"dev{d_dev}",
            recommended_threads=4,
            use_async_pipeline=True,
            buffer_profile="local",
        )
    except OSError:
        return DriveTopology(
            kind="distinct_disks",
            src_id="unknown",
            dst_id="unknown",
            recommended_threads=4,
            use_async_pipeline=True,
            buffer_profile="local",
        )


# ---------------------------------------------------------------------------
# Dynamic Buffer Pool
# ---------------------------------------------------------------------------
class _BandwidthLimiter:
    """Thread-safe token-bucket rate limiter (bytes/sec) for copy throttling."""

    def __init__(self, mb_per_sec: float = 0.0):
        self._rate = max(0.0, float(mb_per_sec)) * MB
        self._lock = threading.Lock()
        self._tokens = self._rate
        self._last = time.monotonic()

    def throttle(self, nbytes: int, stop: threading.Event) -> None:
        if self._rate <= 0 or nbytes <= 0:
            return
        while not stop.is_set():
            with self._lock:
                now = time.monotonic()
                elapsed = max(0.0, now - self._last)
                self._last = now
                self._tokens = min(self._rate, self._tokens + elapsed * self._rate)
                if self._tokens >= nbytes:
                    self._tokens -= nbytes
                    return
                needed = (nbytes - self._tokens) / self._rate
            stop.wait(min(needed, 0.1))


class DynamicBufferPool:
    """Thread-safe pool of reusable bytearrays with a bounded memory ceiling."""

    def __init__(self, max_pool_bytes: int = DEFAULT_POOL_MAX_BYTES):
        self._lock = threading.Lock()
        self._max_pool_bytes = max(4 * MB, max_pool_bytes)
        self._pooled_bytes = 0
        self._buckets: dict[int, deque[bytearray]] = {}

    @staticmethod
    def choose_chunk_size(file_size: int, buffer_profile: str = "local") -> int:
        if file_size < SMALL_FILE_THRESHOLD:
            return 256 * KB
        if file_size < LARGE_FILE_THRESHOLD:
            return 4 * MB if buffer_profile == "network" else 2 * MB
        return 16 * MB if buffer_profile == "network" else 8 * MB

    def acquire(self, size: int) -> bytearray:
        size = max(64 * KB, size)
        with self._lock:
            q = self._buckets.get(size)
            if q:
                buf = q.popleft()
                self._pooled_bytes -= len(buf)
                return buf
        return bytearray(size)

    def release(self, buf: Optional[bytearray]) -> None:
        if buf is None:
            return
        size = len(buf)
        with self._lock:
            if self._pooled_bytes + size > self._max_pool_bytes:
                return  # drop excess buffer to respect ceiling
            q = self._buckets.setdefault(size, deque())
            q.append(buf)
            self._pooled_bytes += size

    def pooled_bytes(self) -> int:
        with self._lock:
            return self._pooled_bytes


# ---------------------------------------------------------------------------
# Checksum / Hashing
# ---------------------------------------------------------------------------
class _StreamHasher:
    """Fast incremental hasher using Python stdlib (CRC32, BLAKE2b, SHA256)."""

    def __init__(self, kind: str):
        self.kind = kind if kind in HASH_KINDS else HASH_NONE
        self._crc = 0
        self._h = None
        if self.kind == HASH_BLAKE2B:
            self._h = hashlib.blake2b(digest_size=32)
        elif self.kind == HASH_SHA256:
            self._h = hashlib.sha256()

    def update(self, data) -> None:
        if self.kind == HASH_NONE:
            return
        if self.kind == HASH_CRC32:
            self._crc = zlib.crc32(data, self._crc)
        elif self._h is not None:
            self._h.update(data)

    def hexdigest(self) -> str:
        if self.kind == HASH_NONE:
            return ""
        if self.kind == HASH_CRC32:
            return f"{self._crc & 0xffffffff:08x}"
        return self._h.hexdigest() if self._h is not None else ""


def hash_file(path: Path | str, kind: str, chunk_size: int = 4 * MB,
              stop_event: Optional[threading.Event] = None) -> str:
    if kind == HASH_NONE:
        return ""
    hasher = _StreamHasher(kind)
    buf = bytearray(chunk_size)
    view = memoryview(buf)
    lp = win_long_path(path)
    with open(lp, "rb", buffering=0) as f:
        while True:
            if stop_event is not None and stop_event.is_set():
                raise StoppedError()
            n = f.readinto(view) or 0
            if not n:
                break
            hasher.update(view[:n])
    return hasher.hexdigest()


# ---------------------------------------------------------------------------
# Error Classification & Reconnect Barrier
# ---------------------------------------------------------------------------
def classify_error(
    exc: BaseException,
    src_root: Optional[Path] = None,
    dst_root: Optional[Path] = None,
) -> str:
    """Classify an exception as 'disconnected', 'transient', or 'permanent'."""
    if isinstance(exc, ChecksumMismatchError):
        return "transient"

    winerr = getattr(exc, "winerror", None)
    err_no = getattr(exc, "errno", None)

    if winerr in _WIN_DISCONNECT_ERRORS or err_no in _POSIX_DISCONNECT_ERRNOS:
        return "disconnected"

    # If a root directory suddenly vanished, treat as disconnect rather than failing every file
    for root in (src_root, dst_root):
        if root is not None:
            try:
                if not os.path.exists(win_long_path(root)):
                    return "disconnected"
            except OSError:
                return "disconnected"

    if winerr in _WIN_TRANSIENT_ERRORS or err_no in _POSIX_TRANSIENT_ERRNOS:
        return "transient"
    if isinstance(exc, (PermissionError, BlockingIOError, TimeoutError)):
        # Distinguish permanent ACL failure from transient sharing violation on Windows
        if sys.platform == "win32" and winerr == 5:  # ERROR_ACCESS_DENIED
            return "permanent"
        return "transient"
    return "permanent"


class ReconnectBarrier:
    """Coordinates workers when a source/destination root disconnects."""

    def __init__(
        self,
        src_root: Optional[Path] = None,
        dst_root: Optional[Path] = None,
        poll_interval_s: float = DEFAULT_RECONNECT_POLL_S,
        on_state_change: Optional[Callable[[bool, str], None]] = None,
    ):
        self.src_root = src_root
        self.dst_root = dst_root
        self.poll_interval_s = max(0.05, poll_interval_s)
        self._on_state_change = on_state_change
        self._lock = threading.Lock()
        self._reconnecting = False
        self._reason = ""

    def is_reconnecting(self) -> tuple[bool, str]:
        with self._lock:
            return self._reconnecting, self._reason

    def _roots_available(self) -> bool:
        for root in (self.src_root, self.dst_root):
            if root is not None:
                try:
                    if not os.path.exists(win_long_path(root)):
                        return False
                except OSError:
                    return False
        return True

    def wait_for_reconnect(self, reason: str, stop_event: threading.Event) -> bool:
        """Block until both roots are reachable again, or stop_event is set."""
        with self._lock:
            already = self._reconnecting
            if not already:
                self._reconnecting = True
                self._reason = reason
                if self._on_state_change:
                    self._on_state_change(True, reason)

        try:
            while not stop_event.is_set():
                if self._roots_available():
                    return True
                stop_event.wait(self.poll_interval_s)
            return False
        finally:
            with self._lock:
                if self._reconnecting and (self._roots_available() or stop_event.is_set()):
                    self._reconnecting = False
                    self._reason = ""
                    if self._on_state_change:
                        self._on_state_change(False, "")


# ---------------------------------------------------------------------------
# Single-File Copy (Sync / Async Pipeline + Prealloc + Verify + Retry)
# ---------------------------------------------------------------------------
@dataclass
class CopyResult:
    status: str                 # "copied" | "skipped" | "stopped" | "error"
    nbytes: int = 0
    seconds: float = 0.0
    checksum: str = ""
    verified: bool = False
    retries: int = 0
    error: str = ""


def _wait_if_paused(paused: threading.Event, stop: threading.Event) -> None:
    while paused.is_set() and not stop.is_set():
        time.sleep(0.05)
    if stop.is_set():
        raise StoppedError()


def _copy_once_sync(
    src_lp: str,
    tmp_lp: str,
    src_size: int,
    chunk_size: int,
    pool: DynamicBufferPool,
    hash_kind: str,
    strict_fsync: bool,
    paused: threading.Event,
    stop: threading.Event,
    stats=None,
    mirror_tmp_lp: Optional[str] = None,
    limiter: Optional[_BandwidthLimiter] = None,
) -> str:
    buf = pool.acquire(chunk_size)
    view = memoryview(buf)
    hasher = _StreamHasher(hash_kind)
    fout_mirror = None
    try:
        with open(src_lp, "rb", buffering=0) as fin, open(tmp_lp, "wb", buffering=0) as fout:
            preallocate_file(fout, src_size)
            if mirror_tmp_lp:
                fout_mirror = open(mirror_tmp_lp, "wb", buffering=0)
                preallocate_file(fout_mirror, src_size)
            while True:
                _wait_if_paused(paused, stop)
                if stats is not None:
                    stats.begin_io()
                n = 0
                try:
                    n = fin.readinto(view) or 0
                    if n:
                        fout.write(view[:n])
                        if fout_mirror is not None:
                            fout_mirror.write(view[:n])
                finally:
                    if stats is not None:
                        stats.end_io(n)
                if not n:
                    break
                if limiter is not None:
                    limiter.throttle(n, stop)
                if hash_kind != HASH_NONE:
                    hasher.update(view[:n])
            fout.flush()
            if strict_fsync:
                os.fsync(fout.fileno())
            if fout_mirror is not None:
                fout_mirror.flush()
                if strict_fsync:
                    os.fsync(fout_mirror.fileno())
        return hasher.hexdigest()
    finally:
        if fout_mirror is not None:
            try:
                fout_mirror.close()
            except OSError:
                pass
        pool.release(buf)


def _copy_once_async_pipeline(
    src_lp: str,
    tmp_lp: str,
    src_size: int,
    chunk_size: int,
    pool: DynamicBufferPool,
    hash_kind: str,
    strict_fsync: bool,
    paused: threading.Event,
    stop: threading.Event,
    stats=None,
    mirror_tmp_lp: Optional[str] = None,
    limiter: Optional[_BandwidthLimiter] = None,
) -> str:
    """Overlapped reader -> bounded queue -> writer pipeline for large files."""
    q: queue.Queue = queue.Queue(maxsize=PIPELINE_QUEUE_DEPTH)
    writer_err: list[BaseException] = []
    hasher = _StreamHasher(hash_kind)

    def _writer():
        fout_mirror = None
        try:
            with open(tmp_lp, "wb", buffering=0) as fout:
                preallocate_file(fout, src_size)
                if mirror_tmp_lp:
                    fout_mirror = open(mirror_tmp_lp, "wb", buffering=0)
                    preallocate_file(fout_mirror, src_size)
                while True:
                    item = q.get()
                    if item is None:
                        break
                    buf, n = item
                    try:
                        if stop.is_set():
                            raise StoppedError()
                        if stats is not None:
                            stats.begin_io()
                        try:
                            fout.write(memoryview(buf)[:n])
                            if fout_mirror is not None:
                                fout_mirror.write(memoryview(buf)[:n])
                        finally:
                            if stats is not None:
                                stats.end_io(n)
                    finally:
                        pool.release(buf)
                fout.flush()
                if strict_fsync:
                    os.fsync(fout.fileno())
                if fout_mirror is not None:
                    fout_mirror.flush()
                    if strict_fsync:
                        os.fsync(fout_mirror.fileno())
        except BaseException as exc:
            writer_err.append(exc)
            # Drain remaining queued buffers so reader doesn't deadlock
            while True:
                try:
                    leftover = q.get_nowait()
                except queue.Empty:
                    break
                if leftover is not None:
                    pool.release(leftover[0])
        finally:
            if fout_mirror is not None:
                try:
                    fout_mirror.close()
                except OSError:
                    pass

    wt = threading.Thread(target=_writer, name="CopyWriter", daemon=True)
    wt.start()
    try:
        with open(src_lp, "rb", buffering=0) as fin:
            while True:
                _wait_if_paused(paused, stop)
                if writer_err:
                    raise writer_err[0]
                buf = pool.acquire(chunk_size)
                if stats is not None:
                    stats.begin_io()
                n = 0
                try:
                    n = fin.readinto(buf) or 0
                finally:
                    if stats is not None:
                        stats.end_io(n)
                if not n:
                    pool.release(buf)
                    break
                if limiter is not None:
                    limiter.throttle(n, stop)
                if hash_kind != HASH_NONE:
                    hasher.update(memoryview(buf)[:n])
                while not stop.is_set():
                    if writer_err:
                        pool.release(buf)
                        raise writer_err[0]
                    try:
                        q.put((buf, n), timeout=0.1)
                        break
                    except queue.Full:
                        continue
                if stop.is_set():
                    pool.release(buf)
                    raise StoppedError()
        while not stop.is_set():
            if writer_err:
                raise writer_err[0]
            try:
                q.put(None, timeout=0.1)
                break
            except queue.Full:
                continue
        wt.join()
        if writer_err:
            raise writer_err[0]
        return hasher.hexdigest()
    except BaseException:
        try:
            q.put_nowait(None)
        except queue.Full:
            pass
        wt.join(timeout=2.0)
        raise


def copy_single_file(
    src: Path,
    dst: Path,
    overwrite: bool,
    paused: threading.Event,
    stop: threading.Event,
    stats=None,
    *,
    verify: bool = False,
    hash_kind: str = HASH_NONE,
    strict_fsync: bool = False,
    use_async_pipeline: bool = True,
    buffer_profile: str = "local",
    pool: Optional[DynamicBufferPool] = None,
    max_retries: int = 3,
    retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
    src_root: Optional[Path] = None,
    dst_root: Optional[Path] = None,
    reconnect_barrier: Optional[ReconnectBarrier] = None,
    mirror_dst: Optional[Path] = None,
    limiter: Optional[_BandwidthLimiter] = None,
) -> CopyResult:
    """Copy one file with retries, reconnect handling, mirror destination, and optional checksum verification."""
    t0 = time.monotonic()
    if stop.is_set():
        return CopyResult(status="stopped", seconds=time.monotonic() - t0)

    effective_hash = hash_kind
    if verify and effective_hash == HASH_NONE:
        effective_hash = HASH_CRC32

    src_lp = win_long_path(src)
    dst_lp = win_long_path(dst)
    tmp_path = dst.with_name(dst.name + ".part")
    tmp_lp = win_long_path(tmp_path)

    mirror_lp = win_long_path(mirror_dst) if mirror_dst is not None else None
    mirror_tmp_path = mirror_dst.with_name(mirror_dst.name + ".part") if mirror_dst is not None else None
    mirror_tmp_lp = win_long_path(mirror_tmp_path) if mirror_tmp_path is not None else None

    # Skip check
    try:
        src_stat = os.stat(src_lp)
        src_size = src_stat.st_size
    except OSError as exc:
        src_size = 0
        # Let retry loop handle transient / disconnect if root is missing
        if classify_error(exc, src_root, dst_root) == "permanent":
            return CopyResult(
                status="error",
                seconds=time.monotonic() - t0,
                error=str(exc),
            )

    if not overwrite:
        try:
            if os.path.exists(dst_lp) and os.stat(dst_lp).st_size == src_size:
                return CopyResult(
                    status="skipped",
                    nbytes=0,
                    seconds=time.monotonic() - t0,
                )
        except OSError:
            pass

    local_pool = pool or DynamicBufferPool()
    retries = 0
    attempt = 0

    while True:
        if stop.is_set():
            _remove_quiet(tmp_path)
            return CopyResult(status="stopped", seconds=time.monotonic() - t0, retries=retries)

        try:
            _wait_if_paused(paused, stop)
            src_size = os.stat(src_lp).st_size
            _ensure_parent_dir(dst)
            if mirror_dst is not None:
                _ensure_parent_dir(mirror_dst)
            chunk_size = local_pool.choose_chunk_size(src_size, buffer_profile)

            if use_async_pipeline and src_size >= LARGE_FILE_THRESHOLD:
                checksum = _copy_once_async_pipeline(
                    src_lp, tmp_lp, src_size, chunk_size, local_pool,
                    effective_hash, strict_fsync, paused, stop, stats,
                    mirror_tmp_lp=mirror_tmp_lp,
                    limiter=limiter,
                )
            else:
                checksum = _copy_once_sync(
                    src_lp, tmp_lp, src_size, chunk_size, local_pool,
                    effective_hash, strict_fsync, paused, stop, stats,
                    mirror_tmp_lp=mirror_tmp_lp,
                    limiter=limiter,
                )

            verified = False
            if verify:
                dst_checksum = hash_file(tmp_path, effective_hash, chunk_size=chunk_size, stop_event=stop)
                if dst_checksum != checksum:
                    raise ChecksumMismatchError(
                        f"Checksum mismatch ({effective_hash}) for {dst.name}: "
                        f"src={checksum} dst={dst_checksum}"
                    )
                if mirror_tmp_path is not None:
                    mir_checksum = hash_file(mirror_tmp_path, effective_hash, chunk_size=chunk_size, stop_event=stop)
                    if mir_checksum != checksum:
                        raise ChecksumMismatchError(
                            f"Mirror checksum mismatch ({effective_hash}) for {dst.name}: "
                            f"src={checksum} mirror={mir_checksum}"
                        )
                verified = True

            try:
                shutil.copystat(src_lp, tmp_lp)
            except OSError:
                pass
            os.replace(tmp_lp, dst_lp)
            if mirror_tmp_lp is not None and mirror_lp is not None:
                try:
                    shutil.copystat(src_lp, mirror_tmp_lp)
                except OSError:
                    pass
                os.replace(mirror_tmp_lp, mirror_lp)

            return CopyResult(
                status="copied",
                nbytes=src_size,
                seconds=time.monotonic() - t0,
                checksum=checksum,
                verified=verified,
                retries=retries,
            )

        except StoppedError:
            _remove_quiet(tmp_path)
            if mirror_tmp_path is not None:
                _remove_quiet(mirror_tmp_path)
            return CopyResult(status="stopped", seconds=time.monotonic() - t0, retries=retries)

        except Exception as exc:
            _remove_quiet(tmp_path)
            if mirror_tmp_path is not None:
                _remove_quiet(mirror_tmp_path)
            kind = classify_error(exc, src_root, dst_root)
            if kind == "disconnected" and reconnect_barrier is not None:
                ok = reconnect_barrier.wait_for_reconnect(str(exc), stop)
                if ok and not stop.is_set():
                    retries += 1
                    continue
                return CopyResult(
                    status="stopped" if stop.is_set() else "error",
                    seconds=time.monotonic() - t0,
                    retries=retries,
                    error=str(exc),
                )

            if kind == "transient" and attempt < max_retries:
                delay = retry_delays[min(attempt, len(retry_delays) - 1)]
                attempt += 1
                retries += 1
                stop.wait(delay)
                continue

            return CopyResult(
                status="error",
                seconds=time.monotonic() - t0,
                retries=retries,
                error=str(exc),
            )


def copy_file(
    src: Path,
    dst: Path,
    overwrite: bool,
    paused: threading.Event,
    stop: threading.Event,
    stats=None,
) -> str:
    """Backward-compatible wrapper returning 'copied' / 'skipped' / 'stopped'."""
    res = copy_single_file(src, dst, overwrite, paused, stop, stats=stats)
    if res.status == "error":
        raise OSError(res.error or "Copy failed")
    return res.status


# ---------------------------------------------------------------------------
# Crash-Safe Append-Only Transfer Journal
# ---------------------------------------------------------------------------
class TransferJournal:
    """Append-only JSONL journal recording completed/failed files for crash recovery."""

    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._fp = open(self.path, "a", encoding="utf-8")

    def write_header(self, meta: dict) -> None:
        self._write_line({"type": "header", "ts": time.time(), **meta})

    def record_job(
        self,
        shot_index: int,
        src: Path,
        dst: Path,
        result: CopyResult,
    ) -> None:
        self._write_line(
            {
                "type": "job",
                "ts": time.time(),
                "shot_index": shot_index,
                "src": str(src),
                "dst": str(dst),
                "status": result.status,
                "bytes": result.nbytes,
                "checksum": result.checksum,
                "verified": result.verified,
                "retries": result.retries,
                "error": result.error,
            }
        )

    def mark_finished(self, outcome: str) -> None:
        self._write_line({"type": "footer", "ts": time.time(), "outcome": outcome})

    def _write_line(self, obj: dict) -> None:
        line = json.dumps(obj, ensure_ascii=False)
        with self._lock:
            if not self._fp.closed:
                self._fp.write(line + "\n")
                self._fp.flush()

    def close(self) -> None:
        with self._lock:
            if not self._fp.closed:
                self._fp.close()


def load_unfinished_journal(path: Path) -> Optional[dict]:
    """Read a journal file and return unfinished info if no footer was written."""
    if not path.is_file():
        return None
    header = None
    completed_srcs: set[str] = set()
    has_footer = False
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    rec = json.loads(raw)
                except json.JSONDecodeError:
                    continue  # ignore truncated last line from hard crash
                rtype = rec.get("type")
                if rtype == "header":
                    header = rec
                elif rtype == "footer":
                    has_footer = True
                elif rtype == "job" and rec.get("status") in ("copied", "skipped"):
                    completed_srcs.add(str(rec.get("src", "")))
    except OSError:
        return None
    if has_footer or header is None:
        return None
    return {
        "header": header,
        "completed_srcs": completed_srcs,
        "journal_path": str(path),
    }


# ---------------------------------------------------------------------------
# Failed Job & Thread-Safe Telemetry Snapshot
# ---------------------------------------------------------------------------
@dataclass
class FailedJob:
    shot_index: int
    src: Path
    dst: Path
    overwrite: bool
    error: str
    retries: int = 0


@dataclass
class TransferSnapshot:
    done_files: int = 0
    total_files: int = 0
    bytes_copied: int = 0
    total_bytes: int = 0
    rate_mb_s: float = 0.0
    eta_seconds: Optional[float] = None
    reconnecting: bool = False
    reconnect_reason: str = ""
    failed_count: int = 0
    shot_done: dict[int, int] = field(default_factory=dict)
    shot_states: dict[int, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Cross-Shot Sliding-Window TransferEngine
# ---------------------------------------------------------------------------
@dataclass
class _QueuedJob:
    shot_index: int
    src: Path
    dst: Path
    overwrite: bool
    mirror_dst: Optional[Path] = None


class TransferEngine:
    """Schedules multi-shot file transfers using a bounded sliding window."""

    def __init__(
        self,
        plans: list[tuple[int, object, list[tuple[Path, Path]], bool]],
        *,
        threads: int = 0,               # 0 = auto from drive topology
        verify: bool = False,
        hash_kind: str = HASH_NONE,
        strict_fsync: bool = False,
        max_retries: int = 3,
        retry_delays: tuple[float, ...] = DEFAULT_RETRY_DELAYS,
        reconnect_poll_s: float = DEFAULT_RECONNECT_POLL_S,
        src_root: Optional[Path] = None,
        dst_root: Optional[Path] = None,
        mirror_root: Optional[Path] = None,
        bandwidth_mb_s: float = 0.0,
        io_stats=None,
        journal_path: Optional[Path] = None,
        pool: Optional[DynamicBufferPool] = None,
        on_shot_started: Optional[Callable[[int, int], None]] = None,
        on_shot_finished: Optional[Callable[[int, str], None]] = None,
        on_file_done: Optional[Callable[[int, str, int, float, str, str, str, bool], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
    ):
        self.plans = plans
        self.verify = verify
        self.hash_kind = HASH_CRC32 if (verify and hash_kind == HASH_NONE) else hash_kind
        self.strict_fsync = strict_fsync
        self.max_retries = max_retries
        self.retry_delays = retry_delays
        self.io_stats = io_stats
        self.pool = pool or DynamicBufferPool()
        self.mirror_root = mirror_root
        self.limiter = _BandwidthLimiter(bandwidth_mb_s) if bandwidth_mb_s > 0 else None

        self.pause_event = threading.Event()
        self.stop_event = threading.Event()

        self.on_shot_started = on_shot_started
        self.on_shot_finished = on_shot_finished
        self.on_file_done = on_file_done
        self.on_log = on_log

        # Infer roots if not explicitly passed
        if src_root is None or dst_root is None:
            for _idx, _frames, jobs, _ow in plans:
                if jobs:
                    src_root = src_root or jobs[0][0].parent
                    dst_root = dst_root or jobs[0][1].parent
                    break
        self.src_root = src_root
        self.dst_root = dst_root

        if src_root is not None and dst_root is not None:
            self.topology = detect_drive_topology(src_root, dst_root)
        else:
            self.topology = DriveTopology("distinct_disks", "unknown", "unknown", 4, True, "local")

        self.threads = max(1, threads) if threads > 0 else self.topology.recommended_threads
        self.reconnect_barrier = ReconnectBarrier(
            src_root=self.src_root,
            dst_root=self.dst_root,
            poll_interval_s=reconnect_poll_s,
            on_state_change=self._on_reconnect_state,
        )
        self.journal = TransferJournal(journal_path) if journal_path else None

        self._snap_lock = threading.Lock()
        self._started_at = 0.0
        self._done_files = 0
        self._total_files = sum(len(p[2]) for p in plans)
        self._bytes_copied = 0
        self._total_bytes = self._estimate_total_bytes(plans)
        self._shot_done: dict[int, int] = {}
        self._shot_states: dict[int, str] = {}
        self.failed_jobs: list[FailedJob] = []

    @staticmethod
    def _estimate_total_bytes(plans) -> int:
        total = 0
        for _idx, _frames, jobs, _ow in plans:
            for src, _dst in jobs:
                try:
                    total += os.stat(win_long_path(src)).st_size
                except OSError:
                    pass
        return total

    def _on_reconnect_state(self, reconnecting: bool, reason: str) -> None:
        if self.on_log:
            if reconnecting:
                self.on_log(f"Connection lost ({reason}). Waiting to reconnect...")
            else:
                self.on_log("Connection restored. Resuming transfer...")

    def snapshot(self) -> TransferSnapshot:
        reconn, reason = self.reconnect_barrier.is_reconnecting()
        with self._snap_lock:
            elapsed = max(time.monotonic() - self._started_at, 1e-6) if self._started_at else 0.0
            rate = (self._bytes_copied / elapsed / MB) if elapsed > 0 else 0.0
            eta = None
            if rate > 0.01 and self._total_bytes > self._bytes_copied:
                eta = (self._total_bytes - self._bytes_copied) / (rate * MB)
            return TransferSnapshot(
                done_files=self._done_files,
                total_files=self._total_files,
                bytes_copied=self._bytes_copied,
                total_bytes=self._total_bytes,
                rate_mb_s=rate,
                eta_seconds=eta,
                reconnecting=reconn,
                reconnect_reason=reason,
                failed_count=len(self.failed_jobs),
                shot_done=dict(self._shot_done),
                shot_states=dict(self._shot_states),
            )

    def _run_job(self, job: _QueuedJob) -> CopyResult:
        return copy_single_file(
            job.src,
            job.dst,
            job.overwrite,
            self.pause_event,
            self.stop_event,
            stats=self.io_stats,
            verify=self.verify,
            hash_kind=self.hash_kind,
            strict_fsync=self.strict_fsync,
            use_async_pipeline=self.topology.use_async_pipeline,
            buffer_profile=self.topology.buffer_profile,
            pool=self.pool,
            max_retries=self.max_retries,
            retry_delays=self.retry_delays,
            src_root=self.src_root,
            dst_root=self.dst_root,
            reconnect_barrier=self.reconnect_barrier,
            mirror_dst=job.mirror_dst,
            limiter=self.limiter,
        )

    def run(self) -> str:
        """Execute all planned shots via a bounded sliding-window thread pool."""
        self._started_at = time.monotonic()
        if self.journal:
            self.journal.write_header({
                "total_files": self._total_files,
                "threads": self.threads,
                "topology": self.topology.kind,
                "verify": self.verify,
                "hash_kind": self.hash_kind,
            })

        queue_jobs: deque[_QueuedJob] = deque()
        shot_totals: dict[int, int] = {}
        shot_completed: dict[int, int] = {}
        shot_errors: dict[int, int] = {}
        shot_started: set[int] = set()
        shot_finished_set: set[int] = set()

        for index, _frames, jobs, overwrite in self.plans:
            shot_totals[index] = len(jobs)
            shot_completed[index] = 0
            shot_errors[index] = 0
            with self._snap_lock:
                self._shot_done[index] = 0
                self._shot_states[index] = "pending"
            for src, dst in jobs:
                m_dst = None
                if self.mirror_root is not None and self.dst_root is not None:
                    try:
                        m_dst = self.mirror_root / dst.relative_to(self.dst_root)
                    except ValueError:
                        m_dst = self.mirror_root / dst.parent.name / dst.name
                queue_jobs.append(_QueuedJob(index, src, dst, overwrite, mirror_dst=m_dst))

        window_limit = max(2, self.threads * 2)
        in_flight: dict[concurrent.futures.Future, _QueuedJob] = {}
        executor = concurrent.futures.ThreadPoolExecutor(max_workers=self.threads)

        try:
            while (queue_jobs or in_flight) and not (self.stop_event.is_set() and not in_flight):
                # Fill sliding window up to window_limit
                while queue_jobs and len(in_flight) < window_limit and not self.stop_event.is_set():
                    job = queue_jobs.popleft()
                    if job.shot_index not in shot_started:
                        shot_started.add(job.shot_index)
                        with self._snap_lock:
                            self._shot_states[job.shot_index] = "copying"
                        if self.on_shot_started:
                            self.on_shot_started(job.shot_index, shot_totals[job.shot_index])
                    fut = executor.submit(self._run_job, job)
                    in_flight[fut] = job

                if not in_flight:
                    break

                done_futs, _ = concurrent.futures.wait(
                    in_flight.keys(),
                    timeout=0.2,
                    return_when=concurrent.futures.FIRST_COMPLETED,
                )
                for fut in done_futs:
                    job = in_flight.pop(fut)
                    try:
                        res = fut.result()
                    except Exception as exc:
                        res = CopyResult(status="error", error=str(exc))

                    if self.journal and res.status != "stopped":
                        self.journal.record_job(job.shot_index, job.src, job.dst, res)

                    if res.status == "stopped":
                        continue

                    if self.on_file_done:
                        self.on_file_done(
                            job.shot_index,
                            str(job.src),
                            res.nbytes,
                            res.seconds,
                            res.status,
                            res.error,
                            res.checksum,
                            res.verified,
                        )

                    shot_completed[job.shot_index] += 1
                    if res.status == "error":
                        shot_errors[job.shot_index] += 1
                        with self._snap_lock:
                            self.failed_jobs.append(
                                FailedJob(
                                    shot_index=job.shot_index,
                                    src=job.src,
                                    dst=job.dst,
                                    overwrite=job.overwrite,
                                    error=res.error,
                                    retries=res.retries,
                                )
                            )
                        if self.on_log:
                            self.on_log(f"  error ({job.src.name}): {res.error}")
                    else:
                        with self._snap_lock:
                            self._done_files += 1
                            self._bytes_copied += res.nbytes
                            self._shot_done[job.shot_index] = (
                                self._shot_done.get(job.shot_index, 0) + 1
                            )

                    if shot_completed[job.shot_index] >= shot_totals[job.shot_index]:
                        shot_finished_set.add(job.shot_index)
                        outcome = "error" if shot_errors[job.shot_index] else "done"
                        with self._snap_lock:
                            self._shot_states[job.shot_index] = outcome
                        if self.on_shot_finished:
                            self.on_shot_finished(job.shot_index, outcome)
        finally:
            executor.shutdown(wait=True)

        # Mark any started-but-unfinished shots as partial when stopped
        if self.stop_event.is_set():
            for idx in shot_started:
                if idx not in shot_finished_set:
                    with self._snap_lock:
                        self._shot_states[idx] = "partial"
                    if self.on_shot_finished:
                        self.on_shot_finished(idx, "partial")

        final_outcome = (
            "stopped"
            if self.stop_event.is_set()
            else ("error" if self.failed_jobs else "done")
        )
        if self.journal:
            self.journal.mark_finished(final_outcome)
            self.journal.close()
        return final_outcome
