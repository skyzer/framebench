#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Bevy 0.20.1 headless raster runner.

Builds & benchmarks Bevy 0.20.1 headless WebGPU/Metal raster rendering (`raster-realtime`)
on the exact evaluated 267,416-triangle `galleon_ocean_world.glb` against the offline
Cycles 192-spp compatibility gate (strictly draft / unranked compatibility check, separate
from path-tracing subtracks).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_track1_metrics,
    compute_video_determinism,
    generate_audit_strip,
    sha256_file,
)
from harness.run_t3c_threert_suite import (
    _ensure_blend,
    _ensure_cycles_ref,
    _ensure_glb_and_hdri,
    _png_seq_to_ffv1,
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
BEVY_DIR = REPO_ROOT / "engines" / "bevy"


def run_bevy_t3c_suite(
    *,
    blender_bin: str,
    blend_path: Path,
    asset_dir: Path,
    tier_id: str,
    gpu_backend_label: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    allow_dirty: bool,
) -> Path:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    fps = int(spec["fps"])
    short_frames = int(spec["short_frames"])
    long_frames = int(spec["long_frames"])

    t_b0 = time.perf_counter()
    subprocess.run(["cargo", "build", "--release"], cwd=BEVY_DIR, check=True)
    build_s = round(time.perf_counter() - t_b0, 3)
    bevy_bin = BEVY_DIR / "target" / "release" / "framebench-bevy-t3c"
    lock_p = BEVY_DIR / "Cargo.lock"

    _ensure_blend(spec, blend_path)
    glb_path, _, glb_sha, _ = _ensure_glb_and_hdri(blender_bin, blend_path, asset_dir, spec)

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

    with tempfile.TemporaryDirectory(prefix="fb-bevy-t3c-") as td:
        tmp = Path(td)
        ref_long = _ensure_cycles_ref(blender_bin, blend_path, spec, long_frames, asset_dir / f"ref_cycles_{long_frames}f.mkv", tmp)
        ref_short = _ensure_cycles_ref(blender_bin, blend_path, spec, short_frames, asset_dir / f"ref_cycles_{short_frames}f.mkv", tmp)

        gated_long: list[dict[str, Any]] = []
        gated_short: list[dict[str, Any]] = []
        last_mp4: Path | None = None
        any_err = False
        any_timeout = False
        fail_notes: list[str] = []

        def _exec_bevy(out_dir: Path, n_frames: int) -> dict[str, Any]:
            if out_dir.exists():
                shutil.rmtree(out_dir, ignore_errors=True)
            cmd = [
                str(bevy_bin),
                "--glb", str(glb_path),
                "--out-dir", str(out_dir),
                "--width", str(spec["width"]),
                "--height", str(spec["height"]),
                "--frames", str(n_frames),
            ]
            return run_timed_subprocess(cmd, cwd=REPO_ROOT, timeout_s=300)

        def _eval_and_encode(png_dir: Path, tag: str, ref_mkv: Path) -> tuple[dict[str, Any] | None, Path, bool, bool]:
            mkv = tmp / f"{tag}.mkv"
            mp4 = tmp / f"{tag}.mp4"
            try:
                _png_seq_to_ffv1(png_dir, mkv, fps=fps)
                enc = encode_canonical_x264(mkv, mp4)
            except subprocess.TimeoutExpired:
                return None, mp4, False, True
            except Exception:
                return None, mp4, False, False
            if enc.get("timed_out"):
                return {"encode": enc, "eval": None}, mp4, False, True
            if enc["returncode"] != 0 or not mp4.exists():
                return {"encode": enc, "eval": None}, mp4, False, False
            ev = compute_track1_metrics(mp4, ref_mkv, parity_spec, harness_nonce=b"0" * 32)
            return {"encode": enc, "eval": ev}, mp4, True, False

        cold_packs_by_idx: dict[int, tuple[dict[str, Any], Path]] = {}
        def _cold(idx: int) -> dict[str, Any]:
            nonlocal any_err, any_timeout
            pdir = tmp / f"cold_{idx}"
            res = _exec_bevy(pdir, long_frames)
            if res.get("timed_out"):
                any_timeout = any_err = True
                fail_notes.append(f"cold_{idx}:timeout")
            elif res["returncode"] != 0:
                any_err = True
                fail_notes.append(f"cold_{idx}:rc={res['returncode']}:{(res.get('stderr') or '')[:160]}")
            else:
                pack, mp4, enc_ok, enc_to = _eval_and_encode(pdir, f"cold_{idx}", ref_long)
                if not enc_ok or pack is None:
                    any_err = True
                    if enc_to:
                        any_timeout = True
                        res["timed_out"] = True
                        res["returncode"] = 124
                        fail_notes.append(f"cold_{idx}:encode_timeout")
                    else:
                        res["returncode"] = (pack["encode"]["returncode"] if pack and pack.get("encode") else 1) or 1
                        fail_notes.append(f"cold_{idx}:encode_rc={res['returncode']}")
                else:
                    cold_packs_by_idx[idx] = (pack, mp4)
            return res

        cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
        if not any_err:
            _exec_bevy(tmp / "warmup", long_frames)

        warm_packs_by_idx: dict[int, tuple[dict[str, Any], Path]] = {}
        def _warm(idx: int) -> dict[str, Any]:
            nonlocal any_err, any_timeout
            pdir = tmp / f"warm_{idx}"
            res = _exec_bevy(pdir, long_frames)
            if res.get("timed_out"):
                any_timeout = any_err = True
                fail_notes.append(f"warm_{idx}:timeout")
            elif res["returncode"] != 0:
                any_err = True
                fail_notes.append(f"warm_{idx}:rc={res['returncode']}")
            else:
                pack, mp4, enc_ok, enc_to = _eval_and_encode(pdir, f"warm_{idx}", ref_long)
                if not enc_ok or pack is None:
                    any_err = True
                    if enc_to:
                        any_timeout = True
                        res["timed_out"] = True
                        res["returncode"] = 124
                        fail_notes.append(f"warm_{idx}:encode_timeout")
                    else:
                        res["returncode"] = (pack["encode"]["returncode"] if pack and pack.get("encode") else 1) or 1
                        fail_notes.append(f"warm_{idx}:encode_rc={res['returncode']}")
                else:
                    warm_packs_by_idx[idx] = (pack, mp4)
            return res

        warm_runs, rss_warm = ([], 0.0) if any_err else execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)

        short_packs_by_idx: dict[int, dict[str, Any]] = {}
        def _short(idx: int) -> dict[str, Any]:
            nonlocal any_err, any_timeout
            pdir = tmp / f"short_{idx}"
            res = _exec_bevy(pdir, short_frames)
            if res.get("timed_out"):
                any_timeout = any_err = True
                fail_notes.append(f"short_{idx}:timeout")
            elif res["returncode"] != 0:
                any_err = True
                fail_notes.append(f"short_{idx}:rc={res['returncode']}")
            else:
                pack, _, enc_ok, enc_to = _eval_and_encode(pdir, f"short_{idx}", ref_short)
                if not enc_ok or pack is None:
                    any_err = True
                    if enc_to:
                        any_timeout = True
                        res["timed_out"] = True
                        res["returncode"] = 124
                        fail_notes.append(f"short_{idx}:encode_timeout")
                    else:
                        res["returncode"] = (pack["encode"]["returncode"] if pack and pack.get("encode") else 1) or 1
                        fail_notes.append(f"short_{idx}:encode_rc={res['returncode']}")
                else:
                    short_packs_by_idx[idx] = pack
            return res

        short_runs, rss_short = ([], 0.0) if any_err else execute_trials_with_noise_gate(_short, n_target=3, telemetry_mode=telemetry_mode)

        det_thr = float(spec["determinism_threshold_deterministic"])
        if not any_err:
            da_res = _exec_bevy(tmp / "det_a", short_frames)
            db_res = _exec_bevy(tmp / "det_b", short_frames)
            if da_res["returncode"] == 0 and db_res["returncode"] == 0 and not da_res.get("timed_out") and not db_res.get("timed_out"):
                _, det_a_mp4, ok_a, to_a = _eval_and_encode(tmp / "det_a", "det_a", ref_short)
                _, det_b_mp4, ok_b, to_b = _eval_and_encode(tmp / "det_b", "det_b", ref_short)
                if ok_a and ok_b:
                    det = compute_video_determinism(det_a_mp4, det_b_mp4, threshold=det_thr)
                else:
                    any_err = True
                    if to_a or to_b:
                        any_timeout = True
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}
            else:
                any_err = True
                if da_res.get("timed_out") or db_res.get("timed_out"):
                    any_timeout = True
                det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}
        else:
            det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}

        cold_enc = [cold_packs_by_idx[r["run_idx"]][0]["encode"] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
        warm_enc = [warm_packs_by_idx[r["run_idx"]][0]["encode"] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
        gated_long = (
            [cold_packs_by_idx[r["run_idx"]][0]["eval"] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
            + [warm_packs_by_idx[r["run_idx"]][0]["eval"] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
        )
        gated_short = [short_packs_by_idx[r["run_idx"]]["eval"] for r in short_runs if r["valid"] and r["run_idx"] in short_packs_by_idx]
        valid_warm_media = [warm_packs_by_idx[r["run_idx"]][1] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
        valid_cold_media = [cold_packs_by_idx[r["run_idx"]][1] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
        last_mp4 = valid_warm_media[-1] if valid_warm_media else (valid_cold_media[-1] if valid_cold_media else None)

        def _combine(rr: list[dict[str, Any]], er: list[dict[str, Any]]) -> list[dict[str, Any]]:
            out = []
            ei = 0
            for r in rr:
                rec = dict(r)
                if r["valid"] and ei < len(er):
                    rec["value_s"] = round(float(r["value_s"]) + float(er[ei]["elapsed_s"]), 5)
                    ei += 1
                out.append(rec)
            return out

        enc_stat_runs = [
            {"instance_idx": 0, "run_idx": i, "value_s": round(float(e["elapsed_s"]), 5), "valid": e["returncode"] == 0 and not e.get("timed_out"), "invalid_reason": None, "canary_drift_pct": e.get("canary_drift_pct"), "steal_pct": e.get("steal_pct")}
            for i, e in enumerate(warm_enc)
        ]
        render_only_stats = aggregate_timing_stats(warm_runs, min_valid=5)
        canonical_enc_stats = aggregate_timing_stats(enc_stat_runs, min_valid=5)
        cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=3)
        cold_total_stats = aggregate_timing_stats(_combine(cold_runs, cold_enc), min_valid=3)
        warm_iter_stats = aggregate_timing_stats(_combine(warm_runs, warm_enc), min_valid=5)
        short_render_stats = aggregate_timing_stats(short_runs, min_valid=3)

        # Render-phase slope uses render-only timings (consistent with Blender & Baku Track 3C runners)
        slope = compute_steady_slope(
            short_frames,
            short_render_stats["median"],
            long_frames,
            render_only_stats["median"],
            status="ok" if (short_render_stats["status"] == "ok" and render_only_stats["status"] == "ok") else "noisy_invalid",
        )

        all_long_ok = bool(gated_long) and all(ev["passed"] for ev in gated_long)
        all_short_ok = bool(gated_short) and all(ev["passed"] for ev in gated_short)
        all_gated = (len(gated_long) == 8 and len(gated_short) == 3)
        passed = all_long_ok and all_short_ok and det["passed"] and all_gated

        fatal_fault = has_fatal_trial_fault(cold_runs + warm_runs + short_runs)
        if any_timeout or fatal_fault == "timeout":
            status = "timeout"
        elif any_err or fatal_fault == "dnf":
            status = "dnf"
        elif not passed:
            status = "parity_fail"
        elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, canonical_enc_stats, render_only_stats, warm_iter_stats, short_render_stats, slope):
            status = "noisy_invalid"
        else:
            status = "ok"

        rel_strip = Path(round_id) / tier_id / f"t3c_bevy_{gpu_backend_label}_raster_v2.png"
        strip_path = strip_dir / rel_strip
        if last_mp4 is not None and last_mp4.exists():
            strip_sha = generate_audit_strip(last_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
            out_sha = sha256_file(last_mp4)
        else:
            strip_sha = strip_url = out_sha = None

        rep_eval = gated_long[-1] if gated_long else {"metrics": [], "max_dup_run": 0}
        all_runs = cold_runs + warm_runs + short_runs
        max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0

        result = {
            "schema_version": "1.0",
            "round_id": round_id,
            "publication_state": "draft",
            "spec_id": spec["spec_id"],
            "spec_subtrack": "raster-realtime",
            "spec_version": spec["spec_version"],
            "harness_version": HARNESS_VERSION,
            "harness_commit": commit_sha,
            "engine": {
                "name": "bevy",
                "variant": f"{gpu_backend_label}-wgpu-headless-raster",
                "version": "0.20.1",
                "latest_upstream_version": "0.20.1",
                "commit": None,
                "upstream_ref": "https://github.com/bevyengine/bevy/releases/tag/v0.20.1",
                "release_date_utc": "2026-10-28T22:05:06Z",
                "spdx": "MIT OR Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": [f"wgpu={gpu_backend_label}", "tonemapping=AgX", "lighting=clearcolor-ambient-no-hdri", f"glb_sha={glb_sha[:12]}"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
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
                "build_s": build_s,
                "cold_render_s": cold_render_stats,
                "canonical_encode_s": canonical_enc_stats,
                "cold_total_s": cold_total_stats,
                "warm_iter_s": warm_iter_stats,
                "render_only_s": render_only_stats,
                "steady_slope": slope,
            },
            "resources": {
                "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                "peak_vram_mb": None,
                "install_size_mb": round(bevy_bin.stat().st_size / (1024 * 1024), 2) if bevy_bin.exists() else 0.0,
                "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_iter_stats["median"], long_frames / float(fps)),
            },
            "parity": {
                "passed": passed,
                "all_timed_runs_gated": all_gated,
                "frame_coverage": f"all_{long_frames}_frames_x_{len(gated_long)}_and_{short_frames}f_x_{len(gated_short)}",
                "determinism": det,
                "max_dup_run": max((ev["max_dup_run"] for ev in gated_long), default=0),
                "metrics": rep_eval["metrics"],
                "output_sha256": out_sha,
                "strip_sha256": strip_sha,
                "strip_url": strip_url,
            },
            "track_ext": {"track2_cad": None, "track3_3d": None, "track4_encode": None},
            "outcome": {
                "status": status,
                "thermal_throttled": None,
                "max_canary_drift_pct": round(max_drift, 4),
                "max_cpu_steal_pct": None,
                "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                "failure_reason": None if status == "ok" else ("; ".join(fail_notes[:3]) or f"status={status}"),
            },
        }
        out_json = validate_and_write_result(result, REPO_ROOT / "results")
        s_med = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_non_text_median"), 0.0)
        print(
            f"  -> bevy ({gpu_backend_label}): status={status} warm_iter={warm_iter_stats['median']:.2f}s "
            f"render_only={render_only_stats['median']:.2f}s ssim={s_med:.4f} det={det['value']:.4f} -> {out_json.name}",
            flush=True,
        )
        return out_json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--blend", type=Path, default=Path("/tmp/fb_t3c_assets/galleon_ocean_world.blend"))
    ap.add_argument("--asset-dir", type=Path, default=Path("/tmp/fb_t3c_assets"))
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--gpu-backend-label", default="metal")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_bevy_t3c_suite(
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        asset_dir=args.asset_dir,
        tier_id=args.tier,
        gpu_backend_label=args.gpu_backend_label,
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
