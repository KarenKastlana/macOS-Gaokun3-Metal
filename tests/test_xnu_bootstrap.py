# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the cold-build recovery path without an Xcode installation."""

from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools/_lib"))
import rebuild


class XnuBootstrapTests(unittest.TestCase):
    header_failure = (
        "install: failed to create header\n" + "    INSTALLHDR file.h\n" * 50
        + "make[1]: *** [build_exporthdrs_mi_bootstrap_DEVELOPMENT^ARM64^BCM2837] Error 2\n"
        + "make: *** [installhdrs] Error 2\n"
    )

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.log = root / "logs/kernel-bootstrap.log"
        self.log.parent.mkdir()
        self.enterContext(patch.object(rebuild, "S", root))
        self.jobs = []
        self.output = StringIO()
        self.enterContext(redirect_stderr(self.output))
        self.enterContext(redirect_stdout(self.output))

    def simulate(self, *attempts):
        def invoke(*args, **kwargs):
            self.assertEqual(args[1:4], ("kernel", "--out", "stage"))
            self.jobs.append(args[args.index("-j") + 1])
            result = attempts[len(self.jobs) - 1]
            if result == "ok":
                return
            if result:
                self.log.write_text(result)
            raise subprocess.CalledProcessError(1, args)

        with patch.object(rebuild, "run", side_effect=invoke):
            rebuild.run_xnu_kernel("--out", "stage")

    def test_retries_header_failure_and_preserves_first_log(self):
        self.simulate(self.header_failure, "ok")
        self.assertEqual(self.jobs, ["10", "4"])
        self.assertIn("install: failed to create header", self.output.getvalue())
        self.assertEqual(self.log.with_suffix(".first.log").read_text(), self.header_failure)

    def test_second_failure_propagates(self):
        with self.assertRaises(subprocess.CalledProcessError):
            self.simulate(self.header_failure, self.header_failure)
        self.assertEqual(self.jobs, ["10", "4"])

    def test_stale_or_unrelated_logs_cannot_trigger_retry(self):
        for result in (None, "make: *** [build] Error 2\n", "ld: symbol(s) not found\n"):
            with self.subTest(result=result):
                self.log.write_text(self.header_failure)
                self.jobs.clear()
                with self.assertRaises(subprocess.CalledProcessError):
                    self.simulate(result)
                self.assertEqual(self.jobs, ["10"])


if __name__ == "__main__":
    unittest.main()
