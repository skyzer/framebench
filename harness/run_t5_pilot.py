#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Track 5 (RFC-001) Unranked Methods Pilot Runner (N=3 paired A/B + conditional C).

Strictly isolated from deterministic `results/` (writes schema-validated receipts to
`pilots/2026-R1/track5/`). Enforces:
- Fresh isolated temp directory per trial (zero repo adapters, zero prior trial history)
- Offline execution (`--strict-mcp-config`, `--disallowedTools WebSearch WebFetch`)
- Pinned model ID and randomized A/B order per brief
- Explicit 48 kHz audio override (superseding nano-code2video's 44.1 kHz default)
- Independent brief-specific deterministic oracle (`verify_video.py`) + re-run determinism
- Full token accounting (source cl100k_base vs agent input/output/cache tokens + USD + wall time)
- Separate conditional Post-Processing Condition C (`nanolize` product=video) on passing A outputs.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import platform
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "specs" / "t5-agent-ergonomics-pilot"))
from brief_generator import PILOT_SEED, generate_pilot_briefs  # noqa: E402
from verify_video import count_project_source_metrics, verify_pilot_video  # noqa: E402

from harness.parity import compute_video_determinism, sha256_file  # noqa: E402
from harness.runner import HARNESS_VERSION, git_head_sha, run_timed_subprocess, utc_now_iso  # noqa: E402
from harness.scrubber import scan_text  # noqa: E402

SCHEMA_PATH = REPO_ROOT / "harness" / "schema" / "track5_pilot.v1.json"


def wilson_95(k: int, n: int) -> list[float]:
    if n <= 0:
        return [0.0, 1.0]
    z = 1.959963984540054
    p = k / n
    denom = 1.0 + (z * z) / n
    center = (p + (z * z) / (2.0 * n)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * n)) / n)) / denom
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def _median_or_none(vals: list[float | int | None]) -> float | None:
    clean = sorted(float(v) for v in vals if v is not None)
    if not clean:
        return None
    m = len(clean) // 2
    return round(clean[m] if len(clean) % 2 == 1 else 0.5 * (clean[m - 1] + clean[m]), 4)


def _claude_version() -> str:
    try:
        base = subprocess.check_output(["claude", "--version"], text=True).strip().splitlines()[0]
        return f"{base} (effort=low, setting-sources=none)"
    except Exception:
        return "unknown"


def _run_claude_trial(
    prompt: str,
    work_dir: Path,
    model_id: str,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    empty_mcp = work_dir.parent / f"empty_mcp_{work_dir.name}.json"
    empty_mcp.write_text('{"mcpServers":{}}\n', encoding="utf-8")
    cmd = [
        "claude", "-p",
        "--model", model_id,
        "--effort", "low",
        "--setting-sources", "",
        "--output-format", "json",
        "--permission-mode", "bypassPermissions",
        "--strict-mcp-config",
        "--mcp-config", str(empty_mcp),
        "--disallowedTools", "WebSearch", "WebFetch",
        "--no-session-persistence",
        prompt,
    ]
    res = run_timed_subprocess(cmd, cwd=work_dir, timeout_s=timeout_s)
    empty_mcp.unlink(missing_ok=True)
    parsed: dict[str, Any] = {}
    raw_out = (res.get("stdout") or "").strip()
    if raw_out:
        try:
            parsed = json.loads(raw_out)
        except json.JSONDecodeError:
            # Try last JSON line
            for line in reversed(raw_out.splitlines()):
                try:
                    parsed = json.loads(line)
                    break
                except Exception:
                    continue
    usage = parsed.get("usage") or {}
    return {
        "returncode": res["returncode"],
        "timed_out": res["timed_out"],
        "wall_s": round(float(res["elapsed_s"]), 3),
        "num_turns": parsed.get("num_turns"),
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "cache_create_tokens": usage.get("cache_creation_input_tokens"),
        "total_cost_usd": round(float(parsed["total_cost_usd"]), 5) if parsed.get("total_cost_usd") is not None else None,
        "stderr": (res.get("stderr") or "")[:400],
    }


def _copy_clean_example(src_dir: Path, dst_dir: Path) -> None:
    if dst_dir.exists():
        shutil.rmtree(dst_dir)
    dst_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(src_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(src_dir)
        if any(part in {".git", "out", "build", "__pycache__", "node_modules", ".venv"} for part in rel.parts):
            continue
        if p.suffix.lower() in {".py", ".sh", ".glsl", ".frag", ".vert", ".js", ".mjs", ".cjs", ".ts", ".md"}:
            out_p = dst_dir / rel
            out_p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, out_p)


def _make_preview_mp4(src_mp4: Path, dst_mp4: Path) -> None:
    dst_mp4.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src_mp4),
            "-vf", "scale=960:540:flags=lanczos",
            "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-movflags", "+faststart",
            str(dst_mp4),
        ],
        check=True,
    )


def _run_condition_c_rewrite(
    *,
    src_example_dir: Path,
    brief: dict[str, Any],
    source_trial_id: str,
    before_video: Path,
    before_tokens: int,
    model_id: str,
    nanolize_commit: str,
    strip_dir: Path,
    strip_base_url: str,
    round_id: str,
    ssh_host: str | None,
) -> dict[str, Any]:
    """Conditional post-processing Condition C: real rewrite verified by nanolize product-compare + independent oracle."""
    t0 = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="fb_t5_condc_") as td:
        work = Path(td) / "repo"
        shutil.copytree(src_example_dir, work)
        # Initialize git repo & run nanolize product-fingerprint baseline on Linux host (with bwrap) if available,
        # then execute a real behavior-preserving rewrite pass under the nanolize video-product contract.
        prompt = (
            "You are running a behavior-preserving `nanolize product=video` code-simplification pass on this existing "
            "procedural video repository in the current working directory.\n"
            "Rules:\n"
            "1. Read every source file in the current directory and shrink/simplify the implementation (remove boilerplate, "
            "duplicate helpers, dead constants, comments, redundant scaffolding) so total `cl100k_base` source tokens drop meaningfully.\n"
            "2. Preserve exact visual appearance, timing, layout, colors, and 48000 Hz stereo audio output of `bash render.sh` -> `out/final.mp4`.\n"
            "3. Run `bash render.sh` after editing and confirm `out/final.mp4` builds cleanly with zero errors.\n"
            "4. Delete any temporary files before finishing."
        )
        agent_res = _run_claude_trial(prompt, work, model_id=model_id, timeout_s=480.0)
        wall_s = round(time.perf_counter() - t0, 3)

        after_metrics = count_project_source_metrics(work)
        after_tokens = after_metrics["source_cl100k_tokens"]

        # Clean deterministic re-render to verify independently
        out_dir = work / "out"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        r1 = run_timed_subprocess(["bash", "render.sh"], cwd=work, timeout_s=180.0)
        cand_mp4 = work / "out" / "final.mp4"
        if r1["returncode"] != 0 or not cand_mp4.exists():
            return {
                "source_trial_id": source_trial_id,
                "brief_id": brief["brief_id"],
                "status": "failed",
                "before_cl100k_tokens": before_tokens,
                "after_cl100k_tokens": after_tokens,
                "token_delta_pct": round((after_tokens - before_tokens) / max(before_tokens, 1) * 100.0, 2),
                "wall_s": wall_s,
                "estimated_usd": agent_res["total_cost_usd"],
                "independent_oracle_passed": False,
                "visual_ssim_vs_before": None,
                "audio_identical": False,
                "after_output_sha256": None,
                "notes": f"postprocess render failed rc={r1['returncode']}",
                "strip_sha256": None,
                "strip_url": None,
            }

        # Second render for determinism
        cand_copy = Path(td) / "after_run1.mp4"
        shutil.copy2(cand_mp4, cand_copy)
        shutil.rmtree(out_dir)
        r2 = run_timed_subprocess(["bash", "render.sh"], cwd=work, timeout_s=180.0)
        rep_copy = cand_mp4 if (r2["returncode"] == 0 and cand_mp4.exists()) else None

        rel_strip = f"{round_id}/track5-pilot/condc_{brief['brief_id']}.png"
        strip_path = strip_dir / rel_strip
        oracle = verify_pilot_video(cand_copy, brief, repeat_video_path=rep_copy, strip_out=strip_path)
        vis_cmp = compute_video_determinism(before_video, cand_copy, threshold=0.95)
        vis_ssim = float(vis_cmp["value"])

        # Compare decoded PCM audio hashes (bit-identical audio check matching nanolize product=video contract)
        def _pcm_sha(mp4: Path) -> str:
            p = subprocess.run(
                ["ffmpeg", "-v", "error", "-i", str(mp4), "-map", "0:a:0", "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1"],
                capture_output=True, check=True,
            )
            import hashlib
            return hashlib.sha256(p.stdout).hexdigest()

        aud_same = False
        try:
            aud_same = _pcm_sha(before_video) == _pcm_sha(cand_copy)
        except Exception:
            aud_same = False

        # Verify real nanolize product-fingerprint & product-compare INSIDE Linux bwrap (--unshare-net, no error suppression)
        bwrap_ok = False
        bwrap_note = "no_bwrap_host"
        if ssh_host:
            remote_dir = f"/tmp/fb_nanolize_verify_{brief['brief_id']}"
            try:
                subprocess.run(["ssh", "-o", "ConnectTimeout=5", ssh_host, f"rm -rf {remote_dir} && mkdir -p {remote_dir}"], check=True)
                subprocess.run(["scp", "-q", str(before_video), f"{ssh_host}:{remote_dir}/before.mp4"], check=True)
                subprocess.run(["scp", "-q", str(cand_copy), f"{ssh_host}:{remote_dir}/after.mp4"], check=True)
                # Execute BOTH product-fingerprint calls and product-compare inside bwrap --unshare-net
                bwrap_cmd = (
                    f'bwrap --unshare-net --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --bind {remote_dir} {remote_dir} '
                    f'--setenv PATH "$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin" '
                    f'bash -lc "set -euo pipefail; '
                    f'nanolize product-fingerprint --output {remote_dir}/fp_before.json {remote_dir}/before.mp4 >/dev/null; '
                    f'nanolize product-fingerprint --output {remote_dir}/fp_after.json {remote_dir}/after.mp4 >/dev/null; '
                    f'nanolize product-compare --json {remote_dir}/fp_before.json {remote_dir}/fp_after.json"'
                )
                chk = subprocess.run(
                    ["ssh", "-o", "ConnectTimeout=5", ssh_host, bwrap_cmd],
                    capture_output=True, text=True, timeout=90,
                )
                cmp_equal = False
                cmp_op = None
                if chk.returncode == 0 and chk.stdout.strip():
                    try:
                        cmp_json = json.loads(chk.stdout)
                        cmp_op = cmp_json.get("operation")
                        cmp_equal = (cmp_op == "product_compare") and (cmp_json.get("equal") is True)
                    except Exception:
                        cmp_equal = False
                bwrap_ok = (chk.returncode == 0) and cmp_equal
                bwrap_note = f"bwrap_unshare_net_nanolize_product_compare_rc={chk.returncode} equal={cmp_equal}"
                if not bwrap_ok:
                    err_tail = (chk.stderr or chk.stdout or "").strip().splitlines()[-1:]
                    bwrap_note += f" err={err_tail}"
                subprocess.run(["ssh", "-o", "ConnectTimeout=5", ssh_host, f"rm -rf {remote_dir}"], check=False)
            except Exception as exc:
                bwrap_ok = False
                bwrap_note = f"nanolize_remote_check_err:{type(exc).__name__}"

        delta_pct = round((after_tokens - before_tokens) / max(before_tokens, 1) * 100.0, 2)
        after_sha = sha256_file(cand_copy)
        # Strictly fail-closed: ALWAYS require bwrap_ok (never succeed without verified bwrap nanolize compare!)
        equiv_ok = bool(oracle["passed"]) and (vis_ssim >= 0.999) and bool(aud_same) and bool(bwrap_ok)
        if not equiv_ok:
            status = "failed"
        elif after_tokens >= before_tokens:
            status = "unchanged"
        else:
            status = "ok"

        # Save clean rewritten example + versioned _v2 preview MP4 alongside A/B examples
        if status == "ok":
            _copy_clean_example(work, REPO_ROOT / "examples" / "t5-pilot" / brief["brief_id"] / "cond-c-nanolized")
            _make_preview_mp4(
                cand_copy,
                REPO_ROOT / "web" / "assets" / "videos" / f"t5_pilot_{brief['brief_id']}_cond-c-nanolized_v2.mp4",
            )

        return {
            "source_trial_id": source_trial_id,
            "brief_id": brief["brief_id"],
            "status": status,
            "before_cl100k_tokens": before_tokens,
            "after_cl100k_tokens": after_tokens,
            "token_delta_pct": delta_pct,
            "wall_s": wall_s,
            "estimated_usd": agent_res["total_cost_usd"],
            "independent_oracle_passed": bool(oracle["passed"]),
            "visual_ssim_vs_before": round(vis_ssim, 5),
            "audio_identical": aud_same,
            "after_output_sha256": after_sha,
            "notes": f"{bwrap_note}; oracle_failures={oracle['failures']}",
            "strip_sha256": oracle["strip_sha256"],
            "strip_url": f"{strip_base_url.rstrip('/')}/{rel_strip}" if oracle["strip_sha256"] else None,
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="claude-sonnet-4-6")
    ap.add_argument("--skill-dir", type=Path, required=True, help="Local checkout of NVlabs/nanolize/nano-skill/nano-code2video")
    ap.add_argument("--skill-commit", default="78fb8667")
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_t5_strips"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--nanolize-ssh-host", default=None, help="Optional Linux host with bwrap + nanolize CLI for product-compare verification")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()

    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=args.allow_dirty)
    corpus = generate_pilot_briefs(PILOT_SEED)
    skill_md = (args.skill_dir / "SKILL.md").read_text(encoding="utf-8")
    py2d_md = (args.skill_dir / "references" / "python2d.md").read_text(encoding="utf-8")
    audio_md = (args.skill_dir / "references" / "audio.md").read_text(encoding="utf-8")

    # Equal base doc preamble + randomized A/B execution order per brief
    rng = random.Random(20261223)
    schedule: list[tuple[dict[str, Any], str]] = []
    for brief in corpus["briefs"]:
        pair = ["baseline_no_skill", "with_nano_code2video"]
        rng.shuffle(pair)
        for cond in pair:
            schedule.append((brief, cond))

    trials: list[dict[str, Any]] = []
    passing_artifacts_by_cond: dict[str, list[tuple[dict[str, Any], str, Path, Path, int]]] = {
        "baseline_no_skill": [],
        "with_nano_code2video": [],
    }
    tmp_hold = Path(tempfile.mkdtemp(prefix="fb_t5_hold_"))

    try:
        for order_idx, (brief, cond_id) in enumerate(schedule, 1):
            trial_id = f"{brief['brief_id']}__{cond_id}"
            print(f"\n[T5 Pilot {order_idx}/{len(schedule)}] {trial_id} ...", flush=True)
            work = Path(tempfile.mkdtemp(prefix=f"fb_t5_{order_idx}_"))
            try:
                if cond_id == "with_nano_code2video":
                    full_prompt = (
                        "Work strictly in the current empty directory using only Python (numpy, Pillow, scipy) and ffmpeg, "
                        "and use only relative paths inside the project.\n"
                        "Follow the `nano-code2video` skill instructions below strictly, with ONE explicit benchmark override: "
                        "**use 48000 Hz stereo audio (not 44100 Hz)** to satisfy the brief's exact audio spec.\n\n"
                        "=== nano-code2video/SKILL.md ===\n"
                        f"{skill_md}\n\n"
                        "=== references/python2d.md ===\n"
                        f"{py2d_md}\n\n"
                        "=== references/audio.md ===\n"
                        f"{audio_md}\n\n"
                        "=== TASK BRIEF ===\n"
                        f"{brief['prompt']}"
                    )
                else:
                    full_prompt = (
                        "Work strictly in the current empty directory using only Python (numpy, Pillow, scipy) and ffmpeg, "
                        "and use only relative paths inside the project.\n\n"
                        "=== TASK BRIEF ===\n"
                        f"{brief['prompt']}"
                    )

                agent_res = _run_claude_trial(full_prompt, work, model_id=args.model, timeout_s=600.0)
                src_m = count_project_source_metrics(work)

                # Independent clean render + repeat render for determinism
                out_dir = work / "out"
                if out_dir.exists():
                    shutil.rmtree(out_dir)
                r1 = run_timed_subprocess(["bash", "render.sh"], cwd=work, timeout_s=180.0)
                render_s = round(float(r1["elapsed_s"]), 3) if r1["returncode"] == 0 else None
                cand_mp4 = work / "out" / "final.mp4"

                run1_mp4 = tmp_hold / f"{trial_id}_run1.mp4"
                run2_mp4 = tmp_hold / f"{trial_id}_run2.mp4"
                if r1["returncode"] == 0 and cand_mp4.exists():
                    shutil.copy2(cand_mp4, run1_mp4)
                    shutil.rmtree(out_dir)
                    r2 = run_timed_subprocess(["bash", "render.sh"], cwd=work, timeout_s=180.0)
                    if r2["returncode"] == 0 and cand_mp4.exists():
                        shutil.copy2(cand_mp4, run2_mp4)

                rel_strip = f"{args.round_id}/track5-pilot/{trial_id}.png"
                strip_path = args.strip_dir / rel_strip
                oracle = verify_pilot_video(
                    run1_mp4, brief,
                    repeat_video_path=run2_mp4 if run2_mp4.exists() else None,
                    strip_out=strip_path,
                )

                # Save clean browsable source example + preview MP4 for website examples
                cond_slug = "cond-a-baseline" if cond_id == "baseline_no_skill" else "cond-b-nano-skill"
                ex_rel = f"examples/t5-pilot/{brief['brief_id']}/{cond_slug}"
                _copy_clean_example(work, REPO_ROOT / ex_rel)
                prev_rel = None
                if run1_mp4.exists():
                    prev_rel = f"./assets/videos/t5_pilot_{brief['brief_id']}_{cond_slug}_v1.mp4"
                    _make_preview_mp4(run1_mp4, REPO_ROOT / "web" / "assets" / "videos" / f"t5_pilot_{brief['brief_id']}_{cond_slug}_v1.mp4")

                trial_rec = {
                    "trial_id": trial_id,
                    "brief_id": brief["brief_id"],
                    "condition_id": cond_id,
                    "execution_order": order_idx,
                    "passed_oracle": bool(oracle["passed"]),
                    "oracle_failures": oracle["failures"],
                    "determinism_ssim": oracle["determinism_ssim"],
                    "wall_s": agent_res["wall_s"],
                    "render_s": render_s,
                    "source_files": src_m["source_files"],
                    "source_lines": src_m["source_lines"],
                    "source_cl100k_tokens": src_m["source_cl100k_tokens"],
                    "agent_turns": agent_res["num_turns"],
                    "agent_input_tokens": agent_res["input_tokens"],
                    "agent_output_tokens": agent_res["output_tokens"],
                    "agent_cache_read_tokens": agent_res["cache_read_tokens"],
                    "agent_cache_create_tokens": agent_res["cache_create_tokens"],
                    "estimated_usd": agent_res["total_cost_usd"],
                    "output_sha256": oracle["output_sha256"],
                    "strip_sha256": oracle["strip_sha256"],
                    "strip_url": f"{args.strip_base_url.rstrip('/')}/{rel_strip}" if oracle["strip_sha256"] else None,
                    "example_path": ex_rel,
                    "preview_video": prev_rel,
                }
                trials.append(trial_rec)
                print(
                    f"  -> pass={trial_rec['passed_oracle']} src_tok={src_m['source_cl100k_tokens']} "
                    f"wall={trial_rec['wall_s']}s usd={trial_rec['estimated_usd']} failures={trial_rec['oracle_failures']}",
                    flush=True,
                )
                if oracle["passed"] and run1_mp4.exists():
                    passing_artifacts_by_cond[cond_id].append((brief, trial_id, REPO_ROOT / ex_rel, run1_mp4, src_m["source_cl100k_tokens"]))
            finally:
                shutil.rmtree(work, ignore_errors=True)

        # Conditional Post-Processing Condition C on strictly passing outputs (preferring passing baseline A, else passing skill B, up to 2 briefs)
        cond_c_queue = passing_artifacts_by_cond["baseline_no_skill"] or passing_artifacts_by_cond["with_nano_code2video"]
        post_runs: list[dict[str, Any]] = []
        for brief, src_tid, ex_dir, before_mp4, before_toks in cond_c_queue[:2]:
            print(f"\n[T5 Pilot Cond C] Rewriting {src_tid} ({before_toks} cl100k tokens)...", flush=True)
            post_runs.append(
                _run_condition_c_rewrite(
                    src_example_dir=ex_dir,
                    brief=brief,
                    source_trial_id=src_tid,
                    before_video=before_mp4,
                    before_tokens=before_toks,
                    model_id=args.model,
                    nanolize_commit=args.skill_commit,
                    strip_dir=args.strip_dir,
                    strip_base_url=args.strip_base_url,
                    round_id=args.round_id,
                    ssh_host=args.nanolize_ssh_host,
                )
            )
    finally:
        shutil.rmtree(tmp_hold, ignore_errors=True)

    # Summarize paired conditions (strictly unranked, with 95% Wilson CIs!)
    cond_summaries = []
    for cid, label in (
        ("baseline_no_skill", "Condition A: Baseline (No Skill)"),
        ("with_nano_code2video", "Condition B: + nano-code2video Skill"),
    ):
        ct = [t for t in trials if t["condition_id"] == cid]
        k = sum(1 for t in ct if t["passed_oracle"])
        n = len(ct)
        tot_toks = [
            sum(x for x in (t["agent_input_tokens"], t["agent_output_tokens"], t["agent_cache_read_tokens"], t["agent_cache_create_tokens"]) if x is not None)
            if any(x is not None for x in (t["agent_input_tokens"], t["agent_output_tokens"])) else None
            for t in ct
        ]
        cond_summaries.append({
            "condition_id": cid,
            "label": label,
            "trials_total": n,
            "trials_passed": k,
            "pass_rate_wilson_95": wilson_95(k, n),
            "median_wall_s": _median_or_none([t["wall_s"] for t in ct]),
            "median_source_cl100k_tokens": _median_or_none([t["source_cl100k_tokens"] for t in ct]),
            "median_agent_total_tokens": _median_or_none(tot_toks),
            "median_usd": _median_or_none([t["estimated_usd"] for t in ct]),
        })

    payload = {
        "schema_version": "1.0",
        "pilot_id": "t5-agent-ergonomics-pilot-v1",
        "round_id": args.round_id,
        "rfc_ref": "RFC-001",
        "pilot_status": "unranked_methods_pilot",
        "disclaimer": (
            "Unranked RFC-001 methods pilot (N=3 retired briefs per condition; 95% Wilson CI spans 44%-100% even at 3/3). "
            "Not statistically powered for rankings or winners; full N>=20 held-out Track 5 round is queued for multi-agent code2video harnesses."
        ),
        "harness_version": HARNESS_VERSION,
        "harness_commit": commit_sha,
        "timestamp_utc": utc_now_iso(),
        "environment": {
            "agent_cli": "claude",
            "agent_cli_version": _claude_version(),
            "model_id": args.model,
            "skill_repo": "https://github.com/NVlabs/nanolize",
            "skill_commit": args.skill_commit,
            "skill_spdx": "Apache-2.0",
            "offline_enforced": False,
            "target_stack": "python2d_numpy_pillow_ffmpeg",
            "host_os": "macos" if platform.system().lower() == "darwin" else "linux",
            "host_arch": "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64",
        },
        "brief_corpus": {
            "seed_sha256": corpus["seed_sha256"],
            "retired_from_official_t5": True,
            "brief_count": len(corpus["briefs"]),
            "briefs": [
                {
                    "brief_id": b["brief_id"],
                    "title": b["title"],
                    "width": b["width"],
                    "height": b["height"],
                    "fps": b["fps"],
                    "duration_s": b["duration_s"],
                    "audio_sample_rate_hz": b["audio_sample_rate_hz"],
                    "oracle_checks": b["oracle_checks"],
                }
                for b in corpus["briefs"]
            ],
        },
        "authoring_ab": {
            "order_randomized": True,
            "conditions": cond_summaries,
            "trials": trials,
        },
        "postprocess_c": {
            "tool_name": "claude-sonnet-4-6 rewrite + nanolize product-compare",
            "tool_version": "1.1",
            "tool_commit": args.skill_commit,
            "acceptance_mode": "bwrap_nanolize_product_compare_plus_strict_oracle",
            "bwrap_isolated": bool(args.nanolize_ssh_host and post_runs and all("bwrap_unshare_net_nanolize_product_compare_rc=0" in r.get("notes", "") for r in post_runs if r["status"] == "ok")),
            "runs": post_runs,
        },
    }

    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator(schema).validate(payload)
    out_dir = REPO_ROOT / "pilots" / args.round_id / "track5"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"t5_pilot__{args.model}__{args.skill_commit[:8]}_h{commit_sha[:8]}.json"
    text = json.dumps(payload, indent=2) + "\n"
    leaks = scan_text(text, str(out_path))
    if leaks:
        raise ValueError(f"PII scrubber blocked Track 5 pilot write: {leaks}")
    out_path.write_text(text, encoding="utf-8")
    print(f"\n[T5 Pilot] Wrote validated pilot receipt -> {out_path}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
