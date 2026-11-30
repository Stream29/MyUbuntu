"""Non-disruptive tests for MySettings submodule integration and usb-device-toggle."""

from __future__ import annotations

import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
MYSETTINGS_ROOT = REPO_ROOT / "MySettings"
MYSETTINGS_BIN = MYSETTINGS_ROOT / "bin" / "mysettings"
USB_TOGGLE_BIN = REPO_ROOT / "bin" / "usb-device-toggle"
REPO_HW_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "10-hardware.toml"
REPO_DESKTOP = REPO_ROOT / "home" / ".local" / "share" / "applications" / "mysettings.desktop"
LIVE_HW_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "10-hardware.toml"
LIVE_DESKTOP = Path.home() / ".local" / "share" / "applications" / "mysettings.desktop"


class MySettingsIntegrationTests(unittest.TestCase):
    def test_submodule_and_host_files_validate_and_match_live(self) -> None:
        self.assertTrue(MYSETTINGS_BIN.is_file(), "MySettings submodule binary missing")
        self.assertTrue(USB_TOGGLE_BIN.is_file(), "usb-device-toggle missing")
        self.assertTrue(REPO_HW_TOML.is_file(), "10-hardware.toml missing")
        self.assertTrue(REPO_DESKTOP.is_file(), "mysettings.desktop missing")

        res = subprocess.run(
            [sys.executable, str(MYSETTINGS_BIN), "-c", str(REPO_HW_TOML), "validate"],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        if LIVE_HW_TOML.is_file():
            self.assertEqual(LIVE_HW_TOML.read_bytes(), REPO_HW_TOML.read_bytes())
        if LIVE_DESKTOP.is_file():
            self.assertEqual(LIVE_DESKTOP.read_bytes(), REPO_DESKTOP.read_bytes())

    def test_usb_device_toggle_status_flip_cancel_and_hub_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            sysfs = tmp_path / "sysfs"
            sysfs.mkdir()

            # Normal smartcard device (class 00, interface 3-5.2:1.0 ignored)
            sc_dev = sysfs / "3-5.2"
            sc_dev.mkdir()
            (sc_dev / "idVendor").write_text("2ce3\n", encoding="utf-8")
            (sc_dev / "idProduct").write_text("9563\n", encoding="utf-8")
            (sc_dev / "bDeviceClass").write_text("00\n", encoding="utf-8")
            (sc_dev / "authorized").write_text("1\n", encoding="utf-8")
            (sysfs / "3-5.2:1.0").mkdir()

            # USB Hub device (class 09 -> must be refused)
            hub_dev = sysfs / "3-5"
            hub_dev.mkdir()
            (hub_dev / "idVendor").write_text("05e3\n", encoding="utf-8")
            (hub_dev / "idProduct").write_text("0610\n", encoding="utf-8")
            (hub_dev / "bDeviceClass").write_text("09\n", encoding="utf-8")
            (hub_dev / "authorized").write_text("1\n", encoding="utf-8")

            pkexec_calls = tmp_path / "pkexec.calls"
            fake_pkexec = tmp_path / "fake-pkexec"
            fake_pkexec.write_text(
                f"""#!/usr/bin/env bash
set -eu
echo "called" >> {str(pkexec_calls)!r}
if [[ "${{FAKE_PKEXEC_CANCEL:-0}}" == "1" ]]; then
    exit 126
fi
exec "$@"
""",
                encoding="utf-8",
            )
            fake_pkexec.chmod(0o755)

            env = os.environ.copy()
            env["USB_TOGGLE_SYSFS_ROOT"] = str(sysfs)
            env["USB_TOGGLE_PKEXEC_BIN"] = str(fake_pkexec)

            def run_toggle(*args: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
                run_env = env.copy()
                if extra_env:
                    run_env.update(extra_env)
                return subprocess.run(
                    [sys.executable, str(USB_TOGGLE_BIN), *args],
                    env=run_env,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            # Initial status is on (1)
            r_stat = run_toggle("status", "2ce3:9563")
            self.assertEqual(r_stat.returncode, 0)
            self.assertEqual(r_stat.stdout.strip(), "on")

            # Idempotent `on` must NOT invoke pkexec
            r_idem = run_toggle("on", "2ce3:9563")
            self.assertEqual(r_idem.returncode, 0)
            self.assertFalse(pkexec_calls.exists())

            # Cancelled pkexec returns 126 and leaves authorized=1
            r_cancel = run_toggle("off", "2ce3:9563", extra_env={"FAKE_PKEXEC_CANCEL": "1"})
            self.assertEqual(r_cancel.returncode, 126)
            self.assertEqual((sc_dev / "authorized").read_text(encoding="utf-8").strip(), "1")

            # Authorized `off` flips to 0
            r_off = run_toggle("off", "2ce3:9563")
            self.assertEqual(r_off.returncode, 0, r_off.stderr)
            self.assertEqual((sc_dev / "authorized").read_text(encoding="utf-8").strip(), "0")
            self.assertEqual(run_toggle("status", "2ce3:9563").returncode, 1)

            # Authorized `on` flips back to 1
            r_on = run_toggle("on", "2ce3:9563")
            self.assertEqual(r_on.returncode, 0, r_on.stderr)
            self.assertEqual((sc_dev / "authorized").read_text(encoding="utf-8").strip(), "1")

            # Hub class 09 is strictly rejected
            r_hub = run_toggle("off", "05e3:0610")
            self.assertEqual(r_hub.returncode, 2)
            self.assertIn("hub", r_hub.stderr.lower())

            # Invalid vid:pid format rejected
            self.assertEqual(run_toggle("status", "../bad").returncode, 2)


if __name__ == "__main__":
    unittest.main()
