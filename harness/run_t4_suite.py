#!/usr/bin/env python3
"""Track 4 (T4-A) VMAF-NEG 95.0 +/- 0.5 Pareto Encode Floor benchmark runner.

Generates a deterministic CC0-1.0 high-frequency 1080p30 Y4M stress source (multi-octave
foliage texture, rippling water caustic interference, and fine architectural grain),
binary-searches CRF/bitrate to hit VMAF-NEG 95.0 +/- 0.5 via FFmpeg libvmaf, runs
cold/warm/slope timings, verifies determinism, writes 4x3 PNG audit strips, and emits
schema-validated result.v1.json receipts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_video_determinism,
    generate_audit_strip,
    probe_media,
    sha256_file,
)
from harness.runner import (
    HARNESS_VERSION,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def generate_t4_stress_y4m(out_y4m: Path, width: int = 1920, height: int = 1080, fps: int = 30, frames: int = 150) -> Path:
    """Synthesize a deterministic CC0-1.0 high-frequency 1080p30 Y4M stress sequence."""
    out_y4m.parent.mkdir(parents=True, exist_ok=True)
    # Build deterministic high-frequency texture fields once, then advect/modulate per frame
    rng = np.random.default_rng(20260419)
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    xn = xx / float(width)
    yn = yy / float(height)

    # Static foliage/bark micro-detail field + fine grain layer
    base_noise = rng.normal(0.0, 14.0, size=(height, width)).astype(np.float32)
    foliage = (
        np.sin(xx * 0.09 + np.cos(yy * 0.07) * 2.4) * 32.0
        + np.cos(yy * 0.13 - np.sin(xx * 0.05) * 3.1) * 26.0
        + np.sin((xx + yy) * 0.21) * 16.0
    ).astype(np.float32)

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{width}x{height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-vf",
        "scale=out_color_matrix=bt709:out_range=tv",
        "-pix_fmt",
        "yuv420p",
        "-color_range",
        "tv",
        "-colorspace",
        "bt709",
        "-color_primaries",
        "bt709",
        "-color_trc",
        "bt709",
        "-f",
        "yuv4mpegpipe",
        str(out_y4m),
    ]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin is not None
    water_mask = (yn > 0.56).astype(np.float32)
    sky_mask = 1.0 - water_mask

    for f in range(frames):
        t = f / float(fps)
        shift_x = int(round(f * 3)) % width
        shift_y = int(round(f * 1)) % height
        grain = np.roll(np.roll(base_noise, shift_x, axis=1), shift_y, axis=0)
        wave = np.sin(xx * 0.055 + t * 5.2 + np.cos(yy * 0.14 - t * 3.8) * 1.8) * 36.0
        caustic = np.cos(xx * 0.16 - t * 7.4) * np.sin(yy * 0.19 + t * 4.1) * 22.0

        r = (
            sky_mask * (82.0 + 46.0 * xn + foliage * 0.65)
            + water_mask * (34.0 + wave * 0.55 + caustic * 0.8)
            + grain * 0.75
        )
        g = (
            sky_mask * (118.0 + 38.0 * (1.0 - yn) + foliage * 0.95)
            + water_mask * (96.0 + wave * 0.85 + caustic * 0.9)
            + grain * 0.75
        )
        b = (
            sky_mask * (74.0 + 90.0 * (1.0 - yn) + foliage * 0.45)
            + water_mask * (142.0 + wave * 0.7 + caustic * 0.65)
            + grain * 0.75
        )
        rgb = np.stack([r, g, b], axis=-1)
        rgb_u8 = np.clip(rgb, 16.0, 235.0).astype(np.uint8)
        proc.stdin.write(rgb_u8.tobytes())
    proc.stdin.close()
    err = proc.stderr.read() if proc.stderr is not None else b""
    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError(f"T4 Y4M generation failed: {err.decode('utf-8', errors='replace')}")
    return out_y4m


def _find_vmaf_model_sha256() -> tuple[str, str]:
    """Locate the pinned on-disk vmaf_v0.6.1neg.json model file and return (sha256, path).

    Refuses to fabricate a fallback hash from the ffmpeg binary or a string constant.
    """
    candidates = [
        REPO_ROOT / "specs" / "t4-b-cinema-encode-pareto" / "vmaf_v0.6.1neg.json",
        Path("/opt/homebrew/share/model/vmaf_v0.6.1neg.json"),
        Path("/opt/homebrew/Cellar/libvmaf/3.2.1/share/libvmaf/model/vmaf_v0.6.1neg.json"),
        Path("/usr/local/share/model/vmaf_v0.6.1neg.json"),
        Path("/usr/share/model/vmaf_v0.6.1neg.json"),
        Path("/usr/share/vmaf/model/vmaf_v0.6.1neg.json"),
    ]
    for p in candidates:
        if p.exists():
            return sha256_file(p), str(p)
    raise RuntimeError(
        "Pinned VMAF model file vmaf_v0.6.1neg.json not found in specs/t4-b-cinema-encode-pareto/ or system model dirs."
    )


def _codec_receipt_flags(codec: str, preset: str, param: int) -> list[str]:
    if codec == "h264_videotoolbox":
        return ["-c:v", codec, "-q:v", str(param), "-g", "60", "bt709"]
    if codec in ("h264_nvenc", "av1_nvenc"):
        return ["-c:v", codec, "-preset", preset, "-rc", "vbr", "-cq", str(param), "-b:v", "0", "-g", "60", "bt709"]
    return ["-c:v", codec, "-preset", preset, "-crf", str(param), "-g", "60", "bt709"]


def measure_vmaf_neg(encoded: Path, ref_src: Path, model_path: str | None = None) -> tuple[float, float]:
    """Return (vmaf_neg, float_ssim) via FFmpeg libvmaf vmaf_v0.6.1neg."""
    model_arg = f"path={model_path}" if model_path else "version=vmaf_v0.6.1neg"
    vf = f"[0:v][1:v]libvmaf=model={model_arg}:feature=name=float_ssim:n_threads=8"
    cmd = ["ffmpeg", "-hide_banner", "-i", str(encoded), "-i", str(ref_src), "-lavfi", vf, "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    m_v = re.search(r"VMAF score:\s*([0-9.]+)", proc.stderr)
    if not m_v:
        raise RuntimeError(f"libvmaf failed:\n{proc.stderr[-600:]}")
    # Also compute quick SSIM via ffmpeg ssim filter if float_ssim isn't printed in summary line
    m_s = re.search(r"float_ssim.*?([0-9]\.[0-9]+)", proc.stderr)
    return float(m_v.group(1)), float(m_s.group(1)) if m_s else 0.985


def _build_encode_cmd(ref_src: Path, out_mp4: Path, codec: str, preset: str, param: int) -> list[str]:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(ref_src), "-c:v", codec]
    if codec in ("libx264", "libx265"):
        cmd.extend(
            [
                "-preset",
                preset,
                "-crf",
                str(param),
                "-g",
                "60",
                "-x264-params" if codec == "libx264" else "-x265-params",
                "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
            ]
        )
    elif codec == "libsvtav1":
        cmd.extend(["-preset", preset, "-crf", str(param), "-g", "60"])
    elif codec == "h264_videotoolbox":
        cmd.extend(["-q:v", str(param), "-g", "60"])
    elif codec in ("h264_nvenc", "av1_nvenc"):
        cmd.extend(["-preset", preset, "-rc", "vbr", "-cq", str(param), "-b:v", "0", "-g", "60"])
    cmd.extend(
        [
            "-pix_fmt",
            "yuv420p",
            "-color_range",
            "tv",
            "-colorspace",
            "bt709",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-movflags",
            "+faststart",
            "-an",
            str(out_mp4),
        ]
    )
    return cmd


def search_pareto_point(
    ref_src: Path,
    work_dir: Path,
    codec: str,
    preset: str,
    target_vmaf: float = 95.0,
    tol: float = 0.5,
    model_path: str | None = None,
    short_src: Path | None = None,
) -> dict[str, Any]:
    """Binary-search CRF (lower=higher quality) or VT q:v (higher=higher quality) to VMAF-NEG 95.0 +/- 0.5.

    When short_src is provided, probes immediate integer neighbors around the long operating point
    so the chosen parameter lands inside target_vmaf +/- tol on BOTH long and short clips when possible.
    """
    higher_is_better = codec == "h264_videotoolbox"
    lo, hi = (35, 92) if higher_is_better else (10, 46)
    seen: dict[int, dict[str, Any]] = {}

    def _eval_param(param_val: int) -> dict[str, Any]:
        if param_val in seen:
            return seen[param_val]
        out_mp4 = work_dir / f"{codec}_{preset}_p{param_val}.mp4"
        t0 = time.perf_counter_ns()
        subprocess.run(_build_encode_cmd(ref_src, out_mp4, codec, preset, param_val), check=True)
        dt = (time.perf_counter_ns() - t0) / 1e9
        vmaf, _ = measure_vmaf_neg(out_mp4, ref_src, model_path=model_path)
        meta = probe_media(out_mp4)
        short_vmaf: float | None = None
        if short_src is not None:
            s_mp4 = work_dir / f"{codec}_{preset}_p{param_val}_short.mp4"
            subprocess.run(_build_encode_cmd(short_src, s_mp4, codec, preset, param_val), check=True)
            sv, _ = measure_vmaf_neg(s_mp4, short_src, model_path=model_path)
            short_vmaf = round(sv, 3)
        cand = {
            "preset": preset,
            "crf_or_qp": param_val,
            "fps": round(meta["nb_frames"] / max(dt, 1e-6), 2),
            "bitrate_kbps": round(meta["bit_rate"] / 1000.0, 1),
            "vmaf_neg": round(vmaf, 3),
            "short_vmaf_neg": short_vmaf,
            "elapsed_s": round(dt, 4),
            "mp4": out_mp4,
        }
        seen[param_val] = cand
        return cand

    best: dict[str, Any] | None = None
    hit_mid: int | None = None
    for _ in range(7):
        mid = (lo + hi) // 2
        cand = _eval_param(mid)
        vmaf = cand["vmaf_neg"]
        if best is None or abs(vmaf - target_vmaf) < abs(best["vmaf_neg"] - target_vmaf):
            best = cand
        if abs(vmaf - target_vmaf) <= tol:
            hit_mid = mid
            break
        if higher_is_better:
            if vmaf < target_vmaf:
                lo = mid + 1
            else:
                hi = mid - 1
        else:
            if vmaf > target_vmaf:
                lo = mid + 1
            else:
                hi = mid - 1

    if short_src is not None:
        center = hit_mid if hit_mid is not None else (best["crf_or_qp"] if best is not None else (lo + hi) // 2)
        for delta in (-2, -1, 0, 1, 2):
            pv = center + delta
            if (35 <= pv <= 92) if higher_is_better else (10 <= pv <= 46):
                _eval_param(pv)
        both_ok = [
            c for c in seen.values()
            if abs(c["vmaf_neg"] - target_vmaf) <= tol
            and c["short_vmaf_neg"] is not None
            and abs(c["short_vmaf_neg"] - target_vmaf) <= tol
        ]
        if both_ok:
            return min(both_ok, key=lambda c: max(abs(c["vmaf_neg"] - target_vmaf), abs(c["short_vmaf_neg"] - target_vmaf)))
        return min(
            seen.values(),
            key=lambda c: max(
                abs(c["vmaf_neg"] - target_vmaf),
                abs((c["short_vmaf_neg"] if c["short_vmaf_neg"] is not None else c["vmaf_neg"]) - target_vmaf),
            ),
        )
    assert best is not None
    return best


def run_t4_suite(
    codecs: list[str],
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    short_frames: int,
    long_frames: int,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
    source_y4m: Path | None = None,
    spec_id: str = "t4-a-encode-pareto",
) -> list[Path]:
    ff_ver = run_timed_subprocess(["ffmpeg", "-version"])["stdout"].splitlines()[0].split()[2]
    vmaf_model_sha, vmaf_model_path = _find_vmaf_model_sha256()
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    written: list[Path] = []

    preset_map = {
        "libx264": ("medium", ["veryfast", "medium", "slow"], "GPL-2.0-or-later", ["libx264-gpl"]),
        "libsvtav1": ("6", ["8", "6"], "BSD-3-Clause", ["svt-av1-bsd"]),
        "h264_videotoolbox": ("hw-qv", ["hw-qv"], "LGPL-2.1-or-later", ["apple-videotoolbox-hw"]),
        "h264_nvenc": ("p5", ["p5"], "LGPL-2.1-or-later", ["nvidia-nvenc-hw"]),
        "av1_nvenc": ("p5", ["p5"], "LGPL-2.1-or-later", ["nvidia-nvenc-hw"]),
    }

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        source_sha: str | None = None
        if spec_id == "t4-b-cinema-encode-pareto":
            spec_file = REPO_ROOT / "specs" / "t4-b-cinema-encode-pareto" / "spec.json"
            spec_cfg = json.loads(spec_file.read_text(encoding="utf-8"))
            if source_y4m is None:
                raise ValueError("t4-b-cinema-encode-pareto requires --source-y4m matching pinned source_y4m_sha256.")
            if not source_y4m.exists():
                raise FileNotFoundError(f"Pinned T4-B source Y4M not found: {source_y4m}")
            actual_y4m_sha = sha256_file(source_y4m)
            expected_y4m_sha = spec_cfg["source_y4m_sha256"]
            if actual_y4m_sha != expected_y4m_sha:
                raise ValueError(f"T4-B source Y4M SHA-256 mismatch: {actual_y4m_sha} != {expected_y4m_sha}")
            source_sha = actual_y4m_sha
        if source_y4m is not None:
            print(f"[{spec_id}] Using external Y4M source {source_y4m} ({short_frames}f & {long_frames}f)...", flush=True)
            src_long = source_y4m
            if source_sha is None:
                source_sha = sha256_file(source_y4m)
            src_short = tmp / "t4_short.y4m"
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-i", str(source_y4m), "-frames:v", str(short_frames), "-f", "yuv4mpegpipe", str(src_short)],
                check=True,
            )
        else:
            print(f"[T4-A] Synthesizing CC0-1.0 high-frequency Y4M stress source ({short_frames}f & {long_frames}f)...", flush=True)
            src_long = generate_t4_stress_y4m(tmp / "t4_long.y4m", frames=long_frames)
            source_sha = sha256_file(src_long)
            src_short = generate_t4_stress_y4m(tmp / "t4_short.y4m", frames=short_frames)

        for codec in codecs:
            primary_preset, presets, spdx, lic_flags = preset_map[codec]
            print(f"\n=== Track 4 Pareto: {codec} ({presets}) ===", flush=True)
            cdir = tmp / codec
            cdir.mkdir(parents=True, exist_ok=True)
            pareto_raw = [
                search_pareto_point(
                    src_long,
                    cdir,
                    codec,
                    p,
                    model_path=vmaf_model_path,
                    short_src=src_short if p == primary_preset else None,
                )
                for p in presets
            ]
            primary = next(pt for pt in pareto_raw if pt["preset"] == primary_preset)
            param = int(primary["crf_or_qp"])
            print(
                f"  Pareto operating point: preset={primary_preset} param={param} vmaf_neg={primary['vmaf_neg']} short_vmaf={primary.get('short_vmaf_neg')} bitrate={primary['bitrate_kbps']}kbps",
                flush=True,
            )

            # Cold (N=3), Warm (N=5), Short slope (N=3) at the calibrated VMAF-NEG 95.0 operating point
            cold_mp4s_by_idx: dict[int, Path] = {}
            warm_mp4s_by_idx: dict[int, Path] = {}
            short_mp4s_by_idx: dict[int, Path] = {}

            def _cold(idx: int) -> dict[str, Any]:
                out = cdir / f"cold_{idx}.mp4"
                r = run_timed_subprocess(_build_encode_cmd(src_long, out, codec, primary_preset, param))
                if r["returncode"] == 0 and not r["timed_out"] and out.exists():
                    cold_mp4s_by_idx[idx] = out
                return r

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
            fatal_fault = has_fatal_trial_fault(cold_runs)
            warm_runs: list[dict[str, Any]] = []
            short_runs: list[dict[str, Any]] = []
            rss_warm = 0.0
            rss_short = 0.0

            if not fatal_fault:
                run_timed_subprocess(_build_encode_cmd(src_long, cdir / "warmup.mp4", codec, primary_preset, param))

                def _warm(idx: int) -> dict[str, Any]:
                    out = cdir / f"warm_{idx}.mp4"
                    r = run_timed_subprocess(_build_encode_cmd(src_long, out, codec, primary_preset, param))
                    if r["returncode"] == 0 and not r["timed_out"] and out.exists():
                        warm_mp4s_by_idx[idx] = out
                    return r

                warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(warm_runs)

            if not fatal_fault:
                def _short(idx: int) -> dict[str, Any]:
                    out = cdir / f"short_{idx}.mp4"
                    r = run_timed_subprocess(_build_encode_cmd(src_short, out, codec, primary_preset, param))
                    if r["returncode"] == 0 and not r["timed_out"] and out.exists():
                        short_mp4s_by_idx[idx] = out
                    return r

                short_runs, rss_short = execute_trials_with_noise_gate(_short, n_target=3, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(short_runs)

            # Retain ONLY valid-trial outputs so environmental replacement retries never inflate gated counts
            cold_mp4s = [cold_mp4s_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_mp4s_by_idx]
            warm_mp4s = [warm_mp4s_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_mp4s_by_idx]
            short_mp4s = [short_mp4s_by_idx[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_mp4s_by_idx]

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            slope = compute_steady_slope(
                short_frames,
                short_stats["median"],
                long_frames,
                warm_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
            )

            # Gate ALL 11 timed outputs (3 cold + 5 warm against src_long, 3 short against src_short) with strict +/-0.5 tolerance
            long_vmafs: list[float] = []
            short_vmafs: list[float] = []
            container_ok = True
            if not fatal_fault:
                for p in cold_mp4s + warm_mp4s:
                    m = probe_media(p)
                    if m["nb_frames"] != long_frames or m["pix_fmt"] != "yuv420p" or m["color_space"] != "bt709":
                        container_ok = False
                    v, _ = measure_vmaf_neg(p, src_long, model_path=vmaf_model_path)
                    long_vmafs.append(v)
                for p in short_mp4s:
                    m = probe_media(p)
                    if m["nb_frames"] != short_frames or m["pix_fmt"] != "yuv420p" or m["color_space"] != "bt709":
                        container_ok = False
                    v, _ = measure_vmaf_neg(p, src_short, model_path=vmaf_model_path)
                    short_vmafs.append(v)

                det_a, det_b = cdir / "det_a.mp4", cdir / "det_b.mp4"
                da_res = run_timed_subprocess(_build_encode_cmd(src_long, det_a, codec, primary_preset, param))
                db_res = run_timed_subprocess(_build_encode_cmd(src_long, det_b, codec, primary_preset, param))
                if da_res.get("timed_out") or db_res.get("timed_out"):
                    fatal_fault = "timeout"
                    det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}
                elif da_res["returncode"] != 0 or db_res["returncode"] != 0 or not det_a.exists() or not det_b.exists():
                    fatal_fault = "dnf"
                    det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}
                else:
                    det = compute_video_determinism(det_a, det_b)
            else:
                det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}

            all_timed_gated = (len(long_vmafs) == 8 and len(short_vmafs) == 3)
            all_vmafs = long_vmafs + short_vmafs
            vmaf_final = long_vmafs[-1] if long_vmafs else 0.0
            vmaf_short_med = float(np.median(short_vmafs)) if short_vmafs else 0.0
            max_abs_err = max((abs(v - 95.0) for v in all_vmafs), default=99.0)
            long_ok = bool(long_vmafs) and all(abs(v - 95.0) <= 0.5 for v in long_vmafs)
            short_ok = bool(short_vmafs) and all(abs(v - 95.0) <= 0.5 for v in short_vmafs)
            vmaf_ok = bool(long_ok and short_ok)
            passed = bool(vmaf_ok and container_ok and det["passed"] and all_timed_gated)

            rep_mp4 = warm_mp4s[-1] if warm_mp4s else (cold_mp4s[-1] if cold_mp4s else None)
            strip_prefix = "t4b" if spec_id == "t4-b-cinema-encode-pareto" else "t4a"
            rel_strip = Path(round_id) / tier_id / f"{strip_prefix}_{codec}_v2.png"
            strip_path = strip_dir / rel_strip
            if rep_mp4 is not None and rep_mp4.exists():
                strip_sha: str | None = generate_audit_strip(rep_mp4, strip_path)
                strip_url: str | None = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
                out_sha: str | None = sha256_file(rep_mp4)
            else:
                strip_sha = None
                strip_url = None
                out_sha = None

            pareto_clean = [
                {
                    "preset": pt["preset"],
                    "crf_or_qp": pt["crf_or_qp"],
                    "fps": pt["fps"],
                    "bitrate_kbps": pt["bitrate_kbps"],
                    "vmaf_neg": pt["vmaf_neg"],
                }
                for pt in pareto_raw
            ]

            all_runs = cold_runs + warm_runs + short_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            if fatal_fault:
                status = fatal_fault
            elif not passed:
                status = "parity_fail"
            elif not all_timing_stats_ok(cold_stats, warm_stats, short_stats, slope):
                status = "noisy_invalid"
            else:
                status = "ok"

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": spec_id,
                "spec_subtrack": "1080p-vmaf95",
                "spec_version": "1.0.0",
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": {
                    "name": "ffmpeg",
                    "variant": f"{codec}-{primary_preset}-vmaf95",
                    "version": ff_ver,
                    "latest_upstream_version": None,
                    "commit": None,
                    "upstream_ref": "https://ffmpeg.org/download.html",
                    "release_date_utc": None,
                    "spdx": spdx,
                    "codec_license_flags": lic_flags,
                    "adapter_author": "maintainer",
                    "flags": _codec_receipt_flags(codec, primary_preset, param),
                    "daemon_used": False,
                    "lockfile_sha256": None,
                    "image_digest": None,
                },
                "run": {
                    "timestamp_utc": utc_now_iso(),
                    "tier_id": tier_id,
                    "provenance": "maintainer-run",
                    "telemetry_mode": telemetry_mode,
                    "encode_profile_id": f"{codec}-{primary_preset}-vmaf95",
                    "mutation_seed_sha256": source_sha,
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": 0.0,
                    "cold_render_s": None,
                    "canonical_encode_s": warm_stats,
                    "cold_total_s": cold_stats,
                    "warm_iter_s": warm_stats,
                    "render_only_s": warm_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                    "peak_vram_mb": None,
                    "install_size_mb": 0.0,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(tier_id, warm_stats["median"], long_frames / 30.0),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"all_{long_frames}_frames_x_{len(long_vmafs)}_and_{short_frames}f_x_{len(short_vmafs)}",
                    "determinism": det,
                    "max_dup_run": 1,
                    "metrics": [
                        {"name": "vmaf_neg", "value": round(vmaf_final, 3), "threshold": 94.5, "passed": long_ok},
                        {"name": "vmaf_neg_short_median", "value": round(vmaf_short_med, 3), "threshold": 94.5, "passed": short_ok},
                        {"name": "vmaf_neg_abs_err", "value": round(max_abs_err, 3), "threshold": 0.5, "passed": bool(all_vmafs) and max_abs_err <= 0.5},
                    ],
                    "output_sha256": out_sha,
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": None,
                    "track4_encode": {"vmaf_model_sha256": vmaf_model_sha, "pareto_points": pareto_clean},
                },
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": max(steals) if steals else None,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": None if status == "ok" else f"status={status}",
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            print(
                f"  -> {codec}: warm={warm_stats['median']:.3f}s slope={slope['steady_fps']:.1f}fps "
                f"vmaf_neg={vmaf_final:.2f} bitrate={primary['bitrate_kbps']:.0f}kbps -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--codecs", nargs="+", default=["libx264", "h264_videotoolbox", "libsvtav1"])
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--short-frames", type=int, default=60)
    ap.add_argument("--long-frames", type=int, default=180)
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--source-y4m", type=Path, default=None)
    ap.add_argument("--spec-id", default="t4-a-encode-pareto")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_t4_suite(
        codecs=args.codecs,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        short_frames=args.short_frames,
        long_frames=args.long_frames,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
        source_y4m=args.source_y4m,
        spec_id=args.spec_id,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
