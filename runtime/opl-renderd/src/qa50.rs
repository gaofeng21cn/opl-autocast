//! Zero-decode inline 50-point visual & temporal motion QA engine.
//! Mirrors `anti_ppt_gate.evaluate_rendered_video_50pt` directly on in-memory raw RGBA frames.

use image::{ImageBuffer, Rgb, imageops::FilterType};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;
use std::path::Path;

#[derive(Debug, Clone, Deserialize)]
pub struct ScoreShot { pub id: String, pub start: f64, pub end: f64 }

#[derive(Debug, Clone, Deserialize)]
pub struct ScoreDoc {
    pub duration: f64,
    #[serde(default)] pub _fps: Option<u32>,
    #[serde(default)] pub shots: Vec<ScoreShot>,
}

#[derive(Debug, Clone)]
pub struct QaSamplePlan {
    pub frame_to_slots: BTreeMap<usize, Vec<(usize, bool)>>,
    pub shot_ids: Vec<String>,
}

impl QaSamplePlan {
    pub fn from_score(score: &ScoreDoc, fps: u32, total_frames: usize) -> Self {
        if score.shots.is_empty() || total_frames == 0 {
            return Self { frame_to_slots: BTreeMap::new(), shot_ids: Vec::new() };
        }
        let n_sample = score.shots.len().min(8);
        let denom = n_sample.saturating_sub(1).max(1) as f64;
        let mut indices = Vec::with_capacity(n_sample);
        for i in 0..n_sample {
            let idx = ((i as f64) * (score.shots.len().saturating_sub(1) as f64) / denom).round() as usize;
            if !indices.contains(&idx) { indices.push(idx); }
        }
        indices.sort_unstable();
        let mut frame_to_slots: BTreeMap<usize, Vec<(usize, bool)>> = BTreeMap::new();
        let mut shot_ids = Vec::with_capacity(indices.len());
        let max_f = total_frames.saturating_sub(1) as isize;
        for (slot, &s_idx) in indices.iter().enumerate() {
            let sh = &score.shots[s_idx];
            let (s0, s1) = (sh.start, (score.duration - 0.08).min(sh.end));
            let span = (s1 - s0).max(0.8);
            let f_e = (((s0 + span.min(0.55).min(span * 0.16)) * fps as f64).round() as isize).clamp(0, max_f) as usize;
            let f_l = (((s0 + (span - 0.25).min(span * 0.76).max(0.65)) * fps as f64).round() as isize).clamp(0, max_f) as usize;
            frame_to_slots.entry(f_e).or_default().push((slot, false));
            frame_to_slots.entry(f_l).or_default().push((slot, true));
            shot_ids.push(sh.id.clone());
        }
        Self { frame_to_slots, shot_ids }
    }

    pub fn needs_frame(&self, frame: usize) -> bool { self.frame_to_slots.contains_key(&frame) }

    pub fn from_score_window(score: &ScoreDoc, fps: u32, total_frames: usize, offset: f64, dur: f64) -> Self {
        if offset.abs() <= 1e-9 { return Self::from_score(score, fps, total_frames); }
        let win_end = offset + dur.max(0.05);
        let mut local: Vec<ScoreShot> = score.shots.iter()
            .filter(|s| s.end > offset + 0.02 && s.start < win_end - 0.02)
            .filter_map(|s| {
                let (ls, le) = ((s.start - offset).max(0.0), (s.end - offset).min(dur));
                (le > ls + 0.02).then(|| ScoreShot { id: s.id.clone(), start: ls, end: le })
            }).collect();
        if local.is_empty() && dur > 0.0 {
            local.push(ScoreShot { id: "slice_0".into(), start: 0.0, end: dur });
        }
        Self::from_score(&ScoreDoc { duration: dur, _fps: Some(fps), shots: local }, fps, total_frames)
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct ZoneDensity { pub left: f64, pub center: f64, pub right: f64 }

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct BottomStripRule {
    pub strip_y0: usize, pub strip_y1: usize, pub ref_y0: usize, pub ref_y1: usize,
    #[serde(default = "d_lum")] pub min_lum: f64,
    #[serde(default = "d_del")] pub min_delta: f64,
}
fn d_lum() -> f64 { 165.0 }
fn d_del() -> f64 { 75.0 }
fn d_rw() -> usize { 1280 }
fn d_rh() -> usize { 720 }
fn d_mt() -> f64 { 2.2 }
fn d_crop() -> [usize; 4] { [40, 40, 1240, 680] }

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct QaProfile {
    #[serde(default)] pub profile_id: Option<String>,
    #[serde(default = "d_rw")] pub reference_width: usize,
    #[serde(default = "d_rh")] pub reference_height: usize,
    #[serde(default = "d_crop")] pub stage_crop: [usize; 4],
    #[serde(default)] pub zone_bounds: Option<[[usize; 4]; 3]>,
    #[serde(default)] pub bottom_strip_check: Option<BottomStripRule>,
    #[serde(default = "d_mt")] pub active_motion_threshold: f64,
}

impl QaProfile {
    pub fn papercut_default() -> Self {
        Self {
            profile_id: Some("papercut_theatre_v1".into()), reference_width: 1280, reference_height: 720,
            stage_crop: [68, 96, 1212, 540],
            zone_bounds: Some([[76, 116, 456, 516], [456, 116, 824, 516], [824, 116, 1204, 516]]),
            bottom_strip_check: Some(BottomStripRule { strip_y0: 704, strip_y1: 720, ref_y0: 580, ref_y1: 645, min_lum: 165.0, min_delta: 75.0 }),
            active_motion_threshold: 2.2,
        }
    }
    pub fn full_frame_default(profile_id: &str) -> Self {
        Self {
            profile_id: Some(format!("{profile_id}_full_frame")), reference_width: 1280, reference_height: 720,
            stage_crop: [40, 40, 1240, 680],
            zone_bounds: Some([[40, 80, 440, 640], [440, 80, 840, 640], [840, 80, 1240, 640]]),
            bottom_strip_check: None, active_motion_threshold: 1.5,
        }
    }
    pub fn transparent_overlay_default() -> Self {
        Self { profile_id: Some("transparent_overlay_v1".into()), reference_width: 1280, reference_height: 720, stage_crop: [40, 40, 1240, 680], zone_bounds: None, bottom_strip_check: None, active_motion_threshold: 0.2 }
    }
    pub fn scale_rect(&self, r: [usize; 4], w: usize, h: usize) -> (usize, usize, usize, usize) {
        let (sx, sy) = (w as f64 / self.reference_width.max(1) as f64, h as f64 / self.reference_height.max(1) as f64);
        let x0 = ((r[0] as f64 * sx).round() as usize).min(w);
        let y0 = ((r[1] as f64 * sy).round() as usize).min(h);
        (x0, y0, ((r[2] as f64 * sx).round() as usize).min(w).max(x0), ((r[3] as f64 * sy).round() as usize).min(h).max(y0))
    }
    pub fn scale_y_pair(&self, y0: usize, y1: usize, h: usize) -> (usize, usize) {
        let sy = h as f64 / self.reference_height.max(1) as f64;
        let a = ((y0 as f64 * sy).round() as usize).min(h);
        (a, ((y1 as f64 * sy).round() as usize).min(h).max(a))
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
    #[serde(skip_serializing_if = "Option::is_none")] pub qa_profile_id: Option<String>,
}

pub struct Qa50Accumulator {
    plan: QaSamplePlan, profile: QaProfile, width: usize, height: usize,
    early_stage: Vec<Option<Vec<u8>>>, late_stage: Vec<Option<Vec<u8>>>,
    motion_deltas: Vec<Option<f64>>, zones: [Vec<Option<f64>>; 3],
    blank_strip_violations: usize, thumbs: Vec<Option<ImageBuffer<Rgb<u8>, Vec<u8>>>>,
}

impl Qa50Accumulator {
    pub fn new(plan: QaSamplePlan, width: usize, height: usize, profile: QaProfile) -> Self {
        let n = plan.shot_ids.len();
        Self { plan, profile, width, height, early_stage: vec![None; n], late_stage: vec![None; n], motion_deltas: vec![None; n], zones: [vec![None; n], vec![None; n], vec![None; n]], blank_strip_violations: 0, thumbs: vec![None; n] }
    }
    pub fn plan(&self) -> &QaSamplePlan { &self.plan }

    #[inline]
    pub fn ingest_rgba_frame(&mut self, frame: usize, rgba: &[u8], capture_grid: bool) {
        let Some(slots) = self.plan.frame_to_slots.get(&frame).cloned() else { return; };
        if rgba.len() < self.width * self.height * 4 { return; }
        let (sx0, sy0, sx1, sy1) = self.profile.scale_rect(self.profile.stage_crop, self.width, self.height);
        let stage_rgb = extract_rgb_crop(rgba, self.width, sx0, sy0, sx1, sy1);
        for (slot, is_late) in slots {
            if !is_late {
                if let Some(late) = &self.late_stage[slot] { self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, late)); }
                self.early_stage[slot] = Some(stage_rgb.clone());
                continue;
            }
            if let Some(ref strip) = self.profile.bottom_strip_check {
                let (by0, by1) = self.profile.scale_y_pair(strip.strip_y0, strip.strip_y1, self.height);
                let (ry0, ry1) = self.profile.scale_y_pair(strip.ref_y0, strip.ref_y1, self.height);
                if by1 > by0 && ry1 > ry0 {
                    let bot = mean_rgb_luma_rows(rgba, self.width, by0, by1);
                    if bot > strip.min_lum && (bot - mean_rgb_luma_rows(rgba, self.width, ry0, ry1)) > strip.min_delta {
                        self.blank_strip_violations += 1;
                    }
                }
            }
            if let Some(early) = &self.early_stage[slot] { self.motion_deltas[slot] = Some(mean_abs_diff(&stage_rgb, early)); }
            if let Some(ref zb) = self.profile.zone_bounds {
                for zi in 0..3 {
                    let (x0, y0, x1, y1) = self.profile.scale_rect(zb[zi], self.width, self.height);
                    if x1 > x0 + 2 && y1 > y0 + 2 { self.zones[zi][slot] = Some(zone_edge_density(rgba, self.width, x0, y0, x1, y1)); }
                }
            }
            if capture_grid { self.thumbs[slot] = Some(make_rgb_thumb(rgba, self.width, self.height, 640, 360)); }
            self.late_stage[slot] = Some(stage_rgb.clone());
        }
    }

    pub fn finalize(&self, out_grid_jpg: Option<&Path>, compute_ms: f64) -> Qa50Telemetry {
        let motion_vals: Vec<f64> = self.motion_deltas.iter().filter_map(|v| *v).collect();
        let active_frac = if motion_vals.is_empty() { 0.0 } else {
            motion_vals.iter().filter(|&&d| d >= self.profile.active_motion_threshold).count() as f64 / motion_vals.len() as f64
        };
        let mut inter_diffs = Vec::new();
        let mut prev_late: Option<&Vec<u8>> = None;
        for cur in self.late_stage.iter().flatten() {
            if let Some(prev) = prev_late { inter_diffs.push(mean_abs_diff(cur, prev)); }
            prev_late = Some(cur);
        }
        let zmean = |i: usize| -> f64 { let v: Vec<f64> = self.zones[i].iter().filter_map(|x| *x).collect(); round_n(mean_f64(&v), 10000.0) };
        if let Some(grid_path) = out_grid_jpg {
            let thumbs: Vec<_> = self.thumbs.iter().filter_map(|t| t.as_ref()).collect();
            if !thumbs.is_empty() {
                let mut canvas = ImageBuffer::from_pixel(1280, (360 * ((thumbs.len() + 1) / 2)) as u32, Rgb([20, 24, 30]));
                for (i, th) in thumbs.iter().enumerate() {
                    let (ox, oy) = (((i % 2) * 640) as u32, ((i / 2) * 360) as u32);
                    for (px, py, pixel) in th.enumerate_pixels() {
                        if ox + px < canvas.width() && oy + py < canvas.height() { canvas.put_pixel(ox + px, oy + py, *pixel); }
                    }
                }
                if let Some(parent) = grid_path.parent() { let _ = std::fs::create_dir_all(parent); }
                let _ = canvas.save_with_format(grid_path, image::ImageFormat::Jpeg);
            }
        }
        Qa50Telemetry {
            sampled_shots: self.plan.shot_ids.len(),
            mean_intra_shot_motion_l1: round_n(mean_f64(&motion_vals), 1000.0),
            active_motion_shot_fraction: round_n(active_frac, 1000.0),
            mean_inter_shot_diff_l1: round_n(if inter_diffs.is_empty() { 18.0 } else { mean_f64(&inter_diffs) }, 1000.0),
            zone_edge_density: ZoneDensity { left: zmean(0), center: zmean(1), right: zmean(2) },
            blank_strip_violations: self.blank_strip_violations,
            per_shot_motion_l1: motion_vals.into_iter().map(|v| round_n(v, 1000.0)).collect(),
            qa_compute_ms: round_n(compute_ms, 1000.0),
            qa_profile_id: self.profile.profile_id.clone(),
        }
    }
}

#[inline]
fn extract_rgb_crop(rgba: &[u8], width: usize, x0: usize, y0: usize, x1: usize, y1: usize) -> Vec<u8> {
    let mut out = Vec::with_capacity((x1 - x0) * (y1 - y0) * 3);
    for y in y0..y1 {
        let base = (y * width + x0) * 4;
        for x in 0..(x1 - x0) { let i = base + x * 4; out.extend_from_slice(&rgba[i..i + 3]); }
    }
    out
}

#[inline]
fn mean_abs_diff(a: &[u8], b: &[u8]) -> f64 {
    let len = a.len().min(b.len());
    if len == 0 { return 0.0; }
    (0..len).map(|i| a[i].abs_diff(b[i]) as u64).sum::<u64>() as f64 / len as f64
}

#[inline]
fn mean_rgb_luma_rows(rgba: &[u8], width: usize, y0: usize, y1: usize) -> f64 {
    let (mut sum, mut cnt) = (0u64, 0u64);
    for y in y0..y1 {
        let base = y * width * 4;
        for x in 0..width { let i = base + x * 4; sum += rgba[i] as u64 + rgba[i + 1] as u64 + rgba[i + 2] as u64; cnt += 3; }
    }
    if cnt == 0 { 0.0 } else { sum as f64 / cnt as f64 }
}

#[inline]
fn zone_edge_density(rgba: &[u8], width: usize, x0: usize, y0: usize, x1: usize, y1: usize) -> f64 {
    let (cw, ch) = (x1 - x0, y1 - y0);
    if cw < 2 || ch < 2 { return 0.0; }
    let mut gray = vec![0.0_f32; cw * ch];
    for y in 0..ch {
        let base = ((y0 + y) * width + x0) * 4;
        for x in 0..cw { let i = base + x * 4; gray[y * cw + x] = 0.299 * rgba[i] as f32 + 0.587 * rgba[i + 1] as f32 + 0.114 * rgba[i + 2] as f32; }
    }
    let mut edges = 0u64;
    for y in 0..(ch - 1) {
        let (r0, r1) = (y * cw, (y + 1) * cw);
        for x in 0..(cw - 1) {
            if (gray[r0 + x + 1] - gray[r0 + x]).abs() + (gray[r1 + x] - gray[r0 + x]).abs() > 14.0 { edges += 1; }
        }
    }
    edges as f64 / ((ch - 1) * (cw - 1)) as f64
}

fn make_rgb_thumb(rgba: &[u8], w: usize, h: usize, tw: u32, th: u32) -> ImageBuffer<Rgb<u8>, Vec<u8>> {
    let mut rgb = Vec::with_capacity(w * h * 3);
    for px in rgba.chunks_exact(4).take(w * h) { rgb.extend_from_slice(&px[..3]); }
    image::imageops::resize(&ImageBuffer::<Rgb<u8>, Vec<u8>>::from_raw(w as u32, h as u32, rgb).expect("thumb dims"), tw, th, FilterType::Triangle)
}

#[inline] fn mean_f64(vals: &[f64]) -> f64 { if vals.is_empty() { 0.0 } else { vals.iter().sum::<f64>() / vals.len() as f64 } }
#[inline] fn round_n(v: f64, scale: f64) -> f64 { (v * scale).round() / scale }
