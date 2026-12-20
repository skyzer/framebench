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

1. **Same-Scene Apples-to-Apples Only:** Engines are ranked strictly within the same `(spec_id, spec_subtrack, spec_version, harness_major, tier_id)`.
2. **Independent Non-Ranked References:** No ranked engine generates its own ground truth (Track 1: Cairo/librsvg lossless FFV1; Track 2: CGAL exact kernel; Track 3: dual undenoised Mitsuba 3 + pbrt-v4).
3. **Every Timed Output Parity-Gated:** Cold fresh containers (`--network=none`), procedurally mutated warm agent edits, two-length steady-state slope runs, and raw render-only runs must all pass automated pixel/geometric parity before ranking.
4. **Cloud-Default & Statistical Ties:** Default rankings execute across `>= 3` fresh cloud instances with pre/post micro-canary noise gates (`<= 2.5%` drift, `<= 0.5%` CPU steal, `CV <= 10%`). Overlapping interquartile ranges render explicitly as statistical ties.
5. **Deterministic Scope:** Generative pixel-diffusion video models are excluded from core deterministic tracks.

## Benchmark Tracks

| Track | Scope | Canonical Reference |
|---|---|---|
| **01 · 2D Motion & UI** | Programmatic video, charts, kinetic type, captions (`fframes`, `Remotion`, `HyperFrames`, `Playwright`, `ultrafast`, `Revideo`, ...) | Non-ranked `Cairo` + `librsvg` 2× SSAA lossless FFV1 |
| **02 · Parametric CAD** | Scripted CAD to watertight glTF 2.0 `.glb` (`Bob`, `Sculta`, `Blender bpy`, `CadQuery`, `build123d`, ...) | Non-ranked `CGAL` exact CSG kernel |
| **03 · 3D Rendering** | Time-to-quality path tracing (`pt-undenoised` / `pt-denoised`) & separate real-time rasterizers (`Blender Cycles`, `EEVEE Next`, `Three.js`, `fframes-three-d`, `Bob`, ...) | Dual non-ranked `Mitsuba 3` + `pbrt-v4` converged undenoised |
| **04 · Encode Floor** | `VMAF-NEG 95.0 ± 0.5` Pareto encode & `-14.0 LUFS` mastering floor (`FFmpeg`, `libav`, ...) | Lossless CC0 Y4M sources |

## Deploying the Static Preview (`web/`) on Cloudflare Pages

The `web/` directory is a zero-dependency static site (`< 50 KB` HTML/CSS/JS + optimized track reference visuals):

- **Framework preset:** `None`
- **Build command:** *(empty)*
- **Build output directory:** `web`
- **Custom domain:** `framebench.ai`

## Status

Currently in **Milestone 1 (`v0.1` Draft Preview)**: the methodology, governance, strict JSON Schema, CI hygiene checks, and static leaderboard frontend are in place; schematic preview data is visibly labeled `DRAFT PREVIEW` until the `v0.1` cloud runs and pre-publication vendor review window complete.

## Licensing

**MIT except where noted** (REUSE 3.x per-directory SPDX conventions). Future `bpy`-importing Blender adapters under `engines/blender/` will be explicitly licensed `GPL-3.0-or-later`.
