#!/usr/bin/env python3
"""Track 3C (T3-C) Dutch Galleon Sunset Ocean World — ThreeRT & Three.js WebGL2 runner.

Evaluates ThreeRT HybridRenderer (unmodified upstream balanced + ultra presets),
ThreeRT PathTracedRenderer (64 spp = 4x16 spp live denoised + 4 spp live denoised),
and Vanilla Three.js r187 WebGL2 (headless Chromium ANGLE Metal, PCFShadowMap, no
added reflection pass) against the exact same Offline Cycles 192-spp Compatibility
Gate used by harness/run_t3c_suite.py.

Hardened invariants:
- Exports GLB with export_apply=True and verifies 267,416 triangles + Swell1/Swell2
  ocean Y-displacement > 0.30m; caches GLB/HDRI/references strictly by SHA-256 sidecar.
- Verifies ThreeRT Hybrid runtime stderr proves `hardware ray queries: true`,
  `active: true`, `reflectionMode: "hardware"`, and `rasterReason: null` on every run.
- Gates EVERY valid timed trial (cold + warm vs 18f Cycles ref; short vs 6f Cycles ref)
  so `all_timed_runs_gated` reflects real 100% trial verification.
- Separates `render_only_s`, `canonical_encode_s`, `warm_iter_s` (render + encode),
  `cold_render_s`, and `cold_total_s` (build + cold render + encode).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Any

import trimesh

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
    all_timing_stats_ok,
    collect_allowlisted_env,
    compute_steady_slope,
    encode_canonical_x264,
    execute_trials_with_noise_gate,
    git_head_sha,
    has_fatal_trial_fault,
    run_timed_subprocess,
    utc_now_iso,
    validate_and_write_result,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = REPO_ROOT / "specs" / "t3-c-galleon-ocean-world" / "spec.json"
BLENDER_ADAPTER = REPO_ROOT / "engines" / "blender" / "render_t3c.py"
THREERT_SRC_DIR = REPO_ROOT / "engines" / "threert"
THREEJS_SRC_DIR = REPO_ROOT / "engines" / "threejs"
CRUCIBLE_SRC_DIR = REPO_ROOT / "engines" / "crucible"


def _png_seq_to_ffv1(png_dir: Path, out_mkv: Path, fps: int = 24, pattern: str = "frame_%04d.png") -> None:
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error",
            "-framerate", str(fps),
            "-i", str(png_dir / pattern),
            "-c:v", "ffv1", "-level", "3", "-pix_fmt", "bgr0",
            str(out_mkv),
        ],
        check=True,
    )


def _ensure_blend(spec: dict[str, Any], blend_path: Path) -> Path:
    if not blend_path.exists():
        blend_path.parent.mkdir(parents=True, exist_ok=True)
        print(f"[T3-C] Downloading CC0 galleon_ocean_world.blend -> {blend_path}...", flush=True)
        req = urllib.request.Request(spec["blend_url"], headers={"User-Agent": "FrameBench/1.0"})
        with urllib.request.urlopen(req, timeout=120) as r:
            blend_path.write_bytes(r.read())
    actual = sha256_file(blend_path)
    assert actual == spec["blend_sha256"], f"Blend SHA-256 mismatch: {actual} != {spec['blend_sha256']}"
    return blend_path


def _validate_glb_geometry(glb_path: Path, expected_tris: int) -> None:
    scene = trimesh.load(str(glb_path), force="scene")
    total_tris = 0
    ocean_y_span = 0.0
    for name, geom in scene.geometry.items():
        if not hasattr(geom, "faces"):
            continue
        n_faces = len(geom.faces)
        total_tris += n_faces
        if "ocean" in name.lower() or "water" in name.lower() or n_faces >= 150000:
            ys = geom.vertices[:, 1]
            ocean_y_span = max(ocean_y_span, float(ys.max() - ys.min()))
    assert total_tris == expected_tris, f"GLB triangle count mismatch: {total_tris} != {expected_tris}"
    assert ocean_y_span > 0.30, f"Ocean Swell1/Swell2 displacement missing from GLB (y_span={ocean_y_span:.4f}m <= 0.30m)"


def _ensure_glb_and_hdri(
    blender_bin: str, blend_path: Path, asset_dir: Path, spec: dict[str, Any]
) -> tuple[Path, Path, str, str]:
    asset_dir.mkdir(parents=True, exist_ok=True)
    glb = asset_dir / "galleon_ocean_world.glb"
    hdr = asset_dir / "venice_sunset_2k.hdr"
    meta_file = asset_dir / "export_manifest.json"
    expected_tris = int(spec.get("evaluated_triangles", 267416))

    cache_valid = False
    if glb.exists() and hdr.exists() and meta_file.exists():
        try:
            m = json.loads(meta_file.read_text(encoding="utf-8"))
            if (
                m.get("blend_sha256") == spec["blend_sha256"]
                and m.get("export_apply") is True
                and m.get("glb_sha256") == sha256_file(glb)
                and m.get("hdr_sha256") == sha256_file(hdr)
            ):
                _validate_glb_geometry(glb, expected_tris)
                cache_valid = True
        except Exception:
            cache_valid = False

    if not cache_valid:
        print(f"[T3-C] Exporting evaluated GLB (export_apply=True) + HDRI from {blend_path}...", flush=True)
        py_expr = (
            f"import bpy; "
            f"out_glb = r'{glb}'; out_hdr = r'{hdr}'; "
            f"bpy.ops.export_scene.gltf(filepath=out_glb, export_format='GLB', export_yup=True, export_apply=True, export_materials='EXPORT', export_lights=True); "
            f"img = next(i for i in bpy.data.images if 'venice' in i.name.lower() or i.filepath.lower().endswith('.hdr')); "
            f"img.filepath_raw = out_hdr; img.file_format = 'HDR'; img.save()"
        )
        subprocess.run(
            [blender_bin, "-b", str(blend_path), "--python-expr", py_expr],
            check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        assert glb.exists() and hdr.exists(), "Failed to export galleon_ocean_world.glb or venice_sunset_2k.hdr"
        _validate_glb_geometry(glb, expected_tris)
        glb_sha = sha256_file(glb)
        hdr_sha = sha256_file(hdr)
        meta_file.write_text(
            json.dumps(
                {
                    "blend_sha256": spec["blend_sha256"],
                    "export_apply": True,
                    "evaluated_triangles": expected_tris,
                    "glb_sha256": glb_sha,
                    "hdr_sha256": hdr_sha,
                },
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )
    else:
        m = json.loads(meta_file.read_text(encoding="utf-8"))
        glb_sha = m["glb_sha256"]
        hdr_sha = m["hdr_sha256"]

    return glb, hdr, glb_sha, hdr_sha


def _ensure_cycles_ref(
    blender_bin: str,
    blend_path: Path,
    spec: dict[str, Any],
    frames: int,
    ref_mkv: Path,
    tmp_dir: Path,
) -> Path:
    sidecar = ref_mkv.with_suffix(".meta.json")
    fps = int(spec["fps"])
    ref_samples = int(spec["ref_samples"])
    if ref_mkv.exists() and sidecar.exists():
        try:
            m = json.loads(sidecar.read_text(encoding="utf-8"))
            if (
                m.get("blend_sha256") == spec["blend_sha256"]
                and m.get("frames") == frames
                and m.get("ref_samples") == ref_samples
                and m.get("mkv_sha256") == sha256_file(ref_mkv)
            ):
                print(f"[T3-C] Reusing SHA-256 verified {ref_samples}-spp Cycles METAL ref ({frames}f): {ref_mkv}", flush=True)
                return ref_mkv
        except Exception:
            pass

    print(f"[T3-C] Rendering converged {ref_samples}-spp Cycles METAL reference ({frames}f)...", flush=True)
    ref_dir = tmp_dir / f"ref_pngs_{frames}f"
    subprocess.run(
        [
            blender_bin, "-b", "--factory-startup", "--python-exit-code", "1",
            "--python", str(BLENDER_ADAPTER), "--",
            "--spec", str(SPEC_PATH),
            "--blend", str(blend_path),
            "--out-dir", str(ref_dir),
            "--backend", "METAL",
            "--samples", str(ref_samples),
            "--frames", str(frames),
        ],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    ref_mkv.parent.mkdir(parents=True, exist_ok=True)
    _png_seq_to_ffv1(ref_dir, ref_mkv, fps=fps)
    sidecar.write_text(
        json.dumps(
            {
                "blend_sha256": spec["blend_sha256"],
                "frames": frames,
                "ref_samples": ref_samples,
                "mkv_sha256": sha256_file(ref_mkv),
            },
            indent=2,
        ) + "\n",
        encoding="utf-8",
    )
    return ref_mkv


def _threert_meta(threert_root: Path) -> dict[str, Any]:
    commit = subprocess.check_output(["git", "-C", str(threert_root), "rev-parse", "HEAD"], text=True).strip()
    date_iso = subprocess.check_output(["git", "-C", str(threert_root), "log", "-1", "--format=%cI"], text=True).strip()
    pkg = json.loads((threert_root / "package.json").read_text(encoding="utf-8"))
    three_pkg = json.loads((threert_root / "node_modules" / "three" / "package.json").read_text(encoding="utf-8"))
    return {
        "threert_version": str(pkg.get("version", "0.2.1")),
        "threert_commit": commit,
        "threert_date": date_iso,
        "three_version": str(three_pkg.get("version", "0.187.0")),
    }


def _verify_hybrid_rt_log(stderr_text: str, expected_backend: str = "Metal") -> dict[str, Any]:
    if "hardware ray queries: true" not in stderr_text:
        raise RuntimeError(f"ThreeRT Hybrid did not report hardware ray queries! stderr tail: {stderr_text[-400:]}")
    if f"({expected_backend})" not in stderr_text:
        raise RuntimeError(f"ThreeRT Hybrid did not report expected GPU backend ({expected_backend})! stderr tail: {stderr_text[-400:]}")
    matches = re.findall(r"\[log\] entry (\{.*\})", stderr_text)
    if not matches:
        raise RuntimeError("ThreeRT Hybrid missing [log] entry JSON telemetry")
    entry = json.loads(matches[-1])
    if not entry.get("active"):
        raise RuntimeError(f"ThreeRT Hybrid RT inactive: {entry}")
    if entry.get("reflectionMode") != "hardware":
        raise RuntimeError(f"ThreeRT Hybrid reflectionMode != hardware: {entry.get('reflectionMode')}")
    if entry.get("rasterReason") is not None:
        raise RuntimeError(f"ThreeRT Hybrid fell back to raster: {entry.get('rasterReason')}")
    return entry


def _env_with_tools() -> dict[str, str]:
    env = dict(os.environ)
    extra = ["/opt/homebrew/bin", str(Path.home() / ".cargo" / "bin")]
    cur = env.get("PATH", "")
    env["PATH"] = ":".join([p for p in extra if p not in cur.split(":")] + [cur])
    return env


def _combine_runs_with_offset(
    base_runs: list[dict[str, Any]], extra_s: list[float], constant_s: float = 0.0
) -> list[dict[str, Any]]:
    combined = []
    for i, r in enumerate(base_runs):
        add = (extra_s[i] if i < len(extra_s) else 0.0) + constant_s
        nr = dict(r)
        nr["value_s"] = round(float(r["value_s"]) + add, 5)
        combined.append(nr)
    return combined


def _dir_size_mb(p: Path) -> float:
    if not p.exists():
        return 0.0
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def run_t3c_threert_suite(
    blender_bin: str,
    blend_path: Path,
    threert_root: Path,
    asset_dir: Path,
    ref_cache_dir: Path,
    engines_to_run: list[str],
    tier_id: str,
    telemetry_mode: str,
    round_id: str,
    strip_dir: Path,
    strip_base_url: str,
    tenancy: str,
    gpu_model: str | None,
    gpu_driver: str | None,
    chrome_exe: str | None,
    allow_dirty: bool,
    crucible_dir: Path | None = None,
) -> list[Path]:
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    blend = _ensure_blend(spec, blend_path)
    glb_path, hdr_path, glb_sha, hdr_sha = _ensure_glb_and_hdri(blender_bin, blend, asset_dir, spec)
    needs_threert_stage = any(e.startswith(("hybrid-", "path-", "threejs-")) for e in engines_to_run)
    meta = _threert_meta(threert_root) if needs_threert_stage else {"version": "0.0.0", "commit": None, "release_date_utc": None, "three_version": "0.0.0"}
    env = _env_with_tools()
    if chrome_exe:
        env["PW_EXE"] = chrome_exe

    long_frames = int(spec["long_frames"])
    short_frames = int(spec["short_frames"])
    fps = int(spec["fps"])
    commit_sha = git_head_sha(REPO_ROOT, allow_dirty=allow_dirty)
    written: list[Path] = []

    stage_dir = threert_root / "out" / "fb_bench"
    stage_assets = stage_dir / "assets"
    if needs_threert_stage:
        stage_dir.mkdir(parents=True, exist_ok=True)
        for fname in ("galleon_scene.ts", "t3c_hybrid_entry.ts", "t3c_path_entry.ts"):
            shutil.copy2(THREERT_SRC_DIR / fname, stage_dir / fname)

        # Always refresh real copies inside stage_assets whenever SHA-256 differs (Hybrid forbids symlinks)
        stage_assets.mkdir(parents=True, exist_ok=True)
        for src_asset, expected_sha in ((glb_path, glb_sha), (hdr_path, hdr_sha)):
            dst_asset = stage_assets / src_asset.name
            if not dst_asset.exists() or sha256_file(dst_asset) != expected_sha:
                shutil.copy2(src_asset, dst_asset)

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

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ref_long_mkv = _ensure_cycles_ref(
            blender_bin, blend, spec, long_frames,
            ref_cache_dir / f"ref_t3c_metal_192spp_{long_frames}f.mkv", tmp,
        )
        ref_short_mkv = _ensure_cycles_ref(
            blender_bin, blend, spec, short_frames,
            ref_cache_dir / f"ref_t3c_metal_192spp_{short_frames}f.mkv", tmp,
        )

        # Exact unmodified upstream ThreeRT Hybrid presets (balanced & ultra)
        def _build_hybrid_app(quality: str, frames: int) -> tuple[Path, float]:
            wrapper = stage_dir / f"hybrid_entry_{quality}_{frames}.ts"
            wrapper.write_text(
                f'import {{ runHybridGalleon }} from "./t3c_hybrid_entry.ts";\n'
                f'runHybridGalleon({frames}).catch((e) => {{ console.error(e); throw e; }});\n',
                encoding="utf-8",
            )
            out_app = stage_dir / f"app_upstream_{quality}_{frames}"
            t0 = time.perf_counter()
            cmd = [
                "node", "cli/threert.ts", "build",
                "--renderer", "hybrid",
                "--entry", str(wrapper),
                "--assets", str(stage_assets),
                "--out", str(out_app),
                "--quality", quality,
                "--reflection-mode", "hardware",
                "--upscaler", "off",
                "--denoiser", "temporal",
                "--render-scale", "1",
                "--release",
            ]
            subprocess.run(cmd, cwd=threert_root, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return out_app / "threert-hybrid", time.perf_counter() - t0

        def _build_path_bundle(tag: str, frames: int, accum_passes: int, out_dir: Path) -> tuple[Path, float]:
            out_js = stage_dir / f"path_{tag}.js"
            t0 = time.perf_counter()
            cmd = [
                "npx", "esbuild", str(stage_dir / "t3c_path_entry.ts"),
                "--bundle", "--format=iife", "--platform=browser",
                f"--outfile={out_js}",
                f"--define:__FB_TOTAL_FRAMES__={frames}",
                f"--define:__FB_ACCUM_PASSES__={accum_passes}",
                f"--define:__FB_OUT_DIR__={json.dumps(str(out_dir))}",
            ]
            subprocess.run(cmd, cwd=threert_root, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return out_js, time.perf_counter() - t0

        def _build_threejs_bundle() -> tuple[Path, float]:
            serve_root = stage_dir / "threejs_webgl2_serve"
            serve_root.mkdir(parents=True, exist_ok=True)
            srv_assets = serve_root / "assets"
            if not srv_assets.exists():
                srv_assets.symlink_to(stage_assets)
            entry_copy = stage_dir / "t3c_webgl2_entry.ts"
            src_txt = (THREEJS_SRC_DIR / "t3c_webgl2_entry.ts").read_text(encoding="utf-8")
            entry_copy.write_text(src_txt.replace("../threert/galleon_scene.ts", "./galleon_scene.ts"), encoding="utf-8")
            t0 = time.perf_counter()
            subprocess.run(
                [
                    "npx", "esbuild", str(entry_copy),
                    "--bundle", "--format=iife", "--platform=browser",
                    f"--outfile={serve_root / 'app.bundle.js'}",
                ],
                cwd=threert_root, env=env, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            (serve_root / "index.html").write_text(
                '<!doctype html><html><head><meta charset="utf-8"></head>'
                '<body style="margin:0;overflow:hidden;background:#000">'
                '<script src="app.bundle.js"></script></body></html>\n',
                encoding="utf-8",
            )
            return serve_root, time.perf_counter() - t0

        def _record_engine(
            engine_name: str,
            variant: str,
            subtrack: str,
            version: str,
            commit: str | None,
            release_date: str | None,
            upstream_ref: str,
            spdx: str,
            flags: list[str],
            build_s: float,
            quality_param_name: str,
            quality_param_val: float,
            strip_slug: str,
            run_fn: Any,
            lockfile_sha256: str | None = None,
            install_size_mb: float = 0.0,
        ) -> Path:
            det_thresh = float(
                spec["determinism_threshold_deterministic"]
                if subtrack == "raster-realtime"
                else spec["determinism_threshold_stochastic"]
            )
            print(f"\n=== Track 3C Galleon Ocean World: {engine_name} {version} {variant} ({subtrack}) ===", flush=True)

            cold_mp4s_by_idx: dict[int, Path] = {}
            warm_mp4s_by_idx: dict[int, Path] = {}
            short_mp4s_by_idx: dict[int, Path] = {}
            cold_enc_by_idx: dict[int, float] = {}
            warm_enc_by_idx: dict[int, float] = {}
            cold_enc_rec_by_idx: dict[int, dict[str, Any]] = {}
            warm_enc_rec_by_idx: dict[int, dict[str, Any]] = {}
            runtime_extra_flags: list[str] = []

            def _make_enc_rec(enc_res: dict[str, Any] | None, run_idx: int) -> tuple[float, dict[str, Any]]:
                if enc_res is None:
                    return 0.0, {
                        "instance_idx": 0, "run_idx": run_idx, "value_s": 0.0,
                        "valid": False, "invalid_reason": "render_or_encode_failed",
                        "canary_drift_pct": None, "steal_pct": None,
                    }
                ok_enc = (enc_res["returncode"] == 0 and not enc_res.get("timed_out"))
                return float(enc_res["elapsed_s"]), {
                    "instance_idx": 0, "run_idx": run_idx,
                    "value_s": round(float(enc_res["elapsed_s"]), 5),
                    "valid": ok_enc,
                    "invalid_reason": None if ok_enc else ("timeout" if enc_res.get("timed_out") else f"rc={enc_res['returncode']}"),
                    "canary_drift_pct": round(float(enc_res["canary_drift_pct"]), 4),
                    "steal_pct": enc_res["steal_pct"],
                }

            def _cold(idx: int) -> dict[str, Any]:
                r, _, mp4, enc_res, extra_f = run_fn(long_frames, f"cold_{idx}")
                if extra_f and not runtime_extra_flags:
                    runtime_extra_flags.extend(extra_f)
                es, erec = _make_enc_rec(enc_res, idx)
                cold_enc_by_idx[idx] = es
                cold_enc_rec_by_idx[idx] = erec
                if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                    cold_mp4s_by_idx[idx] = mp4
                return r

            cold_runs, rss_cold = execute_trials_with_noise_gate(_cold, n_target=3, telemetry_mode=telemetry_mode)
            fatal_fault = has_fatal_trial_fault(cold_runs)
            warm_runs: list[dict[str, Any]] = []
            short_runs: list[dict[str, Any]] = []
            rss_warm = 0.0
            rss_short = 0.0

            if not fatal_fault:
                run_fn(long_frames, "warmup")

                def _warm(idx: int) -> dict[str, Any]:
                    r, _, mp4, enc_res, _ = run_fn(long_frames, f"warm_{idx}")
                    es, erec = _make_enc_rec(enc_res, idx)
                    warm_enc_by_idx[idx] = es
                    warm_enc_rec_by_idx[idx] = erec
                    if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                        warm_mp4s_by_idx[idx] = mp4
                    return r

                warm_runs, rss_warm = execute_trials_with_noise_gate(_warm, n_target=5, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(warm_runs)

            if not fatal_fault:
                # Untimed warmup on short sequence so macOS Metal shader compile does not pollute warm steady-slope!
                run_fn(short_frames, "short_warmup")

                def _short(idx: int) -> dict[str, Any]:
                    r, _, mp4, _, _ = run_fn(short_frames, f"short_{idx}")
                    if r["returncode"] == 0 and not r["timed_out"] and mp4.exists():
                        short_mp4s_by_idx[idx] = mp4
                    return r

                short_runs, rss_short = execute_trials_with_noise_gate(_short, n_target=3, telemetry_mode=telemetry_mode)
                fatal_fault = has_fatal_trial_fault(short_runs)

            cold_mp4s = [cold_mp4s_by_idx[r["run_idx"]] for r in cold_runs if r["valid"] and r["run_idx"] in cold_mp4s_by_idx]
            warm_mp4s = [warm_mp4s_by_idx[r["run_idx"]] for r in warm_runs if r["valid"] and r["run_idx"] in warm_mp4s_by_idx]
            short_mp4s = [short_mp4s_by_idx[r["run_idx"]] for r in short_runs if r["valid"] and r["run_idx"] in short_mp4s_by_idx]
            cold_enc_s = [cold_enc_by_idx.get(r["run_idx"], 0.0) for r in cold_runs]
            warm_enc_s = [warm_enc_by_idx.get(r["run_idx"], 0.0) for r in warm_runs]
            enc_records = [cold_enc_rec_by_idx[r["run_idx"]] for r in cold_runs if r["run_idx"] in cold_enc_rec_by_idx] + [
                warm_enc_rec_by_idx[r["run_idx"]] for r in warm_runs if r["run_idx"] in warm_enc_rec_by_idx
            ]

            if not fatal_fault:
                gated_evals_long = [
                    compute_track1_metrics(mp4, ref_long_mkv, parity_spec, check_container_tags=True)
                    for mp4 in (cold_mp4s + warm_mp4s)
                ]
                gated_evals_short = [
                    compute_track1_metrics(mp4, ref_short_mkv, parity_spec, check_container_tags=True)
                    for mp4 in short_mp4s
                ]
                r_da, _, mp4_a, _, _ = run_fn(short_frames, "det_a")
                r_db, _, mp4_b, _, _ = run_fn(short_frames, "det_b")
                if r_da["returncode"] == 0 and r_db["returncode"] == 0 and not r_da.get("timed_out") and not r_db.get("timed_out") and mp4_a.exists() and mp4_b.exists():
                    det = compute_video_determinism(mp4_a, mp4_b, threshold=det_thresh)
                else:
                    fatal_fault = "timeout" if (r_da.get("timed_out") or r_db.get("timed_out")) else "dnf"
                    det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}
            else:
                gated_evals_long = []
                gated_evals_short = []
                det = {"metric": "ssim", "value": 0.0, "threshold": det_thresh, "passed": False}

            gated_total = len(gated_evals_long) + len(gated_evals_short)
            all_timed_gated = (len(gated_evals_long) == 8 and len(gated_evals_short) == 3)

            rep_mp4 = warm_mp4s[-1] if warm_mp4s else (cold_mp4s[-1] if cold_mp4s else None)
            rep_eval = gated_evals_long[-1] if gated_evals_long else {"metrics": [], "output_sha256": None, "max_dup_run": 0}
            all_long_ok = bool(gated_evals_long) and all(ev["passed"] for ev in gated_evals_long)
            all_short_ok = bool(gated_evals_short) and all(ev["passed"] for ev in gated_evals_short)

            cold_render_stats = aggregate_timing_stats(cold_runs, min_valid=3)
            cold_total_stats = aggregate_timing_stats(
                _combine_runs_with_offset(cold_runs, cold_enc_s, constant_s=build_s), min_valid=3
            )
            render_only_stats = aggregate_timing_stats(warm_runs, min_valid=5)
            warm_iter_stats = aggregate_timing_stats(_combine_runs_with_offset(warm_runs, warm_enc_s), min_valid=5)
            short_stats = aggregate_timing_stats(short_runs, min_valid=3)
            enc_stats = aggregate_timing_stats(enc_records, min_valid=3)
            slope = compute_steady_slope(
                short_frames,
                short_stats["median"],
                long_frames,
                render_only_stats["median"],
                status="ok" if (short_stats["status"] == "ok" and render_only_stats["status"] == "ok") else "noisy_invalid",
            )

            rel_strip = Path(round_id) / tier_id / f"{strip_slug}.png"
            strip_path = strip_dir / rel_strip
            if rep_mp4 is not None and rep_mp4.exists():
                strip_sha: str | None = generate_audit_strip(rep_mp4, strip_path)
                strip_url: str | None = f"{strip_base_url.rstrip('/')}/{rel_strip.as_posix()}"
            else:
                strip_sha = None
                strip_url = None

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

            all_flags = list(flags) + runtime_extra_flags + [f"glb_sha256={glb_sha[:12]}"]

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
                    "name": engine_name,
                    "variant": variant,
                    "version": version,
                    "latest_upstream_version": version,
                    "commit": commit,
                    "upstream_ref": upstream_ref,
                    "release_date_utc": release_date,
                    "spdx": spdx,
                    "codec_license_flags": ["libx264-gpl-canonical-profile"],
                    "adapter_author": "maintainer",
                    "flags": all_flags,
                    "daemon_used": False,
                    "lockfile_sha256": lockfile_sha256,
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
                    "build_s": round(build_s, 4),
                    "cold_render_s": cold_render_stats,
                    "canonical_encode_s": enc_stats,
                    "cold_total_s": cold_total_stats,
                    "warm_iter_s": warm_iter_stats,
                    "render_only_s": render_only_stats,
                    "steady_slope": slope,
                },
                "resources": {
                    "peak_rss_mb": max(rss_cold, rss_warm, rss_short),
                    "peak_vram_mb": None,
                    "install_size_mb": install_size_mb,
                    "cloud_usd_per_1k_min": compute_cloud_usd_per_1k_min(
                        tier_id, warm_iter_stats["median"], long_frames / float(fps)
                    ),
                },
                "parity": {
                    "passed": passed,
                    "all_timed_runs_gated": all_timed_gated,
                    "frame_coverage": f"all_{long_frames}_frames_x_{len(gated_evals_long)}_and_{short_frames}f_x_{len(gated_evals_short)}",
                    "determinism": det,
                    "max_dup_run": max((ev["max_dup_run"] for ev in gated_evals_long), default=0),
                    "metrics": rep_eval["metrics"],
                    "output_sha256": rep_eval["output_sha256"],
                    "strip_sha256": strip_sha,
                    "strip_url": strip_url,
                },
                "track_ext": {
                    "track2_cad": None,
                    "track3_3d": {
                        "calibrated_quality_param": {"name": quality_param_name, "value": float(quality_param_val)},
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
                        else f"status={status} long_ok={all_long_ok} short_ok={all_short_ok} det={det['passed']} gated={gated_total}/11"
                    ),
                },
            }
            out_json = validate_and_write_result(result, REPO_ROOT / "results")
            written.append(out_json)
            s_med = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_non_text_median"), 0.0)
            s_roi = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "luma_ssim_text_roi_median"), 0.0)
            de = next((m["value"] for m in rep_eval["metrics"] if m["name"] == "accent_delta_e2000_median"), 0.0)
            print(
                f"  -> {engine_name}/{variant}: status={status} warm_iter={warm_iter_stats['median']:.2f}s "
                f"render_only={render_only_stats['median']:.2f}s slope={slope['steady_fps']:.2f}fps({slope['status']}) "
                f"ssim={s_med:.4f} roi={s_roi:.4f} dE={de:.2f} det={det['value']:.4f} gated={gated_total}/11 -> {out_json.name}",
                flush=True,
            )
            return out_json

        # --- Engine 1: ThreeRT HybridRenderer (Unmodified upstream --quality balanced) ---
        if "hybrid-balanced" in engines_to_run:
            bin_long, b_s = _build_hybrid_app("balanced", long_frames)
            bin_short, _ = _build_hybrid_app("balanced", short_frames)

            def _run_hb(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                odir = tmp / f"hb_{tag}"
                exe = bin_long if frames == long_frames else bin_short
                cmd = [str(exe), "--size", "1920x1080@1", "--sequence", str(odir), "--frames", str(frames), "--timeout", "180"]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"hb_{tag}.mkv"
                mp4 = tmp / f"hb_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                extra_f: list[str] = []
                if res["returncode"] == 0 and not res["timed_out"]:
                    entry = _verify_hybrid_rt_log(res.get("stderr", ""))
                    extra_f = [
                        f"verified_rt=hardware",
                        f"ray={entry.get('rayWidth')}x{entry.get('rayHeight')}",
                        f"denoiser={entry.get('denoiser')}",
                        f"tris={entry.get('triangles')}",
                    ]
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="%05d.png")
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, extra_f

            _record_engine(
                engine_name="threert",
                variant="hybrid-rt-balanced",
                subtrack="hybrid-rt",
                version=meta["threert_version"],
                commit=meta["threert_commit"],
                release_date=meta["threert_date"],
                upstream_ref="https://github.com/meshy-dev/ThreeRT",
                spdx="MIT",
                flags=["--renderer", "hybrid", "--quality", "balanced", "--reflection-mode", "hardware", "--upscaler", "off", "--denoiser", "temporal", "--render-scale", "1", "AgX"],
                build_s=b_s,
                quality_param_name="ray_width_px",
                quality_param_val=960.0,
                strip_slug="t3c_threert_hybrid_balanced",
                run_fn=_run_hb,
            )

        # --- Engine 2: ThreeRT HybridRenderer (Unmodified upstream --quality ultra) ---
        if "hybrid-ultra" in engines_to_run:
            bin_long, b_s = _build_hybrid_app("ultra", long_frames)
            bin_short, _ = _build_hybrid_app("ultra", short_frames)

            def _run_hu(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                odir = tmp / f"hu_{tag}"
                exe = bin_long if frames == long_frames else bin_short
                cmd = [str(exe), "--size", "1920x1080@1", "--sequence", str(odir), "--frames", str(frames), "--timeout", "180"]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"hu_{tag}.mkv"
                mp4 = tmp / f"hu_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                extra_f: list[str] = []
                if res["returncode"] == 0 and not res["timed_out"]:
                    entry = _verify_hybrid_rt_log(res.get("stderr", ""))
                    extra_f = [
                        f"verified_rt=hardware",
                        f"ray={entry.get('rayWidth')}x{entry.get('rayHeight')}",
                        f"denoiser={entry.get('denoiser')}",
                        f"tris={entry.get('triangles')}",
                    ]
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="%05d.png")
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, extra_f

            _record_engine(
                engine_name="threert",
                variant="hybrid-rt-ultra",
                subtrack="hybrid-rt",
                version=meta["threert_version"],
                commit=meta["threert_commit"],
                release_date=meta["threert_date"],
                upstream_ref="https://github.com/meshy-dev/ThreeRT",
                spdx="MIT",
                flags=["--renderer", "hybrid", "--quality", "ultra", "--reflection-mode", "hardware", "--upscaler", "off", "--denoiser", "temporal", "--render-scale", "1", "AgX"],
                build_s=b_s,
                quality_param_name="ray_width_px",
                quality_param_val=1920.0,
                strip_slug="t3c_threert_hybrid_ultra",
                run_fn=_run_hu,
            )

        # --- Engine 3: ThreeRT PathTracedRenderer (4x16 spp live denoised, 6 bounces) ---
        path_bin = threert_root / "path" / "target" / "release" / "threert-path-sample"
        path_rt = threert_root / "out" / "path" / "runtime.js"
        presets_dir = threert_root / "presets"

        if "path-64spp" in engines_to_run:
            _, b_s = _build_path_bundle("probe64", long_frames, 4, tmp / "probe64")

            def _run_pt64(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                odir = tmp / f"pt64_{tag}"
                odir.mkdir(parents=True, exist_ok=True)
                bundle_js, _ = _build_path_bundle(f"64_{tag}", frames, 4, odir)
                cmd = [
                    str(path_bin),
                    "--runtime", str(path_rt),
                    "--script", str(bundle_js),
                    "--assets", str(stage_assets),
                    "--presets", str(presets_dir),
                    "--size", "1920x1080@1",
                    "--bounces", "6",
                    "--scale", "1",
                    "--spp", "16",
                    "--fps", "1000",
                    "--headless",
                    "--timeout", "240",
                ]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"pt64_{tag}.mkv"
                mp4 = tmp / f"pt64_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                if res["returncode"] == 0 and not res["timed_out"]:
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="frame_%04d.png")
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, []

            _record_engine(
                engine_name="threert",
                variant="path-traced-denoised-64spp",
                subtrack="pt-denoised",
                version=meta["threert_version"],
                commit=meta["threert_commit"],
                release_date=meta["threert_date"],
                upstream_ref="https://github.com/meshy-dev/ThreeRT",
                spdx="MIT",
                flags=["--renderer", "path", "--spp", "16", "--accum-passes", "4", "--bounces", "6", "--scale", "1", "AgX", "denoise=live-temporal"],
                build_s=b_s,
                quality_param_name="samples",
                quality_param_val=64.0,
                strip_slug="t3c_threert_path_64spp",
                run_fn=_run_pt64,
            )

        # --- Engine 4: ThreeRT PathTracedRenderer Live (1x4 spp live denoised, 6 bounces) ---
        if "path-4spp" in engines_to_run:
            _, b_s = _build_path_bundle("probe4", long_frames, 1, tmp / "probe4")

            def _run_pt4(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                odir = tmp / f"pt4_{tag}"
                odir.mkdir(parents=True, exist_ok=True)
                bundle_js, _ = _build_path_bundle(f"4_{tag}", frames, 1, odir)
                cmd = [
                    str(path_bin),
                    "--runtime", str(path_rt),
                    "--script", str(bundle_js),
                    "--assets", str(stage_assets),
                    "--presets", str(presets_dir),
                    "--size", "1920x1080@1",
                    "--bounces", "6",
                    "--scale", "1",
                    "--spp", "4",
                    "--fps", "1000",
                    "--headless",
                    "--timeout", "180",
                ]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"pt4_{tag}.mkv"
                mp4 = tmp / f"pt4_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                if res["returncode"] == 0 and not res["timed_out"]:
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="frame_%04d.png")
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, []

            _record_engine(
                engine_name="threert",
                variant="path-traced-live-4spp",
                subtrack="pt-denoised",
                version=meta["threert_version"],
                commit=meta["threert_commit"],
                release_date=meta["threert_date"],
                upstream_ref="https://github.com/meshy-dev/ThreeRT",
                spdx="MIT",
                flags=["--renderer", "path", "--spp", "4", "--accum-passes", "1", "--bounces", "6", "--scale", "1", "AgX", "denoise=live-temporal"],
                build_s=b_s,
                quality_param_name="samples",
                quality_param_val=4.0,
                strip_slug="t3c_threert_path_4spp",
                run_fn=_run_pt4,
            )

        # --- Engine 5: Vanilla Three.js r187 WebGL2 (Playwright Chromium Metal, no reflection pass) ---
        wgl2_ref_ffv1: Path | None = None
        if "threejs-webgl2" in engines_to_run:
            serve_root, b_s = _build_threejs_bundle()
            pw_pkg = REPO_ROOT / "engines" / "playwright-canvas" / "package.json"
            webgl2_runner = THREEJS_SRC_DIR / "render_t3c_webgl2.mjs"

            def _run_webgl2(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                nonlocal wgl2_ref_ffv1
                odir = tmp / f"wgl2_{tag}"
                cmd = ["node", str(webgl2_runner), str(serve_root), str(odir), str(frames), str(pw_pkg)]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"wgl2_{tag}.mkv"
                mp4 = tmp / f"wgl2_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                if res["returncode"] == 0 and not res["timed_out"]:
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="frame_%04d.png")
                        if frames == long_frames and wgl2_ref_ffv1 is None:
                            wgl2_ref_ffv1 = mkv
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, []

            _record_engine(
                engine_name="threejs",
                variant="webgl2-chromium-metal",
                subtrack="raster-realtime",
                version=meta["three_version"],
                commit=None,
                release_date="2026-12-01T00:00:00Z",
                upstream_ref="https://threejs.org/",
                spdx="MIT",
                flags=["--use-gl=angle", "--use-angle=metal", "WebGLRenderer", "PCFShadowMap", "2048px", "AgX", "rt=off", "no-reflection-pass"],
                build_s=b_s,
                quality_param_name="shadow_map_px",
                quality_param_val=2048.0,
                strip_slug="t3c_threejs_webgl2_metal",
                run_fn=_run_webgl2,
            )

        # --- Engine 6: Three.js r187 WebGL2 with NVlabs/nanolize capture.cjs transport (gl.readPixels -> Blob HTTP POST -> FFV1 pipe) ---
        if "threejs-nanolize-pipe" in engines_to_run:
            serve_root, b_s = _build_threejs_bundle()
            pw_pkg = REPO_ROOT / "engines" / "playwright-canvas" / "package.json"
            pipe_runner = THREEJS_SRC_DIR / "render_t3c_nanolize_pipe.mjs"
            pre_encode_eq_ssim: float | None = None

            def _run_webgl2_pipe(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                nonlocal pre_encode_eq_ssim
                mkv = tmp / f"wgl2pipe_{tag}.mkv"
                mp4 = tmp / f"wgl2pipe_{tag}.mp4"
                cmd = ["node", str(pipe_runner), str(serve_root), str(mkv), str(frames), str(pw_pkg), str(fps)]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                enc_res: dict[str, Any] | None = None
                extra_f: list[str] = []
                if res["returncode"] == 0 and not res["timed_out"]:
                    if frames == long_frames and wgl2_ref_ffv1 is not None and wgl2_ref_ffv1.exists() and pre_encode_eq_ssim is None:
                        eq = compute_video_determinism(wgl2_ref_ffv1, mkv, threshold=0.999)
                        pre_encode_eq_ssim = float(eq["value"])
                    try:
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                if pre_encode_eq_ssim is not None:
                    extra_f.append(f"pre_encode_ssim_vs_screenshot={pre_encode_eq_ssim:.5f}")
                return res, mkv, mp4, enc_res, extra_f

            _record_engine(
                engine_name="threejs",
                variant="webgl2-nanolize-pipe",
                subtrack="raster-realtime",
                version=meta["three_version"],
                commit=None,
                release_date="2026-12-01T00:00:00Z",
                upstream_ref="https://threejs.org/",
                spdx="MIT",
                flags=[
                    "--use-gl=angle", "--use-angle=metal", "--js-flags=--expose-gc",
                    "gl.readPixels", "ping-pong-blob-http-ffv1", "gc_cadence=6f",
                    "WebGLRenderer", "PCFShadowMap", "2048px", "AgX", "rt=off", "no-reflection-pass",
                ],
                build_s=b_s,
                quality_param_name="shadow_map_px",
                quality_param_val=2048.0,
                strip_slug="t3c_threejs_nanolize_pipe_metal",
                run_fn=_run_webgl2_pipe,
            )

        # --- Engine 7: @codepawlhq/crucible (Glaze WebGL2 ANGLE Metal, loadGltf + loadHdri + AgX) ---
        if "crucible-webgl2" in engines_to_run:
            pw_pkg = REPO_ROOT / "engines" / "playwright-canvas" / "package.json"
            crucible_pkg_dir = crucible_dir or (Path.home() / "AI" / "framebench_tools" / "node_modules" / "@codepawlhq" / "crucible")
            crucible_pkg_json = crucible_pkg_dir / "package.json"
            if not crucible_pkg_json.exists():
                raise FileNotFoundError(
                    f"Missing @codepawlhq/crucible package.json at {crucible_pkg_json} (pass --crucible-dir)."
                )
            crucible_ver = str(json.loads(crucible_pkg_json.read_text(encoding="utf-8")).get("version") or "").strip()
            if not crucible_ver:
                raise ValueError(f"Missing version in {crucible_pkg_json}")
            crucible_lock: str | None = None
            # Scoped package lives at <tools_root>/node_modules/@codepawlhq/crucible
            tools_root = crucible_pkg_dir.parent.parent.parent if crucible_pkg_dir.parent.parent.name == "node_modules" else crucible_pkg_dir.parent
            for lf in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock"):
                lp = tools_root / lf
                if lp.exists():
                    crucible_lock = sha256_file(lp)
                    break
            crucible_size_mb = _dir_size_mb(crucible_pkg_dir)
            crucible_runner = CRUCIBLE_SRC_DIR / "render_t3c_crucible.mjs"

            def _run_crucible(frames: int, tag: str) -> tuple[dict[str, Any], Path, Path, dict[str, Any] | None, list[str]]:
                odir = tmp / f"crucible_{tag}"
                cmd = ["node", str(crucible_runner), str(asset_dir), str(odir), str(frames), str(crucible_pkg_dir), str(pw_pkg)]
                res = run_timed_subprocess(cmd, timeout_s=300, env=env)
                mkv = tmp / f"crucible_{tag}.mkv"
                mp4 = tmp / f"crucible_{tag}.mp4"
                enc_res: dict[str, Any] | None = None
                extra_f: list[str] = []
                if res["returncode"] == 0 and not res["timed_out"]:
                    for line in (res.get("stdout") or "").splitlines():
                        if line.startswith("CRUCIBLE_META="):
                            try:
                                cm = json.loads(line.split("=", 1)[1])
                                extra_f.append(f"ship_parts={cm.get('shipPartCount')}")
                                extra_f.append(f"tris={cm.get('totalTriangles')}")
                            except Exception:
                                pass
                    try:
                        _png_seq_to_ffv1(odir, mkv, fps=fps, pattern="frame_%04d.png")
                        enc_res = encode_canonical_x264(mkv, mp4)
                    except subprocess.TimeoutExpired:
                        res["timed_out"] = True
                        res["returncode"] = 124
                        enc_res = None
                    except Exception:
                        res["returncode"] = 1
                        enc_res = None
                    else:
                        if enc_res.get("timed_out"):
                            res["timed_out"] = True
                            res["returncode"] = 124
                        elif enc_res["returncode"] != 0:
                            res["returncode"] = enc_res["returncode"] or 1
                return res, mkv, mp4, enc_res, extra_f

            _record_engine(
                engine_name="crucible",
                variant="glaze-webgl2-metal",
                subtrack="raster-realtime",
                version=crucible_ver,
                commit=None,
                release_date="2026-12-21T19:49:00Z",
                upstream_ref="https://github.com/codepawl/crucible",
                spdx="MIT",
                flags=[
                    "--use-gl=angle", "--use-angle=metal", "CrucibleRenderer",
                    "samples=4", "hdr=true", "exactFrames=true", "viewTransform=agx", "exposure=0.56",
                    "loadGltf", "loadHdri", "crf=18", "preset=medium", "bt709",
                ],
                build_s=0.0,
                quality_param_name="msaa_samples",
                quality_param_val=4.0,
                strip_slug="t3c_crucible_glaze_metal",
                run_fn=_run_crucible,
                lockfile_sha256=crucible_lock,
                install_size_mb=crucible_size_mb,
            )

    return written


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--blender-bin", default="/Applications/Blender.app/Contents/MacOS/Blender")
    ap.add_argument("--blend", type=Path, default=Path("/tmp/fb_t3c_assets/galleon_ocean_world.blend"))
    ap.add_argument("--threert-root", type=Path, default=Path.home() / "AI" / "tools" / "ThreeRT")
    ap.add_argument("--crucible-dir", type=Path, default=None)
    ap.add_argument("--asset-dir", type=Path, default=Path("/tmp/fb_t3c_threert"))
    ap.add_argument("--ref-cache-dir", type=Path, default=Path("/tmp/fb_t3c_threert/refs"))
    ap.add_argument(
        "--engines",
        nargs="+",
        default=["hybrid-balanced", "hybrid-ultra", "path-64spp", "path-4spp", "threejs-webgl2"],
        choices=["hybrid-balanced", "hybrid-ultra", "path-64spp", "path-4spp", "threejs-webgl2", "threejs-nanolize-pipe", "crucible-webgl2"],
    )
    ap.add_argument("--tier", default="tier-workstation-apple-silicon")
    ap.add_argument("--telemetry", default="bare_metal_sensors", choices=["cloud_canary", "bare_metal_sensors"])
    ap.add_argument("--round", dest="round_id", default="2026-R1")
    ap.add_argument("--strip-dir", type=Path, default=Path("/tmp/fb_strips"))
    ap.add_argument("--strip-base-url", default="https://assets.framebench.ai")
    ap.add_argument("--tenancy", default="local")
    ap.add_argument("--gpu-model", default="Apple M5 Ultra")
    ap.add_argument("--gpu-driver", default=None)
    ap.add_argument("--chrome-exe", default="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    ap.add_argument("--allow-dirty", action="store_true")
    args = ap.parse_args()
    run_t3c_threert_suite(
        blender_bin=args.blender_bin,
        blend_path=args.blend,
        threert_root=args.threert_root,
        asset_dir=args.asset_dir,
        ref_cache_dir=args.ref_cache_dir,
        engines_to_run=args.engines,
        tier_id=args.tier,
        telemetry_mode=args.telemetry,
        round_id=args.round_id,
        strip_dir=args.strip_dir,
        strip_base_url=args.strip_base_url,
        tenancy=args.tenancy,
        gpu_model=args.gpu_model,
        gpu_driver=args.gpu_driver,
        chrome_exe=args.chrome_exe,
        allow_dirty=args.allow_dirty,
        crucible_dir=args.crucible_dir,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
