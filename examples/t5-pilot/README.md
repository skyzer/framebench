# FrameBench Track 5 Pilot Examples (`RFC-001`, Unranked)

Browsable, runnable source outputs from the **`2026-R1` Track 5 Unranked Methods Pilot** (`pilots/2026-R1/track5/t5_pilot__claude-sonnet-4-6__78fb8667_he508a1e4.json`).

## Protocol Summary

- **Agent:** `claude-sonnet-4-6` (`Claude Code`, hermetic `--setting-sources ""`, `--effort low`, `--strict-mcp-config`, `--disallowedTools WebSearch WebFetch`, `600s` per-trial budget).
- **Briefs (`N=3`, retired after pilot):** Three held-out procedural motion-graphics briefs (`1280x720 @ 30fps`, `8.0s`, `48 kHz` AAC stereo, `BT.709`, deterministic visual + audio oracle).
- **Paired A/B (randomized condition order per brief):**
  - `cond-a-baseline`: Standard agent authoring with zero external skills.
  - `cond-b-nano-skill`: Same brief plus upstream `NVlabs/nanolize` `nano-code2video` skill (`78fb8667`, with explicit FrameBench `48 kHz` audio spec override).
- **Separate Post-Processing Rewrite (`cond-c-nanolized`):**
  - Runs `nanolize` rewrite on passing Condition A outputs and verifies visual + audio equivalence inside Linux `bwrap` via `nanolize product-compare` (`rc=0`).

## Measured Results (`N=3`, Unranked Pilot)

| Brief | Condition A (`baseline`) | Condition B (`+ nano-code2video`) | Condition C (`nanolize` rewrite on A) |
|---|---|---|---|
| `t5p-01-orbital-telemetry` | `FAIL` (banner fill) · `4,801` tok · `2.34s` render · `120.4s` wall (`$0.28`) | `FAIL` (banner fill) · `3,119` tok (`-35.0%`) · `1.00s` render (`2.34x`) · `199.6s` wall (`$0.48`) | Not eligible (A failed oracle) |
| `t5p-02-wave-interferometer` | `PASS` (`det 1.000`) · `2,789` tok · `7.25s` render · `86.2s` wall (`$0.19`) | `PASS` (`det 1.000`) · `2,553` tok (`-8.5%`) · `2.45s` render (`2.96x`) · `214.1s` wall (`$0.48`) | **`PASS`** · `2,008` tok (**`-28.0%`**) · `SSIM 1.0000` · audio identical · `64.5s` (`$0.20`) |
| `t5p-03-throughput-lattice` | `PASS` (`det 1.000`) · `3,548` tok · `16.69s` render · `350.1s` wall (`$0.60`) | `PASS` (`det 1.000`) · `2,381` tok (`-32.9%`) · **`1.16s` render (`14.4x`)** · `470.1s` wall (`$0.90`) | **`PASS`** · `2,765` tok (**`-22.1%`**) · `SSIM 1.0000` · audio identical · `102.2s` (`$0.25`) |

## Running Any Example Locally

Each directory contains the exact agent-authored `render.py` script:

```bash
python3 examples/t5-pilot/t5p-03-throughput-lattice/cond-b-nano-skill/render.py --out /tmp/t5p03_b.mp4
```

Playable web previews (`960x540`, `30fps`, `48 kHz` AAC) are stored under `web/assets/videos/t5_pilot_*.mp4` and displayed in the **Track 5 Pilot** section at `https://framebench.ai/#track5-pilot`.
