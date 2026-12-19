# SPDX-License-Identifier: MIT
"""FrameBench Track 2 CAD CLI benchmark runner for Bob / Sculta (.pipe -> .glb)."""
from __future__ import annotations

import argparse
import json
import math
import subprocess
import time
from pathlib import Path

from harness.parity import compute_track2_cad_parity


def run_cad_corpus(
    engine_bin: str,
    pipe_dir: Path,
    ref_dir: Path,
    out_dir: Path,
    extra_args: list[str],
    repeats: int = 5,
) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    pipes = sorted(pipe_dir.glob("*.pipe"))
    part_medians_ms: list[float] = []
    watertight_ok = 0
    max_hausdorff = 0.0
    details = []

    for pipe in pipes:
        out_glb = out_dir / f"{pipe.stem}.glb"
        ref_glb = ref_dir / f"{pipe.stem}.glb"
        times_ms: list[float] = []
        for _ in range(repeats):
            t0 = time.perf_counter_ns()
            subprocess.run([engine_bin, *extra_args, "--out", str(out_glb), str(pipe)], check=True, stdout=subprocess.DEVNULL)
            times_ms.append((time.perf_counter_ns() - t0) / 1e6)
        times_ms.sort()
        med_ms = times_ms[len(times_ms) // 2]
        part_medians_ms.append(med_ms)

        if not ref_glb.exists():
            parity = {"passed": False, "watertight": False, "reason": "missing_reference", "metrics": []}
        else:
            parity = compute_track2_cad_parity(out_glb, ref_glb)
        if parity.get("watertight"):
            watertight_ok += 1
        for m in parity.get("metrics", []):
            if m["name"] == "hausdorff99_diag_pct":
                max_hausdorff = max(max_hausdorff, float(m["value"]))
        details.append({"part": pipe.stem, "median_ms": round(med_ms, 3), "passed": parity["passed"]})

    geomean = math.exp(sum(math.log(max(x, 1e-6)) for x in part_medians_ms) / max(len(part_medians_ms), 1))
    return {
        "execution_mode": "cold_cli",
        "parts_total": len(pipes),
        "parts_watertight": watertight_ok,
        "geomean_ms": round(geomean, 4),
        "max_hausdorff_diag_pct": round(max_hausdorff, 5),
        "parts": details,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bin", required=True)
    ap.add_argument("--pipes", required=True)
    ap.add_argument("--refs", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--extra", nargs="*", default=["eval"])
    args = ap.parse_args()
    res = run_cad_corpus(args.bin, Path(args.pipes), Path(args.refs), Path(args.out), args.extra, repeats=args.repeats)
    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
