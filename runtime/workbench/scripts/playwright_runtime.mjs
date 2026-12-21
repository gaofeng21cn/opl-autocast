// Explicit bridge for animation projects without project-level node_modules.
import {createRequire} from 'node:module';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = process.env.MED_AUTOCAST_WORKSPACE_ROOT || path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(path.join(root, 'package.json'));

function loadPlaywright() {
  try {
    return require('playwright');
  } catch (error) {
    const shared = process.env.MED_AUTOCAST_PLAYWRIGHT_ROOT;
    if (shared) {
      return createRequire(path.join(shared, 'package.json'))('playwright');
    }
    throw new Error(
      '工作区缺少 Playwright，请为该工作区安装依赖或设置 MED_AUTOCAST_PLAYWRIGHT_ROOT 指向已安装的本机运行时',
      {cause: error},
    );
  }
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
  ...(process.env.CHROME_PATH ? {executablePath: process.env.CHROME_PATH} : {}),
};
