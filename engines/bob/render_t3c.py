# SPDX-License-Identifier: MIT
"""FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World Bob adapter.

Exports the 4 evaluated OBJ meshes (dutch_ship_large_01_hull, dutch_ship_large_01_rigging,
dutch_ship_large_01_sails, OceanSurface — 267,416+ triangles with Blender Swell1/Swell2
modifiers applied), unpacks venice_sunset_2k.hdr, and computes exact non-UV mean sRGB
diffuse/roughness/metallic fallbacks directly from the source .blend textures (because
Bob v1.0 does not yet support UV-mapped OBJ textures). Writes a deterministic Bob-Pipe
scene script with exact Blender Z-up coordinates, GoldenSun, ship-tracked DeckLantern_0
and DeckLantern_1, HDRI yaw (+115 deg = Blender -115 deg), camera orbit, and ship swell.
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image

from harness.parity import sha256_file

MESH_NAMES = [
    "dutch_ship_large_01_hull",
    "dutch_ship_large_01_rigging",
    "dutch_ship_large_01_sails",
    "OceanSurface",
]


def _verify_exported_objs(asset_dir: Path) -> tuple[int, float]:
    total_tris = 0
    ocean_z_span = 0.0
    for name in MESH_NAMES:
        obj_path = asset_dir / f"{name}.obj"
        assert obj_path.exists(), f"Missing exported OBJ: {obj_path}"
        loaded = trimesh.load(str(obj_path), force="mesh")
        mesh = trimesh.util.concatenate(tuple(loaded.dump())) if isinstance(loaded, trimesh.Scene) else loaded
        total_tris += int(len(mesh.faces))
        if name == "OceanSurface":
            verts = np.asarray(mesh.vertices, dtype=np.float64)
            ocean_z_span = float(verts[:, 2].max() - verts[:, 2].min())
    assert total_tris >= 267416, f"Expected >=267,416 evaluated triangles across OBJs, got {total_tris}"
    assert ocean_z_span > 0.30, f"Ocean Swell1/Swell2 displacement missing: Z-span={ocean_z_span:.4f}m"
    return total_tris, ocean_z_span


def ensure_bob_t3c_assets(blender_bin: str, blend_path: Path, asset_dir: Path) -> dict[str, Any]:
    """Export evaluated OBJs, HDRI, and exact texture-derived non-UV PBR means (SHA-256 cached)."""
    asset_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = asset_dir / "bob_export_manifest.json"
    blend_sha = sha256_file(blend_path)

    if manifest_path.exists():
        try:
            man = json.loads(manifest_path.read_text(encoding="utf-8"))
            if (
                man.get("blend_sha256") == blend_sha
                and (asset_dir / "venice_sunset_2k.hdr").exists()
                and sha256_file(asset_dir / "venice_sunset_2k.hdr") == man.get("hdri_sha256")
                and all(
                    (asset_dir / f"{n}.obj").exists()
                    and sha256_file(asset_dir / f"{n}.obj") == man.get("obj_sha256", {}).get(n)
                    for n in MESH_NAMES
                )
            ):
                return man
        except Exception:
            pass

    tex_dir = asset_dir / "_unpacked_tex"
    tex_dir.mkdir(parents=True, exist_ok=True)
    hdri_path = asset_dir / "venice_sunset_2k.hdr"
    export_py = asset_dir / "_export_bob_assets.py"
    export_py.write_text(
        f"""import bpy, json
from pathlib import Path

bpy.ops.wm.open_mainfile(filepath={str(blend_path.resolve())!r})
scene = bpy.context.scene
scene.frame_set(1)
out = Path({str(asset_dir.resolve())!r})
tex_out = Path({str(tex_dir.resolve())!r})

# Unpack venice_sunset_2k.hdr and diffuse/rough/metal PNGs
for img in bpy.data.images:
    if img.name.endswith(".hdr") or "venice_sunset" in img.name.lower():
        img.filepath_raw = str(out / "venice_sunset_2k.hdr")
        img.file_format = "HDR"
        img.save()
    elif any(k in img.name for k in ("hull", "rigging", "sails")) and img.name.endswith(".png"):
        img.filepath_raw = str(tex_out / img.name)
        img.file_format = "PNG"
        img.save()

ship = bpy.data.objects["ShipRoot"]
ship_orig = [round(float(v), 5) for v in ship.location]

# Export each evaluated mesh at frame 1 in Blender Z-up world coordinates
for name in {MESH_NAMES!r}:
    bpy.ops.object.select_all(action="DESELECT")
    o = bpy.data.objects[name]
    o.select_set(True)
    bpy.context.view_layer.objects.active = o
    bpy.ops.wm.obj_export(
        filepath=str(out / f"{{name}}.obj"),
        export_selected_objects=True,
        apply_modifiers=True,
        export_uv=False,
        export_normals=True,
        export_materials=False,
        forward_axis="Y",
        up_axis="Z",
    )

(out / "_ship_meta.json").write_text(json.dumps({{"ship_origin": ship_orig}}), encoding="utf-8")
""",
        encoding="utf-8",
    )
    subprocess.run(
        [blender_bin, "-b", "--factory-startup", "--python-exit-code", "1", "--python", str(export_py)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    total_tris, ocean_z_span = _verify_exported_objs(asset_dir)
    assert hdri_path.exists(), f"Missing exported HDRI: {hdri_path}"

    # Derive exact non-UV sRGB albedo & scalar roughness/metallic means directly from unpacked PNGs
    def _mean_rgb(fn: Path) -> list[float]:
        arr = np.asarray(Image.open(fn).convert("RGB"), dtype=np.float32) / 255.0
        return [round(float(v), 4) for v in arr.mean(axis=(0, 1))]

    def _mean_gray(fn: Path) -> float:
        arr = np.asarray(Image.open(fn).convert("L"), dtype=np.float32) / 255.0
        return round(float(arr.mean()), 4)

    mats = {
        "hull": {
            "color": _mean_rgb(tex_dir / "dutch_ship_large_01_hull_diff.png"),
            "roughness": _mean_gray(tex_dir / "dutch_ship_large_01_hull_rough.png"),
            "metallic": _mean_gray(tex_dir / "dutch_ship_large_01_hull_metal.png"),
        },
        "rigging": {
            "color": _mean_rgb(tex_dir / "dutch_ship_large_01_rigging_diff.png"),
            "roughness": _mean_gray(tex_dir / "dutch_ship_large_01_rigging_rough.png"),
            "metallic": _mean_gray(tex_dir / "dutch_ship_large_01_rigging_metal.png"),
        },
        "sails": {
            "color": _mean_rgb(tex_dir / "dutch_ship_large_01_sails_diff.png"),
            "roughness": _mean_gray(tex_dir / "dutch_ship_large_01_sails_rough.png"),
            "metallic": 0.0,
        },
    }
    ship_meta = json.loads((asset_dir / "_ship_meta.json").read_text(encoding="utf-8"))
    man = {
        "blend_sha256": blend_sha,
        "hdri_sha256": sha256_file(hdri_path),
        "obj_sha256": {n: sha256_file(asset_dir / f"{n}.obj") for n in MESH_NAMES},
        "evaluated_triangles": total_tris,
        "ocean_z_span_m": round(ocean_z_span, 4),
        "ship_origin": ship_meta["ship_origin"],
        "derived_non_uv_materials": mats,
    }
    manifest_path.write_text(json.dumps(man, indent=2), encoding="utf-8")
    return man


def write_bob_t3c_pipe(
    *,
    pipe_path: Path,
    asset_dir: Path,
    manifest: dict[str, Any],
    spec: dict[str, Any],
    frames: int,
    samples: int = 64,
    denoise: bool = False,
) -> Path:
    """Write deterministic Bob-Pipe T3-C Galleon scene matching Blender camera, lights, and swell."""
    w = int(spec["width"])
    h = int(spec["height"])
    fps = int(spec.get("fps", 24))
    bounces = int(spec.get("max_bounces", 6))
    radius = float(spec.get("orbit_radius", 54.0))
    cam_z = float(spec.get("camera_z", 9.2))
    tx, ty, tz = [float(v) for v in spec.get("target", [0.0, -2.0, 11.8])]
    a0 = float(spec.get("arc_start_deg", -52.0))
    a1 = float(spec.get("arc_end_deg", -10.0))
    # Exact Blender 34mm lens on 36mm 16:9 sensor -> vertical FOV in degrees
    fov_y = 2.0 * math.atan((36.0 * (h / w)) / (2.0 * 34.0)) * (180.0 / math.pi)

    ox, oy, oz = manifest["ship_origin"]
    m = manifest["derived_non_uv_materials"]
    hc = tuple(m["hull"]["color"])
    rc = tuple(m["rigging"]["color"])
    sc = tuple(m["sails"]["color"])

    # Exact Blender OceanSurface linear Base Color (0.002, 0.014, 0.032) converted to sRGB for Bob 1.0
    def _lin_to_srgb(v: float) -> float:
        return round(12.92 * v if v <= 0.0031308 else 1.055 * (v ** (1.0 / 2.4)) - 0.055, 4)

    oc = (_lin_to_srgb(0.002), _lin_to_srgb(0.014), _lin_to_srgb(0.032))
    ad = asset_dir.resolve()
    denoise_kw = "true" if denoise else "false"

    # Note: DeckLantern_0 local offset (0, 9.8, 5.8) & DeckLantern_1 (0, 2.0, 4.4) from ShipRoot
    # Rotate both lanterns with exact ShipRoot XYZ Euler (rx, ry, 0) + heave dz so lanterns stay
    # locked to the ship deck identically to Blender and ThreeRT.
    pipe_src = f"""# FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Bob v1.0 Adapter
# Portability disclosure: Bob v1.0 lacks UV mapping on imported OBJ meshes; hull/rigging/sails
# use exact mean sRGB diffuse/roughness/metallic extracted from the source .blend textures.
u = frame / (frames - 1) if frames > 1 else 0
rx = 1.1 * sin(2 * pi * u)
ry = 2.2 * cos(2 * pi * u)
dz = 0.25 * sin(2 * pi * u)
orig = ({ox}, {oy}, {oz})

hull = load("{ad / 'dutch_ship_large_01_hull.obj'}") | rot(rx, ry, 0, origin=orig) | move(0, 0, dz) | smooth(45) | mat("hull_wood", color={hc}, roughness={m['hull']['roughness']}, metallic={m['hull']['metallic']})
rigging = load("{ad / 'dutch_ship_large_01_rigging.obj'}") | rot(rx, ry, 0, origin=orig) | move(0, 0, dz) | smooth(45) | mat("rig_rope", color={rc}, roughness={m['rigging']['roughness']}, metallic={m['rigging']['metallic']})
sails = load("{ad / 'dutch_ship_large_01_sails.obj'}") | rot(rx, ry, 0, origin=orig) | move(0, 0, dz) | smooth(45) | mat("sail_cloth", color={sc}, roughness={m['sails']['roughness']}, metallic=0.0)
ocean = load("{ad / 'OceanSurface.obj'}") | smooth(60) | mat("ocean_surf", color={oc}, roughness=0.055, metallic=0.0, ior=1.333)

world(hdri="{ad / 'venice_sunset_2k.hdr'}", rotation=115, strength=1.25)
light("sun", dir=(0.5467, 0.81554, -0.18976), power=4.6, angle=1.6, color=(1.0, 0.65, 0.30))

# Ship-tracked DeckLantern_0 & DeckLantern_1 (XYZ Euler rx, ry around ShipRoot + heave dz)
rxr = radians(rx)
ryr = radians(ry)
def ship_pt(lx, ly, lz) = ({ox} + cos(ryr) * lx + sin(ryr) * (sin(rxr) * ly + cos(rxr) * lz), {oy} + cos(rxr) * ly - sin(rxr) * lz, {oz} + dz - sin(ryr) * lx + cos(ryr) * (sin(rxr) * ly + cos(rxr) * lz))
light("point", at=ship_pt(0.0, 9.8, 5.8), power=6500, radius=0.9, color=(1.0, 0.58, 0.18))
light("point", at=ship_pt(0.0, 2.0, 4.4), power=3000, radius=0.9, color=(1.0, 0.58, 0.18))

ang = radians({a0} + ({a1 - a0}) * u)
elev = {cam_z} + 1.8 * sin(pi * u)
camera(({radius} * cos(ang), {radius} * sin(ang), elev), ({tx}, {ty}, {tz}), fov={fov_y:.4f})
render(size=({w}, {h}), frames={frames}, fps={fps}, spp={samples}, bounces={bounces}, denoise={denoise_kw}, tonemap="agx", exposure=-0.1, ground=false, clamp=12, bloom=0)
"""
    pipe_path.parent.mkdir(parents=True, exist_ok=True)
    pipe_path.write_text(pipe_src, encoding="utf-8")
    return pipe_path
