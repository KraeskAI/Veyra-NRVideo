# AMD RX 6700 XT Offline Enhancement Benchmark Baseline (Milestone M0)

- **Generated UTC**: `2026-12-21T03:15:42Z`
- **Git Base Commit**: `d4e7a9854d87a9c0af17d326bacc487af4f0bea8`
- **GPU Adapter**: `AMD Radeon RX 6700 XT` (`0x1002:0x73DF`, Driver `32.0.21045.35002`, Feature Level `12_2`, Dedicated VRAM `12242 MiB`)
- **CPU / Host**: `AMD64 Family 25 Model 33 Stepping 0, AuthenticAMD` (`24` logical cores, pre-run load `22.0%`, post-run load `16.0%`)
- **Execution Mode**: Headless offline D3D12 (`EnhanceGraph` + `MediaFileSource`, zero swapchain, `physicalDisplayValidated = false`, `liveSessionInterrupted = false`, `5x` interleaved forward/reverse rounds per case)

## 1. SDK & RDNA2 Capability Gate Evidence

- **FidelityFX Upscaler Provider Inventory (`veyra_fsr_upscale_probe`)**: `exit=0; [fsr-up] adapter=AMD Radeon RX 6700 XT vendor=0x1002 | [fsr-up] upscale versionsList=OK returned=2 | [fsr-up]   upscale[0] id=17700776140660019205 name=3.1.5 | [fsr-up]   upscale[1] id=17700776140655833092 name=2.3.4`
- **Explicit FSR 4 ML Request on RDNA2 (`--sr fsr4`)**: exit code `1` (`refusedAsExpected = True`) — fails closed with zero silent fallback.

## 2. Corpus Inventory (Identical SDR/HDR10 Synthetic + Legally Available Local Footage)

| Clip ID | Source Kind | Resolution & Rate | Transfer / Bit Depth | SHA-256 (first 16 hex) | Visual Regimes |
|---|---|---|---|---|---|
| `synth_native_sdr` | Synthetic (native_composite) | `1920x1080 @ 30 fps` | `SDR_BT709_8BIT` | `237B23BCAB2B38FF…` | Identical linear scene: sky/solar gradients + panning wind foliage + parallax motion + crisp game HUD |
| `synth_native_hdr10` | Synthetic (native_composite) | `1920x1080 @ 30 fps` | `HDR10_BT2020_PQ_10BIT` | `4BDB0E8A5197A1B5…` | Identical linear scene: sky/solar gradients + panning wind foliage + parallax motion + crisp game HUD |
| `synth_prescaled_sdr` | Synthetic (prescaled_720_with_native_hud) | `1920x1080 @ 30 fps` | `SDR_BT709_8BIT` | `DFBCAB8D81A2299F…` | Identical linear scene: sky/solar gradients + panning wind foliage + parallax motion + crisp game HUD |
| `synth_prescaled_hdr10` | Synthetic (prescaled_720_with_native_hud) | `1920x1080 @ 30 fps` | `HDR10_BT2020_PQ_10BIT` | `ADC7386771DC739A…` | Identical linear scene: sky/solar gradients + panning wind foliage + parallax motion + crisp game HUD |
| `local_stock_highway_1080p60_sdr` | Local Footage (Pexels Royalty-Free Stock Visual (local project asset)) | `1920x1080 @ 59.94 fps` | `SDR_BT709_8BIT` | `65EF2DCABFB92CD6…` | Fast forward highway motion, roadside foliage/trees, sky and road gradients |
| `local_highway_paired_sdr` | Local Paired Slice (Pexels 15270404) | `1920x1080 @ 30 fps` | `SDR_BT709_8BIT` | `6686C1460A05E48E…` | Matched 90-frame highway motion/foliage/gradient slice encoded in BT.709 8-bit HEVC |
| `local_highway_paired_hdr10` | Local Paired Slice (Pexels 15270404) | `1920x1080 @ 30 fps` | `HDR10_BT2020_PQ_10BIT` | `DD41E5E689B935A8…` | Identical 90-frame highway motion/foliage/gradient slice mapped to 100-nit BT.2020 PQ 10-bit HEVC Main10 |
| `local_stock_mixer_1080p30_sdr` | Local Footage (Pexels Royalty-Free Stock Visual (local project asset)) | `1920x1080 @ 30 fps` | `SDR_BT709_8BIT` | `D5F847E3AEB97E32…` | Fine console text/HUD-like markings, LED highlights, smooth bokeh gradients, pan motion |
| `local_stock_studio_4k30_sdr` | Local Footage (Pexels Royalty-Free Stock Visual (local project asset)) | `3840x2160 @ 30 fps` | `SDR_BT709_8BIT` | `6067BB3B4C4D2AB5…` | Native 3840x2160 30fps low-light gradients, monitor UI text, camera pan |

## 3. RX 6700 XT Baseline Results (Median & Min–Max Range Across Interleaved Runs)

> **Metric Separation Contract**: Real FPS and Generated FPS are recorded strictly separately (holds excluded from generated FPS). All rates are offline D3D12 graph completion rates, **not** physical display scanout FPS. Latency is per-source-frame/pair offline turnaround (`decode + submit + D3D12 fence event`), **not** HDMI/display photon latency.

| Case ID | Clip | Output | Real FPS (med / range) | Gen FPS (med / range) | GPU Span p50 ms (med / range) | Stage Breakdown p50 (Color / Flow / SR / FG ms) | VRAM Peak / Delta MiB | Turnaround Latency p50 / p95 ms | Limiter |
|---|---|---|---:|---:|---:|---|---:|---:|---|
| `sdr_synth_bypass_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 75.80 (73.86–77.98) | 0.00 (0.00–0.00) | 0.447 (0.446–0.454) | `0.45` / `0.00` / `0.00` / `0.00` | `70.9` (`+68.0`) | `11.94` / `27.65` | `cpu-decode` |
| `sdr_synth_preload_bypass_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 766.48 (748.14–795.69) | 0.00 (0.00–0.00) | 0.370 (0.370–0.372) | `0.37` / `0.00` / `0.00` / `0.00` | `70.9` (`+68.0`) | `1.21` / `1.87` | `gpu-color-ingest` |
| `sdr_synth_sr_nis_4k` | `synth_native_sdr` | `3840x2160` `R8G8B8A8` | 73.61 (70.16–75.41) | 0.00 (0.00–0.00) | 3.512 (3.501–3.519) | `0.46` / `0.00` / `3.05` / `0.00` | `229.6` (`+226.7`) | `11.94` / `28.25` | `cpu-decode` |
| `sdr_synth_sr_fsr31_zeroflow_4k` | `synth_native_sdr` | `3840x2160` `R8G8B8A8` | 69.53 (68.82–71.02) | 0.00 (0.00–0.00) | 8.366 (7.994–9.091) | `0.44` / `0.00` / `7.93` / `0.00` | `469.4` (`+466.5`) | `11.64` / `27.49` | `gpu-sr` |
| `sdr_synth_sr_fsr31_flow_4k` | `synth_native_sdr` | `3840x2160` `R8G8B8A8` | 70.52 (67.82–72.28) | 0.00 (0.00–0.00) | 8.253 (7.832–9.805) | `0.44` / `1.49` / `6.13` / `0.00` | `487.8` (`+484.9`) | `10.76` / `27.79` | `gpu-sr` |
| `sdr_synth_fg_vfg_med_2x_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 59.15 (57.49–59.50) | 59.15 (57.49–59.50) | 13.309 (13.214–13.412) | `0.22` / `0.00` / `0.00` / `13.04` | `250.0` (`+247.1`) | `14.55` / `27.48` | `gpu-fg` |
| `sdr_synth_fg_vfg_med_3x_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 58.70 (57.91–59.02) | 117.39 (115.82–118.03) | 14.759 (14.296–14.791) | `0.22` / `0.00` / `0.00` / `14.49` | `300.1` (`+297.2`) | `16.00` / `18.64` | `gpu-fg` |
| `sdr_synth_fg_vfg_high_2x_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 19.82 (19.77–19.82) | 19.82 (19.77–19.82) | 49.257 (49.144–49.282) | `0.22` / `0.00` / `0.00` / `49.01` | `573.5` (`+570.6`) | `50.40` / `51.35` | `gpu-fg` |
| `sdr_synth_fg_fsr31_2x_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 69.47 (66.82–70.34) | 69.47 (66.82–70.34) | 9.182 (8.162–10.114) | `0.43` / `4.76` / `0.00` / `3.56` | `321.3` (`+318.4`) | `10.62` / `29.60` | `gpu-flow` |
| `sdr_synth_combo_fsr31_4k_vfg_med_3x_hud` | `synth_native_sdr` | `3840x2160` `R8G8B8A8` | 40.71 (40.47–40.87) | 81.41 (80.93–81.74) | 22.490 (22.366–22.527) | `0.22` / `0.35` / `2.01` / `18.16` | `1080.9` (`+1078.0`) | `24.37` / `25.59` | `gpu-fg` |
| `hdr10_synth_bypass_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 125.26 (122.05–127.01) | 0.00 (0.00–0.00) | 0.604 (0.601–0.615) | `0.60` / `0.00` / `0.00` / `0.00` | `74.1` (`+71.2`) | `6.79` / `16.89` | `cpu-decode` |
| `hdr10_synth_preload_bypass_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 326.41 (302.26–432.08) | 0.00 (0.00–0.00) | 0.540 (0.496–0.555) | `0.54` / `0.00` / `0.00` / `0.00` | `74.1` (`+71.2`) | `2.97` / `4.32` | `gpu-color-ingest` |
| `hdr10_synth_sr_nis_4k` | `synth_native_hdr10` | `3840x2160` `R10G10B10A2` | 109.70 (107.04–114.04) | 0.00 (0.00–0.00) | 3.383 (3.369–3.395) | `0.61` / `0.00` / `2.78` / `0.00` | `216.9` (`+214.0`) | `7.53` / `15.51` | `gpu-sr` |
| `hdr10_synth_sr_fsr31_zeroflow_4k` | `synth_native_hdr10` | `3840x2160` `R10G10B10A2` | 87.66 (80.66–99.52) | 0.00 (0.00–0.00) | 6.351 (5.457–8.633) | `0.46` / `0.00` / `5.89` / `0.00` | `536.4` (`+533.5`) | `10.01` / `14.62` | `gpu-sr` |
| `hdr10_synth_sr_fsr31_flow_4k` | `synth_native_hdr10` | `3840x2160` `R10G10B10A2` | 84.43 (73.25–87.26) | 0.00 (0.00–0.00) | 6.877 (5.803–9.566) | `0.44` / `0.67` / `5.66` / `0.00` | `554.8` (`+551.9`) | `10.81` / `15.72` | `gpu-sr` |
| `hdr10_synth_fg_vfg_med_2x_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 61.92 (60.64–62.27) | 61.92 (60.64–62.27) | 13.273 (13.162–13.320) | `0.40` / `0.00` / `0.00` / `12.82` | `253.3` (`+250.4`) | `16.11` / `17.18` | `gpu-fg` |
| `hdr10_synth_fg_vfg_med_3x_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 56.72 (56.36–56.88) | 113.43 (112.73–113.76) | 14.729 (14.525–14.814) | `0.40` / `0.00` / `0.00` / `14.30` | `303.4` (`+300.4`) | `17.59` / `18.76` | `gpu-fg` |
| `hdr10_synth_fg_vfg_high_2x_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 19.25 (19.24–19.27) | 19.25 (19.24–19.27) | 48.971 (48.956–49.065) | `0.41` / `0.00` / `0.00` / `48.53` | `576.7` (`+573.8`) | `51.82` / `52.86` | `gpu-fg` |
| `hdr10_synth_fg_fsr31_2x_1080p` | `synth_native_hdr10` | `1920x1080` `R10G10B10A2` | 84.95 (84.34–86.48) | 84.95 (84.34–86.48) | 7.502 (6.983–7.788) | `0.47` / `2.57` / `0.00` / `4.20` | `324.5` (`+321.6`) | `10.81` / `15.97` | `gpu-fg` |
| `hdr10_synth_combo_fsr31_4k_vfg_med_3x_hud` | `synth_native_hdr10` | `3840x2160` `R10G10B10A2` | 37.73 (37.55–37.78) | 75.45 (75.11–75.57) | 22.820 (22.762–22.909) | `0.40` / `0.35` / `2.16` / `18.12` | `1147.9` (`+1145.0`) | `26.45` / `27.69` | `gpu-fg` |
| `sdr_synth_sr_amf10_4k` | `synth_native_sdr` | `3840x2160` `R8G8B8A8` | 73.46 (72.57–74.00) | 0.00 (0.00–0.00) | 2.005 (1.979–2.021) | `0.22` / `0.00` / `1.78` / `0.00` | `473.4` (`+470.5`) | `12.00` / `28.41` | `cpu-decode` |
| `sdr_synth_fg_amffrc_2x_1080p` | `synth_native_sdr` | `1920x1080` `R8G8B8A8` | 74.07 (73.29–74.51) | 74.07 (73.29–74.51) | 2.490 (2.428–2.534) | `0.21` / `0.00` / `0.00` / `2.23` | `256.6` (`+253.7`) | `11.91` / `28.19` | `cpu-decode` |
| `sdr_prescaled_sr_fsr31_flow_4k` | `synth_prescaled_sdr` | `3840x2160` `R8G8B8A8` | 84.82 (82.68–88.71) | 0.00 (0.00–0.00) | 4.759 (3.366–6.887) | `0.26` / `0.58` / `3.85` / `0.00` | `487.8` (`+484.9`) | `9.34` / `23.88` | `gpu-sr` |
| `hdr10_prescaled_sr_fsr31_flow_4k` | `synth_prescaled_hdr10` | `3840x2160` `R10G10B10A2` | 86.59 (83.99–91.23) | 0.00 (0.00–0.00) | 7.434 (6.551–7.889) | `0.45` / `0.71` / `6.18` / `0.00` | `554.8` (`+551.9`) | `11.42` / `15.28` | `gpu-sr` |
| `sdr_local_paired_sr_fsr31_flow_4k` | `local_highway_paired_sdr` | `3840x2160` `R8G8B8A8` | 229.39 (208.42–230.18) | 0.00 (0.00–0.00) | 2.422 (2.389–2.501) | `0.21` / `0.35` / `1.84` / `0.00` | `487.8` (`+484.9`) | `4.23` / `5.59` | `gpu-sr` |
| `sdr_local_paired_combo_fsr31_4k_vfg_med_3x` | `local_highway_paired_sdr` | `3840x2160` `R8G8B8A8` | 45.60 (45.54–45.88) | 91.20 (91.08–91.77) | 20.111 (20.055–20.146) | `0.22` / `0.35` / `1.81` / `17.43` | `857.6` (`+854.7`) | `21.72` / `22.75` | `gpu-fg` |
| `hdr10_local_paired_sr_fsr31_flow_4k` | `local_highway_paired_hdr10` | `3840x2160` `R10G10B10A2` | 90.32 (86.29–95.21) | 0.00 (0.00–0.00) | 6.539 (5.914–7.329) | `0.45` / `0.69` / `5.11` / `0.00` | `554.8` (`+551.9`) | `10.41` / `14.93` | `gpu-sr` |
| `hdr10_local_paired_combo_fsr31_4k_vfg_med_3x` | `local_highway_paired_hdr10` | `3840x2160` `R10G10B10A2` | 41.44 (41.35–41.72) | 82.88 (82.69–83.43) | 20.549 (20.498–20.583) | `0.40` / `0.35` / `2.04` / `17.39` | `924.6` (`+921.7`) | `24.04` / `25.17` | `gpu-fg` |
| `local_raw_highway_1080p60_fsr31_4k` | `local_stock_highway_1080p60_sdr` | `3840x2160` `R8G8B8A8` | 222.59 (197.48–233.77) | 0.00 (0.00–0.00) | 2.460 (2.401–2.600) | `0.21` / `0.35` / `1.86` / `0.00` | `487.8` (`+484.9`) | `4.30` / `5.50` | `gpu-sr` |
| `local_raw_mixer_1080p30_combo_4k_vfg3x` | `local_stock_mixer_1080p30_sdr` | `3840x2160` `R8G8B8A8` | 45.21 (44.94–45.47) | 90.42 (89.88–90.95) | 20.336 (20.287–20.375) | `0.22` / `0.35` / `1.98` / `17.47` | `857.6` (`+854.7`) | `21.89` / `22.90` | `gpu-fg` |
| `local_raw_studio_4k30_vfg_med_3x` | `local_stock_studio_4k30_sdr` | `3840x2160` `R8G8B8A8` | 46.51 (46.10–46.78) | 93.03 (92.19–93.57) | 18.434 (18.403–18.440) | `0.86` / `0.00` / `0.00` / `17.39` | `623.9` (`+621.0`) | `21.26` / `22.59` | `gpu-fg` |

## 4. SDR vs HDR10 Direct Cost Comparison (Identical Synthetic Scene)

| Mode | SDR Real / Gen FPS | HDR10 Real / Gen FPS | SDR GPU Span p50 (ms) | HDR10 GPU Span p50 (ms) | HDR10 GPU Delta | SDR / HDR10 VRAM Peak (MiB) |
|---|---:|---:|---:|---:|---:|---:|
| `1080p Bypass (1:1)` | `75.80` / `0.00` | `125.26` / `0.00` | `0.447` | `0.604` | `+35.1%` | `70.9` / `74.1` |
| `1080p -> 4K Spatial NIS` | `73.61` / `0.00` | `109.70` / `0.00` | `3.512` | `3.383` | `-3.7%` | `229.6` / `216.9` |
| `1080p -> 4K FSR 3.1 (Zero Flow)` | `69.53` / `0.00` | `87.66` / `0.00` | `8.366` | `6.351` | `-24.1%` | `469.4` / `536.4` |
| `1080p -> 4K FSR 3.1 + AMD Flow` | `70.52` / `0.00` | `84.43` / `0.00` | `8.253` | `6.877` | `-16.7%` | `487.8` / `554.8` |
| `1080p VFG Medium 2X` | `59.15` / `59.15` | `61.92` / `61.92` | `13.309` | `13.273` | `-0.3%` | `250.0` / `253.3` |
| `1080p VFG Medium 3X (30->90)` | `58.70` / `117.39` | `56.72` / `113.43` | `14.759` | `14.729` | `-0.2%` | `300.1` / `303.4` |
| `1080p VFG High 2X` | `19.82` / `19.82` | `19.25` / `19.25` | `49.257` | `48.971` | `-0.6%` | `573.5` / `576.7` |
| `1080p FSR 3.1 FG 2X` | `69.47` / `69.47` | `84.95` / `84.95` | `9.182` | `7.502` | `-18.3%` | `321.3` / `324.5` |
| `1080p->4K FSR 3.1 + VFG Med 3X + HUD Lock` | `40.71` / `81.41` | `37.73` / `75.45` | `22.490` | `22.820` | `+1.5%` | `1080.9` / `1147.9` |
| `Prescaled 720->1080 + HUD -> 4K FSR 3.1` | `84.82` / `0.00` | `86.59` / `0.00` | `4.759` | `7.434` | `+56.2%` | `487.8` / `554.8` |
| `Local Highway Paired -> 4K FSR 3.1` | `229.39` / `0.00` | `90.32` / `0.00` | `2.422` | `6.539` | `+169.9%` | `487.8` / `554.8` |
| `Local Highway Paired -> 4K FSR 3.1 + VFG Med 3X` | `45.60` / `91.20` | `41.44` / `82.88` | `20.111` | `20.549` | `+2.2%` | `857.6` / `924.6` |

## 5. Key RDNA2 Findings & Baseline Takeaways for Milestones M1–M6

1. **RDNA2 FidelityFX Provider Inventory & Fail-Closed FSR 4 Gate (M1 / M2)**: `amd_fidelityfx_upscaler_dx12.dll` on RX 6700 XT (`0x1002:0x73DF`, Feature Level `12_2`, Shader Model `6.6`) advertises only providers `3.1.5` and `2.3.4`. Requesting `--sr fsr4` fails closed (`exit=1`) without silent fallback.
2. **30 Real -> 90 Submitted FPS Viability at 4K (M5 Target)**: Combined `1080p -> 4K FSR 3.1 + AMD Flow + VFG Medium 3X + HUD Lock` achieves **40.71 real FPS + 81.41 generated FPS** in SDR (`22.490 ms` GPU span p50, `24.37 ms` p50 / `25.59 ms` p95 turnaround) and **37.73 real FPS + 75.45 generated FPS** in HDR10 (`22.820 ms` GPU span p50, `26.45 ms` p50 / `27.69 ms` p95 turnaround), fitting inside the `33.33 ms/pair` budget for 30 real -> 90 submitted FPS. DirectML backbone caching reduces `Subframe 2` GPU time to ~`3.3 ms` after `Subframe 1` (~`14.8 ms`). By contrast, `VFG High (FGXEMA32) 2X` requires ~`49.0–49.3 ms/pair` (~`19.3–19.8` real FPS), making VFG Medium the real-time 3X tier on RDNA2 40 CU.
3. **SDR vs HDR10 Cost Parity (M4)**: Under sustained 4K GPU load (`combo_fsr31_4k_vfg_med_3x_hud`), 10-bit HDR10 PQ (`R10G10B10A2_UNORM`) adds only **`+1.5%` GPU time** (`+0.18 ms` PQ EOTF/OETF color ingest, `+0.15 ms` signed-HDR SR restore, `~0.0 ms` FP16 DirectML VFG) and **`+67.0 MiB` peak VRAM** (`1080.9 -> 1147.9 MiB`).
4. **CPU Decode Overlap & RDNA2 Dynamic Clock Duty Cycle (M2 / M5)**: `MediaFileSource` decodes ahead on background threads, overlapping FFmpeg decode with GPU execution on heavy modes (`0.12–0.16 ms` pop latency). On light GPU modes with high-bitrate 60 Mbps synthetic SDR HEVC (`10.4 ms` CPU decode), inter-frame idle gaps allow RDNA2 GFX clocks to downclock (inflating `FSR 3.1` timestamps on the fixed 100 MHz crystal from `1.84–2.01 ms` boosted to `6.13–7.93 ms`). Preloading decoded frames into RAM (`sdr_synth_preload_bypass_1080p`) lifts 1080p Bypass from `75.80` to **`766.48` real FPS** (`0.370 ms` GPU).
5. **Actionable RDNA2 Scheduling & Synchronization Targets for M5**: (a) Running `--d3d12-debug` outside timed runs surfaced `D3D12_MESSAGE_ID 1047` (1 cross-queue buffer write hazard per FG pair between `'Veyra direct queue'` and an internal SDK queue); (b) `submitCpuMs` during DirectML VFG 3X reaches `3.9–6.0 ms/pair` on the CPU thread.

## 6. Reproducible Commands

```powershell
# 1. Isolated Release build (max 2 workers, writes only under gitignored out/build/m0-rx6700xt)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/bench/build_m0_bench.ps1 -Jobs 2

# 2. Focused unit and contract tests
.\out\build\m0-rx6700xt\veyra_offline_bench_tests.exe
.\out\build\m0-rx6700xt\veyra_effect_availability_tests.exe
.\out\build\m0-rx6700xt\veyra_ffx_version_select_tests.exe
.\out\build\m0-rx6700xt\veyra_vfg_amd_dml_tests.exe --contract-only
E:\Tools\Veyra\build-environment\python\Scripts\python.exe -B -m unittest tests/unit/test_rx6700xt_m0_benchmark.py -v

# 3. Full 5-round interleaved RX 6700 XT SDR/HDR10 benchmark suite
E:\Tools\Veyra\build-environment\python\Scripts\python.exe -B scripts/bench/rx6700xt_m0_benchmark.py --rounds 5 --warmup-frames 12 --measure-frames 60 --corpus-frames 90
```

## 7. Verification, Error Accounting & Known Limitations

- **All Cases Passed Validation (Q3 Arithmetic, Q4 Zero Errors, Q7 Post-Run GPU Readback)**: `True` (`31` cases × `5` runs = `155` verified GPU runs, `0` device resets, `0` invalid FG frames).
- **Physical Display Scope**: All figures above are headless offline D3D12 compute/engine measurements. Physical monitor scanout, FreeSync/fixed-refresh pacing, and HDMI-to-photon display latency are **not** claimed by this harness.
- **Session Isolation**: Daily and Tester installations, credentials, controller background hooks, and Remote Play state were untouched.
