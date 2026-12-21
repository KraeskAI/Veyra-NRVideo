# AMD SR backend feasibility (roadmap step m2-s)

Branch `research/amd-smart-sr`, base `1b271391`. Prototype and measurement only: no product code path, default, gate or preset changed. **Offline D3D12 compute on an RX 6700 XT; no physical display, no live session, no PS5, no installation.**
Raw numbers: [`benchmarks/rx6700xt_m2_sr_feasibility.md`](benchmarks/rx6700xt_m2_sr_feasibility.md) / [`.json`](benchmarks/rx6700xt_m2_sr_feasibility.json). Method and limits below; follow-ups M3 to M6 should read section 6.

## 1. What was built

| Piece | Purpose | Isolation |
|---|---|---|
| `tools/amd_sr_feasibility/main.cpp` (`veyra_amd_sr_feasibility`) | FidelityFX **FSR 1 EASU + RCAS** as a standalone D3D12 compute prototype. Uses the unmodified SDK 1.1.4 pass shaders (MIT) compiled at build time and the SDK's own EASU/RCAS constant helpers. Raw RGBA8 in, raw RGBA8 out, GPU timestamps. | Links only `dxgi`/`d3d12`, not `veyra_engine`/`EnhanceGraph`. `EXCLUDE_FROM_ALL`, so product builds never compile it. Refuses non-AMD adapters unless `--any-vendor`. No SDK file is copied into the repo. |
| `tools/amd_offline_bench` `--dump-real <raw>` and `--sr xess` | Dump the post-run final frame so quality can be scored; expose the existing XeSS SR backend to the bench. | Post-run only, outside the timed window. Same bench, same production graph. |
| `scripts/bench/sr_quality_metrics.py`, `scripts/bench/amd_sr_feasibility.py` | Full-reference metrics and the reproducible driver. Reports are written with explicit LF and one trailing newline. | Private env/temp under `out/m2-sr-feasibility`. |
| `tests/unit/test_sr_quality_metrics.py` | 8 checks: metric closed forms, alpha ignored, blur/overshoot behaviour, shape mismatch, LF/EOF writer, report rendering. | Pure Python. |

## 2. Method

1. Ground truth is one native 4K frame (two real stock-footage frames, one synthetic composite with crisp HUD) repeated into a lossless 4K clip. The truth image is the bench `--sr off` dump of that clip, so truth and every result share the engine's decode and colour path (`preserveSdrCodes`, 8-bit code values).
2. The 1080p input is the same clip downscaled (bicubic) into a lossless clip. Scores are 1080p to 4K.
3. NIS, AMF HQ scaler, FSR 3.1 and XeSS SR run through the production graph via `veyra_amd_offline_bench`. The FSR 1 prototype consumes the bench's 1080p bypass dump, so its input is byte-identical.
4. ffmpeg bilinear/bicubic/Lanczos on the same dump are CPU controls. Calibration check: NIS at sharpness 0 lands within 0.1 dB of CPU bicubic/Lanczos on all three clips, so the pipeline colour path and the scoring agree.
5. Cost: in-graph SR-stage GPU timestamps (preloaded decode, 3 interleaved rounds, medians of 60 frames per round; round-to-round spread under 0.01 ms for every backend), and the prototype's p50 over 200 back-to-back dispatches.

## 3. Measured results (RX 6700 XT, mean over the three clips, difference to CPU Lanczos)

| Method | Class | dPSNR dB | dSSIM | dEdge PSNR dB | SR GPU ms | Flow GPU ms |
|---|---|---:|---:|---:|---:|---:|
| NIS sharpness 0 | existing spatial | -0.10 | -0.0071 | -0.11 | n/a | n/a |
| NIS default (25) | existing spatial | -0.28 | +0.0020 | -0.43 | 0.50 | none |
| AMF HQ scaler | existing spatial | -0.29 | -0.0034 | -0.44 | 1.71 | none |
| **FSR 1 EASU only** (prototype) | isolated compute | -0.20 | -0.0103 | -0.22 | 0.49 (hot loop) | none |
| **FSR 1 EASU+RCAS default** (prototype) | isolated compute | -0.21 | -0.0075 | -0.26 | 0.62 (hot loop) | none |
| FSR 1 EASU+RCAS strong | isolated compute | -0.29 | -0.0036 | -0.47 | 0.62 (hot loop) | none |
| FSR 3.1 zero motion, 1 frame | temporal, no history | -0.73 | -0.0248 | -1.35 | n/a | n/a |
| FSR 3.1 zero motion, 72 frames | temporal, static history | -1.44 | -0.0251 | -2.83 | 1.84 | none |
| FSR 3.1 + AMD flow, 72 frames | temporal | -1.44 | -0.0251 | -2.83 | 1.83 | 0.34 |
| XeSS SR zero motion, 1 frame | temporal, no history | -0.56 | -0.0146 | -1.22 | n/a | n/a |
| XeSS SR zero motion, 72 frames | temporal, static history | -0.77 | -0.0121 | -1.78 | 4.07 | none |
| XeSS SR + AMD flow, 72 frames | temporal | -0.77 | -0.0121 | -1.78 | 4.31 | 0.34 |

Absolute values per clip, gradient-energy ratio (sharpness retained) and overshoot fraction are in the benchmark report. Reading the table:

- **Facts measured here:** no GPU backend beat CPU Lanczos on PSNR, SSIM or edge PSNR in the mean. The spatial GPU paths (NIS, AMF, FSR 1) sit within about 0.3 dB of each other. FSR 1 does not clearly beat the existing NIS path: against NIS default it is 0.07 dB higher in PSNR and 0.17 dB higher in edge PSNR but lower in SSIM (-0.0075 vs +0.0020) and sharpness retained, and NIS at sharpness 0 is 0.11 dB higher in PSNR than FSR 1 RCAS default. That is a sharpness trade, not a quality gain. Cost is comparable (0.5 to 0.6 ms at 4K).
- **Temporal backends were worse, and history made them worse.** FSR 3.1 lost 0.7 dB without history and 1.4 dB with it; XeSS lost 0.6 and 0.8 dB. Flow gave the same pixels as zero motion on a static scene (flow only adds 0.34 ms).
- **Inference, supported by source, not separately measured:** the engine passes zero jitter for decoded video (`src/gfx/FsrSrBackend.cpp:386`, `src/gfx/XessSrBackend.cpp:142`), so temporal SR has no sub-pixel samples to accumulate; history only blends. This matches the product contract that capture and ordinary video carry only final pixels. A moving or jittered-content comparison was **not** run.
- The static scene is the best case for temporal methods and still lost; it says nothing about their behaviour on motion.
- Cost caveat: M0 saw RDNA2 clock down on light loads and inflate NIS/FSR timestamps (3.05 ms vs 0.50 ms here). The in-graph numbers here use preloaded decode and are boosted-clock numbers; the prototype's loop is also boosted. Do not read them as sustained live cost.

## 4. Supported backends and rejected SDKs

| Candidate | Verdict | Evidence |
|---|---|---|
| NIS (existing spatial) | Supported, keep as default spatial path. | Ran in-graph on 0x1002; 0.50 ms; within 0.1 dB of Lanczos at sharpness 0. |
| AMF HQ scaler (existing) | Supported, no advantage over NIS here, 3.4x the SR time. | 1.71 ms; fixed extents per graph (M1 audit). |
| FSR 1 EASU+RCAS compute (new, prototype) | **Feasible, not recommended for integration.** Vendor-neutral, 0.5 to 0.6 ms, deterministic (two runs, identical SHA-256), but no measured quality edge over NIS. Keep isolated. | Section 3; SDK MIT licence. |
| FSR 3.1 temporal (existing, provider 3.1.5) | Supported; lower objective quality than spatial on video without jitter. | Section 3; M0 provider inventory (`3.1.5`, `2.3.4`). |
| XeSS SR (existing backend, SDK 2.0.2) | **Runs on RDNA2** when a user-supplied `libxess.dll` sits in `runtime_local/intel/experimental/`; 4.07 ms; lower objective quality than spatial here. Not in the AMD portable runtime today (only `libxess_fg.dll`), so it is unavailable to an unmodified install. Intel licence applies; the DLL was only copied into the gitignored build dir. | Bench log `[xess-sr] SDK=2.0.2 ... init=0`; `XessSrBackend.cpp:14`. |
| FSR 4 ML | **Rejected on RDNA2.** Gated to Intel Arc (`Fsr4SrBackend.h:6`); explicit request exits 1 with no fallback (re-run in this study); FidelityFX provider list on this card is `3.1.5`, `2.3.4` only. | M0 section 1; this study's gate line. |
| NVIDIA NGX / RTX Video SR / DLSS SR | **Rejected for AMD.** NVIDIA runtime and vendor gates (`GraphDescription.h:239`, `EnhancementSettings.h:150`, `EnhanceGraph.cpp:926`). | M1 audit section 3. |
| Learned SR via DirectML/ONNX | **Not evaluated: no licensed SR weights exist in the repo or the staged runtime** (only a face-detection ONNX was found). A backend needs a model first; none was invented. | `git ls-files` and the build-environment search for `*.onnx`. |

## 5. Reproduce

```powershell
# Isolated build (max 2 jobs). The prototype is EXCLUDE_FROM_ALL, so name it:
powershell -NoProfile -ExecutionPolicy Bypass -Command "& .\scripts\bench\build_m0_bench.ps1 -Jobs 2 -Targets @('veyra_amd_offline_bench','veyra_amd_sr_feasibility','veyra_offline_bench_tests')"
# Optional 4K synthetic truth source:
out\build\m0-rx6700xt\veyra_amd_offline_bench.exe --generate-corpus out\m2-sr-feasibility\synth4k --ffmpeg ffmpeg --width 3840 --height 2160 --frames 4 --fps 30
# Study (about 6 minutes) and focused checks:
python -B scripts/bench/amd_sr_feasibility.py --synth-source out/m2-sr-feasibility/synth4k/synth_native_1080p30_sdr.mp4 --xess-dll <libxess.dll> --report-dir docs/benchmarks
python -B -m unittest tests/unit/test_sr_quality_metrics.py
out\build\m0-rx6700xt\veyra_offline_bench_tests.exe
```

The two stock-footage sources are the same local project assets M0 used; the build-environment paths are those of `build_m0_bench.ps1`.

## 6. Limits and what this does not show

- Two real frames and one synthetic frame, one 2x ratio, SDR 8-bit only. No HDR10 result, no prescaled/descaled-input result (M1's open question about a top-left render rect into FSR 3.x stays open), no moving or jittered content.
- Metrics are full-reference to the downscale's own source. PSNR/SSIM favour smooth interpolation over sharpening; they are not a perceptual study. Gradient-energy ratio and overshoot are reported so sharpness is visible, but no viewing test was done.
- 1-frame rows exit 1 from the bench's throughput arithmetic check (a single-frame window); their pixels are valid and are used. All other rows pass the bench validation.
- The `D3D12_MESSAGE_ID 1047` cross-queue hazard that M0 noted for FG was not re-examined.
- No physical display, scanout, latency or live PS5 result; sustained-clock cost under a live pipeline is untested.
- Recommendation for M3 onward: do not spend integration effort on a new generic upscaler. The 2x spatial path is already within about 0.3 dB of Lanczos on every clip; remaining headroom is in content-aware work (inverse scaling, compression restoration), which the roadmap already schedules.

## 7. Verification run for this change

Ran: `test_sr_quality_metrics.py` (8 tests, pass), `veyra_offline_bench_tests.exe` (46 passed, 0 failed), prototype determinism (two runs identical), prototype negative inputs (wrong size exit 3, no arguments exit 2), the full study (3 clips, 15 methods each). Deliberately not run: full regression, `veyra_effect_chain_tests`, QML tests, the 155-run M0 sweep, any NVIDIA-only test, any live or display test. Outputs under `out/` are untracked scratch.
