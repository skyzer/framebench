<p><img src="./web/assets/brand/framebench_logo_v1.svg" alt="FrameBench" height="44"></p>

# FrameBench

**Open, vendor-neutral speed & visual parity benchmarks for deterministic video, motion-graphics, CAD, and 3D rendering engines.**

- **Website (Cloudflare Pages):** `https://framebench.ai`
- **Specification & Methodology:** [docs/methodology.md](./docs/methodology.md)
- **Governance & Affiliation Disclosures:** [GOVERNANCE.md](./GOVERNANCE.md)
- **Asset Provenance:** [ASSETS.md](./ASSETS.md)
- **Result Schema:** [harness/schema/result.v1.json](./harness/schema/result.v1.json)

---

## Core Principles

1. **Same-Scene Apples-to-Apples Only:** Engines are ranked strictly within the same `(round_id, spec_id, spec_subtrack, spec_version, harness_integrity_rev, tier_id, provenance, encode_profile_id)` tuple (`web/index.html` checks `major.minor`, e.g. `0.3`).
2. **Independent Non-Ranked References (Target Official Standard):** No officially ranked engine generates its own ground truth (Track 1 active now: Pillow + NumPy + HarfBuzz `2×` SSAA lossless FFV1; Milestone 3 official targets: Track 2 CGAL exact kernel, Track 3 dual undenoised Mitsuba 3 + pbrt-v4). Active `2026-R1` draft Track 2 & Track 3 compatibility gates are explicitly labeled below.
3. **Every Timed Output Parity-Gated:** Cold fresh containers (`--network=none`), procedurally mutated warm agent edits, two-length steady-state slope runs, and raw render-only runs must all pass automated pixel/geometric parity before ranking.
4. **Cloud-Default & Statistical Ties:** Default rankings execute across `>= 3` fresh cloud instances with pre/post micro-canary noise gates (`<= 2.5%` drift, `<= 0.5%` CPU steal, `CV <= 10%`). Overlapping interquartile ranges render explicitly as statistical ties.
5. **Deterministic Scope:** Generative pixel-diffusion video models are excluded from core deterministic tracks.

## Benchmark Tracks (`2026-R1` Vendor-Review Draft)

| Step / Track | Scope | Active 2026-R1 Draft Gate | Target Independent Reference (Milestone 3) |
|---|---|---|---|
| **Step 1 · CAD (`T2-B`)** | 19-assembly CNC Turbofan `.glb` (`Bob`, `Sculta`, `Vork`, `Blender bpy`, `build123d`, `CadQuery`) | 19/19 watertight · Hausdorff99 ≤ 3.5% vs. canonical `.pipe` mesh · `≤ 1e-6%` unrounded self-determinism | Non-ranked `CGAL` exact CSG kernel |
| **Step 2 · 2D Motion (`T1-A v1.1.0`)** | 600f 1080p30 explainer + 6-stripe frosted glass blur (`fframes`, `Vork 2D`, `ModernGL + GLSL 330`, `Kinetograph`, `HyperFrames`, `Remotion`, `givemotion`, `Playwright`, `FFmpeg` encode floor) | Non-ranked `Pillow` + `NumPy` + `uharfbuzz` 2× SSAA lossless FFV1 (frozen `v1.1.0` thresholds) | Frozen non-ranked `Pillow` + `NumPy` + `uharfbuzz` lossless FFV1 |
| **Step 3 · 3D World (`T3-C` & `T3-D`)** | `T3-C` 267K-tri Dutch Galleon (`Blender Cycles`, `Angelo 3.0`, `Baku` warm daemon, `Vork 3D`, `Bob Metal`, `ThreeRT`, `Three.js` screenshot & `nanolize-pipe`, `Crucible`, `Bevy`, `EEVEE Next`); `T3-D` Heavy Procedural Relay Station (`RFC-003`, `2.82M` verts, `85.6K` instances: `Blender 4.5 LTS`, `Blender 5.x`, `Angelo 3.0`, `Baku`) | Offline Cycles 192 spp compatibility gate (draft: Cycles is both reference and candidate) | Dual non-ranked `Mitsuba 3` + `pbrt-v4` converged undenoised |
| **Step 4 · Encode (`T4-B`)** | 120f 1080p30 Galleon Cinema Y4M (`FFmpeg` `av1_nvenc`, `h264_nvenc`, `h264_videotoolbox`, `libx264`, `libsvtav1`) | Binary-searched `VMAF-NEG 95.0 ± 0.5` across 100% of timed runs | Lossless CC0 Y4M sources |
| **Track 5 Pilot (`RFC-001`, Unranked)** | Isolated `N=3` retired held-out procedural briefs under `pilots/2026-R1/track5/` (`baseline` vs `+ nano-code2video` + separate `nanolize` rewrite Condition C) | Deterministic visual + audio oracle (`track5_pilot.v1.json`, strictly isolated from deterministic `results/`) | `N >= 20` held-out corpus with 95% Wilson CIs (`RFC-001`) |

## Deploying the Static Site (`web/`) on Cloudflare Pages

The `web/` directory is a zero-build static frontend (`web/index.html` + compiled `web/data.json` + local looping MP4 preview clips and SVG/PNG brand assets hashed in `ASSETS.md`, with 4×3 audit strips hosted on R2 `assets.framebench.ai`):

- **Framework preset:** `None`
- **Build command:** *(empty)*
- **Build output directory:** `web`
- **Custom domain:** `framebench.ai`

## Submit a Result

Clone the repository, sync dependencies, run any suite locally or in a container, verify schema and PII scrubbing, and open a pull request with your JSON receipt(s) and 4×3 audit strip(s):

```bash
git clone https://github.com/skyzer/framebench && cd framebench
uv sync
uv run python -m harness.run_t2b_turbofan --tier tier-community --strip-dir /tmp/strips
uv run python harness/scrubber.py .
```

See [GOVERNANCE.md](./GOVERNANCE.md) for maintainer-run vs. community-submitted isolation and the 14–30 day pre-publication vendor review window.

## Status

Currently in **`2026-R1` Vendor-Review Draft (`harness v0.3.2`, integrity revision `0.3`)**: all 20 benchmarked engines (`77` parity-verified draft receipts) across our two local maintainer workstations (NVIDIA RTX PRO 6000 PC + Apple M5 Ultra) are published strictly under `publication_state: "draft"` (preserving all 58 historical `v0.3.0` and 15 `v0.3.1` receipts byte-identical) while the 14-30 day upstream vendor review window is open. Official `published` round rankings remain separate (0 entries) until vendor review and multi-instance cloud runs complete.

## Licensing

**MIT except where noted** (REUSE 3.x per-directory SPDX conventions). Blender `bpy` adapters (`engines/blender/`) carry **`GPL-3.0-or-later`**; see `GOVERNANCE.md` and `ASSETS.md` for full SPDX and asset provenance.
