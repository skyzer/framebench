# SPDX-License-Identifier: GPL-3.0-or-later
"""Blender / Angelo Cycles CLI adapter for Track 3D (T3-D Relay Station).

Preserves 100% of upstream scene_s1.blend camera animation, compositor, exposure,
AgX look, motion blur, bounces, and clamps. Overrides ONLY fixed-sample parity controls
(use_adaptive_sampling=False, use_denoising=False, time_limit=0, seed=0,
use_animated_seed=False), requested GPU backend (refusing CPU fallback), and exact
1080p frame range (55..66 long or 55..58 short prefix).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import bpy


def _configure_gpu_backend(backend: str) -> list[str]:
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    prefs = bpy.context.preferences.addons["cycles"].preferences
    if backend == "CPU":
        sc.cycles.device = "CPU"
        return ["CPU"]
    prefs.compute_device_type = backend
    prefs.get_devices()
    enabled: list[str] = []
    for d in prefs.devices:
        use = d.type == backend
        d.use = use
        if use:
            enabled.append(f"{d.type}:{d.name}")
    if not enabled:
        raise RuntimeError(f"Requested Cycles GPU backend {backend} unavailable; refusing silent CPU fallback.")
    sc.cycles.device = "GPU"
    return enabled


def _apply_cheat(cheat: str | None) -> None:
    if not cheat:
        return
    sc = bpy.context.scene
    if cheat == "disabled_compositor":
        sc.use_nodes = False
        if hasattr(sc.render, "use_compositing"):
            sc.render.use_compositing = False
    elif cheat == "wrong_exposure":
        sc.view_settings.exposure = float(sc.view_settings.exposure) - 1.4
    elif cheat == "low_samples_4spp":
        sc.cycles.samples = 4
    elif cheat == "shifted_camera":
        if sc.camera:
            sc.camera.delta_location.x += 2.4
            sc.camera.delta_location.z += 0.9
    elif cheat == "bt601_desat":
        sc.view_settings.look = "None"
        sc.view_settings.view_transform = "Standard"
        # Desaturate color channels via compositor HueSat node if present (true chroma-drop cheat)
        nt = getattr(sc, "compositing_node_group", None) or getattr(sc, "node_tree", None)
        if nt:
            for node in nt.nodes:
                if node.bl_idname == "CompositorNodeHueSat":
                    for inp in node.inputs:
                        if inp.name == "Saturation":
                            inp.default_value = 0.05


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--blend", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--backend", choices=["OPTIX", "CUDA", "METAL", "CPU"], required=True)
    ap.add_argument("--samples", type=int, required=True)
    ap.add_argument("--frame-start", type=int, required=True)
    ap.add_argument("--frames", type=int, required=True)
    ap.add_argument("--cheat", default=None)
    args = ap.parse_args(argv)

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    bpy.ops.wm.open_mainfile(filepath=str(args.blend))
    sc = bpy.context.scene

    enabled = _configure_gpu_backend(args.backend)
    print(f"T3D_GPU_DEVICES:{json.dumps(enabled)}", flush=True)

    # Preserve upstream camera, compositor, AgX look, exposure, bounces, clamps, motion blur.
    sc.render.resolution_x = int(spec["width"])
    sc.render.resolution_y = int(spec["height"])
    sc.render.resolution_percentage = 100
    sc.render.fps = int(spec["fps"])
    sc.render.image_settings.file_format = "PNG"
    sc.render.image_settings.color_mode = "RGB"
    sc.render.image_settings.color_depth = "8"
    sc.render.use_persistent_data = True

    c = sc.cycles
    c.samples = int(args.samples)
    c.use_adaptive_sampling = False
    c.use_denoising = False
    c.time_limit = 0
    c.seed = 0
    if hasattr(c, "use_animated_seed"):
        c.use_animated_seed = False

    _apply_cheat(args.cheat)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    for i in range(args.frames):
        f_num = args.frame_start if args.cheat == "frozen_frames" else (args.frame_start + i)
        sc.frame_set(f_num)
        sc.render.filepath = str(args.out_dir / f"frame_{i:04d}.png")
        bpy.ops.render.render(write_still=True)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
