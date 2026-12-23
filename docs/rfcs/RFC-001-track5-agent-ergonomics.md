# RFC-001: Track 5 — Agent Authoring & Iteration Ergonomics

- **Status:** Draft RFC (14-day public comment period before Milestone 4 implementation)
- **Scope:** Measure end-to-end AI coding-agent ergonomics when authoring and iterating deterministic scenes across FrameBench engines.

## Motivation

Tracks 1–4 measure deterministic engine execution speed, parity, and resource footprint given an expert-written adapter. However, autonomous coding agents (Claude, Codex, Gemini, Grok, and open-weight coding models) experience large practical differences across DSLs, Rust crates, React frameworks, and Python `bpy` scripts: compile-error rates, debug iteration loops, and hallucinated APIs dominate real wall-clock productivity.

## Anti-Contamination & Statistical Requirements

1. **Zero answer-key leakage:** Public `engines/` adapters in this repository cannot be used as prompts because LLMs can retrieve or memorize them. Track 5 uses a **held-out procedural scene generator** whose per-round geometry, palette, data series, and layout constraints are generated from a secret seed only at evaluation time.
2. **Statistical power (`N >= 20`):** Each `(model_id, agent_harness, engine)` cell executes **`N >= 20` independent trials** across distinct held-out scene variants and reports **95% Wilson score confidence intervals** for 1-shot parity-passing completion rate.
3. **Frozen offline environment:** All agent trials run with **live web search disabled**, supplied with a pinned, SHA-256-hashed offline documentation snapshot of identical token budget for each engine.
4. **Pinned harness & cost transparency:** Every run records exact `model_id`, `agent_harness_version`, temperature/sampling config, total input/output/cached tokens, total wall-clock seconds (agent thinking + compile + render + harness audit strip), and total USD API cost.
5. **No golfable LOC rankings:** Lines of code and raw token counts are reported purely as descriptive telemetry, never as a primary ranking metric. Primary ranking is `(parity_pass_rate_wilson_lb, median_total_time_to_pass_s, median_usd_per_pass)`.

## Unranked Methods Pilot Exemption (`N = 3`, Pre-Official Validation)

Before running a full `N >= 20` Track 5 official round (including upcoming multi-agent film-crew harnesses), maintainers may publish a strictly separated **Unranked Methods Pilot** under `pilots/<round_id>/track5/` (compiled into a dedicated top-level `track5_pilot` object in `web/data.json`, never inside `results/` or the Step 1-4 deterministic matrix) under these hard rules:

1. **Zero rankings or winners:** Pilots with `N < 20` MUST declare `pilot_status: "unranked_methods_pilot"`, display exact 95% Wilson confidence intervals alongside raw `k / N` counts, and award no winner badge or speedup claim.
2. **Paired authoring vs. conditional post-processing separation:** Paired authoring conditions (e.g., Condition A baseline vs. Condition B `nano-code2video`) are isolated from conditional post-processing experiments (e.g., Condition C `nanolize product=video` executed on successful Condition A outputs).
3. **Brief-specific deterministic oracle:** Every pilot brief must be graded by automated checks covering container/stream parity, brief-specific visual geometry/color/layout anchors at multiple timestamps, 48 kHz non-clipping audio cues, and independent re-run determinism (`SSIM >= 0.999`).
4. **Full token accounting:** Report source `cl100k_base` tokens separately from agent input, output, cache-read, cache-create tokens, wall-clock elapsed seconds, and estimated USD cost (including failures and unchanged outputs).
5. **Mandatory brief retirement:** Any pilot brief published on `framebench.ai` as an example is permanently retired (`retired_from_official_t5: true`) and excluded from future official `N >= 20` Track 5 rounds.
