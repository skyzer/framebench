#!/usr/bin/env python3
# SPDX-License-Identifier: CC0-1.0
"""Generate deterministic CC0-1.0 portable glTF 2.0 PBR studio benchmark scene for Track 3 (T3-B)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import trimesh
from trimesh.visual.material import PBRMaterial

SPEC_DIR = Path(__file__).resolve().parent


def build_pbr_studio_glb(out_glb: Path) -> Path:
    scene = trimesh.Scene()

    # 1. Stepped matte limestone plinth
    plinth_base = trimesh.creation.cylinder(radius=2.6, height=0.22, sections=96)
    plinth_base.apply_translation([0.0, 0.0, 0.11])
    plinth_base.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="MatteLimestone",
            baseColorFactor=[0.84, 0.83, 0.80, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.78,
        )
    )
    scene.add_geometry(plinth_base, node_name="plinth_base")

    plinth_top = trimesh.creation.cylinder(radius=1.85, height=0.18, sections=96)
    plinth_top.apply_translation([0.0, 0.0, 0.31])
    plinth_top.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="WarmStone",
            baseColorFactor=[0.72, 0.71, 0.68, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.65,
        )
    )
    scene.add_geometry(plinth_top, node_name="plinth_top")

    # 2. Hero brushed-brass torus ring (metallic specular)
    torus = trimesh.creation.torus(major_radius=0.72, minor_radius=0.22, major_sections=72, minor_sections=36)
    rot_x = trimesh.transformations.rotation_matrix(np.radians(68.0), [1.0, 0.0, 0.0])
    torus.apply_transform(rot_x)
    torus.apply_translation([0.0, 0.0, 1.18])
    torus.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="BrushedBrass",
            baseColorFactor=[0.86, 0.68, 0.32, 1.0],
            metallicFactor=0.95,
            roughnessFactor=0.22,
        )
    )
    scene.add_geometry(torus, node_name="brass_torus")

    # 3. Mirror chrome calibration sphere
    sphere = trimesh.creation.icosphere(subdivisions=4, radius=0.46)
    sphere.apply_translation([-1.08, -0.35, 0.86])
    sphere.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="PolishedChrome",
            baseColorFactor=[0.92, 0.93, 0.95, 1.0],
            metallicFactor=1.0,
            roughnessFactor=0.06,
        )
    )
    scene.add_geometry(sphere, node_name="chrome_sphere")

    # 4. Glazed cobalt-ceramic cylinder
    cyl = trimesh.creation.cylinder(radius=0.36, height=1.12, sections=64)
    cyl.apply_translation([1.05, 0.28, 0.96])
    cyl.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="CobaltCeramic",
            baseColorFactor=[0.14, 0.36, 0.76, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.16,
        )
    )
    scene.add_geometry(cyl, node_name="cobalt_cylinder")

    # 5. Matte terracotta stepped block (diffuse GI bounce)
    block = trimesh.creation.box(extents=[0.78, 0.56, 0.62])
    rot_z = trimesh.transformations.rotation_matrix(np.radians(24.0), [0.0, 0.0, 1.0])
    block.apply_transform(rot_z)
    block.apply_translation([0.15, -1.05, 0.71])
    block.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="TerracottaMatte",
            baseColorFactor=[0.76, 0.31, 0.16, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.88,
        )
    )
    scene.add_geometry(block, node_name="terracotta_block")

    # 6. Infinite studio floor disc
    floor = trimesh.creation.cylinder(radius=14.0, height=0.05, sections=64)
    floor.apply_translation([0.0, 0.0, -0.025])
    floor.visual = trimesh.visual.TextureVisuals(
        material=PBRMaterial(
            name="StudioFloor",
            baseColorFactor=[0.90, 0.91, 0.93, 1.0],
            metallicFactor=0.0,
            roughnessFactor=0.72,
        )
    )
    scene.add_geometry(floor, node_name="studio_floor")

    # Convert Z-up authoring coordinates into glTF 2.0 canonical Y-up (+Z -> +Y)
    z_to_yup = trimesh.transformations.rotation_matrix(-np.pi / 2.0, [1.0, 0.0, 0.0])
    scene.apply_transform(z_to_yup)

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    scene.export(str(out_glb))
    return out_glb


def main() -> int:
    glb = build_pbr_studio_glb(SPEC_DIR / "scene.glb")
    spec = {
        "spec_id": "t3-b-pbr-orbit-anim",
        "spec_subtrack": "pt-undenoised",
        "spec_version": "1.0.0",
        "width": 1920,
        "height": 1080,
        "fps": 30,
        "long_frames": 30,
        "short_frames": 10,
        "max_bounces": 6,
        "scene_glb": "specs/t3-b-pbr-orbit-anim/scene.glb",
        "area_light_energy": 700.0,
        "area_light_size": 3.2,
        "area_light_loc": [4.6, -4.4, 5.4],
        "camera_lens_mm": 45.0,
        "orbit_radius": 6.4,
        "camera_z": 2.65,
    }
    (SPEC_DIR / "spec.json").write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
    print(f"Built {glb} ({glb.stat().st_size} bytes) + spec.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
