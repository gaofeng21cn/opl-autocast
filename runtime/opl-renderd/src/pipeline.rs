//! Single-pass Rust rendering & muxing pipeline (v0.5.0):
//! - Multi-process isolated warm Node Skia Worker Pools (`SkiaPersistentPoolSet`), one dedicated
//!   Node process per concurrent render slot over Unix Domain Socket + intra-process SharedArrayBuffer
//!   ring buffer, eliminating macOS CoreText/Skia process-wide lock contention & single-event-loop jams
//! - Holds child `stdin` handles + `SIGTERM`/Drop PGID `SIGKILL` cleanup => ZERO orphan processes
//! - Asynchronous double-buffered read/QA50/FFmpeg write pipeline with bounded pre-allocated frame pool
//! - Node-level CPU core budget: `workers_per_job = min(6, max(2, floor((cores - 2) / max_jobs)))`
//! - Per-job `tokio::time::timeout` + Unix process-group `SIGKILL` reaper (`ProcessGroupKillGuard`)
//! - Zero-decode inline 50-pt visual QA (`qa50.rs`) -> hardware H.264/HEVC MP4.

use crate::engines::{DEFAULT_ENGINE_ID, EngineRegistry};
use crate::qa50::{Qa50Accumulator, Qa50Telemetry, QaProfile, QaSamplePlan, ScoreDoc};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{Mutex, OwnedSemaphorePermit, Semaphore};

#[cfg(unix)]
unsafe extern "C" {
    fn kill(pid: i32, sig: i32) -> i32;
}

/// Ensures an entire spawned Unix process group (`-pgid`) receives `SIGKILL` on timeout or future cancellation,
/// preventing hung Node/Skia/FFmpeg children or grandchildren from leaking render slots or CPU cores.
pub struct ProcessGroupKillGuard {
    pids: Vec<u32>,
    disarmed: bool,
}

impl ProcessGroupKillGuard {
    pub fn new() -> Self {
        Self { pids: Vec::new(), disarmed: false }
    }

    pub fn track(&mut self, child: &Child) {
        if let Some(pid) = child.id() {
            self.pids.push(pid);
        }
    }

    pub fn disarm(&mut self) {
        self.disarmed = true;
    }

    pub fn force_kill_all(&self) {
        #[cfg(unix)]
        for &pid in &self.pids {
            if pid > 1 {
                unsafe {
                    let _ = kill(-(pid as i32), 9); // SIGKILL entire process group
                    let _ = kill(pid as i32, 9);
                }
            }
        }
    }
}

impl Drop for ProcessGroupKillGuard {
    fn drop(&mut self) {
        if !self.disarmed {
            self.force_kill_all();
        }
    }
}

fn configure_isolated_process_group(cmd: &mut Command) {
    cmd.kill_on_drop(true);
    #[cfg(unix)]
    {
        cmd.process_group(0);
    }
}

/// SSOT Rev 1.2 CPU core budget formula:
/// `workers_per_job = min(6, max(2, floor((cores - 2) / max_jobs)))`
pub fn compute_workers_per_job(cpu_cores: usize, max_jobs: usize) -> usize {
    let eff_jobs = max_jobs.max(1);
    (cpu_cores.saturating_sub(2) / eff_jobs).clamp(2, 6)
}

/// Converges M5 Pro (12-16 cores) default `max_jobs` to `3` (`3 × 4 = 12` workers, zero thread stampede),
/// smaller laptops/NUCs (`< 12` cores) to `2`, and large workstations (`>= 18` cores) to `3`.
pub fn default_max_jobs_for_cores(cpu_cores: usize) -> usize {
    if cpu_cores >= 12 {
        3
    } else {
        2
    }
}

#[derive(Debug, Clone)]
pub enum PoolEndpoint {
    #[cfg(unix)]
    Unix(PathBuf),
    Tcp(u16),
}

/// Multi-process isolated persistent warm Node Skia Worker Pool supervisor (`skia_persistent_pool.mjs`).
/// Spawns `process_count` independent Node child processes (one per concurrent render slot), each
/// with `workers_per_process` warm `worker_threads`, Unix Domain Socket transport, and held `stdin` pipe.
pub struct SkiaPersistentPoolSet {
    workbench_dir: PathBuf,
    node_bin: String,
    process_count: usize,
    workers_per_process: usize,
    enabled: bool,
    hot_reloads: AtomicU64,
    slots: Vec<Arc<Mutex<Option<PoolProcess>>>>,
    idle_indices: std::sync::Mutex<Vec<usize>>,
    slot_sem: Arc<Semaphore>,
}

struct PoolProcess {
    child: Child,
    _stdin_keepalive: Option<ChildStdin>,
    endpoint: PoolEndpoint,
    socket_path: Option<PathBuf>,
    warm_workers: usize,
    manifest_sha256: String,
    pid: Option<u32>,
}

impl PoolProcess {
    fn kill_and_cleanup_sync(&mut self) {
        // Close stdin first to trigger clean EOF exit, then force-kill entire process group.
        self._stdin_keepalive.take();
        #[cfg(unix)]
        if let Some(pid) = self.pid {
            if pid > 1 {
                unsafe {
                    let _ = kill(-(pid as i32), 9);
                    let _ = kill(pid as i32, 9);
                }
            }
        }
        let _ = self.child.start_kill();
        if let Some(ref sp) = self.socket_path {
            let _ = std::fs::remove_file(sp);
        }
    }
}

impl Drop for PoolProcess {
    fn drop(&mut self) {
        self.kill_and_cleanup_sync();
    }
}

pub struct PoolSlotLease<'a> {
    pool: &'a SkiaPersistentPoolSet,
    slot_idx: usize,
    pub endpoint: PoolEndpoint,
    pub pid: Option<u32>,
    tainted: AtomicBool,
    _permit: OwnedSemaphorePermit,
}

impl<'a> PoolSlotLease<'a> {
    pub fn mark_tainted(&self) {
        self.tainted.store(true, Ordering::Relaxed);
    }
}

impl<'a> Drop for PoolSlotLease<'a> {
    fn drop(&mut self) {
        let slot_idx = self.slot_idx;
        let tainted = self.tainted.load(Ordering::Relaxed);
        if tainted {
            // Best-effort synchronous reap so hung/timed-out isolated pool worker never leaks.
            if let Ok(mut guard) = self.pool.slots[slot_idx].try_lock() {
                if let Some(mut proc_obj) = guard.take() {
                    proc_obj.kill_and_cleanup_sync();
                }
            }
        }
        if let Ok(mut idle) = self.pool.idle_indices.lock() {
            idle.push(slot_idx);
        }
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct SkiaPoolHealth {
    pub enabled: bool,
    pub warm: bool,
    pub processes: usize,
    pub warm_processes: usize,
    pub workers_per_process: usize,
    pub workers: usize,
    pub transport: String,
    pub manifest_sha256: Option<String>,
    pub hot_reloads: u64,
}

impl SkiaPersistentPoolSet {
    pub fn new(
        workbench_dir: PathBuf,
        node_bin: String,
        process_count: usize,
        workers_per_process: usize,
        enabled: bool,
    ) -> Self {
        let p_count = process_count.clamp(1, 8);
        let wpp = workers_per_process.clamp(1, 12);
        let mut slots = Vec::with_capacity(p_count);
        let mut idle = Vec::with_capacity(p_count);
        for i in 0..p_count {
            slots.push(Arc::new(Mutex::new(None)));
            idle.push(p_count - 1 - i); // pop() hands out slot 0, 1, 2...
        }
        Self {
            workbench_dir,
            node_bin,
            process_count: p_count,
            workers_per_process: wpp,
            enabled,
            hot_reloads: AtomicU64::new(0),
            slots,
            idle_indices: std::sync::Mutex::new(idle),
            slot_sem: Arc::new(Semaphore::new(p_count)),
        }
    }

    pub fn is_enabled(&self) -> bool {
        self.enabled
    }

    pub async fn status(&self) -> SkiaPoolHealth {
        let reloads = self.hot_reloads.load(Ordering::Relaxed);
        let transport = if cfg!(unix) { "unix_socket_shm" } else { "tcp_shm" }.to_string();
        if !self.enabled {
            return SkiaPoolHealth {
                enabled: false,
                warm: false,
                processes: self.process_count,
                warm_processes: 0,
                workers_per_process: self.workers_per_process,
                workers: 0,
                transport,
                manifest_sha256: None,
                hot_reloads: reloads,
            };
        }
        let mut warm_procs = 0usize;
        let mut warm_workers = 0usize;
        let mut manifest_sha: Option<String> = None;
        for slot in &self.slots {
            if let Ok(mut guard) = slot.try_lock() {
                if let Some(p) = guard.as_mut() {
                    if let Ok(None) = p.child.try_wait() {
                        warm_procs += 1;
                        warm_workers += p.warm_workers;
                        if manifest_sha.is_none() {
                            manifest_sha = Some(p.manifest_sha256.clone());
                        }
                    } else {
                        *guard = None;
                    }
                }
            } else {
                // Slot lock held while warming or reloading; count as present but avoid blocking /healthz.
                warm_procs += 1;
                warm_workers += self.workers_per_process;
            }
        }
        SkiaPoolHealth {
            enabled: true,
            warm: warm_procs > 0,
            processes: self.process_count,
            warm_processes: warm_procs,
            workers_per_process: self.workers_per_process,
            workers: warm_workers,
            transport,
            manifest_sha256: manifest_sha,
            hot_reloads: reloads,
        }
    }

    async fn ensure_slot_warm(&self, slot_idx: usize, expected_manifest_sha: &str) -> Result<(PoolEndpoint, Option<u32>), String> {
        if !self.enabled {
            return Err("skia_pool_disabled".into());
        }
        let mut guard = self.slots[slot_idx].lock().await;
        if let Some(existing) = guard.as_mut() {
            if let Ok(None) = existing.child.try_wait() {
                if expected_manifest_sha.is_empty() || existing.manifest_sha256 == expected_manifest_sha {
                    return Ok((existing.endpoint.clone(), existing.pid));
                }
                existing.kill_and_cleanup_sync();
                let _ = existing.child.wait().await;
                self.hot_reloads.fetch_add(1, Ordering::Relaxed);
            }
            *guard = None;
        }

        let script = self.workbench_dir.join("scripts/skia_persistent_pool.mjs");
        if !script.is_file() {
            return Err(format!("missing skia_persistent_pool.mjs at {}", script.display()));
        }

        let parent_pid = std::process::id();
        #[cfg(unix)]
        let sock_path = Some(PathBuf::from(format!("/tmp/opl_skia_slot_{parent_pid}_{slot_idx}.sock")));
        #[cfg(not(unix))]
        let sock_path: Option<PathBuf> = None;

        if let Some(ref sp) = sock_path {
            let _ = std::fs::remove_file(sp);
        }

        let mut cmd = Command::new(&self.node_bin);
        cmd.arg(&script)
            .arg("--workers")
            .arg(self.workers_per_process.to_string())
            .arg("--parent-pid")
            .arg(parent_pid.to_string());
        if let Some(ref sp) = sock_path {
            cmd.arg("--socket").arg(sp);
        }
        cmd.env("RAYON_NUM_THREADS", "1")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        configure_isolated_process_group(&mut cmd);

        let mut child = cmd.spawn().map_err(|e| format!("spawn skia_persistent_pool#{slot_idx} failed: {e}"))?;
        let stdin_keepalive = child.stdin.take();
        let stdout = child.stdout.take().ok_or("skia pool stdout missing")?;
        let mut reader = BufReader::new(stdout);
        let mut line = String::new();
        let read_res = tokio::time::timeout(Duration::from_secs(20), reader.read_line(&mut line)).await;
        match read_res {
            Ok(Ok(n)) if n > 0 => {
                let doc: serde_json::Value = serde_json::from_str(line.trim())
                    .map_err(|e| format!("invalid skia pool ready JSON: {e}"))?;
                if doc["event"].as_str() != Some("skia_pool_listening") {
                    return Err(format!("unexpected skia pool event: {doc}"));
                }
                let endpoint = if let Some(sp_str) = doc["socket"].as_str() {
                    #[cfg(unix)]
                    {
                        PoolEndpoint::Unix(PathBuf::from(sp_str))
                    }
                    #[cfg(not(unix))]
                    {
                        return Err(format!("unix socket unsupported: {sp_str}"));
                    }
                } else {
                    let port = doc["port"].as_u64().ok_or("missing port/socket in skia pool ready")? as u16;
                    PoolEndpoint::Tcp(port)
                };
                let warm = doc["warm_workers"].as_u64().unwrap_or(self.workers_per_process as u64) as usize;
                // Keep draining stdout quietly so child never blocks on pipe buffer.
                tokio::spawn(async move {
                    let mut sink = String::new();
                    while let Ok(k) = reader.read_line(&mut sink).await {
                        if k == 0 {
                            break;
                        }
                        sink.clear();
                    }
                });
                let child_pid = child.id();
                *guard = Some(PoolProcess {
                    child,
                    _stdin_keepalive: stdin_keepalive,
                    endpoint: endpoint.clone(),
                    socket_path: sock_path,
                    warm_workers: warm,
                    manifest_sha256: expected_manifest_sha.to_string(),
                    pid: child_pid,
                });
                Ok((endpoint, child_pid))
            }
            _ => {
                drop(stdin_keepalive);
                let _ = child.kill().await;
                if let Some(ref sp) = sock_path {
                    let _ = std::fs::remove_file(sp);
                }
                Err(format!("skia_persistent_pool#{slot_idx} init timed out"))
            }
        }
    }

    pub async fn warm_all(&self, expected_manifest_sha: &str) {
        if !self.enabled {
            return;
        }
        let mut futs = Vec::with_capacity(self.process_count);
        for i in 0..self.process_count {
            futs.push(self.ensure_slot_warm(i, expected_manifest_sha));
        }
        for f in futs {
            let _ = f.await;
        }
    }

    pub async fn acquire_slot(&self, expected_manifest_sha: &str) -> Result<PoolSlotLease<'_>, String> {
        if !self.enabled {
            return Err("skia_pool_disabled".into());
        }
        let permit = self
            .slot_sem
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| "skia_pool_closed".to_string())?;
        let slot_idx = {
            let mut idle = self.idle_indices.lock().map_err(|_| "skia_pool_lock_poisoned".to_string())?;
            idle.pop().ok_or_else(|| "skia_pool_no_slot".to_string())?
        };
        match self.ensure_slot_warm(slot_idx, expected_manifest_sha).await {
            Ok((endpoint, pid)) => Ok(PoolSlotLease {
                pool: self,
                slot_idx,
                endpoint,
                pid,
                tainted: AtomicBool::new(false),
                _permit: permit,
            }),
            Err(e) => {
                if let Ok(mut idle) = self.idle_indices.lock() {
                    idle.push(slot_idx);
                }
                Err(e)
            }
        }
    }

    pub async fn shutdown_all(&self) {
        for slot in &self.slots {
            let mut guard = slot.lock().await;
            if let Some(mut proc_obj) = guard.take() {
                proc_obj.kill_and_cleanup_sync();
                let _ = tokio::time::timeout(Duration::from_secs(2), proc_obj.child.wait()).await;
            }
        }
    }
}

impl Drop for SkiaPersistentPoolSet {
    fn drop(&mut self) {
        for slot in &self.slots {
            if let Ok(mut guard) = slot.try_lock() {
                if let Some(mut proc_obj) = guard.take() {
                    proc_obj.kill_and_cleanup_sync();
                }
            }
        }
    }
}

trait AsyncBidirectional: AsyncRead + AsyncWrite + Unpin + Send {}
impl<T: AsyncRead + AsyncWrite + Unpin + Send> AsyncBidirectional for T {}

#[derive(Debug, Clone, Deserialize)]
pub struct RenderConfig {
    pub project_root: PathBuf,
    pub audio: PathBuf,
    pub output: PathBuf,
    #[serde(default = "default_fps")]
    pub fps: u32,
    #[serde(default = "default_width")]
    pub width: u32,
    #[serde(default = "default_height")]
    pub height: u32,
    #[serde(default)]
    pub clean: bool,
    #[serde(default)]
    pub skia_workers: Option<usize>,
    #[serde(default)]
    pub skia_gpu: bool,
    #[serde(default)]
    pub qa_grid_out: Option<PathBuf>,
    #[serde(default)]
    pub qa_report_out: Option<PathBuf>,
    #[serde(default)]
    pub film_bundle: Option<String>,
    #[serde(default)]
    pub codec: Option<String>,
    #[serde(default)]
    pub simulate_hang_ms: Option<u64>,
    #[serde(default)]
    pub required_sub_engines: Option<std::collections::BTreeMap<String, String>>,
    #[serde(default)]
    pub isolated_subprocess: bool,
    #[serde(default)]
    pub engine_id: Option<String>,
    #[serde(default)]
    pub engine_params: Option<serde_json::Value>,
    #[serde(default)]
    pub qa_profile: Option<QaProfile>,
    #[serde(default)]
    pub theme_tokens: Option<serde_json::Value>,
    #[serde(default)]
    pub alpha: bool,
    #[serde(default)]
    pub time_offset_sec: Option<f64>,
}

fn default_fps() -> u32 { 24 }
fn default_width() -> u32 { 1280 }
fn default_height() -> u32 { 720 }

#[derive(Debug, Clone, Serialize)]
pub struct EncoderInfo {
    pub name: String,
    pub args: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct RenderReceipt {
    pub status: String,
    pub render_engine: String,
    pub engine_id: String,
    pub engine_semver: String,
    pub engine_protocol: String,
    pub video_encoder: String,
    pub skia_workers_used: usize,
    pub skia_gpu_used: bool,
    pub skia_warm_pool_used: bool,
    pub subprocess_pid: Option<u32>,
    pub workbench_manifest_sha256: String,
    pub output: String,
    pub frames: usize,
    pub duration: f64,
    pub fps: u32,
    pub width: u32,
    pub height: u32,
    pub elapsed_sec: f64,
    pub effective_fps: f64,
    pub qa_inline: Qa50Telemetry,
}

fn probe_encoder_list(candidates: Vec<EncoderInfo>, width: u32, height: u32, fps: u32) -> Option<EncoderInfo> {
    for cand in candidates {
        let mut args = vec![
            "-v".to_string(), "error".to_string(), "-y".to_string(),
            "-f".to_string(), "rawvideo".to_string(),
            "-pix_fmt".to_string(), "rgba".to_string(),
            "-s".to_string(), format!("{width}x{height}"),
            "-r".to_string(), fps.to_string(),
            "-i".to_string(), "pipe:0".to_string(),
            "-frames:v".to_string(), "1".to_string(),
        ];
        args.extend(cand.args.clone());
        args.extend(["-f".to_string(), "null".to_string(), "-".to_string()]);
        if let Ok(mut child) = std::process::Command::new("ffmpeg")
            .args(&args)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
        {
            if let Some(mut stdin) = child.stdin.take() {
                use std::io::Write;
                let frame = vec![0u8; (width as usize) * (height as usize) * 4];
                let _ = stdin.write_all(&frame);
            }
            if let Ok(st) = child.wait() {
                if st.success() {
                    return Some(cand);
                }
            }
        }
    }
    None
}

pub fn detect_best_encoder(codec: &str, width: u32, height: u32, fps: u32) -> EncoderInfo {
    let enc_out = std::process::Command::new("ffmpeg")
        .args(["-hide_banner", "-encoders"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).into_owned())
        .unwrap_or_default();

    let is_hevc = codec.eq_ignore_ascii_case("hevc") || codec.eq_ignore_ascii_case("h265");
    let h264_maxrate = std::env::var("OPL_H264_MAXRATE").unwrap_or_else(|_| "2800k".into());
    let h264_bufsize = std::env::var("OPL_H264_BUFSIZE").unwrap_or_else(|_| "5600k".into());
    let hevc_maxrate = std::env::var("OPL_HEVC_MAXRATE").unwrap_or_else(|_| "2200k".into());
    let hevc_bufsize = std::env::var("OPL_HEVC_BUFSIZE").unwrap_or_else(|_| "4400k".into());
    let gop = std::env::var("OPL_VIDEO_GOP").unwrap_or_else(|_| (fps * 2).max(24).to_string());
    let mut candidates = Vec::new();
    if is_hevc {
        if cfg!(target_os = "macos") && enc_out.contains("hevc_videotoolbox") {
            let vt_hevc_q = std::env::var("OPL_VT_HEVC_QUALITY")
                .or_else(|_| std::env::var("OPL_VT_QUALITY"))
                .unwrap_or_else(|_| "62".into());
            candidates.push(EncoderInfo {
                name: "hevc_videotoolbox".into(),
                args: vec![
                    "-c:v".into(), "hevc_videotoolbox".into(),
                    "-q:v".into(), vt_hevc_q.clone(),
                    "-maxrate".into(), hevc_maxrate.clone(),
                    "-bufsize".into(), hevc_bufsize.clone(),
                    "-g".into(), gop.clone(),
                    "-tag:v".into(), "hvc1".into(),
                    "-pix_fmt".into(), "yuv420p".into(),
                    "-color_range".into(), "tv".into(),
                    "-colorspace".into(), "bt709".into(),
                    "-color_primaries".into(), "bt709".into(),
                    "-color_trc".into(), "bt709".into(),
                ],
            });
            candidates.push(EncoderInfo {
                name: "hevc_videotoolbox".into(),
                args: vec![
                    "-c:v".into(), "hevc_videotoolbox".into(),
                    "-q:v".into(), vt_hevc_q,
                    "-g".into(), gop.clone(),
                    "-tag:v".into(), "hvc1".into(),
                    "-pix_fmt".into(), "yuv420p".into(),
                ],
            });
        }
        if enc_out.contains("hevc_nvenc") {
            let nv_hevc_cq = std::env::var("OPL_NVENC_HEVC_CQ")
                .or_else(|_| std::env::var("OPL_NVENC_CQ"))
                .unwrap_or_else(|_| "23".into());
            candidates.push(EncoderInfo {
                name: "hevc_nvenc".into(),
                args: vec![
                    "-c:v".into(), "hevc_nvenc".into(),
                    "-preset".into(), std::env::var("OPL_NVENC_PRESET").unwrap_or_else(|_| "p4".into()),
                    "-tune".into(), "hq".into(),
                    "-rc".into(), "vbr".into(),
                    "-cq".into(), nv_hevc_cq,
                    "-b:v".into(), "0".into(),
                    "-maxrate".into(), hevc_maxrate.clone(),
                    "-bufsize".into(), hevc_bufsize.clone(),
                    "-g".into(), gop.clone(),
                    "-spatial-aq".into(), "1".into(),
                    "-tag:v".into(), "hvc1".into(),
                    "-pix_fmt".into(), "yuv420p".into(),
                ],
            });
        }
        return probe_encoder_list(candidates, width, height, fps).unwrap_or_else(|| EncoderInfo {
            name: "libx265".into(),
            args: vec![
                "-c:v".into(), "libx265".into(),
                "-preset".into(), "fast".into(),
                "-crf".into(), "23".into(),
                "-maxrate".into(), hevc_maxrate,
                "-bufsize".into(), hevc_bufsize,
                "-g".into(), gop,
                "-tag:v".into(), "hvc1".into(),
                "-pix_fmt".into(), "yuv420p".into(),
            ],
        });
    }

    if cfg!(target_os = "macos") && enc_out.contains("h264_videotoolbox") {
        let vt_q = std::env::var("OPL_VT_QUALITY").unwrap_or_else(|_| "60".into());
        candidates.push(EncoderInfo {
            name: "h264_videotoolbox".into(),
            args: vec![
                "-c:v".into(), "h264_videotoolbox".into(),
                "-q:v".into(), vt_q.clone(),
                "-maxrate".into(), h264_maxrate.clone(),
                "-bufsize".into(), h264_bufsize.clone(),
                "-g".into(), gop.clone(),
                "-profile:v".into(), "high".into(),
                "-pix_fmt".into(), "yuv420p".into(),
                "-color_range".into(), "tv".into(),
                "-colorspace".into(), "bt709".into(),
                "-color_primaries".into(), "bt709".into(),
                "-color_trc".into(), "bt709".into(),
            ],
        });
        candidates.push(EncoderInfo {
            name: "h264_videotoolbox".into(),
            args: vec![
                "-c:v".into(), "h264_videotoolbox".into(),
                "-q:v".into(), vt_q,
                "-g".into(), gop.clone(),
                "-profile:v".into(), "high".into(),
                "-pix_fmt".into(), "yuv420p".into(),
            ],
        });
    }
    if enc_out.contains("h264_nvenc") {
        candidates.push(EncoderInfo {
            name: "h264_nvenc".into(),
            args: vec![
                "-c:v".into(), "h264_nvenc".into(),
                "-preset".into(), std::env::var("OPL_NVENC_PRESET").unwrap_or_else(|_| "p4".into()),
                "-tune".into(), "hq".into(),
                "-rc".into(), "vbr".into(),
                "-cq".into(), std::env::var("OPL_NVENC_CQ").unwrap_or_else(|_| "22".into()),
                "-b:v".into(), "0".into(),
                "-maxrate".into(), h264_maxrate.clone(),
                "-bufsize".into(), h264_bufsize.clone(),
                "-g".into(), gop.clone(),
                "-spatial-aq".into(), "1".into(),
                "-profile:v".into(), "high".into(),
                "-pix_fmt".into(), "yuv420p".into(),
            ],
        });
    }

    probe_encoder_list(candidates, width, height, fps).unwrap_or_else(|| EncoderInfo {
        name: "libx264".into(),
        args: vec![
            "-c:v".into(), "libx264".into(),
            "-preset".into(), "fast".into(),
            "-crf".into(), "21".into(),
            "-maxrate".into(), h264_maxrate,
            "-bufsize".into(), h264_bufsize,
            "-g".into(), gop,
            "-pix_fmt".into(), "yuv420p".into(),
        ],
    })
}

fn probe_audio(audio_path: &Path) -> Result<(f64, String), String> {
    let out = std::process::Command::new("ffprobe")
        .args(["-v", "error", "-show_format", "-show_streams", "-of", "json"])
        .arg(audio_path)
        .output()
        .map_err(|e| format!("ffprobe 失败: {e}"))?;
    if !out.status.success() {
        return Err(format!("ffprobe 非零退出: {}", String::from_utf8_lossy(&out.stderr)));
    }
    let val: serde_json::Value = serde_json::from_slice(&out.stdout)
        .map_err(|e| format!("ffprobe JSON 解析失败: {e}"))?;
    let duration = val["format"]["duration"]
        .as_str()
        .and_then(|s| s.parse::<f64>().ok())
        .or_else(|| val["format"]["duration"].as_f64())
        .ok_or_else(|| "无法读取音频时长".to_string())?;
    let codec = val["streams"]
        .as_array()
        .and_then(|arr| arr.iter().find(|s| s["codec_type"] == "audio"))
        .and_then(|s| s["codec_name"].as_str())
        .unwrap_or("pcm")
        .to_string();
    Ok((duration, codec))
}

pub async fn run_render_job_with_watchdog(
    workbench_dir: &Path,
    node_bin: &str,
    encoder: &EncoderInfo,
    cfg: &RenderConfig,
    budgeted_workers_per_job: usize,
    skia_pool: Option<&SkiaPersistentPoolSet>,
    workbench_manifest_sha: &str,
    timeout_dur: Duration,
) -> Result<RenderReceipt, String> {
    match tokio::time::timeout(
        timeout_dur,
        run_render_job_inner(
            workbench_dir,
            node_bin,
            encoder,
            cfg,
            budgeted_workers_per_job,
            skia_pool,
            workbench_manifest_sha,
        ),
    )
    .await
    {
        Ok(res) => res,
        Err(_) => Err(format!(
            "render_job_timeout: exceeded {:.1}s watchdog deadline (process group SIGKILL reaped)",
            timeout_dur.as_secs_f64()
        )),
    }
}

#[allow(dead_code)]
pub async fn run_render_job(
    workbench_dir: &Path,
    node_bin: &str,
    encoder: &EncoderInfo,
    cfg: &RenderConfig,
) -> Result<RenderReceipt, String> {
    let cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(8);
    let max_jobs = default_max_jobs_for_cores(cores);
    let workers_budget = compute_workers_per_job(cores, max_jobs);
    let timeout_secs: u64 = std::env::var("OPL_RENDERD_JOB_TIMEOUT_SECS")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(300);
    run_render_job_with_watchdog(
        workbench_dir,
        node_bin,
        encoder,
        cfg,
        workers_budget,
        None,
        "",
        Duration::from_secs(timeout_secs.max(1)),
    )
    .await
}

async fn run_render_job_inner(
    workbench_dir: &Path,
    node_bin: &str,
    encoder: &EncoderInfo,
    cfg: &RenderConfig,
    budgeted_workers_per_job: usize,
    skia_pool: Option<&SkiaPersistentPoolSet>,
    workbench_manifest_sha: &str,
) -> Result<RenderReceipt, String> {
    let t0 = Instant::now();
    let mut pg_guard = ProcessGroupKillGuard::new();

    // Chaos drill Scenario ① hook: spawn a real multi-process child group (`sh -c 'sleep 600'`)
    // when `simulate_hang_ms` is requested, proving `tokio::time::timeout` + `ProcessGroupKillGuard`
    // sends `SIGKILL` to the negative PGID and restores `busyJobs == 0` with zero orphan processes!
    if let Some(hang_ms) = cfg.simulate_hang_ms.filter(|&ms| ms > 0) {
        let mut hang_cmd = Command::new("/bin/sh");
        hang_cmd
            .args(["-c", "sleep 600 & wait"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        configure_isolated_process_group(&mut hang_cmd);
        let mut hang_child = hang_cmd
            .spawn()
            .map_err(|e| format!("failed to spawn simulated hung child: {e}"))?;
        pg_guard.track(&hang_child);
        tokio::time::sleep(Duration::from_millis(hang_ms)).await;
        let _ = hang_child.kill().await;
    }

    let (duration, audio_codec) = probe_audio(&cfg.audio)?;
    if !(duration > 0.0 && duration.is_finite()) {
        return Err("音频时长无效".into());
    }
    let fps = cfg.fps.max(1);
    let width = cfg.width;
    let height = cfg.height;
    let frames = ((duration * fps as f64).ceil() as usize).max(1);
    let frame_bytes = (width as usize) * (height as usize) * 4;

    let target_engine_id = cfg
        .engine_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .unwrap_or(DEFAULT_ENGINE_ID);
    let registry = EngineRegistry::discover(workbench_dir, node_bin);
    let plugin = registry
        .get(target_engine_id)
        .cloned()
        .ok_or_else(|| format!("unknown_engine: {target_engine_id}"))?;
    if !plugin.available {
        return Err(format!(
            "engine_unavailable: {target_engine_id} missing capabilities: {:?}",
            plugin.missing_capabilities
        ));
    }
    let engine_semver = plugin.manifest.semver.clone();
    let engine_protocol = plugin.manifest.protocol.clone();
    let effective_qa_profile = cfg.qa_profile.clone().unwrap_or_else(|| {
        if cfg.alpha {
            QaProfile::transparent_overlay_default()
        } else {
            plugin.qa_profile.clone()
        }
    });
    let time_offset_sec = cfg.time_offset_sec.unwrap_or(0.0);

    let score_path = cfg.project_root.join("score.json");
    let score_doc: ScoreDoc = if score_path.is_file() {
        let txt = std::fs::read_to_string(&score_path).map_err(|e| format!("读 score.json 失败: {e}"))?;
        serde_json::from_str(&txt).unwrap_or(ScoreDoc { duration, _fps: Some(fps), shots: Vec::new() })
    } else {
        ScoreDoc { duration, _fps: Some(fps), shots: Vec::new() }
    };
    let qa_plan = QaSamplePlan::from_score_window(&score_doc, fps, frames, time_offset_sec, duration);
    let mut qa_acc = Qa50Accumulator::new(qa_plan, width as usize, height as usize, effective_qa_profile);

    if let Some(parent) = cfg.output.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建输出目录失败: {e}"))?;
    }
    let out_ext = if cfg.alpha { "mov" } else { "mp4" };
    let temp_mp4 = cfg.output.with_extension(format!("renderd.{}.{out_ext}", uuid::Uuid::new_v4().simple()));
    let temp_clip = cfg.output.with_extension(format!("clip.{}.{out_ext}", uuid::Uuid::new_v4().simple()));
    let cfg_tmp = cfg.output.with_extension(format!("stream.{}.json", uuid::Uuid::new_v4().simple()));

    let workers = cfg
        .skia_workers
        .filter(|&n| n >= 1)
        .map(|n| n.min(12))
        .unwrap_or_else(|| {
            std::env::var("OPL_SKIA_WORKERS")
                .ok()
                .and_then(|s| s.trim().parse::<usize>().ok())
                .filter(|&n| n >= 1)
                .map(|n| n.min(12))
                .unwrap_or_else(|| budgeted_workers_per_job.clamp(2, 6))
        });
    let skia_gpu_eff = cfg.skia_gpu || std::env::var("OPL_SKIA_GPU").ok().as_deref() == Some("1");

    let mut stream_cfg = serde_json::json!({
        "project_root": cfg.project_root,
        "project_dir": cfg.project_root,
        "film_bundle": cfg.film_bundle.as_deref().unwrap_or("dist/film.js"),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": frames,
        "duration": duration,
        "clean": cfg.clean,
        "alpha": cfg.alpha,
        "time_offset_sec": time_offset_sec,
        "theme_tokens": cfg.theme_tokens.clone(),
        "skia_workers": workers,
        "skia_gpu": skia_gpu_eff,
        "engine_id": target_engine_id,
        "engine_params": cfg.engine_params.clone().unwrap_or_else(|| serde_json::json!({})),
        "workbench_dir": workbench_dir,
        "engine_dir": plugin.engine_dir,
        "score_path": if score_path.is_file() { Some(score_path.clone()) } else { None },
        "output_dir": cfg.output.parent().map(|p| p.to_path_buf()),
    });
    if engine_protocol == "clip_render" {
        if let Some(obj) = stream_cfg.as_object_mut() {
            obj.insert("clip_out".into(), serde_json::json!(temp_clip));
        }
    }

    let mut ff_cmd = Command::new("ffmpeg");
    ff_cmd.args([
        "-v", "error", "-y",
        "-f", "rawvideo",
        "-pix_fmt", "rgba",
        "-s", &format!("{width}x{height}"),
        "-r", &fps.to_string(),
        "-i", "pipe:0",
        "-i",
    ]);
    ff_cmd.arg(&cfg.audio);
    ff_cmd.args(["-map", "0:v:0", "-map", "1:a:0", "-t", &duration.to_string()]);
    if cfg.alpha {
        ff_cmd.args(["-c:v", "qtrle", "-pix_fmt", "argb"]);
    } else {
        ff_cmd.args(&encoder.args);
    }
    if audio_codec == "aac" {
        ff_cmd.args(["-c:a", "copy"]);
    } else {
        ff_cmd.args(["-c:a", "aac", "-b:a", "192k"]);
    }
    ff_cmd.args(["-movflags", "+faststart"]);
    ff_cmd.arg(&temp_mp4);
    ff_cmd.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped());
    configure_isolated_process_group(&mut ff_cmd);

    let mut ffmpeg = ff_cmd.spawn().map_err(|e| format!("启动 FFmpeg 失败: {e}"))?;
    pg_guard.track(&ffmpeg);
    let mut ff_stdin = ffmpeg.stdin.take().ok_or("ffmpeg stdin missing")?;
    let mut ff_stderr = ffmpeg.stderr.take().ok_or("ffmpeg stderr missing")?;
    let ff_err_task = tokio::spawn(async move {
        let mut s = String::new();
        let _ = ff_stderr.read_to_string(&mut s).await;
        s
    });

    let force_isolated = cfg.isolated_subprocess
        || std::env::var("OPL_RENDERD_ISOLATED_SUBPROCESS").ok().as_deref() == Some("1");
    let can_use_warm_pool = plugin.manifest.uses_skia_warm_pool
        && engine_protocol == "raw_rgba_stream"
        && target_engine_id == DEFAULT_ENGINE_ID
        && !force_isolated;
    let mut pool_lease: Option<PoolSlotLease<'_>> = None;
    let mut pool_stream: Option<Box<dyn AsyncBidirectional>> = None;
    let mut subprocess_pid: Option<u32> = None;
    if can_use_warm_pool {
        if let Some(pool) = skia_pool.filter(|p| p.is_enabled()) {
            if let Ok(lease) = pool.acquire_slot(workbench_manifest_sha).await {
                let conn: Option<Box<dyn AsyncBidirectional>> = match &lease.endpoint {
                    #[cfg(unix)]
                    PoolEndpoint::Unix(sp) => UnixStream::connect(sp).await.ok().map(|s| Box::new(s) as Box<dyn AsyncBidirectional>),
                    PoolEndpoint::Tcp(port) => match TcpStream::connect(("127.0.0.1", *port)).await {
                        Ok(s) => {
                            let _ = s.set_nodelay(true);
                            Some(Box::new(s) as Box<dyn AsyncBidirectional>)
                        }
                        Err(_) => None,
                    },
                };
                if let Some(mut sock) = conn {
                    let mut payload = serde_json::to_vec(&stream_cfg).unwrap();
                    payload.push(b'\n');
                    if sock.write_all(&payload).await.is_ok() {
                        subprocess_pid = lease.pid;
                        pool_stream = Some(sock);
                        pool_lease = Some(lease);
                    } else {
                        lease.mark_tainted();
                    }
                } else {
                    lease.mark_tainted();
                }
            }
        }
    }

    let warm_pool_used = pool_stream.is_some();
    let mut oneshot_producer: Option<Child> = None;
    let mut oneshot_err_task = None;
    let mut oneshot_stdout = None;
    let mut clip_mode = false;

    if !warm_pool_used {
        std::fs::write(&cfg_tmp, serde_json::to_vec(&stream_cfg).unwrap())
            .map_err(|e| format!("写入 stream 配置失败: {e}"))?;
        let resolved_cmd = EngineRegistry::resolve_command(&plugin, workbench_dir, node_bin, &cfg_tmp)?;
        if engine_protocol == "clip_render" {
            clip_mode = true;
            let mut clip_cmd = Command::new(&resolved_cmd[0]);
            if resolved_cmd.len() > 1 {
                clip_cmd.args(&resolved_cmd[1..]);
            }
            clip_cmd
                .env("RAYON_NUM_THREADS", "1")
                .stdin(Stdio::null())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());
            configure_isolated_process_group(&mut clip_cmd);
            let mut clip_child = clip_cmd
                .spawn()
                .map_err(|e| format!("启动 clip_render 引擎 {target_engine_id} 失败: {e}"))?;
            subprocess_pid = clip_child.id();
            pg_guard.track(&clip_child);
            let mut c_out = clip_child.stdout.take().ok_or("clip stdout missing")?;
            let mut c_err = clip_child.stderr.take().ok_or("clip stderr missing")?;
            let out_drain = tokio::spawn(async move {
                let mut s = String::new();
                let _ = c_out.read_to_string(&mut s).await;
                s
            });
            let err_drain = tokio::spawn(async move {
                let mut s = String::new();
                let _ = c_err.read_to_string(&mut s).await;
                s
            });
            let clip_status = clip_child
                .wait()
                .await
                .map_err(|e| format!("等待 clip_render 引擎 {target_engine_id} 失败: {e}"))?;
            let c_out_s = out_drain.await.unwrap_or_default();
            let c_err_s = err_drain.await.unwrap_or_default();
            if !clip_status.success() || !temp_clip.is_file() {
                let _ = ffmpeg.kill().await;
                let _ = std::fs::remove_file(&temp_mp4);
                let _ = std::fs::remove_file(&temp_clip);
                let _ = std::fs::remove_file(&cfg_tmp);
                return Err(format!(
                    "clip_render 引擎 {target_engine_id} 失败 ({clip_status}): stderr={} stdout={}",
                    c_err_s.trim().chars().take(1200).collect::<String>(),
                    c_out_s.trim().chars().take(600).collect::<String>()
                ));
            }
            // Decode clip_out into raw RGBA frames through the exact same QA50 + hardware/qtrle encoder pipeline.
            let mut dec_cmd = Command::new("ffmpeg");
            dec_cmd.args(["-v", "error", "-i"]);
            dec_cmd.arg(&temp_clip);
            let vf_chain = if cfg.alpha {
                format!("format=rgba,scale={width}:{height}:flags=lanczos,fps={fps},tpad=stop_mode=clone:stop_duration=2,format=rgba")
            } else {
                format!("scale={width}:{height}:flags=lanczos,fps={fps},tpad=stop_mode=clone:stop_duration=2")
            };
            dec_cmd.args([
                "-vf",
                &vf_chain,
                "-frames:v",
                &frames.to_string(),
                "-f",
                "rawvideo",
                "-pix_fmt",
                "rgba",
                "pipe:1",
            ]);
            dec_cmd.stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
            configure_isolated_process_group(&mut dec_cmd);
            let mut decoder = dec_cmd
                .spawn()
                .map_err(|e| format!("启动 clip 解码器失败: {e}"))?;
            pg_guard.track(&decoder);
            let d_out = decoder.stdout.take().ok_or("decoder stdout missing")?;
            let mut d_err = decoder.stderr.take().ok_or("decoder stderr missing")?;
            oneshot_err_task = Some(tokio::spawn(async move {
                let mut s = String::new();
                let _ = d_err.read_to_string(&mut s).await;
                s
            }));
            oneshot_stdout = Some(d_out);
            oneshot_producer = Some(decoder);
        } else if engine_protocol == "raw_rgba_stream" {
            let mut prod_cmd = Command::new(&resolved_cmd[0]);
            if resolved_cmd.len() > 1 {
                prod_cmd.args(&resolved_cmd[1..]);
            }
            prod_cmd
                .env("RAYON_NUM_THREADS", "1")
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());
            configure_isolated_process_group(&mut prod_cmd);
            let mut producer = prod_cmd
                .spawn()
                .map_err(|e| format!("启动帧流引擎 {target_engine_id} 失败: {e}"))?;
            subprocess_pid = producer.id();
            pg_guard.track(&producer);
            let p_out = producer.stdout.take().ok_or("producer stdout missing")?;
            let mut p_err = producer.stderr.take().ok_or("producer stderr missing")?;
            oneshot_err_task = Some(tokio::spawn(async move {
                let mut s = String::new();
                let _ = p_err.read_to_string(&mut s).await;
                s
            }));
            oneshot_stdout = Some(p_out);
            oneshot_producer = Some(producer);
        } else {
            let _ = ffmpeg.kill().await;
            let _ = std::fs::remove_file(&temp_mp4);
            let _ = std::fs::remove_file(&cfg_tmp);
            return Err(format!("不支持的引擎协议: {engine_protocol}"));
        }
    }

    // Asynchronous double-buffered frame pipeline with bounded 4-slot pre-allocated buffer pool:
    // Reader task continuously drains socket/stdout while writer task overlaps inline QA50 + FFmpeg stdin write.
    let pool_depth: usize = 4;
    let (free_tx, mut free_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(pool_depth);
    let (ready_tx, mut ready_rx) = tokio::sync::mpsc::channel::<(usize, Vec<u8>)>(pool_depth);
    for _ in 0..pool_depth {
        let _ = free_tx.try_send(vec![0u8; frame_bytes]);
    }

    let reader_task = if let Some(mut sock) = pool_stream {
        let is_pool = true;
        tokio::spawn(async move {
            let mut hdr = [0u8; 4];
            for done in 0..frames {
                let Some(mut buf) = free_rx.recv().await else {
                    break;
                };
                if let Err(e) = sock.read_exact(&mut hdr).await {
                    return Err(format!("读取热池帧头失败 (done={done}/{frames}): {e}"));
                }
                let frame_id = u32::from_le_bytes(hdr) as usize;
                if let Err(e) = sock.read_exact(&mut buf).await {
                    return Err(format!("读取热池帧像素失败 (frame={frame_id}): {e}"));
                }
                if ready_tx.send((frame_id, buf)).await.is_err() {
                    return Err("帧写管道提前关闭".into());
                }
            }
            let _ = is_pool;
            Ok::<usize, String>(frames)
        })
    } else if let Some(mut prod_stdout) = oneshot_stdout {
        let is_clip = clip_mode;
        tokio::spawn(async move {
            let mut hdr = [0u8; 4];
            for done in 0..frames {
                let Some(mut buf) = free_rx.recv().await else {
                    break;
                };
                let frame_id = if is_clip {
                    done
                } else {
                    if let Err(e) = prod_stdout.read_exact(&mut hdr).await {
                        return Err(format!("读取帧头失败 (done={done}/{frames}): {e}"));
                    }
                    u32::from_le_bytes(hdr) as usize
                };
                if let Err(e) = prod_stdout.read_exact(&mut buf).await {
                    return Err(format!("读取帧像素失败 (frame={frame_id}): {e}"));
                }
                if ready_tx.send((frame_id, buf)).await.is_err() {
                    return Err("帧写管道提前关闭".into());
                }
            }
            Ok::<usize, String>(frames)
        })
    } else {
        return Err("无可用帧流来源".into());
    };

    let mut frames_written: usize = 0;
    let mut qa_total_ms: f64 = 0.0;
    let write_res: Result<(), String> = async {
        while let Some((frame_id, buf)) = ready_rx.recv().await {
            if qa_acc.plan().needs_frame(frame_id) {
                let tq = Instant::now();
                qa_acc.ingest_rgba_frame(frame_id, &buf, cfg.qa_grid_out.is_some());
                qa_total_ms += tq.elapsed().as_secs_f64() * 1000.0;
            }
            ff_stdin
                .write_all(&buf)
                .await
                .map_err(|e| format!("写入 FFmpeg 管道失败 (frame={frame_id}): {e}"))?;
            frames_written += 1;
            let _ = free_tx.send(buf).await;
        }
        Ok(())
    }
    .await;
    drop(ready_rx);
    drop(free_tx);

    let read_res = match reader_task.await {
        Ok(r) => r,
        Err(e) => Err(format!("读帧任务异常中止: {e}")),
    };
    let loop_res: Result<(), String> = match (write_res, read_res) {
        (Ok(()), Ok(_)) if frames_written == frames => Ok(()),
        (Err(we), _) => Err(we),
        (_, Err(re)) => Err(re),
        (Ok(()), Ok(_)) => Err(format!("帧数不完整 ({frames_written}/{frames})")),
    };
    if loop_res.is_err() {
        if let Some(ref lease) = pool_lease {
            lease.mark_tainted();
        }
    }

    drop(ff_stdin);
    let _ = std::fs::remove_file(&cfg_tmp);
    let _ = std::fs::remove_file(&temp_clip);

    let mut prod_err = String::new();
    if let Some(mut producer) = oneshot_producer {
        if loop_res.is_err() {
            let _ = producer.kill().await;
        }
        let prod_status = producer.wait().await.map_err(|e| format!("等待 Skia 失败: {e}"))?;
        let prod_ok = prod_status.success();
        if let Some(t) = oneshot_err_task {
            prod_err = t.await.unwrap_or_default();
        }
        if !prod_ok && loop_res.is_ok() {
            let _ = std::fs::remove_file(&temp_mp4);
            return Err(format!("Skia 帧流异常退出 ({prod_status}): {}", prod_err.trim()));
        }
    }

    if loop_res.is_err() {
        let _ = ffmpeg.kill().await;
    }
    let ff_status = ffmpeg.wait().await.map_err(|e| format!("等待 FFmpeg 失败: {e}"))?;
    let ff_err = ff_err_task.await.unwrap_or_default();

    if let Err(e) = loop_res {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("{e} | skia_err={} | ff_err={}", prod_err.trim(), ff_err.trim()));
    }
    if !ff_status.success() {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("FFmpeg 异常退出 ({ff_status}): {}", ff_err.trim()));
    }

    pg_guard.disarm();

    let tq_fin = Instant::now();
    let mut qa_final = qa_acc.finalize(cfg.qa_grid_out.as_deref(), qa_total_ms);
    qa_final.qa_compute_ms = ((qa_total_ms + tq_fin.elapsed().as_secs_f64() * 1000.0) * 1000.0).round() / 1000.0;

    if let Some(rp) = &cfg.qa_report_out {
        if let Some(parent) = rp.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        let _ = std::fs::write(rp, serde_json::to_vec_pretty(&qa_final).unwrap());
    }

    std::fs::rename(&temp_mp4, &cfg.output).map_err(|e| format!("原子落盘 MP4 失败: {e}"))?;
    let elapsed_sec = t0.elapsed().as_secs_f64();

    let render_engine_label = if warm_pool_used {
        "rust-opl-renderd+skia-warm-pool".to_string()
    } else if target_engine_id == DEFAULT_ENGINE_ID {
        "rust-opl-renderd+skia".to_string()
    } else {
        format!("rust-opl-renderd+{target_engine_id}")
    };

    Ok(RenderReceipt {
        status: "rendered".into(),
        render_engine: render_engine_label,
        engine_id: target_engine_id.to_string(),
        engine_semver,
        engine_protocol,
        video_encoder: if cfg.alpha { "qtrle".to_string() } else { encoder.name.clone() },
        skia_workers_used: workers,
        skia_gpu_used: skia_gpu_eff,
        skia_warm_pool_used: warm_pool_used,
        subprocess_pid,
        workbench_manifest_sha256: workbench_manifest_sha.to_string(),
        output: cfg.output.display().to_string(),
        frames: frames_written,
        duration,
        fps,
        width,
        height,
        elapsed_sec: (elapsed_sec * 1000.0).round() / 1000.0,
        effective_fps: ((frames_written as f64 / elapsed_sec.max(0.05)) * 100.0).round() / 100.0,
        qa_inline: qa_final,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_budget_eliminates_m5_nested_thread_stampede() {
        // M5 Pro 14-core with 4 jobs -> floor((14 - 2)/4) = 3 workers/job (12 total vs old 32!)
        assert_eq!(compute_workers_per_job(14, 4), 3);
        // M5 Pro 14-core default max_jobs = 3 -> floor((14 - 2)/3) = 4 workers/job (12 total)
        assert_eq!(default_max_jobs_for_cores(14), 3);
        assert_eq!(compute_workers_per_job(14, 3), 4);
        // M5 Pro 14-core with 2 jobs -> floor((14 - 2)/2) = 6 workers/job (clamped at 6)
        assert_eq!(compute_workers_per_job(14, 2), 6);
        // 24-core WS-4090 with 2 jobs -> clamped to max 6
        assert_eq!(compute_workers_per_job(24, 2), 6);
        // Low-core host never drops below 2
        assert_eq!(compute_workers_per_job(4, 3), 2);
    }

    #[tokio::test]
    async fn pool_set_disabled_and_shutdown_cleans_cleanly() {
        let pool = SkiaPersistentPoolSet::new(
            std::env::temp_dir(),
            "node".into(),
            3,
            5,
            false,
        );
        let st = pool.status().await;
        assert!(!st.enabled);
        assert_eq!(st.processes, 3);
        assert_eq!(st.workers_per_process, 5);
        assert!(pool.acquire_slot("sha").await.is_err());
        pool.shutdown_all().await;
    }
}
