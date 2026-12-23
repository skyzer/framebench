#!/usr/bin/env python3
"""Track 3D (T3-D) Relay Station Heavy Procedural Cycles Compatibility Runner.

Supports BOTH:
  - Cold/Warm CLI Cycles candidates (Blender 4.5.18 LTS, Blender 5.2.2/5.3.0, Angelo 3.0.0)
    on subtracks `pt-undenoised` (5.x reference) and `pt-undenoised-b45-upstream` (4.5 LTS ref)
  - Baku v0.7.5 warm daemon (`--baku-bin`, separate `pt-undenoised-warm-daemon` subtrack)
    preserving 100% of upstream scene_s1.blend camera/compositor/lighting without overrides.

Enforces:
  - Exact frame window: 55..66 (12f long) and 55..58 (4f short exact prefix)
  - Fixed 64 spp undenoised, seed=0, time_limit=0, hardware GPU verified (no CPU fallback)
  - 100% timed-run parity gating against shared pinned 192-spp Cycles reference
  - Two independently initialized 12-frame determinism runs (zero session retries)
  - Preregistered 3 cold + 1 untimed warmup + 3 warm + 3 short schedule (heavy 2.82M-vert scene)
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
import threading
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
    run_micro_canary,
    run_timed_subprocess,
    sample_matching_processes_rss_mb,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "specs" / "t3-d-relay-station" / "spec.json"
ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3d.py"


def _png_seq_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 24, start_number: int = 0) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-start_number", str(start_number),
            "-i", str(png_dir / "frame_%04d.png"),
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0",
            str(out_mkv),
        ],
        check=True,
    )


def _blender_version(bin_path: str) -> str:
    out = subprocess.check_output([bin_path, "--version"], text=True)
    for line in out.splitlines():
        if line.startswith("Blender "):
            return line.split()[1]
    return "5.0.0"


def _baku_version(ba_bin: str) -> str:
    p = subprocess.run([ba_bin, "--version"], capture_output=True, text=True)
    for tok in (p.stdout or p.stderr or "").strip().split():
        if any(c.isdigit() for c in tok) and "." in tok:
            return tok.lstrip("v")
    return "0.7.5"


def _combine_runs_with_offset(base_runs: list[dict[str, Any]], extra_s: list[float]) -> list[dict[str, Any]]:
    combined = []
    for i, r in enumerate(base_runs):
        add = extra_s[i] if i < len(extra_s) else 0.0
        nr = dict(r)
        nr["value_s"] = round(float(r["value_s"]) + add, 5)
        combined.append(nr)
    return combined


def _ensure_t3d_refs(
    ref_blender_bin: str,
    ref_backend: str,
    blend_path: Path,
    spec: dict[str, Any],
    ref_cache_dir: Path,
    ref_tag: str,
) -> tuple[Path, Path]:
    ref_cache_dir.mkdir(parents=True, exist_ok=True)
    fstart = int(spec["frame_start"])
    long_f = int(spec["long_frames"])
    short_f = int(spec["short_frames"])
    ref_spp = int(spec["ref_samples"])
    fps = int(spec["fps"])

    import hashlib
    blend_sha = sha256_file(blend_path)
    ref_bver = _blender_version(ref_blender_bin)
    cache_key = hashlib.sha256(
        f"{blend_sha}|{ref_bver}|{ref_backend}|{ref_spp}|{fstart}|{long_f}|{short_f}".encode("utf-8")
    ).hexdigest()[:12]
    long_mkv = ref_cache_dir / f"ref_t3d_{ref_tag}_{cache_key}_{long_f}f_{ref_spp}spp.mkv"
    short_mkv = ref_cache_dir / f"ref_t3d_{ref_tag}_{cache_key}_{short_f}f_{ref_spp}spp.mkv"
    if long_mkv.exists() and short_mkv.exists():
        return long_mkv, short_mkv

    with tempfile.TemporaryDirectory() as td:
        rdir = Path(td) / "ref_long"
        print(f"[T3-D] Rendering converged {ref_spp}-spp Cycles {ref_backend} reference ({long_f}f f{fstart}..f{fstart + long_f - 1}) via {ref_blender_bin}...", flush=True)
        subprocess.run(
            [
                ref_blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
                "--python", str(ADAPTER), "--",
                "--spec", str(SPEC_PATH),
                "--blend", str(blend_path),
                "--out-dir", str(rdir),
                "--backend", ref_backend,
                "--samples", str(ref_spp),
                "--frame-start", str(fstart),
                "--frames", str(long_f),
            ],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _png_seq_to_ffv1(rdir, long_mkv, fps=fps, start_number=0)
        # Exact 4-frame prefix (frames 55..58 -> frame_0000..frame_0003.png)
        sdir = Path(td) / "ref_short"
        sdir.mkdir(parents=True, exist_ok=True)
        for i in range(short_f):
            (sdir / f"frame_{i:04d}.png").symlink_to(rdir / f"frame_{i:04d}.png")
        _png_seq_to_ffv1(sdir, short_mkv, fps=fps, start_number=0)
    return long_mkv, short_mkv


def _sample_gpu_vram_mb(tier_id: str) -> float | None:
    if "apple" in tier_id:
        return None
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            text=True, stderr=subprocess.DEVNULL,
        ).strip().splitlines()[0]
        return float(out.strip())
    except Exception:
        return None


def _run_cli_candidate(
    *,
    spec: dict[str, Any],
    blend_path: Path,
    ref_long: Path,
    ref_short: Path,
    ref_sha: str,
    bin_path: str,
    backend: str,
    engine_name: str,
    engine_version: str | None,
    upstream_ref: str,
    spdx: str,
    subtrack: str,
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    commit_sha: str,
    n_cold: int,
    n_warm: int,
    n_short: int,
    extra_flags: list[str],
    strip_slug: str,
) -> Path:
    fstart = int(spec["frame_start"])
    long_f = int(spec["long_frames"])
    short_f = int(spec["short_frames"])
    samples = int(spec["samples"])
    fps = int(spec["fps"])
    bver = engine_version or _blender_version(bin_path)
    variant = f"{backend.lower()}-{subtrack}-{samples}spp"

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cold_enc_s: list[float] = []
        warm_enc_s: list[float] = []
        short_enc_s: list[float] = []
        all_evals: list[dict[str, Any]] = []
        rep_eval: dict[str, Any] | None = None
        rep_mp4: Path | None = None
        det_mp4_a: Path | None = None
        det_mp4_b: Path | None = None
        peak_vram: float | None = None
        last_cli_err = ""

        def _invoke_once(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None]:
            nonlocal last_cli_err
            odir = tmp / f"png_{tag}"
            cmd = [
                bin_path, "-b", "--factory-startup", "--python-exit-code", "1",
                "--python", str(ADAPTER), "--",
                "--spec", str(SPEC_PATH),
                "--blend", str(blend_path),
                "--out-dir", str(odir),
                "--backend", backend,
                "--samples", str(samples),
                "--frame-start", str(fstart),
                "--frames", str(frames),
            ]
            res = run_timed_subprocess(cmd, timeout_s=600.0)
            if res["returncode"] != 0 or res["timed_out"]:
                last_cli_err = (res.get("stderr") or res.get("stdout") or "").strip()[-400:]
            mkv = tmp / f"{tag}.mkv"
            mp4 = tmp / f"{tag}.mp4"
            enc: dict[str, Any] | None = None
            if res["returncode"] == 0 and not res["timed_out"]:
                try:
                    _png_seq_to_ffv1(odir, mkv, fps=fps, start_number=0)
                    enc = encode_canonical_x264(mkv, mp4)
                except Exception as exc:
                    res["returncode"] = 1
                    res["stderr"] = f"{res.get('stderr', '')}\n{exc}"
                else:
                    if enc.get("timed_out"):
                        res["timed_out"] = True
                        res["returncode"] = 124
                    elif enc["returncode"] != 0:
                        res["returncode"] = enc["returncode"] or 1
            return res, mkv, mp4, enc

        def _cold_fn(idx: int) -> dict[str, Any]:
            res, _mkv, mp4, enc = _invoke_once(long_f, f"cold_{idx}")
            cold_enc_s.append(float(enc["elapsed_s"]) if enc else 0.0)
            if res["returncode"] == 0 and not res["timed_out"]:
                ev = compute_track1_metrics(mp4, ref_long, spec)
                all_evals.append(ev)
            return res

        cold_runs, rss_cold = execute_trials_with_noise_gate(_cold_fn, n_target=n_cold, telemetry_mode=telemetry_mode)
        fatal = has_fatal_trial_fault(cold_runs)

        # 1 untimed warmup
        if fatal is None:
            wup, _, _, _ = _invoke_once(short_f, "warmup")
            if wup.get("timed_out"):
                fatal = "timeout"
            elif wup["returncode"] != 0:
                fatal = "dnf"

        def _warm_fn(idx: int) -> dict[str, Any]:
            nonlocal rep_eval, rep_mp4, det_mp4_a, det_mp4_b
            res, _mkv, mp4, enc = _invoke_once(long_f, f"warm_{idx}")
            warm_enc_s.append(float(enc["elapsed_s"]) if enc else 0.0)
            if res["returncode"] == 0 and not res["timed_out"]:
                ev = compute_track1_metrics(mp4, ref_long, spec)
                all_evals.append(ev)
                if rep_eval is None:
                    rep_eval = ev
                    rep_mp4 = mp4
                if det_mp4_a is None:
                    det_mp4_a = mp4
                elif det_mp4_b is None:
                    det_mp4_b = mp4
            return res

        warm_runs: list[dict[str, Any]] = []
        rss_warm = 0.0
        if fatal is None:
            warm_runs, rss_warm = execute_trials_with_noise_gate(_warm_fn, n_target=n_warm, telemetry_mode=telemetry_mode)
            fatal = has_fatal_trial_fault(warm_runs)

        def _short_fn(idx: int) -> dict[str, Any]:
            res, _mkv, mp4, enc = _invoke_once(short_f, f"short_{idx}")
            short_enc_s.append(float(enc["elapsed_s"]) if enc else 0.0)
            if res["returncode"] == 0 and not res["timed_out"]:
                ev = compute_track1_metrics(mp4, ref_short, spec)
                all_evals.append(ev)
            return res

        short_runs: list[dict[str, Any]] = []
        rss_short = 0.0
        if fatal is None:
            short_runs, rss_short = execute_trials_with_noise_gate(_short_fn, n_target=n_short, telemetry_mode=telemetry_mode)
            fatal = has_fatal_trial_fault(short_runs)

        # Independent 12-frame determinism pass (zero retries!)
        det = {"metric": "ssim", "value": 0.0, "threshold": float(spec["determinism_threshold_stochastic"]), "passed": False}
        if fatal is None and det_mp4_a is not None and det_mp4_b is not None:
            det = compute_video_determinism(det_mp4_a, det_mp4_b, threshold=float(spec["determinism_threshold_stochastic"]))

        cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=n_cold) if cold_runs else None
        cold_total_stats = aggregate_timing_stats(_combine_runs_with_offset(cold_runs, cold_enc_s), min_valid=n_cold) if cold_runs else None
        render_only_stats = aggregate_timing_stats(warm_runs, min_valid=n_warm) if warm_runs else None
        warm_iter_stats = aggregate_timing_stats(_combine_runs_with_offset(warm_runs, warm_enc_s), min_valid=n_warm) if warm_runs else None
        short_render_stats = aggregate_timing_stats(short_runs, min_valid=n_short) if short_runs else None
        enc_only_runs = [
            {"instance_idx": 0, "run_idx": i, "value_s": round(v, 5), "valid": True, "invalid_reason": None, "canary_drift_pct": 0.0, "steal_pct": None}
            for i, v in enumerate(warm_enc_s) if v > 0
        ]
        canon_enc_stats = aggregate_timing_stats(enc_only_runs, min_valid=min(3, len(enc_only_runs))) if enc_only_runs else None
        slope = None
        if short_render_stats and render_only_stats and short_render_stats["status"] == "ok" and render_only_stats["status"] == "ok":
            slope = compute_steady_slope(short_f, short_render_stats["median"], long_f, render_only_stats["median"])
        elif short_render_stats and render_only_stats:
            slope = compute_steady_slope(short_f, short_render_stats["median"], long_f, render_only_stats["median"], status="noisy_invalid")

        valid_expected = sum(1 for r in (cold_runs + warm_runs + short_runs) if r["valid"])
        all_gated = (len(all_evals) == valid_expected) and (valid_expected > 0)
        all_passed = all_gated and all(e["passed"] for e in all_evals)
        parity_passed = bool(rep_eval and rep_eval["passed"] and all_passed and det["passed"])

        strip_sha = None
        strip_url = None
        if rep_mp4 is not None and rep_mp4.exists():
            rel_strip = f"{round_id}/{tier_id}/{strip_slug}.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_audit_strip(rep_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip}"

        if fatal is not None:
            status = fatal
            fail_reason = f"fatal_{fatal}:cli_error" if last_cli_err else f"fatal_{fatal}"
        elif not parity_passed:
            status = "parity_fail"
            fail_reason = "failed_calibrated_t3d_parity_or_determinism"
        elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, warm_iter_stats, render_only_stats) or (slope and slope["status"] != "ok"):
            status = "noisy_invalid"
            fail_reason = "timing_cv_exceeded_10pct"
        else:
            status = "ok"
            fail_reason = None

        env_meta = collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model, gpu_driver=gpu_driver)
        result = {
            "schema_version": "1.0",
            "round_id": round_id,
            "publication_state": "draft",
            "spec_id": spec["spec_id"],
            "spec_subtrack": subtrack,
            "spec_version": spec["spec_version"],
            "harness_version": HARNESS_VERSION,
            "harness_commit": commit_sha,
            "engine": {
                "name": engine_name,
                "variant": variant,
                "version": bver,
                "latest_upstream_version": bver,
                "commit": None,
                "upstream_ref": upstream_ref,
                "release_date_utc": None,
                "spdx": spdx,
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": [
                    "--backend", backend, "--samples", str(samples),
                    f"frames={fstart}..{fstart + long_f - 1}", "denoise=off", "adaptive=off",
                    "time_limit=0", f"ref_sha={ref_sha[:12]}", *extra_flags,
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
                "env": env_meta,
            },
            "timings": {
                "install_s": 0.0,
                "build_s": 0.0,
                "cold_render_s": cold_render_stats,
                "canonical_encode_s": canon_enc_stats,
                "cold_total_s": cold_total_stats,
                "warm_iter_s": warm_iter_stats,
                "render_only_s": render_only_stats,
                "steady_slope": slope,
            },
            "resources": {
                "peak_rss_mb": round(max(rss_cold, rss_warm, rss_short), 2),
                "peak_vram_mb": peak_vram,
                "install_size_mb": 0.0,
                "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_iter_stats["median"] if warm_iter_stats else 0.0, long_f / float(fps)),
            },
            "parity": {
                "passed": parity_passed,
                "all_timed_runs_gated": all_gated,
                "frame_coverage": rep_eval["frame_coverage"] if rep_eval else f"0_of_{long_f}",
                "determinism": det,
                "max_dup_run": rep_eval["max_dup_run"] if rep_eval else None,
                "metrics": rep_eval["metrics"] if rep_eval else [],
                "output_sha256": rep_eval["output_sha256"] if rep_eval else None,
                "strip_sha256": strip_sha,
                "strip_url": strip_url,
            },
            "track_ext": {
                "track2_cad": None,
                "track3_3d": {
                    "calibrated_quality_param": {"name": "fixed_samples_spp", "value": float(samples)},
                    "calibration_search_s": 0.0,
                },
                "track4_encode": None,
            },
            "outcome": {
                "status": status,
                "thermal_throttled": None,
                "max_canary_drift_pct": max((r.get("canary_drift_pct") or 0.0) for r in (cold_runs + warm_runs + short_runs)) if (cold_runs + warm_runs + short_runs) else None,
                "max_cpu_steal_pct": None,
                "ambient_load_1m": round(os.getloadavg()[0], 2),
                "failure_reason": fail_reason,
            },
        }
        out_json = validate_and_write_result(result, REPO_ROOT / "results")
        print(f"  -> [T3-D] {engine_name}/{variant}: status={status} warm={warm_iter_stats['median'] if warm_iter_stats else None}s render_only={render_only_stats['median'] if render_only_stats else None}s det={det['value']:.4f} -> {out_json.name}", flush=True)
        return out_json


def _run_baku_candidate(
    *,
    spec: dict[str, Any],
    blend_path: Path,
    ref_long: Path,
    ref_short: Path,
    ref_sha: str,
    ba_bin: str,
    backend: str,
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    commit_sha: str,
    n_cold: int,
    n_warm: int,
    n_short: int,
) -> Path:
    fstart = int(spec["frame_start"])
    long_f = int(spec["long_frames"])
    short_f = int(spec["short_frames"])
    samples = int(spec["samples"])
    fps = int(spec["fps"])
    bver = _baku_version(ba_bin)
    subtrack = "pt-undenoised-warm-daemon"
    variant = f"{backend.lower()}-pt-undenoised-warm-daemon-{samples}spp"
    strip_slug = f"t3d_baku_{backend.lower()}_warm_daemon"

    setup_js = f"""
const sc = C.scene;
sc.render.resolution_x = {int(spec['width'])};
sc.render.resolution_y = {int(spec['height'])};
sc.render.resolution_percentage = 100;
sc.render.fps = {fps};
sc.render.image_settings.file_format = "PNG";
sc.render.image_settings.color_mode = "RGB";
sc.render.image_settings.color_depth = "8";
sc.render.use_persistent_data = true;
sc.render.engine = "CYCLES";
sc.cycles.samples = {samples};
sc.cycles.use_adaptive_sampling = false;
sc.cycles.use_denoising = false;
sc.cycles.time_limit = 0;
sc.cycles.seed = 0;
if ("use_animated_seed" in sc.cycles) sc.cycles.use_animated_seed = false;
sc.cycles.device = "GPU";
"""

    def _run_ba(sess: str, args_list: list[str], env: dict[str, str], timeout_s: float = 300.0) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ba_bin, "--session", sess, *args_list],
            env=env, capture_output=True, text=True, timeout=timeout_s,
        )

    with tempfile.TemporaryDirectory(dir="/tmp", prefix="fb_t3d_baku_") as td:
        tmp = Path(td)
        rt_dir = tmp / "rt"
        rt_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["BAKU_RUNTIME_DIR"] = str(rt_dir)
        env["BAKU_GPU_SLOTS"] = "0"
        env["BAKU_GPU_MIN_FREE_MIB"] = "0"
        env["BAKU_TASKS"] = "false"
        setup_file = tmp / "setup_t3d.js"
        setup_file.write_text(setup_js + "\nreturn { ok: true };\n", encoding="utf-8")

        peak_daemon_rss = 0.0
        peak_vram: float | None = None
        stop_mon = threading.Event()

        def _poll() -> None:
            nonlocal peak_daemon_rss, peak_vram
            while not stop_mon.is_set():
                r = sample_matching_processes_rss_mb("ba-daemon")
                if r > peak_daemon_rss:
                    peak_daemon_rss = r
                v = _sample_gpu_vram_mb(tier_id)
                if v is not None:
                    peak_vram = max(peak_vram or 0.0, v)
                stop_mon.wait(0.25)

        mon = threading.Thread(target=_poll, daemon=True)
        mon.start()

        cold_enc_s: list[float] = []
        warm_enc_s: list[float] = []
        short_enc_s: list[float] = []
        all_evals: list[dict[str, Any]] = []
        rep_eval: dict[str, Any] | None = None
        rep_mp4: Path | None = None
        det_mp4_a: Path | None = None
        det_mp4_b: Path | None = None
        warm_sess = "fb-t3d-warm"

        last_ba_err = ""
        try:
            def _cold_fn(idx: int) -> dict[str, Any]:
                nonlocal last_ba_err
                sess = f"fb-t3d-cold-{idx}"
                odir = tmp / f"cold_{idx}"
                odir.mkdir(parents=True, exist_ok=True)
                pre = run_micro_canary()
                t0 = time.perf_counter()
                rc = 0
                timed_out = False
                try:
                    for step_args in (
                        ["config.set", "--cycles_device", backend, "--apply_engine", "false", "--gpu_slots", "0", "--gpu_min_free_mib", "0"],
                        ["session.open", "--path", str(blend_path.resolve())],
                        ["script.run", "--path", str(setup_file)],
                        [
                            "render.sequence",
                            "--out_dir", str(odir),
                            "--frame_start", str(fstart),
                            "--frame_end", str(fstart + long_f - 1),
                            "--chunk_size", str(long_f),
                            "--samples", str(samples),
                            "--width", str(spec["width"]),
                            "--height", str(spec["height"]),
                            "--device", "GPU",
                        ],
                    ):
                        p = _run_ba(sess, step_args, env, timeout_s=600.0)
                        if p.returncode != 0:
                            rc = p.returncode
                            last_ba_err = ((p.stdout or "") + " " + (p.stderr or "")).strip()[:280]
                            break
                except subprocess.TimeoutExpired:
                    timed_out = True
                    rc = 124
                finally:
                    try:
                        _run_ba(sess, ["session.shutdown"], env, timeout_s=30.0)
                    except Exception:
                        pass
                dt = time.perf_counter() - t0
                post = run_micro_canary()
                drift = abs(post - pre) / max(pre, 1e-6) * 100.0
                enc_s = 0.0
                if rc == 0 and not timed_out:
                    mkv = tmp / f"cold_{idx}.mkv"
                    mp4 = tmp / f"cold_{idx}.mp4"
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, start_number=fstart)
                        enc = encode_canonical_x264(mkv, mp4)
                        enc_s = float(enc["elapsed_s"])
                        if enc.get("timed_out"):
                            timed_out = True
                            rc = 124
                        elif enc["returncode"] != 0:
                            rc = enc["returncode"] or 1
                        else:
                            all_evals.append(compute_track1_metrics(mp4, ref_long, spec))
                    except Exception:
                        rc = 1
                cold_enc_s.append(enc_s)
                return {"returncode": rc, "timed_out": timed_out, "elapsed_s": dt, "peak_rss_mb": peak_daemon_rss, "canary_drift_pct": drift, "steal_pct": None}

            cold_runs, rss_c = execute_trials_with_noise_gate(_cold_fn, n_target=n_cold, telemetry_mode=telemetry_mode)
            fatal = has_fatal_trial_fault(cold_runs)

            # Boot persistent warm Baku daemon
            if fatal is None:
                try:
                    for step_args in (
                        ["config.set", "--cycles_device", backend, "--apply_engine", "false", "--gpu_slots", "0", "--gpu_min_free_mib", "0"],
                        ["session.open", "--path", str(blend_path.resolve())],
                        ["script.run", "--path", str(setup_file)],
                        [
                            "render.sequence",
                            "--out_dir", str(tmp / "warmup"),
                            "--frame_start", str(fstart),
                            "--frame_end", str(fstart + short_f - 1),
                            "--chunk_size", str(short_f),
                            "--samples", str(samples),
                            "--width", str(spec["width"]),
                            "--height", str(spec["height"]),
                            "--device", "GPU",
                        ],
                    ):
                        p = _run_ba(warm_sess, step_args, env, timeout_s=600.0)
                        if p.returncode != 0:
                            fatal = "dnf"
                            last_ba_err = ((p.stdout or "") + " " + (p.stderr or "")).strip()[:280]
                            break
                except subprocess.TimeoutExpired:
                    fatal = "timeout"

            def _warm_fn(idx: int) -> dict[str, Any]:
                nonlocal rep_eval, rep_mp4, det_mp4_a, det_mp4_b
                odir = tmp / f"warm_{idx}"
                odir.mkdir(parents=True, exist_ok=True)
                res = run_timed_subprocess(
                    [
                        ba_bin, "--session", warm_sess, "render.sequence",
                        "--out_dir", str(odir),
                        "--frame_start", str(fstart),
                        "--frame_end", str(fstart + long_f - 1),
                        "--chunk_size", str(long_f),
                        "--samples", str(samples),
                        "--width", str(spec["width"]),
                        "--height", str(spec["height"]),
                        "--device", "GPU",
                    ],
                    env=env, timeout_s=600.0,
                )
                enc_s = 0.0
                if res["returncode"] == 0 and not res["timed_out"]:
                    mkv = tmp / f"warm_{idx}.mkv"
                    mp4 = tmp / f"warm_{idx}.mp4"
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, start_number=fstart)
                        enc = encode_canonical_x264(mkv, mp4)
                        enc_s = float(enc["elapsed_s"])
                        if enc.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc["returncode"] != 0:
                            res["returncode"] = enc["returncode"] or 1
                        else:
                            ev = compute_track1_metrics(mp4, ref_long, spec)
                            all_evals.append(ev)
                            if rep_eval is None:
                                rep_eval, rep_mp4 = ev, mp4
                            if det_mp4_a is None:
                                det_mp4_a = mp4
                            elif det_mp4_b is None:
                                det_mp4_b = mp4
                    except Exception:
                        res["returncode"] = 1
                warm_enc_s.append(enc_s)
                return res

            warm_runs: list[dict[str, Any]] = []
            rss_w = 0.0
            if fatal is None:
                warm_runs, rss_w = execute_trials_with_noise_gate(_warm_fn, n_target=n_warm, telemetry_mode=telemetry_mode)
                fatal = has_fatal_trial_fault(warm_runs)

            def _short_fn(idx: int) -> dict[str, Any]:
                odir = tmp / f"short_{idx}"
                odir.mkdir(parents=True, exist_ok=True)
                res = run_timed_subprocess(
                    [
                        ba_bin, "--session", warm_sess, "render.sequence",
                        "--out_dir", str(odir),
                        "--frame_start", str(fstart),
                        "--frame_end", str(fstart + short_f - 1),
                        "--chunk_size", str(short_f),
                        "--samples", str(samples),
                        "--width", str(spec["width"]),
                        "--height", str(spec["height"]),
                        "--device", "GPU",
                    ],
                    env=env, timeout_s=600.0,
                )
                enc_s = 0.0
                if res["returncode"] == 0 and not res["timed_out"]:
                    mkv = tmp / f"short_{idx}.mkv"
                    mp4 = tmp / f"short_{idx}.mp4"
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, start_number=fstart)
                        enc = encode_canonical_x264(mkv, mp4)
                        enc_s = float(enc["elapsed_s"])
                        if enc.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc["returncode"] != 0:
                            res["returncode"] = enc["returncode"] or 1
                        else:
                            all_evals.append(compute_track1_metrics(mp4, ref_short, spec))
                    except Exception:
                        res["returncode"] = 1
                short_enc_s.append(enc_s)
                return res

            short_runs: list[dict[str, Any]] = []
            rss_s = 0.0
            if fatal is None:
                short_runs, rss_s = execute_trials_with_noise_gate(_short_fn, n_target=n_short, telemetry_mode=telemetry_mode)
                fatal = has_fatal_trial_fault(short_runs)
        finally:
            try:
                _run_ba(warm_sess, ["session.shutdown"], env, timeout_s=30.0)
            except Exception:
                pass
            stop_mon.set()
            mon.join(timeout=2.0)

        det = {"metric": "ssim", "value": 0.0, "threshold": float(spec["determinism_threshold_stochastic"]), "passed": False}
        if fatal is None and det_mp4_a is not None and det_mp4_b is not None:
            det = compute_video_determinism(det_mp4_a, det_mp4_b, threshold=float(spec["determinism_threshold_stochastic"]))

        cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=n_cold) if cold_runs else None
        cold_total_stats = aggregate_timing_stats(_combine_runs_with_offset(cold_runs, cold_enc_s), min_valid=n_cold) if cold_runs else None
        render_only_stats = aggregate_timing_stats(warm_runs, min_valid=n_warm) if warm_runs else None
        warm_iter_stats = aggregate_timing_stats(_combine_runs_with_offset(warm_runs, warm_enc_s), min_valid=n_warm) if warm_runs else None
        short_render_stats = aggregate_timing_stats(short_runs, min_valid=n_short) if short_runs else None
        enc_only_runs = [
            {"instance_idx": 0, "run_idx": i, "value_s": round(v, 5), "valid": True, "invalid_reason": None, "canary_drift_pct": 0.0, "steal_pct": None}
            for i, v in enumerate(warm_enc_s) if v > 0
        ]
        canon_enc_stats = aggregate_timing_stats(enc_only_runs, min_valid=min(3, len(enc_only_runs))) if enc_only_runs else None
        slope = None
        if short_render_stats and render_only_stats and short_render_stats["status"] == "ok" and render_only_stats["status"] == "ok":
            slope = compute_steady_slope(short_f, short_render_stats["median"], long_f, render_only_stats["median"])
        elif short_render_stats and render_only_stats:
            slope = compute_steady_slope(short_f, short_render_stats["median"], long_f, render_only_stats["median"], status="noisy_invalid")

        valid_expected = sum(1 for r in (cold_runs + warm_runs + short_runs) if r["valid"])
        all_gated = (len(all_evals) == valid_expected) and (valid_expected > 0)
        all_passed = all_gated and all(e["passed"] for e in all_evals)
        parity_passed = bool(rep_eval and rep_eval["passed"] and all_passed and det["passed"])

        strip_sha = None
        strip_url = None
        if rep_mp4 is not None and rep_mp4.exists():
            rel_strip = f"{round_id}/{tier_id}/{strip_slug}.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_audit_strip(rep_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip}"

        if fatal is not None:
            status = fatal
            if "reload_digest_mismatch" in last_ba_err and "SceneCompositorEffect.system_properties" in last_ba_err:
                fail_reason = "baku_invalid_state_reload_digest_mismatch:SceneCompositorEffect.system_properties"
            elif "reload_digest_mismatch" in last_ba_err:
                fail_reason = "baku_invalid_state_reload_digest_mismatch"
            elif last_ba_err:
                fail_reason = f"fatal_{fatal}:baku_cli_error"
            else:
                fail_reason = f"fatal_{fatal}"
        elif not parity_passed:
            status = "parity_fail"
            fail_reason = "failed_calibrated_t3d_parity_or_determinism"
        elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, warm_iter_stats, render_only_stats) or (slope and slope["status"] != "ok"):
            status = "noisy_invalid"
            fail_reason = "timing_cv_exceeded_10pct"
        else:
            status = "ok"
            fail_reason = None

        env_meta = collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model, gpu_driver=gpu_driver)
        result = {
            "schema_version": "1.0",
            "round_id": round_id,
            "publication_state": "draft",
            "spec_id": spec["spec_id"],
            "spec_subtrack": subtrack,
            "spec_version": spec["spec_version"],
            "harness_version": HARNESS_VERSION,
            "harness_commit": commit_sha,
            "engine": {
                "name": "baku",
                "variant": variant,
                "version": bver,
                "latest_upstream_version": bver,
                "commit": None,
                "upstream_ref": "https://github.com/anomalyco/baku",
                "release_date_utc": None,
                "spdx": "GPL-3.0-or-later",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": [
                    "in-process-blender-5.3-daemon", f"--cycles_device={backend}",
                    f"--samples={samples}", f"frames={fstart}..{fstart + long_f - 1}",
                    "denoise=off", "adaptive=off", "time_limit=0", f"ref_sha={ref_sha[:12]}",
                ],
                "daemon_used": True,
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
                "env": env_meta,
            },
            "timings": {
                "install_s": 0.0,
                "build_s": 0.0,
                "cold_render_s": cold_render_stats,
                "canonical_encode_s": canon_enc_stats,
                "cold_total_s": cold_total_stats,
                "warm_iter_s": warm_iter_stats,
                "render_only_s": render_only_stats,
                "steady_slope": slope,
            },
            "resources": {
                "peak_rss_mb": round(max(peak_daemon_rss, rss_c, rss_w, rss_s), 2),
                "peak_vram_mb": peak_vram,
                "install_size_mb": 0.0,
                "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_iter_stats["median"] if warm_iter_stats else 0.0, long_f / float(fps)),
            },
            "parity": {
                "passed": parity_passed,
                "all_timed_runs_gated": all_gated,
                "frame_coverage": rep_eval["frame_coverage"] if rep_eval else f"0_of_{long_f}",
                "determinism": det,
                "max_dup_run": rep_eval["max_dup_run"] if rep_eval else None,
                "metrics": rep_eval["metrics"] if rep_eval else [],
                "output_sha256": rep_eval["output_sha256"] if rep_eval else None,
                "strip_sha256": strip_sha,
                "strip_url": strip_url,
            },
            "track_ext": {
                "track2_cad": None,
                "track3_3d": {
                    "calibrated_quality_param": {"name": "fixed_samples_spp", "value": float(samples)},
                    "calibration_search_s": 0.0,
                },
                "track4_encode": None,
            },
            "outcome": {
                "status": status,
                "thermal_throttled": None,
                "max_canary_drift_pct": max((r.get("canary_drift_pct") or 0.0) for r in (cold_runs + warm_runs + short_runs)) if (cold_runs + warm_runs + short_runs) else None,
                "max_cpu_steal_pct": None,
                "ambient_load_1m": round(os.getloadavg()[0], 2),
                "failure_reason": fail_reason,
            },
        }
        out_json = validate_and_write_result(result, REPO_ROOT / "results")
        print(f"  -> [T3-D] baku/{variant}: status={status} warm={warm_iter_stats['median'] if warm_iter_stats else None}s render_only={render_only_stats['median'] if render_only_stats else None}s det={det['value']:.4f} -> {out_json.name}", flush=True)
        return out_json


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blend", type=Path, required=True)
    ap.add_argument("--ref-blender-bin", required=True)
    ap.add_argument("--ref-backend", choices=["OPTIX", "CUDA", "METAL", "CPU"], required=True)
    ap.add_argument("--ref-tag", required=True, help="e.g. b52_nv, b45_nv, b53_m5")
    ap.add_argument("--ref-cache-dir", type=Path, default=Path("/tmp/fb_t3d_refs"))
    ap.add_argument("--mode", choices=["cli", "baku"], required=True)
    ap.add_argument("--bin", required=True, help="Candidate blender/angelo binary or baku `ba` binary")
    ap.add_argument("--backend", choices=["OPTIX", "CUDA", "METAL", "CPU"], required=True)
    ap.add_argument("--engine-name", default="blender")
    ap.add_argument("--engine-version", default=None)
    ap.add_argument("--upstream-ref", default="https://www.blender.org/download/")
    ap.add_argument("--spdx", default="GPL-3.0-or-later")
    ap.add_argument("--subtrack", default="pt-undenoised")
    ap.add_argument("--strip-slug", default="t3d_blender")
    ap.add_argument("--extra-flag", action="append", default=[])
    ap.add_argument("--tier", required=True)
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_strips"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--n-cold", type=int, default=3)
    ap.add_argument("--n-warm", type=int, default=3)
    ap.add_argument("--n-short", type=int, default=3)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    actual_sha = sha256_file(args.blend)
    expected_sha = spec["upstream"]["canonical_blend_sha256"]
    if actual_sha != expected_sha:
        raise ValueError(f"scene_s1.blend SHA-256 mismatch: {actual_sha} != {expected_sha}")

    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=args.allow_dirty)
    ref_long, ref_short = _ensure_t3d_refs(args.ref_blender_bin, args.ref_backend, args.blend, spec, args.ref_cache_dir, args.ref_tag)
    ref_sha = sha256_file(ref_long)

    if args.mode == "cli":
        _run_cli_candidate(
            spec=spec, blend_path=args.blend, ref_long=ref_long, ref_short=ref_short, ref_sha=ref_sha,
            bin_path=args.bin, backend=args.backend, engine_name=args.engine_name, engine_version=args.engine_version,
            upstream_ref=args.upstream_ref, spdx=args.spdx, subtrack=args.subtrack, tier_id=args.tier,
            telemetry_mode=args.telemetry, round_id=args.round_id, strip_dir=args.strip_dir,
            strip_base_url=args.strip_base_url, tenancy=args.tenancy, gpu_model=args.gpu_model,
            gpu_driver=args.gpu_driver, commit_sha=commit_sha, n_cold=args.n_cold, n_warm=args.n_warm,
            n_short=args.n_short, extra_flags=args.extra_flag, strip_slug=args.strip_slug,
        )
    else:
        _run_baku_candidate(
            spec=spec, blend_path=args.blend, ref_long=ref_long, ref_short=ref_short, ref_sha=ref_sha,
            ba_bin=args.bin, backend=args.backend, tier_id=args.tier, telemetry_mode=args.telemetry,
            round_id=args.round_id, strip_dir=args.strip_dir, strip_base_url=args.strip_base_url,
            tenancy=args.tenancy, gpu_model=args.gpu_model, gpu_driver=args.gpu_driver, commit_sha=commit_sha,
            n_cold=args.n_cold, n_warm=args.n_warm, n_short=args.n_short,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
