// SPDX-License-Identifier: MIT
// Headless Chromium Metal runner for FrameBench T3-C Vanilla Three.js WebGL2.
import http from "node:http";
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const [rootDir, outDir, framesArg, pwPkgJson] = process.argv.slice(2);
if (!rootDir || !outDir) {
  console.error("Usage: node render_t3c_webgl2.mjs <serveRoot> <outDir> <frames> <playwrightPkgJson>");
  process.exit(2);
}
const frames = parseInt(framesArg || "18", 10);
const require = createRequire(pwPkgJson || new URL("../playwright-canvas/package.json", import.meta.url));
const { chromium } = require("playwright");

fs.mkdirSync(outDir, { recursive: true });

const MIME = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".glb": "model/gltf-binary",
  ".hdr": "application/octet-stream",
};

const server = http.createServer((req, res) => {
  const clean = decodeURIComponent((req.url || "/").split("?")[0]);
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
  await page.goto(`http://127.0.0.1:${port}/index.html`, { waitUntil: "domcontentloaded" });
  await page.waitForFunction(() => Boolean(window.__ready || window.__err), undefined, { timeout: 45000 });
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
