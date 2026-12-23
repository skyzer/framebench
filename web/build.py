#!/usr/bin/env python3
"""Compile committed FrameBench results/**/*.json receipts into web/data.json."""
from __future__ import annotations

import json
import math
import re
import statistics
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


_EXPECTED_CONDC_PASS_NOTES = (
    "bwrap_unshare_net_nanolize_product_compare_rc=0 equal=True; oracle_failures=[]"
)


def _is_strict_int(val: object) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _wilson_95_ci(passed: int, total: int) -> tuple[float, float]:
    if total <= 0:
        return (0.0, 0.0)
    z = 1.959963984540054
    p = passed / total
    denom = 1.0 + z * z / total
    center = (p + z * z / (2.0 * total)) / denom
    half = (z * math.sqrt((p * (1.0 - p) + z * z / (4.0 * total)) / total)) / denom
    return (round(max(0.0, center - half), 4), round(min(1.0, center + half), 4))


def validate_track5_pilot_semantics(data: dict) -> list[str]:
    """Check semantic invariants on Track 5 pilot receipts so forged/failed rows cannot pass as ok."""
    errs: list[str] = []
    corpus = data.get("brief_corpus") or {}
    briefs = corpus.get("briefs") or []
    brief_ids = {b.get("brief_id") for b in briefs if isinstance(b.get("brief_id"), str)}
    if corpus.get("brief_count") != len(briefs):
        errs.append(f"brief_corpus.brief_count={corpus.get('brief_count')} != {len(briefs)}")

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
        if t.get("brief_id") not in brief_ids:
            errs.append(f"trial {tid} references unknown brief_id {t.get('brief_id')}")
        det = t.get("determinism_ssim")
        if t.get("passed_oracle"):
            if t.get("oracle_failures"):
                errs.append(f"trial {tid} passed_oracle=True has non-empty oracle_failures")
            if det is None or float(det) < 0.999:
                errs.append(f"trial {tid} passed_oracle=True has determinism_ssim={det} < 0.999")
        else:
            if not t.get("oracle_failures") and (det is None or float(det) >= 0.999):
                errs.append(f"trial {tid} passed_oracle=False requires non-empty oracle_failures or determinism_ssim < 0.999")

    for c in ab.get("conditions") or []:
        cid = c.get("condition_id")
        ct = [t for t in trials if t.get("condition_id") == cid]
        if len(ct) != c.get("trials_total"):
            errs.append(f"condition {cid} trials_total={c.get('trials_total')} != {len(ct)}")
        exp_pass = sum(1 for t in ct if t.get("passed_oracle"))
        if exp_pass != c.get("trials_passed"):
            errs.append(f"condition {cid} trials_passed={c.get('trials_passed')} != {exp_pass}")
        if ct:
            exp_lo, exp_hi = _wilson_95_ci(exp_pass, len(ct))
            ci = c.get("pass_rate_wilson_95")
            if not (isinstance(ci, list) and len(ci) == 2 and abs(float(ci[0]) - exp_lo) <= 0.002 and abs(float(ci[1]) - exp_hi) <= 0.002):
                errs.append(f"condition {cid} pass_rate_wilson_95={ci} != [{exp_lo}, {exp_hi}]")
            exp_wall = statistics.median(float(t["wall_s"]) for t in ct)
            if abs(float(c.get("median_wall_s", -1)) - exp_wall) > 0.01:
                errs.append(f"condition {cid} median_wall_s={c.get('median_wall_s')} != {exp_wall}")
            exp_src_tok = statistics.median(float(t["source_cl100k_tokens"]) for t in ct)
            if abs(float(c.get("median_source_cl100k_tokens", -1)) - exp_src_tok) > 0.1:
                errs.append(f"condition {cid} median_source_cl100k_tokens={c.get('median_source_cl100k_tokens')} != {exp_src_tok}")
            exp_ag_tok = statistics.median(
                float(
                    t["agent_input_tokens"]
                    + t["agent_output_tokens"]
                    + t["agent_cache_read_tokens"]
                    + t["agent_cache_create_tokens"]
                )
                for t in ct
            )
            if abs(float(c.get("median_agent_total_tokens", -1)) - exp_ag_tok) > 1.0:
                errs.append(f"condition {cid} median_agent_total_tokens={c.get('median_agent_total_tokens')} != {exp_ag_tok}")
            exp_usd = statistics.median(float(t["estimated_usd"]) for t in ct)
            if abs(float(c.get("median_usd", -1)) - exp_usd) > 0.001:
                errs.append(f"condition {cid} median_usd={c.get('median_usd')} != {exp_usd}")

    post = data.get("postprocess_c") or {}
    for r in post.get("runs") or []:
        src_id = r.get("source_trial_id")
        status = r.get("status")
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

        before_tok = r.get("before_cl100k_tokens")
        after_tok = r.get("after_cl100k_tokens")
        delta_pct = r.get("token_delta_pct")
        if _is_strict_int(before_tok) and before_tok > 0 and _is_strict_int(after_tok) and after_tok >= 0:
            exp_delta = round((after_tok - before_tok) / before_tok * 100.0, 2)
            if delta_pct is None or abs(float(delta_pct) - exp_delta) > 0.05:
                errs.append(f"postprocess_c {src_id} token_delta_pct={delta_pct} != {exp_delta}")
        elif after_tok is None and delta_pct is not None:
            errs.append(f"postprocess_c {src_id} token_delta_pct={delta_pct} must be null when after_cl100k_tokens is null")

        if status in ("ok", "unchanged"):
            if post.get("bwrap_isolated") is not True:
                errs.append(f"postprocess_c {src_id} {status} requires postprocess_c.bwrap_isolated=True")
            if post.get("acceptance_mode") != "bwrap_nanolize_product_compare_plus_strict_oracle":
                errs.append(f"postprocess_c {src_id} {status} requires canonical acceptance_mode")
            if r.get("independent_oracle_passed") is not True:
                errs.append(f"postprocess_c {src_id} {status} requires independent_oracle_passed=True")
            ssim = r.get("visual_ssim_vs_before")
            if ssim is None or float(ssim) < 0.999:
                errs.append(f"postprocess_c {src_id} {status} requires visual_ssim_vs_before >= 0.999 (got {ssim})")
            if r.get("audio_identical") is not True:
                errs.append(f"postprocess_c {src_id} {status} requires audio_identical=True")
            if not (_is_strict_int(before_tok) and before_tok > 0 and _is_strict_int(after_tok) and after_tok > 0):
                errs.append(f"postprocess_c {src_id} {status} requires positive integer before/after token counts")
            elif status == "ok" and after_tok >= before_tok:
                errs.append(f"postprocess_c {src_id} ok requires token reduction ({after_tok} < {before_tok})")
            elif status == "unchanged" and after_tok < before_tok:
                errs.append(f"postprocess_c {src_id} unchanged contradicts token reduction ({after_tok} < {before_tok})")
            after_sha = r.get("after_output_sha256")
            if not (isinstance(after_sha, str) and re.fullmatch(r"[a-f0-9]{64}", after_sha)):
                errs.append(f"postprocess_c {src_id} {status} requires valid 64-hex after_output_sha256")
            strip_sha = r.get("strip_sha256")
            if not (isinstance(strip_sha, str) and re.fullmatch(r"[a-f0-9]{64}", strip_sha)):
                errs.append(f"postprocess_c {src_id} {status} requires valid 64-hex strip_sha256")
            strip_url = r.get("strip_url")
            if not (isinstance(strip_url, str) and strip_url.startswith("https://")):
                errs.append(f"postprocess_c {src_id} {status} requires https strip_url")
            notes = str(r.get("notes") or "")
            if notes != _EXPECTED_CONDC_PASS_NOTES:
                errs.append(
                    f"postprocess_c {src_id} {status} notes must exactly match canonical verification record "
                    f"(got {notes!r})"
                )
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
