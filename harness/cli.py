#!/usr/bin/env python3
"""FrameBench CLI: generate references, calibrate gates, verify parity, strip, scrub & build site."""
from __future__ import annotations

import argparse
import json
import secrets
import sys
from pathlib import Path

from harness.parity import (
    compute_track1_metrics,
    compute_track2_cad_parity,
    compute_video_determinism,
    generate_audit_strip,
)
from harness.scrubber import scan_paths


def cmd_verify(args: argparse.Namespace) -> int:
    spec = json.loads(Path(args.spec).read_text(encoding="utf-8"))
    nonce = secrets.token_bytes(32)
    res = compute_track1_metrics(
        Path(args.candidate),
        Path(args.reference),
        spec,
        harness_nonce=nonce,
        check_container_tags=not args.raw,
    )
    print(json.dumps(res, indent=2))
    return 0 if res["passed"] else 1


def cmd_verify_cad(args: argparse.Namespace) -> int:
    res = compute_track2_cad_parity(Path(args.candidate), Path(args.reference))
    print(json.dumps(res, indent=2))
    return 0 if res["passed"] else 1


def cmd_strip(args: argparse.Namespace) -> int:
    digest = generate_audit_strip(Path(args.video), Path(args.out))
    print(json.dumps({"strip_path": str(args.out), "strip_sha256": digest}, indent=2))
    return 0


def cmd_determinism(args: argparse.Namespace) -> int:
    res = compute_video_determinism(Path(args.run_a), Path(args.run_b))
    print(json.dumps(res, indent=2))
    return 0 if res["passed"] else 1


def cmd_scrub(args: argparse.Namespace) -> int:
    findings = scan_paths([Path(p) for p in args.paths])
    if findings:
        for f in findings:
            print(f"LEAK: {f}", file=sys.stderr)
        return 1
    print("SCRUBBER_OK")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="framebench", description="FrameBench deterministic benchmark harness")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ver = sub.add_parser("verify", help="Run Track 1 parity verification on a candidate MP4")
    p_ver.add_argument("--spec", required=True)
    p_ver.add_argument("--candidate", required=True)
    p_ver.add_argument("--reference", required=True)
    p_ver.add_argument("--raw", action="store_true", help="Skip MP4 BT.709 container checks for lossless raw checks")
    p_ver.set_defaults(func=cmd_verify)

    p_cad = sub.add_parser("verify-cad", help="Run Track 2 geometric CAD parity verification on a .glb")
    p_cad.add_argument("--candidate", required=True)
    p_cad.add_argument("--reference", required=True)
    p_cad.set_defaults(func=cmd_verify_cad)

    p_strip = sub.add_parser("strip", help="Generate harness-owned 4x3 visual audit strip from an MP4")
    p_strip.add_argument("video")
    p_strip.add_argument("-o", "--out", required=True)
    p_strip.set_defaults(func=cmd_strip)

    p_det = sub.add_parser("determinism", help="Verify two runs match with SSIM >= 0.999")
    p_det.add_argument("run_a")
    p_det.add_argument("run_b")
    p_det.set_defaults(func=cmd_determinism)

    p_scr = sub.add_parser("scrub", help="Run PII/hostname/path leak scrubber")
    p_scr.add_argument("paths", nargs="+")
    p_scr.set_defaults(func=cmd_scrub)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
