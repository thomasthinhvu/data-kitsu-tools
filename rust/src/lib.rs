pub mod core;
pub mod engine;
pub mod net;

use crate::core::models::{
    CopyJob, DryRunSummary, HashKind, KitsuPublishConfig, PathPreviewResult, RadarItem, ScanSettings,
    Shot, TransferProgress,
};
use crate::core::profile_manager::{load_session, save_session, session_file_path, SessionData};
use crate::core::theme_sync::{read_shared_theme, start_theme_watcher, SharedThemePayload};
use crate::engine::copy_engine::{execute_copy_jobs, TransferControl};
use crate::engine::qc_inspector::inspect_sequence_qc;
use crate::engine::scanner::{
    allowed_extensions, build_jobs, dailies_folder_name, destination_base, find_first_matching_dir,
    folder_files_matching, get_free_space_bytes, preflight_dry_run, run_dest_check, run_radar,
    scan_shots, ShotIndex,
};
use crate::engine::shot_import::{
    extract_shots_from_image, extract_shots_from_image_gemini, parse_csv_file, parse_excel_file,
    parse_media_file_path, parse_nuke_write_shots, parse_shots_from_text, ImportedShot,
};
use crate::net::kitsu_client::{
    filter_shots_quick_fetch, normalize_api_url, probe_sso_session, KitsuApi, KitsuCommentItem,
    KitsuNamedItem, KitsuPerson, KitsuProject, KitsuSessionInfo, KitsuShotRecord, KitsuTaskStatus,
};
use crate::net::media_bridge::{
    capture_contact_sheet_jpg, capture_first_frame_jpg, discover_openrv_executables, find_ffmpeg,
    launch_openrv, launch_openrv_multi, open_in_explorer, probe_media_metadata, render_preview_mp4,
};
use base64::Engine;
use notify::{RecommendedWatcher, RecursiveMode, Watcher};
use regex::Regex;
use serde::Serialize;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{atomic::{AtomicBool, Ordering}, Arc, Mutex};
use tauri::{AppHandle, Emitter, State};
use uuid::Uuid;

struct ActiveFlagGuard(Arc<AtomicBool>);
impl Drop for ActiveFlagGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

pub struct AppState {
    pub transfer_ctrl: Arc<Mutex<Option<TransferControl>>>,
    pub scan_active: Arc<AtomicBool>,
    pub transfer_active: Arc<AtomicBool>,
    pub kitsu_api: KitsuApi,
    pub kitsu_session: tokio::sync::Mutex<Option<KitsuSessionInfo>>,
    pub watch_handle: Mutex<Option<RecommendedWatcher>>,
}

#[derive(Serialize)]
pub struct InitialStatePayload {
    pub session: SessionData,
    pub theme: SharedThemePayload,
    pub kitsu_session: Option<KitsuSessionInfo>,
    pub free_space_text: String,
}

#[derive(Serialize)]
pub struct KitsuProjectMetaPayload {
    pub episodes: Vec<KitsuNamedItem>,
    pub sequences: Vec<KitsuNamedItem>,
    pub task_types: Vec<KitsuNamedItem>,
    pub task_statuses: Vec<KitsuTaskStatus>,
    pub persons: Vec<KitsuPerson>,
}

#[derive(Serialize)]
pub struct KitsuSyncPayload {
    pub shots: Vec<Shot>,
    pub matched_count: usize,
    pub task_types: Vec<KitsuNamedItem>,
    pub task_statuses: Vec<KitsuTaskStatus>,
    pub persons: Vec<KitsuPerson>,
}

#[derive(Serialize, Clone)]
pub struct KitsuShotUpdatedEvent {
    pub shot_id: String,
    pub shot_name: String,
    pub summary: String,
}

#[derive(Serialize, Clone)]
pub struct ShotCopyDoneEvent {
    pub shot_name: String,
    pub ok: bool,
}

#[derive(Serialize)]
pub struct BatchUpdateResult {
    pub ok_count: usize,
    pub total_count: usize,
    pub errors: Vec<String>,
}

pub fn format_bytes_human(bytes: u64) -> String {
    let mut n = bytes as f64;
    for unit in ["B", "KB", "MB", "GB", "TB"] {
        if n < 1024.0 || unit == "TB" {
            return if unit == "B" {
                format!("{n:.0} {unit}")
            } else {
                format!("{n:.1} {unit}")
            };
        }
        n /= 1024.0;
    }
    format!("{bytes} B")
}

async fn active_kitsu_session(state: &State<'_, AppState>) -> Result<KitsuSessionInfo, String> {
    let guard = state.kitsu_session.lock().await;
    guard
        .clone()
        .filter(|s| s.authenticated && !s.token.is_empty())
        .ok_or_else(|| "Not connected to Kitsu. Click KITSU... to sign in.".to_string())
}

async fn store_kitsu_session(state: &State<'_, AppState>, sess: KitsuSessionInfo) {
    let mut guard = state.kitsu_session.lock().await;
    *guard = Some(sess);
}

#[tauri::command]
async fn get_initial_state(state: State<'_, AppState>) -> Result<InitialStatePayload, String> {
    let session = load_session();
    let theme = read_shared_theme();
    let mut kitsu_session = probe_sso_session().await;
    if kitsu_session.is_none()
        && !session.kitsu_url.trim().is_empty()
        && !session.kitsu_token.trim().is_empty()
    {
        kitsu_session = Some(KitsuSessionInfo {
            authenticated: true,
            api_url: normalize_api_url(&session.kitsu_url),
            token: session.kitsu_token.clone(),
            refresh_token: session.kitsu_refresh_token.clone(),
            user_id: session.kitsu_user_id.clone(),
            user_name: if session.kitsu_user_name.trim().is_empty() {
                "Kitsu User".into()
            } else {
                session.kitsu_user_name.clone()
            },
            verify_ssl: session.kitsu_verify_ssl,
            active_project_id: session.kitsu_project_id.clone(),
            active_project_name: session.kitsu_project_name.clone(),
        });
    }
    if let Some(ref ks) = kitsu_session {
        store_kitsu_session(&state, ks.clone()).await;
    }
    let paste_to = session.paste_to.clone();
    let free_space_text = tokio::task::spawn_blocking(move || {
        if paste_to.trim().is_empty() {
            String::new()
        } else {
            get_free_space_bytes(Path::new(paste_to.trim()))
                .map(|b| format!("Free: {}", format_bytes_human(b)))
                .unwrap_or_default()
        }
    })
    .await
    .unwrap_or_default();

    Ok(InitialStatePayload {
        session,
        theme,
        kitsu_session,
        free_space_text,
    })
}

#[tauri::command]
async fn save_session_state(session: SessionData) -> Result<(), String> {
    save_session(&session)
}

#[tauri::command]
async fn get_free_space(path: String) -> Result<String, String> {
    tokio::task::spawn_blocking(move || {
        if path.trim().is_empty() {
            return String::new();
        }
        get_free_space_bytes(Path::new(path.trim()))
            .map(|b| format!("Free: {}", format_bytes_human(b)))
            .unwrap_or_default()
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
async fn browse_folder(title: String) -> Result<Option<String>, String> {
    tokio::task::spawn_blocking(move || {
        rfd::FileDialog::new()
            .set_title(&title)
            .pick_folder()
            .map(|p| p.to_string_lossy().into_owned())
    })
    .await
    .map_err(|e| e.to_string())
}

#[tauri::command]
async fn browse_files(title: String) -> Result<Vec<String>, String> {
    tokio::task::spawn_blocking(move || {
        rfd::FileDialog::new()
            .set_title(&title)
            .add_filter(
                "Shot Lists & Media",
                &["csv", "xlsx", "xlsm", "txt", "nk", "png", "jpg", "jpeg", "webp"],
            )
            .pick_files()
            .unwrap_or_default()
            .into_iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect()
    })
    .await
    .map_err(|e| e.to_string())
}

fn imported_to_shot(imp: ImportedShot) -> Shot {
    let hint_ver = if !imp.version.is_empty() && !imp.dept.is_empty() && !imp.version.contains(&imp.dept) {
        format!("{}-{}", imp.version, imp.dept)
    } else {
        imp.version
    };
    Shot {
        id: Uuid::new_v4().to_string()[..8].to_string(),
        seq: imp.seq,
        name: imp.name,
        frames: imp.frames,
        dept: imp.dept,
        source: imp.source,
        hint_version: hint_ver,
        selected: true,
        ..Default::default()
    }
}

#[tauri::command]
async fn import_shots_from_paths(
    paths: Vec<String>,
    gemini_api_key: Option<String>,
) -> Result<Vec<Shot>, String> {
    let key = gemini_api_key.unwrap_or_default();
    let mut out = Vec::new();
    for raw in paths {
        let p = PathBuf::from(raw.trim());
        let ext = p
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "bmp" | "webp") && !key.trim().is_empty()
        {
            if let Ok(parsed) = extract_shots_from_image_gemini(&p, &key).await {
                for imp in parsed {
                    out.push(imported_to_shot(imp));
                }
                continue;
            }
        }
        let p_clone = p.clone();
        let parsed = tokio::task::spawn_blocking(move || -> Result<Vec<Shot>, String> {
            let mut local_out = Vec::new();
            if p_clone.is_dir() {
                let mut seen_names = std::collections::HashSet::new();
                if let Ok(entries) = std::fs::read_dir(&p_clone) {
                    for e in entries.flatten() {
                        let ep = e.path();
                        let name = e.file_name().to_string_lossy().to_string();
                        if name.starts_with('.') {
                            continue;
                        }
                        if ep.is_dir() {
                            if seen_names.insert(name.clone()) {
                                local_out.push(Shot {
                                    id: Uuid::new_v4().to_string()[..8].to_string(),
                                    seq: p_clone
                                        .file_name()
                                        .and_then(|s| s.to_str())
                                        .unwrap_or("")
                                        .to_string(),
                                    name,
                                    frames: None,
                                    source: "Folder".into(),
                                    selected: true,
                                    ..Default::default()
                                });
                            }
                        } else if ep.is_file() {
                            let fext = ep
                                .extension()
                                .and_then(|s| s.to_str())
                                .unwrap_or("")
                                .to_ascii_lowercase();
                            if matches!(fext.as_str(), "mov" | "mp4" | "mxf" | "avi" | "mkv") {
                                if let Some(imp) = parse_media_file_path(&ep) {
                                    if seen_names.insert(imp.name.clone()) {
                                        local_out.push(imported_to_shot(imp));
                                    }
                                }
                            }
                        }
                    }
                }
                return Ok(local_out);
            }
            let e2 = p_clone
                .extension()
                .and_then(|e| e.to_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            let list = match e2.as_str() {
                "mov" | "mp4" | "mxf" | "avi" | "mkv" | "exr" | "dpx" | "tif" | "tiff" => {
                    parse_media_file_path(&p_clone).into_iter().collect()
                }
                "csv" | "tsv" => parse_csv_file(&p_clone)?,
                "xlsx" | "xlsm" | "xls" => parse_excel_file(&p_clone)?,
                "png" | "jpg" | "jpeg" | "bmp" | "webp" => extract_shots_from_image(&p_clone)?,
                "nk" | "txt" => {
                    let txt = std::fs::read_to_string(&p_clone)
                        .map_err(|e| format!("Read error: {e}"))?;
                    parse_shots_from_text(&txt)
                }
                _ => {
                    let txt = std::fs::read_to_string(&p_clone).unwrap_or_default();
                    parse_shots_from_text(&txt)
                }
            };
            for imp in list {
                local_out.push(imported_to_shot(imp));
            }
            Ok(local_out)
        })
        .await
        .map_err(|e| e.to_string())??;
        out.extend(parsed);
    }
    Ok(out)
}

#[tauri::command]
async fn import_shots_from_text(text: String) -> Result<Vec<Shot>, String> {
    let parsed = parse_shots_from_text(&text);
    Ok(parsed.into_iter().map(imported_to_shot).collect())
}

#[tauri::command]
async fn scan_all_shots(
    state: State<'_, AppState>,
    mut shots: Vec<Shot>,
    settings: ScanSettings,
) -> Result<Vec<Shot>, String> {
    if state.transfer_active.load(Ordering::SeqCst)
        || state
            .scan_active
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
    {
        return Err("Busy: another scan or transfer is already running".into());
    }
    let _guard = ActiveFlagGuard(state.scan_active.clone());
    tokio::task::spawn_blocking(move || {
        scan_shots(&mut shots, &settings)?;
        Ok(shots)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn dry_run_transfer(
    shots: Vec<Shot>,
    settings: ScanSettings,
) -> Result<DryRunSummary, String> {
    tokio::task::spawn_blocking(move || Ok(preflight_dry_run(&shots, &settings)))
        .await
        .map_err(|e| e.to_string())?
}

fn parse_revision_from_version(ver_text: &str) -> Option<i32> {
    let re = Regex::new(r"(?i)v(\d+)").ok()?;
    re.captures(ver_text)
        .and_then(|c| c.get(1))
        .and_then(|m| m.as_str().parse::<i32>().ok())
}

#[allow(clippy::too_many_arguments)]
async fn publish_single_shot_to_kitsu(
    app_c: AppHandle,
    api_c: KitsuApi,
    mut ks_c: KitsuSessionInfo,
    shot: Shot,
    settings_c: ScanSettings,
    copy_from_c: PathBuf,
    paste_to_c: PathBuf,
    dailies_c: String,
    ff_c: Option<String>,
    nmap_c: Arc<HashMap<String, String>>,
    kidx_c: Arc<ShotIndex>,
    targets_c: Arc<Vec<crate::core::models::KitsuPublishTarget>>,
    proj_id: String,
    upload_mp4: bool,
    burnin_slate: bool,
    sem_c: Arc<tokio::sync::Semaphore>,
) {
    let _permit = match sem_c.acquire().await {
        Ok(p) => p,
        Err(_) => return,
    };
    let unit_opt = shot.scan.as_ref().and_then(|sc| sc.units.first());
    let dest_path = if let Some(unit) = unit_opt {
        if let Some(ref sc) = shot.scan {
            if !sc.dest.trim().is_empty() {
                sc.dest.clone()
            } else {
                destination_base(
                    unit,
                    settings_c.consistent_path,
                    &copy_from_c,
                    &paste_to_c,
                    &dailies_c,
                )
                .to_string_lossy()
                .into_owned()
            }
        } else {
            String::new()
        }
    } else if !paste_to_c.as_os_str().is_empty() {
        paste_to_c.join(&shot.name).to_string_lossy().into_owned()
    } else {
        shot.name.clone()
    };

    let shot_id = if !shot.kitsu_shot_id.trim().is_empty() {
        shot.kitsu_shot_id.clone()
    } else {
        nmap_c
            .get(&shot.name.trim().to_ascii_lowercase())
            .cloned()
            .or_else(|| {
                let hits = kidx_c.match_folder(&shot.name);
                hits.first()
                    .and_then(|h| nmap_c.get(&h.trim().to_ascii_lowercase()))
                    .cloned()
            })
            .unwrap_or_default()
    };
    if shot_id.is_empty() {
        let _ = app_c.emit(
            "transfer-log",
            format!("[Kitsu {}] Skipped: shot not found in Kitsu project.", shot.name),
        );
        return;
    }

    let ver_text = shot
        .scan
        .as_ref()
        .map(|sc| sc.version_text.clone())
        .unwrap_or_default();
    let revision = parse_revision_from_version(&ver_text);
    let temp_dir = std::env::temp_dir().join(format!("dkt_prev_{}", shot.id));
    let mut preview_file: Option<PathBuf> = None;

    if let (Some(ref ff), Some(unit)) = (&ff_c, unit_opt) {
        let src_files = unit.copy_files.clone();
        let ff_bin = ff.clone();
        let td = temp_dir.clone();
        let sname = shot.name.clone();
        let vtxt = ver_text.clone();
        preview_file = tokio::task::spawn_blocking(move || {
            let mut p_out: Option<PathBuf> = None;
            if upload_mp4 {
                let slate = if burnin_slate {
                    format!("{sname} {vtxt}").trim().to_string()
                } else {
                    String::new()
                };
                let out_mp4 = td.join(format!("{sname}_preview.mp4"));
                if let Ok(p) = render_preview_mp4(&ff_bin, &src_files, &out_mp4, &slate) {
                    p_out = Some(p);
                }
            }
            if p_out.is_none() {
                let out_jpg = td.join(format!("{sname}_frame1.jpg"));
                if let Ok(p) = capture_first_frame_jpg(&ff_bin, &src_files, &out_jpg) {
                    p_out = Some(p);
                }
            }
            p_out
        })
        .await
        .unwrap_or(None);
    }

    let primary = &targets_c[0];
    match api_c
        .update_shot_task(
            &mut ks_c,
            &proj_id,
            &shot_id,
            &primary.task_type,
            &primary.status,
            &dest_path,
            preview_file.as_deref(),
            revision,
        )
        .await
    {
        Ok(()) => {
            let mut updated_cols = vec![format!("{}->{}", primary.task_type, primary.status)];
            for extra in targets_c.iter().skip(1) {
                if extra.task_type.eq_ignore_ascii_case(&primary.task_type) {
                    continue;
                }
                if api_c
                    .update_shot_task(
                        &mut ks_c,
                        &proj_id,
                        &shot_id,
                        &extra.task_type,
                        &extra.status,
                        &dest_path,
                        None,
                        None,
                    )
                    .await
                    .is_ok()
                {
                    updated_cols.push(format!("{}->{}", extra.task_type, extra.status));
                }
            }
            let summary = updated_cols.join(" | ");
            let _ = app_c.emit(
                "transfer-log",
                format!("[Kitsu {}] Published: {}", shot.name, summary),
            );
            let _ = app_c.emit(
                "kitsu-shot-updated",
                KitsuShotUpdatedEvent {
                    shot_id: shot.id.clone(),
                    shot_name: shot.name.clone(),
                    summary,
                },
            );
        }
        Err(e) => {
            let _ = app_c.emit(
                "transfer-log",
                format!("[Kitsu {}] Publish failed: {e}", shot.name),
            );
        }
    }
    let _ = std::fs::remove_dir_all(&temp_dir);
}

async fn publish_shots_to_kitsu(
    app_log: AppHandle,
    kitsu_api: KitsuApi,
    mut ks: KitsuSessionInfo,
    shots: Vec<Shot>,
    settings: ScanSettings,
    pub_cfg: KitsuPublishConfig,
    ff_bin_cfg: String,
) {
    let targets: Vec<_> = pub_cfg
        .targets
        .into_iter()
        .filter(|t| t.enabled && !t.task_type.trim().is_empty() && !t.status.trim().is_empty())
        .collect();
    if targets.is_empty() {
        let _ = app_log.emit(
            "transfer-log",
            "Kitsu Publish skipped: no target department checked.",
        );
        return;
    }

    let copy_from = PathBuf::from(settings.copy_from.trim());
    let paste_to = PathBuf::from(settings.paste_to.trim());
    let dailies = dailies_folder_name(settings.dailies);
    let ffmpeg_opt = find_ffmpeg(&ff_bin_cfg);

    let mut k_name_map: HashMap<String, String> = HashMap::new();
    let mut k_names: Vec<String> = Vec::new();
    if let Ok(kshots) = kitsu_api
        .get_shots_enriched(&mut ks, &pub_cfg.project_id, None, None, false, false)
        .await
    {
        for k in kshots {
            k_name_map.insert(k.name.trim().to_ascii_lowercase(), k.id);
            k_names.push(k.name);
        }
    }

    let k_index = Arc::new(ShotIndex::new(&k_names));
    let name_map_arc = Arc::new(k_name_map);
    let targets_arc = Arc::new(targets);
    let sem = Arc::new(tokio::sync::Semaphore::new(2));
    let mut handles = Vec::new();

    for shot in shots {
        if !shot.selected {
            continue;
        }
        handles.push(tokio::spawn(publish_single_shot_to_kitsu(
            app_log.clone(),
            kitsu_api.clone(),
            ks.clone(),
            shot,
            settings.clone(),
            copy_from.clone(),
            paste_to.clone(),
            dailies.clone(),
            ffmpeg_opt.clone(),
            name_map_arc.clone(),
            k_index.clone(),
            targets_arc.clone(),
            pub_cfg.project_id.clone(),
            pub_cfg.upload_mp4,
            pub_cfg.burnin_slate,
            sem.clone(),
        )));
    }

    for h in handles {
        let _ = h.await;
    }
}

#[tauri::command]
async fn start_transfer(
    app: AppHandle,
    state: State<'_, AppState>,
    shots: Vec<Shot>,
    settings: ScanSettings,
    kitsu_publish: Option<KitsuPublishConfig>,
    ffmpeg_path: Option<String>,
) -> Result<(), String> {
    let jobs = build_jobs(&shots, &settings);
    if jobs.is_empty() {
        return Err("No scanned files ready to transfer".into());
    }
    if state.scan_active.load(Ordering::SeqCst)
        || state
            .transfer_active
            .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
            .is_err()
    {
        return Err("Busy: another scan or transfer is already running".into());
    }
    let _transfer_guard = ActiveFlagGuard(state.transfer_active.clone());

    let ctrl = TransferControl::default();
    {
        let mut guard = state.transfer_ctrl.lock().map_err(|e| e.to_string())?;
        *guard = Some(ctrl.clone());
    }

    let active_kitsu = state.kitsu_session.lock().await.clone();
    let kitsu_api = state.kitsu_api.clone();

    let app_prog = app.clone();
    let app_log = app.clone();
    let hash_kind = HashKind::from_str_loose(&settings.hash_kind);
    let threads = if settings.auto_threads {
        crate::engine::copy_engine::recommended_auto_threads(
            Path::new(settings.copy_from.trim()),
            Path::new(settings.paste_to.trim()),
        )
    } else {
        settings.threads
    };
    let ff_bin_cfg = ffmpeg_path.unwrap_or_default();

    let shots_by_name: HashMap<String, Shot> = shots
        .iter()
        .filter(|s| s.selected)
        .map(|s| (s.name.clone(), s.clone()))
        .collect();

    // Streaming per-shot Kitsu publisher: runs concurrently as soon as each shot finishes copying
    let shot_pub_tx: Option<tokio::sync::mpsc::UnboundedSender<Shot>> = if let (Some(pub_cfg), Some(mut ksess)) = (kitsu_publish, active_kitsu) {
        let targets: Vec<_> = pub_cfg
            .targets
            .into_iter()
            .filter(|t| t.enabled && !t.task_type.trim().is_empty() && !t.status.trim().is_empty())
            .collect();
        if pub_cfg.enabled && ksess.authenticated && !pub_cfg.project_id.trim().is_empty() && !targets.is_empty() {
            let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<Shot>();
            let app_d = app.clone();
            let api_d = kitsu_api.clone();
            let settings_d = settings.clone();
            let ff_d = ff_bin_cfg.clone();
            let proj_id = pub_cfg.project_id.clone();
            let upload_mp4 = pub_cfg.upload_mp4;
            let burnin_slate = pub_cfg.burnin_slate;
            tauri::async_runtime::spawn(async move {
                let copy_from = PathBuf::from(settings_d.copy_from.trim());
                let paste_to = PathBuf::from(settings_d.paste_to.trim());
                let dailies = dailies_folder_name(settings_d.dailies);
                let ffmpeg_opt = find_ffmpeg(&ff_d);
                let mut k_name_map: HashMap<String, String> = HashMap::new();
                let mut k_names: Vec<String> = Vec::new();
                if let Ok(kshots) = api_d.get_shots_enriched(&mut ksess, &proj_id, None, None, false, false).await {
                    for k in kshots {
                        k_name_map.insert(k.name.trim().to_ascii_lowercase(), k.id);
                        k_names.push(k.name);
                    }
                }
                let k_index = Arc::new(ShotIndex::new(&k_names));
                let nmap_arc = Arc::new(k_name_map);
                let targets_arc = Arc::new(targets);
                let sem = Arc::new(tokio::sync::Semaphore::new(2));
                while let Some(sh) = rx.recv().await {
                    tokio::spawn(publish_single_shot_to_kitsu(
                        app_d.clone(),
                        api_d.clone(),
                        ksess.clone(),
                        sh,
                        settings_d.clone(),
                        copy_from.clone(),
                        paste_to.clone(),
                        dailies.clone(),
                        ffmpeg_opt.clone(),
                        nmap_arc.clone(),
                        k_index.clone(),
                        targets_arc.clone(),
                        proj_id.clone(),
                        upload_mp4,
                        burnin_slate,
                        sem.clone(),
                    ));
                }
            });
            Some(tx)
        } else {
            None
        }
    } else {
        None
    };

    let app_done = app.clone();
    std::thread::spawn(move || {
        let _ = app_log.emit(
            "transfer-log",
            format!(
                "Starting shot-ordered transfer of {} file(s) ({threads} threads, verify={}, hash={})...",
                jobs.len(),
                settings.verify,
                hash_kind.as_str()
            ),
        );
        let res: TransferProgress = execute_copy_jobs(
            &jobs,
            settings.overwrite,
            settings.verify,
            &hash_kind,
            threads,
            settings.bandwidth_mb_s,
            settings.strict_fsync,
            ctrl,
            |prog| {
                let _ = app_prog.emit("transfer-progress", prog);
            },
            |msg| {
                let _ = app_log.emit("transfer-log", msg);
            },
            |sname, ok| {
                let _ = app_done.emit("shot-copy-done", ShotCopyDoneEvent { shot_name: sname.clone(), ok });
                if ok {
                    if let (Some(tx), Some(sh)) = (&shot_pub_tx, shots_by_name.get(&sname)) {
                        let _ = tx.send(sh.clone());
                    }
                }
            },
        );
        drop(shot_pub_tx);
        let _ = app_log.emit(
            "transfer-log",
            format!(
                "Transfer finished: {}/{} done, {} skipped, {} failed ({:.1} MB/s)",
                res.done_files, res.total_files, res.skipped_files, res.failed_files, res.rate_mb_s
            ),
        );
    });

    Ok(())
}

#[tauri::command]
async fn pause_transfer(state: State<'_, AppState>, paused: bool) -> Result<(), String> {
    let guard = state.transfer_ctrl.lock().map_err(|e| e.to_string())?;
    if let Some(ctrl) = guard.as_ref() {
        ctrl.paused.store(paused, Ordering::Relaxed);
    }
    Ok(())
}

#[tauri::command]
async fn stop_transfer(state: State<'_, AppState>) -> Result<(), String> {
    let guard = state.transfer_ctrl.lock().map_err(|e| e.to_string())?;
    if let Some(ctrl) = guard.as_ref() {
        ctrl.stop.store(true, Ordering::Relaxed);
    }
    Ok(())
}

#[tauri::command]
async fn run_radar_check(settings: ScanSettings) -> Result<Vec<RadarItem>, String> {
    tokio::task::spawn_blocking(move || run_radar(&settings))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn run_dest_qc(paste_to: String, scan_types: Vec<String>) -> Result<Vec<String>, String> {
    tokio::task::spawn_blocking(move || run_dest_check(&paste_to, &scan_types))
        .await
        .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn kitsu_probe_sso(state: State<'_, AppState>) -> Result<Option<KitsuSessionInfo>, String> {
    let res = probe_sso_session().await;
    if let Some(ref s) = res {
        store_kitsu_session(&state, s.clone()).await;
    }
    Ok(res)
}

#[tauri::command]
async fn kitsu_login_full(
    state: State<'_, AppState>,
    host: String,
    email: String,
    password: String,
    totp: String,
    verify_ssl: bool,
) -> Result<KitsuSessionInfo, String> {
    let sess = state
        .kitsu_api
        .login(&host, &email, &password, &totp, verify_ssl)
        .await?;
    store_kitsu_session(&state, sess.clone()).await;
    Ok(sess)
}

#[tauri::command]
async fn kitsu_connect_token(
    state: State<'_, AppState>,
    host: String,
    token: String,
    verify_ssl: bool,
) -> Result<KitsuSessionInfo, String> {
    let sess = state
        .kitsu_api
        .connect_with_token(&host, &token, verify_ssl)
        .await?;
    store_kitsu_session(&state, sess.clone()).await;
    Ok(sess)
}

#[tauri::command]
async fn kitsu_logout(state: State<'_, AppState>) -> Result<(), String> {
    let mut guard = state.kitsu_session.lock().await;
    if let Some(ref mut s) = *guard {
        state.kitsu_api.logout(s).await;
    }
    *guard = None;
    Ok(())
}

#[tauri::command]
async fn kitsu_list_projects(
    state: State<'_, AppState>,
    open_only: Option<bool>,
) -> Result<Vec<KitsuProject>, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let res = state
        .kitsu_api
        .list_projects(&mut sess, open_only.unwrap_or(true))
        .await?;
    store_kitsu_session(&state, sess).await;
    Ok(res)
}

#[tauri::command]
async fn kitsu_fetch_project_meta(
    state: State<'_, AppState>,
    project_id: String,
) -> Result<KitsuProjectMetaPayload, String> {
    let sess = active_kitsu_session(&state).await?;
    let mut s1 = sess.clone();
    let mut s2 = sess.clone();
    let mut s3 = sess.clone();
    let mut s4 = sess.clone();
    let mut s5 = sess.clone();
    let (ep_res, seq_res, tt_res, st_res, persons) = tokio::join!(
        state.kitsu_api.list_episodes(&mut s1, &project_id),
        state.kitsu_api.list_sequences(&mut s2, &project_id, None),
        state.kitsu_api.list_task_types(&mut s3, &project_id),
        state.kitsu_api.list_task_statuses(&mut s4, &project_id),
        state.kitsu_api.list_persons(&mut s5),
    );
    Ok(KitsuProjectMetaPayload {
        episodes: ep_res.unwrap_or_default(),
        sequences: seq_res.unwrap_or_default(),
        task_types: tt_res.unwrap_or_default(),
        task_statuses: st_res.unwrap_or_default(),
        persons,
    })
}

#[tauri::command]
async fn kitsu_browse_shots(
    state: State<'_, AppState>,
    project_id: String,
    episode_id: Option<String>,
    sequence_id: Option<String>,
    include_canceled: Option<bool>,
) -> Result<Vec<KitsuShotRecord>, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let res = state
        .kitsu_api
        .get_shots_enriched(
            &mut sess,
            &project_id,
            episode_id.as_deref(),
            sequence_id.as_deref(),
            include_canceled.unwrap_or(false),
            true,
        )
        .await?;
    store_kitsu_session(&state, sess).await;
    Ok(res)
}

#[tauri::command]
async fn kitsu_get_thumbnail(
    state: State<'_, AppState>,
    preview_file_id: String,
) -> Result<Option<String>, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let uri = state
        .kitsu_api
        .download_thumbnail_data_uri(&mut sess, &preview_file_id)
        .await;
    Ok(uri)
}

#[tauri::command]
async fn kitsu_sync_shots(
    state: State<'_, AppState>,
    project_id: String,
    mut shots: Vec<Shot>,
) -> Result<KitsuSyncPayload, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let kshots = state
        .kitsu_api
        .get_shots_enriched(&mut sess, &project_id, None, None, false, true)
        .await?;
    let task_types = state
        .kitsu_api
        .list_task_types(&mut sess, &project_id)
        .await
        .unwrap_or_default();
    let task_statuses = state
        .kitsu_api
        .list_task_statuses(&mut sess, &project_id)
        .await
        .unwrap_or_default();
    let persons = state.kitsu_api.list_persons(&mut sess).await;
    store_kitsu_session(&state, sess).await;

    let k_names: Vec<String> = kshots.iter().map(|k| k.name.clone()).collect();
    let k_index = ShotIndex::new(&k_names);
    let by_name: HashMap<String, KitsuShotRecord> = kshots
        .into_iter()
        .map(|k| (k.name.trim().to_ascii_lowercase(), k))
        .collect();

    let mut matched_count = 0usize;
    for s in &mut shots {
        let matched_rec = by_name.get(&s.name.trim().to_ascii_lowercase()).or_else(|| {
            let hits = k_index.match_folder(&s.name);
            hits.first()
                .and_then(|h| by_name.get(&h.trim().to_ascii_lowercase()))
        });
        if let Some(ks) = matched_rec {
            matched_count += 1;
            s.kitsu_shot_id = ks.id.clone();
            if s.frames.is_none() {
                s.frames = ks.nb_frames;
            }
            if s.seq.trim().is_empty() && !ks.sequence_name.is_empty() {
                s.seq = ks.sequence_name.clone();
            }
            s.kitsu_summary = ks.summary.clone();
            s.kitsu_status = ks.summary.clone();
            s.thumbnail_id = ks.thumbnail_id.clone();
            s.assignees = ks.assignees.clone();
        }
    }

    Ok(KitsuSyncPayload {
        shots,
        matched_count,
        task_types,
        task_statuses,
        persons,
    })
}

#[tauri::command]
async fn kitsu_quick_fetch(
    state: State<'_, AppState>,
    project_id: String,
    task_type: String,
    statuses: Vec<String>,
    assignees: Vec<String>,
) -> Result<Vec<KitsuShotRecord>, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let all = state
        .kitsu_api
        .get_shots_enriched(&mut sess, &project_id, None, None, false, true)
        .await?;
    let uid = sess.user_id.clone();
    store_kitsu_session(&state, sess).await;
    Ok(filter_shots_quick_fetch(
        &all,
        &task_type,
        &statuses,
        &assignees,
        &uid,
    ))
}

#[tauri::command]
async fn kitsu_get_shot_notes(
    state: State<'_, AppState>,
    project_id: String,
    shot_id: String,
    task_type: String,
) -> Result<(String, Vec<KitsuCommentItem>), String> {
    let mut sess = active_kitsu_session(&state).await?;
    let task_types = state
        .kitsu_api
        .list_task_types(&mut sess, &project_id)
        .await
        .unwrap_or_default();
    let tt_by_name: HashMap<String, String> = task_types
        .into_iter()
        .map(|t| (t.name.trim().to_ascii_lowercase(), t.id))
        .collect();
    let statuses = state
        .kitsu_api
        .list_task_statuses(&mut sess, &project_id)
        .await
        .unwrap_or_default();
    let st_by_id: HashMap<String, String> = statuses
        .into_iter()
        .map(|s| {
            (
                s.id,
                if s.short_name.is_empty() {
                    s.name
                } else {
                    s.short_name
                },
            )
        })
        .collect();

    let shot_tasks = state.kitsu_api.get_shot_tasks(&mut sess, &shot_id).await?;
    let wanted_tt_id = tt_by_name
        .get(&task_type.trim().to_ascii_lowercase())
        .cloned()
        .unwrap_or_default();
    let task = shot_tasks
        .into_iter()
        .find(|t| t.get("task_type_id").and_then(|v| v.as_str()).unwrap_or("") == wanted_tt_id)
        .ok_or_else(|| format!("No '{task_type}' task found on this shot."))?;

    let task_id = task
        .get("id")
        .and_then(|v| v.as_str())
        .ok_or("Missing task id")?;
    let cur_st = task
        .get("task_status_id")
        .and_then(|v| v.as_str())
        .and_then(|id| st_by_id.get(id))
        .cloned()
        .unwrap_or_default();
    let comments = state
        .kitsu_api
        .get_task_comments(&mut sess, task_id, 20)
        .await?;
    store_kitsu_session(&state, sess).await;
    Ok((cur_st, comments))
}

#[tauri::command]
async fn kitsu_post_shot_note(
    state: State<'_, AppState>,
    project_id: String,
    shot_id: String,
    task_type: String,
    status: String,
    comment: String,
) -> Result<(), String> {
    let mut sess = active_kitsu_session(&state).await?;
    state
        .kitsu_api
        .update_shot_task(
            &mut sess,
            &project_id,
            &shot_id,
            &task_type,
            &status,
            &comment,
            None,
            None,
        )
        .await?;
    store_kitsu_session(&state, sess).await;
    Ok(())
}

#[tauri::command]
async fn kitsu_batch_update(
    state: State<'_, AppState>,
    project_id: String,
    shot_ids: Vec<String>,
    task_type: String,
    status: String,
    comment: String,
) -> Result<BatchUpdateResult, String> {
    let mut sess = active_kitsu_session(&state).await?;
    let mut ok_count = 0usize;
    let total_count = shot_ids.len();
    let mut errors = Vec::new();

    for sid in shot_ids {
        if sid.trim().is_empty() {
            continue;
        }
        match state
            .kitsu_api
            .update_shot_task(
                &mut sess,
                &project_id,
                &sid,
                &task_type,
                &status,
                &comment,
                None,
                None,
            )
            .await
        {
            Ok(()) => ok_count += 1,
            Err(e) => errors.push(format!("{sid}: {e}")),
        }
    }
    store_kitsu_session(&state, sess).await;
    Ok(BatchUpdateResult {
        ok_count,
        total_count,
        errors,
    })
}

#[tauri::command]
async fn render_shot_mp4(
    ffmpeg_path: String,
    files: Vec<String>,
    out_mp4: String,
    burnin_slate: String,
) -> Result<String, String> {
    tokio::task::spawn_blocking(move || {
        let bin = find_ffmpeg(&ffmpeg_path).ok_or("FFmpeg not found on PATH or Settings")?;
        let pfiles: Vec<PathBuf> = files.into_iter().map(PathBuf::from).collect();
        let out = render_preview_mp4(&bin, &pfiles, Path::new(&out_mp4), &burnin_slate)?;
        Ok(out.to_string_lossy().into_owned())
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn open_shot_in_rv(rv_path: String, target: String) -> Result<(), String> {
    launch_openrv(&rv_path, Path::new(&target))
}

#[tauri::command]
async fn compute_path_previews(
    copy_from: String,
    paste_to: String,
    consistent_path: bool,
    dailies: bool,
    sample_shot: Option<Shot>,
) -> Result<PathPreviewResult, String> {
    tokio::task::spawn_blocking(move || {
        let cf_str = copy_from.trim();
        let pt_str = paste_to.trim();
        let cf = PathBuf::from(cf_str);
        let pt = PathBuf::from(pt_str);

        let mut copy_warn = String::new();
        let mut paste_warn = String::new();

        let mut found_dir: Option<PathBuf> = None;
        let mut shot_name = String::new();

        if let Some(ref sh) = sample_shot {
            shot_name = sh.name.clone();
            if let Some(ref sc) = sh.scan {
                if let Some(u) = sc.units.first() {
                    found_dir = Some(u.path.clone());
                }
            }
        }

        if found_dir.is_none() && !cf_str.is_empty() && cf.is_dir() && !shot_name.is_empty() {
            found_dir = find_first_matching_dir(&cf, &shot_name);
            if found_dir.is_none() {
                copy_warn = format!("Folder for {shot_name} not found in COPY FROM");
            }
        }
        if !cf_str.is_empty() && !cf.is_dir() {
            copy_warn = "Source folder not found".into();
        }

        let copy_preview = if cf_str.is_empty() {
            String::new()
        } else if let Some(ref fd) = found_dir {
            fd.to_string_lossy().into_owned()
        } else {
            cf_str.to_string()
        };

        let dailies_str = dailies_folder_name(dailies);
        let paste_preview = if pt_str.is_empty() {
            String::new()
        } else if let Some(ref fd) = found_dir {
            if !consistent_path {
                let tail = fd.file_name().unwrap_or_default();
                if !dailies_str.is_empty() {
                    pt.join(&dailies_str).join(tail).to_string_lossy().into_owned()
                } else {
                    pt.join(tail).to_string_lossy().into_owned()
                }
            } else if let Ok(rel) = fd.strip_prefix(&cf) {
                pt.join(rel).to_string_lossy().into_owned()
            } else {
                pt.join(fd.file_name().unwrap_or_default()).to_string_lossy().into_owned()
            }
        } else {
            let tail = if shot_name.is_empty() { "<SHOT>" } else { &shot_name };
            if !dailies_str.is_empty() && !consistent_path {
                pt.join(&dailies_str).join(tail).to_string_lossy().into_owned()
            } else {
                pt.join(tail).to_string_lossy().into_owned()
            }
        };

        if !cf_str.is_empty() && !pt_str.is_empty() && pt.starts_with(&cf) {
            paste_warn = "PASTE TO is inside COPY FROM!".into();
        }

        Ok(PathPreviewResult {
            copy_preview,
            copy_warn,
            paste_preview,
            paste_warn,
        })
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn detect_openrv_paths() -> Result<Vec<String>, String> {
    tokio::task::spawn_blocking(discover_openrv_executables)
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
async fn open_external_url(url: String) -> Result<(), String> {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        std::process::Command::new("cmd")
            .args(["/C", "start", "", &url])
            .creation_flags(0x0800_0000)
            .spawn()
            .map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
async fn open_log_folder() -> Result<(), String> {
    let sp = session_file_path();
    let dir = sp.parent().unwrap_or_else(|| Path::new("."));
    let _ = std::fs::create_dir_all(dir);
    open_in_explorer(dir)
}

#[tauri::command]
async fn check_github_update() -> Result<String, String> {
    if let Ok(res) = crate::net::appvault::check_update_appvault(env!("CARGO_PKG_VERSION")).await {
        return Ok(format!(
            "{} (AppVault{})",
            res.latest_version,
            if res.has_update { " - NEW" } else { " - Up to date" }
        ));
    }
    let client = reqwest::Client::builder()
        .user_agent(concat!("DataKitsuTools/", env!("CARGO_PKG_VERSION")))
        .timeout(std::time::Duration::from_secs(10))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client
        .get("https://api.github.com/repos/thomasthinhvu/data-kitsu-tools/releases/latest")
        .send()
        .await
        .map_err(|e| format!("Cannot reach GitHub: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("GitHub HTTP {}", resp.status()));
    }
    let val: serde_json::Value = resp.json().await.map_err(|e| e.to_string())?;
    Ok(val["tag_name"].as_str().unwrap_or(env!("CARGO_PKG_VERSION")).to_string())
}

#[tauri::command]
async fn rollback_app_update() -> Result<String, String> {
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    crate::net::appvault::rollback_latest_backup(&exe)
}

#[tauri::command]
async fn get_transfer_history(limit: Option<usize>) -> Result<Vec<serde_json::Value>, String> {
    Ok(crate::engine::copy_engine::read_recent_journal(limit.unwrap_or(30)))
}

#[tauri::command]
async fn read_changelog_md() -> Result<String, String> {
    let md = include_str!("../../README.md");
    Ok(md.to_string())
}

#[tauri::command]
async fn quicklook_frame(ffmpeg_path: String, file_path: String) -> Result<String, String> {
    tokio::task::spawn_blocking(move || {
        let ff = find_ffmpeg(&ffmpeg_path).ok_or("FFmpeg not found for QuickLook")?;
        let p = PathBuf::from(&file_path);
        let out_jpg = std::env::temp_dir().join("dkt_quicklook.jpg");
        if p.is_dir() {
            let mut imgs: Vec<PathBuf> = std::fs::read_dir(&p)
                .ok()
                .into_iter()
                .flatten()
                .flatten()
                .map(|e| e.path())
                .filter(|x| x.is_file())
                .collect();
            imgs.sort();
            capture_contact_sheet_jpg(&ff, &imgs, &out_jpg)?;
        } else {
            let _meta = probe_media_metadata(&ff, &p);
            capture_first_frame_jpg(&ff, &[p], &out_jpg)?;
        }
        let bytes = std::fs::read(&out_jpg).map_err(|e| e.to_string())?;
        let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
        Ok(format!("data:image/jpeg;base64,{b64}"))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn open_shots_in_rv(
    rv_path: String,
    folders: Vec<String>,
    fps: f64,
    wipe: bool,
) -> Result<(), String> {
    let pfolders: Vec<PathBuf> = folders.into_iter().map(PathBuf::from).collect();
    launch_openrv_multi(&rv_path, &pfolders, fps, wipe)
}

#[tauri::command]
async fn update_kitsu_now(
    app: AppHandle,
    state: State<'_, AppState>,
    shots: Vec<Shot>,
    settings: ScanSettings,
    kitsu_publish: KitsuPublishConfig,
    ffmpeg_path: String,
) -> Result<(), String> {
    let ksess = active_kitsu_session(&state).await?;
    if kitsu_publish.project_id.trim().is_empty() {
        return Err("Select a Kitsu project first.".into());
    }
    let kitsu_api = state.kitsu_api.clone();
    tauri::async_runtime::spawn(publish_shots_to_kitsu(
        app,
        kitsu_api,
        ksess,
        shots,
        settings,
        kitsu_publish,
        ffmpeg_path,
    ));
    Ok(())
}

#[tauri::command]
async fn check_shots_dest_files(
    shots: Vec<Shot>,
    settings: ScanSettings,
) -> Result<Vec<String>, String> {
    tokio::task::spawn_blocking(move || {
        let copy_from = PathBuf::from(settings.copy_from.trim());
        let paste_to = PathBuf::from(settings.paste_to.trim());
        let dailies = dailies_folder_name(settings.dailies);
        let exts = allowed_extensions(&settings.scan_types);
        let mut out = Vec::new();

        for shot in shots {
            let Some(ref sc) = shot.scan else {
                out.push(format!("{}: not scanned yet", shot.name));
                continue;
            };
            if sc.units.is_empty() {
                out.push(format!("{}: no source units", shot.name));
                continue;
            }
            for u in &sc.units {
                let dest_dir = destination_base(
                    u,
                    settings.consistent_path,
                    &copy_from,
                    &paste_to,
                    &dailies,
                );
                if !dest_dir.is_dir() {
                    out.push(format!("{} [{}]: Dest missing ({})", shot.name, u.label, dest_dir.display()));
                    continue;
                }
                let files = folder_files_matching(&dest_dir, &exts);
                let qc = inspect_sequence_qc(&files, shot.frames);
                out.push(format!(
                    "{} [{}]: {} ({} file(s)) — {}",
                    shot.name,
                    u.label,
                    if qc.healthy { "OK" } else { "ISSUE" },
                    qc.total,
                    qc.summary
                ));
            }
        }
        Ok(out)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn reveal_in_explorer(target: String) -> Result<(), String> {
    open_in_explorer(Path::new(&target))
}

#[tauri::command]
async fn retry_failed_jobs(
    app: AppHandle,
    state: State<'_, AppState>,
    jobs: Vec<CopyJob>,
    settings: ScanSettings,
) -> Result<(), String> {
    if jobs.is_empty() {
        return Err("No failed jobs to retry".into());
    }
    let ctrl = TransferControl::default();
    {
        let mut guard = state.transfer_ctrl.lock().map_err(|e| e.to_string())?;
        *guard = Some(ctrl.clone());
    }
    let app_prog = app.clone();
    let app_log = app.clone();
    let hash_kind = HashKind::from_str_loose(&settings.hash_kind);
    let threads = if settings.auto_threads {
        crate::engine::copy_engine::recommended_auto_threads(
            Path::new(settings.copy_from.trim()),
            Path::new(settings.paste_to.trim()),
        )
    } else {
        settings.threads
    };
    std::thread::spawn(move || {
        let _ = app_log.emit("transfer-log", format!("Retrying {} failed file(s)...", jobs.len()));
        let res = execute_copy_jobs(
            &jobs,
            true,
            settings.verify,
            &hash_kind,
            threads,
            settings.bandwidth_mb_s,
            settings.strict_fsync,
            ctrl,
            |prog| {
                let _ = app_prog.emit("transfer-progress", prog);
            },
            |msg| {
                let _ = app_log.emit("transfer-log", msg);
            },
            |_, _| {},
        );
        let _ = app_log.emit(
            "transfer-log",
            format!("Retry finished: {}/{} done, {} failed", res.done_files, res.total_files, res.failed_files),
        );
    });
    Ok(())
}

#[tauri::command]
async fn export_delivery_manifest(shots: Vec<Shot>) -> Result<Option<String>, String> {
    tokio::task::spawn_blocking(move || {
        let Some(path) = rfd::FileDialog::new()
            .set_title("Export Delivery Manifest (CSV)")
            .set_file_name("delivery_manifest.csv")
            .add_filter("CSV", &["csv"])
            .save_file()
        else {
            return Ok(None);
        };
        let esc = |s: &str| format!("\"{}\"", s.replace('"', "\"\""));
        let mut lines = vec![
            "Shot,Seq,Version,ExpectedFrames,FoundFiles,TotalBytes,Source,Destination,Status,QC".to_string()
        ];
        for sh in shots {
            let (ver, found, bytes, src, dst, status, qc) = match &sh.scan {
                Some(sc) => {
                    let tb: u64 = sc.units.iter().map(|u| u.total_bytes).sum();
                    (
                        sc.version_text.as_str(),
                        sc.found.to_string(),
                        tb.to_string(),
                        sc.source.as_str(),
                        sc.dest.as_str(),
                        sh.category(),
                        sc.qc_summary.as_str(),
                    )
                }
                None => ("", "0".into(), "0".into(), "", "", "pending", ""),
            };
            lines.push(format!(
                "{},{},{},{},{},{},{},{},{},{}",
                esc(&sh.name),
                esc(&sh.seq),
                esc(ver),
                sh.frames.map(|f| f.to_string()).unwrap_or_default(),
                found,
                bytes,
                esc(src),
                esc(dst),
                esc(status),
                esc(qc),
            ));
        }
        std::fs::write(&path, lines.join("\r\n")).map_err(|e| format!("Write CSV failed: {e}"))?;
        Ok(Some(path.to_string_lossy().into_owned()))
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn set_watch_folder(
    app: AppHandle,
    state: State<'_, AppState>,
    folder: String,
    enabled: bool,
) -> Result<(), String> {
    let mut guard = state.watch_handle.lock().map_err(|e| e.to_string())?;
    *guard = None;
    if !enabled || folder.trim().is_empty() {
        return Ok(());
    }
    let root = PathBuf::from(folder.trim());
    if !root.is_dir() {
        return Err("Watch folder does not exist".into());
    }
    let app_c = app.clone();
    let last_emit = Arc::new(Mutex::new(std::time::Instant::now() - std::time::Duration::from_secs(10)));
    let mut watcher = notify::recommended_watcher(move |res: Result<notify::Event, notify::Error>| {
        if let Ok(ev) = res {
            if matches!(
                ev.kind,
                notify::EventKind::Create(_) | notify::EventKind::Modify(_) | notify::EventKind::Remove(_)
            ) {
                if let Ok(mut ts) = last_emit.lock() {
                    if ts.elapsed() >= std::time::Duration::from_secs(3) {
                        *ts = std::time::Instant::now();
                        let _ = app_c.emit("watch-folder-changed", true);
                    }
                }
            }
        }
    })
    .map_err(|e| format!("Watch failed: {e}"))?;
    watcher
        .watch(&root, RecursiveMode::Recursive)
        .map_err(|e| format!("Watch path failed: {e}"))?;
    *guard = Some(watcher);
    Ok(())
}

fn start_ipc_server(app: AppHandle) {
    tauri::async_runtime::spawn(async move {
        use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
        let Ok(listener) = tokio::net::TcpListener::bind("127.0.0.1:0").await else {
            return;
        };
        let port = listener.local_addr().map(|a| a.port()).unwrap_or(0);
        if port > 0 {
            let port_file = session_file_path().with_file_name(".ipc_port.json");
            let _ = std::fs::write(
                port_file,
                format!("{{\"pid\":{},\"port\":{port}}}", std::process::id()),
            );
        }
        let sem = Arc::new(tokio::sync::Semaphore::new(8));
        loop {
            let Ok((stream, _)) = listener.accept().await else {
                continue;
            };
            let Ok(permit) = sem.clone().try_acquire_owned() else {
                continue;
            };
            let app_c = app.clone();
            tokio::spawn(async move {
                let _permit = permit;
                let (reader, mut writer) = stream.into_split();
                let mut lines = BufReader::new(reader).lines();
                if let Ok(Ok(Some(line))) = tokio::time::timeout(
                    std::time::Duration::from_secs(5),
                    lines.next_line(),
                )
                .await
                {
                    if let Ok(val) = serde_json::from_str::<serde_json::Value>(&line) {
                        if val.get("action").and_then(|v| v.as_str()) == Some("add_shots") {
                            if let Some(arr) = val.get("shots").and_then(|v| v.as_array()) {
                                let shots: Vec<Shot> = arr
                                    .iter()
                                    .filter_map(|item| {
                                        let out_path = item
                                            .get("output_path")
                                            .and_then(|v| v.as_str())
                                            .unwrap_or("")
                                            .trim();
                                        let mut parsed_name = String::new();
                                        let mut parsed_seq = String::new();
                                        let mut parsed_ver = String::new();
                                        let mut parsed_dept = String::new();
                                        if !out_path.is_empty() {
                                            let fake_write = format!("Write {{\n file \"{out_path}\"\n}}");
                                            if let Some(first) = parse_nuke_write_shots(&fake_write).into_iter().next() {
                                                parsed_name = first.name;
                                                parsed_seq = first.seq;
                                                parsed_ver = first.version;
                                                parsed_dept = first.dept;
                                            }
                                        }
                                        let raw_name = item
                                            .get("shot_name")
                                            .or_else(|| item.get("name"))
                                            .and_then(|v| v.as_str())
                                            .unwrap_or("")
                                            .trim()
                                            .to_string();
                                        let name = if !parsed_name.is_empty() { parsed_name } else { raw_name };
                                        if name.is_empty() {
                                            return None;
                                        }
                                        let seq = item
                                            .get("seq")
                                            .and_then(|v| v.as_str())
                                            .filter(|s| !s.trim().is_empty())
                                            .map(|s| s.to_string())
                                            .unwrap_or(parsed_seq);
                                        let hint_version = if !parsed_ver.is_empty() && !parsed_dept.is_empty() && !parsed_ver.contains(&parsed_dept) {
                                            format!("{parsed_ver}-{parsed_dept}")
                                        } else {
                                            parsed_ver
                                        };
                                        Some(Shot {
                                            id: Uuid::new_v4().to_string()[..8].to_string(),
                                            name,
                                            seq,
                                            frames: item.get("frames").and_then(|v| v.as_i64()),
                                            dept: parsed_dept,
                                            hint_version,
                                            source: "IPC".into(),
                                            selected: true,
                                            ..Default::default()
                                        })
                                    })
                                    .collect();
                                if !shots.is_empty() {
                                    let _ = app_c.emit("ipc-shots-received", shots);
                                }
                            }
                        }
                    }
                }
                let _ = writer.write_all(b"OK\n").await;
            });
        }
    });
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let state = AppState {
        transfer_ctrl: Arc::new(Mutex::new(None)),
        scan_active: Arc::new(AtomicBool::new(false)),
        transfer_active: Arc::new(AtomicBool::new(false)),
        kitsu_api: KitsuApi::new(),
        kitsu_session: tokio::sync::Mutex::new(None),
        watch_handle: Mutex::new(None),
    };
    let bridge_locks = crate::net::agent_bridge::BridgeLocks {
        scan_active: state.scan_active.clone(),
        transfer_active: state.transfer_active.clone(),
        transfer_ctrl: state.transfer_ctrl.clone(),
    };

    let app = tauri::Builder::default()
        .manage(state)
        .setup(move |app| {
            start_theme_watcher(app.handle().clone());
            start_ipc_server(app.handle().clone());
            crate::net::agent_bridge::start_agent_bridge(app.handle().clone(), bridge_locks.clone());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            get_initial_state,
            save_session_state,
            get_free_space,
            browse_folder,
            browse_files,
            import_shots_from_paths,
            import_shots_from_text,
            scan_all_shots,
            dry_run_transfer,
            start_transfer,
            pause_transfer,
            stop_transfer,
            run_radar_check,
            run_dest_qc,
            kitsu_probe_sso,
            kitsu_login_full,
            kitsu_connect_token,
            kitsu_logout,
            kitsu_list_projects,
            kitsu_fetch_project_meta,
            kitsu_browse_shots,
            kitsu_get_thumbnail,
            kitsu_sync_shots,
            kitsu_quick_fetch,
            kitsu_get_shot_notes,
            kitsu_post_shot_note,
            kitsu_batch_update,
            render_shot_mp4,
            open_shot_in_rv,
            open_shots_in_rv,
            update_kitsu_now,
            check_shots_dest_files,
            reveal_in_explorer,
            retry_failed_jobs,
            export_delivery_manifest,
            set_watch_folder,
            compute_path_previews,
            detect_openrv_paths,
            open_external_url,
            open_log_folder,
            check_github_update,
            rollback_app_update,
            get_transfer_history,
            read_changelog_md,
            quicklook_frame,
        ])
        .build(tauri::generate_context!())
        .expect("error while building Data Kitsu Tools");
    app.run(|_app_handle, event| {
        if matches!(event, tauri::RunEvent::Exit | tauri::RunEvent::ExitRequested { .. }) {
            crate::net::agent_bridge::deregister_instance();
        }
    });
}
