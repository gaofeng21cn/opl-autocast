// Cross-platform headless Chromium launch options for `three_npr_3d`.
// - macOS: ANGLE/Metal
// - Linux/WSL2 with `/dev/dxg` + `/usr/lib/wsl/lib/libd3d12.so`: auto ANGLE `gles-egl` on D3D12 GPU
// - Other Linux (or `forceSoftware` / `OPL_THREE_ANGLE_BACKEND=swiftshader`): ANGLE/SwiftShader
import fs from 'node:fs';

export function isWslD3d12Available(fsMod = fs) {
  try {
    return fsMod.existsSync('/dev/dxg') && fsMod.existsSync('/usr/lib/wsl/lib/libd3d12.so');
  } catch {
    return false;
  }
}

function withWslLibraryPath(baseEnv) {
  const nextEnv = { ...baseEnv };
  if (!nextEnv.GALLIUM_DRIVER) nextEnv.GALLIUM_DRIVER = 'd3d12';
  if (!nextEnv.MESA_D3D12_DEFAULT_ADAPTER_NAME) nextEnv.MESA_D3D12_DEFAULT_ADAPTER_NAME = 'NVIDIA';
  const curLd = String(nextEnv.LD_LIBRARY_PATH || '').trim();
  const parts = curLd ? curLd.split(':').filter(Boolean) : [];
  if (!parts.includes('/usr/lib/wsl/lib')) {
    parts.unshift('/usr/lib/wsl/lib');
  }
  nextEnv.LD_LIBRARY_PATH = parts.join(':');
  return nextEnv;
}

export function buildChromiumLaunchOptions({
  platform = process.platform,
  env = process.env,
  forceSoftware = false,
  wslD3d12 = platform === 'linux' ? isWslD3d12Available() : false,
} = {}) {
  let args;
  let launchEnv;
  if (platform === 'darwin') {
    args = [
      '--use-gl=angle',
      '--use-angle=metal',
      '--enable-webgl',
      '--ignore-gpu-blocklist',
      '--disable-dev-shm-usage',
    ];
  } else {
    const rawBackend = String(env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase();
    const wantSoftware = forceSoftware || rawBackend === 'swiftshader';
    const useWslHw = !wantSoftware && wslD3d12 && (rawBackend === '' || rawBackend === 'auto' || rawBackend === 'gles-egl' || rawBackend === 'gl-egl');
    if (wantSoftware) {
      args = [
        '--use-gl=angle',
        '--use-angle=swiftshader',
        '--enable-unsafe-swiftshader',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ];
    } else if (useWslHw) {
      const hwBackend = rawBackend === 'gl-egl' ? 'gl-egl' : 'gles-egl';
      args = [
        '--use-gl=angle',
        `--use-angle=${hwBackend}`,
        '--ozone-platform=headless',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ];
      launchEnv = withWslLibraryPath(env);
    } else if (rawBackend && rawBackend !== 'auto') {
      args = [
        '--use-gl=angle',
        `--use-angle=${rawBackend}`,
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ];
    } else {
      args = [
        '--use-gl=angle',
        '--use-angle=swiftshader',
        '--enable-unsafe-swiftshader',
        '--enable-webgl',
        '--ignore-gpu-blocklist',
        '--disable-dev-shm-usage',
      ];
    }
  }

  const options = { headless: true, args };
  if (launchEnv) options.env = launchEnv;
  const chromeBin = String(env.OPL_THREE_CHROME_BIN || env.CHROME_PATH || '').trim();
  if (chromeBin && fs.existsSync(chromeBin)) {
    options.executablePath = chromeBin;
  }
  return options;
}
