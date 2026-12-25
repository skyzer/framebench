// SPDX-License-Identifier: MIT
// Headless Chromium Metal runner for FrameBench T3-C @codepawlhq/crucible (Glaze WebGL2).
// Loads the identical evaluated 267,416-tri galleon_ocean_world.glb and venice_sunset_2k.hdr
// via crucible/addons/gltf and crucible/addons/hdri, activates Crucible's AgX view transform
// shader with exposure=0.56 and unscaled shared T3-C rig intensities, reads ShipRoot and
// DeckLantern transforms directly from the glTF hierarchy (pivoting strictly around ShipRoot),
// enforces fail-closed checks on ShipRoot, OceanSurface, AgX, and 267,416 triangles, and
// writes 1920x1080 PNG frames.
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
const assetRoot = path.resolve(assetDir);
const crucibleRoot = path.resolve(cruciblePkgDir);
const require = createRequire(
  pwPkgJson ? path.resolve(pwPkgJson) : path.resolve(crucibleRoot, "package.json")
);

function loadPlaywright() {
  for (const mod of ["playwright-core", "playwright"]) {
    try {
      const pw = require(mod);
      if (pw && pw.chromium) return pw;
    } catch (_) {
      // Try next candidate
    }
  }
  throw new Error("Neither playwright-core nor playwright could be loaded");
}

const { chromium } = loadPlaywright();

fs.mkdirSync(outDir, { recursive: true });

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".glb": "model/gltf-binary",
  ".hdr": "application/octet-stream",
  ".wasm": "application/wasm",
};

function safeResolveUnder(rootDir, relPath) {
  const normalized = relPath.replace(/^\/+/, "");
  const resolved = path.resolve(rootDir, normalized);
  if (resolved !== rootDir && !resolved.startsWith(rootDir + path.sep)) {
    return null;
  }
  return resolved;
}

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
    "crucible/addons/hdri": "/crucible/build/hdri.js",
    "crucible/addons/view-transform-shader": "/crucible/build/view-transform-shader.js"
  }
}
</script>
</head>
<body>
<canvas id="c" width="1920" height="1080"></canvas>
<script type="module">
import "crucible/addons/view-transform-shader";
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

function mat4Translation(tx, ty, tz) {
  return new Float32Array([
    1, 0, 0, 0,
    0, 1, 0, 0,
    0, 0, 1, 0,
    tx, ty, tz, 1,
  ]);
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

function parseGlbHierarchy(arrayBuffer) {
  const dv = new DataView(arrayBuffer);
  if (dv.getUint32(0, true) !== 0x46546c67) {
    throw new Error("Invalid GLB magic header");
  }
  const jsonLen = dv.getUint32(12, true);
  const jsonStr = new TextDecoder().decode(new Uint8Array(arrayBuffer, 20, jsonLen));
  const gltf = JSON.parse(jsonStr);
  const nodes = gltf.nodes || [];
  const shipIdx = nodes.findIndex((n) => n && n.name === "ShipRoot");
  if (shipIdx < 0) {
    throw new Error("galleon_ocean_world.glb missing required ShipRoot node");
  }
  const shipNode = nodes[shipIdx];
  const shipBasePos = Array.isArray(shipNode.translation)
    ? [Number(shipNode.translation[0]), Number(shipNode.translation[1]), Number(shipNode.translation[2])]
    : [0.0, 0.0, 0.0];

  // Recursively gather all descendant node names under ShipRoot and count mesh-bearing ship nodes
  const shipDescendants = new Set();
  const shipMeshNodes = new Set();
  const stack = [...(shipNode.children || [])];
  while (stack.length > 0) {
    const idx = stack.pop();
    const n = nodes[idx];
    if (!n) continue;
    if (n.name) {
      shipDescendants.add(n.name);
      if (typeof n.mesh === "number") shipMeshNodes.add(n.name);
    }
    if (Array.isArray(n.children)) {
      for (const ch of n.children) stack.push(ch);
    }
  }

  const l0Node = nodes.find((n) => n && n.name === "DeckLantern_0");
  const l1Node = nodes.find((n) => n && n.name === "DeckLantern_1");
  if (!l0Node || !Array.isArray(l0Node.translation)) {
    throw new Error("galleon_ocean_world.glb missing required DeckLantern_0 node translation");
  }
  if (!l1Node || !Array.isArray(l1Node.translation)) {
    throw new Error("galleon_ocean_world.glb missing required DeckLantern_1 node translation");
  }
  const l0Local = l0Node.translation.map(Number);
  const l1Local = l1Node.translation.map(Number);

  return { shipBasePos, shipDescendants, shipMeshNodes, l0Local, l1Local };
}

function countPartTriangles(part) {
  const g = part?.geometry;
  if (!g) return 0;
  if (g.index && typeof g.index.length === "number") return Math.floor(g.index.length / 3);
  if (g.indices && typeof g.indices.length === "number") return Math.floor(g.indices.length / 3);
  if (g.positions && typeof g.positions.length === "number") return Math.floor(g.positions.length / 9);
  if (g.position && typeof g.position.length === "number") return Math.floor(g.position.length / 9);
  return 0;
}

async function main() {
  const canvas = document.getElementById("c");
  const [glbBuf, asset, hdri] = await Promise.all([
    fetch("/assets/galleon_ocean_world.glb").then((r) => {
      if (!r.ok) throw new Error("Failed to fetch galleon_ocean_world.glb");
      return r.arrayBuffer();
    }),
    loadGltf("/assets/galleon_ocean_world.glb"),
    loadHdri("/assets/venice_sunset_2k.hdr", {
      intensity: 1.25,
      rotation: 1.94,
      showBackground: true,
    }),
  ]);

  const { shipBasePos, shipDescendants, shipMeshNodes, l0Local, l1Local } = parseGlbHierarchy(glbBuf);
  const [sx, sy, sz] = shipBasePos;
  const invShipRest = mat4Translation(-sx, -sy, -sz);

  let oceanCount = 0;
  let shipPartCount = 0;
  const matchedShipNodes = new Set();
  let totalTriangles = 0;

  const baseParts = asset.parts.map((p) => {
    const rawLabel = String(p.label || "");
    const rawName = String(p.name || "");
    const candidates = [rawLabel, rawName].filter(Boolean);
    const matName = String(p.material?.name || "");
    const isOcean = candidates.some((c) => c === "OceanSurface" || c.includes("OceanSurface")) || matName.includes("DeepOceanWater");
    let matchedNode = null;
    if (!isOcean) {
      for (const c of candidates) {
        if (shipDescendants.has(c)) { matchedNode = c; break; }
        const prefixed = Array.from(shipDescendants).find((d) => c === d || c.startsWith(d + ".") || c.startsWith(d + "_") || c.startsWith(d + "/"));
        if (prefixed) { matchedNode = prefixed; break; }
      }
    }
    const isShipChild = matchedNode !== null;
    if (isOcean) oceanCount += 1;
    if (isShipChild) {
      shipPartCount += 1;
      matchedShipNodes.add(matchedNode);
    }
    totalTriangles += countPartTriangles(p);

    const clonedMat = isOcean
      ? {
          color: [0.002, 0.014, 0.032],
          metallic: 0.0,
          roughness: 0.075,
          ior: 1.333,
          clearcoat: 0.35,
          clearcoatRoughness: 0.06,
          emission: 0.0,
          doubleSided: true,
        }
      : { ...(p.material || {}), doubleSided: true };
    return {
      ...p,
      isOcean,
      isShipChild,
      baseMatrix: new Float32Array(p.matrix),
      matrix: new Float32Array(p.matrix),
      material: clonedMat,
    };
  });

  if (oceanCount < 1) {
    throw new Error("galleon_ocean_world.glb missing required OceanSurface mesh");
  }
  if (matchedShipNodes.size !== shipMeshNodes.size || shipPartCount < shipMeshNodes.size) {
    throw new Error(
      \`Fail-closed ShipRoot match failed: expected \${shipMeshNodes.size} mesh nodes (\${Array.from(shipMeshNodes).join(",")}), matched \${matchedShipNodes.size} (\${Array.from(matchedShipNodes).join(",")}) across \${shipPartCount} parts\`
    );
  }
  if (totalTriangles !== 267416) {
    throw new Error(\`Expected exactly 267416 evaluated triangles in galleon_ocean_world.glb, got \${totalTriangles}\`);
  }

  // Exact Blender HeroCam: 34mm lens on 36mm 16:9 sensor -> 33.1704 deg vertical FOV
  const fovY = 2.0 * Math.atan((36.0 * (9.0 / 16.0)) / (2.0 * 34.0)) * (180.0 / Math.PI);
  const sunDir = [-0.5467, 0.18976, 0.81554];
  const sunLen = Math.hypot(sunDir[0], sunDir[1], sunDir[2]);
  const lightDirection = [sunDir[0] / sunLen, sunDir[1] / sunLen, sunDir[2] / sunLen];

  // Unscaled shared T3-C rig intensities paired with single exposure=0.56 uniform
  // (matching Three.js toneMappingExposure=0.56 + AgXToneMapping).
  const baseEnv = {
    map: hdri,
    lightDirection,
    keyColor: [1.0, 0.65, 0.3],
    keyIntensity: 3.6,
    fillIntensity: 0.0,
    ambientIntensity: 1.25,
    fogDensity: 0.0,
    viewTransform: "agx",
    pointLights: [],
  };

  const renderer = new CrucibleRenderer(canvas, baseParts, {
    ground: false,
    world: true,
    hdr: true,
    samples: 4,
    exactFrames: true,
    deferProgramLink: false,
    deferEnvironmentPrefilter: false,
    memoryBudgetMiB: 512,
    viewTransform: "agx",
    environment: baseEnv,
  });

  if (renderer.viewTransform !== "agx") {
    throw new Error(\`Crucible failed to activate AgX view transform (got \${renderer.viewTransform})\`);
  }

  window.__renderFrame = async (frameIdx, totalFrames) => {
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

    // Exact ShipRoot world pose & pivot delta matching Three.js shipRoot.position.y = baseShipY + dy
    const shipPose = mat4FromEulerXYZAndPos(rx, 0.0, rz, sx, sy + dy, sz);
    const shipDelta = mat4Mul(shipPose, invShipRest);

    for (const p of baseParts) {
      if (p.isShipChild) {
        p.matrix = mat4Mul(shipDelta, p.baseMatrix);
      }
    }
    renderer.updateParts(baseParts);

    const l0Pos = transformPoint(shipPose, l0Local);
    const l1Pos = transformPoint(shipPose, l1Local);

    await renderer.render({
      eye: [radius * Math.cos(ang), elev, -radius * Math.sin(ang)],
      target: [0.0, 11.8, 2.0],
      up: [0.0, 1.0, 0.0],
      fov: fovY,
      near: 0.1,
      far: 6000,
      exposure: 0.56,
      environment: {
        ...baseEnv,
        pointLights: [
          { position: l0Pos, color: [1.0, 0.58, 0.18], intensity: 55, radius: 0.2, range: 18 },
          { position: l1Pos, color: [1.0, 0.58, 0.18], intensity: 25, radius: 0.2, range: 14 },
        ],
      },
    });
  };

  window.__meta = { viewTransform: renderer.viewTransform, totalTriangles, oceanCount, shipPartCount };
  window.__ready = true;
}

main().catch((e) => {
  console.error(e);
  window.__err = String(e?.stack || e);
});
</script>
</body></html>`;

const server = http.createServer((req, res) => {
  let clean;
  try {
    clean = decodeURIComponent((req.url || "/").split("?")[0]);
  } catch (_) {
    res.writeHead(400);
    res.end("Bad Request");
    return;
  }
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
    fp = safeResolveUnder(assetRoot, clean.slice("/assets/".length));
  } else if (clean.startsWith("/crucible/")) {
    fp = safeResolveUnder(crucibleRoot, clean.slice("/crucible/".length));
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
  const meta = await page.evaluate(() => window.__meta || null);
  if (!meta) throw new Error("Crucible page missing __meta verification object");
  console.log("CRUCIBLE_META=" + JSON.stringify(meta));

  for (let f = 0; f < frames; f++) {
    await page.evaluate(async ([idx, tot]) => await window.__renderFrame(idx, tot), [f, frames]);
    await page.screenshot({
      path: path.join(outDir, `frame_${String(f).padStart(4, "0")}.png`),
      type: "png",
    });
  }
} finally {
  if (browser) await browser.close();
  server.close();
}
