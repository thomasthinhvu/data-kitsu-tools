//! AppVault (`/zip`) HMAC-SHA256 in-app update check, SHA-256 verification,
//! atomic backup & 1-click rollback. Zero hardcoded secrets.

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};
use uuid::Uuid;

const APP_NAME: &str = "DataKitsuTools";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppVaultConfig {
    pub server_url: String,
    pub app_id: String,
    pub app_secret: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateCheckResult {
    pub source: String,
    pub current_version: String,
    pub latest_version: String,
    pub has_update: bool,
    pub changelog: String,
    pub filename: String,
    pub sha256: String,
}

pub fn load_appvault_config() -> Option<AppVaultConfig> {
    let cfg_path = dirs::home_dir()?.join(".app-vault").join("config.json");
    let raw = fs::read_to_string(cfg_path).ok()?;
    let val: serde_json::Value = serde_json::from_str(&raw).ok()?;
    let server_url = val.get("serverUrl").or_else(|| val.get("server_url"))?.as_str()?.trim().to_string();
    let app_id = val.get("appId").or_else(|| val.get("app_id"))?.as_str()?.trim().to_string();
    let app_secret = val.get("appSecret").or_else(|| val.get("app_secret"))?.as_str()?.trim().to_string();
    if server_url.is_empty() || app_id.is_empty() || app_secret.is_empty() {
        return None;
    }
    Some(AppVaultConfig {
        server_url,
        app_id,
        app_secret,
    })
}

pub fn parse_semver(ver: &str) -> Vec<u64> {
    ver.trim()
        .trim_start_matches(['v', 'V'])
        .split('-')
        .next()
        .unwrap_or("")
        .split('.')
        .filter_map(|p| p.parse::<u64>().ok())
        .collect()
}

pub fn is_newer_version(latest: &str, current: &str) -> bool {
    let a = parse_semver(latest);
    let b = parse_semver(current);
    for i in 0..a.len().max(b.len()) {
        let av = *a.get(i).unwrap_or(&0);
        let bv = *b.get(i).unwrap_or(&0);
        if av != bv {
            return av > bv;
        }
    }
    false
}

/// Pure-Rust RFC 2104 HMAC-SHA256 using existing `sha2` crate (zero extra deps).
pub fn hmac_sha256_hex(secret: &[u8], message: &[u8]) -> String {
    const BLOCK: usize = 64;
    let mut key = [0u8; BLOCK];
    if secret.len() > BLOCK {
        let digest = Sha256::digest(secret);
        key[..32].copy_from_slice(&digest);
    } else {
        key[..secret.len()].copy_from_slice(secret);
    }
    let mut ipad = [0x36u8; BLOCK];
    let mut opad = [0x5cu8; BLOCK];
    for i in 0..BLOCK {
        ipad[i] ^= key[i];
        opad[i] ^= key[i];
    }
    let mut inner = Sha256::new();
    inner.update(ipad);
    inner.update(message);
    let inner_hash = inner.finalize();

    let mut outer = Sha256::new();
    outer.update(opad);
    outer.update(inner_hash);
    outer
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

fn signed_headers(cfg: &AppVaultConfig, method: &str, pathname: &str) -> Vec<(String, String)> {
    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis())
        .unwrap_or(0)
        .to_string();
    let nonce = Uuid::new_v4().simple().to_string();
    let canonical = format!("{}\n{}\n{}\n{}", method.to_uppercase(), pathname, ts, nonce);
    let sig = hmac_sha256_hex(cfg.app_secret.as_bytes(), canonical.as_bytes());
    vec![
        ("X-App-Id".into(), cfg.app_id.clone()),
        ("X-Timestamp".into(), ts),
        ("X-Nonce".into(), nonce),
        ("X-Signature".into(), sig),
    ]
}

pub async fn check_update_appvault(current_version: &str) -> Result<UpdateCheckResult, String> {
    let cfg = load_appvault_config().ok_or("AppVault config (~/.app-vault/config.json) not found")?;
    let path = "/DATA/api/v1/manifest";
    let url = format!("{}{}", cfg.server_url.trim_end_matches('/'), path);
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(12))
        .build()
        .map_err(|e| e.to_string())?;
    let mut req = client.get(&url);
    for (k, v) in signed_headers(&cfg, "GET", path) {
        req = req.header(k, v);
    }
    let resp = req.send().await.map_err(|e| format!("AppVault unreachable: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("AppVault HTTP {}", resp.status()));
    }
    let val: serde_json::Value = resp.json().await.map_err(|e| e.to_string())?;
    let app = val
        .get("apps")
        .and_then(|a| a.as_array())
        .and_then(|arr| arr.iter().find(|x| x.get("appName").and_then(|n| n.as_str()) == Some(APP_NAME)))
        .ok_or("DataKitsuTools not found in AppVault manifest")?;
    let latest = app.get("latestVersion").and_then(|v| v.as_str()).unwrap_or(current_version).to_string();
    let rel = app
        .get("releases")
        .and_then(|r| r.as_array())
        .and_then(|arr| arr.first());
    let changelog = rel
        .and_then(|r| r.get("changelog"))
        .and_then(|c| c.as_str())
        .unwrap_or("")
        .to_string();
    let art = rel
        .and_then(|r| r.get("artifacts"))
        .and_then(|a| a.as_array())
        .and_then(|arr| {
            arr.iter()
                .find(|x| x.get("ext").and_then(|e| e.as_str()) == Some(".exe"))
                .or_else(|| arr.first())
        });
    let filename = art.and_then(|a| a.get("filename")).and_then(|f| f.as_str()).unwrap_or("").to_string();
    let sha256 = art.and_then(|a| a.get("sha256")).and_then(|s| s.as_str()).unwrap_or("").to_string();
    Ok(UpdateCheckResult {
        source: "appvault".into(),
        current_version: current_version.to_string(),
        latest_version: latest.clone(),
        has_update: is_newer_version(&latest, current_version),
        changelog,
        filename,
        sha256,
    })
}

pub fn sha256_file_hex(path: &Path) -> Result<String, String> {
    let bytes = fs::read(path).map_err(|e| format!("Read failed: {e}"))?;
    let mut hasher = Sha256::new();
    hasher.update(&bytes);
    Ok(hasher.finalize().iter().map(|b| format!("{b:02x}")).collect())
}

pub fn backup_current_executable(current_exe: &Path, version: &str) -> Result<PathBuf, String> {
    let parent = current_exe.parent().unwrap_or_else(|| Path::new("."));
    let bak_dir = parent.join(".backups");
    fs::create_dir_all(&bak_dir).map_err(|e| format!("Backup dir error: {e}"))?;
    let ext = current_exe.extension().and_then(|e| e.to_str()).unwrap_or("bin");
    let bak_path = bak_dir.join(format!("{APP_NAME}-{version}.{ext}"));
    fs::copy(current_exe, &bak_path).map_err(|e| format!("Backup copy failed: {e}"))?;
    Ok(bak_path)
}

pub fn rollback_latest_backup(current_exe: &Path) -> Result<String, String> {
    let parent = current_exe.parent().unwrap_or_else(|| Path::new("."));
    let bak_dir = parent.join(".backups");
    let mut entries: Vec<PathBuf> = fs::read_dir(&bak_dir)
        .map_err(|_| "No .backups folder found".to_string())?
        .flatten()
        .map(|e| e.path())
        .filter(|p| p.is_file())
        .collect();
    entries.sort();
    let latest = entries.pop().ok_or("No backup executable available for rollback")?;
    let tmp_old = current_exe.with_extension("old_tmp");
    let _ = fs::remove_file(&tmp_old);
    if current_exe.exists() {
        fs::rename(current_exe, &tmp_old).map_err(|e| format!("Cannot rotate current exe: {e}"))?;
    }
    if let Err(e) = fs::copy(&latest, current_exe) {
        let _ = fs::rename(&tmp_old, current_exe);
        return Err(format!("Rollback failed: {e}"));
    }
    let _ = fs::remove_file(&tmp_old);
    Ok(latest.to_string_lossy().into_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_semver_compare() {
        assert!(is_newer_version("2.20.0", "2.19.0"));
        assert!(is_newer_version("v2.20.1", "2.20.0"));
        assert!(!is_newer_version("2.19.0", "2.19.0"));
        assert!(!is_newer_version("2.18.9", "2.19.0"));
    }

    #[test]
    fn test_hmac_sha256_known_vector() {
        // RFC 4231 Test Case 2 ("Jefe", "what do ya want for nothing?")
        let mac = hmac_sha256_hex(b"Jefe", b"what do ya want for nothing?");
        assert_eq!(
            mac,
            "5bdcc146bf60754e6a042426089575c75a003f089d2739839dec58b964ec3843"
        );
    }
}
