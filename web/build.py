#!/usr/bin/env python3
"""Compile committed FrameBench results/**/*.json receipts into web/data.json."""
from __future__ import annotations

import json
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
