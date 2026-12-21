# SPDX-License-Identifier: GPL-3.0-only
import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

from rx6700xt_m0_support import JSON_PATH, load_harness

harness = load_harness()


class RenderOnlyTests(unittest.TestCase):
    def _run(self, argv) -> int:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return harness.main(argv)

    def test_render_only_never_touches_json_and_writes_lf_reports(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            json_copy = tmp / "baseline.json"
            shutil.copyfile(JSON_PATH, json_copy)
            before = json_copy.read_bytes()
            md = tmp / "out" / "report.md"
            csv_out = tmp / "out" / "report.csv"
            rc = self._run(["--render-only", "--json-out", str(json_copy), "--md-out", str(md), "--csv-out", str(csv_out)])
            self.assertEqual(rc, 0)
            self.assertEqual(json_copy.read_bytes(), before)
            for path in (md, csv_out):
                data = path.read_bytes()
                self.assertNotIn(b"\r", data)
                self.assertTrue(data.endswith(b"\n") and not data.endswith(b"\n\n"))

    def test_render_only_is_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            outs = []
            for i in range(2):
                md = tmp / f"r{i}.md"
                csv_out = tmp / f"r{i}.csv"
                rc = self._run(["--render-only", "--json-out", str(JSON_PATH), "--md-out", str(md), "--csv-out", str(csv_out)])
                self.assertEqual(rc, 0)
                outs.append((md.read_bytes(), csv_out.read_bytes()))
            self.assertEqual(outs[0], outs[1])

    def test_render_only_reports_missing_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            rc = self._run(
                ["--render-only", "--json-out", str(tmp / "missing.json"), "--md-out", str(tmp / "m.md"), "--csv-out", str(tmp / "c.csv")]
            )
            self.assertEqual(rc, 2)
            self.assertFalse((tmp / "m.md").exists())


if __name__ == "__main__":
    unittest.main()
