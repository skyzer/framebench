# FrameBench Asset Provenance (`ASSETS.md`)

Every media asset committed to this repository or referenced by canonical specs must have verified permissive licensing (CC0-1.0, SIL OFL-1.1, or original project-authored assets) and recorded SHA-256 hashes. No NonCommercial (NC) or NoDerivatives (ND) third-party assets are permitted.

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
| `web/assets/videos/t1_motion_v2.mp4` | Step 2 (`T1-A` Motion) | `960×540` | `CC0-1.0` | `27dcbcaca67e4e1fbe63bfbb368d00f3c213b13750799c2d2a3490c883dbc92e` |
| `web/assets/videos/t2_cad_turbofan_v4.mp4` | Step 1 (`T2` Parametric CNC Turbofan Cutaway showcase) | `960×540` | `CC0-1.0` | `cb7bfa0efde538f9ae9a49696b13f36be61b752c2ff775f648d01f173e79c9b1` |
| `web/assets/videos/t3_galleon_cycles_v3.mp4` | Step 3 (`T3-C` Dutch Galleon Cycles Metal) | `960×540` | `CC0-1.0` | `42f1af12bae0646b795e7a61b180fbf8e26d30c55804ad38a1aade265645c1f4` |
| `web/assets/videos/t3_galleon_eevee_v3.mp4` | Step 3 (`T3-C` Dutch Galleon EEVEE Next) | `960×540` | `CC0-1.0` | `6ca21976bedac87549a561856b024fb48b876882d6261812f0e7355a6bc884ac` |
| `web/assets/videos/t4_galleon_encode_v3.mp4` | Step 4 (`T4-B` Dutch Galleon Cinema Encode) | `960×540` | `CC0-1.0` | `f9403d3eed4388fc24b3aa2d31e474e3c92888b77a4cb598d8ed667e79fd788f` |

## Canonical SIL OFL 1.1 Fonts (`specs/t1-a-explainer-core/fonts/`)

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t1-a-explainer-core/fonts/IBMPlexSans.ttf` | Track 1 UI & captions (`opsz`-free) | `OFL-1.1` | `3b031aa4216174205bd8471f88a49b91f093169e9e87bd5262242bc5967fe2e3` |
| `specs/t1-a-explainer-core/fonts/JetBrainsMono-Regular.ttf` | Track 1 monospace telemetry | `OFL-1.1` | `e6fd0d7e91550b3ed2b735d4312474362c4716edc4fc0577a0f61ed782d5aed1` |

## Portable 3D & CAD Reference Assets (`specs/t2-*`, `specs/t3-*`)

- `specs/t2-a1-cad-corpus-32-cold/tasks/*.pipe` (32 parametric `.pipe` CAD part definitions): adapted from the open-source Bob CAD benchmark corpus under the **MIT License** (`LICENSES/MIT.txt`).

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t3-b-pbr-orbit-anim/scene.glb` | Track 3B portable glTF 2.0 PBR studio scene | `CC0-1.0` | `39750695e8fcf86fab5b171ebdc5b61a691394a2fc038641d1ef571698da6a02` |

### External Object-Storage Hero Worlds (`https://assets.framebench.ai/specs/`)

- `https://assets.framebench.ai/specs/t3-c-galleon-ocean-world/galleon_ocean_world.blend` (`42 MB`, SHA-256 `e5930c30bba6353513dfede38e41bd323395f4e184804b69758b09294e358389`): Combines PolyHaven `dutch_ship_large_01` (`CC0-1.0`), PolyHaven `venice_sunset` 2K HDRI (`CC0-1.0`), and procedural displaced 4 km ocean water + deck lights (`CC0-1.0`). Verified by SHA-256 on load in `harness/run_t3c_suite.py`.

*(Lossless benchmark ground-truth assets — FFV1/PNG sequences, CC0 WAV voiceovers, SIL OFL fonts, HDRIs, and Y4M sources — are stored in external releases/object storage at `assets.framebench.ai` and pinned by SHA-256 in `specs/*/assets.sha256`.)*
