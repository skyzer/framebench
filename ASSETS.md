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

## Canonical SIL OFL 1.1 Fonts (`specs/t1-a-explainer-core/fonts/`)

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t1-a-explainer-core/fonts/IBMPlexSans.ttf` | Track 1 UI & captions (`opsz`-free) | `OFL-1.1` | `3b031aa4216174205bd8471f88a49b91f093169e9e87bd5262242bc5967fe2e3` |
| `specs/t1-a-explainer-core/fonts/JetBrainsMono-Regular.ttf` | Track 1 monospace telemetry | `OFL-1.1` | `e6fd0d7e91550b3ed2b735d4312474362c4716edc4fc0577a0f61ed782d5aed1` |

## Portable 3D & CAD Reference Assets (`specs/t2-*`, `specs/t3-*`)

- `specs/t2-a1-cad-corpus-32-cold/tasks/*.pipe` (32 parametric `.pipe` CAD part definitions): adapted from the open-source Bob CAD benchmark corpus under the **MIT License** (`LICENSES/MIT.txt`).

| File | Usage | License | SHA-256 |
|---|---|---|---|
| `specs/t3-b-pbr-orbit-anim/scene.glb` | Track 3 portable glTF 2.0 PBR studio scene | `CC0-1.0` | `39750695e8fcf86fab5b171ebdc5b61a691394a2fc038641d1ef571698da6a02` |

*(Lossless benchmark ground-truth assets — FFV1/PNG sequences, CC0 WAV voiceovers, SIL OFL fonts, HDRIs, and Y4M sources — are stored in external releases/object storage at `assets.framebench.ai` and pinned by SHA-256 in `specs/*/assets.sha256`.)*
