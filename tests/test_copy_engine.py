"""Unit and stress tests for copy_engine.py (headless, no GUI required)."""
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import copy_engine  # noqa: E402


def test_stress_many_small_files(tmp: Path):
    src_root = tmp / "stress_src"
    dst_root = tmp / "stress_dst"
    src_root.mkdir(parents=True)
    jobs_s0 = []
    jobs_s1 = []
    for i in range(1000):
        s = src_root / f"shot0_{i:04d}.exr"
        s.write_bytes(f"frame-{i}".encode("utf-8") * 4)
        jobs_s0.append((s, dst_root / s.name))
    for i in range(1000):
        s = src_root / f"shot1_{i:04d}.exr"
        s.write_bytes(f"shot1-{i}".encode("utf-8") * 4)
        jobs_s1.append((s, dst_root / s.name))

    finished_shots = []
    pool = copy_engine.DynamicBufferPool(max_pool_bytes=16 * copy_engine.MB)
    engine = copy_engine.TransferEngine(
        [(0, 1000, jobs_s0, True), (1, 1000, jobs_s1, True)],
        threads=4,
        verify=True,
        hash_kind=copy_engine.HASH_CRC32,
        src_root=src_root,
        dst_root=dst_root,
        pool=pool,
        on_shot_finished=lambda idx, res: finished_shots.append((idx, res)),
    )
    outcome = engine.run()
    assert outcome == "done", outcome
    assert sorted(finished_shots) == [(0, "done"), (1, "done")], finished_shots
    assert len(engine.failed_jobs) == 0
    assert pool.pooled_bytes() <= 16 * copy_engine.MB
    for s, d in jobs_s0[:20] + jobs_s1[:20]:
        assert d.read_bytes() == s.read_bytes()
    print("  [PASS] stress 2000 files + cross-shot pipelining + bounded pool")


def test_large_file_async_pipeline(tmp: Path):
    src = tmp / "large_src.mov"
    dst = tmp / "large_dst.mov"
    # 34 MB (> LARGE_FILE_THRESHOLD = 32 MB) to trigger async reader/writer pipeline
    payload = os.urandom(1024 * 1024) * 34
    src.write_bytes(payload)

    ev_p, ev_s = threading.Event(), threading.Event()
    res = copy_engine.copy_single_file(
        src, dst, True, ev_p, ev_s,
        verify=True,
        hash_kind=copy_engine.HASH_BLAKE2B,
        use_async_pipeline=True,
    )
    assert res.status == "copied", res
    assert res.verified is True
    assert res.nbytes == len(payload)
    assert dst.stat().st_size == len(payload)
    assert copy_engine.hash_file(dst, copy_engine.HASH_BLAKE2B) == res.checksum
    print("  [PASS] large file async pipeline (34 MB + BLAKE2b verify)")


def test_checksum_mismatch_detection(tmp: Path):
    src = tmp / "corrupt_src.exr"
    dst = tmp / "corrupt_dst.exr"
    src.write_bytes(b"A" * 4096)

    ev_p, ev_s = threading.Event(), threading.Event()
    with mock.patch("copy_engine.hash_file", return_value="deadbeef"):
        res = copy_engine.copy_single_file(
            src, dst, True, ev_p, ev_s,
            verify=True,
            hash_kind=copy_engine.HASH_CRC32,
            max_retries=1,
            retry_delays=(0.01,),
        )
    assert res.status == "error", res
    assert res.retries == 1, res
    assert "Checksum mismatch" in res.error, res.error
    assert not dst.exists()
    assert not dst.with_name(dst.name + ".part").exists()
    print("  [PASS] checksum mismatch detection + cleanup")


def test_transient_retry_recovery(tmp: Path):
    src = tmp / "retry_src.exr"
    dst = tmp / "retry_dst.exr"
    src.write_bytes(b"hello-retry" * 100)

    ev_p, ev_s = threading.Event(), threading.Event()
    calls = {"n": 0}
    orig_sync = copy_engine._copy_once_sync

    def flaky_sync(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            err = PermissionError("Simulated sharing violation")
            raise err
        return orig_sync(*args, **kwargs)

    with mock.patch("copy_engine._copy_once_sync", side_effect=flaky_sync):
        res = copy_engine.copy_single_file(
            src, dst, True, ev_p, ev_s,
            verify=True,
            hash_kind=copy_engine.HASH_CRC32,
            max_retries=3,
            retry_delays=(0.01, 0.01, 0.01),
        )
    assert res.status == "copied", res
    assert res.retries == 2, res
    assert dst.read_bytes() == src.read_bytes()
    print("  [PASS] transient error auto-retry (2 failures -> success)")


def test_disconnect_and_reconnect(tmp: Path):
    src_root = tmp / "net_src"
    dst_root = tmp / "net_dst"
    src_root.mkdir()
    dst_root.mkdir()
    src = src_root / "frame_0001.exr"
    dst = dst_root / "frame_0001.exr"
    src.write_bytes(b"network-frame" * 64)

    barrier = copy_engine.ReconnectBarrier(
        src_root=src_root, dst_root=dst_root, poll_interval_s=0.05
    )
    ev_p, ev_s = threading.Event(), threading.Event()
    calls = {"n": 0}
    orig_sync = copy_engine._copy_once_sync

    def drop_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            # Temporarily rename src_root to simulate network drop, restore after 0.15s
            backup = tmp / "net_src_offline"
            shutil.move(str(src_root), str(backup))

            def _restore():
                time.sleep(0.15)
                shutil.move(str(backup), str(src_root))

            threading.Thread(target=_restore, daemon=True).start()
            raise FileNotFoundError("Simulated SMB disconnect")
        return orig_sync(*args, **kwargs)

    with mock.patch("copy_engine._copy_once_sync", side_effect=drop_once):
        res = copy_engine.copy_single_file(
            src, dst, True, ev_p, ev_s,
            src_root=src_root,
            dst_root=dst_root,
            reconnect_barrier=barrier,
        )
    assert res.status == "copied", res
    assert res.retries >= 1
    assert dst.read_bytes() == src.read_bytes()
    print("  [PASS] disconnect & auto-reconnect barrier")


def test_windows_long_path(tmp: Path):
    src = tmp / "long_src.exr"
    src.write_bytes(b"long-path-payload")
    deep = tmp / ("a" * 80) / ("b" * 80) / ("c" * 80) / ("d" * 60)
    dst = deep / "frame_0001.exr"
    assert len(str(dst)) > 260, len(str(dst))

    ev_p, ev_s = threading.Event(), threading.Event()
    res = copy_engine.copy_single_file(src, dst, True, ev_p, ev_s, verify=True)
    assert res.status == "copied", res
    assert os.path.exists(copy_engine.win_long_path(dst))
    print(f"  [PASS] long path copy ({len(str(dst))} chars)")


def test_pause_stop_no_part_leftovers(tmp: Path):
    src_root = tmp / "ps_src"
    dst_root = tmp / "ps_dst"
    src_root.mkdir()
    jobs = []
    for i in range(100):
        s = src_root / f"f_{i:03d}.exr"
        s.write_bytes(b"Z" * 65536)
        jobs.append((s, dst_root / s.name))

    engine = copy_engine.TransferEngine([(0, 100, jobs, True)], threads=4)

    def _toggle():
        time.sleep(0.03)
        engine.pause_event.set()
        time.sleep(0.05)
        engine.pause_event.clear()
        time.sleep(0.03)
        engine.stop_event.set()

    threading.Thread(target=_toggle, daemon=True).start()
    outcome = engine.run()
    assert outcome == "stopped", outcome
    leftovers = list(dst_root.glob("*.part")) if dst_root.exists() else []
    assert not leftovers, f"Leftover .part files: {leftovers}"
    print("  [PASS] pause / resume / stop with zero .part leftovers")


def test_crash_journal_recovery(tmp: Path):
    jpath = tmp / "transfer_journal.jsonl"
    j = copy_engine.TransferJournal(jpath)
    j.write_header({"total_files": 3})
    j.record_job(0, tmp / "a.exr", tmp / "da.exr", copy_engine.CopyResult(status="copied", nbytes=10))
    j.record_job(0, tmp / "b.exr", tmp / "db.exr", copy_engine.CopyResult(status="error", error="disk"))
    j.close()
    # Simulate hard crash: append a truncated line and no footer
    with open(jpath, "a", encoding="utf-8") as f:
        f.write('{"type": "job", "src": "broken')

    info = copy_engine.load_unfinished_journal(jpath)
    assert info is not None
    assert str(tmp / "a.exr") in info["completed_srcs"]
    assert str(tmp / "b.exr") not in info["completed_srcs"]
    print("  [PASS] crash-safe journal recovery")


def run_all():
    tmp = Path(tempfile.mkdtemp(prefix="dkt_engine_test_"))
    try:
        print("Running copy_engine tests...")
        test_stress_many_small_files(tmp)
        test_large_file_async_pipeline(tmp)
        test_checksum_mismatch_detection(tmp)
        test_transient_retry_recovery(tmp)
        test_disconnect_and_reconnect(tmp)
        test_windows_long_path(tmp)
        test_pause_stop_no_part_leftovers(tmp)
        test_crash_journal_recovery(tmp)
        print("ALL COPY ENGINE TESTS PASSED")
    finally:
        # Clean up using long-path aware rmtree on Windows
        def _onerror(func, path, _exc_info):
            try:
                func(copy_engine.win_long_path(path, force=True))
            except OSError:
                pass

        shutil.rmtree(copy_engine.win_long_path(tmp, force=True), onerror=_onerror)


if __name__ == "__main__":
    run_all()
