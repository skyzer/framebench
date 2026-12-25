# FrameBench Asset Provenance (`ASSETS.md`)

Every media asset committed to this repository or referenced by canonical specs must have verified permissive licensing (CC0-1.0, SIL OFL-1.1, or original project-authored assets) and recorded SHA-256 hashes. No NonCommercial (NC) or NoDerivatives (ND) third-party assets are permitted.

## Brand Identity Assets (`web/assets/brand/`)

Original FrameBench Swiss geometric viewfinder + stepped F-monogram icon, horizontal wordmark lockup, and OpenGraph social card, released under **CC0-1.0**.

| File | Usage | Resolution | License | SHA-256 |
|---|---|---:|---|---|
| `web/assets/brand/framebench_icon_v1.svg` | Vector app icon & browser favicon | `64×64` SVG | `CC0-1.0` | `eb907f0fa09906e823b4250c8db5654bd5677bb39a57cbe2334ccd71f26f8607` |
| `web/assets/brand/framebench_icon_v1.png` | Raster app icon & touch icon | `512×512` | `CC0-1.0` | `2c419fbec493fc13c5bca418dc1bae7ced34957a5cf6d3285fb3e306a54f28aa` |
| `web/assets/brand/framebench_logo_v1.svg` | Horizontal brand lockup SVG | `320×64` SVG | `CC0-1.0` | `a0e7c58b92584f29a61c9ead6bfa6f712b57c0b0a6209a67dae7fda7d1c9376f` |
| `web/assets/brand/framebench_logo_v1.png` | Horizontal brand lockup PNG | `1200×320` | `CC0-1.0` | `47438de92e101d1c1eee340379bb3a15697e9f970bc2da5371d7adc8bbf01c0e` |
| `web/assets/brand/framebench_og_v1.png` | Social / OpenGraph preview card | `1200×630` | `CC0-1.0` | `f851cf33d81ea4cc7db86bb5da6bf72f97a0f50ba95d8d002123af3936744508` |

## Web Frontend Preview Visuals (`web/assets/`)

The 4 track preview illustrations below are original project-authored schematic visuals created for the `v0.1` draft preview UI prior to live `v0.1` lossless reference generation. They are released under **CC0-1.0** for use within FrameBench.

| File | Track | Resolution | License | SHA-256 |
|---|---|---:|---|---|
| `web/assets/t1_explainer_ref.jpg` | Track 1 (`T1-A`) | `1280×720` | `CC0-1.0` | `ef573285bea1e96384c502787da2442a91bdd7668ef9d59dc12bc027113ab47f` |
| `web/assets/t2_cad_assembly_ref.jpg` | Track 2 (`T2-A1`) | `1280×720` | `CC0-1.0` | `7e76e486bfef54292fe3f8c17024ae2aed26c09ca93616acc18850d0e9a8d8d2` |
| `web/assets/t3_pathtrace_ref.jpg` | Track 3 (`T3-B`) | `1280×720` | `CC0-1.0` | `8392a478e55bf9b1ef83cf5211e02adfc26cc904033f5e8ef62bb12b994a022d` |
| `web/assets/t4_encode_ref.jpg` | Track 4 (`T4-A`) | `1280×720` | `CC0-1.0` | `bea1754d8b6b7e5f8dd1c8c42573ac6d389156ae2b3c8cab832b919d20364abe` |

## Web Frontend Looping Benchmark Outputs (`web/assets/videos/`)

Lightweight H.264 looping preview clips derived directly from FrameBench's own `CC0-1.0` / `MIT` benchmark specs and rendered outputs so visitors can see every benchmark job in motion (including the real Cycles Metal vs. EEVEE Next parity comparison).

| File | Track | Resolution | License | SHA-256 |
|---|---|---:|---|---|
| `web/assets/videos/t1_motion_v2.mp4` | Step 2 (`T1-A v1.0.0` Motion archive) | `960×540` | `CC0-1.0` | `27dcbcaca67e4e1fbe63bfbb368d00f3c213b13750799c2d2a3490c883dbc92e` |
| `web/assets/videos/t1_motion_v3.mp4` | Step 2 (`T1-A v1.1.0` Motion with 6-stripe frosted glass blur σ=12px) | `960×540` | `CC0-1.0` | `a21c82635c1d13d39663a85d9e581cc2d99340c1d0217b61d992798d1d538069` |
| `web/assets/videos/t2_cad_turbofan_v4.mp4` | Step 1 (`T2-B` Parametric CNC Turbofan Cutaway) | `960×540` | `CC0-1.0` | `cb7bfa0efde538f9ae9a49696b13f36be61b752c2ff775f648d01f173e79c9b1` |
| `web/assets/videos/t3_galleon_cycles_v3.mp4` | Step 3 (`T3-C` Dutch Galleon Cycles Metal) | `960×540` | `CC0-1.0` | `42f1af12bae0646b795e7a61b180fbf8e26d30c55804ad38a1aade265645c1f4` |
| `web/assets/videos/t3_galleon_eevee_v3.mp4` | Step 3 (`T3-C` Dutch Galleon EEVEE Next) | `960×540` | `CC0-1.0` | `6ca21976bedac87549a561856b024fb48b876882d6261812f0e7355a6bc884ac` |
| `web/assets/videos/t4_galleon_encode_v3.mp4` | Step 4 (`T4-B` Dutch Galleon Cinema Encode) | `960×540` | `CC0-1.0` | `f9403d3eed4388fc24b3aa2d31e474e3c92888b77a4cb598d8ed667e79fd788f` |
| `web/assets/videos/cmp_t1_motion_fframes_vs_playwright_v1.mp4` | Visual Proof Tab 2 archive (`T1-A v1.0.0` fframes vs. Playwright packed side-by-side) | `1920×540` | `CC0-1.0` | `547270a3a4624f586a1c48574c00c2f99e75ca8cd3b4801319cfc56d350fab2f` |
| `web/assets/videos/cmp_t1_motion_fframes_vs_vork_v2.mp4` | Visual Proof Tab 2 (`T1-A v1.1.0` fframes 1.5.0 vs. Vork 0.9.4 2D packed side-by-side) | `1920×540` | `CC0-1.0` | `5403856c2097b9d296dda749155fe372980a1edd8ba49a36ae3c4fc9950fe51d` |
| `web/assets/videos/cmp_t1_motion_fframes_vs_kinetograph_v1.mp4` | Visual Proof Tab 2 (`T1-A v1.1.0` fframes 1.5.0 vs. Kinetograph 0.4.4 Skia GPU HTML packed side-by-side) | `1920×540` | `CC0-1.0` | `7e939848b28cc8d9cd23d2a0ebe4de4ecd7b399723f31ee0cd2b8938a417e6ea` |
| `web/assets/videos/cmp_t1_motion_kinetograph_vs_givemotion_v1.mp4` | Visual Proof Tab 2 (`T1-A v1.1.0` Kinetograph 0.4.4 Skia GPU HTML vs. givemotion 0.1.9 Chromium packed side-by-side) | `1920×540` | `CC0-1.0` | `97077a63a244af8fc8da46eab008178c0f5be5379d2bfcecbc97b3754855412c` |
| `web/assets/videos/cmp_t1_motion_fframes_vs_playwright_v2.mp4` | Visual Proof Tab 2 (`T1-A v1.1.0` fframes 1.5.0 vs. Playwright 1.58.0 packed side-by-side) | `1920×540` | `CC0-1.0` | `50a0363cac8d8b9df091e34561e94327b8c6c5934c65069dd10ab9df8ede66f7` |
| `web/assets/videos/cmp_t2_turbofan_bob_vs_blender_v1.mp4` | Visual Proof Tab 1 archive (`T2-B` Bob 0.1.0 vs. Blender Turbofan `.glb` packed side-by-side) | `1920×540` | `CC0-1.0` | `d349c214f8b332d6bb612aa9a88e5b64b6f7aef1d31df5a35d80ac3049b1b64e` |
| `web/assets/videos/cmp_t2_turbofan_bob10_vs_blender_v2.mp4` | Visual Proof Tab 1 (`T2-B` Bob 1.0 `16b848e5` vs. Blender 5.2.2 Turbofan `.glb` packed side-by-side) | `1920×540` | `CC0-1.0` | `eae6c3e65fb9bd5607cdd2e5be086f7d7fd764581a9e0d9ad4090a95a9fe7fce` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_vork_v1.mp4` | Visual Proof Tab 3 (`T3-C` RTX PRO 6000 Cycles OptiX 64 spp vs. Vork 0.9.4 Vulkan `std/path` 64 spp packed side-by-side) | `1920×540` | `CC0-1.0` | `100946cf176d39c23436729df1e0319449aa759a1d3473ec8583c775dc9bb595` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_eevee_v1.mp4` | Visual Proof Tab 3 (`T3-C` Cycles vs. EEVEE Galleon preview packed side-by-side) | `1920×540` | `CC0-1.0` | `265785e0eccb758a95bb668d16af306d4aff8ab52a89cdd070876925d85fc04d` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_eevee_m5_v2.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra Cycles Metal vs. default EEVEE Next packed side-by-side) | `1920×540` | `CC0-1.0` | `d1deaecdaa0736dd18ec95698885ebb3c50979ae73a3fc6228257f71db1ee1a1` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_threert_hybrid_v3.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra Cycles Metal vs. ThreeRT Hybrid Ultra packed side-by-side) | `1920×540` | `CC0-1.0` | `4fc7555bc3144843414a79081411fc1c41cf43c1ccbf4bf3cb2c7d8f65905012` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_bob_metal_v1.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra Cycles Metal 64 spp vs. Bob 1.0 Metal RT PR #84 64 spp undenoised packed side-by-side) | `1920×540` | `CC0-1.0` | `7208a319c3a397fc7f65991e97ff2bb4837bbac287a965463c5449852d2c3306` |
| `web/assets/videos/cmp_t3_galleon_threert_hybrid_vs_threejs_v3.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra ThreeRT Hybrid Ultra vs. Three.js r187 WebGL2 packed side-by-side) | `1920×540` | `CC0-1.0` | `9845a9a7750a061e0691f11457d27d36e88f0b067d8ba989ee94b7493dbf8167` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_threert_path_v3.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra Cycles Metal vs. ThreeRT PathTraced 4×16 spp denoised packed side-by-side) | `1920×540` | `CC0-1.0` | `196cfdffc42e8e8f752383f21710929c826908ab4a69242c0087c64ee85aaf5e` |
| `web/assets/videos/cmp_t3_galleon_cycles_vs_crucible_v1.mp4` | Visual Proof Tab 3 (`T3-C` Apple M5 Ultra Cycles Metal 64 spp vs. Crucible 0.32.1 Glaze WebGL2 AgX packed side-by-side) | `1920×540` | `CC0-1.0` | `72e92ad020da3a02f5072e4b3c00e48bd922a39967bc7f974cd68e98f7c48f08` |
| `web/assets/videos/cmp_t4_encode_av1_vs_x264_v1.mp4` | Visual Proof Tab 4 (`T4-B` AV1 NVENC vs. libx264 2× macro crop `960×540 @ 520,440`) | `1920×540` | `CC0-1.0` | `ec03c5552a263eb3d217b093e0b4bb78f4e42bb23197699a5b075ee9f2b79ea9` |
| `web/assets/cmp_t4_still_f60_v1.png` | Visual Proof Tab 4 lossless decoded frame #60 (`AV1 NVENC` vs. `libx264` 2× macro crop) | `1920×540` | `CC0-1.0` | `0a481b7a292880d3bdfbb1f038dfcb61054db614429c966b7e810e32c53b1e54` |
| `web/assets/videos/t5_pilot_t5p-01-orbital-telemetry_cond-a-baseline_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-01` Condition A baseline preview) | `960×540` | `MIT` | `fc7da1c79d904464f6ed5144d47d51eb3f915701d61251b5fc6ca55cf2954058` |
| `web/assets/videos/t5_pilot_t5p-01-orbital-telemetry_cond-b-nano-skill_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-01` Condition B `+ nano-code2video` preview) | `960×540` | `MIT` | `e88a31748977b0dabae40c7c4558aa81bb2306a0abb3eac260d8586f223bdf2e` |
| `web/assets/videos/t5_pilot_t5p-02-wave-interferometer_cond-a-baseline_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-02` Condition A baseline preview) | `960×540` | `MIT` | `e911e109bafded65444cf49f08709c46e4a23c76808990dab15fd8ac557a7f69` |
| `web/assets/videos/t5_pilot_t5p-02-wave-interferometer_cond-b-nano-skill_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-02` Condition B `+ nano-code2video` preview) | `960×540` | `MIT` | `c4666eeb65f64076ed10e14c3d6975c3f2a9f10f24de7038a97845f9ec4e1809` |
| `web/assets/videos/t5_pilot_t5p-03-throughput-lattice_cond-a-baseline_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-03` Condition A baseline preview) | `960×540` | `MIT` | `b952b49e16b1261669977393206c7bdc28850f73a54dd4e30a819fcce26c4753` |
| `web/assets/videos/t5_pilot_t5p-03-throughput-lattice_cond-b-nano-skill_v1.mp4` | Track 5 RFC-001 Pilot (`t5p-03` Condition B `+ nano-code2video` preview) | `960×540` | `MIT` | `a17ebb7f4298443791fe1526999f9428c62f37e41862cf651b890c384393397e` |
| `web/assets/videos/t5_pilot_t5p-03-throughput-lattice_cond-c-nanolized_v2.mp4` | Track 5 RFC-001 Pilot (`t5p-03` Condition C Claude rewrite of B + `bwrap` `nanolize product-compare` preview) | `960×540` | `MIT` | `a17ebb7f4298443791fe1526999f9428c62f37e41862cf651b890c384393397e` |

## Canonical SIL OFL 1.1 Fonts (`specs/t1-a-explainer-core/fonts/`)

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t1-a-explainer-core/fonts/IBMPlexSans.ttf` | Track 1 UI & captions (`opsz`-free) | `OFL-1.1` | `3b031aa4216174205bd8471f88a49b91f093169e9e87bd5262242bc5967fe2e3` |
| `specs/t1-a-explainer-core/fonts/JetBrainsMono-Regular.ttf` | Track 1 monospace telemetry | `OFL-1.1` | `e6fd0d7e91550b3ed2b735d4312474362c4716edc4fc0577a0f61ed782d5aed1` |

## Portable 3D & CAD Reference Assets (`specs/t2-*`, `specs/t3-*`)

- `specs/t2-a1-cad-corpus-32-cold/tasks/*.pipe` (32 parametric `.pipe` CAD part definitions): adapted from the open-source Bob CAD benchmark corpus under the **MIT License** (`LICENSES/MIT.txt`).

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t2-b-turbofan-cad-assembly/turbofan_jet_engine.pipe` | Track 2B 19-assembly CNC Turbofan Jet Engine Cutaway (.pipe CSG spec) | `CC0-1.0` | `208efa5335bf26ff2e874d211325573d85198284584ef6011abed2bd97aa2c77` |
| `specs/t2-b-turbofan-cad-assembly/turbofan_bpy.py` | Track 2B matching Blender bpy 19-assembly CNC Turbofan generator | `CC0-1.0` | `18ab94e62baae7d04c024a3b139ba531267fe35c8c64de31e7223b4d37c58807` |
| `specs/t3-b-pbr-orbit-anim/scene.glb` | Track 3B portable glTF 2.0 PBR studio scene | `CC0-1.0` | `39750695e8fcf86fab5b171ebdc5b61a691394a2fc038641d1ef571698da6a02` |
| `specs/t4-b-cinema-encode-pareto/vmaf_v0.6.1neg.json` | Pinned Netflix `libvmaf` `v0.6.1neg` perceptual quality model | `BSD-2-Clause-Patent` | `1fcda193aaa2a3136471b7516b3c5dc344546c05fcde2d58609f8c60a2387392` |

### External Object-Storage Hero Worlds & Lossless Sources (`https://assets.framebench.ai/specs/`)

- `https://assets.framebench.ai/specs/t3-c-galleon-ocean-world/galleon_ocean_world.blend` (`42 MB`, SHA-256 `e5930c30bba6353513dfede38e41bd323395f4e184804b69758b09294e358389`): Combines PolyHaven `dutch_ship_large_01` (`CC0-1.0`), PolyHaven `venice_sunset` 2K HDRI (`CC0-1.0`), and procedural displaced 4 km ocean water + deck lights (`CC0-1.0`). Verified by SHA-256 on load in `harness/run_t3c_suite.py` and pinned in `specs/t3-c-galleon-ocean-world/assets.sha256`.
- `https://assets.framebench.ai/specs/t4-b-cinema-encode-pareto/t4_galleon_120f.y4m` (`356 MB`, SHA-256 `685ab4a8483aa9703f24feac46d6d676316185f86ae2b76221826355fa99cbc7`): 120-frame `1920×1080 @ 30 fps` BT.709 YUV420p Dutch Galleon sunset ocean cinema sequence (`CC0-1.0`) with subtle 35mm sensor grain used for `t4-b-cinema-encode-pareto`. Pinned in `specs/t4-b-cinema-encode-pareto/assets.sha256`.

### Per-Track Asset SHA-256 Manifests (`specs/*/assets.sha256`)

Every benchmark track commits a reproducible `assets.sha256` manifest pinning local spec scripts, fonts, `.pipe` definitions, and external R2 ground-truth archives:
- `specs/t1-a-explainer-core/assets.sha256` (T1-A v1.1.0 spec, reference renderer, mutation generator, calibration script, and SIL OFL fonts)
- `specs/t2-a1-cad-corpus-32-cold/assets.sha256` (all 32 `.pipe` part specs + `blender_tasks.py`)
- `specs/t2-b-turbofan-cad-assembly/assets.sha256` (19-assembly CNC Turbofan `.pipe` + `turbofan_bpy.py`)
- `specs/t3-b-pbr-orbit-anim/assets.sha256` (legacy T3-B spec + `scene.glb`)
- `specs/t3-c-galleon-ocean-world/assets.sha256` (`spec.json` + external `galleon_ocean_world.blend`)
- `specs/t3-d-relay-station/assets.sha256` (`spec.json` only; upstream `NVlabs/nanolize` orphan branch `code2video-relay-station@3c743669` is built locally from upstream and **not redistributed** on GitHub or Cloudflare R2 pending an explicit branch `LICENSE` file; see `docs/rfcs/RFC-003-t3d-relay-station.md`)
- `specs/t4-b-cinema-encode-pareto/assets.sha256` (`spec.json` + pinned `vmaf_v0.6.1neg.json` + external `t4_galleon_120f.y4m`)
