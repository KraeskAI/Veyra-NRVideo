#!/usr/bin/env python
"""Smart SR portability gate: upstream PR 702 against the current source tree.

Static and fail-loud. It does not build, run a GPU, or touch the network.

Part 1 asserts the vendor gates that decide where smart SR can run today
(NVIDIA NGX only) and the backend contracts an AMD port would have to use.
Part 2 (optional, --pr-diff) checks that the PR's unified diff applies to this
tree without writing to it and classifies every touched file.

Run from the repository root:
    python -I scripts/audit/smart_sr_pr702_portability.py [--pr-diff PATH]
Exit code 0 only when every assertion holds.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

GATES = [
    ("graph description: smart SR is requested on NVIDIA adapters only",
     "include/veyra/engine/GraphDescription.h",
     r"const bool smartSrAsked=settings\.smartSr&&[^;]*request\.nvidiaAdapter"),
    ("graph: native NGX 1.8.3.0 directory is resolved only for vendor 0x10DE",
     "src/pipeline/EnhanceGraph.cpp",
     r"vsr183Directory_\s*=\s*\(vendor\s*==\s*0x10DE\)"),
    ("graph: smart SR detection requires the standard NGX SR family",
     "src/pipeline/EnhanceGraph.cpp",
     r"smartSrAuto_=true;"),
    ("graph: smart SR condition names ngxVideoSr",
     "src/pipeline/EnhanceGraph.cpp",
     r"!desc\.nrBeforeSr&&!desc\.sourcePostActive\(\)&&engine::ngxVideoSr\(finalVideoSrQuality\(desc_\)\)"),
    ("settings: RTX SR qualities 1..4 do not run off NVIDIA",
     "include/veyra/engine/EnhancementSettings.h",
     r"return validVideoSrQuality\(q\) && \(nvidia \|\| lowResolutionMotionSr\(q\) \|\| q==kVideoSrNis\)"),
    ("NGX backend reads a top-left input rect per evaluate",
     "include/veyra/ngx/VideoSrBackend.h",
     r"inputWidth/inputHeight: top-left input region to read"),
    ("FSR4 ML backend is gated to Intel Arc (0x8086), AMD refused",
     "include/veyra/gfx/Fsr4SrBackend.h",
     r"Strictly gated to Intel Arc \(VendorId == 0x8086\)"),
    ("FSR4 ML backend logs a refusal for non-Intel adapters",
     "src/gfx/Fsr4SrBackend.cpp",
     r"non-Intel adapter vendor=0x"),
    ("FSR 3.x backend takes a per-call render extent and accepts a larger color texture",
     "src/gfx/FsrSrBackend.cpp",
     r"desc\.Width>=w&&desc\.Height>=h"),
    ("FSR 3.x backend passes renderSize per dispatch",
     "src/gfx/FsrSrBackend.cpp",
     r"dispatch\.renderSize = \{renderWidth, renderHeight\}"),
    ("AMF HQ scaler is created with fixed input and output extents",
     "include/veyra/gfx/AmfVideoSrBackend.h",
     r"bool initialize\(ID3D12Device\* device, ID3D12CommandQueue\* queue, unsigned inWidth, unsigned inHeight,"),
    ("AMD VFG gate: DirectML backend stays AMD-only",
     "AGENTS.md",
     r"VendorId == 0x1002"),
]

# Files whose content is vendor-neutral compute / host code versus files that bind the
# NVIDIA runtime. Anything not listed is reported as 'other'.
CLASSES = [
    ("portable-compute", r"^shaders/SmartSr(Knots|Restore|White|Reduce|ProbeResidual|Coding)\.(hlsl|hlsli)$"),
    ("portable-compute", r"^shaders/(HdrColor\.hlsli|ScaleBlit\.hlsl)$"),
    ("portable-host", r"^include/veyra/pipeline/(SmartSr|ResolutionPlan)\.h$"),
    ("nvidia-bound-graph", r"^src/pipeline/EnhanceGraph\.cpp$|^include/veyra/pipeline/EnhanceGraph\.h$"),
    ("nvidia-bound-gate", r"^include/veyra/engine/(EnhancementSettings|GraphDescription)\.h$"),
    ("ui-settings-glue", r"^(src/ui/|include/veyra/ui/|qml/|include/veyra/engine/EngineController\.h|src/engine/)"),
    ("build", r"^(CMakeLists\.txt|cmake/)"),
    ("tests", r"^tests/"),
    ("docs-i18n", r"^(docs/|i18n/)"),
]


def read(rel):
    return (ROOT / rel).read_text(encoding="utf-8", errors="replace")


def run_gates():
    failed = 0
    for label, rel, pattern in GATES:
        text = read(rel)
        m = re.search(pattern, text)
        line = text.count("\n", 0, m.start()) + 1 if m else 0
        status = "PASS" if m else "FAIL"
        failed += not m
        print(f"[{status}] {label}  ({rel}:{line})" if m else f"[{status}] {label}  ({rel}: pattern not found)")
    return failed


def classify(path):
    for name, pattern in CLASSES:
        if re.search(pattern, path):
            return name
    return "other"


def run_diff(diff_path):
    diff = Path(diff_path)
    files = re.findall(r"^diff --git a/(\S+) b/", diff.read_text(encoding="utf-8", errors="replace"), re.M)
    check = subprocess.run(["git", "apply", "--check", str(diff)], cwd=ROOT, capture_output=True, text=True)
    print(f"[{'PASS' if check.returncode == 0 else 'FAIL'}] git apply --check on current tree "
          f"(exit {check.returncode}){' ' + check.stderr.strip()[:300] if check.returncode else ''}")
    failed = int(check.returncode != 0)
    groups = {}
    for f in files:
        groups.setdefault(classify(f), []).append(f)
    for name in sorted(groups):
        print(f"  {name}: {len(groups[name])}")
        for f in groups[name]:
            print(f"    {f}")
    touched_amd = [f for f in files if re.search(r"Vfg|Fsr4|AmdNr|Hardware\.cpp|EffectAvailability|Amf", f)]
    print(f"[{'PASS' if not touched_amd else 'FAIL'}] PR touches no AMD VFG / FSR4 / AMF / availability files: {touched_amd or 'none'}")
    return failed + bool(touched_amd)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pr-diff", help="unified diff of PR 702 (pull/702.diff)")
    args = ap.parse_args()
    failed = run_gates()
    if args.pr_diff:
        failed += run_diff(args.pr_diff)
    print(f"RESULT failed={failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
