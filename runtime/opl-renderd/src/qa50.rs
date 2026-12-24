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

    pub fn from_score_window(
        score: &ScoreDoc,
        fps: u32,
        total_frames: usize,
        time_offset_sec: f64,
        window_duration: f64,
    ) -> Self {
        if time_offset_sec.abs() <= 1e-9 {
            return Self::from_score(score, fps, total_frames);
        }
        let win_end = time_offset_sec + window_duration.max(0.05);
        let mut local_shots = Vec::new();
        for sh in &score.shots {
            if sh.end > time_offset_sec + 0.02 && sh.start < win_end - 0.02 {
                let ls = (sh.start - time_offset_sec).max(0.0);
                let le = (sh.end - time_offset_sec).min(window_duration);
                if le > ls + 0.02 {
                    local_shots.push(ScoreShot {
                        id: sh.id.clone(),
                        start: ls,
                        end: le,
                    });
                }
            }
        }
        if local_shots.is_empty() && window_duration > 0.0 {
            local_shots.push(ScoreShot {
                id: "slice_0".into(),
                start: 0.0,
                end: window_duration,
            });
        }
        let local_doc = ScoreDoc {
            duration: window_duration,
            _fps: Some(fps),
            shots: local_shots,
        };
        Self::from_score(&local_doc, fps, total_frames)
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ZoneDensity {
    pub left: f64,
    pub center: f64,
    pub right: f64,
}

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct BottomStripRule {
    pub strip_y0: usize,
    pub strip_y1: usize,
    pub ref_y0: usize,
    pub ref_y1: usize,
    #[serde(default = "default_strip_min_lum")]
    pub min_lum: f64,
    #[serde(default = "default_strip_min_delta")]
    pub min_delta: f64,
}

fn default_strip_min_lum() -> f64 { 165.0 }
fn default_strip_min_delta() -> f64 { 75.0 }
fn default_ref_width() -> usize { 1280 }
fn default_ref_height() -> usize { 720 }
fn default_motion_threshold() -> f64 { 2.2 }

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct QaProfile {
    #[serde(default)]
    pub profile_id: Option<String>,
    #[serde(default = "default_ref_width")]
    pub reference_width: usize,
    #[serde(default = "default_ref_height")]
    pub reference_height: usize,
    #[serde(default = "default_full_stage_crop")]
    pub stage_crop: [usize; 4],
    #[serde(default)]
    pub zone_bounds: Option<[[usize; 4]; 3]>,
    #[serde(default)]
    pub bottom_strip_check: Option<BottomStripRule>,
    #[serde(default = "default_motion_threshold")]
    pub active_motion_threshold: f64,
}

fn default_full_stage_crop() -> [usize; 4] { [40, 40, 1240, 680] }

impl QaProfile {
    pub fn papercut_default() -> Self {
        Self {
            profile_id: Some("papercut_theatre_v1".into()),
            reference_width: 1280,
            reference_height: 720,
            stage_crop: [STAGE_X0, STAGE_Y0, STAGE_X1, STAGE_Y1],
            zone_bounds: Some([
                [76, 116, 456, 516],
                [456, 116, 824, 516],
                [824, 116, 1204, 516],
            ]),
            bottom_strip_check: Some(BottomStripRule {
                strip_y0: 704,
                strip_y1: 720,
                ref_y0: 580,
                ref_y1: 645,
                min_lum: 165.0,
                min_delta: 75.0,
            }),
            active_motion_threshold: 2.2,
        }
    }

    pub fn full_frame_default(profile_id: &str) -> Self {
        Self {
            profile_id: Some(format!("{profile_id}_full_frame")),
            reference_width: 1280,
            reference_height: 720,
            stage_crop: [40, 40, 1240, 680],
            zone_bounds: Some([
                [40, 80, 440, 640],
                [440, 80, 840, 640],
                [840, 80, 1240, 640],
            ]),
            bottom_strip_check: None,
            active_motion_threshold: 1.5,
        }
    }

    pub fn transparent_overlay_default() -> Self {
        Self {
            profile_id: Some("transparent_overlay_v1".into()),
            reference_width: 1280,
            reference_height: 720,
            stage_crop: [40, 40, 1240, 680],
            zone_bounds: None,
            bottom_strip_check: None,
            active_motion_threshold: 0.2,
        }
    }

    pub fn scale_rect(&self, r: [usize; 4], width: usize, height: usize) -> (usize, usize, usize, usize) {
        let rw = self.reference_width.max(1) as f64;
        let rh = self.reference_height.max(1) as f64;
        let sx = width as f64 / rw;
        let sy = height as f64 / rh;
        let x0 = ((r[0] as f64 * sx).round() as usize).min(width);
        let y0 = ((r[1] as f64 * sy).round() as usize).min(height);
        let x1 = ((r[2] as f64 * sx).round() as usize).min(width).max(x0);
        let y1 = ((r[3] as f64 * sy).round() as usize).min(height).max(y0);
        (x0, y0, x1, y1)
    }

    pub fn scale_y_pair(&self, y0: usize, y1: usize, height: usize) -> (usize, usize) {
        let rh = self.reference_height.max(1) as f64;
        let sy = height as f64 / rh;
        let a = ((y0 as f64 * sy).round() as usize).min(height);
        let b = ((y1 as f64 * sy).round() as usize).min(height).max(a);
        (a, b)
    }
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
    #[serde(skip_serializing_if = "Option::is_none")]
    pub qa_profile_id: Option<String>,
}

pub struct Qa50Accumulator {
    plan: QaSamplePlan,
    profile: QaProfile,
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
    pub fn new(plan: QaSamplePlan, width: usize, height: usize, profile: QaProfile) -> Self {
        let n = plan.shot_ids.len();
        Self {
            plan,
            profile,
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
        let (sx0, sy0, sx1, sy1) = self.profile.scale_rect(self.profile.stage_crop, self.width, self.height);
        let stage_rgb = extract_rgb_crop(rgba, self.width, sx0, sy0, sx1, sy1);

        for (slot, is_late) in slots {
            if !is_late {
                if let Some(late) = &self.late_stage[slot] {
                    self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, late));
                }
                self.early_stage[slot] = Some(stage_rgb.clone());
            } else {
                // Optional bottom strip check (e.g., papercut walnut apron vs unexpected white leak).
                if let Some(ref strip) = self.profile.bottom_strip_check {
                    let (by0, by1) = self.profile.scale_y_pair(strip.strip_y0, strip.strip_y1, self.height);
                    let (ry0, ry1) = self.profile.scale_y_pair(strip.ref_y0, strip.ref_y1, self.height);
                    if by1 > by0 && ry1 > ry0 {
                        let bot_lum = mean_rgb_luma_rows(rgba, self.width, by0, by1);
                        let ref_lum = mean_rgb_luma_rows(rgba, self.width, ry0, ry1);
                        if bot_lum > strip.min_lum && (bot_lum - ref_lum) > strip.min_delta {
                            self.blank_strip_violations += 1;
                        }
                    }
                }
                if let Some(early) = &self.early_stage[slot] {
                    self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, early));
                }
                if let Some(ref zones) = self.profile.zone_bounds {
                    let (lx0, ly0, lx1, ly1) = self.profile.scale_rect(zones[0], self.width, self.height);
                    let (cx0, cy0, cx1, cy1) = self.profile.scale_rect(zones[1], self.width, self.height);
                    let (rx0, ry0, rx1, ry1) = self.profile.scale_rect(zones[2], self.width, self.height);
                    if lx1 > lx0 + 2 && ly1 > ly0 + 2 {
                        self.left_densities[slot] = Some(zone_edge_density(rgba, self.width, lx0, ly0, lx1, ly1));
                    }
                    if cx1 > cx0 + 2 && cy1 > cy0 + 2 {
                        self.center_densities[slot] = Some(zone_edge_density(rgba, self.width, cx0, cy0, cx1, cy1));
                    }
                    if rx1 > rx0 + 2 && ry1 > ry0 + 2 {
                        self.right_densities[slot] = Some(zone_edge_density(rgba, self.width, rx0, ry0, rx1, ry1));
                    }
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
        let threshold = self.profile.active_motion_threshold;
        let active_frac = if motion_vals.is_empty() {
            0.0
        } else {
            motion_vals.iter().filter(|&&d| d >= threshold).count() as f64 / motion_vals.len() as f64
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
            qa_profile_id: self.profile.profile_id.clone(),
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
