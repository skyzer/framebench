#!/usr/bin/env python3
"""Track 3 (T3-B) Portable glTF PBR Orbit Animation benchmark runner (Blender Cycles/EEVEE).

Renders specs/t3-b-pbr-orbit-anim/scene.glb through engines/blender/render_t3.py across
Cycles OptiX / Cycles Metal / EEVEE Next, encodes PNG frame sequence to canonical BT.709
libx264 MP4, verifies visual parity against a high-sample converged reference render,
verifies determinism, writes a harness 4x3 PNG audit strip, and emits result.v1.json.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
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
SPEC_PATH = REPO_ROOT / "specs" / "t3-b-pbr-orbit-anim" / "spec.json"
ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3.py"


def _png_seq_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 30) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-framerate",
            str(fps),
            "-i",
            str(png_dir / "frame_%04d.png"),
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-pix_fmt",
            "bgr0",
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


def run_t3_suite(
    blender_bin: str,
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
    # Resolve scene_glb to absolute path in temp spec copy
    abs_spec = json.loads(json.dumps(spec))
    abs_spec["scene_glb"] = str((REPO_ROOT / spec["scene_glb"]).resolve())
    long_frames = int(spec["long_frames"])
    short_frames = int(spec["short_frames"])
    fps = int(spec["fps"])
    bver = _blender_version(blender_bin)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        spec_tmp = tmp / "t3_spec.json"
        spec_tmp.write_text(json.dumps(abs_spec, indent=2), encoding="utf-8")

        # High-sample converged reference render (prefer GPU backend if in list)
        ref_backend = next((b for b in backends if b in ("OPTIX", "CUDA", "METAL")), backends[0])
        print(f"[T3-B] Rendering converged {ref_samples}-spp reference via {ref_backend} ({long_frames}f)...", flush=True)
        ref_dir = tmp / "ref_pngs"
        subprocess.run(
            [
                blender_bin,
                "-b",
                "--factory-startup",
                "--python-exit-code",
                "1",
                "--python",
                str(ADAPTER),
                "--",
                "--spec",
                str(spec_tmp),
                "--out-dir",
                str(ref_dir),
                "--backend",
                ref_backend,
                "--samples",
                str(ref_samples),
                "--frames",
                str(long_frames),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        ref_mkv = tmp / "ref_t3.mkv"
        _png_seq_to_ffv1(ref_dir, ref_mkv, fps=fps)

        parity_spec = {
            "width": spec["width"],
            "height": spec["height"],
            "fps": fps,
            "max_static_run": 1,
            "require_audio": False,
            "text_roi_boxes": [],
            "accent_roi_boxes": [[420, 260, 1500, 860]],
            "thresholds": {
                "luma_ssim_non_text_median": 0.90,
                "luma_ssim_non_text_min": 0.88,
                "chroma_ssim_non_text_median": 0.92,
                "accent_delta_e2000_median": 5.0,
            },
        }

        for backend in backends:
            subtrack = "raster-realtime" if backend == "EEVEE" else "pt-undenoised"
            variant = f"{backend.lower()}-{subtrack}-{samples}spp"
            print(f"\n=== Track 3 PBR Orbit: Blender {bver} {variant} ===", flush=True)

            def _run_render(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path]:
                odir = tmp / f"{backend}_{tag}"
                cmd = [
                    blender_bin,
                    "-b",
                    "--factory-startup",
                    "--python-exit-code",
                    "1",
                    "--python",
                    str(ADAPTER),
                    "--",
                    "--spec",
                    str(spec_tmp),
                    "--out-dir",
                    str(odir),
                    "--backend",
                    backend,
                    "--samples",
                    str(samples),
                    "--frames",
                    str(frames),
                ]
                res = run_timed_subprocess(cmd, cwd=REPO_ROOT)
                mkv = tmp / f"{backend}_{tag}.mkv"
                mp4 = tmp / f"{backend}_{tag}.mp4"
                if res["returncode"] == 0:
                    _png_seq_to_ffv1(odir, mkv, fps=fps)
                    encode_canonical_x264(mkv, mp4, audio_wav=None)
                return res, mkv, mp4

            last_mp4: Path | None = None
            last_parity: dict[str, Any] | None = None
            all_ok = True
            fail_reasons: list[str] = []

            def _cold(idx: int) -> dict[str, Any]:
                nonlocal last_mp4, last_parity, all_ok
                res, _, mp4 = _run_render(long_frames, f"cold_{idx}")
                if res["returncode"] == 0:
                    ev = compute_track1_metrics(mp4, ref_mkv, parity_spec, check_container_tags=True)
                    if not ev["passed"]:
                        all_ok = False
                        fail_reasons.append(f"cold_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                    last_mp4 = mp4
                    last_parity = ev
                return res

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=2, telemetry_mode=telemetry_mode)

            def _warm(idx: int) -> dict[str, Any]:
                nonlocal all_ok
                res, _, mp4 = _run_render(long_frames, f"warm_{idx}")
                if res["returncode"] == 0:
                    ev = compute_track1_metrics(mp4, ref_mkv, parity_spec, check_container_tags=True)
                    if not ev["passed"]:
                        all_ok = False
                        fail_reasons.append(f"warm_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=3, telemetry_mode=telemetry_mode)

            def _short(idx: int) -> dict[str, Any]:
                res, _, _ = _run_render(short_frames, f"short_{idx}")
                return res

            short_runs, rss_short = execute_trials_with_noise_gate(_short, n_target=2, telemetry_mode=telemetry_mode)

            # Determinism across two identical warm outputs
            det = compute_video_determinism(tmp / f"{backend}_warm_0.mp4", tmp / f"{backend}_warm_1.mp4", threshold=0.985)
            if not det["passed"]:
                all_ok = False

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=2)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=3)
            short_stats = aggregate_timing_stats(short_runs, min_valid=2)
            slope = compute_steady_slope(
                short_frames,
                short_stats["median"],
                long_frames,
                warm_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
            )

            assert last_mp4 is not None and last_parity is not None
            rel_strip = Path(round_id) / tier_id / f"t3b_blender_{backend.lower()}.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_audit_strip(last_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

            all_runs = cold_runs + warm_runs + short_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs)
            status = "ok" if (all_ok and warm_stats["status"] == "ok" and cold_stats["status"] == "ok") else ("parity_fail" if not all_ok else "noisy_invalid")

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": "t3-b-pbr-orbit-anim",
                "spec_subtrack": subtrack,
                "spec_version": spec["spec_version"],
                "harness_version": HARNESS_VERSION,
                "harness_commit": git_head_sha(REPO_ROOT, allow_dirty=allow_dirty),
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
                    "flags": ["--backend", backend, "--samples", str(samples), "AgX", "denoise=off"],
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
                    "canonical_encode_s": None,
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
                    "passed": all_ok,
                    "all_timed_runs_gated": True,
                    "frame_coverage": last_parity["frame_coverage"],
                    "determinism": det,
                    "max_dup_run": last_parity["max_dup_run"],
                    "metrics": last_parity["metrics"],
                    "output_sha256": sha256_file(last_mp4),
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": {
                        "calibrated_quality_param": {"name": "samples", "value": samples},
                        "calibration_search_s": 0.0,
                    },
                    "track4_encode": None,
                },
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": None,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": None if status == "ok" else "; ".join(fail_reasons[:3]) or f"status={status}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            print(
                f"  -> blender {backend}: status={status} warm={warm_stats['median']:.2f}s slope={slope['steady_fps']:.2f}fps "
                f"ssim={last_parity['raw_metrics']['luma_ssim_non_text_median']} -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender", default="blender")
    ap.add_argument("--backends", nargs="+", default=["METAL", "EEVEE"])
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--ref-samples", type=int, default=256)
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_t3_suite(
        blender_bin=args.blender,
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
