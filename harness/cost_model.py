"""Cloud rendering unit-economics calculator ($/1,000 rendered video minutes)."""
from __future__ import annotations

import json
from pathlib import Path

RATES_PATH = Path(__file__).resolve().parent / "cost_rates.json"


def load_rates() -> dict:
    return json.loads(RATES_PATH.read_text(encoding="utf-8"))


def compute_cloud_usd_per_1k_min(
    tier_id: str,
    seconds_per_clip: float,
    clip_duration_s: float,
) -> float | None:
    """Return estimated cloud USD per 1,000 rendered output minutes, or None on local tiers."""
    rates = load_rates().get("tiers", {})
    tier = rates.get(tier_id)
    if not tier or clip_duration_s <= 0 or seconds_per_clip < 0:
        return None
    hourly_usd = float(tier["hourly_usd"])
    # 1,000 output minutes = 60,000 output seconds
    wall_seconds_needed = (60_000.0 / clip_duration_s) * seconds_per_clip
    usd = (wall_seconds_needed / 3600.0) * hourly_usd
    return round(usd, 4)
