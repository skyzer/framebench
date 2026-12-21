#!/usr/bin/env python3
"""Track 2B (t2-b-turbofan-cad-assembly) multi-engine CAD runner for CadQuery, build123d, and Vork.

Benchmarks 10 parametric builds -> welded watertight .glb of the 19-assembly CNC Aerospace
Turbofan Jet Engine Cutaway across:
  - cadquery (OCCT 7.9.3 B-Rep kernel — cold-cli-10-builds & warm-batch-10-builds)
  - build123d (OCCT 7.9.3 B-Rep kernel — cold-cli-10-builds & warm-batch-10-builds)
  - vork (Manifold CSG via `vork export --out` — cold-cli-10-builds)

Hardened invariants:
- Discloses shared OCCT kernel explicitly for CadQuery and build123d.
- Verifies EVERY produced .glb across all 8 timed sweeps (80/80 builds): 19/19 watertight,
  strict <= 1e-6% self-determinism, and cross-engine Hausdorff99 / Chamfer parity vs reference.
- Renders a 12-angle Cycles 4x3 audit strip directly from the exported .glb (_v2.png).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import struct
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import compute_track2_cad_parity, sha256_file
from harness.run_t2b_turbofan import (
    CANONICAL_REPEAT,
    PIPE_FILE,
    SPEC_ID,
    _cross_engine_topology_ok,
    _geomean_ms,
    _render_turbofan_audit_strip,
)


def _inspect_glb_watertight(glb: Path) -> tuple[int, int, int, dict[str, int]]:
    """Verify per-assembly watertightness and connected components across single- and multi-primitive glTF .glb exports."""
    sc = trimesh.load(str(glb))
    if not isinstance(sc, trimesh.Scene):
        m = sc.copy()
        m.merge_vertices(merge_tex=True, merge_norm=True)
        cc = len(m.split(only_watertight=False))
        return 1, (1 if m.is_watertight else 0), cc, {"mesh": cc}
    # Fast path: standard 1-primitive-per-assembly glTF (Bob, Sculta, Blender, CadQuery, build123d)
    if len(sc.geometry) <= 64:
        wt = 0
        total_cc = 0
        per_part_cc: dict[str, int] = {}
        for name, g in sc.geometry.items():
            m = g.copy()
            m.merge_vertices(merge_tex=True, merge_norm=True)
            if m.is_watertight:
                wt += 1
            cc = len(m.split(only_watertight=False))
            per_part_cc[str(name)] = cc
            total_cc += cc
        return len(sc.geometry), wt, total_cc, per_part_cc

    # Multi-primitive glTF path (e.g., Vork exports each mesh node as N primitives sharing one mesh index)
    raw = glb.read_bytes()
    json_len = struct.unpack_from("<I", raw, 12)[0]
    gltf = json.loads(raw[20 : 20 + json_len].decode("utf-8"))
    bin_off = 20 + json_len
    bin_len = struct.unpack_from("<I", raw, bin_off)[0]
    bin_data = raw[bin_off + 8 : bin_off + 8 + bin_len]

    def _read_accessor(acc_idx: int) -> np.ndarray:
        acc = gltf["accessors"][acc_idx]
        bv = gltf["bufferViews"][acc["bufferView"]]
        off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        cnt = int(acc["count"])
        comp_map = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
        type_map = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
        dt = comp_map[int(acc["componentType"])]
        nc = type_map[acc["type"]]
        stride = bv.get("byteStride")
        if stride and stride != np.dtype(dt).itemsize * nc:
            arr = np.frombuffer(bin_data, dtype=np.uint8, offset=off, count=cnt * stride).reshape(cnt, stride)
            return np.frombuffer(arr[:, : np.dtype(dt).itemsize * nc].tobytes(), dtype=dt).reshape(cnt, nc) if nc > 1 else np.frombuffer(arr[:, : np.dtype(dt).itemsize].tobytes(), dtype=dt)
        flat = np.frombuffer(bin_data, dtype=dt, offset=off, count=cnt * nc)
        return flat.reshape(cnt, nc) if nc > 1 else flat

    mesh_nodes = [n for n in gltf.get("nodes", []) if "mesh" in n]
    wt = 0
    total_cc = 0
    per_part_cc = {}
    for node in mesh_nodes:
        mesh_def = gltf["meshes"][node["mesh"]]
        v_list, f_list = [], []
        v_base = 0
        for prim in mesh_def.get("primitives", []):
            pos = _read_accessor(prim["attributes"]["POSITION"]).astype(np.float64)
            if "indices" in prim:
                idx = _read_accessor(prim["indices"]).astype(np.int64).reshape(-1, 3)
            else:
                idx = np.arange(len(pos), dtype=np.int64).reshape(-1, 3)
            v_list.append(pos)
            f_list.append(idx + v_base)
            v_base += len(pos)
        if not v_list:
            continue
        m = trimesh.Trimesh(vertices=np.vstack(v_list), faces=np.vstack(f_list), process=False)
        m.merge_vertices(merge_tex=True, merge_norm=True)
        if m.is_watertight:
            wt += 1
        cc = len(m.split(only_watertight=False))
        per_part_cc[str(node.get("name", f"node_{node['mesh']}"))] = cc
        total_cc += cc
    return len(mesh_nodes), wt, total_cc, per_part_cc
from harness.runner import (
    HARNESS_VERSION,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_micro_canary,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _measure_rss_mb(cmd: list[str]) -> float:
    try:
        flag = "-l" if os.uname().sysname == "Darwin" else "-v"
        tp = subprocess.run(["/usr/bin/time", flag, *cmd], cwd=REPO_ROOT, capture_output=True, text=True, timeout=180)
        for line in tp.stderr.splitlines():
            if "maximum resident set size" in line.lower():
                nums = [int(tok) for tok in line.replace(":", " ").split() if tok.isdigit()]
                if nums:
                    val = nums[0]
                    return round(val / (1024 * 1024) if os.uname().sysname == "Darwin" else val / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def _detect_pkg_version(py_bin: str, pkg: str) -> str:
    out = subprocess.check_output(
        [py_bin, "-c", f"import importlib.metadata as m; print(m.version({pkg!r}))"], text=True
    ).strip()
    return out


def _detect_occt_version(py_bin: str) -> tuple[str, str]:
    """Return (version, source) distinguishing live OCP Standard_Version from Python package metadata."""
    code = (
        "import importlib.metadata as m\n"
        "try:\n"
        "    from OCP.Standard import Standard_Version\n"
        "    print('Standard_Version|' + Standard_Version.String_s())\n"
        "except Exception:\n"
        "    for p in ('cadquery-ocp', 'ocp'):\n"
        "        try:\n"
        "            print(f'pkg:{p}|' + m.version(p)); break\n"
        "        except Exception:\n"
        "            pass\n"
    )
    out = subprocess.check_output([py_bin, "-c", code], text=True).strip()
    if "|" in out:
        src, ver = out.split("|", 1)
        return ver.strip() or "unknown", src.strip()
    return out or "unknown", "unknown"


def _read_adapter_tessellation(script: Path) -> tuple[float, float]:
    import ast
    tree = ast.parse(script.read_text(encoding="utf-8"))
    vals: dict[str, float] = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in ("TESSELLATION_TOL", "TESSELLATION_ANG") and isinstance(node.value, ast.Constant):
                vals[name] = float(node.value.value)
    if "TESSELLATION_TOL" not in vals or "TESSELLATION_ANG" not in vals:
        raise RuntimeError(f"Missing TESSELLATION_TOL/TESSELLATION_ANG constants in {script}")
    return vals["TESSELLATION_TOL"], vals["TESSELLATION_ANG"]


def _detect_vork_version(vork_bin: str) -> str:
    out = subprocess.check_output([vork_bin, "--version"], text=True).strip()
    return out.split()[1] if len(out.split()) >= 2 else "0.9.4"


def run_cad_engine(
    *,
    engine_name: str,
    exec_mode: str,
    repeat: int,
    occt_python: str | None,
    vork_bin: str | None,
    blender_bin: str,
    ref_glb: Path,
    tier_id: str,
    strip_dir: Path,
    strip_base_url: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    commit_sha: str,
    env: dict[str, Any],
    network_isolated: bool = False,
) -> Path:
    if repeat != CANONICAL_REPEAT:
        raise ValueError(
            f"T2-B canonical subtracks ({exec_mode}) require repeat={CANONICAL_REPEAT}, got repeat={repeat}."
        )
    arch = env["arch"]
    subtrack = "cold-cli-10-builds" if exec_mode == "cold_cli" else "warm-batch-10-builds"

    if engine_name == "cadquery":
        assert occt_python is not None
        ver = _detect_pkg_version(occt_python, "cadquery")
        occt_ver, occt_src = _detect_occt_version(occt_python)
        script = REPO_ROOT / "engines" / "cadquery" / "turbofan_cadquery.py"
        tol, ang = _read_adapter_tessellation(script)
        variant = f"{arch}-occt-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
        spdx = "Apache-2.0"
        upstream_ref = "https://github.com/CadQuery/cadquery"
        commit_ref = None
        flags = [
            f"kernel=OCCT-{occt_ver}-shared-with-build123d",
            f"occt_source={occt_src}",
            f"mode={exec_mode}",
            f"repeat={repeat}",
            f"tol={tol}",
            f"ang={ang}",
        ]
    elif engine_name == "build123d":
        assert occt_python is not None
        ver = _detect_pkg_version(occt_python, "build123d")
        occt_ver, occt_src = _detect_occt_version(occt_python)
        script = REPO_ROOT / "engines" / "build123d" / "turbofan_build123d.py"
        tol, ang = _read_adapter_tessellation(script)
        variant = f"{arch}-occt-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
        spdx = "Apache-2.0"
        upstream_ref = "https://github.com/gumyr/build123d"
        commit_ref = None
        flags = [
            f"kernel=OCCT-{occt_ver}-shared-with-cadquery",
            f"occt_source={occt_src}",
            f"mode={exec_mode}",
            f"repeat={repeat}",
            f"tol={tol}",
            f"ang={ang}",
        ]
    elif engine_name == "vork":
        assert vork_bin is not None
        ver = _detect_vork_version(vork_bin)
        script = REPO_ROOT / "engines" / "vork" / "render_t2b.py"
        variant = f"{arch}-manifold-cold-cli-10"
        spdx = "Apache-2.0"
        upstream_ref = "https://github.com/voyager-so/vork/releases/tag/v0.9.4"
        commit_ref = "1d99468456932f1dae0527fef9a9ab9b1296135e"
        flags = [
            "kernel=Manifold-vork-export",
            "mode=cold_cli",
            f"repeat={repeat}",
            "--allow-loss=environment_lighting",
        ]
    else:
        raise ValueError(f"Unsupported engine_name: {engine_name}")

    workdir = Path(tempfile.mkdtemp(prefix=f"fb_t2b_{engine_name}_"))

    def run_sweep(sweep_dir: Path, n_builds: int = repeat) -> tuple[dict[str, Any], list[Path], list[float]]:
        sweep_dir.mkdir(parents=True, exist_ok=True)
        pre_canary = run_micro_canary()
        t0 = time.perf_counter_ns()
        rc_any = 0
        timed_out = False
        produced: list[Path] = []
        per_build_s: list[float] = []
        try:
            if engine_name == "vork":
                assert vork_bin is not None
                for i in range(n_builds):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    bt0 = time.perf_counter_ns()
                    p = subprocess.run(
                        [os.sys.executable, str(script), "--vork-bin", vork_bin, "--out", str(dst), "--repeat", "1"],
                        cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120,
                    )
                    per_build_s.append((time.perf_counter_ns() - bt0) / 1e9)
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            elif exec_mode == "cold_cli":
                assert occt_python is not None
                for i in range(n_builds):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    bt0 = time.perf_counter_ns()
                    p = subprocess.run(
                        [occt_python, str(script), "--out", str(dst), "--repeat", "1"],
                        cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180,
                    )
                    per_build_s.append((time.perf_counter_ns() - bt0) / 1e9)
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            else:
                assert occt_python is not None
                base_out = sweep_dir / ("turbofan_00.glb" if n_builds == 1 else "turbofan.glb")
                p = subprocess.run(
                    [occt_python, str(script), "--out", str(base_out), "--repeat", str(n_builds)],
                    cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300,
                )
                rc_any = p.returncode
                if rc_any == 0:
                    if n_builds == 1:
                        if base_out.exists():
                            produced = [base_out]
                    else:
                        produced = [sweep_dir / f"turbofan_{i:02d}.glb" for i in range(n_builds) if (sweep_dir / f"turbofan_{i:02d}.glb").exists()]
        except subprocess.TimeoutExpired:
            rc_any = 124
            timed_out = True
        elapsed_s = (time.perf_counter_ns() - t0) / 1e9
        if exec_mode == "warm_batch" and rc_any == 0 and n_builds > 0:
            per_build_s = [elapsed_s / float(n_builds)]
        post_canary = run_micro_canary()
        drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0
        return (
            {
                "returncode": rc_any,
                "timed_out": timed_out,
                "elapsed_s": elapsed_s,
                "peak_rss_mb": 0.0,
                "canary_drift_pct": drift,
                "steal_pct": None,
            },
            produced,
            per_build_s,
        )

    cold_by_idx: dict[int, list[Path]] = {}
    warm_by_idx: dict[int, list[Path]] = {}
    short_by_idx: dict[int, list[Path]] = {}
    warm_durs_by_idx: dict[int, list[float]] = {}

    def _cold_fn(idx: int) -> dict[str, Any]:
        res, glbs, _ = run_sweep(workdir / f"cold_{idx}", n_builds=repeat)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == repeat:
            cold_by_idx[idx] = glbs
        return res

    def _warm_fn(idx: int) -> dict[str, Any]:
        res, glbs, bdurs = run_sweep(workdir / f"warm_{idx}", n_builds=repeat)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == repeat:
            warm_by_idx[idx] = glbs
            warm_durs_by_idx[idx] = bdurs
        return res

    def _short_fn(idx: int) -> dict[str, Any]:
        res, glbs, _ = run_sweep(workdir / f"short_{idx}", n_builds=1)
        if res["returncode"] == 0 and not res["timed_out"] and len(glbs) == 1:
            short_by_idx[idx] = glbs
        return res

    # Execute cold trials FIRST before any RSS sample or warmup
    cold_runs, rss_cold = execute_trials_with_noise_gate(_cold_fn, n_target=3, telemetry_mode="bare_metal_sensors")
    fatal_fault = has_fatal_trial_fault(cold_runs)
    warm_runs: list[dict[str, Any]] = []
    short_runs: list[dict[str, Any]] = []
    rss_warm = 0.0
    rss_short = 0.0
    rep_rss_mb = 0.0
    if not fatal_fault:
        run_sweep(workdir / "warmup", n_builds=repeat)
        warm_runs, rss_warm = execute_trials_with_noise_gate(_warm_fn, n_target=5, telemetry_mode="bare_metal_sensors")
        fatal_fault = has_fatal_trial_fault(warm_runs)
    if not fatal_fault:
        short_runs, rss_short = execute_trials_with_noise_gate(_short_fn, n_target=3, telemetry_mode="bare_metal_sensors")
        fatal_fault = has_fatal_trial_fault(short_runs)
    if not fatal_fault:
        if engine_name in ("cadquery", "build123d"):
            assert occt_python is not None
            rss_cmd = [occt_python, str(script), "--out", str(workdir / "_rss.glb"), "--repeat", "1" if exec_mode == "cold_cli" else str(repeat)]
        else:
            assert vork_bin is not None
            rss_cmd = [os.sys.executable, str(script), "--vork-bin", vork_bin, "--out", str(workdir / "_rss.glb"), "--repeat", "1"]
        rep_rss_mb = _measure_rss_mb(rss_cmd)

    cold_outputs = [g for r in cold_runs if r["valid"] for g in cold_by_idx.get(r["run_idx"], [])]
    warm_outputs = [g for r in warm_runs if r["valid"] for g in warm_by_idx.get(r["run_idx"], [])]
    short_outputs = [g for r in short_runs if r["valid"] for g in short_by_idx.get(r["run_idx"], [])]
    warm_build_durs = [d for r in warm_runs if r["valid"] for d in warm_durs_by_idx.get(r["run_idx"], [])]
    all_outputs = cold_outputs + warm_outputs + short_outputs
    expected_total = (3 + 5) * repeat + 3

    cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
    warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
    short_stats = aggregate_timing_stats(short_runs, min_valid=3)
    from harness.runner import compute_steady_slope
    slope = compute_steady_slope(
        1,
        short_stats["median"],
        repeat,
        warm_stats["median"],
        status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
    )

    # Gate EVERY produced GLB across all timed sweeps (83/83 = 30 cold + 50 warm + 3 short) using UNROUNDED geometry metrics
    if all_outputs and not fatal_fault:
        rep_glb = warm_outputs[0] if warm_outputs else cold_outputs[0]
        rep_sha: str | None = sha256_file(rep_glb)
        n_geoms_ref, wt_min, rep_cc, rep_part_cc = _inspect_glb_watertight(rep_glb)
        all_hashes_equal = True
        self_h99_max = 0.0
        self_ch_max = 0.0
        self_vol_max = 0.0
        self_topo_ok = True
        for p in all_outputs:
            if sha256_file(p) == rep_sha:
                continue
            all_hashes_equal = False
            n_g, n_wt, p_cc, _ = _inspect_glb_watertight(p)
            wt_min = min(wt_min, n_wt)
            sp = compute_track2_cad_parity(p, rep_glb)
            self_h99_max = max(self_h99_max, float(sp["raw_hausdorff99_diag_pct"]))
            self_ch_max = max(self_ch_max, float(sp["raw_chamfer_diag_pct"]))
            self_vol_max = max(self_vol_max, float(sp["raw_volume_err_pct"]))
            if (
                sp["connected_components"] != sp["ref_connected_components"]
                or sp["euler_number"] != sp["ref_euler_number"]
                or p_cc != rep_cc
                or n_g != 19
            ):
                self_topo_ok = False

        if all_hashes_equal:
            det = {"metric": "sha256_exact", "value": 1.0, "threshold": 1.0, "passed": True}
        else:
            det = {
                "metric": "chamfer_diag_pct",
                "value": round(self_ch_max, 8),
                "threshold": 1e-6,
                "passed": bool(
                    self_topo_ok
                    and self_ch_max <= 1e-6
                    and self_h99_max <= 1e-6
                    and self_vol_max <= 1e-6
                ),
            }

        cross = compute_track2_cad_parity(rep_glb, ref_glb)
        ch_raw = float(cross["raw_chamfer_diag_pct"])
        h99_raw = float(cross["raw_hausdorff99_diag_pct"])
        ch_val = round(ch_raw, 4)
        h99_val = round(h99_raw, 4)
        ch_ok = ch_raw <= 1.0
        h99_ok = h99_raw <= 3.5
        cc_ok = _cross_engine_topology_ok(
            engine_name,
            int(cross["connected_components"]),
            int(cross["ref_connected_components"]),
            rep_part_cc,
        )
        all_wt = (wt_min == n_geoms_ref and n_geoms_ref == 19)
        all_gated = (len(all_outputs) == expected_total and expected_total > 0)
        passed = bool(all_wt and det["passed"] and ch_ok and h99_ok and cc_ok and all_gated)

        parity_metrics = [
            {"name": "parts_watertight", "value": float(wt_min), "threshold": 19.0, "passed": all_wt},
            {"name": "self_hausdorff99_diag_pct", "value": round(self_h99_max, 8), "threshold": 1e-6, "passed": self_h99_max <= 1e-6},
            {"name": "self_volume_err_pct", "value": round(self_vol_max, 8), "threshold": 1e-6, "passed": self_vol_max <= 1e-6},
            {"name": "connected_components", "value": float(cross["connected_components"]), "threshold": float(cross["ref_connected_components"]), "passed": cc_ok},
            {"name": "chamfer_diag_pct", "value": ch_val, "threshold": 1.0, "passed": ch_ok},
            {"name": "hausdorff99_diag_pct", "value": h99_val, "threshold": 3.5, "passed": h99_ok},
        ]

        rel_strip = Path("2026-R1") / tier_id / f"t2b_{engine_name}_{exec_mode}_v2.png"
        strip_path = strip_dir / rel_strip
        strip_sha: str | None = _render_turbofan_audit_strip(rep_glb, blender_bin, strip_path)
        strip_url: str | None = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
    else:
        rep_sha = None
        n_geoms_ref, wt_min = 19, 0
        det = {"metric": "chamfer_diag_pct", "value": 100.0, "threshold": 1e-6, "passed": False}
        ch_val, h99_val = 100.0, 100.0
        all_gated = False
        passed = False
        parity_metrics = []
        strip_sha = None
        strip_url = None

    all_runs = cold_runs + warm_runs + short_runs
    max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
    warm_med = float(warm_stats["median"])

    status = "ok"
    if fatal_fault:
        status = fatal_fault
    elif not passed:
        status = "parity_fail"
    elif not all_timing_stats_ok(cold_stats, warm_stats, short_stats, slope):
        status = "noisy_invalid"

    result = {
        "schema_version": "1.0",
        "round_id": "2026-R1",
        "publication_state": "draft",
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
            "commit": commit_ref,
            "upstream_ref": upstream_ref,
            "release_date_utc": None,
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
            "provenance": "maintainer-run",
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
            "peak_rss_mb": max(rss_cold, rss_warm, rss_short, rep_rss_mb),
            "peak_vram_mb": None,
            "install_size_mb": 0.0,
            "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_med, float(repeat)),
        },
        "parity": {
            "passed": passed,
            "all_timed_runs_gated": all_gated,
            "frame_coverage": f"{n_geoms_ref} sub-assemblies x {repeat} builds + 3x1 short (gated {len(all_outputs)}/{expected_total} timed builds)",
            "determinism": det,
            "max_dup_run": None,
            "metrics": parity_metrics,
            "output_sha256": rep_sha,
            "strip_sha256": strip_sha,
            "strip_url": strip_url,
        },
        "track_ext": {
            "track2_cad": {
                "execution_mode": exec_mode,
                "parts_total": n_geoms_ref,
                "parts_watertight": wt_min,
                "geomean_ms": _geomean_ms(warm_build_durs) if warm_build_durs else round((warm_med / repeat) * 1000.0, 2),
                "max_hausdorff_diag_pct": h99_val,
            },
            "track3_3d": None,
            "track4_encode": None,
        },
        "outcome": {
            "status": status,
            "thermal_throttled": None,
            "max_canary_drift_pct": round(max_drift, 4),
            "max_cpu_steal_pct": None,
            "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
            "failure_reason": (
                None
                if status == "ok"
                else f"status={status} wt={wt_min}/{n_geoms_ref} det={det['passed']} ch={ch_val} h99={h99_val}"
            ),
        },
    }
    out_json = validate_and_write_result(result, REPO_ROOT / "results")
    print(
        f"  -> {engine_name} ({subtrack}): status={status} warm={warm_med:.3f}s cold={cold_stats['median']:.3f}s "
        f"wt={wt_min}/{n_geoms_ref} ch={ch_val:.4f}% h99={h99_val:.4f}% -> {out_json.name}",
        flush=True,
    )
    return out_json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", nargs="+", default=["cadquery", "build123d", "vork"])
    ap.add_argument("--exec-modes", nargs="+", default=None, choices=["cold_cli", "warm_batch"])
    ap.add_argument("--occt-python", default=None)
    ap.add_argument("--vork-bin", default=None)
    ap.add_argument("--bob-bin", required=True)
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--tier", required=True)
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--repeat", type=int, default=10)
    ap.add_argument("--network-isolated", action="store_true")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=args.allow_dirty)
    env = collect_allowlisted_env(tenancy="local", gpu_model=args.gpu_model, gpu_driver=args.gpu_driver)

    with tempfile.TemporaryDirectory(prefix="fb_t2b_ref_") as rtd:
        ref_glb = Path(rtd) / "bob_ref.glb"
        subprocess.run([args.bob_bin, "eval", "--scene", "--out", str(ref_glb), str(PIPE_FILE)], check=True)
        for eng in args.engines:
            default_modes = ["cold_cli", "warm_batch"] if eng in ("cadquery", "build123d") else ["cold_cli"]
            modes = [m for m in default_modes if not args.exec_modes or m in args.exec_modes]
            for m in modes:
                run_cad_engine(
                    engine_name=eng,
                    exec_mode=m,
                    repeat=args.repeat,
                    occt_python=args.occt_python,
                    vork_bin=args.vork_bin,
                    blender_bin=args.blender_bin,
                    ref_glb=ref_glb,
                    tier_id=args.tier,
                    strip_dir=args.strip_dir,
                    strip_base_url=args.strip_base_url,
                    gpu_model=args.gpu_model,
                    gpu_driver=args.gpu_driver,
                    commit_sha=commit_sha,
                    env=env,
                    network_isolated=args.network_isolated,
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
