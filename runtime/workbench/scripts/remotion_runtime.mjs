// Explicit bridge for @remotion/bundler and @remotion/renderer without requiring project-level node_modules.
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const searchRoots = [
  process.env.MED_AUTOCAST_REMOTION_ROOT,
  process.env.MED_AUTOCAST_WORKSPACE_ROOT,
  path.resolve(scriptDir, '..'),
].filter(Boolean);

function requireFromRoots(pkgName) {
  let lastError;
  for (const root of searchRoots) {
    try {
      const req = createRequire(path.join(root, 'package.json'));
      return req(pkgName);
    } catch (error) {
      lastError = error;
    }
  }
  throw new Error(
    `工作区缺少 ${pkgName}，请在 runtime/workbench 运行 npm ci 或设置 MED_AUTOCAST_WORKSPACE_ROOT / MED_AUTOCAST_REMOTION_ROOT`,
    { cause: lastError },
  );
}

export const { bundle } = requireFromRoots('@remotion/bundler');
export const { selectComposition, renderMedia } = requireFromRoots('@remotion/renderer');

function findLatestPlaywrightCacheBinary(prefix, relativeParts) {
  const cacheDirs = [
    path.join(os.homedir(), 'Library', 'Caches', 'ms-playwright'),
    path.join(os.homedir(), '.cache', 'ms-playwright'),
  ];
  for (const cacheDir of cacheDirs) {
    if (!fs.existsSync(cacheDir)) continue;
    const dirs = fs.readdirSync(cacheDir)
      .filter((name) => name.startsWith(prefix))
      .sort((a, b) => {
        const ra = Number.parseInt(a.slice(prefix.length), 10) || 0;
        const rb = Number.parseInt(b.slice(prefix.length), 10) || 0;
        return rb - ra || b.localeCompare(a);
      });
    for (const dir of dirs) {
      for (const parts of relativeParts) {
        const candidate = path.join(cacheDir, dir, ...parts);
        if (fs.existsSync(candidate)) return candidate;
      }
    }
  }
  return undefined;
}

export function resolveBrowserExecutable() {
  if (process.env.CHROME_PATH && fs.existsSync(process.env.CHROME_PATH)) {
    return process.env.CHROME_PATH;
  }
  // Prefer an already-installed Playwright Chromium or dedicated automation browser
  // so offline sandboxes, CI, and macOS Dock stay isolated from user Chrome.
  for (const root of searchRoots) {
    try {
      const pw = createRequire(path.join(root, 'package.json'))('playwright');
      const exe = pw?.chromium?.executablePath?.();
      if (exe && fs.existsSync(exe)) return exe;
    } catch {
      // Optional Playwright fallback; continue checking automation browser caches.
    }
  }
  const automationCandidates = [
    path.join(os.homedir(), '.local', 'share', 'automation-browsers', 'chrome-headless-shell', 'chrome-headless-shell'),
    findLatestPlaywrightCacheBinary('chromium_headless_shell-', [
      ['chrome-headless-shell-mac-arm64', 'chrome-headless-shell'],
      ['chrome-headless-shell-mac-x64', 'chrome-headless-shell'],
      ['chrome-headless-shell-linux', 'chrome-headless-shell'],
      ['chrome-linux', 'headless_shell'],
    ]),
    path.join(os.homedir(), '.local', 'share', 'automation-browsers', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'),
    findLatestPlaywrightCacheBinary('chromium-', [
      ['chrome-mac-arm64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'],
      ['chrome-mac-x64', 'Google Chrome for Testing.app', 'Contents', 'MacOS', 'Google Chrome for Testing'],
      ['chrome-linux64', 'chrome'],
      ['chrome-linux', 'chrome'],
    ]),
  ].filter(Boolean);
  for (const candidate of automationCandidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  const systemCandidates = [
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
    '/Applications/Chromium.app/Contents/MacOS/Chromium',
    '/usr/bin/google-chrome',
    '/usr/bin/chromium',
    '/usr/bin/chromium-browser',
  ];
  for (const candidate of systemCandidates) {
    if (fs.existsSync(candidate)) return candidate;
  }
  return undefined;
}
