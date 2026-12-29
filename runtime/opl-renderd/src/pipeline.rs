//! Single-pass Rust rendering & muxing pipeline (v0.9.0):
//! - Zero-copy POSIX SHM 8-slot ring buffer (`shm_nv12_v2`) + 16B UDS control frames + 4B slot-release ACKs
//! - Zero-copy in-place 50-pt visual QA (`qa50.rs`) directly on sampled SHM slots
//! - `yuvutils-rs` NEON/AVX2 SIMD `RGBA -> BT.709 NV12` (`1.38 MB/frame`, `-62.5%` pipe bandwidth, zero FFmpeg `swscale`)
//! - Seamless backward-compatible fallback to `uds_rgba_v1` (`OPL_RENDER_DISABLE_SHM_NV12=1`, `alpha=true` `qtrle`/`argb`, or missing addon)
//! - Mandatory synchronous `shm_unlink` in `ProcessGroupKillGuard::drop` & `PoolProcess::kill_and_cleanup_sync` => ZERO SHM or orphan leaks.

use crate::engines::{DEFAULT_ENGINE_ID, EngineRegistry};
use crate::qa50::{Qa50Accumulator, Qa50Telemetry, QaProfile, QaSamplePlan, ScoreDoc};
use serde::{Deserialize, Serialize};
use std::ffi::CString;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
#[cfg(unix)]
use tokio::net::UnixStream;
use tokio::process::{Child, ChildStdin, Command};
use tokio::sync::{Mutex, OwnedSemaphorePermit, Semaphore};

pub const SHM_RING_SLOTS: usize = 8;
pub const SHM_CONTROL_MAGIC: u32 = 0x3256_4E53; // "SNV2"
pub const SHM_HANDSHAKE_SLOT: u32 = 0xFFFF_FFFF;

static SHM_SEQ_COUNTER: AtomicU64 = AtomicU64::new(1);

pub fn is_shm_nv12_disabled() -> bool {
    matches!(
        std::env::var("OPL_RENDER_DISABLE_SHM_NV12")
            .ok()
            .as_deref()
            .map(|s| s.trim().to_ascii_lowercase())
            .as_deref(),
        Some("1" | "true" | "yes" | "on")
    )
}

#[cfg(unix)]
fn shm_unlink_cstr(c_name: &CString) {
    unsafe {
        let _ = libc::shm_unlink(c_name.as_ptr());
    }
}

#[cfg(not(unix))]
fn shm_unlink_cstr(_c_name: &CString) {}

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

    pub fn create_with_slots(
        slot_hint: usize,
        frame_bytes: usize,
        slot_count: usize,
    ) -> Result<Self, String> {
        if frame_bytes == 0 || slot_count == 0 {
            return Err("invalid POSIX SHM dimensions".into());
        }
        let total_bytes = frame_bytes
            .checked_mul(slot_count)
            .ok_or_else(|| "POSIX SHM byte size overflow".to_string())?;
        let seq = (SHM_SEQ_COUNTER.fetch_add(1, Ordering::Relaxed) & 0xFFFF_FFFF) as u32;
        // Keep name strictly <= 26 chars (< macOS PSHM_NAMELEN 31-byte limit).
        let name = format!("/opl_r_{:x}_{:x}_{:x}", std::process::id(), slot_hint & 0xF, seq);
        let c_name = CString::new(name.clone()).map_err(|e| format!("invalid shm name: {e}"))?;

        unsafe {
            let _ = libc::shm_unlink(c_name.as_ptr());
            let fd = libc::shm_open(
                c_name.as_ptr(),
                libc::O_CREAT | libc::O_EXCL | libc::O_RDWR,
                0o600,
            );
            if fd < 0 {
                let err = std::io::Error::last_os_error();
                return Err(format!("shm_open({name}) failed: {err}"));
            }
            if libc::ftruncate(fd, total_bytes as libc::off_t) != 0 {
                let err = std::io::Error::last_os_error();
                let _ = libc::close(fd);
                let _ = libc::shm_unlink(c_name.as_ptr());
                return Err(format!("ftruncate({name}, {total_bytes}) failed: {err}"));
            }
            let mapped = libc::mmap(
                std::ptr::null_mut(),
                total_bytes,
                libc::PROT_READ | libc::PROT_WRITE,
                libc::MAP_SHARED,
                fd,
                0,
            );
            let mmap_err = std::io::Error::last_os_error();
            let _ = libc::close(fd);
            if mapped == libc::MAP_FAILED || mapped.is_null() {
                let _ = libc::shm_unlink(c_name.as_ptr());
                return Err(format!("mmap({name}, {total_bytes}) failed: {mmap_err}"));
            }
            Ok(Self {
                name,
                c_name,
                ptr: mapped as *mut u8,
                total_bytes,
                frame_bytes,
                slot_count,
                unlinked: AtomicBool::new(false),
            })
        }
    }

    pub fn name(&self) -> &str {
        &self.name
    }

    pub fn slot_count(&self) -> usize {
        self.slot_count
    }

    pub fn slot_slice(&self, slot_idx: usize) -> Result<&[u8], String> {
        if slot_idx >= self.slot_count {
            return Err(format!(
                "SHM slot_idx {slot_idx} out of range (slots={})",
                self.slot_count
            ));
        }
        let offset = slot_idx * self.frame_bytes;
        unsafe { Ok(std::slice::from_raw_parts(self.ptr.add(offset), self.frame_bytes)) }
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
            unsafe {
                let _ = libc::munmap(self.ptr as *mut libc::c_void, self.total_bytes);
            }
            self.ptr = std::ptr::null_mut();
        }
    }
}

/// Converts packed RGBA (`width * height * 4`) to BT.709 Limited-range NV12 (`width * height * 3 / 2`)
/// using `yuvutils-rs` NEON / AVX2 SIMD kernels.
pub fn convert_rgba_to_nv12_bt709(
    rgba: &[u8],
    width: u32,
    height: u32,
    nv12_out: &mut [u8],
) -> Result<(), String> {
    if width == 0 || height == 0 || (width % 2 != 0) || (height % 2 != 0) {
        return Err(format!("NV12 requires non-zero even dimensions, got {width}x{height}"));
    }
    let w = width as usize;
    let h = height as usize;
    let rgba_len = w * h * 4;
    let y_len = w * h;
    let uv_len = w * (h / 2);
    if rgba.len() < rgba_len || nv12_out.len() < y_len + uv_len {
        return Err(format!(
            "buffer size mismatch for rgba_to_nv12 ({} vs {}, {} vs {})",
            rgba.len(),
            rgba_len,
            nv12_out.len(),
            y_len + uv_len
        ));
    }
    let (y_plane, uv_plane) = nv12_out[..y_len + uv_len].split_at_mut(y_len);
    {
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
        .map_err(|e| format!("rgba_to_yuv_nv12 failed: {e:?}"))?;
    }
    Ok(())
}

fn encoder_args_for_nv12_input(encoder: &EncoderInfo) -> Vec<String> {
    let is_hw_nv12 = encoder.name.ends_with("_videotoolbox") || encoder.name.ends_with("_nvenc");
    let mut out = Vec::with_capacity(encoder.args.len() + 8);
    let mut i = 0usize;
    let mut has_color_range = false;
    let mut has_colorspace = false;
    let mut has_primaries = false;
    let mut has_trc = false;
    while i < encoder.args.len() {
        let a = &encoder.args[i];
        if a == "-color_range" {
            has_color_range = true;
        } else if a == "-colorspace" {
            has_colorspace = true;
        } else if a == "-color_primaries" {
            has_primaries = true;
        } else if a == "-color_trc" {
            has_trc = true;
        }
        if is_hw_nv12 && a == "-pix_fmt" && i + 1 < encoder.args.len() && encoder.args[i + 1] == "yuv420p" {
            out.push("-pix_fmt".into());
            out.push("nv12".into());
            i += 2;
            continue;
        }
        out.push(a.clone());
        i += 1;
    }
    if !has_color_range {
        out.extend(["-color_range".into(), "tv".into()]);
    }
    if !has_colorspace {
        out.extend(["-colorspace".into(), "bt709".into()]);
    }
    if !has_primaries {
        out.extend(["-color_primaries".into(), "bt709".into()]);
    }
    if !has_trc {
        out.extend(["-color_trc".into(), "bt709".into()]);
    }
    out
}

/// Ensures an entire spawned Unix process group (`-pgid`) receives `SIGKILL` AND all tracked POSIX SHM
/// segments receive `shm_unlink` on timeout, error, or future cancellation.
pub struct ProcessGroupKillGuard {
    pids: Vec<u32>,
    shm_names: Vec<CString>,
    disarmed: bool,
}

impl ProcessGroupKillGuard {
    pub fn new() -> Self {
        Self {
            pids: Vec::new(),
            shm_names: Vec::new(),
            disarmed: false,
        }
    }

    pub fn track(&mut self, child: &Child) {
        if let Some(pid) = child.id() {
            self.pids.push(pid);
        }
    }

    pub fn track_shm_name(&mut self, name: &str) {
        if let Ok(cs) = CString::new(name) {
            self.shm_names.push(cs);
        }
    }

    pub fn disarm(&mut self) {
        self.disarmed = true;
    }

    pub fn unlink_all_shm(&self) {
        for cs in &self.shm_names {
            shm_unlink_cstr(cs);
        }
    }

    pub fn force_kill_all(&self) {
        self.unlink_all_shm();
        #[cfg(unix)]
        for &pid in &self.pids {
            if pid > 1 {
                unsafe {
                    let _ = libc::kill(-(pid as i32), libc::SIGKILL);
                    let _ = libc::kill(pid as i32, libc::SIGKILL);
                }
            }
        }
    }
}

impl Drop for ProcessGroupKillGuard {
    fn drop(&mut self) {
        self.unlink_all_shm();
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

pub fn default_max_jobs_for_cores(cpu_cores: usize) -> usize {
    if cpu_cores >= 12 { 3 } else { 2 }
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
        if let Ok(mut guard) = self.active_shm_name.lock() {
            if let Some(cs) = guard.take() {
                shm_unlink_cstr(&cs);
            }
        }
        self._stdin_keepalive.take();
        #[cfg(unix)]
        if let Some(pid) = self.pid {
            if pid > 1 {
                unsafe {
                    let _ = libc::kill(-(pid as i32), libc::SIGKILL);
                    let _ = libc::kill(pid as i32, libc::SIGKILL);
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
    pub slot_idx: usize,
    pub endpoint: PoolEndpoint,
    pub pid: Option<u32>,
    #[allow(dead_code)]
    pub shm_supported: bool,
    active_shm_name: Arc<std::sync::Mutex<Option<CString>>>,
    // Armed as tainted=true by default so mid-flight tokio::time::timeout drop always reaps PGID + SHM.
    tainted: AtomicBool,
    _permit: OwnedSemaphorePermit,
}

impl<'a> PoolSlotLease<'a> {
    pub fn mark_tainted(&self) {
        self.tainted.store(true, Ordering::SeqCst);
    }

    pub fn mark_clean(&self) {
        if let Ok(mut g) = self.active_shm_name.lock() {
            *g = None;
        }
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
        let slot_idx = self.slot_idx;
        let tainted = self.tainted.load(Ordering::SeqCst);
        if let Ok(mut g) = self.active_shm_name.lock() {
            if let Some(cs) = g.take() {
                shm_unlink_cstr(&cs);
            }
        }
        if tainted {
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
    pub shm_nv12_v2: bool,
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
            idle.push(p_count - 1 - i);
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
        let shm_active = cfg!(unix) && !is_shm_nv12_disabled();
        let default_transport = if shm_active {
            "shm_nv12_v2"
        } else if cfg!(unix) {
            "uds_rgba_v1"
        } else {
            "tcp_shm"
        }
        .to_string();
        if !self.enabled {
            return SkiaPoolHealth {
                enabled: false,
                warm: false,
                processes: self.process_count,
                warm_processes: 0,
                workers_per_process: self.workers_per_process,
                workers: 0,
                transport: default_transport,
                shm_nv12_v2: false,
                manifest_sha256: None,
                hot_reloads: reloads,
            };
        }
        let mut warm_procs = 0usize;
        let mut warm_workers = 0usize;
        let mut manifest_sha: Option<String> = None;
        let mut any_shm_v2 = false;
        for slot in &self.slots {
            if let Ok(mut guard) = slot.try_lock() {
                if let Some(p) = guard.as_mut() {
                    if let Ok(None) = p.child.try_wait() {
                        warm_procs += 1;
                        warm_workers += p.warm_workers;
                        if p.shm_supported && shm_active {
                            any_shm_v2 = true;
                        }
                        if manifest_sha.is_none() {
                            manifest_sha = Some(p.manifest_sha256.clone());
                        }
                    } else {
                        *guard = None;
                    }
                }
            } else {
                warm_procs += 1;
                warm_workers += self.workers_per_process;
                if shm_active {
                    any_shm_v2 = true;
                }
            }
        }
        let effective_transport = if any_shm_v2 {
            "shm_nv12_v2".to_string()
        } else {
            default_transport
        };
        SkiaPoolHealth {
            enabled: true,
            warm: warm_procs > 0,
            processes: self.process_count,
            warm_processes: warm_procs,
            workers_per_process: self.workers_per_process,
            workers: warm_workers,
            transport: effective_transport,
            shm_nv12_v2: any_shm_v2,
            manifest_sha256: manifest_sha,
            hot_reloads: reloads,
        }
    }

    async fn ensure_slot_warm(
        &self,
        slot_idx: usize,
        expected_manifest_sha: &str,
    ) -> Result<(PoolEndpoint, Option<u32>, Arc<std::sync::Mutex<Option<CString>>>, bool), String> {
        if !self.enabled {
            return Err("skia_pool_disabled".into());
        }
        let mut guard = self.slots[slot_idx].lock().await;
        if let Some(existing) = guard.as_mut() {
            if let Ok(None) = existing.child.try_wait() {
                if expected_manifest_sha.is_empty() || existing.manifest_sha256 == expected_manifest_sha {
                    return Ok((
                        existing.endpoint.clone(),
                        existing.pid,
                        Arc::clone(&existing.active_shm_name),
                        existing.shm_supported,
                    ));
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

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("spawn skia_persistent_pool#{slot_idx} failed: {e}"))?;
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
                let shm_supported = doc["shm_nv12_v2"].as_bool().unwrap_or(false);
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
                let active_shm_name = Arc::new(std::sync::Mutex::new(None));
                *guard = Some(PoolProcess {
                    child,
                    _stdin_keepalive: stdin_keepalive,
                    endpoint: endpoint.clone(),
                    socket_path: sock_path,
                    warm_workers: warm,
                    manifest_sha256: expected_manifest_sha.to_string(),
                    pid: child_pid,
                    active_shm_name: Arc::clone(&active_shm_name),
                    shm_supported,
                });
                Ok((endpoint, child_pid, active_shm_name, shm_supported))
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
            let mut idle = self
                .idle_indices
                .lock()
                .map_err(|_| "skia_pool_lock_poisoned".to_string())?;
            idle.pop().ok_or_else(|| "skia_pool_no_slot".to_string())?
        };
        match self.ensure_slot_warm(slot_idx, expected_manifest_sha).await {
            Ok((endpoint, pid, active_shm_name, shm_supported)) => Ok(PoolSlotLease {
                pool: self,
                slot_idx,
                endpoint,
                pid,
                shm_supported,
                active_shm_name,
                tainted: AtomicBool::new(true),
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

    pub async fn try_acquire_idle_slot(&self, expected_manifest_sha: &str) -> Option<PoolSlotLease<'_>> {
        if !self.enabled {
            return None;
        }
        let permit = self.slot_sem.clone().try_acquire_owned().ok()?;
        let slot_idx = {
            let mut idle = self.idle_indices.lock().ok()?;
            idle.pop()?
        };
        match self.ensure_slot_warm(slot_idx, expected_manifest_sha).await {
            Ok((endpoint, pid, active_shm_name, shm_supported)) => Some(PoolSlotLease {
                pool: self,
                slot_idx,
                endpoint,
                pid,
                shm_supported,
                active_shm_name,
                tainted: AtomicBool::new(true),
                _permit: permit,
            }),
            Err(_) => {
                if let Ok(mut idle) = self.idle_indices.lock() {
                    idle.push(slot_idx);
                }
                None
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

fn default_fps() -> u32 {
    24
}
fn default_width() -> u32 {
    1280
}
fn default_height() -> u32 {
    720
}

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

fn probe_encoder_list(candidates: Vec<EncoderInfo>, width: u32, height: u32, fps: u32) -> Option<EncoderInfo> {
    for cand in candidates {
        let mut args = vec![
            "-v".to_string(),
            "error".to_string(),
            "-y".to_string(),
            "-f".to_string(),
            "rawvideo".to_string(),
            "-pix_fmt".to_string(),
            "rgba".to_string(),
            "-s".to_string(),
            format!("{width}x{height}"),
            "-r".to_string(),
            fps.to_string(),
            "-i".to_string(),
            "pipe:0".to_string(),
            "-frames:v".to_string(),
            "1".to_string(),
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
                    "-c:v".into(),
                    "hevc_videotoolbox".into(),
                    "-q:v".into(),
                    vt_hevc_q.clone(),
                    "-maxrate".into(),
                    hevc_maxrate.clone(),
                    "-bufsize".into(),
                    hevc_bufsize.clone(),
                    "-g".into(),
                    gop.clone(),
                    "-tag:v".into(),
                    "hvc1".into(),
                    "-pix_fmt".into(),
                    "yuv420p".into(),
                    "-color_range".into(),
                    "tv".into(),
                    "-colorspace".into(),
                    "bt709".into(),
                    "-color_primaries".into(),
                    "bt709".into(),
                    "-color_trc".into(),
                    "bt709".into(),
                ],
            });
            candidates.push(EncoderInfo {
                name: "hevc_videotoolbox".into(),
                args: vec![
                    "-c:v".into(),
                    "hevc_videotoolbox".into(),
                    "-q:v".into(),
                    vt_hevc_q,
                    "-g".into(),
                    gop.clone(),
                    "-tag:v".into(),
                    "hvc1".into(),
                    "-pix_fmt".into(),
                    "yuv420p".into(),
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
                    "-c:v".into(),
                    "hevc_nvenc".into(),
                    "-preset".into(),
                    std::env::var("OPL_NVENC_PRESET").unwrap_or_else(|_| "p4".into()),
                    "-tune".into(),
                    "hq".into(),
                    "-rc".into(),
                    "vbr".into(),
                    "-cq".into(),
                    nv_hevc_cq,
                    "-b:v".into(),
                    "0".into(),
                    "-maxrate".into(),
                    hevc_maxrate.clone(),
                    "-bufsize".into(),
                    hevc_bufsize.clone(),
                    "-g".into(),
                    gop.clone(),
                    "-spatial-aq".into(),
                    "1".into(),
                    "-tag:v".into(),
                    "hvc1".into(),
                    "-pix_fmt".into(),
                    "yuv420p".into(),
                    "-color_range".into(),
                    "tv".into(),
                    "-colorspace".into(),
                    "bt709".into(),
                    "-color_primaries".into(),
                    "bt709".into(),
                    "-color_trc".into(),
                    "bt709".into(),
                ],
            });
        }
        return probe_encoder_list(candidates, width, height, fps).unwrap_or_else(|| EncoderInfo {
            name: "libx265".into(),
            args: vec![
                "-c:v".into(),
                "libx265".into(),
                "-preset".into(),
                "fast".into(),
                "-crf".into(),
                "23".into(),
                "-maxrate".into(),
                hevc_maxrate,
                "-bufsize".into(),
                hevc_bufsize,
                "-g".into(),
                gop,
                "-tag:v".into(),
                "hvc1".into(),
                "-pix_fmt".into(),
                "yuv420p".into(),
            ],
        });
    }

    if cfg!(target_os = "macos") && enc_out.contains("h264_videotoolbox") {
        let vt_q = std::env::var("OPL_VT_QUALITY").unwrap_or_else(|_| "60".into());
        candidates.push(EncoderInfo {
            name: "h264_videotoolbox".into(),
            args: vec![
                "-c:v".into(),
                "h264_videotoolbox".into(),
                "-q:v".into(),
                vt_q.clone(),
                "-maxrate".into(),
                h264_maxrate.clone(),
                "-bufsize".into(),
                h264_bufsize.clone(),
                "-g".into(),
                gop.clone(),
                "-profile:v".into(),
                "high".into(),
                "-pix_fmt".into(),
                "yuv420p".into(),
                "-color_range".into(),
                "tv".into(),
                "-colorspace".into(),
                "bt709".into(),
                "-color_primaries".into(),
                "bt709".into(),
                "-color_trc".into(),
                "bt709".into(),
            ],
        });
        candidates.push(EncoderInfo {
            name: "h264_videotoolbox".into(),
            args: vec![
                "-c:v".into(),
                "h264_videotoolbox".into(),
                "-q:v".into(),
                vt_q,
                "-g".into(),
                gop.clone(),
                "-profile:v".into(),
                "high".into(),
                "-pix_fmt".into(),
                "yuv420p".into(),
            ],
        });
    }
    if enc_out.contains("h264_nvenc") {
        candidates.push(EncoderInfo {
            name: "h264_nvenc".into(),
            args: vec![
                "-c:v".into(),
                "h264_nvenc".into(),
                "-preset".into(),
                std::env::var("OPL_NVENC_PRESET").unwrap_or_else(|_| "p4".into()),
                "-tune".into(),
                "hq".into(),
                "-rc".into(),
                "vbr".into(),
                "-cq".into(),
                std::env::var("OPL_NVENC_CQ").unwrap_or_else(|_| "22".into()),
                "-b:v".into(),
                "0".into(),
                "-maxrate".into(),
                h264_maxrate.clone(),
                "-bufsize".into(),
                h264_bufsize.clone(),
                "-g".into(),
                gop.clone(),
                "-spatial-aq".into(),
                "1".into(),
                "-profile:v".into(),
                "high".into(),
                "-pix_fmt".into(),
                "yuv420p".into(),
                "-color_range".into(),
                "tv".into(),
                "-colorspace".into(),
                "bt709".into(),
                "-color_primaries".into(),
                "bt709".into(),
                "-color_trc".into(),
                "bt709".into(),
            ],
        });
    }

    probe_encoder_list(candidates, width, height, fps).unwrap_or_else(|| EncoderInfo {
        name: "libx264".into(),
        args: vec![
            "-c:v".into(),
            "libx264".into(),
            "-preset".into(),
            "fast".into(),
            "-crf".into(),
            "21".into(),
            "-maxrate".into(),
            h264_maxrate,
            "-bufsize".into(),
            h264_bufsize,
            "-g".into(),
            gop,
            "-pix_fmt".into(),
            "yuv420p".into(),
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
    let val: serde_json::Value =
        serde_json::from_slice(&out.stdout).map_err(|e| format!("ffprobe JSON 解析失败: {e}"))?;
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

fn spawn_ffmpeg_muxer(
    cfg: &RenderConfig,
    encoder: &EncoderInfo,
    audio_codec: &str,
    duration: f64,
    fps: u32,
    width: u32,
    height: u32,
    use_nv12_input: bool,
    temp_mp4: &Path,
    pg_guard: &mut ProcessGroupKillGuard,
) -> Result<(Child, ChildStdin, tokio::task::JoinHandle<String>), String> {
    let mut ff_cmd = Command::new("ffmpeg");
    ff_cmd.args(["-v", "error", "-y"]);
    if use_nv12_input {
        ff_cmd.args([
            "-color_range",
            "tv",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "nv12",
        ]);
    } else {
        ff_cmd.args(["-f", "rawvideo", "-pix_fmt", "rgba"]);
    }
    ff_cmd.args([
        "-s",
        &format!("{width}x{height}"),
        "-r",
        &fps.to_string(),
        "-i",
        "pipe:0",
        "-i",
    ]);
    ff_cmd.arg(&cfg.audio);
    ff_cmd.args(["-map", "0:v:0", "-map", "1:a:0", "-t", &duration.to_string()]);
    if cfg.alpha {
        ff_cmd.args(["-c:v", "qtrle", "-pix_fmt", "argb"]);
    } else if use_nv12_input {
        let nv12_args = encoder_args_for_nv12_input(encoder);
        ff_cmd.args(&nv12_args);
    } else {
        ff_cmd.args(&encoder.args);
    }
    if audio_codec == "aac" {
        ff_cmd.args(["-c:a", "copy"]);
    } else {
        ff_cmd.args(["-c:a", "aac", "-b:a", "192k"]);
    }
    ff_cmd.args(["-movflags", "+faststart"]);
    ff_cmd.arg(temp_mp4);
    ff_cmd.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped());
    configure_isolated_process_group(&mut ff_cmd);

    let mut ffmpeg = ff_cmd.spawn().map_err(|e| format!("启动 FFmpeg 失败: {e}"))?;
    pg_guard.track(&ffmpeg);
    let ff_stdin = ffmpeg.stdin.take().ok_or("ffmpeg stdin missing")?;
    let mut ff_stderr = ffmpeg.stderr.take().ok_or("ffmpeg stderr missing")?;
    let ff_err_task = tokio::spawn(async move {
        let mut s = String::new();
        let _ = ff_stderr.read_to_string(&mut s).await;
        s
    });
    Ok((ffmpeg, ff_stdin, ff_err_task))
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

    if let Some(hang_ms) = cfg.simulate_hang_ms.filter(|&ms| ms > 0) {
        #[cfg(unix)]
        let _sim_shm = {
            let ring = PosixShmRing::create(0, 64 * 1024).ok();
            if let Some(ref r) = ring {
                pg_guard.track_shm_name(r.name());
            }
            ring
        };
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
        serde_json::from_str(&txt).unwrap_or(ScoreDoc {
            duration,
            _fps: Some(fps),
            shots: Vec::new(),
        })
    } else {
        ScoreDoc {
            duration,
            _fps: Some(fps),
            shots: Vec::new(),
        }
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

    let force_isolated = cfg.isolated_subprocess
        || std::env::var("OPL_RENDERD_ISOLATED_SUBPROCESS").ok().as_deref() == Some("1");
    let can_use_warm_pool = plugin.manifest.uses_skia_warm_pool
        && engine_protocol == "raw_rgba_stream"
        && target_engine_id == DEFAULT_ENGINE_ID
        && !force_isolated;

    let want_shm_nv12 = cfg!(unix)
        && !cfg.alpha
        && (width % 2 == 0)
        && (height % 2 == 0)
        && !is_shm_nv12_disabled();

    let mut pool_leases: Vec<PoolSlotLease<'_>> = Vec::new();
    let mut pool_stream: Option<Box<dyn AsyncBidirectional>> = None;
    let mut subprocess_pid: Option<u32> = None;
    #[cfg(unix)]
    let mut shm_lanes: Vec<(Box<dyn AsyncBidirectional>, PosixShmRing)> = Vec::new();
    let mut prefetched_uds_v1_hdr: Option<[u8; 4]> = None;

    if can_use_warm_pool {
        if let Some(pool) = skia_pool.filter(|p| p.is_enabled()) {
            if let Ok(lease) = pool.acquire_slot(workbench_manifest_sha).await {
                #[cfg(unix)]
                let mut candidate_leases = vec![lease];
                #[cfg(not(unix))]
                let candidate_leases = vec![lease];

                #[cfg(unix)]
                if want_shm_nv12
                    && frames >= 48
                    && candidate_leases[0].shm_supported
                    && matches!(candidate_leases[0].endpoint, PoolEndpoint::Unix(_))
                {
                    if let Some(extra) = pool.try_acquire_idle_slot(workbench_manifest_sha).await {
                        if extra.shm_supported && matches!(extra.endpoint, PoolEndpoint::Unix(_)) {
                            candidate_leases.push(extra);
                        } else {
                            extra.mark_clean();
                        }
                    }
                }

                #[cfg(unix)]
                if want_shm_nv12 && candidate_leases.len() >= 2 {
                    let stripe_count = candidate_leases.len();
                    let mut dual_ok = true;
                    for (lane_idx, ls) in candidate_leases.iter().enumerate() {
                        let PoolEndpoint::Unix(ref sp) = ls.endpoint else {
                            dual_ok = false;
                            break;
                        };
                        let Ok(ring) = PosixShmRing::create(ls.slot_idx, frame_bytes) else {
                            dual_ok = false;
                            break;
                        };
                        pg_guard.track_shm_name(ring.name());
                        ls.set_active_shm_name(Some(ring.name()));
                        let mut lane_cfg = stream_cfg.clone();
                        if let Some(obj) = lane_cfg.as_object_mut() {
                            obj.insert("shm_protocol".into(), serde_json::json!("shm_nv12_v2"));
                            obj.insert("shm_name".into(), serde_json::json!(ring.name()));
                            obj.insert("shm_slots".into(), serde_json::json!(ring.slot_count()));
                            obj.insert("start_frame".into(), serde_json::json!(lane_idx));
                            obj.insert("frame_step".into(), serde_json::json!(stripe_count));
                        }
                        let Ok(mut sock) = UnixStream::connect(sp).await else {
                            dual_ok = false;
                            break;
                        };
                        let mut payload = serde_json::to_vec(&lane_cfg).unwrap();
                        payload.push(b'\n');
                        if sock.write_all(&payload).await.is_err() {
                            dual_ok = false;
                            break;
                        }
                        let mut hs = [0u8; 16];
                        if sock.read_exact(&mut hs).await.is_err() {
                            dual_ok = false;
                            break;
                        }
                        let magic = u32::from_le_bytes(hs[0..4].try_into().unwrap());
                        let hs_slot = u32::from_le_bytes(hs[4..8].try_into().unwrap());
                        let hs_flags = u32::from_le_bytes(hs[12..16].try_into().unwrap());
                        if magic == SHM_CONTROL_MAGIC && hs_slot == SHM_HANDSHAKE_SLOT && hs_flags == 1 {
                            ring.unlink_now();
                            ls.set_active_shm_name(None);
                            shm_lanes.push((Box::new(sock) as Box<dyn AsyncBidirectional>, ring));
                        } else {
                            dual_ok = false;
                            break;
                        }
                    }
                    if dual_ok && shm_lanes.len() == stripe_count {
                        subprocess_pid = candidate_leases[0].pid;
                        pool_leases = std::mem::take(&mut candidate_leases);
                    } else {
                        shm_lanes.clear();
                        for ls in candidate_leases {
                            ls.mark_tainted();
                        }
                        candidate_leases = Vec::new();
                        if let Ok(fresh) = pool.acquire_slot(workbench_manifest_sha).await {
                            candidate_leases.push(fresh);
                        }
                    }
                }

                if shm_lanes.is_empty() && !candidate_leases.is_empty() {
                    let lease = candidate_leases.into_iter().next().unwrap();
                    #[cfg(unix)]
                    let mut single_ring: Option<PosixShmRing> = None;
                    #[cfg(unix)]
                    let mut requested_shm_v2 = false;
                    #[cfg(not(unix))]
                    let requested_shm_v2 = false;

                    #[cfg(unix)]
                    if want_shm_nv12 && matches!(lease.endpoint, PoolEndpoint::Unix(_)) {
                        if let Ok(ring) = PosixShmRing::create(lease.slot_idx, frame_bytes) {
                            pg_guard.track_shm_name(ring.name());
                            lease.set_active_shm_name(Some(ring.name()));
                            if let Some(obj) = stream_cfg.as_object_mut() {
                                obj.insert("shm_protocol".into(), serde_json::json!("shm_nv12_v2"));
                                obj.insert("shm_name".into(), serde_json::json!(ring.name()));
                                obj.insert("shm_slots".into(), serde_json::json!(ring.slot_count()));
                            }
                            single_ring = Some(ring);
                            requested_shm_v2 = true;
                        }
                    }

                    let conn: Option<Box<dyn AsyncBidirectional>> = match &lease.endpoint {
                        #[cfg(unix)]
                        PoolEndpoint::Unix(sp) => UnixStream::connect(sp)
                            .await
                            .ok()
                            .map(|s| Box::new(s) as Box<dyn AsyncBidirectional>),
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
                            let mut conn_ok = true;
                            if requested_shm_v2 {
                                let mut first4 = [0u8; 4];
                                if sock.read_exact(&mut first4).await.is_ok() {
                                    if u32::from_le_bytes(first4) == SHM_CONTROL_MAGIC {
                                        let mut rest12 = [0u8; 12];
                                        if sock.read_exact(&mut rest12).await.is_ok() {
                                            let hs_slot = u32::from_le_bytes(rest12[0..4].try_into().unwrap());
                                            let hs_flags = u32::from_le_bytes(rest12[8..12].try_into().unwrap());
                                            if hs_slot == SHM_HANDSHAKE_SLOT && hs_flags == 1 {
                                                #[cfg(unix)]
                                                if let Some(ref ring) = single_ring {
                                                    ring.unlink_now();
                                                    lease.set_active_shm_name(None);
                                                }
                                            } else {
                                                #[cfg(unix)]
                                                {
                                                    single_ring = None;
                                                }
                                                lease.set_active_shm_name(None);
                                            }
                                        } else {
                                            conn_ok = false;
                                        }
                                    } else {
                                        #[cfg(unix)]
                                        {
                                            single_ring = None;
                                        }
                                        lease.set_active_shm_name(None);
                                        prefetched_uds_v1_hdr = Some(first4);
                                    }
                                } else {
                                    conn_ok = false;
                                }
                            }
                            if conn_ok {
                                subprocess_pid = lease.pid;
                                #[cfg(unix)]
                                if let Some(ring) = single_ring {
                                    shm_lanes.push((sock, ring));
                                } else {
                                    pool_stream = Some(sock);
                                }
                                #[cfg(not(unix))]
                                {
                                    pool_stream = Some(sock);
                                }
                                pool_leases.push(lease);
                            } else {
                                lease.mark_tainted();
                            }
                        } else {
                            lease.mark_tainted();
                        }
                    } else {
                        lease.mark_tainted();
                    }
                }
            }
        }
    }

    #[cfg(unix)]
    let use_shm_nv12_v2 = !shm_lanes.is_empty();
    #[cfg(not(unix))]
    let use_shm_nv12_v2 = false;

    let (mut ffmpeg, mut ff_stdin, ff_err_task) = spawn_ffmpeg_muxer(
        cfg,
        encoder,
        &audio_codec,
        duration,
        fps,
        width,
        height,
        use_shm_nv12_v2,
        &temp_mp4,
        &mut pg_guard,
    )?;

    let warm_pool_used = use_shm_nv12_v2 || pool_stream.is_some();
    let mut oneshot_producer: Option<Child> = None;
    let mut oneshot_err_task = None;
    let mut oneshot_stdout = None;
    let mut clip_mode = false;

    if !warm_pool_used {
        if let Some(obj) = stream_cfg.as_object_mut() {
            obj.remove("shm_protocol");
            obj.remove("shm_name");
            obj.remove("shm_slots");
        }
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
            let mut dec_cmd = Command::new("ffmpeg");
            dec_cmd.args(["-v", "error", "-i"]);
            dec_cmd.arg(&temp_clip);
            let vf_chain = if cfg.alpha {
                format!(
                    "format=rgba,scale={width}:{height}:flags=lanczos,fps={fps},tpad=stop_mode=clone:stop_duration=2,format=rgba"
                )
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
            let mut decoder = dec_cmd.spawn().map_err(|e| format!("启动 clip 解码器失败: {e}"))?;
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

    let mut frames_written: usize = 0;
    let mut qa_total_ms: f64 = 0.0;

    #[cfg(unix)]
    let active_lane_count = shm_lanes.len().max(1);
    #[cfg(not(unix))]
    let active_lane_count = 1usize;

    #[cfg(unix)]
    let loop_res: Result<(), String> = if use_shm_nv12_v2 {
        let mut lanes = std::mem::take(&mut shm_lanes);
        let lane_count = lanes.len();
        let nv12_bytes = (width as usize) * (height as usize) * 3 / 2;
        let pool_depth: usize = 6;
        let (nv12_free_tx, mut nv12_free_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(pool_depth);
        let (nv12_ready_tx, mut nv12_ready_rx) = tokio::sync::mpsc::channel::<(usize, Vec<u8>)>(pool_depth);
        for _ in 0..pool_depth {
            let _ = nv12_free_tx.try_send(vec![0u8; nv12_bytes]);
        }

        let mut writer_stdin = ff_stdin;
        let writer_task = tokio::spawn(async move {
            let mut written = 0usize;
            while let Some((frame_id, nv12_buf)) = nv12_ready_rx.recv().await {
                writer_stdin
                    .write_all(&nv12_buf)
                    .await
                    .map_err(|e| format!("写入 FFmpeg NV12 管道失败 (frame={frame_id}): {e}"))?;
                written += 1;
                let _ = nv12_free_tx.send(nv12_buf).await;
            }
            Ok::<(usize, ChildStdin), String>((written, writer_stdin))
        });

        let capture_grid = cfg.qa_grid_out.is_some();
        let consume_res: Result<(), String> = async {
            let mut ctrl = [0u8; 16];
            for done in 0..frames {
                let (ref mut sock, ref shm_ring) = lanes[done % lane_count];
                sock.read_exact(&mut ctrl)
                    .await
                    .map_err(|e| format!("读取 SHM 控制帧失败 (done={done}/{frames}): {e}"))?;
                let magic = u32::from_le_bytes(ctrl[0..4].try_into().unwrap());
                if magic != SHM_CONTROL_MAGIC {
                    return Err(format!("非法 SHM 控制帧 magic: 0x{magic:08x}"));
                }
                let slot_idx = u32::from_le_bytes(ctrl[4..8].try_into().unwrap());
                let frame_id = u32::from_le_bytes(ctrl[8..12].try_into().unwrap()) as usize;
                if frame_id != done {
                    return Err(format!("SHM 帧序乱序: expected {done}, got {frame_id}"));
                }

                let mut nv12_buf = nv12_free_rx
                    .recv()
                    .await
                    .ok_or_else(|| "FFmpeg NV12 写入通道提前关闭".to_string())?;
                {
                    let rgba_slot = shm_ring.slot_slice(slot_idx as usize)?;
                    if qa_acc.plan().needs_frame(frame_id) {
                        let tq = Instant::now();
                        qa_acc.ingest_rgba_frame(frame_id, rgba_slot, capture_grid);
                        qa_total_ms += tq.elapsed().as_secs_f64() * 1000.0;
                    }
                    convert_rgba_to_nv12_bt709(rgba_slot, width, height, &mut nv12_buf)?;
                }
                sock.write_all(&slot_idx.to_le_bytes())
                    .await
                    .map_err(|e| format!("发送 SHM 槽位释放 ACK 失败 (frame={frame_id}): {e}"))?;
                nv12_ready_tx
                    .send((frame_id, nv12_buf))
                    .await
                    .map_err(|_| "FFmpeg NV12 写入队列已关闭".to_string())?;
            }
            Ok(())
        }
        .await;

        drop(nv12_ready_tx);
        drop(lanes);

        match writer_task.await {
            Ok(Ok((written, returned_stdin))) => {
                frames_written = written;
                drop(returned_stdin);
                match consume_res {
                    Ok(()) if frames_written == frames => Ok(()),
                    Err(e) => Err(e),
                    Ok(()) => Err(format!("SHM NV12 帧数不完整 ({frames_written}/{frames})")),
                }
            }
            Ok(Err(we)) => Err(we),
            Err(je) => Err(format!("FFmpeg NV12 写任务异常: {je}")),
        }
    } else {
        let pool_depth: usize = 4;
        let (free_tx, mut free_rx) = tokio::sync::mpsc::channel::<Vec<u8>>(pool_depth);
        let (ready_tx, mut ready_rx) = tokio::sync::mpsc::channel::<(usize, Vec<u8>)>(pool_depth);
        for _ in 0..pool_depth {
            let _ = free_tx.try_send(vec![0u8; frame_bytes]);
        }

        let reader_task = if let Some(mut sock) = pool_stream {
            let first_hdr = prefetched_uds_v1_hdr;
            tokio::spawn(async move {
                let mut hdr = [0u8; 4];
                for done in 0..frames {
                    let Some(mut buf) = free_rx.recv().await else {
                        break;
                    };
                    if done == 0 {
                        if let Some(pre) = first_hdr {
                            hdr = pre;
                        } else if let Err(e) = sock.read_exact(&mut hdr).await {
                            return Err(format!("读取热池帧头失败 (done={done}/{frames}): {e}"));
                        }
                    } else if let Err(e) = sock.read_exact(&mut hdr).await {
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
        drop(ff_stdin);

        let read_res = match reader_task.await {
            Ok(r) => r,
            Err(e) => Err(format!("读帧任务异常中止: {e}")),
        };
        match (write_res, read_res) {
            (Ok(()), Ok(_)) if frames_written == frames => Ok(()),
            (Err(we), _) => Err(we),
            (_, Err(re)) => Err(re),
            (Ok(()), Ok(_)) => Err(format!("帧数不完整 ({frames_written}/{frames})")),
        }
    };

    if loop_res.is_err() {
        for lease in &pool_leases {
            lease.mark_tainted();
        }
    }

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
        for lease in &pool_leases {
            lease.mark_tainted();
        }
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("FFmpeg 异常退出 ({ff_status}): {}", ff_err.trim()));
    }

    for lease in &pool_leases {
        lease.mark_clean();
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

    let render_engine_label = if use_shm_nv12_v2 {
        "rust-opl-renderd+skia-warm-pool+shm-nv12-v2".to_string()
    } else if warm_pool_used {
        "rust-opl-renderd+skia-warm-pool".to_string()
    } else if target_engine_id == DEFAULT_ENGINE_ID {
        "rust-opl-renderd+skia".to_string()
    } else {
        format!("rust-opl-renderd+{target_engine_id}")
    };
    let transport_protocol = if use_shm_nv12_v2 {
        "shm_nv12_v2".to_string()
    } else if warm_pool_used {
        "uds_rgba_v1".to_string()
    } else {
        engine_protocol.clone()
    };
    let pixel_format_in = if cfg.alpha {
        "rgba".to_string()
    } else if use_shm_nv12_v2 {
        "nv12".to_string()
    } else {
        "rgba".to_string()
    };

    Ok(RenderReceipt {
        status: "rendered".into(),
        render_engine: render_engine_label,
        engine_id: target_engine_id.to_string(),
        engine_semver,
        engine_protocol,
        transport_protocol,
        pixel_format_in,
        video_encoder: if cfg.alpha {
            "qtrle".to_string()
        } else {
            encoder.name.clone()
        },
        skia_workers_used: workers * active_lane_count,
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
        assert_eq!(compute_workers_per_job(14, 4), 3);
        assert_eq!(default_max_jobs_for_cores(14), 3);
        assert_eq!(compute_workers_per_job(14, 3), 4);
        assert_eq!(compute_workers_per_job(14, 2), 6);
        assert_eq!(compute_workers_per_job(24, 2), 6);
        assert_eq!(compute_workers_per_job(4, 3), 2);
    }

    #[tokio::test]
    async fn pool_set_disabled_and_shutdown_cleans_cleanly() {
        let pool = SkiaPersistentPoolSet::new(std::env::temp_dir(), "node".into(), 3, 5, false);
        let st = pool.status().await;
        assert!(!st.enabled);
        assert_eq!(st.processes, 3);
        assert_eq!(st.workers_per_process, 5);
        assert!(pool.acquire_slot("sha").await.is_err());
        pool.shutdown_all().await;
    }

    #[test]
    fn rgba_to_nv12_bt709_simd_psnr_and_ssim_parity() {
        let w = 640u32;
        let h = 360u32;
        let mut rgba = vec![0u8; (w * h * 4) as usize];
        for y in 0..h as usize {
            for x in 0..w as usize {
                let idx = (y * w as usize + x) * 4;
                let checker = if ((x / 16) + (y / 16)) % 2 == 0 { 36usize } else { 0usize };
                rgba[idx] = (((x * 210) / (w as usize)) + checker).min(255) as u8;
                rgba[idx + 1] = (((y * 210) / (h as usize)) + checker / 2).min(255) as u8;
                rgba[idx + 2] = ((((x + y) * 160) / ((w + h) as usize)) + 24).min(255) as u8;
                rgba[idx + 3] = 255;
            }
        }
        let mut nv12 = vec![0u8; (w * h * 3 / 2) as usize];
        convert_rgba_to_nv12_bt709(&rgba, w, h, &mut nv12).unwrap();

        let tmp = std::env::temp_dir().join(format!("opl_nv12_parity_{}", uuid::Uuid::new_v4().simple()));
        std::fs::create_dir_all(&tmp).unwrap();
        let rgba_raw = tmp.join("ref.rgba");
        let nv12_raw = tmp.join("cand.nv12");
        let ref_nv12 = tmp.join("ref.nv12");
        std::fs::write(&rgba_raw, &rgba).unwrap();
        std::fs::write(&nv12_raw, &nv12).unwrap();

        let st1 = std::process::Command::new("ffmpeg")
            .args([
                "-v", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "rgba", "-s", "640x360", "-r", "24", "-i", rgba_raw.to_str().unwrap(),
                "-vf", "scale=out_color_matrix=bt709:out_range=tv",
                "-f", "rawvideo", "-pix_fmt", "nv12",
                ref_nv12.to_str().unwrap(),
            ])
            .status()
            .unwrap();
        assert!(st1.success());

        let cmp_out = std::process::Command::new("ffmpeg")
            .args([
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "640x360", "-r", "24", "-i", nv12_raw.to_str().unwrap(),
                "-f", "rawvideo", "-pix_fmt", "nv12", "-s", "640x360", "-r", "24", "-i", ref_nv12.to_str().unwrap(),
                "-lavfi", "[0:v][1:v]psnr;[0:v][1:v]ssim",
                "-f", "null", "-",
            ])
            .output()
            .unwrap();
        let stderr = String::from_utf8_lossy(&cmp_out.stderr);
        let psnr_avg: f64 = stderr
            .split("average:")
            .nth(1)
            .and_then(|s| s.split_whitespace().next())
            .and_then(|v| if v == "inf" { Some(99.0) } else { v.parse().ok() })
            .expect("parse PSNR average");
        let ssim_all: f64 = stderr
            .split("All:")
            .nth(1)
            .and_then(|s| s.split_whitespace().next())
            .and_then(|v| v.parse().ok())
            .expect("parse SSIM All");
        assert!(psnr_avg >= 48.0, "expected PSNR >= 48 dB, got {psnr_avg} ({stderr})");
        assert!(ssim_all >= 0.998, "expected SSIM >= 0.998, got {ssim_all} ({stderr})");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn shm_nv12_v2_pool_e2e_downgrade_and_fault_injection_zero_shm_leak() {
        let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
        let real_scripts = manifest_dir.join("../workbench/scripts");
        let tmp = std::env::temp_dir().join(format!("opl_shm_v2_e2e_{}", uuid::Uuid::new_v4().simple()));
        let wb_scripts = tmp.join("workbench/scripts");
        std::fs::create_dir_all(&wb_scripts).unwrap();

        std::fs::copy(
            real_scripts.join("opl_posix_shm.c"),
            wb_scripts.join("opl_posix_shm.c"),
        )
        .unwrap();
        std::fs::copy(
            real_scripts.join("opl_posix_shm_loader.mjs"),
            wb_scripts.join("opl_posix_shm_loader.mjs"),
        )
        .unwrap();

        let mock_pool = r#"
import fs from "node:fs";
import net from "node:net";
import { spawn } from "node:child_process";
import { ensurePosixShmAddon } from "./opl_posix_shm_loader.mjs";

const args = process.argv.slice(2);
const sockIdx = args.indexOf("--socket");
const sockPath = sockIdx >= 0 ? args[sockIdx + 1] : null;
const MAGIC = 0x32564E53;
const HS_SLOT = 0xFFFFFFFF;

try {
  process.stdin.resume();
  process.stdin.on("end", () => process.exit(0));
  process.stdin.on("close", () => process.exit(0));
} catch {}

const bootRes = await ensurePosixShmAddon();
const addon = bootRes.addon;

const server = net.createServer((sock) => {
  let hb = Buffer.alloc(0);
  const onHeader = (chunk) => {
    hb = Buffer.concat([hb, chunk]);
    const nl = hb.indexOf(0x0a);
    if (nl < 0) return;
    sock.off("data", onHeader);
    const cfg = JSON.parse(hb.subarray(0, nl).toString("utf8"));
    const mode = cfg.engine_params?.test_mode || "shm_ok";
    const width = cfg.width;
    const height = cfg.height;
    const frames = cfg.frames;
    const frameBytes = width * height * 4;

    if (mode === "hang_mid_render") {
      const sleeper = spawn("/bin/sh", ["-c", "sleep 300"], { stdio: "ignore" });
      if (cfg.engine_params?.pid_file) {
        fs.writeFileSync(cfg.engine_params.pid_file, String(sleeper.pid));
      }
      if (cfg.shm_protocol === "shm_nv12_v2" && addon && cfg.shm_name) {
        const h = addon.openShm(cfg.shm_name, frameBytes * (cfg.shm_slots || 8));
        const hs = Buffer.alloc(16);
        hs.writeUInt32LE(MAGIC, 0);
        hs.writeUInt32LE(HS_SLOT, 4);
        hs.writeUInt32LE(0, 8);
        hs.writeUInt32LE(1, 12);
        sock.write(hs);
        const frameBuf = Buffer.alloc(frameBytes, 120);
        addon.writeShmSlot(h, 0, frameBuf);
      }
      return;
    }

    if (cfg.shm_protocol === "shm_nv12_v2" && mode === "downgrade") {
      const hs = Buffer.alloc(16);
      hs.writeUInt32LE(MAGIC, 0);
      hs.writeUInt32LE(HS_SLOT, 4);
      hs.writeUInt32LE(0, 8);
      hs.writeUInt32LE(0, 12);
      sock.write(hs);
      const hdr = Buffer.alloc(4);
      const buf = Buffer.alloc(frameBytes, 160);
      for (let f = 0; f < frames; f++) {
        hdr.writeUInt32LE(f, 0);
        sock.write(hdr);
        sock.write(buf);
      }
      sock.end();
      return;
    }

    if (cfg.shm_protocol === "shm_nv12_v2" && addon && cfg.shm_name) {
      const slots = cfg.shm_slots || 8;
      const handle = addon.openShm(cfg.shm_name, frameBytes * slots);
      const hs = Buffer.alloc(16);
      hs.writeUInt32LE(MAGIC, 0);
      hs.writeUInt32LE(HS_SLOT, 4);
      hs.writeUInt32LE(0, 8);
      hs.writeUInt32LE(1, 12);
      sock.write(hs);

      const startFrame = Number(cfg.start_frame || 0);
      const frameStep = Math.max(1, Number(cfg.frame_step || 1));
      const expectedLocal = startFrame >= frames ? 0 : (Math.floor((frames - 1 - startFrame) / frameStep) + 1);
      const freeSlots = Array.from({ length: slots }, (_, i) => slots - 1 - i);
      let nextFrame = startFrame;
      let acks = 0;
      let ackCarry = Buffer.alloc(0);

      const pump = () => {
        while (nextFrame < frames && freeSlots.length > 0) {
          const slot = freeSlots.pop();
          const f = nextFrame;
          nextFrame += frameStep;
          const pix = Buffer.allocUnsafe(frameBytes);
          for (let i = 0; i < frameBytes; i += 4) {
            pix[i] = (f * 15) & 255;
            pix[i + 1] = 100;
            pix[i + 2] = 200;
            pix[i + 3] = 255;
          }
          addon.writeShmSlot(handle, slot * frameBytes, pix);
          const ctrl = Buffer.allocUnsafe(16);
          ctrl.writeUInt32LE(MAGIC, 0);
          ctrl.writeUInt32LE(slot, 4);
          ctrl.writeUInt32LE(f, 8);
          ctrl.writeUInt32LE(0, 12);
          sock.write(ctrl);
        }
      };

      sock.on("data", (chunk) => {
        const b = ackCarry.length ? Buffer.concat([ackCarry, chunk]) : chunk;
        let off = 0;
        while (off + 4 <= b.length) {
          const s = b.readUInt32LE(off);
          off += 4;
          freeSlots.push(s);
          acks++;
        }
        ackCarry = off < b.length ? Buffer.from(b.subarray(off)) : Buffer.alloc(0);
        if (acks >= expectedLocal) {
          addon.closeShm(handle);
          sock.end();
        } else {
          pump();
        }
      });
      pump();
    }
  };
  sock.on("data", onHeader);
});

if (fs.existsSync(sockPath)) fs.unlinkSync(sockPath);
server.listen(sockPath, () => {
  process.stdout.write(JSON.stringify({
    event: "skia_pool_listening",
    socket: sockPath,
    shm_nv12_v2: Boolean(addon),
    warm_workers: 2
  }) + "\n");
});
"#;
        std::fs::write(wb_scripts.join("skia_persistent_pool.mjs"), mock_pool).unwrap();

        let node_bin = if Path::new("/opt/homebrew/bin/node").is_file() {
            "/opt/homebrew/bin/node".to_string()
        } else {
            "node".to_string()
        };
        let audio = tmp.join("sil.wav");
        let st = std::process::Command::new("ffmpeg")
            .args([
                "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono",
                "-t", "2.0", audio.to_str().unwrap(),
            ])
            .status()
            .unwrap();
        assert!(st.success());
        std::fs::write(
            tmp.join("score.json"),
            serde_json::json!({
                "duration": 1.0,
                "shots": [{ "id": "s1", "start": 0.0, "end": 1.0 }]
            })
            .to_string(),
        )
        .unwrap();

        let pool = SkiaPersistentPoolSet::new(tmp.join("workbench"), node_bin.clone(), 2, 2, true);
        pool.warm_all("sha_v090").await;
        let health = pool.status().await;
        assert!(health.warm);
        assert!(health.shm_nv12_v2);
        assert_eq!(health.transport, "shm_nv12_v2");

        let enc = EncoderInfo {
            name: "libx264".into(),
            args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()],
        };

        // 1) Happy path: 24 frames > 8 slots exercises full ring wrap-around + 4B ACK recycling + in-place QA50 + SIMD NV12!
        let out_shm = tmp.join("out_shm.mp4");
        let cfg_shm = RenderConfig {
            project_root: tmp.clone(),
            audio: audio.clone(),
            output: out_shm.clone(),
            fps: 24,
            width: 320,
            height: 180,
            clean: true,
            skia_workers: Some(2),
            skia_gpu: false,
            qa_grid_out: None,
            qa_report_out: None,
            film_bundle: None,
            codec: None,
            simulate_hang_ms: None,
            required_sub_engines: None,
            isolated_subprocess: false,
            engine_id: None,
            engine_params: Some(serde_json::json!({ "test_mode": "shm_ok" })),
            qa_profile: None,
            theme_tokens: None,
            alpha: false,
            time_offset_sec: None,
        };
        let r1 = run_render_job_with_watchdog(
            &tmp.join("workbench"),
            &node_bin,
            &enc,
            &cfg_shm,
            2,
            Some(&pool),
            "sha_v090",
            Duration::from_secs(20),
        )
        .await
        .unwrap();
        assert_eq!(r1.transport_protocol, "shm_nv12_v2");
        assert_eq!(r1.pixel_format_in, "nv12");
        assert_eq!(r1.frames, 48);
        assert_eq!(r1.skia_workers_used, 4);
        assert_eq!(r1.qa_inline.sampled_shots, 1);
        assert!(out_shm.is_file());

        // 2) Graceful downgrade path: Node sends flags=0 -> seamlessly falls back to uds_rgba_v1 + rgba!
        let out_dg = tmp.join("out_dg.mp4");
        let mut cfg_dg = cfg_shm.clone();
        cfg_dg.output = out_dg.clone();
        cfg_dg.engine_params = Some(serde_json::json!({ "test_mode": "downgrade" }));
        let r2 = run_render_job_with_watchdog(
            &tmp.join("workbench"),
            &node_bin,
            &enc,
            &cfg_dg,
            2,
            Some(&pool),
            "sha_v090",
            Duration::from_secs(20),
        )
        .await
        .unwrap();
        assert_eq!(r2.transport_protocol, "uds_rgba_v1");
        assert_eq!(r2.pixel_format_in, "rgba");
        assert_eq!(r2.frames, 48);
        assert!(out_dg.is_file());

        // 3) Fault-injection path: mid-render hang with active SHM + grandchild `sleep 300` -> timeout reaps PGID & unlinks SHM!
        let grandchild_pid_file = tmp.join("grandchild.pid");
        let mut cfg_hang = cfg_shm.clone();
        cfg_hang.output = tmp.join("out_hang.mp4");
        cfg_hang.engine_params = Some(serde_json::json!({
            "test_mode": "hang_mid_render",
            "pid_file": grandchild_pid_file,
        }));
        let hang_res = run_render_job_with_watchdog(
            &tmp.join("workbench"),
            &node_bin,
            &enc,
            &cfg_hang,
            2,
            Some(&pool),
            "sha_v090",
            Duration::from_millis(400),
        )
        .await;
        assert!(hang_res.is_err());
        assert!(hang_res.unwrap_err().starts_with("render_job_timeout:"));
        tokio::time::sleep(Duration::from_millis(120)).await;

        if grandchild_pid_file.is_file() {
            if let Ok(gpid) = std::fs::read_to_string(&grandchild_pid_file).unwrap().trim().parse::<i32>() {
                let alive = unsafe { libc::kill(gpid, 0) == 0 };
                assert!(!alive, "orphan grandchild PID {gpid} must be reaped after timeout!");
            }
        }
        if Path::new("/dev/shm").is_dir() {
            let prefix = format!("opl_r_{:x}_", std::process::id());
            let leaked: Vec<_> = std::fs::read_dir("/dev/shm")
                .unwrap()
                .flatten()
                .filter(|e| e.file_name().to_string_lossy().starts_with(&prefix))
                .collect();
            assert!(leaked.is_empty(), "leaked /dev/shm entries: {leaked:?}");
        }

        pool.shutdown_all().await;
        let _ = std::fs::remove_dir_all(&tmp);
    }
}
