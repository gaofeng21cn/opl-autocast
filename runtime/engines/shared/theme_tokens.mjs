// Shared ESM design tokens (`opl.theme_tokens.v1`) and fail-closed path sandbox guard.
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const SHARED_DIR = path.dirname(fileURLToPath(import.meta.url));
export const THEME_TOKENS_PATH = path.join(SHARED_DIR, 'theme_tokens.json');
export const DEFAULT_THEME_PRESET = 'papercut_warm';
let _cachedRegistry = null;
const isPlainObject = (v) => Boolean(v && typeof v === 'object' && !Array.isArray(v));

export function loadThemeTokensRegistry(customPath = null) {
  if (!customPath && _cachedRegistry) return _cachedRegistry;
  const doc = JSON.parse(fs.readFileSync(customPath || THEME_TOKENS_PATH, 'utf8'));
  if (!customPath) _cachedRegistry = doc;
  return doc;
}

export function deepMergeTokens(base, override) {
  const out = structuredClone(base || {});
  if (!isPlainObject(override)) return out;
  for (const [k, v] of Object.entries(override)) {
    if (v === undefined || v === null) continue;
    out[k] = (isPlainObject(v) && isPlainObject(out[k])) ? deepMergeTokens(out[k], v) : structuredClone(v);
  }
  return out;
}

export function resolveThemeTokens(presetId = null, ...overrideLayers) {
  const reg = loadThemeTokensRegistry(), presets = reg.presets || {};
  let eff = String(presetId || '').trim();
  for (const layer of overrideLayers) if (isPlainObject(layer) && typeof layer.preset_id === 'string' && layer.preset_id.trim()) eff = layer.preset_id.trim();
  eff = eff || String(reg.default_preset || DEFAULT_THEME_PRESET);
  let merged = { ...structuredClone(presets[eff] || presets[DEFAULT_THEME_PRESET] || {}), preset_id: eff };
  for (const layer of overrideLayers) if (isPlainObject(layer)) merged = deepMergeTokens(merged, layer);
  merged.preset_id = String(merged.preset_id || eff);
  return merged;
}

export function isSafeRelativeScriptRef(rawPath) {
  const s = String(rawPath ?? '').trim();
  if (!s || s.includes('\0') || s.startsWith('/') || s.startsWith('\\') || s.startsWith('~') || /^[A-Za-z]:/.test(s)) return false;
  return s.replace(/\\/g, '/').split('/').every((p) => p && p !== '..');
}

export function resolveSandboxedScriptPath(rawScript, projectRoot, engineDir = null, opts = {}) {
  const { mustExist = true, allowedExtensions = null } = opts, raw = String(rawScript ?? '').trim();
  if (!isSafeRelativeScriptRef(raw)) throw new Error(`SandboxPathError: rejected unsafe or escaping script path ${JSON.stringify(raw)}`);
  if (!projectRoot || !fs.existsSync(projectRoot)) throw new Error(`SandboxPathError: project_root does not exist: ${JSON.stringify(projectRoot)}`);
  const projReal = fs.realpathSync(projectRoot), allowedRoots = [projReal];
  const tplCandidate = engineDir && path.join(engineDir, 'templates');
  const tplReal = (tplCandidate && fs.existsSync(tplCandidate)) ? fs.realpathSync(tplCandidate) : null;
  if (tplReal) allowedRoots.push(tplReal);
  let candidateAbs = path.resolve(projReal, raw), exists = fs.existsSync(candidateAbs);
  if (!exists && tplReal) { const alt = path.resolve(tplReal, raw); if (fs.existsSync(alt)) { candidateAbs = alt; exists = true; } }
  if (mustExist && !exists) throw new Error(`SandboxPathError: script file not found: ${JSON.stringify(raw)}`);
  const resolved = exists ? fs.realpathSync(candidateAbs) : path.join(fs.realpathSync(path.dirname(candidateAbs)), path.basename(candidateAbs));
  if (!allowedRoots.some((r) => { const rel = path.relative(r, resolved); return rel && !rel.startsWith('..') && !path.isAbsolute(rel); })) {
    throw new Error(`SandboxPathError: script path ${JSON.stringify(raw)} escaped project_root sandbox`);
  }
  if (mustExist && !fs.statSync(resolved).isFile()) throw new Error(`SandboxPathError: script path ${JSON.stringify(raw)} is not a regular file`);
  if (Array.isArray(allowedExtensions) && allowedExtensions.length && !allowedExtensions.includes(path.extname(resolved).toLowerCase())) {
    throw new Error(`SandboxPathError: script ${JSON.stringify(raw)} must end with ${allowedExtensions.join(', ')}`);
  }
  return resolved;
}
