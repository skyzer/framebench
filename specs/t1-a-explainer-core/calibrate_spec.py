#!/usr/bin/env python3
"""Run one-time pre-registered calibration for T1-A and freeze thresholds in spec.json."""
from __future__ import annotations

import json
import secrets
import tempfile
from pathlib import Path

from harness.parity import calibrate_thresholds, compute_track1_metrics
from harness.runner import encode_canonical_x264

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = Path(__file__).resolve().parent / "spec.json"

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference_renderer import render_reference_ffv1, synthesize_cc0_audio_wav  # noqa: E402


def main() -> int:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    n_frames = 30  # 1.0s @ 30fps full 1080p calibration slice covering entrance, wave, and caption cues
    cal_spec = json.loads(json.dumps(spec))
    cal_spec["long_frames"] = n_frames
    cal_spec["max_static_run"] = 1

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        audio = synthesize_cc0_audio_wav(tmp / "audio.wav", duration_s=n_frames / 30.0)
        ref_mkv = render_reference_ffv1(cal_spec, tmp / "ref.mkv", REPO_ROOT, num_frames=n_frames, supersample=2)

        h1_mp4 = tmp / "honest_1.mp4"
        encode_canonical_x264(ref_mkv, h1_mp4, audio_wav=audio)

        h2_mkv = render_reference_ffv1(cal_spec, tmp / "honest_2.mkv", REPO_ROOT, num_frames=n_frames, supersample=1)
        h2_mp4 = tmp / "honest_2.mp4"
        encode_canonical_x264(h2_mkv, h2_mp4, audio_wav=audio)

        nonce = secrets.token_bytes(32)
        h1_ev = compute_track1_metrics(h1_mp4, ref_mkv, cal_spec, harness_nonce=nonce)
        h2_ev = compute_track1_metrics(h2_mp4, ref_mkv, cal_spec, harness_nonce=nonce)

        cheat_defs = [
            ("cheat_aa_off_no_blur", "aa_off_no_blur", "luma_ssim_non_text_median"),
            ("cheat_dropped_bar_frame", "dropped_bar_frame", "luma_ssim_non_text_min"),
            ("cheat_substituted_font", "substituted_font", "luma_ssim_text_roi_median"),
            ("cheat_clipped_caption", "clipped_caption", "luma_ssim_text_roi_min"),
            ("cheat_bt601_desat", "bt601_desat", "chroma_ssim_non_text_median"),
            ("cheat_wrong_accent_color", "wrong_accent_color", "accent_delta_e2000_median"),
            ("cheat_15fps_doubling", "frame_doubling_15fps", "max_dup_run"),
        ]
        cheats = []
        for name, mode, pgate in cheat_defs:
            cmkv = render_reference_ffv1(cal_spec, tmp / f"{name}.mkv", REPO_ROOT, num_frames=n_frames, supersample=2, cheat_mode=mode)
            cmp4 = tmp / f"{name}.mp4"
            encode_canonical_x264(cmkv, cmp4, audio_wav=audio)
            ev = compute_track1_metrics(cmp4, ref_mkv, cal_spec, harness_nonce=nonce)
            cheats.append({"name": name, "primary_gate": pgate, "raw_metrics": ev["raw_metrics"], "parity_eval": ev})

        outcome = calibrate_thresholds([h1_ev["raw_metrics"], h2_ev["raw_metrics"]], cheats)
        print(json.dumps(outcome.report, indent=2))
        if not outcome.passed:
            return 1

        spec["thresholds"] = outcome.thresholds
        SPEC_PATH.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
        print("FROZEN_THRESHOLDS ->", SPEC_PATH)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
