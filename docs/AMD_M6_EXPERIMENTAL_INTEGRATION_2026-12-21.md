# AMD M6: Experimental Integration of the Opt-In Research Stages

**Roadmap step**: `m6-s` | **Base commit**: `cc9d9cc0` | **GPU**: `AMD Radeon RX 6700 XT` (`0x1002:0x73DF`, driver `32.0.21045.35002`).
**Scope**: wire the M3 (content-aware inverse scaling, compression restoration) and M4 (HDR detail restoration) stages into the research build, default off; fix what blocked their live use; prepare an isolated headless package. **Offline D3D12 and local bridge tests only. No live PS5 / Remote Play session, no capture card, no installation, no Daily or Tester change, no physical display validation.**

## 1. Defect found while integrating (root cause)

M3/M4 were only ever exercised by building a graph once (`veyra_amd_offline_bench`). Switching a stage on or off while a graph runs was never run, and it did not work:

1. `requiresGraphRebuild` (`src/engine/EffectChain.cpp`) did not know the three stages. A toggle therefore reached `EnhanceGraph::applySettings` instead of a rebuild.
2. `applySettings` compared the raw request with the **gated** description (`s.hdrDetailRestore != desc_.hdrDetailRestore`). The description is false whenever the stage cannot run (strength `0`, still image, an SR backend that cannot serve descale), so an enabled stage at strength `0` made `applySettings` return `false` for **every** video-setting edit, not just stage edits. The controller treats `false` as "settings application failed, previous parameters restored".
3. `compressionRestoreStrength` was never copied into the running description, so a strength edit was silently ignored.

Fix (one definition of "the stage runs", shared by all three decisions):

| Change | File |
|---|---|
| `EnhancementSettings::compressionRestoreRuns(stillImage)` / `hdrDetailRestoreRuns()`; compression strength is a live parameter like the HDR one (`sameVideoConfiguration`) | `include/veyra/engine/EnhancementSettings.h` |
| `describeStages` uses the predicates; `EnhanceGraphDesc::contentAwareDescaleRequested` keeps what was asked before gating | `include/veyra/engine/GraphDescription.h`, `include/veyra/pipeline/EnhanceGraph.h` |
| `requiresGraphRebuild` rebuilds when a stage starts or stops (including strength `0` <-> `>0`) | `src/engine/EffectChain.cpp` |
| `applySettings` compares requested/effective state, and applies the compression strength live | `src/pipeline/EnhanceGraph.cpp` |
| Controller rebuild decision also compares the effective stage flags of the old and new description | `src/engine/EngineController.cpp` |

## 2. Integration surface (default off)

- `QmlPlayerBridge` properties `contentAwareDescale`, `compressionRestore`, `compressionRestoreStrength` (0..100), `hdrDetailRestore`, `hdrDetailRestoreStrength` (0..100) in `include/veyra/ui/QmlPlayerBridge.h`, `src/ui/bridge/Enhancement.cpp`. A change goes through the same `commit()` validation as every other setting and is stored in the shell preferences (`research*` keys) only after the engine accepted it. Content-aware descale is refused unless SR runs on FSR or NIS.
- `src/ui/QmlPlayerBridge.cpp` restores the stored switches at start-up. A fresh profile writes no `research*` key and starts with every stage off.
- **Not done, by scope**: no QML control and no translation catalog entry (`qml/` and `i18n/` are outside this step's write scope), so the switches are reachable by the bridge API only. New bridge code adds no `tr()` string; a refusal is logged (`ui-research`). The stages are not part of presets/chain sessions (not in `ChainGlobalSettings`), so applying a preset does not carry them.
- `veyra_amd_offline_bench --apply-settings-check` (new) probes the built graph's in-place / rebuild contract for nine edits and exits `7` on a mismatch.
- `scripts/bench/package_amd_research.ps1` (new): copy-only package assembly, see section 4.

## 3. Evidence (all commands run from the workspace root; build dir `out/build/m6-rx6700xt`, max 2 jobs, TEMP/TMP private under `out/tmp`)

Build: `powershell -NoProfile -ExecutionPolicy Bypass -Command "& .\scripts\bench\build_m0_bench.ps1 -Jobs 2 -BuildDir out/build/m6-rx6700xt -Targets @('veyra_effect_chain_tests','veyra_amd_offline_bench','veyra_offline_bench_tests')"` -> exit `0`.

### 3.1 Reproduction on the baseline, then the fix

| Check | Baseline | After fix |
|---|---|---|
| `veyra_effect_chain_tests.exe`, M6 block written first against the unmodified sources | `effect chain: 5 FAILURES` (toggle of each stage; strength `0` <-> `>0` for both) | `effect chain: all checks passed`, 10 M6 checks pass |
| `veyra_amd_offline_bench --apply-settings-check`, graph built with `--sr off --hdr-detail-restore-strength 0 --compression-restore-strength 0` (the old `applySettings` guard restored temporarily, rebuilt, run, then removed) | `mismatches=6`, exit `7`; **even `identical` and `restore_built` were refused** | `mismatches=0`, exit `0` |

### 3.2 Real-graph contract after the fix (`--apply-settings-check`, `--measure-frames 1 --warmup-frames 0`, synthetic corpus from `--generate-corpus ... --frames 12`)

| Configuration | Result |
|---|---|
| HDR10, `--sr off --hdr-detail-restore --compression-restore` | 9/9 ok, exit `0` |
| HDR10, both stages enabled at strength `0` | 9/9 ok, exit `0` |
| prescaled SDR, `--sr fsr31 --content-aware-descale --compression-restore` | 9/9 ok, exit `0` |
| SDR native, `--sr off` (all stages off) | 9/9 ok, exit `0` |

"ok" means: a strength edit while the stage runs is accepted in place; a start/stop of a stage, or a descale toggle, is refused so the controller rebuilds; the original settings are accepted again afterwards. The probe does not render a frame after the edits, so it proves the accept/refuse contract, not new pixels.

### 3.3 Focused tests that import the changed sources

| Test | Result |
|---|---|
| `veyra_effect_chain_tests.exe` | all checks passed |
| `veyra_offline_bench_tests.exe` | `passed=46 failed=0` |
| `veyra_nr_model_settings_tests.exe <private dir>` | `failures=0` |
| `veyra_vfg_settings_tests.exe <private dir>` | `711 checks, 0 failures` |
| `veyra_video_ai_settings_tests.exe <private dir>` | `439 checks, 0 failures` |
| `veyra_repair_contract_tests.exe` | `401 checks, 0 failures` |
| `veyra_nr_reuse_tests.exe` | `ALL PASS` |
| `veyra_research_stage_pref_tests.exe <new dir>` (new, QML-enabled build `out/build/m6-qml`, `QT_QPA_PLATFORM=offscreen`) | `checks=11 failures=0`: fresh profile all off, no `research*` key from unrelated saves, invalid strength and descale-without-SR refused and not stored, accepted values stored, restored after restart, switching off stored |

The bridge sources `src/ui/QmlPlayerBridge.cpp` and `src/ui/bridge/Enhancement.cpp` compile in the QML-enabled configuration (`VEYRA_BUILD_QML_UI=ON`, Qt 6.8.3).

### 3.4 Deliberately not run

Full `ctest` regression, `veyra_live_timing_tests` and `scripts/acceptance/frame-pacing-60hz-gate.py` (`DisplayLockedPacing`, `PresentSink`, `EngineController::prepareAhead` and `VfgBackend` are untouched; the only `EngineController.cpp` change adds four terms to the graph-rebuild condition), the full `veyra_qml_ui` application build and its QML smoke tests, NVIDIA-only NGX and VFG tests, `veyra_vfg_amd_dml_tests` / `veyra_hud_lock_gpu_tests` (no shader or DML code touched), any live PS5 / capture-card session, and physical display scanout.

## 4. Isolated experimental package

`powershell -NoProfile -ExecutionPolicy Bypass -Command "& .\scripts\bench\package_amd_research.ps1"` creates `out\package\veyra-amd-research-m6` (refuses an existing folder or any path outside `out\package`; copy-only; re-hashes every file after copying). `out/` is git-ignored, so the folder is an untracked local artifact, not part of the commit.

- Contents: `veyra_amd_offline_bench.exe`, `veyra_effect_chain_tests.exe`, `veyra_offline_bench_tests.exe`, compiled shaders (including `CompressionRestore.dxil`, `HdrDetailRestore.dxil`), the runtime libraries the build staged (FFmpeg, FidelityFX copied from the local AMD portable runtime), `README-RESEARCH.txt`, `MANIFEST.json` (195 files with SHA-256; records `sourceTreeDirty: true` because the package was cut from this uncommitted working tree on `cc9d9cc0`).
- `MANIFEST.json` states: all research stages default off, `installed=false`, `replacesDaily=false`, `replacesTester=false`, `liveSessionStarted=false`, `physicalDisplayValidated=false`.
- Verified from inside the package folder: `veyra_effect_chain_tests.exe` and `veyra_offline_bench_tests.exe` pass; `--apply-settings-check` exits `0`; a 10-frame `--bench --preload --sr off --hdr-detail-restore --compression-restore` run on the synthetic HDR10 clip passes (`realFps 197.97`, offline graph completion rate, `physicalDisplayValidated: false`).
- It is not a replacement for the Daily or Tester builds and contains no QML front end. Third-party runtime libraries in it are for local evaluation only.

## 5. Known limitations

1. The switches have no UI and no preset/session persistence beyond the shell preference keys (section 2).
2. A start/stop of a stage on a running source rebuilds the graph (same cost class as other structural toggles); strength edits are live. No rebuild latency was measured here.
3. The in-place probe in 3.2 and the bridge test use the offline harness and a headless bridge; no running playback session saw a live toggle.
4. M3's mixed-resolution HUD limitation and M4's offline-only scope (`docs/AMD_M3_...`, `docs/AMD_M4_...`) are unchanged.
5. The package copies every DLL the isolated build staged, including build-tool libraries (`libprotoc`, `pkgconf`) that the headless tools do not need.
