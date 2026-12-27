use crate::core::models::{
    CopyJob, DryRunSummary, RadarItem, ScanResult, ScanSettings, Shot, Unit,
};
use crate::engine::qc_inspector::{inspect_file_header, inspect_sequence_qc};
use chrono::Local;
use rayon::prelude::*;
use regex::Regex;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use walkdir::WalkDir;

fn ver_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)[_\-.]v(\d+)").unwrap())
}

fn pl_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^PL\d+").unwrap())
}

fn frame_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(\d+)\.[^.]+$").unwrap())
}

fn reel_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^r\d+$").unwrap())
}

fn num_token_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)^(\d+)(\.\d+)?([a-z]?)$").unwrap())
}

fn token_split_re() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[_\-\s]+").unwrap())
}

/// Tokenize a shot or folder name for matching (ported from Python `name_tokens`).
/// - Splits on `_`, `-`, and whitespace
/// - `strict=false` strips leading zeros on numbers (`090` == `0090`)
/// - Merges trailing single letter after number (`01_A` -> `1a`)
/// - `keep_reel=false` drops reel tag at index 1 (`HHCC_R1_SC04_020` -> `HHCC_SC04_020`)
pub fn name_tokens(name: &str, keep_reel: bool, strict: bool) -> Vec<String> {
    let raw: Vec<String> = token_split_re()
        .split(&name.trim().to_ascii_lowercase())
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .collect();
    let mut tokens: Vec<String> = Vec::with_capacity(raw.len());
    for (i, mut tok) in raw.iter().cloned().enumerate() {
        if i == 1
            && !keep_reel
            && reel_token_re().is_match(&tok)
            && raw
                .first()
                .map_or(false, |r| !r.is_empty() && r.chars().all(|c| c.is_ascii_alphabetic()))
        {
            continue;
        }
        if !strict {
            if let Some(cap) = num_token_re().captures(&tok) {
                let n = cap
                    .get(1)
                    .and_then(|m| m.as_str().parse::<u64>().ok())
                    .map(|v| v.to_string())
                    .unwrap_or_else(|| cap[1].to_string());
                let dec = cap.get(2).map(|m| m.as_str()).unwrap_or("");
                let suf = cap.get(3).map(|m| m.as_str()).unwrap_or("");
                tok = format!("{n}{dec}{suf}");
            }
        }
        if tok.len() == 1
            && tok.chars().all(|c| c.is_ascii_alphabetic())
            && tokens.last().map_or(false, |prev| {
                !prev.is_empty()
                    && prev
                        .chars()
                        .all(|c| c.is_ascii_digit() || c == '.')
            })
        {
            if let Some(last) = tokens.last_mut() {
                last.push_str(&tok);
                continue;
            }
        }
        tokens.push(tok);
    }
    tokens
}

pub struct ShotIndex {
    tables: HashMap<(bool, bool), HashMap<Vec<String>, Vec<String>>>,
}

impl ShotIndex {
    pub fn new(names: &[String]) -> Self {
        let mut tables = HashMap::new();
        for strict in [true, false] {
            for keep_reel in [true, false] {
                let mut table: HashMap<Vec<String>, Vec<String>> = HashMap::new();
                for name in names {
                    let key = name_tokens(name, keep_reel, strict);
                    if !key.is_empty() {
                        table.entry(key).or_default().push(name.clone());
                    }
                }
                tables.insert((strict, keep_reel), table);
            }
        }
        Self { tables }
    }

    pub fn match_folder(&self, folder_name: &str) -> Vec<String> {
        let mut hits: Vec<(usize, bool, String)> = Vec::new();
        for strict in [true, false] {
            for keep_reel in [true, false] {
                let tokens = name_tokens(folder_name, keep_reel, strict);
                if let Some(table) = self.tables.get(&(strict, keep_reel)) {
                    for k in 1..=tokens.len() {
                        if let Some(found) = table.get(&tokens[..k]) {
                            if !keep_reel && found.len() != 1 {
                                continue;
                            }
                            for shot in found {
                                hits.push((k, strict, shot.clone()));
                            }
                        }
                    }
                }
            }
        }
        if hits.is_empty() {
            return Vec::new();
        }
        let best_k = hits.iter().map(|h| h.0).max().unwrap_or(0);
        let best_strict = hits
            .iter()
            .filter(|h| h.0 == best_k)
            .map(|h| h.1)
            .max()
            .unwrap_or(false);
        let mut out: Vec<String> = hits
            .into_iter()
            .filter(|h| h.0 == best_k && h.1 == best_strict)
            .map(|h| h.2)
            .collect();
        out.sort();
        out.dedup();
        out
    }
}

pub fn find_first_matching_dir(copy_from: &Path, shot_name: &str) -> Option<PathBuf> {
    if !copy_from.is_dir() || shot_name.trim().is_empty() {
        return None;
    }
    let idx = ShotIndex::new(&[shot_name.to_string()]);
    for entry in WalkDir::new(copy_from).follow_links(false).into_iter().flatten() {
        if entry.file_type().is_dir() && entry.path() != copy_from {
            let dname = entry.file_name().to_string_lossy();
            if !is_system_file(&dname) && !idx.match_folder(&dname).is_empty() {
                return Some(entry.into_path());
            }
        }
    }
    None
}

pub fn allowed_extensions(scan_types: &[String]) -> HashSet<String> {
    let mut exts = HashSet::new();
    for t in scan_types {
        match t.trim().to_ascii_uppercase().as_str() {
            "EXR" => {
                exts.insert(".exr".into());
            }
            "DPX" => {
                exts.insert(".dpx".into());
            }
            "MOV" => {
                exts.insert(".mov".into());
                exts.insert(".mp4".into());
            }
            "TIF" | "TIF/TIFF" | "TIFF" => {
                exts.insert(".tif".into());
                exts.insert(".tiff".into());
            }
            "PNG" => {
                exts.insert(".png".into());
            }
            "JPG" | "JPEG" => {
                exts.insert(".jpg".into());
                exts.insert(".jpeg".into());
            }
            _ => {}
        }
    }
    if exts.is_empty() {
        exts.insert(".exr".into());
        exts.insert(".mov".into());
    }
    exts
}

fn is_system_file(name: &str) -> bool {
    let low = name.to_ascii_lowercase();
    name.starts_with("._")
        || low == ".ds_store"
        || low == "thumbs.db"
        || low == "desktop.ini"
        || low.ends_with(".part")
}

pub fn folder_files_matching(dir: &Path, exts: &HashSet<String>) -> Vec<PathBuf> {
    let mut files = Vec::new();
    if let Ok(entries) = fs::read_dir(dir) {
        for entry in entries.flatten() {
            let p = entry.path();
            if !p.is_file() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().to_string();
            if is_system_file(&name) {
                continue;
            }
            let ext = p
                .extension()
                .and_then(|e| e.to_str())
                .map(|s| format!(".{}", s.to_ascii_lowercase()))
                .unwrap_or_default();
            if exts.contains(&ext) {
                files.push(p);
            }
        }
    }
    files.sort();
    files
}

pub fn all_copy_files_recursive(dir: &Path) -> (Vec<PathBuf>, Vec<u64>, u64) {
    let mut pairs: Vec<(PathBuf, u64)> = Vec::new();
    let mut total_bytes = 0u64;
    for entry in WalkDir::new(dir).follow_links(false).into_iter().flatten() {
        let p = entry.path();
        if !p.is_file() {
            continue;
        }
        let name = entry.file_name().to_string_lossy();
        if is_system_file(&name) {
            continue;
        }
        let sz = entry.metadata().map(|m| m.len()).unwrap_or(0);
        total_bytes += sz;
        pairs.push((p.to_path_buf(), sz));
    }
    pairs.sort_by(|a, b| a.0.cmp(&b.0));
    let mut files = Vec::with_capacity(pairs.len());
    let mut sizes = Vec::with_capacity(pairs.len());
    for (p, sz) in pairs {
        files.push(p);
        sizes.push(sz);
    }
    (files, sizes, total_bytes)
}

pub fn destination_base(
    unit: &Unit,
    consistent_path: bool,
    copy_from: &Path,
    paste_to: &Path,
    dailies: &str,
) -> PathBuf {
    if consistent_path {
        if let Ok(rel) = unit.path.strip_prefix(copy_from) {
            return paste_to.join(rel);
        }
    }
    let unit_name = unit.path.file_name().unwrap_or_default();
    if !dailies.is_empty() {
        return paste_to.join(dailies).join(unit_name);
    }
    paste_to.join(unit_name)
}

pub fn dailies_folder_name(enabled: bool) -> String {
    if enabled {
        Local::now().format("%y%m%d").to_string()
    } else {
        String::new()
    }
}

fn same_size(src: &Path, dst: &Path) -> bool {
    match (fs::metadata(src), fs::metadata(dst)) {
        (Ok(ms), Ok(md)) => ms.len() == md.len(),
        _ => false,
    }
}

pub fn scan_shots(shots: &mut [Shot], settings: &ScanSettings) -> Result<(), String> {
    let copy_from = PathBuf::from(settings.copy_from.trim());
    if !copy_from.is_dir() {
        return Err(format!("COPY FROM folder does not exist: {}", copy_from.display()));
    }
    let paste_to = PathBuf::from(settings.paste_to.trim());
    let exts = allowed_extensions(&settings.scan_types);
    let dailies = dailies_folder_name(settings.dailies);

    // Index all directories under copy_from once using ShotIndex (full depth)
    let unique_names: Vec<String> = {
        let mut seen = HashSet::new();
        shots
            .iter()
            .filter_map(|s| {
                let n = s.name.trim().to_string();
                if n.is_empty() || !seen.insert(n.clone()) {
                    None
                } else {
                    Some(n)
                }
            })
            .collect()
    };
    let shot_index = ShotIndex::new(&unique_names);
    let mut matches_by_shot: HashMap<String, Vec<PathBuf>> = HashMap::new();
    let mut file_matches_by_shot: HashMap<String, Vec<PathBuf>> = HashMap::new();

    for entry in WalkDir::new(&copy_from)
        .follow_links(false)
        .into_iter()
        .filter_entry(|e| !is_system_file(&e.file_name().to_string_lossy()))
        .flatten()
    {
        if entry.file_type().is_dir() && entry.path() != copy_from.as_path() {
            let dname = entry.file_name().to_string_lossy();
            let matched = shot_index.match_folder(&dname);
            if !matched.is_empty() {
                let full = entry.into_path();
                for sname in matched {
                    matches_by_shot.entry(sname).or_default().push(full.clone());
                }
            }
        } else if entry.file_type().is_file() {
            let p = entry.path();
            let ext = p
                .extension()
                .and_then(|e| e.to_str())
                .map(|s| format!(".{}", s.to_ascii_lowercase()))
                .unwrap_or_default();
            if exts.contains(&ext) {
                let stem = p.file_stem().and_then(|s| s.to_str()).unwrap_or("");
                let matched = shot_index.match_folder(stem);
                if !matched.is_empty() {
                    let full = entry.into_path();
                    for sname in matched {
                        file_matches_by_shot.entry(sname).or_default().push(full.clone());
                    }
                }
            }
        }
    }

    // Parallel scan per shot
    shots.par_iter_mut().for_each(|shot| {
        let shot_key = shot.name.trim().to_string();
        let candidate_dirs = matches_by_shot
            .get(&shot_key)
            .cloned()
            .unwrap_or_default();
        let candidate_files = file_matches_by_shot
            .get(&shot_key)
            .cloned()
            .unwrap_or_default();

        // Expand into child folders containing sequences / versions / PL variants (cached)
        let mut leaf_files_cache: HashMap<PathBuf, Vec<PathBuf>> = HashMap::new();
        for c in &candidate_dirs {
            let direct = folder_files_matching(c, &exts);
            if !direct.is_empty() {
                leaf_files_cache.entry(c.clone()).or_insert(direct);
            }
            for entry in WalkDir::new(c).max_depth(3).into_iter().flatten() {
                if entry.file_type().is_dir() && entry.path() != c.as_path() {
                    let sub_path = entry.path().to_path_buf();
                    if !leaf_files_cache.contains_key(&sub_path) {
                        let sub_files = folder_files_matching(&sub_path, &exts);
                        if !sub_files.is_empty() {
                            leaf_files_cache.insert(sub_path, sub_files);
                        }
                    }
                }
            }
        }

        // Also register standalone matching video/media files (e.g. .mov / .mp4 sitting directly in COPY FROM or subfolders)
        for f in candidate_files {
            leaf_files_cache.entry(f.clone()).or_insert_with(|| vec![f]);
        }

        if leaf_files_cache.is_empty() {
            shot.scan = Some(ScanResult {
                mode: if settings.consistent_path { "LOCAL".into() } else { "PUBLISH".into() },
                source: copy_from.to_string_lossy().into(),
                hint: "No matching shot folder or sequence files found".into(),
                ..Default::default()
            });
            return;
        }

        // Group by PL variant or prep/comp dept, tracking duplicate paths at identical highest version
        let mut best_by_key: HashMap<String, (i32, Vec<(PathBuf, Vec<PathBuf>)>)> = HashMap::new();
        let mut leaf_items: Vec<(PathBuf, Vec<PathBuf>)> = leaf_files_cache.into_iter().collect();
        leaf_items.sort_by(|a, b| a.0.cmp(&b.0));

        for (dir, files) in leaf_items {
            let folder_name = dir.file_name().and_then(|n| n.to_str()).unwrap_or("");
            let ver = ver_re()
                .captures(folder_name)
                .and_then(|c| c.get(1))
                .and_then(|m| m.as_str().parse::<i32>().ok())
                .unwrap_or(0);

            let low_fn = folder_name.to_ascii_lowercase();
            let key = if pl_re().is_match(folder_name) {
                folder_name.split('_').next().unwrap_or("PL").to_ascii_uppercase()
            } else if !shot.dept.trim().is_empty() {
                shot.dept.trim().to_ascii_lowercase()
            } else if low_fn.contains("_prep") || low_fn.contains("-prep") {
                "prep".into()
            } else if low_fn.contains("_comp") || low_fn.contains("-comp") {
                "comp".into()
            } else {
                "MAIN".into()
            };

            match best_by_key.get_mut(&key) {
                None => {
                    best_by_key.insert(key, (ver, vec![(dir, files)]));
                }
                Some((prev_v, list)) => {
                    if ver > *prev_v {
                        *prev_v = ver;
                        *list = vec![(dir, files)];
                    } else if ver == *prev_v {
                        list.push((dir, files));
                    }
                }
            }
        }

        let mut units = Vec::new();
        let mut total_found = 0usize;
        let mut all_missing = Vec::new();
        let mut qc_notes = Vec::new();
        let mut ver_labels = Vec::new();
        let mut suggested_folders = Vec::new();
        let mut dup_warnings = Vec::new();

        for (key, (ver, mut candidates_at_ver)) in best_by_key {
            if candidates_at_ver.len() > 1 && ver > 0 {
                let paths_str: Vec<String> = candidates_at_ver
                    .iter()
                    .map(|(d, _)| d.to_string_lossy().into_owned())
                    .collect();
                dup_warnings.push(format!("Duplicate v{ver:02} in {} paths", candidates_at_ver.len()));
                suggested_folders.extend(paths_str);
            }
            // Pick candidate with most files first
            candidates_at_ver.sort_by(|a, b| b.1.len().cmp(&a.1.len()));
            let (dir, matched_files) = candidates_at_ver.remove(0);

            let folder_name = dir.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
            let label = if key == "prep" || key == "comp" {
                if ver > 0 {
                    format!("v{ver:02}-{key}")
                } else {
                    format!("{folder_name}-{key}")
                }
            } else if key != "MAIN" {
                key
            } else if ver > 0 {
                format!("v{ver:02}")
            } else {
                folder_name.clone()
            };
            ver_labels.push(label.clone());

            let found = matched_files.len();
            total_found += found;

            let mut gaps = Vec::new();
            if settings.deep_qc {
                let qc = inspect_sequence_qc(&matched_files, shot.frames);
                gaps = qc.missing_frames.clone();
                if !qc.healthy {
                    qc_notes.push(format!("{label}: {}", qc.summary));
                }
            } else {
                let mut fnums: Vec<i64> = matched_files
                    .iter()
                    .filter_map(|p| {
                        p.file_name()
                            .and_then(|n| n.to_str())
                            .and_then(|s| frame_re().captures(s))
                            .and_then(|c| c.get(1))
                            .and_then(|m| m.as_str().parse::<i64>().ok())
                    })
                    .collect();
                fnums.sort_unstable();
                if let (Some(&lo), Some(&hi)) = (fnums.first(), fnums.last()) {
                    if hi - lo <= 100_000 {
                        let set: HashSet<i64> = fnums.into_iter().collect();
                        for n in lo..=hi {
                            if !set.contains(&n) {
                                gaps.push(n);
                            }
                        }
                    }
                }
            }
            all_missing.extend(gaps.iter().copied());

            let (copy_files, copy_file_sizes, total_bytes) = if dir.is_file() {
                let sz = fs::metadata(&dir).map(|m| m.len()).unwrap_or(0);
                (vec![dir.clone()], vec![sz], sz)
            } else {
                all_copy_files_recursive(&dir)
            };
            units.push(Unit {
                path: dir,
                label,
                found,
                gaps,
                copy_files,
                copy_file_sizes,
                total_bytes,
            });
        }

        units.sort_by(|a, b| a.label.cmp(&b.label));
        ver_labels.sort();

        // Batch-read destination directory sizes once instead of per-frame metadata calls over SMB
        let mut all_copied = !units.is_empty() && paste_to.is_dir();
        let mut first_dest = String::new();
        if all_copied {
            for u in &units {
                let base = destination_base(u, settings.consistent_path, &copy_from, &paste_to, &dailies);
                if first_dest.is_empty() {
                    first_dest = base.to_string_lossy().into_owned();
                }
                if u.path.is_file() {
                    if !base.is_file() || !same_size(&u.path, &base) {
                        all_copied = false;
                        break;
                    }
                    continue;
                }
                if u.copy_files.is_empty() || !base.is_dir() {
                    all_copied = false;
                    break;
                }
                let mut dest_sizes: HashMap<PathBuf, u64> = HashMap::new();
                for e in WalkDir::new(&base).follow_links(false).into_iter().flatten() {
                    if e.file_type().is_file() {
                        if let Ok(rel) = e.path().strip_prefix(&base) {
                            if let Ok(m) = e.metadata() {
                                dest_sizes.insert(rel.to_path_buf(), m.len());
                            }
                        }
                    }
                }
                let matched_all = u.copy_files.iter().enumerate().all(|(idx, src)| {
                    let rel = src.strip_prefix(&u.path).unwrap_or(src);
                    let src_sz = u.copy_file_sizes.get(idx).copied().unwrap_or(0);
                    dest_sizes.get(rel).copied() == Some(src_sz)
                });
                if !matched_all {
                    all_copied = false;
                    break;
                }
            }
        }

        let version_text = if !dup_warnings.is_empty() {
            format!("{} (dup)", ver_labels.join(", "))
        } else if all_copied {
            ver_labels
                .iter()
                .map(|v| format!("{v}-copied"))
                .collect::<Vec<_>>()
                .join(", ")
        } else {
            ver_labels.join(", ")
        };

        shot.scan = Some(ScanResult {
            mode: if settings.consistent_path { "LOCAL".into() } else { "PUBLISH".into() },
            units,
            found: total_found,
            version_text,
            missing: all_missing,
            copied: all_copied,
            dest: first_dest,
            source: copy_from.to_string_lossy().into(),
            hint: String::new(),
            suggested_folders,
            qc_summary: qc_notes.join(" | "),
            duplicate_warning: dup_warnings.join(" | "),
        });
    });

    Ok(())
}

pub fn build_jobs(shots: &[Shot], settings: &ScanSettings) -> Vec<CopyJob> {
    let copy_from = PathBuf::from(settings.copy_from.trim());
    let paste_to = PathBuf::from(settings.paste_to.trim());
    let mirror_to = PathBuf::from(settings.mirror_to.trim());
    let dailies = dailies_folder_name(settings.dailies);

    let mut jobs = Vec::new();
    for shot in shots {
        if !shot.selected {
            continue;
        }
        let Some(scan) = &shot.scan else { continue };
        for unit in &scan.units {
            let base = destination_base(unit, settings.consistent_path, &copy_from, &paste_to, &dailies);
            let mirror_base = if settings.mirror_enabled && !settings.mirror_to.trim().is_empty() {
                Some(destination_base(unit, settings.consistent_path, &copy_from, &mirror_to, &dailies))
            } else {
                None
            };
            for (idx, src) in unit.copy_files.iter().enumerate() {
                let (dst, mirror_dst) = if unit.path.is_file() {
                    (base.clone(), mirror_base.clone())
                } else {
                    let rel = src.strip_prefix(&unit.path).unwrap_or(src);
                    (base.join(rel), mirror_base.as_ref().map(|mb| mb.join(rel)))
                };
                let size_bytes = unit
                    .copy_file_sizes
                    .get(idx)
                    .copied()
                    .unwrap_or_else(|| fs::metadata(src).map(|m| m.len()).unwrap_or(0));
                jobs.push(CopyJob {
                    shot_name: shot.name.clone(),
                    unit_label: unit.label.clone(),
                    src: src.clone(),
                    dst,
                    mirror_dst,
                    size_bytes,
                    force_overwrite: shot.force_copy,
                });
            }
        }
    }
    jobs
}

pub fn get_free_space_bytes(path: &Path) -> Option<u64> {
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        #[link(name = "kernel32")]
        extern "system" {
            fn GetDiskFreeSpaceExW(
                lpDirectoryName: *const u16,
                lpFreeBytesAvailableToCaller: *mut u64,
                lpTotalNumberOfBytes: *mut u64,
                lpTotalNumberOfFreeBytes: *mut u64,
            ) -> i32;
        }
        let mut cur = path.to_path_buf();
        while !cur.exists() {
            if !cur.pop() {
                return None;
            }
        }
        let wide: Vec<u16> = cur.as_os_str().encode_wide().chain(std::iter::once(0)).collect();
        let mut avail: u64 = 0;
        let mut total: u64 = 0;
        let mut free: u64 = 0;
        let ok = unsafe { GetDiskFreeSpaceExW(wide.as_ptr(), &mut avail, &mut total, &mut free) };
        if ok != 0 {
            return Some(avail);
        }
    }
    #[cfg(unix)]
    {
        let mut cur = path.to_path_buf();
        while !cur.exists() {
            if !cur.pop() {
                return None;
            }
        }
        if let Ok(out) = std::process::Command::new("df")
            .arg("-kP")
            .arg(&cur)
            .output()
        {
            if out.status.success() {
                let text = String::from_utf8_lossy(&out.stdout);
                if let Some(line) = text.lines().nth(1) {
                    let cols: Vec<&str> = line.split_whitespace().collect();
                    if cols.len() >= 4 {
                        if let Ok(kb) = cols[3].parse::<u64>() {
                            return Some(kb.saturating_mul(1024));
                        }
                    }
                }
            }
        }
    }
    None
}

pub fn preflight_dry_run(shots: &[Shot], settings: &ScanSettings) -> DryRunSummary {
    let jobs = build_jobs(shots, settings);
    let mut to_copy_files = 0usize;
    let mut skip_files = 0usize;
    let mut total_bytes = 0u64;
    let mut jobs_preview = Vec::new();

    for j in &jobs {
        let skip = !settings.overwrite && same_size(&j.src, &j.dst);
        if skip {
            skip_files += 1;
        } else {
            to_copy_files += 1;
            total_bytes += j.size_bytes;
            if jobs_preview.len() < 40 {
                jobs_preview.push(format!(
                    "[{}] {} -> {}",
                    j.shot_name,
                    j.src.file_name().unwrap_or_default().to_string_lossy(),
                    j.dst.display()
                ));
            }
        }
    }

    let free_dest_bytes = get_free_space_bytes(Path::new(settings.paste_to.trim()));
    let enough_space = free_dest_bytes.map_or(true, |free| free > total_bytes);
    let total_shots = shots.iter().filter(|s| s.selected && s.scan.as_ref().map_or(false, |sc| sc.found > 0)).count();

    DryRunSummary {
        total_shots,
        total_files: jobs.len(),
        to_copy_files,
        skip_files,
        total_bytes,
        free_dest_bytes,
        enough_space,
        jobs_preview,
    }
}

pub fn run_radar(settings: &ScanSettings) -> Result<Vec<RadarItem>, String> {
    let copy_from = PathBuf::from(settings.copy_from.trim());
    let paste_to = PathBuf::from(settings.paste_to.trim());
    if !copy_from.is_dir() {
        return Err("COPY FROM folder does not exist".into());
    }
    let exts = allowed_extensions(&settings.scan_types);
    let mut items = Vec::new();

    for entry in WalkDir::new(&copy_from)
        .follow_links(false)
        .into_iter()
        .filter_entry(|e| !is_system_file(&e.file_name().to_string_lossy()))
        .flatten()
    {
        if !entry.file_type().is_dir() {
            continue;
        }
        let dir = entry.path();
        let files = folder_files_matching(dir, &exts);
        if files.is_empty() {
            continue;
        }
        let folder_name = dir.file_name().and_then(|n| n.to_str()).unwrap_or("").to_string();
        let dest_dir = if settings.consistent_path {
            dir.strip_prefix(&copy_from)
                .map(|r| paste_to.join(r))
                .unwrap_or_else(|_| paste_to.join(&folder_name))
        } else {
            paste_to.join(&folder_name)
        };
        let dest_files = if dest_dir.is_dir() {
            folder_files_matching(&dest_dir, &exts).len()
        } else {
            0
        };
        if dest_files < files.len() {
            items.push(RadarItem {
                shot_name: folder_name.clone(),
                folder: dir.to_string_lossy().into(),
                found_files: files.len(),
                dest_files,
                reason: if dest_files == 0 {
                    "New / Not in Paste To".into()
                } else {
                    format!("Incomplete ({dest_files}/{})", files.len())
                },
            });
        }
    }

    Ok(items)
}

pub fn run_dest_check(paste_to: &str, scan_types: &[String]) -> Result<Vec<String>, String> {
    let root = PathBuf::from(paste_to.trim());
    if !root.is_dir() {
        return Err("PASTE TO folder does not exist".into());
    }
    let exts = allowed_extensions(scan_types);
    let mut issues = Vec::new();

    for entry in WalkDir::new(&root).max_depth(4).into_iter().flatten() {
        if !entry.file_type().is_dir() {
            continue;
        }
        let files = folder_files_matching(entry.path(), &exts);
        if files.is_empty() {
            continue;
        }
        for f in &files {
            let (ok, reason) = inspect_file_header(f);
            if !ok {
                issues.push(format!("{}: {}", f.display(), reason));
            }
        }
    }
    Ok(issues)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_shot_index_and_deep_folder_scan() {
        let tmp = std::env::temp_dir().join("dkt_scanner_deep_test");
        let _ = fs::remove_dir_all(&tmp);
        let v3 = tmp
            .join("FILM")
            .join("R4_SC14")
            .join("HHCC_SC14_090")
            .join("HHCC_SC14_090_Tom_comp_v03");
        fs::create_dir_all(&v3).unwrap();
        for i in 1..=3 {
            fs::write(v3.join(format!("HHCC_SC14_090_Tom_comp_v03.{i:04}.exr")), b"\x76\x2f\x31\x01rest").unwrap();
        }

        // Prefix trap + reel tag + hyphen/underscore matching
        let idx = ShotIndex::new(&[
            "HHCC_SC14_090_Tom-comp".into(),
            "HHCC_SC04_020".into(),
            "HHCC_SC04_0200".into(),
        ]);
        assert_eq!(
            idx.match_folder("HHCC_SC14_090_Tom_comp_v03"),
            vec!["HHCC_SC14_090_Tom-comp".to_string()]
        );
        assert_eq!(
            idx.match_folder("HHCC_R1_SC04_020_Tom_comp_v02"),
            vec!["HHCC_SC04_020".to_string()]
        );
        assert!(idx.match_folder("HHCC_SC04_0200").contains(&"HHCC_SC04_0200".to_string()));
        assert!(!idx.match_folder("HHCC_SC04_0200").contains(&"HHCC_SC04_020".to_string()));

        // Deep scan from root (`FROM VFX` equivalent) must find depth-4 folder
        let mut shots = vec![Shot {
            id: "1".into(),
            name: "HHCC_SC14_090_Tom-comp".into(),
            frames: Some(3),
            selected: true,
            ..Default::default()
        }];
        let settings = ScanSettings {
            copy_from: tmp.to_string_lossy().into(),
            paste_to: tmp.join("DST").to_string_lossy().into(),
            deep_qc: false,
            scan_types: vec!["EXR".into()],
            ..Default::default()
        };
        scan_shots(&mut shots, &settings).unwrap();
        let sc = shots[0].scan.as_ref().expect("scan result");
        assert_eq!(sc.found, 3);
        assert!(sc.version_text.contains("v03"), "{}", sc.version_text);
        assert!(find_first_matching_dir(&tmp, "HHCC_SC14_090_Tom-comp").is_some());

        let _ = fs::remove_dir_all(&tmp);
    }
}
