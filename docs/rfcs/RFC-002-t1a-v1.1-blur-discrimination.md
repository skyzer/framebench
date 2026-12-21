# RFC-002: Track 1 (`t1-a-explainer-core`) `v1.1.0` — Isolated Frosted-Blur Discrimination

- **Status:** Accepted for `2026-R1` hardening (supersedes `t1-a-explainer-core` `v1.0.0`)
- **Motivation:** Adversarial audit (Fable 5.2) demonstrated that in `v1.0.0`, the frosted HUD pill (`104, 84, 586×78`, Gaussian `sigma = 12 px`) sat over a nearly uniform `#F8FAFC` background with 1px grid hairlines, allowing a `sigma = 0` cheat (`cheat_no_blur_only`) to achieve `0.99999` non-text SSIM and `0.99850` text-ROI SSIM across all 600 frames.
- **Changes in `v1.1.0`:**
  1. Add a high-contrast 6-bar geometric backdrop directly behind the frosted HUD pill (`x = 136 + i * 88`, `width = 44 px`, `y = 74..172`, alternating `accent_hex` and `ink_hex`).
  2. Reduce frosted pill white glass overlay opacity from `0.86` to `0.72` over the `sigma = 12 px` Gaussian-blurred backdrop so blurred vs. unblurred (`sigma = 0`) output diverges sharply inside the HUD ROI.
  3. Add `cheat_no_blur_only` (only `sigma = 0` changed; AA, grid, rounded corners, border, tint, and fonts untouched) to the mandatory pre-registered calibration cheat corpus (`specs/t1-a-explainer-core/calibrate_spec.py` and `harness/tests/test_parity_and_calibration.py`).
  4. Update `engines/fframes/src/main.rs` so `<filter id="pillBlur">` is actively applied to the clipped backdrop group rather than declared unused.
- **Compatibility:** Receipts with `spec_version: "1.0.0"` are never co-ranked against `spec_version: "1.1.0"` receipts (`ratioStatus()` enforces identical `(spec_id, spec_subtrack, spec_version, harness_major, tier_id)`). All Step 2 (`T1-A`) engines are re-benchmarked cleanly under `v1.1.0`.
