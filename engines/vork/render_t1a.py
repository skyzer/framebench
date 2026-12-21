#!/usr/bin/env python3
"""FrameBench Track 1 (T1-A v1.1.0) Vork 0.9.4 2D Motion Graphics Adapter.

Translates a mounted FrameBench T1-A spec.json at runtime into a Vork v2 2D
scene JSON (using pinned IBMPlexSans.ttf, exact cubic-bezier + wave bar tracks,
6-bar backdrop behind a clipped Gaussian sigma=12px blurred frosted pill, and
word-synced 6-word caption runs), renders lossless PNG frames via `vork render`,
and encodes via FrameBench's harness-owned canonical libx264 medium CRF 18 BT.709
or lossless FFV1 (never Vork's non-canonical veryfast / VideoToolbox shortcut).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def cubic_bezier(u: float, x1: float, y1: float, x2: float, y2: float) -> float:
    u = max(0.0, min(1.0, u))
    if u in (0.0, 1.0):
        return u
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


def rrect_d(x: float, y: float, w: float, h: float, r: float) -> str:
    r = min(r, w * 0.5, h * 0.5)
    if r <= 0.01:
        return f"M{x:.1f} {y:.1f}h{w:.1f}v{h:.1f}h{-w:.1f}Z"
    return (
        f"M{x + r:.1f} {y:.1f}"
        f"H{x + w - r:.1f}"
        f"A{r:.1f} {r:.1f} 0 0 1 {x + w:.1f} {y + r:.1f}"
        f"V{y + h - r:.1f}"
        f"A{r:.1f} {r:.1f} 0 0 1 {x + w - r:.1f} {y + h:.1f}"
        f"H{x + r:.1f}"
        f"A{r:.1f} {r:.1f} 0 0 1 {x:.1f} {y + h - r:.1f}"
        f"V{y + r:.1f}"
        f"A{r:.1f} {r:.1f} 0 0 1 {x + r:.1f} {y:.1f}Z"
    )


def circle_d(cx: float, cy: float, r: float) -> str:
    return (
        f"M{cx - r:.1f} {cy:.1f}"
        f"A{r:.1f} {r:.1f} 0 1 0 {cx + r:.1f} {cy:.1f}"
        f"A{r:.1f} {r:.1f} 0 1 0 {cx - r:.1f} {cy:.1f}Z"
    )


def build_vork_scene(spec: dict[str, Any], total_frames: int, font_path: Path) -> dict[str, Any]:
    w, h = int(spec["width"]), int(spec["height"])
    fps = int(spec["fps"])
    s = spec["scene"]
    ez = s["easing_cubic_bezier"]
    cL, cR, cB, cT = 220.0, 1700.0, 800.0, 270.0
    cH = cB - cT
    bars = s["bars"]
    group_w = (cR - cL) / len(bars)
    bar_w, bar_gap = 68.0, 14.0
    cols = [s["accent_hex"], s["ink_hex"], s["secondary_bar_hex"]]

    # Grid path (single combined SVG path for minimal node overhead)
    grid_cmds = []
    for gx in range(120, w, 120):
        grid_cmds.append(f"M{gx} 0h1v{h}h-1Z")
    for gy in range(120, h, 120):
        grid_cmds.append(f"M0 {gy}h{w}v1h-{w}Z")

    nodes: list[dict[str, Any]] = [
        {"name": "grid", "type": "path", "d": "".join(grid_cmds), "fill": s["grid_hex"]},
        {"name": "axis", "type": "path", "d": f"M{cL:.0f} {cB:.0f}h{cR - cL:.0f}v2h-{cR - cL:.0f}Z", "fill": "#94a3b8"},
    ]

    # Precompute animated tracks across all frames (using rational frame times f/fps so STEP aligns identically)
    tracks: list[dict[str, Any]] = []
    bar_d_keys: list[list[list[Any]]] = [[] for _ in range(len(bars) * 3)]
    poly_keys: list[list[Any]] = []
    dot_keys: list[list[list[Any]]] = [[] for _ in range(len(bars))]

    for fi in range(total_frames):
        t = fi / float(fps)
        t_key = f"{fi}/{fps}" if fi > 0 else 0
        centers: list[tuple[float, float]] = []
        for gi, g in enumerate(bars):
            gx0 = cL + gi * group_w + 28.0
            eased = cubic_bezier((t - gi * 0.14) / 1.1, ez[0], ez[1], ez[2], ez[3])
            wave = 1.0 + 0.08 * math.sin(2.0 * math.pi * (t * 0.45 + gi * 0.22))
            for si, val in enumerate(g["values"]):
                norm = min(1.0, (val / 850.0) * eased * wave)
                bh = max(4.0, math.floor(norm * cH))
                bx0 = math.floor(gx0 + si * (bar_w + bar_gap))
                by0 = cB - bh
                idx = gi * 3 + si
                bar_d_keys[idx].append([t_key, rrect_d(bx0, by0, bar_w, bh, 8.0)])
                if si == 0:
                    cx, cy = bx0 + bar_w * 0.5, by0 - 18.0
                    centers.append((cx, cy))
                    dot_keys[gi].append([t_key, circle_d(cx, cy, 9.0)])
        poly_d = "M" + " L".join(f"{x:.1f} {y:.1f}" for x, y in centers)
        poly_keys.append([t_key, poly_d])

    # Bar nodes
    for gi in range(len(bars)):
        for si in range(3):
            idx = gi * 3 + si
            bname = f"bar_{gi}_{si}"
            nodes.append({"name": bname, "type": "path", "d": bar_d_keys[idx][0][1], "fill": cols[si]})
            tracks.append({"path": ["nodes", bname, "d"], "interpolation": "STEP", "keys": bar_d_keys[idx]})

    # Trend polyline + dots
    nodes.append({
        "name": "trend_line",
        "type": "path",
        "d": poly_keys[0][1],
        "fill": "none",
        "stroke": s["accent_hex"],
        "stroke-width": 5,
    })
    tracks.append({"path": ["nodes", "trend_line", "d"], "interpolation": "STEP", "keys": poly_keys})

    for gi in range(len(bars)):
        dname = f"dot_{gi}"
        nodes.append({
            "name": dname,
            "type": "path",
            "d": dot_keys[gi][0][1],
            "fill": s["accent_hex"],
            "stroke": s["background_hex"],
            "stroke-width": 2,
        })
        tracks.append({"path": ["nodes", dname, "d"], "interpolation": "STEP", "keys": dot_keys[gi]})

    # High-contrast 6-stripe backdrop behind frosted HUD pill
    accent_stripes = "".join(f"M{136 + bi * 88} 74h44v98h-44Z" for bi in range(0, 6, 2))
    ink_stripes = "".join(f"M{136 + bi * 88} 74h44v98h-44Z" for bi in range(1, 6, 2))
    nodes.append({"name": "backdrop_accent", "type": "path", "d": accent_stripes, "fill": s["accent_hex"]})
    nodes.append({"name": "backdrop_ink", "type": "path", "d": ink_stripes, "fill": s["ink_hex"]})

    # Clipped Gaussian-blurred frosted HUD pill (sigma = frosted_pill_blur_sigma_px)
    sigma = float(s["frosted_pill_blur_sigma_px"])
    pill_d = rrect_d(104.0, 84.0, 586.0, 78.0, 36.0)
    nodes.append({"name": "pill_clip", "type": "path", "d": pill_d, "fill": "#ffffff"})
    nodes.append({
        "name": "pill_frosted_group",
        "type": "node",
        "clip-path": "pill_clip",
        "children": [
            {"name": "pill_base_bg", "type": "path", "d": pill_d, "fill": s["background_hex"]},
            {
                "name": "pill_blur_group",
                "type": "node",
                "filter": f"blur({sigma:.1f}px)",
                "children": [
                    {"name": "blur_accent", "type": "path", "d": accent_stripes, "fill": s["accent_hex"]},
                    {"name": "blur_ink", "type": "path", "d": ink_stripes, "fill": s["ink_hex"]},
                ],
            },
            {"name": "pill_glass_tint", "type": "path", "d": pill_d, "fill": s["background_hex"], "opacity": 0.72},
        ],
    })
    nodes.append({
        "name": "pill_border",
        "type": "path",
        "d": pill_d,
        "fill": "none",
        "stroke": "#cbd5e1",
        "stroke-width": 1,
    })

    # Text placement: Vork positions text by top-left of em/line box.
    # For IBMPlexSans.ttf (ascent ~0.78*size, leading offset ~0.92*size): baseline y=135 -> top ~103; baseline y=1002 -> top ~962.
    font_str = str(font_path.resolve())
    nodes.append({
        "name": "pill_stat",
        "type": "text",
        "content": s["pill_stat"],
        "font": font_str,
        "font-size": 34,
        "translation": [132, 100, 0],
        "fill": s["accent_hex"],
    })
    nodes.append({
        "name": "pill_label",
        "type": "text",
        "content": s["pill_label"],
        "font": font_str,
        "font-size": 34,
        "translation": [296, 100, 0],
        "fill": s["ink_hex"],
    })

    # Word-synced 6-word caption tracks using styled runs switched via STEP keys
    words = s["word_timeline"]
    cap_keys: list[list[Any]] = []
    last_active = -1
    for fi in range(total_frames):
        t = fi / float(fps)
        active = 0
        for i, item in enumerate(words):
            if item["start_s"] <= t <= item["end_s"]:
                active = i
                break
            if t > item["end_s"]:
                active = i
        if active != last_active:
            last_active = active
            win_start = (active // 6) * 6
            win = words[win_start : win_start + 6]
            runs = []
            for idx_w, item in enumerate(win):
                txt = (" " if idx_w > 0 else "") + item["word"]
                col = s["accent_hex"] if (win_start + idx_w) == active else s["ink_hex"]
                runs.append({"content": txt, "fill": col})
            t_key = f"{fi}/{fps}" if fi > 0 else 0
            cap_keys.append([t_key, runs])

    nodes.append({
        "name": "captions",
        "type": "text",
        "content": cap_keys[0][1],
        "font": font_str,
        "font-size": 42,
        "width": w,
        "text-align": "center",
        "translation": [0, 959, 0],
        "fill": s["ink_hex"],
    })
    if len(cap_keys) > 1:
        tracks.append({"path": ["nodes", "captions", "content"], "interpolation": "STEP", "keys": cap_keys})

    return {
        "version": 2,
        "composition": {"space": "2d", "viewBox": [0, 0, w, h]},
        "render": {
            "resolution": [w, h],
            "fps": fps,
            "duration": f"{total_frames}/{fps}",
            "background": s["background_hex"],
        },
        "nodes": nodes,
        "animation": [{"tracks": tracks}],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vork-bin", required=True)
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--frames", type=int, default=None)
    ap.add_argument("--repo-root", type=Path, default=Path.cwd())
    ap.add_argument("--mode", choices=["ffv1", "x264"], default="x264")
    ap.add_argument("--audio", type=Path, default=None)
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    total_frames = int(args.frames or spec["long_frames"])
    fps = int(spec["fps"])
    font_abs = (args.repo_root / spec["fonts"]["sans"]["path"]).resolve()

    with tempfile.TemporaryDirectory(prefix="fb-vork-t1a-") as td:
        tmp = Path(td)
        scene_json = tmp / "scene.json"
        frames_dir = tmp / "frames"
        scene = build_vork_scene(spec, total_frames, font_abs)
        scene_json.write_text(json.dumps(scene), encoding="utf-8")

        v_cmd = [args.vork_bin, "render", str(scene_json), "--out", str(frames_dir)]
        v_res = subprocess.run(v_cmd, capture_output=True, text=True)
        if v_res.returncode != 0:
            print(v_res.stdout)
            print(v_res.stderr)
            return v_res.returncode

        pngs = sorted(frames_dir.glob("*.png"))
        if len(pngs) < total_frames:
            print(f"Expected {total_frames} frames, got {len(pngs)}")
            return 1
        first = pngs[0].stem
        start_num = int(first)
        pad = len(first)
        pattern = str(frames_dir / f"%0{pad}d.png")

        ff_cmd = [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps), "-start_number", str(start_num),
            "-i", pattern,
        ]
        if args.mode == "x264" and args.audio is not None:
            ff_cmd.extend(["-i", str(args.audio)])
        ff_cmd.extend(["-frames:v", str(total_frames)])
        if args.mode == "ffv1":
            ff_cmd.extend(["-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0", str(args.out)])
        else:
            ff_cmd.extend([
                "-vf", "scale=out_color_matrix=bt709:out_range=tv,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
                "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-g", "60",
                "-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709",
                "-color_primaries", "bt709", "-color_trc", "bt709",
                "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
                "-movflags", "+faststart",
            ])
            if args.audio is not None:
                ff_cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest"])
            else:
                ff_cmd.append("-an")
            ff_cmd.append(str(args.out))

        ff_res = subprocess.run(ff_cmd, capture_output=True, text=True)
        if ff_res.returncode != 0:
            print(ff_res.stderr)
            return ff_res.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
