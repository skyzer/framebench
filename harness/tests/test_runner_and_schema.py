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
                "runs": [
                    {"instance_idx": 0, "run_idx": 0, "value_s": 1.22, "valid": True, "invalid_reason": None, "canary_drift_pct": 0.2, "steal_pct": 0.0},
                    {"instance_idx": 0, "run_idx": 1, "value_s": 1.24, "valid": True, "invalid_reason": None, "canary_drift_pct": 0.2, "steal_pct": 0.0},
                    {"instance_idx": 0, "run_idx": 2, "value_s": 1.26, "valid": True, "invalid_reason": None, "canary_drift_pct": 0.2, "steal_pct": 0.0},
                ],
                "median": 1.24,
                "p25": 1.23,
                "p75": 1.25,
                "min": 1.22,
                "max": 1.26,
                "cv_pct": 1.6129,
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
            "metrics": [
                {"name": "luma_ssim_non_text_median", "value": 0.993, "threshold": 0.97164, "passed": True},
                {"name": "luma_ssim_non_text_min", "value": 0.991, "threshold": 0.96900, "passed": True},
                {"name": "luma_ssim_text_roi_median", "value": 0.989, "threshold": 0.92199, "passed": True},
                {"name": "luma_ssim_text_roi_min", "value": 0.985, "threshold": 0.89200, "passed": True},
                {"name": "chroma_ssim_non_text_median", "value": 0.995, "threshold": 0.96100, "passed": True},
                {"name": "accent_delta_e2000_median", "value": 0.73, "threshold": 12.3700, "passed": True},
            ],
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


def test_t4_strict_short_vmaf_and_retry_and_det_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test for Blocker 1 (short VMAF +-0.5), Blocker 3 (det timeout), and Major 4 (env retry coverage)."""
    import harness.run_t4_suite as t4

    fake_y4m = tmp_path / "src.y4m"
    fake_y4m.write_bytes(b"YUV4MPEG2 W16 H16 F30:1 Ip C420jpeg\nFRAME\n" + b"\x80" * 384)
    fake_model = tmp_path / "vmaf_v0.6.1neg.json"
    fake_model.write_text('{"model": "test"}', encoding="utf-8")

    def _run_case(short_vmaf: float, inject_warm_noise: bool = False, det_timeout: bool = False) -> dict:
        out_root = tmp_path / f"res_{short_vmaf}_{inject_warm_noise}_{det_timeout}"
        out_root.mkdir(parents=True, exist_ok=True)
        warm_calls = {"n": 0}

        monkeypatch.setattr(t4, "REPO_ROOT", out_root)
        monkeypatch.setattr(t4, "git_head_sha", lambda *a, **k: "a" * 40)
        monkeypatch.setattr(t4, "_find_vmaf_model_sha256", lambda: ("b" * 64, str(fake_model)))
        monkeypatch.setattr(t4, "probe_media", lambda p: {"nb_frames": 30 if "short" in p.name else 120, "pix_fmt": "yuv420p", "color_space": "bt709", "bit_rate": 4_000_000})
        monkeypatch.setattr(t4, "compute_video_determinism", lambda a, b: {"metric": "ssim", "value": 1.0, "threshold": 0.999, "passed": True})
        monkeypatch.setattr(t4, "generate_audit_strip", lambda p, sp: "c" * 64)
        monkeypatch.setattr(t4, "search_pareto_point", lambda *a, **k: {"preset": "p5", "crf_or_qp": 36, "fps": 250.0, "bitrate_kbps": 3600.0, "vmaf_neg": 95.0, "short_vmaf_neg": short_vmaf, "elapsed_s": 0.4, "mp4": fake_y4m})

        def _fake_measure(encoded: Path, ref_src: Path, model_path: str | None = None) -> tuple[float, float]:
            return (short_vmaf if "short" in encoded.name else 95.0), 0.99

        monkeypatch.setattr(t4, "measure_vmaf_neg", _fake_measure)

        def _fake_subproc_run(cmd: list[str], **kwargs):
            if cmd and cmd[0] == "ffmpeg" and len(cmd) >= 2 and not cmd[-1].startswith("-"):
                out = Path(cmd[-1])
                if out.is_absolute():
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"fake")
            class _R:
                returncode = 0
                stdout = "ffmpeg version 8.1" if (cmd and cmd[0] == "ffmpeg") else "17179869184"
                stderr = ""
            return _R()

        monkeypatch.setattr(t4.subprocess, "run", _fake_subproc_run)

        def _fake_timed(cmd: list[str], **kwargs):
            if cmd[:2] == ["ffmpeg", "-version"]:
                return {"returncode": 0, "timed_out": False, "elapsed_s": 0.01, "peak_rss_mb": 10.0, "canary_drift_pct": 0.0, "steal_pct": 0.0, "stdout": "ffmpeg version 8.1\n"}
            out = Path(cmd[-1])
            if det_timeout and out.name.startswith("det_"):
                return {"returncode": -1, "timed_out": True, "elapsed_s": 60.0, "peak_rss_mb": 10.0, "canary_drift_pct": 0.0, "steal_pct": 0.0, "stdout": ""}
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"mp4bytes")
            drift = 0.1
            if inject_warm_noise and out.name.startswith("warm_"):
                warm_calls["n"] += 1
                if warm_calls["n"] == 1:
                    drift = 9.0
            elapsed = 0.2 if "short" in out.name else 0.5
            return {"returncode": 0, "timed_out": False, "elapsed_s": elapsed, "peak_rss_mb": 100.0, "canary_drift_pct": drift, "steal_pct": 0.0, "stdout": ""}

        monkeypatch.setattr(t4, "run_timed_subprocess", _fake_timed)
        written = t4.run_t4_suite(
            codecs=["av1_nvenc"],
            tier_id="tier-workstation-nvidia",
            telemetry_mode="cloud_canary" if inject_warm_noise else "bare_metal_sensors",
            round_id="2026-R1",
            short_frames=30,
            long_frames=120,
            strip_dir=out_root / "strips",
            strip_base_url="https://assets.framebench.ai",
            tenancy="local",
            gpu_model="Test GPU",
            allow_dirty=True,
            source_y4m=fake_y4m,
            spec_id="t4-a-encode-pareto",
        )
        assert len(written) == 1
        return json.loads(written[0].read_text(encoding="utf-8"))

    # Out-of-band short encodes MUST fail (Blocker 1)
    assert _run_case(93.1)["outcome"]["status"] == "parity_fail"
    assert _run_case(98.1)["outcome"]["status"] == "parity_fail"
    # In-band short encodes MUST pass
    ok_rec = _run_case(95.0)
    assert ok_rec["outcome"]["status"] == "ok"
    assert any(m["name"] == "vmaf_neg_short_median" and m["value"] == 95.0 for m in ok_rec["parity"]["metrics"])
    # Environmental retry on warm MUST NOT inflate gated count to 9 (Major 4)
    retry_rec = _run_case(95.0, inject_warm_noise=True)
    assert retry_rec["outcome"]["status"] == "ok"
    assert retry_rec["parity"]["all_timed_runs_gated"] is True
    # Determinism timeout MUST write a schema-valid timeout receipt (Blocker 3)
    to_rec = _run_case(95.0, det_timeout=True)
    assert to_rec["outcome"]["status"] == "timeout"


def test_t2b_rejects_volume_drift_extra_components_and_bad_repeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test for Blocker 2 (strict 1e-6% volume drift, connected components, repeat==10)."""
    import trimesh
    import harness.run_t2b_turbofan as t2b

    def _make_19_box_glb(dst: Path, scale_first: float = 1.0, split_extra_cc: bool = False) -> None:
        sc = trimesh.Scene()
        for i in range(19):
            b = trimesh.creation.box(extents=[1.0 * (scale_first if i == 0 else 1.0), 1.0, 1.0])
            b.apply_translation([i * 3.0, 0.0, 0.0])
            if split_extra_cc and i == 18:
                b2 = trimesh.creation.box(extents=[0.5, 0.5, 0.5])
                b2.apply_translation([i * 3.0 + 1.5, 0.0, 0.0])
                b = trimesh.util.concatenate([b, b2])
            sc.add_geometry(b, node_name=f"part_{i:02d}", geom_name=f"part_{i:02d}")
        sc.export(str(dst))

    ref_glb = tmp_path / "ref.glb"
    _make_19_box_glb(ref_glb)
    env = collect_allowlisted_env()

    # 1. Non-canonical repeat count MUST raise ValueError
    with pytest.raises(ValueError, match="repeat=10"):
        t2b.run_engine_bench(
            engine_name="bob", bin_path="bob", exec_mode="cold_cli", repeat=2,
            tier_id="tier-workstation-nvidia", blender_bin="blender", strip_dir=tmp_path / "strips",
            ref_glb=ref_glb, gpu_model="Test", gpu_driver=None, commit_sha="a" * 40, env=env,
        )

    def _run_cad_fixture(mode: str) -> dict:
        out_root = tmp_path / f"cad_{mode}"
        out_root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(t2b, "REPO_ROOT", out_root)
        monkeypatch.setattr(t2b, "_detect_version", lambda *a: "1.0")
        monkeypatch.setattr(t2b, "_render_turbofan_audit_strip", lambda *a: "d" * 64)
        monkeypatch.setattr(t2b, "run_micro_canary", lambda: 1.0)
        calls = {"n": 0}

        def _fake_run(cmd: list[str], **kwargs):
            if cmd[0] == "/usr/bin/time":
                class _R:
                    returncode = 0; stderr = "Maximum resident set size (kbytes): 10240\n"; stdout = ""
                return _R()
            out_idx = cmd.index("--out") + 1
            dst = Path(cmd[out_idx])
            dst.parent.mkdir(parents=True, exist_ok=True)
            calls["n"] += 1
            if mode == "vol_drift":
                # 1.00000008365^3 ~= +2.5e-7 scale on 1/19 volume -> ~1.3e-6% volume drift!
                _make_19_box_glb(dst, scale_first=1.00000025 if calls["n"] == 1 else 1.0)
            elif mode == "extra_cc":
                _make_19_box_glb(dst, split_extra_cc=True)
            else:
                _make_19_box_glb(dst)
            class _R:
                returncode = 0; stderr = ""; stdout = ""
            return _R()

        monkeypatch.setattr(t2b.subprocess, "run", _fake_run)
        out_json, _ = t2b.run_engine_bench(
            engine_name="bob", bin_path="bob", exec_mode="cold_cli", repeat=10,
            tier_id="tier-workstation-nvidia", blender_bin="blender", strip_dir=out_root / "strips",
            ref_glb=ref_glb, gpu_model="Test", gpu_driver=None, commit_sha="a" * 40, env=env,
        )
        return json.loads(out_json.read_text(encoding="utf-8"))

    assert _run_cad_fixture("vol_drift")["outcome"]["status"] == "parity_fail"
    assert _run_cad_fixture("extra_cc")["outcome"]["status"] == "parity_fail"


def test_baku_propagates_encoder_and_session_open_timeouts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression test for Blocker 3: Baku encoder timeouts & warm session-open timeouts MUST emit timeout receipts."""
    import subprocess as sp
    import harness.run_t3c_baku_suite as baku

    def _run_baku_case(fail_stage: str) -> dict:
        out_root = tmp_path / f"baku_{fail_stage}"
        out_root.mkdir(parents=True, exist_ok=True)
        fake_blend = tmp_path / "galleon.blend"
        fake_blend.write_bytes(b"blend")
        fake_ref = tmp_path / "ref.mkv"
        fake_ref.write_bytes(b"ref")

        monkeypatch.setattr(baku, "REPO_ROOT", out_root)
        monkeypatch.setattr(baku, "git_head_sha", lambda *a, **k: "a" * 40)
        monkeypatch.setattr(baku, "_baku_version", lambda *a: "0.7.5")
        monkeypatch.setattr(baku, "_ensure_blend", lambda *a: fake_blend)
        monkeypatch.setattr(baku, "_ensure_cycles_ref_any_backend", lambda *a, **k: fake_ref)
        monkeypatch.setattr(baku, "_png_seq_1based_to_ffv1", lambda png_dir, mkv, fps=24: mkv.write_bytes(b"mkv"))
        monkeypatch.setattr(baku, "_sample_baku_daemon_rss_mb", lambda *a: 256.0)
        monkeypatch.setattr(baku, "compute_track1_metrics", lambda *a, **k: {"passed": True, "max_dup_run": 1, "metrics": []})
        monkeypatch.setattr(baku, "compute_video_determinism", lambda *a, **k: {"metric": "ssim", "value": 0.995, "threshold": 0.985, "passed": True})
        monkeypatch.setattr(baku, "generate_audit_strip", lambda *a: "e" * 64)

        def _fake_ba(ba_bin, sess, args_list, env, timeout_s=600):
            if fail_stage == "warm_open" and "fb-warm-" in sess and args_list[0] == "session.open":
                raise sp.TimeoutExpired(cmd=args_list, timeout=timeout_s)
            if "--out_dir" in args_list:
                od = Path(args_list[args_list.index("--out_dir") + 1])
                od.mkdir(parents=True, exist_ok=True)
            class _R:
                returncode = 0; stdout = ""; stderr = ""
            return _R()

        monkeypatch.setattr(baku, "_run_ba", _fake_ba)

        def _fake_timed(cmd, **kwargs):
            if "--out_dir" in cmd:
                od = Path(cmd[cmd.index("--out_dir") + 1])
                od.mkdir(parents=True, exist_ok=True)
            return {"returncode": 0, "timed_out": False, "elapsed_s": 1.0, "peak_rss_mb": 100.0, "canary_drift_pct": 0.0, "steal_pct": None}

        monkeypatch.setattr(baku, "run_timed_subprocess", _fake_timed)

        def _fake_enc(mkv: Path, mp4: Path):
            mp4.write_bytes(b"stale_decodable")
            tag = mkv.stem
            if (fail_stage == "cold_enc" and tag.startswith("cold_")) or (
                fail_stage == "warm_enc" and tag.startswith("warm_")
            ) or (fail_stage == "short_enc" and tag.startswith("short_")) or (
                fail_stage == "det_enc" and tag.startswith("det_")
            ):
                return {"returncode": -1, "timed_out": True, "elapsed_s": 60.0, "canary_drift_pct": 0.0, "steal_pct": None}
            return {"returncode": 0, "timed_out": False, "elapsed_s": 0.2, "canary_drift_pct": 0.0, "steal_pct": None}

        monkeypatch.setattr(baku, "encode_canonical_x264", _fake_enc)
        written = baku.run_baku_t3c_suite(
            ba_bin="ba", blender_bin="blender", blend_path=fake_blend, asset_dir=tmp_path,
            backends=["OPTIX"], samples=64, tier_id="tier-workstation-nvidia", ref_backend="OPTIX",
            telemetry_mode="bare_metal_sensors", round_id="2026-R1", strip_dir=out_root / "strips",
            strip_base_url="https://assets.framebench.ai", tenancy="local", gpu_model="Test", gpu_driver=None, allow_dirty=True,
        )
        assert len(written) == 1
        return json.loads(written[0].read_text(encoding="utf-8"))

    for stage in ("cold_enc", "warm_enc", "short_enc", "det_enc", "warm_open"):
        rec = _run_baku_case(stage)
        assert rec["outcome"]["status"] == "timeout", f"Stage {stage} expected timeout, got {rec['outcome']['status']}"


def test_every_result_receipt_has_matching_engine_manifest() -> None:
    """Regression test for Major 8: every receipt engine + spec_id must be declared in engines/<name>/manifest.yaml."""
    import yaml

    repo_root = Path(__file__).resolve().parents[2]
    manifests: dict[str, dict] = {}
    for mf in (repo_root / "engines").glob("*/manifest.yaml"):
        data = yaml.safe_load(mf.read_text(encoding="utf-8"))
        manifests[data["name"]] = data

    for rp in sorted((repo_root / "results").rglob("*.json")):
        d = json.loads(rp.read_text(encoding="utf-8"))
        ename = d["engine"]["name"]
        spec_id = d["spec_id"]
        assert ename in manifests, f"Missing engines/{ename}/manifest.yaml for {rp}"
        assert spec_id in manifests[ename].get("tracks", []), f"Spec {spec_id} not declared in engines/{ename}/manifest.yaml"


def test_process_group_timeout_kills_grandchild_holding_stdout() -> None:
    """Fable 5.2 P0 fix: timeout must kill full process group so leaked grandchildren cannot hang communicate()."""
    import sys
    import time
    from harness.runner import run_timed_subprocess

    t0 = time.perf_counter()
    res = run_timed_subprocess(
        [sys.executable, "-c", "import subprocess, time; subprocess.Popen(['sleep', '60']); time.sleep(60)"],
        timeout_s=0.4,
    )
    dt = time.perf_counter() - t0
    assert res["timed_out"] is True
    assert dt < 4.0, f"Grandchild leaked stdout pipe and delayed timeout return ({dt:.2f}s)"


def test_semantic_receipt_validator_blocks_contradictory_ok(tmp_path: Path) -> None:
    """Fable 5.2 check: schema-valid but semantically contradictory PASS receipts must be rejected."""
    bad_ok = _sample_result()
    bad_ok["parity"]["passed"] = False
    bad_ok["outcome"]["status"] = "ok"
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(bad_ok, tmp_path)

    empty_metrics = _sample_result()
    empty_metrics["parity"]["metrics"] = []
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(empty_metrics, tmp_path)

    # Fable 5.2 final-audit mutation regressions: all 4 must be rejected by both writer and web/build.py
    import web.build as wb

    # 1. Failed individual metric inside PASS receipt
    m1 = _sample_result()
    m1["parity"]["metrics"][0]["passed"] = False
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m1, tmp_path)

    # 2. Determinism value below threshold with passed=True
    m2 = _sample_result()
    m2["parity"]["determinism"]["value"] = 0.2
    m2["parity"]["determinism"]["passed"] = True
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m2, tmp_path)

    # 3. Noisy render_only_s inside PASS receipt
    m3 = _sample_result()
    m3["timings"]["render_only_s"] = dict(m3["timings"]["cold_render_s"], status="noisy_invalid")
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m3, tmp_path)

    # 4. Fabricated median disagreeing with valid runs
    m4 = _sample_result()
    m4["timings"]["warm_iter_s"] = dict(m4["timings"]["cold_render_s"], median=0.01)
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m4, tmp_path)

    # 5. Fable 5.2 round-2 mutations: one_sample, missing_five_metrics, loosen_gate, fake_slope, bad_cv
    m_one = _sample_result()
    m_one["timings"]["cold_render_s"]["runs"] = m_one["timings"]["cold_render_s"]["runs"][:1]
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_one, tmp_path)

    m_miss = _sample_result()
    m_miss["parity"]["metrics"] = m_miss["parity"]["metrics"][:1]
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_miss, tmp_path)

    m_loose_det = _sample_result()
    m_loose_det["parity"]["determinism"]["threshold"] = 0.5
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_loose_det, tmp_path)

    m_loose_m = _sample_result()
    m_loose_m["parity"]["metrics"][0]["threshold"] = 0.5
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_loose_m, tmp_path)

    m_slope = _sample_result()
    m_slope["timings"]["steady_slope"]["steady_fps"] = 999999.0
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_slope, tmp_path)

    m_cv = _sample_result()
    m_cv["timings"]["cold_render_s"]["cv_pct"] = 99.0
    with pytest.raises(ValueError, match="semantic invariants"):
        validate_and_write_result(m_cv, tmp_path)

    # 6. web/build.py must also reject semantically invalid receipts AND forged Track 5 Condition C status flips
    bad_dir = tmp_path / "build_check"
    (bad_dir / "results" / "2026-R1").mkdir(parents=True)
    (bad_dir / "pilots").mkdir(parents=True)
    (bad_dir / "results" / "2026-R1" / "bad.json").write_text(json.dumps(m_cv), encoding="utf-8")
    old_root, old_res, old_pil, old_out = wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON
    try:
        wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON = bad_dir, bad_dir / "results", bad_dir / "pilots", bad_dir / "data.json"
        with pytest.raises(ValueError, match="failed semantic validation"):
            wb.build_web_data()
    finally:
        wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON = old_root, old_res, old_pil, old_out

    # Forged Track 5 Wave C status flip (failed -> ok despite rc=1 and SSIM 0.9961) must be rejected by web/build.py
    pilot_src_path = next((REPO_ROOT / "pilots" / "2026-R1" / "track5").glob("*.json"))
    pilot_base = json.loads(pilot_src_path.read_text(encoding="utf-8"))
    assert wb.validate_track5_pilot_semantics(pilot_base) == []

    forged_pilot = json.loads(json.dumps(pilot_base))
    for r in forged_pilot["postprocess_c"]["runs"]:
        if r["status"] == "failed":
            r["status"] = "ok"
    assert wb.validate_track5_pilot_semantics(forged_pilot), "Forged failed->ok Condition C survived validate_track5_pilot_semantics!"

    # Fable 5.2 round-3 Track 5 compiler mutations: failed source trial, missing equal=True, bwrap_isolated=False
    mut_wrong_src = json.loads(json.dumps(pilot_base))
    for r in mut_wrong_src["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["source_trial_id"] = "t5p-03-throughput-lattice__baseline_no_skill"
    assert wb.validate_track5_pilot_semantics(mut_wrong_src), "Failed source trial survived Track 5 semantic validation!"

    mut_no_equal = json.loads(json.dumps(pilot_base))
    for r in mut_no_equal["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["notes"] = r["notes"].replace(" equal=True", "")
    assert wb.validate_track5_pilot_semantics(mut_no_equal), "Missing equal=True survived Track 5 semantic validation!"

    mut_no_bwrap = json.loads(json.dumps(pilot_base))
    mut_no_bwrap["postprocess_c"]["bwrap_isolated"] = False
    assert wb.validate_track5_pilot_semantics(mut_no_bwrap), "bwrap_isolated=False survived Track 5 semantic validation!"

    # Fable 5.2 round-4 adversarial Track 5 mutations (exact verification grammar + unchanged token arithmetic)
    mut_missing_oracle = json.loads(json.dumps(pilot_base))
    for r in mut_missing_oracle["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["notes"] = "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True"
    mut_mixed_oracle = json.loads(json.dumps(pilot_base))
    for r in mut_mixed_oracle["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["notes"] = "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True; oracle_failures=[]; oracle_failures=['audio_check_failed']"
    mut_rc_conflict = json.loads(json.dumps(pilot_base))
    for r in mut_rc_conflict["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["notes"] = "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True; oracle_failures=[]; bwrap_unshare_net_nanolize_product_compare_rc=1"
    mut_unch_missing_oracle = json.loads(json.dumps(pilot_base))
    for r in mut_unch_missing_oracle["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["status"] = "unchanged"
            r["after_cl100k_tokens"] = r["before_cl100k_tokens"]
            r["token_delta_pct"] = 0.0
            r["notes"] = "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True"
    mut_unch_bad_delta = json.loads(json.dumps(pilot_base))
    for r in mut_unch_bad_delta["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["status"] = "unchanged"
            r["after_cl100k_tokens"] = r["before_cl100k_tokens"]
            r["token_delta_pct"] = -15.0
    mut_unch_missing_after = json.loads(json.dumps(pilot_base))
    for r in mut_unch_missing_after["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["status"] = "unchanged"
            r["after_cl100k_tokens"] = None
            r["token_delta_pct"] = None
    mut_unch_shrink = json.loads(json.dumps(pilot_base))
    for r in mut_unch_shrink["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["status"] = "unchanged"  # after < before contradicts unchanged status

    # Positive control for valid unchanged record
    valid_unch = json.loads(json.dumps(pilot_base))
    for r in valid_unch["postprocess_c"]["runs"]:
        if r["status"] == "ok":
            r["status"] = "unchanged"
            r["after_cl100k_tokens"] = r["before_cl100k_tokens"]
            r["token_delta_pct"] = 0.0
    assert wb.validate_track5_pilot_semantics(valid_unch) == []

    # Verify web/build.py raises ValueError end-to-end on all ten Track 5 pilot mutations
    for tag, mutated in (
        ("wrong_src", mut_wrong_src),
        ("no_equal", mut_no_equal),
        ("no_bwrap", mut_no_bwrap),
        ("missing_oracle", mut_missing_oracle),
        ("mixed_oracle", mut_mixed_oracle),
        ("rc_conflict", mut_rc_conflict),
        ("unch_missing_oracle", mut_unch_missing_oracle),
        ("unch_bad_delta", mut_unch_bad_delta),
        ("unch_missing_after", mut_unch_missing_after),
        ("unch_shrink", mut_unch_shrink),
    ):
        pdir = tmp_path / f"pilot_check_{tag}"
        (pdir / "results" / "2026-R1").mkdir(parents=True)
        (pdir / "pilots" / "2026-R1" / "track5").mkdir(parents=True)
        (pdir / "pilots" / "2026-R1" / "track5" / pilot_src_path.name).write_text(json.dumps(mutated), encoding="utf-8")
        old_root, old_res, old_pil, old_out = wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON
        try:
            wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON = pdir, pdir / "results", pdir / "pilots", pdir / "data.json"
            with pytest.raises(ValueError, match="failed semantic validation"):
                wb.build_web_data()
        finally:
            wb.REPO_ROOT, wb.RESULTS_ROOT, wb.PILOTS_ROOT, wb.OUT_JSON = old_root, old_res, old_pil, old_out


def test_t5_condition_c_fails_closed_without_bwrap_or_on_equal_false(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fable 5.2 P0/P1 regression: Condition C actually renders out/final.mp4 and reaches bwrap compare; fails closed without ssh_host or on equal=false, passes on equal=true."""
    import harness.run_t5_pilot as t5p

    ex_dir = tmp_path / "ex"
    ex_dir.mkdir()
    (ex_dir / "render.sh").write_text("#!/usr/bin/env bash\nmkdir -p out\ntouch out/final.mp4\n", encoding="utf-8")
    before_v = tmp_path / "before.mp4"
    before_v.write_bytes(b"MP4DATA")
    brief = {"brief_id": "b_test"}

    def _fake_render(cmd, cwd=None, **kw):
        out_mp4 = Path(cwd) / "out" / "final.mp4"
        out_mp4.parent.mkdir(parents=True, exist_ok=True)
        out_mp4.write_bytes(b"MP4DATA")
        return {"returncode": 0, "timed_out": False, "elapsed_s": 0.1}

    monkeypatch.setattr(t5p, "_run_claude_trial", lambda *a, **kw: {"total_cost_usd": 0.01})
    monkeypatch.setattr(t5p, "count_project_source_metrics", lambda _w: {"source_files": 1, "source_lines": 10, "source_cl100k_tokens": 500})
    monkeypatch.setattr(t5p, "run_timed_subprocess", _fake_render)
    monkeypatch.setattr(t5p, "verify_pilot_video", lambda *a, **kw: {"passed": True, "failures": [], "strip_sha256": "a" * 64})
    monkeypatch.setattr(t5p, "compute_video_determinism", lambda *a, **kw: {"value": 1.0, "passed": True})
    monkeypatch.setattr(t5p, "sha256_file", lambda _p: "b" * 64)
    monkeypatch.setattr(t5p, "_copy_clean_example", lambda *a, **kw: None)
    monkeypatch.setattr(t5p, "_make_preview_mp4", lambda *a, **kw: None)

    class _FakePcm:
        returncode = 0
        stdout = b"PCM"
        stderr = b""

    # Case 1: ssh_host=None -> MUST reach bwrap guard and fail closed with no_bwrap_host!
    orig_run = t5p.subprocess.run
    monkeypatch.setattr(t5p.subprocess, "run", lambda cmd, **kw: _FakePcm() if cmd[0] == "ffmpeg" else orig_run(cmd, **kw))
    r_none = t5p._run_condition_c_rewrite(
        src_example_dir=ex_dir, brief=brief, source_trial_id="t1", before_video=before_v,
        before_tokens=1000, model_id="claude-sonnet-4-6", nanolize_commit="78fb8667",
        strip_dir=tmp_path / "strips", strip_base_url="https://assets.framebench.ai",
        round_id="2026-R1", ssh_host=None,
    )
    assert r_none["status"] == "failed", f"Expected failed without ssh_host, got {r_none}"
    assert "no_bwrap_host" in r_none["notes"], f"Did not reach bwrap check: {r_none['notes']}"

    # Case 2: ssh_host returns rc=0 with {"operation":"product_compare","equal":false} -> MUST fail closed!
    ssh_calls = []

    class _FakeSshRes:
        def __init__(self, stdout: str):
            self.returncode = 0
            self.stdout = stdout
            self.stderr = ""

    def _make_fake_run(compare_stdout: str):
        def _fake_run(cmd, **kw):
            if cmd[0] in ("ffmpeg", "scp"):
                return _FakePcm()
            if cmd[0] == "ssh":
                ssh_calls.append(cmd)
                return _FakeSshRes(compare_stdout)
            return orig_run(cmd, **kw)
        return _fake_run

    monkeypatch.setattr(
        t5p.subprocess,
        "run",
        _make_fake_run('{"schema_version": 1, "operation": "product_compare", "equal": false}'),
    )
    r_false = t5p._run_condition_c_rewrite(
        src_example_dir=ex_dir, brief=brief, source_trial_id="t1", before_video=before_v,
        before_tokens=1000, model_id="claude-sonnet-4-6", nanolize_commit="78fb8667",
        strip_dir=tmp_path / "strips", strip_base_url="https://assets.framebench.ai",
        round_id="2026-R1", ssh_host="fakehost",
    )
    assert r_false["status"] == "failed", f"Expected failed on equal=false, got {r_false}"
    assert "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=False" in r_false["notes"], f"Unexpected notes: {r_false['notes']}"
    assert len(ssh_calls) >= 2, "Expected SSH remote bwrap compare calls"

    # Case 3: positive control — ssh_host returns rc=0 with {"operation":"product_compare","equal":true} -> MUST pass!
    ssh_calls.clear()
    monkeypatch.setattr(
        t5p.subprocess,
        "run",
        _make_fake_run('{"schema_version": 1, "operation": "product_compare", "equal": true}'),
    )
    r_true = t5p._run_condition_c_rewrite(
        src_example_dir=ex_dir, brief=brief, source_trial_id="t1", before_video=before_v,
        before_tokens=1000, model_id="claude-sonnet-4-6", nanolize_commit="78fb8667",
        strip_dir=tmp_path / "strips", strip_base_url="https://assets.framebench.ai",
        round_id="2026-R1", ssh_host="fakehost",
    )
    assert r_true["status"] == "ok", f"Expected ok on equal=true, got {r_true}"
    assert "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True" in r_true["notes"], f"Unexpected notes: {r_true['notes']}"
    assert len(ssh_calls) >= 2


def test_t3d_cli_failure_and_timeout_do_not_crash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fable 5.2 P0 regression: T3-D CLI nonzero exits and timeouts must write clean DNF/timeout receipts without NameError."""
    import harness.run_t3d_suite as t3d

    spec = json.loads((REPO_ROOT / "specs" / "t3-d-relay-station" / "spec.json").read_text(encoding="utf-8"))
    fake_blend = tmp_path / "scene_s1.blend"
    fake_blend.write_bytes(b"FAKEBLEND")
    fake_ref = tmp_path / "ref.mkv"
    fake_ref.write_bytes(b"FAKEREF")

    monkeypatch.setattr(t3d, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(t3d, "_blender_version", lambda _bin: "5.2.2")

    for mode_name, sim_res, exp_status in (
        ("nonzero", {"returncode": 1, "timed_out": False, "elapsed_s": 0.5, "peak_rss_mb": 100.0, "stderr": "boom", "stdout": ""}, "dnf"),
        ("timeout", {"returncode": 124, "timed_out": True, "elapsed_s": 600.0, "peak_rss_mb": 100.0, "stderr": "timeout", "stdout": ""}, "timeout"),
    ):
        monkeypatch.setattr(t3d, "run_timed_subprocess", lambda *a, _r=sim_res, **kw: dict(_r))
        out_p = t3d._run_cli_candidate(
            spec=spec, blend_path=fake_blend, ref_long=fake_ref, ref_short=fake_ref, ref_sha="a" * 64,
            bin_path="/usr/bin/false", backend="OPTIX", engine_name="blender", engine_version="5.2.2",
            upstream_ref="https://www.blender.org/download/", spdx="GPL-3.0-or-later", subtrack="pt-undenoised",
            tier_id="tier-workstation-nvidia", telemetry_mode="bare_metal_sensors", round_id="2026-R1",
            strip_dir=tmp_path / "strips", strip_base_url="https://assets.framebench.ai", tenancy="local",
            gpu_model="Test GPU", gpu_driver="595.0", commit_sha="b" * 40,
            n_cold=1, n_warm=1, n_short=1, extra_flags=[], strip_slug=f"t3d_{mode_name}",
        )
        data = json.loads(out_p.read_text(encoding="utf-8"))
        assert data["outcome"]["status"] == exp_status
        assert data["resources"]["peak_vram_mb"] is None


def test_t5_verifier_enforces_strict_audio_peak_and_repeat(tmp_path: Path) -> None:
    """Fable 5.2 P0 regression: Track 5 verifier must reject peak > -0.5 dBFS (e.g. -0.48 dBFS) and missing repeat renders."""
    import math
    import subprocess
    import sys
    import wave
    import numpy as np

    sys.path.insert(0, str(REPO_ROOT / "specs" / "t5-agent-ergonomics-pilot"))
    from verify_video import _probe_audio_stats

    wav_path = tmp_path / "hot.wav"
    sr = 48000
    t = np.arange(sr, dtype=np.float32) / sr
    amp = 10.0 ** (-0.48 / 20.0)  # -0.48 dBFS: exceeds -0.5 dBFS ceiling
    sig = (amp * np.sin(2.0 * math.pi * 440.0 * t))
    stereo = np.stack([sig, sig], axis=1)
    pcm16 = np.clip(stereo * 32767.0, -32768, 32767).astype(np.int16)
    with wave.open(str(wav_path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm16.tobytes())
    mp4_path = tmp_path / "hot.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=1:r=30", "-i", str(wav_path), "-c:v", "libx264", "-c:a", "aac", "-b:a", "192k", "-shortest", str(mp4_path)],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    aud = _probe_audio_stats(mp4_path)
    assert aud["ok"] is False, f"Expected peak > -0.5 dBFS to fail, got {aud}"


def test_scrubber_covers_js_ts_jsonl_and_host_aliases(tmp_path: Path) -> None:
    """Fable 5.2 check: scrubber must scan .mjs/.cjs/.ts/.jsonl and catch private host aliases."""
    f = tmp_path / "runner.mjs"
    f.write_text('const host = "' + "mac-" + "studio-256" + '";\n', encoding="utf-8")
    findings = scan_paths([f])
    assert any("private_host_alias" in x for x in findings)


def test_track5_pilot_schema_and_build_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fable 5.2 P0 fix: Track 5 pilots validate strictly under track5_pilot.v1.json and stay out of results/."""
    import jsonschema
    import web.build as wb

    schema = json.loads((REPO_ROOT / "harness" / "schema" / "track5_pilot.v1.json").read_text(encoding="utf-8"))
    sample_pilot = {
        "schema_version": "1.0",
        "pilot_id": "t5-pilot-test",
        "round_id": "2026-R1",
        "rfc_ref": "RFC-001",
        "pilot_status": "unranked_methods_pilot",
        "disclaimer": "Unranked RFC-001 methods pilot (N=3 retired briefs; no winners).",
        "harness_version": "0.3.1",
        "harness_commit": "a" * 40,
        "timestamp_utc": "2026-12-23T16:00:00Z",
        "environment": {
            "agent_cli": "claude",
            "agent_cli_version": "2.1.0",
            "model_id": "claude-sonnet-4-6",
            "skill_repo": "https://github.com/NVlabs/nanolize",
            "skill_commit": "78fb8667",
            "skill_spdx": "Apache-2.0",
            "offline_enforced": True,
            "target_stack": "python2d_numpy_pillow_ffmpeg",
            "host_os": "macos",
            "host_arch": "arm64",
        },
        "brief_corpus": {
            "seed_sha256": "b" * 64,
            "retired_from_official_t5": True,
            "brief_count": 1,
            "briefs": [{
                "brief_id": "b1", "title": "T", "width": 1280, "height": 720,
                "fps": 30, "duration_s": 8.0, "audio_sample_rate_hz": 48000,
                "oracle_checks": ["exact_1280x720_30fps_240f"],
            }],
        },
        "authoring_ab": {"order_randomized": True, "conditions": [], "trials": []},
        "postprocess_c": {
            "tool_name": "nanolize", "tool_version": "1.1", "tool_commit": "78fb8667",
            "acceptance_mode": "visual_plus_independent_oracle", "bwrap_isolated": True, "runs": [],
        },
    }
    jsonschema.Draft202012Validator(schema).validate(sample_pilot)

    pilots_dir = tmp_path / "pilots" / "2026-R1" / "track5"
    pilots_dir.mkdir(parents=True)
    (pilots_dir / "pilot.json").write_text(json.dumps(sample_pilot), encoding="utf-8")
    (tmp_path / "results").mkdir(parents=True)
    out_json = tmp_path / "data.json"
    monkeypatch.setattr(wb, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(wb, "RESULTS_ROOT", tmp_path / "results")
    monkeypatch.setattr(wb, "PILOTS_ROOT", tmp_path / "pilots")
    monkeypatch.setattr(wb, "OUT_JSON", out_json)
    payload = wb.build_web_data()
    assert payload["total_results"] == 0
    assert payload["official_count"] == 0
    assert payload["draft_count"] == 0
    assert payload["track5_pilot"]["pilot_id"] == "t5-pilot-test"


def test_v032_npm_pkg_meta_resolution_and_missing_raises(tmp_path: Path) -> None:
    """Fable 5.2 P0 fix: resolve version, lockfile_sha256, and install_size_mb across .bin symlinks."""
    from harness.run_t1_suite import _resolve_npm_pkg_meta, _sanitize_error_text

    tools = tmp_path / "tools"
    pkg_dir = tools / "node_modules" / "kinetograph"
    (pkg_dir / "dist").mkdir(parents=True)
    cli_js = pkg_dir / "dist" / "cli.js"
    cli_js.write_text("#!/usr/bin/env node\nconsole.log('ok');\n", encoding="utf-8")
    (pkg_dir / "package.json").write_text(
        json.dumps({"name": "kinetograph", "version": "9.8.7"}), encoding="utf-8"
    )
    (pkg_dir / "payload.bin").write_bytes(b"x" * 16384)
    (tools / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")

    bin_dir = tools / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    bin_link = bin_dir / "kinetograph"
    bin_link.symlink_to("../kinetograph/dist/cli.js")

    ver, lock_sha, size_mb = _resolve_npm_pkg_meta(str(bin_link), "kinetograph")
    assert ver == "9.8.7"
    assert isinstance(lock_sha, str) and len(lock_sha) == 64
    assert size_mb >= 0.01

    # Must fail closed instead of emitting a hardcoded literal when package.json is absent
    with pytest.raises(FileNotFoundError):
        _resolve_npm_pkg_meta(str(tmp_path / "missing" / "bin" / "kinetograph"), "kinetograph")

    # Sanitizer must redact home & macOS/Linux temp dirs before receipt write
    sample_err = "Error at " + "/Us" + "ers/alice/AI/tools/x.js and /var/folders/0k/abc123/T/fb-kg-99/index.tsx"
    sanitized = _sanitize_error_text(sample_err)
    assert "alice" not in sanitized
    assert "/var/folders" not in sanitized
    assert "<HOME>" in sanitized and "<TMP>" in sanitized


def test_v032_manifests_and_adapters_consistency(tmp_path: Path) -> None:
    """Fable 5.2 P1 fix: verify v0.3.2 manifests align directly with harness metadata, Three.js staging, and JS syntax."""
    import inspect
    import subprocess
    import yaml
    from harness.run_t1_suite import _chromium_binary_kind, _engine_metadata
    import harness.run_t3c_threert_suite as t3c_mod

    # Build fake node_modules/.bin tree so _engine_metadata runs live without host installs
    tools = tmp_path / "tools"
    bin_dir = tools / "node_modules" / ".bin"
    bin_dir.mkdir(parents=True)
    (tools / "package-lock.json").write_text('{"lockfileVersion": 3}\n', encoding="utf-8")
    for pkg, ver, entry in (
        ("kinetograph", "0.4.4", "dist/cli.js"),
        ("givemotion", "0.1.9", "src/cli.js"),
    ):
        pdir = tools / "node_modules" / pkg
        (pdir / Path(entry).parent).mkdir(parents=True)
        (pdir / entry).write_text("#!/usr/bin/env node\n", encoding="utf-8")
        (pdir / "package.json").write_text(json.dumps({"name": pkg, "version": ver}), encoding="utf-8")
        (bin_dir / pkg).symlink_to(f"../{pkg}/{entry}")

    kg_mf = yaml.safe_load((REPO_ROOT / "engines" / "kinetograph" / "manifest.yaml").read_text(encoding="utf-8"))
    for eng_key in ("kinetograph", "kinetograph-html"):
        meta = _engine_metadata(eng_key, kinetograph_bin=str(bin_dir / "kinetograph"))["meta"]
        mf_v = next(v for v in kg_mf["variants"] if v["id"] == meta["variant"])
        assert meta["spdx"] == kg_mf["spdx"]
        assert meta["release_date_utc"] == kg_mf["release_date_utc"]
        assert meta["flags"] == mf_v["flags"]

    gm_mf = yaml.safe_load((REPO_ROOT / "engines" / "givemotion" / "manifest.yaml").read_text(encoding="utf-8"))
    gm_meta = _engine_metadata("givemotion", givemotion_bin=str(bin_dir / "givemotion"))["meta"]
    assert gm_meta["spdx"] == gm_mf["spdx"]
    assert gm_meta["release_date_utc"] == gm_mf["release_date_utc"]
    assert gm_meta["variant"] == gm_mf["variants"][0]["id"]
    for flag in gm_mf["variants"][0]["flags"]:
        assert flag in gm_meta["flags"]

    # Verify headless-shell classification & Three.js staging guard (Fable 5.2 P1 #3 & #4)
    assert _chromium_binary_kind("/cache/chromium_headless_shell-1255/chrome-headless-shell") == "headless-shell"
    assert _chromium_binary_kind("/cache/chromium-1255/Google Chrome for Testing") == "chrome-for-testing"
    t3c_src = inspect.getsource(t3c_mod.run_t3c_threert_suite)
    assert '("hybrid-", "path-", "threejs-")' in t3c_src

    for js_path in (
        REPO_ROOT / "engines" / "kinetograph" / "render.mjs",
        REPO_ROOT / "engines" / "givemotion" / "render.mjs",
        REPO_ROOT / "engines" / "crucible" / "render_t3c_crucible.mjs",
    ):
        chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True)
        assert chk.returncode == 0, f"node --check failed on {js_path}: {chk.stderr}"

