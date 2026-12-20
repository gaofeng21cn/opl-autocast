//! Zero-decode inline 50-point visual & temporal motion QA engine.
//!
//! Computes exact mathematical parity with `anti_ppt_gate.evaluate_rendered_video_50pt`
//! directly on raw RGBA frames intercepted in memory before FFmpeg encoding, eliminating
//! the post-render FFmpeg re-decode and Python/OpenCV startup overhead.

use image::{ImageBuffer, Rgb, imageops::FilterType};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::Path;

#[derive(Debug, Clone, Deserialize)]
pub struct ScoreShot {
    pub id: String,
    pub start: f64,
    pub end: f64,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ScoreDoc {
    pub duration: f64,
    #[serde(default)]
    pub _fps: Option<u32>,
    #[serde(default)]
    pub shots: Vec<ScoreShot>,
}

#[derive(Debug, Clone)]
pub struct QaSamplePlan {
    pub frame_to_slots: BTreeMap<usize, Vec<(usize, bool)>>, // frame -> [(sample_idx, is_late)]
    pub shot_ids: Vec<String>,
}

impl QaSamplePlan {
    pub fn from_score(score: &ScoreDoc, fps: u32, total_frames: usize) -> Self {
        let shots = &score.shots;
        let dur = score.duration;
        if shots.is_empty() || total_frames == 0 {
            return Self {
                frame_to_slots: BTreeMap::new(),
                shot_ids: Vec::new(),
            };
        }

        let n_sample = shots.len().min(8);
        let mut sample_indices = Vec::with_capacity(n_sample);
        for i in 0..n_sample {
            let denom = (n_sample.saturating_sub(1)).max(1) as f64;
            let idx = ((i as f64) * ((shots.len().saturating_sub(1)) as f64) / denom).round() as usize;
            if !sample_indices.contains(&idx) {
                sample_indices.push(idx);
            }
        }
        sample_indices.sort_unstable();

        let mut frame_to_slots: BTreeMap<usize, Vec<(usize, bool)>> = BTreeMap::new();
        let mut shot_ids = Vec::with_capacity(sample_indices.len());
        let max_frame = total_frames.saturating_sub(1);

        for (slot_idx, &s_idx) in sample_indices.iter().enumerate() {
            let sh = &shots[s_idx];
            let s0 = sh.start;
            let s1 = (dur - 0.08).min(sh.end);
            let span = (s1 - s0).max(0.8);
            let t_early = s0 + span.min(0.55).min(span * 0.16);
            let t_late = s0 + (span - 0.25).min(span * 0.76).max(0.65);

            let f_early = ((t_early * fps as f64).round() as isize).clamp(0, max_frame as isize) as usize;
            let f_late = ((t_late * fps as f64).round() as isize).clamp(0, max_frame as isize) as usize;
            frame_to_slots.entry(f_early).or_default().push((slot_idx, false));
            frame_to_slots.entry(f_late).or_default().push((slot_idx, true));
            shot_ids.push(sh.id.clone());
        }

        Self {
            frame_to_slots,
            shot_ids,
        }
    }

    pub fn needs_frame(&self, frame: usize) -> bool {
        self.frame_to_slots.contains_key(&frame)
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ZoneDensity {
    pub left: f64,
    pub center: f64,
    pub right: f64,
}

#[derive(Debug, Clone, Serialize)]
pub struct Qa50Telemetry {
    pub sampled_shots: usize,
    pub mean_intra_shot_motion_l1: f64,
    pub active_motion_shot_fraction: f64,
    pub mean_inter_shot_diff_l1: f64,
    pub zone_edge_density: ZoneDensity,
    pub blank_strip_violations: usize,
    pub per_shot_motion_l1: Vec<f64>,
    pub qa_compute_ms: f64,
}

pub struct Qa50Accumulator {
    plan: QaSamplePlan,
    width: usize,
    height: usize,
    // Store only down-cropped RGB bytes for stage/apron analysis to keep RAM bounded (SE-R5).
    early_stage: Vec<Option<Vec<u8>>>,
    late_stage: Vec<Option<Vec<u8>>>,
    motion_deltas: Vec<Option<f64>>,
    left_densities: Vec<Option<f64>>,
    center_densities: Vec<Option<f64>>,
    right_densities: Vec<Option<f64>>,
    blank_strip_violations: usize,
    thumbs: Vec<Option<ImageBuffer<Rgb<u8>, Vec<u8>>>>,
}

const STAGE_X0: usize = 68;
const STAGE_X1: usize = 1212;
const STAGE_Y0: usize = 96;
const STAGE_Y1: usize = 540;

impl Qa50Accumulator {
    pub fn new(plan: QaSamplePlan, width: usize, height: usize) -> Self {
        let n = plan.shot_ids.len();
        Self {
            plan,
            width,
            height,
            early_stage: vec![None; n],
            late_stage: vec![None; n],
            motion_deltas: vec![None; n],
            left_densities: vec![None; n],
            center_densities: vec![None; n],
            right_densities: vec![None; n],
            blank_strip_violations: 0,
            thumbs: vec![None; n],
        }
    }

    pub fn plan(&self) -> &QaSamplePlan {
        &self.plan
    }

    #[inline]
    pub fn ingest_rgba_frame(&mut self, frame: usize, rgba: &[u8], capture_grid: bool) {
        let Some(slots) = self.plan.frame_to_slots.get(&frame).cloned() else {
            return;
        };
        if rgba.len() < self.width * self.height * 4 {
            return;
        }
        let sx0 = STAGE_X0.min(self.width);
        let sx1 = STAGE_X1.min(self.width);
        let sy0 = STAGE_Y0.min(self.height);
        let sy1 = STAGE_Y1.min(self.height);

        let stage_rgb = extract_rgb_crop(rgba, self.width, sx0, sy0, sx1, sy1);

        for (slot, is_late) in slots {
            if !is_late {
                if let Some(late) = &self.late_stage[slot] {
                    self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, late));
                }
                self.early_stage[slot] = Some(stage_rgb.clone());
            } else {
                // Bottom walnut apron check (y=704..720 vs y=580..645)
                if self.height >= 720 {
                    let bot_lum = mean_rgb_luma_rows(rgba, self.width, 704, 720);
                    let apron_lum = mean_rgb_luma_rows(rgba, self.width, 580, 645);
                    if bot_lum > 165.0 && (bot_lum - apron_lum) > 75.0 {
                        self.blank_strip_violations += 1;
                    }
                }
                if let Some(early) = &self.early_stage[slot] {
                    self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, early));
                }
                // Zone edge densities matching anti_ppt_gate (y=116..516, x=76..456 / 456..824 / 824..1204)
                if self.width >= 1204 && self.height >= 516 {
                    self.left_densities[slot] = Some(zone_edge_density(rgba, self.width, 76, 116, 456, 516));
                    self.center_densities[slot] = Some(zone_edge_density(rgba, self.width, 456, 116, 824, 516));
                    self.right_densities[slot] = Some(zone_edge_density(rgba, self.width, 824, 116, 1204, 516));
                }
                if capture_grid {
                    self.thumbs[slot] = Some(make_rgb_thumb(rgba, self.width, self.height, 640, 360));
                }
                self.late_stage[slot] = Some(stage_rgb.clone());
            }
        }
    }

    pub fn finalize(&self, out_grid_jpg: Option<&Path>, compute_ms: f64) -> Qa50Telemetry {
        let motion_vals: Vec<f64> = self.motion_deltas.iter().filter_map(|v| *v).collect();
        let mean_motion = mean_f64(&motion_vals);
        let active_frac = if motion_vals.is_empty() {
            0.0
        } else {
            motion_vals.iter().filter(|&&d| d >= 2.2).count() as f64 / motion_vals.len() as f64
        };

        let mut inter_diffs = Vec::new();
        let mut prev_late: Option<&Vec<u8>> = None;
        for maybe_late in &self.late_stage {
            if let Some(cur) = maybe_late {
                if let Some(prev) = prev_late {
                    inter_diffs.push(mean_abs_diff(cur, prev));
                }
                prev_late = Some(cur);
            }
        }
        let mean_inter = if inter_diffs.is_empty() { 18.0 } else { mean_f64(&inter_diffs) };

        let left_vals: Vec<f64> = self.left_densities.iter().filter_map(|v| *v).collect();
        let center_vals: Vec<f64> = self.center_densities.iter().filter_map(|v| *v).collect();
        let right_vals: Vec<f64> = self.right_densities.iter().filter_map(|v| *v).collect();

        if let Some(grid_path) = out_grid_jpg {
            let active_thumbs: Vec<&ImageBuffer<Rgb<u8>, Vec<u8>>> =
                self.thumbs.iter().filter_map(|t| t.as_ref()).collect();
            if !active_thumbs.is_empty() {
                let rows = (active_thumbs.len() + 1) / 2;
                let mut canvas = ImageBuffer::from_pixel(1280, (360 * rows) as u32, Rgb([20, 24, 30]));
                for (i, th) in active_thumbs.iter().enumerate() {
                    let ox = ((i % 2) * 640) as u32;
                    let oy = ((i / 2) * 360) as u32;
                    for (px, py, pixel) in th.enumerate_pixels() {
                        if ox + px < canvas.width() && oy + py < canvas.height() {
                            canvas.put_pixel(ox + px, oy + py, *pixel);
                        }
                    }
                }
                if let Some(parent) = grid_path.parent() {
                    let _ = std::fs::create_dir_all(parent);
                }
                let _ = canvas.save_with_format(grid_path, image::ImageFormat::Jpeg);
            }
        }

        Qa50Telemetry {
            sampled_shots: self.plan.shot_ids.len(),
            mean_intra_shot_motion_l1: round3(mean_motion),
            active_motion_shot_fraction: round3(active_frac),
            mean_inter_shot_diff_l1: round3(mean_inter),
            zone_edge_density: ZoneDensity {
                left: round4(mean_f64(&left_vals)),
                center: round4(mean_f64(&center_vals)),
                right: round4(mean_f64(&right_vals)),
            },
            blank_strip_violations: self.blank_strip_violations,
            per_shot_motion_l1: motion_vals.into_iter().map(round3).collect(),
            qa_compute_ms: round3(compute_ms),
        }
    }
}

#[inline]
fn extract_rgb_crop(rgba: &[u8], width: usize, x0: usize, y0: usize, x1: usize, y1: usize) -> Vec<u8> {
    let cw = x1 - x0;
    let ch = y1 - y0;
    let mut out = Vec::with_capacity(cw * ch * 3);
    for y in y0..y1 {
        let row_start = (y * width + x0) * 4;
        for x in 0..cw {
            let i = row_start + x * 4;
            out.push(rgba[i]);
            out.push(rgba[i + 1]);
            out.push(rgba[i + 2]);
        }
    }
    out
}

#[inline]
fn mean_abs_diff(a: &[u8], b: &[u8]) -> f64 {
    let len = a.len().min(b.len());
    if len == 0 {
        return 0.0;
    }
    let mut acc: u64 = 0;
    for i in 0..len {
        acc += a[i].abs_diff(b[i]) as u64;
    }
    acc as f64 / len as f64
}

#[inline]
fn mean_rgb_luma_rows(rgba: &[u8], width: usize, y0: usize, y1: usize) -> f64 {
    let mut sum: u64 = 0;
    let mut cnt: u64 = 0;
    for y in y0..y1 {
        let row_start = y * width * 4;
        for x in 0..width {
            let i = row_start + x * 4;
            sum += rgba[i] as u64 + rgba[i + 1] as u64 + rgba[i + 2] as u64;
            cnt += 3;
        }
    }
    if cnt == 0 { 0.0 } else { sum as f64 / cnt as f64 }
}

#[inline]
fn zone_edge_density(rgba: &[u8], width: usize, x0: usize, y0: usize, x1: usize, y1: usize) -> f64 {
    let cw = x1 - x0;
    let ch = y1 - y0;
    if cw < 2 || ch < 2 {
        return 0.0;
    }
    let mut gray = vec![0.0_f32; cw * ch];
    for y in 0..ch {
        let row_start = ((y0 + y) * width + x0) * 4;
        for x in 0..cw {
            let i = row_start + x * 4;
            gray[y * cw + x] = 0.299 * rgba[i] as f32 + 0.587 * rgba[i + 1] as f32 + 0.114 * rgba[i + 2] as f32;
        }
    }
    let mut edges: u64 = 0;
    let total = ((ch - 1) * (cw - 1)) as f64;
    for y in 0..(ch - 1) {
        let r0 = y * cw;
        let r1 = (y + 1) * cw;
        for x in 0..(cw - 1) {
            let gx = (gray[r0 + x + 1] - gray[r0 + x]).abs();
            let gy = (gray[r1 + x] - gray[r0 + x]).abs();
            if gx + gy > 14.0 {
                edges += 1;
            }
        }
    }
    edges as f64 / total
}

fn make_rgb_thumb(rgba: &[u8], width: usize, height: usize, tw: u32, th: u32) -> ImageBuffer<Rgb<u8>, Vec<u8>> {
    let mut rgb = Vec::with_capacity(width * height * 3);
    for px in rgba.chunks_exact(4).take(width * height) {
        rgb.push(px[0]);
        rgb.push(px[1]);
        rgb.push(px[2]);
    }
    let src = ImageBuffer::<Rgb<u8>, Vec<u8>>::from_raw(width as u32, height as u32, rgb)
        .expect("thumb dimensions match buffer");
    image::imageops::resize(&src, tw, th, FilterType::Triangle)
}

#[inline]
fn mean_f64(vals: &[f64]) -> f64 {
    if vals.is_empty() { 0.0 } else { vals.iter().sum::<f64>() / vals.len() as f64 }
}

#[inline]
fn round3(v: f64) -> f64 { (v * 1000.0).round() / 1000.0 }

#[inline]
fn round4(v: f64) -> f64 { (v * 10000.0).round() / 10000.0 }
