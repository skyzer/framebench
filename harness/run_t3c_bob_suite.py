#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Bob v1.0 Metal RT Runner.

Benchmarks Bob v1.0's experimental native Apple Silicon Metal hardware ray-traced path
tracer (tools/metal via upstream PR #84) on FrameBench's 267K-triangle Dutch Galleon Ocean
World against the exact SHA-256 verified 192-spp Cycles Metal references (18f and 6f),
gates 100% of timed trials (11/11), verifies runtime Metal ray-tracing logs, separates
render-only vs canonical BT.709 encode clocks, uploads a 4x3 audit strip, and emits
schema-validated result.v1.json receipts.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from engines.bob.render_t3c import ensure_bob_t3c_assets, write_bob_t3c_pipe
from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_track1_metrics,
    compute_video_determinism,
    generate_audit_strip,
    sha256_file,
)
from harness.run_t3c_suite import _combine_runs_with_offset, _ensure_blend, _png_seq_to_ffv1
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
BLENDER_ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3c.py"


def _ensure_cycles_ref(
    blender_bin: str,
    blend_path: Path,
    ref_dir: Path,
    backend: str,
    ref_samples: int,
    frames: int,
    fps: int,
) -> Path:
    ref_dir.mkdir(parents=True, exist_ok=True)
    out_mkv = ref_dir / f"ref_t3c_{backend.lower()}_{ref_samples}spp_{frames}f.mkv"
    sha_file = ref_dir / f"{out_mkv.name}.sha256"
    if out_mkv.exists() and sha_file.exists():
        expected = sha_file.read_text(encoding="utf-8").strip()
        if expected and sha256_file(out_mkv) == expected:
            print(f"[T3-C] Reusing SHA-256 verified {ref_samples}-spp Cycles {backend} ref ({frames}f): {out_mkv}", flush=True)
            return out_mkv
    print(f"[T3-C] Rendering converged {ref_samples}-spp Cycles {backend} ref ({frames}f) -> {out_mkv}...", flush=True)
    with tempfile.TemporaryDirectory() as td:
        rdir = Path(td) / "ref"
        subprocess.run(
            [
                blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                "--python", str(BLENDER_ADAPTER), "--",
                "--spec", str(SPEC_PATH),
                "--blend", str(blend_path),
                "--out-dir", str(rdir),
                "--backend", backend,
                "--samples", str(ref_samples),
                "--frames", str(frames),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _png_seq_to_ffv1(rdir, out_mkv, fps=fps)
    sha_file.write_text(sha256_file(out_mkv) + "\n", encoding="utf-8")
    return out_mkv


def _verify_bob_metal_log(stdout: str, stderr: str) -> None:
    combined = (stdout or "") + "\n" + (stderr or "")
    if "backend=metal" not in combined:
        raise RuntimeError(f"Bob Metal RT verification failed (missing 'backend=metal'): {combined[-600:]}")
    if "tris=2674" not in combined:
        raise RuntimeError(f"Bob Metal RT geometry count mismatch (expected ~267420 tris): {combined[-600:]}")


def run_t3c_bob_suite(
    *,
    bob_bin: Path,
    bob_commit: str,
    bob_upstream_ref: str,
    bob_release_date: str | None,
    blender_bin: str,
    blend_path: Path,
    asset_dir: Path,
    ref_cache_dir: Path,
    modes: list[str],
    samples: int,
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
    publication_state: str = "draft",
    network_isolated: bool = False,
) -> list[Path]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    blend = _ensure_blend(spec, blend_path)
    manifest = ensure_bob_t3c_assets(blender_bin, blend, asset_dir)

    long_frames = int(spec["long_frames"])
    short_frames = int(spec["short_frames"])
    fps = int(spec["fps"])
    ref_samples = int(spec["ref_samples"])
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)

    ver_out = subprocess.check_output([str(bob_bin), "--version"], text=True, stderr=subprocess.STDOUT).strip()
    bob_ver = ver_out.split()[-1].lstrip("v")
    inst_mb = round(bob_bin.stat().st_size / (1024 * 1024), 2)

    ref_backend = "METAL" if "apple-silicon" in tier_id else "OPTIX"
    ref_long_mkv = _ensure_cycles_ref(blender_bin, blend, ref_cache_dir, ref_backend, ref_samples, long_frames, fps)
    ref_short_mkv = _ensure_cycles_ref(blender_bin, blend, ref_cache_dir, ref_backend, ref_samples, short_frames, fps)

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
    det_thresh = float(spec["determinism_threshold_stochastic"])
    written: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="fb_bob_t3c_") as td:
        tmp = Path(td)
        for mode in modes:
            denoise = mode == "metal-denoised"
            subtrack = "pt-denoised" if denoise else "pt-undenoised"
            variant = f"metal-pr84-{'pt-denoised' if denoise else 'pt-undenoised'}-{samples}spp"
            print(f"\n=== Track 3C Galleon Ocean World: bob {bob_ver} {variant} ({subtrack}) ===", flush=True)

            pipe_long = write_bob_t3c_pipe(
                pipe_path=tmp / f"galleon_{mode}_{long_frames}f.pipe",
                asset_dir=asset_dir,
                manifest=manifest,
                spec=spec,
                frames=long_frames,
                samples=samples,
                denoise=denoise,
            )
            pipe_short = write_bob_t3c_pipe(
                pipe_path=tmp / f"galleon_{mode}_{short_frames}f.pipe",
                asset_dir=asset_dir,
                manifest=manifest,
                spec=spec,
                frames=short_frames,
                samples=samples,
                denoise=denoise,
            )

            def _run_render(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None]:
                odir = tmp / f"{mode}_{tag}"
                odir.mkdir(parents=True, exist_ok=True)
                pipe = pipe_long if frames == long_frames else pipe_short
                cmd = [
                    str(bob_bin),
                    "render",
                    "--gpu",
                    "--out",
                    str(odir / "frame.png"),
                    str(pipe),
                ]
                res = run_timed_subprocess(cmd, timeout_s=600)
                mkv = tmp / f"{mode}_{tag}.mkv"
                mp4 = tmp / f"{mode}_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                if res["returncode"] == 0 and not res["timed_out"]:
                    try:
                        _verify_bob_metal_log(res.get("stdout", ""), res.get("stderr", ""))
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
            gated_evals_long: list[dict[str, Any]] = []
            gated_evals_short: list[dict[str, Any]] = []

            def _make_enc_rec(enc_res: dict[str, Any] | None, run_idx: int) -> tuple[float, dict[str, Any]]:
                if enc_res is None:
                    return 0.0, {
                        "instance_idx": 0, "run_idx": run_idx, "value_s": 0.0,
                        "valid": False, "invalid_reason": "render_or_encode_failed",
                        "canary_drift_pct": None, "steal_pct": None,
                    }
                ok_enc = (enc_res["returncode"] == 0 and not enc_res.get("timed_out"))
                return float(enc_res["elapsed_s"]), {
                    "instance_idx": 0, "run_idx": run_idx,
                    "value_s": round(float(enc_res["elapsed_s"]), 5),
                    "valid": ok_enc,
                    "invalid_reason": None if ok_enc else ("timeout" if enc_res.get("timed_out") else f"rc={enc_res['returncode']}"),
                    "canary_drift_pct": round(float(enc_res["canary_drift_pct"]), 4),
                    "steal_pct": enc_res["steal_pct"],
                }

            def _cold(idx: int) -> dict[str, Any]:
                r, _, mp4, enc_res = _run_render(long_frames, f"cold_{idx}")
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

            cold_mp4s = [cold_mp4s_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_mp4s_by_idx]
            warm_mp4s = [warm_mp4s_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_mp4s_by_idx]
            short_mp4s = [short_mp4s_by_idx[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_mp4s_by_idx]
            cold_enc_s = [cold_enc_by_idx.get(r["run_idx"], 0.0) for r in cold_runs]
            warm_enc_s = [warm_enc_by_idx.get(r["run_idx"], 0.0) for r in warm_runs]
            enc_records = [cold_enc_rec_by_idx[r["run_idx"]] for r in cold_runs if r["run_idx"] in cold_enc_rec_by_idx] + [
                warm_enc_rec_by_idx[r["run_idx"]] for r in warm_runs if r["run_idx"] in warm_enc_rec_by_idx
            ]

            if not fatal_fault:
                for mp4 in cold_mp4s + warm_mp4s:
                    gated_evals_long.append(compute_track1_metrics(mp4, ref_long_mkv, parity_spec, check_container_tags=True))
                for mp4 in short_mp4s:
                    gated_evals_short.append(compute_track1_metrics(mp4, ref_short_mkv, parity_spec, check_container_tags=True))

                r_da, _, mp4_a, _ = _run_render(short_frames, "det_a")
                r_db, _, mp4_b, _ = _run_render(short_frames, "det_b")
                if r_da["returncode"] == 0 and r_db["returncode"] == 0 and not r_da.get("timed_out") and not r_db.get("timed_out") and mp4_a.exists() and mp4_b.exists():
                    det = compute_video_determinism(mp4_a, mp4_b, threshold=det_thresh)
                else:
                    fatal_fault = "timeout" if (r_da.get("timed_out") or r_db.get("timed_out")) else "dnf"
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}
            else:
                det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}

            gated_total = len(gated_evals_long) + len(gated_evals_short)
            all_timed_gated = (len(gated_evals_long) == 8 and len(gated_evals_short) == 3)

            rep_mp4 = warm_mp4s[-1] if warm_mp4s else (cold_mp4s[-1] if cold_mp4s else None)
            rep_eval = gated_evals_long[-1] if gated_evals_long else {
                "frame_coverage": f"0_of_{long_frames}_frames", "max_dup_run": 0, "metrics": [], "output_sha256": None,
                "raw_metrics": {"luma_ssim_non_text_median": 0.0, "luma_ssim_text_roi_median": 0.0, "accent_delta_e2000_median": 0.0},
            }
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

            strip_name = f"t3c_bob_metal_{'pt_denoised' if denoise else 'pt_undenoised'}_{samples}spp_v2.png"
            rel_strip = Path(round_id) / tier_id / strip_name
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

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": publication_state,
                "spec_id": "t3-c-galleon-ocean-world",
                "spec_subtrack": subtrack,
                "spec_version": "1.0.0",
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": {
                    "name": "bob",
                    "variant": variant,
                    "version": bob_ver,
                    "latest_upstream_version": bob_ver,
                    "commit": bob_commit,
                    "upstream_ref": bob_upstream_ref,
                    "release_date_utc": bob_release_date,
                    "spdx": "MIT",
                    "codec_license_flags": ["libx264-gpl-canonical-profile"],
                    "adapter_author": "maintainer",
                    "flags": [
                        "render", "--gpu", f"spp={samples}", f"bounces={spec['max_bounces']}",
                        f"denoise={'true' if denoise else 'false'}", "tonemap=agx",
                        "experimental-metal-pr84", "non-uv-mean-albedo-obj",
                    ],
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
                    "mutation_seed_sha256": manifest["blend_sha256"],
                    "network_isolated": network_isolated,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model),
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
                    "peak_rss_mb": round(max(rss_cold, rss_warm, rss_short), 2),
                    "peak_vram_mb": None,
                    "install_size_mb": inst_mb,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(
                        tier_id, warm_iter_stats["median"], long_frames / float(fps)
                    ),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"{rep_eval['frame_coverage']} (gated {gated_total}/11 timed trials)",
                    "determinism": det,
                    "max_dup_run": rep_eval["max_dup_run"],
                    "metrics": rep_eval["metrics"],
                    "output_sha256": rep_eval["output_sha256"],
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": {
                        "calibrated_quality_param": {"name": "samples", "value": float(samples)},
                        "calibration_search_s": 0.0,
                    },
                    "track4_encode": None,
                },
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": round(max(steals), 4) if steals else None,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": None
                    if status == "ok"
                    else f"status={status} long_ok={all_long_ok} short_ok={all_short_ok} det={det['value']:.4f} roi_ssim={rep_eval['raw_metrics']['luma_ssim_text_roi_median']:.4f} dE={rep_eval['raw_metrics']['accent_delta_e2000_median']:.2f}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            rm = rep_eval["raw_metrics"]
            print(
                f"  -> bob/{variant}: status={status} warm_iter={warm_iter_stats['median']:.2f}s (cv={warm_iter_stats['cv_pct']:.1f}% {warm_iter_stats['status']}) "
                f"render_only={render_only_stats['median']:.2f}s slope={slope['steady_fps']:.2f}fps({slope['status']}) "
                f"ssim={rm['luma_ssim_non_text_median']:.4f} roi={rm['luma_ssim_text_roi_median']:.4f} "
                f"dE={rm['accent_delta_e2000_median']:.2f} det={det['value']:.4f} gated={gated_total}/11 -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bob-bin", type=Path, required=True)
    ap.add_argument("--bob-commit", required=True)
    ap.add_argument("--bob-upstream-ref", default="https://github.com/Bndrwe/bob/pull/84")
    ap.add_argument("--bob-release-date", default="2026-12-20T16:07:01Z")
    ap.add_argument("--blender-bin", default="/Applications/Blender.app/Contents/MacOS/Blender")
    ap.add_argument("--blend", type=Path, required=True)
    ap.add_argument("--asset-dir", type=Path, default=Path("/tmp/fb_bob_t3c_assets"))
    ap.add_argument("--ref-cache-dir", type=Path, default=Path("/tmp/fb_t3c_threert/refs"))
    ap.add_argument("--modes", nargs="+", default=["metal-undenoised"])
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_strips_bob"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default="Apple M5 Ultra")
    ap.add_argument("--publication-state", default="draft", choices=["draft", "published", "disputed"])
    ap.add_argument("--network-isolated", action="store_true")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    run_t3c_bob_suite(
        bob_bin=args.bob_bin,
        bob_commit=args.bob_commit,
        bob_upstream_ref=args.bob_upstream_ref,
        bob_release_date=args.bob_release_date,
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        asset_dir=args.asset_dir,
        ref_cache_dir=args.ref_cache_dir,
        modes=args.modes,
        samples=args.samples,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
        publication_state=args.publication_state,
        network_isolated=args.network_isolated,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
