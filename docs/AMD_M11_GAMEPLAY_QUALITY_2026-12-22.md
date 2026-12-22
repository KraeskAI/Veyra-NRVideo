# AMD M11: real-gameplay visual quality

Date: 2026-12-22. RX 6700 XT, driver 32.0.21045.35002. Offline replay of the M10 capture through the production
enhancement graph. No console was contacted, no installed build or profile was read or changed, and no footage or
image is in Git.

## Verdict

| Question | Result |
| --- | --- |
| Current Experimental (NIS 1440p + compression restore 0.5 + HDR detail 0.3) | Has a **visible defect**: solid black blocks on HUD elements. Fixed in `shaders/Nis.hlsl` |
| 1440p scaler | **NIS sharpness 25** looks firmest on still crops. FSR 3.1 is a visible regression. FSR 4.1.2 keeps structure but is softer |
| Compression restore, HDR detail | **Inconclusive**: no difference I could establish by eye at 1:1 |
| Frame generation cadence | The game renders about 30 fps inside the 60 fps stream. VFG 3x on the raw stream repeats pictures. The existing **remove duplicate frames, 60→30** setting is the next thing to try |
| Generated frames on fine netting | **No winner.** Medium and High both smear the weave |

How far this goes: the spatial and cadence judgements are one agent looking at still crops and frame strips in a fixed
SDR tone map, not a blind test, not motion playback and **not HDR**. The HDR10 A/B clips exist for that and nobody has
watched them yet. Nothing here was run through the live scheduler or a display.

## Input

| File | SHA-256 |
| --- | --- |
| `stream.h265` (505,271,514 bytes) | `F853464FE45574459B2DDF70F0096526485BC51E0F4B1E199F4ADB3A2F78808E` |
| `index.jsonl` (1 config + 23,139 picture rows) | `B295642F67634D704ACB06AA0A9C67031CE3F5C05C5DF307FFEBC22D1F035617` |
| `summary.json` (0 drops, 0 losses, normal stop) | `0C6156E25ED2C0FF9CEBAD55716244BB27E737C632A65732A0B7E7EE3E9E066C` |
| `daylight-original.mp4` (no-encode remux) | `558E58B2CBD2C7FAFDEFAC5644BB2033CD30CE7400FE0212478E4D2D28423796` |

HEVC Main10, 1920x1080, PQ / BT.2020, 59.94 nominal. The stream is stream-compressed input, **not ground truth**.
Timestamps are local arrival times, so cadence below is the nominal one.

Each window is a lossless FFV1 excerpt of 120 warm-up and 60 pictures. Every excerpt frame's MD5 matched the decode of
the source stream. The tuning split was used to form opinions and the held-out split to check them.

| Window | Split | First measured source frame | Content | Duplicate-picture step |
| --- | --- | --- | --- | --- |
| `t1_maptext` | tuning | 1400 | map menu, small text, static | 1 (still) |
| `t2_village` | tuning | 5100 | foliage, sign text, character | 2 |
| `t3_road` | tuning | 3900 | driving, power lines, palms | 2 |
| `t4_meshin` | tuning | 15750 | netting, dark interior | 2 |
| `h1_meshdown` | held out | 21150 | netting, fast motion | 2 |
| `h2_swamp` | held out | 11700 | vegetation, water, vehicle | 2 |
| `h3_card` | held out | 19500 | title text, art close-up | 1 (still) |
| `h4_sign` | held out | 6560 | foliage, wires, occlusion | 2 |
| `h5_inout` | held out | 16500 | indoor/outdoor HDR, HUD icons | 2 |

Held-out, tuning-rerun, frame generation and flow runs measured the first 30 pictures of each window; the first
tuning sweep (`stageA`: the wider set of sharpness, 4K, restoration and HDR detail arms) measured 60. It is complete for
`t1_maptext` to `t3_road`; on `t4_meshin` it was cut off by the previous attempt's time limit and has no report.

## Builds and backends

Bench: Experimental `51382cee` plus the M10 bench patch, SHA-256 prefix `62b36e2965a718c4`. Output 2560x1440.
The "fixed" arms use **the same executable** with only `NisHdr.dxil` and `NisHdrFp16.dxil` replaced:

| Shader | Before | After |
| --- | --- | --- |
| `NisHdrFp16.dxil` | `e7401146176b4c97` | `2230b01403e6a3b9` |
| `NisHdr.dxil` | `acfa2d79abb1d1d3` | `88b4eb129bbe867f` |

Compiling the unfixed source with the same `dxc` flags reproduced the shipped `e7401146…` exactly, and the CMake
build of the fixed source produced the two "after" files. `NisSdr.dxil` is unchanged.

FSR 4 arms required provider `4.1.2` and passed. Every frame generation arm reported `vfgDirectMl: true` (the bench
labels the AMD backend `NVIDIA-VFG`) with Medium flow at 540. Repeated runs were byte-identical.

## Defect: black blocks from NIS in HDR

The NIS kernel takes `sqrt(luminance)` of linear HDR input. scRGB stores colours outside BT.709 as negative channels,
so rounding can leave a texel's luminance slightly below zero. `sqrt` returns NaN and the filter taps spread it.

- New GPU test `veyra_nis_gpu_tests`: before the fix, one texel of luminance -0.00005 blanked **55 output pixels** on
  this GPU, while a black texel blanked none. After the fix all three cases blank none and produce no sparks.
- Real footage: solid black blocks on map text (`t1_maptext`) and on a HUD vehicle icon (held-out `h5_inout`), both
  with current Experimental settings. The fixed shader draws the text and icon.
- `third_party/nis` is unchanged; the clamp is applied from `shaders/Nis.hlsl`.

Pixels changed by the fix (same executable, same frames):

| Window | Settings | Outputs with black blocks, before | Black pixels before → after |
| --- | --- | --- | --- |
| `t1_maptext` (tuning) | current Experimental | 30 of 30 | 1,320 → 0 |
| `h5_inout` (held out) | current Experimental | 1 of 30 | 48 → 0 |
| the other seven windows | current Experimental | none | no pixel changed |
| all nine windows | NIS alone | none | no pixel changed |

So compression restoration supplies the negative-luminance texels on this footage. A black pixel here is one with all
channels below 32 of 1023 that differs from the fixed output by more than 200.

Only HDR NIS is affected. Daily's SR-off path never runs this shader.

## Spatial comparison

What was visible, by scene:

| Scene | Better | Worse |
| --- | --- | --- |
| Netting, held out | NIS and Experimental: highest contrast weave | **FSR 3.1 s60 destroys the mesh** into washed-out noise. FSR 4.1.2 + restore + HDR flattens it slightly |
| Foliage and wires, held out | NIS: firmer leaves and wire than SR off and FSR 4.1.2 | FSR 3.1 softest |
| Title text, held out | SR off, NIS, FSR 4.1.2 too close to separate | FSR 3.1: jagged, mottled outlines |
| Sign text, tuning | NIS: firmer strokes than SR off and FSR 4.1.2 | NIS s75: hard jagged edges. FSR 3.1: speckle |

NIS is a sharpening scaler. It also raises codec block noise, visible as speckle in flat sky. It does not recover
detail that the stream no longer has. FSR 4.1.2 rendered at 4K and shown at 1440p was softer, not better. Content-aware
descale judged the picture "not upscaled" and changed no pixel, so it was not compared.

Edge energy is recorded in the run reports and **was not used to rank arms**: the added negative controls show it
rises for an oversharpened picture that is further from the reference. No PSNR or SSIM is claimed for scalers.

## Frame generation

Eight of the nine windows have a picture that changes only every second frame (the other is a still menu or card).
The bench has no deduplication. "Content rate" below feeds VFG every second picture, which is what a uniform 60→30
removal would keep.

Three held-out windows, VFG Medium and High at 3x, Daily-like and fixed Experimental spatial settings:

| Window | Generated outputs that copy the previous one, 60 fps stream → content rate | Same generated picture at both cadences? (median mean difference, of 1023) | Artifact seen on generated frames |
| --- | --- | --- | --- |
| `h1_meshdown` | 49% → 0% | close: 6 to 8 | netting loses contrast and smears |
| `h4_sign` | 51% → 0% | effectively: 0.3 | none seen on the moving edge and lettering |
| `h5_inout` | 51% → 0% | effectively: 0.4 to 0.5 | a sliver of sky bends into a hook where it is uncovered behind a beam |

VFG High did not remove either artifact, and I could not say from stills that it is better than Medium. GPU time per
generation batch was about 33 ms (Medium) and 70 ms (High) while frames were also being read back. That does not
decide quality and is not a live throughput figure; it does mean High may not be usable live.


- On the raw 60 fps stream, half the 3x outputs stand still while the scene moves, then motion jumps.
- At content rate every output advances. It produces 90 fps, not 180; the number of *different* pictures per second is
  about the same, but they are evenly spaced.
- The moving generated images are essentially the 60 fps arm's own, so this changes timing far more than image quality.
- **Netting smear and the disocclusion hook remain** at both cadences and both qualities.
- In Experimental the setting is the duplicate-frame removal switch (去除重复帧) with 60→30. It is **off by
  default**. I did not read any profile, so I do not know whether it is on in yours. Live deduplication was not exercised
  here, and it applies to 30 fps content only: turn it off for a 60 fps game.

### Correction attempted for the netting smear

Hypothesis: Medium VFG estimates motion at 540p, too coarse for a fine weave. Test: `--vfg-flow 1080` against 540 on
held-out `h1_meshdown` at content rate. **Not supported.** Generated frames still smeared the netting, with no
difference I could establish from the strip, at about twice the generation time (66 ms against 33 ms). No default
was changed.

The next hypothesis: a periodic mesh gives the motion estimate several equally good matches, so resolution cannot
disambiguate it. A test would mark low-confidence, repetitive regions and blend toward the nearer real picture there,
then compare the same strips. That is new shader work and was not attempted.

## Settings to try next

Nothing was installed or changed.

1. Experimental with the NIS shader fix: `--sr nis --sr-target 1440p --compression-restore-strength 0.5
   --hdr-detail-restore-strength 0.3`. This is the only change shown to remove a fault.
2. For 30 fps games, duplicate-frame removal 60→30 with VFG Medium 3x. Judge it by playing the `cr-*` clips first.
3. Do not use FSR 3.1 for this content.

## Local artifacts and reproduction

Everything is under `E:\Tools\Veyra\hydra2-m11-quality` and stays on this machine. `INDEX.md` there lists the clips,
crops, reports and `artifacts.sha256`. Each `results.json` holds the exact command of every arm.

```powershell
# one window; matrix_hold.json (scalers), matrix_fg.json (frame generation), matrix_tune.json, matrix_flow.json
python scripts\eval\veyra_eval.py run --bench E:\Tools\Veyra\hydra2-m10-eval\exp\veyra_amd_offline_bench.exe `
  --inputs E:\Tools\Veyra\hydra2-m11-quality\excerpts\h1_meshdown.mkv --origin remoteplay-capture `
  --matrix E:\Tools\Veyra\hydra2-m11-quality\scripts\matrix_hold.json --groups a `
  --segments 2.002:h1_meshdown --warmup-seconds 2.002 --seconds 0.5005 --out <new folder>
```

Harness additions: a condition may name its own `bench` (compare two builds on the same pictures) or `sourceStep`
(run at content rate on the full-rate timeline), and reports carry a stalled-output share.

## Tests

Run: `tests/eval/test_veyra_eval.py` (the whole file, which now includes the new cases) and `veyra_nis_gpu_tests`.
Not run: the quick and full regression suites, `veyra_live_timing` (no pacing code changed) and the other GPU tests.
The NIS shader change is the only product-path change.

## Limits and next hypothesis

- Still frames in SDR only; no HDR display judgement, no blind review, no live playback.
- The withheld-frame interpolation score was not run: half the source pictures are duplicates, and every-third-frame
  input at content rate would be 10 fps.
- The optional blind review, if you want to settle it: the `blind` folders under `hold\h1_meshdown` and
  `hold\h4_sign`.
- Continuum was unavailable (`PROJECT_NOT_FOUND`), so nothing was logged there.
