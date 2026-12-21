#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Vork 0.9.4 3D benchmark runner.

Benchmarks Vork 0.9.4 on the exact 267,416-triangle evaluated `galleon_ocean_world.glb`
+ `venice_sunset_2k.hdr` across three explicitly separated Track 3 subtracks:
  - pt-undenoised: custom derived `std/path` (`samples: 64`, `bounces: 6`, `denoise=false`)
  - pt-denoised:   custom derived `std/path` (`samples: 64`, `bounces: 6`, `denoise=true`)
  - hybrid-rt:     upstream `std/final` (`samples: 8`, `denoise=true`, hardware RT + OIDN)

Hardened invariants:
- Purges Vork shader/pipeline caches (`~/.cache/vork`, `~/Library/Caches/vork`) before
  every cold run (zero downloaded `vork-native-*` prewarmed caches).
- Gates EVERY valid timed trial (cold + warm vs 18f Cycles ref; short vs 6f Cycles ref)
  so `all_timed_runs_gated` reflects 100% trial verification.
- Separates `render_only_s`, `canonical_encode_s`, `warm_iter_s` (render + canonical x264),
  `cold_render_s`, and `cold_total_s` (cold render + canonical x264).
- Keeps all Cycles compatibility checks explicitly draft/unranked until independent
  Mitsuba 3 / pbrt-v4 reference parity is frozen.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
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
VORK_ADAPTER = REPO_ROOT / "engines" / "vork" / "render_t3c.py"


def _purge_vork_caches() -> None:
    for d in (Path.home() / ".cache" / "vork", Path.home() / "Library" / "Caches" / "vork"):
        if d.exists():
            shutil.rmtree(d)
            if d.exists():
                raise RuntimeError(f"Failed to purge Vork cache directory: {d}")


def _blender_version(blender_bin: str) -> str:
    out = subprocess.check_output([blender_bin, "--version"], text=True)
    for line in out.splitlines():
        if line.startswith("Blender "):
            return line.split()[1]
    return "unknown"


def _ensure_cycles_ref_any_backend(
    blender_bin: str,
    blend_path: Path,
    spec: dict[str, Any],
    frames: int,
    ref_mkv: Path,
    tmp_dir: Path,
    ref_backend: str,
) -> Path:
    sidecar = ref_mkv.with_suffix(".meta.json")
    fps = int(spec["fps"])
    ref_samples = int(spec["ref_samples"])
    b_ver = _blender_version(blender_bin)
    expected_meta = {
        "blend_sha256": spec["blend_sha256"],
        "spec_version": spec.get("spec_version", "1.0.0"),
        "frames": frames,
        "fps": fps,
        "width": int(spec["width"]),
        "height": int(spec["height"]),
        "max_bounces": int(spec.get("max_bounces", 6)),
        "ref_samples": ref_samples,
        "ref_backend": ref_backend,
        "blender_version": b_ver,
    }
    if ref_mkv.exists() and sidecar.exists():
        try:
            m = json.loads(sidecar.read_text(encoding="utf-8"))
            if all(m.get(k) == v for k, v in expected_meta.items()) and m.get("mkv_sha256") == sha256_file(ref_mkv):
                print(f"[T3-C] Reusing SHA-256 verified {ref_samples}-spp Cycles {ref_backend} ref ({frames}f): {ref_mkv}", flush=True)
                return ref_mkv
        except Exception:
            pass

    print(f"[T3-C] Rendering converged {ref_samples}-spp Cycles {ref_backend} reference ({frames}f)...", flush=True)
    ref_dir = tmp_dir / f"ref_pngs_{frames}f"
    subprocess.run(
        [
            blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
            "--python", str(REPO_ROOT / "engines" / "blender" / "render_t3c.py"), "--",
            "--spec", str(SPEC_PATH),
            "--blend", str(blend_path),
            "--out-dir", str(ref_dir),
            "--backend", ref_backend,
            "--samples", str(ref_samples),
            "--frames", str(frames),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    ref_mkv.parent.mkdir(parents=True, exist_ok=True)
    _png_seq_to_ffv1(ref_dir, ref_mkv, fps=fps)
    expected_meta["mkv_sha256"] = sha256_file(ref_mkv)
    sidecar.write_text(json.dumps(expected_meta, indent=2) + "\n", encoding="utf-8")
    return ref_mkv


def _ensure_env_exr(hdr_path: Path, asset_dir: Path, blender_bin: str) -> Path:
    """Convert .hdr -> linear uncompressed .exr for Vork, verified by SHA-256 sidecar."""
    exr = asset_dir / "venice_sunset_2k.exr"
    sidecar = asset_dir / "venice_sunset_2k.exr.meta.json"
    hdr_sha = sha256_file(hdr_path)
    if exr.exists() and sidecar.exists():
        try:
            m = json.loads(sidecar.read_text(encoding="utf-8"))
            if m.get("hdr_sha256") == hdr_sha and m.get("exr_sha256") == sha256_file(exr):
                return exr
        except Exception:
            pass
    py = (
        f"import bpy; s = bpy.context.scene.render.image_settings; "
        f"s.file_format = 'OPEN_EXR'; s.color_depth = '32'; s.exr_codec = 'NONE'; "
        f"img = bpy.data.images.load({str(hdr_path)!r}); "
        f"img.save_render({str(exr)!r}, scene=bpy.context.scene)"
    )
    subprocess.run([blender_bin, "-b", "--factory-startup", "--python-expr", py], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert exr.exists() and exr.stat().st_size > 100_000, f"Failed to write linear EXR environment map: {exr}"
    sidecar.write_text(json.dumps({"hdr_sha256": hdr_sha, "exr_sha256": sha256_file(exr)}, indent=2) + "\n", encoding="utf-8")
    return exr


def run_vork_t3c_suite(
    *,
    vork_bin: str,
    blender_bin: str,
    blend_path: Path,
    asset_dir: Path,
    modes: list[str],
    samples: int,
    tier_id: str,
    ref_backend: str,
    gpu_backend_label: str,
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
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    fps = int(spec["fps"])
    short_frames = int(spec["short_frames"])
    long_frames = int(spec["long_frames"])
    bounces = int(spec.get("max_bounces", 6))

    ver_out = run_timed_subprocess([vork_bin, "--version"])["stdout"].strip()
    v_ver = ver_out.split()[1] if len(ver_out.split()) >= 2 else "0.9.4"

    _ensure_blend(spec, blend_path)
    glb_path, hdr_path, glb_sha, hdr_sha = _ensure_glb_and_hdri(blender_bin, blend_path, asset_dir, spec)
    env_exr = _ensure_env_exr(hdr_path, asset_dir, blender_bin)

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

    written: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="fb-vork-t3c-suite-") as td:
        tmp = Path(td)
        ref_long = _ensure_cycles_ref_any_backend(
            blender_bin, blend_path, spec, long_frames, asset_dir / f"ref_cycles_{long_frames}f.mkv", tmp, ref_backend
        )
        ref_short = _ensure_cycles_ref_any_backend(
            blender_bin, blend_path, spec, short_frames, asset_dir / f"ref_cycles_{short_frames}f.mkv", tmp, ref_backend
        )

        for mode in modes:
            mode_samples = 8 if mode == "hybrid-rt" else samples
            variant = f"{gpu_backend_label}-{mode}-{mode_samples}spp"
            print(f"\n=== Benchmarking Vork {v_ver} {variant} ({long_frames}f + {short_frames}f slope) ===", flush=True)

            mdir = tmp / mode
            mdir.mkdir(parents=True, exist_ok=True)
            gated_long: list[dict[str, Any]] = []
            gated_short: list[dict[str, Any]] = []
            last_mp4: Path | None = None
            last_mkv: Path | None = None
            any_engine_error = False
            any_timeout = False
            fail_notes: list[str] = []

            def _exec_vork(out_dir: Path, n_frames: int, purge_cache: bool) -> dict[str, Any]:
                if purge_cache:
                    _purge_vork_caches()
                if out_dir.exists():
                    shutil.rmtree(out_dir, ignore_errors=True)
                cmd = [
                    os.sys.executable,
                    str(VORK_ADAPTER),
                    "--vork-bin", vork_bin,
                    "--spec", str(SPEC_PATH),
                    "--glb", str(glb_path),
                    "--env-image", str(env_exr),
                    "--out-dir", str(out_dir),
                    "--mode", mode,
                    "--samples", str(mode_samples),
                    "--bounces", str(bounces),
                    "--frames", str(n_frames),
                ]
                return run_timed_subprocess(cmd, cwd=REPO_ROOT, timeout_s=600)

            def _eval_and_encode(png_dir: Path, tag: str, n_frames: int, ref_mkv: Path) -> tuple[dict[str, Any] | None, Path, Path, bool, bool]:
                mkv = mdir / f"{tag}.mkv"
                mp4 = mdir / f"{tag}.mp4"
                try:
                    _png_seq_to_ffv1(png_dir, mkv, fps=fps)
                    enc = encode_canonical_x264(mkv, mp4)
                except subprocess.TimeoutExpired:
                    return None, mkv, mp4, False, True
                except Exception:
                    return None, mkv, mp4, False, False
                if enc.get("timed_out"):
                    return {"encode": enc, "eval": None}, mkv, mp4, False, True
                if enc["returncode"] != 0 or not mp4.exists():
                    return {"encode": enc, "eval": None}, mkv, mp4, False, False
                ev = compute_track1_metrics(mp4, ref_mkv, parity_spec, harness_nonce=b"0" * 32)
                return {"encode": enc, "eval": ev}, mkv, mp4, True, False

            # 3 cold runs (purging Vork caches every cold run)
            cold_packs_by_idx: dict[int, tuple[dict[str, Any], Path, Path]] = {}
            def _cold_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout
                pdir = mdir / f"cold_{idx}"
                res = _exec_vork(pdir, long_frames, purge_cache=True)
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_notes.append(f"cold_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_notes.append(f"cold_{idx}:rc={res['returncode']}:{(res.get('stderr') or '')[:160]}")
                else:
                    pack, mkv, mp4, enc_ok, enc_to = _eval_and_encode(pdir, f"cold_{idx}", long_frames, ref_long)
                    if not enc_ok or pack is None:
                        any_engine_error = True
                        if enc_to:
                            any_timeout = True
                            res["timed_out"] = True
                            res["returncode"] = 124
                            fail_notes.append(f"cold_{idx}:encode_timeout")
                        else:
                            res["returncode"] = (pack["encode"]["returncode"] if pack and pack.get("encode") else 1) or 1
                            fail_notes.append(f"cold_{idx}:encode_rc={res['returncode']}")
                    else:
                        cold_packs_by_idx[idx] = (pack, mkv, mp4)
                return res

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold_trial, n_target=3, telemetry_mode=telemetry_mode)
            print(f"  [cold render] {[round(r['value_s'], 2) for r in cold_runs]}", flush=True)

            # 1 untimed warmup
            if not any_engine_error:
                _exec_vork(mdir / "warmup", long_frames, purge_cache=False)

            # 5 warm runs
            warm_packs_by_idx: dict[int, tuple[dict[str, Any], Path, Path]] = {}
            def _warm_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout
                pdir = mdir / f"warm_{idx}"
                res = _exec_vork(pdir, long_frames, purge_cache=False)
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_notes.append(f"warm_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_notes.append(f"warm_{idx}:rc={res['returncode']}")
                else:
                    pack, mkv, mp4, enc_ok, enc_to = _eval_and_encode(pdir, f"warm_{idx}", long_frames, ref_long)
                    if not enc_ok or pack is None:
                        any_engine_error = True
                        if enc_to:
                            any_timeout = True
                            res["timed_out"] = True
                            res["returncode"] = 124
                            fail_notes.append(f"warm_{idx}:encode_timeout")
                        else:
                            res["returncode"] = (pack["encode"]["returncode"] if pack and pack.get("encode") else 1) or 1
                            fail_notes.append(f"warm_{idx}:encode_rc={res['returncode']}")
                    else:
                        warm_packs_by_idx[idx] = (pack, mkv, mp4)
                return res

            warm_runs: list[dict[str, Any]] = []
            rss_warm = 0.0
            if not any_engine_error:
                warm_runs, rss_warm = execute_trials_with_noise_gate(_warm_trial, n_target=5, telemetry_mode=telemetry_mode)
                print(f"  [warm render] {[round(r['value_s'], 2) for r in warm_runs]}", flush=True)

            # 3 short slope runs (6f)
            short_packs_by_idx: dict[int, dict[str, Any]] = {}
            def _short_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout
                pdir = mdir / f"short_{idx}"
                res = _exec_vork(pdir, short_frames, purge_cache=False)
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_notes.append(f"short_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_notes.append(f"short_{idx}:rc={res['returncode']}")
                else:
                    pack, _, _, enc_ok, enc_to = _eval_and_encode(pdir, f"short_{idx}", short_frames, ref_short)
                    if not enc_ok or pack is None:
                        any_engine_error = True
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

            short_runs: list[dict[str, Any]] = []
            rss_short = 0.0
            if not any_engine_error:
                short_runs, rss_short = execute_trials_with_noise_gate(_short_trial, n_target=3, telemetry_mode=telemetry_mode)

            # Dedicated post-benchmark 6f determinism runs (distinct from warm_0 / warm_1)
            det_thr = float(spec["determinism_threshold_stochastic"])
            if not any_engine_error:
                da_res = _exec_vork(mdir / "det_a", short_frames, purge_cache=False)
                db_res = _exec_vork(mdir / "det_b", short_frames, purge_cache=False)
                if da_res["returncode"] == 0 and db_res["returncode"] == 0 and not da_res.get("timed_out") and not db_res.get("timed_out"):
                    _, _, det_a_mp4, ok_a, to_a = _eval_and_encode(mdir / "det_a", "det_a", short_frames, ref_short)
                    _, _, det_b_mp4, ok_b, to_b = _eval_and_encode(mdir / "det_b", "det_b", short_frames, ref_short)
                    if ok_a and ok_b:
                        det = compute_video_determinism(det_a_mp4, det_b_mp4, threshold=det_thr)
                    else:
                        any_engine_error = True
                        if to_a or to_b:
                            any_timeout = True
                        det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}
                else:
                    any_engine_error = True
                    if da_res.get("timed_out") or db_res.get("timed_out"):
                        any_timeout = True
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}
            else:
                det = {"metric": "ssim", "value": 0.0, "threshold": det_thr, "passed": False}

            # Retain ONLY valid-trial artifacts & encode records
            cold_enc_runs = [cold_packs_by_idx[r["run_idx"]][0]["encode"] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
            warm_enc_runs = [warm_packs_by_idx[r["run_idx"]][0]["encode"] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
            gated_long = (
                [cold_packs_by_idx[r["run_idx"]][0]["eval"] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
                + [warm_packs_by_idx[r["run_idx"]][0]["eval"] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
            )
            gated_short = [short_packs_by_idx[r["run_idx"]]["eval"] for r in short_runs if r["valid"] and r["run_idx"] in short_packs_by_idx]
            valid_warm_media = [warm_packs_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_packs_by_idx]
            valid_cold_media = [cold_packs_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_packs_by_idx]
            if valid_warm_media:
                _, last_mkv, last_mp4 = valid_warm_media[-1]
            elif valid_cold_media:
                _, last_mkv, last_mp4 = valid_cold_media[-1]

            # Compose canonical encode + total wall clocks (matching run_t3c_suite.py & run_t3c_baku_suite.py!)
            def _combine_runs(r_runs: list[dict[str, Any]], e_runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
                out = []
                ei = 0
                for r in r_runs:
                    rec = dict(r)
                    if r["valid"] and ei < len(e_runs):
                        rec["value_s"] = round(float(r["value_s"]) + float(e_runs[ei]["elapsed_s"]), 5)
                        ei += 1
                    out.append(rec)
                return out

            enc_stat_runs = [
                {"instance_idx": 0, "run_idx": i, "value_s": round(float(e["elapsed_s"]), 5), "valid": e["returncode"] == 0 and not e.get("timed_out"), "invalid_reason": None, "canary_drift_pct": e.get("canary_drift_pct"), "steal_pct": e.get("steal_pct")}
                for i, e in enumerate(warm_enc_runs)
            ]
            render_only_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            canonical_enc_stats = aggregate_timing_stats(enc_stat_runs, min_valid=5)
            cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            cold_total_stats = aggregate_timing_stats(_combine_runs(cold_runs, cold_enc_runs), min_valid=3)
            warm_iter_stats = aggregate_timing_stats(_combine_runs(warm_runs, warm_enc_runs), min_valid=5)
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
            gated_total = len(gated_long) + len(gated_short)
            all_timed_gated = (len(gated_long) == 8 and len(gated_short) == 3)
            passed = all_long_ok and all_short_ok and det["passed"] and all_timed_gated

            fatal_fault = has_fatal_trial_fault(cold_runs + warm_runs + short_runs)
            if any_timeout or fatal_fault == "timeout":
                status = "timeout"
            elif any_engine_error or fatal_fault == "dnf":
                status = "dnf"
            elif not passed:
                status = "parity_fail"
            elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, canonical_enc_stats, render_only_stats, warm_iter_stats, short_render_stats, slope):
                status = "noisy_invalid"
            else:
                status = "ok"

            rel_strip = Path(round_id) / tier_id / f"t3c_vork_{gpu_backend_label}_{mode}_v2.png"
            strip_path = strip_dir / rel_strip
            if last_mp4 is not None and last_mp4.exists():
                strip_sha = generate_audit_strip(last_mp4, strip_path)
                strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
                out_sha = sha256_file(last_mp4)
            else:
                strip_sha = None
                strip_url = None
                out_sha = None

            rep_eval = gated_long[-1] if gated_long else {"metrics": [], "max_dup_run": 0}
            all_runs = cold_runs + warm_runs + short_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            max_steal = max(steals) if steals else None

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": spec["spec_id"],
                "spec_subtrack": mode,
                "spec_version": spec["spec_version"],
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": {
                    "name": "vork",
                    "variant": variant,
                    "version": v_ver,
                    "latest_upstream_version": v_ver,
                    "commit": "1d99468456932f1dae0527fef9a9ab9b1296135e",
                    "upstream_ref": "https://github.com/voyager-so/vork/releases/tag/v0.9.4",
                    "release_date_utc": None,
                    "spdx": "Apache-2.0",
                    "codec_license_flags": ["libx264-gpl-canonical-profile"],
                    "adapter_author": "maintainer",
                    "flags": [
                        f"--mode={mode}",
                        f"samples={mode_samples}",
                        f"bounces={bounces}",
                        f"denoise={'false' if mode == 'pt-undenoised' else 'true'}",
                        f"glb_sha={glb_sha[:12]}",
                        f"hdr_sha={hdr_sha[:12]}",
                        "cache=purged-on-cold",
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
                    "mutation_seed_sha256": None,
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model, gpu_driver=gpu_driver),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": 0.0,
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
                    "install_size_mb": 0.0,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_iter_stats["median"], long_frames / float(fps)),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"all_{long_frames}_frames_x_{len(gated_long)}_and_{short_frames}f_x_{len(gated_short)}",
                    "determinism": det,
                    "max_dup_run": max((ev["max_dup_run"] for ev in gated_long), default=0),
                    "metrics": rep_eval["metrics"],
                    "output_sha256": out_sha,
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": {"calibrated_quality_param": {"name": "samples", "value": float(mode_samples)}, "calibration_search_s": 0.0},
                    "track4_encode": None,
                },
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": max_steal,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": (
                        None
                        if status == "ok"
                        else ("; ".join(fail_notes[:3]) or f"status={status} long_ok={all_long_ok} short_ok={all_short_ok} det={det['passed']} gated={gated_total}/11")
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
                f"slope={slope['steady_fps']:.2f}fps ssim={s_med:.4f} roi={s_roi:.4f} dE={de:.2f} det={det['value']:.4f} "
                f"gated={gated_total}/11 -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vork-bin", required=True)
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--blend", type=Path, default=Path("/tmp/fb_t3c_assets/galleon_ocean_world.blend"))
    ap.add_argument("--asset-dir", type=Path, default=Path("/tmp/fb_t3c_assets"))
    ap.add_argument("--modes", nargs="+", default=["pt-undenoised", "pt-denoised", "hybrid-rt"])
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--tier", required=True)
    ap.add_argument("--ref-backend", choices=["METAL", "OPTIX", "CUDA"], default="METAL")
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
    run_vork_t3c_suite(
        vork_bin=args.vork_bin,
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        asset_dir=args.asset_dir,
        modes=args.modes,
        samples=args.samples,
        tier_id=args.tier,
        ref_backend=args.ref_backend,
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
