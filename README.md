# MyUbuntu

Custom Ubuntu desktop configuration, Sway/GNOME integration helpers, user systemd services, and system tuning reference sources.

- `home/`: Mirrors `$HOME` (`~/.config/mysettings`, `~/.config/pipewire`, `~/.local/share/gnome-shell/extensions/lid-window-suspend@device-management`, `~/.config/sway`, `~/.config/tmux`, `~/.config/systemd/user`, `~/.config/environment.d`, `~/.local/share/applications`, `~/.gnupg`).
- `system/`: Mirrors `/` (`system/etc/...` and `system/usr/...`) as reference sources for root-owned files (copy with `root:root`; do not symlink `/etc` into user-writable trees).
- `gnome/`: Declarative GNOME [`dconf-settings.ini`](gnome/dconf-settings.ini), extension inventory [`extensions.json`](gnome/extensions.json), and system extension patches under `gnome/patches/`.
- `MySettings/`: Declarative GTK4 + Libadwaita custom settings panel and CLI submodule ([`Stream29/MySettings`](https://github.com/Stream29/MySettings)).
- `rnote/`: Forked GTK4 vector handwriting & drawing application submodule ([`Stream29/rnote`](https://github.com/Stream29/rnote), upstream [`flxzt/rnote`](https://github.com/flxzt/rnote)).
- `bin/`: Sway, GNOME/Caffeine lock sync, Kodex notification, tmux, Wine, AnyStorage, Rime OSS, `system-diagnostics`, `myubuntu-dashboard`, `thinkpad-hw-ctl`, and `usb-device-toggle` helper scripts.
- `lib/`: Reusable Python modules backing `bin/` entrypoints (`lib/myubuntu_dashboard/`).
- `shell/`: Shell integration (`path.sh`) exposing `bin/` directories and syncing `tmux` display env.
- `tests/`: Regression tests for desktop lock, Sway config/Fcitx5, `MySettings`/`system-diagnostics`/`myubuntu-dashboard`/`thinkpad-hw-ctl`/`usb-device-toggle`, AnyStorage control, and GNOME configuration snapshots.
- `docs/`: Additional notes (including [`docs/gnome.md`](docs/gnome.md) for GNOME settings/extensions and [`docs/ime.md`](docs/ime.md) for desktop Fcitx5/Rime/vinput setup).

## MySettings Network & Devices Dashboard

The declarative `home/.config/mysettings/conf.d/25-network.toml` and `30-devices.toml` pages invoke `bin/myubuntu-dashboard`.

- Runtime dependencies: `ip`, `iw`, `nmcli`, `resolvectl`, `tailscale`, optional `virsh` (read-only for local libvirt VMs), `ssh`, and optional `kodex`.
- Private fleet inventory lives outside the repository at `~/.config/myubuntu/dashboard.toml` (`chmod 0600`) so real hostnames and SSH aliases are never committed. Synthetic example:

```toml
[[devices]]
id = "workstation"
label = "Workstation (Local)"
platform = "linux"
transport = "local"
tail_name = "workstation"
kodex_env = "workstation"
battery = true

[[devices]]
id = "server-a"
label = "Server A"
platform = "linux"
transport = "ssh"
tail_name = "server-a"
ssh_target = "ops@server-a"
kodex_env = "server-a"
battery = false

[[devices]]
id = "laptop-mac"
label = "Laptop macOS"
platform = "macos"
transport = "ssh"
tail_name = "laptop-mac"
ssh_target = "laptop-mac"
battery = true

[[devices]]
id = "phone-a"
label = "Phone Android"
platform = "android"
transport = "ssh"
tail_name = "phone-a"
ssh_target = "root@phone-a"
battery = true

[[devices]]
id = "vm-win"
label = "Windows VM"
platform = "windows"
transport = "qga"
tail_name = "vm-win"
domain = "win11"
battery = false
```
