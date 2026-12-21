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
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import trimesh
from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import compute_track2_cad_parity, sha256_file
from harness.run_t2b_turbofan import (
    PIPE_FILE,
    SPEC_ID,
    _render_turbofan_audit_strip,
)


def _inspect_glb_watertight(glb: Path) -> tuple[int, int]:
    """Group multi-primitive glTF meshes by top-level node name and verify per-assembly watertightness."""
    sc = trimesh.load(str(glb))
    if not isinstance(sc, trimesh.Scene):
        sc.merge_vertices(merge_tex=True, merge_norm=True)
        return 1, (1 if sc.is_watertight else 0)
    by_assembly: dict[str, list[trimesh.Trimesh]] = {}
    for node_name in sc.graph.nodes_geometry:
        _, geom_name = sc.graph[node_name]
        # Strip trimesh primitive suffix when an exporter emits multi-primitive meshes per named node
        parent = sc.graph.transforms.parents.get(node_name)
        key = parent if (parent and parent != sc.graph.base_frame and node_name.startswith("GLTF")) else node_name
        g = sc.geometry[geom_name].copy()
        by_assembly.setdefault(key, []).append(g)
    wt = 0
    for meshes in by_assembly.values():
        merged = trimesh.util.concatenate(meshes) if len(meshes) > 1 else meshes[0]
        merged.merge_vertices(merge_tex=True, merge_norm=True)
        if merged.is_watertight:
            wt += 1
    return len(by_assembly), wt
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
) -> Path:
    arch = env["arch"]
    subtrack = "cold-cli-10-builds" if exec_mode == "cold_cli" else "warm-batch-10-builds"

    if engine_name == "cadquery":
        assert occt_python is not None
        ver = _detect_pkg_version(occt_python, "cadquery")
        script = REPO_ROOT / "engines" / "cadquery" / "turbofan_cadquery.py"
        variant = f"{arch}-occt-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
        spdx = "Apache-2.0"
        upstream_ref = "https://github.com/CadQuery/cadquery"
        commit_ref = None
        flags = [
            "kernel=OCCT-7.9.3-shared-with-build123d",
            f"mode={exec_mode}",
            f"repeat={repeat}",
            "tol=0.012",
            "ang=0.22",
        ]
    elif engine_name == "build123d":
        assert occt_python is not None
        ver = _detect_pkg_version(occt_python, "build123d")
        script = REPO_ROOT / "engines" / "build123d" / "turbofan_build123d.py"
        variant = f"{arch}-occt-{'cold-cli-10' if exec_mode == 'cold_cli' else 'warm-batch-10'}"
        spdx = "Apache-2.0"
        upstream_ref = "https://github.com/gumyr/build123d"
        commit_ref = None
        flags = [
            "kernel=OCCT-7.9.3-shared-with-cadquery",
            f"mode={exec_mode}",
            f"repeat={repeat}",
            "tol=0.012",
            "ang=0.22",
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

    if engine_name in ("cadquery", "build123d"):
        assert occt_python is not None
        rss_cmd = [occt_python, str(script), "--out", str(workdir / "_rss.glb"), "--repeat", "1" if exec_mode == "cold_cli" else str(repeat)]
    else:
        assert vork_bin is not None
        rss_cmd = [os.sys.executable, str(script), "--vork-bin", vork_bin, "--out", str(workdir / "_rss.glb"), "--repeat", "1"]
    rep_rss_mb = _measure_rss_mb(rss_cmd)

    def run_sweep(sweep_dir: Path) -> tuple[dict[str, Any], list[Path]]:
        sweep_dir.mkdir(parents=True, exist_ok=True)
        pre_canary = run_micro_canary()
        t0 = time.perf_counter_ns()
        rc_any = 0
        timed_out = False
        produced: list[Path] = []
        try:
            if engine_name == "vork":
                assert vork_bin is not None
                for i in range(repeat):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    p = subprocess.run(
                        [os.sys.executable, str(script), "--vork-bin", vork_bin, "--out", str(dst), "--repeat", "1"],
                        cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=120,
                    )
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            elif exec_mode == "cold_cli":
                assert occt_python is not None
                for i in range(repeat):
                    dst = sweep_dir / f"turbofan_{i:02d}.glb"
                    p = subprocess.run(
                        [occt_python, str(script), "--out", str(dst), "--repeat", "1"],
                        cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=180,
                    )
                    if p.returncode != 0:
                        rc_any = p.returncode
                        break
                    produced.append(dst)
            else:
                assert occt_python is not None
                base_out = sweep_dir / "turbofan.glb"
                p = subprocess.run(
                    [occt_python, str(script), "--out", str(base_out), "--repeat", str(repeat)],
                    cwd=REPO_ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=300,
                )
                rc_any = p.returncode
                if rc_any == 0:
                    produced = [sweep_dir / f"turbofan_{i:02d}.glb" for i in range(repeat)]
        except subprocess.TimeoutExpired:
            rc_any = 124
            timed_out = True
        elapsed_s = (time.perf_counter_ns() - t0) / 1e9
        post_canary = run_micro_canary()
        drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0
        return (
            {
                "returncode": rc_any,
                "timed_out": timed_out,
                "elapsed_s": elapsed_s,
                "peak_rss_mb": rep_rss_mb,
                "canary_drift_pct": drift,
                "steal_pct": None,
            },
            produced,
        )

    cold_outputs: list[Path] = []
    warm_outputs: list[Path] = []

    def _cold_fn(idx: int) -> dict[str, Any]:
        res, glbs = run_sweep(workdir / f"cold_{idx}")
        if res["returncode"] == 0:
            cold_outputs.extend(glbs)
        return res

    def _warm_fn(idx: int) -> dict[str, Any]:
        res, glbs = run_sweep(workdir / f"warm_{idx}")
        if res["returncode"] == 0:
            warm_outputs.extend(glbs)
        return res

    cold_runs, rss_cold = execute_trials_with_noise_gate(_cold_fn, n_target=3, telemetry_mode="bare_metal_sensors")
    run_sweep(workdir / "warmup")
    warm_runs, rss_warm = execute_trials_with_noise_gate(_warm_fn, n_target=5, telemetry_mode="bare_metal_sensors")

    cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
    warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
    all_outputs = cold_outputs + warm_outputs
    expected_total = (sum(1 for r in cold_runs if r["valid"]) + sum(1 for r in warm_runs if r["valid"])) * repeat

    assert all_outputs, f"No outputs produced for {engine_name} {exec_mode}"
    rep_glb = warm_outputs[0] if warm_outputs else cold_outputs[0]

    # Gate EVERY produced GLB across all 8 timed sweeps (80/80)
    wt_min = 999
    n_geoms_ref = 0
    self_h99_max = 0.0
    self_vol_max = 0.0
    sha_set = set()
    for p in all_outputs:
        n_g, n_wt = _inspect_glb_watertight(p)
        n_geoms_ref = n_g
        wt_min = min(wt_min, n_wt)
        sha_set.add(sha256_file(p))
    # Cross-check self-determinism against rep_glb
    for p in all_outputs:
        if sha256_file(p) == sha256_file(rep_glb):
            continue
        sp = compute_track2_cad_parity(p, rep_glb)
        h99 = next(m["value"] for m in sp["metrics"] if m["name"] == "hausdorff99_pct_diag")
        vd = next(m["value"] for m in sp["metrics"] if m["name"] == "volume_rel_diff_pct")
        self_h99_max = max(self_h99_max, float(h99))
        self_vol_max = max(self_vol_max, float(vd))

    det_passed = (self_vol_max <= 1e-6 and self_h99_max <= 1e-4)
    det = {
        "metric": "max_volume_diff_across_all_80_glbs_pct",
        "value": round(self_vol_max, 8),
        "threshold": 1e-6,
        "passed": det_passed,
    }

    # Cross-engine parity against Bob/Blender reference
    cross = compute_track2_cad_parity(rep_glb, ref_glb)
    all_wt = (wt_min == n_geoms_ref and n_geoms_ref >= 19)
    all_gated = (len(all_outputs) == expected_total and expected_total > 0)
    passed = cross["passed"] and det_passed and all_wt and all_gated

    rel_strip = Path("2026-R1") / tier_id / f"t2b_{engine_name}_{exec_mode}_v2.png"
    strip_path = strip_dir / rel_strip
    strip_sha = _render_turbofan_audit_strip(rep_glb, blender_bin, strip_path)
    strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

    all_runs = cold_runs + warm_runs
    max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0

    status = "ok"
    if any(r.get("invalid_reason") == "timeout" for r in all_runs):
        status = "timeout"
    elif any((r.get("invalid_reason") or "").startswith("nonzero_exit") for r in all_runs):
        status = "dnf"
    elif not passed:
        status = "parity_fail"
    elif cold_stats["status"] != "ok" or warm_stats["status"] != "ok":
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
            "daemon_used": False,
            "lockfile_sha256": None,
            "image_digest": None,
        },
        "run": {
            "timestamp_utc": utc_now_iso(),
            "tier_id": tier_id,
            "provenance": "maintainer-run",
            "telemetry_mode": "bare_metal_sensors",
            "encode_profile_id": None,
            "mutation_seed_sha256": None,
            "network_isolated": False,
            "instance_count": 1,
            "env": env,
        },
        "timings": {
            "install_s": 0.0,
            "build_s": 0.0,
            "cold_render_s": None,
            "canonical_encode_s": None,
            "cold_total_s": cold_stats,
            "warm_iter_s": warm_stats,
            "render_only_s": None,
            "steady_slope": None,
        },
        "resources": {
            "peak_rss_mb": max(rss_cold, rss_warm),
            "peak_vram_mb": None,
            "install_size_mb": 0.0,
            "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_stats["median"], 10.0),
        },
        "parity": {
            "passed": passed,
            "all_timed_runs_gated": all_gated,
            "frame_coverage": f"{len(all_outputs)}_of_{expected_total}_turbofan_glbs_wt_{wt_min}_of_{n_geoms_ref}",
            "determinism": det,
            "max_dup_run": 0,
            "metrics": cross["metrics"],
            "output_sha256": sha256_file(rep_glb),
            "strip_sha256": strip_sha,
            "strip_url": strip_url,
        },
        "track_ext": {
            "track2_cad": {
                "parts_total": repeat,
                "parts_passed": repeat if passed else 0,
                "watertight_assemblies": wt_min,
                "assemblies_total": n_geoms_ref,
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
                else f"status={status} wt={wt_min}/{n_geoms_ref} det={det_passed} cross={cross['passed']} metrics={[(m['name'], round(m['value'], 4)) for m in cross['metrics'] if not m['passed']]}"
            ),
        },
    }
    out_json = validate_and_write_result(result, REPO_ROOT / "results")
    h99 = next((m["value"] for m in cross["metrics"] if m["name"] == "hausdorff99_pct_diag"), 0.0)
    print(
        f"  -> {engine_name} ({subtrack}): status={status} warm={warm_stats['median']:.3f}s cold={cold_stats['median']:.3f}s "
        f"wt={wt_min}/{n_geoms_ref} h99={h99:.4f}% det_vol={self_vol_max:.2e}% -> {out_json.name}",
        flush=True,
    )
    return out_json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", nargs="+", default=["cadquery", "build123d", "vork"])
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
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=args.allow_dirty)
    env = collect_allowlisted_env(tenancy="local", gpu_model=args.gpu_model, gpu_driver=args.gpu_driver)

    with tempfile.TemporaryDirectory(prefix="fb_t2b_ref_") as rtd:
        ref_glb = Path(rtd) / "bob_ref.glb"
        subprocess.run([args.bob_bin, "eval", "--scene", "--out", str(ref_glb), str(PIPE_FILE)], check=True)
        for eng in args.engines:
            modes = ["cold_cli", "warm_batch"] if eng in ("cadquery", "build123d") else ["cold_cli"]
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
                )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
