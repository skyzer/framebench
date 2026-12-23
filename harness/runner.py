"""Harness-owned execution, noise/canary gating, stats aggregation, and receipt writer."""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import signal
import statistics
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import jsonschema
import numpy as np

from harness import __version__ as HARNESS_VERSION
from harness.scrubber import scan_paths, scan_text

SCHEMA_PATH = Path(__file__).resolve().parent / "schema" / "result.v1.json"

CANONICAL_ENCODE_PROFILE_ID = "x264-medium-crf18-bt709-aac192"


def run_micro_canary(size: int = 384, samples: int = 5) -> float:
    """Deterministic CPU/L2 micro-canary (median of 5 runs) to detect noisy cloud neighbors."""
    rng = np.random.default_rng(1337)
    a = rng.standard_normal((size, size), dtype=np.float32)
    b = rng.standard_normal((size, size), dtype=np.float32)
    timings_ms: list[float] = []
    for _ in range(samples):
        t0 = time.perf_counter_ns()
        acc = 0.0
        for _ in range(8):
            c = a @ b
            acc += float(c[0, 0])
        if math.isnan(acc):
            raise RuntimeError("canary NaN")
        timings_ms.append((time.perf_counter_ns() - t0) / 1e6)
    return float(statistics.median(timings_ms))


def _read_proc_stat_cpu() -> tuple[int, int] | None:
    """Return (steal_ticks, total_ticks) on Linux, or None on non-Linux."""
    stat_path = Path("/proc/stat")
    if not stat_path.exists():
        return None
    line = stat_path.read_text(encoding="utf-8").splitlines()[0]
    parts = [int(x) for x in line.split()[1:]]
    steal = parts[7] if len(parts) > 7 else 0
    return steal, sum(parts)


def _sample_tree_rss_mb(root_pid: int) -> float:
    """Sum RSS (MB) across root_pid and all descendant processes."""
    try:
        out = subprocess.check_output(["ps", "-eo", "pid=,ppid=,rss="], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return 0.0
    children: dict[int, list[int]] = {}
    rss_kb: dict[int, int] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 3:
            continue
        try:
            pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        children.setdefault(ppid, []).append(pid)
        rss_kb[pid] = rss
    total_kb = 0
    stack = [root_pid]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        if cur in seen:
            continue
        seen.add(cur)
        total_kb += rss_kb.get(cur, 0)
        stack.extend(children.get(cur, []))
    return total_kb / 1024.0


def run_timed_subprocess(
    cmd: list[str],
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    timeout_s: float = 600.0,
) -> dict[str, Any]:
    """Run a command under harness clock, tracking process-tree RSS, canary drift, and steal."""
    pre_canary = run_micro_canary()
    cpu_before = _read_proc_stat_cpu()

    peak_rss_mb = 0.0
    stop_event = threading.Event()
    t0 = time.perf_counter_ns()
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
    }
    if os.name == "posix":
        popen_kwargs["start_new_session"] = True
    proc = subprocess.Popen(cmd, **popen_kwargs)

    def _poll_rss() -> None:
        nonlocal peak_rss_mb
        while not stop_event.is_set() and proc.poll() is None:
            rss = _sample_tree_rss_mb(proc.pid)
            if rss > peak_rss_mb:
                peak_rss_mb = rss
            stop_event.wait(0.05)

    mon = threading.Thread(target=_poll_rss, daemon=True)
    mon.start()
    try:
        stdout_b, stderr_b = proc.communicate(timeout=timeout_s)
        timed_out = False
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                proc.kill()
        else:
            proc.kill()
        try:
            stdout_b, stderr_b = proc.communicate(timeout=5.0)
        except subprocess.TimeoutExpired:
            # Close inherited pipes so a leaked grandchild cannot stall the harness indefinitely.
            for stream in (proc.stdout, proc.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError:
                    pass
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
            stdout_b, stderr_b = b"", b""
        timed_out = True
    finally:
        elapsed_s = (time.perf_counter_ns() - t0) / 1e9
        stop_event.set()
        mon.join(timeout=1.0)

    post_canary = run_micro_canary()
    cpu_after = _read_proc_stat_cpu()
    canary_drift_pct = abs(post_canary - pre_canary) / max(pre_canary, 1e-6) * 100.0

    steal_pct: float | None = None
    if cpu_before is not None and cpu_after is not None:
        d_steal = cpu_after[0] - cpu_before[0]
        d_tot = max(cpu_after[1] - cpu_before[1], 1)
        steal_pct = round(d_steal / d_tot * 100.0, 4)

    return {
        "returncode": proc.returncode,
        "timed_out": timed_out,
        "elapsed_s": round(elapsed_s, 6),
        "peak_rss_mb": round(peak_rss_mb, 2),
        "canary_drift_pct": round(canary_drift_pct, 4),
        "steal_pct": steal_pct,
        "stdout": stdout_b.decode("utf-8", errors="replace"),
        "stderr": stderr_b.decode("utf-8", errors="replace"),
    }


def sample_matching_processes_rss_mb(cmd_substring: str) -> float:
    """Sum live RSS (MB) across all processes whose command line contains `cmd_substring`."""
    if not cmd_substring:
        return 0.0
    col = "command=" if platform.system().lower() == "darwin" else "args="
    try:
        out = subprocess.check_output(["ps", "-axo", f"rss=,{col}"], text=True, stderr=subprocess.DEVNULL)
    except Exception:
        return 0.0
    total_kb = 0
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        if cmd_substring in parts[1]:
            try:
                total_kb += int(parts[0])
            except ValueError:
                continue
    return round(total_kb / 1024.0, 2)


def has_fatal_trial_fault(runs: list[dict[str, Any]]) -> str | None:
    """Return 'timeout' or 'dnf' if any trial recorded an unrecoverable engine fault."""
    for r in runs:
        reason = r.get("invalid_reason") or ""
        if reason == "timeout":
            return "timeout"
    for r in runs:
        reason = r.get("invalid_reason") or ""
        if reason.startswith("nonzero_exit_"):
            return "dnf"
    return None


def all_timing_stats_ok(*stats: dict[str, Any] | None) -> bool:
    """Return True iff every non-null timing distribution passed the <=10% CV & min-valid gate."""
    return all(s is None or s.get("status") == "ok" for s in stats)


def execute_trials_with_noise_gate(
    fn: Callable[[int], dict[str, Any]],
    n_target: int,
    instance_idx: int = 0,
    telemetry_mode: str = "cloud_canary",
    max_canary_drift_pct: float = 2.5,
    max_steal_pct: float = 0.5,
    max_retries: int = 2,
) -> tuple[list[dict[str, Any]], float]:
    """Execute N timed runs with up to 2 replacement retries on noise/thermal invalidation."""
    runs: list[dict[str, Any]] = []
    valid_count = 0
    invalid_count = 0
    run_idx = 0
    peak_rss = 0.0

    while valid_count < n_target and invalid_count <= max_retries:
        res = fn(run_idx)
        peak_rss = max(peak_rss, float(res.get("peak_rss_mb", 0.0)))
        reason: str | None = None
        engine_fault = False
        if res.get("timed_out"):
            reason = "timeout"
            engine_fault = True
        elif res.get("returncode", 0) != 0:
            reason = f"nonzero_exit_{res.get('returncode')}"
            engine_fault = True
        elif res.get("thermal_throttled") is True:
            reason = "thermal_throttled"
        elif telemetry_mode == "cloud_canary":
            if res["canary_drift_pct"] > max_canary_drift_pct:
                reason = f"canary_drift_{res['canary_drift_pct']:.2f}pct"
            elif res["steal_pct"] is not None and res["steal_pct"] > max_steal_pct:
                reason = f"cpu_steal_{res['steal_pct']:.2f}pct"

        is_valid = reason is None
        runs.append(
            {
                "instance_idx": instance_idx,
                "run_idx": run_idx,
                "value_s": round(float(res["elapsed_s"]), 5),
                "valid": is_valid,
                "invalid_reason": reason,
                "canary_drift_pct": res.get("canary_drift_pct"),
                "steal_pct": res.get("steal_pct"),
            }
        )
        run_idx += 1
        if is_valid:
            valid_count += 1
        elif engine_fault:
            # Never retry engine crashes or timeouts as environmental noise (methodology §2.4)
            break
        else:
            invalid_count += 1

    return runs, round(peak_rss, 2)


def aggregate_timing_stats(runs: list[dict[str, Any]], min_valid: int = 3) -> dict[str, Any]:
    """Compute pooled median/IQR/CV and inter-instance CV across valid runs."""
    valid_runs = [r for r in runs if r["valid"]]
    if not valid_runs:
        return {
            "status": "noisy_invalid",
            "runs": runs,
            "median": 0.0,
            "p25": 0.0,
            "p75": 0.0,
            "min": 0.0,
            "max": 0.0,
            "cv_pct": 100.0,
            "inter_instance_cv_pct": None,
        }

    vals = np.array([r["value_s"] for r in valid_runs], dtype=np.float64)
    med = float(np.median(vals))
    p25 = float(np.percentile(vals, 25))
    p75 = float(np.percentile(vals, 75))
    mean_v = float(np.mean(vals))
    std_v = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0
    cv_pct = (std_v / mean_v * 100.0) if mean_v > 0 else 0.0

    by_inst: dict[int, list[float]] = {}
    for r in valid_runs:
        by_inst.setdefault(int(r["instance_idx"]), []).append(float(r["value_s"]))
    inter_cv: float | None = None
    if len(by_inst) > 1:
        inst_meds = [statistics.median(v) for v in by_inst.values()]
        m_i = statistics.mean(inst_meds)
        s_i = statistics.stdev(inst_meds)
        inter_cv = round((s_i / m_i * 100.0) if m_i > 0 else 0.0, 4)

    status = "ok"
    if len(valid_runs) < min_valid or cv_pct > 10.0 or (inter_cv is not None and inter_cv > 10.0):
        status = "noisy_invalid"

    return {
        "status": status,
        "runs": runs,
        "median": round(med, 5),
        "p25": round(p25, 5),
        "p75": round(p75, 5),
        "min": round(float(np.min(vals)), 5),
        "max": round(float(np.max(vals)), 5),
        "cv_pct": round(cv_pct, 4),
        "inter_instance_cv_pct": inter_cv,
    }


def compute_steady_slope(
    short_frames: int,
    short_median_s: float,
    long_frames: int,
    long_median_s: float,
    status: str = "ok",
) -> dict[str, Any]:
    """Compute harness-owned steady-state slope throughput (invalidates non-positive delta)."""
    delta_f = long_frames - short_frames
    delta_t = long_median_s - short_median_s
    if delta_f <= 0 or delta_t <= 0.0:
        return {
            "status": "noisy_invalid",
            "short_frames": short_frames,
            "short_median_s": round(short_median_s, 5),
            "long_frames": long_frames,
            "long_median_s": round(long_median_s, 5),
            "steady_spf": 0.0,
            "steady_fps": 0.0,
        }
    spf = delta_t / delta_f
    return {
        "status": status,
        "short_frames": short_frames,
        "short_median_s": round(short_median_s, 5),
        "long_frames": long_frames,
        "long_median_s": round(long_median_s, 5),
        "steady_spf": round(spf, 6),
        "steady_fps": round(1.0 / spf, 3),
    }


def encode_canonical_x264(
    input_video: Path,
    out_mp4: Path,
    audio_wav: Path | None = None,
) -> dict[str, Any]:
    """Encode input video (lossless FFV1/raw) into the pinned canonical libx264 MP4 profile."""
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(input_video)]
    if audio_wav is not None:
        cmd.extend(["-i", str(audio_wav)])
    cmd.extend(
        [
            "-vf",
            "scale=out_color_matrix=bt709:out_range=tv,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv",
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "18",
            "-g",
            "60",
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
            "-x264-params",
            "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
            "-movflags",
            "+faststart",
        ]
    )
    if audio_wav is not None:
        cmd.extend(["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-shortest"])
    else:
        cmd.append("-an")
    cmd.append(str(out_mp4))
    return run_timed_subprocess(cmd)


def collect_allowlisted_env(
    tenancy: str = "local",
    cloud_provider: str | None = None,
    cloud_sku: str | None = None,
    cloud_region: str | None = None,
    gpu_model: str | None = None,
    gpu_driver: str | None = None,
) -> dict[str, Any]:
    """Collect strictly allowlisted hardware/OS metadata (never hostnames, users, or IPs)."""
    sys_name = platform.system().lower()
    arch_raw = platform.machine().lower()
    arch = "arm64" if arch_raw in ("arm64", "aarch64") else "x86_64"
    cpu_model = platform.processor() or arch
    if sys_name == "darwin":
        try:
            cpu_model = subprocess.check_output(["sysctl", "-n", "machdep.cpu.brand_string"], text=True).strip()
        except Exception:
            pass
        try:
            ram_bytes = int(subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True).strip())
            ram_gb = round(ram_bytes / (1024**3), 1)
        except Exception:
            ram_gb = 16.0
        os_ver = platform.mac_ver()[0] or platform.release()
    else:
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.lower().startswith("model name"):
                    cpu_model = line.split(":", 1)[1].strip()
                    break
        except Exception:
            pass
        try:
            mem_kb = int(
                next(l.split()[1] for l in Path("/proc/meminfo").read_text().splitlines() if l.startswith("MemTotal:"))
            )
            ram_gb = round(mem_kb / (1024**2), 1)
        except Exception:
            ram_gb = 16.0
        os_ver = platform.release()

    return {
        "os_name": "macos" if sys_name == "darwin" else "linux",
        "os_version": os_ver,
        "arch": arch,
        "cpu_model": cpu_model,
        "cpu_cores": os.cpu_count() or 1,
        "ram_gb": ram_gb,
        "gpu_model": gpu_model,
        "gpu_driver": gpu_driver,
        "cloud_provider": cloud_provider,
        "cloud_sku": cloud_sku,
        "cloud_region": cloud_region,
        "tenancy": tenancy,
    }


def git_head_sha(repo_root: Path, allow_dirty: bool = False) -> str:
    sha = subprocess.check_output(["git", "-C", str(repo_root), "rev-parse", "HEAD"], text=True).strip()
    if len(sha) != 40:
        raise RuntimeError(f"Unexpected git HEAD SHA: {sha}")
    if not allow_dirty:
        dirty = subprocess.check_output(["git", "-C", str(repo_root), "status", "--porcelain"], text=True).strip()
        if dirty:
            raise RuntimeError("Refusing to record benchmark receipt on a dirty git working tree (commit first or pass --allow-dirty).")
    return sha


def result_artifact_path(results_root: Path, result: dict[str, Any]) -> Path:
    eng = result["engine"]
    eng_sha8 = (eng["commit"] or "unpinned")[:8]
    har_sha8 = result["harness_commit"][:8]
    safe_var = eng["variant"].replace("/", "-").replace(" ", "_")
    fname = f"{eng['name']}__{safe_var}__{eng['version']}_{eng_sha8}_h{har_sha8}.json"
    return results_root / result["round_id"] / result["run"]["tier_id"] / result["spec_id"] / result["spec_subtrack"] / fname


def _metric_value_passes(name: str, val: float, th: float) -> bool:
    lname = name.lower()
    if any(k in lname for k in ("delta_e", "err", "hausdorff", "chamfer", "max_dup")):
        return val <= th + 1e-9
    return val >= th - 1e-9


def _det_value_passes(metric: str, val: float, th: float) -> bool:
    lm = (metric or "").lower()
    if lm == "sha256_exact":
        return abs(val - 1.0) <= 1e-9
    if any(k in lm for k in ("chamfer", "hausdorff", "err", "delta_e")):
        return val <= th + 1e-9
    return val >= th - 1e-9


_SPEC_THRESHOLD_CACHE: dict[str, dict[str, float]] = {}


def _load_spec_thresholds(spec_id: str) -> dict[str, float]:
    if spec_id not in _SPEC_THRESHOLD_CACHE:
        sp = Path(__file__).resolve().parents[1] / "specs" / spec_id / "spec.json"
        if sp.exists():
            data = json.loads(sp.read_text(encoding="utf-8"))
            _SPEC_THRESHOLD_CACHE[spec_id] = {k: float(v) for k, v in (data.get("thresholds") or {}).items()}
        else:
            _SPEC_THRESHOLD_CACHE[spec_id] = {}
    return _SPEC_THRESHOLD_CACHE[spec_id]


def validate_semantic_invariants(result: dict[str, Any]) -> list[str]:
    """Check cross-field semantic invariants beyond structural JSON schema validation."""
    errs: list[str] = []
    outcome = result.get("outcome", {})
    status = outcome.get("status")
    parity = result.get("parity", {})
    timings = result.get("timings", {})
    spec_id = str(result.get("spec_id") or "")

    # 1. Recompute every timing distribution median, sample count, and CV when status == "ok"
    for key in ("cold_render_s", "canonical_encode_s", "cold_total_s", "warm_iter_s", "render_only_s"):
        dist = timings.get(key)
        if not isinstance(dist, dict):
            continue
        if dist.get("status") == "ok":
            valid_vals = [float(r["value_s"]) for r in dist.get("runs", []) if r.get("valid")]
            if len(valid_vals) < 3:
                errs.append(f"timings.{key}.status=='ok' requires >= 3 valid runs (found {len(valid_vals)})")
            else:
                recomp_med = float(statistics.median(valid_vals))
                if abs(recomp_med - float(dist.get("median", -1.0))) > 1e-3:
                    errs.append(f"timings.{key}.median={dist.get('median')} disagrees with valid-run median {recomp_med:.5f}")
                mean_v = float(statistics.mean(valid_vals))
                recomp_cv = (float(statistics.stdev(valid_vals)) / mean_v * 100.0) if mean_v > 0 else 0.0
                rec_cv = float(dist.get("cv_pct", 0.0))
                if abs(recomp_cv - rec_cv) > 0.5:
                    errs.append(f"timings.{key}.cv_pct={rec_cv} disagrees with valid-run CV {recomp_cv:.3f}%")
                if rec_cv > 10.0 + 1e-6 or recomp_cv > 10.0 + 1e-6:
                    errs.append(f"timings.{key}.status=='ok' exceeds 10% CV noise gate (cv={rec_cv}%, recomp={recomp_cv:.3f}%)")

    # 1b. Recompute steady_slope when present and status == "ok"
    sl = timings.get("steady_slope")
    if isinstance(sl, dict) and sl.get("status") == "ok":
        df = int(sl.get("long_frames", 0)) - int(sl.get("short_frames", 0))
        dt = float(sl.get("long_median_s", 0.0)) - float(sl.get("short_median_s", 0.0))
        if df <= 0 or dt <= 0:
            errs.append(f"timings.steady_slope invalid delta (df={df}, dt={dt})")
        else:
            exp_spf = dt / df
            exp_fps = 1.0 / exp_spf
            rec_spf = float(sl.get("steady_spf", 0.0))
            rec_fps = float(sl.get("steady_fps", 0.0))
            if abs(rec_spf - exp_spf) > max(1e-4, 0.02 * exp_spf):
                errs.append(f"timings.steady_slope.steady_spf={rec_spf} disagrees with {exp_spf:.6f}")
            if abs(rec_fps - exp_fps) > max(0.05, 0.02 * exp_fps):
                errs.append(f"timings.steady_slope.steady_fps={rec_fps} disagrees with {exp_fps:.3f}")

    # 2. Verify every parity metric's passed=True agrees with its value/threshold (fail-closed)
    metrics = parity.get("metrics") or []
    metric_map = {m["name"]: m for m in metrics}
    all_metrics_pass = bool(metrics)
    for m in metrics:
        expected_ok = _metric_value_passes(m["name"], float(m["value"]), float(m["threshold"]))
        if bool(m.get("passed")) and not expected_ok:
            errs.append(f"parity.metrics[{m['name']}].passed=True contradicts value={m['value']} vs threshold={m['threshold']}")
        if not bool(m.get("passed")) or not expected_ok:
            all_metrics_pass = False

    # 3. Verify determinism passed=True agrees with value/threshold (fail-closed: passed=False may reflect topology/volume checks)
    det = parity.get("determinism") or {}
    det_metric = str(det.get("metric") or "")
    det_val = float(det.get("value", 0.0))
    det_th = float(det.get("threshold", 0.0))
    det_expected = _det_value_passes(det_metric, det_val, det_th)
    if bool(det.get("passed")) and not det_expected:
        errs.append(f"parity.determinism.passed=True contradicts {det_metric}={det_val} vs threshold={det_th}")

    if status == "ok":
        if not parity.get("passed"):
            errs.append("outcome.status=='ok' requires parity.passed==True")
        if not parity.get("all_timed_runs_gated"):
            errs.append("outcome.status=='ok' requires parity.all_timed_runs_gated==True")
        if not metrics:
            errs.append("outcome.status=='ok' requires non-empty parity.metrics")
        elif not all_metrics_pass:
            errs.append("outcome.status=='ok' contradicts failing parity.metrics entry")

        # Required track metric completeness & non-loosened thresholds
        if spec_id.startswith("t1-") or spec_id.startswith("t3-"):
            req_m = (
                "luma_ssim_non_text_median", "luma_ssim_non_text_min",
                "luma_ssim_text_roi_median", "luma_ssim_text_roi_min",
                "chroma_ssim_non_text_median", "accent_delta_e2000_median",
            )
            missing_m = [k for k in req_m if k not in metric_map]
            if missing_m:
                errs.append(f"outcome.status=='ok' missing required {spec_id} metrics: {missing_m}")
            spec_ths = _load_spec_thresholds(spec_id)
            for mname, sth in spec_ths.items():
                if mname in metric_map:
                    rec_th = float(metric_map[mname]["threshold"])
                    if "delta_e" in mname:
                        if rec_th > sth + 1e-4:
                            errs.append(f"loosened threshold on {mname}: {rec_th} > spec {sth}")
                    else:
                        if rec_th < sth - 1e-4:
                            errs.append(f"loosened threshold on {mname}: {rec_th} < spec {sth}")
        elif spec_id.startswith("t2-"):
            req_m = ("connected_components", "parts_watertight", "self_hausdorff99_diag_pct", "self_volume_err_pct")
            missing_m = [k for k in req_m if k not in metric_map]
            if missing_m:
                errs.append(f"outcome.status=='ok' missing required {spec_id} metrics: {missing_m}")
        elif spec_id.startswith("t4-"):
            req_m = ("vmaf_neg", "vmaf_neg_abs_err", "vmaf_neg_short_median")
            missing_m = [k for k in req_m if k not in metric_map]
            if missing_m:
                errs.append(f"outcome.status=='ok' missing required {spec_id} metrics: {missing_m}")
            if "vmaf_neg" in metric_map and float(metric_map["vmaf_neg"]["threshold"]) < 94.5 - 1e-6:
                errs.append(f"loosened vmaf_neg threshold: {metric_map['vmaf_neg']['threshold']}")

        # Non-loosened determinism threshold
        if det_metric == "ssim":
            min_det = 0.985 if spec_id.startswith("t3-") else 0.999
            if det_th < min_det - 1e-6:
                errs.append(f"loosened determinism SSIM threshold {det_th} < {min_det}")
        elif det_metric == "chamfer_diag_pct":
            if det_th > 1e-6 + 1e-12:
                errs.append(f"loosened determinism chamfer threshold {det_th} > 1e-6")

        if not det.get("passed") or not det_expected:
            errs.append("outcome.status=='ok' requires parity.determinism.passed==True")
        if not parity.get("strip_sha256") or not parity.get("strip_url"):
            errs.append("outcome.status=='ok' requires non-null strip_sha256 and strip_url")
        warm = timings.get("warm_iter_s")
        cold = timings.get("cold_render_s")
        cold_tot = timings.get("cold_total_s")
        ro = timings.get("render_only_s")
        for label, dist in (("warm_iter_s", warm), ("cold_render_s", cold), ("cold_total_s", cold_tot), ("render_only_s", ro)):
            if dist is not None and dist.get("status") != "ok":
                errs.append(f"outcome.status=='ok' requires timings.{label}.status=='ok'")
        if warm is None and cold is None:
            errs.append("outcome.status=='ok' requires at least one valid timing distribution")
    elif status == "parity_fail":
        if parity.get("passed") and parity.get("all_timed_runs_gated") and det.get("passed") and all_metrics_pass:
            errs.append("outcome.status=='parity_fail' contradicts passing parity + determinism + all_timed_runs_gated")
    return errs


def validate_and_write_result(result: dict[str, Any], results_root: Path) -> Path:
    """Validate strictly against result.v1.json schema + semantic invariants, scrub PII, and write atomically."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(result), key=lambda e: list(e.path))
    if errors:
        msg = "; ".join(f"{'.'.join(str(p) for p in e.path)}: {e.message}" for e in errors[:5])
        raise ValueError(f"Result failed result.v1.json validation: {msg}")
    sem_errors = validate_semantic_invariants(result)
    if sem_errors:
        raise ValueError(f"Result failed semantic invariants: {'; '.join(sem_errors)}")

    out_path = result_artifact_path(results_root, result)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload_text = json.dumps(result, indent=2) + "\n"
    leaks = scan_text(payload_text, str(out_path))
    if leaks:
        raise ValueError(f"PII scrubber blocked result write: {leaks}")
    tmp_path = out_path.with_suffix(".json.tmp")
    tmp_path.write_text(payload_text, encoding="utf-8")
    os.replace(tmp_path, out_path)
    return out_path


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


__all__ = [
    "CANONICAL_ENCODE_PROFILE_ID",
    "HARNESS_VERSION",
    "aggregate_timing_stats",
    "all_timing_stats_ok",
    "collect_allowlisted_env",
    "compute_steady_slope",
    "encode_canonical_x264",
    "execute_trials_with_noise_gate",
    "git_head_sha",
    "has_fatal_trial_fault",
    "hash_text",
    "result_artifact_path",
    "run_micro_canary",
    "run_timed_subprocess",
    "sample_matching_processes_rss_mb",
    "utc_now_iso",
    "validate_and_write_result",
]
