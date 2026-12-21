#!/usr/bin/env python3
"""CadQuery 2.8.0 (OCCT B-Rep) generator for Track 2B (t2-b-turbofan-cad-assembly).

Constructs the exact 19-assembly parametric CNC Aerospace Turbofan Jet Engine Cutaway
matching specs/t2-b-turbofan-cad-assembly/turbofan_jet_engine.pipe and turbofan_bpy.py
using CadQuery 2.8.0 / OpenCascade (OCCT) solid B-Rep booleans, and exports a welded
watertight binary glTF 2.0 (.glb) in glTF Y-up coordinates.

Usage:
  python turbofan_cadquery.py --out /tmp/turbofan.glb [--repeat 1]
"""
from __future__ import annotations

import argparse
import math
from pathlib import Path

import cadquery as cq
import numpy as np
import trimesh


def _revolve(profile_rz: list[tuple[float, float]]) -> cq.Solid:
    pts = list(profile_rz)
    if pts[0] != pts[-1]:
        pts.append(pts[0])
    wp = cq.Workplane("XZ").polyline(pts).close()
    res = wp.revolve(360.0, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    return res.val()


def _box(sx: float, sy: float, sz: float, loc=(0.0, 0.0, 0.0), rot_deg=(0.0, 0.0, 0.0)) -> cq.Shape:
    s = cq.Solid.makeBox(sx, sy, sz, cq.Vector(-sx * 0.5, -sy * 0.5, -sz * 0.5))
    if rot_deg[0]:
        s = s.rotate((0, 0, 0), (1, 0, 0), rot_deg[0])
    if rot_deg[1]:
        s = s.rotate((0, 0, 0), (0, 1, 0), rot_deg[1])
    if rot_deg[2]:
        s = s.rotate((0, 0, 0), (0, 0, 1), rot_deg[2])
    if any(loc):
        s = s.translate(cq.Vector(*loc))
    return s


def _cyl(r: float, h: float, z0: float | None = None, loc=(0.0, 0.0, 0.0), rot_deg=(0.0, 0.0, 0.0)) -> cq.Shape:
    s = cq.Solid.makeCylinder(r, h, cq.Vector(0, 0, -h * 0.5), cq.Vector(0, 0, 1))
    if rot_deg[0]:
        s = s.rotate((0, 0, 0), (1, 0, 0), rot_deg[0])
    if rot_deg[1]:
        s = s.rotate((0, 0, 0), (0, 1, 0), rot_deg[1])
    if rot_deg[2]:
        s = s.rotate((0, 0, 0), (0, 0, 1), rot_deg[2])
    if z0 is not None:
        s = s.translate(cq.Vector(0.0, 0.0, z0 + 0.5 * h))
    elif any(loc):
        s = s.translate(cq.Vector(*loc))
    return s


def _torus(R: float, r: float, z: float = 0.0) -> cq.Shape:
    return cq.Solid.makeTorus(R, r, cq.Vector(0.0, 0.0, z), cq.Vector(0.0, 0.0, 1.0))


def _pipe(ro: float, ri: float, h: float, z0: float) -> cq.Shape:
    outer = _cyl(ro, h, z0=z0)
    inner = _cyl(ri, h + 0.1, z0=z0 - 0.05)
    return outer.cut(inner)


def _radial_boxes(sx: float, sy: float, sz: float, pitch_deg: float, mx: float, mz: float, n: int) -> list[cq.Shape]:
    base = _box(sx, sy, sz, rot_deg=(pitch_deg, 0.0, 0.0)).translate(cq.Vector(mx, 0.0, mz))
    return [base.rotate((0, 0, 0), (0, 0, 1), 360.0 * k / n) for k in range(n)]


def _radial_cyls(r: float, h: float, mx: float, mz: float, n: int, rot_deg=(0.0, 0.0, 0.0)) -> list[cq.Shape]:
    base = _cyl(r, h, rot_deg=rot_deg).translate(cq.Vector(mx, 0.0, mz))
    return [base.rotate((0, 0, 0), (0, 0, 1), 360.0 * k / n) for k in range(n)]


def _fuse_all(shapes: list[cq.Shape]) -> cq.Shape:
    acc = shapes[0]
    if len(shapes) > 1:
        acc = acc.fuse(*shapes[1:])
    return acc


def _tube(pts: list[tuple[float, float, float]], r: float) -> cq.Shape:
    segs: list[cq.Shape] = []
    for i in range(len(pts) - 1):
        p0 = np.array(pts[i], dtype=np.float64)
        p1 = np.array(pts[i + 1], dtype=np.float64)
        d = p1 - p0
        length = float(np.linalg.norm(d))
        if length < 1e-6:
            continue
        dn = d / length
        segs.append(cq.Solid.makeCylinder(r, length, cq.Vector(*p0), cq.Vector(*dn)))
        if i > 0:
            segs.append(cq.Solid.makeSphere(r, cq.Vector(*p0)))
    return _fuse_all(segs)


TESSELLATION_TOL = 0.004
TESSELLATION_ANG = 0.12


def _shape_to_trimesh_yup(shape: cq.Shape, tol: float = TESSELLATION_TOL, ang: float = TESSELLATION_ANG) -> trimesh.Trimesh:
    verts, tris = shape.tessellate(tol, ang)
    v = np.array([[p.x, p.z, -p.y] for p in verts], dtype=np.float64)
    f = np.array(tris, dtype=np.int64)
    m = trimesh.Trimesh(vertices=v, faces=f, process=False)
    m.merge_vertices(digits_vertex=5)
    return m


def build_turbofan_assembly(out_glb: Path) -> None:
    cutaway = (
        cq.Solid.makeBox(3.4, 3.4, 5.2, cq.Vector(-1.7, -1.7, -2.6))
        .translate(cq.Vector(1.68, 1.68, 1.85))
        .rotate((0, 0, 0), (0, 0, 1), -12.0)
    )

    parts: dict[str, cq.Shape] = {}

    # 1. Outer nacelle shroud (matches exact solid revolve minus inner bore minus cutaway)
    nac_out = _revolve([
        (0.001, 0.00), (0.72, 0.00), (0.88, 0.55), (1.02, 1.15), (1.18, 1.85),
        (1.28, 2.55), (1.26, 3.05), (1.16, 3.38), (1.04, 3.46), (0.001, 3.46),
    ])
    nac_in = _revolve([
        (0.001, -0.05), (0.58, -0.05), (0.72, 0.55), (0.84, 1.15), (1.00, 1.85),
        (1.10, 2.55), (1.04, 3.04), (0.94, 3.52), (0.001, 3.52),
    ])
    parts["nacelle_outer"] = nac_out.cut(nac_in).cut(cutaway)

    # 2. Inner core casing
    core_out = _revolve([
        (0.001, 0.45), (0.48, 0.45), (0.64, 0.95), (0.72, 1.50), (0.68, 2.10), (0.58, 2.60), (0.001, 2.60),
    ])
    core_in = _revolve([
        (0.001, 0.40), (0.38, 0.40), (0.54, 0.95), (0.62, 1.50), (0.58, 2.10), (0.48, 2.66), (0.001, 2.66),
    ])
    parts["core_casing"] = core_out.cut(core_in).cut(cutaway)

    # 3. Intake lip & structural bulkheads
    parts["intake_lip"] = _torus(1.055, 0.056, z=3.455).cut(cutaway)
    parts["mid_bulkhead"] = _pipe(1.09, 0.69, 0.075, z0=2.52).cut(cutaway)
    parts["rear_bulkhead"] = _pipe(0.91, 0.63, 0.075, z0=1.22).cut(cutaway)

    # 4. Stepped bolted flanges + radial bolts
    flanges = cq.Compound.makeCompound([
        _pipe(1.31, 1.13, 0.10, z0=2.88).cut(cutaway),
        _pipe(1.24, 1.06, 0.11, z0=1.88).cut(cutaway),
        _pipe(1.02, 0.84, 0.10, z0=0.98).cut(cutaway),
    ])
    parts["flange_rings"] = flanges

    bolts = cq.Compound.makeCompound([
        cq.Compound.makeCompound(_radial_cyls(0.036, 0.16, 1.24, 2.93, 24)).cut(cutaway),
        cq.Compound.makeCompound(_radial_cyls(0.036, 0.17, 1.17, 1.93, 24)).cut(cutaway),
        cq.Compound.makeCompound(_radial_cyls(0.034, 0.16, 0.95, 1.03, 20)).cut(cutaway),
    ])
    parts["flange_bolts"] = bolts

    # 5. Nose spinner cone & ring (r=0.001 avoids degenerate pole seam in OCCT tessellation)
    parts["rotor_spinner"] = _revolve([
        (0.001, 3.68), (0.09, 3.58), (0.21, 3.38), (0.31, 3.12), (0.34, 2.86), (0.001, 2.86),
    ])
    parts["rotor_spinner_ring"] = _torus(0.32, 0.025, z=3.06)

    # 6. 22 pitched intake fan blades + hub
    parts["rotor_fan_blades"] = cq.Compound.makeCompound(_radial_boxes(0.76, 0.028, 0.27, 30.0, 0.66, 2.94, 22))
    parts["rotor_fan_hub"] = _cyl(0.35, 0.36, z0=2.76)

    # 7. Central spline drive shaft
    parts["rotor_shaft"] = _fuse_all([
        _cyl(0.15, 2.48, z0=0.42),
        _cyl(0.21, 0.45, z0=1.40),
        _cyl(0.24, 0.24, z0=2.36),
    ])

    # 8. 3 axial compressor stages
    parts["rotor_compressors"] = _fuse_all([
        *_radial_boxes(0.36, 0.018, 0.16, 26.0, 0.40, 2.44, 28),
        *_radial_boxes(0.34, 0.018, 0.15, 28.0, 0.39, 2.18, 28),
        *_radial_boxes(0.32, 0.018, 0.14, 30.0, 0.38, 1.93, 28),
        _cyl(0.26, 0.18, z0=2.35),
        _cyl(0.25, 0.17, z0=2.09),
        _cyl(0.24, 0.16, z0=1.85),
    ])

    # 9. Copper combustor ring + 16 injectors (fuse tori cleanly; keep injectors compound if OCCT torus-cyl seam is tangent)
    parts["combustor_copper"] = cq.Compound.makeCompound([
        _torus(0.46, 0.068, z=1.54),
        _torus(0.43, 0.042, z=1.38),
        *_radial_cyls(0.034, 0.22, 0.46, 1.54, 16, rot_deg=(0.0, 72.0, 0.0)),
    ])

    # 10. 2 exhaust turbine stages + exhaust plug
    parts["rotor_turbines"] = _fuse_all([
        *_radial_boxes(0.32, 0.020, 0.15, -26.0, 0.36, 1.12, 24),
        *_radial_boxes(0.30, 0.020, 0.15, -28.0, 0.34, 0.84, 24),
        _cyl(0.23, 0.16, z0=1.04),
        _cyl(0.22, 0.16, z0=0.76),
    ])
    parts["exhaust_plug"] = _revolve([
        (0.001, -0.22), (0.14, 0.12), (0.26, 0.45), (0.31, 0.68), (0.001, 0.68),
    ])

    # 11. External cryogenic bypass tubes + actuator valves
    parts["external_pipes"] = cq.Compound.makeCompound([
        _tube([(-0.42, 1.24, 2.95), (-0.48, 1.32, 2.40), (-0.44, 1.26, 1.88), (-0.36, 1.08, 1.38), (-0.30, 0.96, 1.02)], 0.038),
        _tube([(-0.72, 1.08, 2.90), (-0.78, 1.15, 2.36), (-0.72, 1.10, 1.86), (-0.60, 0.94, 1.36), (-0.52, 0.84, 1.00)], 0.032),
        _tube([(0.18, -1.25, 2.90), (0.20, -1.34, 2.35), (0.18, -1.28, 1.82), (0.14, -1.08, 1.32), (0.12, -0.96, 0.98)], 0.034),
        _tube([(-0.18, -1.25, 2.90), (-0.20, -1.33, 2.35), (-0.18, -1.27, 1.82), (-0.14, -1.08, 1.32), (-0.12, -0.95, 0.98)], 0.028),
    ])
    parts["external_valves"] = _fuse_all([
        _box(0.28, 0.30, 0.36, loc=(-0.58, 1.22, 2.18)),
        _box(0.38, 0.24, 0.34, loc=(0.0, -1.32, 2.15)),
        _cyl(0.08, 0.14, loc=(-0.58, 1.34, 2.18), rot_deg=(90.0, 0.0, 0.0)),
        _cyl(0.09, 0.14, loc=(0.0, -1.42, 2.15), rot_deg=(90.0, 0.0, 0.0)),
    ])

    # 12. Heavy CNC test-stand cradle
    cf = _box(0.42, 1.55, 0.22, loc=(-1.48, 0.0, 2.75)).cut(_cyl(1.26, 0.40, loc=(0.0, 0.0, 2.75)))
    cr = _box(0.68, 1.35, 0.22, loc=(-1.35, 0.0, 1.05)).cut(_cyl(0.99, 0.40, loc=(0.0, 0.0, 1.05)))
    rail = _box(0.14, 1.65, 2.35, loc=(-1.64, 0.0, 1.90))
    parts["test_stand"] = _fuse_all([cf, cr, rail])

    scene = trimesh.Scene()
    for name, shp in parts.items():
        scene.add_geometry(_shape_to_trimesh_yup(shp), node_name=name, geom_name=name)

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    scene.export(str(out_glb))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args()
    for i in range(args.repeat):
        dst = args.out if args.repeat == 1 else args.out.with_name(f"{args.out.stem}_{i:02d}{args.out.suffix}")
        build_turbofan_assembly(dst)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
