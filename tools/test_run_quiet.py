"""tools/run_quiet.py: full output to a file, summary on stdout, exit code passed through."""

from __future__ import annotations

import contextlib
import io
import sys
import unittest
from pathlib import Path

from tools._testing import load_module

rq = load_module("run_quiet", Path(__file__).with_name("run_quiet.py"))


class RunQuietTest(unittest.TestCase):
    def test_summary_keeps_failures_and_tail(self) -> None:
        lines = ["ok 1", "FAILED test_a", "ok 2", "ok 3", "ok 4"]
        out = rq.summarize(lines, tail=2, keep=5)
        self.assertIn("FAILED test_a", out)
        self.assertEqual(out[-2:], ["ok 3", "ok 4"])
        self.assertNotIn("ok 1", out)

    def test_keep_caps_failure_lines(self) -> None:
        out = rq.summarize([f"error: {i}" for i in range(10)] + ["end"], tail=1, keep=3)
        self.assertIn("... 7 more in the log", out)

    def test_runs_and_logs(self) -> None:
        code = "import sys; [print(i) for i in range(100)]; sys.exit(3)"
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = rq.main(["--tail", "5", "--", sys.executable, "-c", code])
        self.assertEqual(rc, 3)
        text = buf.getvalue()
        self.assertIn("99", text)
        self.assertNotIn("\n50\n", text)
        log = Path(text.rsplit("full output: ", 1)[1].strip())
        self.assertEqual(len(log.read_text(encoding="utf-8").splitlines()), 100)
        log.unlink()


if __name__ == "__main__":
    unittest.main()
