# M12 checkpoint — incomplete, no candidate recommendation

Superseded by [AMD_M12_QUALITY_2026-12-22.md](AMD_M12_QUALITY_2026-12-22.md), which ran both experiments on the GPU.

Base: `ed5e1757d2fb19ec94b97fde71ced0cf48b16b38`. Attempt
`goal-8bcba85dcb846fa5:A1:T1`, generation 21. This is implementer evidence,
not independent QA or acceptance. Neither requested experiment is delivered.
No conclusion about GPU feasibility or perceptual quality follows from this checkpoint.

## Available evidence and limits

Read the three assigned pstack skill files at their supplied read-only locators,
CURRENT_STATUS, DEVELOPMENT, WORKLOG tail, M11 report, and private M11 INDEX.
Continuum context was unavailable (`PROJECT_NOT_FOUND`); no remote substitute used.
Git HEAD matched the assigned base and initial worktree was clean (detached HEAD).
Process names/IDs were inspected; no process was stopped.

The M11 INDEX and fixed bench executable are readable at
`E:/Tools/Veyra/hydra2-m11-quality`; artifact hashes/source parity were **not**
verified, so no prior output is counted as a new comparison. No donor was changed.
Do not reuse an M11 arm without matching backend, source, cadence, flags and frame IDs.
The goal corrects M11's cadence recommendation: current live settings already feed
30 fps content to 90 fps output. Raw transport 60 fps is not the baseline.

Native `Get-CimInstance Win32_VideoController` failed with Access denied,
HRESULT `0x80041003`. `Get-Command python,cmake,dxc -ErrorAction SilentlyContinue`
found Python at `C:/Python314/python.exe`; CMake and DXC were not on PATH.
This does not prove those tools or the GPU are absent.

The active sandbox permits writes only in the assigned checkout and explicitly
disallows escalation. The requested derived-artifact directory
`E:/Tools/Veyra/hydra2-m12-quality` is outside it. No write there was attempted,
and GPU media/build outputs were not redirected into C: against the task's artifact
policy. Recovery needs infrastructure to expose the designated scratch as writable.
No owner preference or research decision is needed to resolve this mismatch.

## Source trace

`src/pipeline/VfgAmdDmlBackend.cpp` creates the Medium merge pipeline from
`VfgAmdMedFinalWarp.dxil` with 10 constants, five SRVs and one UAV. The shader
bilinearly samples stage1/stage2 residual tensors, sums appropriately scaled flow
offsets and logits, then performs four-way softmax blending of warped endpoints.
Its available signals are four output-to-source sampling offsets, four logits,
endpoint images, cut flags and reset. These are not a calibrated confidence map
or endpoint forward/backward flow. Existing off-frame colour disagreement handles
frame boundaries, not general internal disocclusions. Cut/reset returns current
pixels before tensor sampling. This source trace has not been confirmed by a new
GPU dispatch or a donor parity comparison.

## Completed CPU control

Added `scripts/eval/m12_ambiguity_probe.py`, a dependency-free circular 1D
identifiability control, and `tests/eval/test_m12_ambiguity_probe.py`.
It is not an interpolator, mask, adaptive sharpener or production integration.
It writes no artifacts. Exact commands:

```
python -B tests/eval/test_m12_ambiguity_probe.py
python -B scripts/eval/m12_ambiguity_probe.py
```

Observed: three tests passed, test runtime 0.001 seconds. Period-four texture
admits displacements `[-6,-2,2,6]` with identical endpoint observations; motions
2 and 6 have different middle images. A nonperiodic translation control has only
displacement 2. Nearest-real fallback at 30→90 yields positions `[0,0,3,3]`
instead of `[0,1,2,3]`, exposing two repeated intervals. Arbitrary logits can
produce certainty 0.999999994 without resolving those aliases. These are analytic
counterexamples to using logits alone or treating nearest-real fallback as free
of motion cost, not measurements of the model's actual outputs.

## Resume manifest

Completed arms: CPU ambiguity control only. Successful work above need not be
repeated on retry. GPU runs: zero. Derived media storage: zero. Compile workers:
zero. No full app build, install, profile inspection, network transmission,
console discovery, commit or publication occurred.

Unchanged source SHA-256 anchors:

| Path | SHA-256 |
| --- | --- |
| shaders/Nis.hlsl | d4e71136398f2ab2fd487cc27deecf9f7692dc6e8149e104c7177a97d3ef0683 |
| shaders/VfgAmdMedFinalWarp.hlsl | 826988c42ed2191d103126c017b9790d36d86b094d44746f658cc91ac52b1a41 |
| src/pipeline/VfgAmdDmlBackend.cpp | 4411268961dec3437fd4d150c5aad10e352c14820f22bdb0e1d730bb2db9fdb8 |

NIS negative-luminance sqrt clamp remains intact. Production defaults and shaders
are unchanged; disabled equivalence follows from no production edit, not a new
GPU test. Stage 1 confidence correction and Stage 2 adaptive sharpening remain
unimplemented and untested. No mask overlays, real comparisons, HDR/SDR clips,
temporal scores, GPU timing, deterministic finalist repeats or playback review
were performed. Synthetic control does not satisfy either stage's acceptance.

After scratch access recovery: locate existing native toolchain without installing,
verify donor/source identity, compile the smallest shader-only separate arm, and
first test one matched 30→90 Medium mesh pair plus synthetic motion/occlusion.
Keep existing NIS fix and fixed spatial flags. Reserve unseen windows before
tuning; M11's previously viewed holdouts are not unseen. Stage 2 still requires
known-reference compressed controls and real holdout testing with FG off before
combined evaluation. Do not claim a winner from edge energy or these CPU controls.

Only the named added test was run. Existing NIS GPU/evaluation regressions were
deliberately not run: production code was unchanged and native GPU execution was
not established. No broad suite was selected, per owner verification policy.
Independent QA, signed receipt and research publication remain Hydra gates.
Next-build recommendation: none; retain existing settings pending actual evidence.
