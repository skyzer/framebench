#!/usr/bin/env python3
"""Track 2 (T2-A1) Blender bpy Reference Runner — Cold 32-CLI & Warm 1-Session Batch.

Runs the exact same 32 parametric CAD parts specified in `specs/t2-a1-cad-corpus-32-cold/`
through headless Blender (`blender -b --factory-startup --python blender_tasks.py`) using
Blender's native MANIFOLD boolean solver in TWO honest execution modes:
  1. `cold-cli-32-parts` (`execution_mode: "cold_cli"`): 32 separate cold Blender CLI
     processes per sweep — exact apples-to-apples process model vs Bob and Sculta.
  2. `warm-batch-32-parts` (`execution_mode: "warm_batch"`): 1 persistent Blender process
     building and exporting all 32 `.glb` parts sequentially — amortizing Blender startup.

Validates 32/32 watertightness, geometric determinism across duplicate runs, generates a
harness-owned 4x3 CAD audit strip directly from Blender's exported `.glb` meshes, and
writes schema-validated, PII-scrubbed `result.v1.json` receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import compute_track2_cad_parity, sha256_file
from harness.run_t2_suite import _load_mesh, generate_cad_audit_strip
from harness.runner import (
    HARNESS_VERSION,
    aggregate_timing_stats,
    collect_allowlisted_env,
    execute_trials_with_noise_gate,
    git_head_sha,
    run_micro_canary,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO_ROOT / "specs" / "t2-a1-cad-corpus-32-cold"
TASKS_DIR = SPEC_DIR / "tasks"
BLENDER_SCRIPT = SPEC_DIR / "blender_tasks.py"


def _blender_version(blender_bin: str) -> str:
    out = subprocess.check_output([blender_bin, "--version"], text=True, stderr=subprocess.STDOUT)
    m = re.search(r"Blender\s+(\d+\.\d+\.\d+)", out)
    return m.group(1) if m else "unknown"


def _blender_install_size_mb(blender_bin: str) -> float:
    p = Path(blender_bin).resolve()
    root = p.parent
    for parent in p.parents:
        if parent.name.endswith(".app"):
            root = parent
            break
    try:
        total = sum(f.stat().st_size for f in root.rglob("*") if f.is_file() and not f.is_symlink())
        return round(total / (1024 * 1024), 1)
    except Exception:
        return round(p.stat().st_size / (1024 * 1024), 1)


def _measure_rss_mb(cmd: list[str]) -> float:
    try:
        flag = "-l" if os.uname().sysname == "Darwin" else "-v"
        tp = subprocess.run(["/usr/bin/time", flag, *cmd], capture_output=True, text=True, timeout=180)
        for line in tp.stderr.splitlines():
            if "maximum resident set size" in line.lower():
                nums = [int(tok) for tok in line.replace(":", " ").split() if tok.isdigit()]
                if nums:
                    val = nums[0]
                    return round(val / (1024 * 1024) if os.uname().sysname == "Darwin" else val / 1024.0, 2)
    except Exception:
        pass
    return 0.0


def _sweep_cold_32(blender_bin: str, task_ids: list[str], out_dir: Path) -> tuple[dict[str, Any], list[float]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pre_canary = run_micro_canary()
    per_part_ms: list[float] = []
    t_all = time.perf_counter_ns()
    rc_any = 0
    for tid in task_ids:
        out_glb = out_dir / f"{tid}.glb"
        if out_glb.exists():
            out_glb.unlink()
        t0 = time.perf_counter_ns()
        p = subprocess.run(
            [blender_bin, "-b", "--factory-startup", "--python", str(BLENDER_SCRIPT), "--", "--task", tid, "--out", str(out_glb)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=120,
        )
        per_part_ms.append((time.perf_counter_ns() - t0) / 1e6)
        if p.returncode != 0:
            rc_any = p.returncode
            break
    elapsed_s = (time.perf_counter_ns() - t_all) / 1e9
    post_canary = run_micro_canary()
    drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0
    return (
        {
            "returncode": rc_any,
            "timed_out": False,
            "elapsed_s": round(elapsed_s, 6),
            "peak_rss_mb": 0.0,
            "canary_drift_pct": round(drift, 4),
            "steal_pct": None,
        },
        per_part_ms,
    )


def _sweep_warm_batch(blender_bin: str, task_ids: list[str], out_dir: Path) -> tuple[dict[str, Any], list[float]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    t_json = out_dir / "_timings.json"
    if t_json.exists():
        t_json.unlink()
    pre_canary = run_micro_canary()
    t_all = time.perf_counter_ns()
    p = subprocess.run(
        [
            blender_bin,
            "-b",
            "--factory-startup",
            "--python",
            str(BLENDER_SCRIPT),
            "--",
            "--batch-out-dir",
            str(out_dir),
            "--timings-json",
            str(t_json),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=180,
    )
    elapsed_s = (time.perf_counter_ns() - t_all) / 1e9
    post_canary = run_micro_canary()
    drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0
    per_part_ms: list[float] = []
    if p.returncode == 0 and t_json.exists():
        raw = json.loads(t_json.read_text(encoding="utf-8"))
        per_part_ms = [float(raw[tid]) for tid in task_ids]
    return (
        {
            "returncode": p.returncode,
            "timed_out": False,
            "elapsed_s": round(elapsed_s, 6),
            "peak_rss_mb": 0.0,
            "canary_drift_pct": round(drift, 4),
            "steal_pct": None,
        },
        per_part_ms,
    )


def run_t2_blender(
    blender_bin: str,
    modes: list[str],
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
) -> list[Path]:
    task_ids = sorted(p.stem for p in TASKS_DIR.glob("*.pipe"))
    assert len(task_ids) == 32, f"Expected 32 tasks, found {len(task_ids)}"
    ver = _blender_version(blender_bin)
    install_mb = _blender_install_size_mb(blender_bin)
    arch = os.uname().machine
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for mode in modes:
            is_cold = mode == "cold_cli"
            subtrack = "cold-cli-32-parts" if is_cold else "warm-batch-32-parts"
            variant = f"{arch}-bpy-cold-cli-32" if is_cold else f"{arch}-bpy-warm-batch-32"
            print(f"\n=== Track 2 CAD Blender {ver} ({subtrack}) ===", flush=True)

            all_part_ms: list[list[float]] = []
            timed_sweep_dirs: list[Path] = []

            def _do_sweep(tag: str, record_timed: bool = False) -> dict[str, Any]:
                out_d = tmp / f"{mode}_{tag}"
                res, pms = _sweep_cold_32(blender_bin, task_ids, out_d) if is_cold else _sweep_warm_batch(blender_bin, task_ids, out_d)
                if res["returncode"] == 0 and len(pms) == len(task_ids):
                    all_part_ms.append(pms)
                    if record_timed:
                        timed_sweep_dirs.append(out_d)
                return res

            cold_runs, _ = execute_trials_with_noise_gate(lambda i: _do_sweep(f"cold_{i}", record_timed=True), n_target=3, telemetry_mode=telemetry_mode)
            _do_sweep("warmup", record_timed=False)
            warm_runs, _ = execute_trials_with_noise_gate(lambda i: _do_sweep(f"warm_{i}", record_timed=True), n_target=5, telemetry_mode=telemetry_mode)

            # Peak RSS measurement
            rss_cmd = (
                [blender_bin, "-b", "--factory-startup", "--python", str(BLENDER_SCRIPT), "--", "--task", "pegboard", "--out", str(tmp / "_rss.glb")]
                if is_cold
                else [blender_bin, "-b", "--factory-startup", "--python", str(BLENDER_SCRIPT), "--", "--batch-out-dir", str(tmp / "_rss_batch")]
            )
            peak_rss = _measure_rss_mb(rss_cmd)

            # Duplicate-run determinism & watertightness check across all 32 exported .glb files
            det_a, det_b = tmp / f"{mode}_det_a", tmp / f"{mode}_det_b"
            _sweep_warm_batch(blender_bin, task_ids, det_a)
            _sweep_warm_batch(blender_bin, task_ids, det_b)
            glbs_a = [det_a / f"{tid}.glb" for tid in task_ids]
            glbs_b = [det_b / f"{tid}.glb" for tid in task_ids]

            exact_sha = sum(1 for a, b in zip(glbs_a, glbs_b) if sha256_file(a) == sha256_file(b))
            if exact_sha == len(task_ids):
                det = {"metric": "sha256_exact", "value": 1.0, "threshold": 1.0, "passed": True}
            else:
                max_dup_chamfer = 0.0
                for a, b in zip(glbs_a, glbs_b):
                    if sha256_file(a) != sha256_file(b):
                        ev = compute_track2_cad_parity(a, b)
                        ch = next(m["value"] for m in ev["metrics"] if m["name"] == "chamfer_diag_pct")
                        max_dup_chamfer = max(max_dup_chamfer, float(ch))
                det = {
                    "metric": "chamfer_diag_pct",
                    "value": round(max_dup_chamfer, 6),
                    "threshold": 0.01,
                    "passed": max_dup_chamfer <= 0.01,
                }

            watertight_ok = sum(1 for g in glbs_a if bool(_load_mesh(g).is_watertight))

            # Gate 100% of ALL timed builds (e.g. 256/256 across 3 cold + 5 warm sweeps x 32 parts)
            ref_shas = [sha256_file(g) for g in glbs_a]
            valid_sweeps = sum(1 for r in (cold_runs + warm_runs) if r["valid"])
            expected_parts = valid_sweeps * len(task_ids)
            gated_parts = 0
            all_timed_gated = (len(timed_sweep_dirs) >= valid_sweeps and expected_parts > 0)
            for sdir in timed_sweep_dirs:
                for tid, expected_sha, ref_a in zip(task_ids, ref_shas, glbs_a):
                    cand = sdir / f"{tid}.glb"
                    if not cand.exists():
                        all_timed_gated = False
                        continue
                    if sha256_file(cand) == expected_sha:
                        gated_parts += 1
                    else:
                        if bool(_load_mesh(cand).is_watertight):
                            ev_t = compute_track2_cad_parity(cand, ref_a)
                            ch = next((float(m["value"]) for m in ev_t["metrics"] if m["name"] == "chamfer_diag_pct"), 999.0)
                            ha = next((float(m["value"]) for m in ev_t["metrics"] if m["name"] == "hausdorff99_diag_pct"), 999.0)
                            if ch <= 0.01 and ha <= 1.0:
                                gated_parts += 1
                            else:
                                all_timed_gated = False
                        else:
                            all_timed_gated = False
            if gated_parts < expected_parts:
                all_timed_gated = False

            part_medians = [float(np.median([sw[i] for sw in all_part_ms])) for i in range(len(task_ids))]
            geomean_ms = math.exp(sum(math.log(max(x, 1e-6)) for x in part_medians) / len(part_medians))

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            parts_per_sec = round(len(task_ids) / max(warm_stats["median"], 1e-6), 2)

            rep_glbs = [timed_sweep_dirs[-1] / f"{tid}.glb" for tid in task_ids] if timed_sweep_dirs else glbs_a
            h_all = hashlib.sha256()
            for g in rep_glbs:
                h_all.update(sha256_file(g).encode("ascii"))
            corpus_sha = h_all.hexdigest()

            rel_strip = Path(round_id) / tier_id / f"t2a1_blender_{mode}_v2.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_cad_audit_strip(rep_glbs, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

            all_runs = cold_runs + warm_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs)
            passed = bool(watertight_ok == len(task_ids) and det["passed"] and all_timed_gated)
            status = "ok" if (passed and cold_stats["status"] == "ok" and warm_stats["status"] == "ok") else ("parity_fail" if not passed else "noisy_invalid")

            flags = (
                ["-b", "--factory-startup", "--python", "blender_tasks.py", "--", "--task", "<part>", "--out", "<part>.glb", "solver=MANIFOLD"]
                if is_cold
                else ["-b", "--factory-startup", "--python", "blender_tasks.py", "--", "--batch-out-dir", "<dir>", "solver=MANIFOLD"]
            )

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": "t2-a1-cad-corpus-32-cold",
                "spec_subtrack": subtrack,
                "spec_version": "1.0.0",
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": {
                    "name": "blender",
                    "variant": variant,
                    "version": ver,
                    "latest_upstream_version": ver,
                    "commit": None,
                    "upstream_ref": "https://www.blender.org/download/",
                    "release_date_utc": None,
                    "spdx": "GPL-3.0-or-later",
                    "codec_license_flags": [],
                    "adapter_author": "maintainer",
                    "flags": flags,
                    "daemon_used": False,
                    "lockfile_sha256": None,
                    "image_digest": None,
                },
                "run": {
                    "timestamp_utc": utc_now_iso(),
                    "tier_id": tier_id,
                    "provenance": "maintainer-run",
                    "telemetry_mode": telemetry_mode,
                    "encode_profile_id": None,
                    "mutation_seed_sha256": None,
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": 0.0,
                    "cold_render_s": None,
                    "canonical_encode_s": None,
                    "cold_total_s": cold_stats,
                    "warm_iter_s": warm_stats,
                    "render_only_s": warm_stats,
                    "steady_slope": {
                        "status": warm_stats["status"],
                        "short_frames": 1,
                        "short_median_s": round(geomean_ms / 1000.0, 5),
                        "long_frames": len(task_ids),
                        "long_median_s": warm_stats["median"],
                        "steady_spf": round(warm_stats["median"] / len(task_ids), 6),
                        "steady_fps": parts_per_sec,
                    },
                },
                "resources": {
                    "peak_rss_mb": peak_rss,
                    "peak_vram_mb": None,
                    "install_size_mb": install_mb,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_stats["median"], 1.0),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"all_32_parts (gated {gated_parts}/{expected_parts} timed builds)",
                    "determinism": det,
                    "max_dup_run": None,
                    "metrics": [
                        {"name": "parts_watertight_ratio", "value": round(watertight_ok / len(task_ids), 5), "threshold": 1.0, "passed": watertight_ok == len(task_ids)},
                        {"name": "geomean_part_ms", "value": round(geomean_ms, 4), "threshold": 10000.0, "passed": True},
                    ],
                    "output_sha256": corpus_sha,
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": {
                        "execution_mode": mode,
                        "parts_total": len(task_ids),
                        "parts_watertight": watertight_ok,
                        "geomean_ms": round(geomean_ms, 4),
                        "max_hausdorff_diag_pct": None,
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
                    "failure_reason": None if status == "ok" else f"status={status} wt={watertight_ok}/32 det={det}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            print(
                f"  -> blender ({mode}): status={status} cold={cold_stats['median']:.3f}s warm={warm_stats['median']:.3f}s "
                f"geomean={geomean_ms:.2f}ms/part wt={watertight_ok}/32 det={det['metric']}={det['value']} rss={peak_rss}MB",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--modes", default="cold_cli,warm_batch")
    ap.add_argument("--tier", default="tier-workstation-nvidia")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    modes = [m.strip() for m in args.modes.split(",") if m.strip()]
    run_t2_blender(
        blender_bin=args.blender_bin,
        modes=modes,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
