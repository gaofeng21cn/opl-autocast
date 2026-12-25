// Explicit Playwright & browser executable bridge for animation projects without project-level node_modules.
import fs from 'node:fs';
import { createRequire } from 'node:module';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const root = process.env.MED_AUTOCAST_WORKSPACE_ROOT || path.resolve(scriptDir, '..');
const searchRoots = [
  process.env.MED_AUTOCAST_PLAYWRIGHT_ROOT,
  process.env.MED_AUTOCAST_WORKSPACE_ROOT,
  path.resolve(scriptDir, '..'),
].filter(Boolean);

function loadPlaywright() {
  let lastError;
  for (const candRoot of [root, ...searchRoots]) {
    try {
      return createRequire(path.join(candRoot, 'package.json'))('playwright');
    } catch (err) {
      lastError = err;
    }
  }
  throw new Error(
    '工作区缺少 Playwright，请为该工作区安装依赖或设置 MED_AUTOCAST_PLAYWRIGHT_ROOT 指向已安装的本机运行时',
    { cause: lastError },
  );
}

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
  for (const candRoot of searchRoots) {
    try {
      const pw = createRequire(path.join(candRoot, 'package.json'))('playwright');
      const exe = pw?.chromium?.executablePath?.();
      if (exe && fs.existsSync(exe)) return exe;
    } catch {
      // Continue checking browser cache paths.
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

let cachedRuntime = null;
function getChromium() {
  if (!cachedRuntime) {
    cachedRuntime = loadPlaywright();
  }
  return cachedRuntime.chromium;
}

export const chromium = new Proxy(
  {},
  {
    get(_target, prop) {
      const impl = getChromium();
      const value = impl[prop];
      return typeof value === 'function' ? value.bind(impl) : value;
    },
  },
);

export const browserLaunchOptions = {
  headless: true,
  ...(resolveBrowserExecutable() ? { executablePath: resolveBrowserExecutable() } : {}),
};
