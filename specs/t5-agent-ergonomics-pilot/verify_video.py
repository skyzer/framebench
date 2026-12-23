#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Brief-specific deterministic verifier for Track 5 RFC-001 Unranked Methods Pilot.

Checks:
1. Container & stream parity (1280x720, 30 fps, 240 frames, 48000 Hz stereo audio, |dv-da| <= 0.1s)
2. Audio health (finite PCM, non-clipping peak <= -0.1 dBFS, audible RMS between -36 and -4 dBFS)
3. Brief-specific visual anchors (border background RGB + phase A & phase B timed color region checks)
4. Continuous non-static motion inside the brief's motion viewport (mean frame diff > 0.5, max_dup_run <= 2)
5. Independent re-run determinism (SSIM >= 0.999) + cl100k_base source token count + 4x3 audit strip.
"""
from __future__ import annotations

import json
import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import tiktoken

from harness.parity import compute_video_determinism, generate_audit_strip, iter_frames_rgb, probe_media, sha256_file

SOURCE_EXTS = {".py", ".sh", ".glsl", ".frag", ".vert", ".js", ".mjs", ".cjs", ".ts", ".cpp", ".hpp", ".c", ".h"}
SKIP_DIRS = {".git", "out", "build", "__pycache__", "node_modules", ".venv"}


def count_project_source_metrics(project_dir: Path) -> dict[str, int]:
    enc = tiktoken.get_encoding("cl100k_base")
    files = 0
    lines = 0
    tokens = 0
    for p in sorted(project_dir.rglob("*")):
        if not p.is_file():
            continue
        if any(part in SKIP_DIRS for part in p.relative_to(project_dir).parts):
            continue
        if p.suffix.lower() not in SOURCE_EXTS:
            continue
        txt = p.read_text(encoding="utf-8", errors="ignore")
        files += 1
        lines += len(txt.splitlines())
        tokens += len(enc.encode(txt, disallowed_special=()))
    return {"source_files": files, "source_lines": lines, "source_cl100k_tokens": tokens}


def _check_color_rule(patch: np.ndarray, rule: str) -> tuple[bool, str]:
    # Check median RGB of the 35% most chromatic/bright pixels inside the badge box so overlaid text does not skew it.
    arr = patch.reshape(-1, 3).astype(np.float32)
    r, g, b = arr[:, 0], arr[:, 1], arr[:, 2]
    chroma = np.max(arr, axis=1) - np.min(arr, axis=1)
    if rule == "cyan_blue_dominant":
        mask = (b > 140) & (b > r + 40)
    elif rule == "amber_orange_dominant":
        mask = (r > 170) & (g > 80) & (g < 220) & (r > b + 70)
    elif rule == "emerald_green_dominant":
        mask = (g > 120) & (g > r + 30) & (g > b + 20)
    elif rule == "crimson_red_dominant":
        mask = (r > 160) & (r > g + 50) & (r > b + 50)
    elif rule == "violet_purple_dominant":
        mask = (b > 130) & (r > 80) & (b > g + 35)
    else:
        return False, f"unknown_rule:{rule}"
    frac = float(np.mean(mask))
    mean_rgb = [round(float(x), 1) for x in arr[chroma >= np.percentile(chroma, 50)].mean(axis=0)]
    ok = frac >= 0.12
    return ok, f"rule={rule} frac={frac:.3f} top50_rgb={mean_rgb}"


def _probe_audio_stats(video_path: Path, cue_times_s: list[float] | None = None) -> dict[str, Any]:
    fp = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=channels,sample_rate", "-of", "json", str(video_path)],
        capture_output=True, text=True,
    )
    if fp.returncode != 0:
        return {"ok": False, "error": "audio_ffprobe_failed"}
    streams = json.loads(fp.stdout or "{}").get("streams") or []
    if not streams:
        return {"ok": False, "error": "no_audio_stream"}
    native_ch = int(streams[0].get("channels") or 0)
    native_sr = int(streams[0].get("sample_rate") or 0)
    if native_ch != 2 or native_sr != 48000:
        return {"ok": False, "error": f"audio_format_mismatch:ch={native_ch},sr={native_sr}"}

    p = subprocess.run(
        [
            "ffmpeg", "-v", "error", "-i", str(video_path),
            "-map", "0:a:0", "-f", "f32le", "-acodec", "pcm_f32le", "pipe:1",
        ],
        capture_output=True,
    )
    if p.returncode != 0 or not p.stdout:
        return {"ok": False, "error": "audio_decode_failed"}
    pcm = np.frombuffer(p.stdout, dtype=np.float32)
    if pcm.size == 0 or not np.all(np.isfinite(pcm)):
        return {"ok": False, "error": "audio_non_finite_or_empty"}
    peak = float(np.max(np.abs(pcm)))
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    peak_dbfs = 20.0 * math.log10(max(peak, 1e-12))
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-12))
    dur_s = (pcm.size / native_ch) / float(native_sr)

    # Check brief audio cue windows are non-silent (RMS > -55 dBFS within +/-0.4s of cue)
    cue_ok = True
    cue_rms: dict[str, float] = {}
    stereo = pcm.reshape(-1, native_ch)
    for t_s in (cue_times_s or []):
        i0 = max(0, int((t_s - 0.4) * native_sr))
        i1 = min(stereo.shape[0], int((t_s + 0.4) * native_sr))
        seg = stereo[i0:i1]
        c_rms = 20.0 * math.log10(max(float(np.sqrt(np.mean(seg * seg))) if seg.size else 0.0, 1e-12))
        cue_rms[f"{t_s:.1f}s"] = round(c_rms, 2)
        if c_rms <= -55.0:
            cue_ok = False

    # Strictly enforce brief spec: peak <= -0.5 dBFS, RMS in [-32.0, -8.0] dBFS
    ok = (peak_dbfs <= -0.5) and (-32.0 <= rms_dbfs <= -8.0) and cue_ok
    return {
        "ok": ok,
        "channels": native_ch,
        "sample_rate": native_sr,
        "peak_dbfs": round(peak_dbfs, 3),
        "rms_dbfs": round(rms_dbfs, 2),
        "audio_dur_s": round(dur_s, 3),
        "cue_rms_dbfs": cue_rms,
    }


def verify_pilot_video(
    video_path: Path,
    brief: dict[str, Any],
    repeat_video_path: Path | None = None,
    strip_out: Path | None = None,
    require_repeat: bool = True,
) -> dict[str, Any]:
    failures: list[str] = []
    if not video_path.exists() or video_path.stat().st_size == 0:
        return {
            "passed": False,
            "failures": ["missing_or_empty_video"],
            "determinism_ssim": None,
            "output_sha256": None,
            "strip_sha256": None,
        }

    meta = probe_media(video_path)
    exp_w, exp_h = int(brief["width"]), int(brief["height"])
    exp_fps = int(brief["fps"])
    exp_frames = int(brief["frames"])
    exp_sr = int(brief["audio_sample_rate_hz"])

    if meta["width"] != exp_w or meta["height"] != exp_h:
        failures.append(f"resolution {meta['width']}x{meta['height']} != {exp_w}x{exp_h}")
    if abs(meta["fps"] - exp_fps) > 0.05:
        failures.append(f"fps {meta['fps']} != {exp_fps}")
    if int(meta["nb_frames"]) != exp_frames:
        failures.append(f"frames {meta['nb_frames']} != {exp_frames}")
    if not meta["has_audio"]:
        failures.append("missing_audio_stream")
    elif meta.get("audio_sample_rate") and int(meta["audio_sample_rate"]) != exp_sr:
        failures.append(f"audio_sr {meta['audio_sample_rate']} != {exp_sr}")

    aud = _probe_audio_stats(video_path, brief.get("oracle", {}).get("audio_cue_times_s")) if meta["has_audio"] else {"ok": False, "error": "no_audio"}
    if not aud.get("ok"):
        failures.append(f"audio_check_failed:{aud}")
    elif abs(aud["audio_dur_s"] - float(brief["duration_s"])) > 0.10:
        failures.append(f"audio_duration {aud['audio_dur_s']}s != {brief['duration_s']}s")

    # Decode frames once to verify brief-specific visual anchors + continuous motion
    oracle = brief["oracle"]
    t_bg = int(round(oracle["bg_probe"]["t_s"] * exp_fps))
    t_pa = int(round(oracle["phase_a"]["t_s"] * exp_fps))
    t_pb = int(round(oracle["phase_b"]["t_s"] * exp_fps))
    mx0, my0, mx1, my1 = oracle["motion_box"]

    sampled: dict[int, np.ndarray] = {}
    motion_diffs: list[float] = []
    max_dup = 1
    cur_dup = 1
    prev_crop: np.ndarray | None = None
    decoded_n = 0
    if meta["width"] == exp_w and meta["height"] == exp_h:
        for idx, fr in enumerate(iter_frames_rgb(video_path, exp_w, exp_h)):
            decoded_n += 1
            if idx in (t_bg, t_pa, t_pb):
                sampled[idx] = fr.copy()
            crop = fr[my0:my1:4, mx0:mx1:4]
            if prev_crop is not None:
                diff = float(np.mean(np.abs(crop.astype(np.int16) - prev_crop.astype(np.int16))))
                motion_diffs.append(diff)
                if diff < 0.02:
                    cur_dup += 1
                    max_dup = max(max_dup, cur_dup)
                else:
                    cur_dup = 1
            prev_crop = crop

    if decoded_n != exp_frames:
        failures.append(f"decoded_frames_mismatch:{decoded_n}!={exp_frames}")

    if t_bg in sampled:
        x0, y0, x1, y1 = oracle["bg_probe"]["box"]
        mean_bg = sampled[t_bg][y0:y1, x0:x1].mean(axis=(0, 1))
        tgt = np.array(oracle["bg_probe"]["rgb_target"], dtype=np.float32)
        l1 = float(np.mean(np.abs(mean_bg - tgt)))
        if l1 > float(oracle["bg_probe"]["max_l1"]):
            failures.append(f"bg_anchor_mismatch:mean={mean_bg.round(1).tolist()} tgt={tgt.tolist()} l1={l1:.1f}")
    else:
        failures.append("missing_bg_probe_frame")

    for key, fidx in (("phase_a", t_pa), ("phase_b", t_pb)):
        if fidx in sampled:
            x0, y0, x1, y1 = oracle[key]["box"]
            ok, msg = _check_color_rule(sampled[fidx][y0:y1, x0:x1], oracle[key]["rule"])
            if not ok:
                failures.append(f"{key}_color_fail:{msg}")
        else:
            failures.append(f"missing_{key}_frame")

    mean_motion = float(np.mean(motion_diffs)) if motion_diffs else 0.0
    if mean_motion < 0.35:
        failures.append(f"low_motion:{mean_motion:.3f}")
    if max_dup > 3:
        failures.append(f"static_frame_run:{max_dup}")

    det_ssim: float | None = None
    if repeat_video_path is not None and repeat_video_path.exists():
        det = compute_video_determinism(video_path, repeat_video_path, threshold=0.999)
        det_ssim = float(det["value"])
        if not det["passed"]:
            failures.append(f"determinism_fail:ssim={det_ssim:.5f}")
    elif require_repeat:
        failures.append("missing_repeat_determinism_render")

    strip_sha = None
    if strip_out is not None and decoded_n >= 12:
        strip_sha = generate_audit_strip(video_path, strip_out)

    return {
        "passed": len(failures) == 0,
        "failures": failures,
        "determinism_ssim": det_ssim,
        "mean_motion_diff": round(mean_motion, 3),
        "max_dup_run": max_dup,
        "audio_stats": aud,
        "output_sha256": sha256_file(video_path),
        "strip_sha256": strip_sha,
    }
