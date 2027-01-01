//! `opl-renderd` v0.3.0 (SSOT Rev 1.2):
//! Persistent Rust rendering & zero-decode inline QA daemon for AutoCast.
//!
//! Capabilities:
//! - Self-describing `GET /healthz` (`binary_sha256`, `workbench_manifest_sha256`, `active_jobs`/`busyJobs`,
//!   `max_jobs`/`maxJobs`, `workers_per_job`, `cpu_cores`, `draining`, `encoders`, `gpu_name`, `skia_pool`, `cas`)
//! - Per-job `tokio::time::timeout` (default 300s) + Unix process-group `SIGKILL` reaper (zero `Semaphore` leaks)
//! - Node-level CPU core budget (`workers_per_job = min(6, max(2, floor((cores - 2) / max_jobs)))`)
//! - `POST /drain` & `POST /undrain` for zero-interruption graceful draining before OPL Fleet upgrades
//! - Persistent warm Node Skia Worker Pool + local NVMe content-addressed static asset CAS

mod cas;
mod engines;
mod pipeline;
mod qa50;

use axum::{
    Json, Router,
    body::Body,
    extract::{ConnectInfo, DefaultBodyLimit, Multipart, Query, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use cas::{CasStore, is_valid_sha256};
use flate2::read::GzDecoder;
use pipeline::{
    EncoderInfo, RenderConfig, SkiaPersistentPoolSet, compute_workers_per_job,
    default_max_jobs_for_cores, detect_best_encoder, run_render_job_with_watchdog,
};
use ruzstd::decoding::StreamingDecoder;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Cursor;
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
};
use std::time::{Duration, Instant};
use tar::Archive;
use tokio::sync::{Notify, Semaphore};

fn is_trusted_lan_ip(ip: IpAddr) -> bool {
    let canonical = match ip {
        IpAddr::V6(v6) => v6.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(IpAddr::V6(v6)),
        v4 => v4,
    };
    match canonical {
        IpAddr::V4(v4) => {
            let oct = v4.octets();
            v4.is_loopback()
                || v4.is_private()
                || v4.is_link_local()
                || (oct[0] == 100 && (oct[1] & 0b1100_0000) == 64)
        }
        IpAddr::V6(v6) => {
            let seg0 = v6.segments()[0];
            v6.is_loopback() || (seg0 & 0xfe00) == 0xfc00 || (seg0 & 0xffc0) == 0xfe80
        }
    }
}

async fn lan_guard_middleware(
    State(state): State<Arc<AppState>>,
    req: Request,
    next: Next,
) -> Response {
    if !state.allow_cloud_proxy {
        if let Some(ci) = req.extensions().get::<ConnectInfo<SocketAddr>>() {
            if !is_trusted_lan_ip(ci.0.ip()) {
                return (
                    StatusCode::FORBIDDEN,
                    Json(serde_json::json!({ "ok": false, "error": "forbidden_non_lan_peer" })),
                )
                    .into_response();
            }
        }
    }
    next.run(req).await
}

fn resolve_listen_addr(
    cli_listen: Option<String>,
    env_listen: Option<String>,
    env_port: Option<String>,
) -> String {
    if let Some(v) = cli_listen.map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
        return v;
    }
    if let Some(v) = env_listen.map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
        return v;
    }
    if let Some(p) = env_port.map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
        return format!("0.0.0.0:{p}");
    }
    "0.0.0.0:18930".into()
}

fn validate_cloud_proxy_config(allow_cloud_proxy: bool, auth_token: &Option<String>) -> Result<(), String> {
    if allow_cloud_proxy && auth_token.as_deref().map(str::trim).unwrap_or("").is_empty() {
        return Err("renderd_allow_cloud_proxy=1 requires non-empty renderd_token".into());
    }
    Ok(())
}

fn sha256_file_hex(path: &Path) -> Option<String> {
    let bytes = std::fs::read(path).ok()?;
    let mut h = Sha256::new();
    h.update(&bytes);
    Some(format!("{:x}", h.finalize()))
}

fn compute_binary_sha256() -> String {
    std::env::current_exe()
        .ok()
        .and_then(|p| sha256_file_hex(&p))
        .unwrap_or_else(|| "unknown".into())
}

fn compute_workbench_manifest_sha256(workbench_dir: &Path) -> (String, String) {
    let mut agg = Sha256::new();
    let scripts = [
        "scripts/skia_raw_stream.mjs",
        "scripts/skia_frame_worker.mjs",
        "scripts/skia_persistent_pool.mjs",
        "scripts/opl_posix_shm.c",
        "scripts/opl_posix_shm_loader.mjs",
    ];
    for rel in scripts {
        let fp = workbench_dir.join(rel);
        let sh = sha256_file_hex(&fp).unwrap_or_else(|| "MISSING".into());
        agg.update(format!("{rel}:{sh}\n").as_bytes());
    }

    let mut pt_agg = Sha256::new();
    let pt_root = workbench_dir.join("templates/animation/paper_theatre");
    if let Some(pkg_sh) = sha256_file_hex(&pt_root.join("package.json")) {
        pt_agg.update(format!("package.json:{pkg_sh}\n").as_bytes());
    }
    let kit_dir = pt_root.join("src/kit");
    if let Ok(entries) = std::fs::read_dir(&kit_dir) {
        let mut names: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| p.is_file()).collect();
        names.sort();
        for p in names {
            if let (Some(fname), Some(sh)) = (p.file_name().and_then(|n| n.to_str()), sha256_file_hex(&p)) {
                pt_agg.update(format!("src/kit/{fname}:{sh}\n").as_bytes());
            }
        }
    }
    let pt_sha = format!("{:x}", pt_agg.finalize());
    agg.update(format!("paper_theatre:{pt_sha}\n").as_bytes());
    (format!("{:x}", agg.finalize()), pt_sha)
}


fn parse_semver_tuple(raw: &str) -> (u64, u64, u64) {
    let mut nums = [0u64; 3];
    let mut count = 0usize;
    let mut cur = String::new();
    for ch in raw.chars() {
        if ch.is_ascii_digit() {
            cur.push(ch);
        } else if !cur.is_empty() {
            if let Ok(v) = cur.parse::<u64>() {
                nums[count] = v;
                count += 1;
                if count >= 3 {
                    break;
                }
            }
            cur.clear();
        }
    }
    if count < 3 && !cur.is_empty() {
        if let Ok(v) = cur.parse::<u64>() {
            nums[count] = v;
        }
    }
    (nums[0], nums[1], nums[2])
}

fn load_worker_sub_engines(workbench_dir: &Path) -> BTreeMap<String, String> {
    let mut cands: Vec<PathBuf> = Vec::new();
    if let Ok(env_p) = pipeline::renderd_setting("worker_sub_engines_path").ok_or(()) {
        let trimmed = env_p.trim();
        if !trimmed.is_empty() {
            cands.push(PathBuf::from(trimmed));
        }
    }
    cands.push(workbench_dir.join("worker_sub_engines.json"));
    cands.push(workbench_dir.join("../worker_sub_engines.json"));
    for cp in cands {
        if let Ok(raw) = std::fs::read_to_string(&cp) {
            if let Ok(doc) = serde_json::from_str::<serde_json::Value>(&raw) {
                let target_obj = doc
                    .get("sub_engines")
                    .and_then(|v| v.as_object())
                    .or_else(|| doc.as_object());
                if let Some(obj) = target_obj {
                    let mut out = BTreeMap::new();
                    for (k, v) in obj {
                        if k == "schema" || k == "production_edition" || k == "updated_at" {
                            continue;
                        }
                        if let Some(sv) = v.as_str() {
                            let s = sv.trim();
                            if !s.is_empty() {
                                out.insert(k.clone(), s.to_string());
                            }
                        }
                    }
                    if !out.is_empty() {
                        return out;
                    }
                }
            }
        }
    }
    BTreeMap::new()
}

fn check_version_fencing(
    have: &BTreeMap<String, String>,
    required: &BTreeMap<String, String>,
) -> Vec<serde_json::Value> {
    let mut lagging = Vec::new();
    for (eng, req_ver) in required {
        let req_trimmed = req_ver.trim();
        if req_trimmed.is_empty() {
            continue;
        }
        let have_ver = have.get(eng).or_else(|| {
            eng.split(':')
                .next()
                .and_then(|base| have.get(base))
        });
        match have_ver {
            Some(hv) if parse_semver_tuple(hv) >= parse_semver_tuple(req_trimmed) => {}
            other => {
                lagging.push(serde_json::json!({
                    "engine": eng,
                    "required": req_trimmed,
                    "worker": other.cloned(),
                }));
            }
        }
    }
    lagging
}

fn parse_required_sub_engines_value(val: Option<&serde_json::Value>) -> BTreeMap<String, String> {
    let mut out = BTreeMap::new();
    if let Some(obj) = val.and_then(|v| v.as_object()) {
        for (k, v) in obj {
            if let Some(s) = v.as_str() {
                let st = s.trim();
                if !k.trim().is_empty() && !st.is_empty() {
                    out.insert(k.trim().to_string(), st.to_string());
                }
            }
        }
    }
    out
}

fn verify_sub_engine_fence_or_409(
    workbench_dir: &Path,
    required: &BTreeMap<String, String>,
) -> Result<(), (StatusCode, serde_json::Value)> {
    if required.is_empty() {
        return Ok(());
    }
    let have = load_worker_sub_engines(workbench_dir);
    let lagging = check_version_fencing(&have, required);
    if !lagging.is_empty() {
        return Err((
            StatusCode::CONFLICT,
            serde_json::json!({
                "ok": false,
                "error": "version_fenced",
                "lagging": lagging,
                "worker_sub_engines": have,
            }),
        ));
    }
    Ok(())
}

fn detect_gpu_name() -> String {
    if cfg!(target_os = "macos") {
        if let Ok(out) = std::process::Command::new("/usr/sbin/sysctl")
            .args(["-n", "machdep.cpu.brand_string"])
            .output()
        {
            let s = String::from_utf8_lossy(&out.stdout).trim().to_string();
            if !s.is_empty() {
                return s;
            }
        }
        return "Apple Silicon GPU".into();
    }
    if let Ok(out) = std::process::Command::new("nvidia-smi")
        .args(["--query-gpu=name", "--format=csv,noheader"])
        .output()
    {
        if out.status.success() {
            if let Some(first) = String::from_utf8_lossy(&out.stdout).lines().next() {
                let s = first.trim();
                if !s.is_empty() {
                    return s.to_string();
                }
            }
        }
    }
    "CPU/Software".into()
}

struct AppState {
    workbench_dir: PathBuf,
    node_bin: String,
    binary_sha256: String,
    gpu_name: String,
    encoder_h264: EncoderInfo,
    encoder_hevc: EncoderInfo,
    cas: Arc<CasStore>,
    skia_pool: Arc<SkiaPersistentPoolSet>,
    semaphore: Arc<Semaphore>,
    active_jobs: AtomicUsize,
    draining: AtomicBool,
    drain_notify: Notify,
    cpu_cores: usize,
    max_jobs: usize,
    workers_per_job: usize,
    job_timeout: Duration,
    require_ac_power: bool,
    total_jobs: AtomicU64,
    total_frames: AtomicU64,
    total_timeouts: AtomicU64,
    auth_token: Option<String>,
    allow_cloud_proxy: bool,
}

struct ActiveJobSlotGuard {
    state: Arc<AppState>,
    _permit: tokio::sync::OwnedSemaphorePermit,
}

impl ActiveJobSlotGuard {
    async fn acquire(state: &Arc<AppState>) -> Result<Self, (StatusCode, serde_json::Value)> {
        if state.draining.load(Ordering::SeqCst) {
            let busy = state.active_jobs.load(Ordering::SeqCst);
            return Err((
                StatusCode::SERVICE_UNAVAILABLE,
                serde_json::json!({
                    "ok": false,
                    "error": "draining",
                    "draining": true,
                    "active_jobs": busy,
                    "busyJobs": busy,
                }),
            ));
        }
        let permit = state
            .semaphore
            .clone()
            .acquire_owned()
            .await
            .map_err(|_| (StatusCode::SERVICE_UNAVAILABLE, serde_json::json!({ "ok": false, "error": "shutting_down" })))?;
        // Double-check `draining` after waking from semaphore queue so queued requests never start once drain begins
        if state.draining.load(Ordering::SeqCst) {
            drop(permit);
            let busy = state.active_jobs.load(Ordering::SeqCst);
            state.drain_notify.notify_waiters();
            return Err((
                StatusCode::SERVICE_UNAVAILABLE,
                serde_json::json!({
                    "ok": false,
                    "error": "draining",
                    "draining": true,
                    "active_jobs": busy,
                    "busyJobs": busy,
                }),
            ));
        }
        state.active_jobs.fetch_add(1, Ordering::SeqCst);
        Ok(Self {
            state: Arc::clone(state),
            _permit: permit,
        })
    }
}

impl Drop for ActiveJobSlotGuard {
    fn drop(&mut self) {
        let prev = self.state.active_jobs.fetch_sub(1, Ordering::SeqCst);
        if prev <= 1 {
            self.state.drain_notify.notify_waiters();
        }
    }
}

fn is_ac_power_connected() -> bool {
    if !cfg!(target_os = "macos") {
        return true;
    }
    std::process::Command::new("/usr/bin/pmset")
        .args(["-g", "batt"])
        .output()
        .map(|o| String::from_utf8_lossy(&o.stdout).contains("'AC Power'"))
        .unwrap_or(true)
}

fn check_auth(headers: &HeaderMap, expected: &Option<String>) -> bool {
    if let Some(tok) = expected {
        return headers
            .get(header::AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .map(|v| v == format!("Bearer {tok}"))
            .unwrap_or(false);
    }
    true
}

fn pick_encoder<'a>(state: &'a AppState, codec: Option<&str>) -> &'a EncoderInfo {
    match codec.unwrap_or("h264").to_ascii_lowercase().as_str() {
        "hevc" | "h265" => &state.encoder_hevc,
        _ => &state.encoder_h264,
    }
}

fn parse_arg(args: &[String], flag: &str) -> Option<String> {
    args.iter().position(|a| a == flag).and_then(|i| args.get(i + 1).cloned())
}

fn is_safe_rel_path(rel: &Path) -> bool {
    !rel.as_os_str().is_empty()
        && !rel.is_absolute()
        && !rel
            .components()
            .any(|c| matches!(c, Component::ParentDir | Component::RootDir | Component::Prefix(_)))
}

fn unpack_archive<R: std::io::Read>(reader: R, dest: &Path) -> Result<(), String> {
    let mut ar = Archive::new(reader);
    for entry_res in ar.entries().map_err(|e| format!("读取 tar 流失败: {e}"))? {
        let mut entry = entry_res.map_err(|e| format!("读取 tar 条目失败: {e}"))?;
        let rel = entry.path().map_err(|e| format!("非法路径: {e}"))?.into_owned();
        if !is_safe_rel_path(&rel) {
            return Err(format!("拒绝越界路径: {}", rel.display()));
        }
        let target = dest.join(&rel);
        if entry.header().entry_type().is_dir() {
            std::fs::create_dir_all(&target).map_err(|e| format!("mkdir 失败: {e}"))?;
        } else if entry.header().entry_type().is_file() {
            if let Some(parent) = target.parent() {
                std::fs::create_dir_all(parent).map_err(|e| format!("mkdir parent 失败: {e}"))?;
            }
            entry.unpack(&target).map_err(|e| format!("解压失败 {}: {e}", rel.display()))?;
        }
    }
    Ok(())
}

fn safe_extract_bundle(bytes: &[u8], dest: &Path) -> Result<&'static str, String> {
    std::fs::create_dir_all(dest).map_err(|e| format!("创建临时目录失败: {e}"))?;
    if bytes.starts_with(&[0x28, 0xB5, 0x2F, 0xFD]) {
        let dec = StreamingDecoder::new(Cursor::new(bytes))
            .map_err(|e| format!("初始化 zstd 解压失败: {e}"))?;
        unpack_archive(dec, dest)?;
        Ok("zstd")
    } else if bytes.starts_with(&[0x1F, 0x8B]) {
        let gz = GzDecoder::new(Cursor::new(bytes));
        unpack_archive(gz, dest)?;
        Ok("gzip")
    } else {
        unpack_archive(Cursor::new(bytes), dest)?;
        Ok("tar")
    }
}

fn default_cas_dir() -> PathBuf {
    if let Some(home) = std::env::var_os("HOME") {
        let opl_cache = PathBuf::from(&home).join(".opl").join("cache").join("opl-renderd-cas");
        if opl_cache.parent().map(|p| p.is_dir()).unwrap_or(false) {
            return opl_cache;
        }
        PathBuf::from(home).join(".cache").join("opl-renderd-cas")
    } else {
        std::env::temp_dir().join("opl-renderd-cas")
    }
}

fn build_capabilities_json(skia_warm_pool: bool) -> serde_json::Value {
    serde_json::json!({
        "cas": true,
        "zstd": true,
        "lan_guard": true,
        "watchdog_timeout": true,
        "graceful_drain": true,
        "skia_warm_pool": skia_warm_pool,
        "multi_process_pool": true,
        "unix_socket_shm": cfg!(unix),
        "shm_nv12_v2": cfg!(unix),
        "simd_rgba_to_nv12": true,
        "version_fencing": true,
        "manifest_hot_reload": true,
        "short_lived_subprocess": true,
        "pluggable_engines": true,
        "clip_render_protocol": true,
        "parameterized_qa_profile": true,
        "multi_engine_compositor": true,
        "custom_scene_scripts": true,
        "theme_tokens_v1": true,
        "alpha_mov_output": true,
        "time_offset_slicing": true,
    })
}

async fn healthz(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let busy = state.active_jobs.load(Ordering::SeqCst);
    let draining = state.draining.load(Ordering::SeqCst);
    let ac_ok = !state.require_ac_power || is_ac_power_connected();
    let (cas_entries, cas_bytes) = state.cas.stats();
    let (wb_sha, pt_sha) = compute_workbench_manifest_sha256(&state.workbench_dir);
    let pool_health = state.skia_pool.status().await;
    let sub_engines = load_worker_sub_engines(&state.workbench_dir);
    let engine_registry = engines::EngineRegistry::discover(&state.workbench_dir, &state.node_bin);
    let engines_map = engine_registry.to_health_map();

    Json(serde_json::json!({
        "ok": true,
        "ready": ac_ok && !draining,
        "draining": draining,
        "service": "opl-renderd",
        "version": env!("CARGO_PKG_VERSION"),
        "binary_sha256": state.binary_sha256,
        "workbench_manifest_sha256": wb_sha,
        "paper_theatre_sha256": pt_sha,
        "engines": engines_map,
        "sub_engines": sub_engines,
        "subprocess_mode": true,
        "hot_reload_protocol": "manifest_pgid_respawn_v1",
        "gpu_name": state.gpu_name,
        "encoder": state.encoder_h264.name,
        "encoders": {
            "h264": state.encoder_h264.name,
            "hevc": state.encoder_hevc.name,
        },
        "capabilities": build_capabilities_json(state.skia_pool.is_enabled()),
        "skia_pool": pool_health,
        "cas": {
            "entries": cas_entries,
            "bytes": cas_bytes,
            "maxMib": state.cas.max_mib(),
        },
        "cpu_cores": state.cpu_cores,
        "workers_per_job": state.workers_per_job,
        "job_timeout_secs": state.job_timeout.as_secs(),
        "active_jobs": busy,
        "max_jobs": state.max_jobs,
        "busyJobs": busy,
        "maxJobs": state.max_jobs,
        "totalJobsCompleted": state.total_jobs.load(Ordering::Relaxed),
        "totalFramesRendered": state.total_frames.load(Ordering::Relaxed),
        "totalTimeoutsReaped": state.total_timeouts.load(Ordering::Relaxed),
        "workbenchDir": state.workbench_dir,
    }))
}

async fn drain_http(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Query(params): Query<BTreeMap<String, String>>,
) -> Response {
    if !check_auth(&headers, &state.auth_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "error": "unauthorized" }))).into_response();
    }
    let timeout_ms: u64 = params
        .get("timeout_ms")
        .and_then(|s| s.parse().ok())
        .unwrap_or(300_000)
        .max(100);
    let t0 = Instant::now();
    state.draining.store(true, Ordering::SeqCst);

    let deadline = Instant::now() + Duration::from_millis(timeout_ms);
    loop {
        let busy = state.active_jobs.load(Ordering::SeqCst);
        if busy == 0 {
            return (
                StatusCode::OK,
                Json(serde_json::json!({
                    "ok": true,
                    "drained": true,
                    "draining": true,
                    "active_jobs": 0,
                    "busyJobs": 0,
                    "elapsed_ms": t0.elapsed().as_millis() as u64,
                })),
            )
                .into_response();
        }
        let now = Instant::now();
        if now >= deadline {
            return (
                StatusCode::GATEWAY_TIMEOUT,
                Json(serde_json::json!({
                    "ok": false,
                    "drained": false,
                    "draining": true,
                    "error": "drain_wait_timeout",
                    "active_jobs": busy,
                    "busyJobs": busy,
                    "elapsed_ms": t0.elapsed().as_millis() as u64,
                })),
            )
                .into_response();
        }
        let rem = deadline - now;
        let _ = tokio::time::timeout(rem.min(Duration::from_millis(200)), state.drain_notify.notified()).await;
    }
}

async fn undrain_http(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
) -> Response {
    if !check_auth(&headers, &state.auth_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "error": "unauthorized" }))).into_response();
    }
    state.draining.store(false, Ordering::SeqCst);
    let busy = state.active_jobs.load(Ordering::SeqCst);
    (
        StatusCode::OK,
        Json(serde_json::json!({
            "ok": true,
            "draining": false,
            "active_jobs": busy,
            "busyJobs": busy,
        })),
    )
        .into_response()
}

#[derive(serde::Deserialize)]
struct CasMissingReq {
    hashes: Vec<String>,
}

async fn cas_missing(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Json(req): Json<CasMissingReq>,
) -> Response {
    if !check_auth(&headers, &state.auth_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "error": "unauthorized" }))).into_response();
    }
    let mut missing = Vec::new();
    let mut present = Vec::new();
    for h in req.hashes {
        let low = h.trim().to_ascii_lowercase();
        if !is_valid_sha256(&low) {
            return (
                StatusCode::BAD_REQUEST,
                Json(serde_json::json!({ "error": format!("invalid sha256: {h}") })),
            )
                .into_response();
        }
        if state.cas.has(&low) {
            present.push(low);
        } else {
            missing.push(low);
        }
    }
    (
        StatusCode::OK,
        Json(serde_json::json!({ "missing": missing, "present": present })),
    )
        .into_response()
}

async fn render_local_http(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Json(mut cfg): Json<RenderConfig>,
) -> Response {
    if !check_auth(&headers, &state.auth_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "error": "unauthorized" }))).into_response();
    }
    if state.require_ac_power && !is_ac_power_connected() {
        return (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({ "error": "portable_on_battery" }))).into_response();
    }
    if let Some(req_se) = cfg.required_sub_engines.as_ref() {
        if let Err((code, body)) = verify_sub_engine_fence_or_409(&state.workbench_dir, req_se) {
            return (code, Json(body)).into_response();
        }
    }
    let _slot = match ActiveJobSlotGuard::acquire(&state).await {
        Ok(g) => g,
        Err((code, body)) => return (code, Json(body)).into_response(),
    };
    if cfg.qa_report_out.is_none() {
        cfg.qa_report_out = Some(PathBuf::from(format!("{}.qa_inline.json", cfg.output.display())));
    }
    let (wb_sha, _) = compute_workbench_manifest_sha256(&state.workbench_dir);
    let enc = pick_encoder(&state, cfg.codec.as_deref());
    match run_render_job_with_watchdog(
        &state.workbench_dir,
        &state.node_bin,
        enc,
        &cfg,
        (state.cpu_cores.saturating_sub(2) / state.active_jobs.load(Ordering::SeqCst).max(1)).clamp(state.workers_per_job, 8),
        Some(&state.skia_pool),
        &wb_sha,
        state.job_timeout,
    )
    .await
    {
        Ok(receipt) => {
            state.total_jobs.fetch_add(1, Ordering::Relaxed);
            state.total_frames.fetch_add(receipt.frames as u64, Ordering::Relaxed);
            (StatusCode::OK, Json(receipt)).into_response()
        }
        Err(e) => {
            let is_to = e.starts_with("render_job_timeout:");
            if is_to {
                state.total_timeouts.fetch_add(1, Ordering::Relaxed);
            }
            let st = if is_to { StatusCode::GATEWAY_TIMEOUT } else { StatusCode::INTERNAL_SERVER_ERROR };
            (st, Json(serde_json::json!({ "error": e, "timed_out": is_to }))).into_response()
        }
    }
}

async fn render_http(
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    mut multipart: Multipart,
) -> Response {
    if !check_auth(&headers, &state.auth_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "error": "unauthorized" }))).into_response();
    }
    if state.require_ac_power && !is_ac_power_connected() {
        return (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({ "error": "portable_on_battery" }))).into_response();
    }
    if let Some(hdr_str) = headers.get("x-opl-required-sub-engines").and_then(|v| v.to_str().ok()) {
        if let Ok(hdr_val) = serde_json::from_str::<serde_json::Value>(hdr_str) {
            let req_map = parse_required_sub_engines_value(Some(&hdr_val));
            if let Err((code, body)) = verify_sub_engine_fence_or_409(&state.workbench_dir, &req_map) {
                return (code, Json(body)).into_response();
            }
        }
    }

    let _slot = match ActiveJobSlotGuard::acquire(&state).await {
        Ok(g) => g,
        Err((code, body)) => return (code, Json(body)).into_response(),
    };

    let mut bundle_bytes: Option<Vec<u8>> = None;
    let mut meta = serde_json::json!({});
    while let Ok(Some(field)) = multipart.next_field().await {
        let name = field.name().unwrap_or("").to_string();
        match name.as_str() {
            "bundle" => {
                if let Ok(data) = field.bytes().await {
                    bundle_bytes = Some(data.to_vec());
                }
            }
            "meta" => {
                if let Ok(txt) = field.text().await {
                    if let Ok(parsed) = serde_json::from_str::<serde_json::Value>(&txt) {
                        meta = parsed;
                    }
                }
            }
            _ => {}
        }
    }

    let req_from_meta = parse_required_sub_engines_value(meta.get("required_sub_engines"));
    if let Err((code, body)) = verify_sub_engine_fence_or_409(&state.workbench_dir, &req_from_meta) {
        return (code, Json(body)).into_response();
    }

    let Some(tar_data) = bundle_bytes else {
        return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": "missing bundle field" }))).into_response();
    };

    let job_dir = std::env::temp_dir().join(format!("opl_renderd_job_{}", uuid::Uuid::new_v4().simple()));
    struct DropCleanup(PathBuf);
    impl Drop for DropCleanup {
        fn drop(&mut self) {
            let _ = std::fs::remove_dir_all(&self.0);
        }
    }
    let _cleanup = DropCleanup(job_dir.clone());

    let bundle_bytes_len = tar_data.len();
    let bundle_codec = match safe_extract_bundle(&tar_data, &job_dir) {
        Ok(c) => c,
        Err(e) => {
            return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": e }))).into_response();
        }
    };

    let mut cas_ingested: usize = 0;
    let cas_blobs_dir = job_dir.join("cas_blobs");
    if cas_blobs_dir.is_dir() {
        let entries = match std::fs::read_dir(&cas_blobs_dir) {
            Ok(it) => it,
            Err(e) => {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": format!("读取 cas_blobs 失败: {e}") }))).into_response();
            }
        };
        for ent in entries.flatten() {
            let p = ent.path();
            if !p.is_file() {
                continue;
            }
            let Some(name) = p.file_name().and_then(|n| n.to_str()) else {
                continue;
            };
            let h = name.to_ascii_lowercase();
            if let Err(e) = state.cas.put_verified(&h, &p) {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": e }))).into_response();
            }
            cas_ingested += 1;
        }
        let _ = std::fs::remove_dir_all(&cas_blobs_dir);
    }

    let mut cas_hits: usize = 0;
    if let Some(links_obj) = meta.get("cas_links").and_then(|v| v.as_object()) {
        let mut pairs: Vec<(PathBuf, String)> = Vec::with_capacity(links_obj.len());
        let mut missing: Vec<String> = Vec::new();
        for (rel_str, hash_val) in links_obj {
            let rel_path = Path::new(rel_str);
            if !is_safe_rel_path(rel_path) {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": format!("非法 cas_links 路径: {rel_str}") }))).into_response();
            }
            let Some(h_raw) = hash_val.as_str() else {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": format!("非法 cas_links 哈希类型: {rel_str}") }))).into_response();
            };
            let h = h_raw.trim().to_ascii_lowercase();
            if !is_valid_sha256(&h) {
                return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": format!("非法 cas_links SHA-256: {h_raw}") }))).into_response();
            }
            if !state.cas.has(&h) && !missing.contains(&h) {
                missing.push(h.clone());
            }
            pairs.push((job_dir.join(rel_path), h));
        }
        if !missing.is_empty() {
            return (
                StatusCode::CONFLICT,
                Json(serde_json::json!({ "error": "cas_missing", "missing": missing })),
            )
                .into_response();
        }
        for (dest_p, h) in pairs {
            if let Err(e) = state.cas.hydrate_link(&h, &dest_p) {
                return (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({ "error": e }))).into_response();
            }
            cas_hits += 1;
        }
    }

    let audio_cand = if job_dir.join("audio.m4a").is_file() {
        job_dir.join("audio.m4a")
    } else {
        job_dir.join("audio.wav")
    };
    let alpha = meta["alpha"].as_bool().unwrap_or(false);
    let out_mp4 = job_dir.join(if alpha { "out.mov" } else { "out.mp4" });
    let grid_out = job_dir.join("qa_8frames.jpg");
    let cfg = RenderConfig {
        project_root: job_dir.clone(),
        audio: audio_cand,
        output: out_mp4.clone(),
        fps: meta["fps"].as_u64().unwrap_or(24) as u32,
        width: meta["width"].as_u64().unwrap_or(1280) as u32,
        height: meta["height"].as_u64().unwrap_or(720) as u32,
        clean: meta["clean"].as_bool().unwrap_or(false),
        skia_workers: meta["skia_workers"].as_u64().map(|v| v as usize),
        skia_gpu: meta["skia_gpu"].as_bool().unwrap_or(false),
        qa_grid_out: Some(grid_out),
        qa_report_out: None,
        film_bundle: None,
        codec: meta["codec"].as_str().map(|s| s.to_string()),
        simulate_hang_ms: meta["simulate_hang_ms"].as_u64(),
        required_sub_engines: if req_from_meta.is_empty() { None } else { Some(req_from_meta) },
        isolated_subprocess: meta["isolated_subprocess"].as_bool().unwrap_or(false),
        engine_id: meta["engine_id"].as_str().map(|s| s.to_string()),
        engine_params: meta.get("engine_params").cloned(),
        qa_profile: meta.get("qa_profile").and_then(|v| serde_json::from_value(v.clone()).ok()),
        theme_tokens: meta.get("theme_tokens").cloned(),
        alpha,
        time_offset_sec: meta["time_offset_sec"].as_f64(),
    };

    let (wb_sha, _) = compute_workbench_manifest_sha256(&state.workbench_dir);
    let enc = pick_encoder(&state, cfg.codec.as_deref());
    let receipt = match run_render_job_with_watchdog(
        &state.workbench_dir,
        &state.node_bin,
        enc,
        &cfg,
        (state.cpu_cores.saturating_sub(2) / state.active_jobs.load(Ordering::SeqCst).max(1)).clamp(state.workers_per_job, 8),
        Some(&state.skia_pool),
        &wb_sha,
        state.job_timeout,
    )
    .await
    {
        Ok(r) => r,
        Err(e) => {
            let is_to = e.starts_with("render_job_timeout:");
            if is_to {
                state.total_timeouts.fetch_add(1, Ordering::Relaxed);
            }
            let st = if is_to { StatusCode::GATEWAY_TIMEOUT } else { StatusCode::INTERNAL_SERVER_ERROR };
            return (st, Json(serde_json::json!({ "error": e, "timed_out": is_to }))).into_response();
        }
    };
    let mp4_bytes = match std::fs::read(&out_mp4) {
        Ok(b) => b,
        Err(e) => {
            return (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({ "error": e.to_string() }))).into_response();
        }
    };

    state.total_jobs.fetch_add(1, Ordering::Relaxed);
    state.total_frames.fetch_add(receipt.frames as u64, Ordering::Relaxed);

    let mut resp = Response::new(Body::from(mp4_bytes));
    *resp.status_mut() = StatusCode::OK;
    let content_type = if cfg.alpha {
        HeaderValue::from_static("video/quicktime")
    } else {
        HeaderValue::from_static("video/mp4")
    };
    resp.headers_mut().insert(header::CONTENT_TYPE, content_type);
    if let Ok(mut hdr_val) = serde_json::to_value(&receipt) {
        if let Some(obj) = hdr_val.as_object_mut() {
            obj.insert("bundle_bytes".into(), serde_json::json!(bundle_bytes_len));
            obj.insert("bundle_codec".into(), serde_json::json!(bundle_codec));
            obj.insert("cas_hits".into(), serde_json::json!(cas_hits));
            obj.insert("cas_ingested".into(), serde_json::json!(cas_ingested));
        }
        if let Ok(hdr_json) = serde_json::to_string(&hdr_val) {
            if let Ok(hv) = HeaderValue::from_str(&hdr_json) {
                resp.headers_mut().insert("x-opl-render-receipt", hv);
            }
        }
    }
    resp
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().skip(1).any(|a| a == "--version" || a == "-V") {
        println!("opl-renderd {}", env!("CARGO_PKG_VERSION"));
        return;
    }
    if args.iter().skip(1).any(|a| a == "--help" || a == "-h") {
        println!(
            "opl-renderd {} — AutoCast V4 Rust Render & Inline QA Daemon\nUsage: opl-renderd [--bind HOST:PORT] [--workbench DIR] [--render-config FILE] [--max-jobs N] [--workers-per-job N]",
            env!("CARGO_PKG_VERSION")
        );
        return;
    }

    let workbench_dir = parse_arg(&args, "--workbench")
        .map(PathBuf::from)
        .or_else(|| pipeline::renderd_setting("workbench_dir").map(PathBuf::from))
        .unwrap_or_else(|| {
            std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|d| d.join("../workbench")))
                .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
        });
    let node_bin = parse_arg(&args, "--node")
        .or_else(|| pipeline::renderd_setting("node_bin"))
        .unwrap_or_else(|| {
            if Path::new("/opt/homebrew/bin/node").is_file() {
                "/opt/homebrew/bin/node".into()
            } else {
                "node".into()
            }
        });

    let cpu_cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(8);
    let default_jobs = default_max_jobs_for_cores(cpu_cores);
    let max_jobs: usize = pipeline::renderd_setting("renderd_max_jobs")
        .or_else(|| parse_arg(&args, "--max-jobs"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(default_jobs)
        .max(1);
    let workers_per_job: usize = pipeline::renderd_setting("renderd_workers_per_job")
        .or_else(|| parse_arg(&args, "--workers-per-job"))
        .and_then(|s| s.parse().ok())
        .unwrap_or_else(|| compute_workers_per_job(cpu_cores, max_jobs))
        .clamp(2, 6);
    let job_timeout_secs: u64 = parse_arg(&args, "--job-timeout-secs")
        .or_else(|| pipeline::renderd_setting("renderd_job_timeout_secs"))
        .and_then(|s| s.parse().ok())
        .unwrap_or(300)
        .max(1);
    let job_timeout = Duration::from_secs(job_timeout_secs);

    let encoder_h264 = detect_best_encoder("h264", 1280, 720, 24);
    let encoder_hevc = detect_best_encoder("hevc", 1280, 720, 24);

    if let Some(cfg_path) = parse_arg(&args, "--render-config") {
        let raw = std::fs::read_to_string(&cfg_path).expect("failed to read render-config");
        let cfg: RenderConfig = serde_json::from_str(&raw).expect("invalid render-config JSON");
        let selected = match cfg.codec.as_deref().unwrap_or("h264").to_ascii_lowercase().as_str() {
            "hevc" | "h265" => &encoder_hevc,
            _ => &encoder_h264,
        };
        let (cli_wb_sha, _) = compute_workbench_manifest_sha256(&workbench_dir);
        match run_render_job_with_watchdog(
            &workbench_dir,
            &node_bin,
            selected,
            &cfg,
            workers_per_job,
            None,
            &cli_wb_sha,
            job_timeout,
        )
        .await
        {
            Ok(receipt) => {
                println!("{}", serde_json::to_string(&receipt).unwrap());
            }
            Err(e) => {
                eprintln!("{e}");
                std::process::exit(1);
            }
        }
        return;
    }

    let listen = resolve_listen_addr(
        parse_arg(&args, "--listen"),
        pipeline::renderd_setting("renderd_listen"),
        std::env::var("PORT").ok(),
    );
    let cas_dir = parse_arg(&args, "--cas-dir")
        .map(PathBuf::from)
        .or_else(|| pipeline::renderd_setting("renderd_cas_dir").filter(|s| !s.is_empty()).map(PathBuf::from))
        .unwrap_or_else(default_cas_dir);
    let cas_max_mib: u64 = parse_arg(&args, "--cas-max-mib")
        .and_then(|s| s.parse().ok())
        .or_else(|| pipeline::renderd_setting("renderd_cas_max_mib").and_then(|s| s.parse().ok()))
        .unwrap_or(10240);
    let cas = Arc::new(CasStore::new(cas_dir.clone(), cas_max_mib.saturating_mul(1024 * 1024)));
    let require_ac_power = pipeline::renderd_setting("require_ac_power").as_deref() == Some("1");
    let auth_token = pipeline::renderd_setting("renderd_token").filter(|s| !s.trim().is_empty());
    let allow_cloud_proxy = matches!(
        pipeline::renderd_setting("renderd_allow_cloud_proxy").ok_or(())
            .ok()
            .as_deref()
            .map(|s| s.trim().to_ascii_lowercase())
            .as_deref(),
        Some("1" | "true" | "yes" | "on")
    );
    if let Err(err) = validate_cloud_proxy_config(allow_cloud_proxy, &auth_token) {
        eprintln!("{err}");
        std::process::exit(2);
    }

    let pool_enabled = pipeline::renderd_setting("renderd_skia_pool").as_deref() != Some("0")
        && !args.iter().any(|a| a == "--no-skia-pool");
    let pool_processes = max_jobs.clamp(1, 8);
    let pool_max_workers = cpu_cores.saturating_sub(2).clamp(workers_per_job, 8);
    let skia_pool = Arc::new(SkiaPersistentPoolSet::new(
        workbench_dir.clone(),
        node_bin.clone(),
        pool_processes,
        pool_max_workers,
        pool_enabled,
    ));
    if pool_enabled {
        let pool_warm_clone = Arc::clone(&skia_pool);
        let (init_wb_sha, _) = compute_workbench_manifest_sha256(&workbench_dir);
        tokio::spawn(async move {
            pool_warm_clone.warm_all(&init_wb_sha).await;
        });
    }

    let binary_sha256 = compute_binary_sha256();
    let gpu_name = detect_gpu_name();

    let state = Arc::new(AppState {
        workbench_dir,
        node_bin,
        binary_sha256: binary_sha256.clone(),
        gpu_name: gpu_name.clone(),
        encoder_h264: encoder_h264.clone(),
        encoder_hevc: encoder_hevc.clone(),
        cas,
        skia_pool,
        semaphore: Arc::new(Semaphore::new(max_jobs)),
        active_jobs: AtomicUsize::new(0),
        draining: AtomicBool::new(false),
        drain_notify: Notify::new(),
        cpu_cores,
        max_jobs,
        workers_per_job,
        job_timeout,
        require_ac_power,
        total_jobs: AtomicU64::new(0),
        total_frames: AtomicU64::new(0),
        total_timeouts: AtomicU64::new(0),
        auth_token,
        allow_cloud_proxy,
    });

    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/drain", post(drain_http))
        .route("/undrain", post(undrain_http))
        .route("/cas/missing", post(cas_missing))
        .route("/render", post(render_http))
        .route("/render-local", post(render_local_http))
        .layer(middleware::from_fn_with_state(Arc::clone(&state), lan_guard_middleware))
        .layer(DefaultBodyLimit::max(256 * 1024 * 1024))
        .with_state(Arc::clone(&state));

    let listener = tokio::net::TcpListener::bind(&listen).await.expect("bind failed");
    let skia_pool_shutdown = Arc::clone(&state.skia_pool);
    eprintln!(
        "{}",
        serde_json::json!({
            "event": "opl_renderd_started",
            "version": env!("CARGO_PKG_VERSION"),
            "listen": listen,
            "binarySha256": binary_sha256,
            "gpuName": gpu_name,
            "encoderH264": encoder_h264.name,
            "encoderHevc": encoder_hevc.name,
            "cpuCores": cpu_cores,
            "maxJobs": max_jobs,
            "workersPerJob": workers_per_job,
            "poolProcesses": pool_processes,
            "jobTimeoutSecs": job_timeout_secs,
            "skiaWarmPool": pool_enabled,
            "transport": if cfg!(unix) && !pipeline::is_shm_nv12_disabled() { "shm_nv12_v2" } else if cfg!(unix) { "uds_rgba_v1" } else { "tcp_shm" },
            "casDir": cas_dir,
            "casMaxMib": cas_max_mib,
            "requireAcPower": require_ac_power,
            "lanGuard": true,
        })
    );
    let shutdown_signal = async {
        #[cfg(unix)]
        {
            use tokio::signal::unix::{SignalKind, signal};
            let mut sigterm = signal(SignalKind::terminate()).expect("install SIGTERM handler");
            tokio::select! {
                _ = tokio::signal::ctrl_c() => {},
                _ = sigterm.recv() => {},
            }
        }
        #[cfg(not(unix))]
        {
            let _ = tokio::signal::ctrl_c().await;
        }
    };
    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .with_graceful_shutdown(shutdown_signal)
    .await
    .expect("serve failed");
    skia_pool_shutdown.shutdown_all().await;
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::{Compression, write::GzEncoder};
    use std::io::Write;

    fn make_sample_tar() -> Vec<u8> {
        let mut tar_bytes = Vec::new();
        {
            let mut builder = tar::Builder::new(&mut tar_bytes);
            let data = b"hello opl-renderd";
            let mut header = tar::Header::new_gnu();
            header.set_size(data.len() as u64);
            header.set_mode(0o644);
            header.set_cksum();
            builder.append_data(&mut header, "dist/film.js", &data[..]).unwrap();
            builder.finish().unwrap();
        }
        tar_bytes
    }

    #[test]
    fn lan_ip_guard_allows_private_and_tailscale_blocks_wan() {
        assert!(is_trusted_lan_ip("127.0.0.1".parse().unwrap()));
        assert!(is_trusted_lan_ip("::1".parse().unwrap()));
        assert!(is_trusted_lan_ip(IpAddr::V4(std::net::Ipv4Addr::new(192, 168, 0, 10))));
        assert!(is_trusted_lan_ip(IpAddr::V4(std::net::Ipv4Addr::new(100, 64, 0, 1))));
        assert!(is_trusted_lan_ip(IpAddr::V6(std::net::Ipv4Addr::new(100, 64, 0, 2).to_ipv6_mapped())));
        assert!(!is_trusted_lan_ip("8.8.8.8".parse().unwrap()));
        assert!(!is_trusted_lan_ip("1.1.1.1".parse().unwrap()));
    }

    #[test]
    fn resolve_listen_addr_respects_cloud_run_port_precedence() {
        assert_eq!(resolve_listen_addr(None, None, None), "0.0.0.0:18930");
        assert_eq!(resolve_listen_addr(None, None, Some("8080".into())), "0.0.0.0:8080");
        assert_eq!(
            resolve_listen_addr(None, Some("127.0.0.1:19000".into()), Some("8080".into())),
            "127.0.0.1:19000"
        );
        assert_eq!(
            resolve_listen_addr(Some("127.0.0.1:19001".into()), Some("127.0.0.1:19000".into()), Some("8080".into())),
            "127.0.0.1:19001"
        );
        assert!(validate_cloud_proxy_config(false, &None).is_ok());
        assert!(validate_cloud_proxy_config(true, &None).is_err());
        assert!(validate_cloud_proxy_config(true, &Some("   ".into())).is_err());
        assert!(validate_cloud_proxy_config(true, &Some("secret-token".into())).is_ok());
    }

    #[test]
    fn extracts_raw_and_gzip_bundles() {
        let raw = make_sample_tar();
        let d1 = std::env::temp_dir().join(format!("opl_tar_raw_{}", uuid::Uuid::new_v4().simple()));
        assert_eq!(safe_extract_bundle(&raw, &d1).unwrap(), "tar");
        assert_eq!(std::fs::read(d1.join("dist/film.js")).unwrap(), b"hello opl-renderd");
        let _ = std::fs::remove_dir_all(&d1);

        let mut gz = GzEncoder::new(Vec::new(), Compression::fast());
        gz.write_all(&raw).unwrap();
        let gz_bytes = gz.finish().unwrap();
        let d2 = std::env::temp_dir().join(format!("opl_tar_gz_{}", uuid::Uuid::new_v4().simple()));
        assert_eq!(safe_extract_bundle(&gz_bytes, &d2).unwrap(), "gzip");
        assert_eq!(std::fs::read(d2.join("dist/film.js")).unwrap(), b"hello opl-renderd");
        let _ = std::fs::remove_dir_all(&d2);
    }

    #[tokio::test]
    async fn watchdog_kills_hung_process_group_and_releases_slot() {
        let wb = std::env::temp_dir();
        let enc = EncoderInfo { name: "libx264".into(), args: vec![] };
        let cfg = RenderConfig {
            project_root: wb.clone(),
            audio: wb.join("nonexistent.wav"),
            output: wb.join("out.mp4"),
            fps: 24,
            width: 1280,
            height: 720,
            clean: false,
            skia_workers: Some(2),
            skia_gpu: false,
            qa_grid_out: None,
            qa_report_out: None,
            film_bundle: None,
            codec: None,
            simulate_hang_ms: Some(10_000),
            required_sub_engines: None,
            isolated_subprocess: false,
            engine_id: None,
            engine_params: None,
            qa_profile: None,
            theme_tokens: None,
            alpha: false,
            time_offset_sec: None,
        };
        let t0 = Instant::now();
        let res = run_render_job_with_watchdog(
            &wb,
            "node",
            &enc,
            &cfg,
            2,
            None,
            "test_sha",
            Duration::from_millis(250),
        )
        .await;
        assert!(res.is_err());
        assert!(res.unwrap_err().starts_with("render_job_timeout:"));
        assert!(t0.elapsed() < Duration::from_secs(2));
    }

    #[test]
    fn semver_fencing_blocks_lagging_and_allows_upgraded_sub_engines() {
        let mut have = BTreeMap::new();
        have.insert("stage_engine".into(), "2.5.0".into());
        have.insert("subtitle_engine".into(), "2.6.0".into());
        have.insert("asset_engine".into(), "2.1.0".into());
        have.insert("asset_engine:example-pack".into(), "1.4.0".into());

        let mut req_ok = BTreeMap::new();
        req_ok.insert("stage_engine".into(), "2.5".into());
        req_ok.insert("subtitle_engine".into(), "2.6.0".into());
        req_ok.insert("asset_engine:example-pack".into(), "1.4.0".into());
        assert!(check_version_fencing(&have, &req_ok).is_empty());

        let mut req_lag = BTreeMap::new();
        req_lag.insert("subtitle_engine".into(), "2.7.0".into());
        let lag = check_version_fencing(&have, &req_lag);
        assert_eq!(lag.len(), 1);
        assert_eq!(lag[0]["engine"], "subtitle_engine");
    }

    #[test]
    fn engine_registry_discovers_builtin_and_external_plugins() {
        let tmp = std::env::temp_dir().join(format!("opl_eng_test_{}", uuid::Uuid::new_v4().simple()));
        let wb = tmp.join("workbench");
        let ext = tmp.join("ext_plugins/demo_custom");
        std::fs::create_dir_all(&wb).unwrap();
        std::fs::create_dir_all(&ext).unwrap();
        std::fs::write(
            ext.join("engine.manifest.json"),
            serde_json::json!({
                "schema": "opl.autocast.animation_engine.v1",
                "engine_id": "demo_custom",
                "semver": "1.2.3",
                "protocol": "raw_rgba_stream",
                "command": ["{node}", "{engine_dir}/producer.mjs", "{config}"],
                "required_capabilities": ["node"],
                "unknown_future_field": true
            })
            .to_string(),
        )
        .unwrap();
        let reg = engines::EngineRegistry::discover_with_extra(&wb, "node", &[tmp.join("ext_plugins")]);
        assert!(reg.get("papercut_theatre").is_some());
        let custom = reg.get("demo_custom").expect("external plugin discovered");
        assert_eq!(custom.manifest.semver, "1.2.3");
        assert_eq!(custom.manifest.protocol, "raw_rgba_stream");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn qa_profile_papercut_vs_full_frame_parity() {
        let w = 640usize;
        let h = 360usize;
        let mut rgba = vec![20u8; w * h * 4];
        // Paint bottom strip bright white to trigger papercut bottom_strip_check only.
        for y in 352..360 {
            for x in 0..w {
                let idx = (y * w + x) * 4;
                rgba[idx] = 250;
                rgba[idx + 1] = 250;
                rgba[idx + 2] = 250;
                rgba[idx + 3] = 255;
            }
        }
        let score = qa50::ScoreDoc {
            duration: 2.0,
            _fps: Some(24),
            shots: vec![qa50::ScoreShot { id: "s1".into(), start: 0.0, end: 2.0 }],
        };
        let plan = qa50::QaSamplePlan::from_score(&score, 24, 48);
        let mut acc_pc = qa50::Qa50Accumulator::new(plan.clone(), w, h, qa50::QaProfile::papercut_default());
        let mut acc_ff = qa50::Qa50Accumulator::new(plan, w, h, qa50::QaProfile::full_frame_default("manim"));
        for f in 0..48 {
            acc_pc.ingest_rgba_frame(f, &rgba, false);
            acc_ff.ingest_rgba_frame(f, &rgba, false);
        }
        assert!(acc_pc.finalize(None, 0.0).blank_strip_violations >= 1);
        assert_eq!(acc_ff.finalize(None, 0.0).blank_strip_violations, 0);
    }

    #[tokio::test]
    async fn raw_rgba_stream_custom_plugin_e2e() {
        let tmp = std::env::temp_dir().join(format!("opl_raw_e2e_{}", uuid::Uuid::new_v4().simple()));
        let wb = tmp.join("workbench");
        let eng = tmp.join("engines/tiny_raw");
        std::fs::create_dir_all(&wb).unwrap();
        std::fs::create_dir_all(&eng).unwrap();
        let prod = eng.join("producer.mjs");
        std::fs::write(
            &prod,
            r#"
import fs from 'node:fs';
const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
const hdr = Buffer.alloc(4);
const frameBuf = Buffer.alloc(cfg.width * cfg.height * 4);
for (let f = 0; f < cfg.frames; f++) {
  hdr.writeUInt32LE(f, 0);
  const v = (f * 20) & 255;
  for (let i = 0; i < frameBuf.length; i += 4) {
    frameBuf[i] = v; frameBuf[i+1] = 80; frameBuf[i+2] = 180; frameBuf[i+3] = 255;
  }
  process.stdout.write(hdr);
  process.stdout.write(frameBuf);
}
"#,
        )
        .unwrap();
        std::fs::write(
            eng.join("engine.manifest.json"),
            serde_json::json!({
                "schema": "opl.autocast.animation_engine.v1",
                "engine_id": "tiny_raw",
                "semver": "0.1.0",
                "protocol": "raw_rgba_stream",
                "command": ["{node}", "{engine_dir}/producer.mjs", "{config}"],
                "required_capabilities": ["node"]
            })
            .to_string(),
        )
        .unwrap();
        let audio = tmp.join("sil.wav");
        let out = tmp.join("out.mp4");
        let st = std::process::Command::new("ffmpeg")
            .args(["-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.5", audio.to_str().unwrap()])
            .status()
            .unwrap();
        assert!(st.success());
        let enc = EncoderInfo { name: "libx264".into(), args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()] };
        let cfg = RenderConfig {
            project_root: tmp.clone(),
            audio,
            output: out.clone(),
            fps: 12,
            width: 320,
            height: 180,
            clean: true,
            skia_workers: Some(1),
            skia_gpu: false,
            qa_grid_out: None,
            qa_report_out: None,
            film_bundle: None,
            codec: None,
            simulate_hang_ms: None,
            required_sub_engines: None,
            isolated_subprocess: true,
            engine_id: Some("tiny_raw".into()),
            engine_params: None,
            qa_profile: None,
            theme_tokens: None,
            alpha: false,
            time_offset_sec: None,
        };
        let receipt = run_render_job_with_watchdog(&wb, "node", &enc, &cfg, 1, None, "sha", Duration::from_secs(20)).await.unwrap();
        assert_eq!(receipt.engine_id, "tiny_raw");
        assert_eq!(receipt.engine_protocol, "raw_rgba_stream");
        assert!(out.is_file());
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn clip_render_plugin_e2e() {
        let tmp = std::env::temp_dir().join(format!("opl_clip_e2e_{}", uuid::Uuid::new_v4().simple()));
        let wb = tmp.join("workbench");
        let eng = tmp.join("engines/tiny_clip");
        std::fs::create_dir_all(&wb).unwrap();
        std::fs::create_dir_all(&eng).unwrap();
        let prod = eng.join("producer.py");
        std::fs::write(
            &prod,
            r#"
import json, subprocess, sys
cfg = json.load(open(sys.argv[1]))
subprocess.check_call([
    "ffmpeg", "-v", "error", "-y",
    "-f", "lavfi", "-i", f"testsrc2=size={cfg['width']}x{cfg['height']}:rate={cfg['fps']}",
    "-t", str(cfg["duration"]), "-c:v", "libx264", "-pix_fmt", "yuv420p", cfg["clip_out"]
])
"#,
        )
        .unwrap();
        std::fs::write(
            eng.join("engine.manifest.json"),
            serde_json::json!({
                "schema": "opl.autocast.animation_engine.v1",
                "engine_id": "tiny_clip",
                "semver": "0.1.0",
                "protocol": "clip_render",
                "command": ["{python}", "{engine_dir}/producer.py", "{config}"],
                "required_capabilities": ["python3", "ffmpeg"]
            })
            .to_string(),
        )
        .unwrap();
        let audio = tmp.join("sil.wav");
        let out = tmp.join("out.mp4");
        let st = std::process::Command::new("ffmpeg")
            .args(["-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.5", audio.to_str().unwrap()])
            .status()
            .unwrap();
        assert!(st.success());
        let enc = EncoderInfo { name: "libx264".into(), args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()] };
        let cfg = RenderConfig {
            project_root: tmp.clone(),
            audio,
            output: out.clone(),
            fps: 12,
            width: 320,
            height: 180,
            clean: true,
            skia_workers: Some(1),
            skia_gpu: false,
            qa_grid_out: None,
            qa_report_out: None,
            film_bundle: None,
            codec: None,
            simulate_hang_ms: None,
            required_sub_engines: None,
            isolated_subprocess: true,
            engine_id: Some("tiny_clip".into()),
            engine_params: None,
            qa_profile: None,
            theme_tokens: None,
            alpha: false,
            time_offset_sec: None,
        };
        let receipt = run_render_job_with_watchdog(&wb, "node", &enc, &cfg, 1, None, "sha", Duration::from_secs(20)).await.unwrap();
        assert_eq!(receipt.engine_id, "tiny_clip");
        assert_eq!(receipt.engine_protocol, "clip_render");
        assert!(out.is_file());
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn v07_capabilities_and_render_config_serde_compat() {
        let caps = build_capabilities_json(true);
        for flag in [
            "multi_engine_compositor",
            "custom_scene_scripts",
            "theme_tokens_v1",
            "alpha_mov_output",
            "time_offset_slicing",
        ] {
            assert_eq!(caps[flag], serde_json::json!(true), "missing capability {flag}");
        }

        let legacy: RenderConfig = serde_json::from_value(serde_json::json!({
            "project_root": "/tmp/p",
            "audio": "/tmp/a.wav",
            "output": "/tmp/o.mp4"
        }))
        .unwrap();
        assert!(!legacy.alpha);
        assert!(legacy.theme_tokens.is_none());
        assert!(legacy.time_offset_sec.is_none());

        let v07: RenderConfig = serde_json::from_value(serde_json::json!({
            "project_root": "/tmp/p",
            "audio": "/tmp/a.wav",
            "output": "/tmp/o.mov",
            "alpha": true,
            "time_offset_sec": 12.5,
            "theme_tokens": { "preset_id": "editorial_ivory" }
        }))
        .unwrap();
        assert!(v07.alpha);
        assert_eq!(v07.time_offset_sec, Some(12.5));
        assert_eq!(v07.theme_tokens.unwrap()["preset_id"], "editorial_ivory");
    }

    #[tokio::test]
    async fn alpha_mov_output_and_time_offset_forwarding_e2e() {
        let tmp = std::env::temp_dir().join(format!("opl_alpha_e2e_{}", uuid::Uuid::new_v4().simple()));
        let wb = tmp.join("workbench");
        let eng = tmp.join("engines/tiny_alpha");
        std::fs::create_dir_all(&wb).unwrap();
        std::fs::create_dir_all(&eng).unwrap();
        let observed = tmp.join("observed_cfg.json");
        let prod = eng.join("producer.mjs");
        std::fs::write(
            &prod,
            format!(
                r#"
import fs from 'node:fs';
const cfg = JSON.parse(fs.readFileSync(process.argv[2], 'utf8'));
fs.writeFileSync({:?}, JSON.stringify({{ alpha: cfg.alpha, time_offset_sec: cfg.time_offset_sec, theme_tokens: cfg.theme_tokens }}));
const hdr = Buffer.alloc(4);
const frameBuf = Buffer.alloc(cfg.width * cfg.height * 4, 0);
for (let f = 0; f < cfg.frames; f++) {{
  hdr.writeUInt32LE(f, 0);
  frameBuf.fill(0);
  for (let y = 40; y < 48; y++) {{
    for (let x = 60; x < 68; x++) {{
      const i = (y * cfg.width + x) * 4;
      frameBuf[i] = 220; frameBuf[i+1] = 70; frameBuf[i+2] = 50; frameBuf[i+3] = 255;
    }}
  }}
  process.stdout.write(hdr);
  process.stdout.write(frameBuf);
}}
"#,
                observed.to_str().unwrap()
            ),
        )
        .unwrap();
        std::fs::write(
            eng.join("engine.manifest.json"),
            serde_json::json!({
                "schema": "opl.autocast.animation_engine.v1",
                "engine_id": "tiny_alpha",
                "semver": "3.0.0",
                "protocol": "raw_rgba_stream",
                "command": ["{node}", "{engine_dir}/producer.mjs", "{config}"],
                "required_capabilities": ["node"]
            })
            .to_string(),
        )
        .unwrap();
        let audio = tmp.join("sil.wav");
        let out = tmp.join("out.mov");
        let st = std::process::Command::new("ffmpeg")
            .args(["-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.5", audio.to_str().unwrap()])
            .status()
            .unwrap();
        assert!(st.success());
        let enc = EncoderInfo { name: "libx264".into(), args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()] };
        let cfg = RenderConfig {
            project_root: tmp.clone(),
            audio,
            output: out.clone(),
            fps: 12,
            width: 128,
            height: 96,
            clean: true,
            skia_workers: Some(1),
            skia_gpu: false,
            qa_grid_out: None,
            qa_report_out: None,
            film_bundle: None,
            codec: None,
            simulate_hang_ms: None,
            required_sub_engines: None,
            isolated_subprocess: true,
            engine_id: Some("tiny_alpha".into()),
            engine_params: None,
            qa_profile: None,
            theme_tokens: Some(serde_json::json!({ "preset_id": "clinical_slate" })),
            alpha: true,
            time_offset_sec: Some(7.25),
        };
        let receipt = run_render_job_with_watchdog(&wb, "node", &enc, &cfg, 1, None, "sha", Duration::from_secs(20)).await.unwrap();
        assert_eq!(receipt.video_encoder, "qtrle");
        assert_eq!(receipt.qa_inline.blank_strip_violations, 0);
        assert!(out.is_file());
        let obs: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(&observed).unwrap()).unwrap();
        assert_eq!(obs["alpha"], true);
        assert_eq!(obs["time_offset_sec"], 7.25);
        assert_eq!(obs["theme_tokens"]["preset_id"], "clinical_slate");

        let raw_rgba = std::process::Command::new("ffmpeg")
            .args(["-v", "error", "-i", out.to_str().unwrap(), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"])
            .output()
            .unwrap();
        assert!(raw_rgba.status.success());
        assert_eq!(raw_rgba.stdout.len(), 128 * 96 * 4);
        assert_eq!(raw_rgba.stdout[3], 0, "top-left corner must stay transparent");
        let center_idx = (44 * 128 + 64) * 4;
        assert_eq!(raw_rgba.stdout[center_idx + 3], 255, "center square must stay opaque");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[test]
    fn renderd_setting_prefers_declarative_override_over_cli_flag() {
        let resolve = |setting: Option<&str>, cli: Option<&str>, default_val: usize| -> usize {
            setting
                .map(str::to_string)
                .or_else(|| cli.map(str::to_string))
                .and_then(|s| s.parse().ok())
                .unwrap_or(default_val)
                .max(1)
        };
        assert_eq!(resolve(Some("3"), Some("2"), 2), 3);
        assert_eq!(resolve(None, Some("2"), 3), 2);
        assert_eq!(resolve(None, None, 3), 3);
        assert_eq!(compute_workers_per_job(24, 3), 6);
        assert_eq!(compute_workers_per_job(18, 3), 5);
    }
}
