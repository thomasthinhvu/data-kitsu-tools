use rayon::prelude::*;
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs::{self, File};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SequenceQcReport {
    pub total: usize,
    pub valid: usize,
    pub zero_bytes: Vec<PathBuf>,
    pub corrupt: Vec<(PathBuf, String)>,
    pub missing_frames: Vec<i64>,
    pub frame_range: String,
    pub healthy: bool,
    pub summary: String,
}

fn frame_num_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(\d+)\.[^.]+$").unwrap())
}

fn version_tag_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)[_\-.]v(\d+)").unwrap())
}

pub fn inspect_file_header(path: &Path) -> (bool, String) {
    let meta = match fs::metadata(path) {
        Ok(m) => m,
        Err(e) => return (false, format!("stat failed: {e}")),
    };
    let size = meta.len();
    if size == 0 {
        return (false, "0-byte file".to_string());
    }

    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|s| format!(".{}", s.to_ascii_lowercase()))
        .unwrap_or_default();

    let mut f = match File::open(path) {
        Ok(f) => f,
        Err(e) => return (false, format!("open failed: {e}")),
    };
    let mut head = [0u8; 16];
    let n = match f.read(&mut head) {
        Ok(n) => n,
        Err(e) => return (false, format!("read failed: {e}")),
    };
    let slice = &head[..n];

    match ext.as_str() {
        ".exr" => {
            if slice.len() >= 4 && slice[..4] == [0x76, 0x2f, 0x31, 0x01] {
                (true, "OK".into())
            } else {
                (false, "invalid EXR magic".into())
            }
        }
        ".dpx" => {
            if slice.len() >= 4 && (&slice[..4] == b"SDPX" || &slice[..4] == b"XPDS") {
                (true, "OK".into())
            } else {
                (false, "invalid DPX magic".into())
            }
        }
        ".png" => {
            if slice.len() >= 8 && slice[..8] == [0x89, b'P', b'N', b'G', 0x0d, 0x0a, 0x1a, 0x0a] {
                (true, "OK".into())
            } else {
                (false, "invalid PNG magic".into())
            }
        }
        ".jpg" | ".jpeg" => {
            if slice.len() >= 3 && slice[..3] == [0xff, 0xd8, 0xff] {
                (true, "OK".into())
            } else {
                (false, "invalid JPEG magic".into())
            }
        }
        ".tif" | ".tiff" => {
            if slice.len() >= 4
                && (slice[..4] == [b'I', b'I', 0x2a, 0x00]
                    || slice[..4] == [b'M', b'M', 0x00, 0x2a])
            {
                (true, "OK".into())
            } else {
                (false, "invalid TIFF magic".into())
            }
        }
        ".mov" | ".mp4" => {
            if slice.len() >= 8 {
                let atom = &slice[4..8];
                if matches!(atom, b"ftyp" | b"moov" | b"mdat" | b"wide" | b"free" | b"skip") {
                    (true, "OK".into())
                } else {
                    (false, "invalid MOV/MP4 atom".into())
                }
            } else {
                (false, "truncated MOV/MP4".into())
            }
        }
        _ => (true, "OK".into()),
    }
}

pub fn inspect_sequence_qc(files: &[PathBuf], expected_frames: Option<i64>) -> SequenceQcReport {
    let checks: Vec<(PathBuf, bool, String, Option<i64>)> = files
        .par_iter()
        .map(|f| {
            let (ok, reason) = inspect_file_header(f);
            let fnum = f
                .file_name()
                .and_then(|n| n.to_str())
                .and_then(|name| frame_num_re().captures(name))
                .and_then(|cap| cap.get(1))
                .and_then(|m| m.as_str().parse::<i64>().ok());
            (f.clone(), ok, reason, fnum)
        })
        .collect();

    let mut zero_bytes = Vec::new();
    let mut corrupt = Vec::new();
    let mut frame_nums = Vec::new();

    for (path, ok, reason, fnum) in checks {
        if !ok {
            if reason.contains("0-byte") {
                zero_bytes.push(path);
            } else {
                corrupt.push((path, reason));
            }
        }
        if let Some(n) = fnum {
            frame_nums.push(n);
        }
    }

    let mut missing_frames = Vec::new();
    let mut frame_range = String::new();
    if let (Some(&lo), Some(&hi)) = (frame_nums.iter().min(), frame_nums.iter().max()) {
        frame_range = format!("{lo}-{hi}");
        if hi - lo <= 100_000 {
            let present: HashSet<i64> = frame_nums.into_iter().collect();
            for n in lo..=hi {
                if !present.contains(&n) {
                    missing_frames.push(n);
                }
            }
        }
    }

    let total = files.len();
    let all_video_containers = total > 0
        && files.iter().all(|p| {
            matches!(
                p.extension()
                    .and_then(|e| e.to_str())
                    .map(|s| s.to_ascii_lowercase())
                    .as_deref(),
                Some("mov") | Some("mp4") | Some("mxf") | Some("avi") | Some("mkv")
            )
        });
    let frame_count_ok = all_video_containers
        || expected_frames.map_or(true, |exp| exp <= 0 || total as i64 == exp);
    let healthy = total > 0
        && zero_bytes.is_empty()
        && corrupt.is_empty()
        && missing_frames.is_empty()
        && frame_count_ok;

    let mut parts = Vec::new();
    if !frame_range.is_empty() {
        parts.push(format!("range {frame_range}"));
    }
    if !zero_bytes.is_empty() {
        parts.push(format!("{} zero-byte", zero_bytes.len()));
    }
    if !corrupt.is_empty() {
        parts.push(format!("{} corrupt header", corrupt.len()));
    }
    if !missing_frames.is_empty() {
        let shown: Vec<String> = missing_frames.iter().take(8).map(|n| n.to_string()).collect();
        let suffix = if missing_frames.len() > 8 { ", ..." } else { "" };
        parts.push(format!("{} missing [{}{}]", missing_frames.len(), shown.join(", "), suffix));
    }
    if !all_video_containers {
        if let Some(exp) = expected_frames {
            if exp > 0 && total as i64 != exp {
                parts.push(format!("count {total} != expected {exp}"));
            }
        }
    }

    SequenceQcReport {
        total,
        valid: total.saturating_sub(zero_bytes.len() + corrupt.len()),
        zero_bytes,
        corrupt,
        missing_frames,
        frame_range,
        healthy,
        summary: if parts.is_empty() { "OK".into() } else { parts.join("; ") },
    }
}

pub fn compare_version_frames(
    src_count: usize,
    dst_parent: &Path,
    new_folder_name: &str,
    shot_name: &str,
) -> Option<String> {
    if !dst_parent.is_dir() || src_count == 0 {
        return None;
    }
    let new_ver = version_tag_re()
        .captures(new_folder_name)
        .and_then(|c| c.get(1))
        .and_then(|m| m.as_str().parse::<i32>().ok());
    let prefix = shot_name.to_ascii_lowercase();

    let mut best_prev_ver = -1i32;
    let mut best_prev_dir: Option<PathBuf> = None;

    if let Ok(entries) = fs::read_dir(dst_parent) {
        for entry in entries.flatten() {
            let path = entry.path();
            if !path.is_dir() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_string();
            if !name.to_ascii_lowercase().starts_with(&prefix) || name == new_folder_name {
                continue;
            }
            let ver = version_tag_re()
                .captures(&name)
                .and_then(|c| c.get(1))
                .and_then(|m| m.as_str().parse::<i32>().ok())
                .unwrap_or(0);
            if let Some(nv) = new_ver {
                if ver >= nv {
                    continue;
                }
            }
            if ver > best_prev_ver {
                best_prev_ver = ver;
                best_prev_dir = Some(path);
            }
        }
    }

    let prev_dir = best_prev_dir?;
    let prev_count = fs::read_dir(&prev_dir)
        .ok()?
        .flatten()
        .filter(|e| {
            let name = e.file_name().to_string_lossy().to_string();
            !name.starts_with("._") && e.path().is_file()
        })
        .count();

    if prev_count > 0 && prev_count != src_count {
        let prev_name = prev_dir.file_name().unwrap_or_default().to_string_lossy();
        return Some(format!(
            "Version diff for {shot_name}: {new_folder_name} has {src_count} file(s) vs {prev_name} on destination ({prev_count} file(s))"
        ));
    }
    None
}

/// Compare a new render version against a previous destination version to flag
/// frame-count drift or average frame-size drop (>35% suggests black frames / missing AOVs).
pub fn compare_prev_version_anomaly(
    new_count: usize,
    new_total_bytes: u64,
    prev_count: usize,
    prev_total_bytes: u64,
) -> Option<String> {
    if prev_count == 0 || prev_total_bytes == 0 || new_count == 0 {
        return None;
    }
    let mut warnings = Vec::new();
    if new_count != prev_count {
        warnings.push(format!("count drift ({prev_count}f -> {new_count}f)"));
    }
    let prev_avg = prev_total_bytes as f64 / prev_count as f64;
    let new_avg = new_total_bytes as f64 / new_count as f64;
    if prev_avg > 0.0 && new_avg < prev_avg * 0.65 {
        let drop_pct = ((1.0 - (new_avg / prev_avg)) * 100.0).round() as i32;
        warnings.push(format!("avg size drop -{drop_pct}%"));
    }
    if warnings.is_empty() {
        None
    } else {
        Some(format!("QC diff: {}", warnings.join(", ")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;

    #[test]
    fn test_qc_headers_and_gaps() {
        let tmp = std::env::temp_dir().join("dkt_qc_test");
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();

        let f1 = tmp.join("shot_0010.exr");
        let f2 = tmp.join("shot_0012.exr");
        let f3 = tmp.join("shot_0013.exr");

        let mut h1 = File::create(&f1).unwrap();
        h1.write_all(&[0x76, 0x2f, 0x31, 0x01, 0x02, 0x00, 0x00, 0x00]).unwrap();

        let mut h2 = File::create(&f2).unwrap();
        h2.write_all(&[0x76, 0x2f, 0x31, 0x01, 0x02, 0x00, 0x00, 0x00]).unwrap();

        // 0-byte file
        File::create(&f3).unwrap();

        let report = inspect_sequence_qc(&[f1, f2, f3], Some(4));
        assert_eq!(report.total, 3);
        assert_eq!(report.zero_bytes.len(), 1);
        assert_eq!(report.missing_frames, vec![11]);
        assert!(!report.healthy);

        let _ = fs::remove_dir_all(&tmp);
    }
}
