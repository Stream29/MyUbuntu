# MyUbuntu

Custom Ubuntu desktop configuration, Sway/GNOME integration helpers, user systemd services, and system tuning reference sources.

- `home/`: Mirrors `$HOME` (`~/.config/mysettings`, `~/.config/pipewire`, `~/.local/share/gnome-shell/extensions/lid-window-suspend@device-management`, `~/.config/sway`, `~/.config/tmux`, `~/.config/systemd/user`, `~/.config/environment.d`, `~/.local/share/applications`, `~/.gnupg`).
- `system/`: Mirrors `/` (`system/etc/...` and `system/usr/...`) as reference sources for root-owned files (copy with `root:root`; do not symlink `/etc` into user-writable trees).
- `gnome/`: Declarative GNOME [`dconf-settings.ini`](gnome/dconf-settings.ini), extension inventory [`extensions.json`](gnome/extensions.json), and system extension patches under `gnome/patches/`.
- `MySettings/`: Declarative GTK4 + Libadwaita custom settings panel and CLI submodule ([`Stream29/MySettings`](https://github.com/Stream29/MySettings)).
- `rnote/`: Forked GTK4 vector handwriting & drawing application submodule ([`Stream29/rnote`](https://github.com/Stream29/rnote), upstream [`flxzt/rnote`](https://github.com/flxzt/rnote)).
- `bin/`: Sway, GNOME/Caffeine lock sync, Kodex notification, tmux, Wine, AnyStorage, Rime OSS, `system-diagnostics`, `thinkpad-hw-ctl`, and `usb-device-toggle` helper scripts.
- `shell/`: Shell integration (`path.sh`) exposing `bin/` directories and syncing `tmux` display env.
- `tests/`: Regression tests for desktop lock, Sway config/Fcitx5, `MySettings`/`system-diagnostics`/`thinkpad-hw-ctl`/`usb-device-toggle`, AnyStorage control, and GNOME configuration snapshots.
- `docs/`: Additional notes (including [`docs/gnome.md`](docs/gnome.md) for GNOME settings/extensions and [`docs/ime.md`](docs/ime.md) for desktop Fcitx5/Rime/vinput setup).
