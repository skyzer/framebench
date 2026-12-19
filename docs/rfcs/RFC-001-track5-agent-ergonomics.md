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
