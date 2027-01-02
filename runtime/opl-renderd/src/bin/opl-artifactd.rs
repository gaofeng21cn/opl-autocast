//! `opl-artifactd`: Lightweight zero-copy read-only media artifact gateway (:18926).

use axum::{
    Json, Router, body::Body,
    extract::{ConnectInfo, Path as AxumPath, Query, State},
    http::{HeaderMap, HeaderValue, Method, StatusCode, header},
    response::{IntoResponse, Response},
    routing::get,
};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::{HashMap, HashSet};
use std::fs::{self, File};
use std::io::{Read, SeekFrom};
use std::net::{IpAddr, SocketAddr};
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock, atomic::{AtomicU64, Ordering}};
use std::time::{Instant, SystemTime, UNIX_EPOCH};
use tokio::io::{AsyncReadExt, AsyncSeekExt};

const STREAM_CHUNK_BYTES: usize = 256 * 1024;
const MAX_CACHEABLE_FILE_BYTES: u64 = 512 * 1024 * 1024;

fn json_resp(code: StatusCode, body: serde_json::Value) -> Response { (code, Json(body)).into_response() }
fn env_setting(key: &str) -> Option<String> {
    let target = format!("OPL_{}", key.to_ascii_uppercase());
    std::env::vars().find(|(k, v)| k == &target && !v.trim().is_empty()).map(|(_, v)| v)
}
fn parse_arg(args: &[String], flag: &str) -> Option<String> { args.iter().position(|a| a == flag).and_then(|i| args.get(i + 1).cloned()) }
fn hex_digest(bytes: &[u8]) -> String { bytes.iter().map(|b| format!("{b:02x}")).collect() }
fn touch_mtime(path: &Path) { if let Ok(f) = File::options().write(true).open(path) { let _ = f.set_modified(SystemTime::now()); } }
fn mtime_ns(meta: &fs::Metadata) -> u128 { meta.modified().ok().and_then(|t| t.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_nanos()).unwrap_or(0) }
fn to_posix(p: &Path) -> String { p.components().map(|c| c.as_os_str().to_string_lossy().into_owned()).collect::<Vec<_>>().join("/") }

fn apply_stream_headers(resp: &mut Response, status: StatusCode, ctype: &'static str, len: u64, content_range: Option<String>) {
    *resp.status_mut() = status;
    resp.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_static(ctype));
    resp.headers_mut().insert(header::ACCEPT_RANGES, HeaderValue::from_static("bytes"));
    if let Ok(hv) = HeaderValue::from_str(&len.to_string()) { resp.headers_mut().insert(header::CONTENT_LENGTH, hv); }
    if let Some(cr) = content_range.and_then(|s| HeaderValue::from_str(&s).ok()) { resp.headers_mut().insert(header::CONTENT_RANGE, cr); }
}

#[derive(Clone)]
struct NvmeLruCache { root: PathBuf, max_bytes: u64, gc_lock: Arc<Mutex<()>>, hits: Arc<AtomicU64>, misses: Arc<AtomicU64> }
impl NvmeLruCache {
    fn new(root: PathBuf, max_bytes: u64) -> Self {
        if max_bytes > 0 { let _ = fs::create_dir_all(&root); }
        Self { root, max_bytes, gc_lock: Arc::new(Mutex::new(())), hits: Arc::new(AtomicU64::new(0)), misses: Arc::new(AtomicU64::new(0)) }
    }
    fn enabled(&self) -> bool { self.max_bytes > 0 }
    fn max_mib(&self) -> u64 { self.max_bytes / (1024 * 1024) }
    fn cache_key(rel: &str, size: u64, mt_ns: u128) -> String {
        let mut h = Sha256::new();
        h.update(rel.as_bytes()); h.update(b":"); h.update(size.to_le_bytes()); h.update(b":"); h.update(mt_ns.to_le_bytes());
        hex_digest(h.finalize().as_slice())
    }
    fn resolve_or_populate(&self, rel: &str, src: &Path, size: u64, mt_ns: u128) -> PathBuf {
        if !self.enabled() || size == 0 || size > MAX_CACHEABLE_FILE_BYTES { return src.to_path_buf(); }
        let key = Self::cache_key(rel, size, mt_ns);
        let dst = self.root.join(&key[..2]).join(format!("{key}.bin"));
        if matches!(fs::metadata(&dst), Ok(m) if m.is_file() && m.len() == size) {
            touch_mtime(&dst); self.hits.fetch_add(1, Ordering::Relaxed); return dst;
        }
        self.misses.fetch_add(1, Ordering::Relaxed);
        if let Some(parent) = dst.parent() {
            if fs::create_dir_all(parent).is_ok() {
                let tmp = parent.join(format!(".tmp.{key}.{}", uuid::Uuid::new_v4().simple()));
                let ok = fs::copy(src, &tmp).ok().filter(|&n| n == size).and_then(|_| File::options().write(true).open(&tmp).ok()?.sync_data().ok()).is_some();
                if ok && fs::rename(&tmp, &dst).is_ok() { touch_mtime(&dst); self.gc_if_needed(); return dst; }
                let _ = fs::remove_file(&tmp);
            }
        }
        src.to_path_buf()
    }
    fn collect_entries(&self) -> Vec<(PathBuf, u64, SystemTime)> {
        if !self.enabled() { return Vec::new(); }
        let mut out = Vec::new();
        for shard in fs::read_dir(&self.root).into_iter().flatten().flatten() {
            if !shard.path().is_dir() { continue; }
            for ent in fs::read_dir(shard.path()).into_iter().flatten().flatten() {
                let p = ent.path();
                if p.file_name().and_then(|n| n.to_str()).map(|n| !n.starts_with(".tmp.") && n.ends_with(".bin")).unwrap_or(false) {
                    if let Some(m) = ent.metadata().ok().filter(|m| m.is_file()) { out.push((p, m.len(), m.modified().unwrap_or(UNIX_EPOCH))); }
                }
            }
        }
        out
    }
    fn stats(&self) -> (usize, u64, u64, u64) {
        let e = self.collect_entries();
        (e.len(), e.iter().map(|(_, s, _)| *s).sum(), self.hits.load(Ordering::Relaxed), self.misses.load(Ordering::Relaxed))
    }
    fn gc_if_needed(&self) {
        if !self.enabled() { return; }
        let Ok(_g) = self.gc_lock.try_lock() else { return; };
        let mut entries = self.collect_entries();
        let mut total: u64 = entries.iter().map(|(_, s, _)| *s).sum();
        if total <= self.max_bytes { return; }
        let target = (self.max_bytes as f64 * 0.85) as u64;
        entries.sort_by_key(|(_, _, mt)| *mt);
        for (p, sz, _) in entries {
            if total <= target { break; }
            if fs::remove_file(&p).is_ok() { total = total.saturating_sub(sz); }
        }
    }
}

#[derive(Clone, Serialize, Deserialize)]
struct VaultIndexEntry { m: u64, #[serde(default)] st_ns: u64, doc: serde_json::Value }

struct VaultBundleIndex {
    artifact_root: PathBuf, cache_file: PathBuf,
    entries: RwLock<HashMap<String, VaultIndexEntry>>,
    last_scan: Mutex<Option<Instant>>, scan_guard: Arc<Mutex<()>>,
}

impl VaultBundleIndex {
    fn new(artifact_root: PathBuf, cache_file: PathBuf) -> Arc<Self> {
        let idx = Arc::new(Self { artifact_root, cache_file, entries: RwLock::new(HashMap::new()), last_scan: Mutex::new(None), scan_guard: Arc::new(Mutex::new(())) });
        idx.merge_cache_file();
        idx
    }
    fn merge_cache_file(&self) {
        for cand in [&self.cache_file, Path::new("/tmp/opl_vault_bundle_meta_index.json")] {
            let Some(map) = fs::read_to_string(cand).ok().and_then(|r| serde_json::from_str::<serde_json::Value>(&r).ok()).and_then(|v| v.get("entries")?.as_object().cloned()) else { continue; };
            if let Ok(mut g) = self.entries.write() {
                for (k, v) in map {
                    if let Ok(parsed) = serde_json::from_value::<VaultIndexEntry>(v) {
                        if g.get(&k).map(|cur| parsed.m > cur.m).unwrap_or(true) { g.insert(k, parsed); }
                    }
                }
            }
        }
    }
    fn scan_episode_dir(&self, ep_dir: &Path, current: &mut HashMap<String, VaultIndexEntry>, seen: &mut HashSet<String>) -> bool {
        let bj = ep_dir.join("bundle.json");
        let (Some(bj_meta), Ok(rel_p)) = (fs::metadata(&bj).ok().filter(|m| m.is_file()), ep_dir.strip_prefix(&self.artifact_root)) else { return false; };
        let (st_ns, rel) = (mtime_ns(&bj_meta) as u64, to_posix(rel_p));
        seen.insert(rel.clone());
        if current.get(&rel).map(|p| (p.st_ns == st_ns || p.m == st_ns) && p.doc.get("cover_poster_sha256").is_some() && p.doc.get("cover_dimensions").is_some() && p.doc.get("production_edition").is_some()).unwrap_or(false) {
            return false;
        }
        if !fs::metadata(ep_dir.join("video.mp4")).map(|m| m.is_file() && m.len() > 1_000_000).unwrap_or(false) || !ep_dir.join("封面.jpg").is_file() { return false; }
        let Some(d) = fs::read_to_string(&bj).ok().and_then(|r| serde_json::from_str::<serde_json::Value>(&r).ok()) else { return false; };
        let (v2, fl) = (d.get("visual_review_v2").cloned().unwrap_or_else(|| serde_json::json!({})), d.get("files").cloned().unwrap_or_else(|| serde_json::json!({})));
        let now_ns = SystemTime::now().duration_since(UNIX_EPOCH).map(|x| x.as_nanos() as u64).unwrap_or(st_ns);
        let doc = serde_json::json!({
            "production_edition": d.get("production_edition"), "edition_axes": d.get("edition_axes"),
            "duration_seconds": d.get("duration_seconds"), "qa_score_50": d.get("qa_score_50"),
            "audio_revoiced_v22": d.get("audio_revoiced_v22").and_then(|x| x.as_bool()).unwrap_or(false),
            "cover_edition": d.get("cover_edition"), "cover_poster_sha256": d.get("cover_poster_sha256"), "cover_dimensions": d.get("cover_dimensions"),
            "visual_review_v2": { "anti_ppt_passed": v2.get("anti_ppt_passed"), "layout_gate_version": v2.get("layout_gate_version"), "asset_catalog_version": v2.get("asset_catalog_version") },
            "files": { "video.mp4": { "sha256": fl.get("video.mp4").and_then(|x| x.get("sha256")) }, "封面.jpg": { "sha256": fl.get("封面.jpg").and_then(|x| x.get("sha256")) } }
        });
        current.insert(rel, VaultIndexEntry { m: st_ns.max(now_ns), st_ns, doc });
        true
    }
    fn scan_blocking(self: &Arc<Self>) {
        let Ok(_lock) = self.scan_guard.try_lock() else { return; };
        self.merge_cache_file();
        let accounts_root = self.artifact_root.join("accounts");
        if !accounts_root.is_dir() {
            if let Ok(mut ls) = self.last_scan.lock() { *ls = Some(Instant::now()); }
            return;
        }
        let (mut current, mut seen, mut prefixes, mut dirty) = (self.entries.read().map(|g| g.clone()).unwrap_or_default(), HashSet::new(), Vec::new(), false);
        for acct in fs::read_dir(&accounts_root).into_iter().flatten().flatten().map(|e| e.path()).filter(|p| p.is_dir()) {
            for ch in fs::read_dir(&acct).into_iter().flatten().flatten().map(|e| e.path()) {
                let cname = ch.file_name().and_then(|s| s.to_str()).unwrap_or("");
                if !ch.is_dir() || matches!(cname, "catalog" | "publish" | "queues") { continue; }
                if let Ok(rp) = ch.strip_prefix(&self.artifact_root) { prefixes.push(format!("{}/", to_posix(rp))); }
                for ser in fs::read_dir(&ch).into_iter().flatten().flatten().map(|e| e.path()).filter(|p| p.is_dir()) {
                    for ep in fs::read_dir(&ser).into_iter().flatten().flatten().map(|e| e.path()) {
                        dirty |= self.scan_episode_dir(&ep, &mut current, &mut seen);
                    }
                }
            }
        }
        if !prefixes.is_empty() {
            current.retain(|k, _| if prefixes.iter().any(|p| k.starts_with(p)) && !seen.contains(k) { dirty = true; false } else { true });
        }
        if let Ok(mut g) = self.entries.write() { *g = current.clone(); }
        if let Ok(mut ls) = self.last_scan.lock() { *ls = Some(Instant::now()); }
        if dirty {
            if let Some(p) = self.cache_file.parent() { let _ = fs::create_dir_all(p); }
            let tmp = self.cache_file.with_extension(format!("tmp.{}", std::process::id()));
            let payload = serde_json::json!({ "scanned_at": SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0), "entries": current });
            if let Ok(bytes) = serde_json::to_vec(&payload) {
                if fs::write(&tmp, &bytes).is_ok() { let _ = fs::rename(&tmp, &self.cache_file); }
            }
        }
    }
    fn trigger_refresh_if_stale(self: &Arc<Self>, max_age_sec: u64) {
        self.merge_cache_file();
        let stale = self.last_scan.lock().ok().and_then(|g| *g).map(|t| t.elapsed().as_secs() >= max_age_sec).unwrap_or(true);
        if stale {
            if self.entries.read().map(|g| g.is_empty()).unwrap_or(true) { self.scan_blocking(); }
            else { let me = Arc::clone(self); tokio::task::spawn_blocking(move || me.scan_blocking()); }
        }
    }
    fn delta_since(self: &Arc<Self>, since_ns: u64) -> serde_json::Value {
        self.trigger_refresh_if_stale(45);
        let guard = self.entries.read().unwrap();
        let (mut max_ns, mut delta) = (since_ns, serde_json::Map::new());
        for (k, v) in guard.iter() {
            if v.m > since_ns { delta.insert(k.clone(), v.doc.clone()); max_ns = max_ns.max(v.m); }
        }
        serde_json::json!({ "cursor_ns": max_ns, "total_indexed": guard.len(), "delta": delta })
    }
}

struct AppState {
    artifact_root: PathBuf, bearer_token: Option<String>, lan_only: bool, binary_sha256: String,
    started_at: Instant, cache: NvmeLruCache, vault_index: Arc<VaultBundleIndex>,
    bytes_served: AtomicU64, requests_total: AtomicU64,
}

fn compute_self_binary_sha256() -> String {
    let Ok(mut f) = std::env::current_exe().and_then(File::open) else { return "unknown".into(); };
    let (mut h, mut buf) = (Sha256::new(), [0u8; 64 * 1024]);
    while let Ok(n) = f.read(&mut buf) { if n == 0 { break; } h.update(&buf[..n]); }
    hex_digest(h.finalize().as_slice())
}

pub fn is_trusted_lan_or_tailscale(ip: IpAddr) -> bool {
    match match ip { IpAddr::V6(v6) => v6.to_ipv4_mapped().map(IpAddr::V4).unwrap_or(IpAddr::V6(v6)), v => v } {
        IpAddr::V4(v4) => { let o = v4.octets(); v4.is_loopback() || v4.is_private() || v4.is_link_local() || (o[0] == 100 && (o[1] & 0b1100_0000) == 64) }
        IpAddr::V6(v6) => v6.is_loopback() || (v6.segments()[0] & 0xfe00) == 0xfc00 || (v6.segments()[0] & 0xffc0) == 0xfe80,
    }
}

pub fn validate_and_resolve_rel_path(artifact_root: &Path, raw_rel: &str, allowed: &[&str]) -> Result<(String, PathBuf), StatusCode> {
    let t = raw_rel.trim();
    if t.is_empty() || t != raw_rel || raw_rel.starts_with('/') || raw_rel.starts_with('~') || raw_rel.contains('\\') || raw_rel.contains('\0') || raw_rel.contains("://") || (raw_rel.len() >= 2 && raw_rel.as_bytes()[1] == b':') {
        return Err(StatusCode::FORBIDDEN);
    }
    let rel_path = Path::new(raw_rel);
    if rel_path.is_absolute() { return Err(StatusCode::FORBIDDEN); }
    let mut segs = Vec::new();
    for c in rel_path.components() {
        match c {
            Component::Normal(s) => {
                let s = s.to_str().ok_or(StatusCode::FORBIDDEN)?;
                if s.is_empty() || s == "." || s == ".." { return Err(StatusCode::FORBIDDEN); }
                segs.push(s);
            }
            _ => return Err(StatusCode::FORBIDDEN),
        }
    }
    if segs.is_empty() || !allowed.contains(&segs[0]) { return Err(StatusCode::FORBIDDEN); }
    let root_c = fs::canonicalize(artifact_root).map_err(|_| StatusCode::NOT_FOUND)?;
    let joined = root_c.join(segs.join("/"));
    if !joined.exists() { return Err(StatusCode::NOT_FOUND); }
    let target_c = fs::canonicalize(&joined).map_err(|_| StatusCode::NOT_FOUND)?;
    if !target_c.starts_with(&root_c) { return Err(StatusCode::FORBIDDEN); }
    Ok((segs.join("/"), target_c))
}

pub fn parse_http_range(hdr: &str, total: u64) -> Result<(u64, u64), ()> {
    if total == 0 || !hdr.starts_with("bytes=") { return Err(()); }
    let spec = &hdr[6..];
    if spec.contains(',') { return Err(()); }
    let (sr, er) = spec.split_once('-').ok_or(())?;
    let (s, e) = (sr.trim(), er.trim());
    if s.is_empty() && e.is_empty() { return Err(()); }
    if s.is_empty() {
        let suf: u64 = e.parse().map_err(|_| ())?;
        return if suf == 0 { Err(()) } else { Ok((total.saturating_sub(suf), total - 1)) };
    }
    let start: u64 = s.parse().map_err(|_| ())?;
    let end: u64 = if e.is_empty() { total - 1 } else { e.parse::<u64>().map_err(|_| ())?.min(total - 1) };
    if start >= total || start > end { Err(()) } else { Ok((start, end)) }
}

fn guess_content_type(p: &Path) -> &'static str {
    match p.extension().and_then(|e| e.to_str()).unwrap_or("").to_ascii_lowercase().as_str() {
        "mp4" => "video/mp4", "flac" => "audio/flac", "wav" => "audio/wav", "m4a" => "audio/mp4",
        "jpg" | "jpeg" => "image/jpeg", "png" => "image/png", "webp" => "image/webp",
        "srt" | "txt" => "text/plain; charset=utf-8", "json" => "application/json; charset=utf-8",
        "tar" => "application/x-tar", "zst" => "application/zstd", _ => "application/octet-stream",
    }
}

fn check_bearer(headers: &HeaderMap, expected: &Option<String>) -> bool {
    expected.as_ref().filter(|t| !t.is_empty())
        .map(|tok| headers.get(header::AUTHORIZATION).and_then(|v| v.to_str().ok()).map(|v| v == format!("Bearer {tok}")).unwrap_or(false))
        .unwrap_or(true)
}
fn check_lan_guard(addr: SocketAddr, state: &AppState) -> bool { !state.lan_only || is_trusted_lan_or_tailscale(addr.ip()) }

async fn healthz(ConnectInfo(peer): ConnectInfo<SocketAddr>, State(state): State<Arc<AppState>>) -> Response {
    if !check_lan_guard(peer, &state) { return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "ok": false, "error": "forbidden_ip" })); }
    let (ce, cb, ch, cm) = state.cache.stats();
    json_resp(StatusCode::OK, serde_json::json!({
        "ok": true, "service": "opl-artifactd", "schema": "vault_stream_v3", "version": env!("CARGO_PKG_VERSION"),
        "binary_sha256": state.binary_sha256, "artifact_root_ok": state.artifact_root.is_dir(),
        "uptime_sec": (state.started_at.elapsed().as_secs_f64() * 100.0).round() / 100.0,
        "requests_total": state.requests_total.load(Ordering::Relaxed), "bytes_served_total": state.bytes_served.load(Ordering::Relaxed),
        "cache": { "enabled": state.cache.enabled(), "entries": ce, "bytes": cb, "max_mib": state.cache.max_mib(), "hits": ch, "misses": cm }
    }))
}

fn collect_dir_listing(root_c: &Path, dir_c: &Path, out: &mut Vec<serde_json::Value>) {
    let mut entries: Vec<PathBuf> = fs::read_dir(dir_c).into_iter().flatten().flatten().map(|e| e.path()).collect();
    entries.sort();
    for p in entries {
        if p.file_name().and_then(|s| s.to_str()).map(|s| s.starts_with('.')).unwrap_or(true) { continue; }
        if p.is_dir() { collect_dir_listing(root_c, &p, out); }
        else if let Some(m) = fs::metadata(&p).ok().filter(|m| m.is_file()) {
            out.push(serde_json::json!({ "rel_uri": p.strip_prefix(root_c).map(to_posix).unwrap_or_default(), "name": p.strip_prefix(dir_c).map(to_posix).unwrap_or_default(), "bytes": m.len() }));
        }
    }
}

async fn handle_v1_artifacts(method: Method, ConnectInfo(peer): ConnectInfo<SocketAddr>, State(state): State<Arc<AppState>>, headers: HeaderMap, AxumPath(rel_raw): AxumPath<String>, Query(query): Query<HashMap<String, String>>) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) { return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "ok": false, "error": "forbidden_ip" })); }
    if !check_bearer(&headers, &state.bearer_token) { return json_resp(StatusCode::UNAUTHORIZED, serde_json::json!({ "ok": false, "error": "unauthorized" })); }
    let (clean_rel, target) = match validate_and_resolve_rel_path(&state.artifact_root, &rel_raw, &["cas", "revs", "accounts"]) {
        Ok(p) => p,
        Err(StatusCode::FORBIDDEN) => return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "ok": false, "error": "forbidden_artifact_path" })),
        Err(_) => return json_resp(StatusCode::NOT_FOUND, serde_json::json!({ "ok": false, "error": "artifact_not_found" })),
    };
    if target.is_dir() {
        if query.get("list").map(String::as_str) != Some("1") { return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "ok": false, "error": "directory_listing_requires_list_param" })); }
        let Ok(rc) = fs::canonicalize(&state.artifact_root) else { return json_resp(StatusCode::NOT_FOUND, serde_json::json!({ "ok": false, "error": "artifact_root_missing" })); };
        let mut files = Vec::new();
        collect_dir_listing(&rc, &target, &mut files);
        return json_resp(StatusCode::OK, serde_json::json!({ "ok": true, "files": files }));
    }
    let Some(meta) = fs::metadata(&target).ok().filter(|m| m.is_file()) else { return json_resp(StatusCode::NOT_FOUND, serde_json::json!({ "ok": false, "error": "artifact_not_found" })); };
    let (total_size, file_mt_ns, ctype) = (meta.len(), mtime_ns(&meta), guess_content_type(&target));
    let (mut status, mut start, mut end, mut cr) = (StatusCode::OK, 0u64, total_size.saturating_sub(1), None);
    if let Some(rh) = headers.get(header::RANGE).and_then(|v| v.to_str().ok()).map(str::trim).filter(|s| !s.is_empty() && total_size > 0) {
        match parse_http_range(rh, total_size) {
            Ok((s, e)) => { start = s; end = e; status = StatusCode::PARTIAL_CONTENT; cr = Some(format!("bytes {s}-{e}/{total_size}")); }
            Err(()) => {
                let mut resp = Response::new(Body::empty());
                *resp.status_mut() = StatusCode::RANGE_NOT_SATISFIABLE;
                if let Ok(hv) = HeaderValue::from_str(&format!("bytes */{total_size}")) { resp.headers_mut().insert(header::CONTENT_RANGE, hv); }
                resp.headers_mut().insert(header::CONTENT_LENGTH, HeaderValue::from_static("0"));
                return resp;
            }
        }
    }
    let length = if total_size == 0 { 0 } else { end - start + 1 };
    if method == Method::HEAD || length == 0 {
        let mut resp = Response::new(Body::empty());
        apply_stream_headers(&mut resp, status, ctype, length, cr);
        return resp;
    }
    let (cache, tc) = (state.cache.clone(), target.clone());
    let serve_path = tokio::task::spawn_blocking(move || cache.resolve_or_populate(&clean_rel, &tc, total_size, file_mt_ns)).await.unwrap_or(target);
    let Ok(mut file) = tokio::fs::File::open(&serve_path).await else { return json_resp(StatusCode::INTERNAL_SERVER_ERROR, serde_json::json!({ "ok": false, "error": "open_failed" })); };
    if start > 0 && file.seek(SeekFrom::Start(start)).await.is_err() { return json_resp(StatusCode::INTERNAL_SERVER_ERROR, serde_json::json!({ "ok": false, "error": "seek_failed" })); }
    state.bytes_served.fetch_add(length, Ordering::Relaxed);
    let mut resp = Response::new(Body::from_stream(async_file_chunk_stream(file.take(length))));
    apply_stream_headers(&mut resp, status, ctype, length, cr);
    resp
}

fn async_file_chunk_stream<R: tokio::io::AsyncRead + Unpin + Send + 'static>(reader: R) -> impl futures_core::Stream<Item = Result<bytes::Bytes, std::io::Error>> {
    struct ChunkStream<T> { reader: T }
    impl<T: tokio::io::AsyncRead + Unpin> futures_core::Stream for ChunkStream<T> {
        type Item = Result<bytes::Bytes, std::io::Error>;
        fn poll_next(mut self: std::pin::Pin<&mut Self>, cx: &mut std::task::Context<'_>) -> std::task::Poll<Option<Self::Item>> {
            let mut buf = vec![0u8; STREAM_CHUNK_BYTES];
            let mut rbuf = tokio::io::ReadBuf::new(&mut buf);
            match std::pin::Pin::new(&mut self.reader).poll_read(cx, &mut rbuf) {
                std::task::Poll::Pending => std::task::Poll::Pending,
                std::task::Poll::Ready(Err(e)) => std::task::Poll::Ready(Some(Err(e))),
                std::task::Poll::Ready(Ok(())) => {
                    let n = rbuf.filled().len();
                    if n == 0 { std::task::Poll::Ready(None) } else { buf.truncate(n); std::task::Poll::Ready(Some(Ok(bytes::Bytes::from(buf)))) }
                }
            }
        }
    }
    ChunkStream { reader }
}

async fn handle_vault_index(ConnectInfo(peer): ConnectInfo<SocketAddr>, State(state): State<Arc<AppState>>, headers: HeaderMap, Query(q): Query<HashMap<String, String>>) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) && !check_bearer(&headers, &state.bearer_token) { return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "error": "forbidden" })); }
    let since_ns = q.get("since_ns").and_then(|s| s.parse::<u64>().ok()).unwrap_or(0);
    let idx = Arc::clone(&state.vault_index);
    let payload = tokio::task::spawn_blocking(move || idx.delta_since(since_ns)).await.unwrap_or_else(|_| serde_json::json!({ "cursor_ns": since_ns, "total_indexed": 0, "delta": {} }));
    let mut resp = json_resp(StatusCode::OK, payload);
    resp.headers_mut().insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    resp
}

async fn handle_vault_tar(ConnectInfo(peer): ConnectInfo<SocketAddr>, State(state): State<Arc<AppState>>, headers: HeaderMap, Query(q): Query<HashMap<String, String>>) -> Response {
    state.requests_total.fetch_add(1, Ordering::Relaxed);
    if !check_lan_guard(peer, &state) && !check_bearer(&headers, &state.bearer_token) { return json_resp(StatusCode::FORBIDDEN, serde_json::json!({ "error": "forbidden" })); }
    let rel = q.get("rel").map(|s| s.trim().trim_start_matches('/').to_string()).unwrap_or_default();
    let Ok((_, target_dir)) = validate_and_resolve_rel_path(&state.artifact_root, &rel, &["accounts", "revs"]) else { return json_resp(StatusCode::NOT_FOUND, serde_json::json!({ "error": "invalid_vault_rel" })); };
    if !target_dir.is_dir() { return json_resp(StatusCode::NOT_FOUND, serde_json::json!({ "error": "invalid_vault_rel" })); }
    let tar_res = tokio::task::spawn_blocking(move || -> Result<Vec<u8>, String> {
        let mut buf = Vec::new();
        {
            let mut builder = tar::Builder::new(&mut buf);
            let mut files: Vec<PathBuf> = fs::read_dir(&target_dir).map_err(|e| e.to_string())?.flatten().map(|e| e.path()).filter(|p| p.is_file()).collect();
            files.sort();
            for fp in files {
                if let Some(name) = fp.file_name().and_then(|n| n.to_str()).filter(|n| !n.starts_with('.')) {
                    builder.append_path_with_name(&fp, name).map_err(|e| e.to_string())?;
                }
            }
            builder.finish().map_err(|e| e.to_string())?;
        }
        Ok(buf)
    }).await;
    match tar_res {
        Ok(Ok(bytes)) => {
            let len = bytes.len() as u64;
            state.bytes_served.fetch_add(len, Ordering::Relaxed);
            let mut resp = Response::new(Body::from(bytes));
            apply_stream_headers(&mut resp, StatusCode::OK, "application/x-tar", len, None);
            resp
        }
        _ => json_resp(StatusCode::INTERNAL_SERVER_ERROR, serde_json::json!({ "error": "tar_build_failed" })),
    }
}

fn default_path(env_keys: &[&str], home_rel: &str, tmp_name: &str) -> PathBuf {
    for k in env_keys {
        if let Some(v) = std::env::var(k).ok().or_else(|| env_setting(k)).map(|s| s.trim().to_string()).filter(|s| !s.is_empty()) {
            return PathBuf::from(v);
        }
    }
    std::env::var_os("HOME").map(|h| PathBuf::from(h).join(home_rel)).unwrap_or_else(|| std::env::temp_dir().join(tmp_name))
}

fn load_bearer_token(explicit: Option<PathBuf>) -> Option<String> {
    env_setting("state_bearer_token").map(|s| s.trim().to_string()).filter(|s| !s.is_empty()).or_else(|| {
        explicit.or_else(|| env_setting("state_token_file").filter(|s| !s.trim().is_empty()).map(PathBuf::from))
            .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".config/opl/matrix-state-api.token")))
            .and_then(|p| fs::read_to_string(p).ok()).map(|s| s.trim().to_string()).filter(|s| !s.is_empty())
    })
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    let listen = parse_arg(&args, "--listen").or_else(|| env_setting("artifactd_bind").filter(|s| !s.trim().is_empty())).unwrap_or_else(|| "0.0.0.0:18926".into());
    let artifact_root = parse_arg(&args, "--artifact-root").map(PathBuf::from).unwrap_or_else(|| default_path(&["OPL_ARTIFACT_ROOT", "OPL_CONTENT_VAULT_ROOT"], ".opl/autocast-state/artifact-vault", "opl-artifact-vault"));
    let cache_dir = parse_arg(&args, "--cache-dir").map(PathBuf::from).unwrap_or_else(|| default_path(&["artifactd_cache_dir"], ".opl/cache/artifactd-lru", "opl-artifactd-lru"));
    let cache_max_mib: u64 = parse_arg(&args, "--cache-max-mib").and_then(|s| s.parse().ok()).or_else(|| env_setting("artifactd_cache_max_mib").and_then(|s| s.parse().ok())).unwrap_or(12288);
    let bearer_token = load_bearer_token(parse_arg(&args, "--token-file").map(PathBuf::from));
    let lan_only = env_setting("artifactd_lan_only").as_deref() != Some("0");
    let index_cache_file = parse_arg(&args, "--index-cache").map(PathBuf::from).unwrap_or_else(|| default_path(&["vault_meta_index_path"], ".opl/cache/artifactd_vault_index.json", "opl_vault_bundle_meta_index.json"));
    let vault_index = VaultBundleIndex::new(artifact_root.clone(), index_cache_file);
    { let warm = Arc::clone(&vault_index); tokio::task::spawn_blocking(move || warm.trigger_refresh_if_stale(1)); }

    let state = Arc::new(AppState {
        artifact_root: artifact_root.clone(), bearer_token, lan_only, binary_sha256: compute_self_binary_sha256(),
        started_at: Instant::now(), cache: NvmeLruCache::new(cache_dir.clone(), cache_max_mib.saturating_mul(1024 * 1024)),
        vault_index, bytes_served: AtomicU64::new(0), requests_total: AtomicU64::new(0),
    });
    let app = Router::new()
        .route("/healthz", get(healthz))
        .route("/v1/artifacts/{*rel_uri}", get(handle_v1_artifacts).head(handle_v1_artifacts))
        .route("/vault-index.json", get(handle_vault_index)).route("/vault-tar", get(handle_vault_tar))
        .with_state(state);
    let listener = tokio::net::TcpListener::bind(&listen).await.expect("opl-artifactd bind failed");
    eprintln!("{}", serde_json::json!({ "event": "opl_artifactd_started", "listen": listen, "artifactRoot": artifact_root, "cacheDir": cache_dir, "cacheMaxMib": cache_max_mib, "lanOnly": lan_only }));
    axum::serve(listener, app.into_make_service_with_connect_info::<SocketAddr>()).await.expect("opl-artifactd serve failed");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn artifactd_ranges_paths_ips_and_lru_cache() {
        assert_eq!(parse_http_range("bytes=0-9", 100), Ok((0, 9)));
        assert_eq!(parse_http_range("bytes=90-", 100), Ok((90, 99)));
        assert_eq!(parse_http_range("bytes=90-500", 100), Ok((90, 99)));
        assert_eq!(parse_http_range("bytes=-15", 100), Ok((85, 99)));
        for bad in ["bytes=100-110", "bytes=20-10", "bytes=-", "bytes=0-5,10-15"] { assert!(parse_http_range(bad, 100).is_err()); }

        let tmp = std::env::temp_dir().join(format!("opl_art_t_{}", uuid::Uuid::new_v4().simple()));
        fs::create_dir_all(tmp.join("cas/audio")).unwrap(); fs::create_dir_all(tmp.join("state-mirror")).unwrap();
        fs::write(tmp.join("cas/audio/sample.flac"), b"flac").unwrap(); fs::write(tmp.join("state-mirror/latest.json"), b"{}").unwrap();
        assert_eq!(validate_and_resolve_rel_path(&tmp, "cas/audio/sample.flac", &["cas", "revs"]).unwrap().0, "cas/audio/sample.flac");
        for bad in ["state-mirror/latest.json", "cas/../state-mirror/latest.json", "/etc/passwd"] {
            assert_eq!(validate_and_resolve_rel_path(&tmp, bad, &["cas", "revs"]).unwrap_err(), StatusCode::FORBIDDEN);
        }
        assert_eq!(validate_and_resolve_rel_path(&tmp, "cas/audio/missing.flac", &["cas", "revs"]).unwrap_err(), StatusCode::NOT_FOUND);
        assert!(is_trusted_lan_or_tailscale("127.0.0.1".parse().unwrap()));
        assert!(is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(192, 168, 0, 10))));
        assert!(is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(100, 64, 0, 1))));
        assert!(!is_trusted_lan_or_tailscale("8.8.8.8".parse().unwrap()) && !is_trusted_lan_or_tailscale(IpAddr::V4(std::net::Ipv4Addr::new(100, 128, 0, 1))));

        let cache = NvmeLruCache::new(tmp.join("cache"), 250);
        let (f1, f2, f3) = (tmp.join("a.bin"), tmp.join("b.bin"), tmp.join("c.bin"));
        for (f, b) in [(&f1, b'1'), (&f2, b'2'), (&f3, b'3')] { fs::write(f, vec![b; 100]).unwrap(); }
        let p1 = cache.resolve_or_populate("cas/a.bin", &f1, 100, 1);
        assert_ne!(p1, f1); assert_eq!(p1, cache.resolve_or_populate("cas/a.bin", &f1, 100, 1));
        std::thread::sleep(std::time::Duration::from_millis(15)); cache.resolve_or_populate("cas/b.bin", &f2, 100, 2);
        std::thread::sleep(std::time::Duration::from_millis(15)); cache.resolve_or_populate("cas/c.bin", &f3, 100, 3);
        let (entries, bytes, hits, misses) = cache.stats();
        assert!(bytes <= 250 && entries <= 2 && hits == 1 && misses == 3);
        let _ = fs::remove_dir_all(&tmp);
    }
}
