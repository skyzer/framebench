// SPDX-License-Identifier: MIT
// Headless Chromium Metal runner for FrameBench T3-C Three.js WebGL2 using the
// NVlabs/nanolize capture.cjs transport pattern (gl.readPixels -> ping-pong Blob HTTP POST -> FFmpeg raw pipe).
// Preserves the exact T3-C Three.js scene, ANGLE Metal, antialiasing, AgX tone mapping,
// and pipes into lossless FFV1 so the render-only timing boundary matches the PNG->FFV1 baseline
// with zero overlapped x264 encoding.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createRequire } from "node:module";

const [rootDir, outMkv, framesArg, pwPkgJson, fpsArg] = process.argv.slice(2);
if (!rootDir || !outMkv) {
  console.error("Usage: node render_t3c_nanolize_pipe.mjs <serveRoot> <outMkv> <frames> <playwrightPkgJson> [fps]");
  process.exit(2);
}
const W = 1920;
const H = 1080;
const EXPECTED_BYTES = W * H * 4;
const frames = parseInt(framesArg || "18", 10);
const fps = parseInt(fpsArg || "24", 10);
const require = createRequire(pwPkgJson || new URL("../playwright-canvas/package.json", import.meta.url));
const { chromium } = require("playwright");

fs.mkdirSync(path.dirname(path.resolve(outMkv)), { recursive: true });

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".glb": "model/gltf-binary",
  ".hdr": "application/octet-stream",
};

let ffErr = "";
let bad = false;
let expectedIdx = 0;
let browser = null;

const ff = spawn(
  "ffmpeg",
  [
    "-v", "error", "-y",
    "-f", "rawvideo", "-pix_fmt", "rgba",
    "-s", `${W}x${H}`, "-r", String(fps),
    "-i", "pipe:0",
    "-vf", "vflip",
    "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0",
    outMkv,
  ],
  { stdio: ["pipe", "ignore", "pipe"] }
);
ff.stderr.on("data", (d) => { ffErr += d.toString(); });
ff.stdin.on("error", (e) => {
  bad = true;
  ffErr += `stdin_err:${e.message}\n`;
});
const ffDone = once(ff, "close").then(([code]) => {
  if (code !== 0) {
    bad = true;
    ffErr += `ffmpeg_exit:${code}\n`;
  }
  return code;
});

async function writeChunkBackpressure(chunk) {
  if (!ff.stdin.write(chunk)) {
    await once(ff.stdin, "drain");
  }
}

const server = http.createServer((req, res) => {
  const parsed = new URL(req.url || "/", "http://127.0.0.1");
  if (parsed.pathname === "/f" && req.method === "POST") {
    const idx = parseInt(parsed.searchParams.get("idx") || "-1", 10);
    const chunks = [];
    let totalBytes = 0;
    req.on("data", (c) => {
      chunks.push(c);
      totalBytes += c.length;
    });
    req.on("end", async () => {
      try {
        if (idx !== expectedIdx) {
          bad = true;
          res.statusCode = 409;
          res.end(`out-of-order frame idx=${idx} expected=${expectedIdx}`);
          return;
        }
        if (totalBytes !== EXPECTED_BYTES) {
          bad = true;
          res.statusCode = 400;
          res.end(`bad frame size ${totalBytes} != ${EXPECTED_BYTES}`);
          return;
        }
        const buf = Buffer.concat(chunks, totalBytes);
        await writeChunkBackpressure(buf);
        expectedIdx += 1;
        res.statusCode = 200;
        res.end("ok");
      } catch (err) {
        bad = true;
        res.statusCode = 500;
        res.end(String(err));
      }
    });
    return;
  }

  if (parsed.pathname === "/favicon.ico") {
    res.writeHead(204);
    res.end();
    return;
  }
  const clean = decodeURIComponent(parsed.pathname);
  const rel = clean === "/" ? "index.html" : clean.replace(/^\/+/, "");
  const fp = path.join(rootDir, rel);
  if (!fs.existsSync(fp) || fs.statSync(fp).isDirectory()) {
    res.writeHead(404);
    res.end("404");
    return;
  }
  res.writeHead(200, { "Content-Type": MIME[path.extname(fp)] || "application/octet-stream" });
  fs.createReadStream(fp).pipe(res);
});

try {
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = server.address().port;

  const launchOpts = {
    headless: true,
    args: [
      "--use-gl=angle",
      "--use-angle=metal",
      "--enable-webgl",
      "--ignore-gpu-blocklist",
      "--js-flags=--expose-gc",
    ],
  };
  if (process.env.PW_EXE) launchOpts.executablePath = process.env.PW_EXE;

  browser = await chromium.launch(launchOpts);
  const page = await browser.newPage({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
  page.on("pageerror", (e) => { bad = true; console.error("pageerror:", e); });
  page.on("console", (m) => { if (m.type() === "error") { bad = true; console.error("console.error:", m.text()); } });

  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(window.__ready || window.__err), undefined, { timeout: 45000 });
  const initErr = await page.evaluate(() => window.__err || null);
  if (initErr) throw new Error(initErr);

  // Proportional GC every 6 frames so both 6-frame short and 18-frame long runs experience uniform GC cadence.
  await page.evaluate(async ([w, h, total]) => {
    const gl = window.__gl;
    if (!gl) throw new Error("Missing window.__gl context");
    const bufs = [new Uint8Array(w * h * 4), new Uint8Array(w * h * 4)];
    let inflight = Promise.resolve();
    for (let f = 0; f < total; f++) {
      window.__renderFrame(f, total);
      const b = bufs[f & 1];
      gl.readPixels(0, 0, w, h, gl.RGBA, gl.UNSIGNED_BYTE, b);
      if (gl.isContextLost()) throw new Error(`WebGL context lost at frame ${f}`);
      const glErr = gl.getError();
      if (glErr !== 0) throw new Error(`WebGL error ${glErr} at frame ${f}`);
      await inflight;
      inflight = fetch(`/f?idx=${f}`, { method: "POST", body: new Blob([b]) }).then((r) => {
        if (!r.ok) throw new Error(`Frame POST failed at ${f}: HTTP ${r.status}`);
      });
      if (((f + 1) % 6) === 0 && typeof globalThis.gc === "function") {
        globalThis.gc();
      }
    }
    await inflight;
  }, [W, H, frames]);

  ff.stdin.end();
  const code = await ffDone;
  if (bad || code !== 0 || expectedIdx !== frames) {
    throw new Error(`nanolize-pipe failed: got=${expectedIdx}/${frames} ff_code=${code} err=${ffErr}`);
  }
} finally {
  try { ff.stdin.end(); } catch {}
  await Promise.allSettled([ffDone, browser?.close()]);
  server.close();
}
