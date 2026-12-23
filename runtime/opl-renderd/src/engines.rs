//! Pluggable animation engine registry & manifest resolver (v0.6.0).
//!
//! Discovers engine plugins from:
//! 1. `<workbench_dir>/../engines/*/engine.manifest.json`
//! 2. `<workbench_dir>/engines/*/engine.manifest.json`
//! 3. `OPL_ENGINE_PLUGIN_PATHS` (OS path-list separated directories containing plugins or manifests)
//!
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
    #[serde(default)]
    pub schema: Option<String>,
    pub engine_id: String,
    #[serde(default = "default_semver")]
    pub semver: String,
    #[serde(default)]
    pub display_name: Option<String>,
    #[serde(default)]
    pub description: Option<String>,
    #[serde(default = "default_protocol")]
    pub protocol: String,
    #[serde(default)]
    pub uses_skia_warm_pool: bool,
    #[serde(default)]
    pub command: Vec<String>,
    #[serde(default)]
    pub styles: Vec<String>,
    #[serde(default)]
    pub required_capabilities: Vec<String>,
    #[serde(default)]
    pub optional_capabilities: Vec<String>,
    #[serde(default)]
    pub qa_profile: Option<String>,
    #[serde(default)]
    pub maturity: Option<String>,
    #[serde(default)]
    pub digest_paths: Vec<String>,
}

fn default_semver() -> String {
    "0.1.0".into()
}

fn default_protocol() -> String {
    "raw_rgba_stream".into()
}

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
pub struct EngineRegistry {
    plugins: BTreeMap<String, EnginePlugin>,
}

fn sha256_file_hex(path: &Path) -> Option<String> {
    let bytes = std::fs::read(path).ok()?;
    let mut h = Sha256::new();
    h.update(&bytes);
    Some(format!("{:x}", h.finalize()))
}

fn hash_path_recursive(base: &Path, target: &Path, agg: &mut Sha256) {
    if target.is_file() {
        let rel = target
            .strip_prefix(base)
            .unwrap_or(target)
            .to_string_lossy()
            .replace('\\', "/");
        if let Some(sh) = sha256_file_hex(target) {
            agg.update(format!("{rel}:{sh}\n").as_bytes());
        }
        return;
    }
    if target.is_dir() {
        let mut items: Vec<PathBuf> = std::fs::read_dir(target)
            .ok()
            .into_iter()
            .flatten()
            .flatten()
            .map(|e| e.path())
            .collect();
        items.sort();
        for p in items {
            let name = p.file_name().and_then(|n| n.to_str()).unwrap_or("");
            if matches!(name, "node_modules" | "__pycache__" | ".git" | "target" | ".cache" | "dist") {
                continue;
            }
            hash_path_recursive(base, &p, agg);
        }
    }
}

fn compute_plugin_digest(engine_dir: &Path, manifest: &EngineManifest) -> String {
    let mut agg = Sha256::new();
    let manifest_path = engine_dir.join("engine.manifest.json");
    if let Some(sh) = sha256_file_hex(&manifest_path) {
        agg.update(format!("engine.manifest.json:{sh}\n").as_bytes());
    }
    if let Some(ref qp) = manifest.qa_profile {
        let qp_path = engine_dir.join(qp);
        if let Some(sh) = sha256_file_hex(&qp_path) {
            agg.update(format!("qa_profile:{sh}\n").as_bytes());
        }
    }
    if manifest.digest_paths.is_empty() {
        hash_path_recursive(engine_dir, engine_dir, &mut agg);
    } else {
        for rel in &manifest.digest_paths {
            let p = engine_dir.join(rel);
            if p.exists() {
                hash_path_recursive(engine_dir, &p, &mut agg);
            } else {
                agg.update(format!("{rel}:MISSING\n").as_bytes());
            }
        }
    }
    format!("{:x}", agg.finalize())
}

pub fn resolve_manim_python() -> Option<String> {
    if let Ok(p) = std::env::var("OPL_MANIM_PYTHON") {
        let t = p.trim();
        if !t.is_empty() && Path::new(t).is_file() {
            return Some(t.to_string());
        }
    }
    if let Ok(home) = std::env::var("HOME") {
        let cand = Path::new(&home).join(".opl/venvs/manim/bin/python");
        if cand.is_file() {
            return Some(cand.to_string_lossy().to_string());
        }
    }
    which_bin("manim").and_then(|_| which_bin("python3"))
}

pub fn resolve_blender_bin() -> Option<String> {
    if let Ok(p) = std::env::var("OPL_BLENDER_BIN") {
        let t = p.trim();
        if !t.is_empty() && Path::new(t).is_file() {
            return Some(t.to_string());
        }
    }
    let mac_app = "/Applications/Blender.app/Contents/MacOS/Blender";
    if Path::new(mac_app).is_file() {
        return Some(mac_app.to_string());
    }
    which_bin("blender")
}

pub fn resolve_python_bin() -> String {
    if let Ok(p) = std::env::var("OPL_PYTHON_BIN") {
        let t = p.trim();
        if !t.is_empty() {
            return t.to_string();
        }
    }
    which_bin("python3").unwrap_or_else(|| "python3".into())
}

fn which_bin(name: &str) -> Option<String> {
    let path_var = std::env::var_os("PATH")?;
    for dir in std::env::split_paths(&path_var) {
        let cand = dir.join(name);
        if cand.is_file() {
            return Some(cand.to_string_lossy().to_string());
        }
        #[cfg(windows)]
        {
            let exe = dir.join(format!("{name}.exe"));
            if exe.is_file() {
                return Some(exe.to_string_lossy().to_string());
            }
        }
    }
    None
}

fn node_pkg_exists(workbench_dir: &Path, pkg: &str) -> bool {
    let nm = workbench_dir.join("node_modules");
    if nm.join(pkg).exists() {
        return true;
    }
    if let Some(parent) = workbench_dir.parent() {
        if parent.join("engines/node_modules").join(pkg).exists() {
            return true;
        }
    }
    false
}

fn check_capability(cap: &str, workbench_dir: &Path, node_bin: &str) -> bool {
    match cap {
        "node" => Path::new(node_bin).is_file() || which_bin(node_bin).is_some(),
        "python3" | "python" => which_bin(&resolve_python_bin()).is_some() || Path::new(&resolve_python_bin()).is_file(),
        "ffmpeg" => which_bin("ffmpeg").is_some(),
        "skia_canvas" => node_pkg_exists(workbench_dir, "skia-canvas"),
        "roughjs" => node_pkg_exists(workbench_dir, "roughjs"),
        "d3" => node_pkg_exists(workbench_dir, "d3-shape") && node_pkg_exists(workbench_dir, "d3-scale"),
        "three" => node_pkg_exists(workbench_dir, "three"),
        "ws" => node_pkg_exists(workbench_dir, "ws"),
        "playwright_webgl" => node_pkg_exists(workbench_dir, "playwright") && node_pkg_exists(workbench_dir, "three"),
        "python_manim" => resolve_manim_python()
            .map(|py| {
                Command::new(py)
                    .args(["-c", "import manim"])
                    .stdout(std::process::Stdio::null())
                    .stderr(std::process::Stdio::null())
                    .status()
                    .map(|s| s.success())
                    .unwrap_or(false)
            })
            .unwrap_or(false),
        "blender_bpy" => resolve_blender_bin().is_some(),
        "comfyui_local" => false,
        _ => true, // unknown capabilities remain open/advisory
    }
}

fn load_qa_profile(engine_dir: &Path, manifest: &EngineManifest) -> QaProfile {
    if let Some(ref qp_rel) = manifest.qa_profile {
        let qp_path = engine_dir.join(qp_rel);
        if let Ok(raw) = std::fs::read_to_string(&qp_path) {
            if let Ok(parsed) = serde_json::from_str::<QaProfile>(&raw) {
                return parsed;
            }
        }
    }
    if manifest.engine_id == DEFAULT_ENGINE_ID {
        QaProfile::papercut_default()
    } else {
        QaProfile::full_frame_default(&manifest.engine_id)
    }
}

fn collect_manifest_paths_from_root(root: &Path, out: &mut Vec<PathBuf>) {
    if !root.exists() {
        return;
    }
    if root.is_file() && root.file_name().and_then(|n| n.to_str()) == Some("engine.manifest.json") {
        out.push(root.to_path_buf());
        return;
    }
    let direct = root.join("engine.manifest.json");
    if direct.is_file() {
        out.push(direct);
        return;
    }
    if let Ok(entries) = std::fs::read_dir(root) {
        let mut dirs: Vec<PathBuf> = entries.flatten().map(|e| e.path()).filter(|p| p.is_dir()).collect();
        dirs.sort();
        for d in dirs {
            let mf = d.join("engine.manifest.json");
            if mf.is_file() {
                out.push(mf);
            }
        }
    }
}

impl EngineRegistry {
    pub fn discover(workbench_dir: &Path, node_bin: &str) -> Self {
        Self::discover_with_extra(workbench_dir, node_bin, &[])
    }

    pub fn discover_with_extra(workbench_dir: &Path, node_bin: &str, extra_roots: &[PathBuf]) -> Self {
        let mut roots: Vec<PathBuf> = Vec::new();
        if let Some(parent) = workbench_dir.parent() {
            roots.push(parent.join("engines"));
        }
        roots.push(workbench_dir.join("engines"));
        if let Ok(env_paths) = std::env::var("OPL_ENGINE_PLUGIN_PATHS") {
            for p in std::env::split_paths(&env_paths) {
                if !p.as_os_str().is_empty() {
                    roots.push(p);
                }
            }
        }
        for r in extra_roots {
            roots.push(r.clone());
        }

        let mut manifest_files: Vec<PathBuf> = Vec::new();
        for r in &roots {
            collect_manifest_paths_from_root(r, &mut manifest_files);
        }

        let mut plugins: BTreeMap<String, EnginePlugin> = BTreeMap::new();
        for mf in manifest_files {
            let Some(engine_dir) = mf.parent().map(|p| p.to_path_buf()) else {
                continue;
            };
            let Ok(raw) = std::fs::read_to_string(&mf) else {
                continue;
            };
            let Ok(manifest) = serde_json::from_str::<EngineManifest>(&raw) else {
                continue;
            };
            let engine_id = manifest.engine_id.trim().to_string();
            if engine_id.is_empty() {
                continue;
            }
            let missing_capabilities: Vec<String> = manifest
                .required_capabilities
                .iter()
                .filter(|cap| !check_capability(cap, workbench_dir, node_bin))
                .cloned()
                .collect();
            let available = missing_capabilities.is_empty();
            let manifest_sha256 = compute_plugin_digest(&engine_dir, &manifest);
            let qa_profile = load_qa_profile(&engine_dir, &manifest);

            plugins.insert(
                engine_id,
                EnginePlugin {
                    manifest,
                    engine_dir,
                    qa_profile,
                    manifest_sha256,
                    available,
                    missing_capabilities,
                },
            );
        }

        // Synthesize fallback built-in papercut_theatre descriptor if manifest directory wasn't mounted.
        if !plugins.contains_key(DEFAULT_ENGINE_ID) {
            let fallback_manifest = EngineManifest {
                schema: Some("opl.autocast.animation_engine.v1".into()),
                engine_id: DEFAULT_ENGINE_ID.into(),
                semver: "2.6.0".into(),
                display_name: Some("2.5头身立体剪纸剧场".into()),
                description: Some("Builtin fallback papercut_theatre descriptor".into()),
                protocol: "raw_rgba_stream".into(),
                uses_skia_warm_pool: true,
                command: vec![
                    "{node}".into(),
                    "{workbench_dir}/scripts/skia_raw_stream.mjs".into(),
                    "{config}".into(),
                ],
                styles: vec!["papercut_theatre".into(), "papercut_theatre_en".into()],
                required_capabilities: vec!["node".into(), "skia_canvas".into()],
                optional_capabilities: vec![],
                qa_profile: None,
                maturity: Some("production".into()),
                digest_paths: vec![],
            };
            plugins.insert(
                DEFAULT_ENGINE_ID.into(),
                EnginePlugin {
                    manifest: fallback_manifest,
                    engine_dir: workbench_dir.to_path_buf(),
                    qa_profile: QaProfile::papercut_default(),
                    manifest_sha256: "builtin-fallback".into(),
                    available: true,
                    missing_capabilities: vec![],
                },
            );
        }

        Self { plugins }
    }

    pub fn get(&self, engine_id: &str) -> Option<&EnginePlugin> {
        self.plugins.get(engine_id)
    }

    pub fn to_health_map(&self) -> BTreeMap<String, EngineHealthEntry> {
        let mut out = BTreeMap::new();
        for (id, p) in &self.plugins {
            out.insert(
                id.clone(),
                EngineHealthEntry {
                    engine_id: p.manifest.engine_id.clone(),
                    semver: p.manifest.semver.clone(),
                    display_name: p
                        .manifest
                        .display_name
                        .clone()
                        .unwrap_or_else(|| p.manifest.engine_id.clone()),
                    protocol: p.manifest.protocol.clone(),
                    uses_skia_warm_pool: p.manifest.uses_skia_warm_pool,
                    styles: p.manifest.styles.clone(),
                    required_capabilities: p.manifest.required_capabilities.clone(),
                    optional_capabilities: p.manifest.optional_capabilities.clone(),
                    missing_capabilities: p.missing_capabilities.clone(),
                    available: p.available,
                    maturity: p.manifest.maturity.clone().unwrap_or_else(|| "experimental".into()),
                    manifest_sha256: p.manifest_sha256.clone(),
                    qa_profile_id: p
                        .qa_profile
                        .profile_id
                        .clone()
                        .unwrap_or_else(|| p.manifest.engine_id.clone()),
                },
            );
        }
        out
    }

    pub fn resolve_command(
        plugin: &EnginePlugin,
        workbench_dir: &Path,
        node_bin: &str,
        config_path: &Path,
    ) -> Result<Vec<String>, String> {
        if plugin.manifest.command.is_empty() {
            return Err(format!("引擎 {} 未声明 command", plugin.manifest.engine_id));
        }
        let python_bin = resolve_python_bin();
        let manim_py = resolve_manim_python().unwrap_or_else(|| python_bin.clone());
        let blender_bin = resolve_blender_bin().unwrap_or_else(|| "blender".into());
        let engine_dir_s = plugin.engine_dir.to_string_lossy();
        let wb_dir_s = workbench_dir.to_string_lossy();
        let cfg_s = config_path.to_string_lossy();

        let mut out = Vec::with_capacity(plugin.manifest.command.len());
        for tok in &plugin.manifest.command {
            let replaced = tok
                .replace("{node}", node_bin)
                .replace("{python}", &python_bin)
                .replace("{manim_python}", &manim_py)
                .replace("{blender}", &blender_bin)
                .replace("{engine_dir}", &engine_dir_s)
                .replace("{workbench_dir}", &wb_dir_s)
                .replace("{config}", &cfg_s);
            out.push(replaced);
        }
        Ok(out)
    }
}
