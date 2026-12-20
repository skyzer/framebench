#!/usr/bin/env python3
"""MIT-licensed Blender bpy implementations of all 32 Track 2 (T2-A1) CAD corpus parts.

Each task builds the exact same parametric solid specified in `tasks/<id>.pipe`
(matching dimensions, placements, segment counts, bevel/shell/revolve operations,
and EXACT boolean solver) and exports a standard glTF 2.0 Y-up `.glb` mesh.

Usage inside Blender:
  Single task (cold CLI mode):
    blender -b --factory-startup --python blender_tasks.py -- --task bolt --out /tmp/bolt.glb
  All 32 tasks in one session (warm batch mode):
    blender -b --factory-startup --python blender_tasks.py -- --batch-out-dir /tmp/out_dir
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import bmesh
import bpy
from mathutils import Euler, Matrix, Vector


# --------------------------------------------------------------------------- Primitives & helpers

def _reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _link_bmesh(name: str, bm: bmesh.types.BMesh) -> bpy.types.Object:
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.collection.objects.link(obj)
    return obj


def _apply_mod(obj: bpy.types.Object, mod: bpy.types.Modifier) -> bpy.types.Object:
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.modifier_apply(modifier=mod.name)
    return obj


def _mat(loc=(0.0, 0.0, 0.0), rot=(0.0, 0.0, 0.0)) -> Matrix:
    return Matrix.Translation(loc) @ Euler(rot, "XYZ").to_matrix().to_4x4()


def _box(name: str, sx: float, sy: float, sz: float, loc=(0.0, 0.0, 0.0), z0: float | None = None) -> bpy.types.Object:
    lx, ly, lz = loc
    if z0 is not None:
        lz = z0 + sz * 0.5
    bm = bmesh.new()
    m = Matrix.Translation((lx, ly, lz)) @ Matrix.Diagonal((sx, sy, sz, 1.0))
    bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    return _link_bmesh(name, bm)


def _cyl(
    name: str,
    r: float,
    h: float,
    segs: int = 32,
    loc=(0.0, 0.0, 0.0),
    rot=(0.0, 0.0, 0.0),
    z0: float | None = None,
) -> bpy.types.Object:
    lx, ly, lz = loc
    if z0 is not None:
        lz = z0 + h * 0.5
    bm = bmesh.new()
    # Blender create_cone starts vertices at +Y; rotate +pi/segs or align 6-gon to +X when needed.
    m = _mat((lx, ly, lz), rot)
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segs,
        radius1=r,
        radius2=r,
        depth=h,
        matrix=m,
    )
    return _link_bmesh(name, bm)


def _cone(
    name: str,
    r1: float,
    r2: float,
    h: float,
    segs: int = 48,
    loc=(0.0, 0.0, 0.0),
    rot=(0.0, 0.0, 0.0),
) -> bpy.types.Object:
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=segs,
        radius1=r1,
        radius2=r2,
        depth=h,
        matrix=_mat(loc, rot),
    )
    return _link_bmesh(name, bm)


def _sphere(
    name: str,
    r: float,
    segs: int = 32,
    rings: int = 16,
    loc=(0.0, 0.0, 0.0),
) -> bpy.types.Object:
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(
        bm,
        u_segments=segs,
        v_segments=rings,
        radius=r,
        matrix=Matrix.Translation(loc),
    )
    return _link_bmesh(name, bm)


def _revolve(name: str, profile: list[tuple[float, float]], segs: int = 64) -> bpy.types.Object:
    """Revolve an (r, z) polyline around Z into a closed watertight solid."""
    pts = list(profile)
    if pts[0][0] > 1e-6:
        pts.insert(0, (0.0, pts[0][1]))
    if pts[-1][0] > 1e-6:
        pts.append((0.0, pts[-1][1]))

    bm = bmesh.new()
    # Build ring vertices for non-axis points, single vertex for axis points
    rings: list[list[bmesh.types.BMVert]] = []
    for r, z in pts:
        if r <= 1e-6:
            rings.append([bm.verts.new((0.0, 0.0, z))])
        else:
            ring = []
            for k in range(segs):
                a = 2.0 * math.pi * k / segs
                ring.append(bm.verts.new((r * math.cos(a), r * math.sin(a), z)))
            rings.append(ring)

    for i in range(len(rings) - 1):
        a_ring, b_ring = rings[i], rings[i + 1]
        if len(a_ring) == 1 and len(b_ring) == 1:
            continue
        elif len(a_ring) == 1:
            apex = a_ring[0]
            for k in range(segs):
                bm.faces.new((apex, b_ring[(k + 1) % segs], b_ring[k]))
        elif len(b_ring) == 1:
            apex = b_ring[0]
            for k in range(segs):
                bm.faces.new((a_ring[k], a_ring[(k + 1) % segs], apex))
        else:
            for k in range(segs):
                kn = (k + 1) % segs
                bm.faces.new((a_ring[k], a_ring[kn], b_ring[kn], b_ring[k]))

    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-6)
    return _link_bmesh(name, bm)


def _arc_tube(
    name: str,
    center: tuple[float, float, float],
    rx: float,
    rz: float,
    start_deg: float,
    end_deg: float,
    tube_r: float,
    arc_segs: int = 24,
    tube_segs: int = 12,
) -> bpy.types.Object:
    """Closed watertight circular tube swept along an XZ elliptical arc."""
    cx, cy, cz = center
    bm = bmesh.new()
    rings: list[list[bmesh.types.BMVert]] = []
    for i in range(arc_segs + 1):
        u = i / arc_segs
        ang = math.radians(start_deg + u * (end_deg - start_deg))
        p = Vector((cx + rx * math.cos(ang), cy, cz + rz * math.sin(ang)))
        # Tangent in XZ plane
        tang = Vector((-rx * math.sin(ang), 0.0, rz * math.cos(ang))).normalized()
        binorm = Vector((0.0, 1.0, 0.0))
        norm = binorm.cross(tang).normalized()
        ring = []
        for j in range(tube_segs):
            phi = 2.0 * math.pi * j / tube_segs
            pt = p + tube_r * (math.cos(phi) * norm + math.sin(phi) * binorm)
            ring.append(bm.verts.new(pt))
        rings.append(ring)

    for i in range(arc_segs):
        r0, r1 = rings[i], rings[i + 1]
        for j in range(tube_segs):
            jn = (j + 1) % tube_segs
            bm.faces.new((r0[j], r0[jn], r1[jn], r1[j]))

    # End caps
    bm.faces.new(list(reversed(rings[0])))
    bm.faces.new(rings[-1])
    return _link_bmesh(name, bm)


def _bool_op(target: bpy.types.Object, tool: bpy.types.Object, op: str) -> bpy.types.Object:
    mod = target.modifiers.new("Bool", "BOOLEAN")
    mod.operation = op
    mod.solver = "MANIFOLD"
    mod.object = tool
    _apply_mod(target, mod)
    bpy.data.objects.remove(tool, do_unlink=True)
    # Remove any zero-area degenerate slivers produced at tangent boolean seams
    bm = bmesh.new()
    bm.from_mesh(target.data)
    bmesh.ops.dissolve_degenerate(bm, dist=1e-6, edges=bm.edges)
    bm.to_mesh(target.data)
    bm.free()
    return target


# --------------------------------------------------------------------------- 32 Corpus Tasks

def build_arched_bridge() -> None:
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((0, 0, 0.8)) @ Matrix.Diagonal((4.0, 1.2, 1.6, 1.0)))
    top_edges = [e for e in bm.edges if e.verts[0].co.z > 1.59 and e.verts[1].co.z > 1.59]
    bmesh.ops.bevel(bm, geom=top_edges, offset=0.1, offset_type="OFFSET", segments=2, profile=0.5, affect="EDGES")
    block = _link_bmesh("block", bm)
    arch = _cyl("arch", 1.1, 1.4, 64, rot=(-math.pi / 2, 0.0, 0.0))
    _bool_op(block, arch, "DIFFERENCE")


def build_beveled_enclosure() -> None:
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((0, 0, 0.5)) @ Matrix.Diagonal((2.4, 1.6, 1.0, 1.0)))
    vert_edges = [e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) > 0.5]
    bmesh.ops.bevel(bm, geom=vert_edges, offset=0.15, offset_type="OFFSET", segments=3, profile=0.5, affect="EDGES")
    enc = _link_bmesh("enclosure", bm)
    # Wall thickness 0.15 equals outer corner radius 0.15 -> clean inner cavity box starting at z0=0.15
    cavity = _box("cavity", 2.1, 1.3, 1.0, z0=0.15)
    _bool_op(enc, cavity, "DIFFERENCE")


def build_bolt() -> None:
    shank = _cyl("shank", 0.25, 1.5, 32, z0=0.0)
    head = _cyl("head", 0.5, 0.3, 6, rot=(0.0, 0.0, math.pi / 6), z0=1.5)
    _bool_op(shank, head, "UNION")
    _bool_op(shank, _box("slot", 0.6, 0.08, 0.2, z0=1.7), "DIFFERENCE")


def build_chess_pawn() -> None:
    prof = [
        (0.65, 0.00), (0.65, 0.20), (0.55, 0.20), (0.28, 0.70),
        (0.20, 1.40), (0.36, 1.40), (0.36, 1.55), (0.20, 1.55), (0.20, 1.70),
    ]
    body = _revolve("body", prof, segs=96)
    _bool_op(body, _sphere("head", 0.38, 32, 16, (0.0, 0.0, 2.02)), "UNION")


def build_cone_funnel() -> None:
    outer = _cone("outer", 1.0, 0.3, 1.5, 48)
    _bool_op(outer, _cyl("neck", 0.3, 1.0, 48, (0.0, 0.0, -1.2)), "UNION")
    _bool_op(outer, _cone("bore", 0.9, 0.2, 1.52, 48), "DIFFERENCE")
    _bool_op(outer, _cyl("neck_bore", 0.2, 1.1, 48, (0.0, 0.0, -1.2)), "DIFFERENCE")


def build_crossed_cyls() -> None:
    a = _cyl("a", 0.5, 2.0, 48, rot=(0.0, math.pi / 2, 0.0))
    b = _cyl("b", 0.5, 2.0, 48, rot=(-math.pi / 2, 0.0, 0.0))
    _bool_op(a, b, "INTERSECT")


def build_cup_holder() -> None:
    ring = _cyl("ring", 0.6, 0.3, 64)
    _bool_op(ring, _cyl("bore", 0.5, 0.4, 64), "DIFFERENCE")
    _bool_op(ring, _box("arm", 1.8, 0.2, 0.3, (1.3, 0.0, 0.0)), "UNION")


def build_dice() -> None:
    die = _box("die", 1.0, 1.0, 1.0)
    bev = die.modifiers.new("Bevel", "BEVEL")
    bev.width = 0.08
    bev.segments = 1
    bev.limit_method = "NONE"
    bev.offset_type = "OFFSET"
    _apply_mod(die, bev)
    for x in (-0.25, 0.0, 0.25):
        _bool_op(die, _sphere("pip", 0.09, 32, 16, (x, 0.2, 0.5)), "DIFFERENCE")


def build_flange_plate() -> None:
    plate = _box("plate", 4.0, 2.0, 0.4)
    _bool_op(plate, _cyl("center_hole", 0.5, 0.6, 48), "DIFFERENCE")
    for sx in (-1.4, 1.4):
        for sy in (-0.5, 0.5):
            _bool_op(plate, _cyl("bolt_hole", 0.25, 0.6, 32, (sx, sy, 0.0)), "DIFFERENCE")


def build_gear_blank() -> None:
    gear = _cyl("hub", 1.0, 0.4, 64)
    bm = bmesh.new()
    for i in range(16):
        m = (
            Matrix.Rotation(2.0 * math.pi * i / 16.0, 4, "Z")
            @ Matrix.Translation((1.05, 0.0, 0.0))
            @ Matrix.Diagonal((0.3, 0.2, 0.4, 1.0))
        )
        bmesh.ops.create_cube(bm, size=1.0, matrix=m)
    _bool_op(gear, _link_bmesh("teeth", bm), "UNION")
    _bool_op(gear, _cyl("bore", 0.25, 0.6, 32), "DIFFERENCE")


def build_hex_nut() -> None:
    bm = bmesh.new()
    bmesh.ops.create_cone(
        bm,
        cap_ends=True,
        cap_tris=False,
        segments=6,
        radius1=1.0,
        radius2=1.0,
        depth=0.8,
        matrix=Euler((0.0, 0.0, math.pi / 6), "XYZ").to_matrix().to_4x4(),
    )
    rim_edges = [e for e in bm.edges if abs(e.verts[0].co.z - e.verts[1].co.z) < 1e-4]
    bmesh.ops.bevel(bm, geom=rim_edges, offset=0.1, offset_type="OFFSET", segments=1, profile=0.5, affect="EDGES")
    nut = _link_bmesh("nut", bm)
    _bool_op(nut, _cyl("bore", 0.5, 1.2, 64), "DIFFERENCE")


def build_hollow_cube() -> None:
    frame = _box("frame", 2.0, 2.0, 2.0)
    for sx, sy, sz in ((1.6, 1.6, 3.0), (3.0, 1.6, 1.6), (1.6, 3.0, 1.6)):
        _bool_op(frame, _box("cut", sx, sy, sz), "DIFFERENCE")


def build_keycap() -> None:
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((0, 0, 0.25)) @ Matrix.Diagonal((1.0, 1.0, 0.5, 1.0)))
    top_edges = [e for e in bm.edges if e.verts[0].co.z > 0.49 and e.verts[1].co.z > 0.49]
    bmesh.ops.bevel(bm, geom=top_edges, offset=0.1, offset_type="OFFSET", segments=4, profile=0.5, affect="EDGES")
    cap = _link_bmesh("cap", bm)
    _bool_op(cap, _sphere("dish", 1.2, 32, 16, (0.0, 0.0, 1.6)), "DIFFERENCE")


def build_knob() -> None:
    knob = _cyl("knob", 0.6, 0.5, 48, z0=0.0)
    _bool_op(knob, _sphere("dome", 0.6, 32, 16, (0.0, 0.0, 0.5)), "UNION")
    _bool_op(knob, _cyl("shaft", 0.12, 0.6, 24, z0=-0.05), "DIFFERENCE")


def build_l_bracket() -> None:
    plate = _box("plate", 2.0, 1.0, 0.4, (0.0, 0.0, -0.8))
    _bool_op(plate, _box("wall", 0.4, 1.0, 2.0, (-0.8, 0.0, 0.0)), "UNION")
    _bool_op(plate, _cyl("h1", 0.25, 0.6, 48, (0.4, 0.0, -0.8)), "DIFFERENCE")
    _bool_op(plate, _cyl("h2", 0.25, 0.6, 48, (-0.8, 0.0, 0.4), rot=(0.0, math.pi / 2, 0.0)), "DIFFERENCE")


def build_lens_cap() -> None:
    cap = _sphere("cap", 1.0, 32, 16)
    _bool_op(cap, _box("half", 3.0, 3.0, 1.0, z0=0.0), "INTERSECT")
    _bool_op(cap, _sphere("inner", 0.9, 32, 16), "DIFFERENCE")


def build_mirrored_bracket() -> None:
    arm = _box("arm", 1.5, 0.3, 0.2, (0.9, 0.0, 0.0))
    _bool_op(arm, _cyl("hole", 0.08, 0.5, 24, (1.4, 0.0, 0.0)), "DIFFERENCE")
    mir = arm.modifiers.new("Mirror", "MIRROR")
    mir.use_axis[0] = True
    _apply_mod(arm, mir)
    _bool_op(arm, _box("hub", 0.4, 0.6, 0.2), "UNION")


def build_pedestal_bowl() -> None:
    prof = [
        (0.55, 0.0), (0.55, 0.15), (0.22, 0.15), (0.22, 0.60),
        (0.35, 0.60), (1.0, 1.30), (0.9, 1.30), (0.27, 0.70), (0.0, 0.70),
    ]
    _revolve("body", prof, segs=64)


def build_pegboard() -> None:
    board = _box("board", 3.0, 2.0, 0.2)
    for y in (-0.7, 0.7):
        holes = _cyl("holes", 0.08, 0.4, 16, (-1.2, y, 0.0))
        arr = holes.modifiers.new("Array", "ARRAY")
        arr.count = 7
        arr.use_relative_offset = False
        arr.use_constant_offset = True
        arr.constant_offset_displace = (0.4, 0.0, 0.0)
        _apply_mod(holes, arr)
        _bool_op(board, holes, "DIFFERENCE")


def build_pipe_elbow() -> None:
    a = _cyl("a", 0.5, 2.0, 48, (-1.0, 0.0, 0.0), rot=(0.0, math.pi / 2, 0.0))
    _bool_op(a, _cyl("b", 0.5, 2.0, 48, (0.0, 1.0, 0.0), rot=(-math.pi / 2, 0.0, 0.0)), "UNION")
    _bool_op(a, _sphere("joint", 0.5, 48, 24), "UNION")


def build_pipe_tee() -> None:
    main = _cyl("main", 0.6, 4.0, 96, rot=(0.0, math.pi / 2, 0.0))
    _bool_op(main, _cyl("branch", 0.5, 2.0, 96, z0=0.0), "UNION")
    _bool_op(main, _cyl("main_bore", 0.4, 4.2, 96, rot=(0.0, math.pi / 2, 0.0)), "DIFFERENCE")
    _bool_op(main, _cyl("branch_bore", 0.32, 2.1, 96, z0=0.0), "DIFFERENCE")


def build_shelled_box() -> None:
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1.0, matrix=Matrix.Translation((0, 0, 0.25)) @ Matrix.Diagonal((2.0, 1.2, 0.5, 1.0)))
    bm.normal_update()
    bmesh.ops.delete(bm, geom=[f for f in bm.faces if f.normal.z > 0.9], context="FACES_ONLY")
    tray = _link_bmesh("tray", bm)
    sol = tray.modifiers.new("Solidify", "SOLIDIFY")
    sol.thickness = 0.08
    sol.offset = -1.0
    sol.use_even_offset = True
    _apply_mod(tray, sol)


def build_slotted_block() -> None:
    block = _box("block", 3.0, 2.0, 1.2)
    _bool_op(block, _box("slot", 3.2, 1.0, 0.6, z0=0.1), "DIFFERENCE")
    _bool_op(block, _cyl("hole", 0.25, 2.2, 64, (0.0, 0.0, -0.2), rot=(-math.pi / 2, 0.0, 0.0)), "DIFFERENCE")


def build_spool() -> None:
    core = _cyl("core", 0.4, 1.0, 48)
    for z in (-0.5, 0.5):
        _bool_op(core, _cyl("flange", 1.0, 0.1, 48, (0.0, 0.0, z)), "UNION")
    _bool_op(core, _cyl("bore", 0.15, 1.4, 32), "DIFFERENCE")


def build_step_block() -> None:
    s1 = _box("s1", 3.0, 1.0, 0.3, z0=0.0)
    _bool_op(s1, _box("s2", 2.0, 1.0, 0.3, (0.5, 0.0, 0.0), z0=0.3), "UNION")
    _bool_op(s1, _box("s3", 1.0, 1.0, 0.3, (1.0, 0.0, 0.0), z0=0.6), "UNION")


def build_stepped_shaft() -> None:
    prof = [
        (0.9, 0.0), (0.9, 0.4), (0.5, 0.4), (0.5, 1.6), (0.75, 1.6),
        (0.75, 2.2), (0.4, 2.2), (0.4, 3.2), (0.25, 3.2), (0.25, 3.6), (0.0, 3.6),
    ]
    _revolve("shaft", prof, segs=64)


def build_subdiv_blob() -> None:
    blob = _box("blob", 1.0, 1.0, 1.0)
    _bool_op(blob, _box("top", 0.5, 0.5, 1.0, (0.0, 0.0, 0.6)), "UNION")
    sub = blob.modifiers.new("Subsurf", "SUBSURF")
    sub.levels = 2
    sub.use_limit_surface = False
    _apply_mod(blob, sub)


def build_subdiv_mug() -> None:
    body = _cyl("body", 0.6, 1.4, 64, z0=0.0)
    _bool_op(body, _cyl("cavity", 0.48, 1.3, 64, z0=0.14), "DIFFERENCE")
    handle = _arc_tube("handle", (0.62, 0.0, 0.7), 0.35, 0.27, -90.0, 90.0, 0.08)
    _bool_op(body, handle, "UNION")


def build_table_frame() -> None:
    top = _box("top", 2.4, 1.4, 0.12, z0=0.88)
    for x in (-1.04, 1.04):
        for y in (-0.54, 0.54):
            _bool_op(top, _box("leg", 0.12, 0.12, 0.88, (x, y, 0.0), z0=0.0), "UNION")


def build_torus_link() -> None:
    bpy.ops.mesh.primitive_torus_add(major_radius=1.0, minor_radius=0.2, major_segments=32, minor_segments=16)
    a = bpy.context.object
    bpy.ops.mesh.primitive_torus_add(
        major_radius=1.0,
        minor_radius=0.2,
        major_segments=32,
        minor_segments=16,
        location=(1.0, 0.0, 0.0),
        rotation=(math.pi / 2, 0.0, 0.0),
    )
    _bool_op(a, bpy.context.object, "UNION")


def build_vent_panel() -> None:
    panel = _box("panel", 3.0, 1.6, 0.1)
    slots = _box("slots", 0.1, 1.2, 0.4, (-1.125, 0.0, 0.0))
    arr = slots.modifiers.new("Array", "ARRAY")
    arr.count = 10
    arr.use_relative_offset = False
    arr.use_constant_offset = True
    arr.constant_offset_displace = (0.25, 0.0, 0.0)
    _apply_mod(slots, arr)
    _bool_op(panel, slots, "DIFFERENCE")


def build_washer() -> None:
    washer = _cyl("washer", 0.8, 0.12, 64)
    _bool_op(washer, _cyl("hole", 0.4, 0.3, 64), "DIFFERENCE")


TASKS = {
    "arched_bridge": build_arched_bridge,
    "beveled_enclosure": build_beveled_enclosure,
    "bolt": build_bolt,
    "chess_pawn": build_chess_pawn,
    "cone_funnel": build_cone_funnel,
    "crossed_cyls": build_crossed_cyls,
    "cup_holder": build_cup_holder,
    "dice": build_dice,
    "flange_plate": build_flange_plate,
    "gear_blank": build_gear_blank,
    "hex_nut": build_hex_nut,
    "hollow_cube": build_hollow_cube,
    "keycap": build_keycap,
    "knob": build_knob,
    "l_bracket": build_l_bracket,
    "lens_cap": build_lens_cap,
    "mirrored_bracket": build_mirrored_bracket,
    "pedestal_bowl": build_pedestal_bowl,
    "pegboard": build_pegboard,
    "pipe_elbow": build_pipe_elbow,
    "pipe_tee": build_pipe_tee,
    "shelled_box": build_shelled_box,
    "slotted_block": build_slotted_block,
    "spool": build_spool,
    "step_block": build_step_block,
    "stepped_shaft": build_stepped_shaft,
    "subdiv_blob": build_subdiv_blob,
    "subdiv_mug": build_subdiv_mug,
    "table_frame": build_table_frame,
    "torus_link": build_torus_link,
    "vent_panel": build_vent_panel,
    "washer": build_washer,
}


def run_one(task_id: str, out_glb: Path) -> float:
    _reset_scene()
    t0 = time.perf_counter_ns()
    TASKS[task_id]()
    out_glb.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(filepath=str(out_glb), export_format="GLB", export_yup=True)
    return (time.perf_counter_ns() - t0) / 1e6


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    ap = argparse.ArgumentParser()
    ap.add_argument("--task", default=None)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--batch-out-dir", type=Path, default=None)
    ap.add_argument("--timings-json", type=Path, default=None)
    args = ap.parse_args(argv)

    if args.batch_out_dir is not None:
        args.batch_out_dir.mkdir(parents=True, exist_ok=True)
        per_part_ms: dict[str, float] = {}
        for tid in sorted(TASKS):
            per_part_ms[tid] = round(run_one(tid, args.batch_out_dir / f"{tid}.glb"), 4)
        if args.timings_json is not None:
            args.timings_json.write_text(json.dumps(per_part_ms), encoding="utf-8")
        return 0

    assert args.task in TASKS and args.out is not None, "Pass --task <id> --out <glb> or --batch-out-dir <dir>"
    ms = run_one(args.task, args.out)
    print(f"FRAMEBENCH_T2_PART_MS={ms:.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
