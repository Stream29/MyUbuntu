"""Non-disruptive validation tests for Sway shared configuration."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMON_CONF = REPO_ROOT / "home" / ".config" / "sway" / "common.conf"
LIVE_SWAY_CONFIG = Path.home() / ".config" / "sway" / "config"


class SwayConfigTests(unittest.TestCase):
    def test_common_conf_powers_internal_panel_on_lid_switch(self) -> None:
        lines = [
            line.strip()
            for line in COMMON_CONF.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn(
            "bindswitch --reload --locked lid:on output eDP-1 power off",
            lines,
        )
        self.assertIn(
            "bindswitch --reload --locked lid:off output eDP-1 power on",
            lines,
        )
        for line in lines:
            if line.startswith("bindswitch") and "eDP-1" in line:
                self.assertNotIn(
                    "disable",
                    line,
                    "Use `power off` rather than `disable` so sole-output workspaces stay intact",
                )

    @unittest.skipUnless(shutil.which("sway"), "sway binary is required for config validation")
    def test_sway_validates_combined_and_live_config(self) -> None:
        etc_sway = Path("/etc/sway/config")
        with tempfile.TemporaryDirectory() as tmp:
            combined = Path(tmp) / "config"
            preamble = (
                f"include {etc_sway}\n"
                if etc_sway.is_file()
                else "bindsym Mod4+l focus right\n"
            )
            combined.write_text(
                f"{preamble}include {COMMON_CONF}\n",
                encoding="utf-8",
            )
            res_combined = subprocess.run(
                ["sway", "--validate", "--config", str(combined)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                res_combined.returncode,
                0,
                f"sway --validate combined config failed:\n{res_combined.stdout}\n{res_combined.stderr}",
            )

        if LIVE_SWAY_CONFIG.is_file():
            res_live = subprocess.run(
                ["sway", "--validate", "--config", str(LIVE_SWAY_CONFIG)],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(
                res_live.returncode,
                0,
                f"sway --validate live config failed:\n{res_live.stdout}\n{res_live.stderr}",
            )

    @unittest.skipUnless(
        shutil.which("sway") and shutil.which("swaymsg"),
        "sway and swaymsg are required for isolated headless output power test",
    )
    def test_headless_output_power_toggle_preserves_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            runtime_dir = Path(tmp) / "run"
            runtime_dir.mkdir(mode=0o700)
            sock_path = runtime_dir / "sway-ipc.sock"
            cfg_path = Path(tmp) / "headless.conf"
            cfg_path.write_text(
                "bindswitch --reload --locked lid:on output HEADLESS-1 power off\n"
                "bindswitch --reload --locked lid:off output HEADLESS-1 power on\n",
                encoding="utf-8",
            )

            env = os.environ.copy()
            env.pop("DISPLAY", None)
            env.pop("WAYLAND_DISPLAY", None)
            env["XDG_RUNTIME_DIR"] = str(runtime_dir)
            env["SWAYSOCK"] = str(sock_path)
            env["WLR_BACKENDS"] = "headless"
            env["WLR_LIBINPUT_NO_DEVICES"] = "1"
            env["WLR_RENDERER"] = "pixman"

            proc = subprocess.Popen(
                ["sway", "--config", str(cfg_path)],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline and not sock_path.exists():
                    if proc.poll() is not None:
                        _, err = proc.communicate(timeout=2)
                        self.fail(f"Headless sway exited early ({proc.returncode}): {err}")
                    time.sleep(0.05)
                self.assertTrue(sock_path.exists(), "Headless sway IPC socket did not appear")

                def swaymsg(*args: str) -> str:
                    out = subprocess.run(
                        ["swaymsg", "-s", str(sock_path), *args],
                        env=env,
                        text=True,
                        capture_output=True,
                        check=True,
                    )
                    return out.stdout

                swaymsg("output", "HEADLESS-1", "power", "off")
                outputs_off = json.loads(swaymsg("-t", "get_outputs", "-r"))
                self.assertEqual(len(outputs_off), 1)
                self.assertEqual(outputs_off[0]["name"], "HEADLESS-1")
                self.assertFalse(outputs_off[0]["power"])
                self.assertIsNotNone(outputs_off[0]["current_workspace"])

                swaymsg("output", "HEADLESS-1", "power", "on")
                outputs_on = json.loads(swaymsg("-t", "get_outputs", "-r"))
                self.assertTrue(outputs_on[0]["power"])
                self.assertEqual(
                    outputs_on[0]["current_workspace"],
                    outputs_off[0]["current_workspace"],
                )
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                if proc.stderr is not None:
                    proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
