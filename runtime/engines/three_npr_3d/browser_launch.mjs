// Cross-platform headless Chromium launch options for `three_npr_3d`.
import fs from 'node:fs';

export function isWslD3d12Available(fsMod = fs) {
  try { return fsMod.existsSync('/dev/dxg') && fsMod.existsSync('/usr/lib/wsl/lib/libd3d12.so'); }
  catch { return false; }
}

function withWslLibraryPath(baseEnv) {
  const next = { ...baseEnv, GALLIUM_DRIVER: baseEnv.GALLIUM_DRIVER || 'd3d12', MESA_D3D12_DEFAULT_ADAPTER_NAME: baseEnv.MESA_D3D12_DEFAULT_ADAPTER_NAME || 'NVIDIA' };
  const parts = String(next.LD_LIBRARY_PATH || '').split(':').filter(Boolean);
  if (!parts.includes('/usr/lib/wsl/lib')) parts.unshift('/usr/lib/wsl/lib');
  next.LD_LIBRARY_PATH = parts.join(':');
  return next;
}

export function buildChromiumLaunchOptions({ platform = process.platform, env = process.env, forceSoftware = false, wslD3d12 = platform === 'linux' ? isWslD3d12Available() : false } = {}) {
  const base = ['--enable-webgl', '--ignore-gpu-blocklist', '--disable-dev-shm-usage'];
  const raw = String(env.OPL_THREE_ANGLE_BACKEND || '').trim().toLowerCase();
  const wantSw = forceSoftware || raw === 'swiftshader';
  const useWslHw = platform !== 'darwin' && !wantSw && wslD3d12 && ['', 'auto', 'gles-egl', 'gl-egl'].includes(raw);
  const args = platform === 'darwin'
    ? ['--use-gl=angle', '--use-angle=metal', ...base]
    : useWslHw
      ? ['--use-gl=angle', `--use-angle=${raw === 'gl-egl' ? 'gl-egl' : 'gles-egl'}`, '--ozone-platform=headless', ...base]
      : (!wantSw && raw && raw !== 'auto')
        ? ['--use-gl=angle', `--use-angle=${raw}`, ...base]
        : ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', ...base];
  const opts = { headless: true, args, ...(useWslHw ? { env: withWslLibraryPath(env) } : {}) };
  const bin = String(env.OPL_THREE_CHROME_BIN || env.CHROME_PATH || '').trim();
  if (bin && fs.existsSync(bin)) opts.executablePath = bin;
  return opts;
}
