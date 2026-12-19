"""Procedural per-round warm-edit mutation generator for Track 1 (T1-A)."""
from __future__ import annotations

import copy
import hashlib
from typing import Any

ACCENT_PALETTE = [
    "#2563EB",
    "#DC2626",
    "#059669",
    "#7C3AED",
    "#D97706",
    "#0284C7",
    "#BE185D",
]


def generate_mutation(base_spec: dict[str, Any], round_seed: str, trial_idx: int) -> dict[str, Any]:
    """Derive a deterministic, unique scene mutation from (round_seed, trial_idx)."""
    digest = hashlib.sha256(f"{round_seed}:trial:{trial_idx}".encode("utf-8")).digest()
    spec = copy.deepcopy(base_spec)
    scene = spec["scene"]

    accent = ACCENT_PALETTE[digest[0] % len(ACCENT_PALETTE)]
    stat_num = 320 + (int.from_bytes(digest[1:3], "big") % 640)
    scene["accent_hex"] = accent
    scene["pill_stat"] = f"{stat_num} FPS"
    scene["pill_label"] = f"ROUND SEED #{trial_idx + 1}"

    for b_idx, bar in enumerate(scene["bars"]):
        new_vals = []
        for s_idx in range(3):
            b = digest[(4 + b_idx * 3 + s_idx) % len(digest)]
            new_vals.append(220 + int((b / 255.0) * 560))
        bar["values"] = new_vals

    # Subtle deterministic timeline phase shift
    shift_s = round(((digest[24] % 9) - 4) * 0.05, 3)
    for item in scene["word_timeline"]:
        item["start_s"] = round(max(0.05, item["start_s"] + shift_s), 3)
        item["end_s"] = round(max(item["start_s"] + 0.25, item["end_s"] + shift_s), 3)

    return spec
