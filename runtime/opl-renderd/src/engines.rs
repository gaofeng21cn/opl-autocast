//! Pluggable animation engine registry & manifest resolver (v0.6.0).
//! Unknown manifest fields are intentionally ignored for forward compatibility.

use crate::qa50::QaProfile;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::process::Command;

pub const DEFAULT_ENGINE_ID: &str = "papercut_theatre";

#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct EngineManifest {
    #[serde(default)] pub schema: Option<String>,
    pub engine_id: String,
    #[serde(default = "default_semver")] pub semver: String,
    #[serde(default)] pub display_name: Option<String>,
    #[serde(default)] pub description: Option<String>,
    #[serde(default = "default_protocol")] pub protocol: String,
    #[serde(default)] pub uses_skia_warm_pool: bool,
    #[serde(default)] pub command: Vec<String>,
    #[serde(default)] pub styles: Vec<String>,
    #[serde(default)] pub required_capabilities: Vec<String>,
    #[serde(default)] pub optional_capabilities: Vec<String>,
    #[serde(default)] pub qa_profile: Option<String>,
    #[serde(default)] pub maturity: Option<String>,
    #[serde(default)] pub digest_paths: Vec<String>,
}

fn default_semver() -> String { "0.1.0".into() }
fn default_protocol() -> String { "raw_rgba_stream".into() }

#[derive(Debug, Clone)]
pub struct EnginePlugin {
    pub manifest: EngineManifest,
    pub engine_dir: PathBuf,
    pub qa_profile: QaProfile,
    pub manifest_sha256: String,
    pub available: bool,
    pub missing_capabilities: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct EngineHealthEntry {
    pub engine_id: String,
    pub semver: String,
    pub display_name: String,
    pub protocol: String,
    pub uses_skia_warm_pool: bool,
    pub styles: Vec<String>,
    pub required_capabilities: Vec<String>,
    pub optional_capabilities: Vec<String>,
    pub missing_capabilities: Vec<String>,
    pub available: bool,
    pub maturity: String,
    pub manifest_sha256: String,
    pub qa_profile_id: String,
}

#[derive(Debug, Clone)]
pub struct EngineRegistry { plugins: BTreeMap<String, EnginePlugin> }

fn sha256_file_hex(path: &Path) -> Option<String> {
    Some(format!("{:x}", Sha256::digest(std::fs::read(path).ok()?)))
}

fn hash_path_recursive(base: &Path, target: &Path, agg: &mut Sha256) {
    if target.is_file() {
        let rel = target.strip_prefix(base).unwrap_or(target).to_string_lossy().replace('\\', "/");
        if let Some(sh) = sha256_file_hex(target) { agg.update(format!("{rel}:{sh}\n").as_bytes()); }
        return;
    }
    if target.is_dir() {
        let mut items: Vec<PathBuf> = std::fs::read_dir(target).ok().into_iter().flatten().flatten().map(|e| e.path()).collect();
        items.sort();
        for p in items {
            let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
            if !matches!(name, "node_modules" | "__pycache__" | ".git" | "target" | ".cache" | "dist") {
                hash_path_recursive(base, &p, agg);
            }
        }
    }
}

fn compute_plugin_digest(engine_dir: &Path, manifest: &EngineManifest) -> String {
    let mut agg = Sha256::new();
    if let Some(sh) = sha256_file_hex(&engine_dir.join("engine.manifest.json")) {
        agg.update(format!("engine.manifest.json:{sh}\n").as_bytes());
    }
    if let Some(ref qp) = manifest.qa_profile {
        if let Some(sh) = sha256_file_hex(&engine_dir.join(qp)) { agg.update(format!("qa_profile:{sh}\n").as_bytes()); }
    }
    if manifest.digest_paths.is_empty() {
        hash_path_recursive(engine_dir, engine_dir, &mut agg);
    } else {
        for rel in &manifest.digest_paths {
            let p = engine_dir.join(rel);
            if p.exists() { hash_path_recursive(engine_dir, &p, &mut agg); } else { agg.update(format!("{rel}:MISSING\n").as_bytes()); }
        }
    }
    format!("{:x}", agg.finalize())
}

fn configured_file(setting_key: &str) -> Option<String> {
    crate::pipeline::renderd_setting(setting_key).map(|s| s.trim().to_string()).filter(|s| !s.is_empty() && Path::new(s).is_file())
}

pub fn resolve_manim_python() -> Option<String> {
    configured_file("manim_python")
        .or_else(|| std::env::var("HOME").ok().map(|h| Path::new(&h).join(".opl/venvs/manim/bin/python")).filter(|p| p.is_file()).map(|p| p.to_string_lossy().into_owned()))
        .or_else(|| which_bin("manim").and_then(|_| which_bin("python3")))
}

pub fn resolve_blender_bin() -> Option<String> {
    configured_file("blender_bin")
        .or_else(|| Path::new("/Applications/Blender.app/Contents/MacOS/Blender").is_file().then(|| "/Applications/Blender.app/Contents/MacOS/Blender".into()))
        .or_else(|| which_bin("blender"))
}

pub fn resolve_python_bin() -> String {
    crate::pipeline::renderd_setting("python_bin").map(|s| s.trim().to_string()).filter(|s| !s.is_empty())
        .or_else(|| which_bin("python3")).unwrap_or_else(|| "python3".into())
}

fn which_bin(name: &str) -> Option<String> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        for cand in [dir.join(name), #[cfg(windows)] dir.join(format!("{name}.exe"))] {
            if cand.is_file() { return Some(cand.to_string_lossy().into_owned()); }
        }
    }
    None
}

fn node_pkg_exists(wb: &Path, pkg: &str) -> bool {
    wb.join("node_modules").join(pkg).exists()
        || wb.parent().map(|p| p.join("engines/node_modules").join(pkg).exists()).unwrap_or(false)
}

fn find_playwright_browsers_json(wb: &Path) -> Option<PathBuf> {
    let mut cands = vec![wb.join("node_modules/playwright-core/browsers.json"), wb.join("node_modules/playwright/node_modules/playwright-core/browsers.json")];
    if let Some(p) = wb.parent() { cands.insert(1, p.join("engines/node_modules/playwright-core/browsers.json")); }
    cands.into_iter().find(|p| p.is_file())
}

fn parse_chromium_revision(doc: &serde_json::Value) -> Option<(&'static str, String)> {
    let mut fallback: Option<String> = None;
    for entry in doc.get("browsers")?.as_array()? {
        let name = entry.get("name").and_then(|v| v.as_str()).unwrap_or("");
        let rev = entry.get("revision").and_then(|v| v.as_str()).unwrap_or("").trim();
        if rev.is_empty() { continue; }
        if name == "chromium-headless-shell" { return Some(("chromium_headless_shell", rev.into())); }
        if name == "chromium" && fallback.is_none() { fallback = Some(rev.into()); }
    }
    fallback.map(|r| ("chromium", r))
}

fn resolve_playwright_cache_root(bj_parent: &Path, pw_path: Option<&str>, home: Option<&str>, xdg: Option<&str>, local_app: Option<&str>) -> Option<PathBuf> {
    if let Some(t) = pw_path.map(str::trim).filter(|s| !s.is_empty()) {
        return Some(if t == "0" { bj_parent.join(".local-browsers") } else { PathBuf::from(t) });
    }
    let _ = (xdg, local_app);
    #[cfg(target_os = "macos")]
    return home.filter(|s| !s.trim().is_empty()).map(|h| PathBuf::from(h).join("Library/Caches/ms-playwright"));
    #[cfg(target_os = "linux")]
    return xdg.filter(|s| !s.trim().is_empty()).map(|d| PathBuf::from(d).join("ms-playwright"))
        .or_else(|| home.filter(|s| !s.trim().is_empty()).map(|h| PathBuf::from(h).join(".cache/ms-playwright")));
    #[cfg(target_os = "windows")]
    return local_app.filter(|s| !s.trim().is_empty()).map(|d| PathBuf::from(d).join("ms-playwright"));
    #[cfg(not(any(target_os = "macos", target_os = "linux", target_os = "windows")))]
    return home.filter(|s| !s.trim().is_empty()).map(|h| PathBuf::from(h).join(".cache/ms-playwright"));
}

fn is_executable_file(path: &Path) -> bool {
    let Ok(meta) = std::fs::metadata(path) else { return false; };
    if !meta.is_file() { return false; }
    #[cfg(unix)]
    { use std::os::unix::fs::PermissionsExt; return meta.permissions().mode() & 0o111 != 0; }
    #[cfg(not(unix))]
    { true }
}

fn find_executable_in_dir(dir: &Path, names: &[&str], depth: usize) -> bool {
    if depth > 3 { return false; }
    let Ok(entries) = std::fs::read_dir(dir) else { return false; };
    entries.flatten().any(|e| {
        let p = e.path();
        if p.is_file() {
            p.file_name().and_then(|n| n.to_str()).map(|n| names.contains(&n) && is_executable_file(&p)).unwrap_or(false)
        } else {
            p.is_dir() && depth < 3 && find_executable_in_dir(&p, names, depth + 1)
        }
    })
}

fn has_playwright_chromium_binary_with_env(wb: &Path, chrome_ov: Option<&str>, chrome_p: Option<&str>, pw_p: Option<&str>, home: Option<&str>, xdg: Option<&str>, local_app: Option<&str>) -> bool {
    if [chrome_ov, chrome_p].into_iter().flatten().any(|r| !r.trim().is_empty() && Path::new(r.trim()).is_file()) {
        return true;
    }
    let Some(bj_path) = find_playwright_browsers_json(wb) else { return false; };
    let Ok(parsed) = std::fs::read_to_string(&bj_path).and_then(|s| serde_json::from_str::<serde_json::Value>(&s).map_err(Into::into)) else { return false; };
    let Some((pfx, rev)) = parse_chromium_revision(&parsed) else { return false; };
    let Some(cache) = bj_path.parent().and_then(|p| resolve_playwright_cache_root(p, pw_p, home, xdg, local_app)) else { return false; };
    let rev_dir = cache.join(format!("{pfx}-{rev}"));
    if !rev_dir.is_dir() { return false; }
    let exe_names: &[&str] = if pfx == "chromium_headless_shell" {
        &["chrome-headless-shell", "headless_shell", "chrome-headless-shell.exe", "headless_shell.exe"]
    } else {
        &["chrome", "chrome.exe", "Google Chrome for Testing", "Chromium"]
    };
    find_executable_in_dir(&rev_dir, exe_names, 0)
}

pub fn has_playwright_chromium_binary(wb: &Path) -> bool {
    has_playwright_chromium_binary_with_env(
        wb,
        crate::pipeline::renderd_setting("three_chrome_bin").as_deref(),
        std::env::var("CHROME_PATH").ok().as_deref(),
        std::env::var("PLAYWRIGHT_BROWSERS_PATH").ok().as_deref(),
        std::env::var("HOME").ok().as_deref(),
        std::env::var("XDG_CACHE_HOME").ok().as_deref(),
        std::env::var("LOCALAPPDATA").ok().as_deref(),
    )
}

fn check_capability(cap: &str, wb: &Path, node_bin: &str) -> bool {
    match cap {
        "node" => Path::new(node_bin).is_file() || which_bin(node_bin).is_some(),
        "python3" | "python" => { let py = resolve_python_bin(); which_bin(&py).is_some() || Path::new(&py).is_file() }
        "ffmpeg" => which_bin("ffmpeg").is_some(),
        "skia_canvas" => node_pkg_exists(wb, "skia-canvas"),
        "roughjs" => node_pkg_exists(wb, "roughjs"),
        "d3" => node_pkg_exists(wb, "d3-shape") && node_pkg_exists(wb, "d3-scale"),
        "three" => node_pkg_exists(wb, "three"),
        "ws" => node_pkg_exists(wb, "ws"),
        "playwright_webgl" => node_pkg_exists(wb, "playwright") && node_pkg_exists(wb, "three") && has_playwright_chromium_binary(wb),
        "python_manim" => resolve_manim_python().map(|py| Command::new(py).args(["-c", "import manim"]).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).status().map(|s| s.success()).unwrap_or(false)).unwrap_or(false),
        "blender_bpy" => resolve_blender_bin().is_some(),
        "comfyui_local" => false,
        _ => true,
    }
}

fn load_qa_profile(engine_dir: &Path, manifest: &EngineManifest) -> QaProfile {
    manifest.qa_profile.as_ref()
        .and_then(|rel| std::fs::read_to_string(engine_dir.join(rel)).ok())
        .and_then(|raw| serde_json::from_str::<QaProfile>(&raw).ok())
        .unwrap_or_else(|| if manifest.engine_id == DEFAULT_ENGINE_ID { QaProfile::papercut_default() } else { QaProfile::full_frame_default(&manifest.engine_id) })
}

fn collect_manifests(root: &Path, out: &mut Vec<PathBuf>) {
    if !root.exists() { return; }
    if root.is_file() && root.file_name().and_then(|n| n.to_str()) == Some("engine.manifest.json") { out.push(root.to_path_buf()); return; }
    let direct = root.join("engine.manifest.json");
    if direct.is_file() { out.push(direct); return; }
    if let Ok(entries) = std::fs::read_dir(root) {
        let mut dirs: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
        dirs.sort();
        for d in dirs {
            let mf = d.join("engine.manifest.json");
            if mf.is_file() { out.push(mf); }
        }
    }
}

impl EngineRegistry {
    pub fn discover(wb: &Path, node_bin: &str) -> Self { Self::discover_with_extra(wb, node_bin, &[]) }

    pub fn discover_with_extra(wb: &Path, node_bin: &str, extra_roots: &[PathBuf]) -> Self {
        let mut roots = Vec::new();
        if let Some(p) = wb.parent() { roots.push(p.join("engines")); }
        roots.push(wb.join("engines"));
        if let Some(ep) = crate::pipeline::renderd_setting("engine_plugin_paths") {
            roots.extend(std::env::split_paths(&ep).filter(|p| !p.as_os_str().is_empty()));
        }
        roots.extend(extra_roots.iter().cloned());
        let mut mfs = Vec::new();
        for r in &roots { collect_manifests(r, &mut mfs); }
        let mut plugins = BTreeMap::new();
        for mf in mfs {
            let (Some(engine_dir), Ok(raw)) = (mf.parent().map(Path::to_path_buf), std::fs::read_to_string(&mf)) else { continue; };
            let Ok(manifest) = serde_json::from_str::<EngineManifest>(&raw) else { continue; };
            let engine_id = manifest.engine_id.trim().to_string();
            if engine_id.is_empty() { continue; }
            let missing_capabilities: Vec<String> = manifest.required_capabilities.iter().filter(|c| !check_capability(c, wb, node_bin)).cloned().collect();
            let available = missing_capabilities.is_empty();
            let manifest_sha256 = compute_plugin_digest(&engine_dir, &manifest);
            let qa_profile = load_qa_profile(&engine_dir, &manifest);
            plugins.insert(engine_id, EnginePlugin { manifest, engine_dir, qa_profile, manifest_sha256, available, missing_capabilities });
        }
        plugins.entry(DEFAULT_ENGINE_ID.into()).or_insert_with(|| EnginePlugin {
            manifest: EngineManifest {
                schema: Some("opl.autocast.animation_engine.v1".into()), engine_id: DEFAULT_ENGINE_ID.into(), semver: "2.6.0".into(),
                display_name: Some("2.5头身立体剪纸剧场".into()), description: Some("Builtin fallback papercut_theatre descriptor".into()),
                protocol: "raw_rgba_stream".into(), uses_skia_warm_pool: true,
                command: vec!["{node}".into(), "{workbench_dir}/scripts/skia_raw_stream.mjs".into(), "{config}".into()],
                styles: ["papercut_theatre", "papercut_theatre_en", "papercut_theatre_yue", "papercut_theatre_sjn"].into_iter().map(String::from).collect(),
                required_capabilities: vec!["node".into(), "skia_canvas".into()], optional_capabilities: vec![], qa_profile: None,
                maturity: Some("production".into()), digest_paths: vec![],
            },
            engine_dir: wb.to_path_buf(), qa_profile: QaProfile::papercut_default(),
            manifest_sha256: "builtin-fallback".into(), available: true, missing_capabilities: vec![],
        });
        Self { plugins }
    }

    pub fn get(&self, engine_id: &str) -> Option<&EnginePlugin> { self.plugins.get(engine_id) }

    pub fn to_health_map(&self) -> BTreeMap<String, EngineHealthEntry> {
        self.plugins.iter().map(|(id, p)| (id.clone(), EngineHealthEntry {
            engine_id: p.manifest.engine_id.clone(), semver: p.manifest.semver.clone(),
            display_name: p.manifest.display_name.clone().unwrap_or_else(|| p.manifest.engine_id.clone()),
            protocol: p.manifest.protocol.clone(), uses_skia_warm_pool: p.manifest.uses_skia_warm_pool,
            styles: p.manifest.styles.clone(), required_capabilities: p.manifest.required_capabilities.clone(),
            optional_capabilities: p.manifest.optional_capabilities.clone(), missing_capabilities: p.missing_capabilities.clone(),
            available: p.available, maturity: p.manifest.maturity.clone().unwrap_or_else(|| "experimental".into()),
            manifest_sha256: p.manifest_sha256.clone(),
            qa_profile_id: p.qa_profile.profile_id.clone().unwrap_or_else(|| p.manifest.engine_id.clone()),
        })).collect()
    }

    pub fn resolve_command(plugin: &EnginePlugin, wb: &Path, node_bin: &str, cfg_path: &Path) -> Result<Vec<String>, String> {
        if plugin.manifest.command.is_empty() { return Err(format!("引擎 {} 未声明 command", plugin.manifest.engine_id)); }
        let py = resolve_python_bin();
        let mpy = resolve_manim_python().unwrap_or_else(|| py.clone());
        let bl = resolve_blender_bin().unwrap_or_else(|| "blender".into());
        let (ed, wd, cf) = (plugin.engine_dir.to_string_lossy(), wb.to_string_lossy(), cfg_path.to_string_lossy());
        Ok(plugin.manifest.command.iter().map(|t| {
            t.replace("{node}", node_bin).replace("{python}", &py).replace("{manim_python}", &mpy)
                .replace("{blender}", &bl).replace("{engine_dir}", &ed).replace("{workbench_dir}", &wd).replace("{config}", &cf)
        }).collect())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    struct TmpGuard(PathBuf);
    impl TmpGuard {
        fn new(pfx: &str) -> Self { let p = std::env::temp_dir().join(format!("{pfx}_{}", uuid::Uuid::new_v4())); fs::create_dir_all(&p).unwrap(); Self(p) }
    }
    impl Drop for TmpGuard { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }

    fn setup_wb(root: &Path) -> PathBuf {
        let wb = root.join("workbench");
        for sub in ["playwright-core", "playwright", "three"] { fs::create_dir_all(wb.join("node_modules").join(sub)).unwrap(); }
        fs::write(wb.join("node_modules/playwright-core/browsers.json"), r#"{"browsers":[{"name":"chromium","revision":"1243"},{"name":"chromium-headless-shell","revision":"1243"}]}"#).unwrap();
        wb
    }

    fn write_bin(dir: &Path, name: &str, mode: u32) -> PathBuf {
        fs::create_dir_all(dir).unwrap();
        let p = dir.join(name);
        fs::write(&p, b"#!/bin/sh\n").unwrap();
        #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; fs::set_permissions(&p, fs::Permissions::from_mode(mode)).unwrap(); }
        p
    }

    #[test]
    fn playwright_chromium_probe_matrix() {
        let tmp = TmpGuard::new("opl_pw_matrix");
        let wb = setup_wb(&tmp.0);
        let cache = tmp.0.join("cache");
        fs::create_dir_all(&cache).unwrap();
        let cstr = cache.to_str().unwrap();
        assert!(!has_playwright_chromium_binary_with_env(&wb, None, None, Some(cstr), None, None, None));
        let custom = write_bin(&tmp.0, "custom-chrome", 0o755);
        assert!(has_playwright_chromium_binary_with_env(&wb, Some(custom.to_str().unwrap()), None, Some(cstr), None, None, None));
        write_bin(&cache.join("chromium_headless_shell-1217/chrome-headless-shell-linux64"), "chrome-headless-shell", 0o755);
        write_bin(&cache.join("chromium-1243/chrome-linux64"), "chrome", 0o755);
        assert!(!has_playwright_chromium_binary_with_env(&wb, None, None, Some(cstr), None, None, None));
        let exe = write_bin(&cache.join("chromium_headless_shell-1243/chrome-headless-shell-linux64"), "chrome-headless-shell", 0o644);
        #[cfg(unix)] assert!(!has_playwright_chromium_binary_with_env(&wb, None, None, Some(cstr), None, None, None));
        #[cfg(unix)] { use std::os::unix::fs::PermissionsExt; fs::set_permissions(&exe, fs::Permissions::from_mode(0o755)).unwrap(); }
        let _ = exe;
        assert!(has_playwright_chromium_binary_with_env(&wb, None, None, Some(cstr), None, None, None));
    }
}
