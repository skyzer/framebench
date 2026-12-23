# Track 3D (`t3-d-relay-station`) Supporting Diagnostic Logs

This file retains the raw controlled diagnostic outputs supporting the empirical observations in `docs/rfcs/RFC-003-t3d-relay-station.md`. No upstream scene files or renders are redistributed here.

## 1. Static Compositor Node Inspection (`Blender 5.2.2` on `scene_s1.blend`)

Inspecting `scene.compositing_node_group` after opening unmodified `scene_s1.blend` (`SHA-256 26d958e9df60...` from `NVlabs/nanolize@3c743669`) in Blender `5.2.2`:

```text
('FILM_lens_circle', 'NodeUndefined')
ACTIVE_VOLUME_LINKS: []
DRIVERS: 0
```

In Blender `4.5.18 LTS`, `FILM_lens_circle` resolves as `CompositorNodeTexture`. Hypothesis: removal of `CompositorNodeTexture` in Blender 5.0 breaks the vignette node graph and shifts rendered frames darker (`Blender 5.2.2 OptiX` vs `192 spp` `Blender 4.5.18 LTS` ref: `luma_ssim_non_text_min = 0.8980 < 0.91543`, `luma_ssim_text_roi_median = 0.8693 < 0.90870`, `accent_delta_e2000_median = 7.2148`).

## 2. Five-Run Fresh-Process Determinism Matrix (`Blender 5.2.2 CUDA`, Frame 56, `16 spp`)

Running 5 independent fresh-process launches (`r0..r4`) of unmodified `scene_s1.blend` at frame `56` (`seed=0`, `use_animated_seed=False`, `use_adaptive_sampling=False`, `use_denoising=False`, `samples=16`, `1920x1080`) yielded the following pairwise pixel Mean Absolute Difference (MAD, 0-255 scale):

```text
r0: 0.0000 0.9449 0.9449 0.0000 0.9449
r1: 0.9449 0.0000 0.0000 0.9449 0.0000
r2: 0.9449 0.0000 0.0000 0.9449 0.0000
r3: 0.0000 0.9449 0.9449 0.0000 0.9449
r4: 0.9449 0.0000 0.0000 0.9449 0.0000
DIFF r0 vs r1: count(>50)=1444, x=[0..1919], y=[98..1079], mean_x=1127.5, mean_y=869.0
```

Across 6 independent fresh launches of `evaluated_depsgraph_get().object_instances` at frame `56` (`85,638` evaluated instances), `CHANGING_OBJECTS: 0` (all instance world matrices were identical). At `64 spp` across frames `55..58` (`Blender 5.2.2 OptiX`, 2 fresh launches):

```text
frame 55: ssim2x=0.996691 mad=0.6334 max=70  gt2=9.27%
frame 56: ssim2x=0.981953 mad=1.0969 max=175 gt2=13.53%
frame 57: ssim2x=0.996742 mad=0.6221 max=89  gt2=9.06%
frame 58: ssim2x=0.996785 mad=0.6117 max=80  gt2=8.88%
```

These diagnostic measurements show discrete two-state variation across fresh launches (`0.0000` MAD within `{r0, r3}` and within `{r1, r2, r4}`, `0.9449` MAD across groups), consistent with `T3-D` receipts clustering near `det = 0.9656-0.9660` (opposite states) vs `det = 0.9856-0.9859` (same state). The exact internal Cycles or scene-graph mechanism responsible for the discrete flip remains a hypothesis pending upstream investigation.

## 3. Baku `0.7.5` Verbatim Reload Error (`exit 5`)

Running `ba --runtime-dir <isolated> render.sequence` on unmodified `scene_s1.blend` with Baku `0.7.5` (both `darwin-arm64` Metal and `linux-x64` OptiX) exits with code `5` and emits:

```text
INVALID_STATE: reload_digest_mismatch: scenes 'Scene' changed at SceneCompositorEffect.system_properties (block 2658); expected b3f31fe3f45bbec7, got 82df7aed4f49701d
```

Hypothesis: Baku's internal Blender `5.3` worker mutates the Blender 4.5 `CompositorNodeTexture` (`NodeUndefined`) compositor block non-idempotently across reload, triggering Baku's strict replica digest check.
