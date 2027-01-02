//! `opl-renderd` v0.3.0: Persistent Rust rendering & zero-decode inline QA daemon for AutoCast.

mod cas;
mod engines;
mod pipeline;
mod qa50;

use axum::{
    Json, Router, body::Body,
    extract::{ConnectInfo, DefaultBodyLimit, Multipart, Query, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use cas::{CasStore, is_valid_sha256};
use flate2::read::GzDecoder;
use pipeline::{EncoderInfo, RenderConfig, SkiaPersistentPoolSet, compute_workers_per_job, default_max_jobs_for_cores, detect_best_encoder, run_render_job_with_watchdog};
use ruzstd::decoding::StreamingDecoder;
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::io::Cursor;
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering}};
use std::time::{Duration, Instant};
use tar::Archive;
use tokio::sync::{Notify, Semaphore};

fn json_err(status: StatusCode, body: serde_json::Value) -> Response { (status, Json(body)).into_response() }

fn is_trusted_lan_ip(ip: IpAddr) -> bool {
    match match ip { IpAddr::V6(v6) => v6.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(IpAddr::V6(v6)), v => v } {
        IpAddr::V4(v4) => {
            let o = v4.octets();
            v4.is_loopback() || v4.is_private() || v4.is_link_local() || (o[0] == 100 && (o[1] & 0b1100_0000) == 64)
        }
        IpAddr::V6(v6) => {
            let s0 = v6.segments()[0];
            v6.is_loopback() || (s0 & 0xfe00) == 0xfc00 || (s0 & 0xffc0) == 0xfe80
        }
    }
}

async fn lan_guard_middleware(State(state): State<Arc<AppState>>, req: Request, next: Next) -> Response {
    if !state.allow_cloud_proxy {
        if let Some(ci) = req.extensions().get::<ConnectInfo<SocketAddr>>() {
            if !is_trusted_lan_ip(ci.0.ip()) {
                return json_err(StatusCode::FORBIDDEN, serde_json::json!({ "ok": false, "error": "forbidden_non_lan_peer" }));
            }
        }
    }
    next.run(req).await
}

fn resolve_listen_addr(cli: Option<String>, env_listen: Option<String>, env_port: Option<String>) -> String {
    cli.or(env_listen).map(|s| s.trim().to_string()).filter(|s| !s.is_empty())
        .or_else(|| env_port.map(|p| p.trim().to_string()).filter(|s| !s.is_empty()).map(|p| format!("0.0.0.0:{p}")))
        .unwrap_or_else(|| "0.0.0.0:18930".into())
}

fn validate_cloud_proxy_config(allow_cloud_proxy: bool, auth_token: &Option<String>) -> Result<(), String> {
    if allow_cloud_proxy && auth_token.as_deref().map(str::trim).unwrap_or("").is_empty() {
        return Err("renderd_allow_cloud_proxy=1 requires non-empty renderd_token".into());
    }
    Ok(())
}

fn sha256_file_hex(path: &Path) -> Option<String> { Some(format!("{:x}", Sha256::digest(std::fs::read(path).ok()?))) }
fn compute_binary_sha256() -> String { std::env::current_exe().ok().and_then(|p| sha256_file_hex(&p)).unwrap_or_else(|| "unknown".into()) }

fn compute_workbench_manifest_sha256(wb: &Path) -> (String, String) {
    let mut agg = Sha256::new();
    for rel in ["scripts/skia_raw_stream.mjs", "scripts/skia_frame_worker.mjs", "scripts/skia_persistent_pool.mjs", "scripts/opl_posix_shm.c", "scripts/opl_posix_shm_loader.mjs"] {
        let sh = sha256_file_hex(&wb.join(rel)).unwrap_or_else(|| "MISSING".into());
        agg.update(format!("{rel}:{sh}\n").as_bytes());
    }
    let mut pt_agg = Sha256::new();
    let pt_root = wb.join("templates/animation/paper_theatre");
    if let Some(sh) = sha256_file_hex(&pt_root.join("package.json")) { pt_agg.update(format!("package.json:{sh}\n").as_bytes()); }
    if let Ok(entries) = std::fs::read_dir(pt_root.join("src/kit")) {
        let mut names: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| p.is_file()).collect();
        names.sort();
        for p in names {
            if let (Some(fnm), Some(sh)) = (p.file_name().and_then(|n| n.to_str()), sha256_file_hex(&p)) {
                pt_agg.update(format!("src/kit/{fnm}:{sh}\n").as_bytes());
            }
        }
    }
    let pt_sha = format!("{:x}", pt_agg.finalize());
    agg.update(format!("paper_theatre:{pt_sha}\n").as_bytes());
    (format!("{:x}", agg.finalize()), pt_sha)
}

fn parse_semver_tuple(raw: &str) -> (u64, u64, u64) {
    let mut nums = [0u64; 3];
    for (i, tok) in raw.split(|c: char| !c.is_ascii_digit()).filter(|s| !s.is_empty()).take(3).enumerate() {
        nums[i] = tok.parse().unwrap_or(0);
    }
    (nums[0], nums[1], nums[2])
}

fn load_worker_sub_engines(wb: &Path) -> BTreeMap<String, String> {
    let mut cands = Vec::new();
    if let Some(p) = pipeline::renderd_setting("worker_sub_engines_path").map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) { cands.push(PathBuf::from(p)); }
    cands.extend([wb.join("worker_sub_engines.json"), wb.join("../worker_sub_engines.json")]);
    for cp in cands {
        let Some(doc) = std::fs::read_to_string(&cp).ok().and_then(|r| serde_json::from_str::<serde_json::Value>(&r).ok()) else { continue; };
        let Some(obj) = doc.get("sub_engines").and_then(|v| v.as_object()).or_else(|| doc.as_object()) else { continue; };
        let out: BTreeMap<_, _> = obj.iter()
            .filter(|(k, _)| !matches!(k.as_str(), "schema" | "production_edition" | "updated_at"))
            .filter_map(|(k, v)| v.as_str().map(str::trim).filter(|s| !s.is_empty()).map(|s| (k.clone(), s.into())))
            .collect();
        if !out.is_empty() { return out; }
    }
    BTreeMap::new()
}

fn check_version_fencing(have: &BTreeMap<String, String>, required: &BTreeMap<String, String>) -> Vec<serde_json::Value> {
    required.iter().filter(|(_, req)| !req.trim().is_empty()).filter_map(|(eng, req)| {
        let got = have.get(eng).or_else(|| eng.split(':').next().and_then(|b| have.get(b)));
        match got {
            Some(hv) if parse_semver_tuple(hv) >= parse_semver_tuple(req.trim()) => None,
            other => Some(serde_json::json!({ "engine": eng, "required": req.trim(), "worker": other.cloned() })),
        }
    }).collect()
}

fn parse_required_sub_engines_value(val: Option<&serde_json::Value>) -> BTreeMap<String, String> {
    val.and_then(|v| v.as_object()).map(|obj| {
        obj.iter().filter_map(|(k, v)| {
            let (kt, vt) = (k.trim(), v.as_str()?.trim());
            (!kt.is_empty() && !vt.is_empty()).then(|| (kt.into(), vt.into()))
        }).collect()
    }).unwrap_or_default()
}

fn verify_sub_engine_fence_or_409(wb: &Path, required: &BTreeMap<String, String>) -> Result<(), Response> {
    if required.is_empty() { return Ok(()); }
    let have = load_worker_sub_engines(wb);
    let lagging = check_version_fencing(&have, required);
    if !lagging.is_empty() {
        return Err(json_err(StatusCode::CONFLICT, serde_json::json!({ "ok": false, "error": "version_fenced", "lagging": lagging, "worker_sub_engines": have })));
    }
    Ok(())
}

fn detect_gpu_name() -> String {
    if cfg!(target_os = "macos") {
        return std::process::Command::new("/usr/sbin/sysctl").args(["-n", "machdep.cpu.brand_string"]).output()
            .ok().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).filter(|s| !s.is_empty()).unwrap_or_else(|| "Apple Silicon GPU".into());
    }
    std::process::Command::new("nvidia-smi").args(["--query-gpu=name", "--format=csv,noheader"]).output().ok()
        .filter(|o| o.status.success())
        .and_then(|o| String::from_utf8_lossy(&o.stdout).lines().next().map(|s| s.trim().to_string()))
        .filter(|s| !s.is_empty()).unwrap_or_else(|| "CPU/Software".into())
}

struct AppState {
    workbench_dir: PathBuf, node_bin: String, binary_sha256: String, gpu_name: String,
    encoder_h264: EncoderInfo, encoder_hevc: EncoderInfo, cas: Arc<CasStore>, skia_pool: Arc<SkiaPersistentPoolSet>,
    semaphore: Arc<Semaphore>, active_jobs: AtomicUsize, draining: AtomicBool, drain_notify: Notify,
    cpu_cores: usize, max_jobs: usize, workers_per_job: usize, job_timeout: Duration, require_ac_power: bool,
    total_jobs: AtomicU64, total_frames: AtomicU64, total_timeouts: AtomicU64, auth_token: Option<String>, allow_cloud_proxy: bool,
}

struct ActiveJobSlotGuard { state: Arc<AppState>, _permit: tokio::sync::OwnedSemaphorePermit }
impl ActiveJobSlotGuard {
    async fn acquire(state: &Arc<AppState>) -> Result<Self, Response> {
        let draining_err = |s: &AppState| {
            let busy = s.active_jobs.load(Ordering::SeqCst);
            json_err(StatusCode::SERVICE_UNAVAILABLE, serde_json::json!({ "ok": false, "error": "draining", "draining": true, "active_jobs": busy, "busyJobs": busy }))
        };
        if state.draining.load(Ordering::SeqCst) { return Err(draining_err(state)); }
        let permit = state.semaphore.clone().acquire_owned().await.map_err(|_| json_err(StatusCode::SERVICE_UNAVAILABLE, serde_json::json!({ "ok": false, "error": "shutting_down" })))?;
        if state.draining.load(Ordering::SeqCst) {
            drop(permit);
            state.drain_notify.notify_waiters();
            return Err(draining_err(state));
        }
        state.active_jobs.fetch_add(1, Ordering::SeqCst);
        Ok(Self { state: Arc::clone(state), _permit: permit })
    }
}
impl Drop for ActiveJobSlotGuard {
    fn drop(&mut self) {
        if self.state.active_jobs.fetch_sub(1, Ordering::SeqCst) <= 1 { self.state.drain_notify.notify_waiters(); }
    }
}

fn is_ac_power_connected() -> bool {
    !cfg!(target_os = "macos") || std::process::Command::new("/usr/bin/pmset").args(["-g", "batt"]).output()
        .map(|o| String::from_utf8_lossy(&o.stdout).contains("'AC Power'")).unwrap_or(true)
}

fn check_auth_or_401(headers: &HeaderMap, state: &AppState) -> Result<(), Response> {
    if let Some(tok) = &state.auth_token {
        let ok = headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).map(|v| v == format!("Bearer {tok}")).unwrap_or(false);
        if !ok { return Err(json_err(StatusCode::UNAUTHORIZED, serde_json::json!({ "error": "unauthorized" }))); }
    }
    Ok(())
}

fn check_render_guards(headers: &HeaderMap, state: &AppState) -> Result<(), Response> {
    check_auth_or_401(headers, state)?;
    if state.require_ac_power && !is_ac_power_connected() {
        return Err(json_err(StatusCode::SERVICE_UNAVAILABLE, serde_json::json!({ "error": "portable_on_battery" })));
    }
    Ok(())
}

fn pick_encoder<'a>(state: &'a AppState, codec: Option<&str>) -> &'a EncoderInfo {
    if matches!(codec.unwrap_or("h264").to_ascii_lowercase().as_str(), "hevc" | "h265") { &state.encoder_hevc } else { &state.encoder_h264 }
}

fn parse_arg(args: &[String], flag: &str) -> Option<String> { args.iter().position(|a| a == flag).and_then(|i| args.get(i + 1).cloned()) }

fn is_safe_rel_path(rel: &Path) -> bool {
    !rel.as_os_str().is_empty() && !rel.is_absolute() && !rel.components().any(|c| matches!(c, Component::ParentDir | Component::RootDir | Component::Prefix(_)))
}

fn unpack_archive<R: std::io::Read>(reader: R, dest: &Path) -> Result<(), String> {
    let mut ar = Archive::new(reader);
    for entry_res in ar.entries().map_err(|e| format!("读取 tar 流失败: {e}"))? {
        let mut entry = entry_res.map_err(|e| format!("读取 tar 条目失败: {e}"))?;
        let rel = entry.path().map_err(|e| format!("非法路径: {e}"))?.into_owned();
        if !is_safe_rel_path(&rel) { return Err(format!("拒绝越界路径: {}", rel.display())); }
        let target = dest.join(&rel);
        if entry.header().entry_type().is_dir() {
            std::fs::create_dir_all(&target).map_err(|e| format!("mkdir 失败: {e}"))?;
        } else if entry.header().entry_type().is_file() {
            if let Some(p) = target.parent() { std::fs::create_dir_all(p).map_err(|e| format!("mkdir parent 失败: {e}"))?; }
            entry.unpack(&target).map_err(|e| format!("解压失败 {}: {e}", rel.display()))?;
        }
    }
    Ok(())
}

fn safe_extract_bundle(bytes: &[u8], dest: &Path) -> Result<&'static str, String> {
    std::fs::create_dir_all(dest).map_err(|e| format!("创建临时目录失败: {e}"))?;
    if bytes.starts_with(&[0x28, 0xB5, 0x2F, 0xFD]) {
        unpack_archive(StreamingDecoder::new(Cursor::new(bytes)).map_err(|e| format!("初始化 zstd 解压失败: {e}"))?, dest)?;
        Ok("zstd")
    } else if bytes.starts_with(&[0x1F, 0x8B]) {
        unpack_archive(GzDecoder::new(Cursor::new(bytes)), dest)?;
        Ok("gzip")
    } else {
        unpack_archive(Cursor::new(bytes), dest)?;
        Ok("tar")
    }
}

fn default_cas_dir() -> PathBuf {
    std::env::var_os("HOME").map(|h| {
        let opl = PathBuf::from(&h).join(".opl/cache/opl-renderd-cas");
        if opl.parent().map(Path::is_dir).unwrap_or(false) { opl } else { PathBuf::from(h).join(".cache/opl-renderd-cas") }
    }).unwrap_or_else(|| std::env::temp_dir().join("opl-renderd-cas"))
}

fn build_capabilities_json(skia_warm_pool: bool) -> serde_json::Value {
    serde_json::json!({
        "cas": true, "zstd": true, "lan_guard": true, "watchdog_timeout": true, "graceful_drain": true,
        "skia_warm_pool": skia_warm_pool, "multi_process_pool": true, "unix_socket_shm": cfg!(unix),
        "shm_nv12_v2": cfg!(unix), "simd_rgba_to_nv12": true, "version_fencing": true,
        "manifest_hot_reload": true, "short_lived_subprocess": true, "pluggable_engines": true,
        "clip_render_protocol": true, "parameterized_qa_profile": true, "multi_engine_compositor": true,
        "custom_scene_scripts": true, "theme_tokens_v1": true, "alpha_mov_output": true, "time_offset_slicing": true,
    })
}

async fn exec_render_with_metrics(state: &Arc<AppState>, cfg: &RenderConfig) -> Result<pipeline::RenderReceipt, Response> {
    let (wb_sha, _) = compute_workbench_manifest_sha256(&state.workbench_dir);
    let dyn_workers = (state.cpu_cores.saturating_sub(2) / state.active_jobs.load(Ordering::SeqCst).max(1)).clamp(state.workers_per_job, 8);
    run_render_job_with_watchdog(&state.workbench_dir, &state.node_bin, pick_encoder(state, cfg.codec.as_deref()), cfg, dyn_workers, Some(&state.skia_pool), &wb_sha, state.job_timeout)
        .await
        .map(|r| {
            state.total_jobs.fetch_add(1, Ordering::Relaxed);
            state.total_frames.fetch_add(r.frames as u64, Ordering::Relaxed);
            r
        })
        .map_err(|e| {
            let is_to = e.starts_with("render_job_timeout:");
            if is_to { state.total_timeouts.fetch_add(1, Ordering::Relaxed); }
            json_err(if is_to { StatusCode::GATEWAY_TIMEOUT } else { StatusCode::INTERNAL_SERVER_ERROR }, serde_json::json!({ "error": e, "timed_out": is_to }))
        })
}

async fn healthz(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let (busy, draining) = (state.active_jobs.load(Ordering::SeqCst), state.draining.load(Ordering::SeqCst));
    let ac_ok = !state.require_ac_power || is_ac_power_connected();
    let (cas_entries, cas_bytes) = state.cas.stats();
    let (wb_sha, pt_sha) = compute_workbench_manifest_sha256(&state.workbench_dir);
    let engines_map = engines::EngineRegistry::discover(&state.workbench_dir, &state.node_bin).to_health_map();
    Json(serde_json::json!({
        "ok": true, "ready": ac_ok && !draining, "draining": draining, "service": "opl-renderd",
        "version": env!("CARGO_PKG_VERSION"), "binary_sha256": state.binary_sha256,
        "workbench_manifest_sha256": wb_sha, "paper_theatre_sha256": pt_sha, "engines": engines_map,
        "sub_engines": load_worker_sub_engines(&state.workbench_dir), "subprocess_mode": true,
        "hot_reload_protocol": "manifest_pgid_respawn_v1", "gpu_name": state.gpu_name,
        "encoder": state.encoder_h264.name, "encoders": { "h264": state.encoder_h264.name, "hevc": state.encoder_hevc.name },
        "capabilities": build_capabilities_json(state.skia_pool.is_enabled()),
        "skia_pool": state.skia_pool.status().await,
        "cas": { "entries": cas_entries, "bytes": cas_bytes, "maxMib": state.cas.max_mib() },
        "cpu_cores": state.cpu_cores, "workers_per_job": state.workers_per_job, "job_timeout_secs": state.job_timeout.as_secs(),
        "active_jobs": busy, "max_jobs": state.max_jobs, "busyJobs": busy, "maxJobs": state.max_jobs,
        "totalJobsCompleted": state.total_jobs.load(Ordering::Relaxed),
        "totalFramesRendered": state.total_frames.load(Ordering::Relaxed),
        "totalTimeoutsReaped": state.total_timeouts.load(Ordering::Relaxed),
        "workbenchDir": state.workbench_dir,
    }))
}

async fn drain_http(State(state): State<Arc<AppState>>, headers: HeaderMap, Query(params): Query<BTreeMap<String, String>>) -> Response {
    if let Err(r) = check_auth_or_401(&headers, &state) { return r; }
    let deadline = Instant::now() + Duration::from_millis(params.get("timeout_ms").and_then(|s| s.parse().ok()).unwrap_or(300_000).max(100));
    let t0 = Instant::now();
    state.draining.store(true, Ordering::SeqCst);
    loop {
        let busy = state.active_jobs.load(Ordering::SeqCst);
        if busy == 0 {
            return (StatusCode::OK, Json(serde_json::json!({ "ok": true, "drained": true, "draining": true, "active_jobs": 0, "busyJobs": 0, "elapsed_ms": t0.elapsed().as_millis() as u64 }))).into_response();
        }
        let now = Instant::now();
        if now >= deadline {
            return json_err(StatusCode::GATEWAY_TIMEOUT, serde_json::json!({ "ok": false, "drained": false, "draining": true, "error": "drain_wait_timeout", "active_jobs": busy, "busyJobs": busy, "elapsed_ms": t0.elapsed().as_millis() as u64 }));
        }
        let _ = tokio::time::timeout((deadline - now).min(Duration::from_millis(200)), state.drain_notify.notified()).await;
    }
}

async fn undrain_http(State(state): State<Arc<AppState>>, headers: HeaderMap) -> Response {
    if let Err(r) = check_auth_or_401(&headers, &state) { return r; }
    state.draining.store(false, Ordering::SeqCst);
    let busy = state.active_jobs.load(Ordering::SeqCst);
    (StatusCode::OK, Json(serde_json::json!({ "ok": true, "draining": false, "active_jobs": busy, "busyJobs": busy }))).into_response()
}

#[derive(serde::Deserialize)]
struct CasMissingReq { hashes: Vec<String> }

async fn cas_missing(State(state): State<Arc<AppState>>, headers: HeaderMap, Json(req): Json<CasMissingReq>) -> Response {
    if let Err(r) = check_auth_or_401(&headers, &state) { return r; }
    let (mut missing, mut present) = (Vec::new(), Vec::new());
    for h in req.hashes {
        let low = h.trim().to_ascii_lowercase();
        if !is_valid_sha256(&low) { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": format!("invalid sha256: {h}") })); }
        if state.cas.has(&low) { present.push(low); } else { missing.push(low); }
    }
    (StatusCode::OK, Json(serde_json::json!({ "missing": missing, "present": present }))).into_response()
}

async fn render_local_http(State(state): State<Arc<AppState>>, headers: HeaderMap, Json(mut cfg): Json<RenderConfig>) -> Response {
    if let Err(r) = check_render_guards(&headers, &state) { return r; }
    if let Some(ref req_se) = cfg.required_sub_engines {
        if let Err(r) = verify_sub_engine_fence_or_409(&state.workbench_dir, req_se) { return r; }
    }
    let _slot = match ActiveJobSlotGuard::acquire(&state).await { Ok(g) => g, Err(r) => return r };
    if cfg.qa_report_out.is_none() { cfg.qa_report_out = Some(PathBuf::from(format!("{}.qa_inline.json", cfg.output.display()))); }
    match exec_render_with_metrics(&state, &cfg).await {
        Ok(receipt) => (StatusCode::OK, Json(receipt)).into_response(),
        Err(r) => r,
    }
}

async fn render_http(State(state): State<Arc<AppState>>, headers: HeaderMap, mut multipart: Multipart) -> Response {
    if let Err(r) = check_render_guards(&headers, &state) { return r; }
    if let Some(hv) = headers.get("x-opl-required-sub-engines").and_then(|v| v.to_str().ok()).and_then(|s| serde_json::from_str::<serde_json::Value>(s).ok()) {
        if let Err(r) = verify_sub_engine_fence_or_409(&state.workbench_dir, &parse_required_sub_engines_value(Some(&hv))) { return r; }
    }
    let _slot = match ActiveJobSlotGuard::acquire(&state).await { Ok(g) => g, Err(r) => return r };

    let (mut bundle_bytes, mut meta) = (None, serde_json::json!({}));
    while let Ok(Some(field)) = multipart.next_field().await {
        match field.name().unwrap_or("") {
            "bundle" => { if let Ok(data) = field.bytes().await { bundle_bytes = Some(data.to_vec()); } }
            "meta" => { if let Ok(txt) = field.text().await { if let Ok(p) = serde_json::from_str(&txt) { meta = p; } } }
            _ => {}
        }
    }
    let req_from_meta = parse_required_sub_engines_value(meta.get("required_sub_engines"));
    if let Err(r) = verify_sub_engine_fence_or_409(&state.workbench_dir, &req_from_meta) { return r; }
    let Some(tar_data) = bundle_bytes else { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": "missing bundle field" })); };

    struct DropCleanup(PathBuf);
    impl Drop for DropCleanup { fn drop(&mut self) { let _ = std::fs::remove_dir_all(&self.0); } }
    let job_dir = std::env::temp_dir().join(format!("opl_renderd_job_{}", uuid::Uuid::new_v4().simple()));
    let _cleanup = DropCleanup(job_dir.clone());
    let bundle_bytes_len = tar_data.len();
    let bundle_codec = match safe_extract_bundle(&tar_data, &job_dir) { Ok(c) => c, Err(e) => return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": e })) };

    let mut cas_ingested = 0usize;
    let cas_blobs_dir = job_dir.join("cas_blobs");
    if cas_blobs_dir.is_dir() {
        let entries = match std::fs::read_dir(&cas_blobs_dir) { Ok(it) => it, Err(e) => return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": format!("读取 cas_blobs 失败: {e}") })) };
        for ent in entries.flatten() {
            let p = ent.path();
            if p.is_file() {
                if let Some(name) = p.file_name().and_then(|n| n.to_str()) {
                    if let Err(e) = state.cas.put_verified(&name.to_ascii_lowercase(), &p) { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": e })); }
                    cas_ingested += 1;
                }
            }
        }
        let _ = std::fs::remove_dir_all(&cas_blobs_dir);
    }

    let mut cas_hits = 0usize;
    if let Some(links_obj) = meta.get("cas_links").and_then(|v| v.as_object()) {
        let (mut pairs, mut missing) = (Vec::with_capacity(links_obj.len()), Vec::new());
        for (rel_str, hash_val) in links_obj {
            if !is_safe_rel_path(Path::new(rel_str)) { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": format!("非法 cas_links 路径: {rel_str}") })); }
            let Some(h_raw) = hash_val.as_str() else { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": format!("非法 cas_links 哈希类型: {rel_str}") })); };
            let h = h_raw.trim().to_ascii_lowercase();
            if !is_valid_sha256(&h) { return json_err(StatusCode::BAD_REQUEST, serde_json::json!({ "error": format!("非法 cas_links SHA-256: {h_raw}") })); }
            if !state.cas.has(&h) && !missing.contains(&h) { missing.push(h.clone()); }
            pairs.push((job_dir.join(rel_str), h));
        }
        if !missing.is_empty() { return json_err(StatusCode::CONFLICT, serde_json::json!({ "error": "cas_missing", "missing": missing })); }
        for (dst, h) in pairs {
            if let Err(e) = state.cas.hydrate_link(&h, &dst) { return json_err(StatusCode::INTERNAL_SERVER_ERROR, serde_json::json!({ "error": e })); }
            cas_hits += 1;
        }
    }

    let alpha = meta["alpha"].as_bool().unwrap_or(false);
    let out_mp4 = job_dir.join(if alpha { "out.mov" } else { "out.mp4" });
    let cfg = RenderConfig {
        project_root: job_dir.clone(),
        audio: if job_dir.join("audio.m4a").is_file() { job_dir.join("audio.m4a") } else { job_dir.join("audio.wav") },
        output: out_mp4.clone(), fps: meta["fps"].as_u64().unwrap_or(24) as u32,
        width: meta["width"].as_u64().unwrap_or(1280) as u32, height: meta["height"].as_u64().unwrap_or(720) as u32,
        clean: meta["clean"].as_bool().unwrap_or(false), skia_workers: meta["skia_workers"].as_u64().map(|v| v as usize),
        skia_gpu: meta["skia_gpu"].as_bool().unwrap_or(false), qa_grid_out: Some(job_dir.join("qa_8frames.jpg")),
        qa_report_out: None, film_bundle: None, codec: meta["codec"].as_str().map(String::from),
        simulate_hang_ms: meta["simulate_hang_ms"].as_u64(),
        required_sub_engines: (!req_from_meta.is_empty()).then_some(req_from_meta),
        isolated_subprocess: meta["isolated_subprocess"].as_bool().unwrap_or(false),
        engine_id: meta["engine_id"].as_str().map(String::from), engine_params: meta.get("engine_params").cloned(),
        qa_profile: meta.get("qa_profile").and_then(|v| serde_json::from_value(v.clone()).ok()),
        theme_tokens: meta.get("theme_tokens").cloned(), alpha, time_offset_sec: meta["time_offset_sec"].as_f64(),
    };
    let receipt = match exec_render_with_metrics(&state, &cfg).await { Ok(r) => r, Err(r) => return r };
    let mp4_bytes = match std::fs::read(&out_mp4) { Ok(b) => b, Err(e) => return json_err(StatusCode::INTERNAL_SERVER_ERROR, serde_json::json!({ "error": e.to_string() })) };

    let mut resp = Response::new(Body::from(mp4_bytes));
    *resp.status_mut() = StatusCode::OK;
    resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static(if cfg.alpha { "video/quicktime" } else { "video/mp4" }));
    if let Ok(mut hdr_val) = serde_json::to_value(&receipt) {
        if let Some(obj) = hdr_val.as_object_mut() {
            obj.insert("bundle_bytes".into(), serde_json::json!(bundle_bytes_len));
            obj.insert("bundle_codec".into(), serde_json::json!(bundle_codec));
            obj.insert("cas_hits".into(), serde_json::json!(cas_hits));
            obj.insert("cas_ingested".into(), serde_json::json!(cas_ingested));
        }
        if let Ok(hv) = serde_json::to_string(&hdr_val).ok().and_then(|s| HeaderValue::from_str(&s).ok()).ok_or(()) {
            resp.headers_mut().insert("x-opl-render-receipt", hv);
        }
    }
    resp
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().skip(1).any(|a| a == "--version" || a == "-V") { println!("opl-renderd {}", env!("CARGO_PKG_VERSION")); return; }
    if args.iter().skip(1).any(|a| a == "--help" || a == "-h") {
        println!("opl-renderd {} — AutoCast V4 Rust Render & Inline QA Daemon\nUsage: opl-renderd [--bind HOST:PORT] [--workbench DIR] [--render-config FILE] [--max-jobs N] [--workers-per-job N]", env!("CARGO_PKG_VERSION"));
        return;
    }
    let workbench_dir = parse_arg(&args, "--workbench").map(PathBuf::from)
        .or_else(|| pipeline::renderd_setting("workbench_dir").map(PathBuf::from))
        .unwrap_or_else(|| std::env::current_exe().ok().and_then(|p| p.parent().map(|d| d.join("../workbench"))).unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from("."))));
    let node_bin = parse_arg(&args, "--node").or_else(|| pipeline::renderd_setting("node_bin"))
        .unwrap_or_else(|| if Path::new("/opt/homebrew/bin/node").is_file() { "/opt/homebrew/bin/node" } else { "node" }.into());

    let cpu_cores = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(8);
    let max_jobs: usize = pipeline::renderd_setting("renderd_max_jobs").or_else(|| parse_arg(&args, "--max-jobs")).and_then(|s| s.parse().ok()).unwrap_or_else(|| default_max_jobs_for_cores(cpu_cores)).max(1);
    let workers_per_job: usize = pipeline::renderd_setting("renderd_workers_per_job").or_else(|| parse_arg(&args, "--workers-per-job")).and_then(|s| s.parse().ok()).unwrap_or_else(|| compute_workers_per_job(cpu_cores, max_jobs)).clamp(2, 6);
    let job_timeout_secs: u64 = parse_arg(&args, "--job-timeout-secs").or_else(|| pipeline::renderd_setting("renderd_job_timeout_secs")).and_then(|s| s.parse().ok()).unwrap_or(300).max(1);
    let (encoder_h264, encoder_hevc) = (detect_best_encoder("h264", 1280, 720, 24), detect_best_encoder("hevc", 1280, 720, 24));

    if let Some(cfg_path) = parse_arg(&args, "--render-config") {
        let cfg: RenderConfig = serde_json::from_str(&std::fs::read_to_string(&cfg_path).expect("failed to read render-config")).expect("invalid render-config JSON");
        let enc = if matches!(cfg.codec.as_deref().unwrap_or("h264").to_ascii_lowercase().as_str(), "hevc" | "h265") { &encoder_hevc } else { &encoder_h264 };
        let (wb_sha, _) = compute_workbench_manifest_sha256(&workbench_dir);
        match run_render_job_with_watchdog(&workbench_dir, &node_bin, enc, &cfg, workers_per_job, None, &wb_sha, Duration::from_secs(job_timeout_secs)).await {
            Ok(receipt) => println!("{}", serde_json::to_string(&receipt).unwrap()),
            Err(e) => { eprintln!("{e}"); std::process::exit(1); }
        }
        return;
    }

    let listen = resolve_listen_addr(parse_arg(&args, "--listen"), pipeline::renderd_setting("renderd_listen"), std::env::var("PORT").ok());
    let cas_dir = parse_arg(&args, "--cas-dir").map(PathBuf::from).or_else(|| pipeline::renderd_setting("renderd_cas_dir").filter(|s| !s.is_empty()).map(PathBuf::from)).unwrap_or_else(default_cas_dir);
    let cas_max_mib: u64 = parse_arg(&args, "--cas-max-mib").and_then(|s| s.parse().ok()).or_else(|| pipeline::renderd_setting("renderd_cas_max_mib").and_then(|s| s.parse().ok())).unwrap_or(10240);
    let require_ac_power = pipeline::renderd_setting("require_ac_power").as_deref() == Some("1");
    let auth_token = pipeline::renderd_setting("renderd_token").filter(|s| !s.trim().is_empty());
    let allow_cloud_proxy = matches!(pipeline::renderd_setting("renderd_allow_cloud_proxy").as_deref().map(|s| s.trim().to_ascii_lowercase()).as_deref(), Some("1" | "true" | "yes" | "on"));
    if let Err(err) = validate_cloud_proxy_config(allow_cloud_proxy, &auth_token) { eprintln!("{err}"); std::process::exit(2); }

    let pool_enabled = pipeline::renderd_setting("renderd_skia_pool").as_deref() != Some("0") && !args.iter().any(|a| a == "--no-skia-pool");
    let pool_processes = max_jobs.clamp(1, 8);
    let skia_pool = Arc::new(SkiaPersistentPoolSet::new(workbench_dir.clone(), node_bin.clone(), pool_processes, cpu_cores.saturating_sub(2).clamp(workers_per_job, 8), pool_enabled));
    if pool_enabled {
        let (pw, (init_sha, _)) = (Arc::clone(&skia_pool), compute_workbench_manifest_sha256(&workbench_dir));
        tokio::spawn(async move { pw.warm_all(&init_sha).await; });
    }

    let (binary_sha256, gpu_name) = (compute_binary_sha256(), detect_gpu_name());
    let state = Arc::new(AppState {
        workbench_dir, node_bin, binary_sha256: binary_sha256.clone(), gpu_name: gpu_name.clone(),
        encoder_h264: encoder_h264.clone(), encoder_hevc: encoder_hevc.clone(),
        cas: Arc::new(CasStore::new(cas_dir.clone(), cas_max_mib.saturating_mul(1024 * 1024))),
        skia_pool, semaphore: Arc::new(Semaphore::new(max_jobs)), active_jobs: AtomicUsize::new(0),
        draining: AtomicBool::new(false), drain_notify: Notify::new(),
        cpu_cores, max_jobs, workers_per_job, job_timeout: Duration::from_secs(job_timeout_secs), require_ac_power,
        total_jobs: AtomicU64::new(0), total_frames: AtomicU64::new(0), total_timeouts: AtomicU64::new(0), auth_token, allow_cloud_proxy,
    });
    let app = Router::new()
        .route("/healthz", get(healthz)).route("/drain", post(drain_http)).route("/undrain", post(undrain_http))
        .route("/cas/missing", post(cas_missing)).route("/render", post(render_http)).route("/render-local", post(render_local_http))
        .layer(middleware::from_fn_with_state(Arc::clone(&state), lan_guard_middleware))
        .layer(DefaultBodyLimit::max(256 * 1024 * 1024))
        .with_state(Arc::clone(&state));
    let listener = tokio::net::TcpListener::bind(&listen).await.expect("bind failed");
    let pool_shutdown = Arc::clone(&state.skia_pool);
    eprintln!("{}", serde_json::json!({
        "event": "opl_renderd_started", "version": env!("CARGO_PKG_VERSION"), "listen": listen,
        "binarySha256": binary_sha256, "gpuName": gpu_name, "encoderH264": encoder_h264.name, "encoderHevc": encoder_hevc.name,
        "cpuCores": cpu_cores, "maxJobs": max_jobs, "workersPerJob": workers_per_job, "poolProcesses": pool_processes,
        "jobTimeoutSecs": job_timeout_secs, "skiaWarmPool": pool_enabled,
        "transport": if cfg!(unix) && !pipeline::is_shm_nv12_disabled() { "shm_nv12_v2" } else if cfg!(unix) { "raw_rgba_stream" } else { "tcp_shm" },
        "casDir": cas_dir, "casMaxMib": cas_max_mib, "requireAcPower": require_ac_power, "lanGuard": true,
    }));
    let shutdown = async {
        #[cfg(unix)]
        {
            use tokio::signal::unix::{SignalKind, signal};
            let mut sigterm = signal(SignalKind::terminate()).expect("install SIGTERM handler");
            tokio::select! { _ = tokio::signal::ctrl_c() => {}, _ = sigterm.recv() => {} }
        }
        #[cfg(not(unix))] { let _ = tokio::signal::ctrl_c().await; }
    };
    axum::serve(listener, app.into_make_service_with_connect_info::<SocketAddr>()).with_graceful_shutdown(shutdown).await.expect("serve failed");
    pool_shutdown.shutdown_all().await;
}

#[cfg(test)]
mod tests {
    use super::*;
    use flate2::{Compression, write::GzEncoder};
    use std::io::Write;

    async fn run_plugin_e2e(tag: &str, protocol: &str, script_name: &str, script_body: &str, caps: &[&str], alpha: bool, w: u32, h: u32, time_offset_sec: Option<f64>) -> (PathBuf, pipeline::RenderReceipt) {
        let tmp = std::env::temp_dir().join(format!("opl_{tag}_{}", uuid::Uuid::new_v4().simple()));
        let (wb, eng) = (tmp.join("workbench"), tmp.join(format!("engines/{tag}")));
        std::fs::create_dir_all(&wb).unwrap();
        std::fs::create_dir_all(&eng).unwrap();
        std::fs::write(eng.join(script_name), script_body).unwrap();
        let runner = if script_name.ends_with(".py") { "{python}" } else { "{node}" };
        std::fs::write(eng.join("engine.manifest.json"), serde_json::json!({
            "schema": "opl.autocast.animation_engine.v1", "engine_id": tag, "semver": "1.0.0",
            "protocol": protocol, "command": [runner, format!("{{engine_dir}}/{script_name}"), "{config}"], "required_capabilities": caps
        }).to_string()).unwrap();
        let audio = tmp.join("sil.wav");
        let out = tmp.join(if alpha { "out.mov" } else { "out.mp4" });
        assert!(std::process::Command::new("ffmpeg").args(["-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono", "-t", "0.5", audio.to_str().unwrap()]).status().unwrap().success());
        let enc = EncoderInfo { name: "libx264".into(), args: vec!["-c:v".into(), "libx264".into(), "-pix_fmt".into(), "yuv420p".into()] };
        let cfg = RenderConfig {
            project_root: tmp.clone(), audio, output: out.clone(), fps: 12, width: w, height: h, clean: true,
            skia_workers: Some(1), skia_gpu: false, qa_grid_out: None, qa_report_out: None, film_bundle: None, codec: None,
            simulate_hang_ms: None, required_sub_engines: None, isolated_subprocess: true, engine_id: Some(tag.into()),
            engine_params: None, qa_profile: None, theme_tokens: alpha.then(|| serde_json::json!({ "preset_id": "clinical_slate" })),
            alpha, time_offset_sec,
        };
        let receipt = run_render_job_with_watchdog(&wb, "node", &enc, &cfg, 1, None, "sha", Duration::from_secs(20)).await.unwrap();
        assert!(out.is_file());
        (tmp, receipt)
    }

    #[test]
    fn lan_listen_extract_semver_and_qa_unit_checks() {
        assert!(is_trusted_lan_ip("127.0.0.1".parse().unwrap()) && is_trusted_lan_ip("::1".parse().unwrap()));
        assert!(is_trusted_lan_ip(IpAddr::V4(std::net::Ipv4Addr::new(192, 168, 0, 10))));
        assert!(is_trusted_lan_ip(IpAddr::V4(std::net::Ipv4Addr::new(100, 64, 0, 1))));
        assert!(is_trusted_lan_ip(IpAddr::V6(std::net::Ipv4Addr::new(100, 64, 0, 2).to_ipv6_mapped())));
        assert!(!is_trusted_lan_ip("8.8.8.8".parse().unwrap()) && !is_trusted_lan_ip("1.1.1.1".parse().unwrap()));
        assert_eq!(resolve_listen_addr(None, None, None), "0.0.0.0:18930");
        assert_eq!(resolve_listen_addr(None, None, Some("8080".into())), "0.0.0.0:8080");
        assert_eq!(resolve_listen_addr(None, Some("127.0.0.1:19000".into()), Some("8080".into())), "127.0.0.1:19000");
        assert_eq!(resolve_listen_addr(Some("127.0.0.1:19001".into()), Some("127.0.0.1:19000".into()), Some("8080".into())), "127.0.0.1:19001");
        assert!(validate_cloud_proxy_config(false, &None).is_ok() && validate_cloud_proxy_config(true, &None).is_err());
        assert!(validate_cloud_proxy_config(true, &Some("   ".into())).is_err() && validate_cloud_proxy_config(true, &Some("secret-token".into())).is_ok());

        let mut tar_bytes = Vec::new();
        {
            let mut b = tar::Builder::new(&mut tar_bytes);
            let mut h = tar::Header::new_gnu(); h.set_size(17); h.set_mode(0o644); h.set_cksum();
            b.append_data(&mut h, "dist/film.js", &b"hello opl-renderd"[..]).unwrap(); b.finish().unwrap();
        }
        let d1 = std::env::temp_dir().join(format!("opl_tar_r_{}", uuid::Uuid::new_v4().simple()));
        assert_eq!(safe_extract_bundle(&tar_bytes, &d1).unwrap(), "tar");
        assert_eq!(std::fs::read(d1.join("dist/film.js")).unwrap(), b"hello opl-renderd");
        let mut gz = GzEncoder::new(Vec::new(), Compression::fast()); gz.write_all(&tar_bytes).unwrap();
        let d2 = std::env::temp_dir().join(format!("opl_tar_g_{}", uuid::Uuid::new_v4().simple()));
        assert_eq!(safe_extract_bundle(&gz.finish().unwrap(), &d2).unwrap(), "gzip");
        let _ = (std::fs::remove_dir_all(&d1), std::fs::remove_dir_all(&d2));

        let have = BTreeMap::from([("stage_engine".into(), "2.5.0".into()), ("subtitle_engine".into(), "2.6.0".into()), ("asset_engine:example-pack".into(), "1.4.0".into())]);
        assert!(check_version_fencing(&have, &BTreeMap::from([("stage_engine".into(), "2.5".into()), ("asset_engine:example-pack".into(), "1.4.0".into())])).is_empty());
        assert_eq!(check_version_fencing(&have, &BTreeMap::from([("subtitle_engine".into(), "2.7.0".into())]))[0]["engine"], "subtitle_engine");

        let (w, h) = (640usize, 360usize);
        let mut rgba = vec![20u8; w * h * 4];
        for y in 352..360 { for x in 0..w { let i = (y * w + x) * 4; rgba[i..i + 4].copy_from_slice(&[250, 250, 250, 255]); } }
        let plan = qa50::QaSamplePlan::from_score(&qa50::ScoreDoc { duration: 2.0, _fps: Some(24), shots: vec![qa50::ScoreShot { id: "s1".into(), start: 0.0, end: 2.0 }] }, 24, 48);
        let (mut ap, mut af) = (qa50::Qa50Accumulator::new(plan.clone(), w, h, qa50::QaProfile::papercut_default()), qa50::Qa50Accumulator::new(plan, w, h, qa50::QaProfile::full_frame_default("manim")));
        for f in 0..48 { ap.ingest_rgba_frame(f, &rgba, false); af.ingest_rgba_frame(f, &rgba, false); }
        assert!(ap.finalize(None, 0.0).blank_strip_violations >= 1 && af.finalize(None, 0.0).blank_strip_violations == 0);
        let caps = build_capabilities_json(true);
        for f in ["multi_engine_compositor", "custom_scene_scripts", "theme_tokens_v1", "alpha_mov_output", "time_offset_slicing"] { assert_eq!(caps[f], serde_json::json!(true)); }
        assert_eq!(compute_workers_per_job(24, 3), 6);
    }

    #[tokio::test]
    async fn watchdog_and_plugin_registry_tests() {
        let wb = std::env::temp_dir();
        let enc = EncoderInfo { name: "libx264".into(), args: vec![] };
        let cfg = RenderConfig {
            project_root: wb.clone(), audio: wb.join("nonexistent.wav"), output: wb.join("out.mp4"), fps: 24, width: 1280, height: 720,
            clean: false, skia_workers: Some(2), skia_gpu: false, qa_grid_out: None, qa_report_out: None, film_bundle: None, codec: None,
            simulate_hang_ms: Some(10_000), required_sub_engines: None, isolated_subprocess: false, engine_id: None,
            engine_params: None, qa_profile: None, theme_tokens: None, alpha: false, time_offset_sec: None,
        };
        let t0 = Instant::now();
        assert!(run_render_job_with_watchdog(&wb, "node", &enc, &cfg, 2, None, "sha", Duration::from_millis(250)).await.unwrap_err().starts_with("render_job_timeout:"));
        assert!(t0.elapsed() < Duration::from_secs(2));

        let tmp = std::env::temp_dir().join(format!("opl_eng_t_{}", uuid::Uuid::new_v4().simple()));
        let ext = tmp.join("ext/demo_custom");
        std::fs::create_dir_all(tmp.join("wb")).unwrap(); std::fs::create_dir_all(&ext).unwrap();
        std::fs::write(ext.join("engine.manifest.json"), r#"{"engine_id":"demo_custom","semver":"1.2.3","protocol":"raw_rgba_stream","command":["{node}","{engine_dir}/p.mjs","{config}"],"required_capabilities":["node"],"extra":true}"#).unwrap();
        let reg = engines::EngineRegistry::discover_with_extra(&tmp.join("wb"), "node", &[tmp.join("ext")]);
        assert!(reg.get("papercut_theatre").is_some() && reg.get("demo_custom").unwrap().manifest.semver == "1.2.3");
        let _ = std::fs::remove_dir_all(&tmp);
    }

    #[tokio::test]
    async fn raw_clip_and_alpha_plugin_e2e() {
        let (t1, r1) = run_plugin_e2e("tiny_raw", "raw_rgba_stream", "p.mjs", "import fs from 'node:fs';const c=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));const h=Buffer.alloc(4),b=Buffer.alloc(c.width*c.height*4,80);for(let f=0;f<c.frames;f++){h.writeUInt32LE(f,0);b.fill((f*20)&255,0,4);process.stdout.write(h);process.stdout.write(b);}", &["node"], false, 320, 180, None).await;
        assert_eq!((r1.engine_id.as_str(), r1.engine_protocol.as_str()), ("tiny_raw", "raw_rgba_stream"));
        let _ = std::fs::remove_dir_all(&t1);

        let (t2, r2) = run_plugin_e2e("tiny_clip", "clip_render", "p.py", "import json,subprocess,sys;c=json.load(open(sys.argv[1]));subprocess.check_call(['ffmpeg','-v','error','-y','-f','lavfi','-i',f'testsrc2=size={c[\"width\"]}x{c[\"height\"]}:rate={c[\"fps\"]}','-t',str(c['duration']),'-c:v','libx264','-pix_fmt','yuv420p',c['clip_out']])", &["python3", "ffmpeg"], false, 320, 180, None).await;
        assert_eq!((r2.engine_id.as_str(), r2.engine_protocol.as_str()), ("tiny_clip", "clip_render"));
        let _ = std::fs::remove_dir_all(&t2);

        let (t3, r3) = run_plugin_e2e("tiny_alpha", "raw_rgba_stream", "p.mjs", "import fs from 'node:fs';const c=JSON.parse(fs.readFileSync(process.argv[2],'utf8'));fs.writeFileSync(c.project_root+'/obs.json',JSON.stringify({alpha:c.alpha,t:c.time_offset_sec,p:c.theme_tokens?.preset_id}));const h=Buffer.alloc(4),b=Buffer.alloc(c.width*c.height*4,0);for(let f=0;f<c.frames;f++){h.writeUInt32LE(f,0);b.fill(0);for(let y=40;y<48;y++)for(let x=60;x<68;x++){const i=(y*c.width+x)*4;b[i]=220;b[i+1]=70;b[i+2]=50;b[i+3]=255;}process.stdout.write(h);process.stdout.write(b);}", &["node"], true, 128, 96, Some(7.25)).await;
        assert_eq!((r3.video_encoder.as_str(), r3.qa_inline.blank_strip_violations), ("qtrle", 0));
        let obs: serde_json::Value = serde_json::from_str(&std::fs::read_to_string(t3.join("obs.json")).unwrap()).unwrap();
        assert_eq!((obs["alpha"].as_bool(), obs["t"].as_f64(), obs["p"].as_str()), (Some(true), Some(7.25), Some("clinical_slate")));
        let raw = std::process::Command::new("ffmpeg").args(["-v", "error", "-i", t3.join("out.mov").to_str().unwrap(), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "pipe:1"]).output().unwrap();
        assert!(raw.status.success() && raw.stdout[3] == 0 && raw.stdout[(44 * 128 + 64) * 4 + 3] == 255);
        let _ = std::fs::remove_dir_all(&t3);
    }
}
