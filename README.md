# Data Kitsu Tools

**English** | [Tiếng Việt](README.vi.md)

> Original idea: take the shot CSV from Kitsu, pick the shots, and sync their data from the network to local, and the reverse way for publish.

A tool that copies shot data for a Kitsu pipeline. It reads the shot list from a CSV exported from Kitsu, finds the shot folders (including sub folders), checks the frame counts, and copies them to the destination while keeping the source folder structure. Setup is simple, and it runs on **Windows, macOS and Linux**.

![Data Kitsu Tools](assets/screenshot.png)

## Features

- **Read Kitsu CSV**: drag and drop, or click the *DROP CSV FILE* box, to load the shot list (the `Name` and `Frames` columns).
  Supports `;` or `,` separators, UTF-8, cp1258 (Vietnamese) and UTF-16.
- **Shots List**: shows NO, NAME, VERSION, FRAMES, STATUS. You can drag more shot folders or CSV files into the list while a copy is running.
  - Buttons under the list: **CLEAR** (empty the list), **ADD** (add a shot folder or type a shot name), **REMOVE** (remove the selected shots; Delete key works too).
  - Right-click a shot: **Open in Explorer**, **Copy path**, **Remove**.
- **Scan before copying**:
  - Finds the shot folders by name at any depth under COPY FROM.
  - Compares the real frame count with the Frames column. If they differ, the row turns red and the shot is skipped.
  - No files found: the row is yellow.
  - Hover over STATUS to see which frames are missing.
- **LOCAL**: copies shot folders and their variants (`PL01`, `PL02`, `PL03`...) and keeps the source folder structure. Variants appear as a tree you can collapse or expand, like in Explorer.
- **PUBLISH**: picks the highest version (`_v01` … `_v06` → `v06`) and copies it to `PASTE TO/<YYMMDD>/<folder name>`. Optional *MAKE DAILIES FOLDER* option.
- **File types filter**: EXR, DPX, MOV, TIF/TIFF, PNG, JPG (depends on the mode).
- **COPY MODE**: *SKIP* (keep existing files) or *OVERWRITE*. Optional skip of system files (`.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`).
- **START / PAUSE / STOP**: pause and resume are supported. On STOP, the file being copied is deleted and that shot is copied again with overwrite on the next START.
- **No half-written files**: data is written to `<name>.part` and renamed only when the copy is complete.
- **Progress**: an overall progress bar, and each shot's status changes colour as it goes.

### Status colours

| Colour | Meaning |
|---|---|
| Bold red | Frame count does not match the Frames column (shot is skipped) |
| Yellow | No files found after scan |
| Bold blue | Copying |
| Grey, italic, struck through | Copy finished |
| Orange | Stopped halfway (will overwrite on the next run) |

## Installation

Requirements: **Python 3.9 or newer** and **PySide6**.

The easiest way is to run the launcher. It checks Python, installs PySide6 if it is missing, and opens the app:

| OS | How to run |
|---|---|
| Windows | Double-click `run.cmd` (or `run.cmd --check` to only run the checks) |
| macOS | Double-click `run.command` (first time: right-click > Open, and `chmod +x run.command` if needed) |
| Linux | `./run.sh` (or `./run.sh --check`) |

Manual install if you prefer:

```bash
# Windows (PowerShell)
py -m pip install -r requirements.txt
py data_kitsu_tools.py

# macOS / Linux
python3 -m pip install -r requirements.txt
python3 data_kitsu_tools.py
```

## Quick start

1. Load the CSV with the *DROP CSV FILE* box.
2. Enter *COPY FROM* (source) and *PASTE TO* (destination). You can drag folders in from Explorer / Finder.
3. Click **LOCAL** or **PUBLISH** to scan. Check the colours and the STATUS column.
4. Click **START**, confirm, then follow the progress in the list and the log.

## Technical details

- Language: **Python 3** with a **Qt (PySide6)** GUI.
- Copies in 8 MB chunks, 4 files in parallel per shot, on a worker thread so the GUI does not freeze.
- Cache: no custom RAM cache, because the disk or network is the bottleneck. The OS already has a page cache; the app uses large buffers and parallel copies to make use of it.
- Paths use `pathlib`, so it works with `W:\...` on Windows and with `/Volumes/...` or `/mnt/...` on macOS and Linux.

### Compatibility

| OS | Status |
|---|---|
| Windows 10 / 11 | Supported (network drives and drive letters such as W: and E:) |
| macOS 12+ | Supported; ignores `._*` and `.DS_Store` files |
| Linux | Logic and GUI tested |

## Changelog

## My Modification update

- [26-12-16]
  - **Version 2.17:**
    - **Shot-Ordered Pipelined Copy & Immediate Per-Shot Kitsu Publish (`copy_engine.rs`, `lib.rs`):** replaced unordered Rayon work-stealing with a shot-ordered `AtomicUsize` work queue (`Shot 1 → Shot 2 → ... → Shot N` with automatic multi-thread tail spillover), emitting `shot-copy-done` immediately per shot and streaming Kitsu status + preview updates concurrently as each shot finishes without waiting for the entire queue.
    - **JPG Comment Attachment vs MP4 Publish Revision (`kitsu_client.rs`):** added `add_comment_attachment()` (`POST actions/tasks/{task_id}/comments/{comment_id}/add-attachment`) so JPG/image previews attach directly to the Kitsu comment alongside the destination path, while MP4 previews continue publishing as official Revisions.
    - **Full 8-Bit & 16-Bit Sound Parity (`rust/ui/assets/sfx_16bit/`, `app.js`):** copied all 6 bundled 16-bit MP3 clips, restored all 6 synthesized 8-bit chiptune melodies (`scan`, `start`, `pause`, `stop`, `done`, `clear`) on a single reusable `AudioContext`, wired all 6 triggers, and added a **`Test`** button in Settings.
  - **Version 2.16:**
    - **Deep Subfolder Scanning & `ShotIndex` Parity (`scanner.rs`, `lib.rs`):** ported Python's `name_tokens()` + `ShotIndex` into Rust (`_` / `-` / space tokenization, leading-zero normalization, optional reel tag, longest-match tie-breaker) and removed the `max_depth(3)` / `max_depth(4)` caps in `compute_path_previews()` and `run_radar()`. Shots in nested paths (e.g. `FROM VFX/FILM/R4_SC14/HHCC_SC14_090/HHCC_SC14_090_Tom_comp_v03`) now match cleanly even when named `HHCC_SC14_090_Tom-comp`.
    - **IPC `output_path` Parsing & Kitsu `ShotIndex` Fallback:** `start_ipc_server()` now parses `output_path` via `parse_nuke_write_shots()` (matching Python's `add_external_shots()`), and `kitsu_sync_shots()` / `publish_shots_to_kitsu()` fall back to `ShotIndex` matching.
    - **Persistent Kitsu Session & All Settings (`profile_manager.rs`, `lib.rs`, `app.js`):** saved `kitsu_token`, `kitsu_refresh_token`, `kitsu_user_id`, `kitsu_user_name`, and `kitsu_email` in `session.json` + restored them in `get_initial_state()` so Kitsu no longer logs out between launches; increased `probe_sso_session()` timeout to `900ms` and flushed session on `beforeunload`.

- [26-12-15]
  - **Version 2.15:**
    - **Rust Performance Turbocharge (`copy_engine.rs`, `scanner.rs`, `kitsu_client.rs`, `media_bridge.rs`, `app.js`):** upgraded I/O buffer to thread-local reusable `4 MB` (`IO_BUF`), implemented **Read-Once Write-Twice Mirror** (halving source NAS reads), pre-created destination directories once, replaced per-thread rate throttling with a shared `GlobalRateLimiter`, batched destination `read_dir` checks, replaced PowerShell disk-free spawn with native Win32 `GetDiskFreeSpaceExW`, parallelized Kitsu API fetches via `tokio::join!` and 2-worker concurrent `publish_shots_to_kitsu` with `-apply_trc iec61966_2_1` EXR color accuracy, optimized `renderShots()` via `DocumentFragment` + `syncRowSelection()`, and added **`RUN_RUST_RELEASE.bat`**.
    - **New Rust Features & UI Polish:** bold high-contrast **`SCAN`** & **`START`** buttons, live **Per-Shot `%`**, **ETA (`~MM:SS left`)**, **`RETRY FAILED (N)`**, **Prep/Comp Auto-Split** + **Duplicate Path Guard** (`Resolve Duplicate Version Paths...`), native `notify` **Watch Folder**, **Local TCP IPC Server** (`.ipc_port.json`), full Nuke `Write` `dept`/`hint_version` extraction, and **`EXPORT CSV`** Delivery Manifest.
  - **Version 2.14:**
    - **Full Rust + Tauri v2 Port (`rust/`):** Added complete Rust rewrite alongside the Python codebase featuring Score Studio Pro Dark UI, live `~/.kitsu_docker/shared_theme.json` sync, `DATA SYNC` (`#00FFA6`) icon, `QGroupBox`-style border legends, hover tooltips across all controls and menus, and `RUN_RUST_DEV.bat`.
    - **Full Kitsu Integration (`kitsu_client.rs`):** SSO auto-connect (`KITSU DOCKER`), Email/Password/2FA/API Token login + automatic token refresh, `Quick Fetch` bar, 4-column faceted `Kitsu Browser` (`PREPARE` / `COMPOSITING` / `ASSIGNATIONS` / `OTHER COLUMNS`, presets, thumbnails), `Sync Kitsu`, `Kitsu Notes`, `Batch Update`, `Update Kitsu Now`, and post-copy automatic `2B. Kitsu Publish` with FFmpeg MP4/slate & frame-1 JPG fallback.
    - **Workflow, QC & Transfer Parity (`copy_engine.rs`, `shot_import.rs`, `qc_inspector.py` -> `qc_inspector.rs`, `media_bridge.rs`):** Atomic `.part` parallel copy with `CRC32`/`XXHash64`/`BLAKE2b`/`SHA256`, `Force copy`, `Strict fsync`, `Check Dest Files`, OpenRV multi-shot playlist & `-wipe` compare, QuickLook (`Space`), live temporary `COPY FROM`/`PASTE TO` path previews, CSV/Excel/Nuke Write/Image OCR (Gemini Vision + WinRT + Tesseract), 3-tab `Settings`, 2-tab `Info` (`About me` + Binance QR + `Change log`), and full `Last Session` persistence.

- [26-12-14]
  - **Version 2.13:** Updated external shot source references from `JKrender+` to `RENDER+` in `data_kitsu_tools.py` and `openrv_bridge.py`.
  - **Version 2.12:**
    - **Enhanced Nuke Write Node Import (`Ctrl+V`, Drag-and-Drop Text, `.nk` Files):** `parse_nuke_write_shots()` now extracts shot name, `version` (`v02`), `seq` (`R4_SC14`), and `dept` (`comp`/`prep`) from `Write`/`AutoWrite`/`DeepWrite`/`SmartWrite` nodes (with Prism `fileName` fallback); fixed `paste_from_clipboard()` ignoring `Ctrl+V` when focus is on a read-only `log_view` or pasting Nuke script text into a `QLineEdit`; displays `hint_version` immediately in the `VERSION` column before `SCAN`.

- [26-12-13]
  - **Version 2.11:**
    - **Silent MP4/JPG Publish (No CMD Window Flash):** added `_silent_subprocess_kwargs()` (`CREATE_NO_WINDOW`, `STARTF_USESHOWWINDOW` + `SW_HIDE`, and `stdin=DEVNULL`) in `shot_import.py` across `ffmpeg` preview encoding, frame-1 JPG capture, and OCR subprocess calls.
    - **In-App MP4 Publish Logging:** added `log_cb` diagnostics in `render_preview_mp4()` / `capture_first_frame_jpg()` and wired `KitsuPublishWorker.progress` to `MainWindow.log()` so queued publishes, silent encode timing/KB size, burn-in fallbacks, JPG fallbacks, and ffmpeg errors are logged directly in the app Log Panel (`run_logs/app.log`).

- [26-12-27]
  - **Version 2.20:**
    - **AppVault (`/zip`) Updater & Rollback (`appvault.rs`):** HMAC-SHA256 signed manifest check against `https://thomasvfx.duckdns.org/DATA/api/v1/manifest` (with GitHub fallback), SHA-256 verification helper, `.backups/` executable backup, and `rollback_app_update` command.
    - **Crash-Safe Transfer Journal & Topology Auto-Threads (`copy_engine.rs`):** added `transfer_journal.jsonl` append/read history (`get_transfer_history`), plus drive topology-aware `recommended_auto_threads` (same disk = `3`, network UNC = `6`, distinct NVMe/SSD = `6–12`).
    - **Cross-Platform Parity & CI Fix:** added macOS (`open -R`) and Linux (`xdg-open`) support to `open_in_explorer`, Unix `df -kP` support to `get_free_space_bytes`, upgraded `actions/checkout@v5` in `release.yml`, and versioned portable binary filenames (`DataKitsuTools-<ver>-windows-x64-portable.exe`).
    - **Rich QuickLook, Pre-Publish QC Diff & Comment Templates:** added `ffprobe` metadata probe + 3-frame contact sheet (`First / Middle / Last`), `compare_prev_version_anomaly` (flags frame-count drift & >35% avg frame-size drop), and per-profile `kitsu_comment_template`.
    - **Expanded PersonalAgent Orchestration:** added `GET /profiles` and `POST /profiles/switch` (`dry_run=true` + `state_hash` guard) to `agent_bridge.rs` and `kdt_list_profiles` / `kdt_switch_profile` to the hot-reload Drop-in Plugin.
  - **Version 2.19:**
    - **PersonalAgent Integration (`agent_bridge.rs` + Drop-in Plugin):** added token-authenticated local HTTP bridge (`127.0.0.1:0`, constant-time `X-Agent-Token`, zero `exec`/shell endpoints), `dry_run=true` default write contract with `state_hash` TOCTOU guard and `session.json.bak` auto-backup, async job lifecycle (`submit -> job_id -> status / cancel / log_tail`), and hot-reloadable Drop-in Plugin (`kitsu_data_tools`) with live `/health` discovery.
    - **Port & Concurrency Hardening:** shared single-flight `scan_active` / `transfer_active` / `transfer_ctrl` locks between UI and Agent (returning `409 Conflict` when busy), added 5s TCP timeouts and connection `Semaphore` caps on both `agent_bridge` and `ipc_server`, bounded job store eviction (50 max), automatic `instances.json` stale pruning + exit deregistration, and loop-free `agent-session-updated` UI sync + `watch-folder-changed` guard.
    - **Full `.mov`/`.mp4` Support & Live Telemetry Charts:** fixed `.mov`/`.mp4` drag-and-drop, path pasting, deep folder standalone file scanning, `MOV Ready` QC status, `Force copy -> Copied` auto-reset, live `Active Time` / `Transfer Rate` sparkline cards, and optional **HyperGlass (`#hg`)** theme in Settings (`Appearance`).

- [26-12-07]
  - **Version 2.8.1:**
    - **Sunken Inputs & Live Global Theme Sync:** recessed `bg_input` (`#111216`) styling for `COPY FROM`, `PASTE TO`, `Filter shots...`, and all input fields; fixed `QLabel`/`QCheckBox` transparent background inside `QGroupBox`; attached `QFileSystemWatcher` on `~/.kitsu_docker/shared_theme.json` for live color updates from `KITSU DOCKER`.
  - **Version 2.8.0:**
    - **Score Studio (Pro Dark) UI Redesign:** upgraded `apply_dark_theme()` in `data_kitsu_tools.py` with a full Score Studio Pro Dark stylesheet & palette (`#18191D` canvas, `#202227` panels, `#23262D` inputs, `#2E3138` hairline borders, `#F3C669` Warm Gold active pills/focus, `#0A84FF` selection, `#49C5B6` dashed drop-hover, and slim `6px` scrollbars).

- [26-12-09]
  - **Version 2.10:**
    - **Quick Fetch Shot bar on Main UI (`SHOTS LIST`):** added a 1-line Quick Fetch bar (`Task`, multi-select `Status`, searchable multi-select `Assign` with `Assigned to Me` / `Unassigned`, **`⚡ Fetch`**, **`+ Add`**, and **`↻`**) directly above `SHOTS LIST` to load and filter Kitsu shots into the list without opening the full Kitsu dialog (keeping `SCAN` and `START` separate).
    - **Task-scoped filtering & persistence:** added `filter_kitsu_quick_records()`, `format_kitsu_task_summary()` (populates `KITSU` column immediately on fetch), `KitsuQuickFetchWorker`, and saved filter state in both `session.json` and `ProjectProfile`.
- [26-12-08]
  - **Version 2.9.1:** reduced `QCheckBox::indicator` size by 30% (`16px` → `11px`) for a cleaner compact fit.
  - **Version 2.9:**
    - **High-contrast Checkbox UI:** styled `QCheckBox::indicator` across the entire app to match the dark recessed path input boxes (`bg_input` + strong border) with a crisp white checkmark (`assets/checkbox_check.png`) when checked.
- [26-12-07]
  - **Version 2.8:**
    - **Fixed missing right-click context menu in `SHOTS LIST`:** moved `can_kitsu` initialization before `act_kitsu_notes` in `MainWindow.on_tree_context_menu()` (resolving `UnboundLocalError`), and added `test_tree_context_menu_no_error()` regression test in `tests/test_core.py`.
- [26-12-05]
  - **Version 2.7.2:**
    - **Project Profiles & 2-Way Kitsu Auto-Switch (`profile_manager.py`):** added the **`PROFILE:`** bar (`ComboBox`, `Save`, `+ New`, `Del`) above `1. Source & Destination`. Selecting a Kitsu project automatically switches to its linked profile (paths, Mirror, Dailies, Deep QC, Kitsu targets, threads), and selecting a profile switches all paths and Kitsu project context. Migrates legacy `_project_presets` automatically.
    - **Deep Kitsu Integration:** added `KITSU` status column (`COL_KITSU`) + **`Sync Kitsu`** button to match local/dropped shots to Kitsu IDs, fill missing frame counts, and show task statuses; added **`Kitsu Notes & Quick Status...`** (`KitsuNotesDialog`) to read comments, change status, and reply; added **Smart Dept Match** (`prep` → `Prepare`, `comp` → `Compositing` + `Rendering`); added `get_task_comments()` & `update_shot_task()` to `kitsu_client.py`.
    - **Simpler Check & Copy Workflows (with `SCAN` & `START` kept separate):** added **`Check Dest Files`** (`DestCheckDialog`), right-click **`Use This Path (Remove Other Dup)`** for `(dup 1/N)` shots, and optional Settings toggles for `Auto-Scan on Add/Paste/Drop`, `Quick Start (Skip Confirm)`, and `Smart Dept Match`.
  - **Version 2.7.1:** fixed `START` / `DRY RUN` copy not launching (`TypeError: 'str' object is not callable` caused by `self._mirror_to` attribute/method name collision — renamed helper method to `_mirror_path()`) and added an AST collision guard in `tests/test_core.py`.
  - **Version 2.7:**
    - **Fixed `KITSU...` button crash:** updated `_save_current_project_preset()` and `_apply_project_preset()` to use the new Settings state (`_watch_folder`, `_auto_publish_ipc`, `_mirror_enabled`, `_mirror_to`) instead of removed main-window checkboxes.
    - **Fixed unexpected shots added on `SCAN`:** `SCAN` now strictly scans only the shots in `SHOTS LIST` (`auto_discover_newer=False` by default) instead of auto-importing unrelated shots from disk; added **`Discover Newer Shots from Disk...`** under `ADD ▾` and `Ctrl+K` for on-demand discovery.
- [26-12-04]
  - **Version 2.6.4:**
    - **OpenRV Integration (`openrv_bridge.py`):** double-click any shot or right-click **`Open in RV`** (supports multi-shot playlists) and **`Compare in RV (Wipe Source vs Dest)`** (`-wipe`) to launch OpenRV directly.
    - **Gear Settings (`⚙`) & Clean 3-Tier Layout:** added the **`⚙`** Settings button next to `INFO` (`SettingsDialog` with OpenRV, Copy Engine/Bandwidth/Mirror, and Audio/Automation/OCR tabs) and redesigned the main window into a clean 3-tier workflow (`1. Source & Destination` → `2. Scan & Kitsu Publish` → `3. Transfer & Actions`).
    - **God-Tier Additions:** added **Live Bandwidth Throttler** (`copy_engine.py`), **Live Disk Free-Space Gauge** under `PASTE TO`, **QuickLook Preview (`Space`)**, and **Move to Top (Priority)** queue reordering.
  - **Version 2.6.3:**
    - **Duplicate same-version location detection:** when `SCAN` finds the same highest `_vNN` in 2+ different source paths (possible accidental render to wrong folder), all locations are now added to `SHOTS LIST`, labeled `(dup 1/N)`, highlighted **red** (`duplicate_warning`), and held for review until `Force copy` or cleanup.
  - **Version 2.6.2:**
    - **Auto-split `prep` + `comp` tasks & auto-add newer versions on `SCAN`:** when a shot has both `prep` and `comp` folders (even with identical `_vNN` numbers), `SCAN` now splits it into two tracked tasks (`vNN-prep` and `vNN-comp`) instead of skipping `comp`. Also automatically detects shots with a newer version on `COPY FROM` than `PASTE TO`, adding them to `SHOTS LIST` and re-enabling `done` shots for copy.
  - **Version 2.6.1:**
    - **Full Studio Pipeline Suite (Tiers 1–4):**
      - **Batch Kitsu Actions:** added `Batch Kitsu...` inside `KitsuDialog` and multi-shot `Update Kitsu Now (N)` in the main context menu.
      - **Deep Frame/Header QC & Smart Version Compare (`qc_inspector.py`):** added `DEEP QC` scan mode (magic-header validation for EXR/DPX/MOV/PNG/JPG/TIF, 0-byte & missing-frame detection) and automatic previous-version frame-count diff warnings.
      - **Auto-Slate Burn-in MP4:** added `BURN-IN SLATE` option to overlay shot name, version, and frame counter onto Kitsu MP4 previews.
      - **Multi-Destination Mirror, Watch Folder & Hands-free Auto-Publish:** added `MIRROR TO` (single-read dual-write + verify in `copy_engine.py`), `WATCH` 5s folder polling, and `AUTO-PUBLISH IPC` for zero-touch `JKrender+` publishing.
      - **Dry-Run Simulation, Command Palette (`Ctrl+K`) & Studio Health Radar (`studio_dialogs.py`):** added `DRY RUN` preview dialog, `Ctrl+K` quick command & shot jumper, and `RADAR` throughput/readiness dashboard.
  - **Version 2.6:**
    - **Visual Column Filter Matrix (`KitsuDialog`):** replaced the filter dropdowns with side-by-side visual columns (**PREPARE**, **COMPOSITING**, **ASSIGNATIONS**, **OTHER COLUMNS**) featuring clickable multi-select status pills with live shot counts, color-coded accents, per-column `All` reset, `Showing X / Y shots` counter, `Clear Filters`, and **Saved Filter Presets**.
- [26-12-03]
  - **Version 2.5.1:** fixed duplicate `else:` `SyntaxError` in `MainWindow.__init__`, included Kitsu Docker SSO support, and ignored runtime `.ipc_port.json` in git.
  - **Version 2.5:** fixed `add_external_shots` fallback parsing of `output_path` via `parse_nuke_write_shots`, and fixed `JKrender+` Publish auto-launch when Data Kitsu Tools is closed (supports WindowsApps Python, `.venv`, and strips Nuke `PYTHONHOME`/`QT_*` env vars).
- [26-12-02]
  - **Version 2.4:**
    - **Live selected-shot path preview:** selecting any shot (or variant row) in `SHOTS LIST` dynamically updates the `COPY FROM` and `PASTE TO` preview paths to reflect that shot.
    - **Kitsu `Prepare` column & `Approved` status:** added a `Prepare` target checkbox row above `Compositing` and included `Approved` in all Kitsu publish status dropdowns (saved per session and per Kitsu project preset).
- [26-11-30]
  - **Version 2.3.3:** added a bold **Paste** action to the `SHOTS LIST` right-click context menu (including empty-area right-click) to import any supported clipboard data (Nuke `Write` nodes, folders, tables, text, or screenshots).
  - **Version 2.3.2:** pasting a Nuke `Write` node for a shot already in `SHOTS LIST` now automatically refreshes that shot's status (`refresh_shots_status`) so it is ready to copy again.
  - **Version 2.3.1:** added **Nuke Write node paste (`Ctrl+V`)** support (`parse_nuke_write_shots` in `shot_import.py`) to extract shot names directly from `file "..."` knobs and append them to `SHOTS LIST` (auto-counting frames and filling `COPY FROM` if available).
  - **Version 2.3:** added **Refresh Status** at the top of the shot list right-click context menu (supporting single and multi-selection) to reset completed/struck-through or copied shots so they can be copied again.
- [26-11-27]
  - **Version 2.2:**
    - **Resilient multi-tasking Copy Engine (`copy_engine.py`):** upgraded the file transfer core with drive topology detection (`same_disk` / `distinct_disks` / `network`), bounded `DynamicBufferPool`, Windows extended-length path (`\\?\` & `\\?\UNC\`) support, NTFS/POSIX preallocation, overlapped async reader/writer pipeline for large files (`>= 32 MB`), and cross-shot sliding-window scheduling.
    - **Error recovery, Checksum Verify & Crash-Safe Journal:** added automatic exponential-backoff retries for transient file locks, `ReconnectBarrier` auto-wait when network/USB drives drop, optional post-copy checksum verification (`CRC32`, `BLAKE2b`, `SHA256`), `RETRY FAILED` action button, 100ms throttled progress/ETA UI snapshots, and append-only `transfer_journal.jsonl`.
- [26-11-25]
  - **Version 2.10:**
    - **Publish Revision & multi-column Kitsu updates:** switched Kitsu preview uploads from comment attachments to official **Publish Revision** (`add-preview` + `set-main-preview`, supporting MP4 preview via `ffmpeg` or frame-1 JPG), added selectable department/status target rows (`Compositing → ĐợiCheck` and `Rendering → ĐợiCheck` with individual enable checkboxes), and added **Update Kitsu Now** in the shot context menu.
    - **Explorer drag-and-drop & project presets:** restored saved Kitsu sessions on startup, auto-matched dropped Explorer folders (including versioned/reel-tagged names) to Kitsu shots via `ShotIndex`, and saved per-project Kitsu presets (`COPY FROM`, `PASTE TO`, file types, and target columns).
    - **Unified SCAN UI & flexible layout:** merged `LOCAL`/`PUBLISH` into **SCAN** + **Consitant path**, added the `⇅` path swap button, resizable splitters and columns, `Source`/`Destination` hover tooltips, **Open Source** / **Open Destination** context menu, main shot-list filter bar (`All`/`Ready`/`Mismatch`/`Missing`/`Done`), near-miss/parent folder hints + **Use suggested folder**, **8-bit / 16-bit SFX** with volume slider, **RapidOCR / Gemini Vision** OCR + `Ctrl+V` column picker, and instant startup (repair-on-error launcher).
- [26-11-20]
  - **Version 2.0.0:**
    - **Direct Kitsu integration (`KITSU...`):** connect to a Kitsu server via Email/Password (with optional 2FA) or API Token, browse Projects, Episodes, Sequences, and fetch shots directly into the shot list without exporting a CSV first.
    - **Task & assignment filters:** filter fetched Kitsu shots by **Assignations**, **Prepare**, **Compositing**, and any other project task column/status, plus live text search.
    - **Auto-update Kitsu on PUBLISH (`UPDATE KITSU (ĐợiCheck)`):** after a shot finishes publishing, automatically change its `Compositing` task status to `ĐợiCheck`, post a comment containing the destination path, and capture frame 1 as a `.jpg` attachment.
    - **Excel & Image OCR shot-list import:** drag and drop or browse `.xlsx` / `.xlsm` / `.xls` spreadsheets and `.png` / `.jpg` screenshots to automatically extract shot names, sequences, and frame counts (supports `start-end` ranges, `start`/`end` columns, `Scene`/`Phase` section headers, and varied naming conventions).
- [26-11-19]
  - **Version 1.23:** each row of the recent-path list turns blue while the mouse is over it.
  - **Version 1.22:** the ▾ buttons next to the COPY FROM and PASTE TO "..." buttons are removed. The recent-path list opens by clicking the field. A path box is highlighted in blue while a folder is dragged over it.
  - **Version 1.21:** **CLEAR** also clears the log view. The confirmation asks for both the shot list and the log, or only the log when the list is empty. The app log file on disk is not touched.
  - **Version 1.20:** the shot names are matched with a naming database built from the Kitsu CSV files. The rules: the reel tag (R1, R2...) is optional, leading zeros do not matter (`010` = `10`), but `050` and `0050` are kept apart when both exist, letters (`01A`, `01_A`), decimals (`0043.5`) and hyphen variants (`010-add02`) are recognised, and when several shots fit a folder the longest name wins (`_PL01` beats the plain shot). A folder with no reel tag only matches when that shot number is unique in the CSV.
  - **Seq column:** the SHOTS LIST has a **SEQ** column between NO and NAME, filled from the CSV *Sequence* column. A Name that is only a number (`010`) takes the Sequence as prefix (`R1_SC03` -> `R1_SC03_010`).
  - **Frames:** the CSV *Frames* column can also be named *FRAME*. A CSV without a Frames column is accepted: the FRAMES cell shows `?` and any file count is accepted.
  - **Path history:** clicking COPY FROM or PASTE TO opens the recent-path list at once, like Explorer's address bar. Typing filters the list, Esc closes it. The ▾ button does the same.
  - **Version 1.19:** the automatic update check on launch is removed. The launchers now only check Python and PySide6.
  - **Update check:** the INFO window has a *Check for update* button. It compares with the version on GitHub and can update the app files. Restart the app after an update.
  - **Change log:** the INFO window has two tabs: *About me* (contacts, donation QR, wallet and update check) and *Change log* (this section of README.md).
- [26-11-18]
  - **Version 1.18:** the run records and app log go to the `run_logs/` folder inside the project, so they are easy to clean up (the folder is git-ignored). If that folder cannot be written, they go to the per-user data folder instead.
  - **Version 1.17:** the app keeps records for later analysis, in its data folder (*Open log folder* in the INFO window): `logs/app.log` (every log line, rotating), `history.csv` (one line per run: duration, speed, threads, errors, buffer size, paths), and `runs/<time>/` with `samples.csv` (every second: MB/s, active time, files, threads), `files.csv` (every file: size, seconds, MB/s, result, error) and `summary.json`. The last 100 run folders are kept.
  - **Version 1.16:** before a copy starts, the app checks the destination (writable, enough free space, shows the space needed) and warns about empty source files, paths longer than 250 characters, and unfinished `.part` files. Blocks the copy when there is not enough space. An existing file is now skipped only when its size matches; a short file is copied again. Files are flushed to disk before they are renamed. New **THREADS / SHOT** setting (1-16, default 4) for network drives.
  - **Version 1.15:** yellow and red shots write their log lines (reason and path) in yellow or red, so they are easy to follow.
  - **Version 1.14:** the About button is now **INFO**, placed right of CLEAR. The About window shows the role (VFX Compositor), the BSC wallet address with a **Copy** button (it changes to *Copied*). COPY FROM and PASTE TO have a ▾ button listing the last 10 paths, shared by both fields and saved with the session.
  - **Version 1.13:** the window title shows the author (`Data Kitsu Tools 1.13 by Thomas Thinh Vu`). New **ABOUT ME** button (bottom right) opens a window with the contact links (ArtStation, LinkedIn, Facebook, Gmail) and the donation QR code, large enough to scan.
  - **Version 1.12:** two live readouts beside ADD / REMOVE / CLEAR show the **active time** (% of time disk I/O is running) and the **transfer rate** (MB/s), with a 60-second graph. A shot whose files already exist on the destination is yellow, shows the version found there with `-copied` (e.g. `v02-copied`) and is skipped unless OVERWRITE or Force copy is on. Yellow and red shots now log the reason and the path, and their tooltip gives the same reason.
  - **Version 1.11:** a shot marked **Force copy** shows in the normal colour instead of red.
  - **Version 1.10:** right-click a shot and choose **Force copy** to copy a shot whose frame count differs from the expected count. Its existing files are overwritten. Untick it to go back to skipping the shot.
  - **Version 1.09:** settings, the shot list (with done/partial state) and the log are saved on exit and every 20 seconds, and restored on the next start. A shot that was mid-copy when the app closed comes back as partial and is re-copied with overwrite.
  - **Version 1.08:** scan matches folders with or without the reel tag (`HHCC_R1_SC04_020_Tom_comp_v03` now matches shot `HHCC_SC04_020`), so PUBLISH finds these shots instead of showing them as missing. Added a test for this.
  - **Version 1.07:** the copy log uses one line for the whole run; only its numbers change (e.g. `Copying HHCC_TLR_030 (17/42 file(s))`).
  - **Version 1.06:** the copy log shows one live line per shot, e.g. `Copying HHCC_TLR_030 (0/42 file(s))` counting up to `42/42`, and ends with `- done`.
  - **Version 1.05:** removed the left DROP CSV box; the empty SHOTS LIST now shows the drop / click hint instead. COPY FROM and PASTE TO fields are twice as tall to make drag and drop easier.
  - **Version 1.04:** shot list buttons ordered ADD / REMOVE / CLEAR, removing one shot no longer asks for confirmation, and Open in Explorer / Copy path now work for any shot (they find the folder when needed).
  - **Version 1.03:** COPY FROM / PASTE TO previews show the full path of the first shot (found in the background before a scan).
  - **Version 1.02:** Shot list buttons CLEAR / ADD / REMOVE, right-click menu (Open in Explorer, Copy path, Remove), and aligned mode and action buttons.
  - **Version 1.01:** versioning rule (same-day edits = 1.0N, next day = 1.1, then 1.1.N). Updater now compares versions in this order.
  - **Version 1.0:** first named version. Shown in the window title and in the `VERSION` file.
  - **Updater:** `updater.py` checks GitHub on each launch and shows an update notice. Answer `y` to update to the latest version from GitHub (git pull, or a zip download if the folder is not a git clone). Use `--no-update` to skip the check.
  - **English README:** added `README.en.md` and language links in both READMEs.
  - **Launchers:** added `run.cmd` (Windows), `run.sh` and `run.command` (Linux / macOS) to check Python, install PySide6 and open the GUI.
  - **Initial release:** GUI based on the mockup, reads Kitsu CSV, LOCAL / PUBLISH scan, copy with skip / overwrite, pause / resume / stop, skips system files, status colours, README.

## Updating

Open **INFO** and press **Check for update**. If a newer version is on GitHub, press **Update now**, then restart the app. The launchers no longer check for updates when they start.
