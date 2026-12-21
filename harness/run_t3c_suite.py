#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Offline Cycles Compatibility Gate (Blender).

Renders the 267,416-triangle CC0-1.0 Dutch Galleon + 4km displaced sunset ocean world
across Cycles OptiX / CUDA / Metal / EEVEE Next, gates EVERY timed run (cold, warm, short)
against converged 192-spp Cycles references (separate 18f and 6f references), verifies
determinism, separates render-only vs canonical-encode vs end-to-end clocks, writes
4x3 R2 audit strips, and emits schema-validated result.v1.json receipts.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_track1_metrics,
    compute_video_determinism,
    generate_audit_strip,
    sha256_file,
)
from harness.runner import (
    CANONICAL_ENCODE_PROFILE_ID,
    HARNESS_VERSION,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    encode_canonical_x264,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "specs" / "t3-c-galleon-ocean-world" / "spec.json"
ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3c.py"


def _png_seq_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 24) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-i", str(png_dir / "frame_%04d.png"),
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0",
            str(out_mkv),
        ],
        check=True,
    )


def _blender_version(blender_bin: str) -> str:
    out = subprocess.check_output([blender_bin, "--version"], text=True)
    for line in out.splitlines():
        if line.startswith("Blender "):
            return line.split()[1]
    return "5.0.0"


def _ensure_blend(spec: dict[str, Any], blend_path: Path) -> Path:
    if not blend_path.exists():
        blend_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"[T3-C] Downloading CC0 galleon_ocean_world.blend -> {blend_path}...", flush=True)
        req = urllib.request.Request(spec["blend_url"], headers={"User-Agent": "FrameBench/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            blend_path.write_bytes(r.read())
    actual = sha256_file(blend_path)
    assert actual == spec["blend_sha256"], f"Blend SHA-256 mismatch: {actual} != {spec['blend_sha256']}"
    return blend_path


def _combine_runs_with_offset(base_runs: list[dict[str, Any]], extra_s: list[float]) -> list[dict[str, Any]]:
    combined = []
    for i, r in enumerate(base_runs):
        add = extra_s[i] if i < len(extra_s) else 0.0
        nr = dict(r)
        nr["value_s"] = round(float(r["value_s"]) + add, 5)
        combined.append(nr)
    return combined


def run_t3c_suite(
    blender_bin: str,
    blend_path: Path,
    backends: list[str],
    samples: int,
    ref_samples: int,
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    allow_dirty: bool,
    engine_name: str = "blender",
    engine_version: str | None = None,
    upstream_ref: str = "https://www.blender.org/download/",
    ref_blender_bin: str | None = None,
) -> list[Path]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    blend = _ensure_blend(spec, blend_path)
    long_frames = int(spec["long_frames"])
    short_frames = int(spec["short_frames"])
    fps = int(spec["fps"])
    bver = engine_version or _blender_version(blender_bin)
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ref_backend = next((b for b in backends if b in ("OPTIX", "CUDA", "METAL", "CPU")), None)
        if ref_backend is None:
            raise ValueError("Refusing to use EEVEE as its own Cycles reference; pass at least one Cycles backend (OPTIX, CUDA, METAL, or CPU).")

        ref_long_mkv: Path | None = None
        ref_short_mkv: Path | None = None

        def _ensure_refs() -> tuple[Path, Path]:
            nonlocal ref_long_mkv, ref_short_mkv
            if ref_long_mkv is not None and ref_short_mkv is not None:
                return ref_long_mkv, ref_short_mkv
            ref_bin = ref_blender_bin or blender_bin
            for frames, target_name in ((long_frames, f"ref_t3c_{long_frames}f.mkv"), (short_frames, f"ref_t3c_{short_frames}f.mkv")):
                print(f"[T3-C] Rendering converged {ref_samples}-spp Cycles {ref_backend} reference ({frames}f) via {ref_bin}...", flush=True)
                rdir = tmp / f"ref_{frames}f"
                subprocess.run(
                    [
                        ref_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                        "--python", str(ADAPTER), "--",
                        "--spec", str(SPEC_PATH),
                        "--blend", str(blend),
                        "--out-dir", str(rdir),
                        "--backend", ref_backend,
                        "--samples", str(ref_samples),
                        "--frames", str(frames),
                    ],
                    check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                out_mkv = tmp / target_name
                _png_seq_to_ffv1(rdir, out_mkv, fps=fps)
                if frames == long_frames:
                    ref_long_mkv = out_mkv
                else:
                    ref_short_mkv = out_mkv
            assert ref_long_mkv is not None and ref_short_mkv is not None
            return ref_long_mkv, ref_short_mkv

        roi_box = spec["reflection_roi_box"]
        parity_spec = {
            "width": spec["width"],
            "height": spec["height"],
            "fps": fps,
            "max_static_run": 1,
            "require_audio": False,
            "text_roi_boxes": [roi_box],
            "accent_roi_boxes": [roi_box],
            "thresholds": {
                "luma_ssim_non_text_median": 0.94,
                "luma_ssim_non_text_min": 0.92,
                "luma_ssim_text_roi_median": 0.90,
                "luma_ssim_text_roi_min": 0.88,
                "chroma_ssim_non_text_median": 0.94,
                "accent_delta_e2000_median": 4.0,
            },
        }

        # Phase 1: Execute ALL candidate backends' timed trials BEFORE generating Cycles references
        # so NO backend's cold trials are ever pre-warmed by reference rendering.
        backend_states: list[dict[str, Any]] = []
        for backend in backends:
            subtrack = "raster-realtime" if backend == "EEVEE" else "pt-undenoised"
            variant = f"{backend.lower()}-{subtrack}-{samples}spp"
            det_thresh = float(
                spec["determinism_threshold_deterministic"]
                if subtrack == "raster-realtime"
                else spec["determinism_threshold_stochastic"]
            )
            print(f"\n=== Track 3C Galleon Ocean World: {engine_name} {bver} {variant} ===", flush=True)

            def _run_render(frames: int, tag: str, isolate_cache: bool = False, _backend: str = backend) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None]:
                odir = tmp / f"{_backend}_{tag}"
                cmd = [
                    blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                    "--python", str(ADAPTER), "--",
                    "--spec", str(SPEC_PATH),
                    "--blend", str(blend),
                    "--out-dir", str(odir),
                    "--backend", _backend,
                    "--samples", str(samples),
                    "--frames", str(frames),
                ]
                run_env = None
                if isolate_cache:
                    cdir = tmp / f"cache_{_backend}_{tag}"
                    cdir.mkdir(parents=True, exist_ok=True)
                    run_env = dict(os.environ)
                    run_env["BLENDER_USER_CACHE"] = str(cdir)
                res = run_timed_subprocess(cmd, env=run_env, timeout_s=900)
                mkv = tmp / f"{_backend}_{tag}.mkv"
                mp4 = tmp / f"{_backend}_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                if res["returncode"] == 0 and not res["timed_out"]:
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps)
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res

            cold_mp4s_by_idx: dict[int, Path] = {}
            warm_mp4s_by_idx: dict[int, Path] = {}
            short_mp4s_by_idx: dict[int, Path] = {}
            cold_enc_by_idx: dict[int, float] = {}
            warm_enc_by_idx: dict[int, float] = {}
            cold_enc_rec_by_idx: dict[int, dict[str, Any]] = {}
            warm_enc_rec_by_idx: dict[int, dict[str, Any]] = {}

            def _make_enc_rec(enc_res: dict[str, Any] | None, run_idx: int) -> tuple[float, dict[str, Any]]:
                if enc_res is None:
                    return 0.0, {
                        "instance_idx": 0, "run_idx": run_idx, "value_s": 0.0,
                        "valid": False, "invalid_reason": "render_or_encode_failed",
                        "canary_drift_pct": None, "steal_pct": None,
                    }
                ok_enc = (enc_res["returncode"] == 0 and not enc_res.get("timed_out"))
                reason = None if ok_enc else ("timeout" if enc_res.get("timed_out") else f"rc={enc_res['returncode']}")
                return float(enc_res["elapsed_s"]), {
                    "instance_idx": 0, "run_idx": run_idx,
                    "value_s": round(float(enc_res["elapsed_s"]), 5),
                    "valid": ok_enc,
                    "invalid_reason": reason,
                    "canary_drift_pct": round(float(enc_res["canary_drift_pct"]), 4),
                    "steal_pct": enc_res["steal_pct"],
                }

            def _cold(idx: int) -> dict[str, Any]:
                r, _, mp4, enc_res = _run_render(long_frames, f"cold_{idx}", isolate_cache=True)
                es, erec = _make_enc_rec(enc_res, idx)
                cold_enc_by_idx[idx] = es
                cold_enc_rec_by_idx[idx] = erec
                if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                    cold_mp4s_by_idx[idx] = mp4
                return r

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
            fatal_fault = has_fatal_trial_fault(cold_runs)
            warm_runs: list[dict[str, Any]] = []
            short_runs: list[dict[str, Any]] = []
            rss_warm = 0.0
            rss_short = 0.0

            if not fatal_fault:
                _run_render(long_frames, "warmup")

                def _warm(idx: int) -> dict[str, Any]:
                    r, _, mp4, enc_res = _run_render(long_frames, f"warm_{idx}")
                    es, erec = _make_enc_rec(enc_res, idx)
                    warm_enc_by_idx[idx] = es
                    warm_enc_rec_by_idx[idx] = erec
                    if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                        warm_mp4s_by_idx[idx] = mp4
                    return r

                warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(warm_runs)

            if not fatal_fault:
                _run_render(short_frames, "short_warmup")

                def _short(idx: int) -> dict[str, Any]:
                    r, _, mp4, _ = _run_render(short_frames, f"short_{idx}")
                    if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                        short_mp4s_by_idx[idx] = mp4
                    return r

                short_runs, rss_short = execute_trials_with_noise_gate(_short, n_target=3, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(short_runs)

            if not fatal_fault:
                r_da, _, mp4_a, _ = _run_render(short_frames, "det_a")
                r_db, _, mp4_b, _ = _run_render(short_frames, "det_b")
                if r_da["returncode"] == 0 and r_db["returncode"] == 0 and not r_da.get("timed_out") and not r_db.get("timed_out") and mp4_a.exists() and mp4_b.exists():
                    det = compute_video_determinism(mp4_a, mp4_b, threshold=det_thresh)
                else:
                    fatal_fault = "timeout" if (r_da.get("timed_out") or r_db.get("timed_out")) else "dnf"
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}
            else:
                det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}

            # Retain ONLY valid-trial outputs & encode offsets so environmental replacement retries never corrupt counts
            cold_mp4s = [cold_mp4s_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_mp4s_by_idx]
            warm_mp4s = [warm_mp4s_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_mp4s_by_idx]
            short_mp4s = [short_mp4s_by_idx[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_mp4s_by_idx]
            cold_enc_s = [cold_enc_by_idx.get(r["run_idx"], 0.0) for r in cold_runs]
            warm_enc_s = [warm_enc_by_idx.get(r["run_idx"], 0.0) for r in warm_runs]
            enc_records = [
                cold_enc_rec_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_enc_rec_by_idx
            ] + [
                warm_enc_rec_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_enc_rec_by_idx
            ]
            for i_e, er in enumerate(enc_records):
                er["run_idx"] = i_e

            backend_states.append({
                "backend": backend,
                "subtrack": subtrack,
                "variant": variant,
                "cold_runs": cold_runs,
                "warm_runs": warm_runs,
                "short_runs": short_runs,
                "rss_cold": rss_cold,
                "rss_warm": rss_warm,
                "rss_short": rss_short,
                "cold_enc_s": cold_enc_s,
                "warm_enc_s": warm_enc_s,
                "enc_records": enc_records,
                "cold_mp4s": cold_mp4s,
                "warm_mp4s": warm_mp4s,
                "short_mp4s": short_mp4s,
                "det": det,
                "fatal_fault": fatal_fault,
            })

        # Phase 2: Generate converged Cycles references AFTER all backends finish timed trials, then score parity & write receipts
        for st in backend_states:
            backend = st["backend"]
            subtrack = st["subtrack"]
            variant = st["variant"]
            cold_runs = st["cold_runs"]
            warm_runs = st["warm_runs"]
            short_runs = st["short_runs"]
            rss_cold = st["rss_cold"]
            rss_warm = st["rss_warm"]
            rss_short = st["rss_short"]
            cold_enc_s = st["cold_enc_s"]
            warm_enc_s = st["warm_enc_s"]
            enc_records = st["enc_records"]
            cold_mp4s = st["cold_mp4s"]
            warm_mp4s = st["warm_mp4s"]
            short_mp4s = st["short_mp4s"]
            det = st["det"]
            fatal_fault = st["fatal_fault"]

            gated_evals_long: list[dict[str, Any]] = []
            gated_evals_short: list[dict[str, Any]] = []
            if not fatal_fault:
                r_long, r_short = _ensure_refs()
                for mp4 in cold_mp4s + warm_mp4s:
                    gated_evals_long.append(compute_track1_metrics(mp4, r_long, parity_spec, check_container_tags=True))
                for mp4 in short_mp4s:
                    gated_evals_short.append(compute_track1_metrics(mp4, r_short, parity_spec, check_container_tags=True))

            expected_long = 8
            expected_short = 3
            gated_total = len(gated_evals_long) + len(gated_evals_short)
            all_timed_gated = (len(gated_evals_long) == expected_long and len(gated_evals_short) == expected_short)

            rep_mp4 = warm_mp4s[-1] if warm_mp4s else (cold_mp4s[-1] if cold_mp4s else None)
            rep_eval = gated_evals_long[-1] if gated_evals_long else {"metrics": [], "output_sha256": None, "max_dup_run": 0}
            all_long_ok = bool(gated_evals_long) and all(ev["passed"] for ev in gated_evals_long)
            all_short_ok = bool(gated_evals_short) and all(ev["passed"] for ev in gated_evals_short)

            cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            cold_total_stats = aggregate_timing_stats(_combine_runs_with_offset(cold_runs, cold_enc_s), min_valid=3)
            render_only_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            warm_iter_stats = aggregate_timing_stats(_combine_runs_with_offset(warm_runs, warm_enc_s), min_valid=5)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            enc_stats = aggregate_timing_stats(enc_records, min_valid=3)
            slope = compute_steady_slope(
                short_frames, short_stats["median"], long_frames, render_only_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and render_only_stats["status"] == "ok") else "noisy_invalid",
            )

            strip_prefix = f"t3c_{engine_name}_" if engine_name != "blender" else "t3c_"
            rel_strip = Path(round_id) / tier_id / f"{strip_prefix}{backend.lower()}_{subtrack.replace('-', '_')}_v2.png"
            strip_path = strip_dir / rel_strip
            if rep_mp4 is not None and rep_mp4.exists():
                strip_sha: str | None = generate_audit_strip(rep_mp4, strip_path)
                strip_url: str | None = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
            else:
                strip_sha = None
                strip_url = None

            passed = bool(all_long_ok and all_short_ok and det["passed"] and all_timed_gated)
            all_runs = cold_runs + warm_runs + short_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            if fatal_fault:
                status = fatal_fault
            elif not passed:
                status = "parity_fail"
            elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, render_only_stats, warm_iter_stats, short_stats, enc_stats, slope):
                status = "noisy_invalid"
            else:
                status = "ok"

            flags = ["--backend", backend, "--samples", str(samples), "AgX-Punchy", "denoise=off"]
            if backend == "EEVEE":
                flags.append("eevee_raytracing=off")
            if engine_name != "blender":
                flags.append(f"fork_base_blender={_blender_version(blender_bin)}")

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": "t3-c-galleon-ocean-world",
                "spec_subtrack": subtrack,
                "spec_version": "1.0.0",
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": {
                    "name": engine_name,
                    "variant": variant,
                    "version": bver,
                    "latest_upstream_version": None,
                    "commit": None,
                    "upstream_ref": upstream_ref,
                    "release_date_utc": None,
                    "spdx": "GPL-3.0-or-later",
                    "codec_license_flags": ["libx264-gpl-canonical-profile"],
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
                    "encode_profile_id": CANONICAL_ENCODE_PROFILE_ID,
                    "mutation_seed_sha256": None,
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model, gpu_driver=gpu_driver),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": 0.0,
                    "cold_render_s": cold_render_stats,
                    "canonical_encode_s": enc_stats,
                    "cold_total_s": cold_total_stats,
                    "warm_iter_s": warm_iter_stats,
                    "render_only_s": render_only_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                    "peak_vram_mb": None,
                    "install_size_mb": 0.0,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_iter_stats["median"], long_frames / float(fps)),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"all_{long_frames}_frames_x_{len(gated_evals_long)}_and_{short_frames}f_x_{len(gated_evals_short)}",
                    "determinism": det,
                    "max_dup_run": max((ev["max_dup_run"] for ev in gated_evals_long), default=0),
                    "metrics": rep_eval["metrics"],
                    "output_sha256": rep_eval["output_sha256"],
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": {"calibrated_quality_param": {"name": "samples", "value": float(samples)}, "calibration_search_s": 0.0},
                    "track4_encode": None,
                },
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": max(steals) if steals else None,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": (
                        None
                        if status == "ok"
                        else f"status={status} long_ok={all_long_ok} short_ok={all_short_ok} det={det['passed']} gated={gated_total}/11"
                    ),
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            s_med = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_non_text_median"), 0.0)
            s_roi = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_text_roi_median"), 0.0)
            de = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "accent_delta_e2000_median"), 0.0)
            print(
                f"  -> {variant}: status={status} warm_iter={warm_iter_stats['median']:.2f}s render_only={render_only_stats['median']:.2f}s "
                f"slope={slope['steady_fps']:.2f}fps({slope['status']}) ssim={s_med:.4f} roi={s_roi:.4f} dE={de:.2f} "
                f"det={det['value']:.4f} gated={gated_total}/11 -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--blend", type=Path, default=Path("/tmp/fb_t3c_assets/galleon_ocean_world.blend"))
    ap.add_argument("--backends", nargs="+", default=["OPTIX", "CUDA", "EEVEE"])
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--ref-samples", type=int, default=192)
    ap.add_argument("--tier", default="tier-workstation-nvidia")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_strips"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--engine-name", default="blender")
    ap.add_argument("--engine-version", default=None)
    ap.add_argument("--upstream-ref", default="https://www.blender.org/download/")
    ap.add_argument("--ref-blender-bin", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_t3c_suite(
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        backends=args.backends,
        samples=args.samples,
        ref_samples=args.ref_samples,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        gpu_driver=args.gpu_driver,
        allow_dirty=args.allow_dirty,
        engine_name=args.engine_name,
        engine_version=args.engine_version,
        upstream_ref=args.upstream_ref,
        ref_blender_bin=args.ref_blender_bin,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
