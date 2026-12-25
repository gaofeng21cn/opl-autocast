import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFile } from 'node:fs/promises';
import { resolve } from 'node:path';
import { dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const testRoot = dirname(fileURLToPath(import.meta.url));

test('media review bundle declares a standard MCP App resource and its two owner paths', async () => {
  const server = await readFile(resolve(testRoot, '..', 'server.mjs'), 'utf8');
  const template = await readFile(resolve(testRoot, '..', 'index.html'), 'utf8');
  assert.match(server, /ui:\/\/opl-autocast\/media-review\.html/);
  assert.match(server, /registerAppResource/);
  assert.match(server, /open_media_review/);
  assert.match(server, /media_review_note/);
  assert.match(server, /invoke\('media'/);
  assert.match(server, /invoke\('note'/);
  assert.match(template, /data-fullscreen|review-rail|timeline/);
});


test('real stdio launcher forwards navigation input to the Python owner', { timeout: 20000 }, async () => {
  const { mkdtemp, writeFile, rm } = await import('node:fs/promises');
  const { tmpdir } = await import('node:os');
  const { Client } = await import('@modelcontextprotocol/sdk/client/index.js');
  const { StdioClientTransport, getDefaultEnvironment } = await import('@modelcontextprotocol/sdk/client/stdio.js');
  const profile = await mkdtemp(resolve(tmpdir(), 'mac-navigation-'));
  await writeFile(resolve(profile, 'workbench.yaml'), 'series: {}\n');
  const client = new Client({ name: 'navigation-test', version: '1' });
  const transport = new StdioClientTransport({ command: process.execPath, args: [resolve(testRoot, '..', 'server.mjs')], env: { ...getDefaultEnvironment(), OPL_PROFILE_WORKSPACE: profile }, stderr: 'pipe' });
  try {
    await client.connect(transport);
    const empty = await client.callTool({ name: 'open_media_review', arguments: {} }, undefined, { timeout: 8000 });
    assert.equal(empty.isError, undefined);
    assert.deepEqual(empty.structuredContent.data.data.items, []);
    const missing = await client.callTool({ name: 'open_media_review', arguments: { series_id: 'missing' } }, undefined, { timeout: 8000 });
    assert.equal(missing.isError, true);
    assert.match(missing.content[0].text, /所选系列未登记/);
  } finally { await client.close(); await rm(profile, { recursive: true, force: true }); }
});

test('standalone launcher selects the active Framework workspace and preserves explicit focus', async () => {
  const { resolveMediaFocus } = await import('../server.mjs');
  const calls = [];
  const run = async (...args) => {
    calls.push(args);
    return { workspace_catalog: { projects: [
      { project: 'unrelated', active_binding: { status: 'active', workspace_path: '/other' } },
      { project: 'opl-autocast', active_binding: { status: 'active', workspace_path: '/production' } },
    ] } };
  };
  assert.deepEqual(await resolveMediaFocus({ series_id: 'series' }, {}, run), { workspace_path: '/production', series_id: 'series' });
  assert.deepEqual(calls[0].slice(0, 2), ['opl', ['workspace', 'list', '--json']]);
  assert.deepEqual(await resolveMediaFocus({ workspace_path: '/selected', episode_id: 'ep2' }, {}, run), { workspace_path: '/selected', episode_id: 'ep2' });
  assert.equal(calls.length, 1, 'explicit navigation must not follow a changed active workspace');
  await assert.rejects(resolveMediaFocus({}, {}, async () => ({ workspace_catalog: { projects: [] } })), /登记制作工作区/);
});

test('standalone reads and notes use the authoritative contribution broker with the exact workspace', async () => {
  const { invoke, resolveMediaFocus } = await import('../server.mjs');
  const focus = { workspace_path: '/production', series_id: 'series', episode_id: 'ep2' };
  const calls = [];
  const data = { state: 'ready', data: { items: [{ episode_id: 'ep2' }] } };
  const run = async (...args) => { calls.push(args); return { opl_app_contribution: { response: { result: data } } }; };
  assert.deepEqual(await invoke('media', focus, { OPL_BIN: '/framework/bin/opl' }, run), data);
  assert.deepEqual(calls[0].slice(0, 3), ['/framework/bin/opl', [
    'app', 'contribution', 'read', '--package-id', 'opl-autocast', '--ref', 'opl-autocast.workspace.v1#media', '--input-stdin', '--json',
  ], focus]);
  const note = { ...focus, revision: 'sha256:current', request_id: 'review-1', note: 'Check framing' };
  await invoke('note', note, {}, run);
  assert.equal(calls[1][1][2], 'execute');
  assert.ok(calls[1][1].includes('--confirm'));
  assert.deepEqual(calls[1][2], note);
  await assert.rejects(invoke('media', focus, {}, async () => ({ opl_app_contribution: { response: { result: { state: 'unavailable', reason: 'Workspace was archived' } } } })), /Workspace was archived/);

  assert.deepEqual(await resolveMediaFocus({ episode_id: 'ep3' }, {}, async () => ({
    workspaces: [
      { workspace_id: 'other', name: 'other', status: 'active', root_path: '/other' },
      { workspace_id: 'mac', name: 'opl-autocast', status: 'active', root_path: '/v2-mac' },
    ],
  })), { workspace_path: '/v2-mac', episode_id: 'ep3' });

  const v2Calls = [];
  const v2Run = async (...args) => {
    v2Calls.push(args);
    if (args[0] === 'opl') throw Object.assign(new Error('Unknown command namespace app'), { stderr: 'Unknown command namespace app' });
    return { state: 'ready', data: { items: [] } };
  };
  assert.deepEqual(await invoke('media', focus, {}, v2Run), { state: 'ready', data: { items: [] } });
  assert.equal(v2Calls[1][0], 'python3');
  assert.equal(v2Calls[1][1][1], 'media');
  assert.equal(v2Calls[1][3].OPL_PROFILE_WORKSPACE, '/production');
});


test('brand parameterization serves med-autocast package identity, URI, and HTML wordmark from single SSOT bundle', async () => {
  const { resolveBrandConfig, invoke } = await import('../server.mjs');
  const medEnv = {
    OPL_MEDIA_REVIEW_PACKAGE_ID: 'med-autocast',
    OPL_MEDIA_REVIEW_BRAND: 'Med Auto Cast',
    OPL_MEDIA_REVIEW_PACKAGE_ROOT: '/tmp/med-domain-pack',
    OPL_BIN: '/framework/bin/opl',
  };
  const cfg = resolveBrandConfig(medEnv);
  assert.equal(cfg.packageId, 'med-autocast');
  assert.equal(cfg.brandName, 'Med Auto Cast');
  assert.equal(cfg.resourceUri, 'ui://med-autocast/media-review.html');
  assert.match(cfg.html, /Med AutoCast/);
  assert.doesNotMatch(cfg.html, /opl-autocast-media-review/);

  const calls = [];
  const focus = { workspace_path: '/med-ws', series_id: 's01', episode_id: 'ep01' };
  const run = async (...args) => {
    calls.push(args);
    return { opl_app_contribution: { response: { result: { state: 'ready', data: { items: [] } } } } };
  };
  await invoke('media', focus, medEnv, run);
  assert.deepEqual(calls[0].slice(0, 3), ['/framework/bin/opl', [
    'app', 'contribution', 'read', '--package-id', 'med-autocast', '--ref', 'med-autocast.workspace.v1#media', '--input-stdin', '--json',
  ], focus]);
});
