# M9: NoExcuse FG/SR offline feasibility on RX 6700 XT (RDNA2)

Date: 2026-12-21. Feasibility report only: no integration, release, install or source change. These are the implementer's observations, not QA. Licence readings are an engineering reading, not legal advice.

## 1. Verdict

| Question | Verdict |
|---|---|
| NoExcuse-FG usable in Veyra | **No-go.** Licence, AMD binary terms and runtime patching block it. Its quality and cost on video are **unmeasured** (it was not built or run). |
| NoExcuse-SR usable in Veyra | **No-go**, for the same reasons. Its quality and cost on RDNA2 are **unmeasured**. |
| A newer ML upscaler for decoded video on this card | **Available without NoExcuse.** Veyra's existing FSR path loads AMD's official FSR 4.1.2 provider and processes decoded frames with estimated or zero motion. |
| Does official FSR 4.1.2 improve on what Veyra has | **Better than FSR 3.1, not shown better than NIS.** On one synthetic clip it beat FSR 3.1 by 1.3-2.6 dB PSNR with fewer artifacts, for about +1 ms per 1440p SDR frame. NIS scored slightly higher and cost about 1/5 as much in the SR stage. |
| 30 fps video to 3x on this card | VFG **Medium** fits the 33.3 ms pair budget offline (also with SR to 1440p). VFG **High** does not (about 53-57 ms). |

## 2. Upstream pins and licence

| Repository | Audited HEAD | Latest release (tag commit) | Release zip SHA-256 (GitHub API digest, not downloaded) |
|---|---|---|---|
| <https://github.com/versodv/noexcuse-fg> | `01fdd9cf63aae7f43e5177b0532a231b84d3bf72` | `v1.5.9.2` (`0ccf7c4047569b049217f188dab1ce945c8f5d42`) | `53c01fb9225455491968b80ccfb77e26316f752aaa70f8b5ea9cda16a90fdc09` |
| <https://github.com/versodv/noexcuse-sr> | `92156e5ad54f72b775c62042f27f8d0836e6b663` | `v2.2.2` (`6ca0707f36fd6e242aa7e08261fd6d05236f0d97`) | `623193e3ac883dcc4cbb22fc1aa1cf86ec7302312ec7036cc64be464c7218291` |

Both `LICENSE` files: "Source-Available License - All Rights Reserved, Copyright (c) 2026 versodv".

- Permitted: viewing and audit (1a); cloning and compiling "solely for your own personal, non-commercial, single-player use on hardware you own" (1b); using official releases for personal, non-commercial use (1c); forking to submit pull requests upstream (1d).
- Prohibited without written permission: redistribution (2a); "Copy, extract, adapt, or integrate any portion of the Software into another mod, wrapper, loader, tool, or software project" (2b); distributing derivatives (2c); commercial use (2d).
- `third_party/ffx_sdk/` headers stay under AMD's MIT terms.
- History: NoExcuse-FG was MIT up to tag `v1.5.5.1` (`795c5c85e5bbc1c87328dd7a438d011c8e6ba51e`); `v1.5.5.2` onward is the licence above, and its section 3 leaves earlier MIT releases under MIT. NoExcuse-SR has never been MIT. The old MIT commits do not change the result: MIT covers the author's code, not AMD's shaders that the code depends on transforming.

AMD FidelityFX SDK 2.4.0 (commit `7539ae8b6568ad29ed78a753404351daf3b5cca7`), `docs/license.md`, covering the signed DLLs: binary redistribution is allowed with the notice, and "No reverse engineering, decompilation, or disassembly of this Software is permitted."

## 3. What the two projects are

Both are DLL proxies that replace an AMD FidelityFX DLL next to a DX12 game. Neither takes video files or decoded frames as a product feature.

| | NoExcuse-FG | NoExcuse-SR |
|---|---|---|
| Replaces | `amd_fidelityfx_framegeneration_dx12.dll` (or `version`/`dxgi`/`d3d12` proxy for single-DLL games) | `amd_fidelityfx_upscaler_dx12.dll` |
| Model | AMD FSR ML frame generation `4.0.2.4555` | AMD FSR upscaling `4.1.2.4555` |
| Inputs | FFX API: present/HUD-less colour, depth, motion vectors, jitter, camera. 3x-6x comes from its own swapchain/`Present` layer and a DLSS-G bridge | FFX upscale dispatch: colour, depth, motion vectors, jitter |
| Local requirements | User-supplied AMD DLL, `dxc.exe`, a shader pack built on the PC | Same |
| Stated RDNA2 support | Four profiles; README lists an RX 6700 XT among tested Cyberpunk 2077 cards | Implemented; `docs/ARCHITECTURE.md` says it has "not yet been benchmarked on physical RDNA 2 hardware" |

**Game hooks vs decoded video.** The API boundary is FFX, not a specific game, so a host that already calls FFX (as Veyra does) could in principle supply synthesized depth and motion. That is an inference from source; it was not tried. The `[Home]` menu, pacer patches, HUD handling, Anti-Lag 2 and swapchain multi-frame path are game features. Veyra's FSR FG uses an independent dispatch context with no FFX swapchain, so the 3x-6x swapchain path would not apply as it stands (also inference).

**Upstream performance claims (not reproduced).** FG: RX 6800 at 1440p, `FAST 50%` 2.81 ms; the author's own table puts the FAST profiles far below native fidelity (26.96 dB vs 49.32 dB SDR). SR: 14%-53% lower GPU time than AMD's 4.1.2, measured on an RX 7800 XT (RDNA3). Neither transfers to this card without measurement.

## 4. Why neither was built or run

1. **The RDNA2 path needs AMD's shaders disassembled and rewritten.** FG `scripts/setup_shaders.ps1:683-712` prints "Extracting mlfi_4k_* shaders & disassembling locally" and runs `dxc -dumpbin` on them. SR `src/fsr412_transpiler.cpp` captures AMD's shaders and runs `dxc -dumpbin` (lines 511, 650, 664) before compiling replacements. This conflicts with the AMD term quoted above, and the NoExcuse licence cannot grant that.
2. **They patch a proprietary runtime in memory.** FG `src/wrapper.cpp:801-828` overwrites AMD's RDNA4 gate (RVA `0x1060B0`) and a Windows 11 check (RVA `0xF3051`) and hooks device vtables (`1774-1808`). SR `src/proxy_dll.cpp:1323-1346` and `1498-1502` patch device and command-list vtables. This task forbids injection into proprietary runtimes.
3. **Using them in a Veyra harness is at best unclear** under clause 2b and the "single-player use" wording of 1b. The task rule for unclear licensing is no experiment.

A missing runtime is **not** the blocker: the SDK's signed frame generation DLL has SHA-256 `E6843252F58B0341A0D80F6A20BC0D840643EE95BC48C22CAC08745344577BB6`, exactly the value FG expects (`src/wrapper.cpp:289`).

Clause 1c means this is not a finding that someone may not use an official release in their own game. That use is outside Veyra and was not assessed.

## 5. Official AMD support on this card

- AMD lists FSR Upscaling 4.1.2 for RX 9000, 7000 and **6000** series, added for RX 6000 in 4.1.2 (October 2026): <https://gpuopen.com/amd-fsr-upscaling/>. Third-party coverage gives Adrenalin 26.10.1 as the first driver ([TheFPSReview](https://www.thefpsreview.com/2026/10/23/amd-adrenalin-26-10-1-brings-fsr-4-1-to-the-radeon-rx-6000-series-months-ahead-of-schedule/)); this host has 26.12.1.
- AMD ML frame generation still requires RX 9000 or newer; RX 6000 gets the analytical FSR fallback: <https://gpuopen.com/amd-fsr-framegeneration/>. Here the FG provider inventory listed only `3.1.6`.
- Upscaler inventory here: `4.1.2`, `3.1.6`, `2.3.4`.

This **supersedes** the "FSR 4 ML rejected on RDNA2" row in `docs/AMD_SR_BACKEND_FEASIBILITY_2026-12-20.md`, which listed only `3.1.5`/`2.3.4` with the runtime used then. The hint at `qml/Veyra/SrStageEditor.qml:238` ("locking FSR 4 needs RX 9000") looks outdated for upscaling. The Intel-Arc-only `Fsr4SrBackend` is a different path and was not tested.

## 6. Measurements (official paths only)

### Setup

- AMD Radeon RX 6700 XT (`0x1002:0x73DF`), driver `32.0.21045.35002`; Ryzen 9 5900X; Windows `10.0.26300`.
- Existing `veyra_amd_offline_bench.exe` from the Experimental build, SHA-256 `2ac423dc52d3dc5870d34940465592b204a6b73509e328c15b598d42619616ce`. Nothing was rebuilt; the source checkout read for flags is at `51382cee`, and binary-to-commit correspondence was not verified.
- Run from a private copy (exe, shaders, `runtime`, `runtime_local`). AMD DLLs: loader `E2191D3C...1ECB`, upscaler `4.1.2.4555` `AAD4FCCC...ACE`; the signed `4.0.2.4555` frame generation DLL (AMD signature valid) was added to the **scratch copy only**.
- Five repetitions per configuration, order reversed on even repetitions. Other GPU use before each repetition: desktop compositor and a browser, about 5-9% each. No GPU clock or power logging.
- Short clips: the existing 12-frame synthetic corpus, warmup 2, measure 8. Long clips: the same generator at 72 frames, warmup 12, measure 58. 1080p30; `--preload` removes decode from timing.

```
veyra_amd_offline_bench --bench --input <clip> --json-out <f> --log-file <f> --preload --warmup-frames 12 --measure-frames 58 <config>
  SR:    --sr nis|fsr31|fsr4 --sr-target qhd --sr-motion zero|flow --fg off
  FG:    --sr off --fg fsr31   |   --sr off --fg vfg-med|vfg-high --fg-mult 3
  SR+FG: --sr fsr31|fsr4 --sr-target qhd --sr-motion flow --fg vfg-med|vfg-high --fg-mult 3
veyra_amd_offline_bench --generate-corpus <dir> --ffmpeg <ffmpeg> --frames 72 --fps 30   (quality truth: --width 2560 --height 1440 --frames 30)
```

All 135 matrix runs and 15 NIS-session runs exited 0 and passed with 0 process errors. The matrix also had 0 invalid FG frames, no device removal, expected SR/FG work counts, and one output hash per configuration across repetitions. The D3D12 debug layer was enabled only on three smoke runs (FSR 3.1 flow, FSR 4 flow, FSR 3.1 FG): 0 errors.

### SR cost, long SDR clip, 1080p to 1440p (ms, median of 5 [range])

| Config | SR stage | Whole graph | Peak VRAM delta MiB |
|---|---|---|---|
| SR off | - | 0.37 [0.37-0.37] | 68 |
| NIS (spatial; optical flow does not run) | 0.48 [0.36-0.59] | 0.67 [0.53-0.79] | 141 |
| FSR 3.1.6, zero motion | 1.26 [1.26-1.26] | 1.43 [1.43-1.43] | 324 |
| FSR 4.1.2, zero motion | 2.32 [2.32-2.32] | 2.52 [2.52-2.52] | 354 |
| FSR 3.1.6, flow | 1.29 [1.29-1.29] | 1.86 [1.85-1.87] | 342 |
| FSR 4.1.2, flow | 2.32 [2.31-2.32] | 2.90 [2.90-2.90] | 372 |

The NIS row comes from its own interleaved session (NIS, FSR 3.1, FSR 4.1.2, all with `--sr-motion flow`), whose FSR whole-graph medians (1.87 and 2.90) match the matrix. For the FSR configurations the bench names the SR dispatch as the limiting GPU stage. The 12-frame SDR clip agrees on FSR 4.1.2 (2.32-2.34 ms) with slightly noisier FSR 3.1.

**HDR10: no measurable difference.** Long clip whole graph: zero motion 5.90 [4.53-6.27] (3.1) vs 4.93 [4.61-5.59] (4.1.2); flow 6.48 [4.56-7.18] vs 5.52 [5.18-5.86]. Ranges overlap, and why HDR costs more and varies more than SDR was not identified (GPU clock behaviour is a suspect; an earlier M0 note saw it). Do not extrapolate the SDR +1 ms to HDR.

### Frame generation, long SDR clip, 1080p, 30 fps source (ms, median of 5 [range])

| Config | Pair turnaround | p95 (median run) | Peak VRAM delta MiB | Fits 33.3 ms |
|---|---|---|---|---|
| FSR 3.1 FG 2x | 3.80 [3.76-3.89] | 4.56 | 358 | yes (only 60 fps) |
| VFG Medium 3x | 14.52 [14.47-14.59] | 15.11 | 243 | yes |
| VFG High 3x | 53.29 [53.23-53.35] | 54.17 | 566 | **no** |
| FSR 3.1 SR + VFG Medium 3x | 17.25 [17.22-17.41] | 18.12 | 556 | yes |
| FSR 4.1.2 SR + VFG Medium 3x | 18.28 [18.25-18.34] | 19.05 | 586 | yes |
| FSR 3.1 SR + VFG High 3x | 55.57 [55.44-55.69] | 56.36 | 879 | **no** |
| FSR 4.1.2 SR + VFG High 3x | 56.84 [56.72-56.88] | 57.91 | 909 | **no** |

Each real pair produced 2 generated frames at 3x (1 at 2x); generated hashes differ from real ones. The limiter is the FG batch (13.5 ms Medium, 52 ms High). Pair turnaround is a **latency proxy**: submit plus GPU fence, decode excluded, no present, and it omits the wait for the next real frame that interpolation requires. Offline completion rate is not displayed frame rate or gameplay latency. The bench JSON labels the backend `NVIDIA-VFG`; its log shows the AMD DirectML engine ran, so that label is wrong.

### Quality: 720p to 1440p against the 1440p original

The generator's 1440p native SDR clip was downscaled to 720p (lanczos, lossless), upscaled, and one output frame per run compared. Full-frame RGB PSNR in dB at frames 9 / 19 / 29:

| Config | PSNR |
|---|---|
| NIS | 28.30 / 28.42 / 28.33 |
| FSR 4.1.2, flow | 28.03 / 28.25 / 28.16 |
| FSR 4.1.2, zero motion | 27.53 / 28.03 / 27.98 |
| FSR 3.1.6, flow | 26.73 / 26.89 / 26.82 |
| FSR 3.1.6, zero motion | 25.32 / 25.43 / 25.37 |
| ffmpeg bicubic (different colour path) | 29.15 / 29.27 / 29.17 |
| ffmpeg lanczos (different colour path) | 29.36 / 29.48 / 29.38 |

Controls: the same pipeline with SR off on the 1440p clip scores 45.92 dB, so colour conversion is not the limit; frame 29 aligns best at zero pixel shift. Repeat runs at frame 29 were byte-identical for the four FSR configurations.

Observed in crops of frame 29:

- FSR 3.1, zero motion: heavy ghosting on the moving pole, smeared foliage. With flow: speckle around the pole.
- FSR 4.1.2: clean pole with either motion input; more texture than 3.1, but thin grid and diagonal lines are fainter than with NIS.
- NIS: most fine detail, with some patterned aliasing.
- One generated frame per FG mode: FSR 3.1 FG broke a thin diagonal line and speckled the HUD box edge; both VFG tiers looked clean. Not scored, one frame.

This agrees with the M2 report's finding that temporal FSR trails spatial scaling on jitter-free video; FSR 4.1.2 narrows that gap but did not close it here.

Limits: synthetic content, short clips, one frame per run, PSNR only (no perceptual or temporal metric), video has no render jitter and no real depth. This does not establish how any of these look on real footage.

## 7. Practical implications and follow-up

- Do not pursue NoExcuse for Veyra. Its author's permission alone would not remove the AMD disassembly restriction.
- Veyra's FSR version setting defaults to Auto (`include/veyra/engine/EnhancementSettings.h:540`), and `--sr fsr-auto` selected 4.1.2 here. A build with the SDK 2.4.0 upscaler deployed is therefore expected to use FSR 4.1.2 on this card. Not verified in the app; Daily and Tester DLL versions were not inspected.
- For 3x on 30 fps video on this card, VFG Medium is the tier these numbers support.
- **One follow-up worth funding:** compare NIS, FSR 3.1 and official FSR 4.1.2 on lawfully obtained real footage (SDR and HDR), with visual and temporal review and a sustained cost run. Then decide whether Auto should keep choosing 4.1.2 for video here, and correct the RX 9000 hint.

## 8. Evidence and scope

Local, not committed, under `E:\Tools\Veyra\build-environment\tmp\amd-noexcuse-m9\`: `scripts\`, `out\` (JSON, logs, crops), `corpus-long\`, `corpus-qhd\`, `corpus-ref\`, plus disposable `run\` and `upstream\` (read-only audit clones). No third-party source, binaries or weights are in Git.

| File | SHA-256 |
|---|---|
| `out\matrix.jsonl` | `d5b604d158ac8cdf1dc7d244cc975525318fb11a959ed3a2a194c99d0348b3c5` |
| `out\quality.json` | `2aee940892a25950178d87a6b60dc27d2cb1fc8d86946ccb0e65bcadde2a89ed` |
| `out\nis.out` | `02c53c5f5c80571b762ef8c22051c76c0cf6c212f75d8515ffb2fa44e986eb90` |

Scripts, in order: `matrix.py`, `agg.py`, `quality.py`, `controls.py`, `nis.py`, `gen.py` (helper `run.py`).

Not done: building or running NoExcuse, downloading its releases, any build or ctest, live app use, physical display or latency measurement, PS5 or capture sessions, Intel `Fsr4SrBackend`, real footage. No file in the Experimental checkout, its build, or the Daily/Tester live folders changed during the measurements; no driver, setting or installation changed.
