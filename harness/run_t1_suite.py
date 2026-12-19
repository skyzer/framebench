#!/usr/bin/env python3
"""Unified Track 1 (T1-A) multi-engine benchmark suite runner.

Runs real full-length (600f + 150f slope) benchmarks for:
  - fframes (skia-cpu, tiny-skia, skia-gpu)
  - playwright-canvas (chromium-cdp)
  - ffmpeg (unranked encode-floor-canonical-x264)

Every timed run (cold, warm mutated, render-only, slope) is verified against a
non-ranked 2x SSAA lossless FFV1 Pillow reference, emits a schema-validated
PII-scrubbed result.v1.json receipt, and writes a harness-owned 4x3 PNG strip.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import secrets
import shutil
import subprocess
import sys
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
    hash_text,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO_ROOT / "specs" / "t1-a-explainer-core"
sys.path.insert(0, str(SPEC_DIR))
from mutation_generator import generate_mutation  # noqa: E402
from reference_renderer import render_reference_ffv1, synthesize_cc0_audio_wav  # noqa: E402


def _dir_size_mb(p: Path) -> float:
    if not p.exists():
        return 0.0
    if p.is_file():
        return round(p.stat().st_size / (1024 * 1024), 2)
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def _find_chromium_executable() -> str | None:
    if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"):
        return os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE"]
    cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    if cache.exists():
        for pat in ("chromium_headless_shell-*/chrome-headless-shell-mac-arm64/chrome-headless-shell",
                    "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium"):
            matches = sorted(cache.glob(pat))
            if matches:
                return str(matches[-1])
    return None


def _run_engine_once(
    engine_key: str,
    spec_path: Path,
    out_path: Path,
    num_frames: int,
    mode: str,
    audio_wav: Path | None,
    ref_mkv_for_floor: Path | None = None,
) -> dict[str, Any]:
    if engine_key == "ffmpeg-floor":
        assert ref_mkv_for_floor is not None
        if mode == "ffv1":
            return {"returncode": 0, "timed_out": False, "elapsed_s": 0.0, "peak_rss_mb": 0.0, "canary_drift_pct": 0.0, "steal_pct": None}
        return encode_canonical_x264(ref_mkv_for_floor, out_path, audio_wav=audio_wav)

    if engine_key.startswith("fframes-"):
        renderer_map = {"fframes-tiny-skia": "cpu", "fframes-skia-cpu": "skia-cpu", "fframes-skia-gpu": "gpu"}
        renderer = renderer_map[engine_key]
        bin_p = REPO_ROOT / "engines" / "fframes" / "target" / "release" / "framebench-fframes-t1a"
        cmd = [
            str(bin_p),
            "--spec",
            str(spec_path),
            "--repo-root",
            str(REPO_ROOT),
            "--frames",
            str(num_frames),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        cmd.extend(["render", "-o", str(out_path), "--renderer", renderer])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT)

    if engine_key == "playwright-canvas":
        env = dict(os.environ)
        exe = _find_chromium_executable()
        if exe:
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = exe
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "playwright-canvas" / "render.mjs"),
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    raise ValueError(f"Unsupported engine_key: {engine_key}")


def _engine_metadata(engine_key: str) -> dict[str, Any]:
    if engine_key.startswith("fframes-"):
        renderer = engine_key.removeprefix("fframes-")
        lock_p = REPO_ROOT / "engines" / "fframes" / "Cargo.lock"
        bin_p = REPO_ROOT / "engines" / "fframes" / "target" / "release" / "framebench-fframes-t1a"
        return {
            "meta": {
                "name": "fframes",
                "variant": f"{renderer}-canonical-x264",
                "version": "1.5.0",
                "latest_upstream_version": "1.5.0",
                "commit": None,
                "upstream_ref": "https://crates.io/crates/fframes/1.5.0",
                "release_date_utc": None,
                "spdx": "MIT",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["--renderer", renderer, "--mode", "x264", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(bin_p),
            "build_s": 0.0,
        }
    if engine_key == "playwright-canvas":
        lock_p = REPO_ROOT / "engines" / "playwright-canvas" / "package-lock.json"
        pkg = json.loads((REPO_ROOT / "engines" / "playwright-canvas" / "package.json").read_text(encoding="utf-8"))
        pw_ver = str(pkg.get("dependencies", {}).get("playwright", "1.58.0")).lstrip("^~")
        return {
            "meta": {
                "name": "playwright-canvas",
                "variant": "chromium-cdp-canonical-x264",
                "version": pw_ver,
                "latest_upstream_version": None,
                "commit": None,
                "upstream_ref": "https://playwright.dev/",
                "release_date_utc": None,
                "spdx": "Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["--disable-lcd-text", "--font-render-hinting=none", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(REPO_ROOT / "engines" / "playwright-canvas" / "node_modules"),
            "build_s": 0.0,
        }
    if engine_key == "ffmpeg-floor":
        ff_ver = run_timed_subprocess(["ffmpeg", "-version"])["stdout"].splitlines()[0].split()[2]
        return {
            "meta": {
                "name": "ffmpeg",
                "variant": "encode-floor-canonical-x264",
                "version": ff_ver,
                "latest_upstream_version": None,
                "commit": None,
                "upstream_ref": "https://ffmpeg.org/download.html",
                "release_date_utc": None,
                "spdx": "GPL-2.0-or-later",
                "codec_license_flags": ["libx264-gpl-encode-floor"],
                "adapter_author": "maintainer",
                "flags": ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": None,
                "image_digest": None,
            },
            "install_size_mb": 0.0,
            "build_s": 0.0,
        }
    raise ValueError(engine_key)


def run_suite(
    engines: list[str],
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    short_frames: int,
    long_frames: int,
    n_cold: int,
    n_warm: int,
    n_ro: int,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
) -> list[Path]:
    spec = json.loads((SPEC_DIR / "spec.json").read_text(encoding="utf-8"))
    assert spec.get("thresholds"), "Spec thresholds missing; run calibrate_spec.py first."

    round_seed = f"{round_id}:{secrets.token_hex(16)}"
    nonce = secrets.token_bytes(32)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        print(f"[T1-A] Generating shared audio & 2x SSAA FFV1 references ({short_frames}f / {long_frames}f)...", flush=True)
        audio_long = synthesize_cc0_audio_wav(tmp / "audio_long.wav", long_frames / float(spec["fps"]))
        audio_short = synthesize_cc0_audio_wav(tmp / "audio_short.wav", short_frames / float(spec["fps"]))

        base_spec_path = tmp / "spec_base.json"
        base_spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")

        ref_long = render_reference_ffv1(spec, tmp / "ref_long.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)
        ref_short = render_reference_ffv1(spec, tmp / "ref_short.mkv", REPO_ROOT, num_frames=short_frames, supersample=2)

        # Render-only parity check spec (lossless FFV1 has no x264 tags / audio)
        ro_spec = json.loads(json.dumps(spec))
        ro_spec["require_audio"] = False

        # Generate N_warm + 3 unique procedural mutations & their lossless references in parallel
        warm_specs: list[dict[str, Any]] = []
        warm_spec_paths: list[Path] = []
        for i in range(n_warm + 3):
            ms = generate_mutation(spec, round_seed, i)
            mp = tmp / f"spec_warm_{i}.json"
            mp.write_text(json.dumps(ms, indent=2), encoding="utf-8")
            warm_specs.append(ms)
            warm_spec_paths.append(mp)

        def _build_warm_ref(i: int) -> Path:
            return render_reference_ffv1(warm_specs[i], tmp / f"ref_warm_{i}.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)

        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2)) as pool:
            warm_refs = list(pool.map(_build_warm_ref, range(len(warm_specs))))
        print(f"[T1-A] Ready: {len(warm_refs)} mutated references built.", flush=True)

        for eng in engines:
            print(f"\n=== Benchmarking {eng} ({long_frames}f + {short_frames}f slope) ===", flush=True)
            info = _engine_metadata(eng)
            eng_dir = tmp / eng
            eng_dir.mkdir(parents=True, exist_ok=True)
            all_passed = True
            fail_reasons: list[str] = []
            last_parity: dict[str, Any] | None = None
            last_mp4: Path | None = None

            def _cold_trial(idx: int) -> dict[str, Any]:
                nonlocal all_passed, last_parity, last_mp4
                out_mp4 = eng_dir / f"cold_{idx}.mp4"
                res = _run_engine_once(eng, base_spec_path, out_mp4, long_frames, "x264", audio_long, ref_long)
                if res["returncode"] == 0:
                    ev = compute_track1_metrics(out_mp4, ref_long, spec, harness_nonce=nonce)
                    if not ev["passed"]:
                        all_passed = False
                        fail_reasons.append(f"cold_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                    last_parity = ev
                    last_mp4 = out_mp4
                return res

            cold_runs, rss_cold = execute_trials_with_noise_gate(
                _cold_trial, n_target=n_cold, telemetry_mode=telemetry_mode
            )
            print(f"  [cold] {[round(r['value_s'], 3) for r in cold_runs]} passed={all_passed}", flush=True)

            # 1 untimed warmup on warm_0
            _run_engine_once(eng, warm_spec_paths[0], eng_dir / "warmup.mp4", long_frames, "x264", audio_long, warm_refs[0])

            def _warm_trial(idx: int) -> dict[str, Any]:
                nonlocal all_passed
                mi = min(idx + 1, len(warm_refs) - 1)
                out_mp4 = eng_dir / f"warm_{idx}.mp4"
                res = _run_engine_once(eng, warm_spec_paths[mi], out_mp4, long_frames, "x264", audio_long, warm_refs[mi])
                if res["returncode"] == 0:
                    ev = compute_track1_metrics(out_mp4, warm_refs[mi], warm_specs[mi], harness_nonce=nonce)
                    if not ev["passed"]:
                        all_passed = False
                        fail_reasons.append(f"warm_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            warm_runs, rss_warm = execute_trials_with_noise_gate(
                _warm_trial, n_target=n_warm, telemetry_mode=telemetry_mode
            )
            print(f"  [warm] {[round(r['value_s'], 3) for r in warm_runs]} passed={all_passed}", flush=True)

            # Render-only (lossless FFV1) runs (skip for ffmpeg-floor)
            ro_stats = None
            rss_ro = 0.0
            ro_runs: list[dict[str, Any]] = []
            if eng != "ffmpeg-floor":
                def _ro_trial(idx: int) -> dict[str, Any]:
                    nonlocal all_passed
                    out_mkv = eng_dir / f"ro_{idx}.mkv"
                    res = _run_engine_once(eng, base_spec_path, out_mkv, long_frames, "ffv1", None, ref_long)
                    if res["returncode"] == 0:
                        ev = compute_track1_metrics(
                            out_mkv, ref_long, ro_spec, harness_nonce=nonce, check_container_tags=False
                        )
                        if not ev["passed"]:
                            all_passed = False
                            fail_reasons.append(f"ro_{idx}:{[m for m in ev['metrics'] if not m['passed']]}")
                    return res

                ro_runs, rss_ro = execute_trials_with_noise_gate(
                    _ro_trial, n_target=n_ro, telemetry_mode=telemetry_mode
                )
                ro_stats = aggregate_timing_stats(ro_runs, min_valid=n_ro)
                print(f"  [render-only] {[round(r['value_s'], 3) for r in ro_runs]} passed={all_passed}", flush=True)

            # Short slope runs (150f)
            def _short_trial(idx: int) -> dict[str, Any]:
                nonlocal all_passed
                out_mp4 = eng_dir / f"short_{idx}.mp4"
                res = _run_engine_once(eng, base_spec_path, out_mp4, short_frames, "x264", audio_short, ref_short)
                if res["returncode"] == 0:
                    ev = compute_track1_metrics(out_mp4, ref_short, spec, harness_nonce=nonce)
                    if not ev["passed"]:
                        all_passed = False
                        fail_reasons.append(f"short_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            short_runs, rss_short = execute_trials_with_noise_gate(
                _short_trial, n_target=3, telemetry_mode=telemetry_mode
            )

            # Determinism check (2 runs on identical warm_0 mutation)
            det_a, det_b = eng_dir / "det_a.mp4", eng_dir / "det_b.mp4"
            _run_engine_once(eng, warm_spec_paths[0], det_a, long_frames, "x264", audio_long, warm_refs[0])
            _run_engine_once(eng, warm_spec_paths[0], det_b, long_frames, "x264", audio_long, warm_refs[0])
            det = compute_video_determinism(det_a, det_b)
            if not det["passed"]:
                all_passed = False
                fail_reasons.append(f"determinism:{det['value']}")

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=n_cold)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=n_warm)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            slope = compute_steady_slope(
                short_frames,
                short_stats["median"],
                long_frames,
                warm_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
            )

            assert last_parity is not None and last_mp4 is not None
            rel_strip = Path(round_id) / tier_id / f"t1a_{eng}.png"
            strip_path = strip_dir / rel_strip
            strip_sha = generate_audit_strip(last_mp4, strip_path)
            strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"

            all_runs = cold_runs + warm_runs + short_runs + ro_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs)
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            max_steal = max(steals) if steals else None

            status = "ok"
            if not all_passed:
                status = "parity_fail"
            elif any(s is not None and s["status"] != "ok" for s in (cold_stats, warm_stats, ro_stats, slope)):
                status = "noisy_invalid"

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": spec["spec_id"],
                "spec_subtrack": spec["spec_subtrack"],
                "spec_version": spec["spec_version"],
                "harness_version": HARNESS_VERSION,
                "harness_commit": git_head_sha(REPO_ROOT, allow_dirty=allow_dirty),
                "engine": info["meta"],
                "run": {
                    "timestamp_utc": utc_now_iso(),
                    "tier_id": tier_id,
                    "provenance": "maintainer-run",
                    "telemetry_mode": telemetry_mode,
                    "encode_profile_id": CANONICAL_ENCODE_PROFILE_ID,
                    "mutation_seed_sha256": hash_text(round_seed),
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": info["build_s"],
                    "cold_render_s": None,
                    "canonical_encode_s": warm_stats if eng == "ffmpeg-floor" else None,
                    "cold_total_s": cold_stats,
                    "warm_iter_s": warm_stats,
                    "render_only_s": ro_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short, rss_ro),
                    "peak_vram_mb": None,
                    "install_size_mb": info["install_size_mb"],
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(
                        tier_id, warm_stats["median"], long_frames / float(spec["fps"])
                    ),
                },
                "parity": {
                    "passed": all_passed,
                    "all_timed_runs_gated": True,
                    "frame_coverage": last_parity["frame_coverage"],
                    "determinism": det,
                    "max_dup_run": last_parity["max_dup_run"],
                    "metrics": last_parity["metrics"],
                    "output_sha256": sha256_file(last_mp4),
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {"track2_cad": None, "track3_3d": None, "track4_encode": None},
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": max_steal,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": None if status == "ok" else "; ".join(fail_reasons[:3]) or f"status={status}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            print(
                f"  -> {eng}: status={status} warm={warm_stats['median']:.3f}s cold={cold_stats['median']:.3f}s "
                f"ro={(ro_stats['median'] if ro_stats else 0.0):.3f}s slope={slope['steady_fps']:.1f}fps -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--engines",
        nargs="+",
        default=["fframes-skia-cpu", "fframes-tiny-skia", "fframes-skia-gpu", "playwright-canvas", "ffmpeg-floor"],
    )
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--short-frames", type=int, default=150)
    ap.add_argument("--long-frames", type=int, default=600)
    ap.add_argument("--n-cold", type=int, default=3)
    ap.add_argument("--n-warm", type=int, default=5)
    ap.add_argument("--n-ro", type=int, default=3)
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_suite(
        engines=args.engines,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        short_frames=args.short_frames,
        long_frames=args.long_frames,
        n_cold=args.n_cold,
        n_warm=args.n_warm,
        n_ro=args.n_ro,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
