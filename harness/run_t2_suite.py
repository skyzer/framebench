#!/usr/bin/env python3
"""Track 2 (T2-A1) 32-Part Cold Parametric CAD Corpus benchmark runner.

Runs 32 separate cold CLI invocations per sweep for Bob and/or Sculta (.pipe -> .glb),
verifies every output .glb for watertightness + topology + exact point-to-surface
Chamfer/Hausdorff99 parity against independent reference .glb meshes, renders a
harness-owned 4x3 CAD audit contact sheet directly from the exported .glb files, and
emits schema-validated, PII-scrubbed result.v1.json receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np
import trimesh
from PIL import Image, ImageDraw

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import compute_track2_cad_parity, sha256_file
from harness.runner import (
    HARNESS_VERSION,
    aggregate_timing_stats,
    collect_allowlisted_env,
    execute_trials_with_noise_gate,
    git_head_sha,
    run_micro_canary,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
TASKS_DIR = REPO_ROOT / "specs" / "t2-a1-cad-corpus-32-cold" / "tasks"


def _load_mesh(glb: Path) -> trimesh.Trimesh:
    loaded = trimesh.load(str(glb), force="mesh")
    mesh = trimesh.util.concatenate(tuple(loaded.dump())) if isinstance(loaded, trimesh.Scene) else loaded
    mesh.merge_vertices(merge_tex=True, merge_norm=True)
    return mesh


def render_cad_tile(glb: Path, width: int = 320, height: int = 180) -> Image.Image:
    """Headless painter-shaded isometric thumbnail rendered directly from exported .glb."""
    ss = 2
    W, H = width * ss, height * ss
    im = Image.new("RGB", (W, H), (244, 246, 250))
    draw = ImageDraw.Draw(im)

    mesh = _load_mesh(glb)
    verts = np.asarray(mesh.vertices, dtype=np.float64)
    faces = np.asarray(mesh.faces, dtype=np.int64)
    if len(faces) == 0:
        return im.resize((width, height), Image.Resampling.LANCZOS)

    # Normalize & rotate to isometric view (yaw 38 deg, pitch 28 deg)
    center = 0.5 * (verts.min(axis=0) + verts.max(axis=0))
    verts = verts - center
    scale = max(float(np.linalg.norm(verts.max(axis=0) - verts.min(axis=0))), 1e-6)
    verts = verts / scale

    yaw, pitch = math.radians(38.0), math.radians(28.0)
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    rz = np.array([[cy, -sy, 0.0], [sy, cy, 0.0], [0.0, 0.0, 1.0]])
    rx = np.array([[1.0, 0.0, 0.0], [0.0, cp, -sp], [0.0, sp, cp]])
    rot = rx @ rz
    rv = verts @ rot.T

    # Compute face normals and painter depth order (back-to-front)
    v0, v1, v2 = rv[faces[:, 0]], rv[faces[:, 1]], rv[faces[:, 2]]
    fn = np.cross(v1 - v0, v2 - v0)
    fn_norm = np.linalg.norm(fn, axis=1, keepdims=True)
    fn = fn / np.maximum(fn_norm, 1e-9)
    depth = (v0[:, 2] + v1[:, 2] + v2[:, 2]) / 3.0
    order = np.argsort(depth)

    # Cap max rendered faces for extreme high-poly subdiv parts without losing silhouette
    if len(order) > 12000:
        step = max(1, len(order) // 12000)
        order = order[::step]

    light = np.array([0.45, 0.65, 0.61])
    light = light / np.linalg.norm(light)
    fill_l = np.array([-0.6, -0.25, 0.75])
    fill_l = fill_l / np.linalg.norm(fill_l)

    s_px = min(W, H) * 0.78
    cx, cy_px = W * 0.5, H * 0.52
    px = cx + rv[:, 0] * s_px
    py = cy_px - rv[:, 1] * s_px

    for fi in order:
        n = fn[fi]
        if n[2] < -0.15:
            continue
        ndotl = max(0.0, float(np.dot(n, light)))
        ndotf = max(0.0, float(np.dot(n, fill_l)))
        shade = 0.24 + 0.64 * ndotl + 0.18 * ndotf
        # Brushed steel-slate CAD material tint
        r = int(min(255, max(0, 74 * shade + 115 * ndotl * 0.5)))
        g = int(min(255, max(0, 88 * shade + 125 * ndotl * 0.5)))
        b = int(min(255, max(0, 108 * shade + 135 * ndotl * 0.5)))
        i0, i1, i2 = faces[fi]
        draw.polygon([(px[i0], py[i0]), (px[i1], py[i1]), (px[i2], py[i2])], fill=(r, g, b))

    return im.resize((width, height), Image.Resampling.LANCZOS)


def generate_cad_audit_strip(glbs: list[Path], out_png: Path, cols: int = 4, rows: int = 3) -> str:
    """Render a 4x3 CAD audit contact sheet directly from 12 evenly spaced exported .glb meshes."""
    tile_w, tile_h = 320, 180
    canvas = Image.new("RGB", (cols * tile_w, rows * tile_h), (236, 240, 246))
    count = cols * rows
    picks = [glbs[min(len(glbs) - 1, round(i * (len(glbs) - 1) / max(count - 1, 1)))] for i in range(count)]
    for k, glb in enumerate(picks):
        tile = render_cad_tile(glb, tile_w, tile_h)
        r, c = divmod(k, cols)
        canvas.paste(tile, (c * tile_w, r * tile_h))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png, "PNG", optimize=True)
    return sha256_file(out_png)


def _sweep_32_cold(engine_bin: str, pipes: list[Path], out_dir: Path) -> tuple[dict[str, Any], list[float]]:
    """Run 32 separate cold CLI processes sequentially under harness clock."""
    out_dir.mkdir(parents=True, exist_ok=True)
    pre_canary = run_micro_canary()
    per_part_ms: list[float] = []
    peak_rss_mb = 0.0
    t_all = time.perf_counter_ns()
    rc_any = 0
    for pipe in pipes:
        out_glb = out_dir / f"{pipe.stem}.glb"
        if out_glb.exists():
            out_glb.unlink()
        t0 = time.perf_counter_ns()
        p = subprocess.run(
            [engine_bin, "eval", "--out", str(out_glb), str(pipe)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        per_part_ms.append((time.perf_counter_ns() - t0) / 1e6)
        if p.returncode != 0:
            rc_any = p.returncode
            break
    elapsed_s = (time.perf_counter_ns() - t_all) / 1e9
    post_canary = run_micro_canary()
    drift = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0

    # Measure representative peak RSS via /usr/bin/time on the heaviest part (subdiv_mug / pegboard)
    heavy = next((p for p in pipes if p.stem in ("subdiv_mug", "pegboard", "gear_blank")), pipes[0])
    try:
        flag = "-l" if os.uname().sysname == "Darwin" else "-v"
        tp = subprocess.run(
            ["/usr/bin/time", flag, engine_bin, "eval", "--out", str(out_dir / "_rss.glb"), str(heavy)],
            capture_output=True,
            text=True,
        )
        for line in tp.stderr.splitlines():
            if "maximum resident set size" in line.lower():
                nums = [int(tok) for tok in line.replace(":", " ").split() if tok.isdigit()]
                if nums:
                    # macOS reports bytes, Linux reports KiB
                    val = nums[0]
                    peak_rss_mb = round(val / (1024 * 1024) if os.uname().sysname == "Darwin" else val / 1024.0, 2)
                    break
    except Exception:
        peak_rss_mb = 0.0

    return (
        {
            "returncode": rc_any,
            "timed_out": False,
            "elapsed_s": round(elapsed_s, 6),
            "peak_rss_mb": peak_rss_mb,
            "canary_drift_pct": round(drift, 4),
            "steal_pct": None,
        },
        per_part_ms,
    )


def _engine_info(
    name: str,
    bin_path: str,
    *,
    bob_commit: str | None = None,
    bob_variant: str | None = None,
    bob_upstream_ref: str | None = None,
    bob_release_date: str | None = None,
) -> dict[str, Any]:
    try:
        ver_out = subprocess.check_output([bin_path, "--version"], text=True, stderr=subprocess.STDOUT).strip()
    except subprocess.CalledProcessError:
        ver_out = subprocess.check_output([bin_path, "version"], text=True, stderr=subprocess.STDOUT).strip()
    ver = ver_out.split()[-1].lstrip("v")
    size_mb = round(Path(bin_path).stat().st_size / (1024 * 1024), 2)
    if name == "bob":
        return {
            "meta": {
                "name": "bob",
                "variant": bob_variant or f"{os.uname().machine}-cold-cli-32",
                "version": ver,
                "latest_upstream_version": ver,
                "commit": bob_commit,
                "upstream_ref": bob_upstream_ref or "https://github.com/Bndrwe/bob/releases/tag/v1.0",
                "release_date_utc": bob_release_date,
                "spdx": "MIT",
                "codec_license_flags": [],
                "adapter_author": "maintainer",
                "flags": ["eval", "--out", "<part>.glb", "<part>.pipe"],
                "daemon_used": False,
                "lockfile_sha256": None,
                "image_digest": None,
            },
            "install_size_mb": size_mb,
        }
    return {
        "meta": {
            "name": "sculta",
            "variant": f"{os.uname().machine}-cold-cli-32",
            "version": ver,
            "latest_upstream_version": ver,
            "commit": None,
            "upstream_ref": "https://github.com/wrong-nebula/sculta/releases/tag/v0.4.7",
            "release_date_utc": None,
            "spdx": "GPL-3.0-only",
            "codec_license_flags": [],
            "adapter_author": "maintainer",
            "flags": ["eval", "--out", "<part>.glb", "<part>.pipe"],
            "daemon_used": False,
            "lockfile_sha256": None,
            "image_digest": None,
        },
        "install_size_mb": size_mb,
    }


def run_t2_suite(
    engines: dict[str, str],
    ref_dir: Path | None,
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
    bob_commit: str | None = None,
    bob_variant: str | None = None,
    bob_upstream_ref: str | None = None,
    bob_release_date: str | None = None,
) -> list[Path]:
    pipes = sorted(TASKS_DIR.glob("*.pipe"))
    assert len(pipes) == 32, f"Expected 32 .pipe tasks in {TASKS_DIR}, found {len(pipes)}"
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for name, bin_path in engines.items():
            print(f"\n=== Track 2 CAD 32-Part Cold Corpus: {name} ({bin_path}) ===", flush=True)
            info = _engine_info(
                name,
                bin_path,
                bob_commit=bob_commit,
                bob_variant=bob_variant,
                bob_upstream_ref=bob_upstream_ref,
                bob_release_date=bob_release_date,
            )
            all_part_ms: list[list[float]] = []
            timed_sweep_dirs: list[Path] = []

            def _cold(idx: int) -> dict[str, Any]:
                d = tmp / f"{name}_cold_{idx}"
                res, pms = _sweep_32_cold(bin_path, pipes, d)
                if res["returncode"] == 0:
                    all_part_ms.append(pms)
                    timed_sweep_dirs.append(d)
                return res

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
            # 1 untimed warmup + 5 warm sweeps (still 32 cold CLI processes per sweep!)
            _sweep_32_cold(bin_path, pipes, tmp / f"{name}_warmup")

            def _warm(idx: int) -> dict[str, Any]:
                d = tmp / f"{name}_warm_{idx}"
                res, pms = _sweep_32_cold(bin_path, pipes, d)
                if res["returncode"] == 0:
                    all_part_ms.append(pms)
                    timed_sweep_dirs.append(d)
                return res

            warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)

            # Determinism check (2 full runs of corpus -> SHA-256 exact match across all 32 .glb files)
            det_dir_a, det_dir_b = tmp / f"{name}_det_a", tmp / f"{name}_det_b"
            _sweep_32_cold(bin_path, pipes, det_dir_a)
            _sweep_32_cold(bin_path, pipes, det_dir_b)
            glbs_a = [det_dir_a / f"{p.stem}.glb" for p in pipes]
            glbs_b = [det_dir_b / f"{p.stem}.glb" for p in pipes]
            ref_shas = [sha256_file(a) for a in glbs_a]
            exact_matches = sum(1 for sh, b in zip(ref_shas, glbs_b) if sh == sha256_file(b))
            det_ratio = round(exact_matches / len(pipes), 5)
            det = {"metric": "sha256_exact", "value": det_ratio, "threshold": 1.0, "passed": exact_matches == len(pipes)}

            # Gate 100% of timed sweeps against verified glbs_a (exact SHA-256 or geometry fallback)
            all_timed_gated = len(timed_sweep_dirs) >= sum(1 for r in (cold_runs + warm_runs) if r["valid"]) and len(timed_sweep_dirs) > 0
            for sdir in timed_sweep_dirs:
                for p, expected_sha, ref_a in zip(pipes, ref_shas, glbs_a):
                    cand = sdir / f"{p.stem}.glb"
                    if not cand.exists():
                        all_timed_gated = False
                        continue
                    if sha256_file(cand) != expected_sha:
                        ev_t = compute_track2_cad_parity(cand, ref_a)
                        if not ev_t["passed"]:
                            all_timed_gated = False

            # Geometric parity check on all 32 exported .glb meshes
            watertight_ok = 0
            max_haus = 0.0
            max_chamfer = 0.0
            max_vol_err = 0.0
            parity_ok = True
            for p, glb in zip(pipes, glbs_a):
                mesh = _load_mesh(glb)
                wt = bool(mesh.is_watertight)
                if wt:
                    watertight_ok += 1
                else:
                    parity_ok = False
                if ref_dir is not None and (ref_dir / f"{p.stem}.glb").exists():
                    ev = compute_track2_cad_parity(glb, ref_dir / f"{p.stem}.glb")
                    if not ev["passed"]:
                        parity_ok = False
                    for m in ev["metrics"]:
                        if m["name"] == "hausdorff99_diag_pct":
                            max_haus = max(max_haus, float(m["value"]))
                        elif m["name"] == "chamfer_diag_pct":
                            max_chamfer = max(max_chamfer, float(m["value"]))
                        elif m["name"] == "volume_err_pct":
                            max_vol_err = max(max_vol_err, float(m["value"]))

            # Compute per-part median ms -> geometric mean across 32 parts
            part_medians = [
                float(np.median([sweep[i] for sweep in all_part_ms])) for i in range(len(pipes))
            ]
            geomean_ms = math.exp(sum(math.log(max(x, 1e-6)) for x in part_medians) / len(part_medians))

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            parts_per_sec = round(len(pipes) / max(warm_stats["median"], 1e-6), 2)

            # Combined corpus hash
            h_all = hashlib.sha256()
            for g in glbs_a:
                h_all.update(sha256_file(g).encode("ascii"))
            corpus_sha = h_all.hexdigest()

            # Render 4x3 audit strip from real timed warm output (last warm sweep), not untimed det_a
            rep_glbs = [timed_sweep_dirs[-1] / f"{p.stem}.glb" for p in pipes] if timed_sweep_dirs else glbs_a
            rel_strip = Path(round_id) / tier_id / f"t2a1_{name}_v2.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_cad_audit_strip(rep_glbs, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

            all_runs = cold_runs + warm_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs)
            passed = bool(parity_ok and watertight_ok == len(pipes) and det["passed"] and all_timed_gated)
            status = "ok" if (passed and cold_stats["status"] == "ok" and warm_stats["status"] == "ok") else ("parity_fail" if not passed else "noisy_invalid")

            metrics_list = [
                {"name": "parts_watertight_ratio", "value": round(watertight_ok / len(pipes), 5), "threshold": 1.0, "passed": watertight_ok == len(pipes)},
                {"name": "geomean_part_ms", "value": round(geomean_ms, 4), "threshold": 10000.0, "passed": True},
            ]
            if ref_dir is not None:
                metrics_list.extend(
                    [
                        {"name": "hausdorff99_diag_pct", "value": round(max_haus, 5), "threshold": 0.1, "passed": max_haus <= 0.1},
                        {"name": "chamfer_diag_pct", "value": round(max_chamfer, 5), "threshold": 0.1, "passed": max_chamfer <= 0.1},
                        {"name": "volume_err_pct", "value": round(max_vol_err, 4), "threshold": 1.0, "passed": max_vol_err <= 1.0},
                    ]
                )

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": "t2-a1-cad-corpus-32-cold",
                "spec_subtrack": "cold-cli-32-parts",
                "spec_version": "1.0.0",
                "harness_version": HARNESS_VERSION,
                "harness_commit": git_head_sha(REPO_ROOT, allow_dirty=allow_dirty),
                "engine": info["meta"],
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
                        "long_frames": len(pipes),
                        "long_median_s": warm_stats["median"],
                        "steady_spf": round(warm_stats["median"] / len(pipes), 6),
                        "steady_fps": parts_per_sec,
                    },
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm),
                    "peak_vram_mb": None,
                    "install_size_mb": info["install_size_mb"],
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_stats["median"], 1.0),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": "all_32_parts",
                    "determinism": det,
                    "max_dup_run": None,
                    "metrics": metrics_list,
                    "output_sha256": corpus_sha,
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": {
                        "execution_mode": "cold_cli",
                        "parts_total": len(pipes),
                        "parts_watertight": watertight_ok,
                        "geomean_ms": round(geomean_ms, 4),
                        "max_hausdorff_diag_pct": round(max_haus, 5) if ref_dir is not None else None,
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
                    "failure_reason": None if status == "ok" else f"status={status} wt={watertight_ok}/{len(pipes)} haus={max_haus:.4f}%",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            print(
                f"  -> {name}: status={status} 32-part-cold={cold_stats['median']:.3f}s warm={warm_stats['median']:.3f}s "
                f"geomean={geomean_ms:.2f}ms/part wt={watertight_ok}/32 haus={max_haus:.4f}% rss={max(rss_cold, rss_warm)}MB",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bob-bin", default=None)
    ap.add_argument("--sculta-bin", default=None)
    ap.add_argument("--refs-dir", type=Path, default=None)
    ap.add_argument("--tier", default="tier-workstation-nvidia")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--bob-commit", default=None)
    ap.add_argument("--bob-variant", default=None)
    ap.add_argument("--bob-upstream-ref", default=None)
    ap.add_argument("--bob-release-date", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    engs: dict[str, str] = {}
    if args.bob_bin:
        engs["bob"] = args.bob_bin
    if args.sculta_bin:
        engs["sculta"] = args.sculta_bin
    assert engs, "Pass --bob-bin and/or --sculta-bin"
    run_t2_suite(
        engines=engs,
        ref_dir=args.refs_dir,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
        bob_commit=args.bob_commit,
        bob_variant=args.bob_variant,
        bob_upstream_ref=args.bob_upstream_ref,
        bob_release_date=args.bob_release_date,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
