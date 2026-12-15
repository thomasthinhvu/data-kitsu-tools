use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum HashKind {
    None,
    Crc32,
    XxHash64,
    Blake2b,
    Sha256,
}

impl Default for HashKind {
    fn default() -> Self {
        Self::Crc32
    }
}

impl HashKind {
    pub fn from_str_loose(s: &str) -> Self {
        match s.trim().to_ascii_lowercase().as_str() {
            "none" | "" => Self::None,
            "crc32" => Self::Crc32,
            "xxhash64" | "xxh64" => Self::XxHash64,
            "blake2b" => Self::Blake2b,
            "sha256" => Self::Sha256,
            _ => Self::Crc32,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::None => "none",
            Self::Crc32 => "crc32",
            Self::XxHash64 => "xxhash64",
            Self::Blake2b => "blake2b",
            Self::Sha256 => "sha256",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Unit {
    pub path: PathBuf,
    pub label: String,
    pub found: usize,
    pub gaps: Vec<i64>,
    pub copy_files: Vec<PathBuf>,
    #[serde(default)]
    pub copy_file_sizes: Vec<u64>,
    #[serde(default)]
    pub total_bytes: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ScanResult {
    pub mode: String,
    pub units: Vec<Unit>,
    pub found: usize,
    pub version_text: String,
    pub missing: Vec<i64>,
    pub copied: bool,
    pub dest: String,
    pub source: String,
    pub hint: String,
    pub suggested_folders: Vec<String>,
    pub qc_summary: String,
    #[serde(default)]
    pub duplicate_warning: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuTaskBrief {
    pub task_id: String,
    pub task_type_name: String,
    pub status_short: String,
    pub status_name: String,
    #[serde(default)]
    pub assignees: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuPublishTarget {
    pub enabled: bool,
    pub task_type: String,
    pub status: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct KitsuPublishConfig {
    pub enabled: bool,
    pub project_id: String,
    pub upload_mp4: bool,
    pub burnin_slate: bool,
    pub smart_dept_match: bool,
    pub targets: Vec<KitsuPublishTarget>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Shot {
    pub id: String,
    pub seq: String,
    pub name: String,
    pub frames: Option<i64>,
    #[serde(default)]
    pub dept: String,
    #[serde(default)]
    pub source: String,
    #[serde(default)]
    pub kitsu_status: String,
    #[serde(default)]
    pub kitsu_summary: String,
    #[serde(default)]
    pub kitsu_shot_id: String,
    #[serde(default)]
    pub thumbnail_id: String,
    #[serde(default)]
    pub assignees: Vec<String>,
    #[serde(default)]
    pub kitsu_tasks: HashMap<String, KitsuTaskBrief>,
    #[serde(default)]
    pub scan: Option<ScanResult>,
    #[serde(default = "default_true")]
    pub selected: bool,
    #[serde(default)]
    pub force_copy: bool,
    #[serde(default)]
    pub hint_version: String,
}

fn default_true() -> bool {
    true
}

impl Shot {
    pub fn category(&self) -> &'static str {
        match &self.scan {
            None => "pending",
            Some(s) => {
                if !s.duplicate_warning.is_empty() && !self.force_copy {
                    "mismatch"
                } else if s.copied {
                    "done"
                } else if s.found == 0 {
                    "missing"
                } else if let Some(exp) = self.frames {
                    if exp > 0 && s.found as i64 != exp {
                        "mismatch"
                    } else if !s.missing.is_empty() {
                        "mismatch"
                    } else {
                        "ready"
                    }
                } else if !s.missing.is_empty() {
                    "mismatch"
                } else {
                    "ready"
                }
            }
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ScanSettings {
    pub copy_from: String,
    pub paste_to: String,
    pub mirror_enabled: bool,
    pub mirror_to: String,
    pub consistent_path: bool,
    pub dailies: bool,
    pub deep_qc: bool,
    pub scan_types: Vec<String>,
    pub overwrite: bool,
    pub verify: bool,
    pub hash_kind: String,
    pub auto_threads: bool,
    pub threads: usize,
    pub bandwidth_mb_s: f64,
    pub skip_system: bool,
    pub strict_fsync: bool,
}

impl Default for ScanSettings {
    fn default() -> Self {
        Self {
            copy_from: String::new(),
            paste_to: String::new(),
            mirror_enabled: false,
            mirror_to: String::new(),
            consistent_path: false,
            dailies: false,
            deep_qc: true,
            scan_types: vec!["EXR".into(), "MOV".into()],
            overwrite: false,
            verify: true,
            hash_kind: "crc32".into(),
            auto_threads: true,
            threads: 8,
            bandwidth_mb_s: 0.0,
            skip_system: true,
            strict_fsync: false,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PathPreviewResult {
    pub copy_preview: String,
    pub copy_warn: String,
    pub paste_preview: String,
    pub paste_warn: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CopyJob {
    pub shot_name: String,
    pub unit_label: String,
    pub src: PathBuf,
    pub dst: PathBuf,
    pub mirror_dst: Option<PathBuf>,
    pub size_bytes: u64,
    #[serde(default)]
    pub force_overwrite: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct DryRunSummary {
    pub total_shots: usize,
    pub total_files: usize,
    pub to_copy_files: usize,
    pub skip_files: usize,
    pub total_bytes: u64,
    pub free_dest_bytes: Option<u64>,
    pub enough_space: bool,
    pub jobs_preview: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct TransferProgress {
    pub running: bool,
    pub paused: bool,
    pub dry_run: bool,
    pub total_files: usize,
    pub done_files: usize,
    pub skipped_files: usize,
    pub failed_files: usize,
    pub total_bytes: u64,
    pub done_bytes: u64,
    pub rate_mb_s: f64,
    pub active_pct: f64,
    pub elapsed_secs: f64,
    #[serde(default)]
    pub eta_secs: f64,
    pub current_file: String,
    pub finished: bool,
    #[serde(default)]
    pub shot_pcts: HashMap<String, f64>,
    #[serde(default)]
    pub failed_jobs: Vec<CopyJob>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct RadarItem {
    pub shot_name: String,
    pub folder: String,
    pub found_files: usize,
    pub dest_files: usize,
    pub reason: String,
}
