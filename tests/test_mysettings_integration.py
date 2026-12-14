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
SYS_DIAG_BIN = REPO_ROOT / "bin" / "system-diagnostics"
DASHBOARD_BIN = REPO_ROOT / "bin" / "myubuntu-dashboard"
TP_HW_CTL_BIN = REPO_ROOT / "bin" / "thinkpad-hw-ctl"
REPO_DIAG_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "05-diagnostics.toml"
REPO_HW_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "10-hardware.toml"
REPO_AUDIO_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "15-audio.toml"
REPO_STORAGE_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "20-storage-sync.toml"
REPO_NET_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "25-network.toml"
REPO_DEVICES_TOML = REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "30-devices.toml"
REPO_DESKTOP = REPO_ROOT / "home" / ".local" / "share" / "applications" / "mysettings.desktop"
LIVE_DIAG_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "05-diagnostics.toml"
LIVE_HW_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "10-hardware.toml"
LIVE_AUDIO_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "15-audio.toml"
LIVE_STORAGE_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "20-storage-sync.toml"
LIVE_NET_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "25-network.toml"
LIVE_DEVICES_TOML = Path.home() / ".config" / "mysettings" / "conf.d" / "30-devices.toml"
LIVE_DESKTOP = Path.home() / ".local" / "share" / "applications" / "mysettings.desktop"


class MySettingsIntegrationTests(unittest.TestCase):
    def test_submodule_and_host_files_validate_and_match_live(self) -> None:
        self.assertTrue(MYSETTINGS_BIN.is_file(), "MySettings submodule binary missing")
        self.assertTrue(USB_TOGGLE_BIN.is_file(), "usb-device-toggle missing")
        self.assertTrue(SYS_DIAG_BIN.is_file(), "system-diagnostics missing")
        self.assertTrue(DASHBOARD_BIN.is_file(), "myubuntu-dashboard missing")
        self.assertTrue(TP_HW_CTL_BIN.is_file(), "thinkpad-hw-ctl missing")
        self.assertTrue(REPO_DIAG_TOML.is_file(), "05-diagnostics.toml missing")
        self.assertTrue(REPO_HW_TOML.is_file(), "10-hardware.toml missing")
        self.assertTrue(REPO_AUDIO_TOML.is_file(), "15-audio.toml missing")
        self.assertTrue(REPO_STORAGE_TOML.is_file(), "20-storage-sync.toml missing")
        self.assertTrue(REPO_NET_TOML.is_file(), "25-network.toml missing")
        self.assertTrue(REPO_DEVICES_TOML.is_file(), "30-devices.toml missing")
        self.assertTrue(REPO_DESKTOP.is_file(), "mysettings.desktop missing")

        res = subprocess.run(
            [
                sys.executable,
                str(MYSETTINGS_BIN),
                "-c",
                str(REPO_ROOT / "home" / ".config" / "mysettings"),
                "validate",
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, res.stderr)

        if str(MYSETTINGS_ROOT) not in sys.path:
            sys.path.insert(0, str(MYSETTINGS_ROOT))
        from mysettings.schema import ActionItem, MonitorItem, load_catalog

        cat = load_catalog(REPO_ROOT / "home" / ".config" / "mysettings")
        page_ids = [p.id for p in cat.pages]
        self.assertEqual(
            page_ids,
            ["thermals-idle", "kernel-memory", "hardware", "audio-streams", "storage-sync", "devices", "network"],
        )

        net_page = next(p for p in cat.pages if p.id == "network")
        net_items = [it for g in net_page.groups for it in g.items]
        self.assertTrue(net_items)
        self.assertTrue(all(isinstance(it, MonitorItem) for it in net_items), "Network page must be strictly read-only")
        for it in net_items:
            cmd_str = " ".join(it.command) if isinstance(it.command, list) else it.command
            self.assertIn("myubuntu-dashboard", cmd_str)

        dev_page = next(p for p in cat.pages if p.id == "devices")
        dev_items = [it for g in dev_page.groups for it in g.items]
        actions = [it for it in dev_items if isinstance(it, ActionItem)]
        self.assertEqual([a.id for a in actions], ["devices-refresh"])
        for it in dev_items:
            cmd_str = " ".join(it.command) if isinstance(it.command, list) else it.command
            self.assertIn("myubuntu-dashboard", cmd_str)

        if LIVE_DIAG_TOML.is_file():
            self.assertEqual(LIVE_DIAG_TOML.read_bytes(), REPO_DIAG_TOML.read_bytes())
        if LIVE_HW_TOML.is_file():
            self.assertEqual(LIVE_HW_TOML.read_bytes(), REPO_HW_TOML.read_bytes())
        if LIVE_AUDIO_TOML.is_file():
            self.assertEqual(LIVE_AUDIO_TOML.read_bytes(), REPO_AUDIO_TOML.read_bytes())
        if LIVE_STORAGE_TOML.is_file():
            self.assertEqual(LIVE_STORAGE_TOML.read_bytes(), REPO_STORAGE_TOML.read_bytes())
        if LIVE_NET_TOML.is_file():
            self.assertEqual(LIVE_NET_TOML.read_bytes(), REPO_NET_TOML.read_bytes())
        if LIVE_DEVICES_TOML.is_file():
            self.assertEqual(LIVE_DEVICES_TOML.read_bytes(), REPO_DEVICES_TOML.read_bytes())
        if LIVE_DESKTOP.is_file():
            self.assertEqual(LIVE_DESKTOP.read_bytes(), REPO_DESKTOP.read_bytes())

    def test_system_diagnostics_all_six_modes_hermetic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "fs"
            rt = Path(tmp) / "rt"
            rt.mkdir(parents=True)

            # 1. ThinkPad fan & thermal
            ibm = root / "proc" / "acpi" / "ibm"
            ibm.mkdir(parents=True)
            (ibm / "fan").write_text("status:\tenabled\nspeed:\t3840\nlevel:\tauto\n", encoding="utf-8")
            (ibm / "thermal").write_text("temperatures:\t52 -128 41 0 49 -128\n", encoding="utf-8")

            # 2. CPU cpuidle + Xe GPU RC6
            st2 = root / "sys" / "devices" / "system" / "cpu" / "cpu0" / "cpuidle" / "state2"
            gt0 = root / "sys" / "class" / "drm" / "card1" / "device" / "tile0" / "gt0" / "gtidle"
            st2.mkdir(parents=True)
            gt0.mkdir(parents=True)
            (st2 / "name").write_text("C2_ACPI\n", encoding="utf-8")
            (st2 / "time").write_text("1000000\n", encoding="utf-8")
            (gt0 / "name").write_text("gt0-rc\n", encoding="utf-8")
            (gt0 / "idle_residency_ms").write_text("1000\n", encoding="utf-8")

            # 3. Kernel PSI
            psi = root / "proc" / "pressure"
            psi.mkdir(parents=True)
            (psi / "cpu").write_text("some avg10=1.25 avg60=0.50 total=100000\n", encoding="utf-8")
            (psi / "memory").write_text("some avg10=0.10 avg60=0.05 total=20000\n", encoding="utf-8")
            (psi / "io").write_text("some avg10=0.00 avg60=0.00 total=0\n", encoding="utf-8")

            # 4. zram mm_stat
            zram = root / "sys" / "block" / "zram0"
            zram.mkdir(parents=True)
            (zram / "mm_stat").write_text("9000000000 2800000000 3000000000 16000000000 3000000000 1234 0 0\n", encoding="utf-8")

            # 5. USB-C PD + BAT0 thresholds
            bat = root / "sys" / "class" / "power_supply" / "BAT0"
            pd2 = root / "sys" / "class" / "power_supply" / "ucsi-source-psy-USBC000:002"
            bat.mkdir(parents=True)
            pd2.mkdir(parents=True)
            (bat / "status").write_text("Charging\n", encoding="utf-8")
            (bat / "capacity").write_text("88\n", encoding="utf-8")
            (bat / "charge_control_start_threshold").write_text("93\n", encoding="utf-8")
            (bat / "charge_control_end_threshold").write_text("98\n", encoding="utf-8")
            (bat / "charge_behaviour").write_text("[auto] inhibit-charge force-discharge\n", encoding="utf-8")
            (pd2 / "online").write_text("1\n", encoding="utf-8")
            (pd2 / "voltage_now").write_text("20000000\n", encoding="utf-8")
            (pd2 / "current_max").write_text("6000000\n", encoding="utf-8")
            (pd2 / "usb_type").write_text("C [PD] PD_PPS\n", encoding="utf-8")

            env = os.environ.copy()
            env["SYS_DIAG_ROOT"] = str(root)
            env["SYS_DIAG_RUNTIME_DIR"] = str(rt)
            env["SYS_DIAG_INHIBITORS_JSON"] = (
                '[{"what":"sleep","who":"Caffeine","why":"prevent suspend","mode":"block"},'
                '{"what":"sleep","who":"NetworkManager","why":"pause wifi","mode":"delay"}]'
            )

            def run_diag(mode: str) -> list[str]:
                r = subprocess.run(
                    [sys.executable, str(SYS_DIAG_BIN), mode],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                return r.stdout.strip().splitlines()

            fan_l = run_diag("fan")
            self.assertEqual(fan_l[0], "3840 RPM")
            self.assertIn("52°C / 41°C / 49°C", fan_l[1])

            cs_l = run_diag("cstate")
            self.assertIn("Deep C-State", cs_l[0])
            self.assertIn("RC6", cs_l[1])

            psi_l = run_diag("psi")
            self.assertIn("1.2% Peak Stall", psi_l[0])

            zram_l = run_diag("zram")
            self.assertEqual(zram_l[0], "3.00× · Saved 6.0 GB")
            self.assertIn("1,234 zero-filled pages", zram_l[1])

            usbc_l = run_diag("usbc")
            self.assertEqual(usbc_l[0], "120 W PD (20.0 V · 6.0 A)")
            self.assertIn("93%–98%", usbc_l[1])

            inh_l = run_diag("inhibitors")
            self.assertEqual(inh_l[0], "1 block · 1 delay")
            self.assertIn("Caffeine", inh_l[1])
            self.assertTrue(any(ln.startswith("@row Caffeine") and "\tBLOCK\twarning" in ln for ln in inh_l))

            # 6. AnyStorage + Rime sync overview
            (root / "proc" / "mounts").write_text(
                "ossfs2 /media/stream/AnyStorage fuse.ossfs2 rw 0 0\n",
                encoding="utf-8",
            )
            env["SYS_DIAG_RIME_PROPS_JSON"] = (
                '{"service":{"ActiveState":"inactive","ExecMainExitTimestamp":"Mon 2026-11-30 17:13:57 CST","ExecMainStatus":"0"},'
                '"timer":{"ActiveState":"active","NextElapseUSecRealtime":"Mon 2026-11-30 17:23:56 CST"}}'
            )
            any_l = run_diag("anystorage")
            self.assertEqual(any_l[0], "ossfs2: Mounted · VFS: Off")
            rime_l = run_diag("rime-sync")
            self.assertIn("OK ·", rime_l[0])

            # 7. CPU throttle + lap sensor
            th_dir = root / "sys" / "devices" / "system" / "cpu" / "cpu0" / "thermal_throttle"
            tp_dir = root / "sys" / "devices" / "platform" / "thinkpad_acpi"
            cpufreq_dir = root / "sys" / "devices" / "system" / "cpu" / "cpu0" / "cpufreq"
            for d in (th_dir, tp_dir, cpufreq_dir):
                d.mkdir(parents=True, exist_ok=True)
            (th_dir / "package_throttle_count").write_text("42\n", encoding="utf-8")
            (th_dir / "package_throttle_total_time_ms").write_text("1500\n", encoding="utf-8")
            (th_dir / "package_throttle_max_time_ms").write_text("120\n", encoding="utf-8")
            (tp_dir / "dytc_lapmode").write_text("1\n", encoding="utf-8")
            (cpufreq_dir / "energy_performance_preference").write_text("power\n", encoding="utf-8")
            thr_l = run_diag("throttle")
            self.assertEqual(thr_l[0], "Lap Cap · 42 events")
            self.assertIn("1.5s", thr_l[1])

            # 8. PCI runtime PM list
            pci_npu = root / "sys" / "bus" / "pci" / "devices" / "0000:00:0b.0"
            (pci_npu / "power").mkdir(parents=True)
            (pci_npu / "power" / "runtime_status").write_text("suspended\n", encoding="utf-8")
            (pci_npu / "power_state").write_text("D3hot\n", encoding="utf-8")
            (pci_npu / "driver").symlink_to("/sys/bus/pci/drivers/intel_vpu")
            env["SYS_DIAG_LSPCI_JSON"] = '{"00:0b.0":"NPU"}'
            pci_l = run_diag("pci-pm")
            self.assertEqual(pci_l[0], "1 in D3 · 0 awake")
            self.assertTrue(any("@row NPU\t" in ln and "\tD3HOT\tsuccess" in ln for ln in pci_l))

            # 9. PipeWire codec + stream list
            env["SYS_DIAG_PWDUMP_JSON"] = (
                '[{"type":"PipeWire:Interface:Metadata","props":{"metadata.name":"settings"},'
                '"metadata":[{"key":"clock.rate","value":48000},{"key":"clock.quantum","value":512}]},'
                '{"type":"PipeWire:Interface:Node","info":{"state":"running","props":'
                '{"media.class":"Audio/Sink","node.name":"bluez_output.xm4","node.description":"WH-1000XM4","api.bluez5.codec":"ldac"}}},'
                '{"type":"PipeWire:Interface:Node","info":{"state":"running","props":'
                '{"media.class":"Stream/Input/Audio","application.name":"Feishu","application.process.id":"999","media.name":"Capture"}}}]'
            )
            pw_l = run_diag("pipewire")
            self.assertEqual(pw_l[0], "BT LDAC · 48 kHz · 1 Mic!")
            self.assertTrue(any("MIC LIVE\terror" in ln for ln in pw_l))

            # 10. Stale FUSE detector & cleaner
            fake_stale = Path(tmp) / "cliprdr-dead"
            fake_stale.mkdir()
            fake_fuser = Path(tmp) / "fake-fusermount3"
            fake_fuser.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            fake_fuser.chmod(0o755)
            env["SYS_DIAG_STALE_FUSE_LIST"] = str(fake_stale)
            env["SYS_DIAG_FUSERMOUNT_BIN"] = str(fake_fuser)
            sf_l = run_diag("stale-fuse")
            self.assertEqual(sf_l[0], "1 zombie mount")
            cl_l = run_diag("clean-stale-fuse")
            self.assertEqual(cl_l[0], "Cleaned 1 zombie FUSE mount(s)")
            self.assertFalse(fake_stale.exists())

            # 11. Swap compression auto-detection (zswap active, zswap idle, zram fallback, inactive)
            if str(MYSETTINGS_ROOT) not in sys.path:
                sys.path.insert(0, str(MYSETTINGS_ROOT))
            from mysettings.runner import parse_monitor_output

            def run_swap_raw(custom_root: Path) -> str:
                e2 = env.copy()
                e2["SYS_DIAG_ROOT"] = str(custom_root)
                r = subprocess.run(
                    [sys.executable, str(SYS_DIAG_BIN), "swap-compression"],
                    env=e2,
                    text=True,
                    capture_output=True,
                    check=True,
                )
                return r.stdout

            # 11a. Active zswap with compressed pages + backing swap files
            r_zs = Path(tmp) / "fs_zswap"
            zp = r_zs / "sys" / "module" / "zswap" / "parameters"
            zp.mkdir(parents=True)
            (zp / "enabled").write_text("Y\n", encoding="utf-8")
            (zp / "compressor").write_text("zstd\n", encoding="utf-8")
            (zp / "max_pool_percent").write_text("30\n", encoding="utf-8")
            (zp / "accept_threshold_percent").write_text("90\n", encoding="utf-8")
            (zp / "shrinker_enabled").write_text("Y\n", encoding="utf-8")
            (r_zs / "proc").mkdir(parents=True)
            (r_zs / "proc" / "meminfo").write_text(
                "MemTotal:       33554432 kB\n"
                "SwapTotal:      67108864 kB\n"
                "SwapFree:       63963136 kB\n"
                "Zswap:           1048576 kB\n"
                "Zswapped:        3145728 kB\n",
                encoding="utf-8",
            )
            (r_zs / "proc" / "swaps").write_text(
                "Filename\t\t\t\tType\t\tSize\t\tUsed\t\tPriority\n"
                "/swapfile                               file\t\t33554432\t3145728\t\t50\n"
                "/swap-hibernate.img                     file\t\t33554432\t0\t\t10\n",
                encoding="utf-8",
            )
            raw_zs = run_swap_raw(r_zs)
            self.assertNotIn("\u00b7", raw_zs)
            self.assertNotIn(" | ", raw_zs)
            s_zs = parse_monitor_output(raw_zs)
            self.assertEqual(s_zs.headline, "3.00× (2.00 GiB saved)")
            self.assertIn("zswap", [t.text for t in s_zs.tags])
            self.assertIn("zstd", [t.text for t in s_zs.tags])
            f_zs = {f.id: f for f in s_zs.fields}
            self.assertIn("30% RAM cap", f_zs["pool"].value)
            self.assertIn("3.00 GiB stored in 1.00 GiB RAM", f_zs["stored"].value)
            self.assertIn("0 B on disk", f_zs["backing-total"].value)
            self.assertEqual(f_zs["swap-0"].copy_value, "/swapfile")
            self.assertEqual(f_zs["swap-1"].copy_value, "/swap-hibernate.img")

            # 11b. Idle zswap (enabled=Y, no swapped pages yet)
            (r_zs / "proc" / "meminfo").write_text(
                "MemTotal:       33554432 kB\nSwapTotal:      33554432 kB\nSwapFree:       33554432 kB\nZswap:                 0 kB\nZswapped:              0 kB\n",
                encoding="utf-8",
            )
            s_idle = parse_monitor_output(run_swap_raw(r_zs))
            self.assertEqual(s_idle.headline, "Active (Idle)")
            self.assertIn("zswap", [t.text for t in s_idle.tags])

            # 11c. zram fallback when zswap is disabled
            (zp / "enabled").write_text("N\n", encoding="utf-8")
            zr_fb = r_zs / "sys" / "block" / "zram0"
            zr_fb.mkdir(parents=True)
            (zr_fb / "mm_stat").write_text("3221225472 1000000000 1073741824 4000000000 1073741824 512 0 0\n", encoding="utf-8")
            raw_zfb = run_swap_raw(r_zs)
            self.assertNotIn("\u00b7", raw_zfb)
            self.assertNotIn(" | ", raw_zfb)
            s_zfb = parse_monitor_output(raw_zfb)
            self.assertEqual(s_zfb.headline, "3.00× (2.00 GiB saved)")
            self.assertIn("zram0", [t.text for t in s_zfb.tags])

            # 11d. Neither zswap nor zram enabled -> Inactive
            (zr_fb / "mm_stat").unlink()
            s_off = parse_monitor_output(run_swap_raw(r_zs))
            self.assertEqual(s_off.headline, "Inactive")
            self.assertIn("Inactive", [t.text for t in s_off.tags])

    def test_thinkpad_hw_ctl_charge_modes_and_leds_hermetic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fs = Path(tmp) / "fs"
            bat = fs / "sys" / "class" / "power_supply" / "BAT0"
            led_dot = fs / "sys" / "class" / "leds" / "tpacpi::lid_logo_dot"
            led_pwr = fs / "sys" / "class" / "leds" / "tpacpi::power"
            pstate = fs / "sys" / "devices" / "system" / "cpu" / "intel_pstate"
            for d in (bat, led_dot, led_pwr, pstate):
                d.mkdir(parents=True)

            (bat / "charge_control_start_threshold").write_text("93\n", encoding="utf-8")
            (bat / "charge_control_end_threshold").write_text("98\n", encoding="utf-8")
            (bat / "charge_behaviour").write_text("[auto] inhibit-charge force-discharge\n", encoding="utf-8")
            (led_dot / "brightness").write_text("0\n", encoding="utf-8")
            (led_pwr / "brightness").write_text("0\n", encoding="utf-8")
            (pstate / "no_turbo").write_text("0\n", encoding="utf-8")

            pkexec_calls = Path(tmp) / "pkexec.calls"
            fake_pkexec = Path(tmp) / "fake-pkexec"
            fake_pkexec.write_text(
                f"""#!/usr/bin/env bash
set -eu
echo "called" >> {str(pkexec_calls)!r}
exec "$@"
""",
                encoding="utf-8",
            )
            fake_pkexec.chmod(0o755)

            env = os.environ.copy()
            env["TP_CTL_FS_ROOT"] = str(fs)
            env["TP_CTL_PKEXEC_BIN"] = str(fake_pkexec)

            def run_tp(*args: str) -> subprocess.CompletedProcess[str]:
                return subprocess.run(
                    [sys.executable, str(TP_HW_CTL_BIN), *args],
                    env=env,
                    text=True,
                    capture_output=True,
                    check=False,
                )

            # Default conservation (idempotent set must NOT invoke pkexec)
            self.assertEqual(run_tp("charge-mode", "get").stdout.strip(), "conservation")
            self.assertEqual(run_tp("charge-mode", "set", "conservation").returncode, 0)
            self.assertFalse(pkexec_calls.exists())

            # Switch to full (100%)
            self.assertEqual(run_tp("charge-mode", "set", "full").returncode, 0)
            self.assertEqual((bat / "charge_control_end_threshold").read_text(encoding="utf-8").strip(), "100")
            self.assertEqual((bat / "charge_control_start_threshold").read_text(encoding="utf-8").strip(), "95")
            self.assertEqual(run_tp("charge-mode", "get").stdout.strip(), "full")

            # Switch to inhibit
            self.assertEqual(run_tp("charge-mode", "set", "inhibit").returncode, 0)
            self.assertEqual((bat / "charge_behaviour").read_text(encoding="utf-8").strip(), "inhibit-charge")
            self.assertEqual(run_tp("charge-mode", "get").stdout.strip(), "inhibit")

            # Switch back to conservation
            self.assertEqual(run_tp("charge-mode", "set", "conservation").returncode, 0)
            self.assertEqual((bat / "charge_control_start_threshold").read_text(encoding="utf-8").strip(), "93")
            self.assertEqual((bat / "charge_control_end_threshold").read_text(encoding="utf-8").strip(), "98")

            # LEDs default to ON before any override, then toggle OFF and ON
            self.assertEqual(run_tp("leds", "status").returncode, 0)
            self.assertEqual(run_tp("leds", "off").returncode, 0)
            self.assertEqual((led_dot / "brightness").read_text(encoding="utf-8").strip(), "0")
            self.assertEqual(run_tp("leds", "status").returncode, 1)
            self.assertEqual(run_tp("leds", "on").returncode, 0)
            self.assertEqual((led_dot / "brightness").read_text(encoding="utf-8").strip(), "255")
            self.assertEqual(run_tp("leds", "status").returncode, 0)

            # Turbo boost status & toggle (no_turbo=0 -> on, no_turbo=1 -> off)
            self.assertEqual(run_tp("turbo", "status").returncode, 0)
            self.assertEqual(run_tp("turbo", "off").returncode, 0)
            self.assertEqual((pstate / "no_turbo").read_text(encoding="utf-8").strip(), "1")
            self.assertEqual(run_tp("turbo", "status").returncode, 1)
            self.assertEqual(run_tp("turbo", "on").returncode, 0)
            self.assertEqual((pstate / "no_turbo").read_text(encoding="utf-8").strip(), "0")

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
