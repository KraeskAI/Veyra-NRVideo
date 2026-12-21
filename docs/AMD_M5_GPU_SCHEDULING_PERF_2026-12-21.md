# Milestone M5 Report: RDNA2 GPU Scheduling, Memory & Synchronization (`RX 6700 XT`)

- Date: 2026-12-21
- Base Commit: `2b4eddb7` (`research/amd-smart-sr`)
- Adapter Tested: `AMD Radeon RX 6700 XT` (`0x1002:0x73DF`, driver `32.0.21045.35002`, Feature Level `12_2`, Shader Model `6.6`, `12,242 MiB` VRAM)
- Measurement Mode: Headless offline D3D12 (`veyra_amd_offline_bench --bench`, no swapchain). **Physical display scanout / VRR / DXGI presentation pacing is measured separately and is NOT claimed from these offline runs (`physicalDisplayValidated: false`).**

## 1. Root Causes Found on Baseline (`2b4eddb7`)

1. **D3D12 Debug Layer Cross-Queue Hazard (`D3D12_MESSAGE_ID 1047`) in `VfgAmdDmlBackend`**:
   - With `--d3d12-debug` enabled and `useAsyncCoarse = true` (`multiplier >= 3`), running `dmlMedStage1Async` / `dmlHighFlowB0Async` on the async compute queue concurrently with `dmlMedStage2` / `dmlHighFlowB1` on the direct queue shared the same `dmlPersistentBuf` and `dmlStaticConstBuf` `ID3D12Resource*` objects in `D3D12_RESOURCE_STATE_UNORDERED_ACCESS`, triggering `id=1047` cross-queue write hazard errors.
2. **Async Coarse Queue Overhead Exceeds Overlap Gain on RDNA2 (`RX 6700 XT`)**:
   - Per-op GPU timestamp profiling (`VEYRA_VFG_DML_PROFILE=1`) showed `FGX_Medium` `medStage1` takes only `0.265–0.271 ms`.
   - Running async coarse lookahead on RX 6700 XT prevented command-list coalescing (`+2–3` extra `ExecuteCommandLists` submissions + cross-queue `Signal`/`Wait`), added `~54 MiB` peak VRAM (`dmlTempBufAsync`, `tMedStage1[1]`, async compute queue driver residency), added `~2.4–3.5 ms` CPU submit overhead, and slowed `FGXEMA32` High 3X by `0.87 ms` on GPU due to CU/memory contention.
3. **Eager 159.4 MiB Comparison Reference Allocation & 82 MiB/Frame Copies for HUD Lock (`EnhanceGraph.cpp`)**:
   - `EnhanceGraph::createResources()` eagerly allocated `sourceReferences_[0..1]` (`1080p RGBA16F`) and `baseReferences_[0..1]` (`4K RGBA16F`) when `desc_.hudLock || desc_.dynamicHud || desc_.hudProtect != Off` even when `desc_.writesProtectedOutput()` (`hudAllEffects` / `exclusion`) was false and `hudDetectionSource_` was unused.
4. **4K `MedFinalWarp` & `FinalMergeDirect` Redundant Coarse Tensor Loads**:
   - `VfgAmdMedFinalWarp.hlsl` and `VfgAmdFinalMergeDirect.hlsl` executed `24` scalar bilinear `samplePlane()` passes (`96` global `ByteAddressBuffer` loads per 4K pixel) across `8.29M` threads per subframe, even though each `16x16` threadgroup at 4K covers only a `<= 4x4` texel footprint in `stage2Out`/`b1Out` and `<= 3x3` in `stage1Out`/`b0Out`.
5. **`HudLockUpdate.hlsl` & `HudLockVfgCompose.hlsl` Full-Screen Redundant Work**:
   - `HudLockUpdate.hlsl` wrote `float4(0,0,0,0)` to non-corner `~62%` pixels on every non-reset frame after initial clear, and scanned all 12 surround offsets in fixed local-first order without early termination once the `(validProbes >= 4, moveHits >= 3, worldHits >= 1)` quorum was reached.
   - `HudLockVfgCompose.hlsl` read `corners` and ran corner checks for middle non-corner `16x16` tiles when `dynamicCell == 0`.

## 2. Scoped Changes Implemented

- [`src/pipeline/VfgAmdDmlBackend.cpp`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/src/pipeline/VfgAmdDmlBackend.cpp), [`include/veyra/pipeline/VfgAmdDmlBackend.h`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/include/veyra/pipeline/VfgAmdDmlBackend.h):
  - Isolated `dmlPersistentBufAsync` and `dmlStaticConstBufAsync` for `spec.useAsyncTemp == true` ops (`dmlMedStage1Async`, `dmlHighFlowB0Async`) and named DML/async resources (`SetName`), eliminating `D3D12_MESSAGE_ID 1047` when `VEYRA_VFG_DML_ASYNC_COARSE=1`.
  - Defaulted `useAsyncCoarse` off on AMD (`vendorId == 0x1002`) while keeping `VEYRA_VFG_DML_ASYNC_COARSE=1` override and preserving non-AMD default behavior.
  - Added optional `ID3D12GraphicsCommandList* targetList` parameter to `VfgAmdDmlBackend::generate(...)` and ring-indexed upload cursor (`nextUploadSlot()`), allowing single-queue callers to record DML+HLSL generation onto the same `ring_` command list as `copyOutput` and post-FG passes.
- [`src/pipeline/EnhanceGraph.cpp`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/src/pipeline/EnhanceGraph.cpp):
  - Scoped `eagerRefs` to `desc_.writesProtectedOutput() || desc_.subtitleHold || exclusionUi_[0] != nullptr` (preserving runtime lazy `ensureComparisonReferences()` when comparison is toggled).
  - Coalesced `amdVfgBackend_->generate(..., flist)` onto `ring_->acquireNext()` in the AMD VFG subframe loop.
- [`shaders/VfgAmdMedFinalWarp.hlsl`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/shaders/VfgAmdMedFinalWarp.hlsl) & [`shaders/VfgAmdFinalMergeDirect.hlsl`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/shaders/VfgAmdFinalMergeDirect.hlsl):
  - Added cooperative `groupshared` LDS coarse-tile caching (`s2Tile[12][64]`, `s1Tile[12][36]` / `s4Tile[12][36]`, `<= 4.8 KB` LDS) with automatic fallback to `samplePlane()` when tile span exceeds LDS bounds.
- [`shaders/HudLockUpdate.hlsl`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/shaders/HudLockUpdate.hlsl) & [`shaders/HudLockVfgCompose.hlsl`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/shaders/HudLockVfgCompose.hlsl):
  - Skipped redundant zero stores outside active regions when `reset == 0`, interleaved world-probe order with mathematically identical quorum early-exit (`validProbes >= 4 && moveHits >= 3 && worldHits >= 1`), and early-returned non-corner tiles in `HudLockVfgCompose` before `corners` lookup when `dynamicCell == 0`.
- [`tools/amd_offline_bench/main.cpp`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/tools/amd_offline_bench/main.cpp) & [`scripts/bench/rx6700xt_m5_benchmark.py`](file:///C:/Users/Kryms/AppData/Local/Hydra2Production/data/workspaces/work/a98735ee8afd/4123953f1f7f498e/scripts/bench/rx6700xt_m5_benchmark.py):
  - Added `--dump-gen <path>` post-run verification option (outside timed window) and M5 5-round interleaved suite script.

**Preserved Safeguards**: `DisplayLockedPacing.h`, `EngineController.cpp` `prepareAhead` symmetry, `PresentSink.cpp` latch calibration, `VfgBackend.cpp` 4X yield, and the 5-layer AMD/NVIDIA VFG isolation were not altered.

## 3. Observed Results (`docs/benchmarks/rx6700xt_m5_perf.json`)

### 3.1 Baseline (`2b4eddb7`) vs M5 Optimized (`RX 6700 XT`, `--preload`, `60` measured frames)

| Workload | Baseline Real / Sub FPS | M5 Real / Sub FPS | Baseline -> M5 GPU p50 | Baseline -> M5 Submit CPU p50 (p95) | Baseline -> M5 Peak VRAM |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `4K Combo SDR` (`FSR3.1 + OF + VFG Med 3X + HUD Lock`) | `42.95 / 128.85` | **`47.20` (`[47.09..47.36]`) / `141.59`** (+9.9%) | `22.189 -> 20.068 ms` (`-2.121 ms`) | `3.617 (5.24) -> 1.466 (1.964) ms` (`-59.5%`) | `1080.9 -> 867.2 MiB` (`-213.7 MiB`) |
| `4K Combo SDR (no HUD Lock)` | `47.24 / 141.71` | **`51.61` (`[51.59..51.72]`) / `154.84`** (+9.3%) | `19.877 -> 17.882 ms` (`-1.995 ms`) | `1.423 (1.822) ms` (M5) | `857.6 -> 803.4 MiB` (`-54.2 MiB`) |
| `4K Combo HDR10` (`PQ + FSR3.1 + OF + VFG Med 3X + HUD Lock`) | `39.77 / 119.32` | **`43.45` (`[43.28..43.46]`) / `130.36`** (+9.3%) | `22.567 -> 20.475 ms` (`-2.092 ms`) | `3.002 (3.659) ms` (M5) | `1147.9 -> 934.2 MiB` (`-213.7 MiB`) |
| `1080p VFG Med 3X` | `67.36 / 202.07` | **`70.93` (`[70.81..71.14]`) / `212.80`** (+5.3%) | `14.107 -> 13.058 ms` (`-1.049 ms`) | `1.024 (1.327) ms` (M5) | `300.1 -> 245.9 MiB` (`-54.2 MiB`) |
| `4K Combo SDR` (Real SW HEVC Decode, non-preload) | `41.73 / 125.19` | **`44.67` (`[44.59..46.06]`) / `134.01`** (+7.0%) | `22.214 -> 20.063 ms` (`-2.151 ms`) | `4.189 -> 1.681 (2.033) ms` (`-59.9%`) | `867.2 MiB` |

Additional M5 workloads (`3` rounds each):
- `4K VFG Med 4X + FSR3.1 + HUD Lock`: `41.84` (`[41.81..42.01]`) real / `167.37` submitted FPS, `22.746 ms` GPU, `1.581 ms` CPU, `931.2 MiB` VRAM (`fits30To90PairBudget33_3ms = false` strictly because this metric checks `mult == 3`).
- `1080p VFG High (FGXEMA32) 3X`: `19.10` (`[19.06..19.11]`) real / `57.29` submitted FPS, `51.301 ms` GPU (`fgSubframe1 = 46.587 ms`), `1.257 ms` CPU, `569.3 MiB` VRAM (`FGXEMA32` remains GPU-heavy and below 30 real FPS on RX 6700 XT).

### 3.2 5-Round Interleaved A/B: M5 Single-Queue Coalesced vs `VEYRA_VFG_DML_ASYNC_COARSE=1` (`4K Combo SDR`)

- **M5 Default (`single-queue coalesced`)**: `47.20` (`[47.09..47.36]`) real / `141.59` sub FPS, `20.068 ms` GPU, **`1.466 ms` (`p95 1.964 ms`)** CPU, `21.179 ms` (`p95 21.873 ms`) turnaround, **`867.2 MiB`** peak VRAM.
- **`VEYRA_VFG_DML_ASYNC_COARSE=1`**: `47.22` (`[47.08..47.29]`) real / `141.67` sub FPS, `19.771 ms` GPU, `3.953 ms` (`p95 5.065 ms`) CPU, `21.225 ms` (`p95 21.721 ms`) turnaround, `921.6 MiB` peak VRAM.
- Result: Single-queue coalesced cuts CPU submit overhead by **62.9% (`-2.487 ms`)** and peak VRAM by **`-54.4 MiB`** while tying frame latency (`21.179` vs `21.225 ms`) and achieving `0` D3D12 debug errors (`VEYRA_VFG_DML_ASYNC_COARSE=1` also achieves `0` D3D12 debug errors).

### 3.3 Paced `30 -> 90` & Pixel Parity Verification

- `veyra_vfg_dml_bench --paced <4K RGB10A2 raw> <runtime> 1 540 3 10 30`: `p50_ms=24.891`, `p95_ms=31.082`, `max_ms=31.754` (within `33.33 ms` pair budget).
- LDS vs `samplePlane` generated 4K frame parity (`20` measured frames): `382 / 33,177,600` differing bytes (`0.00115%`), `maxDiff = 1/255`, `MAE = 0.00001151`, **`PSNR = 97.52 dB`** (1-LSB rounding only).
- Real frame SHA-256 (`prof_4k` base vs M5): exact match (`75942E92882CDBD7D11163A692871590C926190E8C9E1C452D6D799A2DA7C1D1`).
- Across all 5 interleaved rounds of `m5_4k_combo_sdr_default`, `shaDeterministic = true` (`68A5285266897B35AADC0111E5EC36A10A3EA96039981945B7062E418DF419B4`).

## 4. Focused Verification Checks Run (vs Deliberately Omitted Suites)

Run after final code/shader edits in isolated `out/build/m5-rx6700xt`:
- `veyra_vfg_amd_dml_tests.exe`: **50 checks, 0 failures**
- `veyra_hud_lock_gpu_tests.exe`: **0 failures** (static, dynamic, VFG layout, panel motion, SDR/scRGB/HDR10 PQ, 0 D3D12 debug errors)
- `veyra_offline_bench_tests.exe`: **passed=46 failed=0**
- `scripts/bench/rx6700xt_m5_benchmark.py`: all 31 offline & `--d3d12-debug` runs passed (`d3d12DebugErrors = 0` on `dbg_4k_combo_sdr_default`, `dbg_4k_combo_hdr10_async1`, `dbg_1080p_vfg_high_3x`).

Deliberately not run per focused QA policy: full CTest regression suite (`ctest`), `veyra_live_timing_tests` / `frame-pacing-60hz-gate.py` (live display timing / `DisplayLockedPacing` / `PresentSink` / `EngineController::prepareAhead` / `VfgBackend` were untouched), unrelated unit/UI/audio/capture suites.
