#!/usr/bin/env python3
"""Track 2B (t2-b-turbofan-cad-assembly) 19-Assembly CNC Turbofan Jet Engine CAD runner.

Benchmarks 10 parametric builds -> welded watertight .glb of the 19-assembly CNC Aerospace
Turbofan Jet Engine Cutaway across Bob (.pipe), Sculta (.pipe), and Blender bpy (cold CLI
and 1-session warm batch), verifies 19/19 watertightness + determinism + cross-engine
geometry parity, renders a 12-view 4x3 audit strip directly from the exported Turbofan
.glb via headless Blender Cycles, and writes schema-validated result.v1.json receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import trimesh
from PIL import Image

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import compute_track2_cad_parity, sha256_file
from harness.runner import (
    HARNESS_VERSION,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_micro_canary,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_ID = "t2-b-turbofan-cad-assembly"
SPEC_DIR = REPO_ROOT / "specs" / SPEC_ID
PIPE_FILE = SPEC_DIR / "turbofan_jet_engine.pipe"
BPY_FILE = SPEC_DIR / "turbofan_bpy.py"
CANONICAL_REPEAT = 10
SINGLE_SOLID_PARTS = frozenset({
    "nacelle_outer", "core_casing", "intake_lip", "mid_bulkhead", "rear_bulkhead",
    "rotor_spinner", "rotor_spinner_ring", "rotor_fan_hub", "exhaust_plug",
})


def _inspect_glb_watertight(glb: Path) -> tuple[int, int, int, dict[str, int]]:
    """Return (parts_total, parts_watertight, total_connected_components, per_part_cc)."""
    sc = trimesh.load(str(glb))
    if isinstance(sc, trimesh.Scene):
        geoms_items = list(sc.geometry.items())
    else:
        geoms_items = [("mesh", sc)]
    wt = 0
    total_cc = 0
    per_part_cc: dict[str, int] = {}
    for name, g in geoms_items:
        m = g.copy()
        m.merge_vertices(merge_tex=True, merge_norm=True)
        if m.is_watertight:
            wt += 1
        cc = len(m.split(only_watertight=False))
        per_part_cc[str(name)] = cc
        total_cc += cc
    return len(geoms_items), wt, total_cc, per_part_cc


def _cross_engine_topology_ok(engine_name: str, cand_cc: int, ref_cc: int, per_part_cc: dict[str, int]) -> bool:
    """Enforce exact connected-component parity against ref_glb.

    Exact CSG engines (Bob, Sculta, Vork) and any non-Turbofan reference fixture must match
    cand_cc == ref_cc strictly. On the canonical 100-CC Turbofan reference, documented
    non-fusable compound/join engines (OCCT=116, Blender=266) must match their exact expected
    component count AND keep every single-solid assembly at cc == 1.
    """
    if cand_cc == ref_cc:
        return True
    if ref_cc == 100:
        expected_by_engine = {"blender": 266, "build123d": 116, "cadquery": 116}
        if engine_name in expected_by_engine and cand_cc == expected_by_engine[engine_name]:
            return all(per_part_cc.get(part, 1) == 1 for part in SINGLE_SOLID_PARTS if part in per_part_cc)
    return False


def _geomean_ms(durations_s: list[float]) -> float:
    pos = [max(float(d) * 1000.0, 1e-6) for d in durations_s if d > 0]
    if not pos:
        return 0.0
    return round(math.exp(sum(math.log(x) for x in pos) / len(pos)), 2)


def _render_turbofan_audit_strip(glb: Path, blender_bin: str, out_png: Path) -> str:
    """Render 12 inspection angles directly from the timed Turbofan .glb into a 4x3 strip."""
    out_png.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tdir = Path(td)
        script = tdir / "render_strip.py"
        script.write_text(f"""import math, bpy
from pathlib import Path
from mathutils import Vector

bpy.ops.wm.read_factory_settings(use_empty=True)
s = bpy.context.scene
s.render.resolution_x, s.render.resolution_y, s.render.resolution_percentage = 320, 180, 100
s.view_settings.view_transform = 'AgX'
s.view_settings.look = 'AgX - Punchy'
s.render.engine = 'CYCLES'
s.cycles.samples = 16
s.cycles.use_denoising = True
s.cycles.max_bounces = 4
prefs = bpy.context.preferences.addons['cycles'].preferences
for backend in ('OPTIX', 'CUDA', 'METAL'):
    try:
        prefs.compute_device_type = backend
        prefs.get_devices()
        devs = [d for d in prefs.devices if d.type == backend]
        if devs:
            for d in prefs.devices: d.use = (d.type == backend)
            s.cycles.device = 'GPU'
            break
    except Exception:
        pass

bpy.ops.import_scene.gltf(filepath={str(glb)!r})

def make_pbr(name, color, metallic=0.85, rough=0.28):
    m = bpy.data.materials.new(name)
    bsdf = m.node_tree.nodes.get('Principled BSDF')
    bsdf.inputs['Base Color'].default_value = (*color, 1.0)
    bsdf.inputs['Metallic'].default_value = metallic
    bsdf.inputs['Roughness'].default_value = rough
    return m

m_ti = make_pbr('Ti', (0.64, 0.67, 0.72), 0.92, 0.26)
m_gm = make_pbr('Gm', (0.15, 0.17, 0.20), 0.88, 0.34)
m_ch = make_pbr('Ch', (0.86, 0.88, 0.92), 0.98, 0.14)
m_bl = make_pbr('Bl', (0.76, 0.79, 0.83), 0.95, 0.20)
m_cr = make_pbr('Cr', (0.78, 0.11, 0.09), 0.82, 0.24)
m_cu = make_pbr('Cu', (0.88, 0.44, 0.22), 0.96, 0.20)
m_br = make_pbr('Br', (0.82, 0.64, 0.28), 0.94, 0.25)

root = bpy.data.objects.new('Root', None)
bpy.context.collection.objects.link(root)
root.rotation_euler = (0.0, math.radians(-90.0), math.radians(180.0))
root.location = (-1.85, 0.0, 1.71)

for obj in [o for o in bpy.data.objects if o.type == 'MESH']:
    n = obj.name.lower()
    obj.data.materials.clear()
    if 'nacelle' in n: obj.data.materials.append(m_ti)
    elif 'core' in n or 'flange_ring' in n or 'valve' in n or 'plug' in n or 'stand' in n: obj.data.materials.append(m_gm)
    elif 'lip' in n or 'bulkhead' in n or 'spinner_ring' in n: obj.data.materials.append(m_cr)
    elif 'bolt' in n or 'shaft' in n: obj.data.materials.append(m_ch)
    elif 'blade' in n or 'compressor' in n or 'hub' in n: obj.data.materials.append(m_bl)
    elif 'copper' in n: obj.data.materials.append(m_cu)
    elif 'turbine' in n or 'pipe' in n: obj.data.materials.append(m_br)
    else: obj.data.materials.append(m_gm)
    obj.parent = root

w = bpy.data.worlds.new('W'); s.world = w
wn = w.node_tree.nodes; wl = w.node_tree.links; wn.clear()
wo = wn.new('ShaderNodeOutputWorld')
wb = wn.new('ShaderNodeBackground')
wb.inputs['Color'].default_value = (0.09, 0.11, 0.145, 1.0)
wb.inputs['Strength'].default_value = 0.95
wl.new(wb.outputs['Background'], wo.inputs['Surface'])

for nm, loc, en, col in [
    ('K', (5.0, -5.0, 5.2), 900.0, (1.0, 0.97, 0.94)),
    ('R', (-4.5, 4.5, 4.4), 650.0, (0.72, 0.86, 1.0)),
    ('T', (0.0, -1.0, 6.2), 450.0, (0.95, 0.97, 1.0)),
]:
    ld = bpy.data.lights.new(nm, type='AREA'); ld.size = 4.0; ld.energy = en; ld.color = col
    lo = bpy.data.objects.new(nm, ld); bpy.context.collection.objects.link(lo)
    lo.location = loc
    lo.rotation_euler = (Vector((0,0,1.55)) - Vector(loc)).to_track_quat('-Z', 'Y').to_euler()

cam_d = bpy.data.cameras.new('C'); cam_d.lens = 42.0
cam = bpy.data.objects.new('C', cam_d); bpy.context.collection.objects.link(cam); s.camera = cam

# 12 inspection angles around the exact exported Turbofan .glb (front fan -> cutaway -> core -> rear -> pipes)
angles = [
    (-22, 6.4, 2.3), (-38, 6.6, 2.7), (-54, 6.8, 2.9), (-72, 6.8, 2.8),
    (-92, 6.5, 2.6), (-46, 4.8, 2.9), (-62, 4.6, 2.5), (-32, 4.9, 2.2),
    (-118, 6.7, 2.5), (-150, 6.8, 2.4), (165, 6.8, 2.6), (-48, 7.2, 4.4),
]
target = Vector((-0.05, 0.0, 1.56))
for i, (az_deg, dist, elev) in enumerate(angles):
    az = math.radians(az_deg)
    cam.location = (dist * math.cos(az), dist * math.sin(az), elev)
    cam.rotation_euler = (target - cam.location).to_track_quat('-Z', 'Y').to_euler()
    s.render.filepath = str(Path({str(tdir)!r}) / f't_{{i:02d}}.png')
    bpy.ops.render.render(write_still=True)
""")
        subprocess.run([blender_bin, "-b", "--factory-startup", "--python", str(script)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        sheet = Image.new("RGB", (320 * 4, 180 * 3), (20, 24, 32))
        for i in range(12):
            tile = Image.open(tdir / f"t_{i:02d}.png").convert("RGB")
            sheet.paste(tile, ((i % 4) * 320, (i // 4) * 180))
        sheet.save(out_png, optimize=True)
    return sha256_file(out_png)


def _detect_version(bin_path: str, kind: str) -> str:
    if kind == "blender":
        out = subprocess.run([bin_path, "--version"], capture_output=True, text=True, check=True).stdout
        for tok in out.splitlines()[0].split():
            if tok[0].isdigit():
                return tok
        raise RuntimeError(f"Unable to parse Blender version from: {out!r}")
    out = subprocess.run([bin_path, "version"], capture_output=True, text=True).stdout.strip()
    if not out:
        out = subprocess.run([bin_path, "--version"], capture_output=True, text=True).stdout.strip()
    for tok in out.split():
        if tok.lstrip("v")[0:1].isdigit():
            return tok.lstrip("v")
    raise RuntimeError(f"Unable to parse {kind} version from: {out!r}")


def run_engine_bench(
    *,
    engine_name: str,
    bin_path: str,
    exec_mode: str,
    repeat: int,
    tier_id: str,
    blender_bin: str,
    strip_dir: Path,
    ref_glb: Path | None,
    gpu_model: str | None,
    gpu_driver: str | None,
    commit_sha: str,
    env: dict[str, Any],
    bob_commit: str | None = None,
    bob_variant: str | None = None,
    bob_upstream_ref: str | None = None,
    bob_release_date: str | None = None,
    publication_state: str = "draft",
    provenance: str = "community-submitted",
    network_isolated: bool = False,
) -> tuple[Path, Path | None]:
    if repeat != CANONICAL_REPEAT:
        raise ValueError(
            f"T2-B canonical subtracks ({exec_mode}) require repeat={CANONICAL_REPEAT}, got repeat={repeat}."
        )
    ver = _detect_version(bin_path, engine_name)
    arch = env["arch"]
    subtrack = "cold-cli-10-builds" if exec_mode == "cold_cli" else "warm-batch-10-builds"
    variant = f"{arch}-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
    if engine_name == "blender":
        variant = f"{arch}-bpy-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
    elif engine_name == "bob" and bob_variant:
        variant = bob_variant

    workdir = Path(tempfile.mkdtemp(prefix=f"fb_t2b_{engine_name}_"))

    def _measure_rss_mb(sample_cmd: list[str]) -> float:
        try:
            flag = "-l" if os.uname().sysname == "Darwin" else "-v"
            tp = subprocess.run(["/usr/bin/time", flag, *sample_cmd], cwd=REPO_ROOT, capture_output=True, text=True, timeout=180)
            for line in tp.stderr.splitlines():
                if "maximum resident set size" in line.lower():
                    nums = [int(tok) for tok in line.replace(":", " ").split() if tok.isdigit()]
                    if nums:
                        val = nums[0]
                        return round(val / (1024 * 1024) if os.uname().sysname == "Darwin" else val / 1024.0, 2)
        except Exception:
            pass
        return 0.0

    def run_sweep(sweep_dir: Path, n_builds: int = repeat) -> tuple[dict[str, Any], list[Path], list[float]]:
        """Execute `n_builds` builds into distinct paths inside `sweep_dir` so ZERO outputs are overwritten."""
        sweep_dir.mkdir(parents=True, exist_ok=True)
        pre_canary = run_micro_canary()
        t0 = time.perf_counter_ns()
        rc_any = 0
        timed_out = False
        produced: list[Path] = []
        per_build_s: list[float] = []
        try:
            if engine_name in ("bob", "sculta"):
                for i in range(n_builds):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    bt0 = time.perf_counter_ns()
                    p = subprocess.run(
                        [bin_path, "eval", "--scene", "--out", str(dst), str(PIPE_FILE)],
                        cwd=REPO_ROOT,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=60,
                    )
                    per_build_s.append((time.perf_counter_ns() - bt0) / 1e9)
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            elif exec_mode == "cold_cli":
                for i in range(n_builds):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    bt0 = time.perf_counter_ns()
                    p = subprocess.run(
                        [blender_bin, "-b", "--factory-startup", "--python", str(BPY_FILE), "--", "--out", str(dst), "--repeat", "1"],
                        cwd=REPO_ROOT,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.PIPE,
                        timeout=120,
                    )
                    per_build_s.append((time.perf_counter_ns() - bt0) / 1e9)
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            else:
                base_out = sweep_dir / ("turbofan_00.glb" if n_builds == 1 else "turbofan.glb")
                p = subprocess.run(
                    [blender_bin, "-b", "--factory-startup", "--python", str(BPY_FILE), "--", "--out", str(base_out), "--repeat", str(n_builds)],
                    cwd=REPO_ROOT,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    timeout=300,
                )
                rc_any = p.returncode
                if rc_any == 0:
                    if n_builds == 1:
                        if base_out.exists():
                            produced.append(base_out)
                    else:
                        for i in range(n_builds):
                            cand = sweep_dir / f"turbofan_{i:02d}.glb"
                            if cand.exists():
                                produced.append(cand)
        except subprocess.TimeoutExpired:
            timed_out = True
            rc_any = -1
        elapsed_s = (time.perf_counter_ns() - t0) / 1e9
        if exec_mode == "warm_batch" and rc_any == 0 and n_builds > 0:
            per_build_s = [elapsed_s / float(n_builds)]
        post_canary = run_micro_canary()
        drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0
        return (
            {
                "returncode": rc_any,
                "timed_out": timed_out,
                "elapsed_s": round(elapsed_s, 6),
                "peak_rss_mb": 0.0,
                "canary_drift_pct": round(drift, 4),
                "steal_pct": None,
            },
            produced,
            per_build_s,
        )

    # Timed cold trials FIRST (zero pre-warming before cold trials!)
    cold_glbs_by_idx: dict[int, list[Path]] = {}
    warm_glbs_by_idx: dict[int, list[Path]] = {}
    short_glbs_by_idx: dict[int, list[Path]] = {}
    warm_build_durs_by_idx: dict[int, list[float]] = {}

    def _cold_cb(idx: int) -> dict[str, Any]:
        res, glbs, _ = run_sweep(workdir / f"cold_{idx}", n_builds=repeat)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == repeat:
            cold_glbs_by_idx[idx] = glbs
        return res

    def _warm_cb(idx: int) -> dict[str, Any]:
        res, glbs, bdurs = run_sweep(workdir / f"warm_{idx}", n_builds=repeat)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == repeat:
            warm_glbs_by_idx[idx] = glbs
            warm_build_durs_by_idx[idx] = bdurs
        return res

    def _short_cb(idx: int) -> dict[str, Any]:
        res, glbs, _ = run_sweep(workdir / f"short_{idx}", n_builds=1)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == 1:
            short_glbs_by_idx[idx] = glbs
        return res

    cold_runs, rss_cold = execute_trials_with_noise_gate(
        _cold_cb,
        n_target=3,
        telemetry_mode="bare_metal_sensors",
    )
    fatal_fault = has_fatal_trial_fault(cold_runs)
    warm_runs: list[dict[str, Any]] = []
    short_runs: list[dict[str, Any]] = []
    rss_warm = 0.0
    rss_short = 0.0
    dup_glbs: list[Path] = []
    rep_rss_mb = 0.0

    if not fatal_fault:
        run_sweep(workdir / "warmup", n_builds=repeat)
        warm_runs, rss_warm = execute_trials_with_noise_gate(
            _warm_cb,
            n_target=5,
            telemetry_mode="bare_metal_sensors",
        )
        fatal_fault = has_fatal_trial_fault(warm_runs)

    if not fatal_fault:
        short_runs, rss_short = execute_trials_with_noise_gate(
            _short_cb,
            n_target=3,
            telemetry_mode="bare_metal_sensors",
        )
        fatal_fault = has_fatal_trial_fault(short_runs)

    if not fatal_fault:
        # Measure representative peak RSS AFTER all cold & timed trials so cold runs are never pre-warmed
        if engine_name in ("bob", "sculta"):
            rss_cmd = [bin_path, "eval", "--scene", "--out", str(workdir / "_rss.glb"), str(PIPE_FILE)]
        else:
            rss_cmd = [blender_bin, "-b", "--factory-startup", "--python", str(BPY_FILE), "--", "--out", str(workdir / "_rss.glb"), "--repeat", "1" if exec_mode == "cold_cli" else str(repeat)]
        rep_rss_mb = _measure_rss_mb(rss_cmd)
        dup_res, dup_glbs, _ = run_sweep(workdir / "dup", n_builds=1)
        if dup_res.get("timed_out"):
            fatal_fault = "timeout"
        elif dup_res["returncode"] != 0 or len(dup_glbs) != 1:
            fatal_fault = "dnf"

    # Retain ONLY valid-trial outputs so environmental replacement retries never inflate build counts
    valid_cold_glbs = [g for r in cold_runs if r["valid"] for g in cold_glbs_by_idx.get(r["run_idx"], [])]
    valid_warm_glbs = [g for r in warm_runs if r["valid"] for g in warm_glbs_by_idx.get(r["run_idx"], [])]
    valid_short_glbs = [g for r in short_runs if r["valid"] for g in short_glbs_by_idx.get(r["run_idx"], [])]
    valid_warm_build_durs = [d for r in warm_runs if r["valid"] for d in warm_build_durs_by_idx.get(r["run_idx"], [])]
    timed_glbs = valid_cold_glbs + valid_warm_glbs + valid_short_glbs

    expected_builds = (3 + 5) * repeat + 3
    out_glb: Path | None = valid_warm_glbs[-1] if (valid_warm_glbs and not fatal_fault) else None
    dup_glb: Path | None = dup_glbs[-1] if (dup_glbs and not fatal_fault) else None

    if out_glb is not None and dup_glb is not None:
        parts_total, parts_wt, out_cc, out_part_cc = _inspect_glb_watertight(out_glb)
        out_sha: str | None = sha256_file(out_glb)
        dup_sha = sha256_file(dup_glb)
        all_hashes_equal = (out_sha == dup_sha)
        max_self_ch = 0.0
        max_self_h99 = 0.0
        max_self_vol = 0.0
        self_topo_ok = True
        if not all_hashes_equal:
            dup_p = compute_track2_cad_parity(out_glb, dup_glb)
            max_self_ch = max(max_self_ch, float(dup_p["raw_chamfer_diag_pct"]))
            max_self_h99 = max(max_self_h99, float(dup_p["raw_hausdorff99_diag_pct"]))
            max_self_vol = max(max_self_vol, float(dup_p["raw_volume_err_pct"]))
            if (
                dup_p["connected_components"] != dup_p["ref_connected_components"]
                or dup_p["euler_number"] != dup_p["ref_euler_number"]
            ):
                self_topo_ok = False

        # Gate 100% of ALL timed builds (83/83 = 30 cold + 50 warm + 3 short)
        gated_builds = 0
        all_timed_gated = (len(timed_glbs) == expected_builds and expected_builds > 0)
        for tg in timed_glbs:
            if not tg.exists():
                all_timed_gated = False
                continue
            if sha256_file(tg) == out_sha:
                gated_builds += 1
            else:
                all_hashes_equal = False
                pt, pw, tg_cc, tg_part_cc = _inspect_glb_watertight(tg)
                gp = compute_track2_cad_parity(tg, out_glb)
                ch_raw = float(gp["raw_chamfer_diag_pct"])
                h99_raw = float(gp["raw_hausdorff99_diag_pct"])
                vol_raw = float(gp["raw_volume_err_pct"])
                max_self_ch = max(max_self_ch, ch_raw)
                max_self_h99 = max(max_self_h99, h99_raw)
                max_self_vol = max(max_self_vol, vol_raw)
                topo_match = (
                    gp["connected_components"] == gp["ref_connected_components"]
                    and gp["euler_number"] == gp["ref_euler_number"]
                    and tg_cc == out_cc
                )
                if not topo_match:
                    self_topo_ok = False
                self_ok = (
                    pt == pw == 19
                    and topo_match
                    and ch_raw <= 1e-6
                    and h99_raw <= 1e-6
                    and vol_raw <= 1e-6
                )
                ref_ok = True
                if self_ok and ref_glb is not None and ref_glb.exists():
                    rp = compute_track2_cad_parity(tg, ref_glb)
                    ref_ok = (
                        float(rp["raw_chamfer_diag_pct"]) <= 1.0
                        and float(rp["raw_hausdorff99_diag_pct"]) <= 3.5
                        and _cross_engine_topology_ok(
                            engine_name,
                            int(rp["connected_components"]),
                            int(rp["ref_connected_components"]),
                            tg_part_cc,
                        )
                    )
                if self_ok and ref_ok:
                    gated_builds += 1
                else:
                    all_timed_gated = False
        if gated_builds < expected_builds:
            all_timed_gated = False

        if all_hashes_equal:
            det_obj = {"metric": "sha256_exact", "value": 1.0, "threshold": 1.0, "passed": True}
        else:
            det_ok = bool(
                self_topo_ok
                and max_self_ch <= 1e-6
                and max_self_h99 <= 1e-6
                and max_self_vol <= 1e-6
            )
            det_obj = {
                "metric": "chamfer_diag_pct",
                "value": round(max_self_ch, 8),
                "threshold": 1e-6,
                "passed": det_ok,
            }

        max_hausdorff = 0.0
        parity_metrics = [
            {"name": "parts_watertight", "value": float(parts_wt), "threshold": float(parts_total), "passed": parts_wt == parts_total and parts_total == 19},
            {"name": "self_hausdorff99_diag_pct", "value": round(max_self_h99, 8), "threshold": 1e-6, "passed": max_self_h99 <= 1e-6},
            {"name": "self_volume_err_pct", "value": round(max_self_vol, 8), "threshold": 1e-6, "passed": max_self_vol <= 1e-6},
        ]
        parity_passed = (parts_wt == parts_total == 19) and det_obj["passed"] and all_timed_gated
        if ref_glb is not None and ref_glb.exists():
            p = compute_track2_cad_parity(out_glb, ref_glb)
            ch_raw = float(p["raw_chamfer_diag_pct"])
            h99_raw = float(p["raw_hausdorff99_diag_pct"])
            ch_val = round(ch_raw, 4)
            max_hausdorff = round(h99_raw, 4)
            ch_ok = ch_raw <= 1.0
            h_ok = h99_raw <= 3.5
            cc_ok = _cross_engine_topology_ok(
                engine_name,
                int(p["connected_components"]),
                int(p["ref_connected_components"]),
                out_part_cc,
            )
            parity_metrics.append({"name": "connected_components", "value": float(p["connected_components"]), "threshold": float(p["ref_connected_components"]), "passed": cc_ok})
            parity_metrics.append({"name": "chamfer_diag_pct", "value": ch_val, "threshold": 1.0, "passed": ch_ok})
            parity_metrics.append({"name": "hausdorff99_diag_pct", "value": max_hausdorff, "threshold": 3.5, "passed": h_ok})
            parity_passed = parity_passed and ch_ok and h_ok and cc_ok
        else:
            parity_metrics.append({"name": "connected_components", "value": float(out_cc), "threshold": float(out_cc), "passed": True})

        strip_name = f"t2b_{engine_name}_{exec_mode}_v2.png"
        strip_path = strip_dir / "2026-R1" / tier_id / strip_name
        strip_sha: str | None = _render_turbofan_audit_strip(out_glb, blender_bin, strip_path)
        strip_url: str | None = f"https://assets.framebench.ai/2026-R1/{tier_id}/{strip_name}"
    else:
        parts_total, parts_wt = 19, 0
        out_sha = None
        gated_builds = 0
        all_timed_gated = False
        det_obj = {"metric": "chamfer_diag_pct", "value": 100.0, "threshold": 1e-6, "passed": False}
        max_hausdorff = 100.0
        parity_metrics = []
        parity_passed = False
        strip_sha = None
        strip_url = None

    cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
    warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
    short_stats = aggregate_timing_stats(short_runs, min_valid=3)
    slope = compute_steady_slope(
        1,
        short_stats["median"],
        repeat,
        warm_stats["median"],
        status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
    )
    peak_rss = max(rss_cold, rss_warm, rss_short, rep_rss_mb)
    all_runs = cold_runs + warm_runs + short_runs
    max_drift = round(max((r.get("canary_drift_pct") or 0.0) for r in all_runs), 4) if all_runs else 0.0

    overall_status = "ok"
    failure_reason = None
    if fatal_fault:
        overall_status = fatal_fault
        failure_reason = f"fatal_fault={fatal_fault}"
    elif not parity_passed:
        overall_status = "parity_fail"
        failure_reason = f"wt={parts_wt}/{parts_total} det={det_obj['passed']} haus99={max_hausdorff} gated={gated_builds}/{expected_builds}"
    elif not all_timing_stats_ok(cold_stats, warm_stats, short_stats, slope):
        overall_status = "noisy_invalid"
        failure_reason = f"warm={warm_stats['status']} cold={cold_stats['status']} short={short_stats['status']} slope={slope['status']}"

    import shutil
    resolved_bin = Path(bin_path) if Path(bin_path).exists() else (Path(shutil.which(bin_path)) if shutil.which(bin_path) else None)
    bin_size_mb = round(resolved_bin.stat().st_size / (1024 * 1024), 2) if (resolved_bin and resolved_bin.exists()) else 1.0
    upstreams = {
        "bob": (bob_upstream_ref or "https://github.com/Bndrwe/bob/releases/tag/v1.0", "MIT", bin_size_mb, ["eval", "--scene", "--out", "<glb>", "turbofan_jet_engine.pipe"]),
        "sculta": ("https://github.com/wrong-nebula/sculta", "GPL-3.0-only", bin_size_mb if engine_name == "sculta" else 4.5, ["eval", "--scene", "--out", "<glb>", "turbofan_jet_engine.pipe"]),
        "blender": ("https://www.blender.org/", "GPL-3.0-or-later", 1100.0, ["-b", "--factory-startup", "--python", "turbofan_bpy.py", "--", "--repeat", "1" if exec_mode == "cold_cli" else str(repeat)]),
    }
    uref, spdx, inst_mb, flags = upstreams[engine_name]

    warm_med = warm_stats["median"]
    result: dict[str, Any] = {
        "schema_version": "1.0",
        "round_id": "2026-R1",
        "publication_state": publication_state,
        "spec_id": SPEC_ID,
        "spec_subtrack": subtrack,
        "spec_version": "1.0.0",
        "harness_version": HARNESS_VERSION,
        "harness_commit": commit_sha,
        "engine": {
            "name": engine_name,
            "variant": variant,
            "version": ver,
            "latest_upstream_version": ver,
            "commit": bob_commit if engine_name == "bob" else None,
            "upstream_ref": uref,
            "release_date_utc": bob_release_date if engine_name == "bob" else None,
            "spdx": spdx,
            "codec_license_flags": [],
            "adapter_author": "maintainer",
            "flags": flags,
            "daemon_used": exec_mode == "warm_batch",
            "lockfile_sha256": None,
            "image_digest": None,
        },
        "run": {
            "timestamp_utc": utc_now_iso(),
            "tier_id": tier_id,
            "provenance": provenance,
            "telemetry_mode": "bare_metal_sensors",
            "encode_profile_id": None,
            "mutation_seed_sha256": hashlib.sha256(PIPE_FILE.read_bytes()).hexdigest(),
            "network_isolated": network_isolated,
            "instance_count": 1,
            "env": env,
        },
        "timings": {
            "install_s": 0.0,
            "build_s": 0.0,
            "cold_render_s": cold_stats,
            "canonical_encode_s": None,
            "cold_total_s": cold_stats,
            "warm_iter_s": warm_stats,
            "render_only_s": warm_stats,
            "steady_slope": slope,
        },
        "resources": {
            "peak_rss_mb": round(peak_rss, 2),
            "peak_vram_mb": None,
            "install_size_mb": inst_mb,
            "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_med, float(repeat)),
        },
        "parity": {
            "passed": parity_passed,
            "all_timed_runs_gated": all_timed_gated,
            "frame_coverage": f"{parts_total} sub-assemblies x {repeat} builds + 3x1 short (gated {gated_builds}/{expected_builds} timed builds)",
            "determinism": det_obj,
            "max_dup_run": None,
            "metrics": parity_metrics,
            "output_sha256": out_sha,
            "strip_sha256": strip_sha,
            "strip_url": strip_url,
        },
        "track_ext": {
            "track2_cad": {
                "execution_mode": exec_mode,
                "parts_total": parts_total,
                "parts_watertight": parts_wt,
                "geomean_ms": _geomean_ms(valid_warm_build_durs) if valid_warm_build_durs else round((warm_med / repeat) * 1000.0, 2),
                "max_hausdorff_diag_pct": max_hausdorff,
            },
            "track3_3d": None,
            "track4_encode": None,
        },
        "outcome": {
            "status": overall_status,
            "thermal_throttled": None,
            "max_canary_drift_pct": max_drift,
            "max_cpu_steal_pct": None,
            "ambient_load_1m": round(float(os.getloadavg()[0]), 2),
            "failure_reason": failure_reason,
        },
    }

    out_path = validate_and_write_result(result, REPO_ROOT / "results")
    print(f"  -> {engine_name} ({exec_mode}): status={overall_status} warm={warm_med:.3f}s ({(warm_med/repeat)*1000:.1f} ms/engine) wt={parts_wt}/{parts_total} haus99={max_hausdorff:.3f}% -> {out_path.name}", flush=True)
    return out_path, out_glb


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", nargs="+", default=["bob", "sculta", "blender-cold", "blender-warm"])
    ap.add_argument("--bob-bin", default="bob")
    ap.add_argument("--sculta-bin", default="sculta")
    ap.add_argument("--blender-bin", default="blender")
    ap.add_argument("--repeat", type=int, default=10)
    ap.add_argument("--tier", required=True)
    ap.add_argument("--strip-dir", required=True)
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--ref-glb", type=Path, default=None)
    ap.add_argument("--bob-commit", default=None)
    ap.add_argument("--bob-variant", default=None)
    ap.add_argument("--bob-upstream-ref", default=None)
    ap.add_argument("--bob-release-date", default=None)
    ap.add_argument("--publication-state", default="draft", choices=["draft", "published", "disputed"])
    ap.add_argument("--provenance", default="community-submitted", choices=["maintainer-run", "community-submitted"])
    ap.add_argument("--network-isolated", action="store_true")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=args.allow_dirty)
    env = collect_allowlisted_env(gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, tenancy="local")
    strip_dir = Path(args.strip_dir)
    ref_glb: Path | None = args.ref_glb

    for item in args.engines:
        if item == "bob":
            _, glb = run_engine_bench(engine_name="bob", bin_path=args.bob_bin, exec_mode="cold_cli", repeat=args.repeat, tier_id=args.tier, blender_bin=args.blender_bin, strip_dir=strip_dir, ref_glb=ref_glb, gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, commit_sha=commit_sha, env=env, bob_commit=args.bob_commit, bob_variant=args.bob_variant, bob_upstream_ref=args.bob_upstream_ref, bob_release_date=args.bob_release_date, publication_state=args.publication_state, provenance=args.provenance, network_isolated=args.network_isolated)
            if ref_glb is None and glb is not None:
                ref_glb = glb
        elif item == "sculta":
            _, glb = run_engine_bench(engine_name="sculta", bin_path=args.sculta_bin, exec_mode="cold_cli", repeat=args.repeat, tier_id=args.tier, blender_bin=args.blender_bin, strip_dir=strip_dir, ref_glb=ref_glb, gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, commit_sha=commit_sha, env=env, publication_state=args.publication_state, provenance=args.provenance, network_isolated=args.network_isolated)
            if ref_glb is None and glb is not None:
                ref_glb = glb
        elif item == "blender-cold":
            _, glb = run_engine_bench(engine_name="blender", bin_path=args.blender_bin, exec_mode="cold_cli", repeat=args.repeat, tier_id=args.tier, blender_bin=args.blender_bin, strip_dir=strip_dir, ref_glb=ref_glb, gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, commit_sha=commit_sha, env=env, publication_state=args.publication_state, provenance=args.provenance, network_isolated=args.network_isolated)
            if ref_glb is None and glb is not None:
                ref_glb = glb
        elif item == "blender-warm":
            run_engine_bench(engine_name="blender", bin_path=args.blender_bin, exec_mode="warm_batch", repeat=args.repeat, tier_id=args.tier, blender_bin=args.blender_bin, strip_dir=strip_dir, ref_glb=ref_glb, gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, commit_sha=commit_sha, env=env, publication_state=args.publication_state, provenance=args.provenance, network_isolated=args.network_isolated)
    return 0


if __name__ == "__main__":
    import os
    raise SystemExit(main())
