# SPDX-License-Identifier: GPL-3.0-or-later
"""FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World Blender Cycles/EEVEE adapter."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy  # type: ignore
from mathutils import Vector  # type: ignore


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--blend", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--backend", choices=["OPTIX", "CUDA", "METAL", "CPU", "EEVEE"], default="OPTIX")
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--frames", type=int, default=18)
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--height", type=int, default=None)
    return ap.parse_args(argv)


def main() -> None:
    args = parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    bpy.ops.wm.open_mainfile(filepath=str(Path(args.blend).resolve()))

    scene = bpy.context.scene
    scene.render.film_transparent = False
    scene.render.resolution_x = int(args.width or spec["width"])
    scene.render.resolution_y = int(args.height or spec["height"])
    scene.render.resolution_percentage = 100
    scene.render.fps = int(spec.get("fps", 24))
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Punchy"
    scene.view_settings.exposure = -0.1

    if args.backend == "EEVEE":
        avail = [e.identifier for e in scene.render.bl_rna.properties["engine"].enum_items]
        scene.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in avail else "BLENDER_EEVEE"
        scene.eevee.taa_render_samples = args.samples
        if hasattr(scene.eevee, "use_raytracing"):
            scene.eevee.use_raytracing = False
    else:
        scene.render.engine = "CYCLES"
        scene.cycles.samples = args.samples
        scene.cycles.use_adaptive_sampling = False
        scene.cycles.use_denoising = False
        scene.cycles.sample_clamp_direct = 12.0
        scene.cycles.sample_clamp_indirect = 6.0
        scene.cycles.max_bounces = int(spec.get("max_bounces", 6))
        if args.backend in ("OPTIX", "CUDA", "METAL"):
            prefs = bpy.context.preferences.addons["cycles"].preferences
            prefs.compute_device_type = args.backend
            prefs.get_devices()
            for dev in prefs.devices:
                dev.use = dev.type == args.backend
            scene.cycles.device = "GPU"
        else:
            scene.cycles.device = "CPU"

    cam = scene.camera
    ship_root = bpy.data.objects.get("ShipRoot")
    base_ship_z = ship_root.location.z if ship_root else 0.0

    radius = float(spec.get("orbit_radius", 54.0))
    cam_z = float(spec.get("camera_z", 9.2))
    target = Vector(spec.get("target", [0.0, -2.0, 11.8]))
    a0 = math.radians(float(spec.get("arc_start_deg", -52.0)))
    a1 = math.radians(float(spec.get("arc_end_deg", -10.0)))

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    for f in range(args.frames):
        u = f / max(args.frames - 1, 1)
        ang = a0 + (a1 - a0) * u
        elev = cam_z + 1.8 * math.sin(math.pi * u)
        cam.location = (radius * math.cos(ang), radius * math.sin(ang), elev)
        cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
        if ship_root is not None:
            # Gentle ocean swell roll & heave across the sweeping drone arc
            ship_root.rotation_euler = (
                math.radians(1.1 * math.sin(2.0 * math.pi * u)),
                math.radians(2.2 * math.cos(2.0 * math.pi * u)),
                0.0,
            )
            ship_root.location.z = base_ship_z + 0.25 * math.sin(2.0 * math.pi * u)
        scene.render.filepath = str(out_dir / f"frame_{f:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
