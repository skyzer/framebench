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

Direct forensic inspection of `scene_s1.blend` revealed a real breaking change across Blender major versions:
- In **Blender 4.5.18 LTS** (upstream's `4.5.x` line), `FILM_lens_circle` resolves as `CompositorNodeTexture`, producing the intended radial vignette mask.
- In **Blender 5.2.2+ / 5.3.0 / Angelo 3.0.0 / Baku 0.7.5**, Blender 5.0 removed `CompositorNodeTexture`, turning `FILM_lens_circle` into `NodeUndefined` and shifting global luminance uniformly darker by `~15 RGB` (`SSIM ~0.925`, `MAD ~16.1`).

To surface this regression transparently without generating per-candidate references inside the same ranking tuple, `T3-D` uses strictly isolated subtracks:
1. **`pt-undenoised-b45-upstream`** (RTX PRO 6000 PC): Converged `192 spp` **Blender 4.5.18 LTS** reference. Evaluates `Blender 4.5.18 LTS` (`OptiX`, `CUDA`) alongside `Blender 5.2.2 OptiX` (demonstrating the honest `parity_fail` triggered by `CompositorNodeTexture -> NodeUndefined`).
2. **`pt-undenoised`** (RTX PRO 6000 PC & Apple M5 Ultra): Converged `192 spp` stock Blender 5.x reference on each workstation (`Blender 5.2.2` on RTX PC, `Blender 5.3.0` on Apple M5 Ultra), comparing stock Blender Cycles vs `Angelo 3.0.0` (Blender 5.3.1 fork).
3. **`pt-undenoised-warm-daemon`** (RTX PRO 6000 PC & Apple M5 Ultra): Same converged `192 spp` stock Blender 5.x reference on a separate daemon-only subtrack for `Baku 0.7.5` (`daemon_used: true`), never co-ranked against cold CLI invocations.

## 5. Calibrated 6-Metric Parity Gate

`specs/t3-d-relay-station/calibrate_t3d.py` freezes all 6 metrics using FrameBench's pre-registered `calibrate_thresholds()` rule (`SSIM gap >= 0.04`, `DeltaE2000 gap >= 3.0`) over 2 honest 64-spp implementations (`OptiX` and `CUDA`) and 6 primary-mapped negative cheat fixtures:
- **Station ROI (`text_roi_boxes`):** `[680, 560, 1280, 860]` (warm doorway glow + green server rack window + icicle eaves)
- **Accent ROI (`accent_roi_boxes`):** `[[220, 270, 520, 440], [680, 560, 1280, 860], [1560, 720, 1780, 880]]` (orange windsock, warm doorway / green rack window, red RF danger sign)
- **Negative Cheat Fixtures:** `disabled_compositor`, `wrong_exposure`, `low_samples_4spp`, `shifted_camera`, `frozen_frames`, `bt601_desat` (plus `frame_doubling` for `max_dup_run`).
- **Trial Schedule:** Preregistered `3 cold + 1 untimed warmup + 3 warm + 3 short` trials for this heavy `~40-110s` per-sweep 2.82M-vertex scene (consistent across all candidates in `T3-D`, `min_valid = 3`, `CV <= 10%`).

## 6. Measured 2026-R1 Draft Findings

Running `T3-D` unmodified across RTX PRO 6000 (Linux) and Apple M5 Ultra (macOS) surfaced four concrete compatibility and determinism behaviors:
1. **Blender 4.5 to 5.x Compositor Regression (`pt-undenoised-b45-upstream`):** Against the `192 spp` Blender `4.5.18 LTS` reference, `Blender 4.5.18 LTS OptiX` passes cleanly (`Station ROI 0.934`, `DeltaE2000 2.81`, `det 0.9859`), whereas `Blender 5.2.2 OptiX` fails pixel parity (`Station ROI 0.869 < 0.909`, `luma_ssim_non_text_min 0.898 < 0.915`, `DeltaE2000 7.21`) because Blender 5.0 removed `CompositorNodeTexture` (`FILM_lens_circle`).
2. **Exact Two-State Non-Determinism Inside Unmodified `scene_s1.blend`:** Even with `seed=0`, `use_animated_seed=False`, `use_adaptive_sampling=False`, and `use_denoising=False`, independent fresh launches of `scene_s1.blend` flip between two discrete output states (`0.0000` MAD within state, `0.9449` MAD across states on frame 56), yielding `det = 0.9656-0.9660` (< `0.985` gate) identically across OptiX, CUDA, and Apple Metal whenever the two zero-retry determinism passes land in opposite states. This empirically reproduces the multi-session snow-state drift documented in upstream's `VERIFIED.md`. FrameBench reports these honestly as `parity_fail` with zero retry cherry-picking.
3. **Baku `0.7.5` Scene Reload Guard (`pt-undenoised-warm-daemon`):** On both RTX OptiX and Apple Metal, `Baku 0.7.5` exits cleanly with `INVALID_STATE: reload_digest_mismatch` (`SceneCompositorEffect.system_properties`), because Blender 5.3 mutates the removed Blender 4.5 compositor node non-idempotently on worker reload. Recorded honestly as `dnf`.
4. **OptiX vs. CUDA Scaling on 85,638 Geometry Nodes Instances:** On RTX PRO 6000, `Blender 4.5.18 LTS OptiX` takes `220.86s` vs. `4.5.18 CUDA` `60.88s` (`3.63x` slower due to heavy OptiX BVH/AS overhead on 85.6K instances). `Blender 5.2.2 OptiX` cuts that by `2.83x` to `77.92s`, while `Blender 5.2.2 CUDA` (`60.21s`) and `Angelo 3.0.0 CUDA` remain faster end-to-end on this 12-frame sweep.
