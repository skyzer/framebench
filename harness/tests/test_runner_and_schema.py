"""Unit tests for result.v1.json schema, PII scrubber, runner stats, retries, and cloud cost."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.runner import (
    CANONICAL_ENCODE_PROFILE_ID,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    execute_trials_with_noise_gate,
    has_fatal_trial_fault,
    validate_and_write_result,
)
from harness.scrubber import scan_paths

REPO_ROOT = Path(__file__).resolve().parents[2]


def _sample_result() -> dict:
    return {
        "schema_version": "1.0",
        "round_id": "2026-R1",
        "publication_state": "draft",
        "spec_id": "t1-a-explainer-core",
        "spec_subtrack": "1080p-landscape",
        "spec_version": "1.0.0",
        "harness_version": "0.1.0",
        "harness_commit": "a" * 40,
        "engine": {
            "name": "fframes",
            "variant": "skia-cpu-canonical-x264",
            "version": "1.5.0",
            "latest_upstream_version": "1.5.0",
            "commit": "b" * 40,
            "upstream_ref": "https://github.com/dmtrKovalenko/fframes/releases/tag/v1.5.0",
            "release_date_utc": "2026-12-01T00:00:00Z",
            "spdx": "MIT",
            "codec_license_flags": ["libx264-gpl-source-built"],
            "adapter_author": "maintainer",
            "flags": ["--renderer", "skia-cpu"],
            "daemon_used": False,
            "lockfile_sha256": "c" * 64,
            "image_digest": "sha256:" + "d" * 64,
        },
        "run": {
            "timestamp_utc": "2026-12-20T12:00:00Z",
            "tier_id": "tier-cloud-cpu-8vcpu",
            "provenance": "maintainer-run",
            "telemetry_mode": "cloud_canary",
            "encode_profile_id": CANONICAL_ENCODE_PROFILE_ID,
            "mutation_seed_sha256": "e" * 64,
            "network_isolated": True,
            "instance_count": 3,
            "env": collect_allowlisted_env(tenancy="shared", cloud_provider="hetzner", cloud_sku="ccx33", cloud_region="eu-central"),
        },
        "timings": {
            "install_s": 12.0,
            "build_s": 0.76,
            "cold_render_s": {
                "status": "ok",
                "runs": [{"instance_idx": 0, "run_idx": 0, "value_s": 1.24, "valid": True, "invalid_reason": None, "canary_drift_pct": 0.2, "steal_pct": 0.0}],
                "median": 1.24,
                "p25": 1.2,
                "p75": 1.28,
                "min": 1.19,
                "max": 1.31,
                "cv_pct": 2.1,
                "inter_instance_cv_pct": 1.4,
            },
            "canonical_encode_s": None,
            "cold_total_s": None,
            "warm_iter_s": None,
            "render_only_s": None,
            "steady_slope": compute_steady_slope(150, 0.45, 600, 1.20),
        },
        "resources": {
            "peak_rss_mb": 412.0,
            "peak_vram_mb": None,
            "install_size_mb": 148.0,
            "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min("tier-cloud-cpu-8vcpu", 1.95, 20.0),
        },
        "parity": {
            "passed": True,
            "all_timed_runs_gated": True,
            "frame_coverage": "all_600_frames",
            "determinism": {"metric": "ssim", "value": 1.0, "threshold": 0.999, "passed": True},
            "max_dup_run": 1,
            "metrics": [{"name": "luma_ssim_non_text_median", "value": 0.986, "threshold": 0.95, "passed": True}],
            "output_sha256": "f" * 64,
            "strip_sha256": "1" * 64,
            "strip_url": "https://assets.framebench.ai/2026-R1/strip.png",
        },
        "track_ext": {"track2_cad": None, "track3_3d": None, "track4_encode": None},
        "outcome": {
            "status": "ok",
            "thermal_throttled": None,
            "max_canary_drift_pct": 0.2,
            "max_cpu_steal_pct": 0.0,
            "ambient_load_1m": 0.12,
            "failure_reason": None,
        },
    }


def test_schema_accepts_valid_and_rejects_extra_env(tmp_path: Path) -> None:
    res = _sample_result()
    written = validate_and_write_result(res, tmp_path)
    assert written.exists()
    assert "fframes__skia-cpu-canonical-x264__1.5.0" in written.name

    bad = _sample_result()
    bad["run"]["env"]["hostname"] = "secret-box"
    with pytest.raises(ValueError, match="validation"):
        validate_and_write_result(bad, tmp_path)


def test_scrubber_detects_private_paths_and_ips(tmp_path: Path) -> None:
    bad = tmp_path / "leak.json"
    sample = "/" + "Users/alice/secret on " + "10.0." + "0.42 host." + "ts.net"
    bad.write_text(json.dumps({"note": sample}))
    findings = scan_paths([bad])
    assert len(findings) >= 3


def test_noise_retry_cap_and_cv_invalidation() -> None:
    calls = {"n": 0}

    def noisy_then_clean(_idx: int) -> dict:
        calls["n"] += 1
        drift = 4.2 if calls["n"] <= 2 else 0.4
        return {"returncode": 0, "timed_out": False, "elapsed_s": 2.0 + calls["n"] * 0.01, "peak_rss_mb": 100.0, "canary_drift_pct": drift, "steal_pct": 0.0}

    runs, _ = execute_trials_with_noise_gate(noisy_then_clean, n_target=3, max_retries=2)
    assert len(runs) == 5
    assert sum(1 for r in runs if not r["valid"]) == 2
    stats = aggregate_timing_stats(runs, min_valid=3)
    assert stats["status"] == "ok"

    # High variance (>10% CV) must trigger noisy_invalid
    wild_runs = [
        {"instance_idx": 0, "run_idx": i, "value_s": v, "valid": True, "invalid_reason": None, "canary_drift_pct": 0.2, "steal_pct": 0.0}
        for i, v in enumerate([1.0, 2.5, 1.1])
    ]
    assert aggregate_timing_stats(wild_runs)["status"] == "noisy_invalid"


    # Engine crashes and timeouts must fail immediately with zero retries (methodology §2.4)
    crash_calls = {"n": 0}

    def crashing_engine(_idx: int) -> dict:
        crash_calls["n"] += 1
        return {"returncode": 139, "timed_out": False, "elapsed_s": 0.5, "peak_rss_mb": 50.0, "canary_drift_pct": 0.1, "steal_pct": 0.0}

    crash_runs, _ = execute_trials_with_noise_gate(crashing_engine, n_target=3, max_retries=2)
    assert crash_calls["n"] == 1 and len(crash_runs) == 1 and crash_runs[0]["invalid_reason"] == "nonzero_exit_139"

    timeout_calls = {"n": 0}

    def hanging_engine(_idx: int) -> dict:
        timeout_calls["n"] += 1
        return {"returncode": -1, "timed_out": True, "elapsed_s": 60.0, "peak_rss_mb": 50.0, "canary_drift_pct": 0.1, "steal_pct": 0.0}

    to_runs, _ = execute_trials_with_noise_gate(hanging_engine, n_target=3, max_retries=2)
    assert timeout_calls["n"] == 1 and len(to_runs) == 1 and to_runs[0]["invalid_reason"] == "timeout"


def test_cloud_cost_null_on_local_tiers() -> None:
    assert compute_cloud_usd_per_1k_min("tier-cloud-cpu-8vcpu", 2.0, 20.0) is not None
    assert compute_cloud_usd_per_1k_min("tier-workstation-apple-silicon", 2.0, 20.0) is None


def test_validate_and_write_blocks_pii_and_allows_null_crash_output(tmp_path: Path) -> None:
    # B13: validate_and_write_result MUST block private paths before touching disk (no .json.tmp bypass)
    leaky = _sample_result()
    leaky["outcome"]["failure_reason"] = "crash in /" + "Users/alice/private/build"
    with pytest.raises(ValueError, match="PII scrubber"):
        validate_and_write_result(leaky, tmp_path)
    assert list(tmp_path.rglob("*.json")) == []
    assert list(tmp_path.rglob("*.tmp")) == []

    # B6: schema-valid crash/DNF receipt when engine produces no artifact (output_sha256: null)
    crashed = _sample_result()
    crashed["parity"]["passed"] = False
    crashed["parity"]["all_timed_runs_gated"] = False
    crashed["parity"]["output_sha256"] = None
    crashed["parity"]["strip_sha256"] = None
    crashed["parity"]["strip_url"] = None
    crashed["outcome"]["status"] = "dnf"
    crashed["outcome"]["failure_reason"] = "exit 139"
    written = validate_and_write_result(crashed, tmp_path)
    assert written.exists()


def test_bare_metal_thermal_throttle_and_fatal_fault_helpers() -> None:
    # B12: bare_metal_sensors MUST invalidate thermal_throttled=True trials
    calls = {"n": 0}

    def throttled_once(_idx: int) -> dict:
        calls["n"] += 1
        return {
            "returncode": 0,
            "timed_out": False,
            "thermal_throttled": (calls["n"] == 1),
            "elapsed_s": 1.5,
            "peak_rss_mb": 200.0,
            "canary_drift_pct": 0.1,
            "steal_pct": None,
        }

    runs, _ = execute_trials_with_noise_gate(throttled_once, n_target=3, telemetry_mode="bare_metal_sensors")
    assert len(runs) == 4
    assert runs[0]["valid"] is False and runs[0]["invalid_reason"] == "thermal_throttled"
    assert sum(1 for r in runs if r["valid"]) == 3
    assert has_fatal_trial_fault(runs) is None

    # B6 & B5: fatal faults and multi-stat noise rejection
    assert has_fatal_trial_fault([{"invalid_reason": "nonzero_exit_139"}]) == "dnf"
    assert has_fatal_trial_fault([{"invalid_reason": "timeout"}]) == "timeout"
    assert all_timing_stats_ok({"status": "ok"}, None, {"status": "noisy_invalid"}) is False
    assert all_timing_stats_ok({"status": "ok"}, None, {"status": "ok"}) is True
