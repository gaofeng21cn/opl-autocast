// Shared ESM design tokens (`opl.theme_tokens.v1`) and fail-closed path sandbox guard.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SHARED_DIR = path.dirname(fileURLToPath(import.meta.url));
export const THEME_TOKENS_PATH = path.join(SHARED_DIR, 'theme_tokens.json');
export const DEFAULT_THEME_PRESET = 'papercut_warm';

let _cachedRegistry = null;

export function loadThemeTokensRegistry(customPath = null) {
  const p = customPath || THEME_TOKENS_PATH;
  if (!customPath && _cachedRegistry) return _cachedRegistry;
  const doc = JSON.parse(fs.readFileSync(p, 'utf8'));
  if (!customPath) _cachedRegistry = doc;
  return doc;
}

function isPlainObject(v) {
  return Boolean(v && typeof v === 'object' && !Array.isArray(v));
}

export function deepMergeTokens(base, override) {
  const out = structuredClone(base || {});
  if (!isPlainObject(override)) return out;
  for (const [k, v] of Object.entries(override)) {
    if (v === undefined || v === null) continue;
    if (isPlainObject(v) && isPlainObject(out[k])) {
      out[k] = deepMergeTokens(out[k], v);
    } else {
      out[k] = structuredClone(v);
    }
  }
  return out;
}

export function resolveThemeTokens(presetId = null, ...overrideLayers) {
  const reg = loadThemeTokensRegistry();
  const presets = reg.presets || {};
  let effPreset = String(presetId || '').trim();
  for (const layer of overrideLayers) {
    if (isPlainObject(layer) && typeof layer.preset_id === 'string' && layer.preset_id.trim()) {
      effPreset = layer.preset_id.trim();
    }
  }
  if (!effPreset) {
    effPreset = String(reg.default_preset || DEFAULT_THEME_PRESET);
  }
  const base = structuredClone(presets[effPreset] || presets[DEFAULT_THEME_PRESET] || {});
  base.preset_id = effPreset;
  let merged = base;
  for (const layer of overrideLayers) {
    if (isPlainObject(layer)) {
      merged = deepMergeTokens(merged, layer);
    }
  }
  merged.preset_id = String(merged.preset_id || effPreset);
  return merged;
}

export function isSafeRelativeScriptRef(rawPath) {
  const s = String(rawPath ?? '').trim();
  if (!s || s.includes('\0')) return false;
  if (s.startsWith('/') || s.startsWith('\\') || s.startsWith('~')) return false;
  if (/^[A-Za-z]:/.test(s)) return false;
  const parts = s.replace(/\\/g, '/').split('/');
  for (const p of parts) {
    if (!p || p === '..' || p === '.') {
      if (p === '..' || !p) return false;
    }
  }
  return true;
}

export function resolveSandboxedScriptPath(rawScript, projectRoot, engineDir = null, opts = {}) {
  const { mustExist = true, allowedExtensions = null } = opts;
  const raw = String(rawScript ?? '').trim();
  if (!isSafeRelativeScriptRef(raw)) {
    throw new Error(`SandboxPathError: rejected unsafe or escaping script path ${JSON.stringify(raw)}`);
  }
  if (!projectRoot || !fs.existsSync(projectRoot)) {
    throw new Error(`SandboxPathError: project_root does not exist: ${JSON.stringify(projectRoot)}`);
  }
  const projReal = fs.realpathSync(projectRoot);
  const allowedRoots = [projReal];
  let tplReal = null;
  if (engineDir) {
    const tplCandidateDir = path.join(engineDir, 'templates');
    if (fs.existsSync(tplCandidateDir)) {
      tplReal = fs.realpathSync(tplCandidateDir);
      allowedRoots.push(tplReal);
    }
  }

  let candidateAbs = path.resolve(projReal, raw);
  let targetExists = fs.existsSync(candidateAbs);
  if (!targetExists && tplReal) {
    const altAbs = path.resolve(tplReal, raw);
    if (fs.existsSync(altAbs)) {
      candidateAbs = altAbs;
      targetExists = true;
    }
  }

  if (mustExist && !targetExists) {
    throw new Error(`SandboxPathError: script file not found: ${JSON.stringify(raw)}`);
  }

  const resolvedReal = targetExists
    ? fs.realpathSync(candidateAbs)
    : path.join(fs.realpathSync(path.dirname(candidateAbs)), path.basename(candidateAbs));

  let inside = false;
  for (const root of allowedRoots) {
    const rel = path.relative(root, resolvedReal);
    if (rel !== '' && !rel.startsWith('..') && !path.isAbsolute(rel)) {
      inside = true;
      break;
    }
  }
  if (!inside) {
    throw new Error(`SandboxPathError: script path ${JSON.stringify(raw)} escaped project_root sandbox`);
  }
  if (mustExist && !fs.statSync(resolvedReal).isFile()) {
    throw new Error(`SandboxPathError: script path ${JSON.stringify(raw)} is not a regular file`);
  }
  if (Array.isArray(allowedExtensions) && allowedExtensions.length > 0) {
    const ext = path.extname(resolvedReal).toLowerCase();
    if (!allowedExtensions.includes(ext)) {
      throw new Error(`SandboxPathError: script ${JSON.stringify(raw)} must end with ${allowedExtensions.join(', ')}`);
    }
  }
  return resolvedReal;
}
