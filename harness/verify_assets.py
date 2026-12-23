#!/usr/bin/env python3
"""Verify local specs/*/assets.sha256 manifests and live remote R2 audit strip availability + SHA-256."""
from __future__ import annotations

import hashlib
import io
import json
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image

REPO_ROOT = Path(__file__).resolve().parents[1]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_spec_manifests(verify_external_content: bool = True) -> list[str]:
    errors: list[str] = []
    manifests = sorted((REPO_ROOT / "specs").glob("*/assets.sha256"))
    if len(manifests) < 6:
        errors.append(f"Expected >=6 specs/*/assets.sha256 manifests, found {len(manifests)}")
    for mf in manifests:
        pending_ext_url: str | None = None
        for raw_line in mf.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith("# external:"):
                pending_ext_url = line.split(":", 1)[1].strip()
                continue
            if line.startswith("#"):
                continue
            expected_sha, rel_name = line.split(None, 1)
            if pending_ext_url is not None:
                url = pending_ext_url
                pending_ext_url = None
                method = "GET" if verify_external_content else "HEAD"
                req = urllib.request.Request(url, method=method, headers={"User-Agent": "FrameBench-Verify/0.3"})
                try:
                    with urllib.request.urlopen(req, timeout=180) as resp:
                        if resp.status != 200:
                            errors.append(f"{mf.relative_to(REPO_ROOT)}: {url} HTTP {resp.status}")
                        elif verify_external_content:
                            h = hashlib.sha256()
                            while True:
                                chunk = resp.read(1 << 20)
                                if not chunk:
                                    break
                                h.update(chunk)
                            actual = h.hexdigest()
                            if actual != expected_sha:
                                errors.append(f"{mf.relative_to(REPO_ROOT)}: remote SHA mismatch on {url}: {actual} != {expected_sha}")
                except Exception as exc:
                    errors.append(f"{mf.relative_to(REPO_ROOT)}: {url} error: {exc}")
            else:
                target = mf.parent / rel_name
                if not target.exists():
                    errors.append(f"{mf.relative_to(REPO_ROOT)}: missing {rel_name}")
                else:
                    actual = sha256_file(target)
                    if actual != expected_sha:
                        errors.append(f"{mf.relative_to(REPO_ROOT)}: SHA mismatch on {rel_name}: {actual} != {expected_sha}")
    return errors


def _check_one_strip(item: tuple[str, str, str]) -> str | None:
    path_label, url, expected_sha = item
    req = urllib.request.Request(url, headers={"User-Agent": "FrameBench-Verify/0.2"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            if resp.status != 200:
                return f"{path_label}: HTTP {resp.status} for {url}"
            data = resp.read()
    except Exception as exc:
        return f"{path_label}: fetch error for {url}: {exc}"
    actual_sha = sha256_bytes(data)
    if expected_sha and actual_sha != expected_sha:
        return f"{path_label}: SHA mismatch for {url}: remote={actual_sha[:12]} expected={expected_sha[:12]}"
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.verify()
        with Image.open(io.BytesIO(data)) as im2:
            w, h = im2.size
            if w < 640 or h < 360:
                return f"{path_label}: unexpected PNG dimensions {w}x{h} for {url}"
    except Exception as exc:
        return f"{path_label}: invalid PNG for {url}: {exc}"
    return None


def verify_remote_strips() -> tuple[int, list[str]]:
    data = json.loads((REPO_ROOT / "web" / "data.json").read_text(encoding="utf-8"))
    results = data.get("results", [])
    tasks: list[tuple[str, str, str]] = []
    errors: list[str] = []
    for r in results:
        p = r.get("parity", {})
        url = p.get("strip_url")
        sha = p.get("strip_sha256")
        if url:
            if not sha:
                errors.append(f"{r['path']}: missing strip_sha256 for {url}")
            else:
                tasks.append((r["path"], url, sha))
        elif r.get("outcome", {}).get("status") not in ("dnf", "timeout"):
            errors.append(f"{r['path']}: missing strip_url on non-crash receipt")

    # Verify Track 5 unranked pilot audit strips when present (strictly isolated from deterministic results)
    t5 = data.get("track5_pilot")
    if isinstance(t5, dict):
        for tr in t5.get("authoring_ab", {}).get("trials", []):
            url, sha = tr.get("strip_url"), tr.get("strip_sha256")
            if url:
                if not sha:
                    errors.append(f"track5_pilot/{tr.get('trial_id')}: missing strip_sha256 for {url}")
                else:
                    tasks.append((f"track5_pilot/{tr.get('trial_id')}", url, sha))
            elif tr.get("passed_oracle"):
                errors.append(f"track5_pilot/{tr.get('trial_id')}: missing strip_url on passing pilot trial")
        for pr in t5.get("postprocess_c", {}).get("runs", []):
            url, sha = pr.get("strip_url"), pr.get("strip_sha256")
            if url:
                if not sha:
                    errors.append(f"track5_pilot/post/{pr.get('source_trial_id')}: missing strip_sha256 for {url}")
                else:
                    tasks.append((f"track5_pilot/post/{pr.get('source_trial_id')}", url, sha))

    with ThreadPoolExecutor(max_workers=8) as pool:
        for err in pool.map(_check_one_strip, tasks):
            if err:
                errors.append(err)
    return len(tasks), errors


def main() -> int:
    head_only = "--head-only" in sys.argv[1:]
    m_errs = verify_spec_manifests(verify_external_content=not head_only)
    n_strips, s_errs = verify_remote_strips()
    print(f"Manifests checked: {len(list((REPO_ROOT / 'specs').glob('*/assets.sha256')))} (errors={len(m_errs)})")
    print(f"Remote R2 strips verified: {n_strips} (errors={len(s_errs)})")
    for e in m_errs + s_errs:
        print(f"  ERROR: {e}")
    return 0 if not (m_errs or s_errs) else 1


if __name__ == "__main__":
    raise SystemExit(main())
