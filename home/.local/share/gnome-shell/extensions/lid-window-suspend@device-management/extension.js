import Gio from 'gi://Gio';
import GLib from 'gi://GLib';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {LidWorkspacePolicy} from './policy.js';

const LOGIN1_BUS_NAME = 'org.freedesktop.login1';
const LOGIN1_OBJECT_PATH = '/org/freedesktop/login1';
const LOGIN1_MANAGER_IFACE = 'org.freedesktop.login1.Manager';

export default class LidWindowSuspendExtension extends Extension {
    enable() {
        this._monitorManager = global.backend.get_monitor_manager();
        this._pendingIdleIds = new Set();

        this._policy = new LidWorkspacePolicy({
            workspaceManager: global.workspace_manager,
            display: global.display,
            getMonitors: () => this._monitorManager.get_monitors(),
            isScreenShieldActive: () =>
                Boolean(Main.screenShield?.active || Main.screenShield?.locked),
        });

        this._monitorsChangedId = this._monitorManager.connect('monitors-changed', () => {
            this._policy?.sync();
        });

        this._shieldSignalIds = [];
        if (Main.screenShield) {
            for (const sig of ['active-changed', 'locked-changed']) {
                this._shieldSignalIds.push(
                    Main.screenShield.connect(sig, () => this._policy?.sync())
                );
            }
        }

        this._windowCreatedId = global.display.connect('window-created', (_display, win) => {
            const idleId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
                this._pendingIdleIds?.delete(idleId);
                this._policy?.onWindowCreated(win);
                return GLib.SOURCE_REMOVE;
            });
            this._pendingIdleIds.add(idleId);
        });

        this._cancellable = new Gio.Cancellable();
        this._loginProxy = null;
        this._loginPropsId = 0;

        Gio.DBusProxy.new_for_bus(
            Gio.BusType.SYSTEM,
            Gio.DBusProxyFlags.DO_NOT_AUTO_START,
            null,
            LOGIN1_BUS_NAME,
            LOGIN1_OBJECT_PATH,
            LOGIN1_MANAGER_IFACE,
            this._cancellable,
            (_source, res) => {
                let proxy;
                try {
                    proxy = Gio.DBusProxy.new_for_bus_finish(res);
                } catch (err) {
                    if (!err.matches?.(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        console.error(`[lid-window-suspend] Failed to connect login1: ${err}`);
                    return;
                }
                if (!this._policy)
                    return;

                this._loginProxy = proxy;
                this._loginPropsId = proxy.connect('g-properties-changed', (_p, changed) => {
                    if (changed.lookup_value('LidClosed', null) !== null)
                        this._syncFromLoginProxy();
                });
                this._syncFromLoginProxy();
            }
        );
    }

    _syncFromLoginProxy() {
        const variant = this._loginProxy?.get_cached_property('LidClosed');
        if (variant !== null && variant !== undefined)
            this._policy?.setLidClosed(variant.unpack());
    }

    disable() {
        this._cancellable?.cancel();
        this._cancellable = null;

        if (this._pendingIdleIds) {
            for (const idleId of this._pendingIdleIds)
                GLib.Source.remove(idleId);
            this._pendingIdleIds.clear();
            this._pendingIdleIds = null;
        }

        if (this._loginProxy && this._loginPropsId) {
            this._loginProxy.disconnect(this._loginPropsId);
            this._loginPropsId = 0;
        }
        this._loginProxy = null;

        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = 0;
        }

        if (Main.screenShield && this._shieldSignalIds) {
            for (const id of this._shieldSignalIds)
                Main.screenShield.disconnect(id);
        }
        this._shieldSignalIds = null;

        if (this._monitorManager && this._monitorsChangedId) {
            this._monitorManager.disconnect(this._monitorsChangedId);
            this._monitorsChangedId = 0;
        }
        this._monitorManager = null;

        this._policy?.destroy();
        this._policy = null;
    }
}
