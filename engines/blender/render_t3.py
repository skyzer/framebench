# SPDX-License-Identifier: GPL-3.0-or-later
"""FrameBench Track 3 Blender Cycles/EEVEE portable glTF PBR + HDRI + area light adapter."""
from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path

import bpy  # type: ignore


def parse_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--backend", choices=["OPTIX", "METAL", "CPU", "EEVEE"], default="OPTIX")
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--denoise", action="store_true")
    ap.add_argument("--frames", type=int, default=60)
    return ap.parse_args(argv)


def main() -> None:
    args = parse_args()
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    bpy.ops.wm.read_factory_settings(use_empty=True)

    scene = bpy.context.scene
    scene.render.resolution_x = int(spec["width"])
    scene.render.resolution_y = int(spec["height"])
    scene.render.resolution_percentage = 100
    scene.render.fps = int(spec.get("fps", 30))
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "AgX"

    if args.backend == "EEVEE":
        avail = [e.identifier for e in scene.render.bl_rna.properties["engine"].enum_items]
        scene.render.engine = "BLENDER_EEVEE_NEXT" if "BLENDER_EEVEE_NEXT" in avail else "BLENDER_EEVEE"
        scene.eevee.taa_render_samples = args.samples
    else:
        scene.render.engine = "CYCLES"
        scene.cycles.samples = args.samples
        scene.cycles.use_adaptive_sampling = False
        scene.cycles.use_denoising = bool(args.denoise)
        scene.cycles.max_bounces = int(spec.get("max_bounces", 6))
        if args.backend in ("OPTIX", "METAL"):
            prefs = bpy.context.preferences.addons["cycles"].preferences
            prefs.compute_device_type = args.backend
            prefs.get_devices()
            for dev in prefs.devices:
                dev.use = dev.type == args.backend
            scene.cycles.device = "GPU"
        else:
            scene.cycles.device = "CPU"

    # Import canonical portable glTF 2.0 scene
    glb_path = Path(spec["scene_glb"])
    bpy.ops.import_scene.gltf(filepath=str(glb_path))

    # Add pinned single area light + HDRI world
    light_data = bpy.data.lights.new(name="KeyArea", type="AREA")
    light_data.energy = float(spec.get("area_light_energy", 400.0))
    light_data.size = float(spec.get("area_light_size", 2.5))
    light_obj = bpy.data.objects.new(name="KeyArea", object_data=light_data)
    light_obj.location = tuple(spec.get("area_light_loc", [4.0, -4.0, 5.0]))
    bpy.context.collection.objects.link(light_obj)

    cam_data = bpy.data.cameras.new("BenchCam")
    cam_data.lens = float(spec.get("camera_lens_mm", 50.0))
    cam = bpy.data.objects.new("BenchCam", cam_data)
    bpy.context.collection.objects.link(cam)
    scene.camera = cam

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    radius = float(spec.get("orbit_radius", 5.5))
    cam_z = float(spec.get("camera_z", 2.4))
    for f in range(args.frames):
        ang = (2.0 * math.pi * f) / max(args.frames, 1)
        cam.location = (radius * math.cos(ang), radius * math.sin(ang), cam_z)
        direction = (-cam.location[0], -cam.location[1], 0.6 - cam.location[2])
        from mathutils import Vector  # type: ignore

        cam.rotation_euler = Vector(direction).to_track_quat("-Z", "Y").to_euler()
        scene.render.filepath = str(out_dir / f"frame_{f:04d}.png")
        bpy.ops.render.render(write_still=True)


if __name__ == "__main__":
    main()
