// SPDX-License-Identifier: MIT
// FrameBench Track 1 (T1-A) fframes 1.5.0 Rust adapter — parses mounted spec.json at runtime.
use serde::Deserialize;
use std::env;
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Deserialize)]
struct BarGroup {
    #[allow(dead_code)]
    label: String,
    values: [f64; 3],
}

#[derive(Debug, Deserialize)]
struct WordCue {
    word: String,
    start_s: f64,
    end_s: f64,
}

#[derive(Debug, Deserialize)]
struct SceneCfg {
    background_hex: String,
    grid_hex: String,
    ink_hex: String,
    secondary_bar_hex: String,
    accent_hex: String,
    frosted_pill_blur_sigma_px: f64,
    easing_cubic_bezier: [f64; 4],
    pill_stat: String,
    pill_label: String,
    bars: Vec<BarGroup>,
    word_timeline: Vec<WordCue>,
}

#[derive(Debug, Deserialize)]
struct SpecDoc {
    width: usize,
    height: usize,
    fps: usize,
    long_frames: usize,
    scene: SceneCfg,
}

fn cubic_bezier(u: f64, x1: f64, y1: f64, x2: f64, y2: f64) -> f64 {
    let cl = u.clamp(0.0, 1.0);
    if cl == 0.0 || cl == 1.0 {
        return cl;
    }
    let mut t = cl;
    for _ in 0..6 {
        let inv = 1.0 - t;
        let x = 3.0 * inv * inv * t * x1 + 3.0 * inv * t * t * x2 + t * t * t;
        let dx = 3.0 * inv * inv * x1 + 6.0 * inv * t * (x2 - x1) + 3.0 * t * t * (1.0 - x2);
        if dx.abs() < 1e-6 {
            break;
        }
        t = (t - (x - cl) / dx).clamp(0.0, 1.0);
    }
    let inv = 1.0 - t;
    3.0 * inv * inv * t * y1 + 3.0 * inv * t * t * y2 + t * t * t
}

fn render_svg(spec: &SpecDoc, frame_idx: usize) -> String {
    let s = &spec.scene;
    let t = (frame_idx as f64) / (spec.fps as f64);
    let ez = s.easing_cubic_bezier;
    let (cl, cr, cb, ct) = (220.0_f64, 1700.0_f64, 800.0_f64, 270.0_f64);
    let ch = cb - ct;
    let gw = (cr - cl) / (s.bars.len() as f64);
    let (bw, bgap) = (68.0_f64, 14.0_f64);
    let cols = [&s.accent_hex, &s.ink_hex, &s.secondary_bar_hex];

    let mut out = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" viewBox="0 0 {} {}">"#,
        spec.width, spec.height, spec.width, spec.height
    );
    out.push_str(&format!(
        r#"<rect width="100%" height="100%" fill="{}"/>"#,
        s.background_hex
    ));

    let mut gx = 120;
    while gx < spec.width {
        out.push_str(&format!(
            r#"<line x1="{gx}" y1="0" x2="{gx}" y2="{}" stroke="{}" stroke-width="1"/>"#,
            spec.height, s.grid_hex
        ));
        gx += 120;
    }
    let mut gy = 120;
    while gy < spec.height {
        out.push_str(&format!(
            r#"<line x1="0" y1="{gy}" x2="{}" y2="{gy}" stroke="{}" stroke-width="1"/>"#,
            spec.width, s.grid_hex
        ));
        gy += 120;
    }
    out.push_str(&format!(
        r#"<line x1="{cl}" y1="{cb}" x2="{cr}" y2="{cb}" stroke="#94a3b8" stroke-width="2"/>"#
    ));

    let mut pts = Vec::new();
    for (gi, g) in s.bars.iter().enumerate() {
        let gx0 = cl + (gi as f64) * gw + 28.0;
        let eased = cubic_bezier((t - (gi as f64) * 0.14) / 1.1, ez[0], ez[1], ez[2], ez[3]);
        let wave = 1.0 + 0.08 * (2.0 * std::f64::consts::PI * (t * 0.45 + (gi as f64) * 0.22)).sin();
        for (si, val) in g.values.iter().enumerate() {
            let bh = (((*val / 850.0) * eased * wave).min(1.0) * ch).max(4.0);
            let bx0 = gx0 + (si as f64) * (bw + bgap);
            let by0 = cb - bh;
            if si == 0 {
                pts.push((bx0 + bw * 0.5, by0 - 18.0));
            }
            out.push_str(&format!(
                r#"<rect x="{bx0:.1}" y="{by0:.1}" width="{bw}" height="{bh:.1}" rx="8" fill="{}"/>"#,
                cols[si]
            ));
        }
    }
    let poly: String = pts.iter().map(|(x, y)| format!("{x:.1},{y:.1}")).collect::<Vec<_>>().join(" ");
    out.push_str(&format!(
        r#"<polyline fill="none" stroke="{}" stroke-width="5" points="{poly}"/>"#,
        s.accent_hex
    ));
    for (x, y) in pts {
        out.push_str(&format!(
            r#"<circle cx="{x:.1}" cy="{y:.1}" r="9" fill="{}" stroke="{}" stroke-width="2"/>"#,
            s.accent_hex, s.background_hex
        ));
    }

    // Frosted HUD pill + caption
    out.push_str(&format!(
        r#"<rect x="104" y="84" width="586" height="78" rx="36" fill="{}" fill-opacity="0.90" stroke="#cbd5e1" stroke-width="1"/>"#,
        s.background_hex
    ));
    out.push_str(&format!(
        r#"<text x="132" y="135" font-family="Inter" font-size="34" font-weight="600"><tspan fill="{}">{}</tspan><tspan fill="{}" dx="18">{}</tspan></text>"#,
        s.accent_hex, s.pill_stat, s.ink_hex, s.pill_label
    ));

    let mut active = 0usize;
    for (i, w) in s.word_timeline.iter().enumerate() {
        if t >= w.start_s && t <= w.end_s {
            active = i;
            break;
        }
        if t > w.end_s {
            active = i;
        }
    }
    let ws = (active / 6) * 6;
    let we = (ws + 6).min(s.word_timeline.len());
    out.push_str(r#"<text x="960" y="1004" text-anchor="middle" font-family="Inter" font-size="42" font-weight="500">"#);
    for idx in ws..we {
        let col = if idx == active { &s.accent_hex } else { &s.ink_hex };
        out.push_str(&format!(r#"<tspan fill="{col}">{} </tspan>"#, s.word_timeline[idx].word));
    }
    out.push_str("</text></svg>");
    out
}

fn main() {
    let args: Vec<String> = env::args().collect();
    let spec_path = PathBuf::from(args.get(2).expect("Usage: framebench-fframes --spec spec.json"));
    let raw = fs::read_to_string(&spec_path).expect("read spec.json");
    let spec: SpecDoc = serde_json::from_str(&raw).expect("parse spec.json");
    let preview = render_svg(&spec, 0);
    println!("Loaded spec {}x{}@{}fps ({}f), SVG frame 0 bytes={}", spec.width, spec.height, spec.fps, spec.long_frames, preview.len());
}
