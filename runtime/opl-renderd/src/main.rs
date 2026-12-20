//! `opl-renderd`: Persistent Rust rendering & zero-decode inline QA daemon for AutoCast.
//!
//! Supports:
//! - One-shot CLI mode: `opl-renderd --render-config render.json`
//! - Persistent HTTP daemon: `opl-renderd --listen 0.0.0.0:18930 --max-jobs 3`
//!   - `GET /healthz`: encoder capability, active/max slots, cumulative stats
//!   - `POST /render`: upload `tar.gz` bundle + metadata, returns MP4 bytes + `X-Opl-Render-Receipt` header

mod pipeline;
mod qa50;
#[cfg(feature = "native-vello")]
mod vello_bench;

use axum::{
    Json, Router,
    body::Body,
    extract::{DefaultBodyLimit, Multipart, State},
    http::{HeaderMap, HeaderValue, StatusCode, header},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use flate2::read::GzDecoder;
use pipeline::{EncoderInfo, RenderConfig, detect_best_encoder, run_render_job};
use std::io::Cursor;
use std::path::{Component, Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicU64, Ordering},
};
use tar::Archive;
use tokio::sync::Semaphore;

struct AppState {
    workbench_dir: PathBuf,
    node_bin: String,
    encoder_h264: EncoderInfo,
    encoder_hevc: EncoderInfo,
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

fn safe_extract_tar_gz(bytes: &[u8], dest: &Path) -> Result<(), String> {
    std::fs::create_dir_all(dest).map_err(|e| format!("创建临时目录失败: {e}"))?;
    let gz = GzDecoder::new(Cursor::new(bytes));
    let mut ar = Archive::new(gz);
    for entry_res in ar.entries().map_err(|e| format!("读取 tar.gz 失败: {e}"))? {
        let mut entry = entry_res.map_err(|e| format!("读取 tar 条目失败: {e}"))?;
        let rel = entry.path().map_err(|e| format!("非法路径: {e}"))?.into_owned();
        if rel.is_absolute() || rel.components().any(|c| matches!(c, Component::ParentDir)) {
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

async fn healthz(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let available = state.semaphore.available_permits();
    let ac_ok = !state.require_ac_power || is_ac_power_connected();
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
        "maxJobs": state.max_jobs,
        "busyJobs": state.max_jobs.saturating_sub(available),
        "totalJobsCompleted": state.total_jobs.load(Ordering::Relaxed),
        "totalFramesRendered": state.total_frames.load(Ordering::Relaxed),
        "workbenchDir": state.workbench_dir,
    }))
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

    if let Err(e) = safe_extract_tar_gz(&tar_data, &job_dir) {
        return (StatusCode::BAD_REQUEST, Json(serde_json::json!({ "error": e }))).into_response();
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
    if let Ok(hdr_json) = serde_json::to_string(&receipt) {
        if let Ok(hv) = HeaderValue::from_str(&hdr_json) {
            resp.headers_mut().insert("x-opl-render-receipt", hv);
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
    let require_ac_power = std::env::var("OPL_REQUIRE_AC_POWER").ok().as_deref() == Some("1");
    let auth_token = std::env::var("OPL_RENDERD_TOKEN").ok().filter(|s| !s.is_empty());

    let state = Arc::new(AppState {
        workbench_dir,
        node_bin,
        encoder_h264: encoder_h264.clone(),
        encoder_hevc: encoder_hevc.clone(),
        semaphore: Arc::new(Semaphore::new(max_jobs)),
        max_jobs,
        require_ac_power,
        total_jobs: AtomicU64::new(0),
        total_frames: AtomicU64::new(0),
        auth_token,
    });

    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/render", post(render_http))
        .route("/render-local", post(render_local_http))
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
            "requireAcPower": require_ac_power,
        })
    );
    axum::serve(listener, app).await.expect("serve failed");
}
