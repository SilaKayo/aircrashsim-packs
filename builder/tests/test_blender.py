# SPDX-License-Identifier: GPL-2.0-or-later
# Copyright (C) 2026 Kayo Games
"""Runs the add-on's tests (tests/blender/run_tests.py) in Blender, when ACPACK_BLENDER names its executable."""

import os
import subprocess
import unittest
from pathlib import Path

RUNNER = Path(__file__).resolve().parent / "blender" / "run_tests.py"


@unittest.skipUnless(os.environ.get("ACPACK_BLENDER"), "set ACPACK_BLENDER to the Blender executable")
class BlenderAddonTest(unittest.TestCase):
    def test_addon(self):
        result = subprocess.run([os.environ["ACPACK_BLENDER"], "--background", "--factory-startup",
                                 "--python-exit-code", "1", "--python", str(RUNNER)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, (result.stdout + result.stderr)[-4000:])
