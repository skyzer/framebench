#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Deterministic held-out procedural video brief generator for Track 5 RFC-001 Unranked Methods Pilot.

Every brief specifies exact quantitative visual + audio anchors verified by `verify_video.py`:
- Resolution: 1280x720 @ 30 fps, exact duration 8.0s (240 frames)
- Audio: 48000 Hz stereo AAC, exact 8.0s duration, finite, non-clipping, audible RMS, with
  distinct RMS energy peaks near specified cue timestamps
- Visual anchors: specific background/panel RGB bands + timed phase transitions at t=1.0s,
  t=4.0s, and t=7.0s (prevents meaningless moving noise from passing!)
- Determinism: independent second invocation of `bash render.sh` must match at SSIM >= 0.999
- Note: These 3 pilot briefs are permanently retired (retired_from_official_t5=true) upon publication.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

PILOT_SEED = "framebench-2026-R1-t5-pilot-v1"


def generate_pilot_briefs(seed: str = PILOT_SEED) -> dict[str, Any]:
    seed_sha = hashlib.sha256(seed.encode("utf-8")).hexdigest()
    briefs: list[dict[str, Any]] = [
        {
            "brief_id": "t5p-01-orbital-telemetry",
            "title": "Orbital Telemetry HUD",
            "width": 1280,
            "height": 720,
            "fps": 30,
            "duration_s": 8.0,
            "frames": 240,
            "audio_sample_rate_hz": 48000,
            "prompt": (
                "Create a deterministic, self-contained procedural Python 2D video project (using numpy, Pillow, and ffmpeg) "
                "with entrypoint `bash render.sh` that writes `out/final.mp4`.\n"
                "Exact technical spec:\n"
                "- Video: 1280x720, 30 fps, exact duration 8.0 seconds (240 frames), libx264 yuv420p.\n"
                "- Audio: 48000 Hz stereo AAC, exact duration 8.0 seconds, finite, non-clipping (peak <= -0.5 dBFS), "
                "audible (RMS between -32 dBFS and -8 dBFS), with synthesized harmonic telemetry tones and clear accent pulses at t=2.0s and t=5.5s.\n"
                "- Visual layout & timed transitions (all procedurally drawn, fixed RNG seed, zero external assets):\n"
                "  1) Deep navy canvas background near RGB(12, 18, 34) across the outer borders.\n"
                "  2) Left half (x in [40, 620], y in [120, 620]): an orbital radar/trajectory viewport showing a bright cyan planet/orbit arc "
                "and a glowing satellite moving smoothly around the orbit every frame.\n"
                "  3) Top-right telemetry status banner (x in [720, 1220], y in [80, 190]): solid high-contrast indicator badge that is "
                "vivid CYAN/BLUE (B > 180, R < 90) during t in [0.0s, 3.8s], then transitions cleanly to vivid AMBER/ORANGE (R > 200, G in [110, 190], B < 90) "
                "during t in [4.2s, 8.0s] as orbital burn ignites.\n"
                "  4) Bottom-right animated altitude/velocity bar graph (x in [720, 1220], y in [260, 620]) with smooth per-frame bar growth and crisp title text.\n"
                "  5) Deterministic: running `bash render.sh` twice from scratch must produce visually identical frames (SSIM >= 0.999).\n"
                "Do not access the network. Verify `out/final.mp4` exists and plays cleanly before finishing."
            ),
            "oracle": {
                "bg_probe": {"t_s": 1.0, "box": [8, 8, 48, 48], "rgb_target": [12, 18, 34], "max_l1": 35.0},
                "phase_a": {"t_s": 1.5, "box": [740, 95, 1200, 175], "rule": "cyan_blue_dominant"},
                "phase_b": {"t_s": 5.5, "box": [740, 95, 1200, 175], "rule": "amber_orange_dominant"},
                "motion_box": [40, 120, 1220, 620],
                "audio_cue_times_s": [2.0, 5.5],
            },
            "oracle_checks": [
                "exact_1280x720_30fps_240f",
                "audio_48khz_stereo_av_sync_nonclip",
                "bg_navy_anchor_rgb",
                "status_banner_cyan_to_amber_at_4s",
                "continuous_motion_no_static_freeze",
                "rerun_determinism_ssim_0999",
            ],
        },
        {
            "brief_id": "t5p-02-wave-interferometer",
            "title": "Harmonic Wave Interferometer",
            "width": 1280,
            "height": 720,
            "fps": 30,
            "duration_s": 8.0,
            "frames": 240,
            "audio_sample_rate_hz": 48000,
            "prompt": (
                "Create a deterministic, self-contained procedural Python 2D video project (using numpy, Pillow, and ffmpeg) "
                "with entrypoint `bash render.sh` that writes `out/final.mp4`.\n"
                "Exact technical spec:\n"
                "- Video: 1280x720, 30 fps, exact duration 8.0 seconds (240 frames), libx264 yuv420p.\n"
                "- Audio: 48000 Hz stereo AAC, exact duration 8.0 seconds, finite, non-clipping (peak <= -0.5 dBFS), "
                "audible (RMS between -32 dBFS and -8 dBFS), with synthesized sine-wave interference chord and louder harmonic swell around t=4.0s.\n"
                "- Visual layout & timed transitions (all procedurally drawn, fixed RNG seed, zero external assets):\n"
                "  1) Crisp light editorial canvas near RGB(246, 248, 252) along the outer border.\n"
                "  2) Center stage (x in [120, 1160], y in [180, 560]): two traveling wave emitters creating an animated 2D interference field "
                "plus overlaid clean waveform trace oscillating smoothly every frame.\n"
                "  3) Top header bar (x in [80, 540], y in [40, 120]): crisp mode pill that is vivid EMERALD GREEN (G > 140, G > R + 40, G > B + 30) "
                "during t in [0.0s, 3.8s] ('CONSTRUCTIVE'), then switches cleanly to vivid CRIMSON RED (R > 180, R > G + 60, R > B + 60) "
                "during t in [4.2s, 8.0s] ('DESTRUCTIVE').\n"
                "  4) Bottom phase progress gauge (x in [120, 1160], y in [610, 660]) sweeping smoothly from left to right over 8.0s.\n"
                "  5) Deterministic: running `bash render.sh` twice from scratch must produce visually identical frames (SSIM >= 0.999).\n"
                "Do not access the network. Verify `out/final.mp4` exists and plays cleanly before finishing."
            ),
            "oracle": {
                "bg_probe": {"t_s": 1.0, "box": [8, 8, 48, 48], "rgb_target": [246, 248, 252], "max_l1": 35.0},
                "phase_a": {"t_s": 1.5, "box": [95, 50, 525, 110], "rule": "emerald_green_dominant"},
                "phase_b": {"t_s": 5.5, "box": [95, 50, 525, 110], "rule": "crimson_red_dominant"},
                "motion_box": [120, 180, 1160, 660],
                "audio_cue_times_s": [4.0],
            },
            "oracle_checks": [
                "exact_1280x720_30fps_240f",
                "audio_48khz_stereo_av_sync_nonclip",
                "bg_light_editorial_anchor_rgb",
                "mode_pill_emerald_to_crimson_at_4s",
                "continuous_motion_no_static_freeze",
                "rerun_determinism_ssim_0999",
            ],
        },
        {
            "brief_id": "t5p-03-throughput-lattice",
            "title": "Isometric Pipeline Throughput Lattice",
            "width": 1280,
            "height": 720,
            "fps": 30,
            "duration_s": 8.0,
            "frames": 240,
            "audio_sample_rate_hz": 48000,
            "prompt": (
                "Create a deterministic, self-contained procedural Python 2D video project (using numpy, Pillow, and ffmpeg) "
                "with entrypoint `bash render.sh` that writes `out/final.mp4`.\n"
                "Exact technical spec:\n"
                "- Video: 1280x720, 30 fps, exact duration 8.0 seconds (240 frames), libx264 yuv420p.\n"
                "- Audio: 48000 Hz stereo AAC, exact duration 8.0 seconds, finite, non-clipping (peak <= -0.5 dBFS), "
                "audible (RMS between -32 dBFS and -8 dBFS), with rhythmic synthesized mechanical pulse clicks synchronized to throughput beats.\n"
                "- Visual layout & timed transitions (all procedurally drawn, fixed RNG seed, zero external assets):\n"
                "  1) Slate dark background near RGB(18, 22, 28) at the outer border.\n"
                "  2) Main viewport (x in [80, 1200], y in [180, 620]): 3 animated conveyor/pipeline lanes moving glowing packet blocks from left to right "
                "through 4 isometric/geometric processing nodes with live throughput counter.\n"
                "  3) Top-left status pill (x in [70, 500], y in [45, 125]): solid vivid VIOLET/PURPLE badge (R > 100, B > 160, B > G + 45) "
                "during t in [0.0s, 3.8s] ('QUEUEING'), switching cleanly to vivid EMERALD GREEN (G > 140, G > R + 40, G > B + 30) "
                "during t in [4.2s, 8.0s] ('STEADY FLOW').\n"
                "  4) Deterministic: running `bash render.sh` twice from scratch must produce visually identical frames (SSIM >= 0.999).\n"
                "Do not access the network. Verify `out/final.mp4` exists and plays cleanly before finishing."
            ),
            "oracle": {
                "bg_probe": {"t_s": 1.0, "box": [8, 8, 48, 48], "rgb_target": [18, 22, 28], "max_l1": 35.0},
                "phase_a": {"t_s": 1.5, "box": [85, 55, 485, 115], "rule": "violet_purple_dominant"},
                "phase_b": {"t_s": 5.5, "box": [85, 55, 485, 115], "rule": "emerald_green_dominant"},
                "motion_box": [80, 180, 1200, 620],
                "audio_cue_times_s": [2.0, 6.0],
            },
            "oracle_checks": [
                "exact_1280x720_30fps_240f",
                "audio_48khz_stereo_av_sync_nonclip",
                "bg_slate_anchor_rgb",
                "status_pill_violet_to_emerald_at_4s",
                "continuous_motion_no_static_freeze",
                "rerun_determinism_ssim_0999",
            ],
        },
    ]
    return {
        "seed": seed,
        "seed_sha256": seed_sha,
        "retired_from_official_t5": True,
        "briefs": briefs,
    }


if __name__ == "__main__":
    print(json.dumps(generate_pilot_briefs(), indent=2))
