use crate::core::models::Shot;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;
use uuid::Uuid;

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ProjectProfile {
    pub id: String,
    pub name: String,
    pub kitsu_project_id: String,
    pub kitsu_project_name: String,
    pub copy_from: String,
    pub paste_to: String,
    pub mirror_enabled: bool,
    pub mirror_to: String,
    pub consistent_path: bool,
    pub dailies: bool,
    pub deep_qc: bool,
    pub scan_types: Vec<String>,
    pub kitsu_targets: HashMap<String, Value>,
    pub upload_mp4: bool,
    pub burnin_slate: bool,
    pub overwrite: bool,
    pub verify: bool,
    pub hash_kind: String,
    pub auto_threads: bool,
    pub threads: usize,
    pub bandwidth_mb_s: f64,
    pub quick_fetch_task: String,
    pub quick_fetch_statuses: Vec<String>,
    pub quick_fetch_assignees: Vec<String>,
    pub kitsu_comment_template: String,
}

impl Default for ProjectProfile {
    fn default() -> Self {
        Self {
            id: Uuid::new_v4().to_string()[..8].to_string(),
            name: "Default Profile".into(),
            kitsu_project_id: String::new(),
            kitsu_project_name: String::new(),
            copy_from: String::new(),
            paste_to: String::new(),
            mirror_enabled: false,
            mirror_to: String::new(),
            consistent_path: false,
            dailies: false,
            deep_qc: true,
            scan_types: vec!["EXR".into(), "MOV".into()],
            kitsu_targets: HashMap::new(),
            upload_mp4: false,
            burnin_slate: false,
            overwrite: false,
            verify: true,
            hash_kind: "crc32".into(),
            auto_threads: true,
            threads: 8,
            bandwidth_mb_s: 0.0,
            quick_fetch_task: String::new(),
            quick_fetch_statuses: Vec::new(),
            quick_fetch_assignees: Vec::new(),
            kitsu_comment_template: String::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct SessionData {
    pub profiles: Vec<ProjectProfile>,
    pub active_profile_id: String,
    pub copy_from: String,
    pub paste_to: String,
    pub mirror_enabled: bool,
    pub mirror_to: String,
    pub consistent_path: bool,
    pub dailies: bool,
    pub deep_qc: bool,
    pub scan_types: Vec<String>,
    pub kitsu_targets: HashMap<String, Value>,
    pub update_kitsu_on_publish: bool,
    pub upload_mp4: bool,
    pub burnin_slate: bool,
    pub overwrite: bool,
    pub verify: bool,
    pub hash_kind: String,
    pub auto_threads: bool,
    pub threads: usize,
    pub bandwidth_mb_s: f64,
    pub kitsu_url: String,
    pub kitsu_verify_ssl: bool,
    pub kitsu_token: String,
    pub kitsu_refresh_token: String,
    pub kitsu_user_id: String,
    pub kitsu_user_name: String,
    pub kitsu_email: String,
    pub kitsu_project_id: String,
    pub kitsu_project_name: String,
    pub kitsu_task_types: Vec<String>,
    pub kitsu_task_statuses: Vec<String>,
    pub kitsu_filter_presets: HashMap<String, Value>,
    pub quick_fetch_task: String,
    pub quick_fetch_statuses: Vec<String>,
    pub quick_fetch_assignees: Vec<String>,
    pub smart_dept_match: bool,
    pub openrv_path: String,
    pub rv_fps: f64,
    pub double_click_action: String,
    pub ffmpeg_path: String,
    pub skip_system: bool,
    pub strict_fsync: bool,
    pub sound_mode: String,
    pub sound_volume: u8,
    pub watch_folder: bool,
    pub auto_publish_ipc: bool,
    pub auto_scan_on_add: bool,
    pub quick_start: bool,
    pub gemini_api_key: String,
    pub path_history: Vec<String>,
    pub shots: Vec<Shot>,
    pub log_text: String,
    pub sound_enabled: bool,
    pub auto_radar: bool,
    pub ui_theme: String,
    pub hg_frost: u8,
    pub hg_tint: u8,
    pub hg_refraction: u8,
    pub hg_saturation: u8,
    pub hg_surface: u8,
    pub hg_flat_maximized: bool,
    pub hg_freeze_behind: bool,
    pub kitsu_comment_template: String,
}

impl Default for SessionData {
    fn default() -> Self {
        Self {
            profiles: Vec::new(),
            active_profile_id: String::new(),
            copy_from: String::new(),
            paste_to: String::new(),
            mirror_enabled: false,
            mirror_to: String::new(),
            consistent_path: false,
            dailies: false,
            deep_qc: true,
            scan_types: vec!["EXR".into(), "MOV".into()],
            kitsu_targets: HashMap::new(),
            update_kitsu_on_publish: false,
            upload_mp4: false,
            burnin_slate: false,
            overwrite: false,
            verify: true,
            hash_kind: "crc32".into(),
            auto_threads: true,
            threads: 8,
            bandwidth_mb_s: 0.0,
            kitsu_url: String::new(),
            kitsu_verify_ssl: true,
            kitsu_token: String::new(),
            kitsu_refresh_token: String::new(),
            kitsu_user_id: String::new(),
            kitsu_user_name: String::new(),
            kitsu_email: String::new(),
            kitsu_project_id: String::new(),
            kitsu_project_name: String::new(),
            kitsu_task_types: Vec::new(),
            kitsu_task_statuses: Vec::new(),
            kitsu_filter_presets: HashMap::new(),
            quick_fetch_task: String::new(),
            quick_fetch_statuses: Vec::new(),
            quick_fetch_assignees: Vec::new(),
            smart_dept_match: true,
            openrv_path: String::new(),
            rv_fps: 24.0,
            double_click_action: "openrv".into(),
            ffmpeg_path: String::new(),
            skip_system: true,
            strict_fsync: false,
            sound_mode: "8bit".into(),
            sound_volume: 70,
            watch_folder: false,
            auto_publish_ipc: false,
            auto_scan_on_add: false,
            quick_start: false,
            gemini_api_key: String::new(),
            path_history: Vec::new(),
            shots: Vec::new(),
            log_text: String::new(),
            sound_enabled: true,
            auto_radar: false,
            ui_theme: "default".into(),
            hg_frost: 52,
            hg_tint: 50,
            hg_refraction: 67,
            hg_saturation: 62,
            hg_surface: 50,
            hg_flat_maximized: false,
            hg_freeze_behind: false,
            kitsu_comment_template: String::new(),
        }
    }
}

pub fn session_file_path() -> PathBuf {
    if let Some(base) = dirs::data_dir() {
        let p = base.join("Data Kitsu Tools").join("session.json");
        if p.exists() {
            return p;
        }
        return p;
    }
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".data-kitsu-tools")
        .join("session.json")
}

pub fn load_session() -> SessionData {
    let path = session_file_path();
    if let Ok(raw) = fs::read_to_string(&path) {
        if let Ok(mut data) = serde_json::from_str::<SessionData>(&raw) {
            if data.profiles.is_empty() {
                let def = ProjectProfile::default();
                data.active_profile_id = def.id.clone();
                data.profiles.push(def);
            }
            return data;
        }
    }
    let mut data = SessionData::default();
    let def = ProjectProfile::default();
    data.active_profile_id = def.id.clone();
    data.profiles.push(def);
    data
}

pub fn save_session(data: &SessionData) -> Result<(), String> {
    let path = session_file_path();
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("Failed creating session dir: {e}"))?;
    }
    let tmp = path.with_extension("json.tmp");
    let json = serde_json::to_string_pretty(data).map_err(|e| format!("Serialize error: {e}"))?;
    fs::write(&tmp, json).map_err(|e| format!("Write session error: {e}"))?;
    fs::rename(&tmp, &path).map_err(|e| format!("Rename session error: {e}"))?;
    Ok(())
}
