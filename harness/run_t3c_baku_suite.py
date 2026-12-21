#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — Baku v0.7.5 Warm Daemon Benchmark Runner.

Measures Baku (`anomalyco/baku`, in-process headless Blender 5.3 daemon via `libbaku.so`,
GPL-3.0-or-later) on its dedicated daemon workflow subtrack (`pt-undenoised-warm-daemon`,
`daemon_used=True`) so warm in-process Cycles renders are NEVER conflated with cold
subprocess Blender CLI runs (`pt-undenoised`).

Protocol:
- Uses a fresh isolated `BAKU_RUNTIME_DIR` inside TemporaryDirectory (zero user state touched).
- Cold trials (3x): boot fresh Baku session -> `session.open` -> `config.set cycles_device`
  -> Psychoscript scene/camera setup -> `render.sequence` (18f) -> `session.shutdown`
  (+ canonical x264 encode tracked separately for `cold_total_s`).
- Warm daemon trials (5x 18f + 3x 6f slope): keep ONE persistent Baku session open with
  loaded `.blend` + warm depsgraph/shaders, run 1 warmup sequence, then time ONLY
  `ba --session <warm> render.sequence` (+ canonical x264 encode for `warm_iter_s`).
- Gates 100% of timed trials (cold + warm + short) against converged 192-spp stock Blender
  Cycles reference (`ref_cycles_18f.mkv` / `ref_cycles_6f.mkv`) + 6f determinism check.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_track1_metrics,
    compute_video_determinism,
    generate_audit_strip,
    sha256_file,
)
from harness.run_t3c_threert_suite import _ensure_blend
from harness.run_t3c_vork_suite import _ensure_cycles_ref_any_backend
from harness.runner import (
    CANONICAL_ENCODE_PROFILE_ID,
    HARNESS_VERSION,
    _sample_tree_rss_mb,
    aggregate_timing_stats,
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    encode_canonical_x264,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_micro_canary,
    run_timed_subprocess,
    sample_matching_processes_rss_mb,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "specs" / "t3-c-galleon-ocean-world" / "spec.json"


def _png_seq_1based_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 24) -> None:
    """Encode Baku's 1-based `frame_0001.png..frame_NNNN.png` cleanly to lossless FFV1."""
    start_num = 1 if (png_dir / "frame_0001.png").exists() else 0
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-framerate", str(fps),
        "-start_number", str(start_num),
        "-i", str(png_dir / "frame_%04d.png"),
        "-c:v", "ffv1", "-level", "3", "-pix_fmt", "rgb24",
        str(out_mkv),
    ]
    subprocess.run(cmd, check=True)


def _baku_version(ba_bin: str) -> str:
    p = subprocess.run([ba_bin, "--version"], capture_output=True, text=True)
    toks = (p.stdout or p.stderr or "").strip().split()
    for t in toks:
        if any(c.isdigit() for c in t) and "." in t:
            return t.lstrip("v")
    return "0.7.5"


def _build_baku_setup_js(spec: dict[str, Any], frames: int, samples: int) -> str:
    w = int(spec["width"])
    h = int(spec["height"])
    fps = int(spec.get("fps", 24))
    max_bounces = int(spec.get("max_bounces", 6))
    radius = float(spec.get("orbit_radius", 54.0))
    cam_z = float(spec.get("camera_z", 9.2))
    target = spec.get("target", [0.0, -2.0, 11.8])
    a0 = float(spec.get("arc_start_deg", -52.0))
    a1 = float(spec.get("arc_end_deg", -10.0))
    return f"""
const scene = C.scene;
scene.render.film_transparent = false;
scene.render.resolution_x = {w};
scene.render.resolution_y = {h};
scene.render.resolution_percentage = 100;
scene.render.fps = {fps};
scene.render.image_settings.file_format = "PNG";
scene.view_settings.view_transform = "AgX";
scene.view_settings.look = "AgX - Punchy";
scene.view_settings.exposure = -0.1;

scene.render.engine = "CYCLES";
scene.cycles.samples = {samples};
scene.cycles.use_adaptive_sampling = false;
scene.cycles.use_denoising = false;
scene.cycles.sample_clamp_direct = 12.0;
scene.cycles.sample_clamp_indirect = 6.0;
scene.cycles.max_bounces = {max_bounces};
scene.cycles.device = "GPU";
scene.frame_start = 1;
scene.frame_end = {frames};

const cam = scene.camera;
const ship = D.objects.get("ShipRoot");
if (cam.animation_data) cam.animation_data_clear();
if (ship && ship.animation_data) ship.animation_data_clear();

if (ship && typeof globalThis.__fbBaseZ !== "number") {{
  globalThis.__fbBaseZ = ship.location.z;
  globalThis.__fbBaseX = ship.location.x;
  globalThis.__fbBaseY = ship.location.y;
}}
const baseX = ship ? globalThis.__fbBaseX : 0.0;
const baseY = ship ? globalThis.__fbBaseY : 0.0;
const baseZ = ship ? globalThis.__fbBaseZ : 0.0;

const N = {frames};
const radius = {radius};
const camZ = {cam_z};
const tx = {target[0]};
const ty = {target[1]};
const tz = {target[2]};
const a0 = ({a0}) * Math.PI / 180.0;
const a1 = ({a1}) * Math.PI / 180.0;

for (let f = 0; f < N; f++) {{
  const u = f / Math.max(N - 1, 1);
  const ang = a0 + (a1 - a0) * u;
  const elev = camZ + 1.8 * Math.sin(Math.PI * u);
  const cx = radius * Math.cos(ang);
  const cy = radius * Math.sin(ang);
  cam.location = [cx, cy, elev];
  cam.rotation_euler = new Vector([tx, ty, tz]).sub(new Vector([cx, cy, elev])).to_track_quat("-Z", "Y").to_euler();
  cam.keyframe_insert("location", {{ frame: f + 1 }});
  cam.keyframe_insert("rotation_euler", {{ frame: f + 1 }});
  if (ship) {{
    ship.rotation_euler = [
      (1.1 * Math.sin(2.0 * Math.PI * u)) * Math.PI / 180.0,
      (2.2 * Math.cos(2.0 * Math.PI * u)) * Math.PI / 180.0,
      0.0,
    ];
    ship.location = [baseX, baseY, baseZ + 0.25 * Math.sin(2.0 * Math.PI * u)];
    ship.keyframe_insert("location", {{ frame: f + 1 }});
    ship.keyframe_insert("rotation_euler", {{ frame: f + 1 }});
  }}
}}
return {{ ok: true, frames: N, baseZ }};
"""


def _sample_baku_daemon_rss_mb(rt_dir: Path) -> float:
    """Measure live RSS (MB) strictly attributed to Baku daemon/worker PIDs under this isolated rt_dir."""
    rss_by_pid = 0.0
    seen_pids: set[int] = set()
    for p in rt_dir.rglob("*"):
        if not p.is_file():
            continue
        if p.suffix in (".pid", ".json") and p.stat().st_size < 4096:
            try:
                txt = p.read_text(encoding="utf-8", errors="ignore").strip()
                if txt.isdigit():
                    pid = int(txt)
                    if pid not in seen_pids:
                        seen_pids.add(pid)
                        rss_by_pid += _sample_tree_rss_mb(pid)
                elif txt.startswith("{"):
                    obj = json.loads(txt)
                    pid = obj.get("pid")
                    if isinstance(pid, int) and pid not in seen_pids:
                        seen_pids.add(pid)
                        rss_by_pid += _sample_tree_rss_mb(pid)
            except Exception:
                pass
    # Match strictly on the unique temporary BAKU_RUNTIME_DIR path (never global process names!)
    rss_by_rt = sample_matching_processes_rss_mb(str(rt_dir))
    return round(max(rss_by_pid, rss_by_rt), 2)


class _BakuRssMonitor:
    """Continuous background sampler tracking peak RSS strictly inside rt_dir during active daemon work."""

    def __init__(self, rt_dir: Path, interval_s: float = 0.15) -> None:
        self.rt_dir = rt_dir
        self.interval_s = interval_s
        self.peak_mb = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def __enter__(self) -> "_BakuRssMonitor":
        def _loop() -> None:
            while not self._stop.is_set():
                cur = _sample_baku_daemon_rss_mb(self.rt_dir)
                if cur > self.peak_mb:
                    self.peak_mb = cur
                self._stop.wait(self.interval_s)

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *args: Any) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        cur = _sample_baku_daemon_rss_mb(self.rt_dir)
        if cur > self.peak_mb:
            self.peak_mb = cur


def _run_ba(ba_bin: str, session: str, cmd_args: list[str], env: dict[str, str], timeout_s: int = 600) -> subprocess.CompletedProcess[str]:
    full_cmd = [ba_bin, "--session", session, *cmd_args]
    return subprocess.run(full_cmd, env=env, capture_output=True, text=True, timeout=timeout_s)


def _combine_with_offset(runs: list[dict[str, Any]], offsets: list[float]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for i, r in enumerate(runs):
        add = float(offsets[i]) if i < len(offsets) else 0.0
        c = dict(r)
        c["value_s"] = round(float(r["value_s"]) + add, 5)
        out.append(c)
    return out


def run_baku_t3c_suite(
    *,
    ba_bin: str,
    blender_bin: str,
    blend_path: Path,
    asset_dir: Path,
    backends: list[str],
    samples: int,
    tier_id: str,
    ref_backend: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    allow_dirty: bool,
) -> list[Path]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    fps = int(spec["fps"])
    short_frames = int(spec["short_frames"])
    long_frames = int(spec["long_frames"])
    bver = _baku_version(ba_bin)

    _ensure_blend(spec, blend_path)
    roi_box = spec["reflection_roi_box"]
    parity_spec = {
        "width": spec["width"],
        "height": spec["height"],
        "fps": fps,
        "max_static_run": 1,
        "require_audio": False,
        "text_roi_boxes": [roi_box],
        "accent_roi_boxes": [roi_box],
        "thresholds": {
            "luma_ssim_non_text_median": 0.94,
            "luma_ssim_non_text_min": 0.92,
            "luma_ssim_text_roi_median": 0.90,
            "luma_ssim_text_roi_min": 0.88,
            "chroma_ssim_non_text_median": 0.94,
            "accent_delta_e2000_median": 4.0,
        },
    }

    written: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="fb-ba-", dir="/tmp") as td:
        tmp = Path(td)
        ref_long = _ensure_cycles_ref_any_backend(
            blender_bin, blend_path, spec, long_frames, asset_dir / f"ref_cycles_{long_frames}f.mkv", tmp, ref_backend
        )
        ref_short = _ensure_cycles_ref_any_backend(
            blender_bin, blend_path, spec, short_frames, asset_dir / f"ref_cycles_{short_frames}f.mkv", tmp, ref_backend
        )

        setup_long_js = tmp / "setup_long.js"
        setup_short_js = tmp / "setup_short.js"
        setup_long_js.write_text(_build_baku_setup_js(spec, long_frames, samples), encoding="utf-8")
        setup_short_js.write_text(_build_baku_setup_js(spec, short_frames, samples), encoding="utf-8")

        for backend in backends:
            subtrack = "pt-undenoised-warm-daemon"
            variant = f"{backend.lower()}-{subtrack}-{samples}spp"
            print(f"\n=== Benchmarking Baku {bver} {variant} ({long_frames}f + {short_frames}f slope) ===", flush=True)

            bdir = tmp / backend.lower()
            rt_dir = bdir / "runtime"
            rt_dir.mkdir(parents=True, exist_ok=True)
            ba_env = dict(os.environ)
            ba_env["BAKU_RUNTIME_DIR"] = str(rt_dir)
            ba_env["BAKU_GPU_SLOTS"] = "0"
            ba_env["BAKU_GPU_MIN_FREE_MIB"] = "0"
            ba_env["BAKU_TASKS"] = "false"

            active_sessions: list[str] = []
            try:
                cold_enc_rec_by_idx: dict[int, dict[str, Any]] = {}
                warm_enc_rec_by_idx: dict[int, dict[str, Any]] = {}
                cold_enc_by_idx: dict[int, float] = {}
                warm_enc_by_idx: dict[int, float] = {}
                cold_mp4s_by_idx: dict[int, Path] = {}
                warm_mp4s_by_idx: dict[int, Path] = {}
                short_mp4s_by_idx: dict[int, Path] = {}
                gated_long: list[dict[str, Any]] = []
                gated_short: list[dict[str, Any]] = []
                fail_notes: list[str] = []

                def _encode_pngs(png_dir: Path, tag: str) -> tuple[bool, bool, int, float, dict[str, Any] | None, Path, Path]:
                    """Encode rendered PNGs to canonical MP4. Returns (ok, timed_out, rc, elapsed_s, enc_rec, mkv, mp4)."""
                    mkv = bdir / f"{tag}.mkv"
                    mp4 = bdir / f"{tag}.mp4"
                    try:
                        _png_seq_1based_to_ffv1(png_dir, mkv, fps=fps)
                        enc = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        return False, True, 124, 0.0, None, mkv, mp4
                    except Exception:
                        return False, False, 1, 0.0, None, mkv, mp4
                    enc_to = bool(enc.get("timed_out"))
                    enc_rc = int(enc.get("returncode", 0))
                    ok_enc = (enc_rc == 0 and not enc_to and mp4.exists())
                    erec = {
                        "instance_idx": 0,
                        "run_idx": 0,
                        "value_s": round(float(enc["elapsed_s"]), 5),
                        "valid": ok_enc,
                        "invalid_reason": None if ok_enc else ("timeout" if enc_to else f"rc={enc_rc}"),
                        "canary_drift_pct": round(float(enc["canary_drift_pct"]), 4),
                        "steal_pct": enc["steal_pct"],
                    }
                    return ok_enc, enc_to, (124 if enc_to else (enc_rc or (0 if ok_enc else 1))), float(enc["elapsed_s"]), erec, mkv, mp4

                daemon_peak_rss = 0.0

                def _cold_trial(idx: int) -> dict[str, Any]:
                    nonlocal daemon_peak_rss
                    sess = f"fb-cold-{backend.lower()}-{idx}"
                    active_sessions.append(sess)
                    out_dir = bdir / f"cold_{idx}_pngs"
                    if out_dir.exists():
                        shutil.rmtree(out_dir, ignore_errors=True)
                    pre_c = run_micro_canary()
                    t0 = time.perf_counter_ns()
                    rc = 0
                    timed_out = False
                    trial_rss = 0.0
                    with _BakuRssMonitor(rt_dir) as mon:
                        try:
                            for step_name, args_list in [
                                ("config", ["config.set", "--cycles_device", backend, "--apply_engine", "false", "--gpu_slots", "0", "--gpu_min_free_mib", "0"]),
                                ("open", ["session.open", "--path", str(blend_path.resolve())]),
                                ("setup", ["script.run", "--path", str(setup_long_js)]),
                                ("render", [
                                    "render.sequence",
                                    "--out_dir", str(out_dir),
                                    "--frame_start", "1",
                                    "--frame_end", str(long_frames),
                                    "--chunk_size", str(long_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ]),
                            ]:
                                p = _run_ba(ba_bin, sess, args_list, ba_env, timeout_s=600)
                                if p.returncode != 0:
                                    rc = p.returncode
                                    fail_notes.append(f"cold_{idx}:{step_name}:{(p.stderr or p.stdout)[:160]}")
                                    break
                        except subprocess.TimeoutExpired:
                            rc = 124
                            timed_out = True
                            fail_notes.append(f"cold_{idx}:timeout")
                    trial_rss = mon.peak_mb
                    elapsed_s = (time.perf_counter_ns() - t0) / 1e9
                    post_c = run_micro_canary()
                    drift = abs(post_c - pre_c) / max(pre_c, 1e-6) * 100.0
                    daemon_peak_rss = max(daemon_peak_rss, trial_rss)
                    try:
                        _run_ba(ba_bin, sess, ["session.shutdown"], ba_env, timeout_s=30)
                    except Exception:
                        pass
                    if rc == 0 and not timed_out:
                        ok_enc, enc_to, enc_rc, es, erec, _, mp4 = _encode_pngs(out_dir, f"cold_{idx}")
                        if erec is not None:
                            cold_enc_rec_by_idx[idx] = erec
                        if ok_enc:
                            cold_enc_by_idx[idx] = es
                            cold_mp4s_by_idx[idx] = mp4
                        else:
                            cold_enc_by_idx[idx] = 0.0
                            timed_out = enc_to
                            rc = 124 if enc_to else (enc_rc or 1)
                            fail_notes.append(f"cold_{idx}:encode_{'timeout' if enc_to else f'rc={rc}'}")
                    else:
                        cold_enc_by_idx[idx] = 0.0
                    return {
                        "returncode": rc,
                        "timed_out": timed_out,
                        "elapsed_s": elapsed_s,
                        "peak_rss_mb": trial_rss,
                        "canary_drift_pct": drift,
                        "steal_pct": None,
                    }

                cold_runs, rss_cold = execute_trials_with_noise_gate(_cold_trial, n_target=3, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(cold_runs)
                warm_runs: list[dict[str, Any]] = []
                short_runs: list[dict[str, Any]] = []
                rss_warm = 0.0
                rss_short = 0.0

                if not fatal_fault:
                    # Boot ONE persistent warm daemon session for warm 18f
                    warm_sess = f"fb-warm-{backend.lower()}"
                    active_sessions.append(warm_sess)
                    with _BakuRssMonitor(rt_dir) as mon:
                        try:
                            for step_name, args_list in [
                                ("config", ["config.set", "--cycles_device", backend, "--apply_engine", "false", "--gpu_slots", "0", "--gpu_min_free_mib", "0"]),
                                ("open", ["session.open", "--path", str(blend_path.resolve())]),
                                ("setup_long", ["script.run", "--path", str(setup_long_js)]),
                                ("warmup", [
                                    "render.sequence",
                                    "--out_dir", str(bdir / "warmup_pngs"),
                                    "--frame_start", "1",
                                    "--frame_end", str(long_frames),
                                    "--chunk_size", str(long_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ]),
                            ]:
                                p = _run_ba(ba_bin, warm_sess, args_list, ba_env, timeout_s=600)
                                if p.returncode != 0:
                                    fatal_fault = "dnf"
                                    fail_notes.append(f"warm_{step_name}:{(p.stderr or p.stdout)[:160]}")
                                    break
                        except subprocess.TimeoutExpired:
                            fatal_fault = "timeout"
                            fail_notes.append("warm_boot:timeout")
                    daemon_peak_rss = max(daemon_peak_rss, mon.peak_mb)

                if not fatal_fault:
                    def _warm_trial(idx: int) -> dict[str, Any]:
                        nonlocal daemon_peak_rss
                        out_dir = bdir / f"warm_{idx}_pngs"
                        if out_dir.exists():
                            shutil.rmtree(out_dir, ignore_errors=True)
                        with _BakuRssMonitor(rt_dir) as mon:
                            r = run_timed_subprocess(
                                [
                                    ba_bin, "--session", warm_sess,
                                    "render.sequence",
                                    "--out_dir", str(out_dir),
                                    "--frame_start", "1",
                                    "--frame_end", str(long_frames),
                                    "--chunk_size", str(long_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ],
                                env=ba_env,
                                timeout_s=600,
                            )
                        daemon_peak_rss = max(daemon_peak_rss, mon.peak_mb)
                        r["peak_rss_mb"] = max(float(r.get("peak_rss_mb", 0.0)), mon.peak_mb)
                        if r["returncode"] == 0 and not r["timed_out"]:
                            ok_enc, enc_to, enc_rc, es, erec, _, mp4 = _encode_pngs(out_dir, f"warm_{idx}")
                            if erec is not None:
                                warm_enc_rec_by_idx[idx] = erec
                            if ok_enc:
                                warm_enc_by_idx[idx] = es
                                warm_mp4s_by_idx[idx] = mp4
                            else:
                                warm_enc_by_idx[idx] = 0.0
                                r["timed_out"] = enc_to
                                r["returncode"] = 124 if enc_to else (enc_rc or 1)
                                err_code = r["returncode"]
                                fail_notes.append(f"warm_{idx}:encode_{'timeout' if enc_to else f'rc={err_code}'}")
                        else:
                            warm_enc_by_idx[idx] = 0.0
                            fail_notes.append(f"warm_{idx}:rc={r['returncode']}")
                        return r

                    warm_runs, rss_warm = execute_trials_with_noise_gate(_warm_trial, n_target=5, telemetry_mode=telemetry_mode)
                    fatal_fault = has_fatal_trial_fault(warm_runs)

                if not fatal_fault:
                    # Boot a clean persistent warm session for exact 6f slope + determinism (zero 18f action bleed)
                    short_sess = f"fb-short-{backend.lower()}"
                    active_sessions.append(short_sess)
                    with _BakuRssMonitor(rt_dir) as mon:
                        try:
                            for step_name, args_list in [
                                ("config", ["config.set", "--cycles_device", backend, "--apply_engine", "false", "--gpu_slots", "0", "--gpu_min_free_mib", "0"]),
                                ("open", ["session.open", "--path", str(blend_path.resolve())]),
                                ("setup_short", ["script.run", "--path", str(setup_short_js)]),
                                ("short_warmup", [
                                    "render.sequence",
                                    "--out_dir", str(bdir / "short_warmup_pngs"),
                                    "--frame_start", "1",
                                    "--frame_end", str(short_frames),
                                    "--chunk_size", str(short_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ]),
                            ]:
                                p = _run_ba(ba_bin, short_sess, args_list, ba_env, timeout_s=600)
                                if p.returncode != 0:
                                    fatal_fault = "dnf"
                                    fail_notes.append(f"short_{step_name}:{(p.stderr or p.stdout)[:160]}")
                                    break
                        except subprocess.TimeoutExpired:
                            fatal_fault = "timeout"
                            fail_notes.append("short_boot:timeout")
                    daemon_peak_rss = max(daemon_peak_rss, mon.peak_mb)

                if not fatal_fault:
                    def _short_trial(idx: int) -> dict[str, Any]:
                        nonlocal daemon_peak_rss
                        out_dir = bdir / f"short_{idx}_pngs"
                        if out_dir.exists():
                            shutil.rmtree(out_dir, ignore_errors=True)
                        with _BakuRssMonitor(rt_dir) as mon:
                            r = run_timed_subprocess(
                                [
                                    ba_bin, "--session", short_sess,
                                    "render.sequence",
                                    "--out_dir", str(out_dir),
                                    "--frame_start", "1",
                                    "--frame_end", str(short_frames),
                                    "--chunk_size", str(short_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ],
                                env=ba_env,
                                timeout_s=600,
                            )
                        daemon_peak_rss = max(daemon_peak_rss, mon.peak_mb)
                        r["peak_rss_mb"] = max(float(r.get("peak_rss_mb", 0.0)), mon.peak_mb)
                        if r["returncode"] == 0 and not r["timed_out"]:
                            ok_enc, enc_to, enc_rc, _, _, _, mp4 = _encode_pngs(out_dir, f"short_{idx}")
                            if ok_enc:
                                short_mp4s_by_idx[idx] = mp4
                            else:
                                r["timed_out"] = enc_to
                                r["returncode"] = 124 if enc_to else (enc_rc or 1)
                                err_code = r["returncode"]
                                fail_notes.append(f"short_{idx}:encode_{'timeout' if enc_to else f'rc={err_code}'}")
                        return r

                    short_runs, rss_short = execute_trials_with_noise_gate(_short_trial, n_target=3, telemetry_mode=telemetry_mode)
                    fatal_fault = has_fatal_trial_fault(short_runs)

                det_thresh = float(spec["determinism_threshold_stochastic"])
                if not fatal_fault:
                    det_mp4s: list[Path] = []
                    for tag in ("det_a", "det_b"):
                        od = bdir / f"{tag}_pngs"
                        if od.exists():
                            shutil.rmtree(od, ignore_errors=True)
                        try:
                            p_det = _run_ba(
                                ba_bin, short_sess,
                                [
                                    "render.sequence",
                                    "--out_dir", str(od),
                                    "--frame_start", "1",
                                    "--frame_end", str(short_frames),
                                    "--chunk_size", str(short_frames),
                                    "--samples", str(samples),
                                    "--width", str(spec["width"]),
                                    "--height", str(spec["height"]),
                                    "--device", "GPU",
                                ],
                                ba_env,
                                timeout_s=600,
                            )
                        except subprocess.TimeoutExpired:
                            fatal_fault = "timeout"
                            fail_notes.append(f"{tag}:timeout")
                            break
                        if p_det.returncode != 0:
                            fatal_fault = "dnf"
                            fail_notes.append(f"{tag}:{(p_det.stderr or p_det.stdout)[:160]}")
                            break
                        ok_enc, enc_to, enc_rc, _, _, _, mp4_d = _encode_pngs(od, tag)
                        if not ok_enc:
                            fatal_fault = "timeout" if enc_to else "dnf"
                            fail_notes.append(f"{tag}:encode_{'timeout' if enc_to else f'rc={enc_rc}'}")
                            break
                        det_mp4s.append(mp4_d)

                    if not fatal_fault and len(det_mp4s) == 2:
                        det = compute_video_determinism(det_mp4s[0], det_mp4s[1], threshold=det_thresh)
                    else:
                        det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}
                else:
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}

                # Retain ONLY valid-trial artifacts & homogeneous 18f encode records
                cold_mp4s = [cold_mp4s_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_mp4s_by_idx]
                warm_mp4s = [warm_mp4s_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_mp4s_by_idx]
                short_mp4s = [short_mp4s_by_idx[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_mp4s_by_idx]
                cold_enc_s = [cold_enc_by_idx.get(r["run_idx"], 0.0) for r in cold_runs]
                warm_enc_s = [warm_enc_by_idx.get(r["run_idx"], 0.0) for r in warm_runs]
                enc_records = [
                    cold_enc_rec_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_enc_rec_by_idx
                ] + [
                    warm_enc_rec_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_enc_rec_by_idx
                ]
                for i_e, er in enumerate(enc_records):
                    er["run_idx"] = i_e

                if not fatal_fault:
                    for mp4 in cold_mp4s + warm_mp4s:
                        gated_long.append(compute_track1_metrics(mp4, ref_long, parity_spec, check_container_tags=True))
                    for mp4 in short_mp4s:
                        gated_short.append(compute_track1_metrics(mp4, ref_short, parity_spec, check_container_tags=True))

                gated_total = len(gated_long) + len(gated_short)
                all_timed_gated = (len(gated_long) == 8 and len(gated_short) == 3)

                rep_mp4 = warm_mp4s[-1] if warm_mp4s else (cold_mp4s[-1] if cold_mp4s else None)
                rep_eval = gated_long[-1] if gated_long else {"metrics": [], "max_dup_run": 0}
                all_long_ok = bool(gated_long) and all(ev["passed"] for ev in gated_long)
                all_short_ok = bool(gated_short) and all(ev["passed"] for ev in gated_short)

                cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=3)
                cold_total_stats = aggregate_timing_stats(_combine_with_offset(cold_runs, cold_enc_s), min_valid=3)
                render_only_stats = aggregate_timing_stats(warm_runs, min_valid=5)
                warm_iter_stats = aggregate_timing_stats(_combine_with_offset(warm_runs, warm_enc_s), min_valid=5)
                short_stats = aggregate_timing_stats(short_runs, min_valid=3)
                enc_stats = aggregate_timing_stats(enc_records, min_valid=3)
                slope = compute_steady_slope(
                    short_frames, short_stats["median"], long_frames, render_only_stats["median"],
                    status="ok" if (short_stats["status"] == "ok" and render_only_stats["status"] == "ok") else "noisy_invalid",
                )

                rel_strip = Path(round_id) / tier_id / f"t3c_baku_{backend.lower()}_{subtrack.replace('-', '_')}_v2.png"
                strip_path = strip_dir / rel_strip
                if rep_mp4 is not None and rep_mp4.exists():
                    strip_sha: str | None = generate_audit_strip(rep_mp4, strip_path)
                    strip_url: str | None = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
                    out_sha: str | None = sha256_file(rep_mp4)
                else:
                    strip_sha = None
                    strip_url = None
                    out_sha = None

                passed = bool(all_long_ok and all_short_ok and det["passed"] and all_timed_gated)
                all_runs = cold_runs + warm_runs + short_runs
                max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
                steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
                if fatal_fault:
                    status = fatal_fault
                elif not passed:
                    status = "parity_fail"
                elif not all_timing_stats_ok(cold_render_stats, cold_total_stats, render_only_stats, warm_iter_stats, short_stats, enc_stats, slope):
                    status = "noisy_invalid"
                else:
                    status = "ok"

                result = {
                    "schema_version": "1.0",
                    "round_id": round_id,
                    "publication_state": "draft",
                    "spec_id": "t3-c-galleon-ocean-world",
                    "spec_subtrack": subtrack,
                    "spec_version": "1.0.0",
                    "harness_version": HARNESS_VERSION,
                    "harness_commit": commit_sha,
                    "engine": {
                        "name": "baku",
                        "variant": variant,
                        "version": bver,
                        "latest_upstream_version": None,
                        "commit": None,
                        "upstream_ref": "https://github.com/anomalyco/baku",
                        "release_date_utc": None,
                        "spdx": "GPL-3.0-or-later",
                        "codec_license_flags": ["libx264-gpl-canonical-profile"],
                        "adapter_author": "maintainer",
                        "flags": [
                            "in-process-blender-5.3-daemon",
                            f"--cycles_device={backend}",
                            f"--samples={samples}",
                            "AgX-Punchy",
                            "denoise=off",
                            "chunk_size=18",
                        ],
                        "daemon_used": True,
                        "lockfile_sha256": None,
                        "image_digest": None,
                    },
                    "run": {
                        "timestamp_utc": utc_now_iso(),
                        "tier_id": tier_id,
                        "provenance": "maintainer-run",
                        "telemetry_mode": telemetry_mode,
                        "encode_profile_id": CANONICAL_ENCODE_PROFILE_ID,
                        "mutation_seed_sha256": None,
                        "network_isolated": False,
                        "instance_count": 1,
                        "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model, gpu_driver=gpu_driver),
                    },
                    "timings": {
                        "install_s": 0.0,
                        "build_s": 0.0,
                        "cold_total_s": cold_total_stats,
                        "cold_render_s": cold_render_stats,
                        "warm_iter_s": warm_iter_stats,
                        "render_only_s": render_only_stats,
                        "canonical_encode_s": enc_stats,
                        "steady_slope": slope,
                    },
                    "resources": {
                        "peak_rss_mb": round(max(rss_cold, rss_warm, rss_short, daemon_peak_rss), 2),
                        "peak_vram_mb": None,
                        "install_size_mb": 0.0,
                        "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(
                            tier_id, warm_iter_stats["median"], long_frames / float(fps)
                        ),
                    },
                    "parity": {
                        "passed": passed,
                        "all_timed_runs_gated": all_timed_gated,
                        "frame_coverage": f"{long_frames}f @ {spec['width']}x{spec['height']} (gated {gated_total}/11 timed runs)",
                        "determinism": det,
                        "max_dup_run": rep_eval["max_dup_run"],
                        "metrics": rep_eval["metrics"],
                        "output_sha256": out_sha,
                        "strip_sha256": strip_sha,
                        "strip_url": strip_url,
                    },
                    "track_ext": {
                        "track2_cad": None,
                        "track3_3d": {
                            "calibrated_quality_param": {"name": "samples", "value": float(samples)},
                            "calibration_search_s": 0.0,
                        },
                        "track4_encode": None,
                    },
                    "outcome": {
                        "status": status,
                        "thermal_throttled": None,
                        "max_canary_drift_pct": round(max_drift, 4),
                        "max_cpu_steal_pct": max(steals) if steals else None,
                        "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                        "failure_reason": (
                            None
                            if status == "ok"
                            else f"status={status} long_ok={all_long_ok} short_ok={all_short_ok} det={det['passed']} gated={gated_total}/11 {'; '.join(fail_notes[:3])}"
                        ),
                    },
                }
                out_json = validate_and_write_result(result, REPO_ROOT / "results")
                written.append(out_json)
                s_med = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_non_text_median"), 0.0)
                s_roi = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_text_roi_median"), 0.0)
                de = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "accent_delta_e2000_median"), 0.0)
                print(
                    f"  -> baku {variant}: status={status} warm_iter={warm_iter_stats['median']:.2f}s render_only={render_only_stats['median']:.2f}s "
                    f"cold_total={cold_total_stats['median']:.2f}s rss={result['resources']['peak_rss_mb']:.0f}MB slope={slope['steady_fps']:.2f}fps "
                    f"ssim={s_med:.4f} roi={s_roi:.4f} dE={de:.2f} det={det['value']:.4f} gated={gated_total}/11 -> {out_json.name}",
                    flush=True,
                )
            finally:
                for s in active_sessions:
                    try:
                        _run_ba(ba_bin, s, ["session.shutdown"], ba_env, timeout_s=15)
                    except Exception:
                        pass

    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ba-bin", required=True)
    ap.add_argument("--blender-bin", required=True)
    ap.add_argument("--blend", type=Path, default=Path("/tmp/fb_t3c_assets/galleon_ocean_world.blend"))
    ap.add_argument("--asset-dir", type=Path, default=Path("/tmp/fb_t3c_assets"))
    ap.add_argument("--backends", nargs="+", default=["OPTIX", "CUDA"])
    ap.add_argument("--samples", type=int, default=64)
    ap.add_argument("--tier", default="tier-workstation-nvidia")
    ap.add_argument("--ref-backend", default="OPTIX", choices=["OPTIX", "CUDA", "METAL"])
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_strips"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_baku_t3c_suite(
        ba_bin=args.ba_bin,
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        asset_dir=args.asset_dir,
        backends=args.backends,
        samples=args.samples,
        tier_id=args.tier,
        ref_backend=args.ref_backend,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        gpu_driver=args.gpu_driver,
        allow_dirty=args.allow_dirty,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
