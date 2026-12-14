"""Hermetic unit tests for myubuntu-dashboard network and multi-device collectors."""

from __future__ import annotations

import base64
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
DASHBOARD_BIN = REPO_ROOT / "bin" / "myubuntu-dashboard"
LIB_DIR = REPO_ROOT / "lib"
MYSETTINGS_ROOT = REPO_ROOT / "MySettings"
if str(LIB_DIR) not in sys.path:
    sys.path.insert(0, str(LIB_DIR))
if str(MYSETTINGS_ROOT) not in sys.path:
    sys.path.insert(0, str(MYSETTINGS_ROOT))

from mysettings.runner import MonitorSample, parse_monitor_output  # noqa: E402
from mysettings.schema import SeriesSpec  # noqa: E402
from myubuntu_dashboard.devices import (  # noqa: E402
    _parse_android_payload,
    _parse_linux_payload,
    _parse_macos_payload,
    _parse_windows_payload,
)

_TRAFFIC_SERIES = (
    SeriesSpec(id="rx", label="Received", color="blue"),
    SeriesSpec(id="tx", label="Sent", color="orange"),
)


def _assert_clean_sample_separators(tc: unittest.TestCase, sample: MonitorSample) -> None:
    texts = [sample.headline, sample.subtitle]
    texts.extend(t.text for t in sample.tags)
    for f in sample.fields:
        texts.extend([f.label, f.value, f.copy_value])
    for r in sample.rows:
        texts.extend([r.title, r.subtitle, r.badge])
        texts.extend(t.text for t in r.tags)
        for f in r.fields:
            texts.extend([f.label, f.value, f.copy_value])
    for txt in texts:
        tc.assertNotIn("\u00b7", txt, f"U+00B7 middle dot found in UI text: {txt!r}")
        tc.assertNotIn(" | ", txt, f"Pipe separator found in UI text: {txt!r}")


def _fields_map(fields) -> dict[str, tuple[str, str, str]]:
    return {f.id: (f.label, f.value, f.copy_value) for f in fields}


def _start_mock_mihomo_socket(sock_path: Path, routes: dict[str, tuple[int, bytes]]) -> tuple[socket.socket, threading.Event]:
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(sock_path))
    srv.listen(8)
    srv.settimeout(0.1)
    stop = threading.Event()

    def _serve() -> None:
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                req = conn.recv(4096).decode("latin-1", errors="replace")
                req_path = req.splitlines()[0].split()[1] if req.splitlines() else "/"
                code, body = routes.get(req_path, (404, b'{"error":"not found"}'))
                reason = "OK" if code == 200 else ("Unauthorized" if code == 401 else "Error")
                resp = (
                    f"HTTP/1.1 {code} {reason}\r\n"
                    f"Content-Type: application/json\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    f"Connection: close\r\n\r\n"
                ).encode("ascii") + body
                conn.sendall(resp)

    th = threading.Thread(target=_serve, daemon=True)
    th.start()
    return srv, stop


class DashboardCollectorTests(unittest.TestCase):
    def _base_env(self, tmp: Path) -> dict[str, str]:
        env = os.environ.copy()
        rt = tmp / "rt"
        rt.mkdir(mode=0o700, parents=True, exist_ok=True)
        env["MYUBUNTU_DASHBOARD_RUNTIME_DIR"] = str(rt)
        env["MYUBUNTU_DASHBOARD_CONFIG"] = str(tmp / "dashboard.toml")
        return env

    def _run(self, mode: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(DASHBOARD_BIN), mode],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def _make_fake_sys_net(self, fs: Path, ifaces: dict[str, str]) -> None:
        """Create synthetic /sys/class/net/<if>/device (and wireless/speed) plus boot_id."""
        (fs / "proc" / "sys" / "kernel" / "random").mkdir(parents=True, exist_ok=True)
        (fs / "proc" / "sys" / "kernel" / "random" / "boot_id").write_text("boot-test-1\n", encoding="utf-8")
        for name, kind in ifaces.items():
            d = fs / "sys" / "class" / "net" / name
            d.mkdir(parents=True, exist_ok=True)
            if kind in ("wifi", "ethernet"):
                (d / "device").mkdir(exist_ok=True)
                (d / "carrier").write_text("1\n", encoding="utf-8")
                if kind == "wifi":
                    (d / "wireless").mkdir(exist_ok=True)
                else:
                    (d / "speed").write_text("2500\n", encoding="utf-8")
            elif kind == "tun":
                (d / "tun_flags").write_text("0x1001\n", encoding="utf-8")

    def test_runtime_dir_refuses_missing_xdg_and_symlinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = os.environ.copy()
            env.pop("MYUBUNTU_DASHBOARD_RUNTIME_DIR", None)
            env.pop("XDG_RUNTIME_DIR", None)
            fs = tmp_path / "fs"
            self._make_fake_sys_net(fs, {"eth0": "ethernet"})
            (fs / "proc" / "net").mkdir(parents=True, exist_ok=True)
            (fs / "proc" / "net" / "dev").write_text("eth0: 100 1 0 0 0 0 0 0 200 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_FS_ROOT"] = str(fs)
            env["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [{"ifname": "eth0", "ifindex": 2, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.10", "prefixlen": 24}]}]
            )
            env["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = json.dumps([{"dst": "default", "gateway": "192.0.2.1", "dev": "eth0", "metric": 100}])
            env["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = "[]"
            r = self._run("traffic", env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("XDG_RUNTIME_DIR", r.stderr)

            # Symlink runtime dir rejected
            real_dir = tmp_path / "real"
            real_dir.mkdir(mode=0o700)
            link_dir = tmp_path / "link"
            link_dir.symlink_to(real_dir)
            env["MYUBUNTU_DASHBOARD_RUNTIME_DIR"] = str(link_dir)
            r2 = self._run("traffic", env)
            self.assertNotEqual(r2.returncode, 0)

    def test_traffic_selection_delta_reset_and_undetermined(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fs = tmp_path / "fs"
            self._make_fake_sys_net(fs, {"wlan0": "wifi", "eth0": "ethernet", "Mihomo": "tun", "tailscale0": "tun"})
            net_dev = fs / "proc" / "net" / "dev"
            net_dev.parent.mkdir(parents=True, exist_ok=True)
            net_dev.write_text(
                "Inter-| Receive | Transmit\n"
                " face |bytes packets errs drop fifo frame compressed multicast|bytes packets errs drop fifo colls carrier compressed\n"
                "  wlan0: 10000 10 0 0 0 0 0 0 5000 10 0 0 0 0 0 0\n"
                "   eth0: 20000 10 0 0 0 0 0 0 4000 10 0 0 0 0 0 0\n"
                " Mihomo: 99999 10 0 0 0 0 0 0 99999 10 0 0 0 0 0 0\n",
                encoding="utf-8",
            )
            env = self._base_env(tmp_path)
            env["MYUBUNTU_DASHBOARD_FS_ROOT"] = str(fs)
            env["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [
                    {"ifname": "wlan0", "ifindex": 3, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.20", "prefixlen": 24}]},
                    {"ifname": "eth0", "ifindex": 2, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.10", "prefixlen": 24}]},
                    {"ifname": "Mihomo", "ifindex": 7, "operstate": "UNKNOWN", "addr_info": [{"family": "inet", "local": "198.19.0.1", "prefixlen": 30}]},
                ]
            )
            # Lower metric picks eth0 over wlan0; TUN default ignored
            env["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = json.dumps(
                [
                    {"dst": "default", "gateway": "198.19.0.2", "dev": "Mihomo", "metric": 10},
                    {"dst": "default", "gateway": "192.0.2.1", "dev": "wlan0", "metric": 600},
                    {"dst": "default", "gateway": "192.0.2.1", "dev": "eth0", "metric": 100},
                ]
            )
            env["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = "[]"

            # Tick 1: baseline only
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "1000.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000000.0"
            r1 = self._run("traffic", env)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            s1 = parse_monitor_output(r1.stdout, expected_series=_TRAFFIC_SERIES)
            _assert_clean_sample_separators(self, s1)
            self.assertEqual(s1.headline, "eth0 (Ethernet)")
            self.assertEqual(s1.subtitle, "Sampling baseline...")
            self.assertEqual(s1.latest_trace_values(), {"rx": None, "tx": None})
            f1 = _fields_map(s1.fields)
            self.assertEqual(f1["ipv4"], ("IPv4 Address", "192.0.2.10/24", "192.0.2.10"))
            self.assertIn("total-rx", f1)
            self.assertIn("total-tx", f1)

            # Tick 2 (+1.0s): +4096 rx, +2048 tx (address stays a separate field, not glued to headline)
            net_dev.write_text(
                "  wlan0: 10000 10 0 0 0 0 0 0 5000 10 0 0 0 0 0 0\n"
                "   eth0: 24096 10 0 0 0 0 0 0 6048 10 0 0 0 0 0 0\n",
                encoding="utf-8",
            )
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "1001.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000001.0"
            r2 = self._run("traffic", env)
            self.assertEqual(r2.returncode, 0)
            s2 = parse_monitor_output(r2.stdout, expected_series=_TRAFFIC_SERIES)
            _assert_clean_sample_separators(self, s2)
            self.assertEqual(s2.subtitle, "")
            self.assertEqual(s2.latest_trace_values(), {"rx": 4096.0, "tx": 2048.0})

            # Tick 3 (<250ms): reuses cached ring without corrupting baseline
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "1001.1"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000001.1"
            r3 = self._run("traffic", env)
            self.assertIn("@trace rx 1700000001.00:4096.00", r3.stdout)

            # Counter decrease resets baseline cleanly (no negative rate)
            net_dev.write_text("   eth0: 500 1 0 0 0 0 0 0 500 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "1002.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000002.0"
            r4 = self._run("traffic", env)
            self.assertIn("@trace rx\n", r4.stdout)

            # Two physical NICs with no physical default route -> undetermined (never sums TUN)
            env["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = json.dumps([{"dst": "default", "gateway": "198.19.0.2", "dev": "Mihomo", "metric": 10}])
            r5 = self._run("traffic", env)
            self.assertIn("undetermined", r5.stdout.lower())
            # Baseline invalidated when offline/undetermined
            self.assertFalse((tmp_path / "rt" / "traffic.json").exists())

            # Restore route -> fresh baseline, then +1s rate, then NTP backward step, then >15s long gap
            env["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = json.dumps([{"dst": "default", "gateway": "192.0.2.1", "dev": "eth0", "metric": 100}])
            net_dev.write_text("   eth0: 1000 1 0 0 0 0 0 0 1000 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "2000.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700001000.0"
            self.assertEqual(self._run("traffic", env).returncode, 0)

            net_dev.write_text("   eth0: 3000 1 0 0 0 0 0 0 2000 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "2001.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700001001.0"
            r_step1 = self._run("traffic", env)
            self.assertIn("1700001001.00:2000.00", r_step1.stdout)

            # Minor NTP wall-clock rollback (-0.5s) trims future point so newest rate is last
            net_dev.write_text("   eth0: 4000 1 0 0 0 0 0 0 2500 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "2002.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700001000.5"
            r_ntp = self._run("traffic", env)
            self.assertIn("@trace rx 1700001000.50:1000.00\n", r_ntp.stdout)

            # Long gap (>15s) clears old ring and starts fresh baseline
            net_dev.write_text("   eth0: 50000 1 0 0 0 0 0 0 10000 1 0 0 0 0 0 0\n", encoding="utf-8")
            env["MYUBUNTU_DASHBOARD_BOOTTIME"] = "2025.0"
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700001023.5"
            r_gap = self._run("traffic", env)
            self.assertIn("@trace rx\n", r_gap.stdout)

            # Check cache file permissions 0600
            cache_st = os.stat(tmp_path / "rt" / "traffic.json")
            self.assertEqual(stat.S_IMODE(cache_st.st_mode), 0o600)

    def test_links_and_mihomo_mock_unix_socket_and_tailnet_privacy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fs = tmp_path / "fs"
            self._make_fake_sys_net(fs, {"wlan0": "wifi"})
            (fs / "etc").mkdir(parents=True, exist_ok=True)
            (fs / "etc" / "resolv.conf").write_text("nameserver 192.0.2.53\n", encoding="utf-8")

            env = self._base_env(tmp_path)
            env["MYUBUNTU_DASHBOARD_FS_ROOT"] = str(fs)
            env["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [{"ifname": "wlan0", "ifindex": 3, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.20", "prefixlen": 24}]}]
            )
            env["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = json.dumps([{"dst": "default", "gateway": "192.0.2.1", "dev": "wlan0", "metric": 600}])
            env["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = "[]"
            env["MYUBUNTU_DASHBOARD_IW_LINK"] = "Connected to aa:bb\n\tSSID: LabWiFi\n\tfreq: 5180\n\tsignal: -48 dBm\n\ttx bitrate: 866.7 MBit/s\n"
            env["MYUBUNTU_DASHBOARD_NMCLI_WIFI"] = ""
            env["MYUBUNTU_DASHBOARD_RESOLVECTL_DNS"] = ""

            # iw-only SSID must match even when nmcli returns empty, with structured fields & copy targets
            rl = self._run("links", env)
            self.assertEqual(rl.returncode, 0)
            sl = parse_monitor_output(rl.stdout)
            _assert_clean_sample_separators(self, sl)
            fl = _fields_map(sl.fields)
            self.assertEqual(fl["iface"][1], "wlan0")
            self.assertEqual(fl["link-type"][1], "Wi-Fi")
            self.assertEqual(fl["ssid"][1], "LabWiFi")
            self.assertEqual(fl["signal"][1], "-48 dBm")
            self.assertEqual(fl["rate"][1], "866.7 MBit/s")
            self.assertIn("5 GHz", fl["freq"][1])
            self.assertEqual(fl["ipv4"], ("IPv4 Address", "192.0.2.20/24", "192.0.2.20"))
            self.assertEqual(fl["gw-v4"], ("IPv4 Gateway", "192.0.2.1", "192.0.2.1"))
            self.assertEqual(fl["dns-system-0"], ("System DNS (Fallback)", "192.0.2.53", "192.0.2.53"))
            self.assertIn("System DNS Fallback", [t.text for t in sl.tags])

            # Split DNS per link + IPv6 + multiple DNS servers produce unique IDs and copy values
            env["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [
                    {
                        "ifname": "wlan0",
                        "ifindex": 3,
                        "operstate": "UP",
                        "addr_info": [
                            {"family": "inet", "local": "192.0.2.20", "prefixlen": 24},
                            {"family": "inet6", "local": "2001:db8:85a3::8a2e:370:7334", "prefixlen": 64},
                        ],
                    }
                ]
            )
            env["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = json.dumps(
                [{"dst": "default", "gateway": "2001:db8:85a3::1", "dev": "wlan0", "metric": 600}]
            )
            env["MYUBUNTU_DASHBOARD_RESOLVECTL_DNS"] = (
                "Link 2 (wlan0): 192.0.2.1\n"
                "Link 5 (Mihomo): 198.19.0.2 fdfe:dcba:9876::2\n"
                "Link 6 (tailscale0): 100.100.100.100\n"
            )
            rl_split = self._run("links", env)
            self.assertEqual(rl_split.returncode, 0)
            sl_split = parse_monitor_output(rl_split.stdout)
            _assert_clean_sample_separators(self, sl_split)
            fl_split = _fields_map(sl_split.fields)
            self.assertIn("Split DNS", [t.text for t in sl_split.tags])
            self.assertEqual(
                fl_split["ipv6"],
                ("IPv6 Address", "2001:db8:85a3::8a2e:370:7334/64", "2001:db8:85a3::8a2e:370:7334"),
            )
            self.assertEqual(fl_split["gw-v6"], ("IPv6 Gateway", "2001:db8:85a3::1", "2001:db8:85a3::1"))
            self.assertEqual(fl_split["dns-Mihomo-0"][2], "198.19.0.2")
            self.assertEqual(fl_split["dns-Mihomo-1"][2], "fdfe:dcba:9876::2")
            self.assertEqual(fl_split["dns-tailscale0-0"][2], "100.100.100.100")
            self.assertEqual(fl_split["dns-wlan0-0"][2], "192.0.2.1")

            # Undetermined primary (2 physical NICs, no physical default route) must NOT claim first NIC as primary
            self._make_fake_sys_net(fs, {"wlan0": "wifi", "eth0": "ethernet"})
            env_u = env.copy()
            env_u["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [
                    {"ifname": "eth0", "ifindex": 2, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.10", "prefixlen": 24}]},
                    {"ifname": "wlan0", "ifindex": 3, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.20", "prefixlen": 24}]},
                ]
            )
            env_u["MYUBUNTU_DASHBOARD_ROUTE4_JSON"] = "[]"
            env_u["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = "[]"
            rl_u = self._run("links", env_u)
            self.assertEqual(rl_u.returncode, 0)
            sl_u = parse_monitor_output(rl_u.stdout)
            _assert_clean_sample_separators(self, sl_u)
            self.assertEqual(sl_u.headline, "2 active links")
            self.assertIn("Primary Undetermined", [t.text for t in sl_u.tags])
            self.assertNotIn("iface", _fields_map(sl_u.fields))

            # Hidden/empty SSID in iw must NOT swallow the next line (freq:)
            env["MYUBUNTU_DASHBOARD_IP_ADDR_JSON"] = json.dumps(
                [{"ifname": "wlan0", "ifindex": 3, "operstate": "UP", "addr_info": [{"family": "inet", "local": "192.0.2.20", "prefixlen": 24}]}]
            )
            env["MYUBUNTU_DASHBOARD_ROUTE6_JSON"] = "[]"
            env["MYUBUNTU_DASHBOARD_RESOLVECTL_DNS"] = ""
            env["MYUBUNTU_DASHBOARD_IW_LINK"] = "Connected to aa:bb\n\tSSID: \n\tfreq: 5180\n\tsignal: -48 dBm\n"
            env["MYUBUNTU_DASHBOARD_NMCLI_WIFI"] = ""
            rl_hid = self._run("links", env)
            self.assertEqual(rl_hid.returncode, 0)
            sl_hid = parse_monitor_output(rl_hid.stdout)
            self.assertNotIn("ssid", _fields_map(sl_hid.fields))

            # nmcli-only with escaped colon in SSID must keep columns aligned
            env["MYUBUNTU_DASHBOARD_IW_LINK"] = "Not connected."
            env["MYUBUNTU_DASHBOARD_NMCLI_WIFI"] = r"*:wlan0:Home\:5G:88:866 Mbit/s:5180 MHz:WPA3" + "\n"
            rl2 = self._run("links", env)
            self.assertEqual(rl2.returncode, 0)
            sl2 = parse_monitor_output(rl2.stdout)
            _assert_clean_sample_separators(self, sl2)
            fl2 = _fields_map(sl2.fields)
            self.assertEqual(fl2["ssid"][1], "Home:5G")
            self.assertEqual(fl2["signal"][1], "88%")
            self.assertEqual(fl2["security"][1], "WPA3")

            # Mock Mihomo Unix socket + stale dead socket + rejected symlink (compact core/TUN only; no proxy node list)
            live_sock = tmp_path / "live.sock"
            dead_sock = tmp_path / "dead.sock"
            s_dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s_dead.bind(str(dead_sock))
            s_dead.close()
            sym_sock = tmp_path / "sym.sock"
            sym_sock.symlink_to(live_sock)

            srv, stop = _start_mock_mihomo_socket(
                live_sock,
                {
                    "/version": (200, b'{"meta":true,"version":"v1.19.test"}'),
                    "/configs": (200, b'{"mode":"rule","tun":{"enable":true,"device":"Mihomo","stack":"Mixed"}}'),
                    "/connections": (200, b'{"connections":[{},{}],"uploadTotal":1024,"downloadTotal":4096}'),
                },
            )
            try:
                env["MYUBUNTU_DASHBOARD_MIHOMO_SOCK"] = f"{sym_sock}:{dead_sock}:{live_sock}"
                rm = self._run("mihomo", env)
                self.assertEqual(rm.returncode, 0, rm.stderr)
                sm = parse_monitor_output(rm.stdout)
                _assert_clean_sample_separators(self, sm)
                self.assertEqual(sm.headline, "Rule (TUN On)")
                self.assertEqual(sm.rows, ())
                fm = _fields_map(sm.fields)
                self.assertEqual(fm["mode"][1], "Rule")
                self.assertEqual(fm["tun-state"][1], "Enabled")
                self.assertEqual(fm["core-version"][1], "v1.19.test")
                self.assertEqual(fm["tun-device"][1], "Mihomo")
                self.assertEqual(fm["tun-stack"][1], "Mixed")
                self.assertEqual(fm["active-conns"][1], "2")
                self.assertEqual(fm["down-total"][1], "4.00 KiB")
                self.assertEqual(fm["up-total"][1], "1.00 KiB")
            finally:
                stop.set()
                srv.close()

            # Auth denied socket
            auth_sock = tmp_path / "auth.sock"
            srv2, stop2 = _start_mock_mihomo_socket(auth_sock, {"/version": (401, b'{"message":"unauthorized"}')})
            try:
                env["MYUBUNTU_DASHBOARD_MIHOMO_SOCK"] = str(auth_sock)
                ra = self._run("mihomo", env)
                self.assertEqual(ra.returncode, 0)
                sa = parse_monitor_output(ra.stdout)
                self.assertEqual(sa.headline, "Auth required")
            finally:
                stop2.set()
                srv2.close()

            # Partial /configs failure must report Unknown (never falsely claim TUN Off)
            cfg_fail_sock = tmp_path / "cfgfail.sock"
            srv_cf, stop_cf = _start_mock_mihomo_socket(
                cfg_fail_sock,
                {
                    "/version": (200, b'{"version":"v1.19.test"}'),
                    "/configs": (500, b'{"error":"boom"}'),
                    "/connections": (200, b'{"connections":[],"uploadTotal":0,"downloadTotal":0}'),
                },
            )
            try:
                env["MYUBUNTU_DASHBOARD_MIHOMO_SOCK"] = str(cfg_fail_sock)
                rcf = self._run("mihomo", env)
                self.assertEqual(rcf.returncode, 0)
                scf = parse_monitor_output(rcf.stdout)
                _assert_clean_sample_separators(self, scf)
                self.assertEqual(scf.headline, "Unknown (TUN Unknown)")
                self.assertEqual(_fields_map(scf.fields)["tun-state"][1], "Unknown")
                self.assertIn("Config Unavailable", [t.text for t in scf.tags])
            finally:
                stop_cf.set()
                srv_cf.close()

            # Non-boolean tun.enable (null or string "false") and non-object JSON must never coerce falsely
            weird_sock = tmp_path / "weird.sock"
            srv_w, stop_w = _start_mock_mihomo_socket(
                weird_sock,
                {
                    "/version": (200, b'{"version":"v1.19.test"}'),
                    "/configs": (200, b'{"mode":"rule","tun":{"enable":"false"}}'),
                    "/connections": (200, b"[]"),
                },
            )
            try:
                env["MYUBUNTU_DASHBOARD_MIHOMO_SOCK"] = str(weird_sock)
                rw = self._run("mihomo", env)
                self.assertEqual(rw.returncode, 0)
                sw = parse_monitor_output(rw.stdout)
                self.assertEqual(sw.headline, "Rule (TUN Unknown)")
                self.assertEqual(_fields_map(sw.fields)["tun-state"][1], "Unknown")
                self.assertIn("TUN Unknown", [t.text for t in sw.tags])
                self.assertIn("/connections", _fields_map(sw.fields)["partial"][1])
            finally:
                stop_w.set()
                srv_w.close()

            # Non-object tailscale JSON must degrade cleanly without AttributeError
            env_bad_ts = env.copy()
            env_bad_ts["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = "[]"
            r_bad_ts = self._run("tailnet", env_bad_ts)
            self.assertEqual(r_bad_ts.returncode, 1)
            self.assertIn("Invalid tailscale JSON", r_bad_ts.stderr)

            # Partial /connections failure reported cleanly in structured fields
            partial_sock = tmp_path / "partial.sock"
            srv3, stop3 = _start_mock_mihomo_socket(
                partial_sock,
                {
                    "/version": (200, b'{"version":"v1.19.test"}'),
                    "/configs": (200, b'{"mode":"rule","tun":{"enable":false}}'),
                    "/connections": (200, b"not-valid-json"),
                },
            )
            try:
                env["MYUBUNTU_DASHBOARD_MIHOMO_SOCK"] = str(partial_sock)
                rp = self._run("mihomo", env)
                self.assertEqual(rp.returncode, 0)
                sp = parse_monitor_output(rp.stdout)
                _assert_clean_sample_separators(self, sp)
                self.assertEqual(sp.headline, "Rule (TUN Off)")
                self.assertIn("/connections", _fields_map(sp.fields)["partial"][1])
            finally:
                stop3.set()
                srv3.close()

            # Strict HTTP chunked decoder tests
            from myubuntu_dashboard.network import _decode_chunked

            self.assertEqual(_decode_chunked(b"5\r\nhello\r\n0\r\n\r\n"), b"hello")
            self.assertIsNone(_decode_chunked(b"5\r\nhel"))  # truncated
            self.assertIsNone(_decode_chunked(b"-1\r\na\r\n0\r\n\r\n"))  # negative
            self.assertIsNone(_decode_chunked(b"5\r\nhello\r\n"))  # missing zero chunk

            # Tailnet compact summary privacy check: never leaks email, public CurAddr, or full .ts.net domain
            env["MYUBUNTU_DASHBOARD_NOW"] = "1797269867.0"
            env["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps(
                {
                    "BackendState": "Running",
                    "CurrentTailnet": {"Name": "private-user@example.com"},
                    "Self": {
                        "HostName": "workstation",
                        "DNSName": "workstation.tail0000.ts.net.",
                        "OS": "linux",
                        "Online": True,
                        "Relay": "hkg",
                        "TailscaleIPs": ["100.64.0.1"],
                    },
                    "Peer": {
                        "k1": {
                            "HostName": "User’s Laptop",
                            "DNSName": "laptop-mac.tail0000.ts.net.",
                            "OS": "macOS",
                            "Online": True,
                            "Active": True,
                            "CurAddr": "198.51.100.9:41641",
                            "Relay": "hkg",
                            "TailscaleIPs": ["100.64.0.2"],
                            "LastSeen": "0001-01-01T00:00:00Z",
                            "ExitNode": False,
                            "ExitNodeOption": True,
                        },
                        "k2": {
                            "HostName": "vm-win",
                            "DNSName": "vm-win.tail0000.ts.net.",
                            "OS": "windows",
                            "Online": False,
                            "Active": False,
                            "CurAddr": "",
                            "Relay": "tok",
                            "TailscaleIPs": ["100.64.0.3"],
                            "LastSeen": "0001-01-01T00:00:00Z",
                            "ExitNode": False,
                            "ExitNodeOption": False,
                        },
                    },
                }
            )
            rt_res = self._run("tailnet", env)
            self.assertEqual(rt_res.returncode, 0, rt_res.stderr)
            st_net = parse_monitor_output(rt_res.stdout)
            _assert_clean_sample_separators(self, st_net)
            self.assertEqual(st_net.headline, "1/2 peers online")
            self.assertEqual(st_net.rows, ())
            ft = _fields_map(st_net.fields)
            self.assertEqual(ft["self-ip"], ("Tailscale IP", "100.64.0.1", "100.64.0.1"))
            self.assertEqual(ft["preferred-derp"][1], "HKG")
            self.assertEqual(ft["direct-peers"][1], "1")
            self.assertEqual(ft["relayed-peers"][1], "0")
            self.assertEqual(ft["exit-node"][1], "Off")
            self.assertNotIn("private-user@example.com", rt_res.stdout)
            self.assertNotIn("198.51.100.9", rt_res.stdout)
            self.assertNotIn("tail0000.ts.net", rt_res.stdout)

    def test_os_metric_parsers(self) -> None:
        lin = _parse_linux_payload(
            "===LOAD===\n0.40 0.35 0.25 1/200 99\n"
            "===UPTIME===\n90061.5 100.0\n"
            "===MEM===\nMemTotal: 16000000 kB\nMemAvailable: 8000000 kB\n"
            "===DISK===\nFilesystem 1024-blocks Used Available Capacity Mounted on\n/dev/nvme0n1p2 100000000 40000000 60000000 40% /\n"
            "===BAT===\nBAT0|85|Charging\n"
            "===TEMP===\nx86_pkg_temp|51200\n",
            include_battery=True,
        )
        self.assertEqual(lin["load"], [0.4, 0.35, 0.25])
        self.assertEqual(lin["battery_pct"], 85)
        self.assertEqual(lin["temp_c"], 51.2)

        mac = _parse_macos_payload(
            "===MEMSIZE===\n25769803776\n"
            "===LOAD===\n{ 1.25 1.10 0.95 }\n"
            "===BOOT===\n{ sec = 1700000000, usec = 0 }\n"
            "===NOW===\n1700086400\n"
            "===VMSTAT===\nMach Virtual Memory Statistics: (page size of 16384 bytes)\n"
            "Pages active: 300000.\nPages wired down: 150000.\nPages occupied by compressor: 50000.\n"
            "===DISK===\nFilesystem 1024-blocks Used Available Capacity Mounted on\n"
            "/dev/disk3s1s1 488555536 10000000 200000000 5% /\n"
            "/dev/disk3s5 488555536 250000000 200000000 56% /System/Volumes/Data\n"
            "===BAT===\nNow drawing from 'Battery Power'\n -InternalBattery-0\t74%; discharging; 4:12 remaining\n",
            include_battery=True,
        )
        self.assertEqual(mac["uptime_s"], 86400)
        self.assertTrue(mac["mem_estimated"])
        self.assertEqual(mac["mem_used_b"], 500000 * 16384)
        self.assertEqual(mac["disk_total_b"], 488555536 * 1024)
        self.assertEqual(mac["battery_pct"], 74)
        self.assertEqual(mac["battery_status"], "Discharging")

        mac_nc = _parse_macos_payload(
            "===BAT===\nNow drawing from 'AC Power'\n -InternalBattery-0\t80%; AC attached; not charging present: true\n",
            include_battery=True,
        )
        self.assertEqual(mac_nc["battery_status"], "Not charging")

        win_single = _parse_windows_payload(
            json.dumps(
                {
                    "cpu": 10,
                    "mem_total_kb": 8388608,
                    "mem_free_kb": 4194304,
                    "uptime_s": 600,
                    "disks": {"mount": "C:", "total": 100000000000, "free": 50000000000},
                }
            )
        )
        self.assertEqual(win_single["disk_mount"], "C:")

        and_m = _parse_android_payload(
            "===LOAD===\n2.10 1.80 1.50 2/900 1\n"
            "===UPTIME===\n172800.0 0.0\n"
            "===MEM===\nMemTotal: 11000000 kB\nMemAvailable: 5500000 kB\n"
            "===DISK===\nFilesystem 1K-blocks Used Available Use% Mounted on\n/dev/block/bootdevice/by-name/userdata\n  460000000 100000000 360000000 22% /data\n"
            "===BAT===\nPOWER_SUPPLY_CAPACITY=68\nPOWER_SUPPLY_STATUS=Discharging\nPOWER_SUPPLY_TEMP=342\n",
            include_battery=True,
        )
        self.assertEqual(and_m["disk_mount"], "/data")
        self.assertEqual(and_m["battery_pct"], 68)
        self.assertEqual(and_m["temp_c"], 34.2)
        self.assertEqual(and_m["temp_label"], "Batt")

        win = _parse_windows_payload(
            json.dumps(
                {
                    "cpu": 18,
                    "mem_total_kb": 16777216,
                    "mem_free_kb": 10485760,
                    "uptime_s": 3600,
                    "disks": [{"mount": "C:", "total": 107374182400, "free": 53687091200}],
                }
            )
        )
        self.assertEqual(win["cpu_pct"], 18.0)
        self.assertEqual(win["disk_mount"], "C:")

    def test_fleet_status_zero_ssh_on_auto_and_refresh_cache_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = self._base_env(tmp_path)

            # Synthetic 5-device manifest covering all 4 platforms & 3 transports
            manifest = tmp_path / "dashboard.toml"
            manifest.write_text(
                """
[[devices]]
id = "local-dev"
label = "Workstation"
platform = "linux"
transport = "local"
tail_name = "workstation"
kodex_env = "workstation"
battery = true

[[devices]]
id = "srv-a"
label = "Server A"
platform = "linux"
transport = "ssh"
tail_name = "srv-a"
ssh_target = "ops@srv-a"
kodex_env = "srv-a"
battery = false

[[devices]]
id = "mac-a"
label = "MacBook"
platform = "macos"
transport = "ssh"
tail_name = "mac-a"
ssh_target = "mac-a"
battery = true

[[devices]]
id = "offline-node"
label = "Offline Node"
platform = "linux"
transport = "ssh"
tail_name = "offline-node"
ssh_target = "ops@offline-node"
battery = false

[[devices]]
id = "vm-win"
label = "Windows VM"
platform = "windows"
transport = "qga"
tail_name = "vm-win"
domain = "win11"
battery = false
""",
                encoding="utf-8",
            )
            os.chmod(manifest, 0o600)

            ssh_calls = tmp_path / "ssh.calls"
            fake_ssh = tmp_path / "fake-ssh"
            fake_ssh.write_text(
                f"""#!/usr/bin/python3
import sys
from pathlib import Path
with open({str(ssh_calls)!r}, "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
target = sys.argv[-2]
if target == "ops@srv-a":
    print("===LOAD===\\n0.20 0.15 0.10 1/100 1")
    print("===UPTIME===\\n7200.0 0.0")
    print("===MEM===\\nMemTotal: 2000000 kB\\nMemAvailable: 1000000 kB")
    print("===DISK===\\nFilesystem 1024-blocks Used Available Capacity Mounted on\\n/dev/vda1 40000000 10000000 30000000 25% /")
    sys.exit(0)
sys.exit(255)
""",
                encoding="utf-8",
            )
            fake_ssh.chmod(0o755)

            qga_calls = tmp_path / "qga.calls"
            fake_virsh = tmp_path / "fake-virsh"
            fake_virsh.write_text(
                f"""#!/usr/bin/python3
import json, sys
from pathlib import Path
with open({str(qga_calls)!r}, "a", encoding="utf-8") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
print("should not run when shut off", file=sys.stderr)
sys.exit(1)
""",
                encoding="utf-8",
            )
            fake_virsh.chmod(0o755)

            env["MYUBUNTU_DASHBOARD_SSH_BIN"] = str(fake_ssh)
            env["MYUBUNTU_DASHBOARD_VIRSH_BIN"] = str(fake_virsh)
            env["MYUBUNTU_DASHBOARD_VIRSH_OUTPUT"] = " Id   Name    State\n------------------------\n -    win11   shut off\n"
            env["MYUBUNTU_DASHBOARD_KODEX_JSON"] = json.dumps(
                [{"env_name": "workstation", "status": "online"}, {"env_name": "srv-a", "status": "offline"}]
            )
            env["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps(
                {
                    "BackendState": "Running",
                    "Self": {"HostName": "workstation", "DNSName": "workstation.tail.ts.net.", "OS": "linux", "Online": True, "Relay": "hkg", "TailscaleIPs": ["100.64.0.1"]},
                    "Peer": {
                        "1": {"HostName": "srv-a", "DNSName": "srv-a.tail.ts.net.", "OS": "linux", "Online": True, "Active": False, "CurAddr": "", "Relay": "sfo", "TailscaleIPs": ["100.64.0.2"]},
                        "2": {"HostName": "Owner’s MacBook", "DNSName": "mac-a.tail.ts.net.", "OS": "macOS", "Online": True, "Active": True, "CurAddr": "192.0.2.5:41641", "Relay": "hkg", "TailscaleIPs": ["100.64.0.3"]},
                        "3": {"HostName": "offline-node", "DNSName": "offline-node.tail.ts.net.", "OS": "linux", "Online": False, "Active": False, "CurAddr": "", "Relay": "tok", "TailscaleIPs": ["100.64.0.4"], "LastSeen": "2026-12-10T00:00:00Z"},
                        "4": {"HostName": "vm-win", "DNSName": "vm-win.tail.ts.net.", "OS": "windows", "Online": False, "Active": False, "CurAddr": "", "Relay": "tok", "TailscaleIPs": ["100.64.0.5"]},
                    },
                }
            )
            env["MYUBUNTU_DASHBOARD_NOW"] = "1797269867.0"

            # Auto entrypoints must trigger ZERO SSH and ZERO QGA calls
            rk = self._run("kodex", env)
            self.assertEqual(rk.returncode, 0, rk.stderr)
            sk = parse_monitor_output(rk.stdout)
            _assert_clean_sample_separators(self, sk)
            self.assertEqual(sk.headline, "1/2 online")
            self.assertEqual(_fields_map(sk.fields)["online-envs"][1], "workstation")
            self.assertEqual(_fields_map(sk.fields)["offline-envs"][1], "srv-a")

            rf0 = self._run("fleet", env)
            self.assertEqual(rf0.returncode, 0, rf0.stderr)
            sf0 = parse_monitor_output(rf0.stdout)
            _assert_clean_sample_separators(self, sf0)
            self.assertEqual(sf0.headline, "3/5 online")
            rows0 = {r.id: r for r in sf0.rows}
            self.assertEqual(rows0["dev-local-dev"].badge, "LOCAL")
            self.assertIn("Kodex online", [t.text for t in rows0["dev-local-dev"].tags])
            self.assertEqual(_fields_map(rows0["dev-local-dev"].fields)["ts-ip"][2], "100.64.0.1")
            # Idle online peer must NOT be reported as active DERP relay
            self.assertEqual(rows0["dev-srv-a"].badge, "ONLINE")
            self.assertIn("Idle (Preferred DERP SFO)", _fields_map(rows0["dev-srv-a"].fields)["link"][1])
            self.assertIn("Not sampled yet", _fields_map(rows0["dev-srv-a"].fields)["updated"][1])
            self.assertEqual(rows0["dev-mac-a"].badge, "DIRECT")
            self.assertEqual(rows0["dev-offline-node"].badge, "OFFLINE")
            self.assertEqual(rows0["dev-vm-win"].badge, "SHUT OFF")
            self.assertEqual(_fields_map(rows0["dev-vm-win"].fields)["vm-domain"][1], "win11")
            self.assertFalse(ssh_calls.exists(), "Automatic fleet/kodex must never call SSH")
            self.assertFalse(qga_calls.exists(), "Automatic fleet/kodex must never call QGA")

            # Explicit refresh: probes online SSH peers, skips offline peer & shut-off VM!
            ref = self._run("refresh", env)
            self.assertEqual(ref.returncode, 0, ref.stderr)
            self.assertIn("1 ok, 1 failed, 2 skipped", ref.stdout)
            called_lines = ssh_calls.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(called_lines), 2)
            self.assertFalse(any("offline-node" in ln for ln in called_lines))
            self.assertFalse(qga_calls.exists(), "Shut off VM must never receive QGA guest-exec")

            # Cached fresh (<5m) integrated directly into unified per-device structured rows
            rf1 = self._run("fleet", env)
            sf1 = parse_monitor_output(rf1.stdout)
            _assert_clean_sample_separators(self, sf1)
            self.assertIn("1/4 remote metrics fresh", sf1.subtitle)
            rows1 = {r.id: r for r in sf1.rows}
            srv_fields = _fields_map(rows1["dev-srv-a"].fields)
            self.assertEqual(srv_fields["load"][1], "0.20, 0.15, 0.10")
            self.assertIn("50%", srv_fields["mem"][1])
            self.assertEqual(rows1["dev-vm-win"].badge, "SHUT OFF")
            self.assertNotIn("last-error", _fields_map(rows1["dev-vm-win"].fields))
            self.assertEqual(rows1["dev-offline-node"].badge, "OFFLINE")
            self.assertIn("SSH unreachable", _fields_map(rows1["dev-mac-a"].fields)["last-error"][1])

            # Stale (>5m, <=24h) preserves metrics with Stale tag and stale timestamp
            env["MYUBUNTU_DASHBOARD_NOW"] = str(1797269867.0 + 400.0)
            rf_stale = self._run("fleet", env)
            sf_stale = parse_monitor_output(rf_stale.stdout)
            _assert_clean_sample_separators(self, sf_stale)
            srv_stale = {r.id: r for r in sf_stale.rows}["dev-srv-a"]
            self.assertIn("Stale", [t.text for t in srv_stale.tags])
            self.assertIn("(stale)", _fields_map(srv_stale.fields)["updated"][1])
            self.assertEqual(_fields_map(srv_stale.fields)["load"][1], "0.20, 0.15, 0.10")

            # Expired (>24h) hides old metrics and adds Expired tag
            env["MYUBUNTU_DASHBOARD_NOW"] = str(1797269867.0 + 90000.0)
            rf_exp = self._run("fleet", env)
            sf_exp = parse_monitor_output(rf_exp.stdout)
            _assert_clean_sample_separators(self, sf_exp)
            srv_exp = {r.id: r for r in sf_exp.rows}["dev-srv-a"]
            self.assertIn("Expired", [t.text for t in srv_exp.tags])
            self.assertIn("Expired (>24h)", _fields_map(srv_exp.fields)["updated"][1])
            self.assertNotIn("load", _fields_map(srv_exp.fields))

            # Previously skipped offline node coming back online must still show unsampled hint
            ts_online_again = json.loads(env["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"])
            ts_online_again["Peer"]["3"]["Online"] = True
            env_back = env.copy()
            env_back["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps(ts_online_again)
            rf_back = self._run("fleet", env_back)
            sf_back = parse_monitor_output(rf_back.stdout)
            off_row = {r.id: r for r in sf_back.rows}["dev-offline-node"]
            self.assertEqual(off_row.badge, "ONLINE")
            self.assertIn("Not sampled yet", _fields_map(off_row.fields)["updated"][1])

            # Missing libvirt domain when virsh is healthy must report VM MISSING (not libvirt unavailable)
            env_miss_vm = env.copy()
            env_miss_vm["MYUBUNTU_DASHBOARD_VIRSH_OUTPUT"] = " Id   Name    State\n------------------------\n"
            rf_mvm = self._run("fleet", env_miss_vm)
            sf_mvm = parse_monitor_output(rf_mvm.stdout)
            mvm_row = {r.id: r for r in sf_mvm.rows}["dev-vm-win"]
            self.assertEqual(mvm_row.badge, "VM MISSING")
            self.assertIn("not defined", _fields_map(mvm_row.fields)["link"][1].lower())

            # Initial Kodex failure without cached snapshot must exit non-zero (no fake copyable Unavailable)
            env_kx_fail = self._base_env(tmp_path / "kx_fail")
            (tmp_path / "kx_fail").mkdir(exist_ok=True)
            env_kx_fail["MYUBUNTU_DASHBOARD_CONFIG"] = str(manifest)
            env_kx_fail["MYUBUNTU_DASHBOARD_KODEX_JSON"] = "not-valid-json"
            rk_fail = self._run("kodex", env_kx_fail)
            self.assertEqual(rk_fail.returncode, 1)
            self.assertIn("Invalid Kodex", rk_fail.stderr)

            # Concurrent refresh rejected when lock held
            lock_fd = os.open(str(tmp_path / "rt" / "refresh.lock"), os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                r_busy = self._run("refresh", env)
                self.assertNotEqual(r_busy.returncode, 0)
                self.assertIn("already in progress", r_busy.stderr.lower())
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
                os.close(lock_fd)

    def test_qga_running_windows_vm_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = self._base_env(tmp_path)
            manifest = tmp_path / "dashboard.toml"
            manifest.write_text(
                """
[[devices]]
id = "vm-win"
label = "Windows VM"
platform = "windows"
transport = "qga"
tail_name = "vm-win"
domain = "win11"
battery = false
""",
                encoding="utf-8",
            )
            os.chmod(manifest, 0o600)

            payload_b64 = base64.b64encode(
                json.dumps(
                    {
                        "cpu": 24,
                        "mem_total_kb": 16777216,
                        "mem_free_kb": 8388608,
                        "uptime_s": 5400,
                        "disks": [{"mount": "C:", "total": 107374182400, "free": 42949672960}],
                    }
                ).encode("utf-8")
            ).decode("ascii")
            fake_virsh = tmp_path / "fake-virsh"
            fake_virsh.write_text(
                f"""#!/usr/bin/python3
import json, sys
args = sys.argv[1:]
if "qemu-agent-command" in args:
    cmd = json.loads(args[-1])
    if cmd["execute"] == "guest-exec":
        print(json.dumps({{"return": {{"pid": 4242}}}}))
        sys.exit(0)
    if cmd["execute"] == "guest-exec-status":
        print(json.dumps({{"return": {{"exited": True, "exitcode": 0, "out-truncated": False, "out-data": {payload_b64!r}}}}}))
        sys.exit(0)
sys.exit(1)
""",
                encoding="utf-8",
            )
            fake_virsh.chmod(0o755)
            env["MYUBUNTU_DASHBOARD_VIRSH_BIN"] = str(fake_virsh)
            env["MYUBUNTU_DASHBOARD_VIRSH_OUTPUT"] = " Id   Name    State\n------------------------\n 3    win11   running\n"
            env["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps({"BackendState": "Running", "Self": {"HostName": "local", "Online": True}, "Peer": {}})
            env["MYUBUNTU_DASHBOARD_NOW"] = "1797269867.0"

            ref = self._run("refresh", env)
            self.assertEqual(ref.returncode, 0, ref.stderr)
            self.assertIn("1 ok, 0 failed, 0 skipped", ref.stdout)

            res = self._run("fleet", env)
            self.assertEqual(res.returncode, 0, res.stderr)
            sf_win = parse_monitor_output(res.stdout)
            _assert_clean_sample_separators(self, sf_win)
            win_row = {r.id: r for r in sf_win.rows}["dev-vm-win"]
            self.assertEqual(win_row.badge, "RUNNING")
            wf = _fields_map(win_row.fields)
            self.assertEqual(wf["cpu"], ("CPU", "24%", ""))
            self.assertEqual(wf["disk"][0], "Disk (C:)")
            self.assertIn("60% used", wf["disk"][1])

    def test_manifest_permissions_midpoll_vm_shutdown_kodex_ttl_and_batch_deadline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            env = self._base_env(tmp_path)

            # 1. Manifest with 0644 or symlink must be rejected
            manifest = tmp_path / "dashboard.toml"
            manifest.write_text('[[devices]]\nid="d1"\nlabel="D1"\nplatform="linux"\ntransport="local"\n', encoding="utf-8")
            os.chmod(manifest, 0o644)
            rs_perm = self._run("fleet", env)
            self.assertIn("chmod 0600", rs_perm.stdout)

            os.chmod(manifest, 0o600)
            sym = tmp_path / "sym.toml"
            sym.symlink_to(manifest)
            env_sym = env.copy()
            env_sym["MYUBUNTU_DASHBOARD_CONFIG"] = str(sym)
            rs_sym = self._run("fleet", env_sym)
            self.assertIn("symlink", rs_sym.stdout.lower())

            # 2. Kodex 30s cache reuse + 90s stale marking
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000000.0"
            env["MYUBUNTU_DASHBOARD_KODEX_JSON"] = json.dumps([{"env_name": "dev-a", "status": "online"}])
            rk1 = self._run("kodex", env)
            self.assertIn("1/1 online", rk1.stdout)
            # Within 30s TTL: even if override changes, fresh cache is reused
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000010.0"
            env["MYUBUNTU_DASHBOARD_KODEX_JSON"] = "not-json"
            rk2 = self._run("kodex", env)
            self.assertIn("1/1 online", rk2.stdout)
            # After 100s (>90s stale) with failure: preserves cached env & marks stale
            env["MYUBUNTU_DASHBOARD_NOW"] = "1700000100.0"
            rk3 = self._run("kodex", env)
            self.assertIn("(stale)", rk3.stdout)
            self.assertIn("1/1 online", rk3.stdout)

            # 3. QGA VM shuts off AFTER guest-exec before guest-exec-status: must NOT send guest-exec-status!
            qga_manifest = tmp_path / "qga.toml"
            qga_manifest.write_text(
                '[[devices]]\nid="vm"\nlabel="VM"\nplatform="windows"\ntransport="qga"\ndomain="win11"\n',
                encoding="utf-8",
            )
            os.chmod(qga_manifest, 0o600)
            state_file = tmp_path / "vm.state"
            state_file.write_text("running", encoding="utf-8")
            status_called = tmp_path / "status.called"
            fake_virsh = tmp_path / "fake-virsh-midshut"
            fake_virsh.write_text(
                f"""#!/usr/bin/python3
import json, sys
from pathlib import Path
args = sys.argv[1:]
st = Path({str(state_file)!r}).read_text().strip()
if "list" in args:
    print(f" Id Name State\\n---\\n 1 win11 {{st}}")
    sys.exit(0)
if "domstate" in args:
    print(st)
    sys.exit(0)
if "qemu-agent-command" in args:
    cmd = json.loads(args[-1])
    if cmd["execute"] == "guest-exec":
        Path({str(state_file)!r}).write_text("shut off")
        print(json.dumps({{"return": {{"pid": 99}}}}))
        sys.exit(0)
    if cmd["execute"] == "guest-exec-status":
        Path({str(status_called)!r}).write_text("called")
        sys.exit(1)
sys.exit(1)
""",
                encoding="utf-8",
            )
            fake_virsh.chmod(0o755)
            env_qga = self._base_env(tmp_path / "qga_run")
            (tmp_path / "qga_run").mkdir(exist_ok=True)
            env_qga["MYUBUNTU_DASHBOARD_CONFIG"] = str(qga_manifest)
            env_qga["MYUBUNTU_DASHBOARD_VIRSH_BIN"] = str(fake_virsh)
            env_qga["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps({"BackendState": "Running", "Self": {"HostName": "h", "Online": True}, "Peer": {}})
            ref_mid = self._run("refresh", env_qga)
            self.assertNotEqual(ref_mid.returncode, 0)
            self.assertFalse(status_called.exists(), "guest-exec-status must not be sent after VM shuts off")

            # 4. Batch deadline exceeded stops queued devices from spawning SSH
            batch_manifest = tmp_path / "batch.toml"
            batch_manifest.write_text(
                "\n".join(
                    f'[[devices]]\nid="s{i}"\nlabel="S{i}"\nplatform="linux"\ntransport="ssh"\nssh_target="u@s{i}"\n'
                    for i in range(9)
                ),
                encoding="utf-8",
            )
            os.chmod(batch_manifest, 0o600)
            ssh_log = tmp_path / "batch_ssh.log"
            slow_ssh = tmp_path / "slow-ssh"
            slow_ssh.write_text(
                f"""#!/usr/bin/python3
import sys, time
with open({str(ssh_log)!r}, "a") as f:
    f.write(sys.argv[-2] + "\\n")
time.sleep(2.0)
""",
                encoding="utf-8",
            )
            slow_ssh.chmod(0o755)
            env_b = self._base_env(tmp_path / "batch_run")
            (tmp_path / "batch_run").mkdir(exist_ok=True)
            env_b["MYUBUNTU_DASHBOARD_CONFIG"] = str(batch_manifest)
            env_b["MYUBUNTU_DASHBOARD_SSH_BIN"] = str(slow_ssh)
            env_b["MYUBUNTU_DASHBOARD_BATCH_TIMEOUT_SEC"] = "0.5"
            env_b["MYUBUNTU_DASHBOARD_TAILSCALE_JSON"] = json.dumps({"BackendState": "Running", "Self": {"HostName": "h", "Online": True}, "Peer": {}})
            t0 = time.monotonic()
            self._run("refresh", env_b)
            self.assertLess(time.monotonic() - t0, 2.5)
            spawned = ssh_log.read_text().splitlines() if ssh_log.is_file() else []
            self.assertLessEqual(len(spawned), 6, f"Queued devices spawned SSH after batch deadline: {spawned}")

    def test_no_middle_dot_or_private_patterns_in_new_files(self) -> None:
        import ast
        import re

        files = [
            DASHBOARD_BIN,
            REPO_ROOT / "lib" / "myubuntu_dashboard" / "common.py",
            REPO_ROOT / "lib" / "myubuntu_dashboard" / "network.py",
            REPO_ROOT / "lib" / "myubuntu_dashboard" / "devices.py",
            REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "25-network.toml",
            REPO_ROOT / "home" / ".config" / "mysettings" / "conf.d" / "30-devices.toml",
        ]
        ts_domain_re = re.compile(r"\.ts\.net\b", re.IGNORECASE)
        email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        for path in files:
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("\u00b7", content, f"Middle dot found in {path}")
            self.assertIsNone(ts_domain_re.search(content), f"Tailnet domain leaked in {path}")
            self.assertIsNone(email_re.search(content), f"Email literal leaked in {path}")
            if path.suffix == ".py" or path == DASHBOARD_BIN:
                tree = ast.parse(content, filename=str(path))
                for node in ast.walk(tree):
                    if isinstance(node, ast.Constant) and isinstance(node.value, str):
                        self.assertFalse(
                            node.value.strip() == "|" and " " in node.value,
                            f"Pipe separator literal found in {path}: {node.value!r}",
                        )


if __name__ == "__main__":
    unittest.main()
