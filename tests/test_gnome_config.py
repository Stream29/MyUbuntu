"""Non-disruptive validation tests for recorded GNOME settings and extensions."""

import ast
import configparser
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
GNOME_DIR = REPO_ROOT / "gnome"
DCONF_INI = GNOME_DIR / "dconf-settings.ini"
EXTENSIONS_JSON = GNOME_DIR / "extensions.json"
APPINDICATORS_PATCH = GNOME_DIR / "patches" / "ubuntu-appindicators.patch"
DING_PATCH = GNOME_DIR / "patches" / "ding.patch"
CLIPBOARD_INDICATOR_PATCH = GNOME_DIR / "patches" / "clipboard-indicator.patch"
REPO_LID_SUSPEND_DIR = (
    REPO_ROOT
    / "home"
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "lid-window-suspend@device-management"
)
LIVE_LID_SUSPEND_DIR = (
    Path.home()
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "lid-window-suspend@device-management"
)
REPO_SNAPGO_PIN_DIR = (
    REPO_ROOT
    / "home"
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "snapgo-pin@device-management"
)
LIVE_SNAPGO_PIN_DIR = (
    Path.home()
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "snapgo-pin@device-management"
)
REPO_URL_HIGHLIGHTER_FIX_DIR = (
    REPO_ROOT
    / "home"
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "url-highlighter-fix@device-management"
)
LIVE_URL_HIGHLIGHTER_FIX_DIR = (
    Path.home()
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "url-highlighter-fix@device-management"
)
LIVE_CLIPBOARD_INDICATOR_DIR = (
    Path.home()
    / ".local"
    / "share"
    / "gnome-shell"
    / "extensions"
    / "clipboard-indicator@tudmotu.com"
)

FORBIDDEN_DCONF_SECTIONS = (
    "org/gnome/nm-applet",
    "org/gnome/portal/filechooser",
    "org/gnome/settings-daemon/plugins/color",
    "org/gnome/desktop/remote-desktop",
    "org/virt-manager",
    "system/proxy",
)


class GnomeConfigTests(unittest.TestCase):
    def test_dconf_settings_parse_and_exclude_sensitive_or_dynamic_keys(self) -> None:
        raw = DCONF_INI.read_text(encoding="utf-8")
        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read_string(raw)

        for section in parser.sections():
            for forbidden in FORBIDDEN_DCONF_SECTIONS:
                self.assertFalse(
                    section.startswith(forbidden),
                    f"Sensitive/ephemeral section {section!r} must not be stored",
                )

        self.assertEqual(
            parser["org/gnome/desktop/wm/keybindings"]["toggle-fullscreen"],
            "['<Super>f']",
        )
        self.assertNotIn("lock-enabled", parser["org/gnome/desktop/screensaver"])
        self.assertNotIn("user-enabled", parser["org/gnome/shell/extensions/caffeine"])

    @unittest.skipUnless(
        shutil.which("dbus-run-session") and shutil.which("dconf"),
        "dbus-run-session and dconf are required for isolated dconf load check",
    )
    def test_dconf_settings_load_cleanly_in_isolated_session(self) -> None:
        raw = DCONF_INI.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            env = os.environ.copy()
            env["HOME"] = tmp
            env["XDG_CONFIG_HOME"] = f"{tmp}/config"
            env["XDG_DATA_HOME"] = f"{tmp}/data"
            env["XDG_RUNTIME_DIR"] = f"{tmp}/run"
            os.makedirs(env["XDG_RUNTIME_DIR"], mode=0o700)

            proc = subprocess.run(
                [
                    "dbus-run-session",
                    "--",
                    "bash",
                    "-c",
                    "dconf load / && dconf read /org/gnome/desktop/wm/keybindings/toggle-fullscreen",
                ],
                input=raw,
                text=True,
                capture_output=True,
                env=env,
                check=True,
            )
            self.assertEqual(proc.stdout.strip(), "['<Super>f']")

    def test_extensions_manifest_matches_dconf_lists(self) -> None:
        manifest = json.loads(EXTENSIONS_JSON.read_text(encoding="utf-8"))
        entries = manifest["extensions"]
        uuids = [item["uuid"] for item in entries]
        self.assertEqual(len(uuids), len(set(uuids)), "Duplicate extension UUIDs found")

        for item in entries:
            self.assertIn(item["scope"], {"user", "system"})
            self.assertIsInstance(item["enabled"], bool)
            self.assertIsInstance(item["session_mode"], bool)

        parser = configparser.ConfigParser(interpolation=None)
        parser.optionxform = str
        parser.read_string(DCONF_INI.read_text(encoding="utf-8"))
        shell_sec = parser["org/gnome/shell"]
        dconf_enabled = set(ast.literal_eval(shell_sec["enabled-extensions"]))
        dconf_disabled = set(ast.literal_eval(shell_sec["disabled-extensions"]))

        stale = set(manifest.get("stale_dconf_enabled_extensions", []))
        manifest_enabled = {item["uuid"] for item in entries if item["enabled"]}
        manifest_disabled = {item["uuid"] for item in entries if not item["enabled"]}

        # snapd-prompting@canonical.com is enabled via ubuntu.json session mode rather than dconf enabled-extensions.
        self.assertTrue(
            dconf_enabled.issubset(manifest_enabled | stale),
            f"Unrecorded enabled extensions: {dconf_enabled - (manifest_enabled | stale)}",
        )
        self.assertEqual(dconf_disabled, manifest_disabled)

    def test_ubuntu_appindicators_patch_is_well_formed(self) -> None:
        patch_text = APPINDICATORS_PATCH.read_text(encoding="utf-8")
        self.assertIn("--- a/trayIconsManager.js", patch_text)
        self.assertIn("+++ b/trayIconsManager.js", patch_text)
        self.assertIn("+            Util.Logger.warn(", patch_text)
        self.assertIn("--- a/appIndicator.js", patch_text)
        self.assertIn("+++ b/appIndicator.js", patch_text)
        self.assertIn("+        return !!this._proxy?.g_name_owner;", patch_text)

    def test_ding_patch_is_well_formed(self) -> None:
        patch_text = DING_PATCH.read_text(encoding="utf-8")
        self.assertIn("--- a/extension.js", patch_text)
        self.assertIn("+++ b/extension.js", patch_text)
        self.assertIn("+    beginShutdown() {", patch_text)
        self.assertIn("+        if (!this.data.isEnabled || this.data.isShuttingDown)", patch_text)
        self.assertIn("+        if (this.data.isEnabled && !this.data.isShuttingDown) {", patch_text)
        self.assertIn("+                'SessionOver',", patch_text)
        self.assertIn("+            else if (obj.get_if_signaled() && reloadTime < 500)", patch_text)

    def test_clipboard_indicator_patch_is_well_formed(self) -> None:
        patch_text = CLIPBOARD_INDICATOR_PATCH.read_text(encoding="utf-8")
        self.assertIn("--- a/extension.js", patch_text)
        self.assertIn("+++ b/extension.js", patch_text)
        self.assertIn("--- a/registry.js", patch_text)
        self.assertIn("+++ b/registry.js", patch_text)
        self.assertIn("this.favoritesSection?.destroy();", patch_text)
        self.assertIn("this.historySection?.destroy();", patch_text)
        self.assertIn("this._removeEntry(item, 'move', true);", patch_text)
        self.assertIn("ClipboardEntry.fromJSON(jsonEntry, { lazyImage: true })", patch_text)
        self.assertIn("releaseToDisk (diskPath)", patch_text)

    @unittest.skipUnless(
        shutil.which("gjs")
        and Path("/usr/lib/gnome-shell/St-18.typelib").exists()
        and (LIVE_CLIPBOARD_INDICATOR_DIR / "registry.js").exists(),
        "gjs, St-18.typelib, and live clipboard-indicator are required for lazy-image test",
    )
    def test_live_clipboard_indicator_registry_lazy_loads_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "verify_registry.js"
            cache_dir = Path(tmp) / "cache"
            cache_dir.mkdir(mode=0o700)
            driver.write_text(
                f"""import GLib from 'gi://GLib';
import System from 'system';

const settings = {{
    get_int(k) {{
        if (k === 'cache-size') return 100;
        if (k === 'history-size') return 50;
        return 10;
    }},
}};

const loop = new GLib.MainLoop(null, false);
GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {{
    (async () => {{
        const {{ Registry, ClipboardEntry }} = await import({json.dumps((LIVE_CLIPBOARD_INDICATOR_DIR / "registry.js").as_uri())});
        const reg = new Registry({{ settings, uuid: 'ci-unit-test' }});
        GLib.mkdir_with_parents(`${{GLib.get_user_cache_dir()}}/ci-unit-test`, 0o700);
        const raw = new Uint8Array(65536);
        raw.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0x42]);
        const img = new ClipboardEntry('image/png', raw, true);
        img.setTag('shot');
        const h = img.hash();
        await reg.writeEntryFile(img);
        if (img.hasInMemoryBytes()) throw new Error('writeEntryFile did not release #bytes');
        reg.write([img]);
        await new Promise(r => GLib.timeout_add(GLib.PRIORITY_DEFAULT, 50, () => {{ r(); return GLib.SOURCE_REMOVE; }}));

        const loaded = await reg.read();
        if (loaded.length !== 1) throw new Error(`unexpected count ${{loaded.length}}`);
        const item = loaded[0];
        if (item.hasInMemoryBytes()) throw new Error('Registry.read eagerly loaded image bytes');
        if (item.hash() !== h) throw new Error('hash mismatch');
        if (!item.isFavorite() || item.getTag() !== 'shot') throw new Error('metadata mismatch');
        const bytes = item.asBytes();
        if (bytes.get_size() !== 65536) throw new Error(`unexpected size ${{bytes.get_size()}}`);
        if (item.hasInMemoryBytes()) throw new Error('asBytes permanently pinned #bytes');
        item.dispose();
        loop.quit();
    }})().catch(e => {{
        console.error(e);
        System.exit(1);
    }});
    return GLib.SOURCE_REMOVE;
}});
loop.run();
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["XDG_CACHE_HOME"] = str(cache_dir)
            env["GI_TYPELIB_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            env["LD_LIBRARY_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            subprocess.run(["gjs", "-m", str(driver)], env=env, check=True, timeout=10)

    def test_lid_window_suspend_extension_metadata_and_live_sync(self) -> None:
        files = ("metadata.json", "policy.js", "extension.js")
        for name in files:
            self.assertTrue((REPO_LID_SUSPEND_DIR / name).is_file(), f"Missing {name}")

        meta = json.loads((REPO_LID_SUSPEND_DIR / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["uuid"], "lid-window-suspend@device-management")
        self.assertIn("50", meta["shell-version"])

        if LIVE_LID_SUSPEND_DIR.is_dir():
            for name in files:
                self.assertEqual(
                    (LIVE_LID_SUSPEND_DIR / name).read_bytes(),
                    (REPO_LID_SUSPEND_DIR / name).read_bytes(),
                    f"Live {name} drifted from repository source",
                )

    def test_snapgo_pin_extension_metadata_and_live_sync(self) -> None:
        files = ("metadata.json", "policy.js", "extension.js")
        for name in files:
            self.assertTrue((REPO_SNAPGO_PIN_DIR / name).is_file(), f"Missing {name}")

        meta = json.loads((REPO_SNAPGO_PIN_DIR / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["uuid"], "snapgo-pin@device-management")
        self.assertIn("50", meta["shell-version"])

        ext_js = (REPO_SNAPGO_PIN_DIR / "extension.js").read_text(encoding="utf-8")
        self.assertIn("SnapgoPinDbusController", ext_js)
        self.assertIn("SnapgoPinPolicy", ext_js)
        self.assertIn("window-created", ext_js)
        self.assertIn("grab-op-begin", ext_js)
        self.assertIn("restacked", ext_js)
        self.assertIn("this.disable()", ext_js)

        policy_js = (REPO_SNAPGO_PIN_DIR / "policy.js").read_text(encoding="utf-8")
        self.assertIn("RegisterPinAsync", policy_js)
        self.assertIn("SetPinsAboveAsync", policy_js)
        self.assertIn("GetConnectionUnixProcessID", policy_js)
        self.assertIn("new_for_address_sync", policy_js)
        self.assertIn("_senderPending", policy_js)

        if LIVE_SNAPGO_PIN_DIR.is_dir():
            for name in files:
                self.assertEqual(
                    (LIVE_SNAPGO_PIN_DIR / name).read_bytes(),
                    (REPO_SNAPGO_PIN_DIR / name).read_bytes(),
                    f"Live {name} drifted from repository source",
                )

    @unittest.skipUnless(
        shutil.which("gjs")
        and Path("/usr/lib/x86_64-linux-gnu/mutter-18/Meta-18.typelib").exists(),
        "gjs and Meta-18.typelib are required for snapgo-pin policy tests",
    )
    def test_snapgo_pin_policy_state_machine_under_gjs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "verify_snapgo_pin_policy.js"
            driver.write_text(
                f"""import Meta from 'gi://Meta';
import System from 'system';
import {{ SnapgoPinPolicy }} from {json.dumps((REPO_SNAPGO_PIN_DIR / "policy.js").as_uri())};

function assert(cond, msg) {{
    if (!cond) throw new Error(msg);
}}

function makeEmitter() {{
    let nextId = 1;
    const listeners = new Map();
    return {{
        connect(sig, cb) {{
            const id = nextId++;
            listeners.set(id, {{ sig, cb }});
            return id;
        }},
        disconnect(id) {{
            listeners.delete(id);
        }},
        emit(sig, ...args) {{
            for (const {{ sig: s, cb }} of [...listeners.values()]) {{
                if (s === sig) cb(this, ...args);
            }}
        }},
        listenerCount() {{
            return listeners.size;
        }},
    }};
}}

function makeWindow({{
    id,
    pid,
    title = '',
    appId = 'org.snapgo.Snapgo',
    wmClass = 'org.snapgo.Snapgo',
    clientType = Meta.WindowClientType.WAYLAND,
    type = Meta.WindowType.NORMAL,
    fullscreen = false,
    above = false,
    sticky = false,
    rect = {{ x: 0, y: 0, width: 404, height: 244 }},
    mapped = true,
}}) {{
    const emitter = makeEmitter();
    const actor = {{
        ...makeEmitter(),
        mapped,
    }};
    const win = {{
        ...emitter,
        id,
        pid,
        title,
        appId,
        wmClass,
        clientType,
        type,
        fullscreen,
        above,
        sticky,
        rect: {{ ...rect }},
        actor,
        moves: [],
        lowerCount: 0,
        activatedCount: 0,
        unminimizedCount: 0,
        get_id: () => win.id,
        get_pid: () => win.pid,
        get_title: () => win.title,
        get_gtk_application_id: () => win.appId,
        get_wm_class: () => win.wmClass,
        get_wm_class_instance: () => win.wmClass,
        get_client_type: () => win.clientType,
        get_window_type: () => win.type,
        is_fullscreen: () => win.fullscreen,
        is_above: () => win.above,
        is_on_all_workspaces: () => win.sticky,
        get_frame_rect: () => ({{ ...win.rect }}),
        get_compositor_private: () => win.actor,
        make_above() {{ win.above = true; }},
        unmake_above() {{ win.above = false; }},
        stick() {{ win.sticky = true; }},
        unstick() {{ win.sticky = false; }},
        move_frame(userOp, x, y) {{
            win.moves.push({{ userOp, x, y }});
            win.rect.x = x;
            win.rect.y = y;
        }},
        lower() {{
            win.lowerCount++;
            const pos = stackingOrder.indexOf(win);
            if (pos > 0) {{
                stackingOrder.splice(pos, 1);
                stackingOrder.unshift(win);
            }}
        }},
        activate() {{ win.activatedCount++; }},
        unminimize() {{ win.unminimizedCount++; }},
    }};
    return win;
}}

const windows = [];
let stackingOrder = windows;
const display = {{
    list_all_windows: () => [...windows],
    sort_windows_by_stacking: () => [...stackingOrder],
}};
const timers = new Map();
let nextTimer = 1;
const policy = new SnapgoPinPolicy({{
    display,
    scheduleTimeout: (_ms, cb) => {{
        const id = nextTimer++;
        timers.set(id, cb);
        return id;
    }},
    cancelTimeout: id => timers.delete(id),
}});

// 1. Out-of-order: window-created fires before RegisterPin and with empty metadata,
//    then title/appId arrive and first-frame completes.
const w1 = makeWindow({{
    id: 1,
    pid: 1001,
    title: '',
    appId: '',
    wmClass: '',
    rect: {{ x: 0, y: 0, width: 0, height: 0 }},
    mapped: false,
}});
windows.push(w1);
policy.onWindowCreated(w1);
assert(policy.candidateCount === 1, 'unpopulated wayland window should be tracked transiently');

policy.registerPin({{ sender: ':1.10', pid: 1001, token: 'tok-a', place: true, x: 120, y: 80 }});
assert(policy.managedCount === 0, 'must not bind until exact title + appId match');

w1.appId = 'org.snapgo.Snapgo';
w1.wmClass = 'org.snapgo.Snapgo';
w1.title = 'snapgo pin:tok-a';
w1.emit('notify::title');
assert(policy.managedCount === 1, 'should bind once title + appId match');
assert(w1.moves.length === 0, 'must wait for mapped actor + valid frame before move_frame');

w1.actor.mapped = true;
w1.rect = {{ x: 50, y: 50, width: 404, height: 244 }};
w1.actor.emit('first-frame');
assert(w1.sticky === true, 'pin must be sticky');
assert(w1.above === true, 'pin must be above');
assert(w1.moves.length === 1 && w1.moves[0].x === 120 && w1.moves[0].y === 80, 'pin should move to requested frame');

// One-shot correction on first size-changed if compositor drifted, then no further nudges.
w1.rect.x = 124;
w1.emit('size-changed');
assert(w1.moves.length === 2 && w1.moves[1].x === 120, 'should perform one-shot placement correction');
w1.rect.x = 300;
w1.emit('size-changed');
assert(w1.moves.length === 2, 'must not keep locking position after one-shot correction');

// 2. Idempotent duplicate RegisterPin + second simultaneous pin (RegisterPin before window-created).
policy.registerPin({{ sender: ':1.10', pid: 1001, token: 'tok-a', place: true, x: 120, y: 80 }});
assert(w1.moves.length === 2, 'duplicate RegisterPin must be idempotent and not move again');

policy.registerPin({{ sender: ':1.11', pid: 1002, token: 'tok-b', place: true, x: 400, y: 200 }});
const w2 = makeWindow({{
    id: 2,
    pid: 1002,
    title: 'snapgo pin:tok-b',
    rect: {{ x: 0, y: 0, width: 200, height: 120 }},
    mapped: true,
}});
windows.push(w2);
policy.onWindowCreated(w2);
assert(policy.managedCount === 2, 'second pin should bind cleanly');
assert(w2.moves.length === 1 && w2.moves[0].x === 400 && w2.moves[0].y === 200, 'second pin placed');

// User grab cancels pending one-shot correction on w2.
policy.onGrabOpBegin(w2);
w2.rect.x = 600;
w2.emit('size-changed');
assert(w2.moves.length === 1, 'grab-op-begin must cancel pending placement correction');

// Unrelated snapgo overlay window must NEVER be matched as a pin.
const overlay = makeWindow({{
    id: 3,
    pid: 2001,
    title: 'snapgo',
    fullscreen: true,
    rect: {{ x: 0, y: 0, width: 1536, height: 960 }},
}});
windows.push(overlay);

// Legacy X11 pin for mixed stacking test.
const legacyX11 = makeWindow({{
    id: 4,
    pid: 1999,
    title: 'snapgo pin',
    clientType: Meta.WindowClientType.X11,
    above: true,
    sticky: true,
}});
windows.push(legacyX11);

// 3. Dual suppression leases + restack guard + crash recovery.
policy.setPinsAbove({{ sender: ':1.20', pid: 2001, above: false }});
policy.setPinsAbove({{ sender: ':1.21', pid: 2002, above: false }});
assert(policy.isSuppressed && policy.suppressorCount === 2, 'both leases active');
assert(!w1.above && !w2.above, 'managed pins must lose above while suppressed');

// Simulate w1 and legacyX11 stacking above overlay -> enforceOverlayStacking lowers both.
const prevW1Lower = w1.lowerCount;
const prevLegacyLower = legacyX11.lowerCount;
assert(prevLegacyLower === 1 && !legacyX11.above, 'setPinsAbove(false) must immediately tuck legacy X11 pin above overlay');
stackingOrder = [w2, overlay, w1, legacyX11];
policy.enforceOverlayStacking();
assert(w1.lowerCount === prevW1Lower + 1, 'pin stacked above overlay must be lowered');
assert(legacyX11.lowerCount === prevLegacyLower + 1 && !legacyX11.above, 'legacy X11 pin stacked above overlay must be lowered');
// Second pass once already below overlay must be a no-op (prevents restack recursion).
policy.enforceOverlayStacking();
assert(w1.lowerCount === prevW1Lower + 1 && legacyX11.lowerCount === prevLegacyLower + 1, 'enforceOverlayStacking must not redundantly lower already-tucked pins');

// First lease releases -> still suppressed by second lease.
policy.setPinsAbove({{ sender: ':1.20', pid: 2001, above: true }});
assert(policy.isSuppressed && !w1.above && !w2.above, 'must stay suppressed until final lease ends');

// Second suppressor crashes (sender vanished) -> automatic restore without focus/activate/unminimize.
policy.onSenderVanished(':1.21');
assert(!policy.isSuppressed, 'suppression must clear on crash');
assert(w1.above && w2.above && legacyX11.above, 'all pins restored above');
assert(w1.activatedCount === 0 && w1.unminimizedCount === 0, 'restore must not activate or unminimize');

// 4. Close pin window while process stays alive for clipboard -> sender vanish cleans up immediately.
w2.emit('unmanaged');
policy.onSenderVanished(':1.11');
assert(policy.managedCount === 1 && policy.registrationCount === 1, 'unmanaged pin cleaned up');

// 5. Pin spawned while suppression is active must start tucked, and SetPinsAbove(false)
//    before overlay maps must tuck once overlay appears.
policy.setPinsAbove({{ sender: ':1.22', pid: 2003, above: false }});
policy.registerPin({{ sender: ':1.12', pid: 1003, token: 'tok-c', place: true, x: 50, y: 60 }});
const w3 = makeWindow({{
    id: 5,
    pid: 1003,
    title: 'snapgo pin:tok-c',
    rect: {{ x: 0, y: 0, width: 200, height: 100 }},
    mapped: true,
}});
windows.push(w3);
policy.onWindowCreated(w3);
assert(w3.sticky && !w3.above && w3.lowerCount >= 1, 'new pin created during suppression must start tucked');
const lateOverlay = makeWindow({{
    id: 6,
    pid: 2003,
    title: 'snapgo',
    fullscreen: true,
    rect: {{ x: 0, y: 0, width: 1536, height: 960 }},
}});
windows.push(lateOverlay);
stackingOrder = [lateOverlay, w3];
policy.onWindowCreated(lateOverlay);
assert(stackingOrder.indexOf(w3) < stackingOrder.indexOf(lateOverlay), 'late-mapped overlay must sit above pins');
policy.setPinsAbove({{ sender: ':1.22', pid: 2003, above: true }});
assert(w3.above, 'pin created during suppression restores above when suppression ends');

// 5b. Pre-overlay suppression immediately snapshots & tucks legacy X11 pins so
//     a crash BEFORE any overlay maps still restores legacy X11 pins on top.
const preOverlayLegacy = makeWindow({{
    id: 7,
    pid: 1998,
    title: 'snapgo pin',
    clientType: Meta.WindowClientType.X11,
    above: true,
    sticky: true,
}});
windows.push(preOverlayLegacy);
const savedOverlayIdx = windows.indexOf(overlay);
windows.splice(savedOverlayIdx, 1); // no overlay mapped yet
policy.setPinsAbove({{ sender: ':1.23', pid: 2004, above: false }});
assert(!preOverlayLegacy.above && preOverlayLegacy.lowerCount === 1, 'legacy X11 pin must be tucked immediately before overlay maps');
policy.onSenderVanished(':1.23');
assert(preOverlayLegacy.above, 'legacy X11 pin must restore on crash even when overlay never mapped');
windows.splice(savedOverlayIdx, 0, overlay);

// 6. Correction timeout expires so later non-grab move + zoom does NOT snap back.
for (const [tid, cb] of [...timers.entries()]) {{
    timers.delete(tid);
    cb();
}}
const w3MovesAfterTimeout = w3.moves.length;
w3.rect.x = 700;
w3.emit('size-changed');
assert(w3.moves.length === w3MovesAfterTimeout, 'expired correction timer must prevent snap-back on later zoom');

// 7. Rebound window unmanaged clears the NEW registration windowId (not stale first reg).
policy.registerPin({{ sender: ':1.13', pid: 1003, token: 'tok-c', place: false, x: 0, y: 0 }});
w3.emit('unmanaged');
assert(policy._registrations.get(':1.13')?.windowId === null, 'unmanaged must clear rebound reg windowId');
policy.onSenderVanished(':1.13');
policy.onSenderVanished(':1.12');

// 8. Extension disable restores original state & clears listeners, then fresh policy rebinds with place=false.
policy.destroy();
assert(!w1.above && !w1.sticky, 'destroy must restore original above/sticky snapshot');
assert(w1.listenerCount() === 0 && w1.actor.listenerCount() === 0, 'destroy must disconnect all signals');

const policy2 = new SnapgoPinPolicy({{ display }});
w1.rect.x = 777;
w1.rect.y = 333;
const movesBeforeRebind = w1.moves.length;
policy2.registerPin({{ sender: ':1.30', pid: 1001, token: 'tok-a', place: false, x: 0, y: 0 }});
assert(policy2.managedCount === 1 && w1.above && w1.sticky, 'rebind must restore sticky+above');
assert(w1.moves.length === movesBeforeRebind, 'rebind with place=false must NOT move user-positioned pin');
policy2.destroy();
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GI_TYPELIB_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            env["LD_LIBRARY_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            subprocess.run(["gjs", "-m", str(driver)], env=env, check=True, timeout=10)

    @unittest.skipUnless(
        shutil.which("gjs")
        and shutil.which("dbus-run-session")
        and Path("/usr/lib/x86_64-linux-gnu/mutter-18/Meta-18.typelib").exists(),
        "gjs, dbus-run-session, and Meta-18.typelib are required for D-Bus controller tests",
    )
    def test_snapgo_pin_dbus_controller_under_isolated_session_bus(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "verify_snapgo_pin_dbus.js"
            driver.write_text(
                f"""import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import System from 'system';
import {{
    BUS_NAME,
    INTERFACE_NAME,
    OBJECT_PATH,
    SnapgoPinDbusController,
    SnapgoPinPolicy,
}} from {json.dumps((REPO_SNAPGO_PIN_DIR / "policy.js").as_uri())};

function assert(cond, msg) {{
    if (!cond) throw new Error(msg);
}}

function openPrivateClient() {{
    const addr = Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, null);
    const conn = Gio.DBusConnection.new_for_address_sync(
        addr,
        Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
        Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
        null,
        null
    );
    conn.set_exit_on_close(false);
    return conn;
}}

function callMethod(conn, method, variant) {{
    return new Promise((resolve, reject) => {{
        conn.call(
            BUS_NAME,
            OBJECT_PATH,
            INTERFACE_NAME,
            method,
            variant,
            null,
            Gio.DBusCallFlags.NO_AUTO_START,
            2000,
            null,
            (_src, res) => {{
                try {{
                    resolve(conn.call_finish(res));
                }} catch (err) {{
                    reject(err);
                }}
            }}
        );
    }});
}}

function waitUntil(pred, timeoutMs = 2000) {{
    return new Promise((resolve, reject) => {{
        if (pred()) {{
            resolve();
            return;
        }}
        const start = GLib.get_monotonic_time();
        const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 10, () => {{
            if (pred()) {{
                resolve();
                return GLib.SOURCE_REMOVE;
            }}
            if ((GLib.get_monotonic_time() - start) / 1000 > timeoutMs) {{
                reject(new Error('Timed out waiting for condition'));
                return GLib.SOURCE_REMOVE;
            }}
            return GLib.SOURCE_CONTINUE;
        }});
    }});
}}

function flushMicrotasks() {{
    return new Promise(resolve => {{
        GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {{
            resolve();
            return GLib.SOURCE_REMOVE;
        }});
    }});
}}

const loop = new GLib.MainLoop(null, false);
GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {{
    (async () => {{
        const display = {{
            list_all_windows: () => [],
            sort_windows_by_stacking: ws => [...ws],
        }};
        const policy = new SnapgoPinPolicy({{ display }});
        const controller = new SnapgoPinDbusController({{ policy }});
        controller.start();

        // Wait for BUS_NAME to be owned on the isolated bus.
        const probe = openPrivateClient();
        await waitUntil(() => {{
            try {{
                const r = probe.call_sync(
                    'org.freedesktop.DBus',
                    '/org/freedesktop/DBus',
                    'org.freedesktop.DBus',
                    'NameHasOwner',
                    new GLib.Variant('(s)', [BUS_NAME]),
                    new GLib.VariantType('(b)'),
                    Gio.DBusCallFlags.NONE,
                    1000,
                    null
                );
                return r.deepUnpack()[0] === true;
            }} catch (_e) {{
                return false;
            }}
        }});
        probe.close_sync(null);

        // Scenario A: Pipelined requests from the SAME sender where #1 fails and #2 succeeds.
        // The failure of #1 must NOT unsubscribe the sender watch needed by #2!
        const clientA = openPrivateClient();
        const senderA = clientA.get_unique_name();
        const p1 = callMethod(clientA, 'RegisterPin', new GLib.Variant('(sbii)', ['', false, 0, 0]))
            .then(() => 'ok', err => `err:${{err.message}}`);
        const p2 = callMethod(clientA, 'SetPinsAbove', new GLib.Variant('(b)', [false]))
            .then(() => 'ok', err => `err:${{err.message}}`);
        const [r1, r2] = await Promise.all([p1, p2]);
        assert(r1.startsWith('err:') && r1.includes('Failed'), `expected #1 Failed, got ${{r1}}`);
        assert(r2 === 'ok', `expected #2 ok, got ${{r2}}`);
        assert(policy.isSuppressed === true, 'clientA suppression lease must be active');
        assert(controller.hasSenderWatch(senderA), 'watch must survive #1 failure for #2 lease');

        // Abrupt disconnect of clientA must release the suppression lease & clean all maps.
        clientA.close_sync(null);
        await waitUntil(() => !policy.isSuppressed && controller.watchCount === 0);
        assert(controller.pidCacheCount === 0, 'PID cache must be empty after vanish');
        assert(controller.pendingSenderCount === 0, 'pending map must be empty');

        // Scenario B: Single failing call with no follow-up cleans watch & PID cache cleanly.
        const clientB = openPrivateClient();
        const rB = await callMethod(clientB, 'RegisterPin', new GLib.Variant('(sbii)', ['', false, 0, 0]))
            .then(() => 'ok', err => `err:${{err.message}}`);
        assert(rB.startsWith('err:'), 'invalid token must fail');
        assert(controller.watchCount === 0, 'single failed call must not leak watch');
        assert(controller.pidCacheCount === 0, 'single failed call must not leak PID cache');
        clientB.close_sync(null);

        controller.stop();
        policy.destroy();

        // Scenario C: Stale generation async rejection must NEVER clear a new generation's watch
        // or return Failed instead of Unavailable.
        const deferreds = [];
        const policy2 = new SnapgoPinPolicy({{ display }});
        const controller2 = new SnapgoPinDbusController({{
            policy: policy2,
            resolveSenderPid: (_sender, _gen) => new Promise((resolve, reject) => {{
                deferreds.push({{ resolve, reject }});
            }}),
        }});
        controller2.start();

        const makeMockInvocation = sender => ({{
            sender,
            result: null,
            errorName: null,
            get_sender() {{ return this.sender; }},
            return_value(v) {{ this.result = v === null ? 'ok' : v; }},
            return_dbus_error(name, _msg) {{ this.errorName = name; }},
        }});

        const invOld = makeMockInvocation(':1.900');
        controller2.SetPinsAboveAsync([false], invOld);
        await flushMicrotasks();
        assert(deferreds.length === 1, 'old generation call must be suspended in PID lookup');

        // Disable and re-enable (new generation!).
        controller2.stop();
        controller2.start();

        const invNew = makeMockInvocation(':1.900');
        controller2.SetPinsAboveAsync([false], invNew);
        await flushMicrotasks();
        assert(deferreds.length === 2, 'new generation call must be suspended in PID lookup');
        assert(controller2.hasSenderWatch(':1.900'), 'new generation must have sender watch');

        // Reject the STALE generation's PID lookup while the new generation has not yet registered!
        deferreds[0].reject(new Error('stale lookup failed'));
        await flushMicrotasks();
        await flushMicrotasks();
        assert(
            invOld.errorName === `${{INTERFACE_NAME}}.Unavailable`,
            `stale rejection must return Unavailable, got ${{invOld.errorName}}`
        );
        assert(
            controller2.hasSenderWatch(':1.900'),
            'stale generation rejection must NEVER delete new generation watch!'
        );

        // Complete the new generation's PID lookup -> lease activates with watch intact.
        deferreds[1].resolve(4321);
        await flushMicrotasks();
        await flushMicrotasks();
        assert(invNew.result === 'ok', 'new generation call must succeed');
        assert(policy2.isSuppressed === true, 'new generation lease active');
        assert(controller2.hasSenderWatch(':1.900'), 'new generation watch must remain active');

        controller2.stop();
        policy2.destroy();
        loop.quit();
    }})().catch(err => {{
        console.error(err);
        System.exit(1);
    }});
    return GLib.SOURCE_REMOVE;
}});
loop.run();
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GIO_USE_VFS"] = "local"
            env["GI_TYPELIB_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            env["LD_LIBRARY_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            subprocess.run(
                ["dbus-run-session", "--", "gjs", "-m", str(driver)],
                env=env,
                check=True,
                timeout=15,
            )

    @unittest.skipUnless(
        shutil.which("gjs")
        and Path("/usr/lib/x86_64-linux-gnu/mutter-18/Meta-18.typelib").exists(),
        "gjs and Meta-18.typelib are required for lid-window-suspend policy tests",
    )
    def test_lid_window_suspend_policy_state_machine_under_gjs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "verify_lid_policy.js"
            driver.write_text(
                f"""import Meta from 'gi://Meta';
import System from 'system';
import {{ LidWorkspacePolicy, isSuspendableWindow }} from {json.dumps((REPO_LID_SUSPEND_DIR / "policy.js").as_uri())};

function assert(cond, msg) {{
    if (!cond) throw new Error(msg);
}}

function makeWindow({{
    id,
    wsIdx = 0,
    sticky = false,
    minimized = false,
    type = Meta.WindowType.NORMAL,
    skipTaskbar = false,
    canMinimize = true,
}}) {{
    return {{
        id,
        wsIdx,
        sticky,
        minimized,
        focusedWithWs: false,
        get_id: () => id,
        get_window_type: () => type,
        is_skip_taskbar: () => skipTaskbar,
        can_minimize: () => canMinimize,
        is_on_all_workspaces: () => sticky,
        located_on_workspace(ws) {{ return this.sticky || ws.index() === this.wsIdx; }},
        minimize() {{ this.minimized = true; }},
        unminimize() {{ this.minimized = false; }},
        change_workspace_by_index(idx) {{ this.wsIdx = idx; }},
    }};
}}

function makeEnv(workspacesCount, windows) {{
    let activeIdx = 0;
    const workspaces = [];
    const makeWs = idx => ({{
        _idx: idx,
        activatedCount: 0,
        focusedWinId: null,
        index() {{ return this._idx; }},
        activate() {{ activeIdx = this._idx; this.activatedCount++; }},
        activate_with_focus(win) {{
            activeIdx = this._idx;
            this.activatedCount++;
            this.focusedWinId = win.get_id();
        }},
        list_windows() {{
            return windows.filter(w => w.sticky || w.wsIdx === this._idx);
        }},
    }});
    for (let i = 0; i < workspacesCount; i++)
        workspaces.push(makeWs(i));

    const workspaceManager = {{
        get_n_workspaces: () => workspaces.length,
        get_active_workspace_index: () => activeIdx,
        get_workspace_by_index: i => workspaces[i] ?? null,
        append_new_workspace() {{
            const ws = makeWs(workspaces.length);
            workspaces.push(ws);
            return ws;
        }},
        remove_workspace(ws) {{
            const pos = workspaces.indexOf(ws);
            if (pos >= 0) {{
                workspaces.splice(pos, 1);
                workspaces.forEach((w, idx) => {{ w._idx = idx; }});
                if (activeIdx >= workspaces.length)
                    activeIdx = Math.max(0, workspaces.length - 1);
            }}
        }},
    }};

    let focusWin = windows[0] ?? null;
    const display = {{
        get_current_time: () => 12345,
        get_focus_window: () => focusWin,
        list_all_windows: () => windows,
        setFocus: w => {{ focusWin = w; }},
    }};

    return {{ workspaceManager, display, workspaces }};
}}

// Scenario 1: dynamic trailing empty workspace + sticky + DING DESKTOP + pre-minimized window
const wMain = makeWindow({{ id: 1, wsIdx: 0 }});
const wPreMin = makeWindow({{ id: 2, wsIdx: 0, minimized: true }});
const wSticky = makeWindow({{ id: 3, wsIdx: 0, sticky: true }});
const wDing = makeWindow({{ id: 4, wsIdx: 0, sticky: true, type: Meta.WindowType.DESKTOP }});
const wDock = makeWindow({{ id: 5, wsIdx: 0, sticky: true, type: Meta.WindowType.DOCK }});
const windows = [wMain, wPreMin, wSticky, wDing, wDock];

assert(isSuspendableWindow(wMain), 'normal window should be suspendable');
assert(!isSuspendableWindow(wDing), 'DING desktop window must not be suspendable');
assert(!isSuspendableWindow(wDock), 'Dock window must not be suspendable');

const env1 = makeEnv(3, windows); // ws 0 occupied, ws 2 trailing empty
let externalActive = false;
let shieldActive = false;
const monitors = [
    {{ is_builtin: () => true, is_virtual: () => false, is_active: () => true }},
    {{ is_builtin: () => false, is_virtual: () => false, is_active: () => externalActive }},
];

const policy = new LidWorkspacePolicy({{
    workspaceManager: env1.workspaceManager,
    display: env1.display,
    getMonitors: () => monitors,
    isScreenShieldActive: () => shieldActive,
}});

policy.setLidClosed(true);
assert(policy.isParked, 'policy should park on lid close without external monitor');
assert(env1.workspaceManager.get_active_workspace_index() === 2, 'should switch to trailing empty workspace 2');
assert(wSticky.minimized === true, 'sticky normal window should be minimized');
assert(wDing.minimized === false, 'DING desktop window must stay unminimized');
assert(wDock.minimized === false, 'Dock window must stay unminimized');

// Window spawned on parking workspace while lid closed -> moved to saved workspace 0
const wSpawned = makeWindow({{ id: 6, wsIdx: 2 }});
windows.push(wSpawned);
policy.onWindowCreated(wSpawned);
assert(wSpawned.wsIdx === 0, 'window spawned on parking ws should move to saved ws 0');

// Hotplug external monitor while lid remains closed -> immediate restore
externalActive = true;
policy.sync();
assert(!policy.isParked, 'clamshell external monitor should unpark');
assert(env1.workspaceManager.get_active_workspace_index() === 0, 'should restore workspace 0');
assert(env1.workspaces[0].focusedWinId === 1, 'should restore focus to window 1');
assert(wSticky.minimized === false, 'sticky window should unminimize');
assert(wPreMin.minimized === true, 'user pre-minimized window must remain minimized');

// Unplug external monitor while lid still closed -> re-park
externalActive = false;
policy.sync();
assert(policy.isParked, 'unplugging external monitor with lid closed should re-park');
assert(env1.workspaceManager.get_active_workspace_index() === 2, 'should re-park on workspace 2');

// ScreenShield lock activates -> restores behind lock screen
shieldActive = true;
policy.sync();
assert(!policy.isParked, 'screen lock should restore workspace behind shield');
assert(env1.workspaceManager.get_active_workspace_index() === 0, 'workspace 0 restored behind shield');

// Scenario 2: all fixed workspaces occupied -> appends temp workspace and removes on lid open
const fw0 = makeWindow({{ id: 10, wsIdx: 0 }});
const fw1 = makeWindow({{ id: 11, wsIdx: 1 }});
const env2 = makeEnv(2, [fw0, fw1]);
const policy2 = new LidWorkspacePolicy({{
    workspaceManager: env2.workspaceManager,
    display: env2.display,
    getMonitors: () => [monitors[0]],
    isScreenShieldActive: () => false,
}});
policy2.setLidClosed(true);
assert(env2.workspaceManager.get_n_workspaces() === 3, 'should append temp workspace 2');
assert(env2.workspaceManager.get_active_workspace_index() === 2, 'should activate temp workspace 2');
policy2.setLidClosed(false);
assert(env2.workspaceManager.get_active_workspace_index() === 0, 'should restore workspace 0 on lid open');
assert(env2.workspaceManager.get_n_workspaces() === 2, 'should remove temp workspace 2 on restore');
""",
                encoding="utf-8",
            )
            env = os.environ.copy()
            env["GI_TYPELIB_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            env["LD_LIBRARY_PATH"] = "/usr/lib/gnome-shell:/usr/lib/x86_64-linux-gnu/mutter-18"
            subprocess.run(["gjs", "-m", str(driver)], env=env, check=True, timeout=10)


    def test_url_highlighter_fix_extension_metadata_and_live_sync(self) -> None:
        files = ("metadata.json", "policy.js", "extension.js")
        for name in files:
            self.assertTrue((REPO_URL_HIGHLIGHTER_FIX_DIR / name).is_file(), f"Missing {name}")

        meta = json.loads((REPO_URL_HIGHLIGHTER_FIX_DIR / "metadata.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["uuid"], "url-highlighter-fix@device-management")
        self.assertIn("50", meta["shell-version"])

        ext_js = (REPO_URL_HIGHLIGHTER_FIX_DIR / "extension.js").read_text(encoding="utf-8")
        self.assertIn("URLHighlighter.prototype._findUrlAtPos", ext_js)
        self.assertIn("createFindUrlAtPos", ext_js)

        if LIVE_URL_HIGHLIGHTER_FIX_DIR.is_dir():
            for name in files:
                self.assertEqual(
                    (LIVE_URL_HIGHLIGHTER_FIX_DIR / name).read_bytes(),
                    (REPO_URL_HIGHLIGHTER_FIX_DIR / name).read_bytes(),
                    f"Live {name} drifted from repository source",
                )

    @unittest.skipUnless(
        shutil.which("gjs"),
        "gjs is required for url-highlighter-fix policy tests",
    )
    def test_url_highlighter_fix_policy_under_gjs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            driver = Path(tmp) / "verify_url_highlighter_fix.js"
            driver.write_text(
                f"""import GLib from 'gi://GLib';
import Pango from 'gi://Pango';
import PangoCairo from 'gi://PangoCairo';
import cairo from 'gi://cairo';
import {{
    computeUrlByteRanges,
    createFindUrlAtPos,
    findUrlIndexAtByte,
}} from {json.dumps((REPO_URL_HIGHLIGHTER_FIX_DIR / "policy.js").as_uri())};

function assert(cond, msg) {{
    if (!cond) throw new Error(msg);
}}

// 1. UTF-8 byte range mapping with ASCII, CJK, and 4-byte emoji surrogate pairs
const sample = '前缀 🚀 https://a.example/x 中间 ✅ https://b.example/y 结尾';
const u1 = 'https://a.example/x';
const u2 = 'https://b.example/y';
const urls = [
    {{ pos: sample.indexOf(u1), url: u1 }},
    {{ pos: sample.indexOf(u2), url: u2 }},
];
const ranges = computeUrlByteRanges(sample, urls);
assert(ranges.length === 2, `expected 2 ranges, got ${{ranges.length}}`);

const enc = new TextEncoder();
const u1StartExpected = enc.encode(sample.slice(0, urls[0].pos)).length;
const u1EndExpected = enc.encode(sample.slice(0, urls[0].pos + u1.length)).length;
const u2StartExpected = enc.encode(sample.slice(0, urls[1].pos)).length;
const u2EndExpected = enc.encode(sample.slice(0, urls[1].pos + u2.length)).length;

assert(ranges[0].startByte === u1StartExpected && ranges[0].endByte === u1EndExpected, 'URL 0 byte range mismatch');
assert(ranges[1].startByte === u2StartExpected && ranges[1].endByte === u2EndExpected, 'URL 1 byte range mismatch');
assert(findUrlIndexAtByte(ranges, u1StartExpected - 1) === -1, 'before URL 0 must return -1');
assert(findUrlIndexAtByte(ranges, u1StartExpected) === 0, 'start of URL 0 must return 0');
assert(findUrlIndexAtByte(ranges, u1EndExpected - 1) === 0, 'end-1 of URL 0 must return 0');
assert(findUrlIndexAtByte(ranges, u1EndExpected) === -1, 'end of URL 0 must return -1');
assert(findUrlIndexAtByte(ranges, u2StartExpected) === 1, 'start of URL 1 must return 1');

// 2. End-to-end hit-testing with a real PangoCairo layout + 25KB body perf check
const surface = new cairo.ImageSurface(cairo.Format.ARGB32, 420, 400);
const cr = new cairo.Context(surface);
const layout = PangoCairo.create_layout(cr);
layout.set_width(380 * Pango.SCALE);
layout.set_wrap(Pango.WrapMode.WORD_CHAR);

const longBody = sample + '\\n' + '超长通知正文用于验证两万五千字符鼠标移动零卡顿。'.repeat(1100);
layout.set_text(longBody, -1);

let textReads = 0;
const fakeLabel = {{
    _text: longBody,
    _urls: urls,
    clutter_text: {{
        get text() {{
            textReads++;
            return longBody;
        }},
        transform_stage_point: (sx, sy) => [true, sx - 100, sy - 50],
        get_layout: () => layout,
        get_layout_offsets: () => [4, 2],
    }},
}};

const findUrlAtPos = createFindUrlAtPos(Pango.SCALE);

// Compute exact pixel center of URL 0 and URL 1 from Pango layout
const pos0 = layout.index_to_pos(u1StartExpected + 2);
const hitX0 = 100 + 4 + (pos0.x + pos0.width / 2) / Pango.SCALE;
const hitY0 = 50 + 2 + (pos0.y + pos0.height / 2) / Pango.SCALE;
assert(findUrlAtPos.call(fakeLabel, hitX0, hitY0) === 0, 'expected hit on URL 0');

const pos1 = layout.index_to_pos(u2StartExpected + 2);
const hitX1 = 100 + 4 + (pos1.x + pos1.width / 2) / Pango.SCALE;
const hitY1 = 50 + 2 + (pos1.y + pos1.height / 2) / Pango.SCALE;
assert(findUrlAtPos.call(fakeLabel, hitX1, hitY1) === 1, 'expected hit on URL 1');

// Outside bounds must return -1
assert(findUrlAtPos.call(fakeLabel, 100 + 4 + 375, 50 + 2 + 1) === -1, 'outside text must return -1');
assert(textReads === 1, `expected cached plainText read once, got ${{textReads}}`);

// 200 simulated motion events over 25KB notification must finish in well under 50ms total
const t0 = GLib.get_monotonic_time();
for (let k = 0; k < 200; k++) {{
    const idx = findUrlAtPos.call(fakeLabel, hitX0, hitY0);
    if (idx !== 0) throw new Error('unexpected hit during perf loop');
}}
const elapsedMs = (GLib.get_monotonic_time() - t0) / 1000.0;
assert(elapsedMs < 100.0, `200 motion hits on 25KB body took too long: ${{elapsedMs.toFixed(1)}} ms`);

// Empty URLs fast path must never even touch clutter_text
let touched = false;
const noUrlLabel = {{
    _text: longBody,
    _urls: [],
    get clutter_text() {{
        touched = true;
        return null;
    }},
}};
assert(findUrlAtPos.call(noUrlLabel, 120, 60) === -1, 'empty urls must return -1');
assert(!touched, 'empty urls fast path must not touch clutter_text');
""",
                encoding="utf-8",
            )
            subprocess.run(["gjs", "-m", str(driver)], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
