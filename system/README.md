# System-level configuration sources

Files here mirror selected root-owned system paths. Review and validate each
source, back up the installed file, then install a copy with the required
root ownership and mode. Never symlink privileged files into this user-writable
repository.

`usr/sbin/mount.anystorage-ossfs2` is the fstab helper for the AnyStorage
GNOME volume. It delegates to the repository's user-level `bin/anystorage-control`.

`fstab/anystorage.entry` records the specific AnyStorage `/etc/fstab` line as
a reference fragment. Linux does not automatically include this repository
path; do not replace `/etc/fstab` wholesale when applying it.

`etc/fstab/swapfile.entry` records the 32 GiB `/swapfile` (`pri=50`) reference
fragment used as primary NVMe backing swap for ZSWAP while keeping
`/swap-hibernate.img` (`pri=10`) reserved for hibernation.

`etc/systemd/zram-generator.conf` mirrors `/etc/systemd/zram-generator.conf` as
a comment-only override to mask `/usr/lib/systemd/zram-generator.conf` and
disable `/dev/zram0` in favor of kernel ZSWAP.

`etc/systemd/system/zswap-config.service` mirrors
`/etc/systemd/system/zswap-config.service` (`root:root`, mode `0644`), loading
`zstd` early at boot (`Before=swap.target`) and enabling kernel ZSWAP
(`compressor=zstd`, `max_pool_percent=30`, `accept_threshold_percent=90`,
`shrinker_enabled=Y`).

`etc/sysctl.d/99-desktop-memory.conf` mirrors `/etc/sysctl.d/99-desktop-memory.conf`
(`vm.swappiness=70`, `vm.page-cluster=0`, `vm.watermark_boost_factor=0`,
`vm.watermark_scale_factor=125`, `vm.dirty_background_bytes=64M`,
`vm.dirty_bytes=256M`, `vm.vfs_cache_pressure=100`), tuned for ZSWAP (`zstd`) +
NVMe swap on Lunar Lake LPDDR5X.

`etc/opt/chrome/policies/recommended/99-memory-saver.json` mirrors
`/etc/opt/chrome/policies/recommended/99-memory-saver.json` (`root:root`, mode
`0644`), setting Chrome recommended defaults for aggressive Memory Saver,
disabled page preloading, and disabled background mode across all profiles.
On the live host, `tmp.mount` is also masked (`systemctl mask tmp.mount`) so
`/tmp` stays on ext4 disk rather than `tmpfs`.

`systemd/journald.conf.d/max-size.conf` mirrors
`/etc/systemd/journald.conf.d/max-size.conf` (`SystemMaxUse=1G`), restricting total
persistent systemd-journald disk consumption.

`systemd/system/-.slice.d/50-oomd-swap.conf` and
`systemd/system/user-.slice.d/50-oomd-memory-pressure.conf` mirror the root-owned
`/etc/systemd/system/` drop-ins that enable `systemd-oomd` system-wide swap
monitoring (`ManagedOOMSwap=kill` on `-.slice`) and per-user slice memory
pressure monitoring (`ManagedOOMMemoryPressure=kill`, `60%` limit on
`user-.slice`, covering SSH `session-*.scope` units outside `user@.service`).

`usr/local/lib/gdm-filter-non-gdm-sessions.c`,
`usr/local/lib/gdm-filter-non-gdm-sessions.map`, and
`systemd/system/gdm.service.d/50-filter-non-gdm-sessions.conf` build and load
`/usr/local/lib/gdm-filter-non-gdm-sessions.so` into `gdm.service` (`root:root`,
mode `0644`). The library strips itself from `LD_PRELOAD` in its constructor so
child processes do not inherit it, and intercepts `sd_session_get_type` inside
`gdm3` so non-GDM sessions (`SERVICE != gdm*`, such as TTY-launched Sway with
`SERVICE=login`) report `type="tty"` and do not shadow GDM's own display session
during `OpenReauthenticationChannel`.

`etc/tmpfiles.d/60-device-management-hibernate.conf` mirrors
`/etc/tmpfiles.d/60-device-management-hibernate.conf`, raising
`/sys/power/image_size` (`16 GiB`, clamped by the kernel to its physical
snapshot ceiling) and `/sys/power/hibernate_compression_threads` (`6`).

`usr/lib/systemd/system-sleep/60-device-management-hibernate` mirrors
`/usr/lib/systemd/system-sleep/60-device-management-hibernate` (`root:root`,
mode `0755`), temporarily lowering `vm.swappiness` to `1` and lifting
`power-saver` to `performance` (`balanced` fallback) during `hibernate` and
`hybrid-sleep` phases, then restoring state on `post` (respecting AC transitions
across hibernation).

`etc/systemd/system/fprintd.service.d/50-local-libfprint.conf` mirrors
`/etc/systemd/system/fprintd.service.d/50-local-libfprint.conf` (`root:root`,
mode `0644`), pointing `fprintd.service` at the root-owned
`/usr/local/lib/libfprint-goodixmoc/libfprint-2.so.2.0.0` (`libfprint-2.so.2`
symlink, built from `MyUbuntu/libfprint` with `-Ddrivers=goodixmoc`) without
overwriting apt-managed `/usr/lib/x86_64-linux-gnu/libfprint-2.so.2`.

`etc/NetworkManager/conf.d/zz-device-management-wifi-powersave.conf`,
`etc/NetworkManager/dispatcher.d/60-wifi-powersave-sync`,
`usr/local/libexec/wifi-powersave-sync`, and
`etc/systemd/system/wifi-powersave-sync.service` override Ubuntu's static
`default-wifi-powersave-on.conf` (`wifi.powersave = 1` / ignore) and sync
wireless `power_save` with `power-profiles-daemon` (`performance` -> `off`,
`balanced` / `power-saver` -> `on`) on profile changes and interface `up`
events.

`etc/systemd/system/bluetooth.service.d/50-local-bluez.conf` mirrors
`/etc/systemd/system/bluetooth.service.d/50-local-bluez.conf` (`root:root`,
mode `0644`), overriding `bluetooth.service`'s `ExecStart` to the root-owned
`/usr/local/libexec/bluez-local/bluetoothd` (`root:root`, mode `0755`) without
overwriting apt-managed `/usr/libexec/bluetooth/bluetoothd`. The source patch is
mirrored at `usr/local/libexec/bluez-local/bluez-filtered-discovery-gap.patch`
and applied by `../bin/bluez-local-build`, which downloads and checksum-verifies
the Ubuntu `bluez 5.85-4ubuntu0.5` source, builds with Ubuntu hardening flags and
the live `/etc` and `/var` paths, and optionally installs the binary and drop-in
via `run0`/`sudo` (`--install`). Only `bluetoothd` is built and installed; the
separate tools/daemons (`client`, `tools`, `monitor`, `cups`, `mesh`, `midi`,
`obex`) remain apt-managed. The patch keeps BlueZ's idle discovery gap for
filtered discovery so the kernel can resume its passive accept-list scan between
cycles and bonded LE HID devices can reconnect while Chrome WebAuthn caBLE
discovery stays active. Rebuild and re-evaluate when the `bluez` package is
updated.
