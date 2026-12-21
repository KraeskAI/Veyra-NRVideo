# AMD Experimental M8: results for audit findings F1, F2, F3

Base: Experimental M7 `f8e7bafa3855e696ae39d8a8134b892e0da7ee1a` (branch `research/amd-experimental`). The Hydra-assigned M6 checkout was not used as source. Deliverable: `docs/AMD_M8_Experimental.patch` (this report is the only other tracked change). The patch is `git diff --binary` output, LF only, 16 files (+848/-101), no binaries. So that the tracked patch file itself passes `git diff --check`, blank context lines are written empty (git apply accepts them) and `EffectChainTests.cpp` is ordered first so the file does not end in a blank line; applying it gives the same tree as the unnormalised diff. All edits were made in a private `git clone --local --no-hardlinks` of the real checkout; the real checkout, existing builds, settings, Daily and Tester were not touched. No commit, no push, nothing installed.

Patch SHA-256: `5192f9e48c315d03a8c3aaf07f4e10976dc144bc603ab3b7dda8951c5e0e20f3`.

These are the implementer's unverified observations, not QA.

## F1: descale eligibility follows the applied plan

Root causes (two, not one):

1. `Status.cpp` and `ResearchStageEditor.qml` both tested the saved request `dualSrEnabled`. Replaced by one shared decision, `engine::contentAwareDescaleBlock()` (new `include/veyra/engine/SrStagePlan.h`), which `describeStages()` itself now uses to decide whether descale is asked. `dualSrApplied()` runs the same `ResolutionPlan::make` as the graph, so a requested double SR that the sizing leaves ineffective (audit example: 1280x720, QHD, P1440, second QHD) no longer blocks descale, while an effective one (P720) does. Other gates are kept: SR off, non-FSR/NIS, still image, export, output shrink, and the chain block (`smartSrBlocked`, still taken from the running graph).
2. Found while tracing: `EnhancementSettings::activeVideoSettings()` cleared `contentAwareDescale` whenever `dualSrEnabled` was requested. `requiresGraphRebuild()` then saw no change, so a descale edit under an ineffective double SR was never applied. The `dualSrEnabled` term is removed there (the graph description still decides whether descale runs).

UI/status: `researchStageStatus` adds `descaleAvailable` (computed from the pending settings, source size, adapter and live/still source, via the same helpers) and the QML switch reads it. Graph-only facts (blocked by a stage ahead of SR, detected render size) are shown only when `!snapshot.applying` and the applied settings equal the pending ones, so an old graph's reason is not shown for new settings. The property now notifies through `researchStageStatusChanged`, connected to media state, settings and chain changes; the editor also reads prescale, targets, second backend, source size and image/capture. Source size unknown (not running) means "not known to block", not a claim. New text: 3 strings, all 10 locales filled (`scripts/i18n/extract.py --check`: missing 0, placeholder problems 0).

## F2: restored pixels reach every first consumer

Restoration now feeds: single NIS/AMF/FSR (unchanged), XeSS, FSR4, DLSS SR, the first pass of mixed double SR, the reduction of a bypassed first pass (new slot 2 of `srPrescalePass_`), the monitor-reduced preview (slot 2 of `workReducePass_`) and the plain resize (blit slot 26). The final fallback copies only when extents match and otherwise resizes the restored picture (it previously could `CopyResource` mismatched sizes). The second SR pass input (`srPrescaled_`) and the descale valid sub-rectangle are untouched; a descaled sub-rectangle is never read as a whole frame.

Gating: RTX video SR families encode their own input from the unrestored source, so the stage is gated off (`compressionRestoreFeedsSr`) in `describeStages()`, in `EnhanceGraph::applySettings` (so a gated stage is not read as a pending change) and in the status text ("current SR algorithm does not support compression repair"), instead of dispatching unused work. Unchanged limitation: `bindSignedHdrRestore` still takes the unrestored stage as its base for the HDR sign restore, as the existing single FSR path does.

## F3: Experimental FSR runtime script

`scripts/amd-experimental/Deploy-FsrRuntime.ps1` (`-Mode Verify` read-only default, `-Mode Deploy`, `-WhatIf`, `-ReplaceMismatched`). It reproduces `applicationRoot()`/`localDataDirectory()`, writes only `<amd-experimental-build>\runtime_local\amd\fidelityfx` (refuses any other directory name, links, managed layouts, and anything an ancestor `runtime_local` would redirect; creating the directory makes the build the application root), and copies only the pinned SDK 2.4.0 files (commit `7539ae8b6568ad29ed78a753404351daf3b5cca7`): `amd_fidelityfx_loader_dx12.dll` (39184 B, SHA-256 `E2191D3C0828BE45EB8AFFD4E3EC0378F2293ADC345B772A7170EDCF3B021ECB`, 2.3.0.4555), `amd_fidelityfx_upscaler_dx12.dll` (57664272 B, `AAD4FCCCCB29084A655F9A4F9F613BD22C8C03FB4A0F8840148CC6543B4CCACE`, 4.1.2.4555), both AMD Authenticode Valid, plus the SDK licence (`docs/license.md`, `410F9C13...`) and third-party notice (`3B69B1A1...`), and writes `PROVENANCE.json`. It checks size, hash, signature and signer before copying, never overwrites a differing file without `-ReplaceMismatched`, copies through a temporary file and verifies it. No hash, signature or vendor gate is relaxed and no other DLL is used. Verify also fails on unpinned `amd_fidelityfx_*.dll`.

It proves identity and placement only; whether the app loads FSR and renders needs the private-profile GPU run below.

## Checks run (all in the private copy or a scratch directory)

- Unit: `tests/unit/EffectChainTests.cpp` + `src/engine/EffectChain.cpp` compiled by hand with the build's flags and linked to the existing `veyra_base.lib` (read-only): 749 PASS, 0 FAIL, including 32 new M8 checks (FSR and NIS: ineffective vs effective double SR, second-target-only and prescale-only edits, descale rebuild, SR off/still/export/RTX gates, unknown source; compression gating).
- GPU, AMD Radeon RX 6700 XT, private output directory: the new `CompressionRestoreRoutingTests` (block-edge fixture, restore off vs 100%, flat field, off-vs-off reproducibility), new `EnhanceGraph.cpp` linked with the existing libs: single NIS 4647968 channels changed, mixed double NIS with P720 reduction 4081984, SR-off monitor-reduced preview 198787, SR-off same size 1197948; flat field max step 0; PASS. Control with the pre-fix `EnhanceGraph.cpp`: mixed double SR and reduced preview change 0 channels (FAIL), the other two pass. Same-size and single NIS were already correct.
- Syntax-only (`cl /Zs`, the build's flags): `Status.cpp`, `QmlPlayerBridge.cpp`, `EnhanceGraph.cpp`, `ResearchStagePreferenceTests.cpp`, `CompressionRestoreRoutingTests.cpp`.
- Script: Verify against the real Experimental build (read-only) fails as the audit found (runtime_local, loader, upscaler, licence, provenance missing; layout resolves to the build); refuses another build directory; scratch directory with a decoy ancestor `runtime_local`: `-WhatIf` writes nothing, Deploy then Verify pass, repeat is `unchanged`, a tampered loader and an unpinned frame generation DLL fail Verify, Deploy refuses a differing file and `-ReplaceMismatched` replaces it.
- Patch: forward `git apply --check` and apply on fresh clones of `f8e7bafa` (CRLF working tree and default config), `git apply --reverse --check`, `git diff --check`, regenerated diff identical, 0 CR bytes, single final newline, no binary hunks.

Not run: Qt targets (`veyra_research_stage_pref_tests`, `veyra_qml_quick_tests`; edited and syntax-checked only), any full build or ctest, live FSR/graph with the deployed runtime, PS5/capture, live-timing and frame-pacing gates (no pacing or scheduling file touched), VFG/HDR combinations, XeSS/FSR4/DLSS restoration routes (routed by the same variable, no runtime here).

## For the coordinator

Apply in `E:\Tools\Veyra\source-amd-experimental` (clean, HEAD `f8e7bafa`): `git apply --whitespace=error <abs>\docs\AMD_M8_Experimental.patch` (new files are in the patch; no `git add` needed). Rebuild the Experimental tree (CMake re-run is needed for the new test target), then:

| Target | Command |
|---|---|
| `veyra_effect_chain_tests` | `veyra_effect_chain_tests.exe` (expect "all checks passed") |
| `veyra_research_stage_pref_tests` | `veyra_research_stage_pref_tests.exe <new absolute private dir>` |
| `veyra_qml_quick_tests` | `veyra_qml_quick_tests.exe -platform offscreen -input <src>\tests\qml\quick\tst_research_stages.qml` (QML needs the staged `qml` directory and shaders as for the other quick tests) |
| `veyra_compression_restore_routing_tests` (GPU, new) | `veyra_compression_restore_routing_tests.exe <new absolute private dir>`; needs the staged `shaders` beside the exe; expect four `passed=1` and `ROUTING_RESULT passed=1` |

Runtime: stage the build as usual, then `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\amd-experimental\Deploy-FsrRuntime.ps1 -Mode Deploy -WhatIf`, then `-Mode Deploy`, then `-Mode Verify` (exit 0). Stop the Experimental process first if it holds the DLLs. After that, one private-profile start with FSR selected and one real graph evaluation (provider version in `fsr-sr` log lines) is the remaining proof for F3.

Known gaps to judge: ProPage summary chips name stages by switch state (unchanged, labelled "switched on"); chain-edit notices for descale appear after the graph applies, not before; compression with RTX video SR is gated, not routed.
