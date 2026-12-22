//! `opl-renderd`: Persistent Rust rendering & zero-decode inline QA daemon for AutoCast.
//!
//! Supports:
//! - One-shot CLI mode: `opl-renderd --render-config render.json`
//! - Persistent HTTP daemon: `opl-renderd --listen 0.0.0.0:18930 --max-jobs 3`
//!   - `GET /healthz`: encoder capability, active/max slots, CAS stats, cumulative stats
//!   - `POST /cas/missing`: query missing SHA-256 content-addressed asset blobs
//!   - `POST /render`: upload `tar.zst` / `tar.gz` / `tar` bundle + metadata, returns MP4 bytes + `X-Opl-Render-Receipt` header

mod cas;
mod pipeline;
mod qa50;
#[cfg(feature = "native-vello")]
mod vello_bench;

use axum::{
    Json, Router,
    body::Body,
    extract::{ConnectInfo, DefaultBodyLimit, Multipart, Request, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use cas::{CasStore, is_valid_sha256};
use flate2::read::GzDecoder;
use pipeline::{EncoderInfo, RenderConfig, detect_best_encoder, run_render_job};
use ruzstd::decoding::StreamingDecoder;
use std::io::Cursor;
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicU64, Ordering},
};
use tar::Archive;
use tokio::sync::Semaphore;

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
                || (oct[0] == 100 && (oct[1] & 0b1100_0000) == 64) // Tailscale CGNAT CGNAT-64/10
        }
        IpAddr::V6(v6) => {
            let seg0 = v6.segments()[0];
            v6.is_loopback()
                || (seg0 & 0xfe00) == 0xfc00 // Unique Local fc00::/7
                || (seg0 & 0xffc0) == 0xfe80 // Link-Local fe80::/10
        }
    }
}

async fn lan_guard_middleware(req: Request, next: Next) -> Response {
    if let Some(ci) = req.extensions().get::<ConnectInfo<SocketAddr>>() {
        if !is_trusted_lan_ip(ci.0.ip()) {
            return (
                StatusCode::FORBIDDEN,
                Json(serde_json::json!({ "ok": false, "error": "forbidden_non_lan_peer" })),
            )
                .into_response();
        }
    }
    next.run(req).await
}

struct AppState {
    workbench_dir: PathBuf,
    node_bin: String,
    encoder_h264: EncoderInfo,
    encoder_hevc: EncoderInfo,
    cas: Arc<CasStore>,
    semaphore: Arc<Semaphore>,
    max_jobs: usize,
    require_ac_power: bool,
    total_jobs: AtomicU64,
    total_frames: AtomicU64,
    auth_token: Option<String>,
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
        && !rel.components().any(|c| matches!(c, Component::ParentDir | Component::RootDir | Component::Prefix(_)))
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
        PathBuf::from(home).join(".cache").join("opl-renderd-cas")
    } else {
        std::env::temp_dir().join("opl-renderd-cas")
    }
}

async fn healthz(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let available = state.semaphore.available_permits();
    let ac_ok = !state.require_ac_power || is_ac_power_connected();
    let (cas_entries, cas_bytes) = state.cas.stats();
    Json(serde_json::json!({
        "ok": true,
        "ready": ac_ok,
        "service": "opl-renderd",
        "version": env!("CARGO_PKG_VERSION"),
        "encoder": state.encoder_h264.name,
        "encoders": {
            "h264": state.encoder_h264.name,
            "hevc": state.encoder_hevc.name,
        },
        "capabilities": {
            "cas": true,
            "zstd": true,
            "lan_guard": true,
        },
        "cas": {
            "entries": cas_entries,
            "bytes": cas_bytes,
            "maxMib": state.cas.max_mib(),
        },
        "maxJobs": state.max_jobs,
        "busyJobs": state.max_jobs.saturating_sub(available),
        "totalJobsCompleted": state.total_jobs.load(Ordering::Relaxed),
        "totalFramesRendered": state.total_frames.load(Ordering::Relaxed),
        "workbenchDir": state.workbench_dir,
    }))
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
    let _permit = match state.semaphore.clone().acquire_owned().await {
        Ok(p) => p,
        Err(_) => {
            return (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({ "error": "shutting_down" }))).into_response();
        }
    };
    if cfg.qa_report_out.is_none() {
        cfg.qa_report_out = Some(PathBuf::from(format!("{}.qa_inline.json", cfg.output.display())));
    }
    let enc = pick_encoder(&state, cfg.codec.as_deref());
    match run_render_job(&state.workbench_dir, &state.node_bin, enc, &cfg).await {
        Ok(receipt) => {
            state.total_jobs.fetch_add(1, Ordering::Relaxed);
            state.total_frames.fetch_add(receipt.frames as u64, Ordering::Relaxed);
            (StatusCode::OK, Json(receipt)).into_response()
        }
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({ "error": e }))).into_response(),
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

    let _permit = match state.semaphore.clone().acquire_owned().await {
        Ok(p) => p,
        Err(_) => {
            return (StatusCode::SERVICE_UNAVAILABLE, Json(serde_json::json!({ "error": "shutting_down" }))).into_response();
        }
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

    // Ingest any uploaded content-addressed asset blobs before hydrating links.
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

    // Hydrate `cas_links: { "assets/...": "<sha256>" }` via zero-copy hardlinks (return 409 if any blob missing).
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
            if !state.cas.has(&h) {
                if !missing.contains(&h) {
                    missing.push(h.clone());
                }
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
    let out_mp4 = job_dir.join("out.mp4");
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
    };

    let enc = pick_encoder(&state, cfg.codec.as_deref());
    let receipt = match run_render_job(&state.workbench_dir, &state.node_bin, enc, &cfg).await {
        Ok(r) => r,
        Err(e) => {
            return (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({ "error": e }))).into_response();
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
    resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static("video/mp4"));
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

    #[cfg(feature = "native-vello")]
    if args.iter().any(|a| a == "--bench-vello") {
        let frames = parse_arg(&args, "--frames").and_then(|s| s.parse().ok()).unwrap_or(120);
        vello_bench::run_vello_paper_theatre_bench(1280, 720, frames);
        return;
    }

    let workbench_dir = parse_arg(&args, "--workbench")
        .map(PathBuf::from)
        .or_else(|| std::env::var("OPL_WORKBENCH_DIR").ok().map(PathBuf::from))
        .unwrap_or_else(|| {
            std::env::current_exe()
                .ok()
                .and_then(|p| p.parent().map(|d| d.join("../workbench")))
                .unwrap_or_else(|| std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")))
        });
    let node_bin = parse_arg(&args, "--node")
        .or_else(|| std::env::var("OPL_NODE_BIN").ok())
        .unwrap_or_else(|| {
            if Path::new("/opt/homebrew/bin/node").is_file() {
                "/opt/homebrew/bin/node".into()
            } else {
                "node".into()
            }
        });

    let encoder_h264 = detect_best_encoder("h264", 1280, 720, 24);
    let encoder_hevc = detect_best_encoder("hevc", 1280, 720, 24);

    if let Some(cfg_path) = parse_arg(&args, "--render-config") {
        let raw = std::fs::read_to_string(&cfg_path).expect("failed to read render-config");
        let cfg: RenderConfig = serde_json::from_str(&raw).expect("invalid render-config JSON");
        let selected = match cfg.codec.as_deref().unwrap_or("h264").to_ascii_lowercase().as_str() {
            "hevc" | "h265" => &encoder_hevc,
            _ => &encoder_h264,
        };
        match run_render_job(&workbench_dir, &node_bin, selected, &cfg).await {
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

    let listen = parse_arg(&args, "--listen").unwrap_or_else(|| "0.0.0.0:18930".into());
    let max_jobs: usize = parse_arg(&args, "--max-jobs")
        .and_then(|s| s.parse().ok())
        .unwrap_or(2)
        .max(1);
    let cas_dir = parse_arg(&args, "--cas-dir")
        .map(PathBuf::from)
        .or_else(|| std::env::var("OPL_RENDERD_CAS_DIR").ok().filter(|s| !s.is_empty()).map(PathBuf::from))
        .unwrap_or_else(default_cas_dir);
    let cas_max_mib: u64 = parse_arg(&args, "--cas-max-mib")
        .and_then(|s| s.parse().ok())
        .or_else(|| std::env::var("OPL_RENDERD_CAS_MAX_MIB").ok().and_then(|s| s.parse().ok()))
        .unwrap_or(4096);
    let cas = Arc::new(CasStore::new(cas_dir.clone(), cas_max_mib.saturating_mul(1024 * 1024)));
    let require_ac_power = std::env::var("OPL_REQUIRE_AC_POWER").ok().as_deref() == Some("1");
    let auth_token = std::env::var("OPL_RENDERD_TOKEN").ok().filter(|s| !s.is_empty());

    let state = Arc::new(AppState {
        workbench_dir,
        node_bin,
        encoder_h264: encoder_h264.clone(),
        encoder_hevc: encoder_hevc.clone(),
        cas,
        semaphore: Arc::new(Semaphore::new(max_jobs)),
        max_jobs,
        require_ac_power,
        total_jobs: AtomicU64::new(0),
        total_frames: AtomicU64::new(0),
        auth_token,
    });

    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/cas/missing", post(cas_missing))
        .route("/render", post(render_http))
        .route("/render-local", post(render_local_http))
        .layer(middleware::from_fn(lan_guard_middleware))
        .layer(DefaultBodyLimit::max(256 * 1024 * 1024))
        .with_state(state);

    let listener = tokio::net::TcpListener::bind(&listen).await.expect("bind failed");
    eprintln!(
        "{}",
        serde_json::json!({
            "event": "opl_renderd_started",
            "listen": listen,
            "encoderH264": encoder_h264.name,
            "encoderHevc": encoder_hevc.name,
            "maxJobs": max_jobs,
            "casDir": cas_dir,
            "casMaxMib": cas_max_mib,
            "requireAcPower": require_ac_power,
            "lanGuard": true,
        })
    );
    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .await
    .expect("serve failed");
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

    #[test]
    fn extracts_real_zstd_cli_bundle_when_available() {
        let zstd_bin = std::env::var_os("HOME")
            .map(|h| PathBuf::from(h).join(".local/bin/zstd"))
            .filter(|p| p.is_file())
            .unwrap_or_else(|| PathBuf::from("zstd"));
        let Ok(mut child) = std::process::Command::new(zstd_bin)
            .args(["-1", "-q", "-c"])
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .spawn()
        else {
            return;
        };
        let raw = make_sample_tar();
        child.stdin.take().unwrap().write_all(&raw).unwrap();
        let out = child.wait_with_output().unwrap();
        if !out.status.success() {
            return;
        }
        let d3 = std::env::temp_dir().join(format!("opl_tar_zst_{}", uuid::Uuid::new_v4().simple()));
        assert_eq!(safe_extract_bundle(&out.stdout, &d3).unwrap(), "zstd");
        assert_eq!(std::fs::read(d3.join("dist/film.js")).unwrap(), b"hello opl-renderd");
        let _ = std::fs::remove_dir_all(&d3);
    }
}
