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


if __name__ == "__main__":
    unittest.main()
