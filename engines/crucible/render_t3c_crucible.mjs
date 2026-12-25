// SPDX-License-Identifier: MIT
// Headless Chromium Metal runner for FrameBench T3-C @codepawlhq/crucible (Glaze WebGL2).
// Loads the identical evaluated 267,416-tri galleon_ocean_world.glb and venice_sunset_2k.hdr
// via crucible/addons/gltf and crucible/addons/hdri, matches the exact HeroCam sweep,
// GoldenSun, DeckLantern_0/1, and ship pitch/roll/heave, and writes 1920x1080 PNG frames.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const [assetDir, outDir, framesArg, cruciblePkgDir, pwPkgJson] = process.argv.slice(2);
if (!assetDir || !outDir || !cruciblePkgDir) {
  console.error("Usage: node render_t3c_crucible.mjs <assetDir> <outDir> <frames> <cruciblePkgDir> [playwrightPkgJson]");
  process.exit(2);
}

const frames = parseInt(framesArg || "18", 10);
const require = createRequire(
  pwPkgJson || path.resolve(cruciblePkgDir, "package.json")
);
const { chromium } = require("playwright-core") || require("playwright");

fs.mkdirSync(outDir, { recursive: true });

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".glb": "model/gltf-binary",
  ".hdr": "application/octet-stream",
  ".wasm": "application/wasm",
};

const html = `<!doctype html>
<html><head><meta charset="utf-8"><style>
html, body { margin: 0; padding: 0; overflow: hidden; background: #000; }
canvas { display: block; width: 1920px; height: 1080px; }
</style>
<script type="importmap">
{
  "imports": {
    "crucible": "/crucible/build/crucible.module.js",
    "crucible/addons/gltf": "/crucible/build/gltf.js",
    "crucible/addons/hdri": "/crucible/build/hdri.js"
  }
}
</script>
</head>
<body>
<canvas id="c" width="1920" height="1080"></canvas>
<script type="module">
import { CrucibleRenderer } from "crucible";
import { loadGltf } from "crucible/addons/gltf";
import { loadHdri } from "crucible/addons/hdri";

function mat4Mul(a, b) {
  const o = new Float32Array(16);
  for (let c = 0; c < 4; c++) {
    for (let r = 0; r < 4; r++) {
      o[c * 4 + r] =
        a[0 * 4 + r] * b[c * 4 + 0] +
        a[1 * 4 + r] * b[c * 4 + 1] +
        a[2 * 4 + r] * b[c * 4 + 2] +
        a[3 * 4 + r] * b[c * 4 + 3];
    }
  }
  return o;
}

function mat4FromEulerXYZAndPos(rx, ry, rz, tx, ty, tz) {
  const cx = Math.cos(rx), sx = Math.sin(rx);
  const cy = Math.cos(ry), sy = Math.sin(ry);
  const cz = Math.cos(rz), sz = Math.sin(rz);
  // Three.js default Euler XYZ rotation matrix (column-major)
  const m00 = cy * cz;
  const m01 = -cy * sz;
  const m02 = sy;
  const m10 = cx * sz + sx * sy * cz;
  const m11 = cx * cz - sx * sy * sz;
  const m12 = -sx * cy;
  const m20 = sx * sz - cx * sy * cz;
  const m21 = sx * cz + cx * sy * sz;
  const m22 = cx * cy;
  return new Float32Array([
    m00, m10, m20, 0,
    m01, m11, m21, 0,
    m02, m12, m22, 0,
    tx,  ty,  tz,  1,
  ]);
}

function transformPoint(m, p) {
  return [
    m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12],
    m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
    m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14],
  ];
}

async function main() {
  const canvas = document.getElementById("c");
  const [asset, hdri] = await Promise.all([
    loadGltf("/assets/galleon_ocean_world.glb"),
    loadHdri("/assets/venice_sunset_2k.hdr", {
      intensity: 0.70,
      rotation: 1.94,
      showBackground: true,
    }),
  ]);

  const baseParts = asset.parts.map((p) => {
    const nm = String(p.name || "");
    const matName = String(p.material?.name || "");
    const isOcean = nm.includes("OceanSurface") || matName.includes("DeepOceanWater");
    const clonedMat = isOcean
      ? {
          color: [0.002, 0.014, 0.032],
          metallic: 0.0,
          roughness: 0.075,
          emission: 0.0,
          doubleSided: true,
        }
      : { ...(p.material || {}), doubleSided: true };
    return {
      ...p,
      isOcean,
      baseMatrix: new Float32Array(p.matrix),
      matrix: new Float32Array(p.matrix),
      material: clonedMat,
    };
  });

  // Exact Blender HeroCam: 34mm lens on 36mm 16:9 sensor -> 33.1704 deg vertical FOV
  const fovY = 2.0 * Math.atan((36.0 * (9.0 / 16.0)) / (2.0 * 34.0)) * (180.0 / Math.PI);
  const sunDir = [-0.5467, 0.18976, 0.81554];
  const sunLen = Math.hypot(sunDir[0], sunDir[1], sunDir[2]);
  const lightDirection = [sunDir[0] / sunLen, sunDir[1] / sunLen, sunDir[2] / sunLen];

  const baseEnv = {
    map: hdri,
    lightDirection,
    keyColor: [1.0, 0.65, 0.3],
    keyIntensity: 2.0,
    fillIntensity: 0.0,
    ambientIntensity: 0.70,
    fogDensity: 0.0,
    pointLights: [],
  };

  const renderer = new CrucibleRenderer(canvas, baseParts, {
    ground: false,
    world: true,
    hdr: true,
    samples: 4,
    memoryBudgetMiB: 512,
    environment: baseEnv,
  });

  window.__renderFrame = (frameIdx, totalFrames) => {
    const radius = 54.0;
    const camZ = 9.2;
    const a0 = (-52.0 * Math.PI) / 180.0;
    const a1 = (-10.0 * Math.PI) / 180.0;
    const clamped = Math.min(Math.max(frameIdx, 0), Math.max(totalFrames - 1, 0));
    const u = totalFrames > 1 ? clamped / (totalFrames - 1) : 0.0;
    const ang = a0 + (a1 - a0) * u;
    const elev = camZ + 1.8 * Math.sin(Math.PI * u);

    const rx = (1.1 * Math.sin(2.0 * Math.PI * u) * Math.PI) / 180.0;
    const rz = -(2.2 * Math.cos(2.0 * Math.PI * u) * Math.PI) / 180.0;
    const dy = 0.25 * Math.sin(2.0 * Math.PI * u);
    const deltaMat = mat4FromEulerXYZAndPos(rx, 0.0, rz, 0.0, dy, 0.0);

    for (const p of baseParts) {
      if (!p.isOcean) {
        p.matrix = mat4Mul(deltaMat, p.baseMatrix);
      }
    }
    renderer.updateParts(baseParts);

    const l0Pos = transformPoint(deltaMat, [0.0, 5.8 - 1.77311, -9.8]);
    const l1Pos = transformPoint(deltaMat, [0.0, 4.4 - 1.77311, -2.0]);

    renderer.render({
      eye: [radius * Math.cos(ang), elev, -radius * Math.sin(ang)],
      target: [0.0, 11.8, 2.0],
      up: [0.0, 1.0, 0.0],
      fov: fovY,
      near: 0.1,
      far: 6000,
      environment: {
        ...baseEnv,
        pointLights: [
          { position: l0Pos, color: [1.0, 0.58, 0.18], intensity: 55, radius: 0.2, range: 18 },
          { position: l1Pos, color: [1.0, 0.58, 0.18], intensity: 25, radius: 0.2, range: 14 },
        ],
      },
    });
  };

  window.__ready = true;
}

main().catch((e) => {
  console.error(e);
  window.__err = String(e?.stack || e);
});
</script>
</body></html>`;

const server = http.createServer((req, res) => {
  const clean = decodeURIComponent((req.url || "/").split("?")[0]);
  if (clean === "/" || clean === "/index.html") {
    res.writeHead(200, { "Content-Type": "text/html; charset=utf-8" });
    res.end(html);
    return;
  }
  if (clean === "/favicon.ico") {
    res.writeHead(204);
    res.end();
    return;
  }
  let fp = null;
  if (clean.startsWith("/assets/")) {
    fp = path.join(assetDir, clean.slice("/assets/".length));
  } else if (clean.startsWith("/crucible/")) {
    fp = path.join(cruciblePkgDir, clean.slice("/crucible/".length));
  }
  if (!fp || !fs.existsSync(fp) || fs.statSync(fp).isDirectory()) {
    res.writeHead(404);
    res.end("404");
    return;
  }
  res.writeHead(200, { "Content-Type": MIME[path.extname(fp)] || "application/octet-stream" });
  fs.createReadStream(fp).pipe(res);
});

let browser = null;
try {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;

  const launchOpts = {
    headless: true,
    args: ["--use-gl=angle", "--use-angle=metal", "--enable-webgl", "--ignore-gpu-blocklist"],
  };
  if (process.env.PW_EXE) launchOpts.executablePath = process.env.PW_EXE;

  browser = await chromium.launch(launchOpts);
  const page = await browser.newPage({ viewport: { width: 1920, height: 1080 }, deviceScaleFactor: 1 });
  page.on("pageerror", (e) => console.error("pageerror:", e));
  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(window.__ready || window.__err), undefined, { timeout: 60000 });
  const err = await page.evaluate(() => window.__err || null);
  if (err) throw new Error(err);

  for (let f = 0; f < frames; f++) {
    await page.evaluate(([idx, tot]) => window.__renderFrame(idx, tot), [f, frames]);
    await page.screenshot({
      path: path.join(outDir, `frame_${String(f).padStart(4, "0")}.png`),
      type: "png",
    });
  }
} finally {
  if (browser) await browser.close();
  server.close();
}
