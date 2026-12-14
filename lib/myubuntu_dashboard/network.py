"""Read-only network status collectors: traffic, links, Mihomo Party, and Tailscale."""

from __future__ import annotations

from dataclasses import dataclass
import glob
import json
import os
from pathlib import Path
import re
import socket
import stat
import struct
import subprocess
import sys
import time
from typing import Any

from .common import (
    RuntimeDirError,
    atomic_write_json,
    clean_text,
    emit_field,
    emit_tag,
    format_iec,
    fs_root,
    locked_file,
    query_tailscale,
    read_json_safe,
    runtime_dir,
)

_VIRTUAL_IFACE_PREFIXES = (
    "lo",
    "tun",
    "tap",
    "tailscale",
    "mihomo",
    "wg",
    "utun",
    "docker",
    "br-",
    "virbr",
    "lxcbr",
    "veth",
    "cni",
    "podman",
    "dummy",
    "sit",
    "ip6tnl",
)
_WIFI_SIGNAL_RE = re.compile(r"signal:\s*(-?\d+(?:\.\d+)?)\s*dBm", re.IGNORECASE)
_WIFI_BITRATE_RE = re.compile(r"tx bitrate:\s*([0-9.]+\s*[A-Za-z/]+)", re.IGNORECASE)
_WIFI_FREQ_RE = re.compile(r"freq:\s*(\d+)", re.IGNORECASE)
_WIFI_SSID_RE = re.compile(r"^\s*SSID:[ \t]*(.+)$", re.MULTILINE)


@dataclass(frozen=True)
class InterfaceInfo:
    ifname: str
    ifindex: int
    kind: str  # wifi, ethernet, or physical
    operstate: str
    carrier: int
    ipv4: tuple[str, ...]
    ipv6: tuple[str, ...]
    speed_mbps: int | None


@dataclass(frozen=True)
class NetworkTopology:
    physical_active: tuple[InterfaceInfo, ...]
    primary: InterfaceInfo | None
    primary_undetermined: bool
    gw_v4: dict[str, str]
    gw_v6: dict[str, str]


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _run_json_cmd(cmd: list[str], env_override: str, timeout: float = 0.8) -> Any:
    override = os.environ.get(env_override)
    if override is not None:
        p = Path(override)
        raw = p.read_text(encoding="utf-8") if p.is_file() else override
        return json.loads(raw)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        if r.returncode != 0 or not r.stdout.strip():
            return None
        return json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None


def _run_text_cmd(cmd: list[str], env_override: str, timeout: float = 0.8) -> str | None:
    override = os.environ.get(env_override)
    if override is not None:
        p = Path(override)
        return p.read_text(encoding="utf-8") if p.is_file() else override
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def _is_physical_iface(root: Path, ifname: str) -> bool:
    low = ifname.lower()
    if any(low == p or low.startswith(p) for p in _VIRTUAL_IFACE_PREFIXES):
        return False
    sys_net = root / "sys" / "class" / "net" / ifname
    if not sys_net.exists():
        return False
    if (sys_net / "tun_flags").exists() or (sys_net / "bridge").exists():
        return False
    return (sys_net / "device").exists()


def _iface_kind(root: Path, ifname: str) -> str:
    sys_net = root / "sys" / "class" / "net" / ifname
    if (sys_net / "wireless").exists() or (sys_net / "phy80211").exists():
        return "wifi"
    if ifname.startswith(("wl", "wlan")):
        return "wifi"
    if ifname.startswith(("en", "eth")):
        return "ethernet"
    return "physical"


def _discover_topology() -> NetworkTopology:
    root = fs_root()
    addrs_raw = _run_json_cmd(["ip", "-j", "addr", "show"], "MYUBUNTU_DASHBOARD_IP_ADDR_JSON")
    route4_raw = _run_json_cmd(["ip", "-j", "-4", "route", "show", "default"], "MYUBUNTU_DASHBOARD_ROUTE4_JSON")
    route6_raw = _run_json_cmd(["ip", "-j", "-6", "route", "show", "default"], "MYUBUNTU_DASHBOARD_ROUTE6_JSON")

    if not isinstance(addrs_raw, list):
        addrs_raw = []
    if not isinstance(route4_raw, list):
        route4_raw = []
    if not isinstance(route6_raw, list):
        route6_raw = []

    physical_map: dict[str, InterfaceInfo] = {}
    for entry in addrs_raw:
        if not isinstance(entry, dict):
            continue
        ifname = str(entry.get("ifname") or "").strip()
        if not ifname or not _is_physical_iface(root, ifname):
            continue
        ifindex = int(entry.get("ifindex") or 0)
        operstate = str(entry.get("operstate") or "UNKNOWN").upper()
        sys_net = root / "sys" / "class" / "net" / ifname
        carrier_raw = _read_text(sys_net / "carrier")
        carrier = int(carrier_raw) if carrier_raw and carrier_raw.isdigit() else (1 if operstate == "UP" else 0)
        speed_raw = _read_text(sys_net / "speed")
        speed_mbps: int | None = None
        if speed_raw:
            try:
                sp = int(speed_raw)
                if sp > 0:
                    speed_mbps = sp
            except ValueError:
                pass

        ipv4: list[str] = []
        ipv6: list[str] = []
        for ai in entry.get("addr_info") or []:
            if not isinstance(ai, dict):
                continue
            fam = ai.get("family")
            local = str(ai.get("local") or "")
            plen = ai.get("prefixlen")
            scope = str(ai.get("scope") or "")
            if not local or scope == "link" or local.startswith("fe80:"):
                continue
            cidr = f"{local}/{plen}" if plen is not None else local
            if fam == "inet" or ("." in local and ":" not in local):
                ipv4.append(cidr)
            elif fam == "inet6" or ":" in local:
                ipv6.append(cidr)

        is_active = operstate == "UP" or (carrier == 1 and bool(ipv4 or ipv6))
        if not is_active:
            continue
        physical_map[ifname] = InterfaceInfo(
            ifname=ifname,
            ifindex=ifindex,
            kind=_iface_kind(root, ifname),
            operstate=operstate,
            carrier=carrier,
            ipv4=tuple(ipv4),
            ipv6=tuple(ipv6),
            speed_mbps=speed_mbps,
        )

    def _pick_default_phys(routes: list[Any]) -> tuple[InterfaceInfo | None, dict[str, str]]:
        gws: dict[str, str] = {}
        cands: list[tuple[int, int, InterfaceInfo]] = []
        for rt in routes:
            if not isinstance(rt, dict):
                continue
            dev = str(rt.get("dev") or "")
            gw = str(rt.get("gateway") or "")
            if dev and gw and dev not in gws:
                gws[dev] = gw
            if dev in physical_map:
                metric = int(rt.get("metric") or 0)
                info = physical_map[dev]
                cands.append((metric, info.ifindex, info))
        cands.sort(key=lambda t: (t[0], t[1]))
        return (cands[0][2] if cands else None), gws

    prim4, gw_v4 = _pick_default_phys(route4_raw)
    prim6, gw_v6 = _pick_default_phys(route6_raw)

    active_list = tuple(sorted(physical_map.values(), key=lambda i: (i.ifindex, i.ifname)))
    primary = prim4 or prim6
    undetermined = False
    if primary is None:
        if len(active_list) == 1:
            primary = active_list[0]
        elif len(active_list) > 1:
            undetermined = True

    return NetworkTopology(
        physical_active=active_list,
        primary=primary,
        primary_undetermined=undetermined,
        gw_v4=gw_v4,
        gw_v6=gw_v6,
    )


def _read_proc_net_dev(root: Path) -> dict[str, tuple[int, int]] | None:
    raw = _read_text(root / "proc" / "net" / "dev")
    if raw is None:
        return None
    out: dict[str, tuple[int, int]] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        iface_part, stats_part = line.split(":", 1)
        iface = iface_part.strip()
        cols = stats_part.split()
        if len(cols) >= 9:
            try:
                out[iface] = (int(cols[0]), int(cols[8]))
            except ValueError:
                continue
    return out


def _boot_id(root: Path) -> str:
    return _read_text(root / "proc" / "sys" / "kernel" / "random" / "boot_id") or "unknown-boot"


def _boottime() -> float:
    override = os.environ.get("MYUBUNTU_DASHBOARD_BOOTTIME")
    if override:
        return float(override)
    clk = getattr(time, "CLOCK_BOOTTIME", time.CLOCK_MONOTONIC)
    return time.clock_gettime(clk)


def _now_epoch() -> float:
    override = os.environ.get("MYUBUNTU_DASHBOARD_NOW")
    if override:
        return float(override)
    return time.time()


def _split_nmcli_terse(line: str) -> list[str]:
    """Split an nmcli -t line on unescaped colons and unescape \\: / \\\\."""
    fields: list[str] = []
    cur: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            cur.append(line[i + 1])
            i += 2
            continue
        if ch == ":":
            fields.append("".join(cur))
            cur.clear()
            i += 1
            continue
        cur.append(ch)
        i += 1
    fields.append("".join(cur))
    return fields


def _query_wifi_details(ifname: str) -> dict[str, str]:
    info: dict[str, str] = {}
    iw_out = _run_text_cmd(["iw", "dev", ifname, "link"], "MYUBUNTU_DASHBOARD_IW_LINK", timeout=0.45)
    if iw_out and "Not connected" not in iw_out:
        m = _WIFI_SSID_RE.search(iw_out)
        if m:
            info["ssid"] = clean_text(m.group(1))
        m = _WIFI_SIGNAL_RE.search(iw_out)
        if m:
            info["signal"] = f"{m.group(1)} dBm"
        m = _WIFI_BITRATE_RE.search(iw_out)
        if m:
            info["rate"] = clean_text(m.group(1))
        m = _WIFI_FREQ_RE.search(iw_out)
        if m:
            freq = int(m.group(1))
            band = "6 GHz" if freq >= 5925 else ("5 GHz" if freq >= 4900 else "2.4 GHz")
            info["freq"] = f"{freq} MHz ({band})"

    nm_out = _run_text_cmd(
        ["nmcli", "-t", "-f", "IN-USE,DEVICE,SSID,SIGNAL,RATE,FREQ,SECURITY", "dev", "wifi", "list", "--rescan", "no"],
        "MYUBUNTU_DASHBOARD_NMCLI_WIFI",
        timeout=0.5,
    )
    if nm_out:
        for line in nm_out.splitlines():
            parts = _split_nmcli_terse(line)
            if len(parts) < 7 or parts[0] != "*":
                continue
            if parts[1] and parts[1] != ifname:
                continue
            if "ssid" not in info and parts[2]:
                info["ssid"] = clean_text(parts[2])
            if "signal" not in info and parts[3]:
                info["signal"] = f"{parts[3]}%"
            if "rate" not in info and parts[4]:
                info["rate"] = clean_text(parts[4])
            if "freq" not in info and parts[5]:
                info["freq"] = clean_text(parts[5])
            if parts[6]:
                info["security"] = clean_text(parts[6])
            break
    return info


def cmd_traffic() -> int:
    root = fs_root()
    topo = _discover_topology()

    try:
        rdir = runtime_dir()
    except RuntimeDirError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    cache_path = rdir / "traffic.json"
    if topo.primary is None:
        with locked_file("traffic", blocking=True):
            try:
                cache_path.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        if topo.primary_undetermined:
            print("Primary interface undetermined")
            print("Multiple active physical interfaces without a physical default route")
        else:
            print("Offline")
            print("No active physical network interface")
        print("@trace rx")
        print("@trace tx")
        return 0

    iface = topo.primary
    boot = _boot_id(root)
    rx_ring: list[tuple[float, float]] = []
    tx_ring: list[tuple[float, float]] = []
    baseline_only = False
    rx_bytes = 0
    tx_bytes = 0

    with locked_file("traffic", blocking=True):
        now_boot = _boottime()
        now_ts = _now_epoch()
        counters = _read_proc_net_dev(root)
        if counters is None:
            print("Cannot read /proc/net/dev", file=sys.stderr)
            return 1
        if iface.ifname not in counters:
            print(f"Interface {iface.ifname} missing from /proc/net/dev", file=sys.stderr)
            return 1
        rx_bytes, tx_bytes = counters[iface.ifname]

        prev = read_json_safe(cache_path)
        same_iface = (
            isinstance(prev, dict)
            and prev.get("boot_id") == boot
            and prev.get("iface") == iface.ifname
            and int(prev.get("ifindex", -1)) == iface.ifindex
        )
        if same_iface:
            prev_boot = float(prev.get("mono_boot", 0.0))
            prev_rx = int(prev.get("rx_bytes", 0))
            prev_tx = int(prev.get("tx_bytes", 0))
            dt = now_boot - prev_boot
            rx_ring = [(float(t), float(v)) for t, v in prev.get("rx_ring", []) if isinstance(t, (int, float)) and isinstance(v, (int, float))]
            tx_ring = [(float(t), float(v)) for t, v in prev.get("tx_ring", []) if isinstance(t, (int, float)) and isinstance(v, (int, float))]

            if 0.0 <= dt < 0.25:
                cutoff = now_ts - 65.0
                rx_ring = [(t, v) for t, v in rx_ring if cutoff <= t <= now_ts]
                tx_ring = [(t, v) for t, v in tx_ring if cutoff <= t <= now_ts]
            elif 0.25 <= dt <= 15.0 and rx_bytes >= prev_rx and tx_bytes >= prev_tx:
                rx_rate = (rx_bytes - prev_rx) / dt
                tx_rate = (tx_bytes - prev_tx) / dt
                cutoff = now_ts - 65.0
                # Trim timestamps >= now_ts to handle minor NTP backward clock steps cleanly.
                rx_ring = [(t, v) for t, v in rx_ring if cutoff <= t < now_ts]
                tx_ring = [(t, v) for t, v in tx_ring if cutoff <= t < now_ts]
                rx_ring.append((now_ts, rx_rate))
                tx_ring.append((now_ts, tx_rate))
                atomic_write_json(
                    cache_path,
                    {
                        "boot_id": boot,
                        "iface": iface.ifname,
                        "ifindex": iface.ifindex,
                        "mono_boot": now_boot,
                        "rx_bytes": rx_bytes,
                        "tx_bytes": tx_bytes,
                        "rx_ring": [[round(t, 2), round(v, 2)] for t, v in rx_ring[-120:]],
                        "tx_ring": [[round(t, 2), round(v, 2)] for t, v in tx_ring[-120:]],
                    },
                )
            else:
                # Counter reset, clock jump, or long gap (>15s): clear ring & start fresh baseline
                # so the recovery frame does not report a stale historical point as live rate.
                baseline_only = True
                rx_ring = []
                tx_ring = []
                atomic_write_json(
                    cache_path,
                    {
                        "boot_id": boot,
                        "iface": iface.ifname,
                        "ifindex": iface.ifindex,
                        "mono_boot": now_boot,
                        "rx_bytes": rx_bytes,
                        "tx_bytes": tx_bytes,
                        "rx_ring": [],
                        "tx_ring": [],
                    },
                )
        else:
            baseline_only = True
            atomic_write_json(
                cache_path,
                {
                    "boot_id": boot,
                    "iface": iface.ifname,
                    "ifindex": iface.ifindex,
                    "mono_boot": now_boot,
                    "rx_bytes": rx_bytes,
                    "tx_bytes": tx_bytes,
                    "rx_ring": [],
                    "tx_ring": [],
                },
            )

    kind_label = "Wi-Fi" if iface.kind == "wifi" else ("Ethernet" if iface.kind == "ethernet" else "Physical")
    print(f"{iface.ifname} ({kind_label})")
    if baseline_only and not rx_ring:
        print("Sampling baseline...")

    rx_tokens = " ".join(f"{t:.2f}:{v:.2f}" for t, v in rx_ring)
    tx_tokens = " ".join(f"{t:.2f}:{v:.2f}" for t, v in tx_ring)
    print(f"@trace rx {rx_tokens}".rstrip())
    print(f"@trace tx {tx_tokens}".rstrip())
    if iface.ipv4:
        emit_field("ipv4", "IPv4 Address", iface.ipv4[0], iface.ipv4[0].split("/")[0])
    elif iface.ipv6:
        emit_field("ipv6", "IPv6 Address", iface.ipv6[0], iface.ipv6[0].split("/")[0])
    emit_field("total-rx", "Total Received", f"{format_iec(float(rx_bytes))} (interface counter)")
    emit_field("total-tx", "Total Sent", f"{format_iec(float(tx_bytes))} (interface counter)")
    return 0


def _dns_copy_target(raw_server: str) -> str:
    return raw_server.split("#", 1)[0].split("%", 1)[0].strip()


def _query_dns_by_link(root: Path) -> tuple[dict[str, list[str]], bool]:
    res_out = _run_text_cmd(["resolvectl", "dns"], "MYUBUNTU_DASHBOARD_RESOLVECTL_DNS", timeout=0.5)
    by_link: dict[str, list[str]] = {}
    if res_out:
        link_re = re.compile(r"^Link\s+\d+\s+\(([^)]+)\):\s*(.*)$")
        global_re = re.compile(r"^Global:\s*(.*)$")
        for line in res_out.splitlines():
            s = line.strip()
            m = link_re.match(s)
            if m:
                ifname = m.group(1).strip()
                servers = [tok for tok in m.group(2).split() if tok]
                if servers:
                    by_link[ifname] = servers
                continue
            mg = global_re.match(s)
            if mg:
                servers = [tok for tok in mg.group(1).split() if tok]
                if servers:
                    by_link["Global"] = servers
        if by_link:
            return by_link, False

    resolv = _read_text(root / "etc" / "resolv.conf") or ""
    fallback: list[str] = []
    for line in resolv.splitlines():
        s = line.strip()
        if s.startswith("nameserver "):
            parts = s.split()
            if len(parts) >= 2:
                fallback.append(parts[1])
    if fallback:
        return {"system": fallback}, True
    return {}, True


def _emit_dns_fields(dns_map: dict[str, list[str]], dns_is_fallback: bool, primary_ifname: str = "") -> None:
    if not dns_map:
        return
    used_ids: set[str] = set()

    def _unique_id(base: str) -> str:
        cand = base
        n = 2
        while cand in used_ids:
            cand = f"{base}-{n}"
            n += 1
        used_ids.add(cand)
        return cand

    if dns_is_fallback:
        servers = dns_map.get("system", [])
        for idx, srv in enumerate(servers):
            lbl = "System DNS (Fallback)" if len(servers) == 1 else f"System DNS {idx + 1} (Fallback)"
            emit_field(_unique_id(f"dns-system-{idx}"), lbl, srv, _dns_copy_target(srv))
        return

    ordered_links = sorted(
        dns_map.keys(),
        key=lambda nm: (
            0
            if nm.lower() == "mihomo"
            else (
                1
                if nm.startswith("tailscale")
                else (2 if primary_ifname and nm == primary_ifname else (3 if nm != "Global" else 4))
            ),
            nm,
        ),
    )
    for link_name in ordered_links:
        servers = dns_map[link_name]
        safe_link = re.sub(r"[^A-Za-z0-9._-]", "_", link_name).strip("_") or "link"
        for idx, srv in enumerate(servers):
            lbl = f"DNS ({link_name})" if len(servers) == 1 else f"DNS ({link_name} #{idx + 1})"
            emit_field(_unique_id(f"dns-{safe_link}-{idx}"), lbl, srv, _dns_copy_target(srv))


def cmd_links() -> int:
    root = fs_root()
    topo = _discover_topology()
    if not topo.physical_active:
        print("Offline")
        print("No active physical network interface")
        emit_tag("Offline", "dim")
        return 0

    dns_map, dns_is_fallback = _query_dns_by_link(root)

    # Never pretend the first active NIC is the primary uplink when no physical default route exists.
    if topo.primary is None:
        print(f"{len(topo.physical_active)} active links")
        print("Primary uplink undetermined (no physical default route)")
        emit_tag("Primary Undetermined", "warning")
        if dns_map:
            emit_tag("System DNS Fallback" if dns_is_fallback else "Split DNS", "warning" if dns_is_fallback else "accent")
        for idx, iface in enumerate(topo.physical_active):
            prefix = f"link-{idx}"
            kind_txt = "Wi-Fi" if iface.kind == "wifi" else ("Ethernet" if iface.kind == "ethernet" else "Physical")
            emit_field(f"{prefix}-iface", f"Active Interface {idx + 1}", f"{iface.ifname} ({kind_txt})")
            for a_idx, addr in enumerate(iface.ipv4):
                lbl = f"IPv4 ({iface.ifname})" if len(iface.ipv4) == 1 else f"IPv4 #{a_idx + 1} ({iface.ifname})"
                emit_field(f"{prefix}-ipv4-{a_idx}", lbl, addr, addr.split("/")[0])
            gw4 = topo.gw_v4.get(iface.ifname)
            if gw4:
                emit_field(f"{prefix}-gw4", f"IPv4 Gateway ({iface.ifname})", gw4, gw4)
            for a_idx, addr in enumerate(iface.ipv6):
                lbl = f"IPv6 ({iface.ifname})" if len(iface.ipv6) == 1 else f"IPv6 #{a_idx + 1} ({iface.ifname})"
                emit_field(f"{prefix}-ipv6-{a_idx}", lbl, addr, addr.split("/")[0])
            gw6 = topo.gw_v6.get(iface.ifname)
            if gw6:
                emit_field(f"{prefix}-gw6", f"IPv6 Gateway ({iface.ifname})", gw6, gw6)
        _emit_dns_fields(dns_map, dns_is_fallback)
        return 0

    primary = topo.primary
    if primary.kind == "wifi":
        w = _query_wifi_details(primary.ifname)
        kind_txt = "Wi-Fi"
        sig = f" ({w['signal']})" if w.get("signal") else " (Wi-Fi)"
        headline = f"{primary.ifname}{sig}"
    else:
        w = {}
        kind_txt = "Ethernet" if primary.kind == "ethernet" else "Physical"
        spd = f" ({primary.speed_mbps} Mb/s)" if primary.speed_mbps else f" ({kind_txt})"
        headline = f"{primary.ifname}{spd}"

    print(headline)
    emit_tag(kind_txt, "success")
    if dns_map:
        emit_tag("System DNS Fallback" if dns_is_fallback else "Split DNS", "warning" if dns_is_fallback else "accent")

    emit_field("iface", "Interface", primary.ifname)
    type_val = f"Ethernet ({primary.speed_mbps} Mb/s)" if (primary.kind == "ethernet" and primary.speed_mbps) else kind_txt
    emit_field("link-type", "Link Type", type_val)
    if primary.kind == "wifi":
        if w.get("ssid"):
            emit_field("ssid", "SSID", w["ssid"])
        if w.get("signal"):
            emit_field("signal", "Signal", w["signal"])
        if w.get("rate"):
            emit_field("rate", "Link Rate", w["rate"])
        if w.get("freq"):
            emit_field("freq", "Frequency", w["freq"])
        if w.get("security"):
            emit_field("security", "Security", w["security"])

    for idx, addr in enumerate(primary.ipv4):
        fid = "ipv4" if idx == 0 else f"ipv4-{idx + 1}"
        lbl = "IPv4 Address" if len(primary.ipv4) == 1 else f"IPv4 Address {idx + 1}"
        emit_field(fid, lbl, addr, addr.split("/")[0])
    gw4 = topo.gw_v4.get(primary.ifname)
    if gw4:
        emit_field("gw-v4", "IPv4 Gateway", gw4, gw4)

    for idx, addr in enumerate(primary.ipv6):
        fid = "ipv6" if idx == 0 else f"ipv6-{idx + 1}"
        lbl = "IPv6 Address" if len(primary.ipv6) == 1 else f"IPv6 Address {idx + 1}"
        emit_field(fid, lbl, addr, addr.split("/")[0])
    gw6 = topo.gw_v6.get(primary.ifname)
    if gw6:
        emit_field("gw-v6", "IPv6 Gateway", gw6, gw6)

    _emit_dns_fields(dns_map, dns_is_fallback, primary_ifname=primary.ifname)
    return 0


def _unix_http_get(sock_path: Path, path: str, *, deadline: float) -> tuple[int, bytes] | None:
    remaining = deadline - time.monotonic()
    if remaining <= 0.05:
        return None
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(min(remaining, 0.8))
    try:
        s.connect(str(sock_path))
        # Verify peer UID via SO_PEERCRED (current user or root sidecar)
        if hasattr(socket, "SO_PEERCRED"):
            cred = s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            _pid, peer_uid, _gid = struct.unpack("3i", cred)
            if peer_uid not in (0, os.getuid()):
                return None
        req = f"GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n".encode("ascii")
        s.sendall(req)
        chunks: list[bytes] = []
        total = 0
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0.0:
                return None
            s.settimeout(min(rem, 0.8))
            data = s.recv(65536)
            if not data:
                break
            total += len(data)
            if total > 4 * 1024 * 1024:
                return None
            chunks.append(data)
    except OSError:
        return None
    finally:
        s.close()

    raw = b"".join(chunks)
    sep = raw.find(b"\r\n\r\n")
    if sep == -1:
        return None
    head, body = raw[:sep].decode("latin-1", errors="replace"), raw[sep + 4 :]
    lines = head.splitlines()
    if not lines:
        return None
    parts = lines[0].split()
    if len(parts) < 2 or not parts[1].isdigit():
        return None
    status = int(parts[1])
    if 300 <= status < 400:
        return None
    is_chunked = False
    content_length: int | None = None
    for ln in lines[1:]:
        if ":" not in ln:
            continue
        hk, hv = ln.split(":", 1)
        hkl = hk.strip().lower()
        hvl = hv.strip().lower()
        if hkl == "transfer-encoding" and "chunked" in hvl:
            is_chunked = True
        elif hkl == "content-length":
            if hvl.isdigit():
                content_length = int(hvl)
            else:
                return None

    if is_chunked:
        decoded = _decode_chunked(body)
        if decoded is None:
            return None
        body = decoded
    elif content_length is not None:
        if len(body) < content_length:
            return None
        body = body[:content_length]
    return status, body


def _decode_chunked(data: bytes) -> bytes | None:
    out = bytearray()
    pos = 0
    n = len(data)
    while pos < n:
        nl = data.find(b"\r\n", pos)
        if nl == -1:
            return None
        size_hex = data[pos:nl].split(b";", 1)[0].strip()
        if not size_hex or any(b not in b"0123456789abcdefABCDEF" for b in size_hex):
            return None
        size = int(size_hex, 16)
        if size < 0:
            return None
        pos = nl + 2
        if size == 0:
            # Verify terminating empty line / trailers end with CRLF.
            if pos == n:
                return None
            if data[pos : pos + 2] == b"\r\n":
                return bytes(out)
            if b"\r\n\r\n" in data[pos:]:
                return bytes(out)
            return None
        if pos + size + 2 > n:
            return None
        if data[pos + size : pos + size + 2] != b"\r\n":
            return None
        out.extend(data[pos : pos + size])
        pos += size + 2
    return None


def _discover_mihomo_sockets() -> list[Path]:
    override = os.environ.get("MYUBUNTU_DASHBOARD_MIHOMO_SOCK")
    if override:
        candidates = [Path(p) for p in override.split(":") if p]
    else:
        candidates = [Path(p) for p in glob.glob("/tmp/mihomo-party-*-*.sock")]

    uid = os.getuid()
    valid: list[tuple[float, Path]] = []
    for p in candidates:
        try:
            st = os.lstat(p)
        except OSError:
            continue
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISSOCK(st.st_mode):
            continue
        if st.st_uid not in (0, uid):
            continue
        valid.append((st.st_mtime, p))
    valid.sort(key=lambda item: item[0], reverse=True)
    return [p for _mtime, p in valid]


def cmd_mihomo() -> int:
    """Compact read-only Mihomo core/TUN status (proxy node selection stays in Mihomo Party)."""
    deadline = time.monotonic() + 2.0
    sockets = _discover_mihomo_sockets()
    if not sockets:
        print("Not running")
        print("No active Mihomo Party control socket found")
        emit_tag("Stopped", "dim")
        return 0

    live_sock: Path | None = None
    version_data: dict[str, Any] | None = None
    auth_denied = False

    for sock_path in sockets:
        if time.monotonic() >= deadline:
            break
        resp = _unix_http_get(sock_path, "/version", deadline=deadline)
        if resp is None:
            continue
        status, body = resp
        if status in (401, 403):
            auth_denied = True
            live_sock = sock_path
            break
        if status == 200:
            try:
                parsed_ver = json.loads(body.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if not isinstance(parsed_ver, dict):
                continue
            version_data = parsed_ver
            live_sock = sock_path
            break

    if live_sock is None:
        print("Not running")
        print("Mihomo Party sockets found, but daemon is not responding")
        emit_tag("Unresponsive", "warning")
        return 0

    if auth_denied:
        print("Auth required")
        print("Mihomo controller rejected unauthenticated read request")
        emit_tag("Auth Required", "warning")
        return 0

    ver_str = clean_text(str((version_data or {}).get("version") or "unknown"))
    cfg_resp = _unix_http_get(live_sock, "/configs", deadline=deadline)
    conn_resp = _unix_http_get(live_sock, "/connections", deadline=deadline)

    mode = "Unknown"
    cfg_ok = False
    tun_on: bool | None = None
    tun_dev = ""
    tun_stack = ""
    partial_errors: list[str] = []

    if cfg_resp and cfg_resp[0] == 200:
        try:
            cfg = json.loads(cfg_resp[1].decode("utf-8", errors="replace"))
            if not isinstance(cfg, dict):
                raise ValueError("non-object config JSON")
            cfg_ok = True
            mode = clean_text(str(cfg.get("mode") or "unknown")).capitalize()
            tun = cfg.get("tun")
            if isinstance(tun, dict):
                raw_enable = tun.get("enable")
                if isinstance(raw_enable, bool):
                    tun_on = raw_enable
                tun_dev = clean_text(str(tun.get("device") or ""))
                tun_stack = clean_text(str(tun.get("stack") or ""))
        except ValueError:
            partial_errors.append("/configs")
    elif cfg_resp and cfg_resp[0] in (401, 403):
        partial_errors.append("/configs (auth)")
    else:
        partial_errors.append("/configs")

    conn_count: int | None = None
    up_total: int | None = None
    down_total: int | None = None
    if conn_resp and conn_resp[0] == 200:
        try:
            cdata = json.loads(conn_resp[1].decode("utf-8", errors="replace"))
            if not isinstance(cdata, dict):
                raise ValueError("non-object connections JSON")
            conns = cdata.get("connections")
            conn_count = len(conns) if isinstance(conns, list) else 0
            if isinstance(cdata.get("uploadTotal"), (int, float)) and not isinstance(cdata.get("uploadTotal"), bool):
                up_total = int(cdata["uploadTotal"])
            if isinstance(cdata.get("downloadTotal"), (int, float)) and not isinstance(cdata.get("downloadTotal"), bool):
                down_total = int(cdata["downloadTotal"])
        except ValueError:
            partial_errors.append("/connections")
    elif conn_resp and conn_resp[0] in (401, 403):
        partial_errors.append("/connections (auth)")
    else:
        partial_errors.append("/connections")

    tun_head = "TUN On" if tun_on is True else ("TUN Off" if tun_on is False else "TUN Unknown")
    print(f"{mode} ({tun_head})")
    if tun_on is True:
        emit_tag("TUN On", "success")
    elif tun_on is False:
        emit_tag("TUN Off", "dim")
    elif cfg_ok:
        emit_tag("TUN Unknown", "warning")
    else:
        emit_tag("Config Unavailable", "warning")
    if partial_errors:
        emit_tag("Partial Data", "warning")

    emit_field("mode", "Mode", mode)
    emit_field("tun-state", "TUN", "Enabled" if tun_on is True else ("Disabled" if tun_on is False else "Unknown"))
    emit_field("core-version", "Core Version", ver_str)
    if tun_dev:
        emit_field("tun-device", "TUN Device", tun_dev)
    if tun_stack:
        emit_field("tun-stack", "TUN Stack", tun_stack)
    if conn_count is not None:
        emit_field("active-conns", "Active Connections", str(conn_count))
    if down_total is not None:
        emit_field("down-total", "Downloaded", format_iec(float(down_total)))
    if up_total is not None:
        emit_field("up-total", "Uploaded", format_iec(float(up_total)))
    if partial_errors:
        emit_field("partial", "Unavailable Endpoints", ", ".join(partial_errors))
    return 0


def cmd_tailnet() -> int:
    """Compact Tailscale mesh summary (per-device status is shown on the Devices page)."""
    snap = query_tailscale(timeout=0.75)
    if not snap.ok:
        print(snap.error or "Tailscale unavailable", file=sys.stderr)
        return 1

    online_count = sum(1 for p in snap.peers if p.online)
    total_peers = len(snap.peers)
    direct_count = sum(1 for p in snap.peers if p.online and p.direct)
    derp_active_count = sum(1 for p in snap.peers if p.online and p.active and not p.direct and p.relay)

    if snap.backend_state != "Running":
        print(snap.backend_state)
        print("Tailscale mesh is not running")
        emit_tag(snap.backend_state, "warning")
        return 0

    print(f"{online_count}/{total_peers} peers online")
    emit_tag("Running", "success")
    self_ip = snap.self_node.tailscale_ip if (snap.self_node and snap.self_node.tailscale_ip) else ""
    self_relay = snap.self_node.relay.upper() if (snap.self_node and snap.self_node.relay) else "Unknown"
    active_exit = next((p.tail_name for p in snap.peers if p.exit_node), "")
    if active_exit or snap.exit_node_active:
        emit_tag("Exit Active", "accent")

    emit_field("self-ip", "Tailscale IP", self_ip or "Unknown", self_ip)
    emit_field("preferred-derp", "Preferred DERP", self_relay)
    emit_field("direct-peers", "Direct Peers", str(direct_count))
    emit_field("relayed-peers", "Active Relayed", str(derp_active_count))
    emit_field("exit-node", "Exit Node", active_exit if active_exit else ("Active" if snap.exit_node_active else "Off"))
    return 0
