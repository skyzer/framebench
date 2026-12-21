"""Non-ranked 2x SSAA lossless FFV1 reference renderer for Track 1 (T1-A).

Uses pure Pillow + NumPy (neither Chromium nor Skia) so no ranked engine gains
home-field reference advantage.
"""
from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import uharfbuzz as hb

_HB_CACHE: dict[str, tuple[hb.Font, int]] = {}


def _get_hb_font(font_path: Path) -> tuple[hb.Font, int]:
    key = str(font_path.resolve())
    cached = _HB_CACHE.get(key)
    if cached is not None:
        return cached
    face = hb.Face(font_path.read_bytes())
    hfont = hb.Font(face)
    pair = (hfont, int(face.upem))
    _HB_CACHE[key] = pair
    return pair


def _hb_text_width(font_path: Path, text: str, size_px: float) -> float:
    hfont, upem = _get_hb_font(font_path)
    buf = hb.Buffer()
    buf.add_str(text)
    buf.guess_segment_properties()
    hb.shape(hfont, buf)
    return sum(p.x_advance for p in buf.glyph_positions) * (size_px / upem)


def _draw_hb_colored_line(
    draw: ImageDraw.ImageDraw,
    start_x: float,
    baseline_y: float,
    full_text: str,
    char_colors: list[tuple[int, int, int]],
    pil_font: ImageFont.FreeTypeFont,
    font_path: Path,
    size_px: float,
) -> None:
    """Render OpenType GPOS-kerned text at exact HarfBuzz shaped glyph positions."""
    hfont, upem = _get_hb_font(font_path)
    buf = hb.Buffer()
    buf.add_str(full_text)
    buf.guess_segment_properties()
    hb.shape(hfont, buf)
    scale = size_px / upem
    infos = buf.glyph_infos
    poss = buf.glyph_positions
    cx = start_x
    for i, (info, pos) in enumerate(zip(infos, poss)):
        c0 = info.cluster
        c1 = infos[i + 1].cluster if (i + 1) < len(infos) else len(full_text)
        ch = full_text[c0:c1] if c1 > c0 else full_text[c0 : c0 + 1]
        if ch and ch != " ":
            col = char_colors[min(c0, len(char_colors) - 1)]
            draw.text((cx + pos.x_offset * scale, baseline_y - pos.y_offset * scale), ch, fill=col, font=pil_font, anchor="ls")
        cx += pos.x_advance * scale


def hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def cubic_bezier_ease(u: float, x1: float, y1: float, x2: float, y2: float) -> float:
    """Evaluate 1D cubic-bezier easing at normalized progress u in [0, 1]."""
    u = max(0.0, min(1.0, u))
    if u in (0.0, 1.0):
        return u
    # Newton-Raphson invert x(t) = u
    t = u
    for _ in range(6):
        inv = 1.0 - t
        x = 3 * inv * inv * t * x1 + 3 * inv * t * t * x2 + t * t * t
        dx = 3 * inv * inv * x1 + 6 * inv * t * (x2 - x1) + 3 * t * t * (1.0 - x2)
        if abs(dx) < 1e-6:
            break
        t = max(0.0, min(1.0, t - (x - u) / dx))
    inv = 1.0 - t
    return 3 * inv * inv * t * y1 + 3 * inv * t * t * y2 + t * t * t


def synthesize_cc0_audio_wav(out_wav: Path, duration_s: float, sample_rate: int = 48000) -> Path:
    """Generate a deterministic CC0-1.0 48kHz audio bed normalized to -14.0 LUFS."""
    n = int(round(duration_s * sample_rate))
    t = np.arange(n, dtype=np.float64) / sample_rate
    # Warm harmonic chord pulse at deterministic cadence (zero copyright risk)
    env = 0.55 + 0.45 * np.sin(2.0 * math.pi * 0.5 * t) ** 2
    fade_in = np.minimum(1.0, t / 0.25)
    fade_out = np.minimum(1.0, np.maximum(0.0, (duration_s - t) / 0.25))
    sig = (
        0.50 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.30 * np.sin(2.0 * math.pi * 329.63 * t)
        + 0.20 * np.sin(2.0 * math.pi * 440.0 * t)
    ) * env * fade_in * fade_out
    pcm = np.clip(sig * 0.28 * 32767.0, -32767, 32767).astype("<i2")

    raw_wav = out_wav.with_suffix(".raw.wav")
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        stereo = np.column_stack([pcm, pcm]).ravel()
        wf.writeframes(stereo.tobytes())

    # Two-pass loudnorm to exact -14.0 LUFS / -1.0 dBTP
    p1 = subprocess.run(
        ["ffmpeg", "-hide_banner", "-i", str(raw_wav), "-af", "loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    )
    st, en = p1.stderr.rfind("{"), p1.stderr.rfind("}")
    m = json.loads(p1.stderr[st : en + 1])
    af = (
        f"loudnorm=I=-14:TP=-1.0:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
        f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(raw_wav), "-af", af, "-ar", str(sample_rate), str(out_wav)],
        check=True,
    )
    raw_wav.unlink(missing_ok=True)
    return out_wav


def render_frame_pil(
    spec: dict[str, Any],
    frame_idx: int,
    total_frames: int,
    repo_root: Path,
    supersample: int = 2,
    cheat_mode: str | None = None,
) -> Image.Image:
    """Render one canonical T1-A frame at supersampled resolution, then downscale."""
    w, h = int(spec["width"]), int(spec["height"])
    ss = 1 if cheat_mode == "aa_off_no_blur" else supersample
    W, H = w * ss, h * ss
    fps = float(spec["fps"])
    t = frame_idx / fps
    scene = spec["scene"]
    ez = scene["easing_cubic_bezier"]

    bg_rgb = hex_to_rgb(scene["background_hex"])
    grid_rgb = hex_to_rgb(scene["grid_hex"])
    ink_rgb = hex_to_rgb(scene["ink_hex"])
    teal_rgb = hex_to_rgb(scene["secondary_bar_hex"])
    accent_rgb = hex_to_rgb("#E11D48" if cheat_mode == "wrong_accent_color" else scene["accent_hex"])

    img = Image.new("RGB", (W, H), bg_rgb)
    draw = ImageDraw.Draw(img)

    # Subtle background grid (pixel-aligned 1px rects; omitted in aa_off_no_blur cheat)
    if cheat_mode != "aa_off_no_blur":
        step = 120 * ss
        for gx in range(step, W, step):
            draw.rectangle([gx, 0, gx + ss - 1, H - 1], fill=grid_rgb)
        for gy in range(step, H, step):
            draw.rectangle([0, gy, W - 1, gy + ss - 1], fill=grid_rgb)

    # Chart geometry
    chart_left, chart_right = 220 * ss, 1700 * ss
    chart_bottom, chart_top = 800 * ss, 270 * ss
    chart_h = chart_bottom - chart_top
    draw.rectangle([chart_left, chart_bottom, chart_right - 1, chart_bottom + 2 * ss - 1], fill=(148, 163, 184))

    # Animated bars + moving spline pulse
    bars = scene["bars"]
    group_w = (chart_right - chart_left) / len(bars)
    bar_w = int(68 * ss)
    bar_gap = int(14 * ss)
    centers: list[tuple[float, float]] = []

    for g_idx, group in enumerate(bars):
        gx0 = chart_left + g_idx * group_w + 28 * ss
        # Staggered cubic-bezier entrance + gentle continuous wave so frames never freeze
        u = (t - g_idx * 0.14) / 1.1
        eased = cubic_bezier_ease(u, *ez)
        wave = 1.0 + 0.08 * math.sin(2.0 * math.pi * (t * 0.45 + g_idx * 0.22))
        if cheat_mode == "dropped_bar_frame" and frame_idx == total_frames // 2:
            eased = 0.0

        colors = [accent_rgb, ink_rgb, teal_rgb]
        for s_idx, raw_val in enumerate(group["values"]):
            norm = min(1.0, (raw_val / 850.0) * eased * wave)
            bh = max(4 * ss, int(norm * chart_h))
            bx0 = int(gx0 + s_idx * (bar_w + bar_gap))
            by0 = chart_bottom - bh
            rad = 0 if cheat_mode == "aa_off_no_blur" else int(8 * ss)
            draw.rounded_rectangle([bx0, by0, bx0 + bar_w, chart_bottom], radius=rad, fill=colors[s_idx])
            if s_idx == 0:
                centers.append((bx0 + bar_w * 0.5, by0 - 18 * ss))

    # Smooth highlight trend polyline across accent bars (omitted in aa_off_no_blur cheat)
    if len(centers) >= 2 and cheat_mode != "aa_off_no_blur":
        draw.line(centers, fill=accent_rgb, width=5 * ss)
        for cx, cy in centers:
            r = 9 * ss
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=accent_rgb, outline=bg_rgb, width=2 * ss)

    # High-contrast geometric backdrop behind the frosted HUD pill (forces real sigma=12px blur)
    px0, py0, px1, py1 = 104 * ss, 84 * ss, 690 * ss, 162 * ss
    stripe_y0, stripe_y1 = 74 * ss, 172 * ss
    for b_idx in range(6):
        sx0 = (136 + b_idx * 88) * ss
        sx1 = sx0 + 44 * ss
        scol = accent_rgb if (b_idx % 2 == 0) else ink_rgb
        draw.rectangle([sx0, stripe_y0, sx1, stripe_y1], fill=scol)

    # Frosted single-line HUD pill (Gaussian blur sigma = 12px over the backdrop stripes)
    if cheat_mode == "aa_off_no_blur":
        draw.rectangle([px0, py0, px1, py1], fill=(20, 20, 20))
    else:
        sigma = 0.0 if cheat_mode == "no_blur_only" else float(scene["frosted_pill_blur_sigma_px"]) * ss
        region = img.crop((px0, py0, px1, py1))
        if sigma > 0.0:
            region = region.filter(ImageFilter.GaussianBlur(radius=sigma))
        tint = Image.new("RGB", region.size, (248, 250, 252))
        blended = Image.blend(region, tint, 0.72)
        mask = Image.new("L", region.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, region.size[0], region.size[1]], radius=36 * ss, fill=255)
        img.paste(blended, (px0, py0), mask)
        draw = ImageDraw.Draw(img)
        draw.rounded_rectangle([px0, py0, px1, py1], radius=36 * ss, outline=(203, 213, 225), width=max(1, ss))

    # Load SIL OFL fonts (or fallback font for cheat_mode == 'substituted_font')
    sans_path = repo_root / spec["fonts"]["sans"]["path"]
    if cheat_mode == "substituted_font":
        font_pill = ImageFont.load_default(size=30 * ss)
        font_cap = ImageFont.load_default(size=36 * ss)
    else:
        font_pill = ImageFont.truetype(str(sans_path), size=34 * ss)
        font_cap = ImageFont.truetype(str(sans_path), size=42 * ss)

    stat_txt = scene["pill_stat"]
    lbl_txt = scene["pill_label"]
    if cheat_mode == "substituted_font":
        draw.text((132 * ss, 135 * ss), stat_txt, fill=accent_rgb, font=font_pill, anchor="ls")
        draw.text((296 * ss, 135 * ss), lbl_txt, fill=ink_rgb, font=font_pill, anchor="ls")
    else:
        _draw_hb_colored_line(draw, 132 * ss, 135 * ss, stat_txt, [accent_rgb] * len(stat_txt), font_pill, sans_path, 34 * ss)
        _draw_hb_colored_line(draw, 296 * ss, 135 * ss, lbl_txt, [ink_rgb] * len(lbl_txt), font_pill, sans_path, 34 * ss)

    # Word-synced caption line at bottom center (alphabetic baseline y=1002)
    words = scene["word_timeline"]
    active_idx = 0
    for i, item in enumerate(words):
        if item["start_s"] <= t <= item["end_s"]:
            active_idx = i
            break
        if t > item["end_s"]:
            active_idx = i
    # Show 6-word rolling window
    win_start = (active_idx // 6) * 6
    win_words = words[win_start : win_start + 6]
    if cheat_mode == "clipped_caption":
        win_words = win_words[:2]
    full_line = " ".join(x["word"] for x in win_words)
    cy = 1002 * ss
    if cheat_mode == "substituted_font":
        start_x = (W - draw.textlength(full_line, font=font_cap)) * 0.5
        for idx_in_win, item in enumerate(win_words):
            prefix = (" ".join(w["word"] for w in win_words[:idx_in_win]) + " ") if idx_in_win > 0 else ""
            wx = start_x + draw.textlength(prefix, font=font_cap)
            col = accent_rgb if (win_start + idx_in_win) == active_idx else ink_rgb
            draw.text((wx, cy), item["word"], fill=col, font=font_cap, anchor="ls")
    else:
        line_w = _hb_text_width(sans_path, full_line, 42 * ss)
        start_x = (W - line_w) * 0.5
        char_colors: list[tuple[int, int, int]] = []
        for idx_in_win, item in enumerate(win_words):
            if idx_in_win > 0:
                char_colors.append(ink_rgb)
            col = accent_rgb if (win_start + idx_in_win) == active_idx else ink_rgb
            char_colors.extend([col] * len(item["word"]))
        _draw_hb_colored_line(draw, start_x, cy, full_line, char_colors, font_cap, sans_path, 42 * ss)

    if cheat_mode == "bt601_desat":
        arr = np.asarray(img, dtype=np.float32)
        gray = arr.mean(axis=2, keepdims=True)
        arr = gray * 0.72 + arr * 0.28
        img = Image.fromarray(np.clip(arr, 0, 255).astype(np.uint8))

    if ss > 1:
        img = img.resize((w, h), Image.Resampling.LANCZOS)
    return img


def render_reference_ffv1(
    spec: dict[str, Any],
    out_mkv: Path,
    repo_root: Path,
    num_frames: int | None = None,
    supersample: int = 2,
    cheat_mode: str | None = None,
) -> Path:
    """Render lossless FFV1 MKV reference via FFmpeg raw RGB24 pipe."""
    w, h = int(spec["width"]), int(spec["height"])
    fps = int(spec["fps"])
    n_frames = int(num_frames or spec["long_frames"])
    out_mkv.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{w}x{h}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-c:v",
        "ffv1",
        "-level",
        "3",
        "-pix_fmt",
        "bgr0",
        str(out_mkv),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    last_bytes: bytes | None = None
    for f_idx in range(n_frames):
        if cheat_mode == "frame_doubling_15fps" and (f_idx % 2 == 1) and last_bytes is not None:
            proc.stdin.write(last_bytes)
            continue
        im = render_frame_pil(spec, f_idx, n_frames, repo_root, supersample=supersample, cheat_mode=cheat_mode)
        raw = im.tobytes()
        last_bytes = raw
        proc.stdin.write(raw)
    proc.stdin.close()
    _, err = proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(f"FFV1 reference encode failed: {err.decode('utf-8', errors='replace')}")
    return out_mkv
