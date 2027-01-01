//! Parallel episode one-take voice continuity & shared-stage acoustics DSP kernel.
//!
//! Replaces per-island `ffmpeg -af atempo` subprocess storms and multi-pass temp WAV I/O
//! with GIL-free Rayon processing:
//! - Pass 0: pause noise-floor gate + optional STFT denoise + optional vocative gap coalescing
//!   + speech/pause island segmentation.
//! - Pass 1: context-padded in-memory WSOLA (24 ms Hann, 12 ms hop, +/-10 ms search) strictly
//!   on voiced speech islands (`>= 80 ms`) with 12 ms cosine crossfades.
//! - Pass 2: zero-phase 80 Hz HPF + intensity-normalized LTAS + 257-tap damped linear-phase
//!   FIR matching (intra-speaker and optional dual-speaker shared-room harmonization) +
//!   EBU R128 loudness leveling (`measure_lufs_and_level_inner`).
//! - Shared-stage acoustics: deterministic SplitMix64/Box-Muller 8-tap wooden-stage IR +
//!   continuous pink-brown room-tone bed + `-1.05 dBFS` peak ceiling.

use super::*;
use std::collections::HashMap;
use std::sync::Arc;

#[derive(Clone, Copy)]
struct SplitMix64 {
    state: u64,
}

impl SplitMix64 {
    fn new(seed: u64) -> Self {
        Self {
            state: seed.wrapping_add(0x9E37_79B9_7F4A_7C15),
        }
    }

    #[inline]
    fn next_u64(&mut self) -> u64 {
        self.state = self.state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }

    #[inline]
    fn next_uniform_open01(&mut self) -> f64 {
        // Strictly in (0, 1) for safe Box-Muller log()
        let v = (self.next_u64() >> 11) as f64 / ((1u64 << 53) as f64);
        v.clamp(1e-12, 1.0 - 1e-12)
    }

    #[inline]
    fn next_normal(&mut self) -> f64 {
        let u1 = self.next_uniform_open01();
        let u2 = self.next_uniform_open01();
        (-2.0 * u1.ln()).sqrt() * (2.0 * PI * u2).cos()
    }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum IslandKind {
    Speech,
    Pause,
}

#[derive(Clone, Copy, Debug)]
struct Island {
    kind: IslandKind,
    start: usize,
    end: usize,
}

fn snap_to_zero_crossing(audio: &[f32], idx: usize, radius: usize) -> usize {
    let n = audio.len();
    if n < 3 {
        return idx.min(n);
    }
    let lo = idx.saturating_sub(radius).max(1);
    let hi = (idx + radius).min(n - 1);
    if hi <= lo {
        return idx.min(n);
    }
    let mut best_zc: Option<usize> = None;
    let mut best_dist = usize::MAX;
    for pos in lo..hi {
        let a = audio[pos - 1];
        let b = audio[pos];
        if a.is_sign_negative() != b.is_sign_negative() {
            let d = pos.abs_diff(idx);
            if d < best_dist {
                best_dist = d;
                best_zc = Some(pos);
            }
        }
    }
    if let Some(pos) = best_zc {
        return pos;
    }
    let mut min_pos = lo;
    let mut min_abs = audio[lo].abs();
    for (offset, &v) in audio[lo..hi].iter().enumerate() {
        let av = v.abs();
        if av < min_abs {
            min_abs = av;
            min_pos = lo + offset;
        }
    }
    min_pos
}

fn segment_islands(
    audio: &[f32],
    sr: u32,
    min_pause_ms: f64,
    rel_db_below_speech: f64,
) -> Vec<Island> {
    let n = audio.len();
    if n == 0 || sr == 0 {
        return Vec::new();
    }
    let win = 64usize.max((0.020 * sr as f64).round() as usize);
    let hop = 32usize.max((0.010 * sr as f64).round() as usize);
    if n < win * 3 {
        return vec![Island {
            kind: IslandKind::Speech,
            start: 0,
            end: n,
        }];
    }
    let n_frames = (n - win) / hop + 1;
    let inv_win = 1.0 / (win as f64);
    let mut rms = Vec::with_capacity(n_frames);
    for f in 0..n_frames {
        let seg = &audio[f * hop..f * hop + win];
        let sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        rms.push((sq * inv_win).sqrt());
    }
    if rms.len() >= 3 {
        let mut med3 = vec![0.0_f64; rms.len()];
        med3[0] = 0.5 * (rms[0] + rms[1]);
        med3[rms.len() - 1] = 0.5 * (rms[rms.len() - 2] + rms[rms.len() - 1]);
        for i in 1..(rms.len() - 1) {
            let mut tri = [rms[i - 1], rms[i], rms[i + 1]];
            tri.sort_by(|a, b| a.total_cmp(b));
            med3[i] = tri[1];
        }
        rms = med3;
    }
    let p85 = percentile_f64(&rms, 85.0);
    if p85 <= 1e-5 {
        return vec![Island {
            kind: IslandKind::Speech,
            start: 0,
            end: n,
        }];
    }
    let abs_floor = 10_f64.powf(-44.0 / 20.0);
    let rel_floor = p85 * 10_f64.powf(-rel_db_below_speech.abs() / 20.0);
    let thr = abs_floor.max(rel_floor);

    let mut is_speech: Vec<bool> = rms.iter().map(|&r| r >= thr).collect();
    let min_pause_frames = 2usize.max(((min_pause_ms / 1000.0) / (hop as f64 / sr as f64)).round() as usize);

    // Fill short silence gaps (< min_pause_ms) inside speech.
    let mut i = 0usize;
    while i < is_speech.len() {
        if !is_speech[i] {
            let mut j = i + 1;
            while j < is_speech.len() && !is_speech[j] {
                j += 1;
            }
            if i > 0 && j < is_speech.len() && (j - i) < min_pause_frames {
                for flag in &mut is_speech[i..j] {
                    *flag = true;
                }
            }
            i = j;
        } else {
            i += 1;
        }
    }
    // Suppress isolated 1-frame blips inside deep silence.
    if is_speech.len() >= 3 {
        for k in 1..(is_speech.len() - 1) {
            if is_speech[k] && !is_speech[k - 1] && !is_speech[k + 1] {
                is_speech[k] = false;
            }
        }
    }

    let snap_r = 8usize.max((0.010 * sr as f64).round() as usize);
    let min_island_len = (0.025 * sr as f64) as usize;
    let mut islands = Vec::new();
    let mut cur_kind = if is_speech[0] {
        IslandKind::Speech
    } else {
        IslandKind::Pause
    };
    let mut cur_start = 0usize;
    for (f_idx, &sp) in is_speech.iter().enumerate().skip(1) {
        let nxt_kind = if sp {
            IslandKind::Speech
        } else {
            IslandKind::Pause
        };
        if nxt_kind != cur_kind {
            let raw_boundary = (f_idx * hop + win / 2).min(n);
            let snapped = snap_to_zero_crossing(audio, raw_boundary, snap_r);
            if snapped > cur_start + min_island_len {
                islands.push(Island {
                    kind: cur_kind,
                    start: cur_start,
                    end: snapped,
                });
                cur_start = snapped;
                cur_kind = nxt_kind;
            }
        }
    }
    if cur_start < n {
        islands.push(Island {
            kind: cur_kind,
            start: cur_start,
            end: n,
        });
    }
    if islands.is_empty() {
        islands.push(Island {
            kind: IslandKind::Speech,
            start: 0,
            end: n,
        });
    }
    islands
}

#[derive(Clone, Debug)]
struct ArticulationMetrics {
    spoken_units: f64,
    total_duration_s: f64,
    voiced_duration_s: f64,
    pause_duration_s: f64,
    total_cps: f64,
    voiced_cps: f64,
    speech_island_count: usize,
}

fn measure_articulation(audio: &[f32], sr: u32, units: f64) -> ArticulationMetrics {
    let sr_f = (sr.max(1)) as f64;
    let total_s = audio.len() as f64 / sr_f;
    let islands = segment_islands(audio, sr, 120.0, 22.0);
    let mut speech_samples = 0usize;
    let mut speech_cnt = 0usize;
    for isl in &islands {
        if isl.kind == IslandKind::Speech {
            speech_samples += isl.end.saturating_sub(isl.start);
            speech_cnt += 1;
        }
    }
    let voiced_s = (speech_samples as f64 / sr_f).max(0.08);
    let pause_s = (total_s - voiced_s).max(0.0);
    let safe_units = units.max(1.0);
    ArticulationMetrics {
        spoken_units: round_n(safe_units, 2),
        total_duration_s: round_n(total_s, 3),
        voiced_duration_s: round_n(voiced_s, 3),
        pause_duration_s: round_n(pause_s, 3),
        total_cps: round_n(safe_units / total_s.max(0.08), 3),
        voiced_cps: round_n(safe_units / voiced_s, 3),
        speech_island_count: speech_cnt,
    }
}

fn crossfade_concat(chunks: &[&[f32]], xfade_samples: usize) -> Vec<f32> {
    if chunks.is_empty() {
        return Vec::new();
    }
    let total_cap: usize = chunks.iter().map(|c| c.len()).sum();
    let mut out = Vec::with_capacity(total_cap);
    out.extend_from_slice(chunks[0]);
    for &nxt in &chunks[1..] {
        if nxt.is_empty() {
            continue;
        }
        if out.is_empty() {
            out.extend_from_slice(nxt);
            continue;
        }
        let xf = xfade_samples.min(out.len() / 3).min(nxt.len() / 3);
        if xf <= 2 {
            out.extend_from_slice(nxt);
        } else {
            let out_tail_start = out.len() - xf;
            let denom = (xf - 1).max(1) as f64;
            for k in 0..xf {
                let phase = PI * (k as f64) / denom;
                let w_out = 0.5 * (1.0 + phase.cos());
                let w_in = 0.5 * (1.0 - phase.cos());
                out[out_tail_start + k] = (out[out_tail_start + k] as f64 * w_out + nxt[k] as f64 * w_in) as f32;
            }
            out.extend_from_slice(&nxt[xf..]);
        }
    }
    out
}

fn coalesce_vocative_pause(
    audio: &[f32],
    sr: u32,
    rel_lo: f64,
    rel_hi: f64,
    dur_a_hi: f64,
    prefix_cjk: usize,
    max_allowed_gap_ms: f64,
    target_gap_ms: f64,
) -> (Vec<f32>, Option<(f64, f64, f64)>) {
    if sr == 0 || audio.len() < (0.45 * sr as f64) as usize {
        return (audio.to_vec(), None);
    }
    let extra_s = if prefix_cjk > 1 {
        ((prefix_cjk - 1) as f64) * 0.22
    } else {
        0.0
    };
    let extra_pad = if prefix_cjk >= 2 { 0.20 } else { 0.0 };
    let scan_end = audio.len().min(((1.38 + extra_s + extra_pad) * sr as f64).round() as usize);
    let islands = segment_islands(&audio[..scan_end], sr, 26.0, 21.0);
    let speech_idxs: Vec<usize> = islands
        .iter()
        .enumerate()
        .filter_map(|(i, isl)| if isl.kind == IslandKind::Speech { Some(i) } else { None })
        .collect();
    if speech_idxs.len() < 2 {
        return (audio.to_vec(), None);
    }
    let sr_f = sr as f64;
    let onset_sample = islands[speech_idxs[0]].start;
    for pair in speech_idxs.windows(2) {
        let idx_a = pair[0];
        let idx_b = pair[1];
        if idx_b != idx_a + 2 || islands[idx_a + 1].kind != IslandKind::Pause {
            continue;
        }
        let a = islands[idx_a];
        let p = islands[idx_a + 1];
        let b = islands[idx_b];
        let rel_gap_start_s = (p.start as f64 - onset_sample as f64) / sr_f;
        let dur_a_s = (a.end - a.start) as f64 / sr_f;
        let dur_b_s = (b.end - b.start) as f64 / sr_f;
        let gap_ms = ((p.end - p.start) as f64 / sr_f) * 1000.0;
        if rel_lo <= rel_gap_start_s
            && rel_gap_start_s <= rel_hi
            && 0.16 <= dur_a_s
            && dur_a_s <= dur_a_hi
            && dur_b_s >= 0.10
            && max_allowed_gap_ms < gap_ms
            && gap_ms <= 250.0
        {
            let keep_samples = 4usize.max(((target_gap_ms / 1000.0) * sr_f).round() as usize);
            let half_keep = keep_samples / 2;
            let left_end = (p.start + half_keep).min(audio.len());
            let right_start = p.end.saturating_sub(keep_samples - half_keep).min(audio.len());
            let xfade = 8usize.max((0.008 * sr_f).round() as usize);
            let merged = crossfade_concat(&[&audio[..left_end], &audio[right_start..]], xfade);
            return (
                merged,
                Some((
                    round_n(gap_ms, 1),
                    round_n(target_gap_ms, 1),
                    round_n(rel_gap_start_s, 3),
                )),
            );
        }
    }
    (audio.to_vec(), None)
}

/// In-memory WSOLA (24 ms Hann window, 12 ms hop = 50% COLA overlap, +/-10 ms search).
/// `tempo_ratio > 1.0` speeds up audio (shorter duration, higher CPS).
fn stretch_island_wsola_f32(input: &[f32], sr: u32, tempo_ratio: f64) -> Vec<f32> {
    if (tempo_ratio - 1.0).abs() < 1e-4 || input.len() < 256usize.max((0.06 * sr as f64) as usize) {
        return input.to_vec();
    }
    let sr_f = sr as f64;
    let mut win = 128usize.max((0.024 * sr_f).round() as usize);
    if win % 2 != 0 {
        win += 1;
    }
    if input.len() <= win + 16 {
        return input.to_vec();
    }
    let hop_s = (win / 2).max(32);
    let hop_a = (hop_s as f64) * tempo_ratio;
    let search_r = ((0.010 * sr_f).round() as isize).max(16);

    let target_len = ((input.len() as f64) / tempo_ratio).round().max(win as f64) as usize;
    let n_out_frames = target_len.saturating_sub(win) / hop_s + 2;
    let alloc_len = (n_out_frames.saturating_sub(1) * hop_s + win).max(target_len);

    // Periodic-symmetric Hann window
    let hann: Vec<f64> = (0..win)
        .map(|i| 0.5 * (1.0 - (2.0 * PI * (i as f64) / (win as f64)).cos()))
        .collect();

    let mut out = vec![0.0_f64; alloc_len];
    let mut wsum = vec![0.0_f64; alloc_len];

    let max_start = input.len().saturating_sub(win);
    let mut prev_best: usize = 0;

    let corr_len = hop_s; // Overlap region equals 12 ms natural continuation
    let xcorr_score = |nat: usize, cand: usize| -> f64 {
        let mut num = 0.0_f64;
        let mut e_nat = 0.0_f64;
        let mut e_cand = 0.0_f64;
        let mut j = 0usize;
        while j < corr_len {
            let a = input[nat + j] as f64;
            let b = input[cand + j] as f64;
            num += a * b;
            e_nat += a * a;
            e_cand += b * b;
            j += 2;
        }
        let denom = (e_nat * e_cand).sqrt();
        if denom > 1e-12 {
            num / denom
        } else {
            0.0
        }
    };

    for k in 0..n_out_frames {
        let out_pos = k * hop_s;
        if out_pos + win > alloc_len {
            break;
        }
        let nom_pos = ((k as f64) * hop_a).round() as isize;
        let best_pos = if k == 0 {
            0usize
        } else {
            let nat_pos = (prev_best + hop_s).min(max_start);
            let lo = (nom_pos - search_r).max(0) as usize;
            let hi = ((nom_pos + search_r).max(0) as usize).min(max_start);
            if hi <= lo {
                lo.min(max_start)
            } else {
                // Coarse-to-fine search keeps exact alignment peak while cutting inner flops 4x.
                let mut best_c = nat_pos.clamp(lo, hi);
                let mut best_s = xcorr_score(nat_pos, best_c);
                let mut c = lo;
                while c <= hi {
                    let s = xcorr_score(nat_pos, c);
                    if s > best_s {
                        best_s = s;
                        best_c = c;
                    }
                    c += 4;
                }
                let r_lo = best_c.saturating_sub(4).max(lo);
                let r_hi = (best_c + 4).min(hi);
                for c in r_lo..=r_hi {
                    let s = xcorr_score(nat_pos, c);
                    if s > best_s {
                        best_s = s;
                        best_c = c;
                    }
                }
                best_c
            }
        };

        for j in 0..win {
            let w = hann[j];
            out[out_pos + j] += w * (input[best_pos + j] as f64);
            wsum[out_pos + j] += w;
        }
        prev_best = best_pos;
    }

    let final_len = target_len.min(alloc_len);
    let mut res = Vec::with_capacity(final_len);
    for i in 0..final_len {
        let ws = wsum[i];
        let v = if ws > 1e-4 { out[i] / ws } else { out[i] };
        res.push(v as f32);
    }
    res
}

fn equalize_beat_pace_in_memory(audio: &[f32], sr: u32, tempo_ratio: f64) -> Vec<f32> {
    let islands = segment_islands(audio, sr, 120.0, 22.0);
    let sr_f = sr as f64;
    let pad_samples = (0.025 * sr_f).round() as usize;
    let xfade_samples = (0.012 * sr_f).round() as usize;
    let min_speech_samples = (0.080 * sr_f) as usize;

    let mut owned_parts: Vec<Vec<f32>> = Vec::with_capacity(islands.len());
    for isl in &islands {
        let seg = &audio[isl.start..isl.end];
        if isl.kind != IslandKind::Speech || seg.len() < min_speech_samples {
            owned_parts.push(seg.to_vec());
            continue;
        }
        let left_pad_start = isl.start.saturating_sub(pad_samples);
        let right_pad_end = (isl.end + pad_samples).min(audio.len());
        let mut actual_left_pad = isl.start - left_pad_start;
        let mut actual_right_pad = right_pad_end - isl.end;

        let need_l = pad_samples.saturating_sub(actual_left_pad);
        let need_r = pad_samples.saturating_sub(actual_right_pad);
        let mut padded = Vec::with_capacity(need_l + (right_pad_end - left_pad_start) + need_r);
        if need_l > 0 {
            padded.resize(need_l, 0.0);
            actual_left_pad = pad_samples;
        }
        padded.extend_from_slice(&audio[left_pad_start..right_pad_end]);
        if need_r > 0 {
            padded.resize(padded.len() + need_r, 0.0);
            actual_right_pad = pad_samples;
        }

        let stretched = stretch_island_wsola_f32(&padded, sr, tempo_ratio);
        let trim_l = (actual_left_pad as f64 / tempo_ratio).round() as usize;
        let trim_r = (actual_right_pad as f64 / tempo_ratio).round() as usize;
        let core_end = stretched.len().saturating_sub(trim_r).max((trim_l + 16).min(stretched.len()));
        let core_start = trim_l.min(core_end);
        owned_parts.push(stretched[core_start..core_end].to_vec());
    }

    let refs: Vec<&[f32]> = owned_parts.iter().map(|v| v.as_slice()).collect();
    let mut assembled = crossfade_concat(&refs, xfade_samples);
    for v in &mut assembled {
        *v = v.clamp(-0.995, 0.995);
    }
    assembled
}

fn normalize_active_rms_f64(audio: &[f32], sr: u32, target_dbfs: f64) -> Vec<f64> {
    let win = 64usize.max((0.020 * sr as f64).round() as usize);
    let hop = 32usize.max((0.010 * sr as f64).round() as usize);
    if audio.len() < win * 2 {
        return audio.iter().map(|&v| v as f64).collect();
    }
    let nf = (audio.len() - win) / hop + 1;
    let inv_win = 1.0 / (win as f64);
    let mut rms = Vec::with_capacity(nf);
    for f in 0..nf {
        let seg = &audio[f * hop..f * hop + win];
        let sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        rms.push((sq * inv_win).sqrt());
    }
    let p85 = percentile_f64(&rms, 85.0);
    if p85 <= 1e-6 {
        return audio.iter().map(|&v| v as f64).collect();
    }
    let thr = 1e-4_f64.max(p85 * 0.22);
    let mut sum = 0.0_f64;
    let mut cnt = 0usize;
    for r in rms {
        if r >= thr {
            sum += r;
            cnt += 1;
        }
    }
    if cnt == 0 {
        return audio.iter().map(|&v| v as f64).collect();
    }
    let cur_rms = (sum / (cnt as f64)).max(1e-6);
    let gain = 10_f64.powf(target_dbfs / 20.0) / cur_rms;
    audio.iter().map(|&v| (v as f64) * gain).collect()
}

fn compute_voiced_ltas_db(audio: &[f32], sr: u32, n_fft: usize) -> (Vec<f64>, Vec<f64>) {
    let mut normed = normalize_active_rms_f64(audio, sr, -20.0);
    if normed.len() < n_fft {
        normed.resize(n_fft, 0.0);
    }
    let hop = n_fft / 2;
    let nf = ((normed.len() - n_fft) / hop + 1).max(1);
    let mut frame_rms = Vec::with_capacity(nf);
    for f in 0..nf {
        let seg = &normed[f * hop..f * hop + n_fft];
        let sq: f64 = seg.iter().map(|&v| v * v).sum();
        frame_rms.push((sq / (n_fft as f64)).sqrt());
    }
    let p85 = percentile_f64(&frame_rms, 85.0);
    let thr = 1e-4_f64.max(p85 * 0.24);
    let mut voiced_idxs: Vec<usize> = frame_rms
        .iter()
        .enumerate()
        .filter_map(|(i, &r)| if r >= thr { Some(i) } else { None })
        .collect();
    if voiced_idxs.len() < 2 {
        voiced_idxs = (0..nf).collect();
    }

    let hann: Vec<f64> = (0..n_fft)
        .map(|i| 0.5 * (1.0 - (2.0 * PI * (i as f64) / ((n_fft - 1).max(1) as f64)).cos()))
        .collect();
    let mut planner = FftPlanner::<f64>::new();
    let fft = planner.plan_fft_forward(n_fft);
    let n_bins = n_fft / 2 + 1;
    let mut psd = vec![0.0_f64; n_bins];
    let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];

    for &f in &voiced_idxs {
        let seg = &normed[f * hop..f * hop + n_fft];
        for i in 0..n_fft {
            buf[i] = Complex::new(seg[i] * hann[i], 0.0);
        }
        fft.process(&mut buf);
        for b in 0..n_bins {
            psd[b] += buf[b].norm_sqr();
        }
    }
    let inv_cnt = 1.0 / (voiced_idxs.len().max(1) as f64);
    let freqs: Vec<f64> = (0..n_bins)
        .map(|b| (b as f64) * (sr as f64) / (n_fft as f64))
        .collect();
    let ltas_db: Vec<f64> = psd
        .into_iter()
        .map(|p| 10.0 * (p * inv_cnt).max(1e-12).log10())
        .collect();
    (freqs, ltas_db)
}

fn fractional_octave_smooth_db(freqs: &[f64], spec_db: &[f64], octave_fraction: f64) -> Vec<f64> {
    let mut out = spec_db.to_vec();
    let half_bw = 2_f64.powf(0.5 * octave_fraction.max(0.08));
    for (i, &f) in freqs.iter().enumerate() {
        if f <= 20.0 {
            continue;
        }
        let f_lo = f / half_bw;
        let f_hi = f * half_bw;
        let i0 = freqs.partition_point(|&x| x < f_lo);
        let i1 = freqs.partition_point(|&x| x <= f_hi);
        if i1 > i0 {
            let sum: f64 = spec_db[i0..i1].iter().sum();
            out[i] = sum / ((i1 - i0) as f64);
        }
    }
    out
}

fn design_damped_ltas_fir(
    freqs: &[f64],
    source_ltas_db: &[f64],
    target_ltas_db: &[f64],
    sr: u32,
    strength: f64,
    max_gain_db: f64,
    protect_formant_core: bool,
    mut numtaps: usize,
) -> Vec<f64> {
    if numtaps % 2 == 0 {
        numtaps += 1;
    }
    let nyq = 0.5 * (sr as f64);
    let max_g = max_gain_db.abs();
    let mut clamped = vec![0.0_f64; freqs.len()];
    for (i, &f) in freqs.iter().enumerate() {
        let mask = if f < 85.0 {
            0.0
        } else if f < 165.0 {
            (f - 85.0) / 80.0
        } else if protect_formant_core && (320.0..=1900.0).contains(&f) {
            0.36
        } else if f > (9600.0_f64).min(nyq * 0.88) {
            let hi_start = (9600.0_f64).min(nyq * 0.88);
            let hi_end = (11500.0_f64).min(nyq * 0.98);
            (1.0 - (f - hi_start) / (hi_end - hi_start).max(100.0)).max(0.0)
        } else {
            1.0
        };
        let raw_delta = (target_ltas_db[i] - source_ltas_db[i]) * strength;
        clamped[i] = (raw_delta * mask).clamp(-max_g, max_g);
    }
    let mut smoothed = fractional_octave_smooth_db(freqs, &clamped, 0.35);
    if !smoothed.is_empty() {
        smoothed[0] = 0.0;
        let last = smoothed.len() - 1;
        smoothed[last] = 0.0;
    }
    let n_fft = (freqs.len() - 1) * 2;
    let mut spec = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
    for (i, &db) in smoothed.iter().enumerate() {
        let g = 10_f64.powf(db / 20.0);
        spec[i] = Complex::new(g, 0.0);
        if i > 0 && i < n_fft / 2 {
            spec[n_fft - i] = Complex::new(g, 0.0);
        }
    }
    let mut planner = FftPlanner::<f64>::new();
    let ifft = planner.plan_fft_inverse(n_fft);
    ifft.process(&mut spec);
    let inv_n = 1.0 / (n_fft as f64);

    let half = numtaps / 2;
    let mut fir = vec![0.0_f64; numtaps];
    for i in 0..half {
        fir[i] = spec[n_fft - half + i].re * inv_n;
    }
    for i in 0..=half {
        fir[half + i] = spec[i].re * inv_n;
    }
    let denom = (numtaps - 1).max(1) as f64;
    for (i, tap) in fir.iter_mut().enumerate() {
        let w = 0.5 * (1.0 - (2.0 * PI * (i as f64) / denom).cos());
        *tap *= w;
    }
    fir
}

fn fft_convolve_full_f64(a: &[f64], b: &[f64]) -> Vec<f64> {
    if a.is_empty() || b.is_empty() {
        return Vec::new();
    }
    let full_len = a.len() + b.len() - 1;
    // Block overlap-add for long waveforms avoids giant 2^23 complex FFT allocations (e.g. 90s @ 48 kHz).
    let block_size = 65536usize;
    if a.len() <= block_size {
        let n_fft = full_len.next_power_of_two();
        let mut planner = FftPlanner::<f64>::new();
        let fwd = planner.plan_fft_forward(n_fft);
        let inv = planner.plan_fft_inverse(n_fft);
        let mut fa = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
        let mut fb = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
        for (i, &v) in a.iter().enumerate() {
            fa[i].re = v;
        }
        for (i, &v) in b.iter().enumerate() {
            fb[i].re = v;
        }
        fwd.process(&mut fa);
        fwd.process(&mut fb);
        for i in 0..n_fft {
            fa[i] *= fb[i];
        }
        inv.process(&mut fa);
        let scale = 1.0 / (n_fft as f64);
        return fa.into_iter().take(full_len).map(|c| c.re * scale).collect();
    }

    let n_fft = (block_size + b.len() - 1).next_power_of_two();
    let mut planner = FftPlanner::<f64>::new();
    let fwd = planner.plan_fft_forward(n_fft);
    let inv = planner.plan_fft_inverse(n_fft);
    let mut fb = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
    for (i, &v) in b.iter().enumerate() {
        fb[i].re = v;
    }
    fwd.process(&mut fb);

    let scale = 1.0 / (n_fft as f64);
    let mut out = vec![0.0_f64; full_len];
    let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
    let mut start = 0usize;
    while start < a.len() {
        let end = (start + block_size).min(a.len());
        buf.fill(Complex::new(0.0_f64, 0.0_f64));
        for (i, &v) in a[start..end].iter().enumerate() {
            buf[i].re = v;
        }
        fwd.process(&mut buf);
        for i in 0..n_fft {
            buf[i] *= fb[i];
        }
        inv.process(&mut buf);
        let valid = (end - start) + b.len() - 1;
        for i in 0..valid {
            out[start + i] += buf[i].re * scale;
        }
        start = end;
    }
    out
}

fn fft_convolve_same_f32(audio: &[f32], fir: &[f64]) -> Vec<f32> {
    if audio.is_empty() || fir.is_empty() {
        return audio.to_vec();
    }
    let a: Vec<f64> = audio.iter().map(|&v| v as f64).collect();
    let full = fft_convolve_full_f64(&a, fir);
    let offset = (fir.len() - 1) / 2;
    full[offset..(offset + audio.len())].iter().map(|&v| v as f32).collect()
}

fn spectral_centroid_hz(audio: &[f32], sr: u32) -> f64 {
    if audio.is_empty() || sr == 0 {
        return 0.0;
    }
    let n_fft = audio.len().next_power_of_two().max(256);
    let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
    for (i, &v) in audio.iter().enumerate() {
        buf[i].re = v as f64;
    }
    let mut planner = FftPlanner::<f64>::new();
    let fft = planner.plan_fft_forward(n_fft);
    fft.process(&mut buf);
    let n_bins = n_fft / 2 + 1;
    let bin_hz = (sr as f64) / (n_fft as f64);
    let mut num = 0.0_f64;
    let mut den = 0.0_f64;
    for (b, c) in buf.iter().take(n_bins).enumerate() {
        let mag = c.norm();
        num += (b as f64) * bin_hz * mag;
        den += mag;
    }
    round_n(num / den.max(1e-9), 1)
}

fn zero_phase_biquad_lpf_f64(x: &[f64], sr: u32, cutoff_hz: f64) -> Vec<f64> {
    if cutoff_hz <= 0.0 || sr == 0 || cutoff_hz >= 0.49 * (sr as f64) || x.len() < 32 {
        return x.to_vec();
    }
    let k = (PI * cutoff_hz / (sr as f64)).tan();
    let norm = 1.0 / (1.0 + SQRT_2 * k + k * k);
    let b0 = k * k * norm;
    let b1 = 2.0 * b0;
    let b2 = b0;
    let a1 = 2.0 * (k * k - 1.0) * norm;
    let a2 = (1.0 - SQRT_2 * k + k * k) * norm;

    let mut y = vec![0.0_f64; x.len()];
    let (mut z1, mut z2) = (0.0_f64, 0.0_f64);
    for (i, &xv) in x.iter().enumerate() {
        let out = b0 * xv + z1;
        z1 = b1 * xv - a1 * out + z2;
        z2 = b2 * xv - a2 * out;
        y[i] = out;
    }
    z1 = 0.0;
    z2 = 0.0;
    for i in (0..y.len()).rev() {
        let xv = y[i];
        let out = b0 * xv + z1;
        z1 = b1 * xv - a1 * out + z2;
        z2 = b2 * xv - a2 * out;
        y[i] = out;
    }
    y
}

fn zero_phase_biquad_hpf_f64(x: &[f64], sr: u32, cutoff_hz: f64) -> Vec<f64> {
    if cutoff_hz <= 5.0 || sr == 0 || x.len() < 32 {
        return x.to_vec();
    }
    let k = (PI * cutoff_hz / (sr as f64)).tan();
    let norm = 1.0 / (1.0 + SQRT_2 * k + k * k);
    let b0 = norm;
    let b1 = -2.0 * norm;
    let b2 = norm;
    let a1 = 2.0 * (k * k - 1.0) * norm;
    let a2 = (1.0 - SQRT_2 * k + k * k) * norm;

    let mut y = vec![0.0_f64; x.len()];
    let (mut z1, mut z2) = (0.0_f64, 0.0_f64);
    for (i, &xv) in x.iter().enumerate() {
        let out = b0 * xv + z1;
        z1 = b1 * xv - a1 * out + z2;
        z2 = b2 * xv - a2 * out;
        y[i] = out;
    }
    z1 = 0.0;
    z2 = 0.0;
    for i in (0..y.len()).rev() {
        let xv = y[i];
        let out = b0 * xv + z1;
        z1 = b1 * xv - a1 * out + z2;
        z2 = b2 * xv - a2 * out;
        y[i] = out;
    }
    y
}

fn build_wooden_stage_ir_f64(sr: u32, rt60: f64, seed: u64) -> Vec<f64> {
    let mut rng = SplitMix64::new(seed);
    let length = 64usize.max((sr as f64 * rt60 * 1.30).round() as usize);
    let mut ir = vec![0.0_f64; length];

    let taps_ms = [8.3, 11.7, 14.9, 18.2, 21.8, 25.4, 29.1, 33.6];
    let amps = [0.85, -0.72, 0.64, -0.58, 0.48, -0.40, 0.34, -0.28];
    for (&t_ms, &amp) in taps_ms.iter().zip(amps.iter()) {
        let idx = (t_ms * 1e-3 * sr as f64).round() as usize;
        if idx < length {
            ir[idx] += amp;
        }
    }
    let tail_start = (length - 1).min((0.021 * sr as f64).round() as usize);
    if length > tail_start + 4 {
        let decay_denom = rt60.max(0.08);
        for (k, slot) in ir[tail_start..].iter_mut().enumerate() {
            let t = (k as f64) / (sr as f64);
            let decay = (-6.907755 * t / decay_denom).exp();
            *slot += rng.next_normal() * decay * 0.13;
        }
    }
    if length > 64 {
        let hi_cut = (5500.0_f64).min(0.45 * sr as f64);
        ir = zero_phase_biquad_hpf_f64(&ir, sr, 200.0);
        ir = zero_phase_biquad_lpf_f64(&ir, sr, hi_cut);
    }
    let norm = ir.iter().map(|&v| v * v).sum::<f64>().sqrt();
    if norm > 1e-12 {
        for v in &mut ir {
            *v /= norm;
        }
    }
    ir
}

fn generate_pink_brown_room_tone_f64(
    n_samples: usize,
    sr: u32,
    alpha: f64,
    target_dbfs: f64,
    seed: u64,
) -> Vec<f64> {
    if n_samples == 0 || sr == 0 {
        return Vec::new();
    }
    // Synthesize a seamless circularly-periodic pink-brown tile (~5.46s @ 48 kHz) via FFT,
    // avoiding huge 2^23 FFTs on full-length episodes while preserving exact 1/f^alpha spectrum.
    let tile_len = n_samples.min(262144usize);
    let mut rng = SplitMix64::new(seed);
    let n_fft = tile_len.next_power_of_two();
    let mut spec = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
    for slot in spec.iter_mut().take(n_fft) {
        slot.re = rng.next_normal();
    }
    let mut planner = FftPlanner::<f64>::new();
    let fwd = planner.plan_fft_forward(n_fft);
    let inv = planner.plan_fft_inverse(n_fft);
    fwd.process(&mut spec);

    let bin_hz = (sr as f64) / (n_fft as f64);
    spec[0] = Complex::new(0.0, 0.0);
    let half = n_fft / 2;
    for k in 1..=half {
        let freq = (k as f64) * bin_hz;
        let sc = 1.0 / freq.powf(alpha);
        spec[k] *= sc;
        if k < half {
            spec[n_fft - k] *= sc;
        }
    }
    inv.process(&mut spec);
    let inv_n = 1.0 / (n_fft as f64);
    let mut tile: Vec<f64> = spec.into_iter().map(|c| c.re * inv_n).collect();
    if tile.len() > 128 {
        let hi_cut = (7600.0_f64).min(0.45 * sr as f64);
        tile = zero_phase_biquad_hpf_f64(&tile, sr, 55.0);
        tile = zero_phase_biquad_lpf_f64(&tile, sr, hi_cut);
    }
    let rms = (tile.iter().map(|&v| v * v).sum::<f64>() / (tile.len() as f64)).sqrt() + 1e-12;
    let target_rms = 10_f64.powf(target_dbfs / 20.0);
    let gain = target_rms / rms;
    for v in &mut tile {
        *v *= gain;
    }
    if n_samples <= tile.len() {
        tile.truncate(n_samples);
        return tile;
    }
    let mut bed = Vec::with_capacity(n_samples);
    let xfade = 2048usize.min(tile.len() / 8);
    let body_len = tile.len() - xfade;
    let mut pos = 0usize;
    while bed.len() < n_samples {
        let need = n_samples - bed.len();
        if pos == 0 {
            let take = need.min(tile.len());
            bed.extend_from_slice(&tile[..take]);
            pos = take;
        } else {
            let xf = xfade.min(bed.len()).min(tile.len());
            let tail_start = bed.len() - xf;
            let denom = (xf - 1).max(1) as f64;
            for k in 0..xf {
                let p = PI * (k as f64) / denom;
                let w_out = 0.5 * (1.0 + p.cos());
                let w_in = 0.5 * (1.0 - p.cos());
                bed[tail_start + k] = bed[tail_start + k] * w_out + tile[k] * w_in;
            }
            let rem_take = (n_samples - bed.len()).min(body_len);
            bed.extend_from_slice(&tile[xf..xf + rem_take]);
            pos += rem_take;
        }
    }
    bed
}

fn articulation_to_pydict<'py>(py: Python<'py>, m: &ArticulationMetrics) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("spoken_units", m.spoken_units)?;
    d.set_item("total_duration_s", m.total_duration_s)?;
    d.set_item("voiced_duration_s", m.voiced_duration_s)?;
    d.set_item("pause_duration_s", m.pause_duration_s)?;
    d.set_item("total_cps", m.total_cps)?;
    d.set_item("voiced_cps", m.voiced_cps)?;
    d.set_item("speech_island_count", m.speech_island_count)?;
    Ok(d)
}

#[derive(Clone)]
struct BeatInput {
    id: String,
    speaker: String,
    pcm: Vec<f32>,
    sr: u32,
    units: f64,
    skip_pace: bool,
    vocative: Option<(f64, f64, f64, usize)>,
}

struct Pass0Out {
    wav: Vec<f32>,
    metrics: ArticulationMetrics,
    voc_meta: Option<(f64, f64, f64)>,
    was_denoised: bool,
}

struct Pass1Out {
    wav: Vec<f32>,
    stretched: bool,
    tempo_ratio: f64,
    after: ArticulationMetrics,
}

struct Pass2aOut {
    hpf_wav: Vec<f32>,
    freqs: Vec<f64>,
    ltas_db: Vec<f64>,
}

struct Pass2bOut {
    final_wav: Vec<f32>,
    final_cps: Option<f64>,
    centroid_hz: f64,
}

/// Parallel episode one-take continuity processor (Pass 0 -> Pass 1 WSOLA -> Pass 2 LTAS FIR + EBU R128).
#[pyfunction]
#[pyo3(signature = (
    beat_pcms,
    sample_rates,
    beat_ids,
    speakers,
    spoken_units,
    skip_pace_flags,
    vocative_specs,
    target_cps_overrides,
    dual_speaker_harmonize=false,
    pace_min_ratio=0.89,
    pace_max_ratio=1.11,
    deadband=0.035,
    target_lufs=-16.0
))]
#[allow(clippy::too_many_arguments)]
pub(crate) fn equalize_episode_takes_rs<'py>(
    py: Python<'py>,
    beat_pcms: &Bound<'py, PyAny>,
    sample_rates: Vec<u32>,
    beat_ids: Vec<String>,
    speakers: Vec<String>,
    spoken_units: Vec<f64>,
    skip_pace_flags: Vec<bool>,
    vocative_specs: Vec<Option<(f64, f64, f64, usize)>>,
    target_cps_overrides: HashMap<String, f64>,
    dual_speaker_harmonize: bool,
    pace_min_ratio: f64,
    pace_max_ratio: f64,
    deadband: f64,
    target_lufs: f64,
) -> PyResult<(Bound<'py, PyList>, Bound<'py, PyDict>)> {
    let mut pcms: Vec<Vec<f32>> = Vec::new();
    for item in beat_pcms.try_iter()? {
        let obj = item?;
        let arr: PyReadonlyArray1<'py, f32> = obj.extract()?;
        pcms.push(as_slice_or_vec(&arr)?.into_owned());
    }
    let n_beats = pcms.len();
    if sample_rates.len() != n_beats
        || beat_ids.len() != n_beats
        || speakers.len() != n_beats
        || spoken_units.len() != n_beats
        || skip_pace_flags.len() != n_beats
        || vocative_specs.len() != n_beats
    {
        return Err(pyo3::exceptions::PyValueError::new_err(
            "equalize_episode_takes_rs input lists must have equal length",
        ));
    }

    let inputs: Vec<BeatInput> = (0..n_beats)
        .map(|i| BeatInput {
            id: beat_ids[i].clone(),
            speaker: speakers[i].clone(),
            pcm: std::mem::take(&mut pcms[i]),
            sr: sample_rates[i],
            units: spoken_units[i],
            skip_pace: skip_pace_flags[i],
            vocative: vocative_specs[i],
        })
        .collect();

    let (final_outs, pass0_outs, pass1_outs, resolved_targets, denoised_count) = py.allow_threads(|| {
        // Pass 0: parallel denoise + vocative coalescing + island articulation
        let p0: Vec<Pass0Out> = inputs
            .par_iter()
            .map(|inp| {
                let noise = measure_pause_noise_floor_inner(&inp.pcm, inp.sr);
                let (mut wav, was_denoised) = if noise.is_noisy_take {
                    (denoise_voice_mono_inner(&inp.pcm, inp.sr, -26.0, 1.60, 52.0), true)
                } else {
                    (inp.pcm.clone(), false)
                };
                let voc_meta = if let Some((rel_lo, rel_hi, dur_a_hi, prefix_cjk)) = inp.vocative {
                    let (w2, vm) = coalesce_vocative_pause(
                        &wav,
                        inp.sr,
                        rel_lo,
                        rel_hi,
                        dur_a_hi,
                        prefix_cjk,
                        26.0,
                        12.0,
                    );
                    wav = w2;
                    vm
                } else {
                    None
                };
                if was_denoised || voc_meta.is_some() {
                    for v in &mut wav {
                        *v = v.clamp(-0.995, 0.995);
                    }
                }
                let metrics = measure_articulation(&wav, inp.sr, inp.units);
                Pass0Out {
                    wav,
                    metrics,
                    voc_meta,
                    was_denoised,
                }
            })
            .collect();

        let denoised_count = p0.iter().filter(|r| r.was_denoised).count();

        let mut cps_by_spk: HashMap<String, Vec<f64>> = HashMap::new();
        for (inp, r0) in inputs.iter().zip(p0.iter()) {
            if !inp.skip_pace {
                cps_by_spk
                    .entry(inp.speaker.clone())
                    .or_default()
                    .push(r0.metrics.voiced_cps);
            }
        }
        let spk_medians: HashMap<String, f64> = cps_by_spk
            .iter()
            .filter_map(|(spk, vals)| {
                if vals.is_empty() {
                    None
                } else {
                    Some((spk.clone(), median_f64(vals)))
                }
            })
            .collect();

        let mut resolved_targets: HashMap<String, f64> = HashMap::new();
        if dual_speaker_harmonize && spk_medians.len() >= 2 {
            let shared: f64 =
                spk_medians.values().sum::<f64>() / (spk_medians.len() as f64);
            for (spk, &med) in &spk_medians {
                resolved_targets.insert(spk.clone(), round_n(0.22 * med + 0.78 * shared, 3));
            }
        } else {
            for (spk, &med) in &spk_medians {
                resolved_targets.insert(spk.clone(), round_n(med, 3));
            }
        }
        for (spk, &ov) in &target_cps_overrides {
            if ov > 0.0 {
                resolved_targets.insert(spk.clone(), ov);
            }
        }

        // Pass 1: parallel in-memory pause-preserving WSOLA
        let p1: Vec<Pass1Out> = inputs
            .par_iter()
            .zip(p0.par_iter())
            .map(|(inp, r0)| {
                if inp.skip_pace {
                    return Pass1Out {
                        wav: r0.wav.clone(),
                        stretched: false,
                        tempo_ratio: 1.0,
                        after: r0.metrics.clone(),
                    };
                }
                let Some(&target_cps) = resolved_targets.get(&inp.speaker) else {
                    return Pass1Out {
                        wav: r0.wav.clone(),
                        stretched: false,
                        tempo_ratio: 1.0,
                        after: r0.metrics.clone(),
                    };
                };
                let raw_cps = r0.metrics.voiced_cps;
                if target_cps <= 0.1 || raw_cps <= 0.1 {
                    return Pass1Out {
                        wav: r0.wav.clone(),
                        stretched: false,
                        tempo_ratio: 1.0,
                        after: r0.metrics.clone(),
                    };
                }
                let tempo_ratio = (target_cps / raw_cps).clamp(pace_min_ratio, pace_max_ratio);
                if (tempo_ratio - 1.0).abs() < deadband {
                    return Pass1Out {
                        wav: r0.wav.clone(),
                        stretched: false,
                        tempo_ratio: 1.0,
                        after: r0.metrics.clone(),
                    };
                }
                let wav = equalize_beat_pace_in_memory(&r0.wav, inp.sr, tempo_ratio);
                let after = measure_articulation(&wav, inp.sr, inp.units);
                Pass1Out {
                    wav,
                    stretched: true,
                    tempo_ratio: round_n(tempo_ratio, 4),
                    after,
                }
            })
            .collect();

        // Pass 2a: parallel zero-phase 80 Hz HPF + LTAS extraction
        let p2a: Vec<Pass2aOut> = inputs
            .par_iter()
            .zip(p1.par_iter())
            .map(|(inp, r1)| {
                let hpf_wav = if r1.wav.len() > 256 {
                    zero_phase_biquad_hpf_f32(&r1.wav, inp.sr, 80.0)
                } else {
                    r1.wav.clone()
                };
                let (freqs, ltas_db) = compute_voiced_ltas_db(&hpf_wav, inp.sr, 2048);
                Pass2aOut {
                    hpf_wav,
                    freqs,
                    ltas_db,
                }
            })
            .collect();

        let mut spk_ltas_rows: HashMap<String, Vec<&[f64]>> = HashMap::new();
        for (inp, r2a) in inputs.iter().zip(p2a.iter()) {
            spk_ltas_rows
                .entry(inp.speaker.clone())
                .or_default()
                .push(&r2a.ltas_db);
        }
        let n_bins = p2a.first().map_or(0, |r| r.ltas_db.len());
        let mut spk_med_ltas: HashMap<String, Vec<f64>> = HashMap::new();
        for (spk, rows) in &spk_ltas_rows {
            if rows.is_empty() {
                continue;
            }
            let mut med = Vec::with_capacity(n_bins);
            let mut col = Vec::with_capacity(rows.len());
            for b in 0..n_bins {
                col.clear();
                for row in rows {
                    col.push(row[b]);
                }
                med.push(median_f64(&col));
            }
            spk_med_ltas.insert(spk.clone(), med);
        }

        let shared_room_ltas_1oct: Option<Arc<Vec<f64>>> =
            if dual_speaker_harmonize && spk_med_ltas.len() >= 2 && !p2a.is_empty() {
                let freqs_ref = &p2a[0].freqs;
                let smoothed_spks: Vec<Vec<f64>> = spk_med_ltas
                    .values()
                    .map(|m| fractional_octave_smooth_db(freqs_ref, m, 1.0))
                    .collect();
                let mut mean_vec = vec![0.0_f64; freqs_ref.len()];
                for row in &smoothed_spks {
                    for (b, &v) in row.iter().enumerate() {
                        mean_vec[b] += v;
                    }
                }
                let inv_s = 1.0 / (smoothed_spks.len() as f64);
                for v in &mut mean_vec {
                    *v *= inv_s;
                }
                Some(Arc::new(mean_vec))
            } else {
                None
            };

        let spk_med_ref = &spk_med_ltas;
        let room_ref = shared_room_ltas_1oct.as_deref();

        // Pass 2b: parallel damped linear-phase FIR EQ + EBU R128 leveling + final stats
        let p2b: Vec<Pass2bOut> = inputs
            .par_iter()
            .zip(p2a.par_iter())
            .map(|(inp, r2a)| {
                let med_slice = spk_med_ref
                    .get(&inp.speaker)
                    .map(|v| v.as_slice())
                    .unwrap_or(&r2a.ltas_db);
                let src_half = fractional_octave_smooth_db(&r2a.freqs, &r2a.ltas_db, 0.5);
                let dst_half = fractional_octave_smooth_db(&r2a.freqs, med_slice, 0.5);
                let fir_intra = design_damped_ltas_fir(
                    &r2a.freqs, &src_half, &dst_half, inp.sr, 0.65, 2.6, false, 257,
                );
                let mut w_eq = fft_convolve_same_f32(&r2a.hpf_wav, &fir_intra);
                if let Some(shared_room) = room_ref {
                    let spk_1oct = fractional_octave_smooth_db(&r2a.freqs, med_slice, 1.0);
                    let fir_room = design_damped_ltas_fir(
                        &r2a.freqs,
                        &spk_1oct,
                        shared_room,
                        inp.sr,
                        0.54,
                        3.6,
                        true,
                        257,
                    );
                    w_eq = fft_convolve_same_f32(&w_eq, &fir_room);
                }
                for v in &mut w_eq {
                    *v = v.clamp(-0.99, 0.99);
                }
                let lv = measure_lufs_and_level_inner(
                    &w_eq,
                    inp.sr,
                    target_lufs,
                    -19.5,
                    6.0,
                    -1.2,
                    0.35,
                    true,
                );
                let final_wav = if lv.leveled {
                    lv.pcm_out.unwrap_or(w_eq)
                } else {
                    w_eq
                };
                let final_cps = if inp.skip_pace {
                    None
                } else {
                    Some(measure_articulation(&final_wav, inp.sr, inp.units).voiced_cps)
                };
                let centroid_hz = spectral_centroid_hz(&final_wav, inp.sr);
                Pass2bOut {
                    final_wav,
                    final_cps,
                    centroid_hz,
                }
            })
            .collect();

        (p2b, p0, p1, resolved_targets, denoised_count)
    });

    let mut before_cps_by_spk: HashMap<String, Vec<f64>> = HashMap::new();
    let mut after_cps_by_spk: HashMap<String, Vec<f64>> = HashMap::new();
    let mut after_cent_by_spk: HashMap<String, Vec<f64>> = HashMap::new();

    let wav_list = PyList::empty(py);
    let beats_list = PyList::empty(py);

    for (i, inp) in inputs.iter().enumerate() {
        let r0 = &pass0_outs[i];
        let r1 = &pass1_outs[i];
        let r2 = &final_outs[i];
        wav_list.append(PyArray1::from_vec(py, r2.final_wav.clone()))?;

        if !inp.skip_pace {
            before_cps_by_spk
                .entry(inp.speaker.clone())
                .or_default()
                .push(r0.metrics.voiced_cps);
        }
        if let Some(c) = r2.final_cps {
            after_cps_by_spk.entry(inp.speaker.clone()).or_default().push(c);
        }
        after_cent_by_spk
            .entry(inp.speaker.clone())
            .or_default()
            .push(r2.centroid_hz);

        let rec = PyDict::new(py);
        rec.set_item("id", &inp.id)?;
        rec.set_item("speaker", &inp.speaker)?;
        rec.set_item("stretched", r1.stretched)?;
        rec.set_item("tempo_ratio", r1.tempo_ratio)?;
        rec.set_item("before", articulation_to_pydict(py, &r0.metrics)?)?;
        rec.set_item("after", articulation_to_pydict(py, &r1.after)?)?;
        if let Some((b_ms, a_ms, rel_s)) = r0.voc_meta {
            let vm = PyDict::new(py);
            vm.set_item("coalesced", true)?;
            vm.set_item("before_gap_ms", b_ms)?;
            vm.set_item("after_gap_ms", a_ms)?;
            vm.set_item("rel_gap_start_s", rel_s)?;
            rec.set_item("vocative_coalesced", vm)?;
        }
        beats_list.append(rec)?;
    }

    let speakers_dict = PyDict::new(py);
    let mut all_spks: Vec<String> = before_cps_by_spk
        .keys()
        .chain(after_cps_by_spk.keys())
        .cloned()
        .collect();
    all_spks.sort();
    all_spks.dedup();
    for spk in all_spks {
        let b_vals = before_cps_by_spk
            .get(&spk)
            .filter(|v| !v.is_empty())
            .cloned()
            .unwrap_or_else(|| vec![0.0]);
        let a_vals = after_cps_by_spk
            .get(&spk)
            .filter(|v| !v.is_empty())
            .cloned()
            .unwrap_or_else(|| b_vals.clone());
        let c_vals = after_cent_by_spk
            .get(&spk)
            .filter(|v| !v.is_empty())
            .cloned()
            .unwrap_or_else(|| vec![0.0]);

        let b_min = b_vals.iter().copied().fold(f64::INFINITY, f64::min);
        let b_max = b_vals.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let a_min = a_vals.iter().copied().fold(f64::INFINITY, f64::min);
        let a_max = a_vals.iter().copied().fold(f64::NEG_INFINITY, f64::max);
        let c_mean = c_vals.iter().sum::<f64>() / (c_vals.len() as f64);
        let c_var = c_vals
            .iter()
            .map(|&v| (v - c_mean) * (v - c_mean))
            .sum::<f64>()
            / (c_vals.len() as f64);

        let sd = PyDict::new(py);
        sd.set_item("target_voiced_cps", resolved_targets.get(&spk).copied())?;
        sd.set_item("before_voiced_cps_min", round_n(b_min, 3))?;
        sd.set_item("before_voiced_cps_max", round_n(b_max, 3))?;
        sd.set_item("before_max_min_ratio", round_n(b_max / b_min.max(0.05), 3))?;
        sd.set_item("after_voiced_cps_min", round_n(a_min, 3))?;
        sd.set_item("after_voiced_cps_max", round_n(a_max, 3))?;
        sd.set_item("after_max_min_ratio", round_n(a_max / a_min.max(0.05), 3))?;
        sd.set_item("after_mean_centroid_hz", round_n(c_mean, 1))?;
        sd.set_item("after_centroid_std_hz", round_n(c_var.sqrt(), 1))?;
        speakers_dict.set_item(&spk, sd)?;
    }

    let telemetry = PyDict::new(py);
    telemetry.set_item("dual_speaker_harmonize", dual_speaker_harmonize)?;
    telemetry.set_item("denoised_beat_count", denoised_count)?;
    telemetry.set_item("dsp_kernel", format!("opl_audio_dsp_rs/{KERNEL_VERSION}"))?;
    telemetry.set_item("speakers", speakers_dict)?;
    telemetry.set_item("beats", beats_list)?;

    Ok((wav_list, telemetry))
}

/// Apply shared wooden-stage early reflections and continuous pink-brown room tone.
#[pyfunction]
#[pyo3(signature = (pcm, sr, rt60=0.19, wet_db=-25.0, room_tone_dbfs=-82.0, seed=42))]
pub(crate) fn apply_shared_stage_acoustics_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    rt60: f64,
    wet_db: f64,
    room_tone_dbfs: f64,
    seed: u64,
) -> PyResult<(Bound<'py, PyArray1<f32>>, Bound<'py, PyDict>)> {
    let audio_in = as_slice_or_vec(&pcm)?.into_owned();
    let mixed = py.allow_threads(|| {
        let n = audio_in.len();
        if n == 0 || sr == 0 {
            return audio_in;
        }
        let ir = build_wooden_stage_ir_f64(sr, rt60, seed);
        let audio_f64: Vec<f64> = audio_in.iter().map(|&v| v as f64).collect();
        let wet_full = fft_convolve_full_f64(&audio_f64, &ir);
        let wet_gain = 10_f64.powf(wet_db / 20.0);
        let mut bed = generate_pink_brown_room_tone_f64(n, sr, 0.70, room_tone_dbfs, seed.wrapping_add(5));

        let edge = (n / 6).min((0.120 * sr as f64).round() as usize);
        if edge > 4 {
            let denom = (edge - 1) as f64;
            for k in 0..edge {
                let ramp = 0.5 * (1.0 - (PI * (k as f64) / denom).cos());
                bed[k] *= ramp;
                bed[n - 1 - k] *= ramp;
            }
        }
        let mut out = vec![0.0_f64; n];
        let mut peak = 0.0_f64;
        for i in 0..n {
            let v = audio_f64[i] + wet_gain * wet_full[i] + bed[i];
            out[i] = v;
            let av = v.abs();
            if av > peak {
                peak = av;
            }
        }
        let ceiling = 10_f64.powf(-1.05 / 20.0);
        if peak > ceiling {
            let sc = ceiling / peak;
            for v in &mut out {
                *v *= sc;
            }
        }
        out.into_iter().map(|v| v as f32).collect()
    });

    let meta = PyDict::new(py);
    meta.set_item("rt60_s", rt60)?;
    meta.set_item("wet_db", wet_db)?;
    meta.set_item("room_tone_dbfs", room_tone_dbfs)?;
    meta.set_item("sample_rate", sr)?;
    meta.set_item("duration_s", round_n(mixed.len() as f64 / (sr.max(1) as f64), 3))?;
    meta.set_item("dsp_kernel", format!("opl_audio_dsp_rs/{KERNEL_VERSION}"))?;
    Ok((PyArray1::from_vec(py, mixed), meta))
}
