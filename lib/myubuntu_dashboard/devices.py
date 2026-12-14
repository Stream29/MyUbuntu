"""Multi-device fleet status, Kodex environment, and two-tier resource collectors."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any

from .common import (
    DeviceSpec,
    RuntimeDirError,
    TailscaleSnapshot,
    atomic_write_json,
    clean_text,
    emit_field,
    emit_row,
    emit_tag,
    format_age,
    format_iec,
    format_uptime,
    fs_root,
    load_manifest,
    locked_file,
    query_tailscale,
    read_json_safe,
    runtime_dir,
)

_KODEX_FRESH_SEC = 30.0
_KODEX_STALE_SEC = 90.0
_KODEX_FAIL_COOLDOWN_SEC = 15.0
_RESOURCE_STALE_SEC = 300.0
_RESOURCE_EXPIRE_SEC = 86400.0

_SSH_BASE_OPTS = (
    "-nT",
    "-o",
    "BatchMode=yes",
    "-o",
    "StrictHostKeyChecking=yes",
    "-o",
    "ConnectTimeout=4",
    "-o",
    "ConnectionAttempts=1",
    "-o",
    "ClearAllForwardings=yes",
    "-o",
    "UpdateHostKeys=no",
)

_LINUX_PROBE_CMD = (
    "LC_ALL=C sh -c '"
    "echo ===LOAD===; cat /proc/loadavg 2>/dev/null; "
    "echo ===UPTIME===; cat /proc/uptime 2>/dev/null; "
    "echo ===MEM===; cat /proc/meminfo 2>/dev/null; "
    "echo ===DISK===; df -Pk / 2>/dev/null; "
    "echo ===BAT===; "
    "for b in /sys/class/power_supply/BAT*; do "
    "[ -d \"$b\" ] || continue; "
    "printf \"%s|%s|%s\\n\" \"$(basename \"$b\")\" \"$(cat \"$b/capacity\" 2>/dev/null)\" \"$(cat \"$b/status\" 2>/dev/null)\"; "
    "done; "
    "echo ===TEMP===; "
    "for z in /sys/class/thermal/thermal_zone*; do "
    "[ -d \"$z\" ] || continue; "
    "printf \"%s|%s\\n\" \"$(cat \"$z/type\" 2>/dev/null)\" \"$(cat \"$z/temp\" 2>/dev/null)\"; "
    "done; true'"
)

_MACOS_PROBE_CMD = (
    "LC_ALL=C sh -c '"
    "echo ===MEMSIZE===; sysctl -n hw.memsize 2>/dev/null; "
    "echo ===LOAD===; sysctl -n vm.loadavg 2>/dev/null; "
    "echo ===BOOT===; sysctl -n kern.boottime 2>/dev/null; "
    "echo ===NOW===; date +%s; "
    "echo ===VMSTAT===; vm_stat 2>/dev/null; "
    "echo ===DISK===; df -Pk / /System/Volumes/Data 2>/dev/null; "
    "echo ===BAT===; pmset -g batt 2>/dev/null; true'"
)

_ANDROID_PROBE_CMD = (
    "sh -c '"
    "echo ===LOAD===; cat /proc/loadavg 2>/dev/null; "
    "echo ===UPTIME===; cat /proc/uptime 2>/dev/null; "
    "echo ===MEM===; cat /proc/meminfo 2>/dev/null; "
    "echo ===DISK===; df -Pk /data 2>/dev/null || df -k /data 2>/dev/null; "
    "echo ===BAT===; cat /sys/class/power_supply/battery/uevent 2>/dev/null; "
    "echo ===DUMPSYS===; dumpsys battery 2>/dev/null; true'"
)

_WINDOWS_PS_SCRIPT = (
    "$ErrorActionPreference='SilentlyContinue';"
    "$os=Get-CimInstance Win32_OperatingSystem;"
    "$cpu=(Get-CimInstance Win32_Processor | Measure-Object -Property LoadPercentage -Average).Average;"
    "$disks=@(Get-CimInstance Win32_LogicalDisk -Filter \"DriveType=3\" | ForEach-Object {"
    "@{mount=$_.DeviceID;total=[int64]$_.Size;free=[int64]$_.FreeSpace}"
    "});"
    "$up=$null; if($os -and $os.LastBootUpTime){$up=[int64]((Get-Date)-$os.LastBootUpTime).TotalSeconds};"
    "$obj=@{cpu=$cpu;mem_total_kb=if($os){[int64]$os.TotalVisibleMemorySize}else{$null};"
    "mem_free_kb=if($os){[int64]$os.FreePhysicalMemory}else{$null};uptime_s=$up;disks=$disks};"
    "$obj | ConvertTo-Json -Compress -Depth 4"
)
_WINDOWS_PS_ENCODED = base64.b64encode(_WINDOWS_PS_SCRIPT.encode("utf-16le")).decode("ascii")


def _now_epoch() -> float:
    override = os.environ.get("MYUBUNTU_DASHBOARD_NOW")
    if override:
        return float(override)
    return time.time()


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _parse_virsh_list(raw: str) -> dict[str, str]:
    states: dict[str, str] = {}
    in_body = False
    for line in raw.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("---"):
            in_body = True
            continue
        if not in_body:
            continue
        # Format: "<id or ->   <name>   <state words>"
        m = re.match(r"^\s*(?:-|\d+)\s+(\S+)\s+(.+?)\s*$", line)
        if m:
            states[m.group(1)] = clean_text(m.group(2)).lower()
    return states


def query_virsh_states(*, timeout: float = 0.65) -> tuple[bool, dict[str, str], str]:
    override = os.environ.get("MYUBUNTU_DASHBOARD_VIRSH_OUTPUT")
    if override is not None:
        p = Path(override)
        raw = p.read_text(encoding="utf-8") if p.is_file() else override
        return True, _parse_virsh_list(raw), ""

    virsh_bin = os.environ.get("MYUBUNTU_DASHBOARD_VIRSH_BIN", "virsh")
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        r = subprocess.run(
            [virsh_bin, "-r", "-c", "qemu:///system", "list", "--all"],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return False, {}, "virsh not installed"
    except subprocess.TimeoutExpired:
        return False, {}, "virsh timed out"
    if r.returncode != 0:
        return False, {}, "libvirt unavailable"
    return True, _parse_virsh_list(r.stdout), ""


def _query_domstate(domain: str, *, timeout: float = 0.8) -> str | None:
    override = os.environ.get("MYUBUNTU_DASHBOARD_VIRSH_OUTPUT")
    if override is not None:
        p = Path(override)
        raw = p.read_text(encoding="utf-8") if p.is_file() else override
        return _parse_virsh_list(raw).get(domain)

    virsh_bin = os.environ.get("MYUBUNTU_DASHBOARD_VIRSH_BIN", "virsh")
    env = os.environ.copy()
    env["LC_ALL"] = "C"
    try:
        r = subprocess.run(
            [virsh_bin, "-r", "-c", "qemu:///system", "domstate", domain],
            capture_output=True,
            text=True,
            env=env,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    return clean_text(r.stdout).lower() or None


def _refresh_kodex_cache(*, force: bool = False, timeout: float = 2.0) -> tuple[dict[str, str], float | None, str]:
    rdir = runtime_dir()
    cache_path = rdir / "kodex.json"
    now_ts = _now_epoch()
    env_map: dict[str, str] = {}
    sampled_at: float | None = None
    last_error = ""

    with locked_file("kodex", blocking=True):
        cached = read_json_safe(cache_path)
        if isinstance(cached, dict):
            raw_envs = cached.get("envs")
            if isinstance(raw_envs, dict):
                env_map = {str(k): clean_text(str(v)) for k, v in raw_envs.items()}
            if isinstance(cached.get("sampled_at"), (int, float)):
                sampled_at = float(cached["sampled_at"])
            last_error = clean_text(str(cached.get("error") or ""))
            attempted_at = float(cached.get("attempted_at") or 0.0)
        else:
            attempted_at = 0.0

        fresh_ok = (not force) and sampled_at is not None and (now_ts - sampled_at) < _KODEX_FRESH_SEC and not last_error
        in_cooldown = (not force) and bool(last_error) and (now_ts - attempted_at) < _KODEX_FAIL_COOLDOWN_SEC

        if not fresh_ok and not in_cooldown:
            override = os.environ.get("MYUBUNTU_DASHBOARD_KODEX_JSON")
            new_envs: dict[str, str] | None = None
            err = ""
            if override is not None:
                try:
                    p = Path(override)
                    raw_text = p.read_text(encoding="utf-8") if p.is_file() else override
                    arr = json.loads(raw_text)
                    if isinstance(arr, list):
                        new_envs = {
                            clean_text(str(e["env_name"])): clean_text(str(e.get("status") or "unknown")).lower()
                            for e in arr
                            if isinstance(e, dict) and e.get("env_name")
                        }
                    else:
                        err = "Invalid Kodex environment JSON"
                except (OSError, ValueError):
                    err = "Invalid Kodex environment JSON"
            else:
                try:
                    r = subprocess.run(
                        ["kodex", "environment", "list"],
                        capture_output=True,
                        text=True,
                        timeout=timeout,
                        check=False,
                    )
                except FileNotFoundError:
                    err = "kodex CLI not installed"
                except subprocess.TimeoutExpired:
                    err = "kodex environment list timed out"
                else:
                    if r.returncode != 0:
                        err = "kodex CLI returned an error"
                    else:
                        try:
                            arr = json.loads(r.stdout)
                            if isinstance(arr, list):
                                new_envs = {
                                    clean_text(str(e["env_name"])): clean_text(str(e.get("status") or "unknown")).lower()
                                    for e in arr
                                    if isinstance(e, dict) and e.get("env_name")
                                }
                            else:
                                err = "Unexpected kodex response"
                        except ValueError:
                            err = "Invalid kodex JSON"

            if new_envs is not None:
                env_map = new_envs
                sampled_at = now_ts
                last_error = ""
            else:
                last_error = err

            atomic_write_json(
                cache_path,
                {
                    "version": 1,
                    "sampled_at": sampled_at,
                    "attempted_at": now_ts,
                    "error": last_error,
                    "envs": env_map,
                },
            )
    return env_map, sampled_at, last_error


def cmd_kodex() -> int:
    """Compact Kodex daemon summary (updates kodex.json cache every 30s without blocking fleet)."""
    manifest = load_manifest()
    try:
        env_map, sampled_at, last_error = _refresh_kodex_cache(force=False, timeout=2.0)
    except RuntimeDirError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    now_ts = _now_epoch()
    mapped_devs = [d for d in manifest.devices if d.kodex_env]
    if sampled_at is None and last_error:
        print(last_error, file=sys.stderr)
        return 1

    stale = sampled_at is not None and (now_ts - sampled_at) > _KODEX_STALE_SEC
    age_str = format_age(max(0.0, now_ts - sampled_at)) if sampled_at is not None else "never"

    if mapped_devs:
        online_envs = [d.kodex_env for d in mapped_devs if env_map.get(d.kodex_env) == "online"]
        offline_envs = [d.kodex_env for d in mapped_devs if env_map.get(d.kodex_env) not in (None, "online")]
        unreg_envs = [d.kodex_env for d in mapped_devs if env_map.get(d.kodex_env) is None]
        print(f"{len(online_envs)}/{len(mapped_devs)} online")
    else:
        online_envs = sorted(k for k, st in env_map.items() if st == "online")
        offline_envs = sorted(k for k, st in env_map.items() if st != "online")
        unreg_envs = []
        print(f"{len(online_envs)}/{len(env_map)} online")

    if stale:
        emit_tag("Stale", "warning")
    elif last_error:
        emit_tag("Check Failed", "warning")
    else:
        emit_tag("Cached", "success")

    if online_envs:
        emit_field("online-envs", "Online", ", ".join(online_envs))
    if offline_envs:
        emit_field("offline-envs", "Offline", ", ".join(offline_envs))
    if unreg_envs:
        emit_field("unreg-envs", "Unregistered", ", ".join(unreg_envs))
    emit_field("checked", "Last Checked", f"{age_str} (stale)" if stale else age_str)
    if last_error:
        emit_field("last-error", "Last Error", last_error)
    return 0


def cmd_fleet() -> int:
    """Unified per-device dashboard fusing Tailscale, libvirt VM state, cached Kodex, and live/cached resources."""
    manifest = load_manifest()
    try:
        rdir = runtime_dir()
    except RuntimeDirError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    need_virsh = any(d.transport == "qga" for d in manifest.devices)
    ts_snap: TailscaleSnapshot
    virsh_ok = False
    virsh_states: dict[str, str] = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ts = pool.submit(query_tailscale, timeout=0.65)
        f_vm = pool.submit(query_virsh_states, timeout=0.65) if need_virsh else None
        ts_snap = f_ts.result()
        if f_vm is not None:
            virsh_ok, virsh_states, _ = f_vm.result()

    # Read cached Kodex & remote resources instantaneously (<1ms, ZERO SSH / ZERO QGA / ZERO kodex CLI)
    kodex_raw = read_json_safe(rdir / "kodex.json")
    kodex_envs: dict[str, str] = (
        {str(k): clean_text(str(v)) for k, v in kodex_raw.get("envs", {}).items()}
        if isinstance(kodex_raw, dict) and isinstance(kodex_raw.get("envs"), dict)
        else {}
    )
    res_raw = read_json_safe(rdir / "resources.json")
    cached_devs: dict[str, Any] = (
        res_raw.get("devices", {})
        if isinstance(res_raw, dict) and isinstance(res_raw.get("devices"), dict)
        else {}
    )

    now_ts = _now_epoch()
    online_n = 0
    total_n = len(manifest.devices)
    fresh_cache_n = 0
    stale_cache_n = 0
    remote_total = 0
    rows_to_emit: list[
        tuple[str, str, str, str, list[tuple[str, str]], list[tuple[str, str, str, str]]]
    ] = []

    for dev in manifest.devices:
        # 1. Instant local connectivity, tags, and identity fields
        is_offline_or_shut = False
        tags: list[tuple[str, str]] = []
        fields: list[tuple[str, str, str, str]] = []
        plat_label = {"macos": "macOS", "linux": "Linux", "android": "Android", "windows": "Windows"}.get(
            dev.platform, dev.platform.capitalize()
        )

        if dev.transport == "local":
            online_n += 1
            badge, style = "LOCAL", "success"
            if ts_snap.ok and ts_snap.self_node is not None:
                sn = ts_snap.self_node
                if sn.tailscale_ip:
                    fields.append(("ts-ip", "Tailscale IP", sn.tailscale_ip, sn.tailscale_ip))
                fields.append(("platform", "Platform", plat_label, ""))
                if sn.relay:
                    fields.append(("link", "Preferred DERP", sn.relay.upper(), ""))
            else:
                fields.append(("platform", "Platform", plat_label, ""))
        elif dev.transport == "qga":
            peer = ts_snap.peers_by_name.get(dev.tail_name) if (ts_snap.ok and dev.tail_name) else None
            vm_state = virsh_states.get(dev.domain) if virsh_ok else None
            if peer and peer.tailscale_ip:
                fields.append(("ts-ip", "Tailscale IP", peer.tailscale_ip, peer.tailscale_ip))
            fields.append(("platform", "Platform", plat_label, ""))
            fields.append(("vm-domain", "VM Domain", dev.domain, ""))

            if vm_state == "shut off":
                is_offline_or_shut = True
                badge, style = "SHUT OFF", "dim"
                if peer and peer.last_seen_epoch is not None:
                    fields.append(("last-seen", "Last Seen", format_age(max(0.0, now_ts - peer.last_seen_epoch)), ""))
            elif vm_state == "running":
                online_n += 1
                badge, style = "RUNNING", "success"
                if peer:
                    if peer.online:
                        if peer.direct:
                            fields.append(("link", "Link", "Tailscale Direct", ""))
                        elif peer.active and peer.relay:
                            fields.append(("link", "Link", f"Active Relay (DERP {peer.relay.upper()})", ""))
                        else:
                            idle_val = f"Tailscale Idle (Preferred DERP {peer.relay.upper()})" if peer.relay else "Tailscale Idle"
                            fields.append(("link", "Link", idle_val, ""))
                    else:
                        fields.append(("link", "Link", "Tailscale Offline", ""))
            elif vm_state is not None:
                is_offline_or_shut = True
                badge, style = vm_state.upper(), "warning"
            elif virsh_ok:
                is_offline_or_shut = True
                badge, style = "VM MISSING", "warning"
                fields.append(("link", "Link", "Domain not defined in libvirt", ""))
            else:
                badge, style = "VM UNKNOWN", "warning"
                fields.append(("link", "Link", "libvirt unavailable", ""))
        else:
            peer = ts_snap.peers_by_name.get(dev.tail_name) if (ts_snap.ok and dev.tail_name) else None
            if peer and peer.tailscale_ip:
                fields.append(("ts-ip", "Tailscale IP", peer.tailscale_ip, peer.tailscale_ip))
            fields.append(("platform", "Platform", plat_label, ""))

            if not ts_snap.ok:
                badge, style = "UNKNOWN", "warning"
                fields.append(("link", "Link", "Tailscale unavailable", ""))
            elif peer is None:
                badge, style = "UNLISTED", "dim"
                fields.append(("link", "Link", "Not in Tailscale peers", ""))
            else:
                if peer.online:
                    online_n += 1
                    if peer.direct:
                        badge, style = "DIRECT", "success"
                        fields.append(("link", "Link", "Direct", ""))
                    elif peer.active and peer.relay:
                        badge, style = f"DERP {peer.relay.upper()}", "accent"
                        fields.append(("link", "Link", f"Active Relay (DERP {peer.relay.upper()})", ""))
                    else:
                        badge, style = "ONLINE", "success"
                        idle_val = f"Idle (Preferred DERP {peer.relay.upper()})" if peer.relay else "Idle"
                        fields.append(("link", "Link", idle_val, ""))
                else:
                    is_offline_or_shut = True
                    badge, style = "OFFLINE", "dim"
                    last_seen = format_age(max(0.0, now_ts - peer.last_seen_epoch)) if peer.last_seen_epoch is not None else "Unknown"
                    fields.append(("last-seen", "Last Seen", last_seen, ""))
                if peer.exit_node:
                    tags.append(("Active Exit Node", "accent"))
                elif peer.exit_node_option:
                    tags.append(("Exit Capable", "dim"))

        if dev.kodex_env and dev.kodex_env in kodex_envs:
            kst = kodex_envs[dev.kodex_env]
            tags.append((f"Kodex {kst}", "success" if kst == "online" else "dim"))

        # 2. Live local OR cached remote resource metric fields
        if dev.transport == "local":
            m = _sample_local_linux(include_battery=dev.battery)
            fields.extend(_build_metrics_fields(m, include_battery=dev.battery))
        else:
            remote_total += 1
            entry = cached_devs.get(dev.id)
            if isinstance(entry, dict):
                sampled_at = entry.get("sampled_at")
                entry_status = clean_text(str(entry.get("status") or ""))
                raw_err = clean_text(str(entry.get("error") or ""))
                err = raw_err if entry_status not in ("shut_off", "offline", "skipped") else ""
                metrics = entry.get("metrics") if isinstance(entry.get("metrics"), dict) else None
                has_valid_sample = isinstance(sampled_at, (int, float)) and metrics is not None
                age = max(0.0, now_ts - float(sampled_at)) if has_valid_sample else None

                if has_valid_sample and age is not None and age > _RESOURCE_EXPIRE_SEC:
                    stale_cache_n += 1
                    if not is_offline_or_shut:
                        tags.append(("Expired", "warning"))
                        fields.append(("updated", "Metrics", "Expired (>24h), click Refresh", ""))
                        if err:
                            fields.append(("last-error", "Last Error", err, ""))
                elif has_valid_sample and age is not None and metrics is not None:
                    fields.extend(_build_metrics_fields(metrics, include_battery=dev.battery))
                    is_stale = age > _RESOURCE_STALE_SEC or bool(err)
                    if is_stale:
                        stale_cache_n += 1
                        tags.append(("Stale", "warning"))
                        fields.append(("updated", "Updated", f"{format_age(age)} (stale)", ""))
                        if err:
                            fields.append(("last-error", "Last Error", err, ""))
                    else:
                        fresh_cache_n += 1
                        fields.append(("updated", "Updated", format_age(age), ""))
                elif err and not is_offline_or_shut:
                    fields.append(("last-error", "Last Error", err, ""))
                elif not has_valid_sample and not is_offline_or_shut:
                    fields.append(("updated", "Metrics", "Not sampled yet, click Refresh", ""))
            elif not is_offline_or_shut:
                fields.append(("updated", "Metrics", "Not sampled yet, click Refresh", ""))

        rows_to_emit.append((dev.label, badge, style, f"dev-{dev.id}", tags, fields))

    print(f"{online_n}/{total_n} online")
    if not manifest.configured:
        hint = manifest.error or f"Create {manifest.config_path} (chmod 0600)"
        print(f"Manifest not configured ({hint})")
    elif not ts_snap.ok:
        print(f"Tailscale unavailable ({ts_snap.error})")
    elif remote_total == 0:
        print("Local host live")
    else:
        if fresh_cache_n or stale_cache_n:
            stale_txt = f", {stale_cache_n} stale" if stale_cache_n else ""
            print(f"Tailscale {ts_snap.backend_state} ({fresh_cache_n}/{remote_total} remote metrics fresh{stale_txt})")
        else:
            print(f"Tailscale {ts_snap.backend_state} (click Refresh to probe online hosts)")

    for title, badge, style, rid, tags, fields in rows_to_emit:
        emit_row(title, "", badge, style, rid, fields=fields, tags=tags)

    if not manifest.configured:
        emit_row(
            "Fleet manifest not configured",
            f"Place private device list in {manifest.config_path} (mode 0600)",
            "SETUP",
            "warning",
            "dev-unconfigured",
        )
    return 0


def _split_sections(raw: str) -> dict[str, str]:
    sections: dict[str, list[str]] = {}
    cur: str | None = None
    for line in raw.splitlines():
        s = line.strip()
        if s.startswith("===") and s.endswith("===") and len(s) > 6:
            cur = s[3:-3].strip().upper()
            sections.setdefault(cur, [])
        elif cur is not None:
            sections[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


def _parse_meminfo(raw: str) -> tuple[int | None, int | None]:
    vals: dict[str, int] = {}
    for line in raw.splitlines():
        if ":" not in line:
            continue
        k, rest = line.split(":", 1)
        toks = rest.split()
        if toks and toks[0].isdigit():
            vals[k.strip()] = int(toks[0]) * 1024
    total = vals.get("MemTotal")
    if total is None or total <= 0:
        return None, None
    avail = vals.get("MemAvailable")
    if avail is None:
        free = vals.get("MemFree", 0)
        buf = vals.get("Buffers", 0)
        cached = vals.get("Cached", 0)
        avail = free + buf + cached
    used = max(0, total - avail)
    return used, total


def _parse_df_pk(raw: str, prefer_mounts: tuple[str, ...]) -> tuple[str, int, int] | None:
    entries: list[tuple[str, str, int, int]] = []
    seen_devs: set[str] = set()
    pending_dev: str | None = None
    for line in raw.splitlines():
        parts = line.split()
        if not parts or parts[0].lower() == "filesystem":
            pending_dev = None
            continue
        if len(parts) == 1:
            pending_dev = parts[0]
            continue
        if len(parts) == 5 and pending_dev is not None:
            parts = [pending_dev, *parts]
            pending_dev = None
        else:
            pending_dev = None
        if len(parts) < 6:
            continue
        try:
            total_kb = int(parts[1])
            avail_kb = int(parts[3])
        except ValueError:
            continue
        mount = parts[-1]
        dev = parts[0]
        if total_kb <= 0:
            continue
        entries.append((mount, dev, total_kb * 1024, avail_kb * 1024))

    for wanted in prefer_mounts:
        for mount, dev, total_b, avail_b in entries:
            if mount == wanted:
                return mount, total_b, avail_b
    for mount, dev, total_b, avail_b in entries:
        if dev not in seen_devs:
            seen_devs.add(dev)
            return mount, total_b, avail_b
    return None


def _parse_linux_payload(raw: str, *, include_battery: bool) -> dict[str, Any]:
    sec = _split_sections(raw)
    metrics: dict[str, Any] = {}

    load_parts = sec.get("LOAD", "").split()
    if len(load_parts) >= 3:
        try:
            metrics["load"] = [round(float(load_parts[0]), 2), round(float(load_parts[1]), 2), round(float(load_parts[2]), 2)]
        except ValueError:
            pass

    up_parts = sec.get("UPTIME", "").split()
    if up_parts:
        try:
            metrics["uptime_s"] = int(float(up_parts[0]))
        except ValueError:
            pass

    mem_used, mem_total = _parse_meminfo(sec.get("MEM", ""))
    if mem_used is not None and mem_total is not None:
        metrics["mem_used_b"] = mem_used
        metrics["mem_total_b"] = mem_total
        metrics["mem_estimated"] = False

    disk = _parse_df_pk(sec.get("DISK", ""), ("/",))
    if disk is not None:
        metrics["disk_mount"] = disk[0]
        metrics["disk_total_b"] = disk[1]
        metrics["disk_free_b"] = disk[2]

    if include_battery:
        for line in sec.get("BAT", "").splitlines():
            parts = [p.strip() for p in line.split("|")]
            if len(parts) >= 2 and parts[1].isdigit():
                metrics["battery_pct"] = int(parts[1])
                if len(parts) >= 3 and parts[2]:
                    metrics["battery_status"] = clean_text(parts[2])
                break

    preferred_temp: float | None = None
    fallback_temp: float | None = None
    for line in sec.get("TEMP", "").splitlines():
        if "|" not in line:
            continue
        ztype, raw_t = line.split("|", 1)
        ztype_l = ztype.strip().lower()
        try:
            mc = int(raw_t.strip())
        except ValueError:
            continue
        c = mc / 1000.0 if abs(mc) > 200 else float(mc)
        if not (-20.0 <= c <= 130.0):
            continue
        if any(k in ztype_l for k in ("x86_pkg", "cpu", "core", "soc", "tctl", "acpitz")):
            preferred_temp = c if preferred_temp is None else max(preferred_temp, c)
        elif fallback_temp is None:
            fallback_temp = c
    temp = preferred_temp if preferred_temp is not None else fallback_temp
    if temp is not None:
        metrics["temp_c"] = round(temp, 1)
        metrics["temp_label"] = "Temp"

    return metrics


def _sample_local_linux(*, include_battery: bool) -> dict[str, Any]:
    root = fs_root()
    parts: list[str] = []
    parts.append("===LOAD===")
    parts.append(_read_text(root / "proc" / "loadavg") or "")
    parts.append("===UPTIME===")
    parts.append(_read_text(root / "proc" / "uptime") or "")
    parts.append("===MEM===")
    parts.append(_read_text(root / "proc" / "meminfo") or "")

    bat_lines: list[str] = []
    psy = root / "sys" / "class" / "power_supply"
    if psy.is_dir():
        for bdir in sorted(psy.glob("BAT*")):
            cap = _read_text(bdir / "capacity") or ""
            st = _read_text(bdir / "status") or ""
            bat_lines.append(f"{bdir.name}|{cap}|{st}")
    parts.append("===BAT===")
    parts.extend(bat_lines)

    temp_lines: list[str] = []
    tz_root = root / "sys" / "class" / "thermal"
    if tz_root.is_dir():
        for zdir in sorted(tz_root.glob("thermal_zone*")):
            zt = _read_text(zdir / "type") or ""
            tv = _read_text(zdir / "temp") or ""
            temp_lines.append(f"{zt}|{tv}")
    parts.append("===TEMP===")
    parts.extend(temp_lines)

    metrics = _parse_linux_payload("\n".join(parts), include_battery=include_battery)
    try:
        du = shutil.disk_usage(root)
        metrics["disk_mount"] = "/"
        metrics["disk_total_b"] = du.total
        metrics["disk_free_b"] = du.free
    except OSError:
        pass
    return metrics


def _parse_macos_payload(raw: str, *, include_battery: bool) -> dict[str, Any]:
    sec = _split_sections(raw)
    metrics: dict[str, Any] = {}

    load_m = re.findall(r"\d+(?:\.\d+)?", sec.get("LOAD", ""))
    if len(load_m) >= 3:
        metrics["load"] = [round(float(load_m[0]), 2), round(float(load_m[1]), 2), round(float(load_m[2]), 2)]

    boot_m = re.search(r"sec\s*=\s*(\d+)", sec.get("BOOT", ""))
    now_s = sec.get("NOW", "").strip()
    if boot_m and now_s.isdigit():
        up = int(now_s) - int(boot_m.group(1))
        if up >= 0:
            metrics["uptime_s"] = up

    mem_total_raw = sec.get("MEMSIZE", "").strip()
    mem_total = int(mem_total_raw) if mem_total_raw.isdigit() else None
    vm_raw = sec.get("VMSTAT", "")
    page_m = re.search(r"page size of (\d+) bytes", vm_raw)
    page_size = int(page_m.group(1)) if page_m else 16384
    vm_counts: dict[str, int] = {}
    for line in vm_raw.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        digits = re.sub(r"[^0-9]", "", v)
        if digits:
            vm_counts[k.strip().lower()] = int(digits)
    if mem_total and mem_total > 0:
        active = vm_counts.get("pages active", 0)
        wired = vm_counts.get("pages wired down", 0)
        comp = vm_counts.get("pages occupied by compressor", 0)
        used = (active + wired + comp) * page_size
        if used > 0:
            metrics["mem_used_b"] = min(mem_total, used)
            metrics["mem_total_b"] = mem_total
            metrics["mem_estimated"] = True

    # APFS: prefer /System/Volumes/Data (same container as /; never sum them)
    disk = _parse_df_pk(sec.get("DISK", ""), ("/System/Volumes/Data", "/"))
    if disk is not None:
        metrics["disk_mount"] = "/" if disk[0] == "/System/Volumes/Data" else disk[0]
        metrics["disk_total_b"] = disk[1]
        metrics["disk_free_b"] = disk[2]

    if include_battery:
        bat_raw = sec.get("BAT", "")
        pct_m = re.search(r"(\d+)%", bat_raw)
        if pct_m:
            metrics["battery_pct"] = int(pct_m.group(1))
            low = bat_raw.lower()
            if "not charging" in low:
                metrics["battery_status"] = "Not charging"
            elif "discharging" in low:
                metrics["battery_status"] = "Discharging"
            elif "charged" in low:
                metrics["battery_status"] = "Full"
            elif "charging" in low:
                metrics["battery_status"] = "Charging"
            elif "ac attached" in low:
                metrics["battery_status"] = "AC"

    return metrics


def _parse_android_payload(raw: str, *, include_battery: bool) -> dict[str, Any]:
    sec = _split_sections(raw)
    metrics: dict[str, Any] = {}

    load_parts = sec.get("LOAD", "").split()
    if len(load_parts) >= 3:
        try:
            metrics["load"] = [round(float(load_parts[0]), 2), round(float(load_parts[1]), 2), round(float(load_parts[2]), 2)]
        except ValueError:
            pass

    up_parts = sec.get("UPTIME", "").split()
    if up_parts:
        try:
            metrics["uptime_s"] = int(float(up_parts[0]))
        except ValueError:
            pass

    mem_used, mem_total = _parse_meminfo(sec.get("MEM", ""))
    if mem_used is not None and mem_total is not None:
        metrics["mem_used_b"] = mem_used
        metrics["mem_total_b"] = mem_total
        metrics["mem_estimated"] = False

    disk = _parse_df_pk(sec.get("DISK", ""), ("/data", "/"))
    if disk is not None:
        metrics["disk_mount"] = disk[0]
        metrics["disk_total_b"] = disk[1]
        metrics["disk_free_b"] = disk[2]

    if include_battery:
        uevent: dict[str, str] = {}
        for line in sec.get("BAT", "").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                uevent[k.strip()] = v.strip()
        cap = uevent.get("POWER_SUPPLY_CAPACITY")
        st = uevent.get("POWER_SUPPLY_STATUS")
        temp_raw = uevent.get("POWER_SUPPLY_TEMP")

        if cap is None or temp_raw is None or not st:
            for line in sec.get("DUMPSYS", "").splitlines():
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                kl = k.strip().lower()
                vs = v.strip()
                if kl == "level" and cap is None and vs.isdigit():
                    cap = vs
                elif kl == "temperature" and temp_raw is None and re.match(r"^-?\d+$", vs):
                    temp_raw = vs
                elif kl == "status" and not st:
                    code_map = {"2": "Charging", "3": "Discharging", "4": "Not charging", "5": "Full"}
                    st = code_map.get(vs, clean_text(vs))

        if cap and cap.isdigit():
            metrics["battery_pct"] = int(cap)
        if st:
            metrics["battery_status"] = clean_text(st)
        if temp_raw and re.match(r"^-?\d+$", temp_raw):
            c = int(temp_raw) / 10.0
            if -20.0 <= c <= 100.0:
                metrics["temp_c"] = round(c, 1)
                metrics["temp_label"] = "Batt"

    return metrics


def _parse_windows_payload(raw_json: str) -> dict[str, Any]:
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        raise ValueError("Windows payload is not a JSON object")
    metrics: dict[str, Any] = {}
    if isinstance(data.get("cpu"), (int, float)):
        metrics["cpu_pct"] = round(float(data["cpu"]), 1)
    if isinstance(data.get("uptime_s"), (int, float)) and data["uptime_s"] >= 0:
        metrics["uptime_s"] = int(data["uptime_s"])
    tot_kb = data.get("mem_total_kb")
    free_kb = data.get("mem_free_kb")
    if isinstance(tot_kb, (int, float)) and tot_kb > 0 and isinstance(free_kb, (int, float)):
        total_b = int(tot_kb) * 1024
        free_b = max(0, int(free_kb) * 1024)
        metrics["mem_used_b"] = max(0, total_b - free_b)
        metrics["mem_total_b"] = total_b
        metrics["mem_estimated"] = False
    disks = data.get("disks")
    if isinstance(disks, dict):
        disks = [disks]
    if isinstance(disks, list) and disks:
        chosen = next((d for d in disks if isinstance(d, dict) and str(d.get("mount", "")).upper() == "C:"), None) or disks[0]
        if isinstance(chosen, dict) and isinstance(chosen.get("total"), (int, float)) and chosen["total"] > 0:
            metrics["disk_mount"] = clean_text(str(chosen.get("mount") or "C:"))
            metrics["disk_total_b"] = int(chosen["total"])
            metrics["disk_free_b"] = max(0, int(chosen.get("free") or 0))
    return metrics


def _probe_ssh_device(dev: DeviceSpec, *, deadline: float) -> tuple[dict[str, Any] | None, str]:
    ssh_bin = os.environ.get("MYUBUNTU_DASHBOARD_SSH_BIN", "ssh")
    if dev.platform == "macos":
        remote_cmd = _MACOS_PROBE_CMD
    elif dev.platform == "android":
        remote_cmd = _ANDROID_PROBE_CMD
    else:
        remote_cmd = _LINUX_PROBE_CMD

    remaining = min(6.5, deadline - time.monotonic())
    if remaining <= 0.15:
        return None, "Batch deadline exceeded"
    argv = [ssh_bin, *_SSH_BASE_OPTS, "--", dev.ssh_target, remote_cmd]
    try:
        r = subprocess.run(
            argv,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=remaining,
            check=False,
        )
    except FileNotFoundError:
        return None, "ssh client not found"
    except subprocess.TimeoutExpired:
        return None, "SSH timed out"
    except OSError:
        return None, "SSH execution error"

    if r.returncode != 0:
        if r.returncode == 255:
            return None, "SSH unreachable or auth rejected"
        return None, f"Remote probe exited {r.returncode}"

    if dev.platform == "macos":
        parsed = _parse_macos_payload(r.stdout, include_battery=dev.battery)
    elif dev.platform == "android":
        parsed = _parse_android_payload(r.stdout, include_battery=dev.battery)
    else:
        parsed = _parse_linux_payload(r.stdout, include_battery=dev.battery)

    if not parsed:
        return None, "Empty telemetry payload"
    return parsed, ""


def _probe_qga_windows(dev: DeviceSpec, *, deadline: float) -> tuple[dict[str, Any] | None, str]:
    virsh_bin = os.environ.get("MYUBUNTU_DASHBOARD_VIRSH_BIN", "virsh")
    if deadline - time.monotonic() <= 0.4:
        return None, "Batch deadline exceeded"
    # Re-verify domain is running right before sending guest-exec.
    dom_state = _query_domstate(dev.domain, timeout=min(0.8, max(0.15, deadline - time.monotonic())))
    if dom_state != "running":
        return None, f"VM {dom_state or 'not running'}"

    exec_payload = json.dumps(
        {
            "execute": "guest-exec",
            "arguments": {
                "path": "powershell.exe",
                "arg": ["-NoProfile", "-NonInteractive", "-EncodedCommand", _WINDOWS_PS_ENCODED],
                "capture-output": True,
            },
        }
    )

    rem = deadline - time.monotonic()
    if rem <= 0.25:
        return None, "QGA timed out"
    try:
        r = subprocess.run(
            [virsh_bin, "-c", "qemu:///system", "qemu-agent-command", dev.domain, exec_payload],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=min(2.0, rem),
            check=False,
        )
    except FileNotFoundError:
        return None, "virsh not installed"
    except subprocess.TimeoutExpired:
        return None, "QGA guest-exec timed out"
    if r.returncode != 0:
        return None, "QGA guest agent unavailable"

    try:
        pid = int(json.loads(r.stdout)["return"]["pid"])
    except (ValueError, KeyError, TypeError):
        return None, "Invalid QGA guest-exec response"

    status_payload = json.dumps({"execute": "guest-exec-status", "arguments": {"pid": pid}})
    while time.monotonic() < deadline:
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            break
        # Re-verify domain is still running before every guest-exec-status poll.
        cur_state = _query_domstate(dev.domain, timeout=min(0.5, rem))
        if cur_state != "running":
            return None, f"VM {cur_state or 'not running'}"
        rem = deadline - time.monotonic()
        if rem <= 0.15:
            break
        try:
            sr = subprocess.run(
                [virsh_bin, "-c", "qemu:///system", "qemu-agent-command", dev.domain, status_payload],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=min(1.5, rem),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None, "QGA status timed out"
        if sr.returncode != 0:
            return None, "QGA status query failed"
        try:
            ret = json.loads(sr.stdout)["return"]
        except (ValueError, KeyError, TypeError):
            return None, "Invalid QGA status JSON"

        if ret.get("exited"):
            if int(ret.get("exitcode", 1)) != 0:
                return None, f"Guest command exited {ret.get('exitcode')}"
            if ret.get("out-truncated"):
                return None, "Guest output truncated"
            out_b64 = ret.get("out-data")
            if not isinstance(out_b64, str) or not out_b64:
                return None, "Empty guest output"
            try:
                decoded = base64.b64decode(out_b64).decode("utf-8", errors="replace").strip()
                parsed = _parse_windows_payload(decoded)
            except (ValueError, TypeError):
                return None, "Invalid guest JSON payload"
            if not parsed:
                return None, "Empty Windows metrics"
            return parsed, ""
        time.sleep(min(0.15, max(0.02, deadline - time.monotonic())))

    return None, "QGA command timed out"


def _build_metrics_fields(metrics: dict[str, Any], *, include_battery: bool) -> list[tuple[str, str, str, str]]:
    fields: list[tuple[str, str, str, str]] = []

    if "cpu_pct" in metrics:
        fields.append(("cpu", "CPU", f"{metrics['cpu_pct']:.0f}%", ""))
    elif isinstance(metrics.get("load"), list) and len(metrics["load"]) == 3:
        l1, l5, l15 = metrics["load"]
        fields.append(("load", "Load (1m / 5m / 15m)", f"{l1:.2f}, {l5:.2f}, {l15:.2f}", ""))

    if "mem_used_b" in metrics and "mem_total_b" in metrics and metrics["mem_total_b"] > 0:
        used_b = float(metrics["mem_used_b"])
        tot_b = float(metrics["mem_total_b"])
        pct = min(100.0, (used_b / tot_b) * 100.0)
        est = "~" if metrics.get("mem_estimated") else ""
        est_tag = " est." if metrics.get("mem_estimated") else ""
        fields.append(("mem", "Memory", f"{est}{format_iec(used_b)} / {format_iec(tot_b)} ({pct:.0f}%{est_tag})", ""))

    if "disk_total_b" in metrics and "disk_free_b" in metrics and metrics["disk_total_b"] > 0:
        tot_d = float(metrics["disk_total_b"])
        free_d = float(metrics["disk_free_b"])
        used_pct = max(0.0, min(100.0, ((tot_d - free_d) / tot_d) * 100.0))
        mnt = clean_text(str(metrics.get("disk_mount") or "/"))
        fields.append(("disk", f"Disk ({mnt})", f"{used_pct:.0f}% used ({format_iec(free_d)} free)", ""))

    if "uptime_s" in metrics:
        fields.append(("uptime", "Uptime", format_uptime(float(metrics["uptime_s"])), ""))

    if include_battery and "battery_pct" in metrics:
        b_st = clean_text(str(metrics.get("battery_status") or ""))
        b_val = f"{metrics['battery_pct']}% ({b_st})" if b_st else f"{metrics['battery_pct']}%"
        fields.append(("battery", "Battery", b_val, ""))

    if "temp_c" in metrics:
        tlbl = clean_text(str(metrics.get("temp_label") or "Temp"))
        field_lbl = "Battery Temp" if tlbl == "Batt" else "Temperature"
        fields.append(("temp", field_lbl, f"{metrics['temp_c']:.1f}°C", ""))

    return fields


def cmd_refresh() -> int:
    manifest = load_manifest()
    if not manifest.configured:
        print(manifest.error or f"Manifest not configured: {manifest.config_path}", file=sys.stderr)
        return 1

    try:
        rdir = runtime_dir()
    except RuntimeDirError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    with locked_file("refresh", blocking=False) as acquired:
        if not acquired:
            print("Refresh already in progress", file=sys.stderr)
            return 1

        batch_budget = float(os.environ.get("MYUBUNTU_DASHBOARD_BATCH_TIMEOUT_SEC", "12.0"))
        batch_deadline = time.monotonic() + max(0.2, batch_budget)
        remote_devs = [d for d in manifest.devices if d.transport != "local"]
        if not remote_devs:
            print("No remote devices configured")
            return 0

        need_virsh = any(d.transport == "qga" for d in remote_devs)
        need_kodex = any(bool(d.kodex_env) for d in manifest.devices)
        with ThreadPoolExecutor(max_workers=3) as pre_pool:
            f_ts = pre_pool.submit(query_tailscale, timeout=0.8)
            f_vm = pre_pool.submit(query_virsh_states, timeout=0.8) if need_virsh else None
            f_kx = pre_pool.submit(_refresh_kodex_cache, force=True, timeout=1.5) if need_kodex else None
            ts_snap = f_ts.result()
            virsh_ok, virsh_states, _ = f_vm.result() if f_vm is not None else (False, {}, "")
            if f_kx is not None:
                try:
                    f_kx.result()
                except Exception:  # noqa: BLE001
                    pass

        to_probe: list[DeviceSpec] = []
        outcomes: dict[str, tuple[str, dict[str, Any] | None, str]] = {}
        ok_n = 0
        failed_n = 0
        skipped_n = 0

        for dev in remote_devs:
            if dev.transport == "qga":
                if not virsh_ok:
                    failed_n += 1
                    outcomes[dev.id] = ("error", None, "libvirt unavailable")
                    continue
                vm_state = virsh_states.get(dev.domain)
                if vm_state is None:
                    skipped_n += 1
                    outcomes[dev.id] = ("skipped", None, "VM domain not defined")
                    continue
                if vm_state == "shut off":
                    skipped_n += 1
                    outcomes[dev.id] = ("shut_off", None, "VM is shut off")
                    continue
                if vm_state != "running":
                    skipped_n += 1
                    outcomes[dev.id] = ("skipped", None, f"VM state: {vm_state}")
                    continue
                to_probe.append(dev)
                continue

            if dev.transport == "ssh":
                if ts_snap.ok and dev.tail_name:
                    peer = ts_snap.peers_by_name.get(dev.tail_name)
                    if peer is not None and not peer.online:
                        skipped_n += 1
                        outcomes[dev.id] = ("offline", None, "Offline in Tailscale")
                        continue
                to_probe.append(dev)

        def _worker(dev: DeviceSpec) -> tuple[str, dict[str, Any] | None, str]:
            if batch_deadline - time.monotonic() <= 0.15:
                return ("error", None, "Batch deadline exceeded")
            dev_deadline = min(batch_deadline, time.monotonic() + 6.5)
            if dev.transport == "qga":
                metrics, err = _probe_qga_windows(dev, deadline=dev_deadline)
            else:
                metrics, err = _probe_ssh_device(dev, deadline=dev_deadline)
            if metrics is not None:
                return ("ok", metrics, "")
            return ("error", None, err or "Probe failed")

        if to_probe:
            with ThreadPoolExecutor(max_workers=6) as pool:
                fut_map = {pool.submit(_worker, d): d for d in to_probe}
                for fut in as_completed(fut_map):
                    dev = fut_map[fut]
                    try:
                        st, metrics, err = fut.result()
                    except Exception:  # noqa: BLE001
                        st, metrics, err = ("error", None, "Unexpected probe error")
                    outcomes[dev.id] = (st, metrics, err)
                    if st == "ok":
                        ok_n += 1
                    else:
                        failed_n += 1

        now_ts = _now_epoch()
        cache_path = rdir / "resources.json"
        with locked_file("resources", blocking=True):
            prev = read_json_safe(cache_path)
            prev_devs = (
                dict(prev.get("devices", {}))
                if isinstance(prev, dict) and isinstance(prev.get("devices"), dict)
                else {}
            )
            for dev in remote_devs:
                st, metrics, err = outcomes.get(dev.id, ("error", None, "Skipped"))
                old_entry = prev_devs.get(dev.id) if isinstance(prev_devs.get(dev.id), dict) else {}
                if st == "ok" and metrics is not None:
                    prev_devs[dev.id] = {
                        "sampled_at": now_ts,
                        "attempted_at": now_ts,
                        "status": "ok",
                        "error": "",
                        "metrics": metrics,
                    }
                else:
                    # Preserve prior successful snapshot & sampled_at on failure/offline!
                    prev_devs[dev.id] = {
                        "sampled_at": old_entry.get("sampled_at"),
                        "attempted_at": now_ts,
                        "status": st,
                        "error": err,
                        "metrics": old_entry.get("metrics"),
                    }
            atomic_write_json(cache_path, {"version": 1, "devices": prev_devs})

        summary = f"Refreshed: {ok_n} ok, {failed_n} failed, {skipped_n} skipped"
        if failed_n > 0 and ok_n == 0:
            print(summary, file=sys.stderr)
            return 1
        print(summary)
        return 0
