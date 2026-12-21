# AMD M3: Opt-In Content-Aware Inverse Scaling & Compression Restoration

**Roadmap step**: `m3-s` | **Base commit**: `ab5f47b6` | **GPU**: `AMD Radeon RX 6700 XT` (`0x1002:0x73DF`, Feature Level `12_2`, Driver `32.0.21045.35002`).
**Scope**: Opt-in (default OFF) content-aware inverse scaling on non-NGX SR paths (`FSR 3.1`, `NIS`), grain-vs-scaling discrimination, and content-aware compression artifact restoration (`CompressionRestore.hlsl`). **Offline headless D3D12 only; no physical display validation, no live session, no installation, no Daily/Tester changes.**

## 1. Implementation Summary (Grounded in M0 & M1)

M1 (`docs/SMART_SR_PR702_PORTABILITY_AUDIT_2026-12-20.md`) established that `SmartSr.h` and `SmartSrReduce` / `SmartSrProbeReduce` / `SmartSrProbeResidual` are portable D3D12 compute + host C++, while `settings.smartSr` was gated to NVIDIA NGX (`request.nvidiaAdapter && ngxVideoSr`). M0 & M2 showed that `NIS` (`~0.50-0.78 ms`) and `FSR 3.1` (`~1.84-2.58 ms`) are the viable RDNA2 upscalers and recommended focusing M3 on content-aware inverse scaling and compression restoration.

| Component | Purpose | Opt-in / Isolation |
|---|---|---|
| `include/veyra/engine/EnhancementSettings.h`, `GraphDescription.h` | Added `contentAwareDescale = false`, `compressionRestore = false`, `compressionRestoreStrength = 0.5f` with `validate()` range guard (`0..1`). | Strictly opt-in (default OFF). Existing `settings.smartSr` NVIDIA-only contract and tests untouched. |
| `shaders/SmartSrProbeResidual.hlsl`, `include/veyra/pipeline/SmartSr.h` | Records 2D isotropic Laplacian high-frequency energy in `stats.w`; adds `smartSrAnalyzeGrain` & `smartSrDecideGrainAware` to distinguish `PriorScaled`, `PriorScaledWithGrain`, `CodecGrain`, and `NativeClean`. | Prevents isotropic codec/film grain from triggering false descaling while recovering prior-scaled frames with moderate grain floor. |
| `shaders/CompressionRestore.hlsl`, `CMakeLists.txt` | Linear-space (SDR & HDR10 scRGB) 8x8/16x16 DCT block-boundary deblocking + edge mosquito-noise deringing + isotropic grain preservation + sharp HUD/text edge protection. | Runs before SR (or on `srPrescaled_` after descale when `smartSrW_ > 0` so inverse-tap ringing is cleaned before upscaling). |
| `src/pipeline/NisScaler.{h,cpp}`, `src/pipeline/EnhanceGraph.{h,cpp}` | Wires `contentAwareDescale` (to `FsrSrBackend` & `NisScaler` subrect) and `compressionRestore` (including `--sr off` 1:1 path). | `applySettings` triggers clean graph rebuild when toggling `contentAwareDescale` or `compressionRestore`. |
| `tools/amd_offline_bench/main.cpp`, `tests/unit/EffectChainTests.cpp` | Added `--content-aware-descale`, `--compression-restore`, `--compression-restore-strength`, JSON `contentAware` telemetry, and 4 unit test blocks. | Offline bench & unit tests only. |

## 2. RX 6700 XT Measurements (Offline D3D12, `--preload --warmup-frames 120 --measure-frames 30`)

| Case | Real FPS | GPU Span p50 (ms) | VRAM Peak (MiB) | Descale Verdict | Grain Regime / HF Ratio |
|---|---:|---:|---:|---|---|
| `4k_from_1080_nis_m3` (`3840x2160` 2x bilinear -> 4K) | `121.47` | `5.817` | `606.95` | **`1920x1080`** (`knee x4.36`, `notch x2.78`) | `2 (PriorScaled)` / `0.0039` |
| `4k_from_1080_fsr31_m3` (`3840x2160` 2x bilinear -> 4K) | `95.25` | `7.242` | `1131.64` | **`1920x1080`** (`knee x4.36`, `notch x2.78`) | `2 (PriorScaled)` / `0.0039` |
| `grain_sdr_fsr31_m3` (`1920x1080` + `noise=alls=10` -> 4K) | `240.33` | `2.854` | `536.90` | **`0x0`** (suppressed) | `3 (CodecGrain)` / `0.0658` |
| `prescaled_sdr_fsr31_base` (M0/M2 baseline, 720p+HUD -> 4K) | `261.62` | `2.578` | `487.83` | `0x0` (off) | — |
| `prescaled_sdr_fsr31_descale` (descale probe only) | `251.43` | `2.580` | `520.89` | `0x0` (`fit=720`, `knee x2.78`, `notch x1.50`) | `3` / `0.0274` |
| `prescaled_sdr_fsr31_m3` (descale + compression restore) | `237.71` | `2.818` | `536.90` | `0x0` (`fit=720`, `knee x2.78`, `notch x1.50`) | `3` / `0.0274` |
| `prescaled_sdr_nis_base` vs `prescaled_sdr_nis_m3` | `615.19` -> `536.67` | `0.778` -> `1.010` | `229.63` -> `279.20` | `0x0` (`fit=720`) | `3` / `0.0274` |
| `prescaled_hdr10_fsr31_base` vs `prescaled_hdr10_fsr31_m3` | `135.30` -> `112.05` | `4.229` -> `5.359` | `554.84` -> `603.91` | `0x0` (`fit=720`, `knee x2.37`) | `3` / `0.0365` |
| `compressed_sdr_1080_base` vs `compressed_sdr_1080_m3` (`--sr off`, CRF 36) | `846.51` -> `591.53` | `0.369` -> `0.218` | `70.86` -> `86.87` | `0x0` | — |

### Full-Reference Compression Restoration Quality (`synth_compressed_sdr`, H.264 CRF 36 vs `synth_native_1080p30_sdr`)

Measured via `scripts/bench/sr_quality_metrics.py` on post-run `1920x1080` `R8G8B8A8` dumps (`ref_1080.raw`, `comp_base_1080.raw`, `comp_m3_1080.raw`):

| Mode | PSNR (dB) | SSIM (Luma) | Edge PSNR (dB) | Gradient Energy Ratio | Overshoot Fraction |
|---|---:|---:|---:|---:|---:|
| `compressed_sdr_1080_base` (`--sr off`) | `26.3665` | `0.63773` | `21.8388` | `0.5078` | `0.03917` |
| `compressed_sdr_1080_m3` (`--sr off --compression-restore`) | **`26.3875`** (`+0.021`) | **`0.63824`** (`+0.00051`) | **`21.8439`** (`+0.005`) | `0.5004` | **`0.03863`** (`-1.4%`) |

## 3. Verification Commands & Results

- **Isolated Build (max 2 jobs)**: `powershell -NoProfile -ExecutionPolicy Bypass -Command "& .\scripts\bench\build_m0_bench.ps1 -Jobs 2 -BuildDir out/build/m3-rx6700xt -Targets @('veyra_amd_offline_bench','veyra_effect_chain_tests','veyra_offline_bench_tests')"` -> exit `0`.
- **Focused Unit Tests (after final edit)**:
  - `.\out\build\m3-rx6700xt\veyra_effect_chain_tests.exe` -> exit `0` (`effect chain: all checks passed`, including all 4 M3 grain-vs-scaling and opt-in gate checks).
  - `.\out\build\m3-rx6700xt\veyra_offline_bench_tests.exe` -> exit `0` (`passed=46 failed=0`).
- **Deliberately Not Run**: Full regression suite, `veyra_qml_ui` / QML UI tests, NVIDIA-only NGX tests, live PS5 / capture card sessions, and physical display scanout tests.

## 4. Known Limitations

1. **Mixed-resolution HUD / 1.5x sub-4K prescales**: On `synth_prescaled_1080p30_sdr` (720p→1080p 3D scene with a crisp native 1080p HUD composited on top), `verdictFit` correctly identifies `720`, but the native 1080p HUD rows keep `knee` at `2.78` and `notch` at `1.50`, below the `SmartSr` `3.0 / 2.0` auto-descale threshold (whereas a full-frame `1080p -> 4K` prescale settles cleanly at `1920x1080` with `knee x4.36`, `notch x2.78`).
2. **Offline Scope**: All GPU timings and quality numbers are headless offline D3D12 measurements; physical display scanout and end-to-end HDMI latency are not claimed.
