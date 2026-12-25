#!/usr/bin/env python3
"""Unified Track 1 (T1-A) multi-engine benchmark suite runner.

Runs real full-length (600f + 150f slope) benchmarks for:
  - fframes (skia-cpu, tiny-skia, skia-gpu)
  - playwright-canvas (chromium-cdp)
  - ffmpeg (unranked encode-floor-canonical-x264)

Every timed run (cold, warm mutated, render-only, slope) is verified against a
non-ranked 2x SSAA lossless FFV1 Pillow reference, emits a schema-validated
PII-scrubbed result.v1.json receipt, and writes a harness-owned 4x3 PNG strip.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from harness.cost_model import compute_cloud_usd_per_1k_min
from harness.parity import (
    compute_track1_metrics,
    compute_video_determinism,
    generate_audit_strip,
    sha256_file,
)
from harness.runner import (
    CANONICAL_ENCODE_PROFILE_ID,
    HARNESS_VERSION,
    aggregate_timing_stats,
    collect_allowlisted_env,
    compute_steady_slope,
    encode_canonical_x264,
    execute_trials_with_noise_gate,
    git_head_sha,
    hash_text,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_DIR = REPO_ROOT / "specs" / "t1-a-explainer-core"
sys.path.insert(0, str(SPEC_DIR))
from mutation_generator import generate_mutation  # noqa: E402
from reference_renderer import render_reference_ffv1, synthesize_cc0_audio_wav  # noqa: E402


def _dir_size_mb(p: Path) -> float:
    if not p.exists():
        return 0.0
    if p.is_file():
        return round(p.stat().st_size / (1024 * 1024), 2)
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def _find_chromium_executable() -> str | None:
    if os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE"):
        return os.environ["PLAYWRIGHT_CHROMIUM_EXECUTABLE"]
    cache = Path.home() / "Library" / "Caches" / "ms-playwright"
    if cache.exists():
        for pat in (
            "chromium_headless_shell-*/chrome-headless-shell-mac-arm64/chrome-headless-shell",
            "chromium_headless_shell-*/chrome-headless-shell-mac-x64/chrome-headless-shell",
            "chromium-*/chrome-mac-arm64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac-x64/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "chromium-*/chrome-mac/Chromium.app/Contents/MacOS/Chromium",
        ):
            matches = sorted(cache.glob(pat))
            if matches:
                return str(matches[-1])
    return None


def _chromium_binary_kind(exe: str | None) -> str:
    if not exe:
        return "unknown"
    low = Path(exe).name.lower()
    if "headless-shell" in low or "headless_shell" in exe.lower():
        return "headless-shell"
    if "testing" in exe.lower():
        return "chrome-for-testing"
    return "chromium"


_CHROMIUM_VERSION_CACHE: dict[str, str | None] = {}


def _probe_chromium_version(exe: str | None) -> str | None:
    if not exe:
        return None
    if exe in _CHROMIUM_VERSION_CACHE:
        return _CHROMIUM_VERSION_CACHE[exe]
    ver: str | None = None
    try:
        out = subprocess.check_output([exe, "--version"], text=True, stderr=subprocess.STDOUT, timeout=10).strip()
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
        ver = m.group(1) if m else (out.split()[-1] if out else None)
    except Exception:
        ver = None
    _CHROMIUM_VERSION_CACHE[exe] = ver
    return ver


def _resolve_npm_pkg_meta(bin_path: str, pkg_name: str) -> tuple[str, str | None, float]:
    """Locate installed npm package.json, lockfile SHA-256, and package size without broken symlink parent hops."""
    p_raw = Path(bin_path).expanduser()
    pkg_dir: Path | None = None
    tools_root: Path | None = None

    # 1. Walk raw (unresolved) parents first so `tools/node_modules/.bin/<pkg>` finds `tools/node_modules/<pkg>`
    for cand_root in p_raw.parents:
        cand_pkg = cand_root / "node_modules" / pkg_name / "package.json"
        if cand_pkg.exists():
            pkg_dir = cand_pkg.parent
            tools_root = cand_root
            break

    # 2. Fallback: walk resolved symlink target parents to find matching package.json
    if pkg_dir is None:
        try:
            p_res = p_raw.resolve()
        except OSError:
            p_res = p_raw
        for cand_dir in p_res.parents:
            cand_pkg = cand_dir / "package.json"
            if cand_pkg.exists():
                try:
                    data = json.loads(cand_pkg.read_text(encoding="utf-8"))
                    if data.get("name") == pkg_name:
                        pkg_dir = cand_dir
                        # Tools root is the parent of `node_modules` if installed under node_modules
                        if cand_dir.parent.name == "node_modules":
                            tools_root = cand_dir.parent.parent
                        elif cand_dir.parent.parent.name == "node_modules":
                            tools_root = cand_dir.parent.parent.parent
                        break
                except Exception:
                    continue

    if pkg_dir is None or not (pkg_dir / "package.json").exists():
        raise FileNotFoundError(
            f"Cannot locate package.json for npm package '{pkg_name}' from binary '{bin_path}' "
            "(refusing to emit hardcoded version metadata)."
        )

    pkg_data = json.loads((pkg_dir / "package.json").read_text(encoding="utf-8"))
    version = str(pkg_data.get("version") or "").strip()
    if not version:
        raise ValueError(f"Missing 'version' field in {pkg_dir / 'package.json'}")

    lock_sha: str | None = None
    if tools_root is not None:
        for lf in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock"):
            lp = tools_root / lf
            if lp.exists():
                lock_sha = sha256_file(lp)
                break

    size_mb = _dir_size_mb(pkg_dir)
    return version, lock_sha, size_mb


def _sanitize_error_text(text: str, max_len: int = 160) -> str:
    """Strip local home/temp paths from error snippets before embedding in receipts."""
    s = str(text or "")
    home_str = str(Path.home())
    if home_str:
        s = s.replace(home_str, "<HOME>")
    s = re.sub(r"/(?:Users|home)/[^/\s:'\"]+", "<HOME>", s)
    s = re.sub(r"/(?:private/)?var/folders/[^\s:'\"]+", "<TMP>", s)
    s = re.sub(r"/(?:private/)?tmp/[^\s:'\"]+", "<TMP>", s)
    s = " ".join(s.split())
    return s[:max_len]


def _purge_kinetograph_caches() -> None:
    """Purge Kinetograph caches before cold runs."""
    for d in (
        Path.home() / ".cache" / "kinetograph",
        Path.home() / "Library" / "Caches" / "kinetograph",
    ):
        if d.exists():
            shutil.rmtree(d)
            if d.exists():
                raise RuntimeError(f"Failed to purge Kinetograph cache directory: {d}")


def _purge_vork_caches() -> None:
    """Purge Vork shader/pipeline caches before cold runs (zero prewarmed downloads)."""
    for d in (
        Path.home() / ".cache" / "vork",
        Path.home() / "Library" / "Caches" / "vork",
    ):
        if d.exists():
            shutil.rmtree(d)
            if d.exists():
                raise RuntimeError(f"Failed to purge Vork cache directory: {d}")


def _find_binary(explicit: str | None, candidates: list[Path], fallback_name: str) -> str:
    if explicit:
        return explicit
    for p in candidates:
        if p.exists():
            return str(p)
    found = shutil.which(fallback_name)
    if found:
        return found
    return str(candidates[0])


def _run_engine_once(
    engine_key: str,
    spec_path: Path,
    out_path: Path,
    num_frames: int,
    mode: str,
    audio_wav: Path | None,
    ref_mkv_for_floor: Path | None = None,
    *,
    vork_bin: str | None = None,
    remotion_bin: str | None = None,
    remotion_bundle: Path | None = None,
    hyperframes_bin: str | None = None,
    givemotion_bin: str | None = None,
    kinetograph_bin: str | None = None,
    purge_cold_cache: bool = False,
) -> dict[str, Any]:
    if engine_key == "ffmpeg-floor":
        assert ref_mkv_for_floor is not None
        if mode == "ffv1":
            return {"returncode": 0, "timed_out": False, "elapsed_s": 0.0, "peak_rss_mb": 0.0, "canary_drift_pct": 0.0, "steal_pct": None}
        return encode_canonical_x264(ref_mkv_for_floor, out_path, audio_wav=audio_wav)

    if engine_key.startswith("fframes-"):
        renderer_map = {"fframes-tiny-skia": "cpu", "fframes-skia-cpu": "skia-cpu", "fframes-skia-gpu": "gpu"}
        renderer = renderer_map[engine_key]
        bin_p = REPO_ROOT / "engines" / "fframes" / "target" / "release" / "framebench-fframes-t1a"
        cmd = [
            str(bin_p),
            "--spec",
            str(spec_path),
            "--repo-root",
            str(REPO_ROOT),
            "--frames",
            str(num_frames),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        cmd.extend(["render", "-o", str(out_path), "--renderer", renderer])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT)

    if engine_key == "playwright-canvas":
        env = dict(os.environ)
        exe = _find_chromium_executable()
        if exe:
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = exe
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "playwright-canvas" / "render.mjs"),
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    if engine_key == "vork-2d":
        if purge_cold_cache:
            _purge_vork_caches()
        vb = _find_binary(
            vork_bin,
            [
                Path.home() / "AI" / "tools" / "vork-0.9.4" / "vork",
            ],
            "vork",
        )
        cmd = [
            sys.executable,
            str(REPO_ROOT / "engines" / "vork" / "render_t1a.py"),
            "--vork-bin",
            vb,
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT)

    if engine_key == "remotion":
        env = dict(os.environ)
        exe = _find_chromium_executable()
        if exe:
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = exe
        rb = _find_binary(
            remotion_bin,
            [Path.home() / "AI" / "tools" / "remotion-bench" / "node_modules" / ".bin" / "remotion"],
            "remotion",
        )
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "remotion" / "render.mjs"),
            "--remotion-bin",
            rb,
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if remotion_bundle is not None:
            cmd.extend(["--bundle-dir", str(remotion_bundle)])
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    if engine_key == "hyperframes":
        env = dict(os.environ)
        exe = _find_chromium_executable()
        if exe:
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = exe
        hb = _find_binary(
            hyperframes_bin,
            [Path.home() / "AI" / "tools" / "hyperframes-bench" / "node_modules" / ".bin" / "hyperframes"],
            "hyperframes",
        )
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "hyperframes" / "render.mjs"),
            "--hyperframes-bin",
            hb,
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    if engine_key == "givemotion":
        gb = _find_binary(
            givemotion_bin,
            [Path.home() / "AI" / "framebench_tools" / "node_modules" / ".bin" / "givemotion"],
            "givemotion",
        )
        env = dict(os.environ)
        exe = _find_chromium_executable()
        if exe:
            env["GIVEMOTION_CHROME"] = exe
            env["PLAYWRIGHT_CHROMIUM_EXECUTABLE"] = exe
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "givemotion" / "render.mjs"),
            "--givemotion-bin",
            gb,
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        if purge_cold_cache:
            with tempfile.TemporaryDirectory(prefix="fb-gm-cold-") as scratch:
                cold_env = dict(env)
                cold_env["HOME"] = scratch
                cold_env["TMPDIR"] = scratch
                cold_env["XDG_CACHE_HOME"] = str(Path(scratch) / ".cache")
                cold_env["NODE_COMPILE_CACHE"] = str(Path(scratch) / ".node-cache")
                return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=cold_env)
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    if engine_key in ("kinetograph", "kinetograph-html"):
        if purge_cold_cache:
            _purge_kinetograph_caches()
        kb = _find_binary(
            kinetograph_bin,
            [Path.home() / "AI" / "framebench_tools" / "node_modules" / ".bin" / "kinetograph"],
            "kinetograph",
        )
        src_kind = "html" if engine_key == "kinetograph-html" else "tsx"
        env = dict(os.environ)
        env["KINETOGRAPH_NO_UPDATE_CHECK"] = "1"
        env["KINETOGRAPH_OFFLINE"] = "1"
        cmd = [
            "node",
            str(REPO_ROOT / "engines" / "kinetograph" / "render.mjs"),
            "--kinetograph-bin",
            kb,
            "--src-kind",
            src_kind,
            "--concurrency",
            "4",
            "--spec",
            str(spec_path),
            "--out",
            str(out_path),
            "--frames",
            str(num_frames),
            "--repo-root",
            str(REPO_ROOT),
            "--mode",
            mode,
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        if purge_cold_cache:
            with tempfile.TemporaryDirectory(prefix="fb-kg-cold-") as scratch:
                cold_env = dict(env)
                cold_env["HOME"] = scratch
                cold_env["TMPDIR"] = scratch
                cold_env["XDG_CACHE_HOME"] = str(Path(scratch) / ".cache")
                cold_env["NODE_COMPILE_CACHE"] = str(Path(scratch) / ".node-cache")
                cold_env["KINETOGRAPH_CDN_CACHE"] = str(Path(scratch) / ".kg-cdn")
                return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=cold_env)
        return run_timed_subprocess(cmd, cwd=REPO_ROOT, env=env)

    if engine_key in ("moderngl", "moderngl-egl"):
        backend = "egl" if engine_key == "moderngl-egl" else "auto"
        cmd = [
            sys.executable,
            str(REPO_ROOT / "engines" / "moderngl" / "render_t1a.py"),
            "--spec",
            str(spec_path),
            "--repo-root",
            str(REPO_ROOT),
            "--frames",
            str(num_frames),
            "--mode",
            mode,
            "--backend",
            backend,
            "--out",
            str(out_path),
        ]
        if mode == "x264" and audio_wav is not None:
            cmd.extend(["--audio", str(audio_wav)])
        if out_path.exists():
            out_path.unlink()
        return run_timed_subprocess(cmd, cwd=REPO_ROOT)

    raise ValueError(f"Unsupported engine_key: {engine_key}")


def _engine_metadata(
    engine_key: str,
    *,
    vork_bin: str | None = None,
    remotion_bin: str | None = None,
    hyperframes_bin: str | None = None,
    givemotion_bin: str | None = None,
    kinetograph_bin: str | None = None,
    build_s: float = 0.0,
) -> dict[str, Any]:
    if engine_key.startswith("fframes-"):
        renderer = engine_key.removeprefix("fframes-")
        cli_renderer = {"fframes-tiny-skia": "cpu", "fframes-skia-cpu": "skia-cpu", "fframes-skia-gpu": "gpu"}[engine_key]
        lock_p = REPO_ROOT / "engines" / "fframes" / "Cargo.lock"
        bin_p = REPO_ROOT / "engines" / "fframes" / "target" / "release" / "framebench-fframes-t1a"
        return {
            "meta": {
                "name": "fframes",
                "variant": f"{renderer}-canonical-x264",
                "version": "1.5.0",
                "latest_upstream_version": "1.5.0",
                "commit": None,
                "upstream_ref": "https://crates.io/crates/fframes/1.5.0",
                "release_date_utc": None,
                "spdx": "MIT",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["--renderer", cli_renderer, "--mode", "x264", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(bin_p),
            "build_s": 0.0,
        }
    if engine_key == "playwright-canvas":
        lock_p = REPO_ROOT / "engines" / "playwright-canvas" / "package-lock.json"
        pkg = json.loads((REPO_ROOT / "engines" / "playwright-canvas" / "package.json").read_text(encoding="utf-8"))
        pw_ver = str(pkg.get("dependencies", {}).get("playwright", "1.58.0")).lstrip("^~")
        return {
            "meta": {
                "name": "playwright-canvas",
                "variant": "chromium-cdp-canonical-x264",
                "version": pw_ver,
                "latest_upstream_version": None,
                "commit": None,
                "upstream_ref": "https://playwright.dev/",
                "release_date_utc": None,
                "spdx": "Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["--disable-lcd-text", "--font-render-hinting=none", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(REPO_ROOT / "engines" / "playwright-canvas" / "node_modules"),
            "build_s": 0.0,
        }
    if engine_key == "vork-2d":
        vb = _find_binary(
            vork_bin,
            [
                Path.home() / "AI" / "tools" / "vork-0.9.4" / "vork",
            ],
            "vork",
        )
        ver_out = run_timed_subprocess([vb, "--version"])["stdout"].strip()
        v_ver = ver_out.split()[1] if len(ver_out.split()) >= 2 else "0.9.4"
        return {
            "meta": {
                "name": "vork",
                "variant": "2d-native-canonical-x264",
                "version": v_ver,
                "latest_upstream_version": v_ver,
                "commit": "1d99468456932f1dae0527fef9a9ab9b1296135e",
                "upstream_ref": "https://github.com/voyager-so/vork/releases/tag/v0.9.4",
                "release_date_utc": None,
                "spdx": "Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["vork render --out frames/", "cache=purged", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(Path(vb).parent),
            "build_s": round(build_s, 3),
        }
    if engine_key == "remotion":
        rb = _find_binary(
            remotion_bin,
            [Path.home() / "AI" / "tools" / "remotion-bench" / "node_modules" / ".bin" / "remotion"],
            "remotion",
        )
        rem_root = Path(rb).resolve().parents[2] if "node_modules" in rb else (REPO_ROOT / "engines" / "remotion")
        pkg_json = rem_root / "package.json"
        lock_p = rem_root / "package-lock.json"
        r_ver = "4.0.290"
        if pkg_json.exists():
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            r_ver = str(pkg.get("dependencies", {}).get("remotion", r_ver)).lstrip("^~")
        return {
            "meta": {
                "name": "remotion",
                "variant": "react-chromium-canonical-x264",
                "version": r_ver,
                "latest_upstream_version": r_ver,
                "commit": None,
                "upstream_ref": "https://github.com/remotion-dev/remotion",
                "release_date_utc": None,
                "spdx": "LicenseRef-Remotion-Source-Available",
                "codec_license_flags": ["libx264-gpl-canonical-profile", "remotion-source-available-eula"],
                "adapter_author": "maintainer",
                "flags": ["--sequence", "--image-format=png", "--concurrency=8", "--gl=angle", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(rem_root / "node_modules"),
            "build_s": round(build_s, 3),
        }
    if engine_key == "hyperframes":
        hb = _find_binary(
            hyperframes_bin,
            [Path.home() / "AI" / "tools" / "hyperframes-bench" / "node_modules" / ".bin" / "hyperframes"],
            "hyperframes",
        )
        hf_root = Path(hb).resolve().parents[2] if "node_modules" in hb else (REPO_ROOT / "engines" / "hyperframes")
        pkg_json = hf_root / "package.json"
        lock_p = hf_root / "package-lock.json"
        h_ver = "0.10.58"
        if pkg_json.exists():
            pkg = json.loads(pkg_json.read_text(encoding="utf-8"))
            h_ver = str(pkg.get("dependencies", {}).get("hyperframes", h_ver)).lstrip("^~")
        return {
            "meta": {
                "name": "hyperframes",
                "variant": "html-chromium-canonical-x264",
                "version": h_ver,
                "latest_upstream_version": h_ver,
                "commit": None,
                "upstream_ref": "https://github.com/heygen-com/hyperframes",
                "release_date_utc": None,
                "spdx": "Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": ["--format=png-sequence", "--frames-cache-dir=off", "crf=18", "preset=medium", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": sha256_file(lock_p) if lock_p.exists() else None,
                "image_digest": None,
            },
            "install_size_mb": _dir_size_mb(hf_root / "node_modules"),
            "build_s": round(build_s, 3),
        }
    if engine_key == "givemotion":
        gb = _find_binary(
            givemotion_bin,
            [Path.home() / "AI" / "framebench_tools" / "node_modules" / ".bin" / "givemotion"],
            "givemotion",
        )
        g_ver, lock_sha, size_mb = _resolve_npm_pkg_meta(gb, "givemotion")
        chrome_exe = _find_chromium_executable()
        chrome_ver = _probe_chromium_version(chrome_exe)
        chrome_kind = _chromium_binary_kind(chrome_exe)
        gm_flags = ["render", "--format=png", "--no-cache", "--muted", "crf=18", "preset=medium", "bt709"]
        if chrome_ver:
            gm_flags.append(f"chromium={chrome_ver}")
            gm_flags.append(f"chromium_bin={chrome_kind}")
        return {
            "meta": {
                "name": "givemotion",
                "variant": "html-chromium-canonical-x264",
                "version": g_ver,
                "latest_upstream_version": g_ver,
                "commit": None,
                "upstream_ref": "https://github.com/givemotion/givemotion",
                "release_date_utc": "2026-12-16T13:15:21Z",
                "spdx": "MIT",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": gm_flags,
                "daemon_used": False,
                "lockfile_sha256": lock_sha,
                "image_digest": None,
            },
            "install_size_mb": size_mb,
            "build_s": round(build_s, 3),
        }
    if engine_key in ("kinetograph", "kinetograph-html"):
        kb = _find_binary(
            kinetograph_bin,
            [Path.home() / "AI" / "framebench_tools" / "node_modules" / ".bin" / "kinetograph"],
            "kinetograph",
        )
        k_ver, lock_sha, size_mb = _resolve_npm_pkg_meta(kb, "kinetograph")
        src_kind = "html" if engine_key == "kinetograph-html" else "tsx"
        variant = "skia-gpu-html-canonical-x264" if src_kind == "html" else "skia-gpu-tsx-canonical-x264"
        return {
            "meta": {
                "name": "kinetograph",
                "variant": variant,
                "version": k_ver,
                "latest_upstream_version": k_ver,
                "commit": None,
                "upstream_ref": "https://github.com/0xS4N4TG/kinetograph",
                "release_date_utc": "2026-12-24T02:50:58Z",
                "spdx": "Apache-2.0",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": [
                    "render", f"--src-kind={src_kind}", "--sequence", "--image-format=png",
                    "--concurrency=4", "--offline", "skia-gpu", "crf=18", "preset=medium", "bt709",
                ],
                "daemon_used": False,
                "lockfile_sha256": lock_sha,
                "image_digest": None,
            },
            "install_size_mb": size_mb,
            "build_s": round(build_s, 3),
        }
    if engine_key in ("moderngl", "moderngl-egl"):
        import platform as _plat
        import moderngl as _mgl

        mgl_ver = getattr(_mgl, "__version__", "5.13.0")
        is_egl = (engine_key == "moderngl-egl") or (_plat.system().lower() == "linux")
        variant = "glsl330-egl-canonical-x264" if is_egl else "glsl330-opengl-canonical-x264"
        backend_flag = "egl" if is_egl else "auto"
        gl_flags = [
            "--backend", backend_flag, "glsl=330", "separable-gaussian-sigma12",
            "harfbuzz-atlas", "crf=18", "preset=medium", "bt709",
        ]
        try:
            ctx = _mgl.create_standalone_context(backend="egl") if is_egl else _mgl.create_standalone_context()
            try:
                renderer_s = str(ctx.info.get("GL_RENDERER", "")).strip()
                ver_s = str(ctx.info.get("GL_VERSION", "")).strip()
                if renderer_s:
                    gl_flags.append(f"gl_renderer={renderer_s}")
                if ver_s:
                    gl_flags.append(f"gl_version={ver_s}")
            finally:
                ctx.release()
        except Exception:
            pass
        return {
            "meta": {
                "name": "moderngl",
                "variant": variant,
                "version": mgl_ver,
                "latest_upstream_version": mgl_ver,
                "commit": None,
                "upstream_ref": "https://github.com/moderngl/moderngl",
                "release_date_utc": None,
                "spdx": "MIT",
                "codec_license_flags": ["libx264-gpl-canonical-profile"],
                "adapter_author": "maintainer",
                "flags": gl_flags,
                "daemon_used": False,
                "lockfile_sha256": sha256_file(REPO_ROOT / "uv.lock") if (REPO_ROOT / "uv.lock").exists() else None,
                "image_digest": None,
            },
            "install_size_mb": round(_dir_size_mb(Path(_mgl.__file__).resolve().parent), 2),
            "build_s": 0.0,
        }
    if engine_key == "ffmpeg-floor":
        ff_ver = run_timed_subprocess(["ffmpeg", "-version"])["stdout"].splitlines()[0].split()[2]
        return {
            "meta": {
                "name": "ffmpeg",
                "variant": "encode-floor-canonical-x264",
                "version": ff_ver,
                "latest_upstream_version": None,
                "commit": None,
                "upstream_ref": "https://ffmpeg.org/download.html",
                "release_date_utc": None,
                "spdx": "GPL-2.0-or-later",
                "codec_license_flags": ["libx264-gpl-encode-floor"],
                "adapter_author": "maintainer",
                "flags": ["-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p", "bt709"],
                "daemon_used": False,
                "lockfile_sha256": None,
                "image_digest": None,
            },
            "install_size_mb": 0.0,
            "build_s": 0.0,
        }
    raise ValueError(engine_key)


def run_suite(
    engines: list[str],
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    short_frames: int,
    long_frames: int,
    n_cold: int,
    n_warm: int,
    n_ro: int,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    allow_dirty: bool,
    vork_bin: str | None = None,
    remotion_bin: str | None = None,
    hyperframes_bin: str | None = None,
    givemotion_bin: str | None = None,
    kinetograph_bin: str | None = None,
) -> list[Path]:
    spec = json.loads((SPEC_DIR / "spec.json").read_text(encoding="utf-8"))
    assert spec.get("thresholds"), "Spec thresholds missing; run calibrate_spec.py first."
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)

    round_seed = f"{round_id}:{secrets.token_hex(16)}"
    nonce = secrets.token_bytes(32)
    written: list[Path] = []

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        print(f"[T1-A] Generating shared audio & 2x SSAA FFV1 references ({short_frames}f / {long_frames}f)...", flush=True)
        audio_long = synthesize_cc0_audio_wav(tmp / "audio_long.wav", long_frames / float(spec["fps"]))
        audio_short = synthesize_cc0_audio_wav(tmp / "audio_short.wav", short_frames / float(spec["fps"]))

        base_spec_path = tmp / "spec_base.json"
        base_spec_path.write_text(json.dumps(spec, indent=2), encoding="utf-8")

        ref_long = render_reference_ffv1(spec, tmp / "ref_long.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)
        ref_short = render_reference_ffv1(spec, tmp / "ref_short.mkv", REPO_ROOT, num_frames=short_frames, supersample=2)

        # Render-only parity check spec (lossless FFV1 has no x264 tags / audio)
        ro_spec = json.loads(json.dumps(spec))
        ro_spec["require_audio"] = False

        # Generate N_warm + 3 unique procedural mutations & their lossless references in parallel
        warm_specs: list[dict[str, Any]] = []
        warm_spec_paths: list[Path] = []
        for i in range(n_warm + 3):
            ms = generate_mutation(spec, round_seed, i)
            mp = tmp / f"spec_warm_{i}.json"
            mp.write_text(json.dumps(ms, indent=2), encoding="utf-8")
            warm_specs.append(ms)
            warm_spec_paths.append(mp)

        def _build_warm_ref(i: int) -> Path:
            return render_reference_ffv1(warm_specs[i], tmp / f"ref_warm_{i}.mkv", REPO_ROOT, num_frames=long_frames, supersample=2)

        with ThreadPoolExecutor(max_workers=min(4, os.cpu_count() or 2)) as pool:
            warm_refs = list(pool.map(_build_warm_ref, range(len(warm_specs))))
        print(f"[T1-A] Ready: {len(warm_refs)} mutated references built.", flush=True)

        for eng in engines:
            print(f"\n=== Benchmarking {eng} ({long_frames}f + {short_frames}f slope) ===", flush=True)
            eng_dir = tmp / eng
            eng_dir.mkdir(parents=True, exist_ok=True)
            remotion_bundle: Path | None = None
            remotion_bin_resolved: str | None = None
            rem_cwd = REPO_ROOT
            build_s = 0.0
            if eng == "remotion":
                remotion_bin_resolved = _find_binary(
                    remotion_bin,
                    [Path.home() / "AI" / "tools" / "remotion-bench" / "node_modules" / ".bin" / "remotion"],
                    "remotion",
                )
                rem_cwd = Path(remotion_bin_resolved).resolve().parents[2] if "node_modules" in remotion_bin_resolved else REPO_ROOT

            any_engine_error = False
            any_timeout = False
            fail_reasons: list[str] = []
            cold_evals: dict[int, tuple[dict[str, Any], Path]] = {}
            warm_evals: dict[int, dict[str, Any]] = {}
            ro_evals: dict[int, dict[str, Any]] = {}
            short_evals: dict[int, dict[str, Any]] = {}
            cold_build_durs: list[float] = []

            def _cold_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout, remotion_bundle
                out_mp4 = eng_dir / f"cold_{idx}.mp4"
                trial_bundle = remotion_bundle
                bundle_s = 0.0
                bundle_rss = 0.0
                if eng == "remotion" and remotion_bin_resolved is not None:
                    # Include fresh cold bundle build inside cold_total_s (methodology §2.2)
                    trial_bundle = eng_dir / f"cold_bundle_{idx}"
                    b_res = run_timed_subprocess(
                        [remotion_bin_resolved, "bundle", str(REPO_ROOT / "engines" / "remotion" / "src" / "index.ts"), "--out-dir", str(trial_bundle), "--log=error"],
                        cwd=rem_cwd,
                    )
                    bundle_s = float(b_res["elapsed_s"])
                    bundle_rss = float(b_res.get("peak_rss_mb", 0.0))
                    if b_res.get("timed_out"):
                        any_timeout = True
                        any_engine_error = True
                        fail_reasons.append(f"cold_{idx}:bundle_timeout")
                        return b_res
                    if b_res["returncode"] != 0:
                        any_engine_error = True
                        fail_reasons.append(f"cold_{idx}:bundle_rc={b_res['returncode']}")
                        return b_res
                    cold_build_durs.append(bundle_s)
                    remotion_bundle = trial_bundle

                res = _run_engine_once(
                    eng, base_spec_path, out_mp4, long_frames, "x264", audio_long, ref_long,
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=trial_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin, purge_cold_cache=True,
                )
                if bundle_s > 0.0:
                    res["elapsed_s"] = round(float(res["elapsed_s"]) + bundle_s, 6)
                    res["peak_rss_mb"] = max(float(res.get("peak_rss_mb", 0.0)), bundle_rss)
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_reasons.append(f"cold_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_reasons.append(f"cold_{idx}:rc={res['returncode']}:{_sanitize_error_text(res.get('stderr') or '')}")
                else:
                    ev = compute_track1_metrics(out_mp4, ref_long, spec, harness_nonce=nonce)
                    cold_evals[idx] = (ev, out_mp4)
                    if not ev["passed"]:
                        fail_reasons.append(f"cold_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            cold_runs, rss_cold = execute_trials_with_noise_gate(
                _cold_trial, n_target=n_cold, telemetry_mode=telemetry_mode
            )
            if cold_build_durs:
                build_s = round(sum(cold_build_durs) / len(cold_build_durs), 4)
            info = _engine_metadata(
                eng,
                vork_bin=vork_bin,
                remotion_bin=remotion_bin,
                hyperframes_bin=hyperframes_bin,
                givemotion_bin=givemotion_bin,
                kinetograph_bin=kinetograph_bin,
                build_s=build_s,
            )
            print(f"  [cold] {[round(r['value_s'], 3) for r in cold_runs]}", flush=True)

            # 1 untimed warmup on warm_0 (only if cold succeeded)
            if not any_engine_error:
                _run_engine_once(
                    eng, warm_spec_paths[0], eng_dir / "warmup.mp4", long_frames, "x264", audio_long, warm_refs[0],
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin,
                )

            def _warm_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout
                mi = min(idx + 1, len(warm_refs) - 1)
                out_mp4 = eng_dir / f"warm_{idx}.mp4"
                res = _run_engine_once(
                    eng, warm_spec_paths[mi], out_mp4, long_frames, "x264", audio_long, warm_refs[mi],
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin,
                )
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_reasons.append(f"warm_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_reasons.append(f"warm_{idx}:rc={res['returncode']}")
                else:
                    ev = compute_track1_metrics(out_mp4, warm_refs[mi], warm_specs[mi], harness_nonce=nonce)
                    warm_evals[idx] = ev
                    if not ev["passed"]:
                        fail_reasons.append(f"warm_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            warm_runs: list[dict[str, Any]] = []
            rss_warm = 0.0
            if not any_engine_error:
                warm_runs, rss_warm = execute_trials_with_noise_gate(
                    _warm_trial, n_target=n_warm, telemetry_mode=telemetry_mode
                )
                print(f"  [warm] {[round(r['value_s'], 3) for r in warm_runs]}", flush=True)

            # Render-only (lossless FFV1) runs (skip for ffmpeg-floor or crashed engine)
            ro_stats = None
            rss_ro = 0.0
            ro_runs: list[dict[str, Any]] = []
            if eng != "ffmpeg-floor" and not any_engine_error:
                def _ro_trial(idx: int) -> dict[str, Any]:
                    nonlocal any_engine_error, any_timeout
                    out_mkv = eng_dir / f"ro_{idx}.mkv"
                    res = _run_engine_once(
                        eng, base_spec_path, out_mkv, long_frames, "ffv1", None, ref_long,
                        vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                        hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                        kinetograph_bin=kinetograph_bin,
                    )
                    if res.get("timed_out"):
                        any_timeout = True
                        any_engine_error = True
                        fail_reasons.append(f"ro_{idx}:timeout")
                    elif res["returncode"] != 0:
                        any_engine_error = True
                        fail_reasons.append(f"ro_{idx}:rc={res['returncode']}")
                    else:
                        ev = compute_track1_metrics(
                            out_mkv, ref_long, ro_spec, harness_nonce=nonce, check_container_tags=False
                        )
                        ro_evals[idx] = ev
                        if not ev["passed"]:
                            fail_reasons.append(f"ro_{idx}:{[m for m in ev['metrics'] if not m['passed']]}")
                    return res

                ro_runs, rss_ro = execute_trials_with_noise_gate(
                    _ro_trial, n_target=n_ro, telemetry_mode=telemetry_mode
                )
                ro_stats = aggregate_timing_stats(ro_runs, min_valid=n_ro)
                print(f"  [render-only] {[round(r['value_s'], 3) for r in ro_runs]}", flush=True)

            # Short slope runs (150f)
            def _short_trial(idx: int) -> dict[str, Any]:
                nonlocal any_engine_error, any_timeout
                out_mp4 = eng_dir / f"short_{idx}.mp4"
                res = _run_engine_once(
                    eng, base_spec_path, out_mp4, short_frames, "x264", audio_short, ref_short,
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin,
                )
                if res.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    fail_reasons.append(f"short_{idx}:timeout")
                elif res["returncode"] != 0:
                    any_engine_error = True
                    fail_reasons.append(f"short_{idx}:rc={res['returncode']}")
                else:
                    ev = compute_track1_metrics(out_mp4, ref_short, spec, harness_nonce=nonce)
                    short_evals[idx] = ev
                    if not ev["passed"]:
                        fail_reasons.append(f"short_{idx}:{ev['container_errors'] or [m for m in ev['metrics'] if not m['passed']]}")
                return res

            short_runs: list[dict[str, Any]] = []
            rss_short = 0.0
            if not any_engine_error:
                short_runs, rss_short = execute_trials_with_noise_gate(
                    _short_trial, n_target=3, telemetry_mode=telemetry_mode
                )

            # Determinism check (2 runs on identical warm_0 mutation)
            if not any_engine_error:
                det_a, det_b = eng_dir / "det_a.mp4", eng_dir / "det_b.mp4"
                da = _run_engine_once(
                    eng, warm_spec_paths[0], det_a, long_frames, "x264", audio_long, warm_refs[0],
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin,
                )
                db = _run_engine_once(
                    eng, warm_spec_paths[0], det_b, long_frames, "x264", audio_long, warm_refs[0],
                    vork_bin=vork_bin, remotion_bin=remotion_bin, remotion_bundle=remotion_bundle,
                    hyperframes_bin=hyperframes_bin, givemotion_bin=givemotion_bin,
                    kinetograph_bin=kinetograph_bin,
                )
                if da.get("timed_out") or db.get("timed_out"):
                    any_timeout = True
                    any_engine_error = True
                    det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}
                    fail_reasons.append("determinism:timeout")
                elif da["returncode"] == 0 and db["returncode"] == 0:
                    det = compute_video_determinism(det_a, det_b)
                    if not det["passed"]:
                        fail_reasons.append(f"determinism:{det['value']}")
                else:
                    any_engine_error = True
                    det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}
                    fail_reasons.append("determinism:engine_error")
            else:
                det = {"metric": "ssim", "value": 0.0, "threshold": 0.999, "passed": False}

            # Evaluate parity strictly across valid timed runs (environmental replacement retries never pollute coverage)
            valid_cold_pairs = [cold_evals[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_evals]
            valid_warm_evs = [warm_evals[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_evals]
            valid_ro_evs = [ro_evals[r["run_idx"]] for r in ro_runs if r["valid"] and r["run_idx"] in ro_evals]
            valid_short_evs = [short_evals[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_evals]
            expected_valid = n_cold + n_warm + (0 if eng == "ffmpeg-floor" else n_ro) + 3
            all_valid_evs = [p[0] for p in valid_cold_pairs] + valid_warm_evs + valid_ro_evs + valid_short_evs
            gated_count = len(all_valid_evs)
            total_timed_count = expected_valid
            last_parity = valid_cold_pairs[-1][0] if valid_cold_pairs else None
            last_mp4 = valid_cold_pairs[-1][1] if valid_cold_pairs else None
            all_passed = (
                not any_engine_error
                and gated_count == expected_valid
                and all(ev["passed"] for ev in all_valid_evs)
                and bool(det["passed"])
            )

            cold_stats = aggregate_timing_stats(cold_runs, min_valid=n_cold)
            warm_stats = aggregate_timing_stats(warm_runs, min_valid=n_warm)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            slope = compute_steady_slope(
                short_frames,
                short_stats["median"],
                long_frames,
                warm_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and warm_stats["status"] == "ok") else "noisy_invalid",
            )

            rel_strip = Path(round_id) / tier_id / f"t1a_{eng}_v2.png"
            strip_path = strip_dir / rel_strip
            if last_mp4 is not None and last_mp4.exists():
                strip_sha = generate_audit_strip(last_mp4, strip_path)
                strip_url = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
                out_sha = sha256_file(last_mp4)
            else:
                strip_sha = None
                strip_url = None
                out_sha = None

            all_runs = cold_runs + warm_runs + short_runs + ro_runs
            max_drift = max((r["canary_drift_pct"] or 0.0) for r in all_runs) if all_runs else 0.0
            steals = [r["steal_pct"] for r in all_runs if r["steal_pct"] is not None]
            max_steal = max(steals) if steals else None

            status = "ok"
            if any_timeout:
                status = "timeout"
            elif any_engine_error:
                status = "dnf"
            elif not all_passed:
                status = "parity_fail"
            elif any(s is not None and s["status"] != "ok" for s in (cold_stats, warm_stats, ro_stats, short_stats, slope)):
                status = "noisy_invalid"

            result = {
                "schema_version": "1.0",
                "round_id": round_id,
                "publication_state": "draft",
                "spec_id": spec["spec_id"],
                "spec_subtrack": spec["spec_subtrack"],
                "spec_version": spec["spec_version"],
                "harness_version": HARNESS_VERSION,
                "harness_commit": commit_sha,
                "engine": info["meta"],
                "run": {
                    "timestamp_utc": utc_now_iso(),
                    "tier_id": tier_id,
                    "provenance": "maintainer-run",
                    "telemetry_mode": telemetry_mode,
                    "encode_profile_id": CANONICAL_ENCODE_PROFILE_ID,
                    "mutation_seed_sha256": hash_text(round_seed),
                    "network_isolated": False,
                    "instance_count": 1,
                    "env": collect_allowlisted_env(tenancy=tenancy, gpu_model=gpu_model),
                },
                "timings": {
                    "install_s": 0.0,
                    "build_s": info["build_s"],
                    "cold_render_s": None,
                    "canonical_encode_s": warm_stats if eng == "ffmpeg-floor" else None,
                    "cold_total_s": cold_stats,
                    "warm_iter_s": warm_stats,
                    "render_only_s": ro_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short, rss_ro),
                    "peak_vram_mb": None,
                    "install_size_mb": info["install_size_mb"],
                    "cloud_usd_per_1k_min": (
                        compute_cloud_usd_per_1k_min(
                            tier_id, warm_stats["median"], long_frames / float(spec["fps"])
                        )
                        if warm_stats.get("median") is not None
                        else None
                    ),
                },
                "parity": {
                    "passed": all_passed,
                    "all_timed_runs_gated": (gated_count == total_timed_count and total_timed_count > 0),
                    "frame_coverage": last_parity["frame_coverage"] if last_parity else f"0_of_{long_frames}_frames",
                    "determinism": det,
                    "max_dup_run": last_parity["max_dup_run"] if last_parity else 0,
                    "metrics": last_parity["metrics"] if last_parity else [],
                    "output_sha256": out_sha,
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {"track2_cad": None, "track3_3d": None, "track4_encode": None},
                "outcome": {
                    "status": status,
                    "thermal_throttled": None,
                    "max_canary_drift_pct": round(max_drift, 4),
                    "max_cpu_steal_pct": max_steal,
                    "ambient_load_1m": round(os.getloadavg()[0], 2) if hasattr(os, "getloadavg") else None,
                    "failure_reason": None if status == "ok" else _sanitize_error_text("; ".join(fail_reasons[:3]) or f"status={status}", max_len=480),
                },
            }
            try:
                out_json = validate_and_write_result(result, REPO_ROOT / "results")
            except Exception as write_exc:
                print(f"  !! Failed to write receipt for {eng}: {write_exc}", file=sys.stderr, flush=True)
                continue
            written.append(out_json)
            warm_med = warm_stats["median"] if warm_stats and warm_stats.get("median") is not None else 0.0
            cold_med = cold_stats["median"] if cold_stats and cold_stats.get("median") is not None else 0.0
            ro_med = ro_stats["median"] if ro_stats and ro_stats.get("median") is not None else 0.0
            slope_fps = slope["steady_fps"] if slope and slope.get("steady_fps") is not None else 0.0
            print(
                f"  -> {eng}: status={status} warm={warm_med:.3f}s cold={cold_med:.3f}s "
                f"ro={ro_med:.3f}s slope={slope_fps:.1f}fps -> {out_json.name}",
                flush=True,
            )
    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--engines",
        nargs="+",
        default=["fframes-skia-cpu", "fframes-tiny-skia", "fframes-skia-gpu", "playwright-canvas", "ffmpeg-floor"],
    )
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--short-frames", type=int, default=150)
    ap.add_argument("--long-frames", type=int, default=600)
    ap.add_argument("--n-cold", type=int, default=3)
    ap.add_argument("--n-warm", type=int, default=5)
    ap.add_argument("--n-ro", type=int, default=3)
    ap.add_argument("--strip-dir", type=Path, default=REPO_ROOT / "web" / "strips")
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default=None)
    ap.add_argument("--vork-bin", default=None)
    ap.add_argument("--remotion-bin", default=None)
    ap.add_argument("--hyperframes-bin", default=None)
    ap.add_argument("--givemotion-bin", default=None)
    ap.add_argument("--kinetograph-bin", default=None)
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_suite(
        engines=args.engines,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        short_frames=args.short_frames,
        long_frames=args.long_frames,
        n_cold=args.n_cold,
        n_warm=args.n_warm,
        n_ro=args.n_ro,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        allow_dirty=args.allow_dirty,
        vork_bin=args.vork_bin,
        remotion_bin=args.remotion_bin,
        hyperframes_bin=args.hyperframes_bin,
        givemotion_bin=args.givemotion_bin,
        kinetograph_bin=args.kinetograph_bin,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
