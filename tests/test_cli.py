"""CLI contract tests; expected text is grounded in the approved design spec."""

import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class EntryPointTests(unittest.TestCase):
    def test_help_needs_no_adb_device(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "redmi_boost.py"), "--help"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        # blindfold: design spec says the CLI identifies itself as Redmi Pulse.
        self.assertIn("Redmi Pulse", result.stdout)
        # blindfold: design spec promises an explicit scan command.
        self.assertIn("scan", result.stdout)
        self.assertEqual(result.returncode, 0)

    def test_default_command_has_plain_language_safety_promise(self):
        result = subprocess.run(
            [sys.executable, str(ROOT / "redmi_boost.py"), "--help"],
            cwd=ROOT, capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0)
        # blindfold: exact phrases are specified by the approved UX design.
        self.assertIn("No apps uninstalled", result.stdout)


if __name__ == "__main__":
    unittest.main()
