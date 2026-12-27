//! Local HTTP bridge (`127.0.0.1:0`) for PersonalAgent integration.
//!
//! Security & Safety contract:
//! - Binds strictly to `127.0.0.1` on an ephemeral port (`port = 0`).
//! - Constant-time `X-Agent-Token` verification against `AGENT_BRIDGE_TOKEN`
//!   or `<PERSONAL_AGENT_HOME>/bridge.token` (default `~/.personal-agent/bridge.token`).
//! - Zero arbitrary `exec`/shell endpoints — only typed domain actions.
//! - Every mutating endpoint defaults to `dry_run: true`, returning
//!   `{dry_run, actions[], risk_tier, state_hash, backup_path}`.
//! - On `dry_run: false`, aborts with `409 Conflict` when `expected_state_hash`
//!   does not match the current `state_hash`, and writes `session.json.bak` first.
//! - Heavy tasks (`scan`, `transfer`, `kitsu-update`) use async jobs:
//!   `submit -> job_id -> status / cancel / log_tail`.

use crate::core::models::{HashKind, ScanSettings, Shot};
use crate::core::profile_manager::{load_session, save_session, session_file_path, SessionData};
use crate::engine::copy_engine::{execute_copy_jobs, TransferControl};
use crate::engine::scanner::{build_jobs, get_free_space_bytes, preflight_dry_run, scan_shots};
use crate::engine::shot_import::{parse_shots_from_text, ImportedShot};
use chrono::Utc;
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use uuid::Uuid;

const APP_NAME: &str = "kitsu_data_tools";
const APP_VERSION: &str = env!("CARGO_PKG_VERSION");
const MAX_JOB_LOGS: usize = 300;
const MAX_BODY_BYTES: usize = 4 * 1024 * 1024;
const MAX_JOBS_RETAINED: usize = 50;
const MAX_CONCURRENT_CONNS: usize = 16;
const IO_TIMEOUT_SECS: u64 = 5;

#[derive(Clone)]
pub struct BridgeLocks {
    pub scan_active: Arc<AtomicBool>,
    pub transfer_active: Arc<AtomicBool>,
    pub transfer_ctrl: Arc<Mutex<Option<TransferControl>>>,
}

struct FlagGuard(Arc<AtomicBool>);
impl Drop for FlagGuard {
    fn drop(&mut self) {
        self.0.store(false, Ordering::SeqCst);
    }
}

fn evict_old_jobs(jobs: &JobStore) {
    if let Ok(mut map) = jobs.lock() {
        if map.len() <= MAX_JOBS_RETAINED {
            return;
        }
        let mut finished: Vec<(String, String)> = map
            .iter()
            .filter(|(_, j)| matches!(j.snapshot.status.as_str(), "done" | "failed" | "cancelled"))
            .map(|(k, j)| (k.clone(), j.snapshot.created_at.clone()))
            .collect();
        finished.sort_by(|a, b| a.1.cmp(&b.1));
        for (k, _) in finished {
            if map.len() <= MAX_JOBS_RETAINED {
                break;
            }
            map.remove(&k);
        }
    }
}

pub fn deregister_instance() {
    let home = personal_agent_home();
    let path = home.join("instances.json");
    let raw = match fs::read_to_string(&path) {
        Ok(r) => r,
        Err(_) => return,
    };
    let mut map: serde_json::Map<String, Value> = match serde_json::from_str(&raw) {
        Ok(m) => m,
        Err(_) => return,
    };
    let my_id = format!("{APP_NAME}-{}", std::process::id());
    if map.remove(&my_id).is_some() {
        let tmp = path.with_extension("json.tmp");
        if let Ok(body) = serde_json::to_string_pretty(&Value::Object(map)) {
            if fs::write(&tmp, body).is_ok() {
                let _ = fs::rename(&tmp, &path);
            }
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct JobSnapshot {
    pub job_id: String,
    pub kind: String,
    pub status: String,
    pub progress: f64,
    pub created_at: String,
    pub finished_at: Option<String>,
    pub result: Option<Value>,
    pub error: Option<String>,
}

struct AgentJob {
    snapshot: JobSnapshot,
    logs: VecDeque<String>,
    cancel_flag: Arc<AtomicBool>,
    transfer_ctrl: Option<TransferControl>,
}

type JobStore = Arc<Mutex<HashMap<String, AgentJob>>>;

fn push_job_log(jobs: &JobStore, job_id: &str, line: String) {
    if let Ok(mut map) = jobs.lock() {
        if let Some(j) = map.get_mut(job_id) {
            if j.logs.len() >= MAX_JOB_LOGS {
                j.logs.pop_front();
            }
            j.logs.push_back(format!("{} {}", Utc::now().format("%H:%M:%S"), line));
        }
    }
}

fn update_job_status(
    jobs: &JobStore,
    job_id: &str,
    status: &str,
    progress: f64,
    result: Option<Value>,
    error: Option<String>,
) {
    if let Ok(mut map) = jobs.lock() {
        if let Some(j) = map.get_mut(job_id) {
            j.snapshot.status = status.to_string();
            j.snapshot.progress = progress;
            if let Some(r) = result {
                j.snapshot.result = Some(r);
            }
            if error.is_some() {
                j.snapshot.error = error;
            }
            if matches!(status, "done" | "failed" | "cancelled") {
                j.snapshot.finished_at = Some(Utc::now().to_rfc3339());
            }
        }
    }
}

pub fn personal_agent_home() -> PathBuf {
    if let Ok(env_home) = std::env::var("PERSONAL_AGENT_HOME") {
        let trimmed = env_home.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    dirs::home_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join(".personal-agent")
}

pub fn read_bridge_token(home: &Path) -> Option<String> {
    if let Ok(tok) = std::env::var("AGENT_BRIDGE_TOKEN") {
        let t = tok.trim();
        if !t.is_empty() {
            return Some(t.to_string());
        }
    }
    let path = home.join("bridge.token");
    fs::read_to_string(path)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

pub fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

pub fn compute_state_hash(session: &SessionData) -> String {
    let shot_digest: Vec<Value> = session
        .shots
        .iter()
        .map(|s| {
            json!({
                "id": s.id,
                "name": s.name,
                "frames": s.frames,
                "selected": s.selected,
                "force_copy": s.force_copy,
                "copied": s.scan.as_ref().map(|sc| sc.copied).unwrap_or(false),
                "found": s.scan.as_ref().map(|sc| sc.found).unwrap_or(0),
            })
        })
        .collect();
    let payload = json!({
        "active_profile_id": session.active_profile_id,
        "copy_from": session.copy_from,
        "paste_to": session.paste_to,
        "shots": shot_digest,
    });
    let mut hasher = Sha256::new();
    hasher.update(payload.to_string().as_bytes());
    let digest = hasher.finalize();
    format!(
        "{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}{:02x}",
        digest[0], digest[1], digest[2], digest[3], digest[4], digest[5], digest[6], digest[7]
    )
}

pub fn backup_session_file(session_path: &Path) -> Result<Option<String>, String> {
    if !session_path.exists() {
        return Ok(None);
    }
    let bak = session_path.with_extension("json.bak");
    fs::copy(session_path, &bak).map_err(|e| format!("Failed creating .bak backup: {e}"))?;
    Ok(Some(bak.to_string_lossy().into_owned()))
}

fn scan_settings_from_session(s: &SessionData) -> ScanSettings {
    ScanSettings {
        copy_from: s.copy_from.clone(),
        paste_to: s.paste_to.clone(),
        mirror_enabled: s.mirror_enabled,
        mirror_to: s.mirror_to.clone(),
        consistent_path: s.consistent_path,
        dailies: s.dailies,
        deep_qc: s.deep_qc,
        scan_types: s.scan_types.clone(),
        overwrite: s.overwrite,
        verify: s.verify,
        hash_kind: s.hash_kind.clone(),
        auto_threads: s.auto_threads,
        threads: s.threads,
        bandwidth_mb_s: s.bandwidth_mb_s,
        skip_system: s.skip_system,
        strict_fsync: s.strict_fsync,
    }
}

fn imported_to_shot(imp: ImportedShot) -> Shot {
    Shot {
        id: Uuid::new_v4().to_string()[..8].to_string(),
        seq: imp.seq,
        name: imp.name,
        frames: imp.frames,
        source: imp.source,
        hint_version: imp.version,
        dept: imp.dept,
        selected: true,
        ..Default::default()
    }
}

fn register_instance_file(home: &Path, entry: &Value) -> Result<(), String> {
    fs::create_dir_all(home).map_err(|e| format!("Create home dir failed: {e}"))?;
    let path = home.join("instances.json");
    let mut map: serde_json::Map<String, Value> = fs::read_to_string(&path)
        .ok()
        .and_then(|raw| serde_json::from_str(&raw).ok())
        .unwrap_or_default();
    // Prune stale unreachable kitsu_data_tools entries before registering current PID
    let stale_keys: Vec<String> = map
        .iter()
        .filter_map(|(k, v)| {
            if v.get("app").and_then(|a| a.as_str()) != Some(APP_NAME) {
                return None;
            }
            let port = v.get("port").and_then(|p| p.as_u64()).unwrap_or(0) as u16;
            if port == 0 {
                return Some(k.clone());
            }
            let addr = std::net::SocketAddr::from(([127, 0, 0, 1], port));
            if std::net::TcpStream::connect_timeout(&addr, std::time::Duration::from_millis(120)).is_err() {
                Some(k.clone())
            } else {
                None
            }
        })
        .collect();
    for k in stale_keys {
        map.remove(&k);
    }
    let id = entry
        .get("instance_id")
        .and_then(|v| v.as_str())
        .unwrap_or(APP_NAME)
        .to_string();
    map.insert(id, entry.clone());
    let tmp = path.with_extension("json.tmp");
    let body = serde_json::to_string_pretty(&Value::Object(map))
        .map_err(|e| format!("Serialize instances.json failed: {e}"))?;
    fs::write(&tmp, body).map_err(|e| format!("Write instances.json.tmp failed: {e}"))?;
    fs::rename(&tmp, &path).map_err(|e| format!("Rename instances.json failed: {e}"))?;
    Ok(())
}

async fn notify_personal_agent_server(home: &Path, entry: &Value) {
    let base_url = std::env::var("PERSONAL_AGENT_URL")
        .ok()
        .filter(|s| !s.trim().is_empty())
        .or_else(|| {
            let cfg = fs::read_to_string(home.join("desktop_settings.json")).ok()?;
            let v: Value = serde_json::from_str(&cfg).ok()?;
            let host = v.get("bind_host").and_then(|x| x.as_str()).unwrap_or("127.0.0.1");
            let port = v.get("port").and_then(|x| x.as_u64()).unwrap_or(8765);
            Some(format!("http://{host}:{port}"))
        })
        .unwrap_or_else(|| "http://127.0.0.1:8765".to_string());
    let url = format!("{}/api/instances/register", base_url.trim_end_matches('/'));
    let client = match reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(2))
        .build()
    {
        Ok(c) => c,
        Err(_) => return,
    };
    let mut req = client.post(url).json(entry);
    if let Some(tok) = read_bridge_token(home) {
        req = req.header("X-Agent-Token", tok);
    }
    let _ = req.send().await;
}

fn check_state_hash_guard(body: &Value, current_hash: &str) -> Result<(), (u16, Value)> {
    if let Some(expected) = body.get("expected_state_hash").and_then(|v| v.as_str()) {
        if !expected.trim().is_empty() && expected.trim() != current_hash {
            return Err((
                409,
                json!({
                    "ok": false,
                    "error": "state_hash mismatch — aborting write",
                    "expected_state_hash": expected.trim(),
                    "current_state_hash": current_hash,
                }),
            ));
        }
    }
    Ok(())
}

async fn read_http_request(
    stream: &mut TcpStream,
) -> Result<(String, String, HashMap<String, String>, Vec<u8>), String> {
    let mut buf = Vec::with_capacity(4096);
    let mut tmp = [0u8; 4096];
    let header_end;
    loop {
        let n = stream.read(&mut tmp).await.map_err(|e| e.to_string())?;
        if n == 0 {
            return Err("EOF".into());
        }
        buf.extend_from_slice(&tmp[..n]);
        if let Some(pos) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            header_end = pos;
            break;
        }
        if buf.len() > 64 * 1024 {
            return Err("Headers too large".into());
        }
    }
    let header_str = String::from_utf8_lossy(&buf[..header_end]).into_owned();
    let mut lines = header_str.split("\r\n");
    let req_line = lines.next().unwrap_or("");
    let mut parts = req_line.split_whitespace();
    let method = parts.next().unwrap_or("GET").to_uppercase();
    let path = parts.next().unwrap_or("/").to_string();
    let mut headers = HashMap::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            headers.insert(k.trim().to_ascii_lowercase(), v.trim().to_string());
        }
    }
    let content_len: usize = headers
        .get("content-length")
        .and_then(|v| v.parse().ok())
        .unwrap_or(0);
    if content_len > MAX_BODY_BYTES {
        return Err("Body too large".into());
    }
    let body_start = header_end + 4;
    let mut body = buf[body_start..].to_vec();
    while body.len() < content_len {
        let n = stream.read(&mut tmp).await.map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&tmp[..n]);
    }
    body.truncate(content_len);
    Ok((method, path, headers, body))
}

async fn write_json(stream: &mut TcpStream, status: u16, payload: &Value) {
    let reason = match status {
        200 => "OK",
        202 => "Accepted",
        400 => "Bad Request",
        401 => "Unauthorized",
        404 => "Not Found",
        409 => "Conflict",
        _ => "Internal Server Error",
    };
    let body = serde_json::to_string(payload).unwrap_or_else(|_| "{}".into());
    let resp = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = tokio::time::timeout(
        std::time::Duration::from_secs(IO_TIMEOUT_SECS),
        stream.write_all(resp.as_bytes()),
    )
    .await;
}

fn query_param<'a>(raw_path: &'a str, key: &str) -> Option<&'a str> {
    let (_, q) = raw_path.split_once('?')?;
    for pair in q.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return Some(v);
            }
        }
    }
    None
}

async fn handle_request(
    mut stream: TcpStream,
    app: AppHandle,
    home: PathBuf,
    jobs: JobStore,
    locks: BridgeLocks,
) {
    let (method, raw_path, headers, body_bytes) = match tokio::time::timeout(
        std::time::Duration::from_secs(IO_TIMEOUT_SECS),
        read_http_request(&mut stream),
    )
    .await
    {
        Ok(Ok(r)) => r,
        _ => return,
    };
    let path = raw_path.split('?').next().unwrap_or("/");

    // Public liveness ping (no sensitive data)
    if method == "GET" && path == "/health" {
        let active_jobs = jobs
            .lock()
            .map(|m| m.values().filter(|j| j.snapshot.status == "running").count())
            .unwrap_or(0);
        let scan_running = locks.scan_active.load(Ordering::Relaxed);
        let transfer_running = locks.transfer_active.load(Ordering::Relaxed);
        write_json(
            &mut stream,
            200,
            &json!({
                "ok": true,
                "app": APP_NAME,
                "version": APP_VERSION,
                "pid": std::process::id(),
                "active_jobs": active_jobs,
                "busy": {
                    "scan_running": scan_running,
                    "transfer_running": transfer_running,
                    "active_jobs": active_jobs,
                },
            }),
        )
        .await;
        return;
    }

    // Strict X-Agent-Token verification for all other endpoints
    match read_bridge_token(&home) {
        Some(expected) => {
            let provided = headers
                .get("x-agent-token")
                .map(|s| s.as_str())
                .unwrap_or("");
            if !constant_time_eq(provided.as_bytes(), expected.as_bytes()) {
                write_json(
                    &mut stream,
                    401,
                    &json!({"ok": false, "error": "Unauthorized: invalid X-Agent-Token"}),
                )
                .await;
                return;
            }
        }
        None => {
            write_json(
                &mut stream,
                401,
                &json!({"ok": false, "error": "bridge.token missing; refusing access"}),
            )
            .await;
            return;
        }
    }

    let body: Value = if body_bytes.is_empty() {
        json!({})
    } else {
        serde_json::from_slice(&body_bytes).unwrap_or_else(|_| json!({}))
    };

    // Route table (zero exec/shell endpoints)
    if method == "GET" && path == "/state" {
        let session = load_session();
        let state_hash = compute_state_hash(&session);
        write_json(
            &mut stream,
            200,
            &json!({
                "ok": true,
                "app": APP_NAME,
                "version": APP_VERSION,
                "state_hash": state_hash,
                "active_profile_id": session.active_profile_id,
                "copy_from": session.copy_from,
                "paste_to": session.paste_to,
                "mirror_enabled": session.mirror_enabled,
                "mirror_to": session.mirror_to,
                "scan_types": session.scan_types,
                "ui_theme": session.ui_theme,
                "shot_count": session.shots.len(),
                "kitsu_project_id": session.kitsu_project_id,
                "kitsu_project_name": session.kitsu_project_name,
                "busy": {
                    "scan_running": locks.scan_active.load(Ordering::Relaxed),
                    "transfer_running": locks.transfer_active.load(Ordering::Relaxed),
                },
            }),
        )
        .await;
        return;
    }

    if method == "GET" && path == "/shots" {
        let session = load_session();
        let state_hash = compute_state_hash(&session);
        let items: Vec<Value> = session
            .shots
            .iter()
            .map(|s| {
                json!({
                    "id": s.id,
                    "seq": s.seq,
                    "name": s.name,
                    "frames": s.frames,
                    "dept": s.dept,
                    "selected": s.selected,
                    "force_copy": s.force_copy,
                    "found": s.scan.as_ref().map(|sc| sc.found).unwrap_or(0),
                    "copied": s.scan.as_ref().map(|sc| sc.copied).unwrap_or(false),
                    "version_text": s.scan.as_ref().map(|sc| sc.version_text.clone()).unwrap_or_else(|| s.hint_version.clone()),
                    "kitsu_status": s.kitsu_status,
                })
            })
            .collect();
        write_json(
            &mut stream,
            200,
            &json!({"ok": true, "state_hash": state_hash, "shots": items}),
        )
        .await;
        return;
    }

    if method == "GET" && path == "/profiles" {
        let session = load_session();
        let list: Vec<Value> = session
            .profiles
            .iter()
            .map(|p| {
                json!({
                    "id": p.id,
                    "name": p.name,
                    "active": p.id == session.active_profile_id,
                    "copy_from": p.copy_from,
                    "paste_to": p.paste_to,
                    "kitsu_project_name": p.kitsu_project_name,
                })
            })
            .collect();
        write_json(
            &mut stream,
            200,
            &json!({"ok": true, "active_profile_id": session.active_profile_id, "profiles": list}),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/profiles/switch" {
        let dry_run = body.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(true);
        let query = body
            .get("profile")
            .or_else(|| body.get("profile_id"))
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let session = load_session();
        let current_hash = compute_state_hash(&session);
        let target = session.profiles.iter().find(|p| {
            p.id.to_ascii_lowercase() == query || p.name.to_ascii_lowercase() == query
        }).cloned();
        let Some(prof) = target else {
            write_json(&mut stream, 404, &json!({"ok": false, "error": format!("Profile not found: {query}")})).await;
            return;
        };
        let actions = vec![json!({
            "action": "switch_profile",
            "profile_id": prof.id,
            "profile_name": prof.name,
            "copy_from": prof.copy_from,
            "paste_to": prof.paste_to,
        })];
        if dry_run {
            write_json(
                &mut stream,
                200,
                &json!({
                    "ok": true,
                    "dry_run": true,
                    "risk_tier": "T1_SAFE_MUTATE",
                    "state_hash": current_hash,
                    "backup_path": null,
                    "actions": actions,
                }),
            )
            .await;
            return;
        }
        if let Err((code, err)) = check_state_hash_guard(&body, &current_hash) {
            write_json(&mut stream, code, &err).await;
            return;
        }
        let backup_path = backup_session_file(&session_file_path()).ok().flatten();
        let mut updated = session;
        updated.active_profile_id = prof.id;
        updated.copy_from = prof.copy_from;
        updated.paste_to = prof.paste_to;
        updated.mirror_enabled = prof.mirror_enabled;
        updated.mirror_to = prof.mirror_to;
        updated.kitsu_project_id = prof.kitsu_project_id;
        updated.kitsu_project_name = prof.kitsu_project_name;
        if let Err(e) = save_session(&updated) {
            write_json(&mut stream, 500, &json!({"ok": false, "error": e})).await;
            return;
        }
        let _ = app.emit("agent-session-updated", json!({"active_profile_id": updated.active_profile_id}));
        write_json(
            &mut stream,
            200,
            &json!({
                "ok": true,
                "dry_run": false,
                "risk_tier": "T1_SAFE_MUTATE",
                "state_hash": compute_state_hash(&updated),
                "backup_path": backup_path,
                "actions": actions,
            }),
        )
        .await;
        return;
    }

    if method == "GET" && path == "/free-space" {
        let session = load_session();
        let target = query_param(&raw_path, "path")
            .filter(|s| !s.is_empty())
            .map(|s| s.replace("%20", " ").replace("%3A", ":").replace("%5C", "\\"))
            .unwrap_or_else(|| session.paste_to.clone());
        let bytes = get_free_space_bytes(Path::new(&target));
        write_json(
            &mut stream,
            200,
            &json!({"ok": true, "path": target, "free_bytes": bytes}),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/transfer/dry-run" {
        let session = load_session();
        let settings = scan_settings_from_session(&session);
        let summary = preflight_dry_run(&session.shots, &settings);
        write_json(
            &mut stream,
            200,
            &json!({
                "ok": true,
                "dry_run": true,
                "state_hash": compute_state_hash(&session),
                "summary": summary,
            }),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/shots/import-text" {
        let dry_run = body.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(true);
        let text = body.get("text").and_then(|v| v.as_str()).unwrap_or("");
        let parsed = parse_shots_from_text(text);
        let session = load_session();
        let current_hash = compute_state_hash(&session);
        let actions: Vec<Value> = parsed
            .iter()
            .map(|i| json!({"action": "add_shot", "name": i.name, "seq": i.seq, "version": i.version, "dept": i.dept}))
            .collect();

        if dry_run {
            write_json(
                &mut stream,
                200,
                &json!({
                    "ok": true,
                    "dry_run": true,
                    "risk_tier": "T1_SAFE_MUTATE",
                    "state_hash": current_hash,
                    "backup_path": null,
                    "actions": actions,
                }),
            )
            .await;
            return;
        }
        if let Err((code, err)) = check_state_hash_guard(&body, &current_hash) {
            write_json(&mut stream, code, &err).await;
            return;
        }
        let backup_path = backup_session_file(&session_file_path()).ok().flatten();
        let mut updated = session;
        for imp in parsed {
            if !updated.shots.iter().any(|s| s.name == imp.name) {
                updated.shots.push(imported_to_shot(imp));
            }
        }
        if let Err(e) = save_session(&updated) {
            write_json(&mut stream, 500, &json!({"ok": false, "error": e})).await;
            return;
        }
        let _ = app.emit("agent-session-updated", json!({"shot_count": updated.shots.len()}));
        write_json(
            &mut stream,
            200,
            &json!({
                "ok": true,
                "dry_run": false,
                "risk_tier": "T1_SAFE_MUTATE",
                "state_hash": compute_state_hash(&updated),
                "backup_path": backup_path,
                "actions": actions,
            }),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/jobs/scan" {
        let dry_run = body.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(true);
        let session = load_session();
        let current_hash = compute_state_hash(&session);
        let actions = vec![json!({
            "action": "scan_shots",
            "copy_from": session.copy_from,
            "shot_count": session.shots.len(),
        })];
        if dry_run {
            write_json(
                &mut stream,
                200,
                &json!({
                    "ok": true,
                    "dry_run": true,
                    "risk_tier": "T1_SAFE_MUTATE",
                    "state_hash": current_hash,
                    "backup_path": null,
                    "actions": actions,
                }),
            )
            .await;
            return;
        }
        if let Err((code, err)) = check_state_hash_guard(&body, &current_hash) {
            write_json(&mut stream, code, &err).await;
            return;
        }
        if locks.transfer_active.load(Ordering::SeqCst)
            || locks
                .scan_active
                .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
                .is_err()
        {
            write_json(
                &mut stream,
                409,
                &json!({
                    "ok": false,
                    "error": "App is busy (scan or transfer already running)",
                    "busy": {
                        "scan_running": locks.scan_active.load(Ordering::Relaxed),
                        "transfer_running": locks.transfer_active.load(Ordering::Relaxed),
                    },
                }),
            )
            .await;
            return;
        }
        let scan_guard = FlagGuard(locks.scan_active.clone());
        evict_old_jobs(&jobs);
        let backup_path = backup_session_file(&session_file_path()).ok().flatten();
        let job_id = Uuid::new_v4().to_string()[..12].to_string();
        let cancel_flag = Arc::new(AtomicBool::new(false));
        if let Ok(mut map) = jobs.lock() {
            map.insert(
                job_id.clone(),
                AgentJob {
                    snapshot: JobSnapshot {
                        job_id: job_id.clone(),
                        kind: "scan".into(),
                        status: "running".into(),
                        progress: 0.0,
                        created_at: Utc::now().to_rfc3339(),
                        finished_at: None,
                        result: None,
                        error: None,
                    },
                    logs: VecDeque::new(),
                    cancel_flag: cancel_flag.clone(),
                    transfer_ctrl: None,
                },
            );
        }
        let jobs_bg = jobs.clone();
        let jid_bg = job_id.clone();
        let mut shots_bg = session.shots.clone();
        let settings_bg = scan_settings_from_session(&session);
        let app_bg = app.clone();
        tokio::task::spawn_blocking(move || {
            let _guard = scan_guard;
            push_job_log(&jobs_bg, &jid_bg, format!("Scanning {} shot(s)...", shots_bg.len()));
            match scan_shots(&mut shots_bg, &settings_bg) {
                Ok(()) => {
                    if cancel_flag.load(Ordering::Relaxed) {
                        update_job_status(&jobs_bg, &jid_bg, "cancelled", 0.0, None, None);
                        return;
                    }
                    let mut s = load_session();
                    s.shots = shots_bg.clone();
                    let _ = save_session(&s);
                    let found_count = shots_bg
                        .iter()
                        .filter(|x| x.scan.as_ref().map(|sc| sc.found > 0).unwrap_or(false))
                        .count();
                    push_job_log(&jobs_bg, &jid_bg, format!("Scan complete: {found_count}/{} shot(s) matched.", shots_bg.len()));
                    let _ = app_bg.emit("agent-session-updated", json!({"shot_count": shots_bg.len()}));
                    update_job_status(
                        &jobs_bg,
                        &jid_bg,
                        "done",
                        100.0,
                        Some(json!({"matched": found_count, "total": shots_bg.len(), "state_hash": compute_state_hash(&s)})),
                        None,
                    );
                }
                Err(e) => {
                    push_job_log(&jobs_bg, &jid_bg, format!("Scan failed: {e}"));
                    update_job_status(&jobs_bg, &jid_bg, "failed", 0.0, None, Some(e));
                }
            }
        });
        write_json(
            &mut stream,
            202,
            &json!({
                "ok": true,
                "dry_run": false,
                "risk_tier": "T1_SAFE_MUTATE",
                "state_hash": current_hash,
                "backup_path": backup_path,
                "job_id": job_id,
                "actions": actions,
            }),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/jobs/transfer" {
        let dry_run = body.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(true);
        let session = load_session();
        let current_hash = compute_state_hash(&session);
        let settings = scan_settings_from_session(&session);
        let preflight = preflight_dry_run(&session.shots, &settings);
        let actions = vec![json!({
            "action": "transfer_files",
            "paste_to": session.paste_to,
            "to_copy_files": preflight.to_copy_files,
            "skip_files": preflight.skip_files,
            "total_bytes": preflight.total_bytes,
            "enough_space": preflight.enough_space,
        })];
        if dry_run {
            write_json(
                &mut stream,
                200,
                &json!({
                    "ok": true,
                    "dry_run": true,
                    "risk_tier": "T2_APPROVAL",
                    "state_hash": current_hash,
                    "backup_path": null,
                    "actions": actions,
                }),
            )
            .await;
            return;
        }
        if let Err((code, err)) = check_state_hash_guard(&body, &current_hash) {
            write_json(&mut stream, code, &err).await;
            return;
        }
        if locks.scan_active.load(Ordering::SeqCst)
            || locks
                .transfer_active
                .compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst)
                .is_err()
        {
            write_json(
                &mut stream,
                409,
                &json!({
                    "ok": false,
                    "error": "App is busy (scan or transfer already running)",
                    "busy": {
                        "scan_running": locks.scan_active.load(Ordering::Relaxed),
                        "transfer_running": locks.transfer_active.load(Ordering::Relaxed),
                    },
                }),
            )
            .await;
            return;
        }
        let transfer_guard = FlagGuard(locks.transfer_active.clone());
        evict_old_jobs(&jobs);
        let backup_path = backup_session_file(&session_file_path()).ok().flatten();
        let copy_jobs = build_jobs(&session.shots, &settings);
        let job_id = Uuid::new_v4().to_string()[..12].to_string();
        let ctrl = TransferControl::default();
        if let Ok(mut g) = locks.transfer_ctrl.lock() {
            *g = Some(ctrl.clone());
        }
        let cancel_flag = ctrl.stop.clone();
        if let Ok(mut map) = jobs.lock() {
            map.insert(
                job_id.clone(),
                AgentJob {
                    snapshot: JobSnapshot {
                        job_id: job_id.clone(),
                        kind: "transfer".into(),
                        status: "running".into(),
                        progress: 0.0,
                        created_at: Utc::now().to_rfc3339(),
                        finished_at: None,
                        result: None,
                        error: None,
                    },
                    logs: VecDeque::new(),
                    cancel_flag,
                    transfer_ctrl: Some(ctrl.clone()),
                },
            );
        }
        let jobs_bg = jobs.clone();
        let jid_bg = job_id.clone();
        let ctrl_slot = locks.transfer_ctrl.clone();
        let hk = match settings.hash_kind.as_str() {
            "xxhash64" | "xxh64" => HashKind::XxHash64,
            "blake2b" => HashKind::Blake2b,
            "sha256" => HashKind::Sha256,
            "none" => HashKind::None,
            _ => HashKind::Crc32,
        };
        let threads = if settings.auto_threads {
            std::thread::available_parallelism().map(|n| n.get()).unwrap_or(8)
        } else {
            settings.threads.max(1)
        };
        tokio::task::spawn_blocking(move || {
            let _guard = transfer_guard;
            let jobs_p = jobs_bg.clone();
            let jid_p = jid_bg.clone();
            let jobs_l = jobs_bg.clone();
            let jid_l = jid_bg.clone();
            let res = execute_copy_jobs(
                &copy_jobs,
                settings.overwrite,
                settings.verify,
                &hk,
                threads,
                settings.bandwidth_mb_s,
                settings.strict_fsync,
                ctrl.clone(),
                move |p| {
                    let pct = if p.total_files > 0 {
                        (p.done_files as f64 / p.total_files as f64) * 100.0
                    } else {
                        100.0
                    };
                    update_job_status(&jobs_p, &jid_p, "running", pct, None, None);
                },
                move |msg| push_job_log(&jobs_l, &jid_l, msg),
                move |_shot, _ok| {},
            );
            if let Ok(mut g) = ctrl_slot.lock() {
                *g = None;
            }
            let final_status = if ctrl.stop.load(Ordering::Relaxed) {
                "cancelled"
            } else if res.failed_files > 0 {
                "failed"
            } else {
                "done"
            };
            update_job_status(
                &jobs_bg,
                &jid_bg,
                final_status,
                100.0,
                Some(json!({
                    "done_files": res.done_files,
                    "skipped_files": res.skipped_files,
                    "failed_files": res.failed_files,
                })),
                None,
            );
        });
        write_json(
            &mut stream,
            202,
            &json!({
                "ok": true,
                "dry_run": false,
                "risk_tier": "T2_APPROVAL",
                "state_hash": current_hash,
                "backup_path": backup_path,
                "job_id": job_id,
                "actions": actions,
            }),
        )
        .await;
        return;
    }

    if method == "POST" && path == "/jobs/kitsu-update" {
        let session = load_session();
        let current_hash = compute_state_hash(&session);
        let actions = vec![json!({
            "action": "kitsu_batch_update",
            "project_id": session.kitsu_project_id,
            "shot_count": session.shots.len(),
        })];
        let dry_run = body.get("dry_run").and_then(|v| v.as_bool()).unwrap_or(true);
        if dry_run {
            write_json(
                &mut stream,
                200,
                &json!({
                    "ok": true,
                    "dry_run": true,
                    "risk_tier": "T2_APPROVAL",
                    "state_hash": current_hash,
                    "backup_path": null,
                    "actions": actions,
                }),
            )
            .await;
            return;
        }
        if let Err((code, err)) = check_state_hash_guard(&body, &current_hash) {
            write_json(&mut stream, code, &err).await;
            return;
        }
        let backup_path = backup_session_file(&session_file_path()).ok().flatten();
        let _ = app.emit("agent-request-kitsu-update", body);
        write_json(
            &mut stream,
            202,
            &json!({
                "ok": true,
                "dry_run": false,
                "risk_tier": "T2_APPROVAL",
                "state_hash": current_hash,
                "backup_path": backup_path,
                "actions": actions,
                "note": "Dispatched to app Kitsu session",
            }),
        )
        .await;
        return;
    }

    if let Some(rest) = path.strip_prefix("/jobs/") {
        if let Some(job_id) = rest.strip_suffix("/log") {
            let tail: usize = query_param(&raw_path, "tail")
                .and_then(|v| v.parse().ok())
                .unwrap_or(80)
                .min(MAX_JOB_LOGS);
            let payload = jobs.lock().ok().and_then(|m| {
                m.get(job_id).map(|j| {
                    let start = j.logs.len().saturating_sub(tail);
                    let lines: Vec<String> = j.logs.iter().skip(start).cloned().collect();
                    json!({"ok": true, "job_id": job_id, "lines": lines})
                })
            });
            match payload {
                Some(p) => write_json(&mut stream, 200, &p).await,
                None => write_json(&mut stream, 404, &json!({"ok": false, "error": "job not found"})).await,
            }
            return;
        }
        if let Some(job_id) = rest.strip_suffix("/cancel") {
            if method == "POST" {
                let found = jobs.lock().ok().and_then(|m| {
                    m.get(job_id).map(|j| {
                        j.cancel_flag.store(true, Ordering::Relaxed);
                        if let Some(ctrl) = &j.transfer_ctrl {
                            ctrl.stop.store(true, Ordering::Relaxed);
                        }
                        json!({"ok": true, "job_id": job_id, "cancel_requested": true})
                    })
                });
                match found {
                    Some(p) => write_json(&mut stream, 200, &p).await,
                    None => write_json(&mut stream, 404, &json!({"ok": false, "error": "job not found"})).await,
                }
                return;
            }
        }
        if method == "GET" {
            let payload = jobs.lock().ok().and_then(|m| {
                m.get(rest).map(|j| json!({"ok": true, "job": j.snapshot}))
            });
            match payload {
                Some(p) => write_json(&mut stream, 200, &p).await,
                None => write_json(&mut stream, 404, &json!({"ok": false, "error": "job not found"})).await,
            }
            return;
        }
    }

    write_json(&mut stream, 404, &json!({"ok": false, "error": "Not found"})).await;
}

pub fn start_agent_bridge(app: AppHandle, locks: BridgeLocks) {
    let home = personal_agent_home();
    let jobs: JobStore = Arc::new(Mutex::new(HashMap::new()));
    let sem = Arc::new(tokio::sync::Semaphore::new(MAX_CONCURRENT_CONNS));
    tauri::async_runtime::spawn(async move {
        let listener = match TcpListener::bind("127.0.0.1:0").await {
            Ok(l) => l,
            Err(_) => return,
        };
        let port = match listener.local_addr() {
            Ok(addr) => addr.port(),
            Err(_) => return,
        };
        let pid = std::process::id();
        let entry = json!({
            "instance_id": format!("{APP_NAME}-{pid}"),
            "app": APP_NAME,
            "version": APP_VERSION,
            "pid": pid,
            "host": "127.0.0.1",
            "port": port,
            "script_path": std::env::current_exe().ok().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default(),
            "started_at": Utc::now().to_rfc3339(),
        });
        let _ = register_instance_file(&home, &entry);
        notify_personal_agent_server(&home, &entry).await;

        loop {
            match listener.accept().await {
                Ok((stream, _)) => {
                    let Ok(permit) = sem.clone().try_acquire_owned() else {
                        continue;
                    };
                    let app_c = app.clone();
                    let home_c = home.clone();
                    let jobs_c = jobs.clone();
                    let locks_c = locks.clone();
                    tokio::spawn(async move {
                        let _permit = permit;
                        handle_request(stream, app_c, home_c, jobs_c, locks_c).await;
                    });
                }
                Err(_) => break,
            }
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_constant_time_token_eq() {
        assert!(constant_time_eq(b"secret123", b"secret123"));
        assert!(!constant_time_eq(b"secret123", b"secret124"));
        assert!(!constant_time_eq(b"short", b"longer"));
    }

    #[test]
    fn test_state_hash_changes_and_guard() {
        let mut s = SessionData::default();
        s.copy_from = "E:/src".into();
        let h1 = compute_state_hash(&s);
        assert_eq!(h1.len(), 16);
        s.paste_to = "W:/dst".into();
        let h2 = compute_state_hash(&s);
        assert_ne!(h1, h2);
        assert!(check_state_hash_guard(&json!({"expected_state_hash": h2}), &h2).is_ok());
        assert_eq!(
            check_state_hash_guard(&json!({"expected_state_hash": h1}), &h2)
                .unwrap_err()
                .0,
            409
        );
    }

    #[test]
    fn test_backup_session_file() {
        let tmp = std::env::temp_dir().join(format!("kdt_bak_{}", Uuid::new_v4()));
        fs::create_dir_all(&tmp).unwrap();
        let sp = tmp.join("session.json");
        fs::write(&sp, r#"{"shots":[]}"#).unwrap();
        let bak = backup_session_file(&sp).unwrap().unwrap();
        assert!(Path::new(&bak).exists());
        assert_eq!(fs::read_to_string(&bak).unwrap(), r#"{"shots":[]}"#);
        let _ = fs::remove_dir_all(&tmp);
    }
}
