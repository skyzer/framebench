#!/usr/bin/env python3
"""Execute real Milestone 1 (T1-A) benchmark runs and emit schema-verified result.v1.json receipts."""
from __future__ import annotations

import argparse
import json
import secrets
import sys
import tempfile
from pathlib import Path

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


def run_ffmpeg_encode_floor(
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    short_frames: int,
    long_frames: int,
    n_cold: int = 3,
    n_warm: int = 5,
    network_isolated: bool = False,
    tenancy: str = "local",
    cloud_provider: str | None = None,
    cloud_sku: str | None = None,
    cloud_region: str | None = None,
    allow_dirty: bool = False,
    strip_out_dir: Path | None = None,
) -> Path:
    """Measure the unranked FFmpeg canonical libx264 encode floor on T1-A."""
    spec = json.loads((SPEC_DIR / "spec.json").read_text(encoding="utf-8"))
    assert spec.get("thresholds"), "Run specs/t1-a-explainer-core/calibrate_spec.py first to freeze thresholds!"

    round_seed = f"{round_id}:{secrets.token_hex(16)}"
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        audio_long = synthesize_cc0_audio_wav(tmp / "audio_long.wav", long_frames / float(spec["fps"]))
        audio_short = synthesize_cc0_audio_wav(tmp / "audio_short.wav", short_frames / float(spec["fps"]))

        # Render canonical long & short lossless FFV1 references
        ref_long = render_reference_ffv1(spec, tmp / "ref_long.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)
        ref_short = render_reference_ffv1(spec, tmp / "ref_short.mkv", REPO_ROOT, num_frames=short_frames, supersample=2)

        # Pre-render procedural warm mutation references (matched supersample=2 for apples-to-apples slope)
        warm_specs = [generate_mutation(spec, round_seed, i) for i in range(n_warm + 3)]
        warm_refs = [
            render_reference_ffv1(ms, tmp / f"ref_warm_{i}.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)
            for i, ms in enumerate(warm_specs)
        ]

        nonce = secrets.token_bytes(32)
        all_passed = True
        last_parity: dict | None = None
        last_mp4: Path | None = None

        # Cold trials (zero warmup)
        def _cold_trial(idx: int) -> dict:
            nonlocal all_passed, last_parity, last_mp4
            out_mp4 = tmp / f"cold_{idx}.mp4"
            res = encode_canonical_x264(ref_long, out_mp4, audio_wav=audio_long)
            if res["returncode"] == 0:
                ev = compute_track1_metrics(out_mp4, ref_long, spec, harness_nonce=nonce)
                if not ev["passed"]:
                    all_passed = False
                last_parity = ev
                last_mp4 = out_mp4
            return res

        cold_runs, rss_cold = execute_trials_with_noise_gate(
            _cold_trial, n_target=n_cold, telemetry_mode=telemetry_mode
        )

        # 1 untimed warmup + N warm mutated trials
        encode_canonical_x264(warm_refs[0], tmp / "warmup.mp4", audio_wav=audio_long)

        def _warm_trial(idx: int) -> dict:
            nonlocal all_passed
            ref_i = warm_refs[min(idx + 1, len(warm_refs) - 1)]
            spec_i = warm_specs[min(idx + 1, len(warm_specs) - 1)]
            out_mp4 = tmp / f"warm_{idx}.mp4"
            res = encode_canonical_x264(ref_i, out_mp4, audio_wav=audio_long)
            if res["returncode"] == 0:
                ev = compute_track1_metrics(out_mp4, ref_i, spec_i, harness_nonce=nonce)
                if not ev["passed"]:
                    all_passed = False
            return res

        warm_runs, rss_warm = execute_trials_with_noise_gate(
            _warm_trial, n_target=n_warm, telemetry_mode=telemetry_mode
        )

        # Short-length slope runs
        def _short_trial(idx: int) -> dict:
            nonlocal all_passed
            out_mp4 = tmp / f"short_{idx}.mp4"
            res = encode_canonical_x264(ref_short, out_mp4, audio_wav=audio_short)
            if res["returncode"] == 0:
                ev = compute_track1_metrics(out_mp4, ref_short, spec, harness_nonce=nonce)
                if not ev["passed"]:
                    all_passed = False
            return res

        short_runs, rss_short = execute_trials_with_noise_gate(
            _short_trial, n_target=3, telemetry_mode=telemetry_mode
        )

        # Dedicated untimed determinism check (2 runs on identical mutation)
        det_a, det_b = tmp / "det_a.mp4", tmp / "det_b.mp4"
        encode_canonical_x264(warm_refs[0], det_a, audio_wav=audio_long)
        encode_canonical_x264(warm_refs[0], det_b, audio_wav=audio_long)
        det = compute_video_determinism(det_a, det_b)
        if not det["passed"]:
            all_passed = False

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
        strip_sha = None
        strip_url = None
        if strip_out_dir is not None:
            strip_path = strip_out_dir / f"t1a_ffmpeg_floor_{tier_id}.png"
            strip_sha = generate_audit_strip(last_mp4, strip_path)
            strip_url = f"https://framebench.pages.dev/strips/{strip_path.name}"

        ff_ver = run_timed_subprocess(["ffmpeg", "-version"])["stdout"].splitlines()[0].split()[2]
        status = "ok"
        if not all_passed:
            status = "parity_fail"
        elif any(s["status"] != "ok" for s in (cold_stats, warm_stats, slope)):
            status = "noisy_invalid"

        max_drift = max((r["canary_drift_pct"] or 0.0) for r in (cold_runs + warm_runs + short_runs))
        steals = [r["steal_pct"] for r in (cold_runs + warm_runs + short_runs) if r["steal_pct"] is not None]
        max_steal = max(steals) if steals else None

        result = {
            "schema_version": "1.0",
            "round_id": round_id,
            "publication_state": "draft",
            "spec_id": spec["spec_id"],
            "spec_subtrack": spec["spec_subtrack"],
            "spec_version": spec["spec_version"],
            "harness_version": HARNESS_VERSION,
            "harness_commit": git_head_sha(REPO_ROOT, allow_dirty=allow_dirty),
            "engine": {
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
                "flags": ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p"],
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
                "mutation_seed_sha256": hash_text(round_seed),
                "network_isolated": network_isolated,
                "instance_count": 1,
                "env": collect_allowlisted_env(
                    tenancy=tenancy,
                    cloud_provider=cloud_provider,
                    cloud_sku=cloud_sku,
                    cloud_region=cloud_region,
                ),
            },
            "timings": {
                "install_s": 0.0,
                "build_s": 0.0,
                "cold_render_s": None,
                "canonical_encode_s": warm_stats,
                "cold_total_s": cold_stats,
                "warm_iter_s": warm_stats,
                "render_only_s": None,
                "steady_slope": slope,
            },
            "resources": {
                "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                "peak_vram_mb": None,
                "install_size_mb": 0.0,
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
                "ambient_load_1m": None,
                "failure_reason": None if status == "ok" else f"status={status}",
            },
        }
        return validate_and_write_result(result, REPO_ROOT / "results")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--short-frames", type=int, default=150)
    ap.add_argument("--long-frames", type=int, default=600)
    ap.add_argument("--network-isolated", action="store_true")
    ap.add_argument("--tenancy", default="local", choices=["shared", "dedicated", "bare_metal", "local"])
    ap.add_argument("--cloud-provider", default=None)
    ap.add_argument("--cloud-sku", default=None)
    ap.add_argument("--cloud-region", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    out = run_ffmpeg_encode_floor(
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        short_frames=args.short_frames,
        long_frames=args.long_frames,
        network_isolated=args.network_isolated,
        tenancy=args.tenancy,
        cloud_provider=args.cloud_provider,
        cloud_sku=args.cloud_sku,
        cloud_region=args.cloud_region,
        allow_dirty=args.allow_dirty,
        strip_out_dir=REPO_ROOT / "web" / "strips",
    )
    print("WROTE_VERIFIED_RESULT:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
