# FrameBench Track 5 Pilot Examples (`RFC-001`, Unranked)

Browsable, runnable source outputs from the **`2026-R1` Track 5 Unranked Methods Pilot** (`pilots/2026-R1/track5/t5_pilot__claude-sonnet-4-6__78fb8667_he508a1e4.json`). Per `RFC-001`, this `N=3` pilot is unranked and awards zero winners or render speedups.

## Protocol Summary

- **Agent:** `claude-sonnet-4-6` (`Claude Code`, `--setting-sources ""`, `--effort low`, `--strict-mcp-config`, `--disallowedTools WebSearch WebFetch`, `600s` per-trial budget; web tools disabled, not OS-level container network isolation for shell commands).
- **Briefs (`N=3`, retired after pilot):** Three held-out procedural Python 2D video briefs (`1280x720 @ 30fps`, exact `240` frames / `8.0s`, `libx264 yuv420p`, `48 kHz` stereo AAC with strict `peak <= -0.5 dBFS`, RMS in `[-32, -8] dBFS`, cue presence, visual phase transitions, continuous motion, and mandatory `SSIM >= 0.999` re-run determinism).
- **Paired A/B (randomized condition order per brief):**
  - `cond-a-baseline`: Standard agent authoring with zero external skills.
  - `cond-b-nano-skill`: Same brief plus upstream `NVlabs/nanolize` `nano-code2video` skill (`78fb8667`, with explicit FrameBench `48 kHz` audio spec override).
- **Condition C (`claude-sonnet-4-6` rewrite + `bwrap --unshare-net` `nanolize product-compare`):**
  - Runs a behavior-preserving code-simplification prompt via `claude-sonnet-4-6` on each strictly passing authoring output (here both passing Condition B projects), then verifies behavioral equivalence inside Linux `bwrap --unshare-net` via `nanolize product-fingerprint --output` and `nanolize product-compare --json` (`rc=0` required, plus `SSIM >= 0.999`, bit-identical decoded PCM audio, and strict oracle pass).

## Measured Results (`N=3`, Unranked Pilot, Single-Run Render Times Only)

| Brief | Condition A (`baseline`, `0/3` pass, CI `[0%, 56%]`) | Condition B (`+ nano-code2video`, `2/3` pass, CI `[21%, 94%]`) | Condition C (Claude rewrite of passing B + `bwrap` `nanolize product-compare`) |
|---|---|---|---|
| `t5p-01-orbital-telemetry` | `FAIL` (banner fill) · `4,801` tok · `2.34s` render · `120.4s` wall (`$0.28`) | `FAIL` (banner fill) · `3,119` tok (`-35.0%`) · `1.00s` render · `199.6s` wall (`$0.48`) | Not eligible (both A and B failed oracle) |
| `t5p-02-wave-interferometer` | `FAIL` (audio peak `-0.481 > -0.50 dBFS`) · `2,789` tok · `7.25s` render · `86.2s` wall (`$0.19`) | **`PASS`** (`det 1.000`, peak `-1.07 dBFS`) · `2,553` tok (`-8.5%`) · `2.45s` render · `214.1s` wall (`$0.48`) | `REJECTED` (`failed`): `2,553 -> 2,200` tok (`-13.8%`), visual drift `SSIM 0.9961` caught by `bwrap` `nanolize product-compare` (`rc=1`); `82.7s` (`$0.22`) |
| `t5p-03-throughput-lattice` | `FAIL` (audio peak `-0.480 > -0.50 dBFS`) · `3,548` tok · `16.69s` render · `350.1s` wall (`$0.60`) | **`PASS`** (`det 1.000`, peak `-7.62 dBFS`) · `2,381` tok (`-32.9%`) · `1.16s` render · `470.1s` wall (`$0.90`) | **`PASS`** (`ok`): `2,381 -> 2,183` tok (**`-8.3%`** further reduction), `SSIM 1.0000`, bit-identical MP4 + audio, `bwrap` `nanolize product-compare` (`rc=0`); `71.8s` (`$0.21`) |

*Note: Single-run `render.sh` durations are reported descriptively only; no pilot speedup ratios are awarded per `RFC-001`.*

## Running Any Example Locally

Run `bash render.sh` from inside the desired example directory using the repository's pinned `uv` virtual environment (`Pillow` / `NumPy` versions affect exact rasterization hashes):

```bash
uv sync
REPO_VENV="$(pwd)/.venv/bin"
cd examples/t5-pilot/t5p-03-throughput-lattice/cond-b-nano-skill
PATH="$REPO_VENV:$PATH" bash render.sh
```

Each project writes `out/final.mp4`. Playable web previews (`960x540`, `30fps`, `48 kHz` AAC) are stored under `web/assets/videos/t5_pilot_*.mp4` and displayed in the **Track 5 Pilot** section at `https://framebench.ai/#track5-pilot`.
