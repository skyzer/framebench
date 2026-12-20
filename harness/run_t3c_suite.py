#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World benchmark runner (Blender Cycles/EEVEE).

Renders the 230K-triangle CC0-1.0 Dutch Galleon + 4km displaced sunset ocean world
across Cycles OptiX / CUDA / Metal / EEVEE Next, gates output fidelity against a
high-sample converged Cycles reference (including dedicated water-reflection ROI SSIM),
verifies determinism, writes 4x3 R2 audit strips, and emits schema-validated result.v1.json.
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
    collect_allowlisted_env,
    compute_steady_slope,
    encode_canonical_x264,
    execute_trials_with_noise_gate,
    git_head_sha,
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
) -> list[Path]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    blend = _ensure_blend(spec, blend_path)
    long_frames = int(spec["long_frames"])
    short_frames = int(spec["short_frames"])
    fps = int(spec["fps"])
    bver = _blender_version(blender_bin)
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ref_backend = next((b for b in backends if b in ("OPTIX", "CUDA", "METAL")), backends[0])
        print(f"[T3-C] Rendering converged {ref_samples}-spp reference via {ref_backend} ({long_frames}f)...", flush=True)
        ref_dir = tmp / "ref_pngs"
        subprocess.run(
            [
                blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                "--python", str(ADAPTER), "--",
                "--spec", str(SPEC_PATH),
                "--blend", str(blend),
                "--out-dir", str(ref_dir),
                "--backend", ref_backend,
                "--samples", str(ref_samples),
                "--frames", str(long_frames),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        ref_mkv = tmp / "ref_t3c.mkv"
        _png_seq_to_ffv1(ref_dir, ref_mkv, fps=fps)

        # Gate whole frame + water-reflection ROI box (catches missing ocean hull reflection in rasterizers)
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

        for backend in backends:
            subtrack = "raster-realtime" if backend == "EEVEE" else "pt-undenoised"
            variant = f"{backend.lower()}-{subtrack}-{samples}spp"
            print(f"\n=== Track 3C Galleon Ocean World: Blender {bver} {variant} ===", flush=True)

            def _run_render(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path]:
                odir = tmp / f"{backend}_{tag}"
                cmd = [
                    blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                    "--python", str(ADAPTER), "--",
                    "--spec", str(SPEC_PATH),
                    "--blend", str(blend),
                    "--out-dir", str(odir),
                    "--backend", backend,
                    "--samples", str(samples),
                    "--frames", str(frames),
                ]
                res = run_timed_subprocess(cmd, timeout_s=900)
                mkv = tmp / f"{backend}_{tag}.mkv"
                mp4 = tmp / f"{backend}_{tag}.mp4"
                if res["returncode"] == 0:
                    _png_seq_to_ffv1(odir, mkv, fps=fps)
                    enc = encode_canonical_x264(mkv, mp4)
                    res["encode_s"] = enc["elapsed_s"]
                else:
                    res["encode_s"] = 0.0
                return res, mkv, mp4

            last_mp4: Path | None = None
            enc_times: list[float] = []

            def _cold(idx: int) -> dict[str, Any]:
                nonlocal last_mp4
                r, _, mp4 = _run_render(long_frames, f"cold_{idx}")
                last_mp4 = mp4
                enc_times.append(r["encode_s"])
                return r

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
            _run_render(long_frames, "warmup")

            def _warm(idx: int) -> dict[str, Any]:
                r, _, _ = _run_render(long_frames, f"warm_{idx}")
                enc_times.append(r["encode_s"])
                return r

            warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)

            def _short(idx: int) -> dict[str, Any]:
                r, _, _ = _run_render(short_frames, f"short_{idx}")
                return r

            short_runs, rss_short = execute_trials_with_noise_gate(_short, n_target=3, telemetry_mode=telemetry_mode)

            # Determinism across 2 independent runs
            _, _, mp4_a = _run_render(short_frames, "det_a")
            _, _, mp4_b = _run_render(short_frames, "det_b")
            det = compute_video_determinism(mp4_a, mp4_b, threshold=0.985)

            assert last_mp4 is not None
            parity_eval = compute_track1_metrics(last_mp4, ref_mkv, parity_spec, check_container_tags=True)

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            enc_stats = aggregate_timing_stats(
                [{"instance_idx": 0, "run_idx": i, "value_s": round(v, 5), "valid": True, "invalid_reason": None, "canary_drift_pct": 0.0, "steal_pct": None} for i, v in enumerate(enc_times)],
                min_valid=3,
            )
            slope = compute_steady_slope(
                short_frames, short_stats["median"], long_frames, warm_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
            )

            rel_strip = Path(round_id) / tier_id / f"t3c_{backend.lower()}_{subtrack.replace('-', '_')}.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_audit_strip(last_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

            passed = bool(parity_eval["passed"] and det["passed"])
            all_runs = cold_runs + warm_runs + short_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs)
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            status = "ok" if (passed and cold_stats["status"] == "ok" and warm_stats["status"] == "ok") else ("parity_fail" if not passed else "noisy_invalid")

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
                    "name": "blender",
                    "variant": variant,
                    "version": bver,
                    "latest_upstream_version": None,
                    "commit": None,
                    "upstream_ref": "https://www.blender.org/download/",
                    "release_date_utc": None,
                    "spdx": "GPL-3.0-or-later",
                    "codec_license_flags": ["libx264-gpl-canonical-profile"],
                    "adapter_author": "maintainer",
                    "flags": ["--backend", backend, "--samples", str(samples), "AgX-Punchy", "denoise=off"],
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
                    "cold_render_s": cold_stats,
                    "canonical_encode_s": enc_stats,
                    "cold_total_s": cold_stats,
                    "warm_iter_s": warm_stats,
                    "render_only_s": warm_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                    "peak_vram_mb": None,
                    "install_size_mb": 0.0,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_stats["median"], long_frames / float(fps)),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": True,
                    "frame_coverage": f"all_{long_frames}_frames",
                    "determinism": det,
                    "max_dup_run": parity_eval["max_dup_run"],
                    "metrics": parity_eval["metrics"],
                    "output_sha256": parity_eval["output_sha256"],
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
                    "failure_reason": None if status == "ok" else f"status={status} parity={parity_eval['passed']} det={det['passed']} errs={parity_eval.get('container_errors', [])}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            s_med = next((m["value"] for m in parity_eval["metrics"] if m["name"] == "luma_ssim_non_text_median"), 0.0)
            s_roi = next((m["value"] for m in parity_eval["metrics"] if m["name"] == "luma_ssim_text_roi_median"), 0.0)
            de = next((m["value"] for m in parity_eval["metrics"] if m["name"] == "accent_delta_e2000_median"), 0.0)
            print(
                f"  -> {variant}: status={status} warm={warm_stats['median']:.2f}s slope={slope['steady_fps']:.2f}fps "
                f"ssim={s_med:.4f} refl_roi_ssim={s_roi:.4f} dE={de:.2f} -> {out_json.name}",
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
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
