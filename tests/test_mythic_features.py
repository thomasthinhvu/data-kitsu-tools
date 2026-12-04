"""Unit tests for Mythic-tier features: Deep QC, Version Diff, Mirror Copy, and Slate Burn-in."""
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import copy_engine  # noqa: E402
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


def run_all():
    tmp = Path(tempfile.mkdtemp(prefix="dkt_mythic_"))
    try:
        print("Running mythic features tests...")
        test_qc_inspector(tmp)
        test_smart_version_compare(tmp)
        test_multi_destination_mirror(tmp)
        test_burn_in_vf()
        print("ALL MYTHIC FEATURE TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    run_all()
