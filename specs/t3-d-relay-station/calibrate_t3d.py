#!/usr/bin/env python3
"""Pre-registered 6-metric cheat-corpus calibrator for Track 3D (T3-D Relay Station).

Runs 2 honest 64-spp implementations (OptiX & CUDA) plus 6 primary-mapped cheat fixtures
against a converged 192-spp reference on a fast 4-frame prefix (frames 55..58) and writes
frozen calibrated thresholds into specs/t3-d-relay-station/spec.json.
"""
from __future__ import annotations

import argparse
import json
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from harness.parity import calibrate_thresholds, compute_track1_metrics, sha256_file
from harness.runner import encode_canonical_x264

REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_PATH = REPO_ROOT / "specs" / "t3-d-relay-station" / "spec.json"
ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3d.py"


def _png_seq_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 24) -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-i", str(png_dir / "frame_%04d.png"),
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0",
            str(out_mkv),
        ],
        check=True,
    )


def _render_case(
    blender_bin: str,
    blend_path: Path,
    backend: str,
    samples: int,
    frames: int,
    frame_start: int,
    work_dir: Path,
    tag: str,
    cheat: str | None = None,
) -> Path:
    odir = work_dir / f"png_{tag}"
    cmd = [
        blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
        "--python", str(ADAPTER), "--",
        "--spec", str(SPEC_PATH),
        "--blend", str(blend_path),
        "--out-dir", str(odir),
        "--backend", backend,
        "--samples", str(samples),
        "--frame-start", str(frame_start),
        "--frames", str(frames),
    ]
    if cheat:
        cmd.extend(["--cheat", cheat])
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    mkv = work_dir / f"{tag}.mkv"
    _png_seq_to_ffv1(odir, mkv)
    return mkv


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--blend", type=Path, required=True)
    ap.add_argument("--frames", type=int, default=4)
    ap.add_argument("--ref-cache", type=Path, default=Path("/tmp/fb_t3d_calib_ref.mkv"))
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    fstart = int(spec["frame_start"])
    samples = int(spec["samples"])
    ref_samples = int(spec["ref_samples"])
    nonce = secrets.token_bytes(32)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        if args.ref_cache.exists():
            print(f"[T3-D Calib] Reusing cached {ref_samples}-spp reference {args.ref_cache}", flush=True)
            ref_mkv = args.ref_cache
        else:
            print(f"[T3-D Calib] Rendering {ref_samples}-spp reference ({args.frames}f)...", flush=True)
            ref_mkv = _render_case(args.blender_bin, args.blend, "OPTIX", ref_samples, args.frames, fstart, tmp, "ref")
            args.ref_cache.parent.mkdir(parents=True, exist_ok=True)
            import shutil
            shutil.copy2(ref_mkv, args.ref_cache)
            ref_mkv = args.ref_cache

        honest_raws: list[dict[str, float]] = []
        for tag, backend in (("honest_optix", "OPTIX"), ("honest_cuda", "CUDA")):
            print(f"[T3-D Calib] Rendering {tag}...", flush=True)
            mkv = _render_case(args.blender_bin, args.blend, backend, samples, args.frames, fstart, tmp, tag)
            mp4 = tmp / f"{tag}.mp4"
            encode_canonical_x264(mkv, mp4)
            ev = compute_track1_metrics(mp4, ref_mkv, spec, harness_nonce=nonce)
            assert ev["container_errors"] == [], f"{tag} container errors: {ev['container_errors']}"
            print(f"  {tag}: {ev['raw_metrics']}", flush=True)
            honest_raws.append(ev["raw_metrics"])

        cheat_defs = [
            ("cheat_shifted_camera", "shifted_camera", "luma_ssim_non_text_median"),
            ("cheat_low_samples_4spp", "low_samples_4spp", "luma_ssim_non_text_min"),
            ("cheat_disabled_compositor", "disabled_compositor", "luma_ssim_text_roi_median"),
            ("cheat_wrong_exposure", "wrong_exposure", "luma_ssim_text_roi_min"),
            ("cheat_bt601_desat", "bt601_desat", "chroma_ssim_non_text_median"),
            ("cheat_wrong_exposure_de", "wrong_exposure", "accent_delta_e2000_median"),
            ("cheat_frozen_frames", "frozen_frames", "max_dup_run"),
        ]
        cheat_records: list[dict[str, Any]] = []
        rendered_cache: dict[str, dict[str, Any]] = {}
        for name, cheat_mode, primary_gate in cheat_defs:
            if cheat_mode not in rendered_cache:
                print(f"[T3-D Calib] Rendering {cheat_mode}...", flush=True)
                mkv = _render_case(args.blender_bin, args.blend, "OPTIX", samples, args.frames, fstart, tmp, cheat_mode, cheat=cheat_mode)
                mp4 = tmp / f"{cheat_mode}.mp4"
                encode_canonical_x264(mkv, mp4)
                rendered_cache[cheat_mode] = compute_track1_metrics(mp4, ref_mkv, spec, harness_nonce=nonce)
                print(f"  {cheat_mode}: {rendered_cache[cheat_mode]['raw_metrics']} max_dup={rendered_cache[cheat_mode]['max_dup_run']}", flush=True)
            ev = rendered_cache[cheat_mode]
            cheat_records.append({"name": name, "primary_gate": primary_gate, "raw_metrics": ev["raw_metrics"], "parity_eval": ev})

        outcome = calibrate_thresholds(honest_raws, cheat_records)
        print(json.dumps({"passed": outcome.passed, "thresholds": outcome.thresholds, "report": outcome.report}, indent=2))
        if args.write and outcome.passed:
            spec["thresholds"] = outcome.thresholds
            spec["calibration_status"] = "frozen_cross_engine"
            SPEC_PATH.write_text(json.dumps(spec, indent=2) + "\n", encoding="utf-8")
            sha_path = SPEC_PATH.parent / "assets.sha256"
            sha_path.write_text(f"{sha256_file(SPEC_PATH)}  spec.json\n", encoding="utf-8")
            print(f"[T3-D Calib] Wrote frozen thresholds to {SPEC_PATH} and updated {sha_path}")
        return 0 if outcome.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
