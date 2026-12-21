// SPDX-License-Identifier: MIT
// FrameBench Track 1 (T1-A v1.1.0) Remotion 4.0.290 adapter.
// Renders lossless PNG frames via `remotion render --sequence --image-format png` with pinned
// IBMPlexSans.ttf inlined via props (zero CDN), then encodes via canonical libx264 medium CRF 18 BT.709 / FFV1.
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

function getFreePort() {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 43210;
      srv.close(() => resolve(port));
    });
    srv.on("error", reject);
  });
}

const args = process.argv.slice(2);
const getArg = (flag, def = null) => {
  const i = args.indexOf(flag);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : def;
};

const specPath = getArg("--spec");
const outPath = getArg("--out");
const framesOverride = getArg("--frames");
const repoRoot = getArg("--repo-root", process.cwd());
const mode = getArg("--mode", "x264"); // ffv1 | x264
const audioPath = getArg("--audio", null);
const remotionBin = getArg("--remotion-bin", "remotion");
const concurrency = getArg("--concurrency", "8");
const bundleDirArg = getArg("--bundle-dir", null);

if (!specPath || !outPath) {
  console.error("Usage: node render.mjs --spec spec.json --out out.mp4 [--frames N] [--mode ffv1|x264] [--audio wav] [--remotion-bin path]");
  process.exit(2);
}

const spec = JSON.parse(fs.readFileSync(specPath, "utf-8"));
const totalFrames = Number(framesOverride || spec.long_frames);
const { fps } = spec;
const fontAbs = path.resolve(repoRoot, spec.fonts.sans.path);
const fontBase64 = fs.readFileSync(fontAbs).toString("base64");

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "fb-remotion-"));
const propsPath = path.join(tmpDir, "props.json");
const framesDir = path.join(tmpDir, "frames");
fs.writeFileSync(propsPath, JSON.stringify({ spec, fontBase64, totalFrames }), "utf-8");

const entryOrBundle = bundleDirArg || path.resolve(repoRoot, "engines/remotion/src/index.ts");
const port = await getFreePort();

try {
  const remArgs = [
    "render",
    entryOrBundle,
    "ExplainerCore",
    framesDir,
    "--sequence",
    "--image-format=png",
    "--props", propsPath,
    "--concurrency", String(concurrency),
    "--gl=angle",
    "--port", String(port),
    "--log=error",
  ];
  if (process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE) {
    remArgs.push("--browser-executable", process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE);
  }
  const remCwd = remotionBin.includes(`${path.sep}node_modules${path.sep}.bin${path.sep}`)
    ? path.resolve(path.dirname(remotionBin), "..", "..")
    : repoRoot;
  const remRes = spawnSync(remotionBin, remArgs, {
    encoding: "utf-8",
    cwd: remCwd,
  });
  if (remRes.status !== 0) {
    console.error("remotion render failed:", remRes.stdout, remRes.stderr);
    process.exit(remRes.status || 1);
  }

  const pngs = fs.readdirSync(framesDir).filter(f => f.endsWith(".png")).sort();
  if (pngs.length < totalFrames) {
    console.error(`Expected ${totalFrames} PNG frames in ${framesDir}, got ${pngs.length}`);
    process.exit(1);
  }
  const m = pngs[0].match(/^(.*?)(\d+)\.png$/);
  const startNum = m ? parseInt(m[2], 10) : 0;
  const pad = m ? m[2].length : 3;
  const prefix = m ? m[1] : "element-";
  const pattern = path.join(framesDir, `${prefix}%0${pad}d.png`);

  const ffArgs = ["-y", "-v", "error", "-framerate", String(fps), "-start_number", String(startNum), "-i", pattern];
  if (mode === "x264" && audioPath) ffArgs.push("-i", audioPath);
  ffArgs.push("-frames:v", String(totalFrames));
  if (mode === "ffv1") {
    ffArgs.push("-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", outPath);
  } else {
    ffArgs.push(
      "-vf", "scale=out_color_matrix=bt709:out_range=tv",
      "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-g", "60",
      "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
      "-color_primaries", "bt709", "-color_trc", "bt709",
      "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
      "-movflags", "+faststart"
    );
    if (audioPath) ffArgs.push("-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest");
    else ffArgs.push("-an");
    ffArgs.push(outPath);
  }
  const ffRes = spawnSync("ffmpeg", ffArgs, { encoding: "utf-8" });
  if (ffRes.status !== 0) {
    console.error("FFmpeg failed:", ffRes.stderr);
    process.exit(ffRes.status || 1);
  }
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
