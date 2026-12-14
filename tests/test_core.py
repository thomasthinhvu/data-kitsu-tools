"""Core logic tests for Data Kitsu Tools (no GUI needed)."""
import sys, tempfile, threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import data_kitsu_tools as dkt  # noqa: E402


def make(p: Path, n, start=1, size=2048):
    p.mkdir(parents=True, exist_ok=True)
    for i in range(start, start + n):
        (p / f"{p.name}_{i:06d}.exr").write_bytes(b"x" * size)


def build_tree(root: Path):
    # LOCAL layout: REEL2/SC07/<shot>_PL01 and _PL02 (variant folders)
    make(root / "REEL2/SC07/HHCC_SC07_010_PL01", 10)
    make(root / "REEL2/SC07/HHCC_SC07_010_PL02", 8)          # short, mismatch
    # Shot with a gap (frames 1..10 except 5)
    d = root / "REEL2/SC07/HHCC_SC07_020"
    make(d, 4, start=1)
    make(d, 5, start=6)                                       # 6..10
    # Prefix trap: 010 must not match 0100
    make(root / "REEL2/SC09/HHCC_SC09_0100", 3)
    # Publish layout: container with versions + system files
    base = root / "R1_SC01/HHCC_R1_SC01_030"
    for v in (1, 5, 6):
        make(base / f"HHCC_R1_SC01_030_Tom_comp_v{v:02d}", 6)
    (base / "._HHCC_R1_SC01_030_Tom_comp_v06").write_bytes(b"junk")
    (base / ".DS_Store").write_bytes(b"junk")
    # Empty shot folder (no files) -> yellow case
    (root / "REEL2/SC07/HHCC_SC07_030").mkdir(parents=True)


def run_tests():
    tmp = Path(tempfile.mkdtemp())
    src = tmp / "src"; dst = tmp / "dst"
    build_tree(src)
    names = ["HHCC_SC07_010", "HHCC_SC07_020", "HHCC_SC09_0100", "HHCC_SC07_030", "HHCC_NOPE_001",
             "HHCC_R1_SC01_030"]
    matched = dkt.scan_source(src, names)

    # --- scan / prefix matching
    assert len(matched["HHCC_SC07_010"]) == 2, matched["HHCC_SC07_010"]
    assert len(matched["HHCC_SC09_0100"]) == 1
    assert matched["HHCC_NOPE_001"] == []

    # --- LOCAL analysis
    r = dkt.analyze_shot("HHCC_SC07_010", matched["HHCC_SC07_010"], dkt.MODE_LOCAL, (".exr",), True)
    assert r.found == 10, r.found                     # best variant has 10 files
    assert sorted(u.label for u in r.units) == ["PL01", "PL02"], [u.label for u in r.units]
    assert len(r.units[0].copy_files) + len(r.units[1].copy_files) == 18

    r2 = dkt.analyze_shot("HHCC_SC07_020", matched["HHCC_SC07_020"], dkt.MODE_LOCAL, (), True)
    assert r2.found == 9 and r2.missing == [5], (r2.found, r2.missing)

    r3 = dkt.analyze_shot("HHCC_SC07_030", matched["HHCC_SC07_030"], dkt.MODE_LOCAL, (), True)
    assert r3.found == 0 and r3.units and r3.units[0].found == 0

    # --- PUBLISH picks the highest version, ignores system files
    p = dkt.analyze_shot("HHCC_R1_SC01_030", matched["HHCC_R1_SC01_030"], dkt.MODE_PUBLISH,
                         (".exr",), True)
    assert p.version_text == "v06", p.version_text
    assert p.found == 6 and len(p.units[0].copy_files) == 6
    assert all("DS_Store" not in f.name and not f.name.startswith("._") for f in p.units[0].copy_files)

    # --- copy jobs keep the structure (LOCAL) and flatten (PUBLISH)
    shot = dkt.Shot("HHCC_SC07_010", 10, scan=r)
    jobs = dkt.build_jobs(shot, dkt.MODE_LOCAL, src, dst, "")
    assert all(str(d).startswith(str(dst / "REEL2/SC07")) for _, d in jobs)
    shot_p = dkt.Shot("HHCC_R1_SC01_030", 6, scan=p)
    jobs_p = dkt.build_jobs(shot_p, dkt.MODE_PUBLISH, src, dst, "261118")
    assert all(d.parent == dst / "261118" / "HHCC_R1_SC01_030_Tom_comp_v06" for _, d in jobs_p)

    # --- copy: skip mode keeps existing files, overwrite replaces them
    sample_src, sample_dst = jobs_p[0]
    ev, sev = threading.Event(), threading.Event()
    assert dkt.copy_file(sample_src, sample_dst, False, ev, sev) == "copied"
    # a short (incomplete) file is copied again, a complete one is skipped
    sample_dst.write_bytes(b"old")
    assert dkt.copy_file(sample_src, sample_dst, False, ev, sev) == "copied"
    assert sample_dst.stat().st_size == sample_src.stat().st_size
    assert dkt.copy_file(sample_src, sample_dst, False, ev, sev) == "skipped"
    sample_dst.write_bytes(b"x" * sample_src.stat().st_size)
    assert dkt.copy_file(sample_src, sample_dst, False, ev, sev) == "skipped"
    sample_dst.write_bytes(b"old")
    assert dkt.copy_file(sample_src, sample_dst, True, ev, sev) == "copied"
    assert sample_dst.stat().st_size == sample_src.stat().st_size

    # --- stop leaves no .part file behind
    stop = threading.Event(); stop.set()
    big = dst / "big.exr"
    assert dkt.copy_file(sample_src, big, True, ev, stop) == "stopped"
    assert not big.exists() and not big.with_name("big.exr.part").exists()

    # --- full worker run (sync) with skip mode, then a second run is all skipped
    plans = [(0, 10, jobs, False)]
    w = dkt.CopyWorker(plans)
    w.run()
    assert all(d.exists() for _, d in jobs), "worker did not copy all files"
    w2 = dkt.CopyWorker([(0, 10, jobs, False)])
    got = []
    w2.shot_finished.connect(lambda i, res: got.append(res))  # direct call, runs in this thread
    w2.run()
    assert got == ["done"], got

    # --- CSV loader handles ';' separator, quotes and multi-line cells
    csv_path = tmp / "shots.csv"
    csv_path.write_text('"Sequence";"Name";"Description";"Frames"\n'
                        '"R4";"HHCC_SC13_010";"Thêm sương\nkhói";"57"\n'
                        '"R4";"HHCC_SC13_0100";"x";"31"\n'
                        '"R4";"HHCC_SC13_010";"dup";"57"\n', encoding="utf-8")
    shots = dkt.load_csv(csv_path)
    assert [(s.name, s.frames) for s in shots] == [("HHCC_SC13_010", 57), ("HHCC_SC13_0100", 31)], shots

    test_naming_rules()
    test_reel_tag_and_publish()
    test_nuke_write_paste()
    test_kitsu_column_filter()
    test_prep_comp_split_and_newer_version()
    test_scan_does_not_auto_add_unrelated_shots()
    test_no_mainwindow_method_attr_collisions()
    test_tree_context_menu_no_error()
    test_quick_fetch_filters_and_ui()
    print("ALL CORE TESTS PASSED")


def test_tree_context_menu_no_error():
    import os
    from unittest import mock
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication, QMenu

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])

    captured: list[str] = []

    class _FakeMenu(QMenu):
        def exec(self, *_args, **_kwargs):
            captured.extend(a.text() for a in self.actions() if a.text())
            return None

    with mock.patch.object(dkt.MainWindow, "restore_session", return_value=False), \
         mock.patch.object(dkt.MainWindow, "save_session", return_value=None), \
         mock.patch.object(dkt.MainWindow, "_apply_kitsu_docker_sso", return_value=False), \
         mock.patch.object(dkt.MainWindow, "_start_ipc_server", return_value=None), \
         mock.patch.object(dkt.QTimer, "start", return_value=None), \
         mock.patch.object(dkt, "QMenu", _FakeMenu):
        win = dkt.MainWindow()
        try:
            # 1) Right-click on a shot row
            win.shots = [dkt.Shot(name="HHCC_SC01_010", frames=24, seq="SC01")]
            win.refresh_tree()
            item = win.tree.topLevelItem(0)
            assert item is not None
            rect = win.tree.visualItemRect(item)
            win.on_tree_context_menu(rect.center())
            assert any("Open in RV" in t for t in captured), captured
            assert any("Kitsu Notes" in t for t in captured), captured
            assert any("Check Dest Files" in t for t in captured), captured
            assert any("Remove" in t for t in captured), captured

            # 2) Right-click on empty area
            captured.clear()
            win.on_tree_context_menu(QPoint(5, 500))
            assert any("Paste" in t for t in captured), captured
            print("tree context menu regression test passed")
        finally:
            win.close()
            win.deleteLater()
            _app.processEvents()


def test_quick_fetch_filters_and_ui():
    import os
    from unittest import mock
    from PySide6.QtWidgets import QApplication
    import profile_manager

    r1 = {
        "id": "sh1",
        "name": "HHCC_SC01_010",
        "sequence": "SC01",
        "frames": 48,
        "assignees": ["Alice", "Bob"],
        "assignee_ids": ["u_alice", "u_bob"],
        "tasks": {
            "Prepare": {"status": "Approved", "status_short": "App", "assignees": ["Bob"], "assignee_ids": ["u_bob"]},
            "Compositing": {"status": "WIP", "status_short": "WIP", "assignees": ["Alice"], "assignee_ids": ["u_alice"]},
        },
    }
    r2 = {
        "id": "sh2",
        "name": "HHCC_SC01_020",
        "sequence": "SC01",
        "frames": 36,
        "assignees": ["Bob"],
        "assignee_ids": ["u_bob"],
        "tasks": {
            "Prepare": {"status": "WIP", "status_short": "WIP", "assignees": ["Bob"], "assignee_ids": ["u_bob"]},
            "Compositing": {"status": "ĐợiCheck", "status_short": "WFA", "assignees": [], "assignee_ids": []},
        },
    }
    recs = [r1, r2]

    # Scoped to Compositing + WIP + Alice -> only r1
    got = dkt.filter_kitsu_quick_records(recs, task_col="Compositing", statuses={"wip"}, assignees={"__ME__"}, me_id="u_alice")
    assert [r["id"] for r in got] == ["sh1"], got

    # Scoped to Compositing + Bob -> empty (Bob is only on Prepare in r1 and r2)
    got_bob_comp = dkt.filter_kitsu_quick_records(recs, task_col="Compositing", assignees={"Bob"})
    assert got_bob_comp == [], got_bob_comp

    # Scoped to Compositing + Unassigned -> r2
    got_un = dkt.filter_kitsu_quick_records(recs, task_col="Compositing", assignees={"__NONE__"})
    assert [r["id"] for r in got_un] == ["sh2"], got_un

    # Any Task + status WFA (short_name) -> r2
    got_wfa = dkt.filter_kitsu_quick_records(recs, task_col="", statuses={"wfa"})
    assert [r["id"] for r in got_wfa] == ["sh2"], got_wfa

    summary = dkt.format_kitsu_task_summary(r1["tasks"], preferred_task="Compositing")
    assert summary.startswith("Compos:WIP"), summary
    shots = dkt.shots_from_kitsu([r1])
    assert len(shots) == 1 and shots[0].kitsu_id == "sh1" and shots[0].kitsu_summary, shots

    pm = profile_manager.ProfileManager()
    prof = pm.create("ProjA", {"quick_fetch_task": "Compositing", "quick_fetch_statuses": ["WIP"], "quick_fetch_assignees": ["__ME__"]})
    assert prof.quick_fetch_task == "Compositing" and prof.quick_fetch_statuses == ["WIP"]

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication(["test", "-platform", "offscreen"])
    with mock.patch.object(dkt.MainWindow, "restore_session", return_value=False), \
         mock.patch.object(dkt.MainWindow, "save_session", return_value=None), \
         mock.patch.object(dkt.MainWindow, "_apply_kitsu_docker_sso", return_value=False), \
         mock.patch.object(dkt.MainWindow, "_start_ipc_server", return_value=None), \
         mock.patch.object(dkt.QTimer, "start", return_value=None):
        win = dkt.MainWindow()
        try:
            win._kitsu_client.user = {"id": "u_alice", "full_name": "Alice"}
            win._kitsu_config["project_name"] = "Demo"
            win.cmb_qf_task.setCurrentIndex(win.cmb_qf_task.findData("Compositing"))
            win.btn_qf_status.set_selected_values(["WIP"])
            win.btn_qf_assignee.set_selected_values(["__ME__"])
            win._on_quick_fetch_done(
                recs,
                [{"name": "Prepare"}, {"name": "Compositing"}],
                [{"name": "WIP"}, {"name": "ĐợiCheck"}],
                [{"full_name": "Alice"}, {"full_name": "Bob"}],
                True,
            )
            assert [s.name for s in win.shots] == ["HHCC_SC01_010"], win.shots
            assert "WIP" in win.shots[0].kitsu_summary
            print("quick fetch filter & UI test passed")
        finally:
            win.close()
            win.deleteLater()
            _app.processEvents()


def test_no_mainwindow_method_attr_collisions():
    import ast
    src_path = Path(__file__).resolve().parent.parent / "data_kitsu_tools.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"))
    mw = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "MainWindow"][0]
    methods = {n.name for n in mw.body if isinstance(n, ast.FunctionDef)}
    attrs = set()
    for n in ast.walk(mw):
        if isinstance(n, (ast.Assign, ast.AnnAssign)):
            targets = [n.target] if isinstance(n, ast.AnnAssign) else n.targets
            for t in targets:
                if isinstance(t, ast.Attribute) and isinstance(t.value, ast.Name) and t.value.id == "self":
                    attrs.add(t.attr)
    collisions = sorted(methods & attrs)
    assert not collisions, f"MainWindow method/attribute collisions: {collisions}"
    print("mainwindow collision test passed")


def test_scan_does_not_auto_add_unrelated_shots():
    tmp = Path(tempfile.mkdtemp(prefix="dkt_no_autoadd_"))
    src = tmp / "src"
    dst = tmp / "dst"
    make(src / "HHCC_SC01_010/HHCC_SC01_010_Tom_comp_v02", 3)
    make(src / "HHCC_SC99_999/HHCC_SC99_999_Tom_comp_v03", 3)
    make(dst / "HHCC_SC99_999_Tom_comp_v02", 3)

    sw = dkt.ScanWorker(["HHCC_SC01_010"], src, dkt.MODE_PUBLISH, (".exr",), True, paste_to=dst)
    got = []
    sw.finished_scan.connect(lambda entries, err: got.append((entries, err)))
    sw.run()
    assert len(got) == 1 and got[0][1] == "", got
    entries = got[0][0]
    assert [e[1] for e in entries] == ["HHCC_SC01_010"], entries
    assert all(not e[4] for e in entries), entries
    print("scan no-auto-add test passed")


def test_prep_comp_split_and_newer_version():
    tmp = Path(tempfile.mkdtemp(prefix="dkt_dept_"))
    src = tmp / "src"
    dst = tmp / "dst"
    make(src / "FILM/R4_SC13/HHCC_SC13_0100/HHCC_SC13_0100_Tom_prep_v02", 5)
    make(src / "FILM/TEASER/FILM/R4_SC13/HHCC_SC13_0100/HHCC_SC13_0100_Tom_comp_v02", 5)

    matched = dkt.scan_source(src, ["HHCC_SC13_0100"])
    split = dkt.analyze_shot_by_dept(
        "HHCC_SC13_0100", matched["HHCC_SC13_0100"], dkt.MODE_PUBLISH, (".exr",), True
    )
    assert len(split) == 2, split
    assert (split[0][0], split[0][1].version_text) == ("prep", "v02-prep"), split[0]
    assert (split[1][0], split[1][1].version_text) == ("comp", "v02-comp"), split[1]

    # Newer version on source vs destination (v02 on dst, v03 on src)
    make(dst / "HHCC_SC13_0200_Tom_comp_v02", 3)
    make(src / "FILM/R4_SC13/HHCC_SC13_0200/HHCC_SC13_0200_Tom_comp_v03", 3)
    newer = dkt.find_newer_source_shots(src, dst, "", {"HHCC_SC13_0100"})
    assert "HHCC_SC13_0200" in newer, newer
    assert "HHCC_SC13_0100" not in newer, newer

    # Same version rendered to 2 different locations -> both added & flagged red
    make(src / "DUP_A/HHCC_SC13_0300/HHCC_SC13_0300_Tom_comp_v02", 4)
    make(src / "DUP_B/HHCC_SC13_0300/HHCC_SC13_0300_Tom_comp_v02", 4)
    matched_dup = dkt.scan_source(src, ["HHCC_SC13_0300"])
    dup_entries = dkt.analyze_shot_by_dept(
        "HHCC_SC13_0300", matched_dup["HHCC_SC13_0300"], dkt.MODE_PUBLISH, (".exr",), True
    )
    assert len(dup_entries) == 2, dup_entries
    assert all(r.duplicate_warning for _, r in dup_entries), dup_entries
    assert "(dup 1/2)" in dup_entries[0][1].version_text
    assert "(dup 2/2)" in dup_entries[1][1].version_text
    s_dup = dkt.Shot("HHCC_SC13_0300", 4, scan=dup_entries[0][1])
    assert dkt.row_style(s_dup).get("color") == dkt.C_RED
    assert dkt.shot_problem(s_dup)[0] == dkt.C_RED
    print("prep/comp split & newer version test passed")


def test_kitsu_column_filter():
    r1 = {
        "name": "HHCC_SC01_010",
        "episode": "EP01",
        "sequence": "SC01",
        "assignees": ["Tom"],
        "assignee_ids": ["u1"],
        "tasks": {
            "Prepare": {"status": "Approved"},
            "Compositing": {"status": "WIP"},
            "Rendering": {"status": "ĐợiCheck"},
        },
    }
    r2 = {
        "name": "HHCC_SC01_020",
        "episode": "EP01",
        "sequence": "SC01",
        "assignees": [],
        "assignee_ids": [],
        "tasks": {
            "Prepare": {"status": "WIP"},
            "Compositing": {"status": "ĐợiCheck"},
            "Rendering": {"status": "Approved"},
        },
    }
    # OR within column (Compositing = WIP or ĐợiCheck)
    assert dkt.filter_kitsu_record(r1, comp_statuses={"WIP", "ĐợiCheck"})
    assert dkt.filter_kitsu_record(r2, comp_statuses={"WIP", "ĐợiCheck"})
    # AND across columns (Prepare=Approved AND Compositing=WIP)
    assert dkt.filter_kitsu_record(r1, prep_statuses={"Approved"}, comp_statuses={"WIP"})
    assert not dkt.filter_kitsu_record(r2, prep_statuses={"Approved"}, comp_statuses={"WIP"})
    # Assignees: __ME__ and __NONE__
    assert dkt.filter_kitsu_record(r1, assignees={"__ME__"}, me_id="u1")
    assert not dkt.filter_kitsu_record(r2, assignees={"__ME__"}, me_id="u1")
    assert dkt.filter_kitsu_record(r2, assignees={"__NONE__"})
    # Other column filter
    assert dkt.filter_kitsu_record(r1, other_col="Rendering", other_statuses={"ĐợiCheck"})
    assert not dkt.filter_kitsu_record(r2, other_col="Rendering", other_statuses={"ĐợiCheck"})
    print("kitsu column filter test passed")


def test_nuke_write_paste():
    import shot_import
    nuke_txt = '''set cut_paste_input [stack 0]
version 13.0 v6
push $cut_paste_input
Write {
channels all
file "E:/_2026/F_HHCC/FROM VFX/TRAILER_TRL/HHCC_TRL_0120/HHCC_TRL_0120_Tom_comp_v06/HHCC_TRL_0120_Tom_comp_v06.%04d.exr"
colorspace rec709
name AutoWrite1
addUserKnob {1 fileName l filepath}
fileName Y:/_2026/HoangHau/03_Production/Shots/TRAILER/TRL/0120/Renders/2dRender/Tom-comp/v08/TRL-0120_Tom-comp_v08.###.exr
}'''
    recs = shot_import.parse_nuke_write_shots(nuke_txt)
    assert len(recs) == 1, recs
    assert recs[0]["name"] == "HHCC_TRL_0120", recs[0]
    # Direct versioned folder without grandparent shot folder
    nuke_txt2 = 'Write {\n file "D:/VFX/SC05/HHCC_SC05_030_v02/HHCC_SC05_030_v02.%04d.exr"\n}'
    recs2 = shot_import.parse_nuke_write_shots(nuke_txt2)
    assert len(recs2) == 1 and recs2[0]["name"] == "HHCC_SC05_030", recs2
    # Non-nuke text should return []
    assert shot_import.parse_nuke_write_shots("HHCC_SC07_010 24") == []

    # Full AutoWrite1 node with Prism knobs & prevFileName (must pick file, extract v02 + R4_SC14 + comp)
    nuke_txt3 = '''set cut_paste_input [stack 0]
version 13.0 v6
push $cut_paste_input
Write {
 channels all
 file "E:/_2026/F_HHCC/FROM VFX/FILM/R4_SC14/HHCC_SC14_0190/HHCC_SC14_0190_Tom_comp_v02/HHCC_SC14_0190_Tom_comp_v02.%04d.exr"
 name AutoWrite1
 addUserKnob {1 fileName l filepath}
 fileName FileNotInPipeline
 addUserKnob {26 prevFileName l "previous filepath" T Y:/_2026/HoangHau/03_Production/Shots/R4/SC13/010/Renders/2dRender/Tom-comp/v04/SC13-010_Tom-comp_v04.###.exr}
}
# NODE_GRAPH_BUDDY_SMART_PASTE_DATA: {"AutoWrite1": "0:Remove1"}'''
    recs3 = shot_import.parse_nuke_write_shots(nuke_txt3)
    assert len(recs3) == 1, recs3
    assert recs3[0]["name"] == "HHCC_SC14_0190", recs3[0]
    assert recs3[0]["version"] == "v02", recs3[0]
    assert recs3[0]["seq"] == "R4_SC14", recs3[0]
    assert recs3[0]["dept"] == "comp", recs3[0]
    print("nuke write paste test passed")


def test_naming_rules():
    """Naming database rules: reel tag, zeros, letters, decimals, hyphen variants, longest match."""
    names = ["HHCC_SC07_010", "HHCC_SC07_010_PL01"]
    assert dkt.ShotIndex(names).match_folder("HHCC_SC07_010_PL01_v02") == ["HHCC_SC07_010_PL01"]
    assert dkt.ShotIndex(names).match_folder("HHCC_SC07_010_PL02") == ["HHCC_SC07_010"]
    assert dkt.ShotIndex(names).match_folder("HHCC_SC07_0100") == []
    # letters: CT_R1_01A is a different shot from CT_R1_01, and CT_R4_01_A is the same as CT_R1_01A
    assert dkt.folder_matches("CT_R4_01_A_PL01", "CT_R1_01A")
    assert not dkt.folder_matches("CT_R1_01A", "CT_R1_01")
    assert not dkt.folder_matches("CT_R1_01_B", "CT_R1_01A")
    # decimals
    assert dkt.folder_matches("MAXO_R1_0043.5_v02", "MAXO_R1_0043.5")
    assert not dkt.folder_matches("MAXO_R1_0043.5", "MAXO_R1_0043")
    # hyphen variants: 010-add02 is its own shot, 010 alone must not take it
    hy = dkt.ShotIndex(["R1_SC03_010", "R1_SC03_010-add02"])
    assert hy.match_folder("R1_SC03_010-add02") == ["R1_SC03_010-add02"]
    assert hy.match_folder("R1_SC03_010") == ["R1_SC03_010"]
    # unpadded numbers
    assert dkt.folder_matches("THO_R1_100_PL02", "THO_R1_0100") is True
    # labels for the Version column
    assert dkt.unit_label(Path("HHCC_SC07_010-add02")) == "add02"
    assert dkt.unit_label(Path("HHCC_SC07_010_PL02")) == "PL02"
    assert dkt.unit_label(Path("HHCC_SC07_010_Tom_comp_v03")) == "v03"
    # frames missing: no mismatch colour, count still shown
    assert dkt.unit_style(3, None) == {}
    assert dkt.frames_text(None) == "?"

    tmp = Path(tempfile.mkdtemp())
    csv_path = tmp / "a_o.csv"
    csv_path.write_text('"Sequence";"Name";"Description"\n"R1_SC03";"010";""\n'
                        '"R1_SC03";"010-add02";""\n"SKIN_R3";"R3_skin_01";""\n',
                        encoding="utf-8")
    shots = dkt.load_csv(csv_path)
    assert [(s.name, s.seq, s.frames) for s in shots] == [
        ("R1_SC03_010", "R1_SC03", None),
        ("R1_SC03_010-add02", "R1_SC03", None),
        ("R3_skin_01", "SKIN_R3", None)], shots

    csv2 = tmp / "chuyen_tinh.csv"
    csv2.write_text('"Sequence";"Name";"FRAME"\n"REEL01";"CT_R1_01A";"26"\n', encoding="utf-8")
    shots2 = dkt.load_csv(csv2)
    assert [(s.name, s.seq, s.frames) for s in shots2] == [("CT_R1_01A", "REEL01", 26)]

    # find_first_folder respects the longest-match rule when all shots are passed
    src = tmp / "src"
    make(src / "R1_SC07/HHCC_SC07_010_PL01", 2)
    make(src / "R1_SC07/HHCC_SC07_010", 2)
    got = dkt.find_first_folder(src, "HHCC_SC07_010", names)
    assert got is not None and got.name == "HHCC_SC07_010", got
    assert dkt.find_first_folder(src, "HHCC_SC07_010", ["HHCC_SC07_010"]) is not None


def test_reel_tag_and_publish():
    """Folders like HHCC_R1_SC04_020_Tom_comp_v03 must match the CSV name HHCC_SC04_020."""
    tmp = Path(tempfile.mkdtemp())
    src = tmp / "src"
    base = src / "FILM/TEASER/FILM/R1_SC04"
    for v in (1, 2, 3):
        make(base / "HHCC_R1_SC04_020" / f"HHCC_R1_SC04_020_Tom_comp_v{v:02d}", 5)
    make(base / "HHCC_SC04_010" / "HHCC_SC04_010_Tom_comp_v01", 4)
    names = ["HHCC_SC04_020", "HHCC_SC04_010", "HHCC_SC04_0200"]
    matched = dkt.scan_source(src, names)
    assert len(matched["HHCC_SC04_020"]) == 4, matched["HHCC_SC04_020"]
    assert matched["HHCC_SC04_0200"] == []          # longer shot number must not match
    assert dkt.folder_matches("HHCC_R1_SC04_020_Tom_comp_v03", "HHCC_SC04_020")
    assert not dkt.folder_matches("HHCC_R1_SC04_0200", "HHCC_SC04_020")

    r = dkt.analyze_shot("HHCC_SC04_020", matched["HHCC_SC04_020"], dkt.MODE_PUBLISH, (".exr",), True)
    assert r.version_text == "v03" and r.found == 5, (r.version_text, r.found)
    assert r.units[0].path.name == "HHCC_R1_SC04_020_Tom_comp_v03"
    shot = dkt.Shot("HHCC_SC04_020", 5, scan=r)
    jobs = dkt.build_jobs(shot, dkt.MODE_PUBLISH, src, tmp / "dst", "261118")
    assert all(d.parent == tmp / "dst/261118/HHCC_R1_SC04_020_Tom_comp_v03" for _, d in jobs)

    r2 = dkt.analyze_shot("HHCC_SC04_010", matched["HHCC_SC04_010"], dkt.MODE_PUBLISH, (".exr",), True)
    assert r2.version_text == "v01" and r2.found == 4
    print("reel tag test passed")


if __name__ == "__main__":
    run_tests()
