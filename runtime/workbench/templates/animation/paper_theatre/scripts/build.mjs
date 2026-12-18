import { build } from "esbuild";
import { existsSync } from "node:fs";
import { mkdir } from "node:fs/promises";

// Always build src/main.ts; only build optional examples present in full kit workspace.
const entries = [
  { name: "film", entry: "src/main.ts", outdir: "dist" },
  ...(existsSync("examples/action_gallery/main.ts")
    ? [{ name: "action_gallery", entry: "examples/action_gallery/main.ts", outdir: "examples/action_gallery/dist" }]
    : []),
];

for (const { name, entry, outdir } of entries) {
  await mkdir(outdir, { recursive: true });
  await build({
    entryPoints: [entry],
    bundle: true,
    format: "iife",
    target: "es2022",
    outfile: `${outdir}/film.js`,
    sourcemap: true,
    ...(name === "film" ? {} : { define: { __GALLERY__: "true" } }),
  });
}
