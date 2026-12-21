# AMD SR backend feasibility measurements (m2-s, RX 6700 XT)

- Generated UTC: `2026-12-21T07:19:21Z`; base commit `1b2713915966fee998641ab3e6f10d4b51c98d87`
- Adapter: `AMD Radeon RX 6700 XT`; headless offline D3D12, `physicalDisplayValidated = false`; no live session, no PS5
- Ground truth: native 4K frame; input: the same frame bicubic-downscaled to 1080p; all scores 1080p -> 4K (2x per axis)
- Metrics are full-reference on 8-bit display-referred RGB: PSNR dB, luma SSIM (7x7 uniform), edge PSNR (strongest 10% reference gradients), gradient-energy ratio (1.0 = same sharpness as truth), overshoot fraction (luma beyond the truth's local 3x3 range by more than 6/255)
- Cost: for graph backends `SR GPU ms` is the production graph's SR-stage timestamp (median over 60 frames, preloaded decode, interleaved rounds, median of per-round medians) and `Flow GPU ms` the optical-flow stage; for the isolated prototype `SR GPU ms` is its total EASU(+RCAS) time, p50 of 200 back-to-back dispatches (clocks boosted, so not directly comparable with the in-graph numbers). `n/a` = not timed (quality-only row)

## studio_t1: Real 4K studio footage (Pexels, local project asset), t=1.0 s

| Method | Kind | PSNR dB | SSIM | Edge PSNR dB | Grad ratio | Overshoot % | SR GPU ms | Flow GPU ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cpu_bilinear` | CPU control (ffmpeg swscale) | 37.29 | 0.8950 | 32.58 | 0.576 | 0.000 | n/a | n/a |
| `cpu_bicubic` | CPU control (ffmpeg swscale) | 37.62 | 0.9015 | 33.22 | 0.659 | 0.009 | n/a | n/a |
| `cpu_lanczos` | CPU control (ffmpeg swscale) | 37.68 | 0.9029 | 33.36 | 0.686 | 0.006 | n/a | n/a |
| `nis_sharp25_default` | existing spatial (NIS) | 37.54 | 0.9033 | 32.99 | 0.723 | 0.017 | 0.501 | 0.000 |
| `nis_sharp0` | existing spatial (NIS) | 37.61 | 0.9016 | 33.24 | 0.669 | 0.003 | n/a | n/a |
| `amf_hq_scaler` | AMF HQ scaler | 37.50 | 0.9018 | 33.03 | 0.703 | 0.011 | 1.706 | 0.000 |
| `fsr31_zeromotion_1frame` | FSR 3.1 temporal (no history) | 37.10 | 0.8938 | 32.03 | 0.565 | 0.001 | n/a | n/a |
| `fsr31_zeromotion_72frames` | FSR 3.1 temporal (static history) | 36.39 | 0.8908 | 30.28 | 0.628 | 0.000 | 1.843 | 0.000 |
| `fsr31_flow_72frames` | FSR 3.1 temporal + AMD flow (static history) | 36.39 | 0.8908 | 30.28 | 0.628 | 0.000 | 1.826 | 0.339 |
| `xess_zeromotion_1frame` | XeSS SR temporal (no history) | 37.21 | 0.8973 | 32.05 | 0.627 | 0.000 | n/a | n/a |
| `xess_zeromotion_72frames` | XeSS SR temporal (static history) | 37.01 | 0.8978 | 31.41 | 0.651 | 0.000 | 4.068 | 0.000 |
| `xess_flow_72frames` | XeSS SR temporal + AMD flow (static history) | 37.01 | 0.8978 | 31.41 | 0.651 | 0.000 | 4.313 | 0.340 |
| `fsr1_easu_only` | isolated prototype (FSR 1 compute) | 37.54 | 0.8991 | 33.18 | 0.634 | 0.000 | 0.487 | n/a |
| `fsr1_easu_rcas_default` | isolated prototype (FSR 1 compute) | 37.54 | 0.9002 | 33.16 | 0.654 | 0.002 | 0.618 | n/a |
| `fsr1_easu_rcas_strong` | isolated prototype (FSR 1 compute) | 37.51 | 0.9018 | 33.01 | 0.703 | 0.010 | 0.618 | n/a |

## studio_t5: Real 4K studio footage (Pexels, local project asset), t=5.0 s

| Method | Kind | PSNR dB | SSIM | Edge PSNR dB | Grad ratio | Overshoot % | SR GPU ms | Flow GPU ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cpu_bilinear` | CPU control (ffmpeg swscale) | 39.76 | 0.9370 | 34.65 | 0.682 | 0.000 | n/a | n/a |
| `cpu_bicubic` | CPU control (ffmpeg swscale) | 40.21 | 0.9413 | 35.61 | 0.752 | 0.009 | n/a | n/a |
| `cpu_lanczos` | CPU control (ffmpeg swscale) | 40.30 | 0.9422 | 35.82 | 0.774 | 0.006 | n/a | n/a |
| `nis_sharp25_default` | existing spatial (NIS) | 40.03 | 0.9418 | 35.17 | 0.805 | 0.019 | 0.501 | 0.000 |
| `nis_sharp0` | existing spatial (NIS) | 40.20 | 0.9413 | 35.65 | 0.759 | 0.004 | n/a | n/a |
| `amf_hq_scaler` | AMF HQ scaler | 39.95 | 0.9404 | 35.21 | 0.786 | 0.013 | 1.706 | 0.000 |
| `fsr31_zeromotion_1frame` | FSR 3.1 temporal (no history) | 39.44 | 0.9360 | 33.82 | 0.672 | 0.001 | n/a | n/a |
| `fsr31_zeromotion_72frames` | FSR 3.1 temporal (static history) | 38.08 | 0.9300 | 31.10 | 0.727 | 0.000 | 1.843 | 0.000 |
| `fsr31_flow_72frames` | FSR 3.1 temporal + AMD flow (static history) | 38.08 | 0.9300 | 31.10 | 0.727 | 0.000 | 1.826 | 0.339 |
| `xess_zeromotion_1frame` | XeSS SR temporal (no history) | 39.45 | 0.9373 | 33.63 | 0.723 | 0.000 | n/a | n/a |
| `xess_zeromotion_72frames` | XeSS SR temporal (static history) | 39.07 | 0.9370 | 32.68 | 0.742 | 0.000 | 4.068 | 0.000 |
| `xess_flow_72frames` | XeSS SR temporal + AMD flow (static history) | 39.07 | 0.9370 | 32.68 | 0.742 | 0.000 | 4.313 | 0.340 |
| `fsr1_easu_only` | isolated prototype (FSR 1 compute) | 40.11 | 0.9396 | 35.55 | 0.731 | 0.000 | 0.488 | n/a |
| `fsr1_easu_rcas_default` | isolated prototype (FSR 1 compute) | 40.08 | 0.9401 | 35.49 | 0.746 | 0.002 | 0.618 | n/a |
| `fsr1_easu_rcas_strong` | isolated prototype (FSR 1 compute) | 39.95 | 0.9404 | 35.17 | 0.786 | 0.011 | 0.618 | n/a |

## synth_native_4k: Synthetic native composite (foliage, gradients, crisp HUD), frame 0

| Method | Kind | PSNR dB | SSIM | Edge PSNR dB | Grad ratio | Overshoot % | SR GPU ms | Flow GPU ms |
|---|---|---:|---:|---:|---:|---:|---:|---:|
| `cpu_bilinear` | CPU control (ffmpeg swscale) | 28.80 | 0.8252 | 22.24 | 0.556 | 0.107 | n/a | n/a |
| `cpu_bicubic` | CPU control (ffmpeg swscale) | 29.20 | 0.8645 | 22.53 | 0.681 | 0.122 | n/a | n/a |
| `cpu_lanczos` | CPU control (ffmpeg swscale) | 29.31 | 0.8767 | 22.65 | 0.724 | 0.183 | n/a | n/a |
| `nis_sharp25_default` | existing spatial (NIS) | 28.88 | 0.8827 | 22.38 | 0.914 | 1.037 | 0.501 | 0.000 |
| `nis_sharp0` | existing spatial (NIS) | 29.19 | 0.8576 | 22.60 | 0.663 | 0.124 | n/a | n/a |
| `amf_hq_scaler` | AMF HQ scaler | 28.96 | 0.8695 | 22.27 | 0.754 | 0.208 | 1.706 | 0.000 |
| `fsr31_zeromotion_1frame` | FSR 3.1 temporal (no history) | 28.57 | 0.8177 | 21.93 | 0.542 | 0.163 | n/a | n/a |
| `fsr31_zeromotion_72frames` | FSR 3.1 temporal (static history) | 28.50 | 0.8258 | 21.95 | 0.636 | 0.186 | 1.843 | 0.000 |
| `fsr31_flow_72frames` | FSR 3.1 temporal + AMD flow (static history) | 28.50 | 0.8258 | 21.95 | 0.636 | 0.186 | 1.826 | 0.339 |
| `xess_zeromotion_1frame` | XeSS SR temporal (no history) | 28.96 | 0.8434 | 22.50 | 0.638 | 0.117 | n/a | n/a |
| `xess_zeromotion_72frames` | XeSS SR temporal (static history) | 28.89 | 0.8508 | 22.39 | 0.704 | 0.127 | 4.068 | 0.000 |
| `xess_flow_72frames` | XeSS SR temporal + AMD flow (static history) | 28.89 | 0.8508 | 22.39 | 0.704 | 0.127 | 4.313 | 0.340 |
| `fsr1_easu_only` | isolated prototype (FSR 1 compute) | 29.05 | 0.8523 | 22.44 | 0.651 | 0.062 | 0.490 | n/a |
| `fsr1_easu_rcas_default` | isolated prototype (FSR 1 compute) | 29.05 | 0.8591 | 22.39 | 0.682 | 0.082 | 0.621 | n/a |
| `fsr1_easu_rcas_strong` | isolated prototype (FSR 1 compute) | 28.95 | 0.8688 | 22.23 | 0.753 | 0.164 | 0.621 | n/a |

## Backend gates observed on this machine

- `fsr31 provider`: provider `3.1.5`
- `fsr4 (FSR 4 ML) explicit request`: exit 1 (nonzero = fail-closed, no silent fallback)
- `xess sr (Intel libxess.dll, user-supplied)`: staged in the isolated build dir only, sha256 251659dd84a3e84de67c886a4186e01f3eca49b00641906fe38bb6b807e5d5b7; see xess_* rows
- `dlss / rtx video sr / ngx`: NVIDIA-only by construction (`videoSrRunsOn`, `ngxVideoSr` vendor gates); not runnable on 0x1002

## Limits

- Still content: temporal backends (FSR 3.1) see a perfectly static scene with ideal history, which flatters them; the 1-frame row has no history.
- Two real 4K frames and (when supplied) one synthetic frame; one 2x ratio (1080p to 4K); SDR 8-bit only; no HDR10 result.
- Scores are full-reference against the downscale's own source, a best case for any spatial method; they are not a perceptual study.
- Offline D3D12 compute on RX 6700 XT only. No physical display, no live PS5/capture session, no scanout or latency claim.
