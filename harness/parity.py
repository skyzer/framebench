"""Harness-owned media, visual, geometric, and determinism parity gates for FrameBench."""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator
import os

import numpy as np
from PIL import Image
from scipy.ndimage import uniform_filter
from scipy.spatial import cKDTree
from skimage.color import deltaE_ciede2000, rgb2lab
from skimage.metrics import structural_similarity as ssim


def _ssim_map_f32(im1: np.ndarray, im2: np.ndarray, data_range: float = 255.0) -> np.ndarray:
    """Fast GIL-releasing float32 Wang-2004 SSIM map (win_size=7, exact sample covariance)."""
    x = im1.astype(np.float32, copy=False)
    y = im2.astype(np.float32, copy=False)
    c1 = np.float32((0.01 * data_range) ** 2)
    c2 = np.float32((0.03 * data_range) ** 2)
    cov_norm = np.float32(49.0 / 48.0)

    ux = uniform_filter(x, size=7)
    uy = uniform_filter(y, size=7)
    uxx = uniform_filter(x * x, size=7)
    uyy = uniform_filter(y * y, size=7)
    uxy = uniform_filter(x * y, size=7)

    vx = np.maximum(cov_norm * (uxx - ux * ux), np.float32(0.0))
    vy = np.maximum(cov_norm * (uyy - uy * uy), np.float32(0.0))
    vxy = cov_norm * (uxy - ux * uy)

    num = (np.float32(2.0) * ux * uy + c1) * (np.float32(2.0) * vxy + c2)
    den = (ux * ux + uy * uy + c1) * (vx + vy + c2)
    return num / den


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def probe_media(path: Path) -> dict[str, Any]:
    """Extract container, video stream, and audio stream metadata via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_format",
        "-show_streams",
        "-print_format",
        "json",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(proc.stdout)
    v_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    a_stream = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
    if v_stream is None:
        raise ValueError(f"No video stream found in {path}")

    fps_raw = v_stream.get("avg_frame_rate") or v_stream.get("r_frame_rate") or "0/1"
    num, den = (int(x) for x in fps_raw.split("/")) if "/" in fps_raw else (int(fps_raw), 1)
    fps = num / den if den else 0.0

    nb_frames_str = v_stream.get("nb_frames")
    if nb_frames_str and str(nb_frames_str).isdigit():
        nb_frames = int(nb_frames_str)
    else:
        # Count packets deterministically when container omits nb_frames (e.g., MKV/FFV1)
        cnt_cmd = [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_packets",
            "-show_entries",
            "stream=nb_read_packets",
            "-of",
            "default=nw=1:nk=1",
            str(path),
        ]
        cnt = subprocess.run(cnt_cmd, capture_output=True, text=True, check=True).stdout.strip()
        nb_frames = int(cnt)

    return {
        "width": int(v_stream["width"]),
        "height": int(v_stream["height"]),
        "fps": round(fps, 4),
        "nb_frames": nb_frames,
        "pix_fmt": v_stream.get("pix_fmt"),
        "color_range": v_stream.get("color_range"),
        "color_space": v_stream.get("color_space"),
        "color_primaries": v_stream.get("color_primaries"),
        "color_transfer": v_stream.get("color_transfer"),
        "duration_s": float(data.get("format", {}).get("duration") or (nb_frames / fps if fps else 0.0)),
        "has_audio": a_stream is not None,
        "audio_sample_rate": int(a_stream["sample_rate"]) if a_stream and a_stream.get("sample_rate") else None,
        "bit_rate": int(data.get("format", {}).get("bit_rate") or 0),
    }


def measure_integrated_lufs(path: Path) -> tuple[float | None, float | None]:
    """Measure integrated loudness (LUFS) and true peak (dBTP) via FFmpeg loudnorm."""
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-i",
        str(path),
        "-af",
        "loudnorm=I=-14:TP=-1.0:LRA=11:print_format=json",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    stderr = proc.stderr
    start = stderr.rfind("{")
    end = stderr.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return None, None
    try:
        payload = json.loads(stderr[start : end + 1])
        i_val = float(payload["input_i"])
        tp_val = float(payload["input_tp"])
        return (None if math.isinf(i_val) else i_val), (None if math.isinf(tp_val) else tp_val)
    except Exception:
        return None, None


def iter_frames_rgb(path: Path, width: int, height: int) -> Iterator[np.ndarray]:
    """Stream decoded frames one by one as (H, W, 3) uint8 arrays with O(1) RAM."""
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-i",
        str(path),
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    frame_bytes = width * height * 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    closed_early = False
    try:
        while True:
            buf = proc.stdout.read(frame_bytes)
            if not buf:
                break
            if len(buf) != frame_bytes:
                raise ValueError(f"Decoded byte count mismatch for {path}")
            yield np.frombuffer(buf, dtype=np.uint8).reshape((height, width, 3))
    except GeneratorExit:
        closed_early = True
        raise
    finally:
        proc.stdout.close()
        if closed_early and proc.poll() is None:
            proc.terminate()
        _, err = proc.communicate()
        if not closed_early and proc.returncode not in (0, -13, -15):
            raise RuntimeError(f"FFmpeg decode failed for {path}: {err.decode('utf-8', errors='replace')}")


def decode_frames_rgb(path: Path, width: int, height: int) -> np.ndarray:
    """Decode every frame into uint8 (N, H, W, 3) RGB array deterministically."""
    frames = list(iter_frames_rgb(path, width, height))
    if not frames:
        return np.empty((0, height, width, 3), dtype=np.uint8)
    return np.stack(frames, axis=0)


def rgb_to_ycbcr_bt709(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Convert uint8 RGB image(s) to float32 BT.709 Y, Cb, Cr in [0, 255]."""
    r = rgb[..., 0].astype(np.float32)
    g = rgb[..., 1].astype(np.float32)
    b = rgb[..., 2].astype(np.float32)
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    cb = 128.0 - 0.114572 * r - 0.385428 * g + 0.5 * b
    cr = 128.0 + 0.5 * r - 0.454153 * g - 0.045847 * b
    return y, cb, cr


def downsample_2x(img: np.ndarray) -> np.ndarray:
    """Deterministic 2x box downscale on (H, W, C) uint8 array."""
    h, w, c = img.shape
    h2, w2 = (h // 2) * 2, (w // 2) * 2
    cropped = img[:h2, :w2].reshape(h2 // 2, 2, w2 // 2, 2, c)
    return cropped.mean(axis=(1, 3)).astype(np.uint8)


def select_frame_indices(total_frames: int, output_sha256: str, harness_nonce: bytes | None) -> list[int]:
    """Score 100% of frames when <= 600; otherwise draw >= 30 HMAC-seeded indices."""
    if total_frames <= 600:
        return list(range(total_frames))
    if harness_nonce is None:
        raise ValueError("harness_nonce is required when total_frames > 600")
    chosen: set[int] = set()
    counter = 0
    while len(chosen) < min(30, total_frames):
        digest = hmac.new(harness_nonce, f"{output_sha256}:{counter}".encode(), hashlib.sha256).digest()
        idx = int.from_bytes(digest[:4], "big") % total_frames
        chosen.add(idx)
        counter += 1
    return sorted(chosen)


def max_consecutive_identical_frames(frames: np.ndarray, mad_tol: float = 0.05) -> int:
    """Detect frozen or frame-doubled videos across 100% of frames."""
    if len(frames) <= 1:
        return len(frames)
    best = 1
    cur = 1
    for i in range(1, len(frames)):
        mad = float(np.abs(frames[i].astype(np.int16) - frames[i - 1].astype(np.int16)).mean())
        if mad <= mad_tol:
            cur += 1
            best = max(best, cur)
        else:
            cur = 1
    return best


def generate_audit_strip(video_path: Path, out_png: Path, cols: int = 4, rows: int = 3, tile_w: int = 320) -> str:
    """Harness-owned 4x3 visual audit contact sheet directly from the submitted output."""
    meta = probe_media(video_path)
    total = int(meta["nb_frames"])
    count = cols * rows
    indices = [min(total - 1, round(i * (total - 1) / max(count - 1, 1))) for i in range(count)]
    wanted = set(indices)
    sampled: dict[int, np.ndarray] = {}
    for f_idx, frame in enumerate(iter_frames_rgb(video_path, meta["width"], meta["height"])):
        if f_idx in wanted:
            sampled[f_idx] = frame.copy()
    tile_h = round(tile_w * meta["height"] / meta["width"])
    canvas = Image.new("RGB", (cols * tile_w, rows * tile_h), (12, 14, 18))
    for k, idx in enumerate(indices):
        if idx not in sampled:
            continue
        im = Image.fromarray(sampled[idx]).resize((tile_w, tile_h), Image.Resampling.LANCZOS)
        r, c = divmod(k, cols)
        canvas.paste(im, (c * tile_w, r * tile_h))
    out_png.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_png, "PNG", optimize=True)
    return sha256_file(out_png)


def _scale_box(box: list[int], scale: float = 0.5) -> tuple[int, int, int, int]:
    x0, y0, x1, y1 = box
    return int(x0 * scale), int(y0 * scale), int(x1 * scale), int(y1 * scale)


def compute_track1_metrics(
    candidate_path: Path,
    reference_path: Path,
    spec: dict[str, Any],
    harness_nonce: bytes | None = None,
    check_container_tags: bool = True,
) -> dict[str, Any]:
    """Compute full Track 1 parity metrics against a lossless non-ranked reference."""
    cand_meta = probe_media(candidate_path)
    ref_meta = probe_media(reference_path)
    out_sha = sha256_file(candidate_path)

    container_errors: list[str] = []
    exp_w, exp_h = int(spec["width"]), int(spec["height"])
    exp_fps = float(spec["fps"])
    if cand_meta["width"] != exp_w or cand_meta["height"] != exp_h:
        container_errors.append(f"resolution {cand_meta['width']}x{cand_meta['height']} != {exp_w}x{exp_h}")
    if cand_meta["nb_frames"] != ref_meta["nb_frames"]:
        container_errors.append(f"frame_count {cand_meta['nb_frames']} != {ref_meta['nb_frames']}")
    if abs(cand_meta["fps"] - exp_fps) > 0.05:
        container_errors.append(f"fps {cand_meta['fps']} != {exp_fps}")
    if check_container_tags:
        if cand_meta["pix_fmt"] != "yuv420p":
            container_errors.append(f"pix_fmt {cand_meta['pix_fmt']} != yuv420p")
        if cand_meta["color_range"] not in ("tv", "mpeg"):
            container_errors.append(f"color_range {cand_meta['color_range']} != tv")
        if cand_meta["color_space"] != "bt709" or cand_meta["color_primaries"] != "bt709" or cand_meta["color_transfer"] != "bt709":
            container_errors.append(
                f"color_tags ({cand_meta['color_space']}/{cand_meta['color_primaries']}/{cand_meta['color_transfer']}) != bt709"
            )
    if spec.get("require_audio", False):
        if not cand_meta["has_audio"]:
            container_errors.append("missing audio stream")
        else:
            exp_sr = int(spec.get("audio_sample_rate_hz", 48000))
            if cand_meta.get("audio_sample_rate") and int(cand_meta["audio_sample_rate"]) != exp_sr:
                container_errors.append(f"audio_sample_rate {cand_meta['audio_sample_rate']} != {exp_sr}")
            lufs, tp = measure_integrated_lufs(candidate_path)
            if lufs is None or abs(lufs - (-14.0)) > 1.0:
                container_errors.append(f"loudness {lufs} LUFS outside -14.0 +/- 1.0")
            if tp is not None and tp > -0.5:
                container_errors.append(f"true_peak {tp} dBTP > -0.5")

    if cand_meta["width"] != ref_meta["width"] or cand_meta["height"] != ref_meta["height"]:
        return {
            "passed": False,
            "container_errors": container_errors,
            "frame_coverage": f"0_of_{ref_meta['nb_frames']}",
            "max_dup_run": 0,
            "raw_metrics": {},
            "metrics": [],
            "output_sha256": out_sha,
        }

    max_static = int(spec.get("max_static_run", 3))
    n_common = min(int(cand_meta["nb_frames"]), int(ref_meta["nb_frames"]))
    indices = select_frame_indices(n_common, out_sha, harness_nonce)
    wanted = set(indices)
    text_boxes = [_scale_box(b, 0.5) for b in spec.get("text_roi_boxes", [])]
    accent_boxes = [_scale_box(b, 0.5) for b in spec.get("accent_roi_boxes", [])]

    def _score_pair(pair: tuple[np.ndarray, np.ndarray]) -> tuple[float, float | None, float, float | None]:
        c_small, r_small = pair
        cy, ccb, ccr = rgb_to_ycbcr_bt709(c_small)
        ry, rcb, rcr = rgb_to_ycbcr_bt709(r_small)

        ssim_map = _ssim_map_f32(ry, cy, data_range=255.0)
        h2, w2 = ry.shape
        text_mask = np.zeros((h2, w2), dtype=bool)
        for x0, y0, x1, y1 in text_boxes:
            text_mask[max(0, y0) : min(h2, y1), max(0, x0) : min(w2, x1)] = True

        non_text_mask = ~text_mask
        nt_val = float(ssim_map[non_text_mask].mean()) if non_text_mask.any() else float(ssim_map.mean())

        t_val: float | None = None
        if text_boxes:
            box_scores = []
            for x0, y0, x1, y1 in text_boxes:
                patch = ssim_map[max(0, y0) : min(h2, y1), max(0, x0) : min(w2, x1)]
                if patch.size > 0:
                    box_scores.append(float(patch.mean()))
            if box_scores:
                t_val = float(min(box_scores))

        cb_map = _ssim_map_f32(rcb, ccb, data_range=255.0)
        cr_map = _ssim_map_f32(rcr, ccr, data_range=255.0)
        chroma_mag = np.hypot(rcb - 128.0, rcr - 128.0)
        chroma_mask = chroma_mag > 6.0
        if chroma_mask.any():
            ch_val = float(0.5 * (cb_map[chroma_mask].mean() + cr_map[chroma_mask].mean()))
        else:
            ch_val = float(0.5 * (cb_map.mean() + cr_map.mean()))

        de_val: float | None = None
        if accent_boxes:
            de_vals = []
            for x0, y0, x1, y1 in accent_boxes:
                c_patch = c_small[max(0, y0) : min(h2, y1), max(0, x0) : min(w2, x1)]
                r_patch = r_small[max(0, y0) : min(h2, y1), max(0, x0) : min(w2, x1)]
                if c_patch.size == 0:
                    continue
                # Fast exact pre-filter: pixels with RGB channel spread <= 10 always have C*_ab < 10 < 20
                spread = r_patch.max(axis=-1).astype(np.int16) - r_patch.min(axis=-1).astype(np.int16)
                cand_mask = spread > 10
                if cand_mask.any():
                    r_lab = rgb2lab(r_patch[cand_mask].reshape(-1, 1, 3) / 255.0).reshape(-1, 3)
                    c_lab = rgb2lab(c_patch[cand_mask].reshape(-1, 1, 3) / 255.0).reshape(-1, 3)
                    r_chroma = np.hypot(r_lab[:, 1], r_lab[:, 2])
                    fg = r_chroma > 20.0
                    if fg.any():
                        de_vals.append(float(np.mean(deltaE_ciede2000(r_lab[fg], c_lab[fg]))))
                        continue
                r_lab_full = rgb2lab(r_patch / 255.0)
                c_lab_full = rgb2lab(c_patch / 255.0)
                de_vals.append(float(np.mean(deltaE_ciede2000(r_lab_full, c_lab_full))))
            if de_vals:
                de_val = float(np.mean(de_vals))
        return nt_val, t_val, ch_val, de_val

    non_text_luma_scores: list[float] = []
    text_luma_scores: list[float] = []
    chroma_scores: list[float] = []
    delta_e_scores: list[float] = []

    dup_run = 1 if n_common > 0 else 0
    cur_dup = 1
    prev_cand: np.ndarray | None = None
    batch: list[tuple[np.ndarray, np.ndarray]] = []
    workers = min(8, max(2, os.cpu_count() or 2))

    def _flush_batch(pool: ThreadPoolExecutor) -> None:
        if not batch:
            return
        for nt_val, t_val, ch_val, de_val in pool.map(_score_pair, batch):
            non_text_luma_scores.append(nt_val)
            if t_val is not None:
                text_luma_scores.append(t_val)
            chroma_scores.append(ch_val)
            if de_val is not None:
                delta_e_scores.append(de_val)
        batch.clear()

    from itertools import zip_longest

    decoded_pairs = 0
    scored_count = 0
    stream_mismatch = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        cand_iter = iter_frames_rgb(candidate_path, cand_meta["width"], cand_meta["height"])
        ref_iter = iter_frames_rgb(reference_path, ref_meta["width"], ref_meta["height"])
        for idx, (c_fr, r_fr) in enumerate(zip_longest(cand_iter, ref_iter)):
            if c_fr is None or r_fr is None:
                stream_mismatch = True
                break
            decoded_pairs += 1
            if prev_cand is not None:
                mad = float(np.abs(c_fr.astype(np.int16) - prev_cand.astype(np.int16)).mean())
                if mad <= 0.05:
                    cur_dup += 1
                    if cur_dup > dup_run:
                        dup_run = cur_dup
                else:
                    cur_dup = 1
            prev_cand = c_fr.copy()
            if idx in wanted:
                scored_count += 1
                batch.append((downsample_2x(c_fr), downsample_2x(r_fr)))
                if len(batch) >= workers * 2:
                    _flush_batch(pool)
        _flush_batch(pool)

    if stream_mismatch or decoded_pairs != n_common or scored_count != len(indices) or len(non_text_luma_scores) != len(indices):
        container_errors.append(
            f"decoder_incomplete: decoded={decoded_pairs}/{n_common} scored={len(non_text_luma_scores)}/{len(indices)} mismatch={stream_mismatch}"
        )

    raw = {
        "luma_ssim_non_text_median": round(float(np.median(non_text_luma_scores)) if non_text_luma_scores else 0.0, 5),
        "luma_ssim_non_text_min": round(float(np.min(non_text_luma_scores)) if non_text_luma_scores else 0.0, 5),
        "luma_ssim_text_roi_median": round(float(np.median(text_luma_scores)) if text_luma_scores else (1.0 if not text_boxes else 0.0), 5),
        "luma_ssim_text_roi_min": round(float(np.min(text_luma_scores)) if text_luma_scores else (1.0 if not text_boxes else 0.0), 5),
        "chroma_ssim_non_text_median": round(float(np.median(chroma_scores)) if chroma_scores else 0.0, 5),
        "accent_delta_e2000_median": round(float(np.median(delta_e_scores)) if delta_e_scores else (0.0 if not accent_boxes else 100.0), 4),
    }

    thresholds = spec.get("thresholds", {})
    metric_rows = []
    all_ok = (len(container_errors) == 0) and (dup_run <= max_static)
    for m_name, val in raw.items():
        if m_name not in thresholds:
            continue
        t = float(thresholds[m_name])
        passed = (val <= t) if "delta_e" in m_name else (val >= t)
        if not passed:
            all_ok = False
        metric_rows.append({"name": m_name, "value": val, "threshold": t, "passed": passed})

    scored_actual = len(non_text_luma_scores)
    if stream_mismatch or decoded_pairs != n_common or scored_count != len(indices) or scored_actual != len(indices):
        cov_label = f"incomplete_{scored_actual}_of_{n_common}"
    elif scored_actual == n_common:
        cov_label = f"all_{scored_actual}_frames"
    else:
        cov_label = f"hmac_{scored_actual}_of_{n_common}"

    return {
        "passed": all_ok,
        "container_errors": container_errors,
        "frame_coverage": cov_label,
        "max_dup_run": dup_run,
        "max_dup_passed": dup_run <= max_static,
        "raw_metrics": raw,
        "metrics": metric_rows,
        "output_sha256": out_sha,
    }


def compute_video_determinism(run_a: Path, run_b: Path, threshold: float = 0.999) -> dict[str, Any]:
    """Compare two identical runs frame-by-frame to verify deterministic rendering."""
    ma = probe_media(run_a)
    mb = probe_media(run_b)
    if ma["width"] != mb["width"] or ma["height"] != mb["height"] or ma["nb_frames"] != mb["nb_frames"]:
        return {"metric": "ssim", "value": 0.0, "threshold": threshold, "passed": False}

    def _pair_ssim(pair: tuple[np.ndarray, np.ndarray]) -> float:
        ya, _, _ = rgb_to_ycbcr_bt709(pair[0])
        yb, _, _ = rgb_to_ycbcr_bt709(pair[1])
        smap = _ssim_map_f32(ya, yb, data_range=255.0)
        return float(smap[3:-3, 3:-3].mean())

    from itertools import zip_longest

    scores: list[float] = []
    batch: list[tuple[np.ndarray, np.ndarray]] = []
    workers = min(8, max(2, os.cpu_count() or 2))
    stream_mismatch = False
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for fa, fb in zip_longest(
            iter_frames_rgb(run_a, ma["width"], ma["height"]),
            iter_frames_rgb(run_b, mb["width"], mb["height"]),
        ):
            if fa is None or fb is None:
                stream_mismatch = True
                break
            batch.append((downsample_2x(fa), downsample_2x(fb)))
            if len(batch) >= workers * 2:
                scores.extend(pool.map(_pair_ssim, batch))
                batch.clear()
        if batch:
            scores.extend(pool.map(_pair_ssim, batch))
    expected_n = int(ma["nb_frames"])
    if stream_mismatch or expected_n <= 0 or len(scores) != expected_n:
        return {"metric": "ssim", "value": 0.0, "threshold": threshold, "passed": False}
    min_s = round(float(np.min(scores)), 5)
    return {"metric": "ssim", "value": min_s, "threshold": threshold, "passed": min_s >= threshold}


def compute_track2_cad_parity(
    candidate_glb: Path,
    reference_glb: Path,
    max_hausdorff_diag_pct: float = 0.1,
    area_tol_pct: float = 1.0,
    vol_tol_pct: float = 1.0,
    sample_points: int = 8000,
) -> dict[str, Any]:
    """Track 2 geometric parity: watertightness, genus, area/volume, Chamfer & 99p Hausdorff."""
    import trimesh

    def _load_mesh(p: Path) -> trimesh.Trimesh:
        loaded = trimesh.load(str(p), force="mesh")
        mesh = trimesh.util.concatenate(tuple(loaded.dump())) if isinstance(loaded, trimesh.Scene) else loaded
        # Weld glTF crease-split vertices (sharp normals split vertices at export) before topology checks
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        return mesh

    cand = _load_mesh(candidate_glb)
    ref = _load_mesh(reference_glb)

    bbox_diag = float(np.linalg.norm(ref.bounding_box.extents))
    pts_c, _ = trimesh.sample.sample_surface(cand, sample_points, seed=42)
    pts_r, _ = trimesh.sample.sample_surface(ref, sample_points, seed=42)

    # Exact point-to-surface distances (eliminates point-cloud sampling spacing bias)
    _, d_c2r, _ = trimesh.proximity.closest_point(ref, pts_c)
    _, d_r2c, _ = trimesh.proximity.closest_point(cand, pts_r)
    chamfer_pct = float(0.5 * (d_c2r.mean() + d_r2c.mean()) / max(bbox_diag, 1e-9) * 100.0)
    hausdorff99_pct = float(max(np.percentile(d_c2r, 99), np.percentile(d_r2c, 99)) / max(bbox_diag, 1e-9) * 100.0)

    area_err_pct = abs(float(cand.area) - float(ref.area)) / max(abs(float(ref.area)), 1e-9) * 100.0
    vol_err_pct = abs(float(cand.volume) - float(ref.volume)) / max(abs(float(ref.volume)), 1e-9) * 100.0
    cand_cc = len(cand.split(only_watertight=False))
    ref_cc = len(ref.split(only_watertight=False))
    cand_euler = int(cand.euler_number)
    ref_euler = int(ref.euler_number)
    watertight = bool(cand.is_watertight)

    checks = [
        {"name": "hausdorff99_diag_pct", "value": round(hausdorff99_pct, 8), "threshold": max_hausdorff_diag_pct, "passed": hausdorff99_pct <= max_hausdorff_diag_pct},
        {"name": "chamfer_diag_pct", "value": round(chamfer_pct, 8), "threshold": max_hausdorff_diag_pct, "passed": chamfer_pct <= max_hausdorff_diag_pct},
        {"name": "surface_area_err_pct", "value": round(area_err_pct, 6), "threshold": area_tol_pct, "passed": area_err_pct <= area_tol_pct},
        {"name": "volume_err_pct", "value": round(vol_err_pct, 6), "threshold": vol_tol_pct, "passed": vol_err_pct <= vol_tol_pct},
    ]
    passed = watertight and (cand_cc == ref_cc) and (cand_euler == ref_euler) and all(c["passed"] for c in checks)
    return {
        "passed": passed,
        "watertight": watertight,
        "connected_components": cand_cc,
        "ref_connected_components": ref_cc,
        "euler_number": cand_euler,
        "ref_euler_number": ref_euler,
        "raw_chamfer_diag_pct": chamfer_pct,
        "raw_hausdorff99_diag_pct": hausdorff99_pct,
        "raw_volume_err_pct": vol_err_pct,
        "metrics": checks,
        "output_sha256": sha256_file(candidate_glb),
    }


@dataclass
class CalibrationOutcome:
    passed: bool
    thresholds: dict[str, float]
    report: dict[str, Any]


def calibrate_thresholds(
    honest_raw_list: list[dict[str, float]],
    cheat_fixtures: list[dict[str, Any]],
) -> CalibrationOutcome:
    """Pre-registered calibration rule (SSIM >= 0.04 gap; DeltaE2000 >= 3.0 inverted gap)."""
    if len(honest_raw_list) < 2:
        raise ValueError("Calibration requires at least 2 independent honest reference implementations.")

    metric_names = [
        "luma_ssim_non_text_median",
        "luma_ssim_non_text_min",
        "luma_ssim_text_roi_median",
        "luma_ssim_text_roi_min",
        "chroma_ssim_non_text_median",
        "accent_delta_e2000_median",
    ]
    thresholds: dict[str, float] = {}
    report: dict[str, Any] = {}
    ok = True

    for metric in metric_names:
        primary_cheats = [c for c in cheat_fixtures if c["primary_gate"] == metric]
        if not primary_cheats:
            ok = False
            report[metric] = {"passed": False, "error": "no primary-mapped cheat fixture"}
            continue

        honest_vals = [float(h[metric]) for h in honest_raw_list]
        cheat_vals = [float(c["raw_metrics"][metric]) for c in primary_cheats]

        if "delta_e" in metric:
            # Lower-is-better [0..100]: gap >= 3.0, band [max(honest) + 1.0, min(cheat) - 1.0]
            h_worst = max(honest_vals)
            c_best = min(cheat_vals)
            gap = c_best - h_worst
            lo = h_worst + 1.0
            hi = c_best - 1.0
            met_ok = (gap >= 3.0) and (hi >= lo)
            frozen = round(0.5 * (lo + hi), 4)
            thresholds[metric] = frozen
            report[metric] = {
                "direction": "lower_is_better",
                "honest_max": h_worst,
                "cheat_min": c_best,
                "gap": round(gap, 4),
                "min_required_gap": 3.0,
                "band": [round(lo, 4), round(hi, 4)],
                "frozen_threshold": frozen,
                "passed": met_ok,
            }
        else:
            # SSIM-family [0..1], higher-is-better: gap >= 0.04, band [max(cheat) + 0.02, min(honest) - 0.015]
            h_worst = min(honest_vals)
            c_best = max(cheat_vals)
            gap = h_worst - c_best
            lo = c_best + 0.02
            hi = h_worst - 0.015
            met_ok = (gap >= 0.04) and (hi >= lo)
            frozen = round(0.5 * (lo + hi), 5)
            thresholds[metric] = frozen
            report[metric] = {
                "direction": "higher_is_better",
                "honest_min": h_worst,
                "cheat_max": c_best,
                "gap": round(gap, 5),
                "min_required_gap": 0.04,
                "band": [round(lo, 5), round(hi, 5)],
                "frozen_threshold": frozen,
                "passed": met_ok,
            }
        if not met_ok:
            ok = False

    # Verify discrete primary gates (dup scan & container/range tag gates)
    for c in cheat_fixtures:
        pg = c["primary_gate"]
        if pg == "max_dup_run":
            caught = not c["parity_eval"]["max_dup_passed"]
            report[f"discrete:{c['name']}"] = {"primary_gate": pg, "caught": caught}
            if not caught:
                ok = False
        elif pg == "container_tags":
            caught = len(c["parity_eval"]["container_errors"]) > 0
            report[f"discrete:{c['name']}"] = {"primary_gate": pg, "caught": caught}
            if not caught:
                ok = False

    return CalibrationOutcome(passed=ok, thresholds=thresholds, report=report)
