#!/usr/bin/env python3
"""FrameBench Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Vork 0.9.4 3D adapter.

Loads the exact evaluated 267,416-triangle `galleon_ocean_world.glb` + `venice_sunset_2k.hdr`
environment + GoldenSun + ShipRoot swell roll/heave + DeckLanterns + 34mm HeroCam orbit
matching Blender Cycles (`engines/blender/render_t3c.py`) and ThreeRT (`engines/threert/galleon_scene.ts`),
and renders lossless 8-bit PNG frames under explicit FrameBench profiles:
  - pt-undenoised: custom derived `std/path` (`samples: 64`, `bounces: 6`, `--set denoise=false`)
  - pt-denoised:   custom derived `std/path` (`samples: 64`, `bounces: 6`, `--set denoise=true`)
  - hybrid-rt:     upstream `std/final` (`--set denoise=true`, default 8 spp hardware RT + OIDN)

Note: Uses Vork's native Blender 5.2.1 `std/agx` view transform (`exposure: -0.1`) and
never uses Vork's default `veryfast` / VideoToolbox encoder (harness encodes canonical x264).
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _euler_xyz_to_quat(rx: float, ry: float, rz: float) -> list[float]:
    cx, sx = math.cos(rx * 0.5), math.sin(rx * 0.5)
    cy, sy = math.cos(ry * 0.5), math.sin(ry * 0.5)
    cz, sz = math.cos(rz * 0.5), math.sin(rz * 0.5)
    # XYZ intrinsic / ZYX extrinsic matching Blender XYZ Euler -> [x, y, z, w]
    qw = cx * cy * cz - sx * sy * sz
    qx = sx * cy * cz + cx * sy * sz
    qy = cx * sy * cz - sx * cy * sz
    qz = cx * cy * sz + sx * sy * cz
    return [qx, qy, qz, qw]


def _look_at_quat(eye: tuple[float, float, float], target: tuple[float, float, float]) -> list[float]:
    """Return [x, y, z, w] quaternion aiming local -Z from eye -> target with +Y up."""
    fx, fy, fz = target[0] - eye[0], target[1] - eye[1], target[2] - eye[2]
    fl = math.sqrt(fx * fx + fy * fy + fz * fz) or 1.0
    # Forward is -Z, so +Z axis is -forward
    zx, zy, zz = -fx / fl, -fy / fl, -fz / fl
    # X = normalize(cross(up=(0,1,0), Z))
    xx, xy, xz = zz, 0.0, -zx
    xl = math.sqrt(xx * xx + xz * xz) or 1.0
    xx, xy, xz = xx / xl, 0.0, xz / xl
    # Y = cross(Z, X)
    yx = zy * xz - zz * xy
    yy = zz * xx - zx * xz
    yz = zx * xy - zy * xx

    # Convert 3x3 rotation matrix [X Y Z] (columns) to quaternion [x, y, z, w]
    m00, m01, m02 = xx, yx, zx
    m10, m11, m12 = xy, yy, zy
    m20, m21, m22 = xz, yz, zz
    tr = m00 + m11 + m22
    if tr > 0.0:
        s = math.sqrt(tr + 1.0) * 2.0
        w = 0.25 * s
        x = (m21 - m12) / s
        y = (m02 - m20) / s
        z = (m10 - m01) / s
    elif m00 > m11 and m00 > m22:
        s = math.sqrt(1.0 + m00 - m11 - m22) * 2.0
        w = (m21 - m12) / s
        x = 0.25 * s
        y = (m01 + m10) / s
        z = (m02 + m20) / s
    elif m11 > m22:
        s = math.sqrt(1.0 + m11 - m00 - m22) * 2.0
        w = (m02 - m20) / s
        x = (m01 + m10) / s
        y = 0.25 * s
        z = (m12 + m21) / s
    else:
        s = math.sqrt(1.0 + m22 - m00 - m11) * 2.0
        w = (m10 - m01) / s
        x = (m02 + m20) / s
        y = (m12 + m21) / s
        z = 0.25 * s
    return [x, y, z, w]


def _quat_mul(a: list[float], b: list[float]) -> list[float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _rotate_vec(q: list[float], v: tuple[float, float, float]) -> list[float]:
    qx, qy, qz, qw = q
    vx, vy, vz = v
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return [
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    ]


def build_vork_galleon_scene(
    spec: dict[str, Any],
    glb_path: Path,
    env_image_path: Path,
    total_frames: int,
    base_ship_pos: tuple[float, float, float] = (0.09735560417175293, -1.7731107473373413, -3.288937568664551),
) -> dict[str, Any]:
    w, h = int(spec["width"]), int(spec["height"])
    fps = int(spec["fps"])
    radius = float(spec.get("orbit_radius", 54.0))
    cam_z = float(spec.get("camera_z", 9.2))
    # Blender target [0, -2, 11.8] -> glTF Y-up [0, 11.8, 2.0]
    bt = spec.get("target", [0.0, -2.0, 11.8])
    target = (float(bt[0]), float(bt[2]), -float(bt[1]))
    a0 = math.radians(float(spec.get("arc_start_deg", -52.0)))
    a1 = math.radians(float(spec.get("arc_end_deg", -10.0)))
    base_ship_x, base_ship_y, base_ship_z = base_ship_pos

    cam_pos_keys: list[list[Any]] = []
    cam_rot_keys: list[list[Any]] = []
    ship_pos_keys: list[list[Any]] = []
    ship_rot_keys: list[list[Any]] = []
    l0_pos_keys: list[list[Any]] = []
    l1_pos_keys: list[list[Any]] = []

    for fi in range(total_frames):
        u = fi / max(total_frames - 1, 1)
        t_key = f"{fi}/{fps}" if fi > 0 else 0
        ang = a0 + (a1 - a0) * u
        elev = cam_z + 1.8 * math.sin(math.pi * u)
        # Blender (r*cos, r*sin, elev) -> Y-up (r*cos, elev, -r*sin)
        eye = (radius * math.cos(ang), elev, -radius * math.sin(ang))
        cq = _look_at_quat(eye, target)
        cam_pos_keys.append([t_key, [eye[0], eye[1], eye[2]]])
        cam_rot_keys.append([t_key, cq])

        rx = math.radians(1.1 * math.sin(2.0 * math.pi * u))
        rz = -math.radians(2.2 * math.cos(2.0 * math.pi * u))
        sq = _euler_xyz_to_quat(rx, 0.0, rz)
        sy = base_ship_y + 0.25 * math.sin(2.0 * math.pi * u)
        ship_pos_keys.append([t_key, [base_ship_x, sy, base_ship_z]])
        ship_rot_keys.append([t_key, sq])

        # World-space positions of DeckLantern_0 & DeckLantern_1 parented to ShipRoot
        p0 = _rotate_vec(sq, (0.0, 5.8, -9.8))
        p1 = _rotate_vec(sq, (0.0, 4.4, -2.0))
        l0_pos_keys.append([t_key, [p0[0] + base_ship_x, p0[1] + sy, p0[2] + base_ship_z]])
        l1_pos_keys.append([t_key, [p1[0] + base_ship_x, p1[1] + sy, p1[2] + base_ship_z]])

    sun_dir_from = (-0.5467 * 80.0, 0.18976 * 80.0, 0.81554 * 80.0)
    sun_quat = _look_at_quat(sun_dir_from, (0.0, 0.0, 0.0))

    # Ocean material matching portable MeshPhysicalMaterial in galleon_scene.ts
    materials = {
        "ocean_mat": {
            "program": "std/openpbr",
            "inputs": {
                "base_color": [0.002, 0.014, 0.032],
                "base_metalness": 0.0,
                "specular_roughness": 0.075,
                "specular_ior": 1.333,
                "coat_weight": 0.35,
                "coat_roughness": 0.06,
            },
        },
        "agx_punchy": {
            "program": "std/agx",
            "inputs": {
                "exposure": -0.1,
                "look": "punchy",
            },
        },
    }

    nodes = [
        {
            "name": "sky",
            "type": "light",
            "shape": "environment",
            "energy": 1.25,
            "rotation": _euler_xyz_to_quat(0.0, 2.0071287155151367, 0.0),
            "material": {
                "program": "std/environment_image",
                "inputs": {"image": {"image": "venice_sky"}},
            },
        },
        {
            "name": "golden_sun",
            "type": "light",
            "shape": "sun",
            "color": [1.0, 0.65, 0.3],
            "energy": 4.6,
            "angle": 0.018,
            "translation": list(sun_dir_from),
            "rotation": sun_quat,
        },
        {
            "name": "deck_lantern_0",
            "type": "light",
            "shape": "point",
            "color": [1.0, 0.58, 0.18],
            "energy": 6500.0,
            "radius": 0.15,
            "translation": l0_pos_keys[0][1],
        },
        {
            "name": "deck_lantern_1",
            "type": "light",
            "shape": "point",
            "color": [1.0, 0.58, 0.18],
            "energy": 3000.0,
            "radius": 0.12,
            "translation": l1_pos_keys[0][1],
        },
        {
            "name": "galleon_world",
            "type": "asset",
            "file": str(glb_path.resolve()),
            "nodes": {
                "OceanSurface": {"materials": {"*": "ocean_mat"}},
                # Disable duplicate embedded glTF lights so exact calibrated lights control lighting
                "GoldenSun": {"visible": False},
                "DeckLantern_0": {"visible": False},
                "DeckLantern_1": {"visible": False},
            },
        },
        {
            "name": "hero_cam",
            "type": "camera",
            "translation": cam_pos_keys[0][1],
            "rotation": cam_rot_keys[0][1],
            "material": {
                "program": "std/camera",
                "inputs": {
                    "lens": 34.0,
                    "sensor_width": 36.0,
                    "clip_start": 0.1,
                    "clip_end": 6000.0,
                    "use_dof": False,
                },
            },
        },
    ]

    tracks = [
        {"path": ["nodes", "hero_cam", "translation"], "interpolation": "STEP", "keys": cam_pos_keys},
        {"path": ["nodes", "hero_cam", "rotation"], "interpolation": "STEP", "keys": cam_rot_keys},
        {"path": ["nodes", "galleon_world", "nodes", "ShipRoot", "translation"], "interpolation": "STEP", "keys": ship_pos_keys},
        {"path": ["nodes", "galleon_world", "nodes", "ShipRoot", "rotation"], "interpolation": "STEP", "keys": ship_rot_keys},
        {"path": ["nodes", "deck_lantern_0", "translation"], "interpolation": "STEP", "keys": l0_pos_keys},
        {"path": ["nodes", "deck_lantern_1", "translation"], "interpolation": "STEP", "keys": l1_pos_keys},
    ]

    return {
        "version": 2,
        "composition": {
            "space": "3d",
            "view": "agx_punchy",
        },
        "render": {
            "resolution": [w, h],
            "fps": fps,
            "duration": f"{total_frames}/{fps}",
            "camera": "hero_cam",
        },
        "images": {
            "venice_sky": {"file": str(env_image_path.resolve())},
        },
        "materials": materials,
        "nodes": nodes,
        "animation": [{"tracks": tracks}],
    }


def _build_profile(mode: str, samples: int, bounces: int) -> dict[str, Any]:
    if mode == "pt-undenoised":
        return {
            "version": 1,
            "base": "std/path",
            "sampling": {"samples": samples, "seed": 42},
            "secondary": {"bounces": bounces, "indirect_clamp": 6.0},
        }
    if mode == "pt-denoised":
        return {
            "version": 1,
            "base": "std/path",
            "sampling": {"samples": samples, "seed": 42},
            "secondary": {"bounces": bounces, "indirect_clamp": 6.0},
        }
    if mode == "hybrid-rt":
        return {
            "version": 1,
            "base": "std/final",
            "sampling": {"samples": samples, "seed": 42},
        }
    raise ValueError(f"Unsupported mode: {mode}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vork-bin", required=True)
    ap.add_argument("--spec", type=Path, required=True)
    ap.add_argument("--glb", type=Path, required=True)
    ap.add_argument("--env-image", type=Path, required=True)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--mode", choices=["pt-undenoised", "pt-denoised", "hybrid-rt"], required=True)
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--bounces", type=int, default=6)
    ap.add_argument("--frames", type=int, default=18)
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--height", type=int, default=None)
    args = ap.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    if args.width:
        spec["width"] = args.width
    if args.height:
        spec["height"] = args.height
    args.out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="fb-vork-t3c-") as td:
        tmp = Path(td)
        scene_json = tmp / "galleon_scene.json"
        profile_json = tmp / "profile.json"
        raw_frames = tmp / "raw_frames"

        scene = build_vork_galleon_scene(spec, args.glb, args.env_image, args.frames)
        scene_json.write_text(json.dumps(scene), encoding="utf-8")

        profile = _build_profile(args.mode, args.samples, args.bounces)
        profile_json.write_text(json.dumps(profile, indent=2), encoding="utf-8")

        denoise_val = "false" if args.mode == "pt-undenoised" else "true"
        cmd = [
            args.vork_bin,
            "render",
            str(scene_json),
            "--profile",
            str(profile_json),
            "--set",
            f"samples={args.samples}",
            "--set",
            f"denoise={denoise_val}",
            "--set",
            "seed=42",
            "--diagnostics",
            "--out",
            str(raw_frames),
        ]
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            print(res.stdout)
            print(res.stderr)
            return res.returncode

        pngs = sorted(raw_frames.glob("*.png"))
        if len(pngs) < args.frames:
            print(f"Expected {args.frames} PNG frames from Vork, got {len(pngs)}")
            return 1
        for i, src in enumerate(pngs[: args.frames]):
            dst = args.out_dir / f"frame_{i:04d}.png"
            dst.write_bytes(src.read_bytes())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
