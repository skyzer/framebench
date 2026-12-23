# RFC-003: Track 3D (`t3-d-relay-station`): Heavy Procedural Cycles Compatibility Gate

- **Status:** Draft RFC (14-day public comment period under `GOVERNANCE.md` before any official round promotion)
- **Round Scope:** `2026-R1` Vendor-Review Draft (`publication_state: "draft"`)
- **Upstream Scene:** `NVlabs/nanolize`, orphan branch `code2video-relay-station`, pinned commit `3c743669e5d5a731c4eb3297314f3c770e5bdd1b`

## 1. Motivation

Track 3C (`t3-c-galleon-ocean-world`) tests portable glTF 2.0 PBR worlds (`267,416` triangles) across both Cycles and non-Blender 3D engines (`Vork`, `ThreeRT`, `Bob`, `Three.js`, `Bevy`). However, modern agent-authored procedural code-to-video films (such as NVIDIA's `code2video-relay-station`) push a much heavier **Blender-native procedural workload**: `1,564` objects, `2,816,942` mesh vertices, `726` procedural shader node trees (`17,324` nodes), `85,638` evaluated dependency-graph instances at frame 60 (including ordinary objects and Geometry Nodes snowstorms), zero external texture files, and a multi-stage atmospheric compositor (`LOOK_depth`, `LOOK_scatter`, `LOOK_aerosol`, `FILM_lens_halation`, `FILM_lens_vignette`).

Because this scene relies on Blender-native procedural shader graphs, Geometry Nodes, and compositor nodes rather than portable glTF 2.0, `T3-D` is explicitly designated a **Draft Offline Cycles Compatibility Gate** for Cycles-compatible engines (`Blender 4.5 LTS`, `Blender 5.x`, `Angelo 3.0`, and `Baku 0.7.5` warm daemon), separate from future vendor-neutral `Mitsuba 3` / `pbrt-v4` official Track 3 rankings.

## 2. Licensing & Non-Redistribution Policy

Although the main branch of `NVlabs/nanolize` carries an `Apache-2.0` `LICENSE` file (`78fb8667`), the orphan branch `code2video-relay-station@3c743669e5d5a731c4eb3297314f3c770e5bdd1b` does **not** currently include a `LICENSE` file in its root tree.

Therefore, FrameBench enforces a strict **no-redistribution policy**:
1. FrameBench **does not** copy, commit, or host `scene_s1.blend` or upstream `code2video-relay-station` source files in GitHub or Cloudflare R2 (`assets.framebench.ai`).
2. Reproducers clone `https://github.com/NVlabs/nanolize.git` at `3c743669e5d5a731c4eb3297314f3c770e5bdd1b` directly from upstream and run upstream's `./run_all.sh build && ./run_all.sh lock` locally to materialize `scene_s1.blend`.
3. FrameBench records the local builder metadata (upstream commit SHA, builder Blender version, binary SHA-256 of the frozen `.blend`, and upstream `inspect_blend.py` semantic summary) and publishes only factual benchmark timing receipts and low-resolution `4x3` audit strips until upstream adds an explicit branch `LICENSE`.

## 3. Derivative Fixed-Sample Workload Specification

Upstream rendered the full 15-second 4K film with adaptive sampling (`adaptive_threshold=0.02`), OIDN denoising, and H100 per-frame `time_limit` budgets (`54s / 73s / 233s` per frame across 55 sessions). Because wall-clock time limits vary sample count across GPUs, `T3-D` defines a **derivative fixed-sample benchmark** preserving 100% of upstream's Shot 1 camera animation, compositor, AgX look (`AgX - Medium High Contrast`, exposure `0.405`), bounces, clamps, and motion blur:

- **Resolution & Frame Rate:** `1920 x 1080 @ 24 fps` (`BT.709`, canonical `libx264 medium CRF 18` after lossless `FFV1` capture)
- **Frame Windows:** `long_frames = 12` (exact Blender frames `55..66` centered on hero cover frame `60`), `short_frames = 4` (exact prefix `55..58`)
- **Path-Tracing Contract:** `samples = 64` fixed (`use_adaptive_sampling = False`, `use_denoising = False`, `time_limit = 0`, `seed = 0`, `use_animated_seed = False`), explicit hardware GPU verification (CPU fallback rejected)
- **Active Volume Audit:** Static inspection of `scene_s1.blend` confirmed `0` active World or Material `Volume` shader output links (`ACTIVE_VOLUME_LINKS: []`); atmospheric mist is evaluated via depth-separated geometry sheets and compositor nodes (`scene/look.py`). Accordingly, `T3-D` measures heavy procedural Cycles + compositor performance, not volumetric path tracing.
- **Independent 12-Frame Determinism Check:** Two independently initialized 12-frame runs with zero session retries (specifically testing for upstream's documented multi-session snow-state drift in `VERIFIED.md`).

## 4. Isolated Subtracks & Blender 4.5 -> 5.x Compositor Compatibility Finding

Direct forensic inspection of `scene_s1.blend` revealed a real node-resolution change across Blender major versions:
- In **Blender 4.5.18 LTS** (upstream's `4.5.x` line), `FILM_lens_circle` resolves as `CompositorNodeTexture`.
- In **Blender 5.2.2+ / 5.3.0 / Angelo 3.0.0 / Baku 0.7.5**, `FILM_lens_circle` resolves as `NodeUndefined` (archived in `specs/t3-d-relay-station/DIAGNOSTICS.md`), accompanied by visibly darker frames (`luma_ssim_non_text_min 0.8980`, `Station ROI 0.8693`, `DeltaE2000 7.21` vs the `4.5.18 LTS` reference; hypothesis: removal of `CompositorNodeTexture` in Blender 5.0 alters the vignette pass).

To surface this regression transparently without generating per-candidate references inside the same ranking tuple, `T3-D` uses strictly isolated subtracks:
1. **`pt-undenoised-b45-upstream`** (RTX PRO 6000 PC): Converged `192 spp` **Blender 4.5.18 LTS** reference. Evaluates `Blender 4.5.18 LTS` (`OptiX`, `CUDA`) alongside `Blender 5.2.2 OptiX` (demonstrating the honest `parity_fail` on the 4.5 LTS reference).
2. **`pt-undenoised`** (RTX PRO 6000 PC & Apple M5 Ultra): Converged `192 spp` stock Blender 5.x reference on each workstation (`Blender 5.2.2` on RTX PC, `Blender 5.3.0` on Apple M5 Ultra), comparing stock Blender Cycles vs `Angelo 3.0.0` (Blender 5.3.1 fork).
3. **`pt-undenoised-warm-daemon`** (RTX PRO 6000 PC & Apple M5 Ultra): Same converged `192 spp` stock Blender 5.x reference on a separate daemon-only subtrack for `Baku 0.7.5` (`daemon_used: true`), never co-ranked against cold CLI invocations.

## 5. Draft 6-Metric Parity Gate & Calibration Disclosures

`specs/t3-d-relay-station/calibrate_t3d.py` derives 6 draft thresholds using FrameBench's `calibrate_thresholds()` rule (`SSIM gap >= 0.04`, `DeltaE2000 gap >= 3.0`) over 2 hardware backends (`OptiX` and `CUDA`) and 5 rendered negative cheat fixtures:
- **Station ROI (`text_roi_boxes`):** `[680, 560, 1280, 860]` (warm doorway glow + green server rack window + icicle eaves)
- **Accent ROI (`accent_roi_boxes`):** `[[220, 270, 520, 440], [680, 560, 1280, 860], [1560, 720, 1780, 880]]` (orange windsock, warm doorway / green rack window, red RF danger sign)
- **Draft Calibration Deviations (Explicit Disclosure):**
  1. Both honest reference calibration runs used the same Blender `5.2.2` binary across two GPU backends (`OptiX` and `CUDA`) rather than two independent renderer implementations.
  2. One `wrong_exposure` negative fixture currently serves two primary gates (`luma_ssim_text_roi_min` and `accent_delta_e2000_median`), and a separate `frame_doubling` fixture is not yet included in `calibrate_t3d.py`.
  3. Because the calibrated `luma_ssim_non_text_min` threshold (`0.91543`) is stricter than `luma_ssim_non_text_median` (`0.63794`), the minimum-frame gate effectively dominates the median gate on this draft spec.
  4. The 12-frame determinism check currently compares the first two independent fresh-process warm sweeps (`warm_0` vs `warm_1`) rather than two dedicated extra untimed runs.
- **Trial Schedule:** Preregistered `3 cold + 1 untimed warmup + 3 warm + 3 short` trials for this heavy 2.82M-vertex scene (consistent across all candidates in `T3-D`, `min_valid = 3`, `CV <= 10%`).

## 6. Measured 2026-R1 Draft Findings

Running `T3-D` unmodified across RTX PRO 6000 (Linux) and Apple M5 Ultra (macOS) surfaced four concrete compatibility and determinism observations (supporting diagnostic logs retained in `specs/t3-d-relay-station/DIAGNOSTICS.md`; zero speedup ratios are claimed across failed runs or across separate reference subtracks):
1. **Blender 4.5 to 5.x Compositor Regression (`pt-undenoised-b45-upstream`, RTX PRO 6000):** Against the `192 spp` Blender `4.5.18 LTS` reference, `Blender 4.5.18 LTS OptiX` passes cleanly (`220.86s`, `Station ROI 0.934`, `DeltaE2000 2.81`, `det 0.9859`). On the identical subtrack and reference, `Blender 5.2.2 OptiX` (`78.09s`, unranked) fails pixel parity on `luma_ssim_non_text_min` (`0.8980 < 0.91543`) and `luma_ssim_text_roi_median` (`0.8693 < 0.90870`) as well as determinism (`0.98472 < 0.985`), while `DeltaE2000` increases from `2.81` to `7.21` (still within the `9.0973` draft threshold). Static inspection of `scene_s1.blend` under Blender `5.2.2` confirms `FILM_lens_circle` resolves as `NodeUndefined` (hypothesis: removal of `CompositorNodeTexture` in Blender 5.0 shifts the vignette output darker).
2. **Non-Determinism on Unmodified `scene_s1.blend` (`pt-undenoised` & `pt-undenoised-b45-upstream`):** Even with `seed=0`, `use_animated_seed=False`, `use_adaptive_sampling=False`, and `use_denoising=False`, **6 of 9** completed Cycles runs (`Blender 5.2.2 OptiX/CUDA`, `Angelo 3.0.0 OptiX`, `Blender 4.5.18 CUDA`, `Blender 5.3.0 Metal`, `Angelo 3.0.0 Metal`) passed all 6 calibrated pixel metrics (`Station ROI 0.934-0.941`, `DeltaE2000 2.72-2.88`) yet recorded `det = 0.9656-0.9660 < 0.985` and were honestly classified `parity_fail` (while `Blender 5.2.2 OptiX` on `pt-undenoised-b45-upstream` failed both pixel gates and determinism at `0.98472`, and `Angelo 3.0.0 CUDA` at `53.40s` `det=0.98555` + `Blender 4.5.18 LTS OptiX` at `220.86s` `det=0.98590` passed `>= 0.985`). Separate diagnostic repeats recorded in `specs/t3-d-relay-station/DIAGNOSTICS.md` observed two discrete output states across 5 fresh launches of frame 56 (`0.0000` MAD within state, `0.9449` MAD across states) with `0` changing depsgraph instance transforms, consistent with upstream `VERIFIED.md`'s snow-state drift note. FrameBench enforces zero retry cherry-picking.
3. **Baku `0.7.5` Scene Reload Failure (`pt-undenoised-warm-daemon`):** On both RTX PRO 6000 (OptiX) and Apple M5 Ultra (Metal), `Baku 0.7.5` exited with code `5` (`status: "dnf"`, `baku_invalid_state_reload_digest_mismatch:SceneCompositorEffect.system_properties`). The verbatim Baku daemon error log is archived in `specs/t3-d-relay-station/DIAGNOSTICS.md` (hypothesis: Blender 5.3's handling of the removed Blender 4.5 compositor node triggers Baku's strict scene-reload digest check).
4. **Raw Unranked Timing Spread Across Backends (No Cross-Subtrack or Failed-Run Ratios Awarded):** Within `pt-undenoised-b45-upstream` (RTX), passing `Blender 4.5.18 LTS OptiX` measured `220.86s` warm (`4f` short `112.92s`), while unranked `parity_fail` `Blender 4.5.18 LTS CUDA` measured `60.88s` (`4f` short `20.82s`) and unranked `parity_fail` `Blender 5.2.2 OptiX` measured `78.09s` (`4f` short `40.19s`). Within `pt-undenoised` (RTX 5.x reference), passing `Angelo 3.0.0 CUDA` measured `53.40s` (`4f` short `18.94s`), while unranked `parity_fail` runs measured `60.21s` (`Blender 5.2.2 CUDA`), `74.17s` (`Angelo 3.0.0 OptiX`), and `77.92s` (`Blender 5.2.2 OptiX`). Hypothesis: OptiX incurs higher per-sweep acceleration-structure build overhead on `85,638` evaluated Geometry Nodes instances, especially in Blender 4.5 LTS. Because most rows failed determinism, zero speedup ratios are awarded.
