// Async on-boot compiler & loader for `opl_posix_shm.c` (N-API v8 POSIX SHM bridge).
// Zero npm dependencies, zero blocking `spawnSync` on request event loops (`SE-R2`),
// and atomic sibling temp-file rename (`SM-R2`) into os.tmpdir().
import { execFile } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const cSourcePath = path.join(scriptDir, "opl_posix_shm.c");
const requireAddon = createRequire(import.meta.url);

function execFileAsync(cmd, args, timeoutMs = 15000) {
  return new Promise((resolve, reject) => {
    execFile(cmd, args, { timeout: timeoutMs }, (err, stdout, stderr) => {
      if (err) {
        reject(new Error(`${cmd} failed: ${stderr || err.message}`));
      } else {
        resolve({ stdout, stderr });
      }
    });
  });
}

export function loadCompiledPosixShmAddon(addonPath) {
  if (!addonPath) return null;
  try {
    if (!fs.existsSync(addonPath)) return null;
    const mod = requireAddon(addonPath);
    if (
      mod
      && typeof mod.openShm === "function"
      && typeof mod.writeShmSlot === "function"
      && typeof mod.closeShm === "function"
    ) {
      return mod;
    }
  } catch {}
  return null;
}

export async function ensurePosixShmAddon() {
  if (process.platform === "win32" || process.env[('OPL' + '_' + 'RENDER_DISABLE_SHM_NV12')] === "1") {
    return { addon: null, addonPath: null, reason: "disabled_or_unsupported_os" };
  }
  if (!fs.existsSync(cSourcePath)) {
    return { addon: null, addonPath: null, reason: "missing_c_source" };
  }
  let srcBytes;
  try {
    srcBytes = await fs.promises.readFile(cSourcePath);
  } catch (err) {
    return { addon: null, addonPath: null, reason: `read_failed:${err.message}` };
  }
  const sha12 = crypto.createHash("sha256").update(srcBytes).digest("hex").slice(0, 12);
  const uidTag = typeof process.getuid === "function" ? String(process.getuid()) : "u0";
  const addonPath = path.join(
    os.tmpdir(),
    `opl_posix_shm_${process.platform}_${process.arch}_${uidTag}_${sha12}.node`,
  );

  const cached = loadCompiledPosixShmAddon(addonPath);
  if (cached) {
    return { addon: cached, addonPath, reason: "cached" };
  }

  const tmpOut = `${addonPath}.tmp.${process.pid}.${Math.random().toString(36).slice(2, 8)}`;
  const ccCandidates = ["/usr/bin/cc", "/usr/bin/clang", "/usr/bin/gcc", "cc"];
  let compiler = "cc";
  for (const cand of ccCandidates) {
    if (!cand.startsWith("/") || fs.existsSync(cand)) {
      compiler = cand;
      break;
    }
  }

  const args = process.platform === "darwin"
    ? ["-O3", "-Wall", "-Wextra", "-fPIC", "-dynamiclib", "-undefined", "dynamic_lookup", cSourcePath, "-o", tmpOut]
    : ["-O3", "-Wall", "-Wextra", "-fPIC", "-shared", cSourcePath, "-lpthread", "-o", tmpOut];

  try {
    await execFileAsync(compiler, args, 15000);
    await fs.promises.rename(tmpOut, addonPath);
  } catch (err) {
    try { await fs.promises.unlink(tmpOut); } catch {}
    const raced = loadCompiledPosixShmAddon(addonPath);
    if (raced) {
      return { addon: raced, addonPath, reason: "raced_cached" };
    }
    return { addon: null, addonPath: null, reason: `compile_failed:${err.message}` };
  }

  const loaded = loadCompiledPosixShmAddon(addonPath);
  if (!loaded) {
    return { addon: null, addonPath: null, reason: "dlopen_failed" };
  }
  return { addon: loaded, addonPath, reason: "compiled" };
}
