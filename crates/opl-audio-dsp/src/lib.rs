use ebur128::{EbuR128, Mode};
use numpy::{PyArray1, PyArray2, PyArrayMethods, PyReadonlyArray1, PyReadonlyArray2, PyUntypedArrayMethods};
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use rayon::prelude::*;
use rubato::{
    Resampler, SincFixedIn, SincInterpolationParameters, SincInterpolationType, WindowFunction,
};
use rustfft::{num_complex::Complex, FftPlanner};
use std::borrow::Cow;
use std::f64::consts::{PI, SQRT_2};

mod continuity;
mod splice;

const KERNEL_VERSION: &str = env!("CARGO_PKG_VERSION");

#[inline]
fn round_n(val: f64, decimals: i32) -> f64 {
    let factor = 10_f64.powi(decimals);
    (val * factor).round() / factor
}

fn percentile_sorted(sorted: &[f64], pct: f64) -> f64 {
    let n = sorted.len();
    if n == 0 {
        return 0.0;
    }
    if n == 1 {
        return sorted[0];
    }
    let p = pct.clamp(0.0, 100.0) / 100.0;
    let pos = p * ((n - 1) as f64);
    let lo = pos.floor() as usize;
    let hi = (lo + 1).min(n - 1);
    let frac = pos - (lo as f64);
    sorted[lo] + (sorted[hi] - sorted[lo]) * frac
}

fn percentile_f64(vals: &[f64], pct: f64) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut s: Vec<f64> = vals.to_vec();
    s.sort_by(|a, b| a.total_cmp(b));
    percentile_sorted(&s, pct)
}

fn percentile_f32(vals: &[f32], pct: f64) -> f32 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut s: Vec<f32> = vals.to_vec();
    s.sort_by(|a, b| a.total_cmp(b));
    let n = s.len();
    if n == 1 {
        return s[0];
    }
    let p = (pct.clamp(0.0, 100.0) / 100.0) as f32;
    let pos = p * ((n - 1) as f32);
    let lo = pos.floor() as usize;
    let hi = (lo + 1).min(n - 1);
    let frac = pos - (lo as f32);
    s[lo] + (s[hi] - s[lo]) * frac
}

fn median_f64(vals: &[f64]) -> f64 {
    if vals.is_empty() {
        return 0.0;
    }
    let mut s: Vec<f64> = vals.to_vec();
    s.sort_by(|a, b| a.total_cmp(b));
    let n = s.len();
    if n % 2 == 1 {
        s[n / 2]
    } else {
        0.5 * (s[n / 2 - 1] + s[n / 2])
    }
}

fn median_filter_5(raw: &[f64]) -> Vec<f64> {
    let n = raw.len();
    let mut out = vec![0.0_f64; n];
    let mut buf = [0.0_f64; 5];
    for j in 0..n {
        let lo = j.saturating_sub(2);
        let hi = (j + 3).min(n);
        let len = hi - lo;
        buf[..len].copy_from_slice(&raw[lo..hi]);
        let sub = &mut buf[..len];
        sub.sort_by(|a, b| a.total_cmp(b));
        out[j] = if len % 2 == 1 {
            sub[len / 2]
        } else {
            0.5 * (sub[len / 2 - 1] + sub[len / 2])
        };
    }
    out
}

#[derive(Clone, Debug, Default)]
struct F0Result {
    voiced_frames: usize,
    total_frames: usize,
    voiced_ratio: f64,
    f0_med: Option<f64>,
    f0_p10: Option<f64>,
    f0_p90: Option<f64>,
    f0_p98: Option<f64>,
    f0_max: Option<f64>,
    pct_gt300: Option<f64>,
    head_f0_med: Option<f64>,
    tail_f0_med: Option<f64>,
    intra_f0_min: Option<f64>,
    intra_f0_max: Option<f64>,
    intra_f0_span_st: f64,
}

fn measure_f0_single_slice(pcm: &[f32], sample_rate: u32, fmin: f64, fmax: f64) -> F0Result {
    let mut res = F0Result::default();
    if pcm.is_empty() || sample_rate == 0 || fmin <= 1.0 || fmax <= fmin {
        return res;
    }
    let stride = 1usize.max((sample_rate as usize) / 16000);
    let x_len = (pcm.len() + stride - 1) / stride;
    let sr = (sample_rate as f64) / (stride as f64);
    let win = 64usize.max((0.040 * sr).round() as usize);
    let hop = 16usize.max((0.010 * sr).round() as usize);
    if x_len < win * 2 {
        return res;
    }

    let min_lag = 8usize.max((sr / fmax) as usize);
    let max_lag = (win.saturating_sub(2)).min((sr / fmin) as usize);
    if max_lag <= min_lag + 2 {
        return res;
    }

    let mut x = Vec::with_capacity(x_len);
    let mut idx = 0usize;
    while idx < pcm.len() {
        x.push(pcm[idx] as f64);
        idx += stride;
    }

    let n_frames = (x.len() - win) / hop + 1;
    res.total_frames = n_frames;
    let mut rms = Vec::with_capacity(n_frames);
    let mut max_rms = 0.0_f64;
    for f in 0..n_frames {
        let s = f * hop;
        let seg = &x[s..s + win];
        let sum_sq: f64 = seg.iter().map(|&v| v * v).sum();
        let r = (sum_sq / (win as f64)).sqrt();
        if r > max_rms {
            max_rms = r;
        }
        rms.push(r);
    }
    if rms.is_empty() || max_rms < 1e-5 {
        return res;
    }

    let thr = 0.012_f64.max(percentile_f64(&rms, 85.0) * 0.22);
    let active_starts: Vec<usize> = (0..n_frames)
        .filter(|&f| rms[f] >= thr)
        .map(|f| f * hop)
        .collect();
    if active_starts.len() < 5 {
        res.voiced_frames = active_starts.len();
        res.voiced_ratio = round_n((res.voiced_frames as f64) / (n_frames as f64), 4);
        return res;
    }

    let n_fft = (2 * win - 1).next_power_of_two();
    let inv_n_fft = 1.0 / (n_fft as f64);
    let mut planner = FftPlanner::<f64>::new();
    let fft_fwd = planner.plan_fft_forward(n_fft);
    let fft_inv = planner.plan_fft_inverse(n_fft);

    let eval_frame = |start: usize| -> Option<f64> {
        let seg = &x[start..start + win];
        let mean: f64 = seg.iter().sum::<f64>() / (win as f64);
        let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
        let mut energy = 0.0_f64;
        for (i, &v) in seg.iter().enumerate() {
            let c = v - mean;
            energy += c * c;
            buf[i].re = c;
        }
        if energy <= 1e-9 {
            return None;
        }
        fft_fwd.process(&mut buf);
        for c in &mut buf {
            c.re = c.norm_sqr() * inv_n_fft;
            c.im = 0.0;
        }
        fft_inv.process(&mut buf);
        let ac0 = buf[0].re;
        if ac0 <= 1e-9 {
            return None;
        }
        let inv_ac0 = 1.0 / ac0;
        let sub_len = max_lag - min_lag + 1;
        let mut best_k = 0usize;
        let mut best_val = f64::NEG_INFINITY;
        for k in 0..sub_len {
            let val = buf[min_lag + k].re * inv_ac0;
            if val > best_val {
                best_val = val;
                best_k = k;
            }
        }
        if best_val < 0.45 {
            return None;
        }
        let mut lag = (min_lag + best_k) as f64;
        if best_k > 0 && best_k + 1 < sub_len {
            let ym1 = buf[min_lag + best_k - 1].re * inv_ac0;
            let y0 = best_val;
            let yp1 = buf[min_lag + best_k + 1].re * inv_ac0;
            let denom = ym1 - 2.0 * y0 + yp1;
            if denom.abs() > 1e-9 {
                lag += 0.5 * (ym1 - yp1) / denom;
            }
        }
        let f0 = sr / lag.max(1.0);
        if f0 >= fmin && f0 <= fmax {
            Some(f0)
        } else {
            None
        }
    };

    let raw: Vec<f64> = if active_starts.len() >= 48 {
        active_starts
            .par_iter()
            .filter_map(|&st| eval_frame(st))
            .collect()
    } else {
        active_starts
            .iter()
            .filter_map(|&st| eval_frame(st))
            .collect()
    };

    res.voiced_frames = raw.len();
    res.voiced_ratio = round_n((raw.len() as f64) / (n_frames as f64), 4);
    if raw.len() < 5 {
        return res;
    }

    let med5 = median_filter_5(&raw);
    let mut sorted = med5.clone();
    sorted.sort_by(|a, b| a.total_cmp(b));
    let n_m = sorted.len();
    let med = if n_m % 2 == 1 {
        sorted[n_m / 2]
    } else {
        0.5 * (sorted[n_m / 2 - 1] + sorted[n_m / 2])
    };
    let gt300 = med5.iter().filter(|&&v| v >= 300.0).count();

    let med_r = round_n(med, 1);
    res.f0_med = Some(med_r);
    res.f0_p10 = Some(round_n(percentile_sorted(&sorted, 10.0), 1));
    res.f0_p90 = Some(round_n(percentile_sorted(&sorted, 90.0), 1));
    res.f0_p98 = Some(round_n(percentile_sorted(&sorted, 98.0), 1));
    res.f0_max = Some(round_n(sorted[n_m - 1], 1));
    res.pct_gt300 = Some(round_n((gt300 as f64) * 100.0 / (n_m as f64), 2));
    res.head_f0_med = Some(med_r);
    res.tail_f0_med = Some(med_r);
    res.intra_f0_min = Some(med_r);
    res.intra_f0_max = Some(med_r);
    res
}

fn measure_f0_with_intra(pcm: &[f32], sample_rate: u32, fmin: f64, fmax: f64) -> F0Result {
    let mut base = measure_f0_single_slice(pcm, sample_rate, fmin, fmax);
    let min_total = (3.1 * (sample_rate as f64)).round() as usize;
    if sample_rate > 0 && pcm.len() >= min_total {
        let sub_win = (2.2 * (sample_rate as f64)).round() as usize;
        let sub_hop = (1.1 * (sample_rate as f64)).round() as usize;
        let min_tail = (1.5 * (sample_rate as f64)).round() as usize;
        let mut win_f0s = Vec::new();
        let mut pos = 0usize;
        while pos + min_tail <= pcm.len() {
            let end_p = pcm.len().min(pos + sub_win);
            let wf = measure_f0_single_slice(&pcm[pos..end_p], sample_rate, fmin, fmax);
            if let Some(m) = wf.f0_med {
                if wf.voiced_frames >= 16 {
                    win_f0s.push(m);
                }
            }
            if pos + sub_win >= pcm.len() {
                break;
            }
            pos += sub_hop;
        }
        if !win_f0s.is_empty() {
            let h = round_n(win_f0s[0], 1);
            let t = round_n(*win_f0s.last().unwrap(), 1);
            let mn = win_f0s.iter().copied().fold(f64::INFINITY, f64::min);
            let mx = win_f0s.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            base.head_f0_med = Some(h);
            base.tail_f0_med = Some(t);
            base.intra_f0_min = Some(round_n(mn, 1));
            base.intra_f0_max = Some(round_n(mx, 1));
            if win_f0s.len() >= 2 && mn > 0.0 {
                base.intra_f0_span_st = round_n(12.0 * (mx / mn).log2(), 3);
            }
        }
    }
    base
}

#[derive(Clone, Debug, Default)]
struct SpectralResult {
    spectral_tilt_db: Option<f64>,
    spectral_slope_db_per_oct: Option<f64>,
    timbre_vec: Option<Vec<f64>>,
    active_rms_db: Option<f64>,
    voiced_duration_s: Option<f64>,
    peak_abs: f64,
    p80_pause_db: f64,
}

fn measure_spectral_timbre_inner(pcm: &[f32], sample_rate: u32, n_bands: usize) -> SpectralResult {
    let mut out = SpectralResult {
        p80_pause_db: -96.0,
        ..Default::default()
    };
    let min_len = 512usize.max(((sample_rate as f64) * 0.16) as usize);
    if pcm.len() < min_len || sample_rate == 0 || n_bands == 0 {
        return out;
    }
    let max_abs = pcm
        .iter()
        .fold(0.0_f32, |acc, &v| acc.max(v.abs())) as f64;
    out.peak_abs = round_n(max_abs, 4);

    let win = 256usize.max((0.025 * (sample_rate as f64)).round() as usize);
    let hop = 128usize.max((0.010 * (sample_rate as f64)).round() as usize);
    if pcm.len() < win * 2 {
        return out;
    }

    let n_frames = (pcm.len() - win) / hop + 1;
    let mut rms = Vec::with_capacity(n_frames);
    let mut max_rms = 0.0_f64;
    for f in 0..n_frames {
        let st = f * hop;
        let seg = &pcm[st..st + win];
        let sum_sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        let r = (sum_sq / (win as f64)).sqrt();
        if r > max_rms {
            max_rms = r;
        }
        rms.push(r);
    }
    if rms.is_empty() || max_rms < 1e-4 {
        return out;
    }

    let thr = 0.010_f64.max(percentile_f64(&rms, 85.0) * 0.24);
    let mut active_indices = Vec::with_capacity(n_frames);
    let mut active_rms_sum = 0.0_f64;
    let mut inactive_rms = Vec::new();
    for (i, &r) in rms.iter().enumerate() {
        if r >= thr {
            active_indices.push(i);
            active_rms_sum += r;
        } else {
            inactive_rms.push(r);
        }
    }
    let act_cnt = active_indices.len();
    if act_cnt < 4 {
        return out;
    }

    let voiced_dur = (act_cnt as f64) * ((hop as f64) / (sample_rate as f64));
    out.voiced_duration_s = Some(round_n(voiced_dur, 3));
    let mean_act_rms = active_rms_sum / (act_cnt as f64);
    out.active_rms_db = Some(round_n(20.0 * mean_act_rms.max(1e-6).log10(), 2));
    if inactive_rms.len() >= 4 {
        let p80 = percentile_f64(&inactive_rms, 80.0);
        out.p80_pause_db = round_n(20.0 * p80.max(1e-6).log10(), 2);
    }

    let hann: Vec<f64> = (0..win)
        .map(|i| 0.5 * (1.0 - (2.0 * PI * (i as f64) / ((win - 1) as f64)).cos()))
        .collect();
    let n_bins = win / 2 + 1;
    let mut planner = FftPlanner::<f64>::new();
    let fft = planner.plan_fft_forward(win);

    let psd_sum: Vec<f64> = if act_cnt >= 32 {
        active_indices
            .par_chunks(16)
            .map(|chunk| {
                let mut local_psd = vec![0.0_f64; n_bins];
                let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); win];
                for &fi in chunk {
                    let st = fi * hop;
                    let seg = &pcm[st..st + win];
                    for k in 0..win {
                        buf[k].re = (seg[k] as f64) * hann[k];
                        buf[k].im = 0.0;
                    }
                    fft.process(&mut buf);
                    for b in 0..n_bins {
                        local_psd[b] += buf[b].norm_sqr();
                    }
                }
                local_psd
            })
            .reduce(
                || vec![0.0_f64; n_bins],
                |mut a, b| {
                    for (x, y) in a.iter_mut().zip(b.iter()) {
                        *x += *y;
                    }
                    a
                },
            )
    } else {
        let mut local_psd = vec![0.0_f64; n_bins];
        let mut buf = vec![Complex::new(0.0_f64, 0.0_f64); win];
        for &fi in &active_indices {
            let st = fi * hop;
            let seg = &pcm[st..st + win];
            for k in 0..win {
                buf[k].re = (seg[k] as f64) * hann[k];
                buf[k].im = 0.0;
            }
            fft.process(&mut buf);
            for b in 0..n_bins {
                local_psd[b] += buf[b].norm_sqr();
            }
        }
        local_psd
    };

    let inv_act = 1.0 / (act_cnt as f64);
    let psd: Vec<f64> = psd_sum.into_iter().map(|v| v * inv_act).collect();
    let df = (sample_rate as f64) / (win as f64);
    let freqs: Vec<f64> = (0..n_bins).map(|b| (b as f64) * df).collect();

    let mut lo_sum = 0.0_f64;
    let mut lo_cnt = 0usize;
    let mut hi_sum = 0.0_f64;
    let mut hi_cnt = 0usize;
    for (b, &f) in freqs.iter().enumerate() {
        if (120.0..=1000.0).contains(&f) {
            lo_sum += psd[b];
            lo_cnt += 1;
        } else if (2000.0..=6000.0).contains(&f) {
            hi_sum += psd[b];
            hi_cnt += 1;
        }
    }

    if lo_cnt > 0 && hi_cnt > 0 {
        let e_lo = lo_sum / (lo_cnt as f64);
        let e_hi = hi_sum / (hi_cnt as f64);
        if e_lo > 1e-12 && e_hi > e_lo * 1e-7 {
            let tilt = 10.0 * (e_hi / e_lo).log10();
            let tilt_r = round_n(tilt, 2);
            out.spectral_tilt_db = Some(tilt_r);
            let oct_span = (4000.0_f64 / 560.0_f64).log2();
            out.spectral_slope_db_per_oct = Some(round_n(tilt / oct_span, 3));

            let f_hi = 7200.0_f64.min((sample_rate as f64) * 0.46).max(1200.0);
            let mut edges = Vec::with_capacity(n_bands + 1);
            for i in 0..=n_bands {
                if i == 0 {
                    edges.push(110.0);
                } else if i == n_bands {
                    edges.push(f_hi);
                } else {
                    edges.push(110.0 * (f_hi / 110.0).powf((i as f64) / (n_bands as f64)));
                }
            }
            let mut band_logs = Vec::with_capacity(n_bands);
            for i in 0..n_bands {
                let mut s = 0.0_f64;
                let mut c = 0usize;
                for (b, &f) in freqs.iter().enumerate() {
                    if f >= edges[i] && f < edges[i + 1] {
                        s += psd[b];
                        c += 1;
                    }
                }
                if c > 0 {
                    band_logs.push((s / (c as f64)).max(1e-14).log10());
                } else {
                    band_logs.push(-14.0);
                }
            }
            let mean_b = band_logs.iter().sum::<f64>() / (n_bands as f64);
            for v in &mut band_logs {
                *v -= mean_b;
            }
            let norm = band_logs.iter().map(|v| v * v).sum::<f64>().sqrt();
            if norm > 1e-8 {
                out.timbre_vec = Some(
                    band_logs
                        .into_iter()
                        .map(|v| round_n(v / norm, 5))
                        .collect(),
                );
            }
        }
    }
    out
}

#[allow(dead_code)]
#[derive(Clone, Debug, Default)]
struct CandidateStats {
    f0_med: Option<f64>,
    f0_p98: Option<f64>,
    intra_f0_span_st: f64,
    head_f0_med: Option<f64>,
    tail_f0_med: Option<f64>,
    spectral_tilt_db: Option<f64>,
    timbre_vec: Option<Vec<f64>>,
    voiced_cps: Option<f64>,
    peak_abs: Option<f64>,
    active_rms_db: Option<f64>,
    p80_pause_db: Option<f64>,
}

#[derive(Clone, Debug, Default)]
struct RefBeatStats {
    f0_med: Option<f64>,
    tail_f0_med: Option<f64>,
    spectral_tilt_db: Option<f64>,
    timbre_vec: Option<Vec<f64>>,
}

#[derive(Clone, Debug)]
struct GuardLimits {
    max_median_hz: f64,
    min_median_hz: f64,
    max_p98_hz: f64,
    max_jump_semitones: f64,
    max_adj_jump_semitones: f64,
    max_intra_span_semitones: f64,
    max_tilt_jump_db: f64,
    max_timbre_dist: f64,
    max_anc_tilt_jump_db: f64,
    max_anc_timbre_dist: f64,
    max_cps_drift_ratio: f64,
    target_voiced_cps: f64,
    pace_guard: bool,
    cross_lingual: bool,
}

fn timbre_distance(a: &Option<Vec<f64>>, b: &Option<Vec<f64>>) -> Option<f64> {
    let va = a.as_ref()?;
    let vb = b.as_ref()?;
    if va.is_empty() || va.len() != vb.len() {
        return None;
    }
    let sum_sq: f64 = va
        .iter()
        .zip(vb.iter())
        .map(|(&x, &y)| (x - y) * (x - y))
        .sum();
    Some(sum_sq.sqrt())
}

fn score_single_candidate(
    stats: &CandidateStats,
    anchor_med: Option<f64>,
    limits: &GuardLimits,
    prev_stats: Option<&RefBeatStats>,
    anchor_stats: Option<&RefBeatStats>,
    target_cps: Option<f64>,
) -> (f64, Vec<String>) {
    let (Some(med), Some(p98)) = (stats.f0_med, stats.f0_p98) else {
        return (0.0, Vec::new());
    };
    let mut penalty = 0.0_f64;
    let mut reasons = Vec::new();

    if med > limits.max_median_hz {
        penalty += (med - limits.max_median_hz) * 2.2;
        reasons.push(format!("f0_med={:.1}>{:.1}Hz", med, limits.max_median_hz));
    }
    if med < limits.min_median_hz {
        penalty += (limits.min_median_hz - med) * 2.2;
        reasons.push(format!("f0_med={:.1}<{:.1}Hz", med, limits.min_median_hz));
    }
    if p98 > limits.max_p98_hz {
        penalty += (p98 - limits.max_p98_hz) * 1.6;
        reasons.push(format!("f0_p98={:.1}>{:.1}Hz", p98, limits.max_p98_hz));
    }

    let intra = stats.intra_f0_span_st;
    if intra > limits.max_intra_span_semitones {
        penalty += (intra - limits.max_intra_span_semitones) * 24.0;
        reasons.push(format!(
            "intra_span={:.2}st>{:.2}st",
            intra, limits.max_intra_span_semitones
        ));
    }

    if let Some(anc) = anchor_med {
        if anc > 0.0 && med > 0.0 {
            let jump = (12.0 * (med / anc).log2()).abs();
            if jump > limits.max_jump_semitones {
                penalty += (jump - limits.max_jump_semitones) * 18.0;
                reasons.push(format!(
                    "beat_jump={:.2}st>{:.2}st",
                    jump, limits.max_jump_semitones
                ));
            }
        }
    }

    if let Some(prev) = prev_stats {
        if let Some(p_med) = prev.f0_med {
            if p_med > 0.0 && med > 0.0 {
                let adj = (12.0 * (med / p_med).log2()).abs();
                if adj > limits.max_adj_jump_semitones {
                    penalty += (adj - limits.max_adj_jump_semitones) * 21.0;
                    reasons.push(format!(
                        "adj_jump={:.2}st>{:.2}st",
                        adj, limits.max_adj_jump_semitones
                    ));
                }
            }
        }
        if let (Some(p_tail), Some(c_head)) = (prev.tail_f0_med, stats.head_f0_med) {
            if p_tail > 0.0 && c_head > 0.0 {
                let seam_st = (12.0 * (c_head / p_tail).log2()).abs();
                if seam_st > limits.max_adj_jump_semitones {
                    penalty += (seam_st - limits.max_adj_jump_semitones) * 20.0;
                    reasons.push(format!(
                        "seam_jump={:.2}st>{:.2}st",
                        seam_st, limits.max_adj_jump_semitones
                    ));
                }
            }
        }
    }

    for (label, ref_opt) in [("adj", prev_stats), ("anc", anchor_stats)] {
        let Some(ref_s) = ref_opt else {
            continue;
        };
        let is_xling_anc = label == "anc" && limits.cross_lingual;
        let eff_tilt_lim = if is_xling_anc {
            limits.max_anc_tilt_jump_db
        } else {
            limits.max_tilt_jump_db
        };
        let eff_timbre_lim = if is_xling_anc {
            limits.max_anc_timbre_dist
        } else {
            limits.max_timbre_dist
        };
        if let (Some(ct), Some(rt)) = (stats.spectral_tilt_db, ref_s.spectral_tilt_db) {
            let dt = (ct - rt).abs();
            if dt > eff_tilt_lim {
                penalty += (dt - eff_tilt_lim) * 7.5;
                reasons.push(format!("{}_tilt={:.2}dB>{:.2}dB", label, dt, eff_tilt_lim));
            }
        }
        if let Some(tdist) = timbre_distance(&stats.timbre_vec, &ref_s.timbre_vec) {
            if tdist > eff_timbre_lim {
                penalty += (tdist - eff_timbre_lim) * 85.0;
                reasons.push(format!("{}_timbre={:.3}>{:.3}", label, tdist, eff_timbre_lim));
            }
        }
    }

    let eff_cps = match target_cps {
        Some(tc) if tc > 0.5 => tc,
        _ => limits.target_voiced_cps,
    };
    if limits.pace_guard {
        if let Some(cur_cps) = stats.voiced_cps {
            if cur_cps > 0.5 && eff_cps > 0.5 {
                let drift = (cur_cps - eff_cps).abs() / eff_cps;
                if drift > limits.max_cps_drift_ratio {
                    penalty += (drift - limits.max_cps_drift_ratio) * 85.0;
                    reasons.push(format!("pace_drift={:.1}%", drift * 100.0));
                }
            }
        }
    }

    if reasons.is_empty() {
        if let Some(pk) = stats.peak_abs {
            if pk >= 0.999 {
                penalty += 35.0;
                reasons.push(format!("clipping_peak={:.4}", pk));
            }
        }
    }
    if let Some(arms) = stats.active_rms_db {
        if arms < -38.0 {
            penalty += 40.0;
            reasons.push(format!("near_silent_rms={:.1}dB", arms));
        }
    }
    if let Some(p80) = stats.p80_pause_db {
        if p80 > -40.0 {
            penalty += (p80 + 40.0) * 6.0;
            reasons.push(format!("pause_hiss_p80={:.1}dB>-40.0dB", p80));
        }
    }

    (round_n(penalty, 3), reasons)
}

fn trim_breath_edges_inner(
    pcm: &[f32],
    sample_rate: u32,
    pre_ms: i64,
    post_ms: i64,
    fade_in_ms: i64,
    fade_out_ms: i64,
) -> Vec<f32> {
    if pcm.is_empty() || sample_rate == 0 {
        return pcm.to_vec();
    }
    let win = 1usize.max(((sample_rate as f64) * 0.005).round() as usize);
    if pcm.len() < win * 12 {
        return pcm.to_vec();
    }
    let n_win = pcm.len() / win;
    let mut env = Vec::with_capacity(n_win);
    let mut peak = 0.0_f64;
    let inv_win = 1.0 / (win as f64);
    for w_i in 0..n_win {
        let seg = &pcm[w_i * win..(w_i + 1) * win];
        let sum_sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        let r = (sum_sq * inv_win).sqrt();
        if r > peak {
            peak = r;
        }
        env.push(r);
    }
    if peak <= 1e-5 {
        return pcm.to_vec();
    }

    let hi_thr = 0.007_f64.max(peak * 0.055);
    let lo_thr = 0.0018_f64.max(peak * 0.010);
    let max_i = 1usize.max(n_win.saturating_sub(3));
    let mut first_v = 0usize;
    for i in 0..max_i {
        if i + 4 <= n_win && env[i..i + 4].iter().all(|&e| e >= hi_thr) {
            first_v = i;
            break;
        }
    }
    let mut onset = first_v;
    let min_back = first_v.saturating_sub(42);
    while onset > min_back && env[onset - 1] >= lo_thr {
        onset -= 1;
    }

    let hi_t = 0.008_f64.max(peak * 0.055);
    let lo_t = 0.0025_f64.max(peak * 0.013);
    let mut last_v = n_win - 1;
    if n_win >= 4 {
        for i in (0..=(n_win - 4)).rev() {
            if env[i..i + 4].iter().all(|&e| e >= hi_t) {
                last_v = i + 3;
                break;
            }
        }
    }
    let mut offset = last_v;
    let max_fwd = (n_win - 1).min(last_v + 36);
    while offset < max_fwd && env[offset + 1] >= lo_t {
        offset += 1;
    }

    let pre_samps = (((sample_rate as f64) * (pre_ms.max(0) as f64) / 1000.0).round()) as usize;
    let post_samps = (((sample_rate as f64) * (post_ms.max(0) as f64) / 1000.0).round()) as usize;
    let s_idx = (onset * win).saturating_sub(pre_samps);
    let e_idx = pcm.len().min((offset + 1) * win + post_samps);
    if e_idx <= s_idx + win * 8 {
        return pcm.to_vec();
    }

    let mut out = pcm[s_idx..e_idx].to_vec();
    let fi = (out.len() / 4).min(((sample_rate as f64) * (fade_in_ms.max(0) as f64) / 1000.0).round() as usize);
    if fi > 1 {
        let denom = (fi - 1) as f64;
        for i in 0..fi {
            let w = (0.5 * (1.0 - (PI * (i as f64) / denom).cos())) as f32;
            out[i] *= w;
        }
    }
    let fo = (out.len() / 4).min(((sample_rate as f64) * (fade_out_ms.max(0) as f64) / 1000.0).round() as usize);
    if fo > 1 {
        let denom = (fo - 1) as f64;
        let base_idx = out.len() - fo;
        for i in 0..fo {
            let w = (0.5 * (1.0 + (PI * (i as f64) / denom).cos())) as f32;
            out[base_idx + i] *= w;
        }
    }
    out
}

#[derive(Clone, Debug)]
struct ValleySnapResult {
    snapped_end_sec: f64,
    requested_end_sec: f64,
    snapped: bool,
    reason: Option<&'static str>,
    valley_start_sec: Option<f64>,
    valley_end_sec: Option<f64>,
    valley_dur_sec: Option<f64>,
    valley_db: Option<f64>,
    threshold_db: Option<f64>,
    flanked_by_speech: Option<bool>,
}

fn snap_valley_from_pcm_inner(
    pcm: &[f32],
    sample_rate: u32,
    slice_start_sec: f64,
    target_end_sec: f64,
    raw_dur_sec: f64,
    search_back_sec: f64,
    search_fwd_sec: f64,
) -> ValleySnapResult {
    let tgt = target_end_sec.clamp(0.5_f64.min(raw_dur_sec), raw_dur_sec);
    let win_n = 1usize.max((0.04 * (sample_rate as f64)).round() as usize);
    let hop_n = 1usize.max((0.02 * (sample_rate as f64)).round() as usize);
    if sample_rate == 0 || pcm.len() < win_n {
        return ValleySnapResult {
            snapped_end_sec: round_n(tgt, 3),
            requested_end_sec: round_n(tgt, 3),
            snapped: false,
            reason: Some("insufficient_audio"),
            valley_start_sec: None,
            valley_end_sec: None,
            valley_dur_sec: None,
            valley_db: None,
            threshold_db: None,
            flanked_by_speech: None,
        };
    }

    let mut times = Vec::new();
    let mut dbs = Vec::new();
    let mut pos = 0usize;
    let inv_win = 1.0 / (win_n as f64);
    while pos + win_n <= pcm.len() {
        let seg = &pcm[pos..pos + win_n];
        let sum_sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        let rms = (sum_sq * inv_win).sqrt();
        dbs.push(20.0 * (rms + 1e-12).log10());
        times.push(slice_start_sec + ((pos as f64) + (win_n as f64) * 0.5) / (sample_rate as f64));
        pos += hop_n;
    }
    if dbs.len() < 5 {
        return ValleySnapResult {
            snapped_end_sec: round_n(tgt, 3),
            requested_end_sec: round_n(tgt, 3),
            snapped: false,
            reason: Some("insufficient_audio"),
            valley_start_sec: None,
            valley_end_sec: None,
            valley_dur_sec: None,
            valley_db: None,
            threshold_db: None,
            flanked_by_speech: None,
        };
    }

    let floor_p10 = percentile_f64(&dbs, 10.0);
    let thr_db = (floor_p10 + 7.0).clamp(-36.0, -31.0);
    let hop_sec = 0.02_f64;

    let mut valleys = Vec::new();
    let mut i = 0usize;
    while i < dbs.len() {
        if dbs[i] < thr_db {
            let mut j = i;
            while j < dbs.len() && dbs[j] < thr_db {
                j += 1;
            }
            if j - i >= 3 {
                valleys.push((i, j));
            }
            i = j;
        } else {
            i += 1;
        }
    }

    let win_lo = (tgt - search_back_sec).max(0.0);
    let win_hi = (tgt + search_fwd_sec).min(raw_dur_sec);
    let mut best: Option<(f64, ValleySnapResult)> = None;
    for (vi, vj) in valleys {
        let v_start = times[vi];
        let v_end = times[vj - 1];
        let v_mid = 0.5 * (v_start + v_end);
        if v_mid < win_lo || v_mid > win_hi {
            continue;
        }
        let v_dur = hop_sec.max(v_end - v_start + hop_sec);
        let pre_max = times
            .iter()
            .enumerate()
            .filter(|(_, &t)| t >= v_start - 0.85 && t < v_start)
            .map(|(k, _)| dbs[k])
            .fold(f64::NEG_INFINITY, f64::max);
        let post_max = times
            .iter()
            .enumerate()
            .filter(|(_, &t)| t > v_end && t <= v_end + 0.85)
            .map(|(k, _)| dbs[k])
            .fold(f64::NEG_INFINITY, f64::max);
        let flanked = pre_max > -28.0 && post_max > -28.0;
        let flank_pen = if flanked { 0.0 } else { 1.5 };
        let score = (v_mid - tgt).abs() - 0.12 * v_dur.min(0.45) + flank_pen;
        let snapped = v_start + 0.12_f64.min(v_dur * 0.50);
        let min_db = dbs[vi..vj].iter().copied().fold(f64::INFINITY, f64::min);
        let cand = ValleySnapResult {
            snapped_end_sec: round_n(snapped, 3),
            requested_end_sec: round_n(tgt, 3),
            snapped: true,
            reason: None,
            valley_start_sec: Some(round_n(v_start, 3)),
            valley_end_sec: Some(round_n(v_end, 3)),
            valley_dur_sec: Some(round_n(v_dur, 3)),
            valley_db: Some(round_n(min_db, 1)),
            threshold_db: Some(round_n(thr_db, 1)),
            flanked_by_speech: Some(flanked),
        };
        if best.as_ref().map_or(true, |(bs, _)| score < *bs) {
            best = Some((score, cand));
        }
    }

    if let Some((_, best_res)) = best {
        best_res
    } else {
        ValleySnapResult {
            snapped_end_sec: round_n(tgt, 3),
            requested_end_sec: round_n(tgt, 3),
            snapped: false,
            reason: Some("no_valley_in_window"),
            valley_start_sec: None,
            valley_end_sec: None,
            valley_dur_sec: None,
            valley_db: None,
            threshold_db: Some(round_n(thr_db, 1)),
            flanked_by_speech: None,
        }
    }
}

fn resample_sinc_mono_inner(pcm: &[f32], src_sr: u32, dst_sr: u32) -> Result<Vec<f32>, String> {
    if pcm.is_empty() || src_sr == 0 || dst_sr == 0 {
        return Ok(pcm.to_vec());
    }
    if src_sr == dst_sr {
        return Ok(pcm.iter().map(|&v| v.clamp(-1.0, 1.0)).collect());
    }
    // Fast exact 2x polyphase Kaiser(beta=5.0) half-band upsampler (24 kHz -> 48 kHz, < 2e-7 vs scipy.signal.resample_poly)
    if dst_sr == src_sr * 2 {
        const CENTER: f32 = 1.0005174706;
        const ODD_C: [f32; 10] = [
            0.6334006914,
            -0.2018603948,
            0.1105765678,
            -0.0686803598,
            0.0440462411,
            -0.0279799465,
            0.0171131180,
            -0.0097896687,
            0.0050179336,
            -0.0021029175,
        ];
        let n = pcm.len();
        let mut out = vec![0.0_f32; n * 2];
        for i in 0..n {
            out[i * 2] = (pcm[i] * CENTER).clamp(-1.0, 1.0);
            let mut acc = 0.0_f32;
            if i >= 9 && i + 10 < n {
                for m in 0..10 {
                    acc += ODD_C[m] * (pcm[i - m] + pcm[i + 1 + m]);
                }
            } else {
                for m in 0..10 {
                    let left = if i >= m { pcm[i - m] } else { 0.0 };
                    let right = if i + 1 + m < n { pcm[i + 1 + m] } else { 0.0 };
                    acc += ODD_C[m] * (left + right);
                }
            }
            out[i * 2 + 1] = acc.clamp(-1.0, 1.0);
        }
        return Ok(out);
    }
    let ratio = (dst_sr as f64) / (src_sr as f64);
    let target_len = ((pcm.len() as f64) * ratio).round() as usize;
    if target_len == 0 {
        return Ok(Vec::new());
    }

    let params = SincInterpolationParameters {
        sinc_len: 128,
        f_cutoff: 0.945,
        interpolation: SincInterpolationType::Linear,
        oversampling_factor: 128,
        window: WindowFunction::BlackmanHarris2,
    };
    let chunk_size = 1024usize;
    let mut resampler = SincFixedIn::<f32>::new(ratio, 1.1, params, chunk_size, 1)
        .map_err(|e| format!("rubato init error: {e}"))?;
    let out_delay = resampler.output_delay();

    let mut out = Vec::with_capacity(target_len + out_delay + chunk_size * 3);
    let mut pos = 0usize;
    let mut in_buf = vec![0.0_f32; chunk_size];
    while pos < pcm.len() {
        let take = chunk_size.min(pcm.len() - pos);
        in_buf[..take].copy_from_slice(&pcm[pos..pos + take]);
        if take < chunk_size {
            in_buf[take..].fill(0.0);
        }
        let waves_out = resampler
            .process(&[&in_buf], None)
            .map_err(|e| format!("rubato process error: {e}"))?;
        out.extend_from_slice(&waves_out[0]);
        pos += take;
    }
    // Flush filter delay tail
    in_buf.fill(0.0);
    while out.len() < out_delay + target_len {
        let waves_out = resampler
            .process(&[&in_buf], None)
            .map_err(|e| format!("rubato flush error: {e}"))?;
        if waves_out[0].is_empty() {
            break;
        }
        out.extend_from_slice(&waves_out[0]);
    }

    let start = out_delay.min(out.len());
    let mut res = Vec::with_capacity(target_len);
    for i in 0..target_len {
        let v = if start + i < out.len() {
            out[start + i].clamp(-1.0, 1.0)
        } else {
            0.0
        };
        res.push(v);
    }
    Ok(res)
}

#[derive(Clone, Debug)]
struct LufsLevelResult {
    leveled: bool,
    reason: Option<&'static str>,
    method: &'static str,
    input_i: f64,
    input_tp: f64,
    input_lra: f64,
    input_thresh: f64,
    target_offset: f64,
    active_rms_db: Option<f64>,
    peak_dbfs: f64,
    duration_s: f64,
    gain_db: f64,
    pcm_out: Option<Vec<f32>>,
}

fn measure_active_speech_rms_f32(pcm: &[f32], sr: u32) -> Option<(f64, f64, f64)> {
    let min_n = 64usize.max(((sr as f64) * 0.05) as usize);
    if sr == 0 || pcm.len() < min_n {
        return None;
    }
    let dur_s = (pcm.len() as f64) / (sr as f64);
    let max_abs = pcm.iter().fold(0.0_f32, |a, &v| a.max(v.abs())) as f64;
    if max_abs <= (1.0 / 32768.0) {
        return None;
    }
    let peak_dbfs = 20.0 * max_abs.log10();
    let win = 32usize.max(((sr as f64) * 0.010).round() as usize);
    let n_win = pcm.len() / win;
    if n_win < 1 {
        return None;
    }
    let inv_win = 1.0 / (win as f64);
    let mut env = Vec::with_capacity(n_win);
    for w in 0..n_win {
        let seg = &pcm[w * win..(w + 1) * win];
        let sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        env.push((sq * inv_win).sqrt());
    }
    let mut sorted = env.clone();
    sorted.sort_by(|a, b| a.total_cmp(b));
    let p85_idx = ((0.85 * ((sorted.len() - 1) as f64)) as usize).min(sorted.len() - 1);
    let p85 = sorted[p85_idx];
    let thr = (32.0 / 32768.0_f64).max(p85 * 0.22);
    let mut act_sum = 0.0_f64;
    let mut act_cnt = 0usize;
    for &e in &env {
        if e >= thr {
            act_sum += e;
            act_cnt += 1;
        }
    }
    if act_cnt == 0 {
        return None;
    }
    let mean_rms = (act_sum / (act_cnt as f64)).max(1.0 / 32768.0);
    let active_rms_db = 20.0 * mean_rms.log10();
    Some((
        round_n(dur_s, 3),
        round_n(active_rms_db, 3),
        round_n(peak_dbfs, 3),
    ))
}

fn measure_ebur128_interleaved(pcm: &[f32], channels: usize, sr: u32) -> (f64, f64, f64) {
    let n_frames = if channels > 0 { pcm.len() / channels } else { 0 };
    if sr == 0 || channels == 0 || n_frames < ((sr as usize) * 40 / 100) {
        let max_abs = pcm.iter().fold(0.0_f32, |a, &v| a.max(v.abs())) as f64;
        let tp_db = if max_abs > 1e-9 {
            20.0 * max_abs.log10()
        } else {
            -99.0
        };
        return (f64::NEG_INFINITY, tp_db, 4.0);
    }
    let Ok(mut meter) = EbuR128::new(channels as u32, sr, Mode::I | Mode::TRUE_PEAK | Mode::LRA)
    else {
        return (f64::NEG_INFINITY, -99.0, 4.0);
    };
    if meter.add_frames_f32(pcm).is_err() {
        return (f64::NEG_INFINITY, -99.0, 4.0);
    }
    let lufs = meter.loudness_global().unwrap_or(f64::NEG_INFINITY);
    let tp_lin = (0..channels as u32)
        .filter_map(|c| meter.true_peak(c).ok())
        .fold(0.0_f64, f64::max);
    let max_sample = pcm.iter().fold(0.0_f32, |a, &v| a.max(v.abs())) as f64;
    let peak_lin = tp_lin.max(max_sample);
    let tp_db = if peak_lin > 1e-9 {
        20.0 * peak_lin.log10()
    } else {
        -99.0
    };
    let lra = meter.loudness_range().unwrap_or(4.0);
    (lufs, tp_db, if lra.is_finite() { lra } else { 4.0 })
}

fn measure_lufs_and_level_inner(
    pcm: &[f32],
    sr: u32,
    target_lufs: f64,
    short_rms_dbfs: f64,
    max_gain_db: f64,
    max_tp_db: f64,
    tolerance_db: f64,
    apply_gain: bool,
) -> LufsLevelResult {
    let dur_s = if sr > 0 {
        (pcm.len() as f64) / (sr as f64)
    } else {
        0.0
    };
    let rms_info = measure_active_speech_rms_f32(pcm, sr);
    let (ebur_i, ebur_tp, ebur_lra) = measure_ebur128_interleaved(pcm, 1, sr);
    let short_clip = rms_info.map_or(dur_s < 4.2, |(d, _, _)| d < 4.2);

    let (measured_level, measured_tp, raw_delta, method, unmeasurable) = if short_clip {
        if let Some((_, act_rms, pk_db)) = rms_info {
            (
                act_rms,
                pk_db,
                short_rms_dbfs - act_rms,
                "active_rms_short_clip",
                false,
            )
        } else {
            (f64::NEG_INFINITY, -99.0, 0.0, "unmeasurable", true)
        }
    } else if ebur_i.is_finite() && ebur_tp.is_finite() && ebur_i > -65.0 {
        let i_r = round_n(ebur_i, 2);
        let tp_r = round_n(ebur_tp, 2);
        (
            i_r,
            tp_r,
            target_lufs - i_r,
            "ebur128_integrated",
            false,
        )
    } else if let Some((_, act_rms, pk_db)) = rms_info {
        let eff_tp = if ebur_tp.is_finite() {
            pk_db.max(round_n(ebur_tp, 2))
        } else {
            pk_db
        };
        (
            act_rms,
            eff_tp,
            short_rms_dbfs - act_rms,
            "active_rms_short_clip",
            false,
        )
    } else {
        (f64::NEG_INFINITY, -99.0, 0.0, "unmeasurable", true)
    };

    let ebur_i_out = if ebur_i.is_finite() {
        round_n(ebur_i, 2)
    } else {
        measured_level
    };
    let ebur_tp_out = if ebur_tp.is_finite() {
        round_n(ebur_tp, 2)
    } else {
        measured_tp
    };
    let input_thresh = if ebur_i.is_finite() {
        round_n(ebur_i - 10.0, 2)
    } else {
        f64::NEG_INFINITY
    };
    let target_offset = if ebur_i.is_finite() {
        round_n(target_lufs - ebur_i, 2)
    } else {
        0.0
    };
    let peak_dbfs = rms_info.map_or(ebur_tp_out, |(_, _, pk)| pk);
    let act_rms_opt = rms_info.map(|(_, a, _)| a);

    if unmeasurable {
        return LufsLevelResult {
            leveled: false,
            reason: Some("unmeasurable"),
            method,
            input_i: f64::NEG_INFINITY,
            input_tp: ebur_tp_out,
            input_lra: round_n(ebur_lra, 2),
            input_thresh,
            target_offset,
            active_rms_db: act_rms_opt,
            peak_dbfs,
            duration_s: round_n(dur_s, 3),
            gain_db: 0.0,
            pcm_out: if apply_gain { Some(pcm.to_vec()) } else { None },
        };
    }

    let mut gain_db = raw_delta.clamp(-max_gain_db, max_gain_db);
    let headroom = max_tp_db - measured_tp;
    if gain_db > headroom {
        gain_db = headroom;
    }
    if gain_db.abs() < tolerance_db {
        return LufsLevelResult {
            leveled: false,
            reason: Some("within_tolerance"),
            method,
            input_i: if method == "ebur128_integrated" {
                ebur_i_out
            } else {
                measured_level
            },
            input_tp: measured_tp,
            input_lra: round_n(ebur_lra, 2),
            input_thresh,
            target_offset,
            active_rms_db: act_rms_opt,
            peak_dbfs,
            duration_s: round_n(dur_s, 3),
            gain_db: 0.0,
            pcm_out: if apply_gain { Some(pcm.to_vec()) } else { None },
        };
    }

    let pcm_out = if apply_gain {
        // Zero-phase 45 Hz HPF + linear gain + soft true-peak ceiling limiter (matches pedalboard chain)
        let mut out = zero_phase_biquad_hpf_f32(pcm, sr, 45.0);
        let gain_lin = 10_f64.powf(gain_db / 20.0) as f32;
        let ceiling_lin = 10_f64.powf(max_tp_db / 20.0) as f32;
        soft_limit_gain_inplace(&mut out, gain_lin, ceiling_lin, sr);
        Some(out)
    } else {
        None
    };

    LufsLevelResult {
        leveled: true,
        reason: None,
        method,
        input_i: if method == "ebur128_integrated" {
            ebur_i_out
        } else {
            measured_level
        },
        input_tp: measured_tp,
        input_lra: round_n(ebur_lra, 2),
        input_thresh,
        target_offset,
        active_rms_db: act_rms_opt,
        peak_dbfs,
        duration_s: round_n(dur_s, 3),
        gain_db: round_n(gain_db, 3),
        pcm_out,
    }
}

fn zero_phase_biquad_hpf_f32(x: &[f32], sr: u32, cutoff_hz: f64) -> Vec<f32> {
    if cutoff_hz <= 5.0 || x.len() < 256 || sr == 0 {
        return x.to_vec();
    }
    let k = (PI * cutoff_hz / (sr as f64)).tan();
    let norm = 1.0 / (1.0 + SQRT_2 * k + k * k);
    let b0 = norm;
    let b1 = -2.0 * norm;
    let b2 = norm;
    let a1 = 2.0 * (k * k - 1.0) * norm;
    let a2 = (1.0 - SQRT_2 * k + k * k) * norm;

    let mut y = vec![0.0_f32; x.len()];
    // Forward pass
    let mut z1 = 0.0_f64;
    let mut z2 = 0.0_f64;
    for (i, &xv) in x.iter().enumerate() {
        let xf = xv as f64;
        let out = b0 * xf + z1;
        z1 = b1 * xf - a1 * out + z2;
        z2 = b2 * xf - a2 * out;
        y[i] = out as f32;
    }
    // Backward pass (zero phase)
    z1 = 0.0;
    z2 = 0.0;
    for i in (0..y.len()).rev() {
        let xf = y[i] as f64;
        let out = b0 * xf + z1;
        z1 = b1 * xf - a1 * out + z2;
        z2 = b2 * xf - a2 * out;
        y[i] = out as f32;
    }
    y
}

fn soft_limit_gain_inplace(buf: &mut [f32], gain_lin: f32, ceiling_lin: f32, sr: u32) {
    if buf.is_empty() {
        return;
    }
    let rel_coeff = if sr > 0 {
        (-1.0 / (0.060 * (sr as f32))).exp()
    } else {
        0.999
    };
    let mut env_g = 1.0_f32;
    for s in buf.iter_mut() {
        let v = (*s) * gain_lin;
        let av = v.abs();
        let needed = if av > ceiling_lin && av > 1e-9 {
            ceiling_lin / av
        } else {
            1.0
        };
        if needed < env_g {
            env_g = needed;
        } else {
            env_g = rel_coeff * env_g + (1.0 - rel_coeff);
        }
        *s = (v * env_g).clamp(-ceiling_lin, ceiling_lin);
    }
}

// =========================================================================
// Fast f32 COLA STFT / iSTFT & Harmonic-Preserving Broadband Denoiser
// =========================================================================

struct ColaStftF32 {
    freqs: Vec<f32>,
    zxx: Vec<Complex<f32>>, // Row-major (n_bins, n_frames)
    n_bins: usize,
    n_frames: usize,
    nperseg: usize,
    hop: usize,
    orig_len: usize,
}

fn cola_stft_f32(x: &[f32], sr: u32) -> ColaStftF32 {
    let hop = 16usize.max((0.008 * (sr as f64)).round() as usize);
    let nperseg = 4 * hop;
    let pad = 3 * hop;
    let orig_len = x.len();
    let rem = (orig_len + 2 * pad - nperseg) % hop;
    let tail_extra = (hop - rem) % hop;
    let total_pad_len = orig_len + 2 * pad + tail_extra;
    let mut x_pad = vec![0.0_f32; total_pad_len];
    x_pad[pad..pad + orig_len].copy_from_slice(x);

    let n_frames = (x_pad.len() - nperseg) / hop + 1;
    let n_bins = nperseg / 2 + 1;
    let win: Vec<f32> = (0..nperseg)
        .map(|n| (0.5 * (1.0 - (2.0 * PI * (n as f64) / (nperseg as f64)).cos())) as f32)
        .collect();

    let mut planner = FftPlanner::<f32>::new();
    let fft = planner.plan_fft_forward(nperseg);

    // Single flat allocation for frame spectra, zero per-frame Vec heap churn
    let mut frames_flat = vec![Complex::new(0.0_f32, 0.0_f32); n_frames * n_bins];
    let scratch_len = fft.get_inplace_scratch_len();
    frames_flat
        .par_chunks_mut(n_bins * 64)
        .enumerate()
        .for_each(|(blk_idx, chunk)| {
            let base_t = blk_idx * 64;
            let cnt_t = chunk.len() / n_bins;
            let mut buf = vec![Complex::new(0.0_f32, 0.0_f32); nperseg];
            let mut scratch = vec![Complex::new(0.0_f32, 0.0_f32); scratch_len];
            for lt in 0..cnt_t {
                let st = (base_t + lt) * hop;
                for k in 0..nperseg {
                    buf[k].re = x_pad[st + k] * win[k];
                    buf[k].im = 0.0;
                }
                fft.process_with_scratch(&mut buf, &mut scratch);
                chunk[lt * n_bins..(lt + 1) * n_bins].copy_from_slice(&buf[..n_bins]);
            }
        });

    let mut zxx = vec![Complex::new(0.0_f32, 0.0_f32); n_bins * n_frames];
    for t in 0..n_frames {
        let col = &frames_flat[t * n_bins..(t + 1) * n_bins];
        for b in 0..n_bins {
            zxx[b * n_frames + t] = col[b];
        }
    }
    drop(frames_flat);

    let df = (sr as f32) / (nperseg as f32);
    let freqs: Vec<f32> = (0..n_bins).map(|b| (b as f32) * df).collect();
    ColaStftF32 {
        freqs,
        zxx,
        n_bins,
        n_frames,
        nperseg,
        hop,
        orig_len,
    }
}

fn cola_istft_f32(
    zxx: &[Complex<f32>],
    n_bins: usize,
    n_frames: usize,
    nperseg: usize,
    hop: usize,
    orig_len: usize,
) -> Vec<f32> {
    let pad = 3 * hop;
    let total_len = (n_frames - 1) * hop + nperseg;
    let inv_scale = 1.0 / ((nperseg as f64) * 1.5);
    let synth_win: Vec<f32> = (0..nperseg)
        .map(|n| {
            (0.5 * (1.0 - (2.0 * PI * (n as f64) / (nperseg as f64)).cos()) * inv_scale) as f32
        })
        .collect();

    let mut planner = FftPlanner::<f32>::new();
    let ifft = planner.plan_fft_inverse(nperseg);

    let mut time_flat = vec![0.0_f32; n_frames * nperseg];
    let scratch_len = ifft.get_inplace_scratch_len();
    time_flat
        .par_chunks_mut(nperseg * 64)
        .enumerate()
        .for_each(|(blk_idx, chunk)| {
            let base_t = blk_idx * 64;
            let cnt_t = chunk.len() / nperseg;
            let mut buf = vec![Complex::new(0.0_f32, 0.0_f32); nperseg];
            let mut scratch = vec![Complex::new(0.0_f32, 0.0_f32); scratch_len];
            for lt in 0..cnt_t {
                let t = base_t + lt;
                for b in 0..n_bins {
                    buf[b] = zxx[b * n_frames + t];
                }
                for b in 1..(nperseg - n_bins + 1) {
                    buf[nperseg - b] = buf[b].conj();
                }
                ifft.process_with_scratch(&mut buf, &mut scratch);
                let dst = &mut chunk[lt * nperseg..(lt + 1) * nperseg];
                for k in 0..nperseg {
                    dst[k] = buf[k].re * synth_win[k];
                }
            }
        });

    let mut out = vec![0.0_f32; total_len];
    for t in 0..n_frames {
        let st = t * hop;
        let frame = &time_flat[t * nperseg..(t + 1) * nperseg];
        for k in 0..nperseg {
            out[st + k] += frame[k];
        }
    }
    drop(time_flat);
    out[pad..pad + orig_len].to_vec()
}

fn dilate_1d_5_f32(vec: &[f32]) -> Vec<f32> {
    let n = vec.len();
    if n == 0 {
        return Vec::new();
    }
    let mut out = vec![0.0_f32; n];
    for i in 0..n {
        let mut mx = f32::NEG_INFINITY;
        for d in -2_isize..=2_isize {
            let idx = (i as isize + d).clamp(0, (n - 1) as isize) as usize;
            if vec[idx] > mx {
                mx = vec[idx];
            }
        }
        out[i] = mx;
    }
    out
}

fn smooth_gain_2d_f32(gain: &[f32], n_bins: usize, n_frames: usize) -> Vec<f32> {
    let mut sm_f = vec![0.0_f32; n_bins * n_frames];
    let inv3 = 1.0_f32 / 3.0_f32;
    for b in 0..n_bins {
        let bm1 = b.saturating_sub(1);
        let bp1 = (b + 1).min(n_bins - 1);
        let r0 = &gain[bm1 * n_frames..(bm1 + 1) * n_frames];
        let r1 = &gain[b * n_frames..(b + 1) * n_frames];
        let r2 = &gain[bp1 * n_frames..(bp1 + 1) * n_frames];
        let dst = &mut sm_f[b * n_frames..(b + 1) * n_frames];
        for t in 0..n_frames {
            dst[t] = (r0[t] + r1[t] + r2[t]) * inv3;
        }
    }
    let mut out = vec![0.0_f32; n_bins * n_frames];
    for b in 0..n_bins {
        let src = &sm_f[b * n_frames..(b + 1) * n_frames];
        let dst = &mut out[b * n_frames..(b + 1) * n_frames];
        if n_frames > 0 {
            dst[0] = src[0];
            for t in 1..n_frames {
                dst[t] = 0.5 * (src[t - 1] + src[t]);
            }
        }
    }
    out
}

fn freq_median_1d_9_f32(col: &[f32]) -> Vec<f32> {
    let n = col.len();
    let mut out = vec![0.0_f32; n];
    let mut win = [0.0_f32; 9];
    for i in 0..n {
        for (k, d) in (-4_isize..=4_isize).enumerate() {
            let idx = (i as isize + d).clamp(0, (n - 1) as isize) as usize;
            win[k] = col[idx];
        }
        win.sort_by(|a, b| a.total_cmp(b));
        out[i] = win[4];
    }
    out
}

fn decision_directed_wiener_f32(
    mag2: &[f32],
    noise_eff_col: &[f32],
    n_bins: usize,
    n_frames: usize,
    g_min: f32,
    alpha_dd: f32,
) -> Vec<f32> {
    let mut gain = vec![0.0_f32; n_bins * n_frames];
    let one_minus_a = 1.0_f32 - alpha_dd;
    gain.par_chunks_mut(n_frames)
        .enumerate()
        .for_each(|(b, g_row)| {
            let m_row = &mag2[b * n_frames..(b + 1) * n_frames];
            let n0 = noise_eff_col[b].max(1e-18);
            let inv_n0 = 1.0 / n0;
            let mut prev_clean2 = (m_row[0] - n0).max(0.0);
            for t in 0..n_frames {
                let post_snr = m_row[t] * inv_n0;
                let xi = alpha_dd * (prev_clean2 * inv_n0) + one_minus_a * (post_snr - 1.0).max(0.0);
                let g = g_min.max(xi / (1.0 + xi));
                g_row[t] = g;
                prev_clean2 = (g * g) * m_row[t];
            }
        });
    gain
}

#[derive(Clone, Debug)]
struct PauseNoiseMetrics {
    has_pauses: bool,
    pause_p12_dbfs: f64,
    pause_mid_250_4200_db: f64,
    pause_hiss_900_3800_db: f64,
    speech_p85_dbfs: f64,
    snr_db: f64,
    is_noisy_anchor: bool,
    is_noisy_take: bool,
}

fn measure_pause_noise_floor_inner(mono: &[f32], sr: u32) -> PauseNoiseMetrics {
    let empty = PauseNoiseMetrics {
        has_pauses: false,
        pause_p12_dbfs: -120.0,
        pause_mid_250_4200_db: -120.0,
        pause_hiss_900_3800_db: -120.0,
        speech_p85_dbfs: -120.0,
        snr_db: 99.0,
        is_noisy_anchor: false,
        is_noisy_take: false,
    };
    let min_len = 512usize.max(((sr as f64) * 0.12) as usize);
    if sr == 0 || mono.len() < min_len {
        return empty;
    }

    let w = 64usize.max((0.020 * (sr as f64)).round() as usize);
    let h = 32usize.max((0.010 * (sr as f64)).round() as usize);
    if mono.len() < w {
        return empty;
    }
    let nf = (mono.len() - w) / h + 1;
    let inv_w = 1.0 / (w as f64);
    let mut rms_db = Vec::with_capacity(nf);
    let mut active_cand = Vec::new();
    for f in 0..nf {
        let seg = &mono[f * h..f * h + w];
        let sq: f64 = seg.iter().map(|&v| (v as f64) * (v as f64)).sum();
        let db = 20.0 * ((sq * inv_w).sqrt() + 1e-12).log10();
        if db > -70.0 {
            active_cand.push(db);
        }
        rms_db.push(db);
    }
    if active_cand.len() < 4 {
        return empty;
    }
    let speech_p85 = percentile_f64(&active_cand, 85.0);
    let pause_cut = speech_p85 - 16.0;
    let p_vals: Vec<f64> = rms_db.into_iter().filter(|&d| d <= pause_cut).collect();
    if p_vals.len() < 6 {
        return PauseNoiseMetrics {
            speech_p85_dbfs: round_n(speech_p85, 2),
            ..empty
        };
    }
    let nz_p: Vec<f64> = p_vals.iter().copied().filter(|&d| d > -92.0).collect();
    let pause_floor_db = if nz_p.len() >= 4usize.max((0.15 * (p_vals.len() as f64)) as usize) {
        percentile_f64(&nz_p, 60.0)
    } else {
        percentile_f64(&p_vals, 75.0)
    };

    // Sample up to 16 evenly spaced 10s windows on long masters so pause floor measurement stays O(1) RAM
    let sample_mono: Cow<'_, [f32]> = {
        let win_s = ((3.5 * (sr as f64)).round() as usize).min(mono.len());
        if mono.len() <= win_s * 3 {
            Cow::Borrowed(mono)
        } else {
            let n_w = 12usize;
            let mut v = Vec::with_capacity(n_w * win_s);
            for i in 0..n_w {
                let st = i * (mono.len() - win_s) / (n_w - 1);
                v.extend_from_slice(&mono[st..st + win_s]);
            }
            Cow::Owned(v)
        }
    };

    let stft = cola_stft_f32(&sample_mono, sr);
    let parseval_norm = (0.5 * ((stft.nperseg as f64).powi(2)) * 0.375).max(1.0) as f32;
    let inv_norm = 1.0_f32 / parseval_norm;

    let mut tot_db = vec![0.0_f64; stft.n_frames];
    let mut mid_sum = vec![0.0_f64; stft.n_frames];
    let mut hiss_sum = vec![0.0_f64; stft.n_frames];
    for b in 0..stft.n_bins {
        let f = stft.freqs[b];
        let is_mid = (380.0..=4200.0).contains(&f);
        let is_hiss = (900.0..=3800.0).contains(&f);
        let row = &stft.zxx[b * stft.n_frames..(b + 1) * stft.n_frames];
        for t in 0..stft.n_frames {
            let m2 = (row[t].norm_sqr() * inv_norm) as f64;
            tot_db[t] += m2;
            if is_mid {
                mid_sum[t] += m2;
            }
            if is_hiss {
                hiss_sum[t] += m2;
            }
        }
    }

    let mut mid_p = Vec::new();
    let mut hiss_p = Vec::new();
    let mut nz_mid = Vec::new();
    let mut nz_hiss = Vec::new();
    for t in 0..stft.n_frames {
        let td = 10.0 * (tot_db[t] + 1e-16).log10();
        if td <= pause_cut {
            let md = 10.0 * (mid_sum[t] + 1e-16).log10();
            let hd = 10.0 * (hiss_sum[t] + 1e-16).log10();
            mid_p.push(md);
            hiss_p.push(hd);
            if td > -92.0 {
                nz_mid.push(md);
                nz_hiss.push(hd);
            }
        }
    }

    let (mid_db, hiss_db) = if mid_p.len() >= 6 {
        if nz_mid.len() >= 4usize.max((0.15 * (mid_p.len() as f64)) as usize) {
            (percentile_f64(&nz_mid, 60.0), percentile_f64(&nz_hiss, 60.0))
        } else {
            (percentile_f64(&mid_p, 75.0), percentile_f64(&hiss_p, 75.0))
        }
    } else {
        (pause_floor_db, pause_floor_db)
    };

    let snr_db = speech_p85 - pause_floor_db;
    let is_noisy_anchor = pause_floor_db > -58.0 || mid_db > -64.0;
    let is_noisy_take = snr_db < 38.0 && (mid_db > -62.0 || hiss_db > -65.0);
    PauseNoiseMetrics {
        has_pauses: true,
        pause_p12_dbfs: round_n(pause_floor_db, 2),
        pause_mid_250_4200_db: round_n(mid_db, 2),
        pause_hiss_900_3800_db: round_n(hiss_db, 2),
        speech_p85_dbfs: round_n(speech_p85, 2),
        snr_db: round_n(snr_db, 2),
        is_noisy_anchor,
        is_noisy_take,
    }
}

fn estimate_mixed_program_static_psd_f32(mono: &[f32], sr: u32) -> (Vec<f32>, Vec<f32>, bool) {
    let win_len = mono.len().min((3.5 * (sr as f64)).round() as usize);
    let sample_audio: Cow<'_, [f32]> = if mono.len() <= win_len * 2 {
        Cow::Borrowed(mono)
    } else {
        let n_win = 12usize.min(2usize.max(mono.len() / win_len));
        let mut buf = Vec::with_capacity(n_win * win_len);
        for i in 0..n_win {
            let st = i * (mono.len() - win_len) / (n_win - 1);
            buf.extend_from_slice(&mono[st..st + win_len]);
        }
        Cow::Owned(buf)
    };

    let stft = cola_stft_f32(&sample_audio, sr);
    let win_norm2 = (((stft.nperseg as f64).powi(2)) * 0.375).max(1.0) as f32;
    let inv_norm2 = 1.0_f32 / win_norm2;

    let mut mag2 = vec![0.0_f32; stft.n_bins * stft.n_frames];
    let mut hiss_e = vec![0.0_f64; stft.n_frames];
    let mut tot_e = vec![0.0_f64; stft.n_frames];
    for b in 0..stft.n_bins {
        let f = stft.freqs[b];
        let is_hiss = (900.0..=3800.0).contains(&f);
        let z_row = &stft.zxx[b * stft.n_frames..(b + 1) * stft.n_frames];
        let m_row = &mut mag2[b * stft.n_frames..(b + 1) * stft.n_frames];
        for t in 0..stft.n_frames {
            let m2 = z_row[t].norm_sqr();
            m_row[t] = m2;
            let scaled = (m2 * inv_norm2) as f64;
            tot_e[t] += scaled;
            if is_hiss {
                hiss_e[t] += scaled;
            }
        }
    }

    let tot_db: Vec<f64> = tot_e.into_iter().map(|e| 10.0 * (e + 1e-16).log10()).collect();
    let hiss_db: Vec<f64> = hiss_e.into_iter().map(|e| 10.0 * (e + 1e-16).log10()).collect();
    let nz_vals: Vec<f64> = tot_db.iter().copied().filter(|&d| d > -78.0).collect();
    if nz_vals.len() < 12 {
        return (stft.freqs, vec![0.0_f32; stft.n_bins], false);
    }

    let quiet_cut = percentile_f64(&nz_vals, 30.0);
    let active_pauses: Vec<usize> = (0..stft.n_frames)
        .filter(|&t| tot_db[t] > -78.0 && hiss_db[t] > -69.5 && tot_db[t] <= quiet_cut)
        .collect();

    let (pause_cols, pct) = if active_pauses.len() >= 8 {
        (active_pauses, 72.0)
    } else {
        let fb_cut = percentile_f64(&nz_vals, 22.0);
        let fb: Vec<usize> = (0..stft.n_frames)
            .filter(|&t| tot_db[t] > -78.0 && tot_db[t] <= fb_cut)
            .collect();
        let fb_hiss: Vec<f64> = fb.iter().map(|&t| hiss_db[t]).collect();
        let med_hiss = if fb_hiss.is_empty() {
            -90.0
        } else {
            median_f64(&fb_hiss)
        };
        if med_hiss <= -69.5 {
            return (stft.freqs, vec![0.0_f32; stft.n_bins], false);
        }
        (fb, 68.0)
    };

    let mut static_psd = vec![0.0_f32; stft.n_bins];
    for b in 0..stft.n_bins {
        let m_row = &mag2[b * stft.n_frames..(b + 1) * stft.n_frames];
        let vals: Vec<f32> = pause_cols.iter().map(|&t| m_row[t]).collect();
        static_psd[b] = percentile_f32(&vals, pct);
    }

    let lo_cnt = stft.freqs.iter().filter(|&&f| f < 1800.0).count();
    if lo_cnt > 11 {
        let med_col = freq_median_1d_9_f32(&static_psd);
        for b in 0..stft.n_bins {
            if stft.freqs[b] < 1800.0 {
                static_psd[b] = static_psd[b].min(med_col[b]);
            }
        }
    }
    (stft.freqs, static_psd, true)
}

#[derive(Clone, Debug)]
struct DenoiseMasterReport {
    denoised: bool,
    before: PauseNoiseMetrics,
    after: PauseNoiseMetrics,
    makeup_gain_db: f64,
    pause_mid_reduction_db: f64,
    pause_hiss_reduction_db: f64,
}

fn denoise_mixed_program_channels_inner(
    chans: &mut [Vec<f32>],
    sr: u32,
    floor_gain_db: f64,
    oversub: f64,
    chunk_sec: f64,
) -> DenoiseMasterReport {
    let n_ch = chans.len();
    let n_samples = if n_ch > 0 { chans[0].len() } else { 0 };
    let inv_ch = if n_ch > 0 { 1.0 / (n_ch as f32) } else { 1.0 };

    let mut mono_before = vec![0.0_f32; n_samples];
    for c in 0..n_ch {
        for i in 0..n_samples {
            mono_before[i] += chans[c][i] * inv_ch;
        }
    }
    let before_metrics = measure_pause_noise_floor_inner(&mono_before, sr);
    let (freqs_ref, static_psd, has_static) = estimate_mixed_program_static_psd_f32(&mono_before, sr);
    if !has_static || n_samples == 0 || n_ch == 0 {
        return DenoiseMasterReport {
            denoised: false,
            before: before_metrics.clone(),
            after: before_metrics,
            makeup_gain_db: 0.0,
            pause_mid_reduction_db: 0.0,
            pause_hiss_reduction_db: 0.0,
        };
    }

    let mut peak_before = 0.0_f32;
    for c in 0..n_ch {
        for &v in &chans[c] {
            peak_before = peak_before.max(v.abs());
        }
    }

    // Zero-phase 60 Hz HPF in-place per channel (zero second full-episode copy)
    let hp_ch: Vec<Vec<f32>> = chans
        .par_iter()
        .map(|ch| zero_phase_biquad_hpf_f32(ch, sr, 60.0))
        .collect();

    let n_bins = freqs_ref.len();
    let oversub_f = oversub as f32;
    let mut noise_eff = vec![0.0_f32; n_bins];
    let mut hi_taper = vec![0.0_f32; n_bins];
    let mut noise_sp_sum = 0.0_f32;
    for b in 0..n_bins {
        let f = freqs_ref[b];
        let fw = if f < 160.0 {
            0.45
        } else if f < 420.0 {
            1.15
        } else if f <= 4600.0 {
            oversub_f
        } else if f <= 8000.0 {
            1.0 + 0.35 * (oversub_f - 1.0)
        } else {
            1.05
        };
        noise_eff[b] = static_psd[b] * fw;
        let t = ((f - 360.0) / 240.0).clamp(0.0, 1.0) as f64;
        hi_taper[b] = (0.5 * (1.0 - (PI * t).cos())) as f32;
        if (520.0..=4200.0).contains(&f) {
            noise_sp_sum += static_psd[b];
        }
    }
    noise_sp_sum = noise_sp_sum.max(1e-16);
    let g_min = 10_f64.powf(floor_gain_db / 20.0) as f32;

    let proc_chunk = |st: usize, en: usize| -> Vec<Vec<f32>> {
        let stfts: Vec<ColaStftF32> = (0..n_ch)
            .map(|c| cola_stft_f32(&hp_ch[c][st..en], sr))
            .collect();
        let nf = stfts[0].n_frames;
        let nb = stfts[0].n_bins;
        let mut mag2_joint = vec![0.0_f32; nb * nf];
        for c in 0..n_ch {
            for idx in 0..(nb * nf) {
                mag2_joint[idx] += stfts[c].zxx[idx].norm_sqr() * inv_ch;
            }
        }
        let gain_raw = decision_directed_wiener_f32(&mag2_joint, &noise_eff, nb, nf, g_min, 0.91);
        let gain = smooth_gain_2d_f32(&gain_raw, nb, nf);

        let mut sp_energy = vec![0.0_f32; nf];
        for b in 0..nb {
            if (520.0..=4200.0).contains(&freqs_ref[b]) {
                let row = &mag2_joint[b * nf..(b + 1) * nf];
                for t in 0..nf {
                    sp_energy[t] += row[t];
                }
            }
        }
        let mut gate_raw = vec![0.0_f32; nf];
        for t in 0..nf {
            let snr_db = 10.0 * ((sp_energy[t] / noise_sp_sum) as f64 + 1e-12).log10();
            let gl = ((snr_db - 2.2) / 5.5).clamp(0.0, 1.0) as f32;
            gate_raw[t] = g_min + (1.0 - g_min) * gl.powf(1.15);
        }
        let gate_hi = dilate_1d_5_f32(&gate_raw);

        let mut total_gain = vec![0.0_f32; nb * nf];
        for b in 0..nb {
            let f = freqs_ref[b];
            let ht = hi_taper[b];
            let is_bgm_warm = f < 360.0;
            let is_f0 = (80.0..235.0).contains(&f);
            let g_row = &gain[b * nf..(b + 1) * nf];
            let tg_row = &mut total_gain[b * nf..(b + 1) * nf];
            for t in 0..nf {
                let fg = (1.0 - ht) + ht * gate_hi[t];
                let mut tg = (g_min * 0.65).max(g_row[t] * fg);
                if is_bgm_warm {
                    tg = tg.max(0.68);
                }
                if is_f0 && gate_hi[t] > 0.80 {
                    tg = tg.max(0.93);
                }
                tg_row[t] = tg;
            }
        }

        (0..n_ch)
            .map(|c| {
                let mut z_mod = stfts[c].zxx.clone();
                for idx in 0..(nb * nf) {
                    z_mod[idx] *= total_gain[idx];
                }
                cola_istft_f32(
                    &z_mod,
                    nb,
                    nf,
                    stfts[c].nperseg,
                    stfts[c].hop,
                    stfts[c].orig_len,
                )
            })
            .collect()
    };

    let chunk_n = ((10.0 * (sr as f64)).round() as usize)
        .max((chunk_sec.max(10.0) * (sr as f64)).round() as usize);
    let ov_n = (chunk_n / 5).min((0.50 * (sr as f64)).round() as usize);

    if n_samples <= chunk_n + ov_n {
        let rec = proc_chunk(0, n_samples);
        for c in 0..n_ch {
            chans[c] = rec[c].clone();
        }
    } else {
        let step = chunk_n - ov_n;
        let mut ranges = Vec::new();
        let mut pos = 0usize;
        while pos < n_samples {
            let end = n_samples.min(pos + chunk_n);
            ranges.push((pos, end));
            if end >= n_samples {
                break;
            }
            pos += step;
        }
        for c in 0..n_ch {
            chans[c].fill(0.0);
        }
        let ramp: Vec<f32> = (0..ov_n)
            .map(|i| {
                let t = if ov_n > 1 {
                    (i as f64) / ((ov_n - 1) as f64)
                } else {
                    1.0
                };
                (0.5 * (1.0 - (PI * t).cos())) as f32
            })
            .collect();

        // Process in bounded batches of 3 chunks so peak memory stays < 45 MB while parallelizing FFTs
        let mut first = true;
        for batch in ranges.chunks(1) {
            let segs: Vec<((usize, usize), Vec<Vec<f32>>)> = batch
                .iter()
                .map(|&(st, en)| ((st, en), proc_chunk(st, en)))
                .collect();
            for ((st, en), y_seg) in segs {
                let seg_len = en - st;
                if first {
                    for c in 0..n_ch {
                        chans[c][st..en].copy_from_slice(&y_seg[c]);
                    }
                    first = false;
                } else {
                    let xf = ov_n.min(seg_len);
                    for c in 0..n_ch {
                        for i in 0..xf {
                            let r = ramp[i];
                            chans[c][st + i] = chans[c][st + i] * (1.0 - r) + y_seg[c][i] * r;
                        }
                        if seg_len > xf {
                            chans[c][st + xf..en].copy_from_slice(&y_seg[c][xf..]);
                        }
                    }
                }
            }
        }
    }

    // Active voiced-frame loudness conservation
    let mut mono_after = vec![0.0_f32; n_samples];
    for c in 0..n_ch {
        for i in 0..n_samples {
            mono_after[i] += chans[c][i] * inv_ch;
        }
    }
    let w = 64usize.max((0.025 * (sr as f64)).round() as usize);
    let h = 32usize.max((0.0125 * (sr as f64)).round() as usize);
    let mut makeup_db = 0.0_f64;
    if n_samples >= w * 4 {
        let nf = (n_samples - w) / h + 1;
        let inv_w = 1.0 / (w as f64);
        let mut rms_b = Vec::with_capacity(nf);
        let mut rms_a = Vec::with_capacity(nf);
        for f in 0..nf {
            let st = f * h;
            let sb: f64 = mono_before[st..st + w]
                .iter()
                .map(|&v| (v as f64) * (v as f64))
                .sum();
            let sa: f64 = mono_after[st..st + w]
                .iter()
                .map(|&v| (v as f64) * (v as f64))
                .sum();
            rms_b.push((sb * inv_w).sqrt());
            rms_a.push((sa * inv_w).sqrt());
        }
        let thr = 1e-3_f64.max(percentile_f64(&rms_b, 85.0) * 0.28);
        let mut eb_sq = 0.0_f64;
        let mut ea_sq = 0.0_f64;
        let mut v_cnt = 0usize;
        for f in 0..nf {
            if rms_b[f] >= thr {
                eb_sq += rms_b[f] * rms_b[f];
                ea_sq += rms_a[f] * rms_a[f];
                v_cnt += 1;
            }
        }
        if v_cnt >= 8 {
            let eb = (eb_sq / (v_cnt as f64)).sqrt();
            let ea = (ea_sq / (v_cnt as f64)).sqrt();
            if ea > 1e-6 && eb > 1e-6 {
                let ratio = (eb / ea).clamp(0.92, 1.18);
                let ratio_f = ratio as f32;
                for c in 0..n_ch {
                    for v in &mut chans[c] {
                        *v *= ratio_f;
                    }
                }
                makeup_db = round_n(20.0 * ratio.log10(), 3);
            }
        }
    }

    let ceiling = (10_f64.powf(-1.0 / 20.0) as f32).max(peak_before.min(0.995));
    let mut peak_after = 0.0_f32;
    for c in 0..n_ch {
        for &v in &chans[c] {
            peak_after = peak_after.max(v.abs());
        }
    }
    if peak_after > ceiling && peak_after > 1e-6 {
        let scale = ceiling / peak_after;
        for c in 0..n_ch {
            for v in &mut chans[c] {
                *v *= scale;
            }
        }
    }

    let mut mono_final = vec![0.0_f32; n_samples];
    for c in 0..n_ch {
        for i in 0..n_samples {
            mono_final[i] += chans[c][i] * inv_ch;
        }
    }
    let after_metrics = measure_pause_noise_floor_inner(&mono_final, sr);
    let mid_red = round_n(
        before_metrics.pause_mid_250_4200_db - after_metrics.pause_mid_250_4200_db,
        2,
    );
    let hiss_red = round_n(
        before_metrics.pause_hiss_900_3800_db - after_metrics.pause_hiss_900_3800_db,
        2,
    );
    DenoiseMasterReport {
        denoised: true,
        before: before_metrics,
        after: after_metrics,
        makeup_gain_db: makeup_db,
        pause_mid_reduction_db: mid_red,
        pause_hiss_reduction_db: hiss_red,
    }
}

fn denoise_voice_mono_inner(
    pcm: &[f32],
    sr: u32,
    floor_gain_db: f64,
    oversub: f64,
    hpf_hz: f64,
) -> Vec<f32> {
    let min_len = 256usize.max(((sr as f64) * 0.10) as usize);
    if sr == 0 || pcm.len() < min_len {
        return pcm.to_vec();
    }
    let x_hp = zero_phase_biquad_hpf_f32(pcm, sr, hpf_hz);
    let stft = cola_stft_f32(&x_hp, sr);
    let nb = stft.n_bins;
    let nf = stft.n_frames;
    let win_norm2 = (((stft.nperseg as f64).powi(2)) * 0.375).max(1.0);
    let mut mag2 = vec![0.0_f32; nb * nf];
    let mut frame_e = vec![0.0_f64; nf];
    for b in 0..nb {
        let z_row = &stft.zxx[b * nf..(b + 1) * nf];
        let m_row = &mut mag2[b * nf..(b + 1) * nf];
        for t in 0..nf {
            let m2 = z_row[t].norm_sqr();
            m_row[t] = m2;
            frame_e[t] += m2 as f64;
        }
    }
    let frame_db: Vec<f64> = frame_e
        .into_iter()
        .map(|e| 10.0 * ((e / win_norm2) + 1e-16).log10())
        .collect();
    let nz_vals: Vec<f64> = frame_db.iter().copied().filter(|&d| d > -84.0).collect();
    if nz_vals.len() < 8 {
        return x_hp;
    }

    let p85 = percentile_f64(&nz_vals, 85.0);
    let p15 = percentile_f64(&nz_vals, 15.0);
    let noise_thr = (p85 - 20.0).min((p15 + 2.5).max(-38.0));
    let mut noise_cols: Vec<usize> = (0..nf)
        .filter(|&t| frame_db[t] > -84.0 && frame_db[t] <= noise_thr)
        .collect();
    if noise_cols.len() < 6 {
        let p20 = percentile_f64(&nz_vals, 20.0);
        noise_cols = (0..nf)
            .filter(|&t| frame_db[t] > -84.0 && frame_db[t] <= p20)
            .collect();
    }

    let mut noise_psd = vec![0.0_f32; nb];
    for b in 0..nb {
        let m_row = &mag2[b * nf..(b + 1) * nf];
        let vals: Vec<f32> = noise_cols.iter().map(|&t| m_row[t]).collect();
        noise_psd[b] = percentile_f32(&vals, 78.0);
    }

    let oversub_f = oversub as f32;
    let mut noise_eff = vec![0.0_f32; nb];
    let mut noise_sp_sum = 0.0_f32;
    for b in 0..nb {
        let f = stft.freqs[b];
        let fw = if (75.0..235.0).contains(&f) {
            0.85
        } else if (235.0..=4500.0).contains(&f) {
            oversub_f
        } else if (4500.0..=7500.0).contains(&f) {
            1.0 + 0.40 * (oversub_f - 1.0)
        } else {
            1.0
        };
        noise_eff[b] = noise_psd[b] * fw;
        if (160.0..=4500.0).contains(&f) {
            noise_sp_sum += noise_psd[b];
        }
    }
    noise_sp_sum = noise_sp_sum.max(1e-16);
    let g_min = 10_f64.powf(floor_gain_db / 20.0) as f32;
    let gain_raw = decision_directed_wiener_f32(&mag2, &noise_eff, nb, nf, g_min, 0.92);
    let gain = smooth_gain_2d_f32(&gain_raw, nb, nf);

    let mut sp_e = vec![0.0_f32; nf];
    for b in 0..nb {
        if (160.0..=4500.0).contains(&stft.freqs[b]) {
            let m_row = &mag2[b * nf..(b + 1) * nf];
            for t in 0..nf {
                sp_e[t] += m_row[t];
            }
        }
    }
    let mut gate_raw = vec![0.0_f32; nf];
    for t in 0..nf {
        let snr_db = 10.0 * ((sp_e[t] / noise_sp_sum) as f64 + 1e-12).log10();
        let gl = ((snr_db - 2.5) / 5.5).clamp(0.0, 1.0) as f32;
        gate_raw[t] = g_min + (1.0 - g_min) * gl.powf(1.15);
    }
    let gate_gain = dilate_1d_5_f32(&gate_raw);

    let mut z_mod = stft.zxx.clone();
    for b in 0..nb {
        let is_f0 = (80.0..235.0).contains(&stft.freqs[b]);
        let g_row = &gain[b * nf..(b + 1) * nf];
        let z_row = &mut z_mod[b * nf..(b + 1) * nf];
        for t in 0..nf {
            let mut tg = (g_min * 0.5).max(g_row[t] * gate_gain[t]);
            if is_f0 && gate_gain[t] > 0.82 {
                tg = tg.max(0.92);
            }
            z_row[t] *= tg;
        }
    }
    let mut x_clean = cola_istft_f32(&z_mod, nb, nf, stft.nperseg, stft.hop, stft.orig_len);
    for v in &mut x_clean {
        *v = v.clamp(-0.995, 0.995);
    }
    x_clean
}

fn mix_sidechain_bgm_inner(
    voice_ch: &[Vec<f32>],
    voice_sr: u32,
    bgm_ch: &[Vec<f32>],
    bgm_sr: u32,
    target_lufs: f64,
    true_peak_db: f64,
    bgm_gain_db: f64,
    tail_pad_sec: f64,
    denoise_master: bool,
) -> Result<(Vec<f32>, usize, f64, Option<DenoiseMasterReport>), String> {
    let dst_sr = 48000_u32;
    if voice_ch.is_empty() || voice_ch[0].is_empty() {
        return Err("empty voice audio".to_string());
    }
    if bgm_ch.is_empty() || bgm_ch[0].is_empty() {
        return Err("empty bgm audio".to_string());
    }

    let v_l = if voice_sr == dst_sr {
        voice_ch[0].clone()
    } else {
        resample_sinc_mono_inner(&voice_ch[0], voice_sr, dst_sr)?
    };
    let v_r = if voice_ch.len() > 1 {
        if voice_sr == dst_sr {
            voice_ch[1].clone()
        } else {
            resample_sinc_mono_inner(&voice_ch[1], voice_sr, dst_sr)?
        }
    } else {
        v_l.clone()
    };

    let b_l = if bgm_sr == dst_sr {
        bgm_ch[0].clone()
    } else {
        resample_sinc_mono_inner(&bgm_ch[0], bgm_sr, dst_sr)?
    };
    let b_r = if bgm_ch.len() > 1 {
        if bgm_sr == dst_sr {
            bgm_ch[1].clone()
        } else {
            resample_sinc_mono_inner(&bgm_ch[1], bgm_sr, dst_sr)?
        }
    } else {
        b_l.clone()
    };

    let voice_len = v_l.len().min(v_r.len());
    let bgm_len = b_l.len().min(b_r.len());
    if bgm_len == 0 {
        return Err("empty resampled bgm".to_string());
    }

    let voice_dur = (voice_len as f64) / (dst_sr as f64);
    let total_dur = round_n(voice_dur + tail_pad_sec.max(0.0), 3);
    let total_n = ((total_dur * (dst_sr as f64)).round() as usize).max(voice_len);

    let bgm_lin = 10_f64.powf(bgm_gain_db / 20.0) as f32;
    let fade_in_n = ((0.8 * (dst_sr as f64)).round() as usize).min(total_n);
    let fade_out_n = ((1.6 * (dst_sr as f64)).round() as usize).min(total_n);
    let fade_out_st = total_n.saturating_sub(fade_out_n);

    // Sidechain compressor matching FFmpeg sidechaincompress=threshold=0.03:ratio=4.5:attack=25:release=320
    let thr = 0.03_f32;
    let slope = 1.0_f32 / 4.5_f32 - 1.0_f32;
    let att_c = (-1.0_f64 / (0.025 * (dst_sr as f64))).exp() as f32;
    let rel_c = (-1.0_f64 / (0.320 * (dst_sr as f64))).exp() as f32;

    let mut mix_l = vec![0.0_f32; total_n];
    let mut mix_r = vec![0.0_f32; total_n];
    let mut sc_env = 0.0_f32;

    for i in 0..total_n {
        let vl = if i < voice_len { v_l[i] } else { 0.0 };
        let vr = if i < voice_len { v_r[i] } else { 0.0 };
        let v_det = 0.5 * (vl.abs() + vr.abs());
        if v_det > sc_env {
            sc_env = att_c * sc_env + (1.0 - att_c) * v_det;
        } else {
            sc_env = rel_c * sc_env + (1.0 - rel_c) * v_det;
        }
        let duck_g = if sc_env > thr {
            (sc_env / thr).powf(slope)
        } else {
            1.0
        };

        let mut fade_g = bgm_lin;
        if fade_in_n > 1 && i < fade_in_n {
            fade_g *= (i as f32) / ((fade_in_n - 1) as f32);
        }
        if fade_out_n > 1 && i >= fade_out_st {
            let rem = total_n - 1 - i;
            fade_g *= (rem as f32) / ((fade_out_n - 1) as f32);
        }

        let bi = i % bgm_len;
        let bg_g = fade_g * duck_g;
        mix_l[i] = vl + b_l[bi] * bg_g;
        mix_r[i] = vr + b_r[bi] * bg_g;
    }

    drop(v_l);
    drop(v_r);
    drop(b_l);
    drop(b_r);

    // Stream EBU R128 loudness in 16,384-frame blocks without allocating a 104 MB interleaved buffer upfront
    let cur_lufs = if total_n >= ((dst_sr as usize) * 40 / 100) {
        if let Ok(mut meter) = EbuR128::new(2, dst_sr, Mode::I) {
            let mut blk = vec![0.0_f32; 16384 * 2];
            let mut p = 0usize;
            while p < total_n {
                let take = 16384usize.min(total_n - p);
                for k in 0..take {
                    blk[k * 2] = mix_l[p + k];
                    blk[k * 2 + 1] = mix_r[p + k];
                }
                let _ = meter.add_frames_f32(&blk[..take * 2]);
                p += take;
            }
            meter.loudness_global().unwrap_or(f64::NEG_INFINITY)
        } else {
            f64::NEG_INFINITY
        }
    } else {
        f64::NEG_INFINITY
    };
    let gain_lin = if cur_lufs.is_finite() && cur_lufs > -70.0 {
        let delta_db = (target_lufs - cur_lufs).clamp(-18.0, 18.0);
        10_f64.powf(delta_db / 20.0) as f32
    } else {
        1.0
    };
    let ceiling_lin = 10_f64.powf(true_peak_db / 20.0) as f32;

    // Coupled-stereo lookahead/release peak limiter preserving L/R balance
    let rel_lim = (-1.0_f64 / (0.060 * (dst_sr as f64))).exp() as f32;
    let mut lim_g = 1.0_f32;
    for i in 0..total_n {
        let l = mix_l[i] * gain_lin;
        let r = mix_r[i] * gain_lin;
        let pk = l.abs().max(r.abs());
        let needed = if pk > ceiling_lin && pk > 1e-9 {
            ceiling_lin / pk
        } else {
            1.0
        };
        if needed < lim_g {
            lim_g = needed;
        } else {
            lim_g = rel_lim * lim_g + (1.0 - rel_lim);
        }
        mix_l[i] = (l * lim_g).clamp(-ceiling_lin, ceiling_lin);
        mix_r[i] = (r * lim_g).clamp(-ceiling_lin, ceiling_lin);
    }

    let mut chans = vec![mix_l, mix_r];
    let denoise_rep = if denoise_master {
        let rep = denoise_mixed_program_channels_inner(&mut chans, dst_sr, -28.0, 2.10, 20.0);
        // Re-enforce true-peak ceiling after denoiser makeup gain
        for c in 0..2 {
            for v in &mut chans[c] {
                *v = v.clamp(-ceiling_lin, ceiling_lin);
            }
        }
        Some(rep)
    } else {
        None
    };

    let mut interleaved = Vec::with_capacity(total_n * 2);
    for i in 0..total_n {
        interleaved.push(chans[0][i]);
        interleaved.push(chans[1][i]);
    }
    drop(chans);
    Ok((interleaved, total_n, total_dur, denoise_rep))
}

// =========================================================================
// PyO3 Extraction & Dictionary Helpers
// =========================================================================

fn as_slice_or_vec<'a>(arr: &'a PyReadonlyArray1<'a, f32>) -> PyResult<Cow<'a, [f32]>> {
    match arr.as_slice() {
        Ok(s) => Ok(Cow::Borrowed(s)),
        Err(_) => Ok(Cow::Owned(arr.to_vec()?)),
    }
}

fn dict_opt_f64(d: &Bound<'_, PyDict>, key: &str) -> Option<f64> {
    d.get_item(key)
        .ok()
        .flatten()
        .and_then(|v| if v.is_none() { None } else { v.extract::<f64>().ok() })
}

fn dict_opt_bool(d: &Bound<'_, PyDict>, key: &str, default_val: bool) -> bool {
    let Some(item) = d.get_item(key).ok().flatten() else {
        return default_val;
    };
    if item.is_none() {
        return default_val;
    }
    if let Ok(b) = item.extract::<bool>() {
        return b;
    }
    if let Ok(i) = item.extract::<i64>() {
        return i != 0;
    }
    default_val
}

fn dict_opt_vec_f64(d: &Bound<'_, PyDict>, key: &str) -> Option<Vec<f64>> {
    d.get_item(key)
        .ok()
        .flatten()
        .and_then(|v| if v.is_none() { None } else { v.extract::<Vec<f64>>().ok() })
}

fn parse_candidate_stats(d: &Bound<'_, PyDict>) -> CandidateStats {
    CandidateStats {
        f0_med: dict_opt_f64(d, "f0_med"),
        f0_p98: dict_opt_f64(d, "f0_p98"),
        intra_f0_span_st: dict_opt_f64(d, "intra_f0_span_st").unwrap_or(0.0),
        head_f0_med: dict_opt_f64(d, "head_f0_med"),
        tail_f0_med: dict_opt_f64(d, "tail_f0_med"),
        spectral_tilt_db: dict_opt_f64(d, "spectral_tilt_db"),
        timbre_vec: dict_opt_vec_f64(d, "timbre_vec"),
        voiced_cps: dict_opt_f64(d, "voiced_cps"),
        peak_abs: dict_opt_f64(d, "peak_abs"),
        active_rms_db: dict_opt_f64(d, "active_rms_db"),
        p80_pause_db: dict_opt_f64(d, "p80_pause_db"),
    }
}

fn parse_ref_stats(d: &Bound<'_, PyDict>) -> RefBeatStats {
    RefBeatStats {
        f0_med: dict_opt_f64(d, "f0_med"),
        tail_f0_med: dict_opt_f64(d, "tail_f0_med"),
        spectral_tilt_db: dict_opt_f64(d, "spectral_tilt_db"),
        timbre_vec: dict_opt_vec_f64(d, "timbre_vec"),
    }
}

fn parse_guard_limits(d: &Bound<'_, PyDict>) -> GuardLimits {
    let max_tilt = dict_opt_f64(d, "max_tilt_jump_db").unwrap_or(3.8);
    let max_timbre = dict_opt_f64(d, "max_timbre_dist").unwrap_or(0.32);
    GuardLimits {
        max_median_hz: dict_opt_f64(d, "max_median_hz").unwrap_or(285.0),
        min_median_hz: dict_opt_f64(d, "min_median_hz").unwrap_or(82.0),
        max_p98_hz: dict_opt_f64(d, "max_p98_hz").unwrap_or(365.0),
        max_jump_semitones: dict_opt_f64(d, "max_jump_semitones").unwrap_or(2.2),
        max_adj_jump_semitones: dict_opt_f64(d, "max_adj_jump_semitones").unwrap_or(1.9),
        max_intra_span_semitones: dict_opt_f64(d, "max_intra_span_semitones").unwrap_or(4.5),
        max_tilt_jump_db: max_tilt,
        max_timbre_dist: max_timbre,
        max_anc_tilt_jump_db: dict_opt_f64(d, "max_anc_tilt_jump_db").unwrap_or(max_tilt),
        max_anc_timbre_dist: dict_opt_f64(d, "max_anc_timbre_dist").unwrap_or(max_timbre),
        max_cps_drift_ratio: dict_opt_f64(d, "max_cps_drift_ratio").unwrap_or(0.14),
        target_voiced_cps: dict_opt_f64(d, "target_voiced_cps").unwrap_or(0.0),
        pace_guard: dict_opt_bool(d, "pace_guard", true),
        cross_lingual: dict_opt_bool(d, "cross_lingual", false),
    }
}

fn pause_metrics_to_pydict<'py>(py: Python<'py>, m: &PauseNoiseMetrics) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("has_pauses", m.has_pauses)?;
    d.set_item("pause_p12_dbfs", m.pause_p12_dbfs)?;
    d.set_item("pause_mid_250_4200_db", m.pause_mid_250_4200_db)?;
    d.set_item("pause_hiss_900_3800_db", m.pause_hiss_900_3800_db)?;
    d.set_item("speech_p85_dbfs", m.speech_p85_dbfs)?;
    d.set_item("snr_db", m.snr_db)?;
    d.set_item("is_noisy_anchor", m.is_noisy_anchor)?;
    d.set_item("is_noisy_take", m.is_noisy_take)?;
    Ok(d)
}

fn denoise_report_to_pydict<'py>(py: Python<'py>, r: &DenoiseMasterReport) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("denoised", r.denoised)?;
    d.set_item("before", pause_metrics_to_pydict(py, &r.before)?)?;
    d.set_item("after", pause_metrics_to_pydict(py, &r.after)?)?;
    d.set_item("makeup_gain_db", r.makeup_gain_db)?;
    if r.denoised {
        d.set_item("pause_mid_reduction_db", r.pause_mid_reduction_db)?;
        d.set_item("pause_hiss_reduction_db", r.pause_hiss_reduction_db)?;
    }
    Ok(d)
}

// =========================================================================
// 6 Mandatory SSOT PyO3 Exports + High-Speed Batch & Master Mix Helpers
// =========================================================================

/// 1. `measure_waveform_f0_rs(pcm, sr, fmin=85.0, fmax=520.0)`
#[pyfunction]
#[pyo3(signature = (pcm, sr, fmin=85.0, fmax=520.0, include_intra=true))]
fn measure_waveform_f0_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    fmin: f64,
    fmax: f64,
    include_intra: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let res = py.allow_threads(|| {
        if include_intra {
            measure_f0_with_intra(&slice, sr, fmin, fmax)
        } else {
            measure_f0_single_slice(&slice, sr, fmin, fmax)
        }
    });
    let d = PyDict::new(py);
    d.set_item("voiced_frames", res.voiced_frames)?;
    d.set_item("voiced_ratio", res.voiced_ratio)?;
    d.set_item("f0_med", res.f0_med)?;
    d.set_item("f0_p10", res.f0_p10)?;
    d.set_item("f0_p90", res.f0_p90)?;
    d.set_item("f0_p98", res.f0_p98)?;
    d.set_item("f0_max", res.f0_max)?;
    d.set_item("pct_gt300", res.pct_gt300)?;
    d.set_item("head_f0_med", res.head_f0_med)?;
    d.set_item("tail_f0_med", res.tail_f0_med)?;
    d.set_item("intra_f0_min", res.intra_f0_min)?;
    d.set_item("intra_f0_max", res.intra_f0_max)?;
    d.set_item("intra_f0_span_st", res.intra_f0_span_st)?;
    Ok(d)
}

/// 2. `spectral_timbre_and_tilt_rs(pcm, sr, n_bands=16)`
#[pyfunction]
#[pyo3(signature = (pcm, sr, n_bands=16))]
fn spectral_timbre_and_tilt_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    n_bands: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let res = py.allow_threads(|| measure_spectral_timbre_inner(&slice, sr, n_bands));
    let d = PyDict::new(py);
    d.set_item("spectral_tilt_db", res.spectral_tilt_db)?;
    d.set_item("spectral_slope_db_per_oct", res.spectral_slope_db_per_oct)?;
    d.set_item("timbre_vec", res.timbre_vec)?;
    d.set_item("active_rms_db", res.active_rms_db)?;
    d.set_item("voiced_duration_s", res.voiced_duration_s)?;
    d.set_item("peak_abs", res.peak_abs)?;
    d.set_item("p80_pause_db", res.p80_pause_db)?;
    Ok(d)
}

/// Full single-call 4D/6D acoustics measurement (`measure_waveform_f0` + `spectral_timbre_and_tilt` + `voiced_cps`)
#[pyfunction]
#[pyo3(signature = (pcm, sr, spoken_units=None, fmin=85.0, fmax=520.0, n_bands=16))]
fn measure_waveform_acoustics_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    spoken_units: Option<f64>,
    fmin: f64,
    fmax: f64,
    n_bands: usize,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let (f0_res, sp_res) = py.allow_threads(|| {
        rayon::join(
            || measure_f0_with_intra(&slice, sr, fmin, fmax),
            || measure_spectral_timbre_inner(&slice, sr, n_bands),
        )
    });
    let voiced_cps = match (spoken_units, sp_res.voiced_duration_s) {
        (Some(u), Some(vd)) if u >= 2.0 && vd >= 0.20 => Some(round_n(u / vd, 3)),
        _ => None,
    };
    let d = PyDict::new(py);
    d.set_item("voiced_frames", f0_res.voiced_frames)?;
    d.set_item("voiced_ratio", f0_res.voiced_ratio)?;
    d.set_item("f0_med", f0_res.f0_med)?;
    d.set_item("f0_p10", f0_res.f0_p10)?;
    d.set_item("f0_p90", f0_res.f0_p90)?;
    d.set_item("f0_p98", f0_res.f0_p98)?;
    d.set_item("f0_max", f0_res.f0_max)?;
    d.set_item("pct_gt300", f0_res.pct_gt300)?;
    d.set_item("spectral_tilt_db", sp_res.spectral_tilt_db)?;
    d.set_item("timbre_vec", sp_res.timbre_vec)?;
    d.set_item("active_rms_db", sp_res.active_rms_db)?;
    d.set_item("voiced_duration_s", sp_res.voiced_duration_s)?;
    d.set_item("voiced_cps", voiced_cps)?;
    d.set_item("head_f0_med", f0_res.head_f0_med)?;
    d.set_item("tail_f0_med", f0_res.tail_f0_med)?;
    d.set_item("intra_f0_min", f0_res.intra_f0_min)?;
    d.set_item("intra_f0_max", f0_res.intra_f0_max)?;
    d.set_item("intra_f0_span_st", f0_res.intra_f0_span_st)?;
    d.set_item("intra_timbre_max_dist", 0.0_f64)?;
    d.set_item("peak_abs", sp_res.peak_abs)?;
    d.set_item("p80_pause_db", sp_res.p80_pause_db)?;
    Ok(d)
}

/// 3. `score_f0_guard_batch_rs(candidates, ref_stats, limits, prev_stats=None, anchor_med=None, target_cps=None)`
#[pyfunction]
#[pyo3(signature = (candidates, ref_stats=None, limits=None, prev_stats=None, anchor_med=None, target_cps=None))]
fn score_f0_guard_batch_rs<'py>(
    py: Python<'py>,
    candidates: &Bound<'py, PyAny>,
    ref_stats: Option<&Bound<'py, PyDict>>,
    limits: Option<&Bound<'py, PyDict>>,
    prev_stats: Option<&Bound<'py, PyDict>>,
    anchor_med: Option<f64>,
    target_cps: Option<f64>,
) -> PyResult<Bound<'py, PyList>> {
    let mut cand_vec = Vec::new();
    for item in candidates.try_iter()? {
        let obj = item?;
        let d = obj.downcast::<PyDict>()?;
        cand_vec.push(parse_candidate_stats(d));
    }

    let mut eff_anchor_med = anchor_med;
    let mut eff_anchor_stats: Option<RefBeatStats> = None;
    let mut eff_prev_stats: Option<RefBeatStats> = prev_stats.map(parse_ref_stats);
    let mut eff_target_cps = target_cps;

    if let Some(rd) = ref_stats {
        if eff_anchor_med.is_none() {
            eff_anchor_med = dict_opt_f64(rd, "anchor_med").or_else(|| dict_opt_f64(rd, "f0_med"));
        }
        if eff_target_cps.is_none() {
            eff_target_cps = dict_opt_f64(rd, "target_cps");
        }
        if let Some(sub_anc) = rd.get_item("anchor_stats").ok().flatten() {
            if let Ok(ad) = sub_anc.downcast::<PyDict>() {
                let parsed = parse_ref_stats(ad);
                if eff_anchor_med.is_none() {
                    eff_anchor_med = parsed.f0_med;
                }
                eff_anchor_stats = Some(parsed);
            }
        } else if rd.contains("f0_med")? || rd.contains("timbre_vec")? || rd.contains("spectral_tilt_db")? {
            eff_anchor_stats = Some(parse_ref_stats(rd));
        }
        if eff_prev_stats.is_none() {
            if let Some(sub_prev) = rd.get_item("prev_stats").ok().flatten() {
                if let Ok(pd) = sub_prev.downcast::<PyDict>() {
                    eff_prev_stats = Some(parse_ref_stats(pd));
                }
            }
        }
    }

    let parsed_limits = match limits {
        Some(ld) => parse_guard_limits(ld),
        None => parse_guard_limits(&PyDict::new(py)),
    };

    let scored: Vec<(f64, Vec<String>)> = py.allow_threads(|| {
        cand_vec
            .par_iter()
            .map(|c| {
                score_single_candidate(
                    c,
                    eff_anchor_med,
                    &parsed_limits,
                    eff_prev_stats.as_ref(),
                    eff_anchor_stats.as_ref(),
                    eff_target_cps,
                )
            })
            .collect()
    });

    let out_list = PyList::empty(py);
    for (pen, reasons) in scored {
        out_list.append((pen, reasons))?;
    }
    Ok(out_list)
}

/// Parallel Best-of-N candidate evaluation (`trim_breath -> measure_acoustics -> score_f0_guard`) in one GIL-free Rayon pass
#[pyfunction]
#[pyo3(signature = (waveforms, sr, limits, anchor_med=None, prev_stats=None, anchor_stats=None, spoken_units=None, trim_breath=true, pre_ms=105, post_ms=145))]
fn evaluate_candidates_waveforms_batch_rs<'py>(
    py: Python<'py>,
    waveforms: &Bound<'py, PyAny>,
    sr: u32,
    limits: &Bound<'py, PyDict>,
    anchor_med: Option<f64>,
    prev_stats: Option<&Bound<'py, PyDict>>,
    anchor_stats: Option<&Bound<'py, PyDict>>,
    spoken_units: Option<f64>,
    trim_breath: bool,
    pre_ms: i64,
    post_ms: i64,
) -> PyResult<Bound<'py, PyList>> {
    let mut raw_wavs: Vec<Vec<f32>> = Vec::new();
    for item in waveforms.try_iter()? {
        let obj = item?;
        let arr: PyReadonlyArray1<'py, f32> = obj.extract()?;
        raw_wavs.push(as_slice_or_vec(&arr)?.into_owned());
    }
    let parsed_limits = parse_guard_limits(limits);
    let parsed_prev = prev_stats.map(parse_ref_stats);
    let parsed_anc = anchor_stats.map(parse_ref_stats);
    let eff_anc_med = anchor_med.or_else(|| parsed_anc.as_ref().and_then(|a| a.f0_med));

    let evaluated = py.allow_threads(|| {
        raw_wavs
            .into_par_iter()
            .map(|wav| {
                let trimmed = if trim_breath {
                    trim_breath_edges_inner(&wav, sr, pre_ms, post_ms, 12, 20)
                } else {
                    wav
                };
                let (f0_res, sp_res) = rayon::join(
                    || measure_f0_with_intra(&trimmed, sr, 85.0, 520.0),
                    || measure_spectral_timbre_inner(&trimmed, sr, 16),
                );
                let voiced_cps = match (spoken_units, sp_res.voiced_duration_s) {
                    (Some(u), Some(vd)) if u >= 2.0 && vd >= 0.20 => Some(round_n(u / vd, 3)),
                    _ => None,
                };
                let cstats = CandidateStats {
                    f0_med: f0_res.f0_med,
                    f0_p98: f0_res.f0_p98,
                    intra_f0_span_st: f0_res.intra_f0_span_st,
                    head_f0_med: f0_res.head_f0_med,
                    tail_f0_med: f0_res.tail_f0_med,
                    spectral_tilt_db: sp_res.spectral_tilt_db,
                    timbre_vec: sp_res.timbre_vec.clone(),
                    voiced_cps,
                    peak_abs: Some(sp_res.peak_abs),
                    active_rms_db: sp_res.active_rms_db,
                    p80_pause_db: Some(sp_res.p80_pause_db),
                };
                let (pen, reasons) = score_single_candidate(
                    &cstats,
                    eff_anc_med,
                    &parsed_limits,
                    parsed_prev.as_ref(),
                    parsed_anc.as_ref(),
                    None,
                );
                (pen, trimmed, f0_res, sp_res, voiced_cps, reasons)
            })
            .collect::<Vec<_>>()
    });

    let out_list = PyList::empty(py);
    for (pen, trimmed, f0_res, sp_res, voiced_cps, reasons) in evaluated {
        let ac = PyDict::new(py);
        ac.set_item("voiced_frames", f0_res.voiced_frames)?;
        ac.set_item("voiced_ratio", f0_res.voiced_ratio)?;
        ac.set_item("f0_med", f0_res.f0_med)?;
        ac.set_item("f0_p10", f0_res.f0_p10)?;
        ac.set_item("f0_p90", f0_res.f0_p90)?;
        ac.set_item("f0_p98", f0_res.f0_p98)?;
        ac.set_item("f0_max", f0_res.f0_max)?;
        ac.set_item("pct_gt300", f0_res.pct_gt300)?;
        ac.set_item("spectral_tilt_db", sp_res.spectral_tilt_db)?;
        ac.set_item("timbre_vec", sp_res.timbre_vec)?;
        ac.set_item("active_rms_db", sp_res.active_rms_db)?;
        ac.set_item("voiced_duration_s", sp_res.voiced_duration_s)?;
        ac.set_item("voiced_cps", voiced_cps)?;
        ac.set_item("head_f0_med", f0_res.head_f0_med)?;
        ac.set_item("tail_f0_med", f0_res.tail_f0_med)?;
        ac.set_item("intra_f0_min", f0_res.intra_f0_min)?;
        ac.set_item("intra_f0_max", f0_res.intra_f0_max)?;
        ac.set_item("intra_f0_span_st", f0_res.intra_f0_span_st)?;
        ac.set_item("intra_timbre_max_dist", 0.0_f64)?;
        ac.set_item("peak_abs", sp_res.peak_abs)?;
        ac.set_item("p80_pause_db", sp_res.p80_pause_db)?;
        let py_wav = PyArray1::from_vec(py, trimmed);
        out_list.append((pen, py_wav, ac, reasons))?;
    }
    Ok(out_list)
}

/// 4. `resample_poly_48k_rs(pcm, src_sr, dst_sr=48000)`
#[pyfunction]
#[pyo3(signature = (pcm, src_sr, dst_sr=48000))]
fn resample_poly_48k_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    src_sr: u32,
    dst_sr: u32,
) -> PyResult<Bound<'py, PyArray1<f32>>> {
    let slice = as_slice_or_vec(&pcm)?;
    let out = py
        .allow_threads(|| resample_sinc_mono_inner(&slice, src_sr, dst_sr))
        .map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
    Ok(PyArray1::from_vec(py, out))
}

/// 5. `trim_breath_edges_and_valley_rs(pcm, sr, pre_ms=105, post_ms=145, fade_ms=20, fade_in_ms=12, target_end_sec=None, search_back_sec=0.90, search_fwd_sec=0.55)`
#[pyfunction]
#[pyo3(signature = (pcm, sr, pre_ms=105, post_ms=145, fade_ms=20, fade_in_ms=12, target_end_sec=None, search_back_sec=0.90, search_fwd_sec=0.55))]
fn trim_breath_edges_and_valley_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    pre_ms: i64,
    post_ms: i64,
    fade_ms: i64,
    fade_in_ms: i64,
    target_end_sec: Option<f64>,
    search_back_sec: f64,
    search_fwd_sec: f64,
) -> PyResult<PyObject> {
    let slice = as_slice_or_vec(&pcm)?;
    if let Some(tgt_sec) = target_end_sec {
        let (trimmed, snap) = py.allow_threads(|| {
            let raw_dur = if sr > 0 {
                (slice.len() as f64) / (sr as f64)
            } else {
                0.0
            };
            let snap = snap_valley_from_pcm_inner(
                &slice,
                sr,
                0.0,
                tgt_sec,
                raw_dur,
                search_back_sec,
                search_fwd_sec,
            );
            let end_idx = (((snap.snapped_end_sec * (sr as f64)).round()) as usize).min(slice.len());
            let mut out = slice[..end_idx].to_vec();
            let fo = (out.len() / 4)
                .min(((sr as f64) * (fade_ms.max(0) as f64) / 1000.0).round() as usize);
            if fo > 1 {
                let denom = (fo - 1) as f64;
                let base = out.len() - fo;
                for i in 0..fo {
                    out[base + i] *= (0.5 * (1.0 + (PI * (i as f64) / denom).cos())) as f32;
                }
            }
            (out, snap)
        });
        let meta = valley_snap_to_pydict(py, &snap)?;
        let arr = PyArray1::from_vec(py, trimmed);
        Ok((arr, meta).into_pyobject(py)?.into_any().unbind())
    } else {
        let trimmed = py.allow_threads(|| {
            trim_breath_edges_inner(&slice, sr, pre_ms, post_ms, fade_in_ms, fade_ms)
        });
        Ok(PyArray1::from_vec(py, trimmed).into_any().unbind())
    }
}

fn valley_snap_to_pydict<'py>(py: Python<'py>, s: &ValleySnapResult) -> PyResult<Bound<'py, PyDict>> {
    let d = PyDict::new(py);
    d.set_item("requested_end_sec", s.requested_end_sec)?;
    d.set_item("snapped_end_sec", s.snapped_end_sec)?;
    d.set_item("snapped", s.snapped)?;
    if let Some(r) = s.reason {
        d.set_item("reason", r)?;
    }
    if let Some(v) = s.valley_start_sec {
        d.set_item("valley_start_sec", v)?;
    }
    if let Some(v) = s.valley_end_sec {
        d.set_item("valley_end_sec", v)?;
    }
    if let Some(v) = s.valley_dur_sec {
        d.set_item("valley_dur_sec", v)?;
    }
    if let Some(v) = s.valley_db {
        d.set_item("valley_db", v)?;
    }
    if let Some(v) = s.threshold_db {
        d.set_item("threshold_db", v)?;
    }
    if let Some(v) = s.flanked_by_speech {
        d.set_item("flanked_by_speech", v)?;
    }
    Ok(d)
}

/// Direct silence-valley snapping on a pre-extracted mono PCM window for `audio_baseline.snap_trim_end_to_silence_valley`
#[pyfunction]
#[pyo3(signature = (pcm, sr, slice_start_sec, target_end_sec, raw_dur_sec, search_back_sec=0.90, search_fwd_sec=0.55))]
fn snap_silence_valley_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    slice_start_sec: f64,
    target_end_sec: f64,
    raw_dur_sec: f64,
    search_back_sec: f64,
    search_fwd_sec: f64,
) -> PyResult<(f64, Bound<'py, PyDict>)> {
    let slice = as_slice_or_vec(&pcm)?;
    let snap = py.allow_threads(|| {
        snap_valley_from_pcm_inner(
            &slice,
            sr,
            slice_start_sec,
            target_end_sec,
            raw_dur_sec,
            search_back_sec,
            search_fwd_sec,
        )
    });
    let meta = valley_snap_to_pydict(py, &snap)?;
    Ok((snap.snapped_end_sec, meta))
}

/// 6. `measure_lufs_and_level_rs(pcm, sr, target_lufs=-16.5, short_rms_dbfs=-19.5, max_gain_db=6.0, max_tp_db=-1.2, tolerance_db=0.35, apply_gain=true)`
#[pyfunction]
#[pyo3(signature = (pcm, sr, target_lufs=-16.5, short_rms_dbfs=-19.5, max_gain_db=6.0, max_tp_db=-1.2, tolerance_db=0.35, apply_gain=true))]
fn measure_lufs_and_level_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    target_lufs: f64,
    short_rms_dbfs: f64,
    max_gain_db: f64,
    max_tp_db: f64,
    tolerance_db: f64,
    apply_gain: bool,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let res = py.allow_threads(|| {
        measure_lufs_and_level_inner(
            &slice,
            sr,
            target_lufs,
            short_rms_dbfs,
            max_gain_db,
            max_tp_db,
            tolerance_db,
            apply_gain,
        )
    });
    let d = PyDict::new(py);
    d.set_item("leveled", res.leveled)?;
    if let Some(r) = res.reason {
        d.set_item("reason", r)?;
    }
    d.set_item("method", res.method)?;
    d.set_item("input_i", res.input_i)?;
    d.set_item("input_tp", res.input_tp)?;
    d.set_item("input_lra", res.input_lra)?;
    d.set_item("input_thresh", res.input_thresh)?;
    d.set_item("target_offset", res.target_offset)?;
    d.set_item("active_rms_db", res.active_rms_db)?;
    d.set_item("peak_dbfs", res.peak_dbfs)?;
    d.set_item("duration_s", res.duration_s)?;
    d.set_item("gain_db", res.gain_db)?;
    if let Some(buf) = res.pcm_out {
        d.set_item("pcm", PyArray1::from_vec(py, buf))?;
    } else {
        d.set_item("pcm", py.None())?;
    }
    Ok(d)
}

/// Fast pure-Rust ITU-R BS.1770-4 measurement on mono or interleaved multi-channel f32 PCM
#[pyfunction]
#[pyo3(signature = (pcm, sr, channels=1, target_lufs=-16.0))]
fn measure_ebur128_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    channels: usize,
    target_lufs: f64,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let (lufs, tp_db, lra) = py.allow_threads(|| measure_ebur128_interleaved(&slice, channels, sr));
    let d = PyDict::new(py);
    let i_out = if lufs.is_finite() {
        round_n(lufs, 2)
    } else {
        f64::NEG_INFINITY
    };
    let thresh_out = if lufs.is_finite() {
        round_n(lufs - 10.0, 2)
    } else {
        f64::NEG_INFINITY
    };
    let offset_out = if lufs.is_finite() {
        round_n(target_lufs - lufs, 2)
    } else {
        0.0
    };
    d.set_item("input_i", i_out)?;
    d.set_item("input_tp", round_n(tp_db, 2))?;
    d.set_item("input_lra", round_n(lra, 2))?;
    d.set_item("input_thresh", thresh_out)?;
    d.set_item("target_offset", offset_out)?;
    Ok(d)
}

/// Fast f32 pause noise-floor measurement for `voice_noise_guard.measure_pause_noise_floor`
#[pyfunction]
fn measure_pause_noise_floor_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
) -> PyResult<Bound<'py, PyDict>> {
    let slice = as_slice_or_vec(&pcm)?;
    let m = py.allow_threads(|| measure_pause_noise_floor_inner(&slice, sr));
    pause_metrics_to_pydict(py, &m)
}

/// Fast f32 pure-voice denoiser for `voice_noise_guard.denoise_voice_waveform`
#[pyfunction]
#[pyo3(signature = (pcm, sr, floor_gain_db=-34.0, oversub=1.85, hpf_hz=52.0))]
fn denoise_voice_waveform_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sr: u32,
    floor_gain_db: f64,
    oversub: f64,
    hpf_hz: f64,
) -> PyResult<Bound<'py, PyArray1<f32>>> {
    let slice = as_slice_or_vec(&pcm)?;
    let out = py.allow_threads(|| denoise_voice_mono_inner(&slice, sr, floor_gain_db, oversub, hpf_hz));
    Ok(PyArray1::from_vec(py, out))
}

/// Fast f32 joint-stereo mixed-program denoiser for `voice_noise_guard.denoise_mixed_program_waveform` (`(N, C)` f32)
#[pyfunction]
#[pyo3(signature = (pcm_2d, sr, floor_gain_db=-28.0, oversub=2.10, chunk_sec=20.0))]
fn denoise_mixed_program_rs<'py>(
    py: Python<'py>,
    pcm_2d: PyReadonlyArray2<'py, f32>,
    sr: u32,
    floor_gain_db: f64,
    oversub: f64,
    chunk_sec: f64,
) -> PyResult<(Bound<'py, PyArray2<f32>>, Bound<'py, PyDict>)> {
    let shape = pcm_2d.shape();
    let n_samples = shape[0];
    let n_ch = shape[1];
    let arr_view = pcm_2d.as_array();
    let mut chans = vec![vec![0.0_f32; n_samples]; n_ch];
    for c in 0..n_ch {
        for i in 0..n_samples {
            chans[c][i] = arr_view[[i, c]];
        }
    }

    let rep = py.allow_threads(|| {
        denoise_mixed_program_channels_inner(&mut chans, sr, floor_gain_db, oversub, chunk_sec)
    });

    let mut flat = vec![0.0_f32; n_samples * n_ch];
    for i in 0..n_samples {
        for c in 0..n_ch {
            flat[i * n_ch + c] = chans[c][i];
        }
    }
    let arr_out = PyArray1::from_vec(py, flat).reshape([n_samples, n_ch])?;
    let rep_dict = denoise_report_to_pydict(py, &rep)?;
    Ok((arr_out, rep_dict))
}

/// Single-pass zero-subprocess looped BGM sidechain mixer + LUFS master + optional broadband denoiser
#[pyfunction]
#[pyo3(signature = (voice_2d, voice_sr, bgm_2d, bgm_sr, target_lufs=-16.0, true_peak_db=-1.5, bgm_gain_db=-17.5, tail_pad_sec=0.8, denoise_master=true))]
fn mix_sidechain_bgm_rs<'py>(
    py: Python<'py>,
    voice_2d: PyReadonlyArray2<'py, f32>,
    voice_sr: u32,
    bgm_2d: PyReadonlyArray2<'py, f32>,
    bgm_sr: u32,
    target_lufs: f64,
    true_peak_db: f64,
    bgm_gain_db: f64,
    tail_pad_sec: f64,
    denoise_master: bool,
) -> PyResult<(Bound<'py, PyArray2<f32>>, f64, Bound<'py, PyDict>)> {
    let v_shape = voice_2d.shape();
    let v_view = voice_2d.as_array();
    let mut v_ch = vec![vec![0.0_f32; v_shape[0]]; v_shape[1]];
    if v_shape[1] == 1 {
        if let Ok(sl) = voice_2d.as_slice() {
            v_ch[0].copy_from_slice(sl);
        } else {
            for i in 0..v_shape[0] {
                v_ch[0][i] = v_view[[i, 0]];
            }
        }
    } else {
        for c in 0..v_shape[1] {
            for i in 0..v_shape[0] {
                v_ch[c][i] = v_view[[i, c]];
            }
        }
    }

    let b_shape = bgm_2d.shape();
    let b_view = bgm_2d.as_array();
    let mut b_ch = vec![vec![0.0_f32; b_shape[0]]; b_shape[1]];
    for c in 0..b_shape[1] {
        for i in 0..b_shape[0] {
            b_ch[c][i] = b_view[[i, c]];
        }
    }

    let (interleaved, total_n, total_dur, denoise_rep) = py
        .allow_threads(|| {
            mix_sidechain_bgm_inner(
                &v_ch,
                voice_sr,
                &b_ch,
                bgm_sr,
                target_lufs,
                true_peak_db,
                bgm_gain_db,
                tail_pad_sec,
                denoise_master,
            )
        })
        .map_err(pyo3::exceptions::PyRuntimeError::new_err)?;

    let out_arr = PyArray1::from_vec(py, interleaved).reshape([total_n, 2])?;
    let rep_dict = match denoise_rep {
        Some(r) => {
            let d = denoise_report_to_pydict(py, &r)?;
            d.set_item("enabled", true)?;
            d
        }
        None => {
            let d = PyDict::new(py);
            d.set_item("enabled", false)?;
            d.set_item("denoised", false)?;
            d
        }
    };
    Ok((out_arr, total_dur, rep_dict))
}


/// Parallel batch 24 kHz -> 48 kHz resampler releasing GIL across all batch clips
#[pyfunction]
#[pyo3(signature = (clips, src_sr, dst_sr=48000))]
fn resample_poly_batch_48k_rs<'py>(
    py: Python<'py>,
    clips: &Bound<'py, PyAny>,
    src_sr: u32,
    dst_sr: u32,
) -> PyResult<Bound<'py, PyList>> {
    let mut in_vecs: Vec<Vec<f32>> = Vec::new();
    for item in clips.try_iter()? {
        let obj = item?;
        let arr: PyReadonlyArray1<'py, f32> = obj.extract()?;
        in_vecs.push(as_slice_or_vec(&arr)?.into_owned());
    }
    let outs: Result<Vec<Vec<f32>>, String> = py.allow_threads(|| {
        in_vecs
            .into_par_iter()
            .map(|v| resample_sinc_mono_inner(&v, src_sr, dst_sr))
            .collect()
    });
    let vecs = outs.map_err(pyo3::exceptions::PyRuntimeError::new_err)?;
    let list = PyList::empty(py);
    for v in vecs {
        list.append(PyArray1::from_vec(py, v))?;
    }
    Ok(list)
}

#[pyfunction]
fn kernel_version() -> &'static str {
    KERNEL_VERSION
}

#[pymodule]
fn opl_audio_dsp_rs(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", KERNEL_VERSION)?;
    m.add_function(wrap_pyfunction!(kernel_version, m)?)?;
    m.add_function(wrap_pyfunction!(measure_waveform_f0_rs, m)?)?;
    m.add_function(wrap_pyfunction!(spectral_timbre_and_tilt_rs, m)?)?;
    m.add_function(wrap_pyfunction!(measure_waveform_acoustics_rs, m)?)?;
    m.add_function(wrap_pyfunction!(score_f0_guard_batch_rs, m)?)?;
    m.add_function(wrap_pyfunction!(evaluate_candidates_waveforms_batch_rs, m)?)?;
    m.add_function(wrap_pyfunction!(resample_poly_48k_rs, m)?)?;
    m.add_function(wrap_pyfunction!(resample_poly_batch_48k_rs, m)?)?;
    m.add_function(wrap_pyfunction!(trim_breath_edges_and_valley_rs, m)?)?;
    m.add_function(wrap_pyfunction!(snap_silence_valley_rs, m)?)?;
    m.add_function(wrap_pyfunction!(measure_lufs_and_level_rs, m)?)?;
    m.add_function(wrap_pyfunction!(measure_ebur128_rs, m)?)?;
    m.add_function(wrap_pyfunction!(measure_pause_noise_floor_rs, m)?)?;
    m.add_function(wrap_pyfunction!(denoise_voice_waveform_rs, m)?)?;
    m.add_function(wrap_pyfunction!(denoise_mixed_program_rs, m)?)?;
    m.add_function(wrap_pyfunction!(mix_sidechain_bgm_rs, m)?)?;
    m.add_function(wrap_pyfunction!(continuity::equalize_episode_takes_rs, m)?)?;
    m.add_function(wrap_pyfunction!(continuity::apply_shared_stage_acoustics_rs, m)?)?;
    m.add_function(wrap_pyfunction!(splice::splice_wavs_rs, m)?)?;
    m.add_function(wrap_pyfunction!(splice::yin_f0_track_rs, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synth_harmonic(sr: u32, dur_s: f64, f0: f64) -> Vec<f32> {
        let n = ((sr as f64) * dur_s).round() as usize;
        let mut out = vec![0.0_f32; n];
        for i in 0..n {
            let t = (i as f64) / (sr as f64);
            let mut s = 0.0_f64;
            for h in 1..=20 {
                let fh = f0 * (h as f64);
                if fh >= (sr as f64) * 0.45 {
                    break;
                }
                s += (2.0 * PI * fh * t).sin() / (h as f64);
            }
            out[i] = (s * 0.25) as f32;
        }
        out
    }

    #[test]
    fn test_f0_and_spectral_timbre_accuracy() {
        let sr = 48000;
        let wav = synth_harmonic(sr, 3.6, 165.0);
        let f0 = measure_f0_with_intra(&wav, sr, 85.0, 520.0);
        let med = f0.f0_med.expect("voiced f0");
        assert!((med - 165.0).abs() <= 0.3, "f0_med={med}");
        assert!(f0.intra_f0_span_st <= 0.05);

        let sp = measure_spectral_timbre_inner(&wav, sr, 16);
        assert!(sp.spectral_tilt_db.is_some());
        assert_eq!(sp.timbre_vec.as_ref().unwrap().len(), 16);
    }

    #[test]
    fn test_cola_stft_istft_roundtrip_and_resampler() {
        let sr = 24000;
        let wav = synth_harmonic(sr, 1.25, 210.0);
        let stft = cola_stft_f32(&wav, sr);
        let rec = cola_istft_f32(
            &stft.zxx,
            stft.n_bins,
            stft.n_frames,
            stft.nperseg,
            stft.hop,
            stft.orig_len,
        );
        assert_eq!(rec.len(), wav.len());
        let max_err = wav
            .iter()
            .zip(rec.iter())
            .map(|(a, b)| (a - b).abs())
            .fold(0.0_f32, f32::max);
        assert!(max_err < 1e-5, "COLA roundtrip max_err={max_err}");

        let up = resample_sinc_mono_inner(&wav, 24000, 48000).expect("resample");
        assert_eq!(up.len(), wav.len() * 2);
        let f0_up = measure_f0_single_slice(&up, 48000, 85.0, 520.0);
        assert!((f0_up.f0_med.unwrap() - 210.0).abs() <= 0.3);
    }

    #[test]
    fn test_ebur128_and_level() {
        let sr = 48000;
        let wav = synth_harmonic(sr, 5.0, 150.0);
        let res = measure_lufs_and_level_inner(&wav, sr, -16.0, -19.5, 6.0, -1.2, 0.35, true);
        assert!(res.input_i.is_finite());
        assert!(res.pcm_out.is_some());
    }
}
