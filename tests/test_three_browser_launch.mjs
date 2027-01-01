import assert from 'node:assert/strict';
import test from 'node:test';
import { buildChromiumLaunchOptions, isWslD3d12Available } from '../runtime/engines/three_npr_3d/browser_launch.mjs';

test('darwin keeps ANGLE metal backend', () => {
  const opts = buildChromiumLaunchOptions({ platform: 'darwin', env: {} });
  assert.equal(opts.headless, true);
  assert.ok(opts.args.includes('--use-angle=metal'));
  assert.equal(opts.env, undefined);
});

test('linux with WSL D3D12 auto-enables gles-egl hardware WebGL and preserves LD_LIBRARY_PATH', () => {
  const opts = buildChromiumLaunchOptions({
    platform: 'linux',
    env: { LD_LIBRARY_PATH: '/custom/chrome-deps' },
    wslD3d12: true,
  });
  assert.ok(opts.args.includes('--use-angle=gles-egl'));
  assert.ok(opts.args.includes('--ozone-platform=headless'));
  assert.ok(!opts.args.includes('--use-angle=swiftshader'));
  assert.equal(opts.env.GALLIUM_DRIVER, 'd3d12');
  assert.equal(opts.env.MESA_D3D12_DEFAULT_ADAPTER_NAME, 'NVIDIA');
  assert.equal(opts.env.LD_LIBRARY_PATH, '/usr/lib/wsl/lib:/custom/chrome-deps');
});

test('linux without WSL D3D12 falls back to swiftshader', () => {
  const opts = buildChromiumLaunchOptions({
    platform: 'linux',
    env: {},
    wslD3d12: false,
  });
  assert.ok(opts.args.includes('--use-angle=swiftshader'));
  assert.ok(opts.args.includes('--enable-unsafe-swiftshader'));
  assert.equal(opts.env, undefined);
});

test('forceSoftware or explicit swiftshader env overrides WSL D3D12', () => {
  const optsForced = buildChromiumLaunchOptions({
    platform: 'linux',
    env: {},
    wslD3d12: true,
    forceSoftware: true,
  });
  assert.ok(optsForced.args.includes('--use-angle=swiftshader'));
  assert.equal(optsForced.env, undefined);

  const optsEnv = buildChromiumLaunchOptions({
    platform: 'linux',
    env: { OPL_THREE_ANGLE_BACKEND: 'swiftshader' },
    wslD3d12: true,
  });
  assert.ok(optsEnv.args.includes('--use-angle=swiftshader'));
  assert.equal(optsEnv.env, undefined);
});

test('explicit gl-egl and adapter env overrides work under WSL D3D12', () => {
  const opts = buildChromiumLaunchOptions({
    platform: 'linux',
    env: {
      OPL_THREE_ANGLE_BACKEND: 'gl-egl',
      GALLIUM_DRIVER: 'd3d12',
      MESA_D3D12_DEFAULT_ADAPTER_NAME: 'GeForce',
      LD_LIBRARY_PATH: '/usr/lib/wsl/lib:/extra',
    },
    wslD3d12: true,
  });
  assert.ok(opts.args.includes('--use-angle=gl-egl'));
  assert.equal(opts.env.MESA_D3D12_DEFAULT_ADAPTER_NAME, 'GeForce');
  assert.equal(opts.env.LD_LIBRARY_PATH, '/usr/lib/wsl/lib:/extra');
});

test('isWslD3d12Available checks both /dev/dxg and libd3d12.so', () => {
  assert.equal(isWslD3d12Available({ existsSync: (p) => p === '/dev/dxg' }), false);
  assert.equal(
    isWslD3d12Available({ existsSync: (p) => p === '/dev/dxg' || p === '/usr/lib/wsl/lib/libd3d12.so' }),
    true,
  );
});
