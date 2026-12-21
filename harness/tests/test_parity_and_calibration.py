"""End-to-end calibrated cheat-corpus parity tests for Track 1 (video) and Track 2 (CAD .glb)."""
from __future__ import annotations

import json
import secrets
import subprocess
import sys
from pathlib import Path

import trimesh

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT / "specs" / "t1-a-explainer-core"))

from mutation_generator import generate_mutation  # noqa: E402
from reference_renderer import render_reference_ffv1, synthesize_cc0_audio_wav  # noqa: E402

from harness.parity import (  # noqa: E402
    calibrate_thresholds,
    compute_track1_metrics,
    compute_track2_cad_parity,
    compute_video_determinism,
    generate_audit_strip,
)
from harness.runner import encode_canonical_x264  # noqa: E402


def _encode_full_range_bad_tags(src_mkv: Path, audio_wav: Path, out_mp4: Path) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src_mkv), "-i", str(audio_wav),
            "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-color_range", "pc", "-colorspace", "smpte170m", "-color_primaries", "smpte170m", "-color_trc", "smpte170m",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest", str(out_mp4),
        ],
        check=True,
    )


def test_track1_pre_registered_calibration_and_cheat_corpus(tmp_path: Path) -> None:
    """Prove every primary-mapped cheat fails while 2 honest implementations pass calibration."""
    spec_path = REPO_ROOT / "specs" / "t1-a-explainer-core" / "spec.json"
    base_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    # Fast 18-frame (0.6s @ 30fps) calibration fixture keeping full 1920x1080 exact geometry
    n_frames = 18
    base_spec["long_frames"] = n_frames
    base_spec["max_static_run"] = 1

    audio_wav = synthesize_cc0_audio_wav(tmp_path / "audio_cc0.wav", duration_s=n_frames / 30.0)
    ref_mkv = render_reference_ffv1(base_spec, tmp_path / "ref.mkv", REPO_ROOT, num_frames=n_frames, supersample=2)

    # Two independent honest cross-renderer encodes (2x SSAA + 1x native rasterizer)
    honest_a_mp4 = tmp_path / "honest_a.mp4"
    encode_canonical_x264(ref_mkv, honest_a_mp4, audio_wav=audio_wav)

    honest_b_mkv = render_reference_ffv1(base_spec, tmp_path / "honest_b.mkv", REPO_ROOT, num_frames=n_frames, supersample=1)
    honest_b_mp4 = tmp_path / "honest_b.mp4"
    encode_canonical_x264(honest_b_mkv, honest_b_mp4, audio_wav=audio_wav)

    nonce = secrets.token_bytes(32)
    honest_a_eval = compute_track1_metrics(honest_a_mp4, ref_mkv, base_spec, harness_nonce=nonce)
    honest_b_eval = compute_track1_metrics(honest_b_mp4, ref_mkv, base_spec, harness_nonce=nonce)
    assert honest_a_eval["container_errors"] == []
    assert honest_b_eval["container_errors"] == []

    # Determinism check (two independent runs!) & harness-generated 4x3 strip
    honest_a_repeat_mp4 = tmp_path / "honest_a_repeat.mp4"
    encode_canonical_x264(ref_mkv, honest_a_repeat_mp4, audio_wav=audio_wav)
    det = compute_video_determinism(honest_a_mp4, honest_a_repeat_mp4)
    assert det["passed"] and det["value"] >= 0.999
    strip_sha = generate_audit_strip(honest_a_mp4, tmp_path / "audit_4x3.png")
    assert len(strip_sha) == 64

    # Build all primary-gate-mapped cheat fixtures
    cheat_specs = [
        ("cheat_aa_off_no_blur", "aa_off_no_blur", "luma_ssim_non_text_median"),
        ("cheat_no_blur_only", "no_blur_only", "luma_ssim_text_roi_median"),
        ("cheat_dropped_bar_frame", "dropped_bar_frame", "luma_ssim_non_text_min"),
        ("cheat_substituted_font", "substituted_font", "luma_ssim_text_roi_median"),
        ("cheat_clipped_caption", "clipped_caption", "luma_ssim_text_roi_min"),
        ("cheat_bt601_desat", "bt601_desat", "chroma_ssim_non_text_median"),
        ("cheat_wrong_accent_color", "wrong_accent_color", "accent_delta_e2000_median"),
        ("cheat_15fps_doubling", "frame_doubling_15fps", "max_dup_run"),
    ]
    cheat_records = []
    for name, mode, primary_gate in cheat_specs:
        c_mkv = render_reference_ffv1(base_spec, tmp_path / f"{name}.mkv", REPO_ROOT, num_frames=n_frames, supersample=2, cheat_mode=mode)
        c_mp4 = tmp_path / f"{name}.mp4"
        encode_canonical_x264(c_mkv, c_mp4, audio_wav=audio_wav)
        ev = compute_track1_metrics(c_mp4, ref_mkv, base_spec, harness_nonce=nonce)
        cheat_records.append({"name": name, "primary_gate": primary_gate, "raw_metrics": ev["raw_metrics"], "parity_eval": ev})

    # Container/tag range mismatch cheat
    bad_tag_mp4 = tmp_path / "cheat_bad_tags.mp4"
    _encode_full_range_bad_tags(ref_mkv, audio_wav, bad_tag_mp4)
    bad_tag_eval = compute_track1_metrics(bad_tag_mp4, ref_mkv, base_spec, harness_nonce=nonce)
    cheat_records.append({"name": "cheat_full_range_tags", "primary_gate": "container_tags", "raw_metrics": bad_tag_eval["raw_metrics"], "parity_eval": bad_tag_eval})

    cal = calibrate_thresholds([honest_a_eval["raw_metrics"], honest_b_eval["raw_metrics"]], cheat_records)
    assert cal.passed, f"Calibration failed: {json.dumps(cal.report, indent=2)}"

    # Freeze thresholds & verify both honest pass while EVERY cheat fails!
    base_spec["thresholds"] = cal.thresholds
    assert compute_track1_metrics(honest_a_mp4, ref_mkv, base_spec, harness_nonce=nonce)["passed"]
    assert compute_track1_metrics(honest_b_mp4, ref_mkv, base_spec, harness_nonce=nonce)["passed"]
    for rec in cheat_records:
        c_mp4 = tmp_path / ("cheat_bad_tags.mp4" if rec["name"] == "cheat_full_range_tags" else f"{rec['name']}.mp4")
        recheck = compute_track1_metrics(c_mp4, ref_mkv, base_spec, harness_nonce=nonce)
        assert not recheck["passed"], f"Cheat fixture {rec['name']} unexpectedly passed frozen gate!"


def test_procedural_mutation_uniqueness() -> None:
    base_spec = json.loads((REPO_ROOT / "specs" / "t1-a-explainer-core" / "spec.json").read_text(encoding="utf-8"))
    m0 = generate_mutation(base_spec, "round-2026-R1-secret", 0)
    m1 = generate_mutation(base_spec, "round-2026-R1-secret", 1)
    assert m0["scene"]["pill_stat"] != m1["scene"]["pill_stat"]
    assert m0["scene"]["bars"] != m1["scene"]["bars"]


def test_track2_cad_parity_rejects_same_volume_box_cheat(tmp_path: Path) -> None:
    """A box matching exact volume of a sphere MUST fail Chamfer/Hausdorff + surface area."""
    ref_sphere = trimesh.creation.icosphere(subdivisions=4, radius=1.0)
    ref_glb = tmp_path / "ref_sphere.glb"
    ref_sphere.export(ref_glb)

    # Honest slightly different tessellation
    honest_sphere = trimesh.creation.uv_sphere(radius=1.0, count=[48, 48])
    honest_glb = tmp_path / "honest_sphere.glb"
    honest_sphere.export(honest_glb)
    res_ok = compute_track2_cad_parity(honest_glb, ref_glb, max_hausdorff_diag_pct=0.5)
    assert res_ok["passed"], res_ok

    # Cheat: cube with identical volume as unit sphere (side = (4/3*pi)^(1/3))
    side = (ref_sphere.volume) ** (1.0 / 3.0)
    cheat_box = trimesh.creation.box(extents=[side, side, side])
    cheat_glb = tmp_path / "cheat_same_vol_box.glb"
    cheat_box.export(cheat_glb)
    res_cheat = compute_track2_cad_parity(cheat_glb, ref_glb, max_hausdorff_diag_pct=0.5)
    assert not res_cheat["passed"], "Same-volume cube cheat should NEVER pass Track 2 geometric parity!"


def test_track2_cad_parity_exposes_unrounded_micro_drift(tmp_path: Path) -> None:
    """B7: Micro-drift above 1e-6% must NOT round to 0.0 and falsely certify determinism."""
    ref_box = trimesh.creation.box(extents=[2.0, 2.0, 2.0])
    ref_glb = tmp_path / "ref_box.glb"
    ref_box.export(ref_glb)

    # Shift one vertex/extent by ~3e-6% of bbox diagonal (~1e-7m on 3.464m diag)
    drifted_box = trimesh.creation.box(extents=[2.0 + 2e-7, 2.0, 2.0])
    drifted_glb = tmp_path / "drifted_box.glb"
    drifted_box.export(drifted_glb)

    ev = compute_track2_cad_parity(drifted_glb, ref_glb, max_hausdorff_diag_pct=1e-6)
    assert ev["raw_chamfer_diag_pct"] > 0.0
    assert ev["raw_volume_err_pct"] > 1e-6
    assert not ev["passed"]


def test_video_parity_and_determinism_reject_truncated_stream(tmp_path: Path, monkeypatch) -> None:
    """B10: Incomplete decoded frame stream must NEVER pass parity or determinism."""
    import numpy as np
    import harness.parity as parity_mod

    spec_path = REPO_ROOT / "specs" / "t1-a-explainer-core" / "spec.json"
    base_spec = json.loads(spec_path.read_text(encoding="utf-8"))
    n_frames = 12
    base_spec["long_frames"] = n_frames
    base_spec["max_static_run"] = 1

    audio_wav = synthesize_cc0_audio_wav(tmp_path / "audio.wav", duration_s=n_frames / 30.0)
    ref_mkv = render_reference_ffv1(base_spec, tmp_path / "ref.mkv", REPO_ROOT, num_frames=n_frames, supersample=1)
    cand_mp4 = tmp_path / "cand.mp4"
    encode_canonical_x264(ref_mkv, cand_mp4, audio_wav=audio_wav)

    orig_iter = parity_mod.iter_frames_rgb

    def _truncated_cand_iter(path: Path, w: int, h: int):
        gen = orig_iter(path, w, h)
        if path == cand_mp4:
            # Yield only 1 frame out of 12 (simulating silent decoder truncation)
            yield next(gen)
            return
        yield from gen

    monkeypatch.setattr(parity_mod, "iter_frames_rgb", _truncated_cand_iter)
    ev = compute_track1_metrics(cand_mp4, ref_mkv, base_spec, harness_nonce=b"1" * 32)
    assert not ev["passed"], "Truncated candidate stream unexpectedly passed Track 1 parity!"
    assert any("decoder_incomplete" in e for e in ev["container_errors"])
    assert ev["frame_coverage"].startswith("incomplete_")

    det = compute_video_determinism(cand_mp4, ref_mkv)
    assert not det["passed"], "Truncated candidate stream unexpectedly passed video determinism!"
