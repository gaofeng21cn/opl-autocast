// Cross-platform headless Chromium launch options for `three_npr_3d`.
// macOS uses ANGLE/Metal; Linux/WSL2 defaults to ANGLE/SwiftShader (overridable via env).
import fs from 'node:fs';

export function buildChromiumLaunchOptions({
  platform = process.platform,
  env = process.env,
} = {}) {
  const args = platform === 'darwin'
    ? [
        '--use-gl=angle',
        '--use-angle=metal',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ]
    : [
        '--use-gl=angle',
        `--use-angle=${String(env.OPL_THREE_ANGLE_BACKEND || 'swiftshader').trim() || 'swiftshader'}`,
        '--enable-unsafe-swiftshader',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ];

  const options = { headless: true, args };
  const chromeBin = String(env.OPL_THREE_CHROME_BIN || env.CHROME_PATH || '').trim();
  if (chromeBin && fs.existsSync(chromeBin)) {
    options.executablePath = chromeBin;
  }
  return options;
}
