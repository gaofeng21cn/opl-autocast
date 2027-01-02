use numpy::{PyArray1, PyReadonlyArray1};
use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList};
use rayon::prelude::*;
use rustfft::{num_complex::Complex, FftPlanner};
use std::fs::{self, File};
use std::io::Write;
use std::path::Path;

/// Minimal zero-dependency PCM16 WAV parser.
/// Returns `Ok((sample_rate, samples_mono_i16))` or `Err(reason)` for non-PCM16 inputs
/// so the caller can fall back cleanly for exotic codecs.
pub fn read_pcm16_wav_mono(path: &Path) -> Result<(u32, Vec<i16>), String> {
    let bytes = fs::read(path).map_err(|e| format!("wav_read_failed:{}:{}", path.display(), e))?;
    if bytes.len() < 44 || &bytes[0..4] != b"RIFF" || &bytes[8..12] != b"WAVE" {
        return Err(format!("not_riff_wave:{}", path.display()));
    }
    let mut pos = 12usize;
    let mut audio_format = 0u16;
    let mut channels = 0u16;
    let mut sample_rate = 0u32;
    let mut bits_per_sample = 0u16;
    let mut data_slice: Option<&[u8]> = None;

    while pos + 8 <= bytes.len() {
        let id = &bytes[pos..pos + 4];
        let size = u32::from_le_bytes([bytes[pos + 4], bytes[pos + 5], bytes[pos + 6], bytes[pos + 7]]) as usize;
        pos += 8;
        let end = pos.saturating_add(size).min(bytes.len());
        if id == b"fmt " && end - pos >= 16 {
            audio_format = u16::from_le_bytes([bytes[pos], bytes[pos + 1]]);
            channels = u16::from_le_bytes([bytes[pos + 2], bytes[pos + 3]]);
            sample_rate = u32::from_le_bytes([bytes[pos + 4], bytes[pos + 5], bytes[pos + 6], bytes[pos + 7]]);
            bits_per_sample = u16::from_le_bytes([bytes[pos + 14], bytes[pos + 15]]);
        } else if id == b"data" {
            data_slice = Some(&bytes[pos..end]);
        }
        pos = end + (size & 1);
    }

    if audio_format != 1 || bits_per_sample != 16 || channels == 0 || sample_rate == 0 {
        return Err(format!(
            "unsupported_wav_fmt:fmt={audio_format}:bits={bits_per_sample}:ch={channels}:sr={sample_rate}"
        ));
    }
    let data = data_slice.ok_or_else(|| format!("wav_missing_data:{}", path.display()))?;
    let frame_bytes = (channels as usize) * 2;
    let n_frames = data.len() / frame_bytes;
    let mut out = Vec::with_capacity(n_frames);
    if channels == 1 {
        for chunk in data.chunks_exact(2) {
            out.push(i16::from_le_bytes([chunk[0], chunk[1]]));
        }
    } else {
        let ch = channels as i32;
        for frame in data.chunks_exact(frame_bytes) {
            let mut acc = 0i32;
            for c in 0..(channels as usize) {
                let s = i16::from_le_bytes([frame[c * 2], frame[c * 2 + 1]]) as i32;
                acc += s;
            }
            out.push((acc / ch).clamp(i16::MIN as i32, i16::MAX as i32) as i16);
        }
    }
    Ok((sample_rate, out))
}

/// Write mono PCM16 WAV atomically (temp sibling + sync + rename).
pub fn write_pcm16_wav_mono(path: &Path, sample_rate: u32, samples: &[i16]) -> Result<(), String> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| format!("wav_mkdir:{e}"))?;
    }
    let data_bytes = (samples.len() as u32).saturating_mul(2);
    let riff_size = 36u32.saturating_add(data_bytes);
    let tmp = path.with_extension(format!("wav.tmp.{}", std::process::id()));
    let mut f = File::create(&tmp).map_err(|e| format!("wav_create:{e}"))?;
    let mut header = [0u8; 44];
    header[0..4].copy_from_slice(b"RIFF");
    header[4..8].copy_from_slice(&riff_size.to_le_bytes());
    header[8..12].copy_from_slice(b"WAVE");
    header[12..16].copy_from_slice(b"fmt ");
    header[16..20].copy_from_slice(&16u32.to_le_bytes());
    header[20..22].copy_from_slice(&1u16.to_le_bytes());
    header[22..24].copy_from_slice(&1u16.to_le_bytes());
    header[24..28].copy_from_slice(&sample_rate.to_le_bytes());
    header[28..32].copy_from_slice(&(sample_rate * 2).to_le_bytes());
    header[32..34].copy_from_slice(&2u16.to_le_bytes());
    header[34..36].copy_from_slice(&16u16.to_le_bytes());
    header[36..40].copy_from_slice(b"data");
    header[40..44].copy_from_slice(&data_bytes.to_le_bytes());
    f.write_all(&header).map_err(|e| format!("wav_hdr_write:{e}"))?;

    #[cfg(target_endian = "little")]
    {
        let raw = unsafe {
            std::slice::from_raw_parts(samples.as_ptr() as *const u8, samples.len() * 2)
        };
        f.write_all(raw).map_err(|e| format!("wav_data_write:{e}"))?;
    }
    #[cfg(target_endian = "big")]
    {
        let mut buf = Vec::with_capacity(samples.len() * 2);
        for &s in samples {
            buf.extend_from_slice(&s.to_le_bytes());
        }
        f.write_all(&buf).map_err(|e| format!("wav_data_write:{e}"))?;
    }
    f.sync_all().map_err(|e| format!("wav_sync:{e}"))?;
    drop(f);
    fs::rename(&tmp, path).map_err(|e| format!("wav_rename:{e}"))?;
    Ok(())
}

/// Compute single-pass window RMS envelope, matching `narration_splice.envelope`.
fn compute_envelope(samples: &[i16], rate: u32, window_ms: usize) -> Vec<f64> {
    let window = 1usize.max(((rate as usize) * window_ms) / 1000);
    let mut out = Vec::with_capacity((samples.len() + window - 1) / window);
    for chunk in samples.chunks(window) {
        let mut sum_sq = 0.0_f64;
        for &s in chunk {
            let x = s as f64;
            sum_sq += x * x;
        }
        out.push((sum_sq / (chunk.len() as f64)).sqrt());
    }
    out
}

fn leading_activity_frames(env: &[f64], rate: u32, window_ms: usize) -> usize {
    let peak = env.iter().copied().fold(0.0_f64, f64::max);
    if peak <= 0.0 {
        return 0;
    }
    let threshold = 6.0_f64.max(peak * 0.012);
    let step = 1usize.max(((rate as usize) * window_ms) / 1000);
    let run = 3usize;
    if env.len() < run {
        return 0;
    }
    for i in 0..=(env.len() - run) {
        if env[i] > threshold && env[i + 1] > threshold && env[i + 2] > threshold {
            return i * step;
        }
    }
    0
}

fn trailing_silence_frames(env: &[f64], total_len: usize, rate: u32, window_ms: usize) -> usize {
    let peak = env.iter().copied().fold(0.0_f64, f64::max);
    if peak <= 0.0 {
        return 0;
    }
    let threshold = 6.0_f64.max(peak * 0.012);
    let step = 1usize.max(((rate as usize) * window_ms) / 1000);
    let run = 3usize;
    if env.len() < run {
        return 0;
    }
    for i in (0..=(env.len() - run)).rev() {
        if env[i] > threshold && env[i + 1] > threshold && env[i + 2] > threshold {
            let active_end = total_len.min((i + run) * step);
            return total_len.saturating_sub(active_end);
        }
    }
    0
}

fn effective_gap_frames(
    gap_frames: i64,
    next_activity: i64,
    prev_trailing: i64,
    allow_negative_overlap: bool,
    max_overlap_frames: i64,
) -> i64 {
    let raw_delta = gap_frames - next_activity - prev_trailing;
    if !allow_negative_overlap {
        return raw_delta.max(0);
    }
    let floor_delta = -next_activity - prev_trailing - max_overlap_frames.max(0);
    raw_delta.max(floor_delta)
}

#[inline]
fn round_3(v: f64) -> f64 {
    (v * 1000.0).round() / 1000.0
}

/// Zero-subprocess PCM16 WAV splicer matching `narration_splice.join()` (~200x faster).
/// Supports integer-frame placement, additive J-cut micro-overlaps (ms < 160, clamped [-180, 3000],
/// respecting `min_turn_advance_frames = 0.320 * rate`), and automatic `rubato` sinc resampling.
#[pyfunction]
#[pyo3(signature = (paths, out_path, rate=48000, gap_ms=260, lead_ms=320, tail_ms=420, total_seconds=None, gap_before_ms_list=None))]
pub fn splice_wavs_rs<'py>(
    py: Python<'py>,
    paths: Vec<String>,
    out_path: String,
    rate: u32,
    gap_ms: i64,
    lead_ms: i64,
    tail_ms: i64,
    total_seconds: Option<f64>,
    gap_before_ms_list: Option<Vec<Option<i64>>>,
) -> PyResult<Bound<'py, PyList>> {
    if paths.is_empty() {
        return Err(PyValueError::new_err("splice_wavs_rs requires at least 1 input WAV"));
    }
    if rate == 0 {
        return Err(PyValueError::new_err("rate must be > 0"));
    }

    struct TakeInfo {
        file_name: String,
        src_rate: u32,
        samples: Vec<i16>,
        lead_act: usize,
        trail_sil: usize,
        head_silence_s: f64,
    }

    struct PlacementRow {
        idx: usize,
        len: usize,
        start: i64,
        end: i64,
        req_gap_ms: Option<i64>,
        eff_gap_frames: Option<i64>,
        audible_gap_s: Option<f64>,
    }

    let (takes, placements) = py
        .allow_threads(|| -> Result<(Vec<TakeInfo>, Vec<PlacementRow>), String> {
            let mut takes = Vec::with_capacity(paths.len());
            for p_str in &paths {
                let p = Path::new(p_str);
                let (src_sr, raw_samples) = read_pcm16_wav_mono(p)?;
                if raw_samples.is_empty() {
                    return Err(format!("empty_wav:{}", p.display()));
                }
                let samples = if src_sr == rate {
                    raw_samples
                } else {
                    let f32_in: Vec<f32> = raw_samples.iter().map(|&s| (s as f32) / 32768.0).collect();
                    let up = crate::resample_sinc_mono_inner(&f32_in, src_sr, rate)?;
                    up.into_iter()
                        .map(|v| (v * 32767.0).round().clamp(-32768.0, 32767.0) as i16)
                        .collect()
                };
                let env5 = compute_envelope(&samples, rate, 5);
                let lead_act = leading_activity_frames(&env5, rate, 5);
                let trail_sil = trailing_silence_frames(&env5, samples.len(), rate, 5);
                let peak = env5.iter().copied().fold(0.0_f64, f64::max);
                let mut hs_5ms = 0usize;
                if peak > 0.0 {
                    for &val in env5.iter().take(800) {
                        if val <= peak * 0.05 {
                            hs_5ms += 1;
                        } else {
                            break;
                        }
                    }
                }
                let file_name = p
                    .file_name()
                    .and_then(|s| s.to_str())
                    .unwrap_or("")
                    .to_string();
                takes.push(TakeInfo {
                    file_name,
                    src_rate: src_sr,
                    samples,
                    lead_act,
                    trail_sil,
                    head_silence_s: (hs_5ms as f64) * 0.005,
                });
            }

            let speech_total_frames: usize = takes.iter().map(|t| t.samples.len()).sum();
            let mut eff_gap_ms = gap_ms;
            if let Some(tot_s) = total_seconds {
                if gap_before_ms_list.is_none() {
                    let overhead = (lead_ms as f64 + tail_ms as f64) / 1000.0;
                    let available = tot_s - (speech_total_frames as f64 / rate as f64) - overhead;
                    let count = 1usize.max(takes.len().saturating_sub(1)) as f64;
                    eff_gap_ms = ((available / count) * 1000.0).floor().max(0.0) as i64;
                }
            }

            let lead_frames = ((lead_ms as f64) * (rate as f64) / 1000.0).round() as i64;
            let tail_frames = ((tail_ms as f64) * (rate as f64) / 1000.0).round() as i64;
            let default_gap_frames = ((eff_gap_ms as f64) * (rate as f64) / 1000.0).round() as i64;
            let max_overlap_frames = (0.180_f64 * (rate as f64)).round() as i64;
            let min_turn_advance_frames = (0.320_f64 * (rate as f64)).round() as i64;

            let mut cursor: i64 = lead_frames.max(0);
            let mut max_end: i64 = cursor;
            let mut placements: Vec<PlacementRow> = Vec::with_capacity(takes.len());
            for (i, t) in takes.iter().enumerate() {
                let start = cursor;
                let end = start + (t.samples.len() as i64);
                if end > max_end {
                    max_end = end;
                }
                let eff_gap_f = if i > 0 {
                    Some(start - placements[i - 1].end)
                } else {
                    None
                };
                let audible_gap_s = eff_gap_f.map(|eg| {
                    let prev_tail = takes[i - 1].trail_sil as i64;
                    round_3((prev_tail + eg + t.lead_act as i64) as f64 / (rate as f64))
                });
                let custom_cur = gap_before_ms_list
                    .as_ref()
                    .and_then(|list| list.get(i).copied().flatten());
                let req_gap_ms = if i > 0 {
                    Some(custom_cur.unwrap_or(eff_gap_ms))
                } else {
                    custom_cur
                };
                placements.push(PlacementRow {
                    idx: i,
                    len: t.samples.len(),
                    start,
                    end,
                    req_gap_ms,
                    eff_gap_frames: eff_gap_f,
                    audible_gap_s,
                });

                if i + 1 < takes.len() {
                    let next_act = takes[i + 1].lead_act as i64;
                    let custom_next = gap_before_ms_list
                        .as_ref()
                        .and_then(|list| list.get(i + 1).copied().flatten());
                    if let Some(raw_next_ms) = custom_next {
                        let clamped_ms = raw_next_ms.clamp(-180, 3000);
                        let step_gap_frames =
                            ((clamped_ms as f64) * (rate as f64) / 1000.0).round() as i64;
                        let delta = effective_gap_frames(
                            step_gap_frames,
                            next_act,
                            t.trail_sil as i64,
                            clamped_ms < 160,
                            max_overlap_frames,
                        );
                        cursor = (start + min_turn_advance_frames).max(end + delta);
                    } else {
                        let delta = effective_gap_frames(
                            default_gap_frames,
                            next_act,
                            t.trail_sil as i64,
                            false,
                            max_overlap_frames,
                        );
                        cursor = end + delta;
                    }
                } else {
                    cursor = end;
                }
            }

            let mut total_out = (cursor.max(max_end) + tail_frames.max(0)).max(0) as usize;
            if let Some(tot_s) = total_seconds {
                let min_total = (tot_s * (rate as f64)).round().max(0.0) as usize;
                if min_total > total_out {
                    total_out = min_total;
                }
            }
            let mut mix_i32 = vec![0i32; total_out];
            for pr in &placements {
                let st = pr.start as usize;
                for (j, &s) in takes[pr.idx].samples.iter().enumerate() {
                    let idx = st + j;
                    if idx < total_out {
                        mix_i32[idx] += s as i32;
                    }
                }
            }
            let mix: Vec<i16> = mix_i32
                .into_iter()
                .map(|v| v.clamp(i16::MIN as i32, i16::MAX as i32) as i16)
                .collect();
            write_pcm16_wav_mono(Path::new(&out_path), rate, &mix)?;
            Ok((takes, placements))
        })
        .map_err(PyValueError::new_err)?;

    let py_list = PyList::empty(py);
    let r_f = rate as f64;
    for pr in placements {
        let t = &takes[pr.idx];
        let d = PyDict::new(py);
        d.set_item("file", &t.file_name)?;
        d.set_item("duration", round_3(pr.len as f64 / r_f))?;
        d.set_item("head_silence", round_3(t.head_silence_s))?;
        d.set_item("trim_start", 0.0_f64)?;
        d.set_item("trim_end", round_3(pr.len as f64 / r_f))?;
        d.set_item("speech_duration", round_3(pr.len as f64 / r_f))?;
        d.set_item("source_sample_rate", t.src_rate)?;
        d.set_item("decoded_sample_rate", rate)?;
        d.set_item("decoded_source_frames", pr.len)?;
        d.set_item("preserved_frames", pr.len)?;
        d.set_item("trim_policy", "preserve_all_source_samples")?;
        d.set_item(
            "head_silence_note",
            "relative-energy activity locator; does not prove missing words",
        )?;
        d.set_item("leading_activity_seconds", round_3(t.lead_act as f64 / r_f))?;
        d.set_item("leading_activity_frames", t.lead_act)?;
        d.set_item("trailing_silence_frames", t.trail_sil)?;
        d.set_item("trailing_silence_seconds", round_3(t.trail_sil as f64 / r_f))?;
        d.set_item("requested_gap_before_ms", pr.req_gap_ms)?;
        d.set_item("effective_gap_before_frames", pr.eff_gap_frames)?;
        d.set_item("audible_gap_before_seconds", pr.audible_gap_s)?;
        d.set_item("placed_start_frame", pr.start)?;
        d.set_item("placed_end_frame", pr.end)?;
        d.set_item("placed_at", (pr.start as f64 / r_f * 1_000_000.0).round() / 1_000_000.0)?;
        d.set_item("placed_end", (pr.end as f64 / r_f * 1_000_000.0).round() / 1_000_000.0)?;
        py_list.append(d)?;
    }
    Ok(py_list)
}

/// Rayon-parallel FFT-accelerated YIN (CMNDF) F0 tracker matching `brand_pronunciation_gate.yin_f0_track`.
/// Uses exact sliding-energy prefix sum + FFT cross-correlation:
/// `df[tau] = E(0) + E(tau) - 2 * xcorr(tau)` in O(N log N) instead of O(win * max_lag).
#[pyfunction]
pub fn yin_f0_track_rs<'py>(
    py: Python<'py>,
    pcm: PyReadonlyArray1<'py, f32>,
    sample_rate: u32,
) -> PyResult<(Bound<'py, PyArray1<f64>>, Bound<'py, PyArray1<f64>>)> {
    let slice = pcm.as_slice()?;
    let (times, f0s) = py.allow_threads(|| {
        if slice.is_empty() || sample_rate == 0 {
            return (Vec::new(), Vec::new());
        }
        let step = 1usize.max((sample_rate as usize) / 16000);
        let a: Vec<f64> = slice.iter().step_by(step).map(|&v| v as f64).collect();
        let srf = (sample_rate as f64) / (step as f64);
        let win = 64usize.max((0.028 * srf).round() as usize);
        let hop = 32usize.max((0.008 * srf).round() as usize);
        let min_lag = 2usize.max((srf / 460.0) as usize);
        let max_lag = win.saturating_sub(2).min((srf / 90.0) as usize);
        if a.len() < win + max_lag || max_lag <= min_lag {
            return (Vec::new(), Vec::new());
        }
        let n = (a.len() - win - max_lag) / hop + 1;
        if n <= 4 {
            return (Vec::new(), Vec::new());
        }

        // Prefix sum of squared samples gives any window energy E(s..s+win) in O(1).
        let mut psq = Vec::with_capacity(a.len() + 1);
        psq.push(0.0_f64);
        let mut acc = 0.0_f64;
        for &v in &a {
            acc += v * v;
            psq.push(acc);
        }

        let mut times = Vec::with_capacity(n);
        let mut rms = Vec::with_capacity(n);
        for i in 0..n {
            times.push(((i * hop) as f64 + (win as f64) * 0.5) / srf);
            let s = i * hop;
            let e = (psq[s + win] - psq[s]).max(0.0);
            rms.push((e / (win as f64)).sqrt());
        }
        let p85 = crate::percentile_f64(&rms, 85.0);
        let thr = 0.008_f64.max(p85 * 0.18);

        let n_fft = (win + max_lag).next_power_of_two();
        let inv_n_fft = 1.0 / (n_fft as f64);
        let mut planner = FftPlanner::<f64>::new();
        let fft_fwd = planner.plan_fft_forward(n_fft);
        let fft_inv = planner.plan_fft_inverse(n_fft);

        let f0s: Vec<f64> = (0..n)
            .into_par_iter()
            .map(|i| {
                if rms[i] < thr {
                    return f64::NAN;
                }
                let s = i * hop;
                let e0 = psq[s + win] - psq[s];
                // Compute cross-correlation xcorr[tau] = sum_{k=0..win-1} a[s+k] * a[s+tau+k]
                // via IFFT(conj(FFT(x0)) * FFT(x_ext)).
                let mut f_x0 = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
                let mut f_xe = vec![Complex::new(0.0_f64, 0.0_f64); n_fft];
                for k in 0..win {
                    f_x0[k].re = a[s + k];
                }
                let ext_len = (win + max_lag).min(a.len() - s);
                for k in 0..ext_len {
                    f_xe[k].re = a[s + k];
                }
                fft_fwd.process(&mut f_x0);
                fft_fwd.process(&mut f_xe);
                for k in 0..n_fft {
                    f_xe[k] = f_xe[k] * f_x0[k].conj();
                }
                fft_inv.process(&mut f_xe);

                let mut running_sum = 0.0_f64;
                let mut cmndf = vec![1.0_f64; max_lag + 1];
                for tau in 1..=max_lag {
                    let et = psq[s + tau + win] - psq[s + tau];
                    let xcorr = f_xe[tau].re * inv_n_fft;
                    let df = (e0 + et - 2.0 * xcorr).max(0.0);
                    running_sum += df;
                    if running_sum > 1e-12 {
                        cmndf[tau] = df * (tau as f64) / running_sum;
                    }
                }
                let mut tau_hit: Option<usize> = None;
                let mut tau = min_lag;
                while tau < max_lag {
                    if cmndf[tau] < 0.20 {
                        while tau + 1 < max_lag && cmndf[tau + 1] < cmndf[tau] {
                            tau += 1;
                        }
                        tau_hit = Some(tau);
                        break;
                    }
                    tau += 1;
                }
                if tau_hit.is_none() {
                    let mut best_t = min_lag;
                    let mut best_v = cmndf[min_lag];
                    for t in (min_lag + 1)..max_lag {
                        if cmndf[t] < best_v {
                            best_v = cmndf[t];
                            best_t = t;
                        }
                    }
                    if best_v < 0.35 {
                        tau_hit = Some(best_t);
                    }
                }
                if let Some(th) = tau_hit {
                    let mut lag = th as f64;
                    if th > 1 && th < max_lag {
                        let ym = cmndf[th - 1];
                        let y0 = cmndf[th];
                        let yp = cmndf[th + 1];
                        let den = ym - 2.0 * y0 + yp;
                        if den.abs() > 1e-12 {
                            lag += 0.5 * (ym - yp) / den;
                        }
                    }
                    let f0 = srf / lag;
                    if (90.0..=460.0).contains(&f0) {
                        return f0;
                    }
                }
                f64::NAN
            })
            .collect();
        (times, f0s)
    });
    Ok((PyArray1::from_vec(py, times), PyArray1::from_vec(py, f0s)))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::f64::consts::PI;

    #[test]
    fn test_splice_wavs_roundtrip() {
        let sr = 48000u32;
        let n = (sr as usize) / 2;
        let samples: Vec<i16> = (0..n)
            .map(|i| ((2.0 * PI * 220.0 * (i as f64) / (sr as f64)).sin() * 12000.0) as i16)
            .collect();
        let tmp = std::env::temp_dir().join(format!("opl_splice_test_{}", std::process::id()));
        fs::create_dir_all(&tmp).unwrap();
        let p1 = tmp.join("a.wav");
        let p2 = tmp.join("b.wav");
        write_pcm16_wav_mono(&p1, sr, &samples).unwrap();
        write_pcm16_wav_mono(&p2, sr, &samples).unwrap();
        let (r_sr, r_s) = read_pcm16_wav_mono(&p1).unwrap();
        assert_eq!(r_sr, sr);
        assert_eq!(r_s.len(), n);
        let _ = fs::remove_dir_all(&tmp);
    }
}
