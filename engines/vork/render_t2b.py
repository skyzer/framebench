#!/usr/bin/env python3
"""Vork 0.9.4 (Manifold CSG) procedural generator for Track 2B (t2-b-turbofan-cad-assembly).

Constructs the exact 19-assembly parametric CNC Aerospace Turbofan Jet Engine Cutaway
using Vork's native declarative JSON geometry builders (`std: revolve/cylinder/torus/box/sweep`)
and Manifold CSG booleans (`geo: boolean`), then exports an evaluated binary glTF 2.0 (.glb)
via `vork export SCENE --out turbofan.glb` (zero GPU required, verifying `.export.json` has
zero silent geometry loss codes).
"""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any


def _qmul(a: list[float], b: list[float]) -> list[float]:
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return [
        aw * bx + ax * bw + ay * bz - az * by,
        aw * by - ax * bz + ay * bw + az * bx,
        aw * bz + ax * by - ay * bx + az * bw,
        aw * bw - ax * bx - ay * by - az * bz,
    ]


def _qaxis(axis: tuple[float, float, float], deg: float) -> list[float]:
    r = math.radians(deg) * 0.5
    s = math.sin(r)
    return [axis[0] * s, axis[1] * s, axis[2] * s, math.cos(r)]


def _qrot_vec(q: list[float], v: list[float]) -> list[float]:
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


def _zup_to_yup(x: float, y: float, z: float) -> list[float]:
    return [x, z, -y]


def _euler_zup_to_yup_quat(rx_deg: float, ry_deg: float, rz_deg: float) -> list[float]:
    """Convert Blender Z-up XYZ Euler (deg) into glTF Y-up quaternion [x, y, z, w]."""
    # Map local axes: X_zup -> +X_yup, Y_zup -> -Z_yup, Z_zup -> +Y_yup
    qx = _qaxis((1.0, 0.0, 0.0), rx_deg)
    qy = _qaxis((0.0, 0.0, -1.0), ry_deg)
    qz = _qaxis((0.0, 1.0, 0.0), rz_deg)
    return _qmul(qz, _qmul(qy, qx))


def build_vork_turbofan_scene() -> dict[str, Any]:
    geoms: dict[str, Any] = {}
    nodes: list[dict[str, Any]] = []

    # Shared 90-degree cutaway block (Z-up box (3.4, 3.4, 5.2) at (1.68, 1.68, 1.85), rotated -12 deg around Z)
    # In Y-up: size=(3.4, 5.2, 3.4), pre-rot pos=(1.68, 1.85, -1.68), then rotate -12 deg around +Y
    q_cut = _qaxis((0.0, 1.0, 0.0), -12.0)
    cut_pos = _qrot_vec(q_cut, _zup_to_yup(1.68, 1.68, 1.85))
    geoms["_cut_box"] = {"std": "box", "size": [3.4, 5.2, 3.4]}
    cut_op = {"geometry": "_cut_box", "translation": cut_pos, "rotation": q_cut}

    def add_pipe(name: str, ro: float, ri: float, h: float, z0: float, segs: int = 56, cut: bool = True) -> str:
        cy = z0 + 0.5 * h
        geoms[f"_{name}_o"] = {"std": "cylinder", "radius": ro, "height": h, "segments": segs}
        geoms[f"_{name}_i"] = {"std": "cylinder", "radius": ri, "height": h + 0.1, "segments": segs}
        inputs: list[Any] = [
            {"geometry": f"_{name}_o", "translation": [0.0, cy, 0.0]},
            {"geometry": f"_{name}_i", "translation": [0.0, cy, 0.0]},
        ]
        if cut:
            inputs.append(cut_op)
        geoms[name] = {"geo": "boolean", "operation": "difference", "inputs": inputs}
        return name

    def add_radial_boxes(name: str, sx: float, sy: float, sz: float, pitch_deg: float, mx: float, mz: float, n: int) -> str:
        # Box in Z-up: (sx, sy, sz) -> Y-up size (sx, sz, sy)
        geoms[f"_{name}_b"] = {"std": "box", "size": [sx, sz, sy]}
        q_pitch = _qaxis((1.0, 0.0, 0.0), pitch_deg)
        ops = []
        for k in range(n):
            q_ring = _qaxis((0.0, 1.0, 0.0), 360.0 * k / n)
            pos = _qrot_vec(q_ring, [mx, mz, 0.0])
            ops.append({"geometry": f"_{name}_b", "translation": pos, "rotation": _qmul(q_ring, q_pitch)})
        geoms[name] = {"geo": "boolean", "operation": "union", "inputs": ops}
        return name

    def add_radial_cyls(name: str, r: float, h: float, segs: int, mx: float, mz: float, n: int, rot_deg=(0.0, 0.0, 0.0), cut: bool = False) -> str:
        geoms[f"_{name}_c"] = {"std": "cylinder", "radius": r, "height": h, "segments": segs}
        q_local = _euler_zup_to_yup_quat(*rot_deg)
        ops = []
        for k in range(n):
            q_ring = _qaxis((0.0, 1.0, 0.0), 360.0 * k / n)
            pos = _qrot_vec(q_ring, [mx, mz, 0.0])
            ops.append({"geometry": f"_{name}_c", "translation": pos, "rotation": _qmul(q_ring, q_local)})
        u_name = f"_{name}_u" if cut else name
        geoms[u_name] = {"geo": "boolean", "operation": "union", "inputs": ops}
        if cut:
            geoms[name] = {"geo": "boolean", "operation": "difference", "inputs": [u_name, cut_op]}
        return name

    # 1. Outer nacelle shroud (exact solid revolve minus inner bore minus cutaway)
    geoms["_nac_out"] = {
        "std": "revolve",
        "profile": [
            [0.0, 0.00], [0.72, 0.00], [0.88, 0.55], [1.02, 1.15], [1.18, 1.85],
            [1.28, 2.55], [1.26, 3.05], [1.16, 3.38], [1.04, 3.46], [0.0, 3.46],
        ],
        "segments": 64,
    }
    geoms["_nac_in"] = {
        "std": "revolve",
        "profile": [
            [0.0, -0.05], [0.58, -0.05], [0.72, 0.55], [0.84, 1.15], [1.00, 1.85],
            [1.10, 2.55], [1.04, 3.04], [0.94, 3.52], [0.0, 3.52],
        ],
        "segments": 64,
    }
    geoms["nacelle_outer"] = {"geo": "boolean", "operation": "difference", "inputs": ["_nac_out", "_nac_in", cut_op]}

    # 2. Inner core cowling
    geoms["_core_out"] = {
        "std": "revolve",
        "profile": [
            [0.0, 0.45], [0.48, 0.45], [0.64, 0.95], [0.72, 1.50], [0.68, 2.10], [0.58, 2.60], [0.0, 2.60],
        ],
        "segments": 56,
    }
    geoms["_core_in"] = {
        "std": "revolve",
        "profile": [
            [0.0, 0.40], [0.38, 0.40], [0.54, 0.95], [0.62, 1.50], [0.58, 2.10], [0.48, 2.66], [0.0, 2.66],
        ],
        "segments": 56,
    }
    geoms["core_casing"] = {"geo": "boolean", "operation": "difference", "inputs": ["_core_out", "_core_in", cut_op]}

    # 3. Intake lip & structural bulkheads
    geoms["_lip_raw"] = {"std": "torus", "radius": 1.055, "tube": 0.056, "segments": 48, "rings": 16}
    geoms["intake_lip"] = {
        "geo": "boolean",
        "operation": "difference",
        "inputs": [{"geometry": "_lip_raw", "translation": [0.0, 3.455, 0.0]}, cut_op],
    }
    add_pipe("mid_bulkhead", 1.09, 0.69, 0.075, z0=2.52, cut=True)
    add_pipe("rear_bulkhead", 0.91, 0.63, 0.075, z0=1.22, cut=True)

    # 4. Stepped bolted flanges + radial bolts
    add_pipe("_f1", 1.31, 1.13, 0.10, z0=2.88, cut=True)
    add_pipe("_f2", 1.24, 1.06, 0.11, z0=1.88, cut=True)
    add_pipe("_f3", 1.02, 0.84, 0.10, z0=0.98, cut=True)
    geoms["flange_rings"] = {"geo": "boolean", "operation": "union", "inputs": ["_f1", "_f2", "_f3"]}

    add_radial_cyls("_b1", 0.036, 0.16, 6, 1.24, 2.93, 24, cut=True)
    add_radial_cyls("_b2", 0.036, 0.17, 6, 1.17, 1.93, 24, cut=True)
    add_radial_cyls("_b3", 0.034, 0.16, 6, 0.95, 1.03, 20, cut=True)
    geoms["flange_bolts"] = {"geo": "boolean", "operation": "union", "inputs": ["_b1", "_b2", "_b3"]}

    # 5. Nose spinner cone & ring
    geoms["rotor_spinner"] = {
        "std": "revolve",
        "profile": [[0.0, 3.68], [0.09, 3.58], [0.21, 3.38], [0.31, 3.12], [0.34, 2.86], [0.0, 2.86]],
        "segments": 48,
    }
    geoms["_sr"] = {"std": "torus", "radius": 0.32, "tube": 0.025, "segments": 48, "rings": 16}
    geoms["rotor_spinner_ring"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            {"geometry": "_sr", "translation": [0.0, 3.06, 0.0]},
            {"geometry": "_sr", "translation": [0.0, 3.06, 0.0]},
        ],
    }

    # 6. 22 pitched intake fan blades + hub
    add_radial_boxes("rotor_fan_blades", 0.76, 0.028, 0.27, 30.0, 0.66, 2.94, 22)
    geoms["_fhub"] = {"std": "cylinder", "radius": 0.35, "height": 0.36, "segments": 48}

    # 7. Central spline drive shaft
    geoms["_s1"] = {"std": "cylinder", "radius": 0.15, "height": 2.48, "segments": 40}
    geoms["_s2"] = {"std": "cylinder", "radius": 0.21, "height": 0.45, "segments": 40}
    geoms["_s3"] = {"std": "cylinder", "radius": 0.24, "height": 0.24, "segments": 40}
    geoms["rotor_shaft"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            {"geometry": "_s1", "translation": [0.0, 0.42 + 1.24, 0.0]},
            {"geometry": "_s2", "translation": [0.0, 1.40 + 0.225, 0.0]},
            {"geometry": "_s3", "translation": [0.0, 2.36 + 0.12, 0.0]},
        ],
    }

    # 8. 3 axial compressor stages
    add_radial_boxes("_c1", 0.36, 0.018, 0.16, 26.0, 0.40, 2.44, 28)
    add_radial_boxes("_c2", 0.34, 0.018, 0.15, 28.0, 0.39, 2.18, 28)
    add_radial_boxes("_c3", 0.32, 0.018, 0.14, 30.0, 0.38, 1.93, 28)
    geoms["_ch1"] = {"std": "cylinder", "radius": 0.26, "height": 0.18, "segments": 40}
    geoms["_ch2"] = {"std": "cylinder", "radius": 0.25, "height": 0.17, "segments": 40}
    geoms["_ch3"] = {"std": "cylinder", "radius": 0.24, "height": 0.16, "segments": 40}
    geoms["rotor_compressors"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            "_c1", "_c2", "_c3",
            {"geometry": "_ch1", "translation": [0.0, 2.35 + 0.09, 0.0]},
            {"geometry": "_ch2", "translation": [0.0, 2.09 + 0.085, 0.0]},
            {"geometry": "_ch3", "translation": [0.0, 1.85 + 0.08, 0.0]},
        ],
    }

    # 9. Copper combustor ring + 16 injectors
    geoms["_cr1"] = {"std": "torus", "radius": 0.46, "tube": 0.068, "segments": 48, "rings": 16}
    geoms["_cr2"] = {"std": "torus", "radius": 0.43, "tube": 0.042, "segments": 48, "rings": 16}
    add_radial_cyls("_inj", 0.034, 0.22, 16, 0.46, 1.54, 16, rot_deg=(0.0, 72.0, 0.0))
    geoms["combustor_copper"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            {"geometry": "_cr1", "translation": [0.0, 1.54, 0.0]},
            {"geometry": "_cr2", "translation": [0.0, 1.38, 0.0]},
            "_inj",
        ],
    }

    # 10. 2 exhaust turbine stages + exhaust plug
    add_radial_boxes("_t1", 0.32, 0.020, 0.15, -26.0, 0.36, 1.12, 24)
    add_radial_boxes("_t2", 0.30, 0.020, 0.15, -28.0, 0.34, 0.84, 24)
    geoms["_th1"] = {"std": "cylinder", "radius": 0.23, "height": 0.16, "segments": 36}
    geoms["_th2"] = {"std": "cylinder", "radius": 0.22, "height": 0.16, "segments": 36}
    geoms["rotor_turbines"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            "_t1", "_t2",
            {"geometry": "_th1", "translation": [0.0, 1.04 + 0.08, 0.0]},
            {"geometry": "_th2", "translation": [0.0, 0.76 + 0.08, 0.0]},
        ],
    }
    geoms["exhaust_plug"] = {
        "std": "revolve",
        "profile": [[0.0, -0.22], [0.14, 0.12], [0.26, 0.45], [0.31, 0.68], [0.0, 0.68]],
        "segments": 40,
    }

    # 11. External cryogenic bypass tubes (closed Manifold cylinder+sphere joints!) + actuator valves
    def _quat_from_y_to(dx: float, dy: float, dz: float) -> list[float]:
        # Shortest-arc quaternion rotating +Y (0,1,0) onto unit vector (dx,dy,dz)
        if dy > 0.999999:
            return [0.0, 0.0, 0.0, 1.0]
        if dy < -0.999999:
            return [1.0, 0.0, 0.0, 0.0]
        # cross((0,1,0), d) = (dz, 0, -dx), dot = dy
        cx, cy, cz = dz, 0.0, -dx
        w = 1.0 + dy
        n = math.sqrt(cx * cx + cy * cy + cz * cz + w * w)
        return [cx / n, cy / n, cz / n, w / n]

    def add_pipe_tube(pname: str, pts_zup: list[tuple[float, float, float]], r: float, segs: int = 12) -> str:
        pts = [_zup_to_yup(*p) for p in pts_zup]
        geoms[f"{pname}_sp"] = {"std": "sphere", "radius": r, "segments": segs, "rings": 8}
        ops: list[Any] = []
        for i in range(len(pts) - 1):
            p0, p1 = pts[i], pts[i + 1]
            vx, vy, vz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
            L = math.sqrt(vx * vx + vy * vy + vz * vz)
            if L < 1e-6:
                continue
            cname = f"{pname}_s{i}"
            geoms[cname] = {"std": "cylinder", "radius": r, "height": L, "segments": segs}
            mid = [0.5 * (p0[0] + p1[0]), 0.5 * (p0[1] + p1[1]), 0.5 * (p0[2] + p1[2])]
            q = _quat_from_y_to(vx / L, vy / L, vz / L)
            ops.append({"geometry": cname, "translation": mid, "rotation": q})
            if i > 0:
                ops.append({"geometry": f"{pname}_sp", "translation": p0})
        geoms[pname] = {"geo": "boolean", "operation": "union", "inputs": ops}
        return pname

    add_pipe_tube("_pa", [(-0.42, 1.24, 2.95), (-0.48, 1.32, 2.40), (-0.44, 1.26, 1.88), (-0.36, 1.08, 1.38), (-0.30, 0.96, 1.02)], 0.038)
    add_pipe_tube("_pb", [(-0.72, 1.08, 2.90), (-0.78, 1.15, 2.36), (-0.72, 1.10, 1.86), (-0.60, 0.94, 1.36), (-0.52, 0.84, 1.00)], 0.032)
    add_pipe_tube("_pc", [(0.18, -1.25, 2.90), (0.20, -1.34, 2.35), (0.18, -1.28, 1.82), (0.14, -1.08, 1.32), (0.12, -0.96, 0.98)], 0.034)
    add_pipe_tube("_pd", [(-0.18, -1.25, 2.90), (-0.20, -1.33, 2.35), (-0.18, -1.27, 1.82), (-0.14, -1.08, 1.32), (-0.12, -0.95, 0.98)], 0.028)
    geoms["external_pipes"] = {"geo": "boolean", "operation": "union", "inputs": ["_pa", "_pb", "_pc", "_pd"]}

    geoms["_v1"] = {"std": "box", "size": [0.28, 0.36, 0.30]}
    geoms["_v2"] = {"std": "box", "size": [0.38, 0.34, 0.24]}
    geoms["_cl1"] = {"std": "cylinder", "radius": 0.08, "height": 0.14, "segments": 20}
    geoms["_cl2"] = {"std": "cylinder", "radius": 0.09, "height": 0.14, "segments": 20}
    q_x90 = _euler_zup_to_yup_quat(90.0, 0.0, 0.0)
    geoms["external_valves"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            {"geometry": "_v1", "translation": _zup_to_yup(-0.58, 1.22, 2.18)},
            {"geometry": "_v2", "translation": _zup_to_yup(0.0, -1.32, 2.15)},
            {"geometry": "_cl1", "translation": _zup_to_yup(-0.58, 1.34, 2.18), "rotation": q_x90},
            {"geometry": "_cl2", "translation": _zup_to_yup(0.0, -1.42, 2.15), "rotation": q_x90},
        ],
    }

    # 12. Heavy CNC test-stand cradle
    geoms["_cf_b"] = {"std": "box", "size": [0.42, 0.22, 1.55]}
    geoms["_cf_c"] = {"std": "cylinder", "radius": 1.26, "height": 0.40, "segments": 48}
    geoms["_cf"] = {
        "geo": "boolean",
        "operation": "difference",
        "inputs": [
            {"geometry": "_cf_b", "translation": _zup_to_yup(-1.48, 0.0, 2.75)},
            {"geometry": "_cf_c", "translation": _zup_to_yup(0.0, 0.0, 2.75)},
        ],
    }
    geoms["_cr_b"] = {"std": "box", "size": [0.68, 0.22, 1.35]}
    geoms["_cr_c"] = {"std": "cylinder", "radius": 0.99, "height": 0.40, "segments": 48}
    geoms["_cr"] = {
        "geo": "boolean",
        "operation": "difference",
        "inputs": [
            {"geometry": "_cr_b", "translation": _zup_to_yup(-1.35, 0.0, 1.05)},
            {"geometry": "_cr_c", "translation": _zup_to_yup(0.0, 0.0, 1.05)},
        ],
    }
    geoms["_rail"] = {"std": "box", "size": [0.14, 2.35, 1.65]}
    geoms["test_stand"] = {
        "geo": "boolean",
        "operation": "union",
        "inputs": [
            "_cf",
            "_cr",
            {"geometry": "_rail", "translation": _zup_to_yup(-1.64, 0.0, 1.90)},
        ],
    }

    # 19 named mesh nodes
    simple_meshes = [
        "nacelle_outer", "core_casing", "intake_lip", "mid_bulkhead", "rear_bulkhead",
        "flange_rings", "flange_bolts", "rotor_spinner", "rotor_spinner_ring",
        "rotor_fan_blades", "rotor_shaft", "rotor_compressors", "combustor_copper",
        "rotor_turbines", "exhaust_plug", "external_pipes", "external_valves", "test_stand",
    ]
    for nm in simple_meshes:
        nodes.append({"name": nm, "type": "mesh", "geometry": nm})
    nodes.append({"name": "rotor_fan_hub", "type": "mesh", "geometry": "_fhub", "translation": [0.0, 2.76 + 0.18, 0.0]})

    return {
        "version": 2,
        "composition": {"space": "3d"},
        "geometry": geoms,
        "nodes": nodes,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vork-bin", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()

    scene = build_vork_turbofan_scene()
    with tempfile.TemporaryDirectory(prefix="fb-vork-t2b-") as td:
        scene_path = Path(td) / "turbofan_scene.json"
        scene_path.write_text(json.dumps(scene), encoding="utf-8")
        args.out.parent.mkdir(parents=True, exist_ok=True)
        for i in range(args.repeat):
            dst = args.out if args.repeat == 1 else args.out.with_name(f"{args.out.stem}_{i:02d}{args.out.suffix}")
            cmd = [
                args.vork_bin,
                "export",
                str(scene_path),
                "--out",
                str(dst),
                "--allow-loss",
                "environment_lighting",
            ]
            res = subprocess.run(cmd, capture_output=True, text=True)
            if res.returncode != 0:
                print(res.stdout)
                print(res.stderr)
                return res.returncode
            # Enforce zero non-lighting loss codes in export.json sidecar
            exp_json = dst.with_suffix(".export.json")
            if exp_json.exists():
                meta = json.loads(exp_json.read_text(encoding="utf-8"))
                losses = meta.get("losses") or meta.get("acknowledged_losses") or []
                for l in losses:
                    code = l.get("code") if isinstance(l, dict) else str(l)
                    if code not in ("environment_lighting",):
                        raise RuntimeError(f"Unexpected Vork export loss code: {code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
