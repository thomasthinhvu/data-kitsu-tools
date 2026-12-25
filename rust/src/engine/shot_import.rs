use base64::Engine;
use calamine::{open_workbook_auto, Reader};
use regex::Regex;
use serde::{Deserialize, Serialize};
use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::process::Command;
use std::sync::OnceLock;

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct ImportedShot {
    pub seq: String,
    pub name: String,
    pub frames: Option<i64>,
    pub source: String,
    #[serde(default)]
    pub version: String,
    #[serde(default)]
    pub dept: String,
}

fn range_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"^\s*(\d+)\s*[-–~:]\s*(\d+)\s*$").unwrap())
}

fn generic_shot_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(r"(?i)\b([A-Za-z0-9]{2,}(?:[_\-][A-Za-z0-9]+)*[_\-](?:SH|SC|SHOT|S)?\d{2,5}[A-Za-z]?)\b").unwrap()
    })
}

fn nuke_hint_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?im)^\s*(Write\w*|DeepWrite|file|fileName)\b").unwrap())
}

fn nuke_file_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?im)^\s*file\s+(?:"([^"]+)"|([^\s{}]+))"#).unwrap())
}

fn nuke_filename_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?im)^\s*fileName\s+(?:"([^"]+)"|([^\s{}]+))"#).unwrap())
}

fn nuke_ver_dir_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)(?:^|[_\-])v(\d{1,4})$").unwrap())
}

fn nuke_seq_dir_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^(?:[A-Za-z0-9]{1,8}[_\-])?(?:SC|SQ|SEQ|EP|R)\d+[A-Za-z0-9_\-]*$").unwrap())
}

pub fn parse_frame_value(raw: &str) -> Option<i64> {
    let s = raw.trim();
    if s.is_empty() {
        return None;
    }
    if let Some(cap) = range_re().captures(s) {
        let a: i64 = cap.get(1)?.as_str().parse().ok()?;
        let b: i64 = cap.get(2)?.as_str().parse().ok()?;
        if b >= a {
            return Some(b - a + 1);
        }
    }
    let clean = s.replace(',', "");
    if let Ok(v) = clean.parse::<f64>() {
        let iv = v.round() as i64;
        if iv > 0 && iv < 500_000 {
            return Some(iv);
        }
    }
    None
}

pub fn parse_nuke_write_shots(text: &str) -> Vec<ImportedShot> {
    if text.trim().is_empty() || !nuke_hint_re().is_match(text) {
        return Vec::new();
    }

    let mut valid_paths = Vec::new();
    for cap in nuke_file_re().captures_iter(text) {
        let raw = cap
            .get(1)
            .or_else(|| cap.get(2))
            .map(|m| m.as_str().trim())
            .unwrap_or("");
        if !raw.is_empty() && !raw.starts_with('[') && raw.to_ascii_lowercase() != "filenotinpipeline" {
            valid_paths.push(raw.to_string());
        }
    }
    if valid_paths.is_empty() {
        for cap in nuke_filename_re().captures_iter(text) {
            let raw = cap
                .get(1)
                .or_else(|| cap.get(2))
                .map(|m| m.as_str().trim())
                .unwrap_or("");
            if !raw.is_empty() && !raw.starts_with('[') && raw.to_ascii_lowercase() != "filenotinpipeline" {
                valid_paths.push(raw.to_string());
            }
        }
    }

    let mut records = Vec::new();
    let mut seen = HashSet::new();

    for raw_path in valid_paths {
        let norm = raw_path.replace('\\', "/");
        let p = Path::new(&norm);
        let parent = match p.parent() {
            Some(pr) => pr,
            None => continue,
        };
        let parent_name = parent.file_name().and_then(|s| s.to_str()).unwrap_or("");
        let gp = parent.parent();
        let gp_name = gp
            .and_then(|g| g.file_name())
            .and_then(|s| s.to_str())
            .unwrap_or("");

        let (shot_name, shot_dir) = if !gp_name.is_empty()
            && (nuke_ver_dir_re().is_match(parent_name)
                || parent_name
                    .to_ascii_lowercase()
                    .starts_with(&format!("{}_", gp_name.to_ascii_lowercase()))
                || parent_name
                    .to_ascii_lowercase()
                    .starts_with(&format!("{}-", gp_name.to_ascii_lowercase())))
        {
            (gp_name.to_string(), gp.unwrap())
        } else {
            let stripped = nuke_ver_dir_re().replace(parent_name, "").to_string();
            let fallback = if stripped.is_empty() {
                p.file_stem()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .split('.')
                    .next()
                    .unwrap_or("")
                    .to_string()
            } else {
                stripped
            };
            (fallback, parent)
        };

        let shot_name = shot_name.trim().to_string();
        if shot_name.is_empty() || seen.contains(&shot_name) || shot_name.contains('/') || shot_name.contains('\\') {
            continue;
        }
        seen.insert(shot_name.clone());

        let version = nuke_ver_dir_re()
            .captures(parent_name)
            .and_then(|c| c.get(1))
            .and_then(|m| m.as_str().parse::<u32>().ok())
            .map(|v| format!("v{v:02}"))
            .unwrap_or_default();

        let seq_cand = shot_dir
            .parent()
            .and_then(|s| s.file_name())
            .and_then(|s| s.to_str())
            .unwrap_or("")
            .trim();
        let seq = if !seq_cand.is_empty() && nuke_seq_dir_re().is_match(seq_cand) {
            seq_cand.to_string()
        } else {
            String::new()
        };

        let low_pn = parent_name.to_ascii_lowercase();
        let dept = if low_pn.contains("_prep") || low_pn.contains("-prep") {
            "prep".to_string()
        } else if low_pn.contains("_comp") || low_pn.contains("-comp") {
            "comp".to_string()
        } else {
            String::new()
        };

        records.push(ImportedShot {
            seq,
            name: shot_name,
            frames: None,
            source: "Nuke Write".into(),
            version,
            dept,
        });
    }

    records
}

fn decode_bytes_to_string(bytes: &[u8]) -> String {
    if bytes.starts_with(&[0xFF, 0xFE]) {
        let (cow, _, _) = encoding_rs::UTF_16LE.decode(&bytes[2..]);
        return cow.into_owned();
    }
    if bytes.starts_with(&[0xFE, 0xFF]) {
        let (cow, _, _) = encoding_rs::UTF_16BE.decode(&bytes[2..]);
        return cow.into_owned();
    }
    if bytes.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return String::from_utf8_lossy(&bytes[3..]).into_owned();
    }
    if let Ok(s) = std::str::from_utf8(bytes) {
        return s.to_string();
    }
    let (cow, _, _) = encoding_rs::WINDOWS_1258.decode(bytes);
    cow.into_owned()
}

pub fn parse_shots_from_table(rows: &[Vec<String>], source_label: &str) -> Vec<ImportedShot> {
    if rows.is_empty() {
        return Vec::new();
    }

    let mut header_idx = None;
    let mut col_shot = None;
    let mut col_seq = None;
    let mut col_frames = None;
    let mut col_start = None;
    let mut col_end = None;

    for (r_idx, row) in rows.iter().take(15).enumerate() {
        for (c_idx, cell) in row.iter().enumerate() {
            let k = cell.trim().to_ascii_lowercase();
            if matches!(k.as_str(), "shot" | "shot name" | "shot_name" | "name" | "shot code" | "code" | "clip" | "ten shot" | "tên shot") {
                col_shot = Some(c_idx);
                header_idx = Some(r_idx);
            } else if matches!(k.as_str(), "seq" | "sequence" | "scene" | "ep" | "episode" | "cảnh" | "canh") {
                col_seq = Some(c_idx);
            } else if matches!(k.as_str(), "frames" | "frame" | "frame count" | "frame_count" | "duration" | "nb_frames" | "length" | "số frame" | "so frame") {
                col_frames = Some(c_idx);
            } else if matches!(k.as_str(), "start" | "frame in" | "in" | "cut in" | "start frame") {
                col_start = Some(c_idx);
            } else if matches!(k.as_str(), "end" | "frame out" | "out" | "cut out" | "end frame") {
                col_end = Some(c_idx);
            }
        }
        if col_shot.is_some() {
            break;
        }
    }

    let start_row = header_idx.map(|i| i + 1).unwrap_or(0);
    let shot_col = col_shot.unwrap_or(0);
    let mut out = Vec::new();
    let mut seen = HashSet::new();

    for row in rows.iter().skip(start_row) {
        let name = row.get(shot_col).map(|s| s.trim()).unwrap_or("");
        if name.is_empty() || seen.contains(name) {
            continue;
        }
        if matches!(name.to_ascii_lowercase().as_str(), "shot" | "name" | "total" | "sum") {
            continue;
        }
        seen.insert(name.to_string());

        let seq = col_seq
            .and_then(|c| row.get(c))
            .map(|s| s.trim().to_string())
            .unwrap_or_default();

        let mut frames = col_frames
            .and_then(|c| row.get(c))
            .and_then(|s| parse_frame_value(s));

        if frames.is_none() {
            if let (Some(cs), Some(ce)) = (col_start, col_end) {
                if let (Some(a), Some(b)) = (
                    row.get(cs).and_then(|s| parse_frame_value(s)),
                    row.get(ce).and_then(|s| parse_frame_value(s)),
                ) {
                    if b >= a {
                        frames = Some(b - a + 1);
                    }
                }
            }
        }

        out.push(ImportedShot {
            seq,
            name: name.to_string(),
            frames,
            source: source_label.to_string(),
            version: String::new(),
            dept: String::new(),
        });
    }

    out
}

pub fn parse_media_file_path(path: &Path) -> Option<ImportedShot> {
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !matches!(
        ext.as_str(),
        "mov" | "mp4" | "mxf" | "avi" | "mkv" | "exr" | "dpx" | "tif" | "tiff" | "jpg" | "jpeg" | "png"
    ) {
        return None;
    }
    let stem = path.file_stem().and_then(|s| s.to_str())?.trim();
    if stem.is_empty() {
        return None;
    }
    // Strip trailing frame number token for image sequences (e.g. shot_v01.1001 or shot_v01_%04d)
    let clean_stem = if matches!(ext.as_str(), "exr" | "dpx" | "tif" | "tiff" | "jpg" | "jpeg" | "png") {
        stem.trim_end_matches(|c: char| c.is_ascii_digit() || c == '.' || c == '_' || c == '%')
    } else {
        stem
    };
    let ver = nuke_ver_dir_re()
        .captures(clean_stem)
        .and_then(|c| c.get(1))
        .map(|m| format!("v{}", m.as_str()))
        .unwrap_or_default();
    let low = clean_stem.to_ascii_lowercase();
    let dept = if low.contains("prep") {
        "prep".into()
    } else if low.contains("comp") {
        "comp".into()
    } else {
        String::new()
    };
    let name = generic_shot_re()
        .captures(clean_stem)
        .and_then(|c| c.get(1))
        .map(|m| m.as_str().trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| clean_stem.to_string());
    let seq = path
        .parent()
        .and_then(|p| p.file_name())
        .and_then(|n| n.to_str())
        .filter(|s| nuke_seq_dir_re().is_match(s))
        .unwrap_or("")
        .to_string();
    let source = if matches!(ext.as_str(), "mov" | "mp4" | "mxf" | "avi" | "mkv") {
        "MOV/File".into()
    } else {
        "Media/File".into()
    };
    Some(ImportedShot {
        seq,
        name,
        frames: None,
        source,
        version: ver,
        dept,
    })
}

pub fn parse_shots_from_text(text: &str) -> Vec<ImportedShot> {
    let nuke = parse_nuke_write_shots(text);
    if !nuke.is_empty() {
        return nuke;
    }

    let lines: Vec<&str> = text.lines().filter(|l| !l.trim().is_empty()).collect();
    if lines.is_empty() {
        return Vec::new();
    }

    // Direct media file paths (e.g. pasted E:\...\HHCC_SC14_0190_comp_v02.mov)
    let mut media_out = Vec::new();
    let mut media_seen = HashSet::new();
    for line in &lines {
        let trimmed = line.trim().trim_matches('"').trim_matches('\'');
        if let Some(imp) = parse_media_file_path(Path::new(trimmed)) {
            if media_seen.insert(imp.name.clone()) {
                media_out.push(imp);
            }
        }
    }
    if !media_out.is_empty() {
        return media_out;
    }

    // Detect delimiter
    let delim = if lines[0].contains('\t') {
        '\t'
    } else if lines[0].matches(';').count() > lines[0].matches(',').count() {
        ';'
    } else if lines[0].contains(',') {
        ','
    } else {
        '\0'
    };

    if delim != '\0' {
        let rows: Vec<Vec<String>> = lines
            .iter()
            .map(|l| {
                l.split(delim)
                    .map(|c| c.trim().trim_matches('"').to_string())
                    .collect()
            })
            .collect();
        let parsed = parse_shots_from_table(&rows, "CSV/Text");
        if !parsed.is_empty() {
            return parsed;
        }
    }

    // Fallback: regex scan for shot names
    let mut out = Vec::new();
    let mut seen = HashSet::new();
    for line in &lines {
        for cap in generic_shot_re().captures_iter(line) {
            let token = cap.get(1).map(|m| m.as_str().trim()).unwrap_or("");
            if !token.is_empty() && !seen.contains(token) {
                seen.insert(token.to_string());
                out.push(ImportedShot {
                    seq: String::new(),
                    name: token.to_string(),
                    frames: None,
                    source: "Text/OCR".into(),
                    version: String::new(),
                    dept: String::new(),
                });
            }
        }
    }
    out
}

pub fn parse_csv_file(path: &Path) -> Result<Vec<ImportedShot>, String> {
    let bytes = fs::read(path).map_err(|e| format!("Cannot read CSV: {e}"))?;
    let text = decode_bytes_to_string(&bytes);
    Ok(parse_shots_from_text(&text))
}

pub fn parse_excel_file(path: &Path) -> Result<Vec<ImportedShot>, String> {
    let mut workbook = open_workbook_auto(path).map_err(|e| format!("Cannot open Excel: {e}"))?;
    let sheet_names = workbook.sheet_names().to_owned();
    let mut all_shots = Vec::new();
    for name in sheet_names {
        if let Ok(range) = workbook.worksheet_range(&name) {
            let rows: Vec<Vec<String>> = range
                .rows()
                .map(|r| r.iter().map(|c| c.to_string().trim().to_string()).collect())
                .collect();
            let mut shots = parse_shots_from_table(&rows, "Excel");
            all_shots.append(&mut shots);
            if !all_shots.is_empty() {
                break;
            }
        }
    }
    Ok(all_shots)
}

pub fn extract_shots_from_image(path: &Path) -> Result<Vec<ImportedShot>, String> {
    let abs = fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let path_str = abs.to_string_lossy().replace('\'', "''");

    // Try built-in Windows 10/11 WinRT OCR first (zero external binary needed)
    #[cfg(windows)]
    {
        let ps_script = format!(
            r#"$ErrorActionPreference='Stop';
Add-Type -AssemblyName System.Runtime.WindowsRuntime;
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime];
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime];
$null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime];
function Await($op, $t) {{
  $m = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {{ $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.IsGenericMethod }} | Select-Object -First 1;
  $task = $m.MakeGenericMethod($t).Invoke($null, @($op));
  $task.Wait();
  return $task.Result;
}}
$file = Await ([Windows.Storage.StorageFile]::GetFileFromPathAsync('{path_str}')) ([Windows.Storage.StorageFile]);
$stream = Await ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]);
$decoder = Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]);
$bmp = Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap]);
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromUserProfileLanguages();
$res = Await ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult]);
$res.Lines | ForEach-Object {{ $_.Text }}"#
        );

        let mut cmd = Command::new("powershell");
        cmd.args(["-NoProfile", "-NonInteractive", "-Command", &ps_script]);
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
        if let Ok(out) = cmd.output() {
            if out.status.success() {
                let text = String::from_utf8_lossy(&out.stdout).to_string();
                let shots = parse_shots_from_text(&text);
                if !shots.is_empty() {
                    return Ok(shots);
                }
            }
        }
    }

    // Fallback: tesseract CLI if installed on PATH
    let mut tcmd = Command::new("tesseract");
    tcmd.arg(&abs).arg("stdout").arg("--psm").arg("6");
    #[cfg(windows)]
    tcmd.creation_flags(0x0800_0000);
    if let Ok(out) = tcmd.output() {
        if out.status.success() {
            let text = String::from_utf8_lossy(&out.stdout).to_string();
            let shots = parse_shots_from_text(&text);
            if !shots.is_empty() {
                return Ok(shots);
            }
        }
    }

    Err("No shot names recognized in image (WinRT OCR / Tesseract found no matching shot tokens)".into())
}

pub async fn extract_shots_from_image_gemini(
    path: &Path,
    api_key: &str,
) -> Result<Vec<ImportedShot>, String> {
    let key = api_key.trim();
    if key.is_empty() {
        return Err("No Gemini API key".into());
    }
    let bytes = fs::read(path).map_err(|e| format!("Read image failed: {e}"))?;
    let b64 = base64::engine::general_purpose::STANDARD.encode(bytes);
    let ext = path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("png")
        .to_ascii_lowercase();
    let mime = match ext.as_str() {
        "jpg" | "jpeg" => "image/jpeg",
        "webp" => "image/webp",
        _ => "image/png",
    };
    let url = format!(
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={key}"
    );
    let body = serde_json::json!({
        "contents": [{
            "parts": [
                { "text": "Extract VFX shot table from this image as CSV with columns: SEQ,SHOT,FRAMES. Output only CSV lines without markdown fences." },
                { "inline_data": { "mime_type": mime, "data": b64 } }
            ]
        }]
    });
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(20))
        .build()
        .map_err(|e| e.to_string())?;
    let resp = client
        .post(&url)
        .json(&body)
        .send()
        .await
        .map_err(|e| format!("Gemini OCR HTTP error: {e}"))?;
    if !resp.status().is_success() {
        return Err(format!("Gemini OCR HTTP {}", resp.status()));
    }
    let val: serde_json::Value = resp.json().await.map_err(|e| e.to_string())?;
    let text = val["candidates"][0]["content"]["parts"][0]["text"]
        .as_str()
        .unwrap_or("");
    let shots = parse_shots_from_text(text);
    if shots.is_empty() {
        return Err("Gemini OCR returned no shot rows".into());
    }
    Ok(shots)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_nuke_write_shots() {
        let nk = r#"
Write {
 file "E:/PROJ/R4_SC14/HHCC_SC14_0190/HHCC_SC14_0190_Tom_comp_v02/HHCC_SC14_0190.%04d.exr"
 name Write1
}
"#;
        let shots = parse_nuke_write_shots(nk);
        assert_eq!(shots.len(), 1);
        assert_eq!(shots[0].name, "HHCC_SC14_0190");
        assert_eq!(shots[0].seq, "R4_SC14");
        assert_eq!(shots[0].version, "v02");
    }

    #[test]
    fn test_parse_csv_text() {
        let csv = "SEQ,SHOT,FRAMES\nSC01,SH_0010,120\nSC01,SH_0020,1001-1050\n";
        let shots = parse_shots_from_text(csv);
        assert_eq!(shots.len(), 2);
        assert_eq!(shots[0].frames, Some(120));
        assert_eq!(shots[1].frames, Some(50));
    }
}
