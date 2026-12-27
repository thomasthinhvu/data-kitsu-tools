use regex::Regex;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::OnceLock;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

pub fn find_ffmpeg(configured: &str) -> Option<String> {
    if !configured.trim().is_empty() && Path::new(configured.trim()).is_file() {
        return Some(configured.trim().to_string());
    }
    for cand in ["ffmpeg", "ffmpeg.exe"] {
        let mut cmd = Command::new(cand);
        cmd.arg("-version").stdin(Stdio::null());
        #[cfg(windows)]
        cmd.creation_flags(0x0800_0000);
        if let Ok(out) = cmd.output() {
            if out.status.success() {
                return Some(cand.to_string());
            }
        }
    }
    None
}

pub fn render_preview_mp4(
    ffmpeg_bin: &str,
    files: &[PathBuf],
    out_mp4: &Path,
    burnin_slate: &str,
) -> Result<PathBuf, String> {
    if files.is_empty() {
        return Err("No source files for MP4 preview".into());
    }
    if let Some(parent) = out_mp4.parent() {
        let _ = std::fs::create_dir_all(parent);
    }

    let first = &files[0];
    let ext = first
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();

    let vf = if burnin_slate.trim().is_empty() {
        "scale=1280:-2,format=yuv420p".to_string()
    } else {
        let esc = burnin_slate.replace(':', "\\:").replace('\'', "");
        format!("scale=1280:-2,drawtext=text='{esc}':fontcolor=white:fontsize=20:x=20:y=h-40:box=1:boxcolor=black@0.55,format=yuv420p")
    };

    let mut cmd = Command::new(ffmpeg_bin);
    cmd.arg("-y").args(["-loglevel", "error"]).stdin(Stdio::null());
    let mut temp_concat: Option<PathBuf> = None;
    if matches!(ext.as_str(), "mov" | "mp4" | "mxf") {
        cmd.arg("-i").arg(first);
    } else {
        // Use concat demuxer list so arbitrary frame padding / gaps work cleanly
        let list_path = out_mp4.with_extension("concat.txt");
        let mut list_txt = String::new();
        for f in files {
            let p = f.to_string_lossy().replace('\'', "'\\''");
            list_txt.push_str(&format!("file '{p}'\nduration 0.0416667\n"));
        }
        if let Some(last) = files.last() {
            let p = last.to_string_lossy().replace('\'', "'\\''");
            list_txt.push_str(&format!("file '{p}'\n"));
        }
        std::fs::write(&list_path, list_txt).map_err(|e| format!("Write concat list failed: {e}"))?;
        if ext == "exr" {
            cmd.args(["-apply_trc", "iec61966_2_1"]);
        }
        cmd.args(["-f", "concat", "-safe", "0", "-i"])
            .arg(&list_path)
            .args(["-vsync", "vfr"]);
        temp_concat = Some(list_path);
    }
    cmd.args(["-vf", &vf, "-c:v", "libx264", "-preset", "fast", "-crf", "23", "-an", "-movflags", "+faststart"])
        .arg(out_mp4);

    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000);

    let out = cmd
        .output()
        .map_err(|e| format!("FFmpeg execution failed: {e}"));
    if let Some(tc) = temp_concat {
        let _ = std::fs::remove_file(tc);
    }
    let out = out?;
    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        return Err(format!("FFmpeg failed: {}", err.chars().take(240).collect::<String>()));
    }
    Ok(out_mp4.to_path_buf())
}

pub fn capture_first_frame_jpg(
    ffmpeg_bin: &str,
    files: &[PathBuf],
    out_jpg: &Path,
) -> Result<PathBuf, String> {
    if files.is_empty() {
        return Err("No source files for JPG preview".into());
    }
    if let Some(parent) = out_jpg.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    let first = &files[0];
    let ext = first
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let mut cmd = Command::new(ffmpeg_bin);
    cmd.arg("-y").args(["-loglevel", "error"]).stdin(Stdio::null());
    if ext == "exr" {
        cmd.args(["-apply_trc", "iec61966_2_1"]);
    }
    cmd.arg("-i")
        .arg(first)
        .args(["-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "3"])
        .arg(out_jpg);
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000);

    let out = cmd
        .output()
        .map_err(|e| format!("FFmpeg JPG failed: {e}"))?;
    if !out.status.success() || !out_jpg.is_file() {
        return Err("FFmpeg failed to capture frame-1 JPG".into());
    }
    Ok(out_jpg.to_path_buf())
}

pub fn discover_openrv_executables() -> Vec<String> {
    let mut found = Vec::new();
    let candidates = [
        r"C:\Program Files\OpenRV\bin\rv.exe",
        r"C:\Program Files (x86)\OpenRV\bin\rv.exe",
        r"C:\Program Files\ShotGrid\RV\bin\rv.exe",
        r"C:\Program Files\Tweak\RV\bin\rv.exe",
    ];
    for c in candidates {
        if Path::new(c).is_file() {
            found.push(c.to_string());
        }
    }
    if let Ok(path_var) = std::env::var("PATH") {
        for dir in path_var.split(';') {
            let p = Path::new(dir).join("rv.exe");
            if p.is_file() {
                let s = p.to_string_lossy().into_owned();
                if !found.contains(&s) {
                    found.push(s);
                }
            }
        }
    }
    found
}

pub fn build_rv_source_for_folder(folder: &Path) -> String {
    if !folder.is_dir() {
        return folder.to_string_lossy().into_owned();
    }
    let mut files: Vec<PathBuf> = std::fs::read_dir(folder)
        .ok()
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path())
        .filter(|p| {
            p.is_file()
                && !p
                    .file_name()
                    .and_then(|n| n.to_str())
                    .unwrap_or("")
                    .starts_with("._")
        })
        .collect();
    files.sort();
    if files.is_empty() {
        return folder.to_string_lossy().into_owned();
    }

    for f in &files {
        let ext = f
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if matches!(ext.as_str(), "mov" | "mp4" | "mxf" | "avi" | "mkv") {
            return f.to_string_lossy().into_owned();
        }
    }

    static IMG_RE: OnceLock<Regex> = OnceLock::new();
    let img_re = IMG_RE.get_or_init(|| Regex::new(r"^(.*?)(\d+)(\.[A-Za-z0-9]+)$").unwrap());
    let mut parsed: Vec<(String, String, i64, String)> = Vec::new();
    for f in &files {
        let ext = f
            .extension()
            .and_then(|e| e.to_str())
            .unwrap_or("")
            .to_ascii_lowercase();
        if !matches!(
            ext.as_str(),
            "exr" | "dpx" | "png" | "jpg" | "jpeg" | "tif" | "tiff"
        ) {
            continue;
        }
        if let Some(name) = f.file_name().and_then(|n| n.to_str()) {
            if let Some(c) = img_re.captures(name) {
                let prefix = c[1].to_string();
                let digits = c[2].to_string();
                if let Ok(num) = digits.parse::<i64>() {
                    parsed.push((prefix, digits, num, c[3].to_string()));
                }
            }
        }
    }
    if parsed.is_empty() {
        return files[0].to_string_lossy().into_owned();
    }
    let (ref p0, ref d0, _, ref e0) = parsed[0];
    let same: Vec<i64> = parsed
        .iter()
        .filter(|(p, _, _, e)| p == p0 && e.eq_ignore_ascii_case(e0))
        .map(|(_, _, n, _)| *n)
        .collect();
    if same.len() <= 1 {
        return files[0].to_string_lossy().into_owned();
    }
    let lo = same.iter().min().copied().unwrap_or(0);
    let hi = same.iter().max().copied().unwrap_or(0);
    let pad = d0.len();
    let hashes = if pad == 4 {
        "#".repeat(pad)
    } else {
        "@".repeat(pad)
    };
    folder
        .join(format!("{p0}{lo}-{hi}{hashes}{e0}"))
        .to_string_lossy()
        .into_owned()
}

pub fn launch_openrv_multi(
    configured_rv: &str,
    folders: &[PathBuf],
    fps: f64,
    wipe: bool,
) -> Result<(), String> {
    let rv_bin = if !configured_rv.trim().is_empty() && Path::new(configured_rv.trim()).is_file() {
        configured_rv.trim().to_string()
    } else {
        discover_openrv_executables()
            .into_iter()
            .next()
            .unwrap_or_else(|| "rv".to_string())
    };

    let sources: Vec<String> = folders
        .iter()
        .map(|p| build_rv_source_for_folder(p))
        .filter(|s| !s.is_empty())
        .collect();
    if sources.is_empty() {
        return Err("No playable sources for OpenRV".into());
    }

    let mut cmd = Command::new(&rv_bin);
    cmd.args(["-fps", &format!("{}", fps.max(1.0).round() as i32)]);
    if wipe && sources.len() >= 2 {
        cmd.arg("-wipe");
    }
    cmd.arg("-play");
    for s in &sources {
        cmd.arg(s);
    }
    cmd.spawn()
        .map_err(|e| format!("Failed launching OpenRV ({rv_bin}): {e}"))?;
    Ok(())
}

pub fn launch_openrv(configured_rv: &str, target_path: &Path) -> Result<(), String> {
    launch_openrv_multi(configured_rv, &[target_path.to_path_buf()], 24.0, false)
}

pub fn open_in_explorer(target_path: &Path) -> Result<(), String> {
    #[cfg(windows)]
    {
        if target_path.is_file() {
            Command::new("explorer")
                .arg(format!("/select,{}", target_path.display()))
                .spawn()
                .map_err(|e| format!("Explorer error: {e}"))?;
        } else {
            Command::new("explorer")
                .arg(target_path)
                .spawn()
                .map_err(|e| format!("Explorer error: {e}"))?;
        }
    }
    #[cfg(target_os = "macos")]
    {
        let mut cmd = Command::new("open");
        if target_path.is_file() {
            cmd.arg("-R").arg(target_path);
        } else {
            cmd.arg(target_path);
        }
        cmd.spawn().map_err(|e| format!("Finder error: {e}"))?;
    }
    #[cfg(target_os = "linux")]
    {
        let dir = if target_path.is_file() {
            target_path.parent().unwrap_or(target_path)
        } else {
            target_path
        };
        Command::new("xdg-open")
            .arg(dir)
            .spawn()
            .map_err(|e| format!("xdg-open error: {e}"))?;
    }
    Ok(())
}

pub fn probe_media_metadata(ffmpeg_bin: &str, file_path: &Path) -> serde_json::Value {
    let ffprobe = if ffmpeg_bin.to_ascii_lowercase().contains("ffmpeg") {
        let p = Path::new(ffmpeg_bin);
        let name = p
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("ffmpeg")
            .replace("ffmpeg", "ffprobe")
            .replace("FFMPEG", "ffprobe");
        p.with_file_name(name).to_string_lossy().into_owned()
    } else {
        "ffprobe".to_string()
    };
    let mut cmd = Command::new(&ffprobe);
    cmd.args([
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=codec_name,width,height,r_frame_rate,nb_frames,duration",
        "-of",
        "json",
    ])
    .arg(file_path)
    .stdin(Stdio::null());
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000);
    if let Ok(out) = cmd.output() {
        if out.status.success() {
            if let Ok(val) = serde_json::from_slice::<serde_json::Value>(&out.stdout) {
                if let Some(st) = val.get("streams").and_then(|s| s.get(0)) {
                    return st.clone();
                }
            }
        }
    }
    serde_json::json!({})
}

pub fn capture_contact_sheet_jpg(
    ffmpeg_bin: &str,
    files: &[PathBuf],
    out_jpg: &Path,
) -> Result<PathBuf, String> {
    if files.len() < 3 {
        return capture_first_frame_jpg(ffmpeg_bin, files, out_jpg);
    }
    let tmp = std::env::temp_dir().join("dkt_cs");
    let _ = std::fs::create_dir_all(&tmp);
    let picks = [0usize, files.len() / 2, files.len() - 1];
    let mut parts = Vec::new();
    for (i, idx) in picks.iter().enumerate() {
        let p = tmp.join(format!("f_{i}.jpg"));
        if capture_first_frame_jpg(ffmpeg_bin, &[files[*idx].clone()], &p).is_ok() {
            parts.push(p);
        }
    }
    if parts.len() < 3 {
        return capture_first_frame_jpg(ffmpeg_bin, files, out_jpg);
    }
    let mut cmd = Command::new(ffmpeg_bin);
    cmd.arg("-y").args(["-loglevel", "error"]).stdin(Stdio::null());
    for p in &parts {
        cmd.arg("-i").arg(p);
    }
    cmd.args([
        "-filter_complex",
        "[0:v]scale=426:-2[a];[1:v]scale=426:-2[b];[2:v]scale=426:-2[c];[a][b][c]hstack=inputs=3",
        "-q:v",
        "3",
    ])
    .arg(out_jpg);
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000);
    let out = cmd.output().map_err(|e| format!("Contact sheet failed: {e}"))?;
    if !out.status.success() || !out_jpg.is_file() {
        return capture_first_frame_jpg(ffmpeg_bin, files, out_jpg);
    }
    Ok(out_jpg.to_path_buf())
}
