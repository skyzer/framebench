# SPDX-License-Identifier: MIT
"""Track 4 (T4-A) VMAF-NEG 95.0 +/- 0.5 binary-search Pareto runner."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from pathlib import Path


def measure_vmaf_neg(encoded: Path, ref_src: Path, model_path: str | None = None) -> float:
    vmaf_opts = ["feature=name=float_ssim"]
    if model_path:
        vmaf_opts.append(f"model=path={model_path}")
    else:
        vmaf_opts.append("model=version=vmaf_v0.6.1neg")
    vf = f"[0:v][1:v]libvmaf={':'.join(vmaf_opts)}"
    cmd = ["ffmpeg", "-hide_banner", "-i", str(encoded), "-i", str(ref_src), "-lavfi", vf, "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    m = re.search(r"VMAF score:\s*([0-9.]+)", proc.stderr)
    if not m:
        raise RuntimeError(f"Could not parse VMAF-NEG score from ffmpeg stderr:\n{proc.stderr[-600:]}")
    return float(m.group(1))


def encode_and_score(
    ref_src: Path,
    out_mp4: Path,
    codec: str,
    preset: str,
    crf: int,
    model_path: str | None = None,
) -> dict:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(ref_src), "-c:v", codec]
    if codec in ("libx264", "libx265"):
        cmd.extend(["-preset", preset, "-crf", str(crf)])
    elif codec == "libsvtav1":
        cmd.extend(["-preset", preset, "-crf", str(crf)])
    cmd.extend(["-pix_fmt", "yuv420p", "-color_range", "tv", "-colorspace", "bt709", "-an", str(out_mp4)])
    t0 = time.perf_counter_ns()
    subprocess.run(cmd, check=True)
    dt = (time.perf_counter_ns() - t0) / 1e9
    vmaf = measure_vmaf_neg(out_mp4, ref_src, model_path=model_path)
    meta = json.loads(
        subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-print_format", "json", str(out_mp4)],
            text=True,
        )
    )
    v_stream = next(s for s in meta["streams"] if s["codec_type"] == "video")
    nb_frames = int(v_stream.get("nb_frames") or 600)
    bitrate_kbps = float(meta["format"]["bit_rate"]) / 1000.0
    return {
        "preset": preset,
        "crf_or_qp": crf,
        "fps": round(nb_frames / max(dt, 1e-6), 2),
        "bitrate_kbps": round(bitrate_kbps, 1),
        "vmaf_neg": round(vmaf, 3),
        "elapsed_s": round(dt, 4),
    }


def search_pareto_point(
    ref_src: Path,
    work_dir: Path,
    codec: str,
    preset: str,
    target_vmaf: float = 95.0,
    tol: float = 0.5,
    lo_crf: int = 10,
    hi_crf: int = 42,
    model_path: str | None = None,
) -> dict:
    best: dict | None = None
    lo, hi = lo_crf, hi_crf
    for _ in range(7):
        mid = (lo + hi) // 2
        res = encode_and_score(ref_src, work_dir / f"{codec}_{preset}_crf{mid}.mp4", codec, preset, mid, model_path=model_path)
        if best is None or abs(res["vmaf_neg"] - target_vmaf) < abs(best["vmaf_neg"] - target_vmaf):
            best = res
        if abs(res["vmaf_neg"] - target_vmaf) <= tol:
            return res
        if res["vmaf_neg"] > target_vmaf:
            lo = mid + 1
        else:
            hi = mid - 1
    assert best is not None
    return best


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ref", required=True)
    ap.add_argument("--work", required=True)
    ap.add_argument("--codec", default="libx264")
    ap.add_argument("--presets", nargs="+", default=["veryfast", "medium", "slow"])
    args = ap.parse_args()
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    points = [search_pareto_point(Path(args.ref), work, args.codec, p) for p in args.presets]
    print(json.dumps({"codec": args.codec, "pareto_points": points}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
