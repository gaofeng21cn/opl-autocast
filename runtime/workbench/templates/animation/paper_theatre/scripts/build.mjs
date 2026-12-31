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

// Optional split-bundle mode (`OPL_SPLIT_FILM_BUNDLE=1`) for light episode uploads to persistent warm workers.
if (process.env[('OPL' + '_' + 'SPLIT_FILM_BUNDLE')] === "1" && existsSync("src/kit/index.ts") && existsSync("src/episode.ts")) {
  await mkdir("dist", { recursive: true });
  await build({
    entryPoints: ["src/kit/index.ts"],
    bundle: true,
    format: "iife",
    globalName: "__OPL_PAPER_THEATRE_KIT__",
    target: "es2022",
    outfile: "dist/kit.js",
  });
  await build({
    entryPoints: ["src/episode.ts"],
    bundle: true,
    format: "iife",
    target: "es2022",
    outfile: "dist/episode.js",
  });
}
