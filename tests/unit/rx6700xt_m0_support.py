# SPDX-License-Identifier: GPL-3.0-only
"""Shared loader and fixtures for the RX 6700 XT M0 benchmark harness unit tests."""
import copy
import importlib.util
import json
import sys
from pathlib import Path
from typing import Any, Dict

REPO_ROOT = Path(__file__).resolve().parents[2]
HARNESS_PATH = REPO_ROOT / "scripts" / "bench" / "rx6700xt_m0_benchmark.py"
JSON_PATH = REPO_ROOT / "docs" / "benchmarks" / "rx6700xt_m0_baseline.json"
CSV_PATH = REPO_ROOT / "docs" / "benchmarks" / "rx6700xt_m0_baseline.csv"
MD_PATH = REPO_ROOT / "docs" / "RX6700XT_M0_BENCHMARK_BASELINE_2026-12-20.md"

# SHA-256 of the canonical (sorted-key, compact) JSON of the 155-run baseline as recovered
# from the preserved candidate; line-ending normalisation must not change any value.
RECOVERED_BASELINE_CANONICAL_SHA256 = "a3b1ed70669bc992a75cf0f55239d7f228e7edcee644a25255e5b83f657cd729"


def load_harness():
    name = "rx6700xt_m0_benchmark"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, HARNESS_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_baseline() -> Dict[str, Any]:
    return json.loads(JSON_PATH.read_bytes().decode("utf-8"))


def clone_baseline() -> Dict[str, Any]:
    return copy.deepcopy(load_baseline())


def assert_lf_single_trailing_newline(testcase, data: bytes, label: str) -> None:
    testcase.assertNotIn(b"\r", data, label)
    testcase.assertTrue(data.endswith(b"\n"), label)
    testcase.assertFalse(data.endswith(b"\n\n"), label)
