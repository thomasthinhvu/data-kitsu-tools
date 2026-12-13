"""Unit tests for Mythic-tier features: Deep QC, Version Diff, Mirror Copy, and Slate Burn-in."""
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import copy_engine  # noqa: E402
import openrv_bridge  # noqa: E402
import qc_inspector  # noqa: E402
import shot_import  # noqa: E402


def test_qc_inspector(tmp: Path):
    seq = tmp / "qc_seq"
    seq.mkdir(parents=True)
    files = []
    # Valid EXRs for frames 1, 2, 4 (missing 3), plus frame 5 corrupt, frame 6 0-byte
    for i in (1, 2, 4):
        p = seq / f"shot_{i:04d}.exr"
        p.write_bytes(b"\x76\x2f\x31\x01" + b"\x00" * 64)
        files.append(p)
    bad = seq / "shot_0005.exr"
    bad.write_bytes(b"NOT_AN_EXR_FILE" + b"\x00" * 32)
    files.append(bad)
    empty = seq / "shot_0006.exr"
    empty.write_bytes(b"")
    files.append(empty)

    rep = qc_inspector.inspect_sequence_qc(files, expected_frames=6)
    assert not rep["healthy"]
    assert rep["frame_range"] == "1-6", rep
    assert rep["missing_frames"] == [3], rep
    assert len(rep["zero_bytes"]) == 1, rep
    assert len(rep["corrupt"]) == 1, rep

    # Valid DPX, PNG, MOV headers
    dpx = tmp / "a.dpx"
    dpx.write_bytes(b"SDPX" + b"\x00" * 32)
    assert qc_inspector.inspect_file_header(dpx)[0]
    png = tmp / "a.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32)
    assert qc_inspector.inspect_file_header(png)[0]
    mov = tmp / "a.mov"
    mov.write_bytes(b"\x00\x00\x00\x14ftypqt  " + b"\x00" * 32)
    assert qc_inspector.inspect_file_header(mov)[0]
    print("  [PASS] qc_inspector header & sequence QC")


def test_smart_version_compare(tmp: Path):
    dst = tmp / "pub_dst"
    v5 = dst / "HHCC_SC01_010_Tom_comp_v05"
    v5.mkdir(parents=True)
    for i in range(1, 11):
        (v5 / f"f_{i:04d}.exr").write_bytes(b"x")

    warn = qc_inspector.compare_version_frames(8, dst, "HHCC_SC01_010_Tom_comp_v06", "HHCC_SC01_010")
    assert warn is not None and "8 file(s)" in warn and "10 file(s)" in warn, warn
    ok = qc_inspector.compare_version_frames(10, dst, "HHCC_SC01_010_Tom_comp_v06", "HHCC_SC01_010")
    assert ok is None, ok
    print("  [PASS] smart version frame compare")


def test_multi_destination_mirror(tmp: Path):
    src = tmp / "m_src"
    dst = tmp / "m_dst"
    mir = tmp / "m_mir"
    src.mkdir(parents=True)
    jobs = []
    for i in range(10):
        f = src / f"shot_{i:04d}.exr"
        f.write_bytes(f"mirror-payload-{i}".encode("utf-8") * 16)
        jobs.append((f, dst / "SHOT" / f.name))

    eng = copy_engine.TransferEngine(
        [(0, 10, jobs, True)],
        threads=2,
        verify=True,
        hash_kind=copy_engine.HASH_CRC32,
        src_root=src,
        dst_root=dst,
        mirror_root=mir,
    )
    assert eng.run() == "done"
    for s, d in jobs:
        m = mir / "SHOT" / s.name
        assert d.read_bytes() == s.read_bytes()
        assert m.read_bytes() == s.read_bytes()
    print("  [PASS] multi-destination mirror copy + CRC32 verify")


def test_burn_in_vf():
    vf = shot_import.build_preview_vf("HHCC_SC01_010 v06")
    assert "drawtext=" in vf and "HHCC_SC01_010 v06" in vf, vf
    assert shot_import.build_preview_vf("") == "scale='min(1280,iw)':-2"
    print("  [PASS] ffmpeg slate burn-in filter builder")


def test_openrv_bridge(tmp: Path):
    seq_dir = tmp / "rv_seq"
    seq_dir.mkdir(parents=True)
    files = []
    for f in range(1001, 1006):
        p = seq_dir / f"shot_comp_{f:04d}.exr"
        p.write_bytes(b"exr")
        files.append(p)
    src_str = openrv_bridge.build_rv_source_for_folder(seq_dir, files)
    assert "1001-1005####.exr" in src_str, src_str

    mov_dir = tmp / "rv_mov"
    mov_dir.mkdir(parents=True)
    mov = mov_dir / "shot_v01.mov"
    mov.write_bytes(b"mov")
    assert openrv_bridge.build_rv_source_for_folder(mov_dir, [mov]) == str(mov)

    fake_rv = tmp / "rv.exe"
    fake_rv.write_bytes(b"exe")
    from unittest import mock
    with mock.patch("subprocess.Popen") as m_popen:
        openrv_bridge.launch_openrv(str(fake_rv), [src_str, str(mov)], fps=25.0, wipe=True)
        cmd = m_popen.call_args[0][0]
        assert "-fps" in cmd and "25" in cmd and "-wipe" in cmd and "-play" in cmd, cmd
    print("  [PASS] openrv_bridge sequence pattern & wipe launch")


def test_bandwidth_throttler(tmp: Path):
    import threading
    import time
    limiter = copy_engine._BandwidthLimiter(mb_per_sec=10.0)
    stop = threading.Event()
    t0 = time.monotonic()
    # First burst consumes bucket; second 2MB request should sleep ~0.2s
    limiter.throttle(10 * copy_engine.MB, stop)
    limiter.throttle(2 * copy_engine.MB, stop)
    dt = time.monotonic() - t0
    assert dt >= 0.15, f"Expected throttle delay >= 0.15s, got {dt:.3f}s"
    print(f"  [PASS] bandwidth throttler ({dt:.2f}s for 2 MB @ 10 MB/s)")


def test_profile_manager_and_kitsu_helpers(tmp: Path):
    import profile_manager
    import kitsu_client
    import data_kitsu_tools
    from unittest import mock

    pm = profile_manager.ProfileManager()
    migrated = pm.migrate_project_presets(
        {
            "proj-1": {
                "project_name": "CyberpunkVFX",
                "copy_from": "/src/cp",
                "paste_to": "/dst/cp",
                "dailies": True,
                "scan_types": ["EXR"],
            }
        }
    )
    assert migrated == 1
    found = pm.find_by_project_id("proj-1")
    assert found is not None and found.name == "CyberpunkVFX" and found.copy_from == "/src/cp"

    p2 = pm.create("FeatureB", {"kitsu_project_id": "proj-2", "copy_from": "/src/fb", "paste_to": "/dst/fb"})
    assert pm.active_id == p2.id
    prof_file = tmp / "profiles.json"
    pm.export_file(prof_file)
    pm2 = profile_manager.ProfileManager()
    assert pm2.import_file(prof_file) == 2
    assert pm2.find_by_project_id("proj-2").copy_from == "/src/fb"

    # Smart dept routing
    targets = [("Prepare", "Approved"), ("Compositing", "ĐợiCheck"), ("Rendering", "ĐợiCheck")]
    assert data_kitsu_tools.resolve_kitsu_targets_for_shot("prep", targets, True) == [("Prepare", "Approved")]
    assert data_kitsu_tools.resolve_kitsu_targets_for_shot("comp", targets, True) == [
        ("Compositing", "ĐợiCheck"),
        ("Rendering", "ĐợiCheck"),
    ]
    assert data_kitsu_tools.resolve_kitsu_targets_for_shot("prep", targets, False) == targets

    # Duplicate helper
    s1 = data_kitsu_tools.Shot(name="SH010", frames=100, dept="comp", scan=data_kitsu_tools.ScanResult("LOCAL", [], 100, "v01", [], duplicate_warning="dup 1/2"))
    s2 = data_kitsu_tools.Shot(name="SH010", frames=100, dept="comp", scan=data_kitsu_tools.ScanResult("LOCAL", [], 100, "v01", [], duplicate_warning="dup 2/2"))
    s3 = data_kitsu_tools.Shot(name="SH020", frames=50, dept="comp")
    kept, removed = data_kitsu_tools.keep_only_selected_duplicate([s1, s2, s3], 0)
    assert removed == 1 and len(kept) == 2 and kept[0].scan.duplicate_warning == ""

    # KitsuClient.get_task_comments & update_shot_task
    client = kitsu_client.KitsuClient()
    with mock.patch.object(client, "_request") as m_req:
        m_req.return_value = [
            {"id": "c1", "created_at": "2026-12-05T10:00:00", "text": "older"},
            {"id": "c2", "created_at": "2026-12-05T12:00:00", "text": "newer"},
        ]
        comments = client.get_task_comments("task-1", limit=1)
        assert len(comments) == 1 and comments[0]["id"] == "c2"

    with mock.patch.object(client, "get_task_types", return_value=[{"id": "tt1", "name": "Compositing"}]), \
         mock.patch.object(client, "get_shot_tasks", return_value=[{"id": "t1", "task_type_id": "tt1"}]), \
         mock.patch.object(client, "get_task_statuses", return_value=[{"id": "st1", "name": "Approved", "short_name": "App"}]), \
         mock.patch.object(client, "add_comment", return_value={"ok": True}) as m_add:
        res = client.update_shot_task("p1", "s1", "Compositing", "Approved", comment="LGTM")
        assert res == {"ok": True}
        m_add.assert_called_once()
    print("  [PASS] profile_manager, Smart Dept Match, duplicate helper, and KitsuClient comments/update")


def test_silent_mp4_publish_and_logging(tmp: Path):
    import os
    import subprocess
    from unittest import mock
    import shot_import

    kw = shot_import._silent_subprocess_kwargs()
    assert kw.get("stdin") == subprocess.DEVNULL, kw
    if os.name == "nt":
        assert kw.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000), kw
        si = kw.get("startupinfo")
        assert si is not None and (si.dwFlags & subprocess.STARTF_USESHOWWINDOW) != 0

    src_dir = tmp / "mp4_src"
    src_dir.mkdir(parents=True)
    frame = src_dir / "shot_0001.exr"
    frame.write_bytes(b"exr")
    out_mp4 = tmp / "preview.mp4"
    logs: list[str] = []

    def fake_run(cmd, **kwargs):
        assert kwargs.get("stdin") == subprocess.DEVNULL
        if os.name == "nt":
            assert kwargs.get("creationflags") == getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            assert kwargs.get("startupinfo") is not None
        out_mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42")
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    with mock.patch.object(shot_import, "_find_ffmpeg", return_value="ffmpeg"), \
         mock.patch("subprocess.run", side_effect=fake_run):
        res = shot_import.render_preview_mp4([frame], out_mp4, fps=24.0, log_cb=logs.append)
        assert res == out_mp4
        assert any("Encoding MP4 preview silently" in m for m in logs), logs
        assert any("MP4 preview ready" in m for m in logs), logs

    fail_logs: list[str] = []
    out_fail = tmp / "preview_fail.mp4"

    def fake_fail(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 1, b"", b"codec error")

    with mock.patch.object(shot_import, "_find_ffmpeg", return_value="ffmpeg"), \
         mock.patch("subprocess.run", side_effect=fake_fail):
        res_fail = shot_import.render_preview_mp4([frame], out_fail, fps=24.0, log_cb=fail_logs.append)
        assert res_fail is None
        assert any("codec error" in m for m in fail_logs), fail_logs
    print("  [PASS] silent MP4 subprocess flags & in-app ffmpeg logging")


def run_all():
    tmp = Path(tempfile.mkdtemp(prefix="dkt_mythic_"))
    try:
        print("Running mythic features tests...")
        test_qc_inspector(tmp)
        test_smart_version_compare(tmp)
        test_multi_destination_mirror(tmp)
        test_burn_in_vf()
        test_openrv_bridge(tmp)
        test_bandwidth_throttler(tmp)
        test_profile_manager_and_kitsu_helpers(tmp)
        test_silent_mp4_publish_and_logging(tmp)
        print("ALL MYTHIC FEATURE TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    run_all()
