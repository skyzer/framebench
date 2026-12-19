// SPDX-License-Identifier: MIT
// FrameBench Track 1 (T1-A) Remotion React composition reading mounted spec.json at runtime.
import React from "react";
import { AbsoluteFill, useCurrentFrame, useVideoConfig } from "remotion";

export interface T1ASpec {
  width: number;
  height: number;
  fps: number;
  scene: {
    background_hex: string;
    grid_hex: string;
    ink_hex: string;
    secondary_bar_hex: string;
    accent_hex: string;
    frosted_pill_blur_sigma_px: number;
    easing_cubic_bezier: [number, number, number, number];
    pill_stat: string;
    pill_label: string;
    bars: { label: string; values: [number, number, number] }[];
    word_timeline: { word: string; start_s: number; end_s: number }[];
  };
}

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

export const ExplainerCore: React.FC<{ spec: T1ASpec }> = ({ spec }) => {
  const frame = useCurrentFrame();
  const { fps } = useVideoConfig();
  const t = frame / fps;
  const s = spec.scene;
  const [x1, y1, x2, y2] = s.easing_cubic_bezier;
  const cL = 220, cR = 1700, cB = 800, cT = 270, cH = cB - cT;
  const groupW = (cR - cL) / s.bars.length;
  const barW = 68, barGap = 14;
  const cols = [s.accent_hex, s.ink_hex, s.secondary_bar_hex];

  const centers: [number, number][] = [];
  const barEls: React.ReactNode[] = [];
  s.bars.forEach((group, gi) => {
    const gx0 = cL + gi * groupW + 28;
    const eased = cubicBezier((t - gi * 0.14) / 1.1, x1, y1, x2, y2);
    const wave = 1 + 0.08 * Math.sin(2 * Math.PI * (t * 0.45 + gi * 0.22));
    group.values.forEach((val, si) => {
      const bh = Math.max(4, Math.floor(Math.min(1, (val / 850) * eased * wave) * cH));
      const bx0 = Math.floor(gx0 + si * (barW + barGap));
      const by0 = cB - bh;
      if (si === 0) centers.push([bx0 + barW * 0.5, by0 - 18]);
      barEls.push(<rect key={`${gi}-${si}`} x={bx0} y={by0} width={barW} height={bh} rx={8} fill={cols[si]} />);
    });
  });

  const words = s.word_timeline;
  let active = 0;
  for (let i = 0; i < words.length; i++) {
    if (t >= words[i].start_s && t <= words[i].end_s) { active = i; break; }
    if (t > words[i].end_s) active = i;
  }
  const winStart = Math.floor(active / 6) * 6;
  const win = words.slice(winStart, winStart + 6);

  return (
    <AbsoluteFill style={{ backgroundColor: s.background_hex, fontFamily: "Inter, sans-serif" }}>
      <svg width={spec.width} height={spec.height} style={{ position: "absolute", inset: 0 }}>
        <line x1={cL} y1={cB} x2={cR} y2={cB} stroke="#94a3b8" strokeWidth={2} />
        {barEls}
        <polyline
          fill="none"
          stroke={s.accent_hex}
          strokeWidth={5}
          points={centers.map(([x, y]) => `${x},${y}`).join(" ")}
        />
        {centers.map(([x, y], i) => (
          <circle key={i} cx={x} cy={y} r={9} fill={s.accent_hex} stroke={s.background_hex} strokeWidth={2} />
        ))}
      </svg>
      <div
        style={{
          position: "absolute", left: 104, top: 84, width: 586, height: 78, borderRadius: 36,
          backgroundColor: "rgba(248, 250, 252, 0.86)",
          backdropFilter: `blur(${s.frosted_pill_blur_sigma_px}px)`,
          border: "1px solid #cbd5e1", display: "flex", alignItems: "center", paddingLeft: 28,
          fontSize: 34, fontWeight: 600,
        }}
      >
        <span style={{ color: s.accent_hex }}>{s.pill_stat}</span>
        <span style={{ color: s.ink_hex, marginLeft: 18 }}>{s.pill_label}</span>
      </div>
      <div style={{ position: "absolute", bottom: 68, width: "100%", textAlign: "center", fontSize: 42, fontWeight: 500 }}>
        {win.map((w, i) => (
          <span key={i} style={{ color: winStart + i === active ? s.accent_hex : s.ink_hex, marginRight: 10 }}>
            {w.word}
          </span>
        ))}
      </div>
    </AbsoluteFill>
  );
};
