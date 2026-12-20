# FrameBench Agent & UI Design Rules (`AGENTS.md`)

## Web UI & Visual Styling Standard (Mandatory)
- **Clean Editorial Light-Mode Palette (Zero AI Slop):** Keep the crisp `#FFFFFF` page canvas, `#F7F8FA` / `#F1F4F9` inset surfaces, `#0F172A` primary ink, `#475569` secondary ink, single `1px` hairlines (`rgba(15, 23, 42, 0.08)`), `Inter` + tabular `JetBrains Mono`, generous whitespace, zero heavy boxed card grids, and zero thick horizontal or vertical borders.
- **NO Leading Circles or Dots:** NEVER place colored or neutral circles/dots in front of machine names, labels, pills, tabs, badges, or headings (for example, never `● RTX PRO 6000`, never `● Apple M5 Ultra`, and never circular badges wrapping step numbers).
- **Plain Integers Only (NO `01`, `02`, `①`, `②`):** NEVER use zero-padded numbers (`01`, `02`, `03`, `04`) or circled Unicode numerals (`①`, `②`, `③`, `④`). ALWAYS use plain numbers (`Step 1`, `Step 2`, `Step 3`, `Step 4`, or `1`, `2`, `3`, `4`).
- **Industry-Standard Minimal SVG Icons:** Use crisp, uniform `14–16px` monochrome `stroke-width="1.75"` inline SVG icons to give instant industry-recognized meaning to hardware tiers (GPU card / Apple Silicon SoC / multi-host), pipeline steps (CAD mesh cube, motion timeline, 3D raytracing camera/sun, codec compression), spec rows (`Input`, `Output`, `Scene`, `Gate`), tools, and technical pipeline stages. Avoid emoji clutter.
- **Zero-Scroll Cohesive Inspection:** Clicking a matrix column or cell must inspect in place (for example, a right slide-over drawer) without jumping scroll position up and down.
- **Keep Debug & Raw Audit Metadata Off the Main Face:** Do NOT put raw run-count debug pills (`21 runs · 19 pass · 2 fail`) or sprawling raw receipt tables directly in the main hero/face. Tuck full receipt ledgers, CLI flags, SHA-256 hashes, and run counts into a clean secondary `Audit Log` drawer or link.
- **Complex, Real-World Benchmark Visuals:** Use rich, complex, permissively licensed (`CC0-1.0` / `MIT`) 3D worlds, multi-part architectural/mechanical assemblies, and cinematic footage—never basic standalone spheres, rings, boxes, or synthetic stripe patterns.
- **Versioned Asset Filenames for Immutable Caching:** Because `web/_headers` serves `/assets/*` with `Cache-Control: public, max-age=31536000, immutable`, ALWAYS bump the filename version (`_v2`, `_v3`, or hash) whenever replacing a video or image so browsers and Cloudflare CDN never serve stale cached media.

## Benchmark Integrity & Repository Hygiene (Mandatory)
- **One Clock, Same Machine:** Every `×` speedup multiplier is strictly a warm wall-clock median ratio on identical hardware. Never compute cross-machine multipliers. Gaps under 6% are labeled `≈ same`.
- **Parity-Gated Speed Only:** Every timed receipt must pass automated output verification. Parity-failed runs are unranked (struck-through time, zero speedup awarded).
- **Zero PII / Private Leaks:** Never commit private hostnames, usernames, local filesystem paths, IPs, or secrets. Always run `uv run python harness/scrubber.py .` and verify `ASSETS.md` SHA-256 hashes and `uv run pytest -v` before pushing.
