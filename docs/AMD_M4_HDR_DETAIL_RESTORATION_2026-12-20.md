# AMD M4: Opt-In HDR-Aware Detail Restoration

**Roadmap step**: `m4-s` | **Base commit**: `3f914ef6` | **GPU**: `AMD Radeon RX 6700 XT` (`0x1002:0x73DF`, Feature Level `12_2`, Driver `32.0.21045.35002`).
**Scope**: Opt-in (default OFF) perceptual HDR/SDR detail restoration (`HdrDetailRestore.hlsl` / `HdrDetailRestore.h`) preserving ST.2084 PQ and sRGB transfer curves, wide-gamut BT.2020 chromaticity, and HUD legibility while avoiding halos and highlight/shadow clipping. **Offline headless D3D12 only; no physical display validation, no live session, no installation, no Daily/Tester changes.**

## 1. Implementation Summary

| Component | Purpose | Opt-in / Isolation |
|---|---|---|
| `include/veyra/engine/EnhancementSettings.h`, `GraphDescription.h` | Added `hdrDetailRestore = false`, `hdrDetailRestoreStrength = 0.5f` with `validate()` range guard (`0..1`). Toggling `hdrDetailRestore` rebuilds the graph; adjusting strength while enabled is live. | Strictly opt-in (default OFF). Zero resource/dispatch overhead when disabled or strength = `0.0`. |
| `include/veyra/pipeline/HdrDetailRestore.h`, `shaders/HdrDetailRestore.hlsl`, `CMakeLists.txt` | Single-pass 16x16 groupshared (`18x18` perceptual luma tile) detail restoration operating in ST.2084 PQ BT.2020 luminance for HDR scRGB (`1.0 = 80 cd/m2`) and sRGB BT.709 luminance for SDR linear (`[0..1]`). Uses zero-DC Gaussian high-pass detail (identically `0` on linear gradients), noise-floor coring, high-contrast/step-edge HUD protection, per-channel highlight/shadow roll-off, strict anti-halo local extrema clamping, and scalar chromaticity-preserving scaling capped below `10000 nits` (HDR BT.2020) or `1.0` (SDR BT.709). | Runs in linear FP16 working space before PQ/sRGB output encode (`ScaleBlit.hlsl`), preserving exact downstream transfer contracts and wide-gamut negative BT.709 components. |
| `include/veyra/pipeline/EnhanceGraph.h`, `src/pipeline/EnhanceGraph.cpp` | Allocates `hdrDetailRestoreRgba_` (`workW_ x workH_`, `R16G16B16A16_FLOAT`) only when enabled; disables `fuseFinalNrOutput` when active; rebinds `hdrDetailRestorePass_` slot 0 on dynamic `setNrEnabled()` transitions; releases cleanly in `shutdown()`. | Verified byte-exact parity against baseline when off or strength = `0.0`. |
| `tools/amd_offline_bench/main.cpp`, `tests/unit/EffectChainTests.cpp` | Added `--hdr-detail-restore`, `--hdr-detail-restore-strength`, JSON telemetry (`hdrDetailRestoreEnabled`, `hdrDetailRestoreStrength`), and 13 M4 contract & mathematical invariant unit checks. | Offline bench & unit tests only. |

## 2. RX 6700 XT Measurements (Offline D3D12, `--preload --warmup-frames 4 --measure-frames 10`)

### Throughput, GPU Time & VRAM vs Baseline

| Case | Real FPS (Base -> M4) | GPU Span p50 ms (Base -> M4) | VRAM Peak MiB (Base -> M4) |
|---|---:|---:|---:|
| `hdr_bypass` (`1080p` HDR10, `--sr off`, strength `0.5`) | `293.12` -> `267.47` | `0.499` -> `0.521` | `74.1` -> `90.1` (`+16.0`) |
| `hdr_bypass` (`1080p` HDR10, `--sr off`, strength `0.8`) | `293.12` -> `289.94` | `0.499` -> `0.514` | `74.1` -> `90.1` (`+16.0`) |
| `sdr_bypass` (`1080p` SDR, `--sr off`, strength `0.5`) | `693.20` -> `561.53` | `0.371` -> `0.372` | `70.9` -> `86.9` (`+16.0`) |
| `hdr_nis_4k` (`1080p -> 4K` HDR10 NIS, strength `0.5`) | `157.72` -> `135.58` | `3.348` -> `3.348` | `216.9` -> `280.6` (`+63.7`) |
| `hdr_fsr31_4k` (`1080p -> 4K` HDR10 FSR 3.1, strength `0.5`) | `115.84` -> `121.88` | `5.653` -> `4.884` | `554.8` -> `618.6` (`+63.8`) |
| `phdr_fsr31_4k` (`720->1080+HUD -> 4K` HDR10 FSR 3.1, strength `0.5`) | `104.61` -> `107.13` | `6.178` -> `4.767` | `554.8` -> `618.6` (`+63.8`) |
| `sdr_fsr31_4k` (`1080p -> 4K` SDR FSR 3.1, strength `0.5`) | `247.59` -> `234.24` | `2.555` -> `2.594` | `487.8` -> `551.6` (`+63.8`) |

> Note: On light 4K workloads (`hdr_fsr31_4k`, `phdr_fsr31_4k`), RDNA2 dynamic clock boosting fluctuates with duty cycle (M0 finding); VRAM delta is strictly one working-extent `RGBA16F` surface (`+16.0 MiB` at 1080p, `+63.8 MiB` at 4K).

### Real GPU Pixel-Dump Quality, Transfer, HUD, Halo & Clipping Verification

Measured directly on post-run GPU readback dumps (`R10G10B10A2_UNORM` PQ10 for HDR10, `R8G8B8A8_UNORM` sRGB for SDR) from `synth_native_1080p30_{hdr10,sdr}.mp4` and `synth_prescaled_1080p30_hdr10.mp4`:

- **Opt-in Zero-Change Parity**: `hdr_bypass_base.raw` vs `hdr_bypass_m4_0.raw` (`--hdr-detail-restore-strength 0.0`) -> **byte-identical SHA-256** (`b82b0ca7c34d5655...`, VRAM identical `74.1 MiB`).

| Case | Smooth Gradient Strip Mean / Max Code Delta | HUD Subtitle Mean Code Delta / Halo Fraction | Foliage Gradient Energy Ratio / Halo Fraction | Peak Code (Base -> M4) | Clipped Pixels (Base -> M4) |
|---|---:|---:|---:|---:|---:|
| `hdr_bypass_m4_05` (`10-bit PQ`) | **`0.0000` / `0.0`** | `2.061` / **`0.000000`** | **`1.1186x`** / **`0.000000`** | `766 -> 766` | **`0 -> 0`** |
| `hdr_bypass_m4_08` (`10-bit PQ`) | **`0.0000` / `0.0`** | `2.748` / **`0.000000`** | **`1.1595x`** / **`0.000000`** | `766 -> 766` | **`0 -> 0`** |
| `sdr_bypass_m4_05` (`8-bit sRGB`) | **`0.0000` / `0.0`** | `1.290` / `0.000124` | **`1.1092x`** / `0.001188` | `255 -> 255` | **`1880 -> 1880`** |
| `hdr_nis_4k_m4_05` (`10-bit PQ`) | **`0.0000` / `0.0`** | `1.249` / **`0.000000`** | **`1.0741x`** / **`0.000000`** | `766 -> 766` | **`0 -> 0`** |
| `hdr_fsr31_4k_m4_05` (`10-bit PQ`) | **`0.0000` / `0.0`** | `0.958` / **`0.000000`** | **`1.0456x`** / **`0.000000`** | `766 -> 766` | **`0 -> 0`** |
| `phdr_fsr31_4k_m4_05` (`10-bit PQ`) | **`0.0000` / `0.0`** | `0.790` / **`0.000000`** | **`1.0186x`** / **`0.000000`** | `765 -> 765` | **`0 -> 0`** |
| `sdr_fsr31_4k_m4_05` (`8-bit sRGB`) | **`0.0000` / `0.0`** | `0.520` / **`0.000000`** | **`1.0637x`** / `0.000004` | `255 -> 255` | **`189 -> 189`** |

> Halo fraction uses the standard `6/255` (`~24/1023` in 10-bit PQ) local 3x3 extrema overshoot threshold from `sr_quality_metrics.py`. Early testing caught `+98` SDR pixels rounding to `255` on bright saturated sun-halo edges when `highlightGate` checked luminance alone; gating `highlightGate` by `max(pC, EncodePerceptual(maxChannel))` eliminated all new clipping (`1880 -> 1880` and `189 -> 189`).

## 3. Verification Commands & Results

- **Isolated Build (max 2 jobs)**: `powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "& .\scripts\bench\build_m0_bench.ps1 -Jobs 2 -BuildDir out/build/m4-rx6700xt -Targets @('veyra_amd_offline_bench','veyra_effect_chain_tests','veyra_offline_bench_tests')"` -> exit `0`.
- **Focused Unit Tests (after final edit)**:
  - `.\out\build\m4-rx6700xt\veyra_effect_chain_tests.exe` -> exit `0` (`effect chain: all checks passed`, including all 13 M4 checks).
  - `.\out\build\m4-rx6700xt\veyra_offline_bench_tests.exe` -> exit `0` (`veyra_offline_bench_tests: passed=46 failed=0`).
- **Deliberately Not Run**: Full regression suite, `veyra_qml_ui` / QML UI tests, VFG combo runs requiring external `nvVFXVideoFrameGeneration.dll`, NVIDIA-only NGX tests, live PS5 / capture card sessions, and physical display scanout tests.

## 4. Known Limitations

1. **Offline Scope**: All GPU timings and pixel-dump metrics are headless offline D3D12 measurements; physical HDR10 monitor scanout, tone-mapping by external displays, and end-to-end HDMI latency are not claimed.
2. **UI Wiring Deferred to M6**: Per roadmap (`m6` experimental integration), `hdrDetailRestore` is exposed through `EnhancementSettings`, `GraphDescription`, `EnhanceGraph`, and `veyra_amd_offline_bench` (default OFF); QML UI controls are deferred to M6.
