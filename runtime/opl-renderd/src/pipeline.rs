//! Single-pass Rust rendering & muxing pipeline (v0.9.0):
//! - Zero-copy POSIX SHM 8-slot ring buffer (`shm_nv12_v2`) + 16B UDS control frames + 4B slot-release ACKs
//! - Zero-copy in-place 50-pt visual QA (`qa50.rs`) directly on sampled SHM slots
//! - `yuvutils-rs` NEON/AVX2 SIMD `RGBA -> BT.709 NV12` (`-62.5%` pipe bandwidth, zero FFmpeg `swscale`)
//! - Mandatory synchronous `shm_unlink` in `ProcessGroupKillGuard::drop` & `PoolProcess::kill_and_cleanup_sync`.

use crate::engines::{DEFAULT_ENGINE_ID, EngineRegistry};
use crate::qa50::{Qa50Accumulator, Qa50Telemetry, QaProfile, QaSamplePlan, ScoreDoc};
use serde::{Deserialize, Serialize};
use std::ffi::CString;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{Mutex, OwnedSemaphorePermit, Semaphore};

pub const SHM_RING_SLOTS: usize = 8;
pub const SHM_CONTROL_MAGIC: u32 = 0x3256_4E53; // "SNV2"
pub const SHM_HANDSHAKE_SLOT: u32 = 0xFFFF_FFFF;

const BT709_ARGS: &[&str] = &[
    "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
];
static SHM_SEQ_COUNTER: AtomicU64 = AtomicU64::new(1);

fn is_truthy(val: Option<&str>) -> bool {
    matches!(val.map(|s| s.trim().to_ascii_lowercase()).as_deref(), Some("1" | "true" | "yes" | "on"))
}

pub fn is_shm_nv12_disabled() -> bool {
    is_truthy(renderd_setting("render_disable_shm_nv12").as_deref())
}

#[cfg(unix)]
fn shm_unlink_cstr(c_name: &CString) {
    unsafe { let _ = libc::shm_unlink(c_name.as_ptr()); }
}
#[cfg(not(unix))]
fn shm_unlink_cstr(_c_name: &CString) {}

#[cfg(unix)]
fn kill_process_group(pid: u32) {
    if pid > 1 {
        unsafe {
            let _ = libc::kill(-(pid as i32), libc::SIGKILL);
            let _ = libc::kill(pid as i32, libc::SIGKILL);
        }
    }
}

#[cfg(unix)]
pub struct PosixShmRing {
    name: String,
    c_name: CString,
    ptr: *mut u8,
    total_bytes: usize,
    frame_bytes: usize,
    slot_count: usize,
    unlinked: AtomicBool,
}
#[cfg(unix)]
unsafe impl Send for PosixShmRing {}
#[cfg(unix)]
unsafe impl Sync for PosixShmRing {}

#[cfg(unix)]
impl PosixShmRing {
    pub fn create(slot_hint: usize, frame_bytes: usize) -> Result<Self, String> {
        Self::create_with_slots(slot_hint, frame_bytes, SHM_RING_SLOTS)
    }

    pub fn create_with_slots(slot_hint: usize, frame_bytes: usize, slot_count: usize) -> Result<Self, String> {
        if frame_bytes == 0 || slot_count == 0 {
            return Err("invalid POSIX SHM dimensions".into());
        }
        let total_bytes = frame_bytes.checked_mul(slot_count).ok_or("POSIX SHM byte size overflow")?;
        let seq = (SHM_SEQ_COUNTER.fetch_add(1, Ordering::Relaxed) & 0xFFFF_FFFF) as u32;
        // Keep name strictly <= 26 chars (< macOS PSHM_NAMELEN 31-byte limit).
        let name = format!("/opl_r_{:x}_{:x}_{:x}", std::process::id(), slot_hint & 0xF, seq);
        let c_name = CString::new(name.clone()).map_err(|e| format!("invalid shm name: {e}"))?;
        unsafe {
            let _ = libc::shm_unlink(c_name.as_ptr());
            let fd = libc::shm_open(c_name.as_ptr(), libc::O_CREAT | libc::O_EXCL | libc::O_RDWR, 0o600);
            if fd < 0 {
                return Err(format!("shm_open({name}) failed: {}", std::io::Error::last_os_error()));
            }
            if libc::ftruncate(fd, total_bytes as libc::off_t) != 0 {
                let err = std::io::Error::last_os_error();
                let _ = libc::close(fd);
                let _ = libc::shm_unlink(c_name.as_ptr());
                return Err(format!("ftruncate({name}, {total_bytes}) failed: {err}"));
            }
            let mapped = libc::mmap(std::ptr::null_mut(), total_bytes, libc::PROT_READ | libc::PROT_WRITE, libc::MAP_SHARED, fd, 0);
            let mmap_err = std::io::Error::last_os_error();
            let _ = libc::close(fd);
            if mapped == libc::MAP_FAILED || mapped.is_null() {
                let _ = libc::shm_unlink(c_name.as_ptr());
                return Err(format!("mmap({name}, {total_bytes}) failed: {mmap_err}"));
            }
            Ok(Self { name, c_name, ptr: mapped as *mut u8, total_bytes, frame_bytes, slot_count, unlinked: AtomicBool::new(false) })
        }
    }

    pub fn name(&self) -> &str { &self.name }
    pub fn slot_count(&self) -> usize { self.slot_count }

    pub fn slot_slice(&self, slot_idx: usize) -> Result<&[u8], String> {
        if slot_idx >= self.slot_count {
            return Err(format!("SHM slot_idx {slot_idx} out of range (slots={})", self.slot_count));
        }
        unsafe { Ok(std::slice::from_raw_parts(self.ptr.add(slot_idx * self.frame_bytes), self.frame_bytes)) }
    }

    pub fn unlink_now(&self) {
        if !self.unlinked.swap(true, Ordering::SeqCst) {
            shm_unlink_cstr(&self.c_name);
        }
    }
}

#[cfg(unix)]
impl Drop for PosixShmRing {
    fn drop(&mut self) {
        self.unlink_now();
        if !self.ptr.is_null() && self.total_bytes > 0 {
            unsafe { let _ = libc::munmap(self.ptr as *mut libc::c_void, self.total_bytes); }
            self.ptr = std::ptr::null_mut();
        }
    }
}

/// Converts packed RGBA to BT.709 Limited-range NV12 via `yuvutils-rs` NEON/AVX2 SIMD kernels.
pub fn convert_rgba_to_nv12_bt709(rgba: &[u8], width: u32, height: u32, nv12_out: &mut [u8]) -> Result<(), String> {
    if width == 0 || height == 0 || width % 2 != 0 || height % 2 != 0 {
        return Err(format!("NV12 requires non-zero even dimensions, got {width}x{height}"));
    }
    let (w, h) = (width as usize, height as usize);
    let (rgba_len, y_len, uv_len) = (w * h * 4, w * h, w * (h / 2));
    if rgba.len() < rgba_len || nv12_out.len() < y_len + uv_len {
        return Err(format!("buffer size mismatch for rgba_to_nv12 ({} vs {}, {} vs {})", rgba.len(), rgba_len, nv12_out.len(), y_len + uv_len));
    }
    let (y_plane, uv_plane) = nv12_out[..y_len + uv_len].split_at_mut(y_len);
    let mut bi_planar = yuvutils_rs::YuvBiPlanarImageMut {
        y_plane: yuvutils_rs::BufferStoreMut::Borrowed(y_plane),
        y_stride: width,
        uv_plane: yuvutils_rs::BufferStoreMut::Borrowed(uv_plane),
        uv_stride: width,
        width,
        height,
    };
    yuvutils_rs::rgba_to_yuv_nv12(
        &mut bi_planar,
        &rgba[..rgba_len],
        width * 4,
        yuvutils_rs::YuvRange::Limited,
        yuvutils_rs::YuvStandardMatrix::Bt709,
        yuvutils_rs::YuvConversionMode::Professional,
    )
    .map_err(|e| format!("rgba_to_yuv_nv12 failed: {e:?}"))
}

fn encoder_args_for_nv12_input(encoder: &EncoderInfo) -> Vec<String> {
    let is_hw = encoder.name.ends_with("_videotoolbox") || encoder.name.ends_with("_nvenc");
    let mut out = Vec::with_capacity(encoder.args.len() + 8);
    let mut i = 0;
    while i < encoder.args.len() {
        let a = &encoder.args[i];
        if is_hw && a == "-pix_fmt" && encoder.args.get(i + 1).map(String::as_str) == Some("yuv420p") {
            out.extend(["-pix_fmt".into(), "nv12".into()]);
            i += 2;
            continue;
        }
        out.push(a.clone());
        i += 1;
    }
    for pair in BT709_ARGS.chunks_exact(2) {
        if !out.iter().any(|x| x == pair[0]) {
            out.extend([pair[0].into(), pair[1].into()]);
        }
    }
    out
}

/// Ensures spawned Unix process groups receive `SIGKILL` and tracked SHM names are unlinked on drop.
pub struct ProcessGroupKillGuard {
    pids: Vec<u32>,
    shm_names: Vec<CString>,
    disarmed: bool,
}

impl ProcessGroupKillGuard {
    pub fn new() -> Self { Self { pids: Vec::new(), shm_names: Vec::new(), disarmed: false } }
    pub fn track(&mut self, child: &Child) {
        if let Some(pid) = child.id() { self.pids.push(pid); }
    }
    pub fn track_shm_name(&mut self, name: &str) {
        if let Ok(cs) = CString::new(name) { self.shm_names.push(cs); }
    }
    pub fn disarm(&mut self) { self.disarmed = true; }
    pub fn unlink_all_shm(&self) {
        for cs in &self.shm_names { shm_unlink_cstr(cs); }
    }
    pub fn force_kill_all(&self) {
        self.unlink_all_shm();
        #[cfg(unix)]
        for &pid in &self.pids { kill_process_group(pid); }
    }
}

impl Drop for ProcessGroupKillGuard {
    fn drop(&mut self) {
        self.unlink_all_shm();
        if !self.disarmed { self.force_kill_all(); }
    }
}

fn configure_isolated_process_group(cmd: &mut Command) {
    cmd.kill_on_drop(true);
    #[cfg(unix)]
    cmd.process_group(0);
}

/// SSOT Rev 1.2 CPU core budget formula (clamped so small hosts never oversubscribe).
pub fn compute_workers_per_job(cpu_cores: usize, max_jobs: usize) -> usize {
    let eff = max_jobs.max(1);
    let min_w = (cpu_cores / eff).clamp(1, 2);
    (cpu_cores.saturating_sub(2) / eff).clamp(min_w, 6)
}

pub fn default_max_jobs_for_cores(cpu_cores: usize) -> usize {
    if cpu_cores >= 12 { 3 } else if cpu_cores >= 4 { 2 } else { 1 }
}

#[derive(Debug, Clone)]
pub enum PoolEndpoint {
    #[cfg(unix)]
    Unix(PathBuf),
    Tcp(u16),
}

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
    active_shm_name: Arc<std::sync::Mutex<Option<CString>>>,
    shm_supported: bool,
}

impl PoolProcess {
    fn kill_and_cleanup_sync(&mut self) {
        if let Ok(mut g) = self.active_shm_name.lock() {
            if let Some(cs) = g.take() { shm_unlink_cstr(&cs); }
        }
        self._stdin_keepalive.take();
        #[cfg(unix)]
        if let Some(pid) = self.pid { kill_process_group(pid); }
        let _ = self.child.start_kill();
        if let Some(ref sp) = self.socket_path { let _ = std::fs::remove_file(sp); }
    }
}

impl Drop for PoolProcess {
    fn drop(&mut self) { self.kill_and_cleanup_sync(); }
}

pub struct PoolSlotLease<'a> {
    pool: &'a SkiaPersistentPoolSet,
    pub slot_idx: usize,
    pub endpoint: PoolEndpoint,
    pub pid: Option<u32>,
    #[allow(dead_code)]
    pub shm_supported: bool,
    active_shm_name: Arc<std::sync::Mutex<Option<CString>>>,
    tainted: AtomicBool,
    _permit: OwnedSemaphorePermit,
}

impl<'a> PoolSlotLease<'a> {
    pub fn mark_tainted(&self) { self.tainted.store(true, Ordering::SeqCst); }
    pub fn mark_clean(&self) {
        if let Ok(mut g) = self.active_shm_name.lock() { *g = None; }
        self.tainted.store(false, Ordering::SeqCst);
    }
    pub fn set_active_shm_name(&self, name: Option<&str>) {
        if let Ok(mut g) = self.active_shm_name.lock() {
            *g = name.and_then(|s| CString::new(s).ok());
        }
    }
}

impl<'a> Drop for PoolSlotLease<'a> {
    fn drop(&mut self) {
        if let Ok(mut g) = self.active_shm_name.lock() {
            if let Some(cs) = g.take() { shm_unlink_cstr(&cs); }
        }
        if self.tainted.load(Ordering::SeqCst) {
            if let Ok(mut guard) = self.pool.slots[self.slot_idx].try_lock() {
                if let Some(mut proc_obj) = guard.take() { proc_obj.kill_and_cleanup_sync(); }
            }
        }
        if let Ok(mut idle) = self.pool.idle_indices.lock() { idle.push(self.slot_idx); }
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
    pub shm_nv12_v2: bool,
    pub manifest_sha256: Option<String>,
    pub hot_reloads: u64,
}

impl SkiaPersistentPoolSet {
    pub fn new(workbench_dir: PathBuf, node_bin: String, process_count: usize, workers_per_process: usize, enabled: bool) -> Self {
        let p_count = process_count.clamp(1, 8);
        let wpp = workers_per_process.clamp(1, 12);
        let slots = (0..p_count).map(|_| Arc::new(Mutex::new(None))).collect();
        let idle = (0..p_count).rev().collect();
        Self { workbench_dir, node_bin, process_count: p_count, workers_per_process: wpp, enabled, hot_reloads: AtomicU64::new(0), slots, idle_indices: std::sync::Mutex::new(idle), slot_sem: Arc::new(Semaphore::new(p_count)) }
    }

    pub fn is_enabled(&self) -> bool { self.enabled }

    pub async fn status(&self) -> SkiaPoolHealth {
        let reloads = self.hot_reloads.load(Ordering::Relaxed);
        let shm_active = cfg!(unix) && !is_shm_nv12_disabled();
        let default_transport = if shm_active { "shm_nv12_v2" } else if cfg!(unix) { "raw_rgba_stream" } else { "tcp_shm" }.to_string();
        if !self.enabled {
            return SkiaPoolHealth { enabled: false, warm: false, processes: self.process_count, warm_processes: 0, workers_per_process: self.workers_per_process, workers: 0, transport: default_transport, shm_nv12_v2: false, manifest_sha256: None, hot_reloads: reloads };
        }
        let (mut warm_procs, mut warm_workers, mut any_shm_v2) = (0usize, 0usize, false);
        let mut manifest_sha: Option<String> = None;
        for slot in &self.slots {
            match slot.try_lock() {
                Ok(mut guard) => {
                    if let Some(p) = guard.as_mut() {
                        if let Ok(None) = p.child.try_wait() {
                            warm_procs += 1;
                            warm_workers += p.warm_workers;
                            any_shm_v2 |= p.shm_supported && shm_active;
                            if manifest_sha.is_none() { manifest_sha = Some(p.manifest_sha256.clone()); }
                        } else {
                            *guard = None;
                        }
                    }
                }
                Err(_) => {
                    warm_procs += 1;
                    warm_workers += self.workers_per_process;
                    any_shm_v2 |= shm_active;
                }
            }
        }
        SkiaPoolHealth {
            enabled: true, warm: warm_procs > 0, processes: self.process_count, warm_processes: warm_procs,
            workers_per_process: self.workers_per_process, workers: warm_workers,
            transport: if any_shm_v2 { "shm_nv12_v2".into() } else { default_transport },
            shm_nv12_v2: any_shm_v2, manifest_sha256: manifest_sha, hot_reloads: reloads,
        }
    }

    async fn ensure_slot_warm(&self, slot_idx: usize, expected_sha: &str) -> Result<(PoolEndpoint, Option<u32>, Arc<std::sync::Mutex<Option<CString>>>, bool), String> {
        if !self.enabled { return Err("skia_pool_disabled".into()); }
        let mut guard = self.slots[slot_idx].lock().await;
        if let Some(existing) = guard.as_mut() {
            if let Ok(None) = existing.child.try_wait() {
                if expected_sha.is_empty() || existing.manifest_sha256 == expected_sha {
                    return Ok((existing.endpoint.clone(), existing.pid, Arc::clone(&existing.active_shm_name), existing.shm_supported));
                }
                existing.kill_and_cleanup_sync();
                let _ = existing.child.wait().await;
                self.hot_reloads.fetch_add(1, Ordering::Relaxed);
            }
            *guard = None;
        }
        let script = self.workbench_dir.join("scripts/skia_persistent_pool.mjs");
        if !script.is_file() { return Err(format!("missing skia_persistent_pool.mjs at {}", script.display())); }

        let parent_pid = std::process::id();
        #[cfg(unix)]
        let sock_path = Some(PathBuf::from(format!("/tmp/opl_skia_slot_{parent_pid}_{slot_idx}.sock")));
        #[cfg(not(unix))]
        let sock_path: Option<PathBuf> = None;
        if let Some(ref sp) = sock_path { let _ = std::fs::remove_file(sp); }

        let mut cmd = Command::new(&self.node_bin);
        cmd.arg(&script).args(["--workers", &self.workers_per_process.to_string(), "--parent-pid", &parent_pid.to_string()]);
        if let Some(ref sp) = sock_path { cmd.arg("--socket").arg(sp); }
        cmd.env("RAYON_NUM_THREADS", "1").stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
        configure_isolated_process_group(&mut cmd);

        let mut child = cmd.spawn().map_err(|e| format!("spawn skia_persistent_pool#{slot_idx} failed: {e}"))?;
        let stdin_keepalive = child.stdin.take();
        let mut reader = BufReader::new(child.stdout.take().ok_or("skia pool stdout missing")?);
        let mut line = String::new();
        match tokio::time::timeout(Duration::from_secs(20), reader.read_line(&mut line)).await {
            Ok(Ok(n)) if n > 0 => {
                let doc: serde_json::Value = serde_json::from_str(line.trim()).map_err(|e| format!("invalid skia pool ready JSON: {e}"))?;
                if doc["event"].as_str() != Some("skia_pool_listening") {
                    return Err(format!("unexpected skia pool event: {doc}"));
                }
                let endpoint = if let Some(sp_str) = doc["socket"].as_str() {
                    #[cfg(unix)] { PoolEndpoint::Unix(PathBuf::from(sp_str)) }
                    #[cfg(not(unix))] { return Err(format!("unix socket unsupported: {sp_str}")); }
                } else {
                    PoolEndpoint::Tcp(doc["port"].as_u64().ok_or("missing port/socket in skia pool ready")? as u16)
                };
                let warm = doc["warm_workers"].as_u64().unwrap_or(self.workers_per_process as u64) as usize;
                let shm_supported = doc["shm_nv12_v2"].as_bool().unwrap_or(false);
                tokio::spawn(async move {
                    let mut sink = String::new();
                    while matches!(reader.read_line(&mut sink).await, Ok(k) if k > 0) { sink.clear(); }
                });
                let pid = child.id();
                let active_shm_name = Arc::new(std::sync::Mutex::new(None));
                *guard = Some(PoolProcess {
                    child, _stdin_keepalive: stdin_keepalive, endpoint: endpoint.clone(), socket_path: sock_path,
                    warm_workers: warm, manifest_sha256: expected_sha.to_string(), pid,
                    active_shm_name: Arc::clone(&active_shm_name), shm_supported,
                });
                Ok((endpoint, pid, active_shm_name, shm_supported))
            }
            _ => {
                drop(stdin_keepalive);
                let _ = child.kill().await;
                if let Some(ref sp) = sock_path { let _ = std::fs::remove_file(sp); }
                Err(format!("skia_persistent_pool#{slot_idx} init timed out"))
            }
        }
    }

    pub async fn warm_all(&self, expected_sha: &str) {
        if !self.enabled { return; }
        for i in 0..self.process_count {
            let _ = self.ensure_slot_warm(i, expected_sha).await;
        }
    }

    pub async fn acquire_slot(&self, expected_sha: &str) -> Result<PoolSlotLease<'_>, String> {
        if !self.enabled { return Err("skia_pool_disabled".into()); }
        let permit = self.slot_sem.clone().acquire_owned().await.map_err(|_| "skia_pool_closed".to_string())?;
        let slot_idx = self.idle_indices.lock().map_err(|_| "skia_pool_lock_poisoned".to_string())?.pop().ok_or("skia_pool_no_slot")?;
        struct SlotReturnGuard<'a> { pool: &'a SkiaPersistentPoolSet, slot_idx: usize, disarmed: bool }
        impl Drop for SlotReturnGuard<'_> {
            fn drop(&mut self) {
                if !self.disarmed {
                    if let Ok(mut idle) = self.pool.idle_indices.lock() { idle.push(self.slot_idx); }
                }
            }
        }
        let mut rg = SlotReturnGuard { pool: self, slot_idx, disarmed: false };
        let (endpoint, pid, active_shm_name, shm_supported) = self.ensure_slot_warm(slot_idx, expected_sha).await?;
        rg.disarmed = true;
        Ok(PoolSlotLease { pool: self, slot_idx, endpoint, pid, shm_supported, active_shm_name, tainted: AtomicBool::new(true), _permit: permit })
    }

    pub async fn shutdown_all(&self) {
        for slot in &self.slots {
            if let Some(mut proc_obj) = slot.lock().await.take() {
                proc_obj.kill_and_cleanup_sync();
                let _ = tokio::time::timeout(Duration::from_secs(2), proc_obj.child.wait()).await;
            }
        }
    }
}

impl Drop for SkiaPersistentPoolSet {
    fn drop(&mut self) {
        for slot in &self.slots {
            if let Ok(mut g) = slot.try_lock() {
                if let Some(mut p) = g.take() { p.kill_and_cleanup_sync(); }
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
    pub transport_protocol: String,
    pub pixel_format_in: String,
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

fn push_pairs(args: &mut Vec<String>, pairs: &[(&str, &str)]) {
    for &(k, v) in pairs { args.extend([k.to_string(), v.to_string()]); }
}

fn probe_encoder_list(candidates: Vec<EncoderInfo>, width: u32, height: u32, fps: u32) -> Option<EncoderInfo> {
    let sz = format!("{width}x{height}");
    let fps_s = fps.to_string();
    let frame = vec![0u8; (width as usize) * (height as usize) * 4];
    for cand in candidates {
        let mut args: Vec<String> = ["-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", &sz, "-r", &fps_s, "-i", "pipe:0", "-frames:v", "1"]
            .into_iter().map(String::from).collect();
        args.extend(cand.args.clone());
        args.extend(["-f".into(), "null".into(), "-".into()]);
        if let Ok(mut child) = std::process::Command::new("ffmpeg").args(&args).stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null()).spawn() {
            if let Some(mut stdin) = child.stdin.take() {
                use std::io::Write;
                let _ = stdin.write_all(&frame);
            }
            if matches!(child.wait(), Ok(st) if st.success()) { return Some(cand); }
        }
    }
    None
}

fn build_encoder_info(name: &str, extra: &[(&str, &str)], tag: (&str, &str), maxrate: &str, bufsize: &str, gop: &str, with_color: bool, with_rc: bool) -> EncoderInfo {
    let mut args = vec!["-c:v".into(), name.into()];
    push_pairs(&mut args, extra);
    if with_rc { push_pairs(&mut args, &[("-maxrate", maxrate), ("-bufsize", bufsize)]); }
    push_pairs(&mut args, &[("-g", gop), tag, ("-pix_fmt", "yuv420p")]);
    if with_color { push_pairs(&mut args, &[("-color_range", "tv"), ("-colorspace", "bt709"), ("-color_primaries", "bt709"), ("-color_trc", "bt709")]); }
    EncoderInfo { name: name.into(), args }
}

pub fn detect_best_encoder(codec: &str, width: u32, height: u32, fps: u32) -> EncoderInfo {
    let enc_out = std::process::Command::new("ffmpeg").args(["-hide_banner", "-encoders"]).output()
        .map(|o| String::from_utf8_lossy(&o.stdout).into_owned()).unwrap_or_default();
    let is_hevc = codec.eq_ignore_ascii_case("hevc") || codec.eq_ignore_ascii_case("h265");
    let (pfx, sw, sw_crf, tag, def_max, def_buf, vt_keys, vt_def, nv_keys, nv_def) = if is_hevc {
        ("hevc", "libx265", "23", ("-tag:v", "hvc1"), "2200k", "4400k", ("vt_hevc_quality", "vt_quality"), "62", ("nvenc_hevc_cq", "nvenc_cq"), "23")
    } else {
        ("h264", "libx264", "21", ("-profile:v", "high"), "2800k", "5600k", ("vt_quality", "vt_quality"), "60", ("nvenc_cq", "nvenc_cq"), "22")
    };
    let maxrate = renderd_setting(&format!("{pfx}_maxrate")).unwrap_or_else(|| def_max.into());
    let bufsize = renderd_setting(&format!("{pfx}_bufsize")).unwrap_or_else(|| def_buf.into());
    let gop = renderd_setting("video_gop").unwrap_or_else(|| (fps * 2).max(24).to_string());
    let mut cands = Vec::new();
    let vt_name = format!("{pfx}_videotoolbox");
    if cfg!(target_os = "macos") && enc_out.contains(&vt_name) {
        let q = renderd_setting(vt_keys.0).or_else(|| renderd_setting(vt_keys.1)).unwrap_or_else(|| vt_def.into());
        cands.push(build_encoder_info(&vt_name, &[("-q:v", &q)], tag, &maxrate, &bufsize, &gop, true, true));
        cands.push(build_encoder_info(&vt_name, &[("-q:v", &q)], tag, &maxrate, &bufsize, &gop, false, false));
    }
    let nv_name = format!("{pfx}_nvenc");
    if enc_out.contains(&nv_name) {
        let preset = renderd_setting("nvenc_preset").unwrap_or_else(|| "p4".into());
        let cq = renderd_setting(nv_keys.0).or_else(|| renderd_setting(nv_keys.1)).unwrap_or_else(|| nv_def.into());
        cands.push(build_encoder_info(&nv_name, &[("-preset", &preset), ("-tune", "hq"), ("-rc", "vbr"), ("-cq", &cq), ("-b:v", "0"), ("-spatial-aq", "1")], tag, &maxrate, &bufsize, &gop, true, true));
    }
    probe_encoder_list(cands, width, height, fps).unwrap_or_else(|| {
        build_encoder_info(sw, &[("-preset", "fast"), ("-crf", sw_crf)], if is_hevc { tag } else { ("-pix_fmt", "yuv420p") }, &maxrate, &bufsize, &gop, false, true)
    })
}

fn probe_audio(audio_path: &Path) -> Result<(f64, String), String> {
    let out = std::process::Command::new("ffprobe").args(["-v", "error", "-show_format", "-show_streams", "-of", "json"]).arg(audio_path).output()
        .map_err(|e| format!("ffprobe 失败: {e}"))?;
    if !out.status.success() {
        return Err(format!("ffprobe 非零退出: {}", String::from_utf8_lossy(&out.stderr)));
    }
    let val: serde_json::Value = serde_json::from_slice(&out.stdout).map_err(|e| format!("ffprobe JSON 解析失败: {e}"))?;
    let duration = val["format"]["duration"].as_str().and_then(|s| s.parse::<f64>().ok()).or_else(|| val["format"]["duration"].as_f64()).ok_or("无法读取音频时长")?;
    let codec = val["streams"].as_array().and_then(|arr| arr.iter().find(|s| s["codec_type"] == "audio")).and_then(|s| s["codec_name"].as_str()).unwrap_or("pcm").to_string();
    Ok((duration, codec))
}

pub async fn run_render_job_with_watchdog(
    workbench_dir: &Path, node_bin: &str, encoder: &EncoderInfo, cfg: &RenderConfig,
    budgeted_workers_per_job: usize, skia_pool: Option<&SkiaPersistentPoolSet>, workbench_manifest_sha: &str, timeout_dur: Duration,
) -> Result<RenderReceipt, String> {
    match tokio::time::timeout(timeout_dur, run_render_job_inner(workbench_dir, node_bin, encoder, cfg, budgeted_workers_per_job, skia_pool, workbench_manifest_sha)).await {
        Ok(res) => res,
        Err(_) => Err(format!("render_job_timeout: exceeded {:.1}s watchdog deadline (process group SIGKILL reaped)", timeout_dur.as_secs_f64())),
    }
}

#[allow(dead_code)]
pub async fn run_render_job(workbench_dir: &Path, node_bin: &str, encoder: &EncoderInfo, cfg: &RenderConfig) -> Result<RenderReceipt, String> {
    let cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(8);
    let workers = compute_workers_per_job(cores, default_max_jobs_for_cores(cores));
    let timeout_secs: u64 = renderd_setting("renderd_job_timeout_secs").and_then(|s| s.parse().ok()).unwrap_or(300);
    run_render_job_with_watchdog(workbench_dir, node_bin, encoder, cfg, workers, None, "", Duration::from_secs(timeout_secs.max(1))).await
}

fn spawn_drain_task(mut stderr: tokio::process::ChildStderr) -> tokio::task::JoinHandle<String> {
    tokio::spawn(async move {
        let mut s = String::new();
        let _ = stderr.read_to_string(&mut s).await;
        s
    })
}

fn spawn_ffmpeg_muxer(
    cfg: &RenderConfig, encoder: &EncoderInfo, audio_codec: &str, duration: f64,
    fps: u32, width: u32, height: u32, use_nv12_input: bool, temp_mp4: &Path, pg_guard: &mut ProcessGroupKillGuard,
) -> Result<(Child, ChildStdin, tokio::task::JoinHandle<String>), String> {
    let mut ff_cmd = Command::new("ffmpeg");
    ff_cmd.args(["-v", "error", "-y"]);
    if use_nv12_input { ff_cmd.args(BT709_ARGS).args(["-f", "rawvideo", "-pix_fmt", "nv12"]); } else { ff_cmd.args(["-f", "rawvideo", "-pix_fmt", "rgba"]); }
    ff_cmd.args(["-s", &format!("{width}x{height}"), "-r", &fps.to_string(), "-i", "pipe:0", "-i"]).arg(&cfg.audio);
    ff_cmd.args(["-map", "0:v:0", "-map", "1:a:0", "-t", &duration.to_string()]);
    if cfg.alpha {
        ff_cmd.args(["-c:v", "qtrle", "-pix_fmt", "argb"]);
    } else if use_nv12_input {
        ff_cmd.args(encoder_args_for_nv12_input(encoder));
    } else {
        ff_cmd.args(&encoder.args);
    }
    if audio_codec == "aac" { ff_cmd.args(["-c:a", "copy"]); } else { ff_cmd.args(["-c:a", "aac", "-b:a", "192k"]); }
    ff_cmd.args(["-movflags", "+faststart"]).arg(temp_mp4).stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped());
    configure_isolated_process_group(&mut ff_cmd);
    let mut ffmpeg = ff_cmd.spawn().map_err(|e| format!("启动 FFmpeg 失败: {e}"))?;
    pg_guard.track(&ffmpeg);
    let ff_stdin = ffmpeg.stdin.take().ok_or("ffmpeg stdin missing")?;
    let ff_err = spawn_drain_task(ffmpeg.stderr.take().ok_or("ffmpeg stderr missing")?);
    Ok((ffmpeg, ff_stdin, ff_err))
}

#[cfg(unix)]
async fn try_open_shm_pool<'a>(
    skia_pool: &'a SkiaPersistentPoolSet, workbench_sha: &str, stream_cfg: &mut serde_json::Value,
    frame_bytes: usize, pg_guard: &mut ProcessGroupKillGuard,
) -> Option<(PoolSlotLease<'a>, Box<dyn AsyncBidirectional>, PosixShmRing)> {
    let lease = skia_pool.acquire_slot(workbench_sha).await.ok()?;
    if !matches!(lease.endpoint, PoolEndpoint::Unix(_)) {
        lease.mark_tainted();
        return None;
    }
    let ring = match PosixShmRing::create(lease.slot_idx, frame_bytes) {
        Ok(r) => r,
        Err(_) => { lease.mark_tainted(); return None; }
    };
    pg_guard.track_shm_name(ring.name());
    lease.set_active_shm_name(Some(ring.name()));
    if let Some(obj) = stream_cfg.as_object_mut() {
        obj.insert("shm_protocol".into(), serde_json::json!("shm_nv12_v2"));
        obj.insert("shm_name".into(), serde_json::json!(ring.name()));
        obj.insert("shm_slots".into(), serde_json::json!(ring.slot_count()));
    }
    let sp = match &lease.endpoint { PoolEndpoint::Unix(p) => p, _ => unreachable!() };
    let Ok(mut sock) = UnixStream::connect(sp).await else { lease.mark_tainted(); return None; };
    let mut payload = serde_json::to_vec(stream_cfg).ok()?;
    payload.push(b'\n');
    let mut hs = [0u8; 16];
    let hs_ok = sock.write_all(&payload).await.is_ok()
        && sock.read_exact(&mut hs).await.is_ok()
        && u32::from_le_bytes(hs[0..4].try_into().unwrap()) == SHM_CONTROL_MAGIC
        && u32::from_le_bytes(hs[4..8].try_into().unwrap()) == SHM_HANDSHAKE_SLOT
        && u32::from_le_bytes(hs[12..16].try_into().unwrap()) == 1;
    if !hs_ok {
        lease.set_active_shm_name(None);
        lease.mark_tainted();
        return None;
    }
    // Both Rust and Node have mmap'd the segment; unlink POSIX SHM name immediately (0 leaks on SIGKILL).
    ring.unlink_now();
    lease.set_active_shm_name(None);
    Some((lease, Box::new(sock), ring))
}

#[cfg(unix)]
async fn pump_shm_nv12_frames(
    mut sock: Box<dyn AsyncBidirectional>, shm_ring: PosixShmRing, ff_stdin: ChildStdin,
    frames: usize, width: u32, height: u32, capture_grid: bool, qa_acc: &mut Qa50Accumulator,
) -> (Result<(), String>, usize, f64) {
    let nv12_bytes = (width as usize) * (height as usize) * 3 / 2;
    let (free_tx, mut free_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(4);
    let (ready_tx, mut ready_rx) = tokio::sync::mpsc::channel::<(usize, Vec<u8>)>(4);
    for _ in 0..4 { let _ = free_tx.try_send(vec![0u8; nv12_bytes]); }
    let mut writer_stdin = ff_stdin;
    let writer_task = tokio::spawn(async move {
        let mut written = 0usize;
        while let Some((fid, buf)) = ready_rx.recv().await {
            writer_stdin.write_all(&buf).await.map_err(|e| format!("写入 FFmpeg NV12 管道失败 (frame={fid}): {e}"))?;
            written += 1;
            let _ = free_tx.send(buf).await;
        }
        Ok::<(usize, ChildStdin), String>((written, writer_stdin))
    });
    let mut qa_ms = 0.0;
    let consume_res: Result<(), String> = async {
        let mut ctrl = [0u8; 16];
        for done in 0..frames {
            sock.read_exact(&mut ctrl).await.map_err(|e| format!("读取 SHM 控制帧失败 (done={done}/{frames}): {e}"))?;
            let magic = u32::from_le_bytes(ctrl[0..4].try_into().unwrap());
            if magic != SHM_CONTROL_MAGIC { return Err(format!("非法 SHM 控制帧 magic: 0x{magic:08x}")); }
            let slot_idx = u32::from_le_bytes(ctrl[4..8].try_into().unwrap());
            let frame_id = u32::from_le_bytes(ctrl[8..12].try_into().unwrap()) as usize;
            let mut nv12_buf = free_rx.recv().await.ok_or("FFmpeg NV12 写入通道提前关闭")?;
            {
                let rgba_slot = shm_ring.slot_slice(slot_idx as usize)?;
                if qa_acc.plan().needs_frame(frame_id) {
                    let tq = Instant::now();
                    qa_acc.ingest_rgba_frame(frame_id, rgba_slot, capture_grid);
                    qa_ms += tq.elapsed().as_secs_f64() * 1000.0;
                }
                convert_rgba_to_nv12_bt709(rgba_slot, width, height, &mut nv12_buf)?;
            }
            sock.write_all(&slot_idx.to_le_bytes()).await.map_err(|e| format!("发送 SHM 槽位释放 ACK 失败 (frame={frame_id}): {e}"))?;
            ready_tx.send((frame_id, nv12_buf)).await.map_err(|_| "FFmpeg NV12 写入队列已关闭".to_string())?;
        }
        Ok(())
    }.await;
    drop(ready_tx);
    drop(shm_ring);
    match writer_task.await {
        Ok(Ok((written, s))) => {
            drop(s);
            let res = match consume_res {
                Ok(()) if written == frames => Ok(()),
                Err(e) => Err(e),
                Ok(()) => Err(format!("SHM NV12 帧数不完整 ({written}/{frames})")),
            };
            (res, written, qa_ms)
        }
        Ok(Err(we)) => (Err(we), 0, qa_ms),
        Err(je) => (Err(format!("FFmpeg NV12 写任务异常: {je}")), 0, qa_ms),
    }
}

async fn pump_raw_rgba_frames(
    mut prod_stdout: tokio::process::ChildStdout, mut ff_stdin: ChildStdin,
    frames: usize, frame_bytes: usize, clip_mode: bool, capture_grid: bool, qa_acc: &mut Qa50Accumulator,
) -> (Result<(), String>, usize, f64) {
    let (free_tx, mut free_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(4);
    let (ready_tx, mut ready_rx) = tokio::sync::mpsc::channel::<(usize, Vec<u8>)>(4);
    for _ in 0..4 { let _ = free_tx.try_send(vec![0u8; frame_bytes]); }
    let reader_task = tokio::spawn(async move {
        let mut hdr = [0u8; 4];
        for done in 0..frames {
            let Some(mut buf) = free_rx.recv().await else { break; };
            let fid = if clip_mode {
                done
            } else {
                prod_stdout.read_exact(&mut hdr).await.map_err(|e| format!("读取帧头失败 (done={done}/{frames}): {e}"))?;
                u32::from_le_bytes(hdr) as usize
            };
            prod_stdout.read_exact(&mut buf).await.map_err(|e| format!("读取帧像素失败 (frame={fid}): {e}"))?;
            ready_tx.send((fid, buf)).await.map_err(|_| "帧写管道提前关闭".to_string())?;
        }
        Ok::<usize, String>(frames)
    });
    let (mut written, mut qa_ms) = (0usize, 0.0);
    let write_res: Result<(), String> = async {
        while let Some((fid, buf)) = ready_rx.recv().await {
            if qa_acc.plan().needs_frame(fid) {
                let tq = Instant::now();
                qa_acc.ingest_rgba_frame(fid, &buf, capture_grid);
                qa_ms += tq.elapsed().as_secs_f64() * 1000.0;
            }
            ff_stdin.write_all(&buf).await.map_err(|e| format!("写入 FFmpeg 管道失败 (frame={fid}): {e}"))?;
            written += 1;
            let _ = free_tx.send(buf).await;
        }
        Ok(())
    }.await;
    drop(ready_rx); drop(free_tx); drop(ff_stdin);
    let read_res = reader_task.await.unwrap_or_else(|e| Err(format!("读帧任务异常中止: {e}")));
    let res = match (write_res, read_res) {
        (Ok(()), Ok(_)) if written == frames => Ok(()),
        (Err(we), _) => Err(we),
        (_, Err(re)) => Err(re),
        (Ok(()), Ok(_)) => Err(format!("帧数不完整 ({written}/{frames})")),
    };
    (res, written, qa_ms)
}

async fn run_render_job_inner(
    workbench_dir: &Path, node_bin: &str, encoder: &EncoderInfo, cfg: &RenderConfig,
    budgeted_workers_per_job: usize, skia_pool: Option<&SkiaPersistentPoolSet>, workbench_manifest_sha: &str,
) -> Result<RenderReceipt, String> {
    let t0 = Instant::now();
    let mut pg_guard = ProcessGroupKillGuard::new();

    if let Some(hang_ms) = cfg.simulate_hang_ms.filter(|&ms| ms > 0) {
        #[cfg(unix)]
        let _sim_shm = PosixShmRing::create(0, 64 * 1024).ok().inspect(|r| pg_guard.track_shm_name(r.name()));
        let mut hang_cmd = Command::new("/bin/sh");
        hang_cmd.args(["-c", "sleep 600 & wait"]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
        configure_isolated_process_group(&mut hang_cmd);
        let mut hc = hang_cmd.spawn().map_err(|e| format!("failed to spawn simulated hung child: {e}"))?;
        pg_guard.track(&hc);
        tokio::time::sleep(Duration::from_millis(hang_ms)).await;
        let _ = hc.kill().await;
    }

    let (duration, audio_codec) = probe_audio(&cfg.audio)?;
    if !(duration > 0.0 && duration.is_finite()) { return Err("音频时长无效".into()); }
    let (fps, width, height) = (cfg.fps.max(1), cfg.width, cfg.height);
    let frames = ((duration * fps as f64).ceil() as usize).max(1);
    let frame_bytes = (width as usize) * (height as usize) * 4;

    let target_engine_id = cfg.engine_id.as_deref().map(str::trim).filter(|s| !s.is_empty()).unwrap_or(DEFAULT_ENGINE_ID);
    let plugin = EngineRegistry::discover(workbench_dir, node_bin).get(target_engine_id).cloned()
        .ok_or_else(|| format!("unknown_engine: {target_engine_id}"))?;
    if !plugin.available {
        return Err(format!("engine_unavailable: {target_engine_id} missing capabilities: {:?}", plugin.missing_capabilities));
    }
    let (engine_semver, engine_protocol) = (plugin.manifest.semver.clone(), plugin.manifest.protocol.clone());
    let qa_profile = cfg.qa_profile.clone().unwrap_or_else(|| if cfg.alpha { QaProfile::transparent_overlay_default() } else { plugin.qa_profile.clone() });
    let time_offset_sec = cfg.time_offset_sec.unwrap_or(0.0);

    let score_path = cfg.project_root.join("score.json");
    let score_doc: ScoreDoc = std::fs::read_to_string(&score_path).ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or(ScoreDoc { duration, _fps: Some(fps), shots: Vec::new() });
    let mut qa_acc = Qa50Accumulator::new(QaSamplePlan::from_score_window(&score_doc, fps, frames, time_offset_sec, duration), width as usize, height as usize, qa_profile);

    if let Some(parent) = cfg.output.parent() { std::fs::create_dir_all(parent).map_err(|e| format!("创建输出目录失败: {e}"))?; }
    let out_ext = if cfg.alpha { "mov" } else { "mp4" };
    let uid = uuid::Uuid::new_v4().simple();
    let temp_mp4 = cfg.output.with_extension(format!("renderd.{uid}.{out_ext}"));
    let temp_clip = cfg.output.with_extension(format!("clip.{uid}.{out_ext}"));
    let cfg_tmp = cfg.output.with_extension(format!("stream.{uid}.json"));

    let workers = cfg.skia_workers.filter(|&n| n >= 1).map(|n| n.min(12))
        .or_else(|| renderd_setting("skia_workers").and_then(|s| s.trim().parse::<usize>().ok()).filter(|&n| n >= 1).map(|n| n.min(12)))
        .unwrap_or_else(|| budgeted_workers_per_job.clamp(2, 6));
    let skia_gpu_eff = cfg.skia_gpu || renderd_setting("skia_gpu").as_deref() == Some("1");

    let mut stream_cfg = serde_json::json!({
        "project_root": cfg.project_root, "project_dir": cfg.project_root,
        "film_bundle": cfg.film_bundle.as_deref().unwrap_or("dist/film.js"),
        "width": width, "height": height, "fps": fps, "frames": frames, "duration": duration,
        "clean": cfg.clean, "alpha": cfg.alpha, "time_offset_sec": time_offset_sec,
        "theme_tokens": cfg.theme_tokens.clone(), "skia_workers": workers, "skia_gpu": skia_gpu_eff,
        "engine_id": target_engine_id, "engine_params": cfg.engine_params.clone().unwrap_or_else(|| serde_json::json!({})),
        "workbench_dir": workbench_dir, "engine_dir": plugin.engine_dir,
        "score_path": score_path.is_file().then_some(score_path.clone()),
        "output_dir": cfg.output.parent().map(Path::to_path_buf),
    });
    if engine_protocol == "clip_render" {
        if let Some(obj) = stream_cfg.as_object_mut() { obj.insert("clip_out".into(), serde_json::json!(temp_clip)); }
    }

    let force_isolated = cfg.isolated_subprocess || renderd_setting("renderd_isolated_subprocess").as_deref() == Some("1");
    let can_use_warm_pool = plugin.manifest.uses_skia_warm_pool && engine_protocol == "raw_rgba_stream"
        && target_engine_id == DEFAULT_ENGINE_ID && !force_isolated && cfg!(unix) && !cfg.alpha
        && width % 2 == 0 && height % 2 == 0 && !is_shm_nv12_disabled();

    #[cfg(unix)]
    let shm_session = if can_use_warm_pool {
        if let Some(pool) = skia_pool.filter(|p| p.is_enabled()) {
            try_open_shm_pool(pool, workbench_manifest_sha, &mut stream_cfg, frame_bytes, &mut pg_guard).await
        } else { None }
    } else { None };
    #[cfg(unix)]
    let use_shm_nv12_v2 = shm_session.is_some();
    #[cfg(not(unix))]
    let use_shm_nv12_v2 = false;

    let (mut ffmpeg, ff_stdin, ff_err_task) = spawn_ffmpeg_muxer(cfg, encoder, &audio_codec, duration, fps, width, height, use_shm_nv12_v2, &temp_mp4, &mut pg_guard)?;

    let mut subprocess_pid: Option<u32>;
    let mut oneshot_producer: Option<Child> = None;
    let mut oneshot_err_task = None;

    #[cfg(unix)]
    let (pool_lease, loop_res, frames_written, qa_total_ms) = if let Some((lease, sock, ring)) = shm_session {
        subprocess_pid = lease.pid;
        let (res, written, qms) = pump_shm_nv12_frames(sock, ring, ff_stdin, frames, width, height, cfg.qa_grid_out.is_some(), &mut qa_acc).await;
        (Some(lease), res, written, qms)
    } else {
        if let Some(obj) = stream_cfg.as_object_mut() {
            for k in ["shm_protocol", "shm_name", "shm_slots"] { obj.remove(k); }
        }
        std::fs::write(&cfg_tmp, serde_json::to_vec(&stream_cfg).unwrap()).map_err(|e| format!("写入 stream 配置失败: {e}"))?;
        let resolved_cmd = EngineRegistry::resolve_command(&plugin, workbench_dir, node_bin, &cfg_tmp)?;
        let (producer, p_out, clip_mode) = if engine_protocol == "clip_render" {
            let mut cc = Command::new(&resolved_cmd[0]);
            if resolved_cmd.len() > 1 { cc.args(&resolved_cmd[1..]); }
            cc.env("RAYON_NUM_THREADS", "1").stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
            configure_isolated_process_group(&mut cc);
            let mut clip_child = cc.spawn().map_err(|e| format!("启动 clip_render 引擎 {target_engine_id} 失败: {e}"))?;
            subprocess_pid = clip_child.id();
            pg_guard.track(&clip_child);
            let mut c_out = clip_child.stdout.take().ok_or("clip stdout missing")?;
            let out_d = tokio::spawn(async move { let mut s = String::new(); let _ = c_out.read_to_string(&mut s).await; s });
            let err_d = spawn_drain_task(clip_child.stderr.take().ok_or("clip stderr missing")?);
            let st = clip_child.wait().await.map_err(|e| format!("等待 clip_render 引擎 {target_engine_id} 失败: {e}"))?;
            let (co, ce) = (out_d.await.unwrap_or_default(), err_d.await.unwrap_or_default());
            if !st.success() || !temp_clip.is_file() {
                let _ = ffmpeg.kill().await;
                for f in [&temp_mp4, &temp_clip, &cfg_tmp] { let _ = std::fs::remove_file(f); }
                return Err(format!("clip_render 引擎 {target_engine_id} 失败 ({st}): stderr={} stdout={}", ce.trim().chars().take(1200).collect::<String>(), co.trim().chars().take(600).collect::<String>()));
            }
            let vf = if cfg.alpha {
                format!("format=rgba,scale={width}:{height}:flags=lanczos,fps={fps},tpad=stop_mode=clone:stop_duration=2,format=rgba")
            } else {
                format!("scale={width}:{height}:flags=lanczos,fps={fps},tpad=stop_mode=clone:stop_duration=2")
            };
            let mut dc = Command::new("ffmpeg");
            dc.args(["-v", "error", "-i"]).arg(&temp_clip).args(["-vf", &vf, "-frames:v", &frames.to_string(), "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"])
                .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
            configure_isolated_process_group(&mut dc);
            let mut dec = dc.spawn().map_err(|e| format!("启动 clip 解码器失败: {e}"))?;
            pg_guard.track(&dec);
            oneshot_err_task = Some(spawn_drain_task(dec.stderr.take().ok_or("decoder stderr missing")?));
            let d_out = dec.stdout.take().ok_or("decoder stdout missing")?;
            (dec, d_out, true)
        } else if engine_protocol == "raw_rgba_stream" {
            let mut pc = Command::new(&resolved_cmd[0]);
            if resolved_cmd.len() > 1 { pc.args(&resolved_cmd[1..]); }
            pc.env("RAYON_NUM_THREADS", "1").stdout(Stdio::piped()).stderr(Stdio::piped());
            if should_enable_three_warm_pool(&target_engine_id, renderd_setting("three_warm_pool").as_deref()) && std::env::var("OPL_THREE_WARM_POOL").as_deref() != Ok("0") {
                pc.env("OPL_THREE_WARM_POOL", "1");
            }
            configure_isolated_process_group(&mut pc);
            let mut prod = pc.spawn().map_err(|e| format!("启动帧流引擎 {target_engine_id} 失败: {e}"))?;
            subprocess_pid = prod.id();
            pg_guard.track(&prod);
            oneshot_err_task = Some(spawn_drain_task(prod.stderr.take().ok_or("producer stderr missing")?));
            let p_out = prod.stdout.take().ok_or("producer stdout missing")?;
            (prod, p_out, false)
        } else {
            let _ = ffmpeg.kill().await;
            let _ = std::fs::remove_file(&temp_mp4);
            let _ = std::fs::remove_file(&cfg_tmp);
            return Err(format!("不支持的引擎协议: {engine_protocol}"));
        };
        oneshot_producer = Some(producer);
        let (res, written, qms) = pump_raw_rgba_frames(p_out, ff_stdin, frames, frame_bytes, clip_mode, cfg.qa_grid_out.is_some(), &mut qa_acc).await;
        (None, res, written, qms)
    };
    #[cfg(not(unix))]
    let (pool_lease, loop_res, frames_written, qa_total_ms): (Option<PoolSlotLease<'_>>, Result<(), String>, usize, f64) = (None, Err("non-unix pipeline unsupported".into()), 0, 0.0);

    if loop_res.is_err() {
        if let Some(ref lease) = pool_lease { lease.mark_tainted(); }
    }
    let _ = std::fs::remove_file(&cfg_tmp);
    let _ = std::fs::remove_file(&temp_clip);

    let mut prod_err = String::new();
    if let Some(mut producer) = oneshot_producer {
        if loop_res.is_err() { let _ = producer.kill().await; }
        let prod_status = producer.wait().await.map_err(|e| format!("等待 Skia 失败: {e}"))?;
        if let Some(t) = oneshot_err_task { prod_err = t.await.unwrap_or_default(); }
        if !prod_status.success() && loop_res.is_ok() {
            let _ = std::fs::remove_file(&temp_mp4);
            return Err(format!("Skia 帧流异常退出 ({prod_status}): {}", prod_err.trim()));
        }
    }
    if loop_res.is_err() { let _ = ffmpeg.kill().await; }
    let ff_status = ffmpeg.wait().await.map_err(|e| format!("等待 FFmpeg 失败: {e}"))?;
    let ff_err = ff_err_task.await.unwrap_or_default();
    if let Err(e) = loop_res {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("{e} | skia_err={} | ff_err={}", prod_err.trim(), ff_err.trim()));
    }
    if !ff_status.success() {
        if let Some(ref lease) = pool_lease { lease.mark_tainted(); }
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("FFmpeg 异常退出 ({ff_status}): {}", ff_err.trim()));
    }
    if let Some(ref lease) = pool_lease { lease.mark_clean(); }
    pg_guard.disarm();

    let tq_fin = Instant::now();
    let mut qa_final = qa_acc.finalize(cfg.qa_grid_out.as_deref(), qa_total_ms);
    qa_final.qa_compute_ms = ((qa_total_ms + tq_fin.elapsed().as_secs_f64() * 1000.0) * 1000.0).round() / 1000.0;
    if let Some(rp) = &cfg.qa_report_out {
        if let Some(parent) = rp.parent() { let _ = std::fs::create_dir_all(parent); }
        let _ = std::fs::write(rp, serde_json::to_vec_pretty(&qa_final).unwrap());
    }
    std::fs::rename(&temp_mp4, &cfg.output).map_err(|e| format!("原子落盘 MP4 失败: {e}"))?;
    let elapsed_sec = t0.elapsed().as_secs_f64();
    let warm_pool_used = use_shm_nv12_v2;
    Ok(RenderReceipt {
        status: "rendered".into(),
        render_engine: if warm_pool_used { "rust-opl-renderd+skia-warm-pool+shm-nv12-v2".into() } else if target_engine_id == DEFAULT_ENGINE_ID { "rust-opl-renderd+skia".into() } else { format!("rust-opl-renderd+{target_engine_id}") },
        engine_id: target_engine_id.to_string(),
        engine_semver,
        engine_protocol: engine_protocol.clone(),
        transport_protocol: if warm_pool_used { "shm_nv12_v2".into() } else { engine_protocol },
        pixel_format_in: if warm_pool_used && !cfg.alpha { "nv12".into() } else { "rgba".into() },
        video_encoder: if cfg.alpha { "qtrle".into() } else { encoder.name.clone() },
        skia_workers_used: workers, skia_gpu_used: skia_gpu_eff, skia_warm_pool_used: warm_pool_used,
        subprocess_pid, workbench_manifest_sha256: workbench_manifest_sha.to_string(),
        output: cfg.output.display().to_string(), frames: frames_written, duration, fps, width, height,
        elapsed_sec: (elapsed_sec * 1000.0).round() / 1000.0,
        effective_fps: ((frames_written as f64 / elapsed_sec.max(0.05)) * 100.0).round() / 100.0,
        qa_inline: qa_final,
    })
}

pub fn should_enable_three_warm_pool(engine_id: &str, setting: Option<&str>) -> bool {
    engine_id == "three_npr_3d" && is_truthy(setting)
}

pub fn renderd_setting(key: &str) -> Option<String> {
    let prefix = format!("{}_", "OPL");
    let norm = key.trim().trim_start_matches(&prefix).to_ascii_lowercase();
    let target_env = format!("{prefix}{}", norm.to_ascii_uppercase());
    if let Some((_, v)) = std::env::vars().find(|(k, v)| k == &target_env && !v.trim().is_empty()) {
        return Some(v);
    }
    let args: Vec<String> = std::env::args().collect();
    let cfg_cand = args.iter().position(|a| a == "--config").and_then(|i| args.get(i + 1).map(PathBuf::from))
        .or_else(|| std::env::var("OPL_CONFIG").ok().filter(|s| !s.trim().is_empty()).map(PathBuf::from))
        .or_else(|| std::env::var("HOME").ok().map(|h| PathBuf::from(h).join(".config/opl/node.toml")));
    let raw = std::fs::read_to_string(cfg_cand?).ok()?;
    for line in raw.lines() {
        let t = line.trim();
        if t.is_empty() || t.starts_with('#') || t.starts_with('[') { continue; }
        if let Some((lk, lv)) = t.split_once('=') {
            if lk.trim().to_ascii_lowercase() == norm {
                let val = lv.split('#').next().unwrap_or("").trim().trim_matches(|c| c == '"' || c == '\'').to_string();
                if !val.is_empty() { return Some(val); }
            }
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn core_budget_and_pool_invariants() {
        for cores in 1..=128 {
            let max_jobs = default_max_jobs_for_cores(cores);
            let workers = compute_workers_per_job(cores, max_jobs);
            assert!(max_jobs >= 1 && workers >= 1 && max_jobs * workers <= cores, "oversubscribed on cores={cores}");
        }
        assert_eq!((compute_workers_per_job(14, 4), compute_workers_per_job(14, 3), compute_workers_per_job(4, 3)), (3, 4, 1));
        assert!(should_enable_three_warm_pool("three_npr_3d", Some(" true ")));
        assert!(!should_enable_three_warm_pool("three_npr_3d", Some("0")));
        assert!(!should_enable_three_warm_pool("motion_editorial", Some("1")));
    }

    #[tokio::test]
    async fn pool_set_disabled_and_cancel_restores_slot() {
        let pool = SkiaPersistentPoolSet::new(std::env::temp_dir(), "node".into(), 3, 5, false);
        let st = pool.status().await;
        assert!(!st.enabled && st.processes == 3 && st.workers_per_process == 5);
        assert!(pool.acquire_slot("sha").await.is_err());
        pool.shutdown_all().await;

        let active = SkiaPersistentPoolSet::new(PathBuf::from("/nonexistent_opl_test"), "node".into(), 1, 1, true);
        let slot_lock = active.slots[0].clone().lock_owned().await;
        assert!(tokio::time::timeout(Duration::from_millis(30), active.acquire_slot("deadbeef")).await.is_err());
        drop(slot_lock);
        assert_eq!((active.idle_indices.lock().unwrap().len(), active.slot_sem.available_permits()), (1, 1));
    }

    #[test]
    fn rgba_to_nv12_bt709_simd_psnr_and_ssim_parity() {
        let (w, h) = (640u32, 360u32);
        let mut rgba = vec![0u8; (w * h * 4) as usize];
        for y in 0..h as usize {
            for x in 0..w as usize {
                let idx = (y * w as usize + x) * 4;
                let c = if ((x / 16) + (y / 16)) % 2 == 0 { 36usize } else { 0usize };
                rgba[idx] = (((x * 210) / w as usize) + c).min(255) as u8;
                rgba[idx + 1] = (((y * 210) / h as usize) + c / 2).min(255) as u8;
                rgba[idx + 2] = ((((x + y) * 160) / (w + h) as usize) + 24).min(255) as u8;
                rgba[idx + 3] = 255;
            }
        }
        let mut nv12 = vec![0u8; (w * h * 3 / 2) as usize];
        convert_rgba_to_nv12_bt709(&rgba, w, h, &mut nv12).unwrap();
        let tmp = std::env::temp_dir().join(format!("opl_nv12_parity_{}", uuid::Uuid::new_v4().simple()));
        std::fs::create_dir_all(&tmp).unwrap();
        let (rgba_raw, nv12_raw, ref_nv12) = (tmp.join("ref.rgba"), tmp.join("cand.nv12"), tmp.join("ref.nv12"));
        std::fs::write(&rgba_raw, &rgba).unwrap();
        std::fs::write(&nv12_raw, &nv12).unwrap();
        assert!(std::process::Command::new("ffmpeg").args(["-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "640x360", "-r", "24", "-i", rgba_raw.to_str().unwrap(), "-vf", "scale=out_color_matrix=bt709:out_range=tv", "-f", "rawvideo", "-pix_fmt", "nv12", ref_nv12.to_str().unwrap()]).status().unwrap().success());
        let cmp = std::process::Command::new("ffmpeg").args(["-f", "rawvideo", "-pix_fmt", "nv12", "-s", "640x360", "-r", "24", "-i", nv12_raw.to_str().unwrap(), "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "640x360", "-r", "24", "-i", ref_nv12.to_str().unwrap(), "-lavfi", "[0:v][1:v]psnr;[0:v][1:v]ssim", "-f", "null", "-"]).output().unwrap();
        let stderr = String::from_utf8_lossy(&cmp.stderr);
        let psnr: f64 = stderr.split("average:").nth(1).and_then(|s| s.split_whitespace().next()).and_then(|v| if v == "inf" { Some(99.0) } else { v.parse().ok() }).expect("parse PSNR");
        let ssim: f64 = stderr.split("All:").nth(1).and_then(|s| s.split_whitespace().next()).and_then(|v| v.parse().ok()).expect("parse SSIM");
        assert!(psnr >= 48.0 && ssim >= 0.998, "PSNR={psnr} SSIM={ssim}");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn shm_nv12_v2_pool_e2e_and_fault_injection_zero_shm_leak() {
        let real_scripts = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../workbench/scripts");
        let tmp = std::env::temp_dir().join(format!("opl_shm_v2_e2e_{}", uuid::Uuid::new_v4().simple()));
        let wb_scripts = tmp.join("workbench/scripts");
        std::fs::create_dir_all(&wb_scripts).unwrap();
        for fn_name in ["opl_posix_shm.c", "opl_posix_shm_loader.mjs"] {
            std::fs::copy(real_scripts.join(fn_name), wb_scripts.join(fn_name)).unwrap();
        }
        let mock_pool = r#"
import fs from "node:fs"; import net from "node:net"; import { spawn } from "node:child_process";
import { ensurePosixShmAddon } from "./opl_posix_shm_loader.mjs";
const args = process.argv.slice(2); const sockPath = args[args.indexOf("--socket") + 1];
const MAGIC = 0x32564E53, HS_SLOT = 0xFFFFFFFF;
process.stdin.resume(); process.stdin.on("end", () => process.exit(0)); process.stdin.on("close", () => process.exit(0));
const addon = (await ensurePosixShmAddon()).addon;
const server = net.createServer((sock) => {
  let hb = Buffer.alloc(0);
  const onH = (c) => {
    hb = Buffer.concat([hb, c]); const nl = hb.indexOf(0x0a); if (nl < 0) return; sock.off("data", onH);
    const cfg = JSON.parse(hb.subarray(0, nl).toString("utf8"));
    const fb = cfg.width * cfg.height * 4, slots = cfg.shm_slots || 8;
    const h = addon.openShm(cfg.shm_name, fb * slots);
    const hs = Buffer.alloc(16); hs.writeUInt32LE(MAGIC, 0); hs.writeUInt32LE(HS_SLOT, 4); hs.writeUInt32LE(1, 12); sock.write(hs);
    if (cfg.engine_params?.test_mode === "hang_mid_render") {
      const sp = spawn("/bin/sh", ["-c", "sleep 300"], { stdio: "ignore" });
      if (cfg.engine_params?.pid_file) fs.writeFileSync(cfg.engine_params.pid_file, String(sp.pid));
      addon.writeShmSlot(h, 0, Buffer.alloc(fb, 120)); return;
    }
    const free = Array.from({ length: slots }, (_, i) => slots - 1 - i);
    let nf = 0, acks = 0, carry = Buffer.alloc(0);
    const pump = () => {
      while (nf < cfg.frames && free.length) {
        const s = free.pop(), f = nf++, pix = Buffer.allocUnsafe(fb);
        for (let i = 0; i < fb; i += 4) { pix[i] = (f * 15) & 255; pix[i + 1] = 100; pix[i + 2] = 200; pix[i + 3] = 255; }
        addon.writeShmSlot(h, s * fb, pix);
        const ctrl = Buffer.allocUnsafe(16); ctrl.writeUInt32LE(MAGIC, 0); ctrl.writeUInt32LE(s, 4); ctrl.writeUInt32LE(f, 8); ctrl.writeUInt32LE(0, 12);
        sock.write(ctrl);
      }
    };
    sock.on("data", (ch) => {
      const b = carry.length ? Buffer.concat([carry, ch]) : ch; let off = 0;
      while (off + 4 <= b.length) { free.push(b.readUInt32LE(off)); off += 4; acks++; }
      carry = off < b.length ? Buffer.from(b.subarray(off)) : Buffer.alloc(0);
      if (acks >= cfg.frames) { addon.closeShm(h); sock.end(); } else pump();
    });
    pump();
  };
  sock.on("data", onH);
});
if (fs.existsSync(sockPath)) fs.unlinkSync(sockPath);
server.listen(sockPath, () => process.stdout.write(JSON.stringify({ event: "skia_pool_listening", socket: sockPath, shm_nv12_v2: Boolean(addon), warm_workers: 2 }) + "\n"));
"#;
        std::fs::write(wb_scripts.join("skia_persistent_pool.mjs"), mock_pool).unwrap();
        let node_bin = if Path::new("/opt/homebrew/bin/node").is_file() { "/opt/homebrew/bin/node" } else { "node" }.to_string();
        let audio = tmp.join("sil.wav");
        assert!(std::process::Command::new("ffmpeg").args(["-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "1.0", audio.to_str().unwrap()]).status().unwrap().success());
        std::fs::write(tmp.join("score.json"), r#"{"duration":1.0,"shots":[{"id":"s1","start":0.0,"end":1.0}]}"#).unwrap();

        let pool = SkiaPersistentPoolSet::new(tmp.join("workbench"), node_bin.clone(), 1, 2, true);
        pool.warm_all("sha_v090").await;
        let health = pool.status().await;
        assert!(health.warm && health.shm_nv12_v2 && health.transport == "shm_nv12_v2");
        let enc = EncoderInfo { name: "libx264".into(), args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()] };
        let out_shm = tmp.join("out_shm.mp4");
        let cfg_shm = RenderConfig {
            project_root: tmp.clone(), audio: audio.clone(), output: out_shm.clone(), fps: 24, width: 320, height: 180,
            clean: true, skia_workers: Some(2), skia_gpu: false, qa_grid_out: None, qa_report_out: None, film_bundle: None, codec: None,
            simulate_hang_ms: None, required_sub_engines: None, isolated_subprocess: false, engine_id: None,
            engine_params: Some(serde_json::json!({ "test_mode": "shm_ok" })), qa_profile: None, theme_tokens: None, alpha: false, time_offset_sec: None,
        };
        let r1 = run_render_job_with_watchdog(&tmp.join("workbench"), &node_bin, &enc, &cfg_shm, 2, Some(&pool), "sha_v090", Duration::from_secs(20)).await.unwrap();
        assert_eq!((r1.transport_protocol.as_str(), r1.pixel_format_in.as_str(), r1.frames, r1.qa_inline.sampled_shots), ("shm_nv12_v2", "nv12", 24, 1));
        assert!(out_shm.is_file());

        let gpid_file = tmp.join("grandchild.pid");
        let mut cfg_hang = cfg_shm;
        cfg_hang.output = tmp.join("out_hang.mp4");
        cfg_hang.engine_params = Some(serde_json::json!({ "test_mode": "hang_mid_render", "pid_file": gpid_file }));
        let err = run_render_job_with_watchdog(&tmp.join("workbench"), &node_bin, &enc, &cfg_hang, 2, Some(&pool), "sha_v090", Duration::from_millis(400)).await.unwrap_err();
        assert!(err.starts_with("render_job_timeout:"));
        tokio::time::sleep(Duration::from_millis(120)).await;
        if let Ok(gpid) = std::fs::read_to_string(&gpid_file).unwrap_or_default().trim().parse::<i32>() {
            assert_ne!(unsafe { libc::kill(gpid, 0) }, 0, "orphan grandchild PID {gpid} must be reaped!");
        }
        if Path::new("/dev/shm").is_dir() {
            let pfx = format!("opl_r_{:x}_", std::process::id());
            assert!(std::fs::read_dir("/dev/shm").unwrap().flatten().all(|e| !e.file_name().to_string_lossy().starts_with(&pfx)));
        }
        pool.shutdown_all().await;
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
