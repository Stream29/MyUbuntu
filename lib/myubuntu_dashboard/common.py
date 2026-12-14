"""Shared private manifest loading, locked runtime caching, Tailscale parsing, and formatters."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import fcntl
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import time
import tomllib
from typing import Any, Iterator

_VALID_PLATFORMS = frozenset({"linux", "macos", "android", "windows"})
_VALID_TRANSPORTS = frozenset({"local", "ssh", "qga"})
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_SSH_TARGET_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,127}$")
_DOMAIN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]+")
_IEC_UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


class DashboardConfigError(ValueError):
    """Raised when the private dashboard manifest is malformed."""


class RuntimeDirError(OSError):
    """Raised when XDG_RUNTIME_DIR is missing or fails ownership/permission checks."""


@dataclass(frozen=True)
class DeviceSpec:
    id: str
    label: str
    platform: str
    transport: str
    tail_name: str = ""
    ssh_target: str = ""
    domain: str = ""
    kodex_env: str = ""
    battery: bool = False


@dataclass(frozen=True)
class DashboardManifest:
    configured: bool
    config_path: Path
    devices: tuple[DeviceSpec, ...]
    error: str = ""


@dataclass(frozen=True)
class TailscaleNode:
    tail_name: str
    os: str
    online: bool
    active: bool
    direct: bool
    relay: str
    tailscale_ip: str
    last_seen_epoch: float | None
    last_handshake_epoch: float | None
    exit_node: bool
    exit_node_option: bool


@dataclass(frozen=True)
class TailscaleSnapshot:
    ok: bool
    backend_state: str
    self_node: TailscaleNode | None
    peers: tuple[TailscaleNode, ...]
    peers_by_name: dict[str, TailscaleNode]
    exit_node_active: bool
    error: str = ""


def fs_root() -> Path:
    return Path(os.environ.get("MYUBUNTU_DASHBOARD_FS_ROOT", "/"))


def clean_text(raw: str) -> str:
    return " ".join(_CTRL_RE.sub(" ", raw).split())


def format_iec(val: float, *, per_sec: bool = False) -> str:
    if not math.isfinite(val):
        return "—"
    sign = "-" if val < 0 else ""
    mag = abs(val)
    tier = 0
    while tier < len(_IEC_UNITS) - 1 and mag >= 1024.0:
        mag /= 1024.0
        tier += 1
    suffix = f"{_IEC_UNITS[tier]}/s" if per_sec else _IEC_UNITS[tier]
    if tier == 0:
        num = f"{round(mag)}"
    elif mag < 10.0:
        num = f"{mag:.2f}"
    elif mag < 100.0:
        num = f"{mag:.1f}"
    else:
        num = f"{mag:.0f}"
    return f"{sign}{num} {suffix}"


def format_age(seconds: float) -> str:
    if seconds < 2.0:
        return "just now"
    if seconds < 60.0:
        return f"{int(round(seconds))}s ago"
    mins = int(seconds) // 60
    if mins < 60:
        return f"{mins}m ago"
    hours = mins // 60
    if hours < 48:
        rem_m = mins % 60
        return f"{hours}h {rem_m}m ago" if rem_m else f"{hours}h ago"
    days = hours // 24
    return f"{days}d ago"


def format_uptime(seconds: float) -> str:
    if not math.isfinite(seconds) or seconds < 0:
        return "Unknown"
    total_mins = int(seconds) // 60
    days, rem = divmod(total_mins, 1440)
    hours, mins = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h"
    if hours > 0:
        return f"{hours}h {mins}m"
    return f"{mins}m"


def runtime_dir() -> Path:
    """Return private 0700 runtime cache dir under XDG_RUNTIME_DIR (never shared /tmp)."""
    override = os.environ.get("MYUBUNTU_DASHBOARD_RUNTIME_DIR")
    uid = os.getuid()
    if override:
        target = Path(override)
        target.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(target)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise RuntimeDirError("Runtime cache path is not a regular directory")
        if st.st_uid != uid:
            raise RuntimeDirError("Runtime cache directory is not owned by current user")
        os.chmod(target, 0o700)
        return target

    xdg = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if not xdg:
        raise RuntimeDirError("XDG_RUNTIME_DIR is not set")
    base = Path(xdg)
    try:
        base_st = os.lstat(base)
    except OSError as exc:
        raise RuntimeDirError(f"Cannot access XDG_RUNTIME_DIR: {exc}") from exc
    if stat.S_ISLNK(base_st.st_mode) or not stat.S_ISDIR(base_st.st_mode) or base_st.st_uid != uid:
        raise RuntimeDirError("XDG_RUNTIME_DIR failed ownership check")

    target = base / "myubuntu-dashboard"
    try:
        os.mkdir(target, 0o700)
    except FileExistsError:
        pass
    st = os.lstat(target)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode) or st.st_uid != uid:
        raise RuntimeDirError("Dashboard cache directory failed safety check")
    if st.st_mode & 0o077:
        os.chmod(target, 0o700)
    return target


@contextmanager
def locked_file(name: str, *, blocking: bool = True) -> Iterator[bool]:
    """Acquire an exclusive flock on a stable lock file inside runtime_dir()."""
    rdir = runtime_dir()
    lock_path = rdir / f"{name}.lock"
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(lock_path), flags, 0o600)
    try:
        op = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            fcntl.flock(fd, op)
        except OSError as exc:
            if not blocking and exc.errno in (errno.EACCES, errno.EAGAIN):
                yield False
                return
            raise
        try:
            yield True
        finally:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
    finally:
        os.close(fd)


def _read_regular_owned_text(path: Path, *, require_private: bool = False) -> tuple[str | None, str]:
    """Open path with O_NOFOLLOW|O_NONBLOCK, verify regular file + ownership (+ 0600 if private) on same FD."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(str(path), flags)
    except FileNotFoundError:
        return None, "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, "Manifest cannot be a symlink"
        return None, f"Cannot open file: {clean_text(str(exc))[:120]}"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "Path must be a regular file"
        if st.st_uid != os.getuid():
            return None, "File must be owned by current user"
        if require_private and (st.st_mode & 0o077):
            return None, "Manifest must not be group/other accessible (use chmod 0600)"
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            fd = -1
            return fh.read(), ""
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"Read error: {clean_text(str(exc))[:120]}"
    finally:
        if fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass


def read_json_safe(path: Path) -> Any:
    raw_text, err = _read_regular_owned_text(path, require_private=False)
    if err or raw_text is None:
        return None
    try:
        return json.loads(raw_text)
    except (ValueError, TypeError):
        return None


def atomic_write_json(path: Path, obj: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    payload = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(str(tmp), flags, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def manifest_path() -> Path:
    override = os.environ.get("MYUBUNTU_DASHBOARD_CONFIG")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "myubuntu" / "dashboard.toml"


def _local_fallback_device() -> DeviceSpec:
    host = socket.gethostname().split(".")[0] or "localhost"
    safe_id = re.sub(r"[^A-Za-z0-9._-]", "-", host) or "localhost"
    return DeviceSpec(
        id=safe_id,
        label=f"{host} (Local)",
        platform="linux",
        transport="local",
        tail_name=host.lower(),
        battery=True,
    )


def load_manifest() -> DashboardManifest:
    cfg_path = manifest_path()
    raw_text, read_err = _read_regular_owned_text(cfg_path, require_private=True)
    if read_err == "missing":
        return DashboardManifest(
            configured=False,
            config_path=cfg_path,
            devices=(_local_fallback_device(),),
        )
    if read_err or raw_text is None:
        return DashboardManifest(
            configured=False,
            config_path=cfg_path,
            devices=(_local_fallback_device(),),
            error=read_err or "Manifest unreadable",
        )

    try:
        raw = tomllib.loads(raw_text)
    except tomllib.TOMLDecodeError as exc:
        return DashboardManifest(
            configured=False,
            config_path=cfg_path,
            devices=(_local_fallback_device(),),
            error=f"Manifest parse error: {clean_text(str(exc))[:120]}",
        )

    raw_devices = raw.get("devices")
    if not isinstance(raw_devices, list) or not raw_devices:
        return DashboardManifest(
            configured=False,
            config_path=cfg_path,
            devices=(_local_fallback_device(),),
            error="Manifest contains no [[devices]] entries",
        )

    devices: list[DeviceSpec] = []
    seen_ids: set[str] = set()
    try:
        for idx, entry in enumerate(raw_devices):
            if not isinstance(entry, dict):
                raise DashboardConfigError(f"devices[{idx}] must be a table")
            dev_id = str(entry.get("id", "")).strip()
            if not _ID_RE.match(dev_id):
                raise DashboardConfigError(f"devices[{idx}]: invalid id")
            if dev_id in seen_ids:
                raise DashboardConfigError(f"duplicate device id {dev_id!r}")
            seen_ids.add(dev_id)

            label = clean_text(str(entry.get("label", "")))
            if not label:
                raise DashboardConfigError(f"device {dev_id!r}: missing label")

            platform = str(entry.get("platform", "")).strip().lower()
            if platform not in _VALID_PLATFORMS:
                raise DashboardConfigError(f"device {dev_id!r}: invalid platform {platform!r}")

            transport = str(entry.get("transport", "")).strip().lower()
            if transport not in _VALID_TRANSPORTS:
                raise DashboardConfigError(f"device {dev_id!r}: invalid transport {transport!r}")

            tail_name = str(entry.get("tail_name", "")).strip().lower().rstrip(".")
            if "." in tail_name:
                tail_name = tail_name.split(".", 1)[0]

            ssh_target = str(entry.get("ssh_target", "")).strip()
            if transport == "ssh":
                if not _SSH_TARGET_RE.match(ssh_target):
                    raise DashboardConfigError(f"device {dev_id!r}: invalid ssh_target")
            else:
                ssh_target = ""

            domain = str(entry.get("domain", "")).strip()
            if transport == "qga":
                if not _DOMAIN_RE.match(domain):
                    raise DashboardConfigError(f"device {dev_id!r}: invalid libvirt domain")
            else:
                domain = ""

            kodex_env = str(entry.get("kodex_env", "")).strip()
            battery = bool(entry.get("battery", False))

            devices.append(
                DeviceSpec(
                    id=dev_id,
                    label=label,
                    platform=platform,
                    transport=transport,
                    tail_name=tail_name,
                    ssh_target=ssh_target,
                    domain=domain,
                    kodex_env=kodex_env,
                    battery=battery,
                )
            )
    except DashboardConfigError as exc:
        return DashboardManifest(
            configured=False,
            config_path=cfg_path,
            devices=(_local_fallback_device(),),
            error=str(exc),
        )

    return DashboardManifest(
        configured=True,
        config_path=cfg_path,
        devices=tuple(devices),
    )


def _parse_iso_epoch(raw: Any) -> float | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    if not s or s.startswith("0001-01-01"):
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ts = dt.timestamp()
        return ts if ts > 0 else None
    except ValueError:
        return None


def _pick_tailscale_ip(ips: Any) -> str:
    if not isinstance(ips, list):
        return ""
    ipv4 = [str(ip) for ip in ips if isinstance(ip, str) and "." in ip]
    if ipv4:
        return ipv4[0]
    ipv6 = [str(ip) for ip in ips if isinstance(ip, str) and ":" in ip]
    return ipv6[0] if ipv6 else ""


def _parse_ts_node(raw: dict[str, Any]) -> TailscaleNode:
    dns = str(raw.get("DNSName") or "").strip().rstrip(".")
    host = str(raw.get("HostName") or "").strip()
    if dns:
        tail_name = dns.split(".", 1)[0].lower()
    else:
        tail_name = clean_text(host).lower()
    cur_addr = str(raw.get("CurAddr") or "").strip()
    relay = clean_text(str(raw.get("Relay") or "")).lower()
    active = bool(raw.get("Active", False))
    return TailscaleNode(
        tail_name=tail_name,
        os=clean_text(str(raw.get("OS") or "unknown")),
        online=bool(raw.get("Online", False)),
        active=active,
        direct=bool(cur_addr) and active,
        relay=relay,
        tailscale_ip=_pick_tailscale_ip(raw.get("TailscaleIPs")),
        last_seen_epoch=_parse_iso_epoch(raw.get("LastSeen")),
        last_handshake_epoch=_parse_iso_epoch(raw.get("LastHandshake")),
        exit_node=bool(raw.get("ExitNode", False)),
        exit_node_option=bool(raw.get("ExitNodeOption", False)),
    )


def query_tailscale(*, timeout: float = 0.65) -> TailscaleSnapshot:
    override = os.environ.get("MYUBUNTU_DASHBOARD_TAILSCALE_JSON")
    raw_text: str | None = None
    if override is not None:
        p = Path(override)
        if p.is_file():
            raw_text = p.read_text(encoding="utf-8")
        else:
            raw_text = override
    else:
        try:
            proc = subprocess.run(
                ["tailscale", "status", "--json"],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError:
            return TailscaleSnapshot(False, "Unavailable", None, (), {}, False, "tailscale CLI not found")
        except subprocess.TimeoutExpired:
            return TailscaleSnapshot(False, "Timeout", None, (), {}, False, "tailscale status timed out")
        if proc.returncode != 0:
            return TailscaleSnapshot(False, "Error", None, (), {}, False, "tailscale daemon unavailable")
        raw_text = proc.stdout

    try:
        data = json.loads(raw_text or "{}")
    except ValueError:
        return TailscaleSnapshot(False, "Error", None, (), {}, False, "Invalid tailscale JSON")
    if not isinstance(data, dict):
        return TailscaleSnapshot(False, "Error", None, (), {}, False, "Invalid tailscale JSON")

    backend = clean_text(str(data.get("BackendState") or "Unknown"))
    self_raw = data.get("Self")
    self_node = _parse_ts_node(self_raw) if isinstance(self_raw, dict) else None

    peers: list[TailscaleNode] = []
    by_name: dict[str, TailscaleNode] = {}
    raw_peers = data.get("Peer")
    if isinstance(raw_peers, dict):
        for p_raw in raw_peers.values():
            if not isinstance(p_raw, dict):
                continue
            node = _parse_ts_node(p_raw)
            if node.tail_name:
                peers.append(node)
                by_name[node.tail_name] = node

    exit_active = bool(data.get("ExitNodeStatus")) or any(p.exit_node for p in peers)
    return TailscaleSnapshot(
        ok=True,
        backend_state=backend,
        self_node=self_node,
        peers=tuple(peers),
        peers_by_name=by_name,
        exit_node_active=exit_active,
    )


def emit_field(field_id: str, label: str, value: str, copy_value: str = "") -> None:
    fid = clean_text(field_id)
    lbl = clean_text(label)
    val = clean_text(value)
    if not (fid and lbl and val):
        return
    cols = [fid, lbl, val]
    cp = clean_text(copy_value)
    if cp:
        cols.append(cp)
    print("@field " + "\t".join(cols))


def emit_tag(text: str, style: str = "dim") -> None:
    txt = clean_text(text)
    if not txt:
        return
    print("@tag " + "\t".join([txt, clean_text(style)]))


def emit_row(
    title: str,
    subtitle: str = "",
    badge: str = "",
    style: str = "",
    row_id: str = "",
    extra_lines: list[str] | None = None,
    fields: list[tuple[str, str, str, str]] | None = None,
    tags: list[tuple[str, str]] | None = None,
) -> None:
    cols = [clean_text(title), clean_text(subtitle), clean_text(badge), clean_text(style)]
    if row_id:
        cols.append(clean_text(row_id))
    print("@row " + "\t".join(cols))
    if extra_lines:
        for line in extra_lines:
            cleaned = clean_text(line)
            if cleaned:
                print(f"@row-sub {cleaned}")
    if tags:
        for ttext, tstyle in tags:
            emit_tag(ttext, tstyle)
    if fields:
        for fid, flabel, fval, fcopy in fields:
            emit_field(fid, flabel, fval, fcopy)
