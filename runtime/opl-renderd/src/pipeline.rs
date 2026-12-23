//! Single-pass Rust rendering & muxing pipeline (SSOT Rev 1.2):
//! - Persistent Node Skia Worker Pool (`skia_persistent_pool.mjs`) with automatic one-shot fallback
//! - Node-level CPU core budget: `workers_per_job = min(6, max(2, floor((cores - 2) / max_jobs)))`
//! - Per-job `tokio::time::timeout` (default 300s) + Unix process-group `SIGKILL` reaper (`ProcessGroupKillGuard`)
//! - Zero-decode inline 50-pt visual QA (`qa50.rs`) -> hardware H.264/HEVC MP4.

use crate::qa50::{Qa50Accumulator, Qa50Telemetry, QaSamplePlan, ScoreDoc};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::{Duration, Instant};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;
use tokio::process::{Child, Command};
use tokio::sync::Mutex;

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

/// Persistent warm Node Skia Worker Pool supervisor (`skia_persistent_pool.mjs`).
pub struct SkiaPersistentPool {
    workbench_dir: PathBuf,
    node_bin: String,
    pool_workers: usize,
    enabled: bool,
    hot_reloads: std::sync::atomic::AtomicU64,
    inner: Mutex<Option<PoolProcess>>,
}

struct PoolProcess {
    child: Child,
    port: u16,
    warm_workers: usize,
    manifest_sha256: String,
    pid: Option<u32>,
}

impl SkiaPersistentPool {
    pub fn new(workbench_dir: PathBuf, node_bin: String, pool_workers: usize, enabled: bool) -> Self {
        Self {
            workbench_dir,
            node_bin,
            pool_workers: pool_workers.clamp(2, 24),
            enabled,
            hot_reloads: std::sync::atomic::AtomicU64::new(0),
            inner: Mutex::new(None),
        }
    }

    pub fn is_enabled(&self) -> bool {
        self.enabled
    }

    pub async fn status(&self) -> (bool, usize, Option<String>, u64) {
        let reloads = self.hot_reloads.load(std::sync::atomic::Ordering::Relaxed);
        if !self.enabled {
            return (false, 0, None, reloads);
        }
        let mut guard = self.inner.lock().await;
        if let Some(p) = guard.as_mut() {
            if let Ok(None) = p.child.try_wait() {
                return (true, p.warm_workers, Some(p.manifest_sha256.clone()), reloads);
            }
            *guard = None;
        }
        (false, 0, None, reloads)
    }

    pub async fn ensure_warm_port(&self, expected_manifest_sha: &str) -> Result<(u16, Option<u32>), String> {
        if !self.enabled {
            return Err("skia_pool_disabled".into());
        }
        let mut guard = self.inner.lock().await;
        if let Some(existing) = guard.as_mut() {
            if let Ok(None) = existing.child.try_wait() {
                if expected_manifest_sha.is_empty() || existing.manifest_sha256 == expected_manifest_sha {
                    return Ok((existing.port, existing.pid));
                }
                #[cfg(unix)]
                if let Some(pid) = existing.pid {
                    if pid > 1 {
                        unsafe {
                            let _ = kill(-(pid as i32), 9);
                            let _ = kill(pid as i32, 9);
                        }
                    }
                }
                let _ = existing.child.kill().await;
                let _ = existing.child.wait().await;
                self.hot_reloads.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
            }
            *guard = None;
        }

        let script = self.workbench_dir.join("scripts/skia_persistent_pool.mjs");
        if !script.is_file() {
            return Err(format!("missing skia_persistent_pool.mjs at {}", script.display()));
        }

        let mut cmd = Command::new(&self.node_bin);
        cmd.arg(&script)
            .arg(self.pool_workers.to_string())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        configure_isolated_process_group(&mut cmd);

        let mut child = cmd.spawn().map_err(|e| format!("spawn skia_persistent_pool failed: {e}"))?;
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
                let port = doc["port"].as_u64().ok_or("missing port in skia pool ready")? as u16;
                let warm = doc["warm_workers"].as_u64().unwrap_or(self.pool_workers as u64) as usize;
                // Keep draining stdout quietly so child never blocks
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
                    port,
                    warm_workers: warm,
                    manifest_sha256: expected_manifest_sha.to_string(),
                    pid: child_pid,
                });
                Ok((port, child_pid))
            }
            _ => {
                let _ = child.kill().await;
                Err("skia_persistent_pool init timed out".into())
            }
        }
    }
}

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
    skia_pool: Option<&SkiaPersistentPool>,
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
    skia_pool: Option<&SkiaPersistentPool>,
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

    let score_path = cfg.project_root.join("score.json");
    let score_doc: ScoreDoc = if score_path.is_file() {
        let txt = std::fs::read_to_string(&score_path).map_err(|e| format!("读 score.json 失败: {e}"))?;
        serde_json::from_str(&txt).unwrap_or(ScoreDoc { duration, _fps: Some(fps), shots: Vec::new() })
    } else {
        ScoreDoc { duration, _fps: Some(fps), shots: Vec::new() }
    };
    let qa_plan = QaSamplePlan::from_score(&score_doc, fps, frames);
    let mut qa_acc = Qa50Accumulator::new(qa_plan, width as usize, height as usize);

    if let Some(parent) = cfg.output.parent() {
        std::fs::create_dir_all(parent).map_err(|e| format!("创建输出目录失败: {e}"))?;
    }
    let temp_mp4 = cfg.output.with_extension(format!("renderd.{}.mp4", uuid::Uuid::new_v4().simple()));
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

    let stream_cfg = serde_json::json!({
        "project_root": cfg.project_root,
        "film_bundle": cfg.film_bundle.as_deref().unwrap_or("dist/film.js"),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": frames,
        "clean": cfg.clean,
        "skia_workers": workers,
        "skia_gpu": skia_gpu_eff,
    });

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
    ff_cmd.args(&encoder.args);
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
    let mut pool_stream: Option<TcpStream> = None;
    let mut subprocess_pid: Option<u32> = None;
    if !force_isolated {
        if let Some(pool) = skia_pool.filter(|p| p.is_enabled()) {
            if let Ok((port, warm_pid)) = pool.ensure_warm_port(workbench_manifest_sha).await {
                if let Ok(mut sock) = TcpStream::connect(("127.0.0.1", port)).await {
                    let _ = sock.set_nodelay(true);
                    let mut payload = serde_json::to_vec(&stream_cfg).unwrap();
                    payload.push(b'\n');
                    if sock.write_all(&payload).await.is_ok() {
                        pool_stream = Some(sock);
                        subprocess_pid = warm_pid;
                    }
                }
            }
        }
    }

    let warm_pool_used = pool_stream.is_some();
    let mut oneshot_producer: Option<Child> = None;
    let mut oneshot_err_task = None;
    let mut oneshot_stdout = None;

    if !warm_pool_used {
        std::fs::write(&cfg_tmp, serde_json::to_vec(&stream_cfg).unwrap())
            .map_err(|e| format!("写入 stream 配置失败: {e}"))?;
        let producer_script = workbench_dir.join("scripts/skia_raw_stream.mjs");
        let mut prod_cmd = Command::new(node_bin);
        prod_cmd
            .arg(&producer_script)
            .arg(&cfg_tmp)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        configure_isolated_process_group(&mut prod_cmd);
        let mut producer = prod_cmd
            .spawn()
            .map_err(|e| format!("启动 Skia 帧流进程失败: {e}"))?;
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
    }

    let mut hdr = [0u8; 4];
    let mut frame_buf = vec![0u8; frame_bytes];
    let mut frames_written: usize = 0;
    let mut qa_total_ms: f64 = 0.0;

    let loop_res: Result<(), String> = async {
        for _ in 0..frames {
            if let Some(sock) = pool_stream.as_mut() {
                sock.read_exact(&mut hdr)
                    .await
                    .map_err(|e| format!("读取热池帧头失败 (done={frames_written}/{frames}): {e}"))?;
                let frame_id = u32::from_le_bytes(hdr) as usize;
                sock.read_exact(&mut frame_buf)
                    .await
                    .map_err(|e| format!("读取热池帧像素失败 (frame={frame_id}): {e}"))?;
                if qa_acc.plan().needs_frame(frame_id) {
                    let tq = Instant::now();
                    qa_acc.ingest_rgba_frame(frame_id, &frame_buf, cfg.qa_grid_out.is_some());
                    qa_total_ms += tq.elapsed().as_secs_f64() * 1000.0;
                }
                ff_stdin
                    .write_all(&frame_buf)
                    .await
                    .map_err(|e| format!("写入 FFmpeg 管道失败 (frame={frame_id}): {e}"))?;
            } else if let Some(prod_stdout) = oneshot_stdout.as_mut() {
                prod_stdout
                    .read_exact(&mut hdr)
                    .await
                    .map_err(|e| format!("读取帧头失败 (done={frames_written}/{frames}): {e}"))?;
                let frame_id = u32::from_le_bytes(hdr) as usize;
                prod_stdout
                    .read_exact(&mut frame_buf)
                    .await
                    .map_err(|e| format!("读取帧像素失败 (frame={frame_id}): {e}"))?;
                if qa_acc.plan().needs_frame(frame_id) {
                    let tq = Instant::now();
                    qa_acc.ingest_rgba_frame(frame_id, &frame_buf, cfg.qa_grid_out.is_some());
                    qa_total_ms += tq.elapsed().as_secs_f64() * 1000.0;
                }
                ff_stdin
                    .write_all(&frame_buf)
                    .await
                    .map_err(|e| format!("写入 FFmpeg 管道失败 (frame={frame_id}): {e}"))?;
            }
            frames_written += 1;
        }
        Ok(())
    }
    .await;

    drop(ff_stdin);
    let _ = std::fs::remove_file(&cfg_tmp);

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

    Ok(RenderReceipt {
        status: "rendered".into(),
        render_engine: if warm_pool_used {
            "rust-opl-renderd+skia-warm-pool".into()
        } else {
            "rust-opl-renderd+skia".into()
        },
        video_encoder: encoder.name.clone(),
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
}
