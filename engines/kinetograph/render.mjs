// SPDX-License-Identifier: Apache-2.0
// FrameBench Track 1 (T1-A v1.1.0) Kinetograph adapter.
// Renders T1-A v1.1.0 on Kinetograph's browserless Rust Skia GPU compositor via
// `kinetograph render --sequence --image-format png --concurrency 4 --offline`,
// supports both TSX (`--src-kind tsx`, using staticFile() + `--props <spec.json>`)
// and HyperFrames-compatible HTML (`--src-kind html`), verifies `renderer: Skia GPU`
// fail-closed, asserts exact frame count, cleans temp dirs on every exit path,
// and encodes canonical libx264 medium CRF 18 BT.709 / FFV1.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawnSync } from "node:child_process";

const args = process.argv.slice(2);
const getArg = (flag, def = null) => {
  const i = args.indexOf(flag);
  return i >= 0 && i + 1 < args.length ? args[i + 1] : def;
};

const specPath = getArg("--spec");
const outPath = getArg("--out");
const framesOverride = getArg("--frames");
const repoRoot = getArg("--repo-root", process.cwd());
const mode = getArg("--mode", "ffv1"); // ffv1 | x264
const audioPath = getArg("--audio", null);
const kgBin = getArg("--kinetograph-bin", "kinetograph");
const srcKind = getArg("--src-kind", "tsx"); // tsx | html
const concurrency = Number(getArg("--concurrency", "4"));

if (!specPath || !outPath) {
  console.error("Usage: node render.mjs --spec spec.json --out out.mp4 [--frames N] [--mode ffv1|x264] [--audio wav] [--kinetograph-bin path] [--src-kind tsx|html] [--concurrency 4]");
  process.exit(2);
}

const spec = JSON.parse(fs.readFileSync(specPath, "utf-8"));
const totalFrames = Number(framesOverride || spec.long_frames);
const { width, height, fps } = spec;
const durationS = totalFrames / fps;
const fontAbs = path.resolve(repoRoot, spec.fonts.sans.path);

const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "fb-kg-"));
const framesDir = path.join(tmpDir, "frames");
fs.mkdirSync(framesDir, { recursive: true });

let exitCode = 0;
try {
  let kgArgs;
  let kgCwd = tmpDir;

  if (srcKind === "tsx") {
    // Compact static Remotion-API TSX entry: uses staticFile('IBMPlexSans.ttf')
    // and reads the full mutated T1-A spec via `--props <specPath>` (no dead FONT_B64 bloat).
    const pubDir = path.join(tmpDir, "public");
    fs.mkdirSync(pubDir, { recursive: true });
    fs.copyFileSync(fontAbs, path.join(pubDir, "IBMPlexSans.ttf"));
    const entryPath = path.join(tmpDir, "index.tsx");
    const tsx = `import React from "react";
import { AbsoluteFill, Composition, registerRoot, staticFile, useCurrentFrame, useVideoConfig } from "remotion";

const FONT_URL = staticFile("IBMPlexSans.ttf");

function cubicBezier(u: number, x1: number, y1: number, x2: number, y2: number): number {
  const cl = Math.max(0, Math.min(1, u));
  if (cl === 0 || cl === 1) return cl;
  let t = cl;
  for (let i = 0; i < 6; i++) {
    const inv = 1 - t;
    const x = 3 * inv * inv * t * x1 + 3 * inv * t * t * x2 + t * t * t;
    const dx = 3 * inv * inv * x1 + 6 * inv * t * (x2 - x1) + 3 * t * t * (1 - x2);
    if (Math.abs(dx) < 1e-6) break;
    t = Math.max(0, Math.min(1, t - (x - cl) / dx));
  }
  const inv = 1 - t;
  return 3 * inv * inv * t * y1 + 3 * inv * t * t * y2 + t * t * t;
}

const ExplainerCore: React.FC<any> = (inputProps) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;
  const s = inputProps.scene;
  const W = inputProps.width;
  const H = inputProps.height;
  const [x1, y1, x2, y2] = s.easing_cubic_bezier;
  const cL = 220, cR = 1700, cB = 800, cT = 270, cH = cB - cT;
  const groupW = (cR - cL) / s.bars.length;
  const barW = 68, barGap = 14;
  const cols = [s.accent_hex, s.ink_hex, s.secondary_bar_hex];

  const gridLines: React.ReactNode[] = [];
  for (let gx = 120; gx < W; gx += 120) {
    gridLines.push(<rect key={\`gx-\${gx}\`} x={gx} y={0} width={1} height={H} fill={s.grid_hex} />);
  }
  for (let gy = 120; gy < H; gy += 120) {
    gridLines.push(<rect key={\`gy-\${gy}\`} x={0} y={gy} width={W} height={1} fill={s.grid_hex} />);
  }

  const centers: [number, number][] = [];
  const barEls: React.ReactNode[] = [];
  s.bars.forEach((group: any, gi: number) => {
    const gx0 = cL + gi * groupW + 28;
    const eased = cubicBezier((t - gi * 0.14) / 1.1, x1, y1, x2, y2);
    const wave = 1 + 0.08 * Math.sin(2 * Math.PI * (t * 0.45 + gi * 0.22));
    group.values.forEach((val: number, si: number) => {
      const bh = Math.max(4, Math.floor(Math.min(1, (val / 850) * eased * wave) * cH));
      const bx0 = Math.floor(gx0 + si * (barW + barGap));
      const by0 = cB - bh;
      if (si === 0) centers.push([bx0 + barW * 0.5, by0 - 18]);
      barEls.push(<rect key={\`\${gi}-\${si}\`} x={bx0} y={by0} width={barW} height={bh} rx={8} fill={cols[si]} />);
    });
  });

  const stripes: React.ReactNode[] = [];
  for (let bi = 0; bi < 6; bi++) {
    stripes.push(
      <rect key={\`st-\${bi}\`} x={136 + bi * 88} y={74} width={44} height={98} fill={bi % 2 === 0 ? s.accent_hex : s.ink_hex} />
    );
  }

  const words = s.word_timeline;
  let active = 0;
  for (let i = 0; i < words.length; i++) {
    if (t >= words[i].start_s && t <= words[i].end_s) { active = i; break; }
    if (t > words[i].end_s) active = i;
  }
  const winStart = Math.floor(active / 6) * 6;
  const win = words.slice(winStart, winStart + 6);

  return (
    <AbsoluteFill style={{ backgroundColor: s.background_hex, fontFamily: "'FBInter', sans-serif" }}>
      <style>{\`
        @font-face {
          font-family: 'FBInter';
          src: url('\${FONT_URL}') format('truetype');
          font-weight: 100 900;
        }
      \`}</style>
      <svg width={W} height={H} viewBox={\`0 0 \${W} \${H}\`} style={{ position: "absolute", inset: 0 }}>
        <defs>
          <filter id="pillBlur" x="-20%" y="-20%" width="140%" height="140%">
            <feGaussianBlur stdDeviation={s.frosted_pill_blur_sigma_px} />
          </filter>
          <clipPath id="pillClip">
            <rect x={104} y={84} width={586} height={78} rx={36} />
          </clipPath>
        </defs>
        <rect width="100%" height="100%" fill={s.background_hex} />
        {gridLines}
        <rect x={cL} y={cB} width={cR - cL} height={2} fill="#94a3b8" />
        {barEls}
        <polyline
          fill="none"
          stroke={s.accent_hex}
          strokeWidth={5}
          points={centers.map(([x, y]) => \`\${x},\${y}\`).join(" ")}
        />
        {centers.map(([x, y], i) => (
          <circle key={i} cx={x} cy={y} r={9} fill={s.accent_hex} stroke={s.background_hex} strokeWidth={2} />
        ))}
        {stripes}
        <g clipPath="url(#pillClip)">
          <rect x={104} y={84} width={586} height={78} fill={s.background_hex} />
          <g filter="url(#pillBlur)">{stripes}</g>
          <rect x={104} y={84} width={586} height={78} fill={s.background_hex} fillOpacity={0.72} />
        </g>
        <rect x={104} y={84} width={586} height={78} rx={36} fill="none" stroke="#cbd5e1" strokeWidth={1} />
        <text x={132} y={135} fontFamily="FBInter" fontSize={34} fontWeight={400} fill={s.accent_hex}>
          {s.pill_stat}
        </text>
        <text x={296} y={135} fontFamily="FBInter" fontSize={34} fontWeight={400} fill={s.ink_hex}>
          {s.pill_label}
        </text>
        <text x={W / 2} y={1002} textAnchor="middle" fontFamily="FBInter" fontSize={42} fontWeight={400}>
          {win.map((w: any, i: number) => (
            <tspan key={i} fill={winStart + i === active ? s.accent_hex : s.ink_hex}>
              {i > 0 ? " " : ""}{w.word}
            </tspan>
          ))}
        </text>
      </svg>
    </AbsoluteFill>
  );
};

registerRoot(() => (
  <Composition
    id="ExplainerCore"
    component={ExplainerCore}
    durationInFrames={${totalFrames}}
    fps={${fps}}
    width={${width}}
    height={${height}}
  />
));
`;
    fs.writeFileSync(entryPath, tsx, "utf-8");
    kgArgs = [
      "render", entryPath,
      "--comp", "ExplainerCore",
      "--props", path.resolve(specPath),
      "--concurrency", String(concurrency),
      "--sequence", "--image-format", "png", "--offline",
      "-o", framesDir,
    ];
  } else {
    // HyperFrames-style HTML entry for Kinetograph
    const htmlPath = path.join(tmpDir, "index.html");
    fs.copyFileSync(fontAbs, path.join(tmpDir, "IBMPlexSans.ttf"));
    const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8" />
<meta name="viewport" content="width=${width}, height=${height}" />
<title>FrameBench T1-A Kinetograph</title>
<style>
@font-face {
  font-family: 'FBInter';
  src: url('./IBMPlexSans.ttf') format('truetype');
  font-weight: 100 900;
}
html, body { margin: 0; padding: 0; overflow: hidden; background: ${spec.scene.background_hex}; }
#root { position: relative; width: ${width}px; height: ${height}px; overflow: hidden; }
canvas { display: block; width: ${width}px; height: ${height}px; }
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-width="${width}" data-height="${height}" data-fps="${fps}" data-duration="${durationS}">
  <section id="stage" class="clip" data-start="0" data-duration="${durationS}">
    <canvas id="c" width="${width}" height="${height}"></canvas>
  </section>
</div>
<script>
const SPEC = ${JSON.stringify(spec)};
const TOTAL_FRAMES = ${totalFrames};
const DURATION = ${durationS};
const canvas = document.getElementById('c');
const ctx = canvas.getContext('2d', { alpha: false });

function cubicBezier(u, x1, y1, x2, y2) {
  u = Math.max(0, Math.min(1, u));
  if (u === 0 || u === 1) return u;
  let t = u;
  for (let i = 0; i < 6; i++) {
    const inv = 1 - t;
    const x = 3*inv*inv*t*x1 + 3*inv*t*t*x2 + t*t*t;
    const dx = 3*inv*inv*x1 + 6*inv*t*(x2-x1) + 3*t*t*(1-x2);
    if (Math.abs(dx) < 1e-6) break;
    t = Math.max(0, Math.min(1, t - (x - u)/dx));
  }
  const inv = 1 - t;
  return 3*inv*inv*t*y1 + 3*inv*t*t*y2 + t*t*t;
}

function roundRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
}

function drawAt(tSec) {
  const frameIdx = Math.max(0, Math.min(TOTAL_FRAMES - 1, Math.round(tSec * SPEC.fps)));
  const s = SPEC.scene;
  const t = frameIdx / SPEC.fps;
  const W = SPEC.width, H = SPEC.height;
  ctx.fillStyle = s.background_hex;
  ctx.fillRect(0, 0, W, H);

  ctx.fillStyle = s.grid_hex;
  for (let gx = 120; gx < W; gx += 120) ctx.fillRect(gx, 0, 1, H);
  for (let gy = 120; gy < H; gy += 120) ctx.fillRect(0, gy, W, 1);

  const cL = 220, cR = 1700, cB = 800, cT = 270, cH = cB - cT;
  ctx.fillStyle = '#94a3b8';
  ctx.fillRect(cL, cB, cR - cL, 2);

  const bars = s.bars;
  const groupW = (cR - cL) / bars.length;
  const barW = 68, barGap = 14;
  const centers = [];
  const ez = s.easing_cubic_bezier;
  const cols = [s.accent_hex, s.ink_hex, s.secondary_bar_hex];

  for (let gi = 0; gi < bars.length; gi++) {
    const gx0 = cL + gi * groupW + 28;
    const eased = cubicBezier((t - gi * 0.14) / 1.1, ez[0], ez[1], ez[2], ez[3]);
    const wave = 1 + 0.08 * Math.sin(2 * Math.PI * (t * 0.45 + gi * 0.22));
    for (let si = 0; si < 3; si++) {
      const norm = Math.min(1, (bars[gi].values[si] / 850) * eased * wave);
      const bh = Math.max(4, Math.floor(norm * cH));
      const bx0 = Math.floor(gx0 + si * (barW + barGap));
      const by0 = cB - bh;
      ctx.fillStyle = cols[si];
      roundRect(ctx, bx0, by0, barW, bh, 8);
      ctx.fill();
      if (si === 0) centers.push([bx0 + barW * 0.5, by0 - 18]);
    }
  }

  ctx.strokeStyle = s.accent_hex;
  ctx.lineWidth = 5;
  ctx.beginPath();
  centers.forEach(([x, y], i) => (i === 0 ? ctx.moveTo(x, y) : ctx.lineTo(x, y)));
  ctx.stroke();
  centers.forEach(([x, y]) => {
    ctx.beginPath(); ctx.arc(x, y, 9, 0, Math.PI * 2);
    ctx.fillStyle = s.accent_hex; ctx.fill();
    ctx.strokeStyle = s.background_hex; ctx.lineWidth = 2; ctx.stroke();
  });

  for (let bi = 0; bi < 6; bi++) {
    ctx.fillStyle = (bi % 2 === 0) ? s.accent_hex : s.ink_hex;
    ctx.fillRect(136 + bi * 88, 74, 44, 98);
  }

  const px0 = 104, py0 = 84, pw = 586, ph = 78;
  ctx.save();
  roundRect(ctx, px0, py0, pw, ph, 36);
  ctx.clip();
  ctx.filter = 'blur(' + s.frosted_pill_blur_sigma_px + 'px)';
  ctx.drawImage(canvas, px0, py0, pw, ph, px0, py0, pw, ph);
  ctx.filter = 'none';
  ctx.fillStyle = 'rgba(248, 250, 252, 0.72)';
  ctx.fillRect(px0, py0, pw, ph);
  ctx.restore();
  ctx.strokeStyle = '#cbd5e1';
  ctx.lineWidth = 1;
  roundRect(ctx, px0, py0, pw, ph, 36);
  ctx.stroke();

  ctx.textBaseline = 'alphabetic';
  ctx.textAlign = 'left';
  ctx.font = '400 34px FBInter';
  ctx.fillStyle = s.accent_hex;
  ctx.fillText(s.pill_stat, 132, 135);
  ctx.fillStyle = s.ink_hex;
  ctx.fillText(s.pill_label, 296, 135);

  const words = s.word_timeline;
  let active = 0;
  for (let i = 0; i < words.length; i++) {
    if (t >= words[i].start_s && t <= words[i].end_s) { active = i; break; }
    if (t > words[i].end_s) active = i;
  }
  const winStart = Math.floor(active / 6) * 6;
  const win = words.slice(winStart, winStart + 6);
  ctx.font = '400 42px FBInter';
  const full = win.map(x => x.word).join(' ');
  const startX = (W - ctx.measureText(full).width) * 0.5;
  const cy = 1002;
  win.forEach((item, idx) => {
    const prefix = idx > 0 ? win.slice(0, idx).map(x => x.word).join(' ') + ' ' : '';
    const wx = startX + ctx.measureText(prefix).width;
    ctx.fillStyle = (winStart + idx === active) ? s.accent_hex : s.ink_hex;
    ctx.fillText(item.word, wx, cy);
  });
}

let curT = 0;
const timeline = {
  duration: () => DURATION,
  totalDuration: () => DURATION,
  time: (v) => { if (typeof v === 'number') { curT = v; drawAt(v); return timeline; } return curT; },
  seek: (v) => { curT = Number(v) || 0; drawAt(curT); return timeline; },
  progress: (p) => { if (typeof p === 'number') { curT = p * DURATION; drawAt(curT); return timeline; } return curT / DURATION; },
  pause: () => timeline,
  paused: () => true,
  play: () => timeline,
};
if (document.fonts && typeof document.fonts.load === 'function') {
  Promise.all([
    document.fonts.load('400 34px FBInter'),
    document.fonts.load('400 42px FBInter'),
  ]).then(() => drawAt(curT)).catch(() => drawAt(curT));
}
drawAt(0);
window.__timelines = window.__timelines || {};
window.__timelines['main'] = timeline;
</script>
</body></html>`;
    fs.writeFileSync(htmlPath, html, "utf-8");
    kgArgs = [
      "render", htmlPath,
      "--concurrency", String(concurrency),
      "--sequence", "--image-format", "png", "--offline",
      "-o", framesDir,
    ];
  }

  const kgCwdTool = kgBin.includes(`${path.sep}node_modules${path.sep}.bin${path.sep}`)
    ? path.resolve(path.dirname(kgBin), "..", "..")
    : kgCwd;

  const kgEnv = {
    ...process.env,
    KINETOGRAPH_NO_UPDATE_CHECK: "1",
    KINETOGRAPH_OFFLINE: "1",
  };
  const kgRes = spawnSync(kgBin, kgArgs, { encoding: "utf-8", cwd: kgCwdTool, env: kgEnv });
  const combinedOut = `${kgRes.stdout || ""}\n${kgRes.stderr || ""}`;
  if (kgRes.status !== 0) {
    exitCode = kgRes.status || 1;
    throw new Error(`kinetograph render failed (rc=${exitCode}): ${combinedOut.slice(0, 500)}`);
  }

  // Fail-closed verification that Kinetograph actually used Skia GPU (not Skia CPU fallback)
  if (!/renderer:\s*Skia GPU/i.test(combinedOut)) {
    exitCode = 1;
    throw new Error(`Kinetograph did not report 'renderer: Skia GPU' (output: ${combinedOut.slice(0, 400)})`);
  }

  const pngs = fs.readdirSync(framesDir).filter(f => f.endsWith(".png")).sort();
  if (pngs.length !== totalFrames) {
    exitCode = 1;
    throw new Error(`Expected exactly ${totalFrames} PNG frames, got ${pngs.length}`);
  }
  const m = pngs[0].match(/^(.*?)(\d+)\.png$/);
  const startNum = m ? parseInt(m[2], 10) : 0;
  const pad = m ? m[2].length : 3;
  const prefix = m ? m[1] : "";
  const pattern = path.join(framesDir, `${prefix}%0${pad}d.png`);

  const ffArgs = ["-y", "-v", "error", "-framerate", String(fps), "-start_number", String(startNum), "-i", pattern];
  if (mode === "x264" && audioPath) ffArgs.push("-i", audioPath);
  ffArgs.push("-frames:v", String(totalFrames));
  if (mode === "ffv1") {
    ffArgs.push("-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", outPath);
  } else {
    ffArgs.push(
      "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,scale=out_color_matrix=bt709:out_range=tv",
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
    exitCode = ffRes.status || 1;
    throw new Error(`FFmpeg failed (rc=${exitCode}): ${(ffRes.stderr || "").slice(0, 500)}`);
  }
} catch (err) {
  if (!exitCode) exitCode = 1;
  console.error(String(err?.message || err));
} finally {
  fs.rmSync(tmpDir, { recursive: true, force: true });
}
if (exitCode !== 0) process.exit(exitCode);
