// SPDX-License-Identifier: MIT
// FrameBench Track 1 (T1-A) fframes 1.5.0 real Video + Skia/tiny-skia renderer.
// Reads mounted spec.json + SIL OFL font at runtime (zero scene data baked into binary).
use fframes::cli::clap;
use fframes::media::PreloadedAudioData;
use fframes::{
    AVPixelFormat, AudioData, AudioMap, AudioTimestamp, Color, Duration, DynamicMediaProvider,
    EncoderOptions, FFramesContext, Frame, RawFontData, RenderOptions, Svgr, Video, YuvMatrix,
    cli,
};
use fframes_skia_renderer::{
    SkiaPipelineConcurrencyPolicy, SkiaPipelineConfig, cli::SkiaRenderers,
};
use serde::Deserialize;
use std::fs;
use std::path::PathBuf;
use std::process::ExitCode;
use std::sync::Arc;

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
struct FontSpec {
    path: String,
}

#[derive(Debug, Deserialize)]
struct FontsMap {
    sans: FontSpec,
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
    fonts: FontsMap,
    scene: SceneCfg,
}

#[derive(Debug, clap::Args)]
struct BenchArgs {
    /// Path to canonical or mutated T1-A spec.json
    #[arg(long)]
    spec: PathBuf,
    /// Repository root used to resolve relative font paths in spec.json
    #[arg(long, default_value = ".")]
    repo_root: PathBuf,
    /// Override frame count (e.g. 150 for short slope run, 600 for full run)
    #[arg(long)]
    frames: Option<usize>,
    /// Output encoding mode: x264 (canonical BT.709 MP4) or ffv1 (lossless render-only MKV)
    #[arg(long, default_value = "x264")]
    mode: String,
    /// Optional 48kHz stereo WAV audio bed to mux natively into canonical x264 output
    #[arg(long)]
    audio: Option<PathBuf>,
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

fn xml_escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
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

    let mut out = String::with_capacity(8192);
    out.push_str(&format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="{}" height="{}" viewBox="0 0 {} {}">"#,
        spec.width, spec.height, spec.width, spec.height
    ));
    out.push_str(&format!(
        r#"<defs><filter id="pillBlur" x="-20%" y="-20%" width="140%" height="140%"><feGaussianBlur stdDeviation="{:.1}"/></filter><clipPath id="pillClip"><rect x="104" y="84" width="586" height="78" rx="36"/></clipPath></defs>"#,
        s.frosted_pill_blur_sigma_px
    ));
    out.push_str(&format!(
        r#"<rect width="100%" height="100%" fill="{}"/>"#,
        s.background_hex
    ));

    // Subtle grid (pixel-aligned 1px rects matching Pillow & Canvas)
    let mut gx = 120usize;
    while gx < spec.width {
        out.push_str(&format!(
            r#"<rect x="{gx}" y="0" width="1" height="{}" fill="{}"/>"#,
            spec.height, s.grid_hex
        ));
        gx += 120;
    }
    let mut gy = 120usize;
    while gy < spec.height {
        out.push_str(&format!(
            r#"<rect x="0" y="{gy}" width="{}" height="1" fill="{}"/>"#,
            spec.width, s.grid_hex
        ));
        gy += 120;
    }
    out.push_str(&format!(
        r##"<rect x="{cl}" y="{cb}" width="{}" height="2" fill="#94a3b8"/>"##,
        cr - cl
    ));

    // Bars + trend polyline
    let mut pts = Vec::with_capacity(s.bars.len());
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
    let poly: String = pts
        .iter()
        .map(|(x, y)| format!("{x:.1},{y:.1}"))
        .collect::<Vec<_>>()
        .join(" ");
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

    // High-contrast geometric backdrop behind the frosted HUD pill (verifies real Gaussian blur)
    for b_idx in 0..6usize {
        let sx = 136 + b_idx * 88;
        let scol = if b_idx % 2 == 0 { &s.accent_hex } else { &s.ink_hex };
        out.push_str(&format!(
            r#"<rect x="{sx}" y="74" width="44" height="98" fill="{scol}"/>"#
        ));
    }

    // Frosted HUD pill: clipped Gaussian-blurred backdrop + 0.72 frosted white glass overlay
    out.push_str(r#"<g clip-path="url(#pillClip)">"#);
    out.push_str(&format!(r#"<rect x="104" y="84" width="586" height="78" fill="{}"/>"#, s.background_hex));
    out.push_str(r#"<g filter="url(#pillBlur)">"#);
    for b_idx in 0..6usize {
        let sx = 136 + b_idx * 88;
        let scol = if b_idx % 2 == 0 { &s.accent_hex } else { &s.ink_hex };
        out.push_str(&format!(
            r#"<rect x="{sx}" y="74" width="44" height="98" fill="{scol}"/>"#
        ));
    }
    out.push_str(r#"</g>"#);
    out.push_str(&format!(
        r#"<rect x="104" y="84" width="586" height="78" fill="{}" fill-opacity="0.72"/>"#,
        s.background_hex
    ));
    out.push_str(r#"</g>"#);
    out.push_str(r##"<rect x="104" y="84" width="586" height="78" rx="36" fill="none" stroke="#cbd5e1" stroke-width="1"/>"##);
    out.push_str(&format!(
        r#"<text x="132" y="135" font-family="IBM Plex Sans" font-size="34" font-weight="400" fill="{}">{}</text>"#,
        s.accent_hex,
        xml_escape(&s.pill_stat)
    ));
    out.push_str(&format!(
        r#"<text x="296" y="135" font-family="IBM Plex Sans" font-size="34" font-weight="400" fill="{}">{}</text>"#,
        s.ink_hex,
        xml_escape(&s.pill_label)
    ));

    // Word-synced caption line (alphabetic baseline y=1002)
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
    out.push_str(
        r#"<text x="960" y="1002" text-anchor="middle" xml:space="preserve" font-family="IBM Plex Sans" font-size="42" font-weight="400">"#,
    );
    for idx in ws..we {
        let col = if idx == active { &s.accent_hex } else { &s.ink_hex };
        if idx > ws {
            out.push(' ');
        }
        out.push_str(&format!(
            r#"<tspan fill="{col}">{}</tspan>"#,
            xml_escape(&s.word_timeline[idx].word)
        ));
    }
    out.push_str("</text></svg>");
    out
}

#[derive(Debug)]
struct FrameBenchT1A {
    spec: SpecDoc,
    num_frames: usize,
    has_audio: bool,
}

impl Video for FrameBenchT1A {
    const FPS: usize = 30;
    const WIDTH: usize = 1920;
    const HEIGHT: usize = 1080;
    const BACKGROUND_COLOR: Color = Color::WHITE;

    fn duration(&self) -> Duration<'_> {
        Duration::Frames(self.num_frames)
    }

    fn audio(&self) -> AudioMap<'_> {
        if self.has_audio {
            AudioMap::from([("bed", AudioTimestamp::Second(0.0)..AudioTimestamp::Eof)])
        } else {
            AudioMap::none()
        }
    }

    fn render_frame<'a>(&'a self, frame: Frame, _ctx: &FFramesContext<'a, '_>) -> Svgr<'a> {
        Svgr::from(render_svg(&self.spec, frame.index))
    }
}

fn main() -> ExitCode {
    let args = cli::parse::<BenchArgs>();
    let raw = fs::read_to_string(&args.app.spec).expect("read spec.json");
    let spec: SpecDoc = serde_json::from_str(&raw).expect("parse spec.json");
    let num_frames = args.app.frames.unwrap_or(spec.long_frames);
    let is_ffv1 = args.app.mode == "ffv1";

    let font_path = args.app.repo_root.join(&spec.fonts.sans.path);
    let font_bytes = fs::read(&font_path).expect("read SIL OFL font");
    let mut media = DynamicMediaProvider::default().with_font(RawFontData {
        file_name: font_path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("IBMPlexSans.ttf")
            .to_owned(),
        data: Arc::new(font_bytes),
    });

    let has_audio = if !is_ffv1 {
        if let Some(audio_path) = &args.app.audio {
            let decoded = PreloadedAudioData::decode_raw_file_stereo(None, audio_path)
                .expect("decode 48kHz stereo audio bed");
            media = media.with_audio("bed", AudioData::Preloaded(decoded));
            true
        } else {
            false
        }
    } else {
        false
    };

    let video = FrameBenchT1A {
        spec,
        num_frames,
        has_audio,
    };

    let video_encoder_options = if is_ffv1 {
        EncoderOptions {
            preferred_encoder: Some("ffv1"),
            pixel_format: AVPixelFormat::AV_PIX_FMT_BGR0,
            gop_size: 1,
            segment_frames: Some(num_frames),
            codec_params: Some(&[("level", "3"), ("threads", "0"), ("slices", "16")]),
            ..Default::default()
        }
    } else {
        EncoderOptions {
            preferred_encoder: Some("libx264"),
            pixel_format: AVPixelFormat::AV_PIX_FMT_YUV420P,
            color_matrix: YuvMatrix::Bt709,
            gop_size: 60,
            codec_params: Some(&[
                ("crf", "18"),
                ("preset", "medium"),
                (
                    "x264-params",
                    "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
                ),
            ]),
            ..Default::default()
        }
    };

    let audio_encoder_options = EncoderOptions {
        bitrate: Some(192_000),
        sample_rate: 48_000,
        ..Default::default()
    };

    cli::new(
        &video,
        RenderOptions {
            media: Some(&media),
            video_encoder_options,
            audio_encoder_options,
            ..Default::default()
        },
    )
    .args(args)
    .renderers(SkiaRenderers::gpu(SkiaPipelineConfig {
        concurrency_policy: SkiaPipelineConcurrencyPolicy::MaxPerformance,
        ..Default::default()
    }))
    .run()
}
