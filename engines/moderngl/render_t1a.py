#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""ModernGL + GLSL 330 headless GPU renderer for FrameBench Track 1 (T1-A v1.1.0).

Inspired by NVlabs/nanolize's nano-code2video ModernGL architecture:
- Standalone hardware OpenGL 3.3 Core context (EGL on Linux NVIDIA, native OpenGL on macOS).
- Rejects software rasterizers (llvmpipe / softpipe / swrast / Apple Software).
- Renders background grid, animated rounded bars, bezier trend curve, markers, and
  6-stripe backdrop purely in GLSL, followed by a true 2-pass separable GPU Gaussian
  blur (sigma=12px) over the frosted glass pill crop and GPU-composited HarfBuzz text.
- Streams raw rgb24 frames directly to FFmpeg (canonical libx264 + 48 kHz AAC or FFV1).
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

import moderngl
import numpy as np
from PIL import Image, ImageDraw, ImageFont
import uharfbuzz as hb

VS_QUAD = """#version 330
in vec2 in_pos;
out vec2 v_uv;
void main() {
    v_uv = in_pos * 0.5 + 0.5;
    gl_Position = vec4(in_pos, 0.0, 1.0);
}
"""

FS_SCENE = """#version 330
in vec2 v_uv;
out vec4 fragColor;

uniform vec2 u_res;
uniform vec3 u_bg;
uniform vec3 u_grid;
uniform vec3 u_ink;
uniform vec3 u_accent;

uniform int u_bar_count;
uniform vec4 u_bar_rects[24];
uniform vec3 u_bar_colors[24];

uniform int u_pt_count;
uniform vec2 u_pts[8];

float sdRoundedBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

float sdSegment(vec2 p, vec2 a, vec2 b) {
    vec2 pa = p - a, ba = b - a;
    float h = clamp(dot(pa, ba) / max(dot(ba, ba), 1e-6), 0.0, 1.0);
    return length(pa - ba * h);
}

void main() {
    // Top-left pixel coordinates matching Pillow / Canvas convention (0..W, 0..H)
    vec2 px = vec2(v_uv.x * u_res.x, (1.0 - v_uv.y) * u_res.y);
    vec3 col = u_bg;

    // 1. Subtle 120px 1px grid (x = 120, 240, ..., 1800; y = 120, 240, ..., 960)
    float fx = mod(px.x, 120.0);
    float fy = mod(px.y, 120.0);
    if ((px.x >= 120.0 && px.x < u_res.x - 1.0 && fx < 1.0) ||
        (px.y >= 120.0 && px.y < u_res.y - 1.0 && fy < 1.0)) {
        col = u_grid;
    }

    // 2. Chart baseline [220..1700, y=800..802]
    if (px.x >= 220.0 && px.x < 1700.0 && px.y >= 800.0 && px.y < 802.0) {
        col = vec3(148.0, 163.0, 184.0) / 255.0;
    }

    // 3. Animated grouped rounded bars (radius 8px)
    for (int i = 0; i < 24; i++) {
        if (i >= u_bar_count) break;
        vec4 r = u_bar_rects[i];
        vec2 c = 0.5 * (r.xy + r.zw);
        vec2 half_sz = 0.5 * (r.zw - r.xy);
        float d = sdRoundedBox(px - c, half_sz, 8.0);
        float a = clamp(0.5 - d, 0.0, 1.0);
        col = mix(col, u_bar_colors[i], a);
    }

    // 4. Trend polyline (width 5px) across accent bar centers
    if (u_pt_count >= 2) {
        float dline = 1e6;
        for (int i = 0; i < 7; i++) {
            if (i + 1 >= u_pt_count) break;
            dline = min(dline, sdSegment(px, u_pts[i], u_pts[i + 1]));
        }
        float la = clamp(2.5 + 0.5 - dline, 0.0, 1.0);
        col = mix(col, u_accent, la);
    }

    // 5. Circular markers (r=9px, 2px bg outline)
    for (int i = 0; i < 8; i++) {
        if (i >= u_pt_count) break;
        float dist = length(px - u_pts[i]);
        float outer_a = clamp(9.5 - dist, 0.0, 1.0);
        float inner_a = clamp(7.5 - dist, 0.0, 1.0);
        col = mix(col, u_bg, outer_a);
        col = mix(col, u_accent, inner_a);
    }

    // 6. High-contrast 6-stripe geometric backdrop behind frosted HUD pill
    if (px.y >= 74.0 && px.y <= 172.0) {
        for (int b = 0; b < 6; b++) {
            float sx0 = 136.0 + float(b) * 88.0;
            float sx1 = sx0 + 44.0;
            if (px.x >= sx0 && px.x <= sx1) {
                col = (mod(float(b), 2.0) < 0.5) ? u_accent : u_ink;
            }
        }
    }

    fragColor = vec4(col, 1.0);
}
"""

# 2-pass separable Gaussian blur over exact pill crop [104..690, 84..162] (586x78)
# Uses sigma=12.0 px, radius=36 px, clamped strictly inside the pill crop matching Pillow's crop->blur.
FS_BLUR_H = """#version 330
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_scene;
uniform vec2 u_res;
uniform vec4 u_pill_rect; // (px0, py0, px1, py1) in top-left pixel coords
uniform float u_sigma;

void main() {
    float px0 = u_pill_rect.x;
    float py0 = u_pill_rect.y;
    float pw = u_pill_rect.z - u_pill_rect.x;
    float ph = u_pill_rect.w - u_pill_rect.y;
    float cx = px0 + v_uv.x * pw;
    float cy = py0 + (1.0 - v_uv.y) * ph;

    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    float inv2s2 = 0.5 / (u_sigma * u_sigma);
    for (int dx = -36; dx <= 36; dx++) {
        float sx = clamp(cx + float(dx), px0 + 0.5, px0 + pw - 0.5);
        vec2 suv = vec2(sx / u_res.x, 1.0 - cy / u_res.y);
        float w = exp(-float(dx * dx) * inv2s2);
        acc += texture(u_scene, suv).rgb * w;
        wsum += w;
    }
    fragColor = vec4(acc / wsum, 1.0);
}
"""

FS_BLUR_V = """#version 330
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_blur_h;
uniform vec2 u_pill_size; // (pw, ph)
uniform float u_sigma;

void main() {
    vec3 acc = vec3(0.0);
    float wsum = 0.0;
    float inv2s2 = 0.5 / (u_sigma * u_sigma);
    for (int dy = -36; dy <= 36; dy++) {
        float sy = clamp(v_uv.y + float(dy) / u_pill_size.y, 0.5 / u_pill_size.y, 1.0 - 0.5 / u_pill_size.y);
        float w = exp(-float(dy * dy) * inv2s2);
        acc += texture(u_blur_h, vec2(v_uv.x, sy)).rgb * w;
        wsum += w;
    }
    fragColor = vec4(acc / wsum, 1.0);
}
"""

# Final composite pass: flips Y so fbo.read() yields direct top-to-bottom RGB24 with zero CPU copy.
FS_COMPOSITE = """#version 330
in vec2 v_uv;
out vec4 fragColor;

uniform sampler2D u_scene;
uniform sampler2D u_pill_blur;
uniform sampler2D u_pill_text;
uniform sampler2D u_cap_text;
uniform vec2 u_res;
uniform vec4 u_pill_rect; // (104, 84, 690, 162)
uniform vec4 u_cap_rect;  // (0, 920, 1920, 1040)

float sdRoundedBox(vec2 p, vec2 b, float r) {
    vec2 q = abs(p) - b + vec2(r);
    return length(max(q, 0.0)) + min(max(q.x, q.y), 0.0) - r;
}

void main() {
    // Flip Y here so OpenGL row 0 (bottom) stores image row 0 (top) for zero-copy ffmpeg pipe
    vec2 top_uv = vec2(v_uv.x, 1.0 - v_uv.y);
    vec2 px = vec2(v_uv.x * u_res.x, v_uv.y * u_res.y);

    vec3 col = texture(u_scene, top_uv).rgb;

    // Frosted glass pill composite (blend 0.72 with #F8FAFC, radius 36px, 1px #CBD5E1 border)
    vec2 pc = 0.5 * (u_pill_rect.xy + u_pill_rect.zw);
    vec2 ph = 0.5 * (u_pill_rect.zw - u_pill_rect.xy);
    float d = sdRoundedBox(px - pc, ph, 36.0);
    if (d <= 1.5) {
        vec2 puv = vec2(
            (px.x - u_pill_rect.x) / (u_pill_rect.z - u_pill_rect.x),
            1.0 - (px.y - u_pill_rect.y) / (u_pill_rect.w - u_pill_rect.y)
        );
        vec3 blurred = texture(u_pill_blur, clamp(puv, 0.0, 1.0)).rgb;
        vec3 frosted = mix(blurred, vec3(248.0, 250.0, 252.0) / 255.0, 0.72);
        float fill_a = clamp(0.5 - d, 0.0, 1.0);
        col = mix(col, frosted, fill_a);
        // 1px crisp border at d in [-1.0, 0.0]
        float border_a = clamp(0.5 - abs(d + 0.5), 0.0, 1.0);
        col = mix(col, vec3(203.0, 213.0, 225.0) / 255.0, border_a);

        // Pill text overlay (premultiplied-like straight alpha from HarfBuzz/Pillow RGBA)
        if (px.x >= u_pill_rect.x && px.x <= u_pill_rect.z && px.y >= u_pill_rect.y && px.y <= u_pill_rect.w) {
            vec2 tuv = vec2(
                (px.x - u_pill_rect.x) / (u_pill_rect.z - u_pill_rect.x),
                (px.y - u_pill_rect.y) / (u_pill_rect.w - u_pill_rect.y)
            );
            vec4 pt = texture(u_pill_text, tuv);
            col = mix(col, pt.rgb, pt.a);
        }
    }

    // Bottom word-synced caption overlay strip
    if (px.x >= u_cap_rect.x && px.x <= u_cap_rect.z && px.y >= u_cap_rect.y && px.y <= u_cap_rect.w) {
        vec2 cuv = vec2(
            (px.x - u_cap_rect.x) / (u_cap_rect.z - u_cap_rect.x),
            (px.y - u_cap_rect.y) / (u_cap_rect.w - u_cap_rect.y)
        );
        vec4 ct = texture(u_cap_text, cuv);
        col = mix(col, ct.rgb, ct.a);
    }

    fragColor = vec4(col, 1.0);
}
"""


def _hex_rgb_f(h: str) -> tuple[float, float, float]:
    h = h.lstrip("#")
    return int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0, int(h[4:6], 16) / 255.0


def _hex_rgb_u8(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _cubic_bezier_ease(u: float, x1: float, y1: float, x2: float, y2: float) -> float:
    u = max(0.0, min(1.0, u))
    if u in (0.0, 1.0):
        return u
    t = u
    for _ in range(6):
        inv = 1.0 - t
        x = 3.0 * inv * inv * t * x1 + 3.0 * inv * t * t * x2 + t * t * t
        dx = 3.0 * inv * inv * x1 + 6.0 * inv * t * (x2 - x1) + 3.0 * t * t * (1.0 - x2)
        if abs(dx) < 1e-6:
            break
        t = max(0.0, min(1.0, t - (x - u) / dx))
    inv = 1.0 - t
    return 3.0 * inv * inv * t * y1 + 3.0 * inv * t * t * y2 + t * t * t


class _HarfBuzzTextRasterizer:
    """Independent HarfBuzz + FreeType text overlay rasterizer for GPU texture upload."""

    def __init__(self, font_path: Path, ss: int = 2) -> None:
        self.font_path = font_path
        self.ss = ss
        face = hb.Face(font_path.read_bytes())
        self.hfont = hb.Font(face)
        self.upem = int(face.upem)
        self.pil_pill = ImageFont.truetype(str(font_path), size=34 * ss)
        self.pil_cap = ImageFont.truetype(str(font_path), size=42 * ss)

    def _shape(self, text: str) -> tuple[list[Any], list[Any]]:
        buf = hb.Buffer()
        buf.add_str(text)
        buf.guess_segment_properties()
        hb.shape(self.hfont, buf)
        return buf.glyph_infos, buf.glyph_positions

    def _text_width(self, text: str, size_px: float) -> float:
        _, poss = self._shape(text)
        return sum(p.x_advance for p in poss) * (size_px / self.upem)

    def _draw_colored(
        self,
        draw: ImageDraw.ImageDraw,
        start_x: float,
        baseline_y: float,
        full_text: str,
        char_colors: list[tuple[int, int, int]],
        pil_font: ImageFont.FreeTypeFont,
        size_px: float,
    ) -> None:
        infos, poss = self._shape(full_text)
        scale = size_px / self.upem
        cx = start_x
        for i, (info, pos) in enumerate(zip(infos, poss)):
            c0 = info.cluster
            c1 = infos[i + 1].cluster if (i + 1) < len(infos) else len(full_text)
            ch = full_text[c0:c1] if c1 > c0 else full_text[c0 : c0 + 1]
            if ch and ch != " ":
                col = char_colors[min(c0, len(char_colors) - 1)]
                draw.text(
                    (cx + pos.x_offset * scale, baseline_y - pos.y_offset * scale),
                    ch,
                    fill=(col[0], col[1], col[2], 255),
                    font=pil_font,
                    anchor="ls",
                )
            cx += pos.x_advance * scale

    def render_pill_rgba(self, stat_txt: str, lbl_txt: str, accent_rgb: tuple[int, int, int], ink_rgb: tuple[int, int, int]) -> bytes:
        # Pill rect: (104, 84) -> (690, 162) => 586 x 78
        pw, ph = 586, 78
        ss = self.ss
        im = Image.new("RGBA", (pw * ss, ph * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        # Global coords (132, 135) and (296, 135) relative to pill origin (104, 84)
        self._draw_colored(d, (132 - 104) * ss, (135 - 84) * ss, stat_txt, [accent_rgb] * len(stat_txt), self.pil_pill, 34 * ss)
        self._draw_colored(d, (296 - 104) * ss, (135 - 84) * ss, lbl_txt, [ink_rgb] * len(lbl_txt), self.pil_pill, 34 * ss)
        if ss > 1:
            im = im.resize((pw, ph), Image.Resampling.LANCZOS)
        return im.tobytes()

    def render_caption_rgba(
        self,
        win_words: list[dict[str, Any]],
        win_start: int,
        active_idx: int,
        width: int,
        accent_rgb: tuple[int, int, int],
        ink_rgb: tuple[int, int, int],
    ) -> bytes:
        # Caption strip: (0, 920) -> (1920, 1040) => 1920 x 120; baseline y=1002 -> local y=82
        ch = 120
        ss = self.ss
        im = Image.new("RGBA", (width * ss, ch * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        full_line = " ".join(x["word"] for x in win_words)
        line_w = self._text_width(full_line, 42 * ss)
        start_x = (width * ss - line_w) * 0.5
        char_colors: list[tuple[int, int, int]] = []
        for idx_in_win, item in enumerate(win_words):
            if idx_in_win > 0:
                char_colors.append(ink_rgb)
            col = accent_rgb if (win_start + idx_in_win) == active_idx else ink_rgb
            char_colors.extend([col] * len(item["word"]))
        self._draw_colored(d, start_x, (1002 - 920) * ss, full_line, char_colors, self.pil_cap, 42 * ss)
        if ss > 1:
            im = im.resize((width, ch), Image.Resampling.LANCZOS)
        return im.tobytes()


def _create_hw_context(backend: str) -> tuple[moderngl.Context, dict[str, str]]:
    if backend == "auto":
        if platform.system().lower() == "linux":
            ctx = moderngl.create_standalone_context(backend="egl")
        else:
            ctx = moderngl.create_standalone_context()
    elif backend == "egl":
        ctx = moderngl.create_standalone_context(backend="egl")
    else:
        ctx = moderngl.create_standalone_context()

    info = {
        "vendor": str(ctx.info.get("GL_VENDOR", "")),
        "renderer": str(ctx.info.get("GL_RENDERER", "")),
        "version": str(ctx.info.get("GL_VERSION", "")),
    }
    low = f"{info['vendor']} {info['renderer']}".lower()
    for bad in ("llvmpipe", "softpipe", "swrast", "apple software", "swiftshader"):
        if bad in low:
            ctx.release()
            raise RuntimeError(f"Refusing software OpenGL rasterizer: {info}")
    return ctx, info


def render_t1a_moderngl(
    spec_path: Path,
    repo_root: Path,
    out_path: Path,
    num_frames: int,
    mode: str,
    audio_wav: Path | None,
    backend: str = "auto",
) -> None:
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    w, h = int(spec["width"]), int(spec["height"])
    fps = int(spec["fps"])
    scene = spec["scene"]
    ez = scene["easing_cubic_bezier"]
    sigma = float(scene["frosted_pill_blur_sigma_px"])

    ctx, gl_info = _create_hw_context(backend)
    print(f"MODERNGL_INFO:{json.dumps(gl_info)}", file=sys.stderr, flush=True)

    quad = ctx.buffer(np.array([-1.0, -1.0, 1.0, -1.0, -1.0, 1.0, 1.0, 1.0], dtype="f4"))
    prog_scene = ctx.program(vertex_shader=VS_QUAD, fragment_shader=FS_SCENE)
    prog_bh = ctx.program(vertex_shader=VS_QUAD, fragment_shader=FS_BLUR_H)
    prog_bv = ctx.program(vertex_shader=VS_QUAD, fragment_shader=FS_BLUR_V)
    prog_comp = ctx.program(vertex_shader=VS_QUAD, fragment_shader=FS_COMPOSITE)

    vao_scene = ctx.simple_vertex_array(prog_scene, quad, "in_pos")
    vao_bh = ctx.simple_vertex_array(prog_bh, quad, "in_pos")
    vao_bv = ctx.simple_vertex_array(prog_bv, quad, "in_pos")
    vao_comp = ctx.simple_vertex_array(prog_comp, quad, "in_pos")

    pill_w, pill_h = 586, 78
    tex_scene = ctx.texture((w, h), 4)
    tex_scene.filter = (moderngl.LINEAR, moderngl.LINEAR)
    tex_scene.repeat_x = False
    tex_scene.repeat_y = False
    fbo_scene = ctx.framebuffer(color_attachments=[tex_scene])

    tex_bh = ctx.texture((pill_w, pill_h), 4)
    tex_bh.filter = (moderngl.LINEAR, moderngl.LINEAR)
    tex_bh.repeat_x = False
    tex_bh.repeat_y = False
    fbo_bh = ctx.framebuffer(color_attachments=[tex_bh])

    tex_bv = ctx.texture((pill_w, pill_h), 4)
    tex_bv.filter = (moderngl.LINEAR, moderngl.LINEAR)
    tex_bv.repeat_x = False
    tex_bv.repeat_y = False
    fbo_bv = ctx.framebuffer(color_attachments=[tex_bv])

    fbo_out = ctx.simple_framebuffer((w, h), components=3)

    # Static uniforms
    prog_scene["u_res"].value = (float(w), float(h))
    prog_scene["u_bg"].value = _hex_rgb_f(scene["background_hex"])
    prog_scene["u_grid"].value = _hex_rgb_f(scene["grid_hex"])
    prog_scene["u_ink"].value = _hex_rgb_f(scene["ink_hex"])
    prog_scene["u_accent"].value = _hex_rgb_f(scene["accent_hex"])

    pill_rect = (104.0, 84.0, 690.0, 162.0)
    cap_rect = (0.0, 920.0, float(w), 1040.0)

    prog_bh["u_scene"].value = 0
    prog_bh["u_res"].value = (float(w), float(h))
    prog_bh["u_pill_rect"].value = pill_rect
    prog_bh["u_sigma"].value = sigma

    prog_bv["u_blur_h"].value = 1
    prog_bv["u_pill_size"].value = (float(pill_w), float(pill_h))
    prog_bv["u_sigma"].value = sigma

    prog_comp["u_scene"].value = 0
    prog_comp["u_pill_blur"].value = 2
    prog_comp["u_pill_text"].value = 3
    prog_comp["u_cap_text"].value = 4
    prog_comp["u_res"].value = (float(w), float(h))
    prog_comp["u_pill_rect"].value = pill_rect
    prog_comp["u_cap_rect"].value = cap_rect

    # Independent HarfBuzz text rasterization (cached GPU textures)
    sans_path = repo_root / spec["fonts"]["sans"]["path"]
    raster = _HarfBuzzTextRasterizer(sans_path, ss=2)
    accent_u8 = _hex_rgb_u8(scene["accent_hex"])
    ink_u8 = _hex_rgb_u8(scene["ink_hex"])

    pill_rgba = raster.render_pill_rgba(scene["pill_stat"], scene["pill_label"], accent_u8, ink_u8)
    tex_pill_txt = ctx.texture((pill_w, pill_h), 4, pill_rgba)
    tex_pill_txt.filter = (moderngl.LINEAR, moderngl.LINEAR)
    tex_pill_txt.repeat_x = False
    tex_pill_txt.repeat_y = False

    tex_cap_txt = ctx.texture((w, 120), 4)
    tex_cap_txt.filter = (moderngl.LINEAR, moderngl.LINEAR)
    tex_cap_txt.repeat_x = False
    tex_cap_txt.repeat_y = False
    cap_cache: dict[tuple[int, int], bytes] = {}
    last_cap_key: tuple[int, int] | None = None

    # Spawn FFmpeg sink
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24",
        "-s", f"{w}x{h}", "-r", str(fps),
        "-i", "-",
    ]
    if mode == "x264":
        if audio_wav is not None:
            cmd.extend(["-i", str(audio_wav)])
        cmd.extend([
            "-vf", "scale=out_color_matrix=bt709:out_range=tv,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-g", "60",
            "-pix_fmt", "yuv420p",
            "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
            "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
            "-movflags", "+faststart",
        ])
        if audio_wav is not None:
            cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest"])
        else:
            cmd.append("-an")
    else:
        cmd.extend(["-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0"])
    cmd.append(str(out_path))

    ff = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert ff.stdin is not None

    bars = scene["bars"]
    words = scene["word_timeline"]
    chart_left, chart_right = 220.0, 1700.0
    chart_bottom, chart_top = 800.0, 270.0
    chart_h = chart_bottom - chart_top
    group_w = (chart_right - chart_left) / len(bars)
    bar_w, bar_gap = 68.0, 14.0
    series_cols = [_hex_rgb_f(scene["accent_hex"]), _hex_rgb_f(scene["ink_hex"]), _hex_rgb_f(scene["secondary_bar_hex"])]

    rects_buf = np.zeros((24, 4), dtype="f4")
    cols_buf = np.zeros((24, 3), dtype="f4")
    pts_buf = np.zeros((8, 2), dtype="f4")
    read_buf = bytearray(w * h * 3)

    try:
        for f_idx in range(num_frames):
            t = f_idx / float(fps)
            b_idx = 0
            p_idx = 0
            for g_idx, group in enumerate(bars):
                gx0 = chart_left + g_idx * group_w + 28.0
                u = (t - g_idx * 0.14) / 1.1
                eased = _cubic_bezier_ease(u, *ez)
                wave = 1.0 + 0.08 * math.sin(2.0 * math.pi * (t * 0.45 + g_idx * 0.22))
                for s_idx, raw_val in enumerate(group["values"]):
                    norm = min(1.0, (raw_val / 850.0) * eased * wave)
                    bh = max(4.0, float(int(norm * chart_h)))
                    bx0 = float(int(gx0 + s_idx * (bar_w + bar_gap)))
                    by0 = chart_bottom - bh
                    rects_buf[b_idx] = (bx0, by0, bx0 + bar_w, chart_bottom)
                    cols_buf[b_idx] = series_cols[s_idx]
                    b_idx += 1
                    if s_idx == 0:
                        pts_buf[p_idx] = (bx0 + bar_w * 0.5, by0 - 18.0)
                        p_idx += 1

            # Active caption state
            active_idx = 0
            for i, item in enumerate(words):
                if item["start_s"] <= t <= item["end_s"]:
                    active_idx = i
                    break
                if t > item["end_s"]:
                    active_idx = i
            win_start = (active_idx // 6) * 6
            cap_key = (win_start, active_idx)
            if cap_key != last_cap_key:
                raw_cap = cap_cache.get(cap_key)
                if raw_cap is None:
                    win_words = words[win_start : win_start + 6]
                    raw_cap = raster.render_caption_rgba(win_words, win_start, active_idx, w, accent_u8, ink_u8)
                    cap_cache[cap_key] = raw_cap
                tex_cap_txt.write(raw_cap)
                last_cap_key = cap_key

            # Pass 1: Scene geometry & backdrop stripes
            fbo_scene.use()
            ctx.viewport = (0, 0, w, h)
            prog_scene["u_bar_count"].value = b_idx
            prog_scene["u_bar_rects"].write(rects_buf.tobytes())
            prog_scene["u_bar_colors"].write(cols_buf.tobytes())
            prog_scene["u_pt_count"].value = p_idx
            prog_scene["u_pts"].write(pts_buf.tobytes())
            vao_scene.render(moderngl.TRIANGLE_STRIP)

            # Pass 2A: Horizontal Gaussian blur over pill crop
            tex_scene.use(location=0)
            fbo_bh.use()
            ctx.viewport = (0, 0, pill_w, pill_h)
            vao_bh.render(moderngl.TRIANGLE_STRIP)

            # Pass 2B: Vertical Gaussian blur over pill crop
            tex_bh.use(location=1)
            fbo_bv.use()
            ctx.viewport = (0, 0, pill_w, pill_h)
            vao_bv.render(moderngl.TRIANGLE_STRIP)

            # Pass 3: Final frosted pill + text composite (top-down row order)
            tex_bv.use(location=2)
            tex_pill_txt.use(location=3)
            tex_cap_txt.use(location=4)
            fbo_out.use()
            ctx.viewport = (0, 0, w, h)
            vao_comp.render(moderngl.TRIANGLE_STRIP)

            fbo_out.read_into(read_buf, components=3)
            ff.stdin.write(read_buf)
    finally:
        try:
            ff.stdin.close()
        except OSError:
            pass
        err = ff.stderr.read() if ff.stderr is not None else b""
        ff.wait()
        ctx.release()
    if ff.returncode != 0:
        raise RuntimeError(f"FFmpeg failed (rc={ff.returncode}): {err.decode('utf-8', errors='replace')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--repo-root", type=Path, required=True)
    ap.add_argument("--frames", type=int, required=True)
    ap.add_argument("--mode", choices=["x264", "ffv1"], default="x264")
    ap.add_argument("--audio", type=Path, default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--backend", choices=["auto", "egl", "default"], default="auto")
    args = ap.parse_args()
    render_t1a_moderngl(
        spec_path=args.spec,
        repo_root=args.repo_root,
        out_path=args.out,
        num_frames=args.frames,
        mode=args.mode,
        audio_wav=args.audio,
        backend=args.backend,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
