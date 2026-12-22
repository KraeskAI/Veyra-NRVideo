# AMD M10: real-gameplay visual comparison, capture and replay

Date: 2026-12-22. Status: the harness works on synthetic clips. **No real PS5 footage has been run, so there is no
visual winner.** No console was contacted, and no installed Veyra build, checkout or profile was changed.

## What you need to do once

One clip is enough to start. The 14 s trophy clip in *Recently created* works.

1. On the PS5: Media Gallery, select the clip, **More**, **Copy to USB Drive**. (Trophy and activity auto-captures
   are not uploaded to the PS App, so USB is the only route for that clip.)
2. Copy it from the USB drive into an empty local folder, for example `E:\项目\Veyra\tests\m10-real\inputs`.
3. With no Veyra window open, run from this repository (needs Python with `numpy`, and `ffmpeg` / `ffprobe` with
   libx264, libx265 and zscale on `PATH`; all present on this machine):

```powershell
# Stage 1: each stage on its own, no frame generation. Open report.md and the review folders.
python scripts\eval\veyra_eval.py run `
  --bench E:\Tools\Veyra\hydra2-m10-eval\exp\veyra_amd_offline_bench.exe `
  --inputs "E:\项目\Veyra\tests\m10-real\inputs" --origin ps5-usb `
  --groups isolation --out "E:\项目\Veyra\tests\m10-real\stage1"

# Stage 2: combinations and frame generation, plus the withheld-frame interpolation check.
python scripts\eval\veyra_eval.py run `
  --bench E:\Tools\Veyra\hydra2-m10-eval\exp\veyra_amd_offline_bench.exe `
  --inputs "E:\项目\Veyra\tests\m10-real\inputs" --origin ps5-usb `
  --groups combo,fg --holdout --out "E:\项目\Veyra\tests\m10-real\stage2"
```

Each takes up to five 1 s segments (cut, motion, detail, dark, bright highlights; fewer if the clip is too short to
hold them apart). Let it run unattended. A synthetic HDR run made 432 output frames and 1.3 GiB of frame stores in
under 8 minutes, mostly checking and encoding. Scaled to five 1 s segments of 60 fps footage, expect very roughly one to
three hours and 10 to 50 GB per stage. Real footage has not been timed. The run
stops at `--max-gib` (default 80) and then marks `report.md` INCOMPLETE; `--max-segments 3` is the shorter run.

To change the combinations in stage 2 after seeing stage 1, edit `scripts/eval/matrix.json`.

The bench at that path was built for this task from Experimental `51382cee` plus the bench patch described below,
and already has its runtime files. If it has been removed, rebuild it (see *Building the bench*). Do not commit the
output folder: it contains your footage.

If the run prints `every other picture repeats`, the game renders 30 fps into a 60 fps recording. Add
`--content-step 2` and use a new `--out`, otherwise the frame-generation results are meaningless.

## Getting real footage

| Route | What it gives | Limits |
| --- | --- | --- |
| Media Gallery, Copy to USB (`--origin ps5-usb`) | The console's own recording file | Still a lossy encode, not the game's render |
| PS App download (`--origin ps-app`) | Manually created clips only | At most 1920x1080 and under 3 minutes, kept 14 days, no trophy or challenge auto-captures |
| Received Remote Play stream (`--origin remoteplay-capture`) | The exact compressed video Veyra received | Needs the separate recorder build; not yet run against a console |

Sources: [PS App game captures](https://www.playstation.com/en-us/support/games/ps5-game-captures-ps-app/),
[Media Gallery](https://www.playstation.com/en-us/support/games/ps5-media-gallery-view-screenshots/). PS5 clips can
include microphone and party voice; the harness never reads audio. Sony's pages do not state the file format or HDR
behaviour, so the intake reports what each file actually says.

None of these is a ground truth. A USB clip is the best original reference available; a received stream is
stream-compressed input. The manifest records `groundTruth: false` for every file.

Intake alone (no GPU) lists codec, size, rate, HDR tags and warnings, rejects files that do not decode completely,
and sorts or filters:

```powershell
python scripts\eval\veyra_eval.py intake --inputs <files or folders> --recursive --sort duration --hdr hdr `
  --match "*.mp4" --origin ps5-usb --out catalog.json
```

## What a run does

1. Probes and fully decodes every input.
2. Picks up to `--max-segments` (5) windows of `--seconds` (1) each: a cut, the most motion, the most detail, the
   darkest and the brightest highlights. `--segments 12.5:text 40:pan` chooses them by hand, which is the way to
   make sure HUD text, foliage and a vehicle pan are covered. When a descale condition is selected, every condition
   gets at least 120 warm-up frames, as far as the clip has that many before the segment.
3. Runs each condition through `veyra_amd_offline_bench --live-graph`: the production decoder, stage description and
   `EnhanceGraph`. It dumps every output frame with its source index, kind (real, generated, hold) and PTS, then
   keeps them as lossless FFV1.
4. Shows every output at 2560x1440 with a model of the final present shader, then writes the review files.

This is **native offline replay of a stored bitstream through the graph**. It has no scheduler, no display pacing,
no frame dropping and no capture-time deduplication. It is not file-backed scheduler replay
(`tests/integration/LivePresentationTests.cpp --file-continuity`, which opens a window) and not an interactive
Remote Play session.

### Matrix

`scripts/eval/matrix.json`, output 2560x1440, source cadence, source colour. Edit it to change the set.

| Group | Conditions |
| --- | --- |
| `isolation` (no FG) | bypass; NIS, FSR 3.1, FSR 4.1.2; compression restore 0.5 and 1.0 (0 is bypass); HDR detail 0.3, 0.6, 1.0 (HDR inputs only; 0 is bypass); NIS and FSR 3.1 with content-aware descale |
| `combo` (no FG) | Experimental now (NIS + restore .5 + HDR .3), FSR 3.1 and FSR 4.1.2 with the same restoration, FSR 4.1.2 + restore .5 alone |
| `fg` (3x) | Daily with VFG Medium and High; Experimental now with Medium and High; FSR 4.1.2 combo with Medium |
| `4k` (not default) | NIS and FSR 4.1.2 rendered at 4K and shown at 1440p: `--groups isolation,combo,fg,4k` |

Stronger restoration than 1.0 is not offered. On AMD, "VFG" is the DirectML backend: the bench labels it
`NVIDIA-VFG` and also records `vfgDirectMl: true`.

### Outputs

In `<out>/<segment>/review/`:

- `sheet_full.png`, `sheet_crop_*.png`: matched full frames and 2x nearest-neighbour crops of the same output frame.
- `strip_*.png`: consecutive output slots including generated frames, marked R (real), G (generated), - (held).
- `ab_<a>__<b>.mp4`: synchronised side by side on one timeline; a lower-rate side holds its frame. FG pairs also get
  `_quarter.mp4` (quarter speed). HDR inputs also get `_hdr10.mp4`.
- `full_<condition>.mp4`: full-frame clips for the current and Daily settings.
- `blind/pair*.mp4` with `blind/scorecard.csv`; the side assignment is in `blind_key.json`, one level up. Score
  first, then open the key. Only the left/right side is hidden: pair numbers follow the matrix order, so someone who
  knows the matrix knows which two conditions a pair compares.

`<out>/report.md` and `results.json` hold the exact arguments, hashes of every frame, findings, timings and failures.

**HDR:** PNG sheets and the plain `.mp4` previews are one fixed SDR tone map (203 nit reference, 1000 nit white),
the same for every side. They are not evidence of HDR fidelity. Judge HDR on the `_hdr10.mp4` files on the HDR
display; those are HEVC Main10 re-encodes (CRF 12), and the lossless FFV1 stores are the native evidence. A
`.mp4` preview is 4:2:0; use the PNG crops for fine text.

### Numbers

- Descriptive only (not quality scores): edge and detail energy, temporal change.
- `--holdout`: every third frame is given to VFG Medium and High at 3x, and the generated frames are scored (PSNR,
  SSIM) against the withheld decoded frames, next to "repeat previous" and "linear blend". Pairs spanning a cut are
  excluded (the same cuts the segment picker finds). The reference is a lossy recording, and the 20 fps input is harder than normal playback.
- No PSNR or SSIM is computed for scalers or restoration: there is no higher-resolution reference.
- No OCR metric: Tesseract is not installed on this machine.
- GPU milliseconds are recorded for context. They never decide which option is kept.

The harness reports `NO EFFECT` when a stage that should change pixels produces identical frames, fails a run when
real frames change under frame generation, repeats chosen conditions to check byte-identical output, and refuses to
run while a Veyra window is open.

## Capturing the received Remote Play stream

Off unless compiled in **and** asked for in the environment:

- build with `-DVEYRA_ENABLE_REMOTEPLAY=ON -DVEYRA_ENABLE_STREAM_CAPTURE=ON` (default `OFF`);
- set `VEYRA_STREAM_CAPTURE_DIR` to an absolute local folder for that session. Optional
  `VEYRA_STREAM_CAPTURE_MAX_MB` (default 1024, at most 4096) and `VEYRA_STREAM_CAPTURE_MAX_SECONDS` (default 120,
  at most 600). Invalid values leave it off.
The limits apply per connection: every new connection, including a reconnect, starts its own recording in its own
folder. Set the variable only for the one session you mean to record.

It records compressed H.264/H.265 video samples at the Chiaki `VideoSample` boundary, before decode and
enhancement: no audio, input, credentials, keys or network data. A separate writer thread takes them through a
bounded queue; if the disk falls behind, pictures are dropped and recording resumes at the next IDR. It starts at
parameter sets plus IDR and stops at the size or time limit, a format change or a write error. Timestamps are local
arrival times, not console PTS. End the session by disconnecting normally: `summary.json` is written then, and the
converter refuses a recording without it.

```powershell
python scripts\eval\veyra_eval.py convert-capture <dir>\rpcap-... E:\...\session.mkv
python scripts\eval\veyra_eval.py run --bench <bench> --inputs E:\...\session.mkv --origin remoteplay-capture --out <new dir>
```

The converter assigns a constant frame rate, keeps the recorded bitstream unchanged, and refuses a stream that
reorders pictures.

**Still to do (smallest next task):** build a complete separate app with QML and the two flags, then one short
session that you start and play yourself. Only `veyra_remoteplay_chiaki` was compiled here; a playable app was not
built, and the recorder has not seen a real console stream.

## Building the bench

The bench patch applies to both trees (`tools/amd_offline_bench/main.cpp` is identical between them). It adds
`--dump-seq`, `--dump-max-bytes` and `--live-graph`.

Compare the pixels you actually run by building from the **Experimental** source with that patch. Use an ASCII
path: incremental Ninja builds failed here under `E:\项目`, which is why this task's builds are in
`E:\Tools\Veyra\hydra2-m10-eval` rather than the usual project build folders.

```powershell
powershell -NoProfile -Command "& '<src>\scripts\bench\build_m0_bench.ps1' -WorkspaceRoot '<src>' -BuildDir '<ascii build dir>' -Targets @('veyra_amd_offline_bench','veyra_stream_capture_tests')"
python scripts\eval\veyra_eval.py stage-runtime --bench-dir <ascii build dir> --donor E:\Tools\Veyra\build-environment\amd-experimental-build
```

The donor is only read.

## Research branch and Experimental differ

Compared: research `edfdfb9b` and Experimental `51382cee`, merge base `612d3c58`. Experimental alone has
`f8e7bafa`, `cf465067` (M8) and `51382cee`; the research branch alone has three documentation commits. Nothing was
merged.

The pixel-path difference: in the research tree, compression restoration is computed but **not fed to** XeSS,
DLSS SR, mixed double SR, a monitor-reduced preview, or the Intel Arc driver-DLL FSR 4 backend. Experimental routes
it to them. Content-aware descale gating with double SR also differs. None of those is a cell in this matrix: NIS,
FSR 3.1, SR off and the official FSR 4.1.2 upscaler (the `fsr4` cells, which run through the FSR upscaler branch)
read the restored picture in both trees. For `sr-fsr4` and `fsr4-restore-050` the two benches gave byte-identical
frames (15 of 15 each). Use an Experimental-source bench anyway if you add any of the other paths.

## Results on synthetic clips

Run on 2026-12-22, RX 6700 XT, offline. These show that the harness runs and maps frames correctly. They are
**not** evidence about PS5 picture quality. Outputs are in `E:\项目\Veyra\tests\hydra2-m10-eval` (`g17-hdr`,
`g17-sdr-research`); each has a `report.md` and a `review` folder per segment with sample A/B clips.
The HDR run predates the descale warm-up change below, so its two descale pairs were never exercised.

| Run | Bench source | Input | Outcome |
| --- | --- | --- | --- |
| HDR10, all 20 default conditions | Experimental `51382cee` + bench patch | `synth_cut_hdr10.mp4` (has no real hard cut), 15 frames at 30 fps | all `ok`; repeats of current and current + VFG Medium byte-identical (15/15, 45/45) |
| SDR, 6 conditions, cut and motion segments | research `edfdfb9b` + this change | corpus `synth_native_1080p30_sdr.mp4`, inverted from frame 45 to make a hard cut | all `ok`; decoded frames unchanged under VFG (15/15); NIS, FSR 4.1.2 and VFG Medium repeats byte-identical |

Interpolation against withheld frames (PSNR dB / SSIM; every 3rd frame in, 3x out; 6 to 8 generated frames each):

| Segment | VFG Medium | VFG High | repeat previous | linear blend |
| --- | --- | --- | --- | --- |
| HDR motion | 36.30 / 0.893 | 36.87 / 0.898 | 28.99 / 0.755 | 30.18 / 0.790 |
| SDR cut (cut pair excluded) | 28.02 / 0.780 | 28.46 / 0.795 | 18.68 / 0.462 | 20.09 / 0.482 |
| SDR motion | 28.09 / 0.784 | 28.61 / 0.800 | 18.19 / 0.454 | 19.63 / 0.473 |

This says the generated frames are placed correctly (far above holding or blending). It does not say Medium and High
look different on real footage. GPU graph time read during the HDR run, for context only: bypass 0.6 ms, NIS 2.0,
FSR 3.1 7.5, FSR 4.1.2 13.1, VFG Medium 3x about 35, VFG High 3x about 71.

**Content-aware descale is not yet shown to do anything.** On native synthetic content, and on the corpus clip
pre-scaled from 720p, it reached a verdict of "not upscaled" and changed no pixel. On a clean bicubic 720p upscale it
reached no verdict within 135 frames. The report now states which of these happened, so "identical" is not read as a
comparison. It needs 3 equal verdicts from probes 30 frames apart.

A later run of the current harness (`g18\hdr`, same bench, `synth_native_1080p30_hdr10.mp4`, 0.4 s segments, five
conditions, `--holdout`) picked motion, detail, dark and highlight segments (the clip has no cut). All 20 condition runs
were `ok`, the repeats were byte-identical (12/12 and 36/36) and VFG Medium / High scored 37.6 to 38.3 dB against 29
to 31 dB for repeat or blend. Its sheets and labels were checked by eye.

Harness tests: `tests/eval/test_veyra_eval.py`, 31 tests, 30 pass and the opt-in GPU comparison with `PresentBlit` is
skipped unless `VEYRA_PRESENT_SCALING_TESTS` is set; that comparison passed in an earlier run and the present model has
not changed since. They run under `python -I`, so labels and PNG files are drawn without Pillow.

Recorder and build checks: `veyra_stream_capture_tests` reports no failures (compiled again from this source) and
`veyra_offline_bench_tests` (46) passed under CTest in an earlier run. The Chiaki
backend compiles with the recorder on and off; with the default `OFF` neither Remote Play library contains a recorder
symbol or string. No recording has been made from a console.

## Limits

- Synthetic clips prove the plumbing and mapping only. They say nothing about PS5 picture quality.
- The present model matches the real `PresentBlit` shader within 1.63 ten-bit codes (99th percentile about 1.1) at
  the three sizes tested; it is not bit exact.
- Window display behaviour (VRR, fixed-refresh pacing, XeSS takeover) is out of scope.
- `tests/integration/PresentScalingGpuTests.cpp` currently fails at GPU setup: its root signature lacks the `b1`
  constant buffer that `PresentBlit.hlsl` now declares. It is not registered in CTest. The comparison above used a
  scratch-only fix; the repository file is unchanged.
- Continuum was unavailable (`PROJECT_NOT_FOUND`), so nothing was logged there.
