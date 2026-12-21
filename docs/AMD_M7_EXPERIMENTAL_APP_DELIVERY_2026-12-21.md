# AMD M7: Complete Experimental Application (UI, localization, gating, launcher)

**Base**: `612d3c58` on `research/amd-experimental` | **GPU**: AMD Radeon RX 6700 XT | **Scope**: full graphical build, real QML controls and English (and nine other languages) strings for the three research stages, default off. **No live PS5 / capture-card session, no physical display validation, no promotion, Daily and Tester untouched.**

## 1. Defects fixed (root cause)

1. **A blocked content-aware descale was silent.** `describeStages` reported "blocked by a stage ahead of SR" (NR, denoise, anti-aliasing, beauty) only for Smart SR; a content-aware descale blocked by the same rule just became `contentAwareDescale=false` with no status. It now sets `smartSrBlocked` too, and the bridge turns that into a visible note (`researchStageStatus`). Test: `M6: a stage ahead of SR that blocks content-aware descale is reported as blocked` (`tests/unit/EffectChainTests.cpp`).
2. **Refusals had no user feedback.** `setContentAwareDescale` without FSR/NIS and an engine refusal only logged; both now emit a notice.
3. **Stages without a capability entry.** Hardware/shader availability was not part of `effectCapabilities`. Added `research-descale`, `research-compression`, `research-hdr-detail` (hardware D3D12 device + the compiled shaders present), consumed through the existing `effectAvailability` path.

## 2. UI, gating, persistence

- `qml/Veyra/ResearchStageEditor.qml`: three switches, strength sliders (0..100 %, live, `stepSize 5`) shown only while a stage is on, per-stage note (gating reason or why it has no effect: needs FSR 3.1/NIS, double SR, still image, strength 0, blocked by an earlier stage, detection progress). Placed in the list-mode quality tab (`list-research` accordion, collapsed, summary "Off") and under the SR node in node mode.
- The descale switch is enabled only when FSR/NIS SR runs without double SR; an already-on stage can always be switched off.
- Persistence is unchanged from M6 (`research*` preference keys, written only after the engine accepts, nothing written on a fresh profile). Test extended: `veyra_research_stage_pref_tests` 14 checks.
- i18n: 17 new strings in `i18n/catalog.json` with all ten non-source languages; `scripts/i18n/extract.py --check` reports `added=0 dropped=0 missing=0`.
- Display version is built as `2.2.6-amd-experimental` so the window title identifies the build.

## 3. Evidence (build dir `E:/Tools/Veyra/build-environment/amd-experimental-build`, max 2 jobs, private TEMP)

Build: `Build-AMD-Experimental.ps1` (copies the cache values of the existing `v226-pr-tester-build`; pinned dependencies read-only). Full `veyra_qml_ui` plus test targets: OK.

| Test | Result |
|---|---|
| `veyra_effect_chain_tests` | all checks passed (includes two new M6 checks) |
| `veyra_offline_bench_tests` | passed=46 failed=0 |
| `veyra_research_stage_pref_tests` | checks=14 failures=0 |
| `veyra_vfg_settings_tests` / `veyra_video_ai_settings_tests` / `veyra_nr_model_settings_tests` | 711 / 439 checks, 0 failures; failures=0 |
| `veyra_vfg_amd_dml_tests` | 50 checks, 0 failures |
| `veyra_hud_lock_gpu_tests` | 0 failures |
| `veyra_ui_i18n_tests`, `veyra_effect_availability_tests` | 0 failures; 110 checks, 0 failures |
| `veyra_live_timing_tests`, `veyra_presentation_worker_tests` | pass |
| controller/background: `veyra_remoteplay_boundary_tests`, `veyra_gamepad_button_map_tests`, `veyra_xbox_tests` (221), `veyra_xbox_web_gamepad_tests` (34), QML `ControllerPanel` (22 incl. `test_backgroundForwardingForStreams`) | pass |
| `veyra_qml_quick_tests`, whole suite, offscreen | 578 passed, 0 failed (new: `tst_research_stages` 6, `tst_research_stages_page` 3 against the real `ProPage`) |
| `veyra_amd_offline_bench --apply-settings-check` (prescaled SDR FSR+descale+compression; HDR10 detail+compression; both at strength 0) | `mismatches=0`, exit 0 |
| Real app, isolated profile, no PS5: launcher start, 2.2.6-amd-experimental window, responsive, local clip played through the real graph, closed by PID | no ERROR lines in the log |

## 4. Review of M3 / M4 / M5

- **M3 mixed-resolution HUD**: unchanged. The documented behaviour is fail-safe (verdict `0x0`: no descale, normal SR on the whole source), not a picture defect. Making the probe accept a majority of rows would be detector tuning without a demonstrated artefact, so it is not done. The 12-frame synthetic corpus used here cannot settle the 30-frame probe, so this limitation was **not re-measured**.
- **M4**: stage order, resource lifetime, NR-bypass rebind and fused-NR exclusion were read; no defect was found. Pixel behaviour is as measured in the M4 report (offline only).
- **M5**: single-queue DML recording into the ring list was read (descriptor heap set per call, async resources split); no defect was found. Unverified: the display-locked `checkpoint` callback now runs while the ring list is open; only live playback with the AMD VFG path can show whether that matters.

## 5. Not run / limits

`veyra_settings_transaction_tests` exits 1 here because it needs the NVIDIA NGX runtime (`ngx-local.json missing`); it is NVIDIA-only and unrelated. Not run: `frame-pacing-60hz-gate.py` (pacing code untouched), any live PS5/capture session, physical display scanout, an interactive click-through of the research card in the real window (the card is verified through the real `ProPage` in Qt Quick Test, the switch persistence through the bridge test).

## 6. Launcher (outside the repository)

`E:/Tools/Veyra/build-environment/Launch-Veyra-AMD-Experimental.ps1`; desktop shortcut `Veyra 2.2.6 - AMD Experimental`. Profile `live-amd-experimental`, log `logs/live-amd-experimental.log`, IPC `VeyraAmdExperimental`. Only an Experimental instance blocks a second start.
