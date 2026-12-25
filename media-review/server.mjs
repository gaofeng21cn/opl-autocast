import { McpServer } from '@modelcontextprotocol/sdk/server/mcp.js';
import { StdioServerTransport } from '@modelcontextprotocol/sdk/server/stdio.js';
import { getUiCapability, registerAppResource, registerAppTool, RESOURCE_MIME_TYPE } from '@modelcontextprotocol/ext-apps/server';
import { z } from 'zod';
import { execFile } from 'node:child_process';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = dirname(fileURLToPath(import.meta.url));
const defaultPackageRoot = resolve(root, '..');
const rawHtml = await readFile(resolve(root, 'index.html'), 'utf8');

const DEFAULT_RESOURCE_URI = 'ui://opl-autocast/media-review.html';

export function resolveBrandConfig(env = process.env) {
  const packageId = String(env.OPL_MEDIA_REVIEW_PACKAGE_ID || 'opl-autocast').trim() || 'opl-autocast';
  const brandName = String(
    env.OPL_MEDIA_REVIEW_BRAND || (packageId === 'med-autocast' ? 'Med Auto Cast' : 'OPL AutoCast'),
  ).trim();
  const wordmarkProduct = packageId === 'med-autocast' ? 'Med AutoCast' : brandName;
  const packageRoot = env.OPL_MEDIA_REVIEW_PACKAGE_ROOT
    ? resolve(env.OPL_MEDIA_REVIEW_PACKAGE_ROOT)
    : defaultPackageRoot;
  const defaultUri = packageId === 'opl-autocast' ? DEFAULT_RESOURCE_URI : `ui://${packageId}/media-review.html`;
  const resourceUri = String(env.OPL_MEDIA_REVIEW_URI || defaultUri).trim();
  const html = packageId === 'opl-autocast'
    ? rawHtml
    : rawHtml
      .replaceAll('opl-autocast-media-review', `${packageId}-media-review`)
      .replaceAll('OPL AutoCast', wordmarkProduct);
  return { packageId, brandName, packageRoot, resourceUri, html };
}

const inputSchema = z.object({
  workspace_path: z.string().min(1).optional(),
  series_id: z.string().min(1).optional(),
  episode_id: z.string().min(1).optional(),
  shot_id: z.string().min(1).optional(),
  request_id: z.string().min(1).optional(),
}).strict();
const noteSchema = z.object({
  workspace_path: z.string().min(1).optional(),
  series_id: z.string().min(1),
  episode_id: z.string().min(1),
  shot_id: z.string().min(1).optional(),
  revision: z.string().startsWith('sha256:'),
  request_id: z.string().regex(/^[A-Za-z0-9_-]{1,100}$/),
  note: z.string().min(1).max(20000),
}).strict();

function resolveAdapter(cfg) {
  const primary = resolve(cfg.packageRoot, 'runtime/native_helpers/app_contribution.py');
  if (existsSync(primary)) return primary;
  const legacy = resolve(cfg.packageRoot, `skills/${cfg.packageId}/runtime/native_helpers/app_contribution.py`);
  if (existsSync(legacy)) return legacy;
  return resolve(defaultPackageRoot, 'runtime/native_helpers/app_contribution.py');
}

function supportsUi(server) {
  return getUiCapability(server.server.getClientCapabilities())?.mimeTypes?.includes(RESOURCE_MIME_TYPE) === true;
}

function runJson(command, args, input, env = process.env) {
  const cfg = resolveBrandConfig(env);
  return new Promise((resolvePromise, reject) => {
    const child = execFile(command, args, { cwd: cfg.packageRoot, env, timeout: 120000, maxBuffer: 32 * 1024 * 1024 }, (error, stdout, stderr) => {
      try {
        const result = JSON.parse(stdout || '{}');
        if (error || result.ok === false || result.state === 'unavailable') {
          const message = result.error?.message || result.reason || stderr?.trim() || error?.message || `${cfg.brandName} 工作区读取未完成`;
          reject(Object.assign(new Error(message), { result, code: error?.code, stderr }));
          return;
        }
        resolvePromise(result);
      } catch {
        reject(Object.assign(new Error(stderr?.trim() || error?.message || `${cfg.brandName} owner 返回不可解析结果，请重新读取当前工作区。`), { code: error?.code, stderr }));
      }
    });
    child.stdin.on('error', () => {});
    child.stdin.end(JSON.stringify(input ?? {}));
  });
}

export async function resolveMediaFocus(input, env = process.env, run = runJson) {
  const cfg = resolveBrandConfig(env);
  if (input.workspace_path) return input;
  if (env.OPL_PROFILE_WORKSPACE) return { ...input, workspace_path: env.OPL_PROFILE_WORKSPACE };
  const catalog = await run(env.OPL_BIN || 'opl', ['workspace', 'list', '--json'], undefined, env);
  const project = catalog.workspace_catalog?.projects?.find(entry => entry.project === cfg.packageId);
  const binding = project?.active_binding;
  if (binding?.workspace_path && binding.status === 'active') {
    return { ...input, workspace_path: binding.workspace_path };
  }
  const v2Workspaces = Array.isArray(catalog.workspaces) ? catalog.workspaces : [];
  const activeV2 = v2Workspaces.filter(ws => ws && (ws.active === true || ws.status === 'active' || !ws.status) && (ws.root_path || ws.workspace_path));
  const matchedV2 = activeV2.find(ws =>
    [ws.project, ws.domain, ws.name, ws.workspace_id].some(v => typeof v === 'string' && v.toLowerCase().includes(cfg.packageId))
  ) ?? (activeV2.length === 1 ? activeV2[0] : null);
  const v2Path = matchedV2?.root_path || matchedV2?.workspace_path;
  if (v2Path) return { ...input, workspace_path: v2Path };
  throw new Error(`请先在 OPL 登记制作工作区，并将它设为 ${cfg.brandName} 的当前工作区，再重新读取。`);
}

export async function invoke(operation, input, env = process.env, run = runJson) {
  const cfg = resolveBrandConfig(env);
  const focus = await resolveMediaFocus(input, env, run);
  if (env.OPL_PROFILE_WORKSPACE && resolve(focus.workspace_path) === resolve(env.OPL_PROFILE_WORKSPACE)) {
    return run('python3', [resolveAdapter(cfg), operation], focus, env);
  }
  const writing = operation === 'note';
  let result;
  try {
    result = await run(env.OPL_BIN || 'opl', [
      'app', 'contribution', writing ? 'execute' : 'read', '--package-id', cfg.packageId,
      '--ref', writing ? `${cfg.packageId}.workspace.v1#review.note` : `${cfg.packageId}.workspace.v1#media`,
      '--input-stdin', ...(writing ? ['--confirm'] : []), '--json',
    ], focus, env);
  } catch (error) {
    if (!error?.result?.opl_app_contribution && (
      error?.code === 'ENOENT'
      || /unknown|unsupported|unrecognized|not found/i.test(`${error?.message ?? ''} ${error?.stderr ?? ''}`)
    )) {
      return run('python3', [resolveAdapter(cfg), operation], focus, { ...env, OPL_PROFILE_WORKSPACE: focus.workspace_path });
    }
    throw error;
  }
  const data = result.opl_app_contribution?.response?.result;
  if (!data || data.ok === false || data.state === 'unavailable') {
    throw new Error(data?.error?.message || data?.reason || result.error?.message || `${cfg.brandName} 工作区读取未完成`);
  }
  return data;
}

function errorResult(error, cfg) {
  const codePrefix = cfg.packageId.replaceAll('-', '_');
  return { isError: true, structuredContent: { error: { code: `${codePrefix}_media_review_failed`, message: error.message } }, content: [{ type: 'text', text: error.message }] };
}

export function createMcpServer(env = process.env) {
  const cfg = resolveBrandConfig(env);
  const server = new McpServer({ name: `${cfg.packageId}-media-review`, version: '0.2.0' }, { instructions: 'Use this MiniApp for dense media and shot review. Notes are human review material only; they never approve quality or publish a candidate.' });
  registerAppResource(server, `${cfg.brandName} media review`, cfg.resourceUri, { _meta: { ui: { prefersBorder: true, csp: { connectDomains: [], resourceDomains: [] } } } }, async () => ({ contents: [{ uri: cfg.resourceUri, mimeType: RESOURCE_MIME_TYPE, text: cfg.html, _meta: { ui: { prefersBorder: true, csp: { connectDomains: [], resourceDomains: [] } } } }] }));
  registerAppTool(server, 'open_media_review', { title: `${cfg.brandName} · 媒体审看`, description: '查看当前视频候选，按镜头定位并记录审看意见。打开后选择单集，再选择要核对的镜头。', inputSchema, annotations: { readOnlyHint: true, destructiveHint: false, openWorldHint: false }, _meta: { ui: { resourceUri: cfg.resourceUri, 'openai/outputTemplate': cfg.resourceUri } } }, async input => {
    try {
      const focus = await resolveMediaFocus(inputSchema.parse(input), env);
      const data = await invoke('media', focus, env);
      if (supportsUi(server)) return { content: [{ type: 'text', text: `${cfg.brandName} 媒体审看已准备就绪。` }], structuredContent: { data, focus, presentation: { mode: 'mcp-app', resource_uri: cfg.resourceUri } } };
      return { content: [{ type: 'text', text: JSON.stringify(data) }], structuredContent: { data, focus, presentation: { mode: 'structured-data' } } };
    } catch (error) {
      if (supportsUi(server)) return { content: [{ type: 'text', text: error.message }], structuredContent: { data: { state: 'unavailable', reason: error.message }, focus: input, presentation: { mode: 'mcp-app', resource_uri: cfg.resourceUri } } };
      return errorResult(error, cfg);
    }
  });
  registerAppTool(server, 'media_review_note', { title: '记录媒体审看意见', description: `把当前版本的人工审看意见写入 ${cfg.brandName} 工作区；意见不是质量批准。`, inputSchema: noteSchema, annotations: { readOnlyHint: false, destructiveHint: false, openWorldHint: false }, _meta: { ui: { resourceUri: cfg.resourceUri, visibility: ['app'] } } }, async input => {
    if (!supportsUi(server)) return errorResult(new Error('该意见操作需要媒体审看 UI。'), cfg);
    try { return { content: [{ type: 'text', text: '审看意见已记录，正在回读当前版本。' }], structuredContent: await invoke('note', noteSchema.parse(input), env) }; }
    catch (error) { return errorResult(error, cfg); }
  });
  return server;
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  await createMcpServer().connect(new StdioServerTransport());
}
