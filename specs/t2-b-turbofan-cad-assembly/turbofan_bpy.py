#!/usr/bin/env python3
"""Blender bpy reference generator for Track 2B (t2-b-turbofan-cad-assembly).

Constructs the exact 19-assembly parametric CNC Aerospace Turbofan Jet Engine Cutaway
matching specs/t2-b-turbofan-cad-assembly/turbofan_jet_engine.pipe using native BMesh
spin/primitives + MANIFOLD boolean cutaway modifiers, and exports a welded .glb.

Usage:
  blender -b --factory-startup --python turbofan_bpy.py -- --out /tmp/out.glb [--repeat 1]
"""
from __future__ import annotations

import argparse
import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _link_bm(name: str, bm: bmesh.types.BMesh) -> bpy.types.Object:
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def _make_revolve(name: str, profile_rz: list[tuple[float, float]], segs: int = 64, closed_loop: bool = False) -> bpy.types.Object:
    bm = bmesh.new()
    verts = [bm.verts.new((r, 0.0, z)) for r, z in profile_rz]
    edges = [bm.edges.new((verts[i], verts[i + 1])) for i in range(len(verts) - 1)]
    if closed_loop:
        edges.append(bm.edges.new((verts[-1], verts[0])))
    bmesh.ops.spin(
        bm,
        geom=verts + edges,
        cent=(0.0, 0.0, 0.0),
        axis=(0.0, 0.0, 1.0),
        angle=2.0 * math.pi,
        steps=segs,
        use_merge=True,
    )
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-5, edges=bm.edges)
    return _link_bm(name, bm)


def _make_box(name: str, sx: float, sy: float, sz: float, loc=(0.0, 0.0, 0.0), rot_deg=(0.0, 0.0, 0.0)) -> bpy.types.Object:
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0)
    bmesh.ops.scale(bm, vec=(sx, sy, sz), verts=bm.verts)
    if any(rot_deg):
        m = Euler([math.radians(a) for a in rot_deg], "XYZ").to_matrix().to_4x4()
        bmesh.ops.transform(bm, matrix=m, verts=bm.verts)
    bmesh.ops.translate(bm, vec=loc, verts=bm.verts)
    return _link_bm(name, bm)


def _make_cyl(name: str, r: float, h: float, segs: int = 40, z0: float | None = None, loc=(0.0, 0.0, 0.0), rot_deg=(0.0, 0.0, 0.0)) -> bpy.types.Object:
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, cap_tris=False, segments=segs, radius1=r, radius2=r, depth=h)
    if any(rot_deg):
        m = Euler([math.radians(a) for a in rot_deg], "XYZ").to_matrix().to_4x4()
        bmesh.ops.transform(bm, matrix=m, verts=bm.verts)
    if z0 is not None:
        bmesh.ops.translate(bm, vec=(0.0, 0.0, z0 + 0.5 * h), verts=bm.verts)
    else:
        bmesh.ops.translate(bm, vec=loc, verts=bm.verts)
    return _link_bm(name, bm)


def _make_torus(name: str, R: float, r: float, maj_segs: int = 48, min_segs: int = 16, z: float = 0.0) -> bpy.types.Object:
    bm = bmesh.new()
    circle_verts = []
    for j in range(min_segs):
        a = 2.0 * math.pi * j / min_segs
        circle_verts.append(bm.verts.new((R + r * math.cos(a), 0.0, r * math.sin(a))))
    edges = [bm.edges.new((circle_verts[j], circle_verts[(j + 1) % min_segs])) for j in range(min_segs)]
    bmesh.ops.spin(
        bm,
        geom=circle_verts + edges,
        cent=(0.0, 0.0, 0.0),
        axis=(0.0, 0.0, 1.0),
        angle=2.0 * math.pi,
        steps=maj_segs,
        use_merge=True,
    )
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5)
    bmesh.ops.translate(bm, vec=(0.0, 0.0, z), verts=bm.verts)
    return _link_bm(name, bm)


def _make_pipe(name: str, ro: float, ri: float, h: float, z0: float, segs: int = 56) -> bpy.types.Object:
    outer = _make_cyl(f"_{name}_o", ro, h, segs=segs, z0=z0)
    inner = _make_cyl(f"_{name}_i", ri, h + 0.1, segs=segs, z0=z0 - 0.05)
    _apply_bool(outer, inner, "DIFFERENCE")
    outer.name = name
    return outer


def _make_tube(name: str, pts: list[tuple[float, float, float]], r: float, segs: int = 12) -> bpy.types.Object:
    bm = bmesh.new()
    for i in range(len(pts) - 1):
        p0, p1 = Vector(pts[i]), Vector(pts[i + 1])
        d = p1 - p0
        length = d.length
        if length < 1e-6:
            continue
        sub = bmesh.new()
        bmesh.ops.create_cone(sub, cap_ends=True, cap_tris=False, segments=segs, radius1=r, radius2=r, depth=length + r * 0.4)
        rot = d.normalized().to_track_quat("Z", "Y").to_matrix().to_4x4()
        bmesh.ops.transform(sub, matrix=rot, verts=sub.verts)
        bmesh.ops.translate(sub, vec=0.5 * (p0 + p1), verts=sub.verts)
        vmap = [bm.verts.new(v.co) for v in sub.verts]
        for f in sub.faces:
            bm.faces.new([vmap[v.index] for v in f.verts])
        sub.free()
    return _link_bm(name, bm)


def _apply_bool(target: bpy.types.Object, cutter: bpy.types.Object, op: str = "DIFFERENCE", keep_cutter: bool = False) -> None:
    mod = target.modifiers.new(name="Bool", type="BOOLEAN")
    mod.operation = op
    mod.object = cutter
    try:
        mod.solver = "MANIFOLD"
    except Exception:
        mod.solver = "EXACT"
    bpy.context.view_layer.objects.active = target
    bpy.ops.object.modifier_apply(modifier=mod.name)
    if not keep_cutter:
        bpy.data.objects.remove(cutter, do_unlink=True)


def _join_objs(name: str, objs: list[bpy.types.Object]) -> bpy.types.Object:
    bm = bmesh.new()
    for o in objs:
        mesh = o.data
        vmap = [bm.verts.new(o.matrix_world @ v.co) for v in mesh.vertices]
        for p in mesh.polygons:
            bm.faces.new([vmap[vi] for vi in p.vertices])
        bpy.data.objects.remove(o, do_unlink=True)
    return _link_bm(name, bm)


def _radial_boxes(name: str, sx: float, sy: float, sz: float, pitch_deg: float, mx: float, mz: float, n: int) -> bpy.types.Object:
    bm = bmesh.new()
    for k in range(n):
        sub = bmesh.new()
        bmesh.ops.create_cube(sub, size=1.0)
        bmesh.ops.scale(sub, vec=(sx, sy, sz), verts=sub.verts)
        bmesh.ops.transform(sub, matrix=Euler((math.radians(pitch_deg), 0.0, 0.0), "XYZ").to_matrix().to_4x4(), verts=sub.verts)
        bmesh.ops.translate(sub, vec=(mx, 0.0, mz), verts=sub.verts)
        rz = Matrix.Rotation(2.0 * math.pi * k / n, 4, "Z")
        bmesh.ops.transform(sub, matrix=rz, verts=sub.verts)
        vmap = [bm.verts.new(v.co) for v in sub.verts]
        for f in sub.faces:
            bm.faces.new([vmap[v.index] for v in f.verts])
        sub.free()
    return _link_bm(name, bm)


def _radial_cyls(name: str, r: float, h: float, segs: int, mx: float, mz: float, n: int, rot_deg=(0.0, 0.0, 0.0)) -> bpy.types.Object:
    bm = bmesh.new()
    for k in range(n):
        sub = bmesh.new()
        bmesh.ops.create_cone(sub, cap_ends=True, cap_tris=False, segments=segs, radius1=r, radius2=r, depth=h)
        if any(rot_deg):
            bmesh.ops.transform(sub, matrix=Euler([math.radians(a) for a in rot_deg], "XYZ").to_matrix().to_4x4(), verts=sub.verts)
        bmesh.ops.translate(sub, vec=(mx, 0.0, mz), verts=sub.verts)
        rz = Matrix.Rotation(2.0 * math.pi * k / n, 4, "Z")
        bmesh.ops.transform(sub, matrix=rz, verts=sub.verts)
        vmap = [bm.verts.new(v.co) for v in sub.verts]
        for f in sub.faces:
            bm.faces.new([vmap[v.index] for v in f.verts])
        sub.free()
    return _link_bm(name, bm)


def build_turbofan_assembly(out_glb: Path) -> None:
    _clear_scene()

    # Shared 90-degree cutaway boolean block (translate then rotate around origin to match Bob .pipe `box(..., at=...) | rot(0,0,-12)`)
    bm_cut = bmesh.new()
    bmesh.ops.create_cube(bm_cut, size=1.0)
    bmesh.ops.scale(bm_cut, vec=(3.4, 3.4, 5.2), verts=bm_cut.verts)
    bmesh.ops.translate(bm_cut, vec=(1.68, 1.68, 1.85), verts=bm_cut.verts)
    bmesh.ops.transform(bm_cut, matrix=Matrix.Rotation(math.radians(-12.0), 4, "Z"), verts=bm_cut.verts)
    cutaway = _link_bm("_cutaway", bm_cut)

    # 1. Outer nacelle shroud (closed hollow profile revolve minus cutaway)
    nac_out = _make_revolve("nacelle_outer", [
        (0.72, 0.00), (0.88, 0.55), (1.02, 1.15), (1.18, 1.85),
        (1.28, 2.55), (1.26, 3.05), (1.16, 3.38), (1.04, 3.46),
        (0.94, 3.46), (1.04, 3.04), (1.10, 2.55), (1.00, 1.85),
        (0.84, 1.15), (0.72, 0.55), (0.58, 0.00),
    ], segs=64, closed_loop=True)
    _apply_bool(nac_out, cutaway, "DIFFERENCE", keep_cutter=True)

    # 2. Inner core engine cowling (closed hollow profile revolve minus cutaway)
    core_out = _make_revolve("core_casing", [
        (0.48, 0.45), (0.64, 0.95), (0.72, 1.50), (0.68, 2.10), (0.58, 2.60),
        (0.48, 2.60), (0.58, 2.10), (0.62, 1.50), (0.54, 0.95), (0.38, 0.45),
    ], segs=56, closed_loop=True)
    _apply_bool(core_out, cutaway, "DIFFERENCE", keep_cutter=True)

    # 3. Intake lip & structural bulkheads
    lip = _make_torus("intake_lip", 1.055, 0.056, z=3.455)
    _apply_bool(lip, cutaway, "DIFFERENCE", keep_cutter=True)
    mid_b = _make_pipe("mid_bulkhead", 1.09, 0.69, 0.075, z0=2.52)
    _apply_bool(mid_b, cutaway, "DIFFERENCE", keep_cutter=True)
    rear_b = _make_pipe("rear_bulkhead", 0.91, 0.63, 0.075, z0=1.22)
    _apply_bool(rear_b, cutaway, "DIFFERENCE", keep_cutter=True)

    # 4. Stepped bolted flanges + radial hex bolts
    f1 = _make_pipe("_f1", 1.31, 1.13, 0.10, z0=2.88)
    f2 = _make_pipe("_f2", 1.24, 1.06, 0.11, z0=1.88)
    f3 = _make_pipe("_f3", 1.02, 0.84, 0.10, z0=0.98)
    flanges = _join_objs("flange_rings", [f1, f2, f3])
    _apply_bool(flanges, cutaway, "DIFFERENCE", keep_cutter=True)

    b1 = _radial_cyls("_b1", 0.036, 0.16, 6, 1.24, 2.93, 24)
    b2 = _radial_cyls("_b2", 0.036, 0.17, 6, 1.17, 1.93, 24)
    b3 = _radial_cyls("_b3", 0.034, 0.16, 6, 0.95, 1.03, 20)
    bolts = _join_objs("flange_bolts", [b1, b2, b3])
    _apply_bool(bolts, cutaway, "DIFFERENCE", keep_cutter=True)

    # 5. Nose spinner cone & ring
    _make_revolve("rotor_spinner", [
        (0.0, 3.68), (0.09, 3.58), (0.21, 3.38), (0.31, 3.12), (0.34, 2.86), (0.0, 2.86),
    ], segs=48)
    _make_torus("rotor_spinner_ring", 0.32, 0.025, z=3.06)

    # 6. 22 pitched intake fan blades + hub
    _radial_boxes("rotor_fan_blades", 0.76, 0.028, 0.27, 30.0, 0.66, 2.94, 22)
    _make_cyl("rotor_fan_hub", 0.35, 0.36, segs=48, z0=2.76)

    # 7. Central spline drive shaft
    s1 = _make_cyl("_s1", 0.15, 2.48, segs=40, z0=0.42)
    s2 = _make_cyl("_s2", 0.21, 0.45, segs=40, z0=1.40)
    s3 = _make_cyl("_s3", 0.24, 0.24, segs=40, z0=2.36)
    _join_objs("rotor_shaft", [s1, s2, s3])

    # 8. 3 axial compressor stages
    c1 = _radial_boxes("_c1", 0.36, 0.018, 0.16, 26.0, 0.40, 2.44, 28)
    c2 = _radial_boxes("_c2", 0.34, 0.018, 0.15, 28.0, 0.39, 2.18, 28)
    c3 = _radial_boxes("_c3", 0.32, 0.018, 0.14, 30.0, 0.38, 1.93, 28)
    ch1 = _make_cyl("_ch1", 0.26, 0.18, segs=40, z0=2.35)
    ch2 = _make_cyl("_ch2", 0.25, 0.17, segs=40, z0=2.09)
    ch3 = _make_cyl("_ch3", 0.24, 0.16, segs=40, z0=1.85)
    _join_objs("rotor_compressors", [c1, c2, c3, ch1, ch2, ch3])

    # 9. Copper combustor ring + 16 injectors
    cr1 = _make_torus("_cr1", 0.46, 0.068, z=1.54)
    cr2 = _make_torus("_cr2", 0.43, 0.042, z=1.38)
    inj = _radial_cyls("_inj", 0.034, 0.22, 16, 0.46, 1.54, 16, rot_deg=(0.0, 72.0, 0.0))
    _join_objs("combustor_copper", [cr1, cr2, inj])

    # 10. 2 exhaust turbine stages + exhaust plug
    t1 = _radial_boxes("_t1", 0.32, 0.020, 0.15, -26.0, 0.36, 1.12, 24)
    t2 = _radial_boxes("_t2", 0.30, 0.020, 0.15, -28.0, 0.34, 0.84, 24)
    th1 = _make_cyl("_th1", 0.23, 0.16, segs=36, z0=1.04)
    th2 = _make_cyl("_th2", 0.22, 0.16, segs=36, z0=0.76)
    _join_objs("rotor_turbines", [t1, t2, th1, th2])

    _make_revolve("exhaust_plug", [
        (0.0, -0.22), (0.14, 0.12), (0.26, 0.45), (0.31, 0.68), (0.0, 0.68),
    ], segs=40)

    # 11. External cryogenic bypass tubes + actuator valves
    pa = _make_tube("_pa", [(-0.42, 1.24, 2.95), (-0.48, 1.32, 2.40), (-0.44, 1.26, 1.88), (-0.36, 1.08, 1.38), (-0.30, 0.96, 1.02)], 0.038)
    pb = _make_tube("_pb", [(-0.72, 1.08, 2.90), (-0.78, 1.15, 2.36), (-0.72, 1.10, 1.86), (-0.60, 0.94, 1.36), (-0.52, 0.84, 1.00)], 0.032)
    pc = _make_tube("_pc", [(0.18, -1.25, 2.90), (0.20, -1.34, 2.35), (0.18, -1.28, 1.82), (0.14, -1.08, 1.32), (0.12, -0.96, 0.98)], 0.034)
    pd = _make_tube("_pd", [(-0.18, -1.25, 2.90), (-0.20, -1.33, 2.35), (-0.18, -1.27, 1.82), (-0.14, -1.08, 1.32), (-0.12, -0.95, 0.98)], 0.028)
    _join_objs("external_pipes", [pa, pb, pc, pd])

    v1 = _make_box("_v1", 0.28, 0.30, 0.36, loc=(-0.58, 1.22, 2.18))
    v2 = _make_box("_v2", 0.38, 0.24, 0.34, loc=(0.0, -1.32, 2.15))
    cl1 = _make_cyl("_cl1", 0.08, 0.14, segs=20, loc=(-0.58, 1.34, 2.18), rot_deg=(90.0, 0.0, 0.0))
    cl2 = _make_cyl("_cl2", 0.09, 0.14, segs=20, loc=(0.0, -1.42, 2.15), rot_deg=(90.0, 0.0, 0.0))
    _join_objs("external_valves", [v1, v2, cl1, cl2])

    # 12. Heavy CNC test-stand cradle
    cf = _make_box("_cf", 0.42, 1.55, 0.22, loc=(-1.48, 0.0, 2.75))
    cf_c = _make_cyl("_cf_c", 1.26, 0.40, segs=48, loc=(0.0, 0.0, 2.75))
    _apply_bool(cf, cf_c, "DIFFERENCE")
    cr = _make_box("_cr", 0.68, 1.35, 0.22, loc=(-1.35, 0.0, 1.05))
    cr_c = _make_cyl("_cr_c", 0.99, 0.40, segs=48, loc=(0.0, 0.0, 1.05))
    _apply_bool(cr, cr_c, "DIFFERENCE")
    rail = _make_box("_rail", 0.14, 1.65, 2.35, loc=(-1.64, 0.0, 1.90))
    _join_objs("test_stand", [cf, cr, rail])

    bpy.data.objects.remove(cutaway, do_unlink=True)

    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=str(out_glb), export_format="GLB")


def main() -> None:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeat", type=int, default=1)
    args = ap.parse_args(argv)
    out = Path(args.out)
    for i in range(args.repeat):
        target = out if args.repeat == 1 else out.with_name(f"{out.stem}_{i:02d}{out.suffix}")
        build_turbofan_assembly(target)


if __name__ == "__main__":
    main()
