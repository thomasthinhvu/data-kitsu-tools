use crate::core::models::{CopyJob, HashKind, TransferProgress};
use blake2::{Blake2b512, Digest as Blake2Digest};
use crc32fast::Hasher as Crc32Hasher;
use sha2::Sha256;
use std::cell::RefCell;

/// Detect drive topology from source/destination paths for smart auto-thread sizing.
pub fn recommended_auto_threads(src: &Path, dst: &Path) -> usize {
    let s = src.to_string_lossy().to_ascii_lowercase();
    let d = dst.to_string_lossy().to_ascii_lowercase();
    let is_net = s.starts_with(r"\\") || d.starts_with(r"\\");
    if is_net {
        return 6;
    }
    let s_root = s.get(0..2).unwrap_or("");
    let d_root = d.get(0..2).unwrap_or("");
    if !s_root.is_empty() && s_root == d_root && s_root.ends_with(':') {
        return 3; // Same physical drive: avoid seek thrashing
    }
    std::thread::available_parallelism()
        .map(|n| n.get().clamp(6, 12))
        .unwrap_or(8)
}

/// Append a crash-safe JSON line entry to `run_logs/transfer_journal.jsonl`.
pub fn append_journal_line(entry: &serde_json::Value) {
    let dir = dirs::data_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Data Kitsu Tools")
        .join("run_logs");
    let _ = fs::create_dir_all(&dir);
    let path = dir.join("transfer_journal.jsonl");
    if let Ok(mut f) = fs::OpenOptions::new().create(true).append(true).open(path) {
        use std::io::Write;
        if let Ok(line) = serde_json::to_string(entry) {
            let _ = writeln!(f, "{line}");
        }
    }
}

/// Return recent run summary entries from `transfer_journal.jsonl`.
pub fn read_recent_journal(limit: usize) -> Vec<serde_json::Value> {
    let path = dirs::data_dir()
        .unwrap_or_else(|| PathBuf::from("."))
        .join("Data Kitsu Tools")
        .join("run_logs")
        .join("transfer_journal.jsonl");
    let Ok(raw) = fs::read_to_string(path) else {
        return Vec::new();
    };
    let mut items: Vec<serde_json::Value> = raw
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .collect();
    if items.len() > limit {
        items.drain(0..items.len() - limit);
    }
    items.reverse();
    items
}
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};
use xxhash_rust::xxh64::Xxh64;

const BUF_SIZE: usize = 4 * 1024 * 1024; // 4 MB buffer for high-throughput NAS/SSD I/O
const TRANSIENT_WIN_CODES: [i32; 4] = [32, 33, 121, 170];
const DISCONNECT_WIN_CODES: [i32; 3] = [53, 55, 64];

thread_local! {
    static IO_BUF: RefCell<Vec<u8>> = RefCell::new(vec![0u8; BUF_SIZE]);
}

#[derive(Clone)]
pub struct TransferControl {
    pub paused: Arc<AtomicBool>,
    pub stop: Arc<AtomicBool>,
}

impl Default for TransferControl {
    fn default() -> Self {
        Self {
            paused: Arc::new(AtomicBool::new(false)),
            stop: Arc::new(AtomicBool::new(false)),
        }
    }
}

/// Global token-bucket rate limiter shared across all Rayon worker threads.
struct GlobalRateLimiter {
    bytes_per_sec: f64,
    next_slot: Mutex<Instant>,
}

impl GlobalRateLimiter {
    fn new(mb_per_sec: f64) -> Option<Self> {
        if mb_per_sec > 0.0 {
            Some(Self {
                bytes_per_sec: mb_per_sec * 1024.0 * 1024.0,
                next_slot: Mutex::new(Instant::now()),
            })
        } else {
            None
        }
    }

    fn throttle(&self, bytes: usize, stop: &AtomicBool) {
        if bytes == 0 || stop.load(Ordering::Relaxed) {
            return;
        }
        let dur = Duration::from_secs_f64(bytes as f64 / self.bytes_per_sec);
        let sleep_until = {
            let mut guard = match self.next_slot.lock() {
                Ok(g) => g,
                Err(_) => return,
            };
            let now = Instant::now();
            if *guard < now {
                *guard = now;
            }
            *guard += dur;
            *guard
        };
        let now = Instant::now();
        if sleep_until > now {
            let wait = sleep_until - now;
            if wait > Duration::from_millis(2) {
                std::thread::sleep(wait.min(Duration::from_millis(250)));
            }
        }
    }
}

pub fn to_long_path(path: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        let s = path.to_string_lossy();
        if s.starts_with(r"\\?\") {
            return path.to_path_buf();
        }
        if let Some(rest) = s.strip_prefix(r"\\") {
            return PathBuf::from(format!(r"\\?\UNC\{rest}"));
        }
        if s.len() >= 2 && s.as_bytes()[1] == b':' {
            return PathBuf::from(format!(r"\\?\{s}"));
        }
        path.to_path_buf()
    }
    #[cfg(not(windows))]
    {
        path.to_path_buf()
    }
}

enum MultiHasher {
    None,
    Crc32(Crc32Hasher),
    Xxh64(Xxh64),
    Blake2b(Blake2b512),
    Sha256(Sha256),
}

impl MultiHasher {
    fn new(kind: &HashKind) -> Self {
        match kind {
            HashKind::None => Self::None,
            HashKind::Crc32 => Self::Crc32(Crc32Hasher::new()),
            HashKind::XxHash64 => Self::Xxh64(Xxh64::new(0)),
            HashKind::Blake2b => Self::Blake2b(Blake2b512::new()),
            HashKind::Sha256 => Self::Sha256(Sha256::new()),
        }
    }

    fn update(&mut self, data: &[u8]) {
        match self {
            Self::None => {}
            Self::Crc32(h) => h.update(data),
            Self::Xxh64(h) => h.update(data),
            Self::Blake2b(h) => h.update(data),
            Self::Sha256(h) => h.update(data),
        }
    }

    fn finish(self) -> String {
        match self {
            Self::None => String::new(),
            Self::Crc32(h) => format!("{:08x}", h.finalize()),
            Self::Xxh64(h) => format!("{:016x}", h.digest()),
            Self::Blake2b(h) => format!("{:x}", h.finalize()),
            Self::Sha256(h) => format!("{:x}", h.finalize()),
        }
    }
}

pub fn hash_file(path: &Path, kind: &HashKind) -> Result<String, String> {
    if *kind == HashKind::None {
        return Ok(String::new());
    }
    let lp = to_long_path(path);
    let mut f = File::open(&lp).map_err(|e| format!("open hash failed: {e}"))?;
    let mut hasher = MultiHasher::new(kind);
    IO_BUF.with(|cell| {
        let mut buf = cell.borrow_mut();
        loop {
            let n = f.read(&mut buf).map_err(|e| format!("read hash failed: {e}"))?;
            if n == 0 {
                break;
            }
            hasher.update(&buf[..n]);
        }
        Ok(hasher.finish())
    })
}

fn copy_one_atomic(
    src: &Path,
    dst: &Path,
    mirror_dst: Option<&Path>,
    hash_kind: &HashKind,
    verify: bool,
    limiter: Option<&GlobalRateLimiter>,
    strict_fsync: bool,
    ctrl: &TransferControl,
    done_bytes: &AtomicU64,
    shot_done_bytes: Option<&AtomicU64>,
) -> Result<(), String> {
    let lp_src = to_long_path(src);
    let lp_dst = to_long_path(dst);

    let part_name = format!(
        "{}.part",
        dst.file_name().and_then(|s| s.to_str()).unwrap_or("tmp")
    );
    let part_dst = lp_dst.with_file_name(part_name);

    let lp_mirror = mirror_dst.map(to_long_path);
    let part_mirror = lp_mirror.as_ref().map(|mp| {
        let m_part = format!(
            "{}.part",
            mp.file_name().and_then(|s| s.to_str()).unwrap_or("tmp")
        );
        mp.with_file_name(m_part)
    });

    let mut reader = File::open(&lp_src).map_err(|e| format!("open src failed: {e}"))?;
    let mut writer = File::create(&part_dst).map_err(|e| format!("create part failed: {e}"))?;
    let mut mirror_writer = match &part_mirror {
        Some(pm) => Some(File::create(pm).map_err(|e| format!("create mirror part failed: {e}"))?),
        None => None,
    };
    let mut src_hasher = MultiHasher::new(hash_kind);

    let read_res: Result<(), String> = IO_BUF.with(|cell| {
        let mut buf = cell.borrow_mut();
        loop {
            while ctrl.paused.load(Ordering::Relaxed) {
                if ctrl.stop.load(Ordering::Relaxed) {
                    return Err("Stopped by user".into());
                }
                std::thread::sleep(Duration::from_millis(120));
            }
            if ctrl.stop.load(Ordering::Relaxed) {
                return Err("Stopped by user".into());
            }

            let n = reader
                .read(&mut buf)
                .map_err(|e| format!("read src failed: {e}"))?;
            if n == 0 {
                break;
            }
            let chunk = &buf[..n];
            writer
                .write_all(chunk)
                .map_err(|e| format!("write part failed: {e}"))?;
            if let Some(mw) = mirror_writer.as_mut() {
                mw.write_all(chunk)
                    .map_err(|e| format!("write mirror part failed: {e}"))?;
            }
            if verify && *hash_kind != HashKind::None {
                src_hasher.update(chunk);
            }
            done_bytes.fetch_add(n as u64, Ordering::Relaxed);
            if let Some(sb) = shot_done_bytes {
                sb.fetch_add(n as u64, Ordering::Relaxed);
            }
            if let Some(lim) = limiter {
                lim.throttle(n, &ctrl.stop);
            }
        }
        Ok(())
    });

    if let Err(e) = read_res {
        drop(writer);
        drop(mirror_writer);
        let _ = fs::remove_file(&part_dst);
        if let Some(pm) = &part_mirror {
            let _ = fs::remove_file(pm);
        }
        return Err(e);
    }

    writer.flush().map_err(|e| format!("flush failed: {e}"))?;
    if strict_fsync {
        writer.sync_all().map_err(|e| format!("fsync failed: {e}"))?;
    }
    drop(writer);

    if let Some(mut mw) = mirror_writer {
        mw.flush().map_err(|e| format!("mirror flush failed: {e}"))?;
        if strict_fsync {
            mw.sync_all().map_err(|e| format!("mirror fsync failed: {e}"))?;
        }
    }

    if verify && *hash_kind != HashKind::None {
        let expected = src_hasher.finish();
        let actual = hash_file(&part_dst, hash_kind)?;
        if expected != actual {
            let _ = fs::remove_file(&part_dst);
            if let Some(pm) = &part_mirror {
                let _ = fs::remove_file(pm);
            }
            return Err(format!(
                "Hash mismatch ({}) expected {expected} got {actual}",
                hash_kind.as_str()
            ));
        }
        if let Some(pm) = &part_mirror {
            let m_actual = hash_file(pm, hash_kind)?;
            if expected != m_actual {
                let _ = fs::remove_file(pm);
                return Err(format!(
                    "Mirror hash mismatch ({}) expected {expected} got {m_actual}",
                    hash_kind.as_str()
                ));
            }
        }
    }

    if lp_dst.exists() {
        let _ = fs::remove_file(&lp_dst);
    }
    fs::rename(&part_dst, &lp_dst).map_err(|e| format!("rename part failed: {e}"))?;

    if let (Some(pm), Some(lm)) = (&part_mirror, &lp_mirror) {
        if lm.exists() {
            let _ = fs::remove_file(lm);
        }
        fs::rename(pm, lm).map_err(|e| format!("rename mirror part failed: {e}"))?;
    }
    Ok(())
}

fn copy_with_retry(
    src: &Path,
    dst: &Path,
    mirror_dst: Option<&Path>,
    hash_kind: &HashKind,
    verify: bool,
    limiter: Option<&GlobalRateLimiter>,
    strict_fsync: bool,
    ctrl: &TransferControl,
    done_bytes: &AtomicU64,
    shot_done_bytes: Option<&AtomicU64>,
) -> Result<(), String> {
    let delays = [500u64, 1500, 3000];
    let mut last_err = String::new();
    for attempt in 0..=delays.len() {
        match copy_one_atomic(
            src,
            dst,
            mirror_dst,
            hash_kind,
            verify,
            limiter,
            strict_fsync,
            ctrl,
            done_bytes,
            shot_done_bytes,
        ) {
            Ok(()) => return Ok(()),
            Err(e) => {
                if e.contains("Stopped by user") || e.contains("Hash mismatch") {
                    return Err(e);
                }
                last_err = e;
                let is_disconnect = DISCONNECT_WIN_CODES
                    .iter()
                    .any(|c| last_err.contains(&format!("os error {c}")));
                if is_disconnect {
                    return Err(format!("Network/share disconnected: {last_err}"));
                }
                let is_transient = TRANSIENT_WIN_CODES
                    .iter()
                    .any(|c| last_err.contains(&format!("os error {c}")));
                if attempt < delays.len() && (is_transient || last_err.contains("failed")) {
                    std::thread::sleep(Duration::from_millis(delays[attempt]));
                } else {
                    break;
                }
            }
        }
    }
    Err(last_err)
}

pub fn execute_copy_jobs<F, L, S>(
    jobs: &[CopyJob],
    overwrite: bool,
    verify: bool,
    hash_kind: &HashKind,
    threads: usize,
    bandwidth_mb_s: f64,
    strict_fsync: bool,
    ctrl: TransferControl,
    mut on_progress: F,
    mut on_log: L,
    mut on_shot_done: S,
) -> TransferProgress
where
    F: FnMut(TransferProgress) + Send,
    L: FnMut(String) + Send,
    S: FnMut(String, bool) + Send,
{
    let total_files = jobs.len();
    let total_bytes: u64 = jobs.iter().map(|j| j.size_bytes).sum();
    let done_files = Arc::new(AtomicUsize::new(0));
    let skipped_files = Arc::new(AtomicUsize::new(0));
    let failed_files = Arc::new(AtomicUsize::new(0));
    let done_bytes = Arc::new(AtomicU64::new(0));
    let failed_jobs = Arc::new(Mutex::new(Vec::<CopyJob>::new()));
    let start = Instant::now();

    // Pre-create all unique destination directories once before parallel copy
    let mut dirs_to_create: HashSet<PathBuf> = HashSet::new();
    for j in jobs {
        if let Some(p) = j.dst.parent() {
            dirs_to_create.insert(to_long_path(p));
        }
        if let Some(m) = &j.mirror_dst {
            if let Some(p) = m.parent() {
                dirs_to_create.insert(to_long_path(p));
            }
        }
    }
    for dir in dirs_to_create {
        let _ = fs::create_dir_all(dir);
    }

    // Per-shot progress & completion trackers (preserving shot order via AtomicUsize cursor)
    let mut shot_totals: HashMap<String, u64> = HashMap::new();
    let mut shot_done_map: HashMap<String, Arc<AtomicU64>> = HashMap::new();
    let mut shot_remaining_map: HashMap<String, Arc<AtomicUsize>> = HashMap::new();
    let mut shot_failed_map: HashMap<String, Arc<AtomicUsize>> = HashMap::new();
    for j in jobs {
        *shot_totals.entry(j.shot_name.clone()).or_insert(0) += j.size_bytes;
        shot_done_map
            .entry(j.shot_name.clone())
            .or_insert_with(|| Arc::new(AtomicU64::new(0)));
        let rem = shot_remaining_map
            .entry(j.shot_name.clone())
            .or_insert_with(|| Arc::new(AtomicUsize::new(0)));
        rem.fetch_add(1, Ordering::Relaxed);
        shot_failed_map
            .entry(j.shot_name.clone())
            .or_insert_with(|| Arc::new(AtomicUsize::new(0)));
    }
    let shot_done_arc = Arc::new(shot_done_map);
    let shot_rem_arc = Arc::new(shot_remaining_map);
    let shot_fail_arc = Arc::new(shot_failed_map);

    let limiter = Arc::new(GlobalRateLimiter::new(bandwidth_mb_s));
    let (log_tx, log_rx) = std::sync::mpsc::channel::<String>();
    let (file_tx, file_rx) = std::sync::mpsc::channel::<String>();
    let (shot_done_tx, shot_done_rx) = std::sync::mpsc::channel::<(String, bool)>();

    let n_threads = threads.clamp(1, 32);
    let pool = rayon::ThreadPoolBuilder::new()
        .num_threads(n_threads)
        .build()
        .ok();

    let jobs_owned = jobs.to_vec();
    let next_idx = Arc::new(AtomicUsize::new(0));
    let df = done_files.clone();
    let sf = skipped_files.clone();
    let ff = failed_files.clone();
    let db = done_bytes.clone();
    let fj = failed_jobs.clone();
    let hk = hash_kind.clone();
    let ctrl_bg = ctrl.clone();
    let lim_bg = limiter.clone();
    let sdm_bg = shot_done_arc.clone();
    let srm_bg = shot_rem_arc.clone();
    let sfm_bg = shot_fail_arc.clone();

    let handle = std::thread::spawn(move || {
        let run = || {
            rayon::scope(|scope| {
                for _ in 0..n_threads {
                    let jobs_ref = &jobs_owned;
                    let idx_cur = next_idx.clone();
                    let ctrl_w = ctrl_bg.clone();
                    let df_w = df.clone();
                    let sf_w = sf.clone();
                    let ff_w = ff.clone();
                    let db_w = db.clone();
                    let fj_w = fj.clone();
                    let hk_w = hk.clone();
                    let lim_w = lim_bg.clone();
                    let sdm_w = sdm_bg.clone();
                    let srm_w = srm_bg.clone();
                    let sfm_w = sfm_bg.clone();
                    let log_w = log_tx.clone();
                    let file_w = file_tx.clone();
                    let sd_w = shot_done_tx.clone();

                    scope.spawn(move |_| {
                        loop {
                            if ctrl_w.stop.load(Ordering::Relaxed) {
                                break;
                            }
                            let idx = idx_cur.fetch_add(1, Ordering::Relaxed);
                            if idx >= jobs_ref.len() {
                                break;
                            }
                            let job = &jobs_ref[idx];
                            let fname = job
                                .src
                                .file_name()
                                .and_then(|s| s.to_str())
                                .unwrap_or("")
                                .to_string();
                            let _ = file_w.send(fname.clone());
                            let shot_counter = sdm_w.get(&job.shot_name).map(|a| a.as_ref());

                            let skip = !(overwrite || job.force_overwrite)
                                && fs::metadata(&job.dst).map(|m| m.len()).ok() == Some(job.size_bytes)
                                && job.mirror_dst.as_ref().map_or(true, |m| {
                                    fs::metadata(m).map(|md| md.len()).ok() == Some(job.size_bytes)
                                })
                                && fs::metadata(&job.src).is_ok();

                            let mut job_ok = true;
                            if skip {
                                sf_w.fetch_add(1, Ordering::Relaxed);
                                df_w.fetch_add(1, Ordering::Relaxed);
                                db_w.fetch_add(job.size_bytes, Ordering::Relaxed);
                                if let Some(sc) = shot_counter {
                                    sc.fetch_add(job.size_bytes, Ordering::Relaxed);
                                }
                            } else {
                                match copy_with_retry(
                                    &job.src,
                                    &job.dst,
                                    job.mirror_dst.as_deref(),
                                    &hk_w,
                                    verify,
                                    lim_w.as_ref().as_ref(),
                                    strict_fsync,
                                    &ctrl_w,
                                    &db_w,
                                    shot_counter,
                                ) {
                                    Ok(()) => {
                                        df_w.fetch_add(1, Ordering::Relaxed);
                                    }
                                    Err(e) => {
                                        job_ok = false;
                                        ff_w.fetch_add(1, Ordering::Relaxed);
                                        df_w.fetch_add(1, Ordering::Relaxed);
                                        if let Some(fc) = sfm_w.get(&job.shot_name) {
                                            fc.fetch_add(1, Ordering::Relaxed);
                                        }
                                        if let Ok(mut g) = fj_w.lock() {
                                            g.push(job.clone());
                                        }
                                        let _ = log_w.send(format!("[ERR] {fname}: {e}"));
                                    }
                                }
                            }

                            if let Some(rem) = srm_w.get(&job.shot_name) {
                                if rem.fetch_sub(1, Ordering::AcqRel) == 1 && !ctrl_w.stop.load(Ordering::Relaxed) {
                                    let shot_fails = sfm_w
                                        .get(&job.shot_name)
                                        .map(|f| f.load(Ordering::Relaxed))
                                        .unwrap_or(0);
                                    let _ = sd_w.send((job.shot_name.clone(), job_ok && shot_fails == 0));
                                }
                            }
                        }
                    });
                }
            });
        };

        if let Some(p) = pool {
            p.install(run);
        } else {
            run();
        }
    });

    let compute_shot_pcts = |sdm: &HashMap<String, Arc<AtomicU64>>| -> HashMap<String, f64> {
        let mut out = HashMap::with_capacity(shot_totals.len());
        for (name, &tot) in &shot_totals {
            let done = sdm.get(name).map(|a| a.load(Ordering::Relaxed)).unwrap_or(0);
            let pct = if tot > 0 {
                ((done as f64 / tot as f64) * 100.0).min(100.0)
            } else {
                100.0
            };
            out.insert(name.clone(), pct);
        }
        out
    };

    let mut current_file = String::new();
    while !handle.is_finished() {
        while let Ok(msg) = log_rx.try_recv() {
            on_log(msg);
        }
        while let Ok((sname, ok)) = shot_done_rx.try_recv() {
            on_shot_done(sname, ok);
        }
        while let Ok(f) = file_rx.try_recv() {
            current_file = f;
        }
        let elapsed = start.elapsed().as_secs_f64().max(0.001);
        let bytes = done_bytes.load(Ordering::Relaxed);
        let bps = bytes as f64 / elapsed;
        let rate_mb_s = bps / (1024.0 * 1024.0);
        let eta_secs = if bps > 1024.0 && total_bytes > bytes {
            (total_bytes - bytes) as f64 / bps
        } else {
            0.0
        };
        let active_pct = if total_bytes > 0 {
            ((bytes as f64 / total_bytes as f64) * 100.0).min(100.0)
        } else if total_files > 0 {
            ((done_files.load(Ordering::Relaxed) as f64 / total_files as f64) * 100.0).min(100.0)
        } else {
            0.0
        };

        on_progress(TransferProgress {
            running: true,
            paused: ctrl.paused.load(Ordering::Relaxed),
            dry_run: false,
            total_files,
            done_files: done_files.load(Ordering::Relaxed),
            skipped_files: skipped_files.load(Ordering::Relaxed),
            failed_files: failed_files.load(Ordering::Relaxed),
            total_bytes,
            done_bytes: bytes,
            rate_mb_s,
            active_pct,
            elapsed_secs: elapsed,
            eta_secs,
            current_file: current_file.clone(),
            finished: false,
            shot_pcts: compute_shot_pcts(&shot_done_arc),
            failed_jobs: Vec::new(),
        });
        std::thread::sleep(Duration::from_millis(120));
    }

    let _ = handle.join();
    while let Ok(msg) = log_rx.try_recv() {
        on_log(msg);
    }
    while let Ok((sname, ok)) = shot_done_rx.try_recv() {
        on_shot_done(sname, ok);
    }

    let elapsed = start.elapsed().as_secs_f64().max(0.001);
    let bytes = done_bytes.load(Ordering::Relaxed);
    let collected_failed = failed_jobs.lock().map(|g| g.clone()).unwrap_or_default();
    let final_prog = TransferProgress {
        running: false,
        paused: false,
        dry_run: false,
        total_files,
        done_files: done_files.load(Ordering::Relaxed),
        skipped_files: skipped_files.load(Ordering::Relaxed),
        failed_files: failed_files.load(Ordering::Relaxed),
        total_bytes,
        done_bytes: bytes,
        rate_mb_s: (bytes as f64 / (1024.0 * 1024.0)) / elapsed,
        active_pct: if failed_files.load(Ordering::Relaxed) == 0 && !ctrl.stop.load(Ordering::Relaxed) {
            100.0
        } else if total_bytes > 0 {
            ((bytes as f64 / total_bytes as f64) * 100.0).min(100.0)
        } else {
            0.0
        },
        elapsed_secs: elapsed,
        eta_secs: 0.0,
        current_file: String::new(),
        finished: true,
        shot_pcts: compute_shot_pcts(&shot_done_arc),
        failed_jobs: collected_failed,
    };
    on_progress(final_prog.clone());
    final_prog
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_atomic_copy_and_crc32_xxhash64() {
        let tmp = std::env::temp_dir().join("dkt_copy_test");
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();

        let src = tmp.join("src_frame.exr");
        let dst = tmp.join("out").join("src_frame.exr");
        let mir = tmp.join("mirror").join("src_frame.exr");
        fs::write(&src, b"EXR_TEST_PAYLOAD_1234567890").unwrap();

        let jobs = vec![CopyJob {
            shot_name: "SH01".into(),
            unit_label: "v01".into(),
            src: src.clone(),
            dst: dst.clone(),
            mirror_dst: Some(mir.clone()),
            size_bytes: 27,
            force_overwrite: false,
        }];

        let mut shot_done_events = Vec::new();
        let prog = execute_copy_jobs(
            &jobs,
            true,
            true,
            &HashKind::Crc32,
            2,
            0.0,
            false,
            TransferControl::default(),
            |_| {},
            |_| {},
            |sname, ok| shot_done_events.push((sname, ok)),
        );
        assert_eq!(prog.done_files, 1);
        assert_eq!(prog.failed_files, 0);
        assert!(dst.exists());
        assert!(mir.exists());
        assert!(prog.failed_jobs.is_empty());
        assert_eq!(shot_done_events, vec![("SH01".to_string(), true)]);

        let h_xx = hash_file(&dst, &HashKind::XxHash64).unwrap();
        assert_eq!(h_xx.len(), 16);

        let _ = fs::remove_dir_all(&tmp);
    }
}
