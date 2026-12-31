//! `opl-artifactd`: Lightweight zero-copy read-only media artifact gateway (:18926).
//!
//! Splits large binary streaming (`cas/`, `revs/`, and publisher `/vault-index.json` + `/vault-tar`)
//! out of the Python `:18950` `matrix_state_daemon` single-writer SQLite Hub so GIL/FD contention
//! never impacts control-plane P99 latency (`< 15ms`).

use axum::{
    Json, Router,
    body::Body,
    extract::{ConnectInfo, Path as AxumPath, Query, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    response::{IntoResponse, Response},
    routing::get,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs::{self, File};
use std::io::{Read, SeekFrom};
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::{
    Arc, Mutex, RwLock,
    atomic::{AtomicU64, Ordering},
};
use std::time::{Instant, SystemTime, UNIX_EPOCH};
use tokio::io::{AsyncReadExt, AsyncSeekExt};

const STREAM_CHUNK_BYTES: usize = 256 * 1024;
const MAX_CACHEABLE_FILE_BYTES: u64 = 512 * 1024 * 1024;

fn artifactd_setting(key: &str) -> Option<String> {
    let target = format!("{}_{}", "OPL", key.to_ascii_uppercase());
    std::env::vars().find(|(k, v)| k == &target && !v.trim().is_empty()).map(|(_, v)| v)
}

#[derive(Clone)]
struct NvmeLruCache {
    root: PathBuf,
    max_bytes: u64,
    gc_lock: Arc<Mutex<()>>,
    hits: Arc<AtomicU64>,
    misses: Arc<AtomicU64>,
}

impl NvmeLruCache {
    fn new(root: PathBuf, max_bytes: u64) -> Self {
        if max_bytes > 0 {
            let _ = fs::create_dir_all(&root);
        }
        Self {
            root,
            max_bytes,
            gc_lock: Arc::new(Mutex::new(())),
            hits: Arc::new(AtomicU64::new(0)),
            misses: Arc::new(AtomicU64::new(0)),
        }
    }

    fn enabled(&self) -> bool {
        self.max_bytes > 0
    }

    fn max_mib(&self) -> u64 {
        self.max_bytes / (1024 * 1024)
    }

    fn cache_key(rel_uri: &str, size: u64, mtime_ns: u128) -> String {
        let mut h = Sha256::new();
        h.update(rel_uri.as_bytes());
        h.update(b":");
        h.update(size.to_le_bytes());
        h.update(b":");
        h.update(mtime_ns.to_le_bytes());
        hex_digest(h.finalize().as_slice())
    }

    fn slot_path(&self, key: &str) -> PathBuf {
        self.root.join(&key[..2]).join(format!("{key}.bin"))
    }

    fn resolve_or_populate(&self, rel_uri: &str, src_path: &Path, size: u64, mtime_ns: u128) -> PathBuf {
        if !self.enabled() || size == 0 || size > MAX_CACHEABLE_FILE_BYTES {
            return src_path.to_path_buf();
        }
        let key = Self::cache_key(rel_uri, size, mtime_ns);
        let dst = self.slot_path(&key);
        if let Ok(meta) = fs::metadata(&dst) {
            if meta.is_file() && meta.len() == size {
                touch_mtime(&dst);
                self.hits.fetch_add(1, Ordering::Relaxed);
                return dst;
            }
        }
        self.misses.fetch_add(1, Ordering::Relaxed);
        if let Some(parent) = dst.parent() {
            if fs::create_dir_all(parent).is_err() {
                return src_path.to_path_buf();
            }
            let tmp = parent.join(format!(".tmp.{key}.{}", uuid::Uuid::new_v4().simple()));
            let copied_ok = fs::copy(src_path, &tmp)
                .ok()
                .filter(|&n| n == size)
                .and_then(|_| {
                    File::options()
                        .write(true)
                        .open(&tmp)
                        .ok()
                        .and_then(|f| f.sync_data().ok())
                })
                .is_some();
            if copied_ok && fs::rename(&tmp, &dst).is_ok() {
                touch_mtime(&dst);
                self.gc_if_needed();
                return dst;
            }
            let _ = fs::remove_file(&tmp);
        }
        src_path.to_path_buf()
    }

    fn collect_entries(&self) -> Vec<(PathBuf, u64, SystemTime)> {
        let mut out = Vec::new();
        if !self.enabled() {
            return out;
        }
        let Ok(shards) = fs::read_dir(&self.root) else {
            return out;
        };
        for shard in shards.flatten() {
            let sp = shard.path();
            if !sp.is_dir() {
                continue;
            }
            let Ok(files) = fs::read_dir(&sp) else {
                continue;
            };
            for ent in files.flatten() {
                let p = ent.path();
                let Some(name) = p.file_name().and_then(|n| n.to_str()) else {
                    continue;
                };
                if name.starts_with(".tmp.") || !name.ends_with(".bin") {
                    continue;
                }
                if let Ok(meta) = ent.metadata() {
                    if meta.is_file() {
                        out.push((p, meta.len(), meta.modified().unwrap_or(UNIX_EPOCH)));
                    }
                }
            }
        }
        out
    }

    fn stats(&self) -> (usize, u64, u64, u64) {
        let entries = self.collect_entries();
        let bytes = entries.iter().map(|(_, sz, _)| *sz).sum();
        (
            entries.len(),
            bytes,
            self.hits.load(Ordering::Relaxed),
            self.misses.load(Ordering::Relaxed),
        )
    }

    fn gc_if_needed(&self) {
        if !self.enabled() {
            return;
        }
        let Ok(_guard) = self.gc_lock.try_lock() else {
            return;
        };
        let mut entries = self.collect_entries();
        let mut total: u64 = entries.iter().map(|(_, sz, _)| *sz).sum();
        if total <= self.max_bytes {
            return;
        }
        let target = (self.max_bytes as f64 * 0.85) as u64;
        entries.sort_by_key(|(_, _, mt)| *mt);
        for (p, sz, _) in entries {
            if total <= target {
                break;
            }
            if fs::remove_file(&p).is_ok() {
                total = total.saturating_sub(sz);
            }
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
struct VaultIndexEntry {
    m: u64,
    #[serde(default)]
    st_ns: u64,
    doc: serde_json::Value,
}

struct VaultBundleIndex {
    artifact_root: PathBuf,
    cache_file: PathBuf,
    entries: RwLock<HashMap<String, VaultIndexEntry>>,
    last_scan: Mutex<Option<Instant>>,
    scan_guard: Arc<Mutex<()>>,
}

impl VaultBundleIndex {
    fn new(artifact_root: PathBuf, cache_file: PathBuf) -> Arc<Self> {
        let idx = Arc::new(Self {
            artifact_root,
            cache_file,
            entries: RwLock::new(HashMap::new()),
            last_scan: Mutex::new(None),
            scan_guard: Arc::new(Mutex::new(())),
        });
        idx.merge_cache_file();
        idx
    }

    fn merge_cache_file(&self) {
        for cand in [&self.cache_file, Path::new("/tmp/opl_vault_bundle_meta_index.json")] {
            let Ok(raw) = fs::read_to_string(cand) else {
                continue;
            };
            let Ok(val) = serde_json::from_str::<serde_json::Value>(&raw) else {
                continue;
            };
            let Some(map) = val.get("entries").and_then(|e| e.as_object()) else {
                continue;
            };
            if let Ok(mut guard) = self.entries.write() {
                for (k, v) in map {
                    if let Ok(parsed) = serde_json::from_value::<VaultIndexEntry>(v.clone()) {
                        let replace = guard.get(k).map(|cur| parsed.m > cur.m).unwrap_or(true);
                        if replace {
                            guard.insert(k.clone(), parsed);
                        }
                    }
                }
            }
        }
    }

    fn scan_blocking(self: &Arc<Self>) {
        let Ok(_scan_lock) = self.scan_guard.try_lock() else {
            return;
        };
        self.merge_cache_file();
        let accounts_root = self.artifact_root.join("accounts");
        if !accounts_root.is_dir() {
            if let Ok(mut ls) = self.last_scan.lock() {
                *ls = Some(Instant::now());
            }
            return;
        }
        let mut current = self.entries.read().map(|g| g.clone()).unwrap_or_default();
        let mut seen = std::collections::HashSet::new();
        let mut prefixes = Vec::new();
        let mut dirty = false;

        if let Ok(accts) = fs::read_dir(&accounts_root) {
            for acct_ent in accts.flatten() {
                let acct_dir = acct_ent.path();
                if !acct_dir.is_dir() {
                    continue;
                }
                let Ok(channels) = fs::read_dir(&acct_dir) else {
                    continue;
                };
                for ch_ent in channels.flatten() {
                    let ch_dir = ch_ent.path();
                    let Some(ch_name) = ch_dir.file_name().and_then(|s| s.to_str()) else {
                        continue;
                    };
                    if !ch_dir.is_dir() || matches!(ch_name, "catalog" | "publish" | "queues") {
                        continue;
                    }
                    if let Ok(rel_pref) = ch_dir.strip_prefix(&self.artifact_root) {
                        prefixes.push(format!("{}/", to_posix(rel_pref)));
                    }
                    let Ok(series_it) = fs::read_dir(&ch_dir) else {
                        continue;
                    };
                    for ser_ent in series_it.flatten() {
                        let ser_dir = ser_ent.path();
                        if !ser_dir.is_dir() {
                            continue;
                        }
                        let Ok(ep_it) = fs::read_dir(&ser_dir) else {
                            continue;
                        };
                        for ep_ent in ep_it.flatten() {
                            let ep_dir = ep_ent.path();
                            let bj = ep_dir.join("bundle.json");
                            let Ok(bj_meta) = fs::metadata(&bj) else {
                                continue;
                            };
                            if !bj_meta.is_file() {
                                continue;
                            }
                            let st_ns = mtime_ns(&bj_meta) as u64;
                            let Ok(rel_path) = ep_dir.strip_prefix(&self.artifact_root) else {
                                continue;
                            };
                            let rel = to_posix(rel_path);
                            seen.insert(rel.clone());
                            if let Some(prev) = current.get(&rel) {
                                if (prev.st_ns == st_ns || prev.m == st_ns)
                                    && prev.doc.get("cover_poster_sha256").is_some()
                                    && prev.doc.get("cover_dimensions").is_some()
                                    && prev.doc.get("production_edition").is_some()
                                {
                                    continue;
                                }
                            }
                            let vm = ep_dir.join("video.mp4");
                            let cv = ep_dir.join("封面.jpg");
                            let Ok(vm_meta) = fs::metadata(&vm) else {
                                continue;
                            };
                            if !vm_meta.is_file() || vm_meta.len() <= 1_000_000 || !cv.is_file() {
                                continue;
                            }
                            let Ok(raw_bj) = fs::read_to_string(&bj) else {
                                continue;
                            };
                            let Ok(d) = serde_json::from_str::<serde_json::Value>(&raw_bj) else {
                                continue;
                            };
                            let v2 = d.get("visual_review_v2").cloned().unwrap_or_else(|| serde_json::json!({}));
                            let fl = d.get("files").cloned().unwrap_or_else(|| serde_json::json!({}));
                            let now_ns = SystemTime::now()
                                .duration_since(UNIX_EPOCH)
                                .map(|dur| dur.as_nanos() as u64)
                                .unwrap_or(st_ns);
                            let doc = serde_json::json!({
                                "production_edition": d.get("production_edition"),
                                "edition_axes": d.get("edition_axes"),
                                "duration_seconds": d.get("duration_seconds"),
                                "qa_score_50": d.get("qa_score_50"),
                                "audio_revoiced_v22": d.get("audio_revoiced_v22").and_then(|x| x.as_bool()).unwrap_or(false),
                                "cover_edition": d.get("cover_edition"),
                                "cover_poster_sha256": d.get("cover_poster_sha256"),
                                "cover_dimensions": d.get("cover_dimensions"),
                                "visual_review_v2": {
                                    "anti_ppt_passed": v2.get("anti_ppt_passed"),
                                    "layout_gate_version": v2.get("layout_gate_version"),
                                    "asset_catalog_version": v2.get("asset_catalog_version"),
                                },
                                "files": {
                                    "video.mp4": { "sha256": fl.get("video.mp4").and_then(|x| x.get("sha256")) },
                                    "封面.jpg": { "sha256": fl.get("封面.jpg").and_then(|x| x.get("sha256")) },
                                }
                            });
                            current.insert(
                                rel,
                                VaultIndexEntry {
                                    m: st_ns.max(now_ns),
                                    st_ns,
                                    doc,
                                },
                            );
                            dirty = true;
                        }
                    }
                }
            }
        }

        if !prefixes.is_empty() {
            current.retain(|k, _| {
                if prefixes.iter().any(|p| k.starts_with(p)) && !seen.contains(k) {
                    dirty = true;
                    false
                } else {
                    true
                }
            });
        }

        if let Ok(mut guard) = self.entries.write() {
            *guard = current.clone();
        }
        if let Ok(mut ls) = self.last_scan.lock() {
            *ls = Some(Instant::now());
        }
        if dirty {
            if let Some(parent) = self.cache_file.parent() {
                let _ = fs::create_dir_all(parent);
            }
            let tmp = self.cache_file.with_extension(format!("tmp.{}", std::process::id()));
            let payload = serde_json::json!({
                "scanned_at": SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0),
                "entries": current,
            });
            if let Ok(bytes) = serde_json::to_vec(&payload) {
                if fs::write(&tmp, &bytes).is_ok() {
                    let _ = fs::rename(&tmp, &self.cache_file);
                }
            }
        }
    }

    fn trigger_refresh_if_stale(self: &Arc<Self>, max_age_sec: u64) {
        self.merge_cache_file();
        let stale = self
            .last_scan
            .lock()
            .ok()
            .and_then(|g| *g)
            .map(|t| t.elapsed().as_secs() >= max_age_sec)
            .unwrap_or(true);
        let empty = self.entries.read().map(|g| g.is_empty()).unwrap_or(true);
        if stale {
            if empty {
                self.scan_blocking();
            } else {
                let me = Arc::clone(self);
                tokio::task::spawn_blocking(move || me.scan_blocking());
            }
        }
    }

    fn delta_since(self: &Arc<Self>, since_ns: u64) -> serde_json::Value {
        self.trigger_refresh_if_stale(45);
        let guard = self.entries.read().unwrap();
        let mut max_ns = since_ns;
        let mut delta = serde_json::Map::new();
        for (k, v) in guard.iter() {
            if v.m > since_ns {
                delta.insert(k.clone(), v.doc.clone());
                if v.m > max_ns {
                    max_ns = v.m;
                }
            }
        }
        serde_json::json!({
            "cursor_ns": max_ns,
            "total_indexed": guard.len(),
            "delta": delta,
        })
    }
}

struct AppState {
    artifact_root: PathBuf,
    bearer_token: Option<String>,
    lan_only: bool,
    binary_sha256: String,
    started_at: Instant,
    cache: NvmeLruCache,
    vault_index: Arc<VaultBundleIndex>,
    bytes_served: AtomicU64,
    requests_total: AtomicU64,
}

fn hex_digest(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

fn compute_self_binary_sha256() -> String {
    let Ok(exe) = std::env::current_exe() else {
        return "unknown".into();
    };
    let Ok(mut f) = File::open(&exe) else {
        return "unknown".into();
    };
    let mut h = Sha256::new();
    let mut buf = [0u8; 64 * 1024];
    while let Ok(n) = f.read(&mut buf) {
        if n == 0 {
            break;
        }
        h.update(&buf[..n]);
    }
    hex_digest(h.finalize().as_slice())
}

fn touch_mtime(path: &Path) {
    if let Ok(f) = File::options().write(true).open(path) {
        let _ = f.set_modified(SystemTime::now());
    }
}

fn mtime_ns(meta: &fs::Metadata) -> u128 {
    meta.modified()
        .ok()
        .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
        .map(|d| d.as_nanos())
        .unwrap_or(0)
}

fn to_posix(p: &Path) -> String {
    p.components()
        .map(|c| c.as_os_str().to_string_lossy().into_owned())
        .collect::<Vec<_>>()
        .join("/")
}

pub fn is_trusted_lan_or_tailscale(ip: IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            let o = v4.octets();
            v4.is_loopback()
                || v4.is_private()
                || v4.is_link_local()
                || (o[0] == 100 && (o[1] & 0b1100_0000) == 64)
        }
        IpAddr::V6(v6) => {
            if let Some(v4) = v6.to_ipv4_mapped() {
                return is_trusted_lan_or_tailscale(IpAddr::V4(v4));
            }
            v6.is_loopback() || (v6.segments()[0] & 0xfe00) == 0xfc00 || (v6.segments()[0] & 0xffc0) == 0xfe80
        }
    }
}

pub fn validate_and_resolve_rel_path(
    artifact_root: &Path,
    raw_rel: &str,
    allowed_prefixes: &[&str],
) -> Result<(String, PathBuf), StatusCode> {
    let trimmed = raw_rel.trim();
    if trimmed.is_empty()
        || trimmed != raw_rel
        || raw_rel.starts_with('/')
        || raw_rel.starts_with('~')
        || raw_rel.contains('\\')
        || raw_rel.contains('\0')
        || raw_rel.contains("://")
        || (raw_rel.len() >= 2 && raw_rel.as_bytes()[1] == b':')
    {
        return Err(StatusCode::FORBIDDEN);
    }
    let rel_path = Path::new(raw_rel);
    if rel_path.is_absolute() {
        return Err(StatusCode::FORBIDDEN);
    }
    let mut clean_segs = Vec::new();
    for comp in rel_path.components() {
        match comp {
            Component::Normal(seg) => {
                let s = seg.to_str().ok_or(StatusCode::FORBIDDEN)?;
                if s.is_empty() || s == "." || s == ".." {
                    return Err(StatusCode::FORBIDDEN);
                }
                clean_segs.push(s);
            }
            _ => return Err(StatusCode::FORBIDDEN),
        }
    }
    if clean_segs.is_empty() || !allowed_prefixes.contains(&clean_segs[0]) {
        return Err(StatusCode::FORBIDDEN);
    }
    let canonical_root = fs::canonicalize(artifact_root).map_err(|_| StatusCode::NOT_FOUND)?;
    let joined = canonical_root.join(clean_segs.join("/"));
    if !joined.exists() {
        return Err(StatusCode::NOT_FOUND);
    }
    let canonical_target = fs::canonicalize(&joined).map_err(|_| StatusCode::NOT_FOUND)?;
    if !canonical_target.starts_with(&canonical_root) {
        return Err(StatusCode::FORBIDDEN);
    }
    Ok((clean_segs.join("/"), canonical_target))
}

pub fn parse_http_range(range_hdr: &str, total_size: u64) -> Result<(u64, u64), ()> {
    if total_size == 0 || !range_hdr.starts_with("bytes=") {
        return Err(());
    }
    let spec = &range_hdr["bytes=".len()..];
    if spec.contains(',') {
        return Err(());
    }
    let (s_raw, e_raw) = spec.split_once('-').ok_or(())?;
    let s_str = s_raw.trim();
    let e_str = e_raw.trim();
    if s_str.is_empty() && e_str.is_empty() {
        return Err(());
    }
    if s_str.is_empty() {
        let suffix: u64 = e_str.parse().map_err(|_| ())?;
        if suffix == 0 {
            return Err(());
        }
        let start = total_size.saturating_sub(suffix);
        return Ok((start, total_size - 1));
    }
    let start: u64 = s_str.parse().map_err(|_| ())?;
    let end: u64 = if e_str.is_empty() {
        total_size - 1
    } else {
        e_str.parse::<u64>().map_err(|_| ())?.min(total_size - 1)
    };
    if start >= total_size || start > end {
        return Err(());
    }
    Ok((start, end))
}

fn guess_content_type(path: &Path) -> &'static str {
    match path
        .extension()
        .and_then(|e| e.to_str())
        .unwrap_or("")
        .to_ascii_lowercase()
        .as_str()
    {
        "mp4" => "video/mp4",
        "flac" => "audio/flac",
        "wav" => "audio/wav",
        "m4a" => "audio/mp4",
        "jpg" | "jpeg" => "image/jpeg",
        "png" => "image/png",
        "webp" => "image/webp",
        "srt" | "txt" => "text/plain; charset=utf-8",
        "json" => "application/json; charset=utf-8",
        "tar" => "application/x-tar",
        "zst" => "application/zstd",
        _ => "application/octet-stream",
    }
}

fn check_bearer(headers: &HeaderMap, expected: &Option<String>) -> bool {
    match expected {
        Some(tok) if !tok.is_empty() => headers
            .get(header::AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .map(|v| v == format!("Bearer {tok}"))
            .unwrap_or(false),
        _ => true,
    }
}

fn check_lan_guard(addr: SocketAddr, state: &AppState) -> bool {
    !state.lan_only || is_trusted_lan_or_tailscale(addr.ip())
}

async fn healthz(
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    State(state): State<Arc<AppState>>,
) -> Response {
    if !check_lan_guard(peer, &state) {
        return (StatusCode::FORBIDDEN, Json(serde_json::json!({ "ok": false, "error": "forbidden_ip" }))).into_response();
    }
    let (c_entries, c_bytes, c_hits, c_misses) = state.cache.stats();
    (
        StatusCode::OK,
        Json(serde_json::json!({
            "ok": true,
            "service": "opl-artifactd",
            "schema": "vault_stream_v3",
            "version": env!("CARGO_PKG_VERSION"),
            "binary_sha256": state.binary_sha256,
            "artifact_root_ok": state.artifact_root.is_dir(),
            "uptime_sec": (state.started_at.elapsed().as_secs_f64() * 100.0).round() / 100.0,
            "requests_total": state.requests_total.load(Ordering::Relaxed),
            "bytes_served_total": state.bytes_served.load(Ordering::Relaxed),
            "cache": {
                "enabled": state.cache.enabled(),
                "entries": c_entries,
                "bytes": c_bytes,
                "max_mib": state.cache.max_mib(),
                "hits": c_hits,
                "misses": c_misses,
            }
        })),
    )
        .into_response()
}

fn collect_dir_listing_recursive(root_canon: &Path, dir_canon: &Path, out: &mut Vec<serde_json::Value>) {
    let Ok(rd) = fs::read_dir(dir_canon) else {
        return;
    };
    let mut entries: Vec<PathBuf> = rd.flatten().map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        let Some(fname) = p.file_name().and_then(|s| s.to_str()) else {
            continue;
        };
        if fname.starts_with('.') {
            continue;
        }
        if p.is_dir() {
            collect_dir_listing_recursive(root_canon, &p, out);
        } else if let Ok(meta) = fs::metadata(&p) {
            if meta.is_file() {
                let rel_uri = p.strip_prefix(root_canon).map(to_posix).unwrap_or_default();
                let name = p.strip_prefix(dir_canon).map(to_posix).unwrap_or_default();
                out.push(serde_json::json!({
                    "rel_uri": rel_uri,
                    "name": name,
                    "bytes": meta.len(),
                }));
            }
        }
    }
}

async fn handle_v1_artifacts(
    method: Method,
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    AxumPath(rel_raw): AxumPath<String>,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) {
        return (StatusCode::FORBIDDEN, Json(serde_json::json!({ "ok": false, "error": "forbidden_ip" }))).into_response();
    }
    if !check_bearer(&headers, &state.bearer_token) {
        return (StatusCode::UNAUTHORIZED, Json(serde_json::json!({ "ok": false, "error": "unauthorized" }))).into_response();
    }

    let (clean_rel, target) = match validate_and_resolve_rel_path(&state.artifact_root, &rel_raw, &["cas", "revs", "accounts"]) {
        Ok(pair) => pair,
        Err(StatusCode::FORBIDDEN) => {
            return (
                StatusCode::FORBIDDEN,
                Json(serde_json::json!({ "ok": false, "error": "forbidden_artifact_path" })),
            )
                .into_response();
        }
        Err(_) => {
            return (
                StatusCode::NOT_FOUND,
                Json(serde_json::json!({ "ok": false, "error": "artifact_not_found" })),
            )
                .into_response();
        }
    };

    if target.is_dir() {
        if query.get("list").map(|s| s.as_str()) == Some("1") {
            let root_canon = match fs::canonicalize(&state.artifact_root) {
                Ok(r) => r,
                Err(_) => {
                    return (
                        StatusCode::NOT_FOUND,
                        Json(serde_json::json!({ "ok": false, "error": "artifact_root_missing" })),
                    )
                        .into_response();
                }
            };
            let mut files = Vec::new();
            collect_dir_listing_recursive(&root_canon, &target, &mut files);
            return (StatusCode::OK, Json(serde_json::json!({ "ok": true, "files": files }))).into_response();
        }
        return (
            StatusCode::FORBIDDEN,
            Json(serde_json::json!({ "ok": false, "error": "directory_listing_requires_list_param" })),
        )
            .into_response();
    }

    let meta = match fs::metadata(&target) {
        Ok(m) if m.is_file() => m,
        _ => {
            return (
                StatusCode::NOT_FOUND,
                Json(serde_json::json!({ "ok": false, "error": "artifact_not_found" })),
            )
                .into_response();
        }
    };

    let total_size = meta.len();
    let file_mtime_ns = mtime_ns(&meta);
    let ctype = guess_content_type(&target);

    let mut status = StatusCode::OK;
    let mut start: u64 = 0;
    let mut end: u64 = total_size.saturating_sub(1);
    let mut content_range: Option<String> = None;

    if let Some(r_hdr) = headers.get(header::RANGE).and_then(|v| v.to_str().ok()).map(str::trim) {
        if !r_hdr.is_empty() && total_size > 0 {
            match parse_http_range(r_hdr, total_size) {
                Ok((s, e)) => {
                    start = s;
                    end = e;
                    status = StatusCode::PARTIAL_CONTENT;
                    content_range = Some(format!("bytes {start}-{end}/{total_size}"));
                }
                Err(()) => {
                    let mut resp = Response::new(Body::empty());
                    *resp.status_mut() = StatusCode::RANGE_NOT_SATISFIABLE;
                    if let Ok(hv) = HeaderValue::from_str(&format!("bytes */{total_size}")) {
                        resp.headers_mut().insert(header::CONTENT_RANGE, hv);
                    }
                    resp.headers_mut().insert(header::CONTENT_LENGTH, HeaderValue::from_static("0"));
                    return resp;
                }
            }
        }
    }

    let length = if total_size == 0 { 0 } else { end - start + 1 };
    if method == Method::HEAD || length == 0 {
        let mut resp = Response::new(Body::empty());
        *resp.status_mut() = status;
        resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static(ctype));
        resp.headers_mut().insert(header::ACCEPT_RANGES, HeaderValue::from_static("bytes"));
        if let Ok(hv) = HeaderValue::from_str(&length.to_string()) {
            resp.headers_mut().insert(header::CONTENT_LENGTH, hv);
        }
        if let Some(cr) = content_range {
            if let Ok(hv) = HeaderValue::from_str(&cr) {
                resp.headers_mut().insert(header::CONTENT_RANGE, hv);
            }
        }
        return resp;
    }

    let cache = state.cache.clone();
    let target_for_cache = target.clone();
    let rel_for_cache = clean_rel.clone();
    let serve_path = tokio::task::spawn_blocking(move || {
        cache.resolve_or_populate(&rel_for_cache, &target_for_cache, total_size, file_mtime_ns)
    })
    .await
    .unwrap_or(target);

    let mut file = match tokio::fs::File::open(&serve_path).await {
        Ok(f) => f,
        Err(_) => {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(serde_json::json!({ "ok": false, "error": "open_failed" })),
            )
                .into_response();
        }
    };
    if start > 0 && file.seek(SeekFrom::Start(start)).await.is_err() {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(serde_json::json!({ "ok": false, "error": "seek_failed" })),
        )
            .into_response();
        }

    state.bytes_served.fetch_add(length, Ordering::Relaxed);
    let stream_file = file.take(length);
    let stream = async_file_chunk_stream(stream_file);
    let mut resp = Response::new(Body::from_stream(stream));
    *resp.status_mut() = status;
    resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static(ctype));
    resp.headers_mut().insert(header::ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    if let Ok(hv) = HeaderValue::from_str(&length.to_string()) {
        resp.headers_mut().insert(header::CONTENT_LENGTH, hv);
    }
    if let Some(cr) = content_range {
        if let Ok(hv) = HeaderValue::from_str(&cr) {
            resp.headers_mut().insert(header::CONTENT_RANGE, hv);
        }
    }
    resp
}

fn async_file_chunk_stream<R>(reader: R) -> impl futures_core::Stream<Item = Result<bytes::Bytes, std::io::Error>>
where
    R: tokio::io::AsyncRead + Unpin + Send + 'static,
{
    struct ChunkStream<T> {
        reader: T,
    }
    impl<T: tokio::io::AsyncRead + Unpin> futures_core::Stream for ChunkStream<T> {
        type Item = Result<bytes::Bytes, std::io::Error>;
        fn poll_next(
            mut self: std::pin::Pin<&mut Self>,
            cx: &mut std::task::Context<'_>,
        ) -> std::task::Poll<Option<Self::Item>> {
            let mut buf = vec![0u8; STREAM_CHUNK_BYTES];
            let mut rbuf = tokio::io::ReadBuf::new(&mut buf);
            match std::pin::Pin::new(&mut self.reader).poll_read(cx, &mut rbuf) {
                std::task::Poll::Pending => std::task::Poll::Pending,
                std::task::Poll::Ready(Err(e)) => std::task::Poll::Ready(Some(Err(e))),
                std::task::Poll::Ready(Ok(())) => {
                    let filled = rbuf.filled().len();
                    if filled == 0 {
                        std::task::Poll::Ready(None)
                    } else {
                        buf.truncate(filled);
                        std::task::Poll::Ready(Some(Ok(bytes::Bytes::from(buf))))
                    }
                }
            }
        }
    }
    ChunkStream { reader }
}

async fn handle_vault_index(
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) && !check_bearer(&headers, &state.bearer_token) {
        return (StatusCode::FORBIDDEN, Json(serde_json::json!({ "error": "forbidden" }))).into_response();
    }
    let since_ns = query
        .get("since_ns")
        .and_then(|s| s.parse::<u64>().ok())
        .unwrap_or(0);
    let idx = Arc::clone(&state.vault_index);
    let payload = tokio::task::spawn_blocking(move || idx.delta_since(since_ns))
        .await
        .unwrap_or_else(|_| serde_json::json!({ "cursor_ns": since_ns, "total_indexed": 0, "delta": {} }));
    let mut resp = (StatusCode::OK, Json(payload)).into_response();
    resp.headers_mut().insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    resp
}

async fn handle_vault_tar(
    ConnectInfo(peer): ConnectInfo<SocketAddr>,
    State(state): State<Arc<AppState>>,
    headers: HeaderMap,
    Query(query): Query<HashMap<String, String>>,
) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) && !check_bearer(&headers, &state.bearer_token) {
        return (StatusCode::FORBIDDEN, Json(serde_json::json!({ "error": "forbidden" }))).into_response();
    }
    let rel_raw = query
        .get("rel")
        .map(|s| s.trim().trim_start_matches('/').to_string())
        .unwrap_or_default();
    let Ok((_clean, target_dir)) = validate_and_resolve_rel_path(&state.artifact_root, &rel_raw, &["accounts", "revs"]) else {
        return (StatusCode::NOT_FOUND, Json(serde_json::json!({ "error": "invalid_vault_rel" }))).into_response();
    };
    if !target_dir.is_dir() {
        return (StatusCode::NOT_FOUND, Json(serde_json::json!({ "error": "invalid_vault_rel" }))).into_response();
    }
    let tar_res = tokio::task::spawn_blocking(move || -> Result<Vec<u8>, String> {
        let mut buf = Vec::new();
        {
            let mut builder = tar::Builder::new(&mut buf);
            let mut files: Vec<PathBuf> = fs::read_dir(&target_dir)
                .map_err(|e| e.to_string())?
                .flatten()
                .map(|e| e.path())
                .filter(|p| p.is_file())
                .collect();
            files.sort();
            for fp in files {
                let Some(name) = fp.file_name().and_then(|n| n.to_str()) else {
                    continue;
                };
                if name.starts_with('.') {
                    continue;
                }
                builder.append_path_with_name(&fp, name).map_err(|e| e.to_string())?;
            }
            builder.finish().map_err(|e| e.to_string())?;
        }
        Ok(buf)
    })
    .await;

    match tar_res {
        Ok(Ok(bytes)) => {
            state.bytes_served.fetch_add(bytes.len() as u64, Ordering::Relaxed);
            let len = bytes.len();
            let mut resp = Response::new(Body::from(bytes));
            *resp.status_mut() = StatusCode::OK;
            resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static("application/x-tar"));
            if let Ok(hv) = HeaderValue::from_str(&len.to_string()) {
                resp.headers_mut().insert(header::CONTENT_LENGTH, hv);
            }
            resp
        }
        _ => (StatusCode::INTERNAL_SERVER_ERROR, Json(serde_json::json!({ "error": "tar_build_failed" }))).into_response(),
    }
}

fn parse_arg(args: &[String], flag: &str) -> Option<String> {
    args.iter().position(|a| a == flag).and_then(|i| args.get(i + 1).cloned())
}

fn default_artifact_root() -> PathBuf {
    for key in ["OPL_ARTIFACT_ROOT", "OPL_CONTENT_VAULT_ROOT"] {
        if let Ok(v) = std::env::var(key) {
            let t = v.trim();
            if !t.is_empty() {
                return PathBuf::from(t);
            }
        }
    }
    std::env::var_os("HOME")
        .map(|h| PathBuf::from(h).join(".opl/autocast-state/artifact-vault"))
        .unwrap_or_else(|| std::env::temp_dir().join("opl-artifact-vault"))
}

fn default_cache_dir() -> PathBuf {
    if let Ok(v) = artifactd_setting("artifactd_cache_dir").ok_or(()) {
        let t = v.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    std::env::var_os("HOME")
        .map(|h| PathBuf::from(h).join(".opl/cache/artifactd-lru"))
        .unwrap_or_else(|| std::env::temp_dir().join("opl-artifactd-lru"))
}

fn default_index_cache_file() -> PathBuf {
    if let Ok(v) = artifactd_setting("vault_meta_index_path").ok_or(()) {
        let t = v.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
    }
    std::env::var_os("HOME")
        .map(|h| PathBuf::from(h).join(".opl/cache/artifactd_vault_index.json"))
        .unwrap_or_else(|| std::env::temp_dir().join("opl_vault_bundle_meta_index.json"))
}

fn load_bearer_token(explicit_file: Option<PathBuf>) -> Option<String> {
    if let Ok(inline) = artifactd_setting("state_bearer_token").ok_or(()) {
        let t = inline.trim();
        if !t.is_empty() {
            return Some(t.to_string());
        }
    }
    let path = explicit_file
        .or_else(|| artifactd_setting("state_token_file").filter(|s| !s.trim().is_empty()).map(PathBuf::from))
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config/opl/matrix-state-api.token")));
    path.and_then(|p| fs::read_to_string(p).ok())
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    let listen = parse_arg(&args, "--listen")
        .or_else(|| artifactd_setting("artifactd_bind").filter(|s| !s.trim().is_empty()))
        .unwrap_or_else(|| "0.0.0.0:18926".into());
    let artifact_root = parse_arg(&args, "--artifact-root")
        .map(PathBuf::from)
        .unwrap_or_else(default_artifact_root);
    let cache_dir = parse_arg(&args, "--cache-dir")
        .map(PathBuf::from)
        .unwrap_or_else(default_cache_dir);
    let cache_max_mib: u64 = parse_arg(&args, "--cache-max-mib")
        .and_then(|s| s.parse().ok())
        .or_else(|| artifactd_setting("artifactd_cache_max_mib").and_then(|s| s.parse().ok()))
        .unwrap_or(12288);
    let token_file = parse_arg(&args, "--token-file").map(PathBuf::from);
    let bearer_token = load_bearer_token(token_file);
    let lan_only = artifactd_setting("artifactd_lan_only").as_deref() != Some("0");
    let index_cache_file = parse_arg(&args, "--index-cache")
        .map(PathBuf::from)
        .unwrap_or_else(default_index_cache_file);

    let vault_index = VaultBundleIndex::new(artifact_root.clone(), index_cache_file);
    {
        let warm = Arc::clone(&vault_index);
        tokio::task::spawn_blocking(move || warm.trigger_refresh_if_stale(1));
    }

    let state = Arc::new(AppState {
        artifact_root: artifact_root.clone(),
        bearer_token,
        lan_only,
        binary_sha256: compute_self_binary_sha256(),
        started_at: Instant::now(),
        cache: NvmeLruCache::new(cache_dir.clone(), cache_max_mib.saturating_mul(1024 * 1024)),
        vault_index,
        bytes_served: AtomicU64::new(0),
        requests_total: AtomicU64::new(0),
    });

    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/v1/artifacts/{*rel_uri}", get(handle_v1_artifacts).head(handle_v1_artifacts))
        .route("/vault-index.json", get(handle_vault_index))
        .route("/vault-tar", get(handle_vault_tar))
        .with_state(state);

    let listener = tokio::net::TcpListener::bind(&listen)
        .await
        .expect("opl-artifactd bind failed");
    eprintln!(
        "{}",
        serde_json::json!({
            "event": "opl_artifactd_started",
            "listen": listen,
            "artifactRoot": artifact_root,
            "cacheDir": cache_dir,
            "cacheMaxMib": cache_max_mib,
            "lanOnly": lan_only,
        })
    );
    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
    .await
    .expect("opl-artifactd serve failed");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_valid_and_rejects_invalid_http_ranges() {
        assert_eq!(parse_http_range("bytes=0-9", 100), Ok((0, 9)));
        assert_eq!(parse_http_range("bytes=10-19", 36), Ok((10, 19)));
        assert_eq!(parse_http_range("bytes=90-", 100), Ok((90, 99)));
        assert_eq!(parse_http_range("bytes=90-500", 100), Ok((90, 99)));
        assert_eq!(parse_http_range("bytes=-15", 100), Ok((85, 99)));
        assert!(parse_http_range("bytes=100-110", 100).is_err());
        assert!(parse_http_range("bytes=20-10", 100).is_err());
        assert!(parse_http_range("bytes=-", 100).is_err());
        assert!(parse_http_range("bytes=0-5,10-15", 100).is_err());
    }

    #[test]
    fn enforces_strict_path_traversal_and_prefix_allowlist() {
        let tmp = std::env::temp_dir().join(format!("opl_artifactd_test_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(tmp.join("cas/audio")).unwrap();
        fs::create_dir_all(tmp.join("state-mirror")).unwrap();
        fs::write(tmp.join("cas/audio/sample.flac"), b"flac-bytes").unwrap();
        fs::write(tmp.join("state-mirror/latest.json"), b"{}").unwrap();

        let (rel, resolved) = validate_and_resolve_rel_path(&tmp, "cas/audio/sample.flac", &["cas", "revs"]).unwrap();
        assert_eq!(rel, "cas/audio/sample.flac");
        assert!(resolved.is_file());

        assert_eq!(
            validate_and_resolve_rel_path(&tmp, "state-mirror/latest.json", &["cas", "revs"]).unwrap_err(),
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            validate_and_resolve_rel_path(&tmp, "cas/../state-mirror/latest.json", &["cas", "revs"]).unwrap_err(),
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            validate_and_resolve_rel_path(&tmp, "/etc/passwd", &["cas", "revs"]).unwrap_err(),
            StatusCode::FORBIDDEN
        );
        assert_eq!(
            validate_and_resolve_rel_path(&tmp, "cas/audio/missing.flac", &["cas", "revs"]).unwrap_err(),
            StatusCode::NOT_FOUND
        );
        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn verifies_lan_and_tailscale_ip_allowlist() {
        assert!(is_trusted_lan_or_tailscale("127.0.0.1".parse().unwrap()));
        assert!(is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(192, 168, 0, 10))));
        assert!(is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(100, 69, 96, 79))));
        assert!(is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(100, 64, 0, 1))));
        assert!(!is_trusted_lan_or_tailscale("8.8.8.8".parse().unwrap()));
        assert!(!is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(100, 128, 0, 1))));
    }

    #[test]
    fn populates_and_evicts_nvme_lru_cache() {
        let tmp = std::env::temp_dir().join(format!("opl_artifactd_lru_{}", uuid::Uuid::new_v4().simple()));
        let src_dir = tmp.join("src");
        fs::create_dir_all(&src_dir).unwrap();
        let cache = NvmeLruCache::new(tmp.join("cache"), 250);

        let f1 = src_dir.join("a.bin");
        let f2 = src_dir.join("b.bin");
        let f3 = src_dir.join("c.bin");
        fs::write(&f1, vec![b'1'; 100]).unwrap();
        fs::write(&f2, vec![b'2'; 100]).unwrap();
        fs::write(&f3, vec![b'3'; 100]).unwrap();

        let p1 = cache.resolve_or_populate("cas/a.bin", &f1, 100, 1);
        assert_ne!(p1, f1);
        let p1_hit = cache.resolve_or_populate("cas/a.bin", &f1, 100, 1);
        assert_eq!(p1, p1_hit);
        std::thread::sleep(std::time::Duration::from_millis(15));
        let _ = cache.resolve_or_populate("cas/b.bin", &f2, 100, 2);
        std::thread::sleep(std::time::Duration::from_millis(15));
        let _ = cache.resolve_or_populate("cas/c.bin", &f3, 100, 3);

        let (entries, bytes, hits, misses) = cache.stats();
        assert!(bytes <= 250);
        assert!(entries <= 2);
        assert_eq!(hits, 1);
        assert_eq!(misses, 3);
        let _ = fs::remove_dir_all(&tmp);
    }
}
