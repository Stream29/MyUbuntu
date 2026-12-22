"""Non-disruptive validation tests for the local patched BlueZ override."""

import os
from pathlib import Path
import re
import subprocess
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
PATCH_PATH = (
    REPO_ROOT
    / "system"
    / "usr"
    / "local"
    / "libexec"
    / "bluez-local"
    / "bluez-filtered-discovery-gap.patch"
)
DROPIN_PATH = (
    REPO_ROOT
    / "system"
    / "etc"
    / "systemd"
    / "system"
    / "bluetooth.service.d"
    / "50-local-bluez.conf"
)
BUILD_SCRIPT_PATH = REPO_ROOT / "bin" / "bluez-local-build"
README_PATH = REPO_ROOT / "system" / "README.md"


class BluezLocalOverrideTests(unittest.TestCase):
    def test_patch_disables_fast_filtered_discovery_restart(self) -> None:
        patch = PATCH_PATH.read_text(encoding="utf-8")
        self.assertIn("--- a/src/adapter.c", patch)
        self.assertIn("+++ b/src/adapter.c", patch)
        self.assertRegex(
            patch,
            re.compile(
                r"^-.*adapter->no_scan_restart_delay = !!adapter->current_discovery_filter;$",
                re.MULTILINE,
            ),
        )
        self.assertRegex(
            patch,
            re.compile(r"^\+.*adapter->no_scan_restart_delay = false;$", re.MULTILINE),
        )

    def test_dropin_clears_and_replaces_execstart(self) -> None:
        lines = [
            line.strip()
            for line in DROPIN_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertEqual(
            lines,
            [
                "[Service]",
                "ExecStart=",
                "ExecStart=/usr/local/libexec/bluez-local/bluetoothd",
            ],
        )

    def test_build_script_is_executable_and_valid(self) -> None:
        self.assertTrue(os.access(BUILD_SCRIPT_PATH, os.X_OK))
        syntax = subprocess.run(
            ["/bin/bash", "-n", str(BUILD_SCRIPT_PATH)],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(syntax.returncode, 0, syntax.stderr)
        help_result = subprocess.run(
            [str(BUILD_SCRIPT_PATH), "--help"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--install", help_result.stdout)

    def test_system_readme_documents_local_override(self) -> None:
        readme = README_PATH.read_text(encoding="utf-8")
        self.assertIn("bluetooth.service.d/50-local-bluez.conf", readme)
        self.assertIn("/usr/local/libexec/bluez-local/bluetoothd", readme)
        self.assertIn("usr/local/libexec/bluez-local/bluez-filtered-discovery-gap.patch", readme)
        self.assertIn("../bin/bluez-local-build", readme)


if __name__ == "__main__":
    unittest.main()
