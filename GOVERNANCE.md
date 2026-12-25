# FrameBench Governance & Conflict-of-Interest Policy

FrameBench exists to provide reproducible, vendor-neutral measurements of deterministic video, motion-graphics, CAD, and 3D rendering engines.

## 1. Maintainer Affiliation Disclosures

Maintainers MUST disclose any employment, investment, commercial partnership, or authorship relationship with every benchmarked engine or upstream project:

| Engine / Project | Maintainer Relationship |
|---|---|
| `fframes`, `Remotion`, `HyperFrames`, `Playwright`, `Revideo`, `Motion Canvas`, `Manim`, `ultrafast`, `clipkit`, `ModernGL`, `givemotion`, `Kinetograph` | Independent user / no financial or governance affiliation |
| `Bob`, `Sculta`, `Vork`, `Blender`, `CadQuery`, `build123d`, `Angelo`, `Baku`, `ThreeRT`, `Three.js`, `Bevy`, `Jolteon`, `Crucible` | Independent user / no financial or governance affiliation |
| `FFmpeg`, `Cairo`, `librsvg`, `CGAL`, `Mitsuba 3`, `pbrt-v4` | Independent user / no financial or governance affiliation |
| `NVlabs/nanolize`, `nano-code2video`, `code2video-relay-station` | Independent user / public technical X exchange (`2135764156045312417`), no financial or governance affiliation; orphan branch `code2video-relay-station` is not redistributed pending an explicit branch `LICENSE` |
| Track 5 pilot evaluated coding-agent providers (`Claude Code`, `Codex`) | Independent paying customer / no financial or governance affiliation |

*(Updates to this disclosure table are mandatory before publishing any row for a newly affiliated engine.)*

## 2. Provenance & Publication States

- **`maintainer-run`:** Executed by FrameBench maintainers on pinned cloud or reference hardware tiers. Official `published` cloud-tier runs execute inside immutable container digests with `--network=none` (`network_isolated: true`); pre-official `draft` runs on local maintainer workstations (Apple Silicon & Linux NVIDIA) explicitly record `network_isolated: false` and `thermal_throttled: null` until containerized cloud tiers come online (see `docs/methodology.md §2.4`).
- **`community-submitted`:** External PR submissions displayed on a strictly separate tab and never merged into main rankings unless independently reproduced by maintainers.
- **Publication states:**
  - `draft`: Development and pre-review runs (excluded from official round rankings).
  - `published`: Official round entries promoted only after the pre-publication vendor review window closes.
  - `disputed`: Active methodology or adapter fairness dispute under open review.

## 3. Pre-Publication Vendor Review Window

Before publishing the first official round row (`round_id`, e.g., `2026-R1`) for any engine:
1. Maintainers notify upstream engine maintainers and open a **14–30 day review window**.
2. Upstream teams may inspect the adapter, verify flags, or submit optimization PRs.
3. Vendor-submitted or vendor-modified adapters receive a visible **`vendor-tuned`** badge, and all concurrency/GPU/codec flags must be explicitly declared in `manifest.yaml`.
4. Scene-specific lookup tables, pre-rendered frames/meshes, or assets pre-baked outside timed windows are strictly prohibited.

## 4. Disputes & RFC Process

- Any change to canonical scene specs, parity thresholds, noise rules, or new tracks (including future Track 5 Agent Ergonomics under `RFC-001`) requires a public pull request under `docs/rfcs/` with a **14-day public comment period**.
- Anyone may open a GitHub Issue tagging a specific result artifact to raise a reproducibility or fairness dispute. Confirmed active disputes set `publication_state: "disputed"` until resolved with a public changelog entry.

## 5. Security & Fork PR Sandboxing

- Fork pull requests execute **only** on ephemeral GitHub-hosted runners via `pull_request` (never `pull_request_target`) with `permissions: contents: read` and zero secrets.
- Dedicated reference machines never execute unmerged pull request code.
