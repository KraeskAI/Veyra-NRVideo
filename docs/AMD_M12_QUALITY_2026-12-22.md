# AMD M12: confidence-aware VFG Medium and adaptive NIS sharpening

Date: 2026-12-22. RX 6700 XT, driver 32.0.21045.35002. Offline bench, production graph, AMD DirectML VFG route.
This replaces the CPU-only [checkpoint](AMD_M12_CHECKPOINT_2026-12-22.md). Footage and images are not in Git.

## Verdict

**Both experiments are negative. Do not enable either arm.** Keep NIS 1440p sharpness 25 with the negative-luminance
fix, and VFG Medium 3x on 30 fps content, exactly as they are.

| Candidate | Result |
| --- | --- |
| VFG, one motion-compensated side where the two sides disagree (`warp-side`) | About 2-3% lower error on synthetic weaves; higher on occlusion and HUD text. On real withheld frames: whole-frame error moves by at most 0.1 code, and the pixels it changes are **worse on five of six windows**, better only on the disocclusion window. The netting **looks** crisper in one crop but is **not closer to the truth** on that window |
| VFG, unwarped nearer real picture where the sides disagree (`warp-near`) | Rejected: higher error on every synthetic weave and on five of six real windows (the sixth is almost still); uneven motion steps where it acts most |
| Structure-adaptive NIS sharpening (`nis-adaptive`) | NIS already adds almost nothing on flat areas. The adaptive gain mostly weakens sharpening of faint and medium detail. Against a known reference it is ahead of sharpness 0 by 0.13 dB at most and behind by up to 1.8 dB |

No perceptual winner is claimed. Nobody has watched the clips in motion or on an HDR display.

## Where the artifacts come from

`VfgAmdMedFinalWarp.hlsl` receives four per-pixel sampling offsets and four logits (two model stages summed), the two
real pictures, cut flags and reset. It has no forward/backward endpoint flow, no visibility map, no confidence and no
phase. It softmax-averages four warped samples.

- **Periodic mesh.** The error follows period ambiguity, not motion size: with the same 11 px motion, mean error is
  196 codes (of 1023) on a 16 px weave, 24 on a 64 px weave and 0.5 on plain translation. This is consistent with the
  offsets themselves being wrong (they were not dumped directly), which the merge pass cannot repair; choosing a side
  only removes part of the smear.
- **Newly exposed background.** The two sides disagree there. On the synthetic beam the flags hit 82% of the wrong
  pixels and 1% of the others. Choosing one side does not supply the missing background when the chosen offset is wrong.

## Candidates

Both are compile-time research arms. Without the define, the three affected shaders compile **byte-identical** to the
M11 bench (`88214533…` warp, `88b4eb12…` NisHdr, `2230b014…` NisHdrFp16). No C++, CMake, default or profile change.

| Arm | Define | Behaviour |
| --- | --- | --- |
| `warp-side` | `VEYRA_VFG_CONFIDENCE=1` | suspicion = `smoothstep(0.04, 0.12, …)` of the previous/current disagreement over 5 taps 3 px apart; blends toward the side with the larger softmax weight (soft, 4th power) |
| `warp-near` | `VEYRA_VFG_CONFIDENCE=2` | same suspicion; blends toward the unwarped real picture whose offsets are shorter |
| `warp-side-dbg` | `+VEYRA_VFG_CONFIDENCE_DEBUG` | `warp-side` with flagged pixels painted red |
| `nis-adaptive` | `VEYRA_NIS_ADAPTIVE` | per-output gain 0..1 on the four NIS sharpening constants from the 6x6 source luma support (gradient amplitude times coherence). Needs a one-line hook, written into a scratch copy of the NIS kernel; `third_party/nis` is untouched |
| `nis-unit` | `+VEYRA_NIS_GAIN_FLOOR=1.0` | hook present, gain 1: compiles to the baseline bytes |

The thresholds were set once, before any run, and never tuned. The first run had a scorer bug (frame-to-pair mapping);
its numbers were discarded.

## Synthetic controls (known reference)

Frame generation: 1920x1080 PQ, 30 fps in, Medium 3x, five scenes with analytic motion, reference = the same bench
without VFG on the analytic 90 fps picture. Mean absolute error in 10-bit codes (lower is closer).

| Scene | baseline | warp-side | warp-near | flagged share |
| --- | --- | --- | --- | --- |
| mesh, 16 px period (aliased) | 196.5 | 191.5 | 254.6 | 93% |
| mesh, 64 px period | 23.88 | 23.17 | 52.69 | 20% |
| occlusion (beam over texture) | 1.24 | 1.28 | 1.82 | 1.6% |
| static HUD strokes over motion | 0.87 | 0.98 | 1.08 | 2.3% |
| plain translation | 0.519 | 0.515 | 0.571 | 0.3% |

- Step error against the reference (temporal): 238 → 236 on the aliased mesh, 32.8 → 31.7 on the coarse mesh,
  0.81 → 1.07 on HUD strokes. No arm stalls.
- All arms emit 29 real and 58 generated pictures. Output digests were identical across repeated runs.
- **Cuts.** On a detected (dark to bright) cut the graph emits no generated picture, in every arm. The hard cuts between the
  five synthetic scenes are **not detected**, in the baseline too; this is existing behaviour and was not changed.

Scaling: 2560x1440 reference, lanczos to 1080p, x265, back through NIS. PSNR in dB, crf 24 / crf 34.

| Band | s0 | s25 | adaptive |
| --- | --- | --- | --- |
| flat ramp | 62.52 / 58.18 | 62.52 / 58.18 | 62.52 / 58.18 |
| noise added before encoding | 54.92 / 49.96 | 54.88 / 49.96 | 54.94 / 49.96 |
| faint true detail | 47.10 / 40.70 | 42.40 / 40.14 | 45.32 / 40.83 |
| hard edges and strokes | 25.30 / 25.42 | 25.30 / 25.41 | 25.30 / 25.41 |
| fine texture | 28.61 / 26.16 | 27.03 / 25.09 | 27.03 / 25.09 |
| near black | 54.60 / 48.19 | 54.60 / 48.19 | 54.60 / 48.19 |

The encoder removed most of the injected noise, so this control does **not** reproduce visible codec noise. PSNR also
penalises any sharpening; it shows what adaptivity gives up, not what looks better.

Halo and colour (same bench, against the known reference). Overshoot is the mean distance by which pixels on the
hard-edge band leave the range of the reference's 7x7 neighbourhood. Chroma error is mean |R−Y| and |B−Y| error on
eight saturated and neutral bars with faint and hard luma strokes, crf 24.

| Measure | s0 | s25 | adaptive |
| --- | --- | --- | --- |
| overshoot, crf 24 / crf 34 | 12.81 / 13.63 | 13.28 / 14.20 | 13.27 / 14.08 |
| near-black error, crf 24 / crf 34 | 0.662 / 1.485 | 0.662 / 1.485 | 0.662 / 1.485 |
| chroma error, crf 24 | 2.57 | 2.94 | 2.82 |

The adaptive arm does not change halo or near black, and its colour error sits between the two settings because it
sharpens less.

## Real texture, known motion

One picture of `h1_meshdown` (frame 150, netting) moved by whole pixels, so every 90 fps position has an exact
reference. No SR or restore. Motion is uniform over the frame; the scored area excludes a 160 px border.

| Motion per 30 fps picture (x, y = x/2) | MAE baseline / side | where side differs: baseline to side |
| --- | --- | --- |
| 6 px | 3.34 / 3.34 | 13.6 to 34.4 (163 pixels) |
| 12 px | 3.49 / 3.48 | 15.5 to 22.9 |
| 24 px | 3.95 / 3.94 | 17.7 to 21.8 |
| 48 px | 4.69 / 4.69 | 19.2 to 29.1 |

The baseline follows this netting closely under uniform motion, so the control **does not reproduce** the
`h1_meshdown` smear. It shows that the arm does not help here and is worse on the pixels it changes. The smear on the
real window therefore involves something a pan lacks (non-uniform motion or layers); which, was not determined.

## Real footage

Excerpts: M11's `h1_meshdown`, `h5_inout`, `h4_sign`, `h2_swamp`, `t1_maptext` (all already seen by M11) and two windows
reserved before extraction and not used before: `u1_9000`, `u2_18000` (source frames 8880 and 17880, 180 pictures).

VFG runs use the M11 spatial config (NIS 1440p s25, compression restore 0.5, HDR detail 0.3), every second source
picture, Medium 3x. Baseline outputs overlapping M11's `cr-exp-fixed-fg-med` were byte-identical (45/45).

"Withheld" is a real reference: every 4th picture in (every other distinct one), 2x, no SR, compared with the picture
left out. Motion per pair is twice the live case and the source is compressed.

VFG. Error is mean absolute, 10-bit codes. "Where it differs" compares baseline and arm on the same pixels, those
the arm changed by more than 24.

| Window | flagged share | withheld: baseline / side / near | where side differs: baseline to side | where near differs: baseline to near |
| --- | --- | --- | --- | --- |
| `h1_meshdown` | 32.2% | 38.39 / 38.49 / 40.38 | 94.8 to 98.4 | 91.7 to 105.7 |
| `h5_inout` | 6.2% | 25.77 / 25.68 / 27.77 | 94.6 to 92.5 | 85.7 to 106.6 |
| `h4_sign` | 1.8% | 4.09 / 4.10 / 4.25 | 54.9 to 58.6 | 41.3 to 67.7 |
| `h2_swamp` | 2.3% | 5.76 / 5.76 / 5.90 | 51.3 to 58.4 | 38.5 to 65.4 |
| `u1_9000` | 1.9% | 10.91 / 10.92 / 11.03 | 62.0 to 67.0 | 43.7 to 63.9 |
| `u2_18000` | 0.1% | 0.62 / 0.63 / 0.62 | 104.6 to 112.1 | 76.5 to 63.1 |

`u2_18000` turned out to be an almost still scene, so it says little about motion.

NIS, FG off. "Added" is the mean luma change that s25 makes over s0, split by the local activity of the s0 picture.

| Window | flat areas: added by s25 | detail: added by s25 | share kept by adaptive: flat / weak / detail | pulse on static pixels: s25 to adaptive |
| --- | --- | --- | --- | --- |
| `h1_meshdown` | 0.027 | 9.42 | 64% / 62% / 98% | 0.847 to 0.790 |
| `h5_inout` | 0.046 | 4.60 | 60% / 58% / 84% | 0.113 to 0.085 |
| `h4_sign` | 0.085 | 5.29 | 60% / 63% / 84% | 0.221 to 0.169 |
| `u1_9000` | 0.052 | 4.51 | 59% / 54% / 80% | 0.240 to 0.170 |
| `u2_18000` | 0.077 | 6.59 | 59% / 62% / 94% | 0.023 to 0.018 |
| `t1_maptext` | 0.022 | 5.08 | 65% / 74% / 98% | 0.001 to 0.000 |

On flat areas NIS s25 adds at most 0.085 codes on these windows, far below one code step. The smaller "pulse" under
adaptive follows from sharpening less, not from telling noise apart from texture.

The four `h1_meshdown` VFG outputs had identical digests in two separate runs.

What the crops show (one agent, stills; the PNGs are scaled PQ code values, not tone mapped):

- `h1_meshdown`: in the most changed crop `warp-side` restores a visible weave where the baseline smears it. Over all the
  pixels it changes in this excerpt the withheld score is worse (98.4 against 94.8), so the crisper weave is not evidence
  of a more correct one.
- `h5_inout`: a fast beam pass is badly warped in **both** arms and the compass letter beside it is doubled in both.
  `warp-side` has fewer translucent ghost layers and a new ragged, streaked beam edge. (The chevron missing from the
  generated pictures is also missing from the next real picture, so it is not evidence of loss.)
- `h4_sign`: around a moving hand and shoe both arms leave a similar smear; no visible gain.
- `h2_swamp`: the most changed block is static HUD text and icons. They are flagged, yet the two arms look the same.
- `u1_9000`: scattered flags over foliage and a panel edge; no visible gain.
- `u2_18000`: a HUD icon is replaced between two pictures. The baseline cross-fades the old and new icon;
  `warp-side` largely snaps to one of them, changing one icon at the first generated picture. This is a temporal
  tradeoff (an early pop instead of a fade), not a recovery of anything.
- NIS: s25 and adaptive are hard to tell apart on netting, wood, icons and small map text; flat sky is identical in
  all three.

## Tests

The first delivery of this report (sealed `4de42c52`) failed independent QA because the changed test file skipped
all of its GPU cases without the two environment variables, so nothing executed. `test_m12_quality.py` now also
has 8 cases that need no GPU (6 on the controls and measures, 2 that compile the research shaders and need `dxc`).
In the follow-up run on the same host:

- `python -I -B -m unittest discover -s tests/eval -p test_m12_quality.py` without the variables: 19 run, 8 pass,
  11 skipped. With the two colour and halo cases added it is 21 run and 13 skipped.
- The same command with the variables, scratch `verify-a2`: 21 run, all pass, 102 s.
- A first GPU run there reproduced the earlier frame-generation and sharpening digests exactly, and the disabled
  shaders again equalled the donor's.
- `veyra_nis_gpu_tests` (M11 `build2`, same NIS shader bytes): pass, negative-luminance cases included.

Not run again: `test_veyra_eval.py` and `test_m12_ambiguity_probe.py`, whose sources are unchanged. Earlier delivery:

Run: `tests/eval/test_m12_quality.py` (11 cases on the GPU, all pass), `veyra_nis_gpu_tests` (M11 binary, whose NIS
shaders equal the define-off compile of this source; pass), `tests/eval/test_veyra_eval.py` (38 run, 1 skipped, pass)
and `tests/eval/test_m12_ambiguity_probe.py` (3 pass). Not run: quick and full suites, `veyra_live_timing` (no pacing
code touched), other GPU tests. No C++ was rebuilt.

## Cost context (not a gate, frames were being read back)

VFG batch median 32.50 ms baseline, 32.65 `warp-side`, 32.70 `warp-near` (1080p synthetic). NIS pass 1.16 ms s25,
1.70 ms adaptive at 1440p.

## Not done

- The combined run (`combo`, adaptive NIS into unchanged VFG Medium, `h1_meshdown`) only shows that the route runs
  (15 real, 30 generated in both arms). It was not scored: there is no confirmed VFG candidate to combine.
- Crops were inspected as stills by one agent; no motion playback.
- Clips exist for `h1_meshdown`, `h5_inout` and `u1_9000` only.
- No motion playback, HDR display viewing or blind review. No live scheduler, pacing or latency measurement.
- No confidence signal from the model's internal cost volume or from a second reverse-flow pass; neither is exposed to
  the merge shader.

## Reproduce

Scratch: `E:\Tools\Veyra\hydra2-m12-quality` (same volume as the donor, benches are hard-linked copies).

```powershell
$S='E:\Tools\Veyra\hydra2-m12-quality'
python scripts\eval\m12_quality.py build --scratch $S --donor E:\Tools\Veyra\hydra2-m11-quality\bench-fixed
python scripts\eval\m12_quality.py fg    --scratch $S
python scripts\eval\m12_quality.py nis   --scratch $S
python scripts\eval\m12_quality.py real  --scratch $S --input <excerpt.mkv> --name <window>
python scripts\eval\m12_quality.py combo --scratch $S --input <excerpt.mkv> --name <window>
$env:VEYRA_M12_SCRATCH=$S; $env:VEYRA_M12_DONOR='E:\Tools\Veyra\hydra2-m11-quality\bench-fixed'
python tests\eval\test_m12_quality.py
python scripts\eval\m12_quality.py pan   --scratch $S --input <h1_meshdown.mkv> --frame 150
```

The two unseen excerpts are frame-exact cuts of the M10 `daylight-original.mp4`, one per window (start `F` is 8880 or
17880):

```powershell
ffmpeg -i daylight-original.mp4 -vf "select='between(n\,F\,F+179)',setpts=N*1001/60000/TB" -fps_mode passthrough `
  -frames:v 180 -c:v ffv1 -level 3 -g 1 -pix_fmt yuv420p10le -color_primaries bt2020 -color_trc smpte2084 `
  -colorspace bt2020nc -color_range tv <excerpt.mkv>
```

`real` writes HDR10 and SDR (hable, 203 nits) side-by-side clips, baseline left, for windows named in
`$S\clips-for`. `$S\build.json`, `fg.json`, `nis.json`, `real_*.json` hold hashes and numbers; `runs\*\command.json`
the exact bench commands of the synthetic arms.

## Next build and next hypothesis

Next build: no change from M11's settings. If the netting is pursued, the fix has to be in the motion estimate (for
example carrying the previous pair's motion as a prior, or testing several candidate offsets per block), because the
evidence points to offsets that are already wrong when they reach the merge pass.
