# AMD M14: context-aware coarse-to-fine motion in VFG Medium

Date: 2026-12-22. RX 6700 XT, driver 32.0.21045.35002. Offline bench, production graph, AMD DirectML VFG
Medium. Base `df03ddf7`. Footage, images, clips and binaries are not in Git.

## Verdict

**Do not adopt. Keep the current warp.** The estimator finds structure the model loses in some places, and no
tested way of compositing it is safe enough to use.

- **`c2f` (the hypothesised design) shows real gains and real damage.** A large `h5_inout` swirl is largely removed
  and `h1_meshdown` / `h6_netting` keep more netting. It also leaves speckle, black blocks and torn patches, drags
  static HUD text (synthetic error 8 to 24), and on pixels it visibly changes it is worse than the model on eight of
  ten windows.
- **Much of that damage came from one rule.** Where an estimate claimed only one real picture could see a surface, it
  replaced the model without any photometric check. The `two-sided` arm removes that rule: HUD text returns to 8.17
  (model 8.06), the 64 px mesh gain stays, and on changed pixels it beats the model on eight of ten windows.
- **`two-sided` is safer, not safe.** At 30 to 90 it still cuts an intact wooden post in `h5_inout` and adds
  hard-edged fragments on `h8_fanboat`. It also gives up the `h5` swirl repair and much of the netting gain.
- **Whole-picture gains are tiny.** Withheld error moves by 0.2 code or less (lower on eight windows, higher on
  `h10_scope` and `h1_meshdown`).
- **Fresh windows do not decide it.** `h10_scope` is marginally worse (9.07 to 9.10); `h11_street` is better (2.70 to
  2.64, 12 pictures better and 1 worse), with slightly crisper tree foliage on an enlarged still.
- **The hypothesised synthetic case is already solved by the model.** On a 16 px weave inside a distinctive moving
  frame the unchanged model has 100% of vectors within 2 px, at 11 and at 27 px per picture.

No perceptual winner is claimed. Stills and single clip frames were reviewed by one agent; no clip was watched in
motion and nothing was viewed on an HDR display.

## Estimator

`shaders/VfgAmdMedContextMotion.hlsl`, built only with `-DVEYRA_ENABLE_VFG_MOTION_RESEARCH=ON` (default OFF) and
selected per run by `VEYRA_VFG_MOTION_RESEARCH=<mode>`. It is an external estimator around the model's final
warp: no model weights or internals are changed. Two grids are estimated, one anchored on each real picture.

1. **Coarse:** per 16x16 block, matching cost of 33x17 displacements (+-64 x +-32 px, 4 px steps) on quarter
   resolution luma with a 64x64 px window.
2. **Anchors:** blocks whose best displacement is unique, good and textured, away from the picture edge.
3. **Propagation:** semi-global aggregation in four directions. Displacements within 0.004 of a block's best cost
   count as equally good, so aliases are decided by neighbours. The change penalty drops where block brightness
   changes (surface edge).
4. **Support:** only blocks connected to an anchor through coherent motion may replace the model.
5. **Fine:** per 8x8 cell, +-4 px around the nearby coarse vectors (less than half the 16 px weave period).
6. **At the output time:** pick vector and visible side(s) per cell from both grids, majority/medoid clean-up.
7. **Per pixel:** keep the model unless the cell is supported, matches, and differs by more than 1.5 px; veto
   where the pixel itself matches worse or does not change between the two pictures.

| Mode | Arm |
| --- | --- |
| 512 | `coarse`: steps 1-4 and 6-7 |
| 513 | `c2f`: with the fine step |
| 515 | `noprop`: control, `c2f` without propagation |
| 517 | `wrong-anchor`: control, anchor blocks' costs shifted 16 px |
| 769 | `two-sided`: `c2f`, but a cell only one real picture supports keeps the model |
| +8 | ablation: no per-pixel veto |
| +32 / +64 | views: vector used per pixel / estimate before the guard with anchor support |

Only the two current real pictures and the model tensors are read: no history, no future picture, no withheld
reference. A reset or detected cut skips every estimation pass.

## Synthetic, known reference

30 to 90, 12 scenes, 7 source pictures each, final shader, one run. All arms share one compositor. Real pictures were
identical, timelines equal and `off` equalled the donor. Mean absolute 10-bit luma error:

| Scene / region | off | coarse | c2f | two-sided | noprop | wrong anchor |
| --- | --- | --- | --- | --- | --- | --- |
| translate / all | 0.52 | 0.52 | 0.52 | 0.52 | 0.52 | 0.52 |
| translate / whole | 0.52 | 0.52 | 0.52 | 0.52 | 0.52 | 0.52 |
| mesh-ramp / all | 139.23 | 139.23 | 139.23 | 139.23 | 139.23 | 139.23 |
| mesh-ramp / whole | 139.23 | 139.23 | 139.23 | 139.23 | 139.23 | 139.23 |
| mesh-alias / all | 194.78 | 194.78 | 194.78 | 194.78 | 194.78 | 194.78 |
| mesh-alias / whole | 194.78 | 194.78 | 194.78 | 194.78 | 194.78 | 194.78 |
| mesh-reverse / all | 114.94 | 114.94 | 114.94 | 114.94 | 114.94 | 114.94 |
| mesh-reverse / whole | 114.94 | 114.94 | 114.94 | 114.94 | 114.94 | 114.94 |
| mesh-coarse / all | 22.80 | 17.94 | 18.21 | 18.22 | 22.56 | 22.80 |
| mesh-coarse / whole | 22.80 | 17.94 | 18.21 | 18.22 | 22.56 | 22.80 |
| layers / back | 100.43 | 100.41 | 100.41 | 100.43 | 100.42 | 120.58 |
| layers / front | 1.92 | 1.91 | 1.90 | 1.92 | 1.91 | 1.97 |
| layers / whole | 95.30 | 95.28 | 95.28 | 95.30 | 95.29 | 114.43 |
| occlusion / back | 0.41 | 0.42 | 0.42 | 0.41 | 0.41 | 0.41 |
| occlusion / front | 2.14 | 2.05 | 2.04 | 2.08 | 2.09 | 2.14 |
| occlusion / whole | 1.23 | 1.29 | 1.29 | 1.24 | 1.25 | 1.23 |
| hud-text / back | 0.75 | 0.98 | 1.15 | 0.75 | 1.11 | 1.28 |
| hud-text / text | 8.06 | 19.73 | 23.56 | 8.17 | 20.65 | 29.70 |
| hud-text / whole | 0.86 | 1.26 | 1.49 | 0.86 | 1.41 | 1.71 |
| framed / interior | 22.32 | 22.31 | 22.32 | 22.32 | 22.32 | 235.72 |
| framed / frame | 1.08 | 1.08 | 1.08 | 1.08 | 1.08 | 1.15 |
| framed / whole | 6.78 | 6.78 | 6.79 | 6.79 | 6.78 | 67.13 |
| framed-large / interior | 24.89 | 24.89 | 24.89 | 24.89 | 24.89 | 228.84 |
| framed-large / frame | 0.92 | 0.89 | 0.90 | 0.90 | 0.90 | 1.00 |
| framed-large / whole | 7.48 | 7.47 | 7.47 | 7.47 | 7.47 | 65.18 |
| framed-independent / interior | 24.10 | 23.02 | 22.06 | 22.07 | 24.09 | 226.95 |
| framed-independent / front | 2.12 | 2.04 | 2.02 | 2.02 | 2.02 | 2.15 |
| framed-independent / near-front | 144.61 | 196.44 | 161.50 | 151.07 | 182.43 | 181.80 |
| framed-independent / whole | 10.43 | 11.65 | 10.47 | 10.18 | 11.47 | 55.24 |
| parallax / interior | 20.85 | 20.85 | 20.85 | 20.85 | 20.85 | 239.46 |
| parallax / other | 0.62 | 0.62 | 0.62 | 0.62 | 0.62 | 0.62 |
| parallax / whole | 5.16 | 5.16 | 5.16 | 5.16 | 5.16 | 52.52 |

Vectors: share of textured pixels within 2 px of the truth, **before the guard** (`model`: the model's own
vectors). The last two columns are the guarded fallback coverage: the share of the region where the estimate replaced
the model.

| Scene / region | model | coarse | c2f | noprop | wrong anchor | replaced c2f | replaced two-sided |
| --- | --- | --- | --- | --- | --- | --- | --- |
| translate / all | 1.00 | 1.00 | 1.00 | 1.00 | 0.05 | 0% | 0% |
| mesh-ramp / all | 0.25 | 0.00 | 0.00 | 0.00 | 0.00 | 0% | 0% |
| mesh-alias / all | 0.07 | 0.00 | 0.00 | 0.00 | 0.00 | 0% | 0% |
| mesh-reverse / all | 0.54 | 0.00 | 0.00 | 0.00 | 0.00 | 0% | 0% |
| mesh-coarse / all | 0.48 | 1.00 | 1.00 | 0.49 | 1.00 | 47% | 47% |
| layers / back | 0.48 | 0.57 | 0.63 | 0.00 | 0.50 | 0% | 0% |
| layers / front | 1.00 | 1.00 | 1.00 | 1.00 | 0.22 | 0% | 0% |
| occlusion / back | 1.00 | 0.99 | 0.99 | 0.99 | 0.07 | 0% | 0% |
| occlusion / front | 0.31 | 0.05 | 0.04 | 0.06 | 0.04 | 8% | 4% |
| hud-text / back | 0.89 | 0.92 | 0.91 | 0.90 | 0.17 | 6% | 1% |
| hud-text / text | 0.94 | 0.82 | 0.69 | 0.72 | 0.44 | 21% | 4% |
| framed / interior | 1.00 | 1.00 | 1.00 | 0.08 | 0.08 | 0% | 0% |
| framed / frame | 1.00 | 1.00 | 1.00 | 1.00 | 0.01 | 0% | 0% |
| framed-large / interior | 1.00 | 1.00 | 1.00 | 0.08 | 0.04 | 0% | 0% |
| framed-large / frame | 1.00 | 1.00 | 1.00 | 1.00 | 0.01 | 1% | 1% |
| framed-independent / interior | 0.99 | 0.99 | 1.00 | 0.10 | 0.04 | 1% | 1% |
| framed-independent / front | 0.99 | 1.00 | 1.00 | 1.00 | 0.07 | 1% | 1% |
| framed-independent / near-front | 0.41 | 0.25 | 0.40 | 0.01 | 0.07 | 62% | 47% |
| parallax / interior | 1.00 | 1.00 | 1.00 | 0.09 | 0.06 | 0% | 0% |
| parallax / other | 1.00 | 1.00 | 1.00 | 1.00 | 0.01 | 0% | 0% |

- Propagation is what recovers the framed interior (compare `noprop`), and the anchors, not luck, decide it (`wrong
  anchor` moves the interior by one weave period). The model was already right there, so output does not change.
- Zeros on `mesh-ramp`, `mesh-alias`, `mesh-reverse` are expected: there is no anchor, and nothing is replaced.
- The gains are `mesh-coarse` (22.80 to 18.2) and the interior next to an independent object (24.10 to 22.07).
- Occlusion edges stay bad: estimated vectors on the thin bar and at the independent object's edge are wrong.
- `two-sided` still loses to the model on the independent object's edge ring (144.6 to 151.1).
- Without the per-pixel veto, HUD text error was 40.3 (`coarse`), 50.5 (`c2f`), 42.6 (`noprop`), measured on the first
  shader version. The veto was tuned on synthetic scenes only.

## Real footage

Two measures per window. **Withheld:** every 4th source picture in, 2x, scored against the picture left out (twice
the live motion), 14 pictures per window. **Live:** 30 to 90 at Medium 3x with NIS 1440p sharpness 25, compression
restore 0.5, HDR detail 0.3 (135 outputs, 90 generated, no reference). Real pictures were byte-identical to `off` and
timelines equal in every arm; the only repeated outputs (4, `h10_scope`) occur in `off` too.

Windows `h1`, `h2`, `h4` to `h9` were available when `two-sided` was designed, so they are **not** holdouts for it.
`h10_scope` (source frame 18400, branches through binoculars) and `h11_street` (2600, balconies, road, cars) were
chosen and recorded before it was written. `c2f` reproduced its earlier numbers exactly on the eight older windows.
`coarse` and `noprop` were measured on those eight only, in the earlier run with the same `off`.

Withheld mean absolute error (whole picture), share of pixels off by more than 40 codes, and edge error:

| Window | off | c2f | two-sided | coarse | noprop | bad % off / c2f / two | edge off / c2f / two |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `h10_scope` | 9.07 | 9.13 | 9.10 | - | - | 6.46 / 6.53 / 6.49 | 23.8 / 23.9 / 23.8 |
| `h11_street` | 2.70 | 2.64 | 2.64 | - | - | 0.24 / 0.22 / 0.22 | 10.1 / 9.7 / 9.7 |
| `h8_fanboat` | 18.56 | 18.64 | 18.54 | 18.65 | 18.57 | 12.64 / 12.63 / 12.60 | 39.4 / 39.6 / 39.3 |
| `h9_roadrun` | 5.12 | 5.14 | 5.11 | 5.16 | 5.09 | 1.72 / 1.68 / 1.69 | 16.2 / 16.3 / 16.0 |
| `h1_meshdown` | 38.39 | 39.16 | 38.55 | 39.26 | 38.69 | 29.49 / 29.20 / 29.20 | 68.3 / 69.7 / 68.5 |
| `h6_netting` | 16.19 | 16.39 | 16.14 | 16.40 | 16.26 | 10.51 / 10.52 / 10.42 | 42.4 / 42.7 / 42.1 |
| `h5_inout` | 25.77 | 25.86 | 25.69 | 25.89 | 25.75 | 17.31 / 17.05 / 17.18 | 57.3 / 57.4 / 56.8 |
| `h4_sign` | 4.09 | 4.06 | 4.00 | 4.13 | 4.04 | 0.94 / 0.96 / 0.91 | 8.8 / 8.6 / 8.5 |
| `h7_tower` | 3.89 | 3.86 | 3.83 | 3.91 | 3.83 | 0.90 / 0.92 / 0.89 | 11.2 / 11.0 / 10.9 |
| `h2_swamp` | 5.76 | 5.60 | 5.58 | 5.68 | 5.63 | 1.89 / 1.75 / 1.73 | 12.1 / 11.6 / 11.6 |

"Changed" counts generated pixels more than 24 codes from `off`; "on changed px" compares model and arm on exactly
those pixels. A picture is better or worse when its mean error moves by more than 0.01.

| Window | changed c2f / two | on changed px, off -> c2f | on changed px, off -> two-sided | better:worse c2f | better:worse two | live changed c2f / two |
| --- | --- | --- | --- | --- | --- | --- |
| `h10_scope` | 0.2% / 0.1% | 22.0 -> 44.1 | 23.8 -> 45.1 | 5:8 | 5:6 | 0.07% / 0.04% |
| `h11_street` | 0.0% / 0.0% | 34.8 -> 18.8 | 35.1 -> 13.9 | 11:1 | 12:1 | 0.41% / 0.40% |
| `h8_fanboat` | 1.4% / 0.6% | 57.5 -> 61.7 | 54.3 -> 48.7 | 5:9 | 5:7 | 0.81% / 0.39% |
| `h9_roadrun` | 0.6% / 0.2% | 45.6 -> 48.4 | 41.1 -> 34.2 | 5:9 | 7:3 | 0.39% / 0.22% |
| `h1_meshdown` | 13.0% / 6.3% | 67.0 -> 72.8 | 62.9 -> 65.5 | 3:11 | 5:9 | 13.85% / 8.46% |
| `h6_netting` | 2.4% / 1.0% | 52.5 -> 60.5 | 46.9 -> 41.7 | 2:11 | 9:4 | 3.18% / 1.66% |
| `h5_inout` | 4.1% / 1.3% | 68.8 -> 71.4 | 61.1 -> 56.6 | 7:7 | 11:3 | 1.79% / 0.62% |
| `h4_sign` | 0.7% / 0.3% | 35.7 -> 41.0 | 33.0 -> 27.0 | 10:1 | 14:0 | 0.48% / 0.30% |
| `h7_tower` | 0.6% / 0.4% | 37.3 -> 40.8 | 37.0 -> 35.8 | 10:0 | 14:0 | 0.61% / 0.39% |
| `h2_swamp` | 1.0% / 0.6% | 37.8 -> 31.1 | 38.3 -> 24.1 | 14:0 | 14:0 | 0.88% / 0.59% |

### Visual review

Withheld stills (reference | off | c2f | two-sided), at the picture where `c2f` differs most from `off`, so they show
the largest change and not a typical one:

| Window | What the crop shows |
| --- | --- |
| `h1_meshdown` | `c2f` restores the washed-out netting with seams and speckle; `two-sided` restores only patches |
| `h5_inout` | `c2f` removes most of the swirl but adds black blocks; `two-sided` drops the blocks and the swirl returns |
| `h6_netting` | more netting rows with broken lines; `two-sided` fewer of both |
| `h8_fanboat` | `c2f` adds torn patches; `two-sided` keeps one small patch |
| `h9_roadrun` | `c2f` adds torn patches beside a running foot; `two-sided` removes them |
| `h10_scope` | `c2f` adds a dark fleck; `two-sided` close to `off` |
| `h11_street` | both slightly crisper tree foliage than `off`, closer to the reference |
| `h4_sign` | `c2f` leaves a ragged silhouette edge; `two-sided` is close to `off` |
| `h7_tower` | no visible difference in either arm |
| `h2_swamp` | slight differences only; `two-sided` has less of the `c2f` speckle |

Live cadence, the output that changes most:

| Window | Arm | What the crop shows |
| --- | --- | --- |
| `h5_inout` | `c2f` | diagonal beam severed, post broken into fragments |
| `h5_inout` | `two-sided` | an intact post is still cut, background showing through it |
| `h8_fanboat` | `two-sided` | hard-edged fragments where the model is smooth |
| `h10_scope` | `two-sided` | removes most of a dark hook-shaped mark in the model's output (no reference) |
| `h11_street` | `two-sided` | no visible difference |

Gains from withheld stills must not be read as live gains. Local side-by-side clips (every output, centre half at
native pixel size, HDR10 and tone-mapped SDR) exist for `off` | `c2f` on `h1_meshdown`, `h8_fanboat`, and for `off` |
`two-sided` on `h5_inout`, `h8_fanboat`, `h10_scope`, `h11_street`. None was played.

## Disabled behaviour

- Research option ON, variable unset (`off`): byte-identical to the M11 donor bench on every synthetic output.
- Research option OFF build of this source, run **with** `VEYRA_VFG_MOTION_RESEARCH=513` set: the research pass
  did not load and all 247 outputs equal the donor's (`option-off.json`).
- Real pictures are byte-identical in every arm; a detected cut produces no generated blend.
- The product warp shader is unchanged. The M13 research shader's model-tap helpers moved to
  `shaders/VfgAmdMedModelTaps.hlsli`; its DXIL compiles to the same bytes before and after the move.
- `VfgAmdMedFinalWarp.dxil` and `VfgAmdMedMotionResearch.dxil` built after the `two-sided` change have the same
  hashes as before it, and the C++ did not change, so the research-OFF run above was not repeated.

## Tests

Run on this host from this source with the GPU variables set, on fresh layouts under `recovery-t2`:

| Test file | Result |
| --- | --- |
| `tests/eval/test_m14_context.py` (9: 2 without GPU, 7 on the GPU route) | 9 pass |
| `tests/eval/test_m13_motion.py` (research build) | 14 pass |
| `tests/eval/test_m12_quality.py` (donor untouched) | 21 pass |

The M14 tests cover donor equality, unchanged real pictures and cadence, propagation against its control, two
independent surfaces, wrong anchors, the no-anchor fallback, a detected cut, `two-sided` sparing static text while
still repairing the coarse mesh, and that the reference scenes move by the vectors they are scored against. Output is
UNORM, so clipping and finiteness have no separate test. Occlusion behaviour is measured by `synth` and not asserted
(it is adverse). Not run: quick and full suites, `veyra_live_timing` (no pacing code touched), NIS and other GPU
tests. Only `veyra_amd_offline_bench` and its dependencies were built, not the app.

## Cost (diagnostic only)

Not measured separately and not optimised. The pass adds 81 dispatches per real pair, 3 per generated picture and a
77 MB buffer at 1080p. No device removal occurred in any run.

## Limits and not done

- One estimator design and one parameter set. Block motion is piecewise translation: no affine model, and surface
  boundaries come only from block brightness and cost.
- Two-picture agreement is weak evidence on flat areas: sky matches along almost any vector. This is the likely, not
  verified, cause of the remaining live post break.
- Forward/backward agreement is used only to decide which real picture sees a cell; it was not evaluated on its own.
- Withheld scoring has twice the live motion. No real-footage vector truth exists.
- Displacements beyond +-64 x +-32 px cannot be found.
- The interior of the framed weave still has about 22 code of error with correct vectors in every arm including
  `off`. Its cause (probably the model's warp composition) was not investigated.
- No motion playback, HDR viewing, blind review, live scheduler, pacing or latency measurement.

## Next hypothesis

The gains come from propagation; the damage comes from replacing where the evidence is weak and from deciding in
blocks. A next step would keep these vectors and require positive evidence per pixel: texture present along both the
model's and the estimate's samples before replacing, layer boundaries guided by the real pictures instead of 8 px
cells, and agreement between successive pairs to stop netting speckle. Frame-less repetition still needs information
from more than two pictures.

## Reproduce

Scratch: `E:\Tools\Veyra\hydra2-m14-context` (first run) and its `recovery-t2\` subfolder (final shader tables,
`two-sided`, windows `h10`/`h11`: `build.cmd`, `run_real.py`, `tables.py`, `clip_worst.py`, `holdout\choice.json`).

```powershell
$S='E:\Tools\Veyra\hydra2-m14-context\recovery-t2'
cmd /c $S\build.cmd <workspace>     # bench with the research option on
python scripts\eval\m14_context.py build --scratch $S --donor E:\Tools\Veyra\hydra2-m11-quality\bench-fixed --exe $S\build\veyra_amd_offline_bench.exe
python scripts\eval\m14_context.py synth --scratch $S --output synth.json --dumps dump-model used-c2f used-two-sided raw-coarse raw-c2f raw-noprop raw-wrong-anchor
python scripts\eval\m14_context.py real  --scratch $S --input <excerpt.mkv> --name <window> --arms c2f two-sided
$env:VEYRA_M14_SCRATCH=$S; python -I -B -m unittest discover -s tests/eval -p test_m14_context.py
```

Holdouts were chosen and recorded before the candidate they test: `h8_fanboat` (source frame 13400) and
`h9_roadrun` (4300) for `coarse`/`c2f`; `h10_scope` (18400) and `h11_street` (2600) for `two-sided`. All are 180
pictures, cut with the M12 report's `ffmpeg` command.
