# Smart SR portability audit: upstream PR 702 against the current source and the AMD path (M1)

Roadmap step `m1-r`, branch `research/amd-smart-sr`, base `c37eab68`. Audit only: no product code changed, nothing merged from the PR.
Scope: static source audit, shader compile, host-only algorithm run. **No GPU run, no RX 6700 XT run, no live session, no physical display.**

## 1. What PR 702 is

`Likely7/Veyra-NRVideo` pull 702, "feat(sr): smart SR: HDR10 / SDR quality repair, high bitrate / strong sharpening support, multi-feature fixes", author `circerio`, base `main` ← `circerio:smart-sr-hdr-text`, **open, 12 commits, not merged** (page read 2026-12-20). Raw diff `pull/702.diff`: 248,797 bytes, 32 files, SHA-256 `826b0bdf01ba1f4098220995157cee089b81a8725175d378aa1d2e37038c1e02`. The PR text says the author's own local build needed edits to `Hardware.cpp` and `VfgAmdDmlBackend.cpp` that are "not in this PR"; the diff touches neither.

It extends smart SR (already in this tree from PR #258, `docs/SMART_SR_DEV.md`):

- detection beyond bilinear: Lanczos-2 recognition, arbitrary render heights (`SmartSrKnots.hlsl`), dynamic-resolution following, a cross-graph memory of the settled height, a ceiling option (`smartSrLimit`: 1080 / 1440 / 1760 default / unlimited);
- HDR10 changes: the SR input becomes an SDR proxy of the PQ picture with an adaptive white (`SmartSrWhite.hlsl`, `SmartSrProxy` in `HdrColor.hlsli`), and a new restore pass (`SmartSrRestore.hlsl`) puts SR's change back on the HDR render;
- aligned-2x colour fix (`HeldChroma` in `SmartSrReduce.hlsl`);
- high bitrate (16..19) and streaming (21/23) RTX Video SR families allowed for smart SR, on native NGX 1.8.3.0 only.

## 2. Does it apply to this tree

`git apply --check pr702.diff` on `c37eab68`: exit 0, all 32 files, including `SmartSrReduce.hlsl` after this tree's own SR-6 LDS tiling (`0c6e5162`) and `Enhancement.cpp` after the SR-3 one-click (`5fc96216`). Applying cleanly is a text fact, not a build or behaviour fact: **the patched tree was not built or run here.**

Reproduce: `python -I scripts/audit/smart_sr_pr702_portability.py --pr-diff <pull/702.diff>` (result `failed=0`, 12 source assertions plus the apply check).

## 3. Portable algorithm versus NVIDIA-only execution

| Part | Verdict | Evidence |
|---|---|---|
| Descale / render-extent detection: `SmartSr.h` (inverse taps, Lanczos-2, knots, votes, white target), `SmartSrReduce/ProbeResidual/Knots/White.hlsl` | **Portable.** Plain D3D12 compute plus host C++; nothing NGX or CUDA in it. | `SmartSr.h` includes only the standard library and `ResolutionPlan.h`. Compiled and ran on the host (section 5). Shaders compile at `cs_6_0` (section 5). |
| `SmartSrRestore.hlsl` (SR-change restore) | **Portable code, but only meaningful behind a 10-bit SDR proxy fed to an SR that reads an input rect.** | Compiles at `cs_6_0`; 1024 threads and 30,468 B groupshared, inside the D3D12 limits (1024 threads, 32 KB). Its inputs are the proxy in/out of an SR pass: no AMD SR pass produces them today. |
| Smart SR execution: the single RTX Video SR pass with a per-call input rect, 10-bit proxy I/O on native `nvngx_vsr` 1.8.3.0 | **NVIDIA-only.** | `GraphDescription.h:239` requests smart SR only with `request.nvidiaAdapter`; `EnhanceGraph.cpp:926` resolves the 1.8.3.0 directory only for vendor `0x10DE`; `EnhanceGraph.cpp:967` requires `ngxVideoSr(...)`; `EnhancementSettings.h:150` (`videoSrRunsOn`) lets qualities 1..4 run only with `nvidia`. The PR widens the family check to `smartSrVideoSr` (adds 16..19, 21, 23), but those are NVIDIA-only too and its own text requires native NGX 1.8.3.0. |
| Settings, UI, presets, i18n, `smartSrLimit` preference | Vendor-neutral glue. | Limit is a shell preference, not a preset field (PR text; `EnhancementSettings.h` hunk). Not exercised here. |
| Export / still image | Not covered by smart SR before or after the PR. | `GraphDescription.h:239` excludes `stillImage` and `exportJob`; the PR leaves that line's other terms alone. |

Net: on an RX 6700 XT today smart SR stays off, before and after PR 702. The PR adds no AMD execution path and touches no AMD gate: the diff has no file matching `Vfg|Fsr4|AmdNr|Hardware.cpp|EffectAvailability|Amf` (script assertion), so the AMD VFG/NVIDIA VFG separation and the five-layer gate in `AGENTS.md` are untouched.

## 4. Verified SDK and backend compatibility (source facts; no AMD runtime run)

| Backend | Fact | Source | Smart-SR consequence |
|---|---|---|---|
| NGX RTX Video SR (`VideoSrBackend`) | `evaluate(..., inputWidth, inputHeight, ...)` reads a top-left input region; zero reads the whole input. NVIDIA runtime. | `include/veyra/ngx/VideoSrBackend.h:14` | The mechanism smart SR relies on; unavailable off NVIDIA. |
| FidelityFX FSR 3.x (`FsrSrBackend`) | Per-dispatch `renderSize`/`upscaleSize`; color texture may be larger than the render extent (`Width>=w`); created with a max ceiling. Temporal: needs motion and depth. | `src/gfx/FsrSrBackend.cpp:362`, `:390`, `:229` | Mechanically accepts a descaled top-left render rect. Whether temporal FSR on a descaled console frame gives a better picture is **unmeasured**. |
| AMF HQ scaler (`AmfVideoSrBackend`) | Created with fixed input and output extents; sync submit per frame (`submitGraph`). | `include/veyra/gfx/AmfVideoSrBackend.h:16`, `EnhanceGraph.cpp` `runSpatialSr` | A changing render extent would mean re-initialising it; not a drop-in rect consumer. |
| NIS (`NisScaler`) | In-graph spatial compute, fixed extents per graph. | `src/pipeline/NisScaler.cpp` | Not assessed for a per-frame rect. |
| FSR 4 ML (`Fsr4SrBackend`) | Header: "Strictly gated to Intel Arc (VendorId == 0x8086): NVIDIA and AMD are refused before loading any DLL"; runtime logs `non-Intel adapter ... refusing`. | `include/veyra/gfx/Fsr4SrBackend.h:6`, `src/gfx/Fsr4SrBackend.cpp:323` | **No FSR 4 path exists for RDNA2 in this tree, and none is assumed.** |

RX 6700 XT facts carried from the M0 report (`docs/RX6700XT_M0_BENCHMARK_BASELINE_2026-12-20.md` §1 and §5.1, produced by the prior attempt, **not re-run here**): `amd_fidelityfx_upscaler_dx12.dll` advertises only providers `3.1.5` and `2.3.4`; an explicit `--sr fsr4` request exits 1 without fallback. That is the only observed RDNA2 evidence; it shows FSR 4 is not offered by the installed provider on that card, nothing more. `docs/FSR4_ML_RX9000_2026-11-14.md` scopes FSR 4 ML to RX 9000.

## 5. Checks run (all unverified observations, scratch outputs not committed)

| Check | Command | Result |
|---|---|---|
| Vendor-gate and backend-contract assertions, diff applies, AMD files untouched | `python -I scripts/audit/smart_sr_pr702_portability.py --pr-diff pull702.diff` | `RESULT failed=0` (exit 0) |
| PR shaders compile as the project builds them | `dxc -T cs_6_0 -E main -O3 -Qstrip_debug -Qstrip_reflect` with Windows Kit 10.0.26100.0 `x64/dxc.exe` (the one `cmake/VeyraShaders.cmake` selects), on a scratch copy of `shaders/` with only the PR's `shaders/*` hunks applied | `SmartSrReduce`, `SmartSrRestore`, `SmartSrProbeReduce`, `SmartSrProbeResidual`, `SmartSrKnots`, `SmartSrWhite`, `HdrVideoSrRestore`, `ScaleBlit`: exit 0, 0 warnings. Current-tree baseline for the five that exist: exit 0. (An earlier try with the Kit 10.0.19041.0 `dxc` failed on `select`, an HLSL 2021 intrinsic; wrong compiler for this project.) |
| PR `SmartSr.h` runs on the host | `cl /std:c++20 /O2 /DPR702 /I <patched include> scripts/audit/smart_sr_host_check.cpp`, then run | exit 0. Inverse-tap self-check: bilinear 3840→1920 1.32e-4, →2560 6.43e-6, →1280 1.92e-4; aligned 2x 4.44e-5; Lanczos-2 3840→1920 2.75e-6, →2560 3.60e-6; HDR white target on a flat histogram 1000 nits, inside its 280..1000 clamp. |
| Baseline for the same header | same source without `-DPR702`, against this tree's `include/` | exit 0; bilinear and aligned values identical to the PR build to the printed digits, so the PR leaves the existing inverse taps unchanged. |

Not run, on purpose (verification policy: focused only): the full build, `veyra_effect_chain_tests` (the PR adds 212 lines to it), `veyra_sr_quality_tests` (needs the NGX runtime on an NVIDIA GPU), QML tests, any GPU or RX 6700 XT execution.

## 6. Risks if the PR is taken into this tree

| Risk | Likelihood / cost | Where | How to check |
|---|---|---|---|
| Shared files change for every adapter: `ScaleBlit.hlsl` now treats `encodeSrgb > 3.5` as the smart proxy white. | Low. Reviewed graph call sites pass −2..3 in that slot (`EnhanceGraph.cpp` around 5058 and 5084); not every `ScaleBlit` caller was enumerated, e.g. `NisScaler.cpp` not checked. | `shaders/ScaleBlit.hlsl` hunk | grep every `ScaleBlit` constant block before merging; run the NIS and HDR image-path tests. |
| `EnhancementSettings`/preset schema: new `smartSrLimit` field, `validSmartSrLimit` in validation. | Low-medium: load of a file with an unknown limit value fails validation. PR keeps it out of presets. | `EnhancementSettings.h`, `Preferences.cpp` | `veyra_repair_preset_tests`, `veyra_preset_library_tests`. |
| Behaviour drift from tree-local changes (SR-3 one-click, SR-6 LDS tiling) that the author never saw. | Text applies; semantics unproven. `SmartSrReduce.hlsl` compiles with the PR hunks in both the LDS and the legacy path. | `SmartSrReduce.hlsl`, `Enhancement.cpp` | Build, then `veyra_effect_chain_tests` and `OUT smart-hdr`/`smart-sdr` on an NVIDIA card. |
| Memory and probe cost on RDNA2: PR roughly doubles the probe slots (`kSmartSrProbes` 23 → 45: 22 candidates, the aligned probe, one sharp-probe slot, 22 sharp candidates) and adds `SmartSrKnots`, `SmartSrWhite` dispatches and readbacks. | Unmeasured on any AMD card; only matters if an AMD SR consumer is ever added. | `SmartSr.h` `kSmartSrProbes` | Prototype measurement under M2, not here. |

## 7. Conclusions and limits

1. PR 702's detection and descale code is host and compute code that compiles and, for the host part, runs without NVIDIA software. It is a reusable *input* for an AMD smart-SR experiment.
2. Everything that makes smart SR produce a picture today is NVIDIA NGX: the rect-reading SR call, the 10-bit proxy I/O on 1.8.3.0, the high-bitrate and streaming families. The PR keeps it that way, and no AMD gate changes.
3. For M2: FSR 3.x is the only SR backend in this tree whose contract plausibly takes a descaled top-left rect (per-dispatch render size, oversize color accepted); AMF needs a re-init per extent; FSR 4 ML is Intel-only here. Whether any of that improves quality or fits the frame budget on RDNA2 is open.
4. Not claimed: RDNA2 FSR 4 support (none, per source and the M0 provider inventory), any AMD smart-SR result, PR 702 behaviour after merge, physical display validation.
5. The PR is a moving upstream target (open, unmerged); this audit is of its diff at the SHA-256 above.

Files added: this note, `scripts/audit/smart_sr_pr702_portability.py`, `scripts/audit/smart_sr_host_check.cpp`.
