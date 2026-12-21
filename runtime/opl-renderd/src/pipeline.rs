//! Single-pass Rust rendering & muxing pipeline:
//! Skia multi-worker raw RGBA stream -> zero-decode inline 50-pt QA -> hardware H.264/AAC MP4.

use crate::qa50::{Qa50Accumulator, Qa50Telemetry, QaSamplePlan, ScoreDoc};
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Instant;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::process::Command;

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
                    "-b:v".into(), std::env::var("OPL_VT_HEVC_BITRATE").unwrap_or_else(|_| "1800k".into()),
                    "-maxrate".into(), "2400k".into(),
                    "-bufsize".into(), "4800k".into(),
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
                    "-color_range".into(), "tv".into(),
                    "-colorspace".into(), "bt709".into(),
                    "-color_primaries".into(), "bt709".into(),
                    "-color_trc".into(), "bt709".into(),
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
                    "-color_range".into(), "tv".into(),
                    "-colorspace".into(), "bt709".into(),
                    "-color_primaries".into(), "bt709".into(),
                    "-color_trc".into(), "bt709".into(),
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
                "-b:v".into(), std::env::var("OPL_VT_BITRATE").unwrap_or_else(|_| "2200k".into()),
                "-maxrate".into(), "3000k".into(),
                "-bufsize".into(), "6000k".into(),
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
                "-color_range".into(), "tv".into(),
                "-colorspace".into(), "bt709".into(),
                "-color_primaries".into(), "bt709".into(),
                "-color_trc".into(), "bt709".into(),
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
                "-color_range".into(), "tv".into(),
                "-colorspace".into(), "bt709".into(),
                "-color_primaries".into(), "bt709".into(),
                "-color_trc".into(), "bt709".into(),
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

pub async fn run_render_job(
    workbench_dir: &Path,
    node_bin: &str,
    encoder: &EncoderInfo,
    cfg: &RenderConfig,
) -> Result<RenderReceipt, String> {
    let t0 = Instant::now();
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

    let workers = cfg.skia_workers.unwrap_or_else(|| {
        std::env::var("OPL_SKIA_WORKERS")
            .ok()
            .and_then(|s| s.trim().parse::<usize>().ok())
            .filter(|&n| n >= 1)
            .map(|n| n.min(16))
            .unwrap_or_else(|| {
                std::thread::available_parallelism().map(|n| n.get().min(8)).unwrap_or(4)
            })
    });
    let stream_cfg = serde_json::json!({
        "project_root": cfg.project_root,
        "film_bundle": cfg.film_bundle.as_deref().unwrap_or("dist/film.js"),
        "width": width,
        "height": height,
        "fps": fps,
        "frames": frames,
        "clean": cfg.clean,
        "skia_workers": workers,
        "skia_gpu": cfg.skia_gpu,
    });
    std::fs::write(&cfg_tmp, serde_json::to_vec(&stream_cfg).unwrap())
        .map_err(|e| format!("写入 stream 配置失败: {e}"))?;

    let producer_script = workbench_dir.join("scripts/skia_raw_stream.mjs");
    let mut producer = Command::new(node_bin)
        .arg(&producer_script)
        .arg(&cfg_tmp)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .kill_on_drop(true)
        .spawn()
        .map_err(|e| format!("启动 Skia 帧流进程失败: {e}"))?;

    let mut prod_stdout = producer.stdout.take().ok_or("producer stdout missing")?;
    let mut prod_stderr = producer.stderr.take().ok_or("producer stderr missing")?;
    let prod_err_task = tokio::spawn(async move {
        let mut s = String::new();
        let _ = prod_stderr.read_to_string(&mut s).await;
        s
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
    ff_cmd.stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::piped()).kill_on_drop(true);

    let mut ffmpeg = ff_cmd.spawn().map_err(|e| format!("启动 FFmpeg 失败: {e}"))?;
    let mut ff_stdin = ffmpeg.stdin.take().ok_or("ffmpeg stdin missing")?;
    let mut ff_stderr = ffmpeg.stderr.take().ok_or("ffmpeg stderr missing")?;
    let ff_err_task = tokio::spawn(async move {
        let mut s = String::new();
        let _ = ff_stderr.read_to_string(&mut s).await;
        s
    });

    // Zero-decode inline loop: read [u32le frame_id][RGBA], run QA on sampled frames, write straight to FFmpeg.
    let mut hdr = [0u8; 4];
    let mut frame_buf = vec![0u8; frame_bytes];
    let mut frames_written: usize = 0;
    let mut qa_total_ms: f64 = 0.0;
    let loop_res: Result<(), String> = async {
        for _ in 0..frames {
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
            frames_written += 1;
        }
        Ok(())
    }
    .await;

    drop(ff_stdin);
    let _ = std::fs::remove_file(&cfg_tmp);

    let prod_status = producer.wait().await.map_err(|e| format!("等待 Skia 失败: {e}"))?;
    let ff_status = ffmpeg.wait().await.map_err(|e| format!("等待 FFmpeg 失败: {e}"))?;
    let prod_err = prod_err_task.await.unwrap_or_default();
    let ff_err = ff_err_task.await.unwrap_or_default();

    if let Err(e) = loop_res {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("{e} | skia_err={} | ff_err={}", prod_err.trim(), ff_err.trim()));
    }
    if !prod_status.success() {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("Skia 帧流异常退出 ({prod_status}): {}", prod_err.trim()));
    }
    if !ff_status.success() {
        let _ = std::fs::remove_file(&temp_mp4);
        return Err(format!("FFmpeg 异常退出 ({ff_status}): {}", ff_err.trim()));
    }

    let tq_fin = Instant::now();
    let qa_inline = qa_acc.finalize(cfg.qa_grid_out.as_deref(), qa_total_ms);
    let mut qa_final = qa_inline;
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
        render_engine: "rust-opl-renderd+skia".into(),
        video_encoder: encoder.name.clone(),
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
