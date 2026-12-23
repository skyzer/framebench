#!/usr/bin/env python3
"""Compile committed FrameBench results/**/*.json receipts into web/data.json."""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import jsonschema

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from harness.runner import validate_semantic_invariants

RESULTS_ROOT = REPO_ROOT / "results"
PILOTS_ROOT = REPO_ROOT / "pilots"
SCHEMA_PATH = REPO_ROOT / "harness" / "schema" / "result.v1.json"
TRACK5_PILOT_SCHEMA_PATH = REPO_ROOT / "harness" / "schema" / "track5_pilot.v1.json"
OUT_JSON = REPO_ROOT / "web" / "data.json"


def validate_track5_pilot_semantics(data: dict) -> list[str]:
    """Check semantic invariants on Track 5 pilot receipts so forged/failed rows cannot pass as ok."""
    errs: list[str] = []
    ab = data.get("authoring_ab") or {}
    trials = ab.get("trials") or []
    trials_by_id: dict[str, dict] = {}
    for t in trials:
        tid = t.get("trial_id")
        if isinstance(tid, str):
            if tid in trials_by_id:
                errs.append(f"duplicate trial_id {tid}")
            else:
                trials_by_id[tid] = t
        if t.get("passed_oracle"):
            if t.get("oracle_failures"):
                errs.append(f"trial {tid} passed_oracle=True has non-empty oracle_failures")
            det = t.get("determinism_ssim")
            if det is None or float(det) < 0.999:
                errs.append(f"trial {tid} passed_oracle=True has determinism_ssim={det} < 0.999")
    for c in ab.get("conditions") or []:
        cid = c.get("condition_id")
        ct = [t for t in trials if t.get("condition_id") == cid]
        if len(ct) != c.get("trials_total"):
            errs.append(f"condition {cid} trials_total={c.get('trials_total')} != {len(ct)}")
        exp_pass = sum(1 for t in ct if t.get("passed_oracle"))
        if exp_pass != c.get("trials_passed"):
            errs.append(f"condition {cid} trials_passed={c.get('trials_passed')} != {exp_pass}")
    post = data.get("postprocess_c") or {}
    for r in post.get("runs") or []:
        src_id = r.get("source_trial_id")
        src = trials_by_id.get(src_id)
        if src is None:
            errs.append(f"postprocess_c {src_id} references unknown source_trial_id")
        else:
            if src.get("passed_oracle") is not True:
                errs.append(f"postprocess_c {src_id} requires passing source trial (passed_oracle=True)")
            if src.get("brief_id") != r.get("brief_id"):
                errs.append(f"postprocess_c {src_id} brief_id={r.get('brief_id')} != source trial brief_id={src.get('brief_id')}")
            if src.get("source_cl100k_tokens") != r.get("before_cl100k_tokens"):
                errs.append(
                    f"postprocess_c {src_id} before_cl100k_tokens={r.get('before_cl100k_tokens')} "
                    f"!= source trial {src.get('source_cl100k_tokens')}"
                )
        if r.get("status") in ("ok", "unchanged"):
            if post.get("bwrap_isolated") is not True:
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires postprocess_c.bwrap_isolated=True")
            if r.get("independent_oracle_passed") is not True:
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires independent_oracle_passed=True")
            ssim = r.get("visual_ssim_vs_before")
            if ssim is None or float(ssim) < 0.999:
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires visual_ssim_vs_before >= 0.999 (got {ssim})")
            if r.get("audio_identical") is not True:
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires audio_identical=True")
            if r.get("status") == "ok":
                if r.get("after_cl100k_tokens") is None or int(r["after_cl100k_tokens"]) >= int(r["before_cl100k_tokens"]):
                    errs.append(f"postprocess_c {src_id} ok requires token reduction")
                else:
                    exp_delta = round(
                        (int(r["after_cl100k_tokens"]) - int(r["before_cl100k_tokens"]))
                        / max(int(r["before_cl100k_tokens"]), 1)
                        * 100.0,
                        2,
                    )
                    if r.get("token_delta_pct") is None or abs(float(r["token_delta_pct"]) - exp_delta) > 0.05:
                        errs.append(f"postprocess_c {src_id} token_delta_pct={r.get('token_delta_pct')} != {exp_delta}")
            after_sha = r.get("after_output_sha256")
            if not (isinstance(after_sha, str) and re.fullmatch(r"[a-f0-9]{64}", after_sha)):
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires valid 64-hex after_output_sha256")
            notes = str(r.get("notes") or "")
            if not re.search(r"\bbwrap_unshare_net_nanolize_product_compare_rc=0\b", notes):
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires bwrap_unshare_net_nanolize_product_compare_rc=0 in notes")
            if not re.search(r"\bequal=True\b", notes):
                errs.append(f"postprocess_c {src_id} {r.get('status')} requires affirmative equal=True in notes")
            if re.search(r"\b(equal=False|verdict=False)\b", notes):
                errs.append(f"postprocess_c {src_id} {r.get('status')} contradicts failing compare verdict in notes")
            if "oracle_failures=" in notes and "oracle_failures=[]" not in notes:
                errs.append(f"postprocess_c {src_id} {r.get('status')} contradicts non-empty oracle_failures in notes")
    return errs


def _load_track5_pilot(target_round: str) -> dict | None:
    pilot_dir = PILOTS_ROOT / target_round / "track5"
    if not pilot_dir.exists():
        return None
    files = sorted(p for p in pilot_dir.glob("*.json") if not p.name.startswith("."))
    if not files:
        return None
    schema = json.loads(TRACK5_PILOT_SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    # Validate every committed pilot artifact; surface the latest by filename.
    latest: dict | None = None
    for p in files:
        data = json.loads(p.read_text(encoding="utf-8"))
        validator.validate(data)
        sem_errs = validate_track5_pilot_semantics(data)
        if sem_errs:
            raise ValueError(f"Track 5 pilot {p.relative_to(REPO_ROOT)} failed semantic validation: {'; '.join(sem_errs)}")
        data = dict(data)
        data["path"] = str(p.relative_to(REPO_ROOT))
        latest = data
    return latest


def build_web_data() -> dict:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = jsonschema.Draft202012Validator(schema)
    entries = []
    for path in sorted(RESULTS_ROOT.rglob("*.json")):
        if path.name.startswith("."):
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        validator.validate(data)
        sem_errs = validate_semantic_invariants(data)
        if sem_errs:
            raise ValueError(f"Receipt {path.relative_to(REPO_ROOT)} failed semantic validation: {'; '.join(sem_errs)}")
        entries.append(
            {
                "path": str(path.relative_to(REPO_ROOT)),
                "round_id": data["round_id"],
                "publication_state": data["publication_state"],
                "spec_id": data["spec_id"],
                "spec_subtrack": data["spec_subtrack"],
                "spec_version": data["spec_version"],
                "harness_version": data["harness_version"],
                "harness_commit": data["harness_commit"],
                "engine": data["engine"],
                "run": data["run"],
                "timings": data["timings"],
                "resources": data["resources"],
                "parity": data["parity"],
                "track_ext": data["track_ext"],
                "outcome": data["outcome"],
            }
        )
    target_round = "2026-R1"
    official_entries = [
        e for e in entries
        if e["round_id"] == target_round
        and e["publication_state"] == "published"
        and e["run"].get("provenance") == "maintainer-run"
    ]
    draft_entries = [
        e for e in entries
        if e["round_id"] == target_round
        and e["publication_state"] == "draft"
        and e["run"].get("provenance") == "maintainer-run"
    ]
    community_entries = [
        e for e in entries
        if e["round_id"] == target_round
        and e["publication_state"] in ("published", "draft")
        and e["run"].get("provenance") != "maintainer-run"
    ]
    disputed_entries = [e for e in entries if e["publication_state"] == "disputed"]
    track5_pilot = _load_track5_pilot(target_round)
    payload = {
        "schema_version": "1.0",
        "round_id": target_round,
        "publication_mode": "official" if official_entries else "vendor_review_draft",
        "official_count": len(official_entries),
        "draft_count": len(draft_entries),
        "community_count": len(community_entries),
        "disputed_count": len(disputed_entries),
        "total_results": len(entries),
        "official_results": official_entries,
        "draft_results": draft_entries,
        "community_results": community_entries,
        "results": entries,
        "track5_pilot": track5_pilot,
    }
    OUT_JSON.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return payload


if __name__ == "__main__":
    res = build_web_data()
    print(f"Compiled {res['total_results']} result receipt(s) -> {OUT_JSON}")
