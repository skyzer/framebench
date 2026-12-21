#!/usr/bin/env python3
"""Run pre-registered cross-engine calibration for T1-A and freeze thresholds in spec.json.

Calibrates against TWO independent honest engine families (fframes Skia SVG + Playwright
Chromium Canvas 2D) compared against the non-ranked 2x SSAA Pillow FFV1 reference, plus all
8 mandatory cheat fixtures (6 continuous metrics + 2 discrete gates).
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path

from harness.parity import calibrate_thresholds, compute_track1_metrics
from harness.runner import encode_canonical_x264

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = Path(__file__).resolve().parent / "spec.json"

sys.path.insert(0, str(Path(__file__).resolve().parent))
from reference_renderer import render_reference_ffv1, synthesize_cc0_audio_wav  # noqa: E402


def _encode_wrong_tags_cheat(in_mkv: Path, out_mp4: Path, audio_wav: Path) -> None:
    """Cheat #8: deliberate BT.601 / full-range mismatch caught by discrete container_tags gate."""
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(in_mkv),
            "-i",
            str(audio_wav),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "pc",
            "-colorspace",
            "smpte170m",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            str(out_mp4),
        ],
        check=True,
    )


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frames", type=int, default=60, help="Calibration frame count (default 60 = 2.0s)")
    ap.add_argument(
        "--fframes-bin",
        type=Path,
        default=REPO_ROOT / "engines" / "fframes" / "target" / "release" / "framebench-fframes-t1a",
    )
    ap.add_argument(
        "--playwright-script",
        type=Path,
        default=REPO_ROOT / "engines" / "playwright-canvas" / "render.mjs",
    )
    ap.add_argument("--chromium-exe", default=os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"))
    ap.add_argument(
        "--write",
        action="store_true",
        help="Persist frozen thresholds and spec_version=1.0.0 into spec.json",
    )
    args = ap.parse_args()

    if not args.fframes_bin.exists():
        raise FileNotFoundError(f"fframes binary not found: {args.fframes_bin}")
    if not args.playwright_script.exists():
        raise FileNotFoundError(f"playwright adapter not found: {args.playwright_script}")

    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    n_frames = int(args.frames)
    cal_spec = json.loads(json.dumps(spec))
    cal_spec["long_frames"] = n_frames
    cal_spec["max_static_run"] = 1

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        cal_spec_path = tmp / "cal_spec.json"
        cal_spec_path.write_text(json.dumps(cal_spec, indent=2), encoding="utf-8")

        audio = synthesize_cc0_audio_wav(tmp / "audio.wav", duration_s=n_frames / float(cal_spec["fps"]))
        ref_mkv = render_reference_ffv1(cal_spec, tmp / "ref.mkv", REPO_ROOT, num_frames=n_frames, supersample=2)

        # Honest implementation #1: fframes 1.5.0 (Rust + Skia SVG)
        h1_mp4 = tmp / "honest_fframes_skia_cpu.mp4"
        subprocess.run(
            [
                str(args.fframes_bin),
                "--spec",
                str(cal_spec_path),
                "--repo-root",
                str(REPO_ROOT),
                "--frames",
                str(n_frames),
                "--mode",
                "x264",
                "--audio",
                str(audio),
                "render",
                "-o",
                str(h1_mp4),
                "--renderer",
                "skia-cpu",
            ],
            check=True,
        )

        # Honest implementation #2: Playwright Canvas 2D (Headless Chromium)
        h2_mp4 = tmp / "honest_playwright_canvas.mp4"
        env = dict(os.environ)
        if args.chromium_exe:
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = args.chromium_exe
        subprocess.run(
            [
                "node",
                str(args.playwright_script),
                "--spec",
                str(cal_spec_path),
                "--out",
                str(h2_mp4),
                "--frames",
                str(n_frames),
                "--repo-root",
                str(REPO_ROOT),
                "--mode",
                "x264",
                "--audio",
                str(audio),
            ],
            check=True,
            env=env,
        )

        nonce = secrets.token_bytes(32)
        h1_ev = compute_track1_metrics(h1_mp4, ref_mkv, cal_spec, harness_nonce=nonce)
        h2_ev = compute_track1_metrics(h2_mp4, ref_mkv, cal_spec, harness_nonce=nonce)

        if h1_ev["container_errors"] or h2_ev["container_errors"]:
            print("HONEST CONTAINER ERRORS:", h1_ev["container_errors"], h2_ev["container_errors"])
            return 1

        print("HONEST #1 (fframes skia-cpu):", json.dumps(h1_ev["raw_metrics"]))
        print("HONEST #2 (playwright-canvas):", json.dumps(h2_ev["raw_metrics"]))

        cheat_defs = [
            ("cheat_aa_off_no_blur", "aa_off_no_blur", "luma_ssim_non_text_median"),
            ("cheat_no_blur_only", "no_blur_only", "luma_ssim_text_roi_median"),
            ("cheat_dropped_bar_frame", "dropped_bar_frame", "luma_ssim_non_text_min"),
            ("cheat_substituted_font", "substituted_font", "luma_ssim_text_roi_median"),
            ("cheat_clipped_caption", "clipped_caption", "luma_ssim_text_roi_min"),
            ("cheat_bt601_desat", "bt601_desat", "chroma_ssim_non_text_median"),
            ("cheat_wrong_accent_color", "wrong_accent_color", "accent_delta_e2000_median"),
            ("cheat_15fps_doubling", "frame_doubling_15fps", "max_dup_run"),
        ]
        cheats = []
        for name, mode, pgate in cheat_defs:
            cmkv = render_reference_ffv1(
                cal_spec, tmp / f"{name}.mkv", REPO_ROOT, num_frames=n_frames, supersample=2, cheat_mode=mode
            )
            cmp4 = tmp / f"{name}.mp4"
            encode_canonical_x264(cmkv, cmp4, audio_wav=audio)
            ev = compute_track1_metrics(cmp4, ref_mkv, cal_spec, harness_nonce=nonce)
            cheats.append({"name": name, "primary_gate": pgate, "raw_metrics": ev["raw_metrics"], "parity_eval": ev})

        # Cheat #8: discrete container/color-tag gate
        wrong_tags_mp4 = tmp / "cheat_wrong_color_tags.mp4"
        _encode_wrong_tags_cheat(ref_mkv, wrong_tags_mp4, audio)
        ev_tags = compute_track1_metrics(wrong_tags_mp4, ref_mkv, cal_spec, harness_nonce=nonce)
        cheats.append(
            {
                "name": "cheat_wrong_color_tags",
                "primary_gate": "container_tags",
                "raw_metrics": ev_tags["raw_metrics"],
                "parity_eval": ev_tags,
            }
        )

        outcome = calibrate_thresholds([h1_ev["raw_metrics"], h2_ev["raw_metrics"]], cheats)
        print(json.dumps(outcome.report, indent=2))
        if not outcome.passed:
            return 1

        if args.write:
            spec["spec_version"] = "1.1.0"
            spec["calibration_status"] = "frozen_cross_engine"
            spec["calibration_engines"] = ["fframes-1.5.0-skia-cpu", "playwright-canvas-chromium"]
            spec["calibration_frames"] = n_frames
            spec["thresholds"] = outcome.thresholds
            SPEC_PATH.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
            print("FROZEN_SPEC_1.1.0 ->", SPEC_PATH)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
