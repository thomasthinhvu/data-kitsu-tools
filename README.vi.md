# Data Kitsu Tools

[English](README.md) | **Tiếng Việt**

> Ý tưởng gốc: lấy file CSV shot từ Kitsu, lấy các shot rồi đồng bộ data từ network về local, và chiều ngược lại để publish.

Công cụ copy data shot cho pipeline Kitsu: đọc danh sách shot từ file CSV xuất từ Kitsu,
tự tìm các folder shot (kể cả trong sub folder), kiểm tra số frame, rồi copy sang ổ đích
với đúng cấu trúc folder của nguồn. Không cần cài đặt phức tạp, chạy được trên **Windows, macOS và Linux**.

![Data Kitsu Tools](assets/screenshot.png)

## Tính năng

- **Đọc CSV Kitsu**: kéo thả hoặc bấm vào khung *DROP CSV FILE* để nạp danh sách shot (cột `Name` và `Frames`).
  Hỗ trợ dấu `;` hoặc `,`, mã hóa UTF-8, cp1258 (tiếng Việt) và UTF-16.
- **Shots List**: hiển thị NO, NAME, VERSION, FRAMES, STATUS. Có thể kéo thả thêm folder shot hoặc file CSV mới vào danh sách trong lúc đang copy.
  - Nút dưới danh sách: **CLEAR** (xóa hết), **ADD** (thêm folder shot hoặc gõ tên shot), **REMOVE** (xóa shot đang chọn; phím Delete cũng được).
  - Chuột phải vào shot: **Open in Explorer**, **Copy path**, **Remove**.
- **Scan kiểm tra trước khi copy**:
  - Tìm folder theo tên shot ở mọi cấp sub folder của COPY FROM.
  - Số frame thực tế so với cột Frames. Lệch frame thì dòng chuyển đỏ và shot bị bỏ qua.
  - Không thấy file thì dòng màu vàng.
  - Rê chuột vào STATUS để xem frame nào bị thiếu.
- **LOCAL**: copy các folder shot và biến thể `PL01`, `PL02`, `PL03`... giữ nguyên cấu trúc thư mục nguồn.
  Các biến thể hiện dạng cây thu gọn / mở rộng như Explorer.
- **PUBLISH**: tự chọn version cao nhất (`_v01` … `_v06` → lấy `v06`) và copy vào
  `PASTE TO/<YYMMDD>/<tên folder>`. Có tùy chọn *MAKE DAILIES FOLDER*.
- **Lọc theo loại file**: EXR, DPX, MOV, TIF/TIFF, PNG, JPG (tùy mode).
- **COPY MODE**: *SKIP* (bỏ qua file đã có) hoặc *OVERWRITE* (ghi đè). Tùy chọn bỏ qua file hệ thống
  (`.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`).
- **START / PAUSE / STOP**: tạm dừng và tiếp tục được. Khi STOP, file đang copy dở sẽ bị xóa
  và shot đó được copy lại bằng chế độ ghi đè ở lần START sau.
- **Chống lỗi copy dở**: file được ghi vào `<tên>.part` và chỉ đổi tên khi đã copy xong.
- **Tiến độ**: thanh tiến độ tổng và trạng thái từng shot đổi màu theo tiến trình.

### Màu trạng thái

| Màu | Ý nghĩa |
|---|---|
| Đỏ đậm | Số frame không khớp với cột Frames (shot bị bỏ qua) |
| Vàng | Không tìm thấy file sau khi scan |
| Xanh dương đậm | Đang copy |
| Xám, nghiêng, gạch ngang | Đã copy xong |
| Cam | Đã dừng giữa chừng (sẽ ghi đè khi chạy lại) |

## Cài đặt

Cách nhanh nhất là chạy file launcher, nó tự kiểm tra Python, cài PySide6 nếu thiếu rồi mở app:

| Hệ điều hành | Cách chạy |
|---|---|
| Windows | Double-click `run.cmd` (hoặc `run.cmd --check` để chỉ kiểm tra) |
| macOS | Double-click `run.command` (lần đầu: chuột phải > Open, và `chmod +x run.command` nếu cần) |
| Linux | `./run.sh` (hoặc `./run.sh --check`) |

Cài thủ công nếu muốn:


Yêu cầu: **Python 3.9 trở lên** và **PySide6**.

```bash
# Windows (PowerShell)
py -m pip install -r requirements.txt
py data_kitsu_tools.py

# macOS / Linux
python3 -m pip install -r requirements.txt
python3 data_kitsu_tools.py
```

## Sử dụng nhanh

1. Nạp CSV bằng khung *DROP CSV FILE*.
2. Nhập *COPY FROM* (nguồn) và *PASTE TO* (đích). Có thể kéo thả folder từ Explorer / Finder.
3. Bấm **LOCAL** hoặc **PUBLISH** để scan. Kiểm tra màu và cột STATUS.
4. Bấm **START**, xác nhận, rồi theo dõi tiến độ trong danh sách và log.

## Tính năng kỹ thuật

- Ngôn ngữ: **Python 3** với giao diện **Qt (PySide6)**.
- Copy bằng khối 8 MB, copy song song 4 file mỗi shot, và thread riêng nên giao diện không bị đơ.
- Cache: không dùng RAM cache riêng vì ổ đĩa / mạng mới là nút thắt. Hệ điều hành đã có page cache,
  app dùng buffer lớn và copy song song để tận dụng nó.
- Đường dẫn dùng `pathlib` nên chạy đúng với `W:\...` trên Windows và `/Volumes/...`, `/mnt/...` trên macOS / Linux.

### Tương thích

| Hệ điều hành | Trạng thái |
|---|---|
| Windows 10 / 11 | Hỗ trợ (ổ mạng, ổ W:, E: đều được) |
| macOS 12+ | Hỗ trợ, bỏ qua file `._*` và `.DS_Store` |
| Linux | Đã kiểm thử logic và giao diện |

## Changelog

## My Modification update

- [26-12-16]
  - **Version 2.17:**
    - **Copy tập trung theo thứ tự từng Shot & Update Kitsu tức thì (`copy_engine.rs`, `lib.rs`):** chuyển từ work-stealing ngẫu nhiên sang hàng đợi `AtomicUsize` tuần tự `Shot 1 → Shot 2 → ... → Shot N` (cùng `N` luồng tập trung xử lý xong từng shot trước, luồng rảnh tự tràn sang shot kế), emit ngay `shot-copy-done` và chạy song song cập nhật Kitsu cho từng shot vừa copy xong mà không phải chờ hết danh sách.
    - **Đính kèm ảnh JPG vào Comment & giữ MP4 ở Publish Revision (`kitsu_client.rs`):** bổ sung `add_comment_attachment()` (`add-attachment`) để ảnh JPG đi kèm luôn vào mục Comment cùng đường dẫn đích, còn MP4 Preview vẫn đăng chuẩn Publish Revision.
    - **Khôi phục đầy đủ hệ thống Sound 8-bit & 16-bit (`rust/ui/assets/sfx_16bit/`, `app.js`):** copy đủ 6 file MP3 16-bit, khôi phục trọn bộ 6 giai điệu 8-bit (`scan`, `start`, `pause`, `stop`, `done`, `clear`) trên 1 `AudioContext` tái sử dụng, gắn đủ 6 sự kiện và thêm nút **`Test`** trong Settings.
  - **Version 2.16:**
    - **Quét thư mục lồng sâu & port `ShotIndex` chuẩn bản Python (`scanner.rs`, `lib.rs`):** port trọn vẹn `name_tokens()` + `ShotIndex` sang Rust (tách `_`/`-`/space, bỏ số `0` đầu, bỏ qua reel tag, ưu tiên longest match) và gỡ giới hạn `max_depth(3)` / `max_depth(4)` ở `compute_path_previews()` và `run_radar()`. Các shot nằm sâu nhiều tầng (VD: `FROM VFX/FILM/R4_SC14/HHCC_SC14_090/HHCC_SC14_090_Tom_comp_v03`) giờ nhận diện chính xác dù tên shot là `HHCC_SC14_090_Tom-comp`.
    - **Parse `output_path` từ IPC & Fallback `ShotIndex` cho Kitsu:** `start_ipc_server()` tự tách tên shot sạch + `seq` + `dept` + `hint_version` từ `output_path` qua `parse_nuke_write_shots()`, đồng thời `kitsu_sync_shots()` và `publish_shots_to_kitsu()` dùng `ShotIndex` fallback khi tên có hậu tố.
    - **Giữ đăng nhập Kitsu & toàn bộ Settings qua mỗi phiên mở (`profile_manager.rs`, `lib.rs`, `app.js`):** lưu `kitsu_token`, `kitsu_refresh_token`, `kitsu_user_id`, `kitsu_user_name`, `kitsu_email` vào `session.json` và tự khôi phục trong `get_initial_state()` để Kitsu không bị văng mỗi lần mở lại app; tăng timeout SSO lên `900ms` và lưu session khi đóng cửa sổ (`beforeunload`).

- [26-12-15]
  - **Version 2.15:**
    - **Tối ưu hiệu suất toàn diện bản Rust (`copy_engine.rs`, `scanner.rs`, `kitsu_client.rs`, `media_bridge.rs`, `app.js`):** dùng buffer `4 MB` tái sử dụng theo thread (`IO_BUF`), **Read-Once Write-Twice Mirror** giảm 50% lượt đọc NAS, tạo sẵn thư mục đích 1 lần, **Global Token-Bucket Bandwidth Limiter**, gộp kiểm tra file đích theo batch, dùng trực tiếp Win32 `GetDiskFreeSpaceExW` thay vì spawn PowerShell, gọi API Kitsu song song bằng `tokio::join!`, publish MP4 song song 2 luồng chuẩn màu EXR (`-apply_trc iec61966_2_1`), tối ưu DOM `renderShots()` bằng `DocumentFragment` + `syncRowSelection()`, và thêm **`RUN_RUST_RELEASE.bat`**.
    - **Tính năng & UI mới trên bản Rust:** làm đậm màu nút **`SCAN`** & **`START`**, hiển thị **% trực tiếp từng dòng shot**, **ETA (`~MM:SS left`)**, nút **`RETRY FAILED (N)`**, **tự tách `prep`/`comp`** + **cảnh báo trùng version `(dup)`** kèm hộp thoại chọn đường dẫn giữ lại, **Native Watch Folder (`notify`)**, **Local TCP IPC Server** (`.ipc_port.json`), tách đầy đủ `dept`/`hint_version` từ node `Write` Nuke, và nút **`EXPORT CSV`** xuất biên bản bàn giao.
  - **Version 2.14:**
    - **Port toàn diện sang Rust + Tauri v2 (`rust/`):** Xây dựng bản Rust song song với bản Python với giao diện Score Studio Pro Dark đồng bộ màu live (`~/.kitsu_docker/shared_theme.json`), icon `DATA SYNC` (`#00FFA6`), tiêu đề cụm nằm trên viền khung, tooltip chỉ báo chức năng trên toàn bộ nút và menu, cùng launcher [RUN_RUST_DEV.bat](RUN_RUST_DEV.bat).
    - **Tích hợp Kitsu đầy đủ (`kitsu_client.rs`):** Tự nhận SSO từ `KITSU DOCKER`, đăng nhập Email/Password/2FA/API Token + tự refresh token, thanh `Quick Fetch`, `Kitsu Browser` 4 cột lọc trực quan (`PREPARE` / `COMPOSITING` / `ASSIGNATIONS` / `OTHER COLUMNS`, lưu Preset, Thumbnails), `Sync Kitsu`, `Kitsu Notes`, `Batch Update`, `Update Kitsu Now`, và tự động `2B. Kitsu Publish` kèm FFmpeg MP4/burn-in slate & fallback JPG frame 1.
    - **Copy Engine, QC & UI đồng bộ bản Python:** Copy song song atomic `.part` (`CRC32`/`XXHash64`/`BLAKE2b`/`SHA256`), menu chuột phải 14 mục (`Force copy`, `Open/Compare in RV -wipe`, `QuickLook Space`, `Check Dest Files`...), thanh 5 nút (`ADD ▾`, `REMOVE`, `CLEAR`, `INFO`, `⚙`), đường dẫn tạm tính `COPY FROM`/`PASTE TO`, thanh tiến trình dưới đáy, `Settings` 3 tab, `Info` 2 tab, và tự lưu/khôi phục `Last Session`.

- [26-12-14]
  - **Version 2.13:** Cập nhật tên nguồn shot từ `JKrender+` sang `RENDER+` trong `data_kitsu_tools.py` và `openrv_bridge.py`.
  - **Version 2.12:**
    - **Nâng cấp nhận diện Node Write từ Nuke (`Ctrl+V`, kéo thả text, file `.nk`):** `parse_nuke_write_shots()` tự tách tên shot, `version` (`v02`), `seq` (`R4_SC14`) và `dept` (`comp`/`prep`) từ các node `Write`/`AutoWrite`/`DeepWrite`/`SmartWrite` (kèm fallback `fileName` của Prism); sửa lỗi `paste_from_clipboard()` không nhận `Ctrl+V` khi focus đang ở `log_view` (read-only) hoặc ô tìm kiếm; hiển thị ngay `hint_version` ở cột `VERSION` trước khi bấm `SCAN`.

- [26-12-13]
  - **Version 2.11:**
    - **Chạy ngầm Publish MP4/JPG không bật cửa sổ CMD:** bổ sung `_silent_subprocess_kwargs()` (`CREATE_NO_WINDOW`, `STARTF_USESHOWWINDOW` + `SW_HIDE`, và `stdin=DEVNULL`) trong `shot_import.py` cho toàn bộ lệnh `ffmpeg` render preview MP4, chụp JPG frame 1 và OCR.
    - **Ghi log quá trình Publish MP4 ngay trong app:** thêm callback `log_cb` trong `render_preview_mp4()` / `capture_first_frame_jpg()` và nối `KitsuPublishWorker.progress` vào `MainWindow.log()` để ghi nhận chi tiết lúc xếp hàng, dung lượng KB / thời gian encode MP4, fallback JPG và lỗi `ffmpeg` vào bảng Log của app (`run_logs/app.log`).

- [26-12-27]
  - **Version 2.20:**
    - **AppVault (`/zip`) Updater & Rollback (`appvault.rs`):** kiểm tra cập nhật ký HMAC-SHA256 từ `https://thomasvfx.duckdns.org/DATA/api/v1/manifest` (fallback GitHub), kiểm tra SHA-256, backup `.backups/` và lệnh `rollback_app_update`.
    - **Transfer Journal & Topology Auto-Threads (`copy_engine.rs`):** thêm nhật ký `transfer_journal.jsonl` (`get_transfer_history`) và `recommended_auto_threads` theo topology ổ đĩa (cùng ổ = `3`, mạng UNC = `6`, NVMe/SSD khác ổ = `6–12`).
    - **Đa nền tảng macOS/Linux & CI:** bổ sung `open -R` (macOS) / `xdg-open` (Linux) cho `open_in_explorer`, `df -kP` cho `get_free_space_bytes`, nâng `actions/checkout@v5`, và đặt tên file build kèm version (`DataKitsuTools-<ver>-windows-x64-portable.exe`).
    - **QuickLook Contact Sheet, QC Anomaly Diff & Comment Template:** thêm `ffprobe` metadata + contact sheet 3 frame (Đầu/Giữa/Cuối), `compare_prev_version_anomaly` (cảnh báo lệch frame & tụt size >35%), và `kitsu_comment_template` theo từng profile.
    - **Mở rộng PersonalAgent Orchestration:** thêm `GET /profiles`, `POST /profiles/switch` (`dry_run=true` + guard `state_hash`) và tool `kdt_list_profiles` / `kdt_switch_profile` trong Drop-in Plugin.
  - **Version 2.19:**
    - **Tích hợp PersonalAgent (`agent_bridge.rs` + Drop-in Plugin):** thêm local HTTP bridge (`127.0.0.1:0`, xác thực `X-Agent-Token` constant-time, không mở `exec`/shell), contract ghi mặc định `dry_run=true` kèm guard `state_hash` (`409 Conflict`) và tự backup `session.json.bak`, vòng đời async job (`submit -> job_id -> status / cancel / log_tail`), và Drop-in Plugin hot-reload (`kitsu_data_tools`) tự kiểm tra `/health`.
    - **Hardening Cổng & Concurrency:** dùng chung khóa single-flight `scan_active` / `transfer_active` / `transfer_ctrl` giữa UI và Agent (chống chồng lệnh copy/scan), thêm timeout 5s + `Semaphore` giới hạn kết nối cho `agent_bridge` và `ipc_server`, tự dọn job cũ (tối đa 50), tự xóa PID chết trong `instances.json` khi mở/tắt app, đồng bộ `agent-session-updated` không gây vòng lặp và khóa `watch-folder-changed` khi app đang bận.
    - **Hỗ trợ `.mov`/`.mp4` đầy đủ & Biểu đồ Live:** sửa kéo thả, paste/copy path, scan file `.mov`/`.mp4` đứng lẻ, status `MOV Ready`, `Force copy -> Copied`, biểu đồ sparkline `Active Time` / `Transfer Rate`, và giao diện **HyperGlass (`#hg`)** trong Settings (`Appearance`).

- [26-12-07]
  - **Version 2.8.1:**
    - **Ô nhập màu chìm & Đồng bộ màu Live:** chuyển `COPY FROM`, `PASTE TO`, `Filter shots...` và các ô nhập sang nền chìm (`#111216`); sửa nền trong suốt cho `QLabel`/`QCheckBox` trong `QGroupBox`; gắn `QFileSystemWatcher` theo dõi `~/.kitsu_docker/shared_theme.json` để đổi màu live từ `KITSU DOCKER`.
  - **Version 2.8.0:**
    - **Nâng cấp giao diện Score Studio (Pro Dark):** cập nhật `apply_dark_theme()` trong `data_kitsu_tools.py` với toàn bộ QSS & palette Score Studio (`#18191D` canvas, `#202227` panel, `#23262D` input, `#2E3138` hairline border, `#F3C669` pill/focus vàng, `#0A84FF` selection, `#49C5B6` drop-hover dashed teal, và scrollbar mảnh `6px`).

- [26-12-09]
  - **Version 2.10:**
    - **Thanh Quick Fetch Shot ngay trên Main UI (`SHOTS LIST`):** thêm thanh Quick Fetch 1 dòng gồm lọc **`Task`**, **`Status`** (chọn nhiều), **`Assign`** (chọn nhiều + `Assigned to Me` / `Unassigned` + tìm nhanh) cùng các nút **`⚡ Fetch`** (nạp thay thế), **`+ Add`** (nạp thêm) và **`↻`** (làm mới danh sách lựa chọn), giữ `SCAN` và `START` tách biệt.
    - **Lọc chuẩn theo từng Task & lưu cấu hình:** thêm `filter_kitsu_quick_records()`, `format_kitsu_task_summary()` (hiện luôn trạng thái vào cột `KITSU`), `KitsuQuickFetchWorker`, và lưu bộ lọc Quick Fetch vào `session.json` lẫn `ProjectProfile`.
- [26-12-08]
  - **Version 2.9.1:** thu nhỏ kích thước ô `QCheckBox::indicator` đi 30% (`16px` → `11px`) cho gọn gàng hơn.
  - **Version 2.9:**
    - **Làm đậm ô CheckBox cho dễ nhìn:** style lại `QCheckBox::indicator` toàn app dùng nền tối `bg_input` đồng bộ với các ô nhập path, viền rõ nét và dấu tick trắng (`assets/checkbox_check.png`) khi được chọn.
- [26-12-07]
  - **Version 2.8:**
    - **Sửa lỗi mất menu chuột phải trong `SHOTS LIST`:** di chuyển khởi tạo biến `can_kitsu` lên trước `act_kitsu_notes` trong `MainWindow.on_tree_context_menu()` (khắc phục lỗi `UnboundLocalError`) và thêm bài test chống hồi quy `test_tree_context_menu_no_error()` trong `tests/test_core.py`.
- [26-12-05]
  - **Version 2.7.2:**
    - **Project Profiles & Auto-Switch 2 chiều với Kitsu (`profile_manager.py`):** thêm thanh **`PROFILE:`** (`ComboBox`, `Save`, `+ New`, `Del`) ngay đầu cột trái. Chọn dự án trong Kitsu sẽ tự động switch sang profile tương ứng (đường dẫn nguồn/đích, Mirror, Dailies, Deep QC, Kitsu targets, threads) và ngược lại. Tự động migrate `_project_presets` cũ.
    - **Tương tác sâu với Kitsu:** thêm cột **`KITSU`** (`COL_KITSU`) + nút **`Sync Kitsu`** để tự khớp shot kéo/thả với `kitsu_id`, điền số frame còn thiếu và hiển thị trạng thái task; thêm **`Kitsu Notes & Quick Status...`** (`KitsuNotesDialog`) xem comment, đổi trạng thái và trả lời trực tiếp; thêm **Smart Dept Match** (`prep` → `Prepare`, `comp` → `Compositing` + `Rendering`); bổ sung `get_task_comments()` & `update_shot_task()` vào `kitsu_client.py`.
    - **Đơn giản hóa Check & Copy (giữ riêng `SCAN` và `START`):** thêm **`Check Dest Files`** (`DestCheckDialog`), chuột phải **`Use This Path (Remove Other Dup)`** cho shot bị trùng `(dup 1/N)`, và các tuỳ chọn trong Settings (`Auto-Scan on Add/Paste/Drop`, `Quick Start (Skip Confirm)`, `Smart Dept Match`).
  - **Version 2.7.1:** sửa lỗi bấm `START` / `DRY RUN` không chạy copy (`TypeError: 'str' object is not callable` do trùng tên giữa thuộc tính và hàm `self._mirror_to` — đổi tên hàm thành `_mirror_path()`) và thêm bài test AST chống trùng tên trong `tests/test_core.py`.
  - **Version 2.7:**
    - **Sửa lỗi bấm nút `KITSU...` không mở hộp thoại:** cập nhật `_save_current_project_preset()` và `_apply_project_preset()` đọc đúng các biến cấu hình mới trong Settings (`_watch_folder`, `_auto_publish_ipc`, `_mirror_enabled`, `_mirror_to`).
    - **Sửa lỗi bấm `SCAN` tự thêm nhiều shot lạ:** `SCAN` giờ mặc định chỉ quét đúng các shot đang có trong `SHOTS LIST` (`auto_discover_newer=False`), đồng thời tách tính năng tự tìm shot có version mới hơn thành nút **`Discover Newer Shots from Disk...`** trong menu `ADD ▾` và `Ctrl+K`.
- [26-12-04]
  - **Version 2.6.4:**
    - **Tích hợp OpenRV (`openrv_bridge.py`):** nhấp đúp vào shot hoặc chuột phải chọn **`Open in RV`** (hỗ trợ mở nhiều shot thành playlist) và **`Compare in RV (Wipe Source vs Dest)`** (`-wipe`).
    - **Nút bánh răng Settings (`⚙`) & Giao diện 3 tầng gọn gàng:** thêm nút **`⚙`** cạnh `INFO` (`SettingsDialog` gồm 3 tab OpenRV, Copy Engine/Bandwidth/Mirror, Audio/Automation/OCR) và sắp xếp lại giao diện chính theo luồng **`1. Source & Destination` → `2. Scan & Kitsu Publish` → `3. Transfer & Actions`**.
    - **Tính năng Siêu Cấp:** thêm **Giới hạn băng thông I/O** (`copy_engine.py`), **thanh đo dung lượng trống trực tiếp** dưới `PASTE TO`, **QuickLook xem nhanh (`Space`)**, và **`Move to Top` (ưu tiên hàng đợi)**.
  - **Version 2.6.3:**
    - **Phát hiện trùng version ở nhiều đường dẫn khác nhau:** khi `SCAN` phát hiện cùng một `_vNN` cao nhất nằm ở từ 2 thư mục nguồn trở lên (nghi ngờ render nhầm đường dẫn), app tự động thêm cả các đường dẫn đó vào `SHOTS LIST`, gắn nhãn `(dup 1/N)`, tô **màu đỏ** (`duplicate_warning`) và tạm chặn copy cho tới khi bạn kiểm tra hoặc bật `Force copy`.
  - **Version 2.6.2:**
    - **Tự động tách task `prep` + `comp` & tự thêm version mới hơn khi `SCAN`:** khi 1 shot có cả folder `prep` và `comp` (kể cả cùng số `_vNN`), `SCAN` tự động nhân đôi (x2) thành 2 dòng theo dõi với hậu tố `vNN-prep` và `vNN-comp` ở cột `VERSION` thay vì bỏ qua `comp`. Đồng thời tự động phát hiện shot có version trên `COPY FROM` mới hơn đích `PASTE TO` để thêm vào danh sách và mở lại các shot `done` sẵn sàng copy.
  - **Version 2.6.1:**
    - **Bộ nâng cấp toàn diện Cấp 1–4:**
      - **Batch Kitsu Actions:** thêm nút `Batch Kitsu...` trong `KitsuDialog` và `Update Kitsu Now (N)` cho nhiều shot đang chọn.
      - **Deep Frame/Header QC & Smart Version Compare (`qc_inspector.py`):** thêm tuỳ chọn `DEEP QC` (kiểm tra magic header EXR/DPX/MOV/PNG/JPG/TIF, frame 0-byte và frame thiếu) cùng cảnh báo lệch số frame so với version cũ trên đích.
      - **Auto-Slate Burn-in MP4:** thêm tuỳ chọn `BURN-IN SLATE` chèn tên shot, version và số frame vào video preview Kitsu.
      - **Multi-Destination Mirror, Watch Folder & Auto-Publish IPC:** thêm `MIRROR TO` (đọc nguồn 1 lần, ghi song song 2 đích trong `copy_engine.py`), `WATCH` tự quét lại mỗi 5 giây khi có file mới, và `AUTO-PUBLISH IPC` tự động scan/copy/publish khi nhận lệnh từ `JKrender+`.
      - **Dry-Run Simulation, Command Palette (`Ctrl+K`) & Studio Health Radar (`studio_dialogs.py`):** thêm nút `DRY RUN`, bảng lệnh nhanh `Ctrl+K`, và bảng thống kê tốc độ/trạng thái `RADAR`.
  - **Version 2.6:**
    - **Bộ lọc Kitsu trực quan theo cột (`KitsuDialog`):** thay các menu thả xuống bằng 4 cột trực quan (**PREPARE**, **COMPOSITING**, **ASSIGNATIONS**, **OTHER COLUMNS**) với các nút trạng thái bấm chọn nhiều mục cùng lúc kèm đếm số shot, màu phân biệt trạng thái, nút `All` theo từng cột, bộ đếm `Showing X / Y shots`, `Clear Filters`, và **Saved Filter Presets**.
- [26-12-03]
  - **Version 2.5.1:** sửa lỗi `SyntaxError` do dư dòng `else:` trong `MainWindow.__init__`, đồng bộ Kitsu Docker SSO, và thêm `.ipc_port.json` vào `.gitignore`.
  - **Version 2.5:** sửa fallback tách tên shot từ `output_path` trong `add_external_shots`, và sửa lỗi nút `Publish` bên `JKrender+` không tự mở app Data Kitsu Tools khi chạy trong Nuke (hỗ trợ WindowsApps Python, `.venv`, và xóa các biến môi trường `PYTHONHOME`/`QT_*` của Nuke khi spawn).
- [26-12-02]
  - **Version 2.4:**
    - **Xem trước đường dẫn theo shot đang chọn:** mỗi khi chọn 1 shot (hoặc dòng variant) bên `SHOTS LIST`, đường dẫn tạm đoán ở `COPY FROM` và `PASTE TO` tự động đổi theo shot đó.
    - **Cột `Prepare` Kitsu & trạng thái `Approved`:** thêm dòng checkbox cho cột `Prepare` đặt phía trên `Compositing` và bổ sung tuỳ chọn `Approved` vào các menu chọn trạng thái Kitsu (lưu theo phiên làm việc và preset từng Project).
- [26-11-30]
  - **Version 2.3.3:** thêm nút **Paste** in đậm (**Bold**) vào menu chuột phải của `SHOTS LIST` (kể cả khi chuột phải vào vùng trống) để nhận mọi loại dữ liệu từ clipboard (node `Write` từ Nuke, folder, bảng, văn bản hoặc ảnh chụp màn hình).
  - **Version 2.3.2:** khi paste node `Write` từ Nuke mà shot đã có sẵn trong `SHOTS LIST`, tự động làm mới trạng thái (`refresh_shots_status`) của shot đó để sẵn sàng copy lại.
  - **Version 2.3.1:** thêm tính năng **paste node `Write` từ Nuke (`Ctrl+V`)** (`parse_nuke_write_shots` trong `shot_import.py`) để tự tách tên shot từ dòng `file "..."` và thêm trực tiếp vào `SHOTS LIST` (tự đếm frame và điền `COPY FROM` nếu thư mục tồn tại).
  - **Version 2.3:** thêm **Refresh Status** ở hàng đầu tiên trong menu chuột phải của `SHOTS LIST` (hỗ trợ chọn 1 hoặc nhiều shot) để làm mới trạng thái các shot đã hoàn thành/gạch ngang để có thể copy lại.
- [26-11-27]
  - **Version 2.2:**
    - **Nâng cấp Copy Engine đa nhiệm & chống crash (`copy_engine.py`):** tự động nhận diện topology ổ đĩa (`same_disk` / `distinct_disks` / `network`) để tối ưu số luồng (`AUTO`), quản lý RAM giới hạn bằng `DynamicBufferPool`, hỗ trợ đường dẫn dài Windows (`\\?\` & `\\?\UNC\`), tiền cấp phát file, pipeline đọc/ghi song song cho file lớn (`>= 32 MB`), và lập lịch gối đầu nhiều shot (cross-shot sliding-window).
    - **Khôi phục lỗi, Verify Checksum & Journal chống mất dữ liệu:** tự động retry khi file bị lock tạm thời, `ReconnectBarrier` tự chờ khi rớt ổ mạng/USB, tùy chọn `VERIFY` checksum (`CRC32`, `BLAKE2b`, `SHA256`), nút `RETRY FAILED` cho các file lỗi, cập nhật UI mượt theo chu kỳ `100 ms` kèm tốc độ & ETA, và nhật ký `transfer_journal.jsonl`.
- [26-11-25]
  - **Version 2.10:**
    - **Publish Revision & cập nhật đa cột Kitsu:** chuyển upload hình/video lên Kitsu sang chuẩn **Publish Revision** (`add-preview` + `set-main-preview`, tự render MP4 qua `ffmpeg` hoặc JPG frame 1), cho chọn cột/trạng thái đích với 2 dòng độc lập có checkbox (`Compositing → ĐợiCheck` và `Rendering → ĐợiCheck`), và thêm **Update Kitsu Now** trong menu chuột phải.
    - **Kéo thả từ Explorer & Preset theo Project:** tự khôi phục phiên Kitsu khi mở app, tự khớp tên folder kéo thả từ Explorer (kể cả tên có `_vNN` / reel tag) với shot trên Kitsu bằng `ShotIndex`, và tự lưu preset riêng cho từng Project Kitsu.
    - **Giao diện SCAN thống nhất & linh hoạt:** gộp `LOCAL`/`PUBLISH` thành **SCAN** + **Consitant path**, thêm nút đảo đường dẫn `⇅`, kéo giãn khung & cột tự do, tooltip hiện `Source`/`Destination`, menu **Open Source** / **Open Destination**, thanh lọc nhanh trên `SHOTS LIST`, gợi ý folder gần giống / folder cha + **Use suggested folder**, âm thanh **8-bit / 16-bit** kèm thanh âm lượng, OCR hỗ trợ **RapidOCR / Gemini Vision** + `Ctrl+V` chọn cột, và khởi động nhanh (chỉ kiểm tra thư viện khi lỗi).
- [26-11-20]
  - **Version 2.0.0:**
    - **Kết nối Kitsu trực tiếp (`KITSU...`):** đăng nhập server Kitsu bằng Email/Password (hỗ trợ 2FA) hoặc API Token, duyệt Project, Episode, Sequence và nạp danh sách shot trực tiếp không cần xuất CSV thủ công.
    - **Bộ lọc task & người làm:** lọc shot trong Kitsu theo **Assignations**, **Prepare**, **Compositing** và các cột task khác trong project, kết hợp tìm kiếm nhanh.
    - **Tự động cập nhật Kitsu sau PUBLISH (`UPDATE KITSU (ĐợiCheck)`):** sau khi PUBLISH xong một shot, tự động đổi trạng thái cột `Compositing` sang `ĐợiCheck`, post comment kèm đường dẫn đích của shot và chụp frame 1 chuyển sang `.jpg` đính kèm vào comment.
    - **Import Excel & Ảnh chụp (OCR):** hỗ trợ kéo thả hoặc chọn file `.xlsx` / `.xlsm` / `.xls` và ảnh `.png` / `.jpg` để tự trích xuất tên shot, sequence và số frame (hỗ trợ cả dạng range `1-286`, cặp cột `start`/`end frame`, dòng tiêu đề `Scene`/`Phase` và nhiều quy tắc đặt tên shot).
- [26-11-19]
  - **Version 1.23:** mỗi dòng trong danh sách đường dẫn gần đây sẽ đổi sang màu xanh khi rê chuột qua.
  - **Version 1.22:** bỏ hai nút ▾ cạnh nút "..." của COPY FROM và PASTE TO. Danh sách đường dẫn gần đây mở bằng cách bấm vào ô. Khi kéo một thư mục qua ô đường dẫn, ô sẽ được tô viền xanh.
  - **Version 1.21:** nút **CLEAR** cũng xoá nội dung log trên màn hình. Hộp xác nhận hỏi xoá cả shot list và log, hoặc chỉ log khi danh sách shot đang trống. File log của app trên đĩa không bị xoá.
  - **Version 1.20:** việc khớp tên shot dùng một cơ sở dữ liệu tên được rút ra từ các file CSV của Kitsu. Quy tắc: số reel (R1, R2...) là tùy chọn, số 0 đứng đầu không quan trọng (`010` = `10`) nhưng `050` và `0050` được tách riêng khi cả hai cùng tồn tại, nhận diện được chữ cái (`01A`, `01_A`), số thập phân (`0043.5`) và biến thể dấu gạch ngang (`010-add02`), và khi nhiều shot khớp với một thư mục thì tên dài nhất thắng (`_PL01` thắng shot gốc). Thư mục không có số reel chỉ khớp khi số shot đó là duy nhất trong CSV.
  - **Cột Seq:** SHOTS LIST có cột **SEQ** nằm giữa NO và NAME, lấy từ cột *Sequence* của CSV. Tên chỉ là số (`010`) sẽ lấy Sequence làm tiền tố (`R1_SC03` -> `R1_SC03_010`).
  - **Frames:** cột *Frames* của CSV cũng nhận tên *FRAME*. CSV không có cột Frames vẫn được nhận: ô FRAMES hiện `?` và mọi số file đều được chấp nhận.
  - **Lịch sử đường dẫn:** bấm vào ô COPY FROM hoặc PASTE TO sẽ mở danh sách đường dẫn gần đây ngay, giống thanh địa chỉ của Explorer. Gõ để lọc danh sách, Esc để đóng. Nút ▾ làm việc tương tự.
  - **Version 1.19:** bỏ kiểm tra cập nhật tự động khi mở app. Launcher giờ chỉ kiểm tra Python và PySide6.
  - **Kiểm tra cập nhật:** cửa sổ INFO có nút *Check for update*. Nút này so sánh với phiên bản trên GitHub và có thể cập nhật file của app. Khởi động lại app sau khi cập nhật.
  - **Change log:** cửa sổ INFO có hai tab: *About me* (liên hệ, mã QR donate, ví và kiểm tra cập nhật) và *Change log* (phần này trong README.md).
- [26-11-18]
  - **Version 1.18:** dữ liệu lưu (log, lịch sử, thư mục run) được ghi vào thư mục `run_logs/` trong dự án để dễ dọn dẹp (thư mục này được git bỏ qua). Nếu không ghi được vào đó thì dùng thư mục dữ liệu riêng của người dùng.
  - **Version 1.17:** app tự lưu dữ liệu để phân tích sau (nút *Open log folder* trong cửa sổ INFO): `logs/app.log` (mọi dòng log, tự xoay vòng), `history.csv` (mỗi lượt chạy một dòng: thời gian, tốc độ, số luồng, lỗi, buffer, đường dẫn), và `runs/<giờ>/` gồm `samples.csv` (mỗi giây: MB/s, active time, số file, số luồng), `files.csv` (từng file: dung lượng, thời gian, MB/s, kết quả, lỗi) và `summary.json`. Giữ 100 thư mục run gần nhất.
  - **Version 1.16:** trước khi copy, app kiểm tra đích (có ghi được không, đủ dung lượng trống không, hiện dung lượng cần) và cảnh báo file nguồn rỗng, đường dẫn dài hơn 250 ký tự, file `.part` còn dở. Chặn copy nếu không đủ dung lượng. File đã có chỉ được bỏ qua khi size khớp; file bị cụt sẽ được copy lại. File được ghi xuống đĩa trước khi đổi tên. Thêm cài đặt **THREADS / SHOT** (1-16, mặc định 4) cho ổ mạng.
  - **Version 1.15:** các dòng log của shot vàng và đỏ (lý do và đường dẫn) được tô màu vàng hoặc đỏ để dễ theo dõi.
  - **Version 1.14:** nút About đổi tên thành **INFO**, đặt bên phải CLEAR. Cửa sổ About hiện chức danh (VFX Compositor), địa chỉ ví BSC kèm nút **Copy** (đổi thành *Copied*). COPY FROM và PASTE TO có nút ▾ liệt kê 10 đường dẫn gần nhất, dùng chung cho cả hai ô và được lưu cùng phiên làm việc.
  - **Version 1.13:** tiêu đề cửa sổ hiện tên tác giả (`Data Kitsu Tools 1.13 by Thomas Thinh Vu`). Nút **ABOUT ME** (góc dưới bên phải) mở cửa sổ có link liên hệ (ArtStation, LinkedIn, Facebook, Gmail) và mã QR donation đủ lớn để quét.
  - **Version 1.12:** hai ô thông số bên cạnh ADD / REMOVE / CLEAR hiển thị **active time** (% thời gian đĩa đang làm việc) và **tốc độ copy** (MB/s), có biểu đồ 60 giây. Shot đã có đủ file ở đích sẽ có màu vàng, cột version hiển thị phiên bản đang có ở đích kèm `-copied` (ví dụ `v02-copied`) và bị bỏ qua trừ khi bật OVERWRITE hoặc Force copy. Shot vàng và đỏ giờ ghi lý do và đường dẫn vào log, tooltip cũng hiện cùng lý do.
  - **Version 1.11:** shot đã bật **Force copy** hiển thị màu bình thường thay vì màu đỏ.
  - **Version 1.10:** chuột phải vào shot và chọn **Force copy** để copy shot có số frame khác số frame mong đợi. Các file đã có sẽ bị ghi đè. Bỏ tick để quay lại trạng thái bỏ qua shot.
  - **Version 1.09:** lưu cài đặt, shot list (kèm trạng thái done/partial) và log khi thoát và mỗi 20 giây, rồi khôi phục ở lần mở sau. Shot đang copy dở khi đóng app sẽ trở lại trạng thái partial và được copy lại với overwrite.
  - **Version 1.08:** scan khớp folder có hoặc không có nhãn reel (`HHCC_R1_SC04_020_Tom_comp_v03` khớp shot `HHCC_SC04_020`), nên PUBLISH tìm được các shot này thay vì báo thiếu. Đã thêm test cho việc này.
  - **Version 1.07:** log copy chỉ dùng một dòng cho cả lượt, chỉ thay đổi số (ví dụ `Copying HHCC_TLR_030 (17/42 file(s))`).
  - **Version 1.06:** log copy hiện một dòng cho mỗi shot được cập nhật trực tiếp, ví dụ `Copying HHCC_TLR_030 (0/42 file(s))` tăng dần tới `42/42`, rồi kết thúc bằng `- done`.
  - **Version 1.05:** bỏ khung DROP CSV bên trái; khi SHOTS LIST trống thì hiện hướng dẫn kéo thả / click ngay trong danh sách. Hai ô COPY FROM và PASTE TO cao gấp đôi để kéo thả dễ hơn.
  - **Version 1.04:** nút trong danh sách shot theo thứ tự ADD / REMOVE / CLEAR, xóa một shot không hỏi lại nữa, và Open in Explorer / Copy path đã hoạt động cho mọi shot (tự tìm folder khi cần).
  - **Version 1.03:** Ô xem trước COPY FROM / PASTE TO hiện full path của shot đầu tiên (tìm trong nền trước khi scan).
  - **Version 1.02:** Nút CLEAR / ADD / REMOVE trong danh sách shot, menu chuột phải (Open in Explorer, Copy path, Remove), và căn chỉnh lại các nút chế độ và nút điều khiển.
  - **Version 1.01:** quy tắc đánh số (cùng ngày = 1.0N, sang ngày mới = 1.1, sau đó 1.1.N). Updater so sánh phiên bản theo thứ tự này.
  - **Version 1.0:** phiên bản đặt tên đầu tiên. Hiện trên tiêu đề cửa sổ và trong file `VERSION`.
  - **Updater:** `updater.py` kiểm tra GitHub mỗi lần mở và hiện thông báo cập nhật. Trả lời `y` để cập nhật bản mới nhất từ GitHub (git pull, hoặc tải zip nếu thư mục không phải git clone). Dùng `--no-update` để bỏ qua kiểm tra.
  - **English README:** thêm `README.en.md` và link chuyển ngôn ngữ ở cả hai README.
  - **Launchers:** thêm `run.cmd` (Windows), `run.sh` và `run.command` (Linux / macOS) để kiểm tra Python, cài PySide6 và mở GUI.
  - **Initial release:** GUI theo mockup, đọc CSV Kitsu, scan LOCAL / PUBLISH, copy có skip / overwrite,
    pause / resume / stop, bỏ qua file hệ thống, màu trạng thái, README.

## Cập nhật

Mở **INFO** và bấm **Check for update**. Nếu có bản mới trên GitHub, bấm **Update now** rồi khởi động lại app. Launcher không còn kiểm tra cập nhật khi khởi động.
