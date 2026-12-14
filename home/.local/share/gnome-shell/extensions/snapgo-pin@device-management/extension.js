import GLib from 'gi://GLib';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

import {
    SnapgoPinDbusController,
    SnapgoPinPolicy,
} from './policy.js';

export default class SnapgoPinExtension extends Extension {
    enable() {
        this._generation = (this._generation ?? 0) + 1;
        const generation = this._generation;

        this._timeoutIds = new Set();
        this._restackIdleId = 0;

        this._policy = new SnapgoPinPolicy({
            display: global.display,
            scheduleTimeout: (ms, callback) => {
                const id = GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
                    this._timeoutIds?.delete(id);
                    if (this._generation === generation)
                        callback();
                    return GLib.SOURCE_REMOVE;
                });
                this._timeoutIds.add(id);
                return id;
            },
            cancelTimeout: id => {
                if (this._timeoutIds?.delete(id))
                    GLib.Source.remove(id);
            },
        });

        try {
            // Subscribe to window lifecycle BEFORE scanning existing windows so no
            // newly mapped pin can slip between scan and connect.
            this._windowCreatedId = global.display.connect('window-created', (_display, win) => {
                if (this._generation !== generation)
                    return;
                this._policy?.onWindowCreated(win);
                this._scheduleRestackCheck(generation);
            });

            this._grabOpBeginId = global.display.connect('grab-op-begin', (_display, win) => {
                if (this._generation !== generation)
                    return;
                this._policy?.onGrabOpBegin(win);
            });

            this._restackedId = global.display.connect('restacked', () => {
                if (this._generation !== generation)
                    return;
                this._scheduleRestackCheck(generation);
            });

            this._policy.scanExistingWindows();

            this._dbusController = new SnapgoPinDbusController({
                policy: this._policy,
            });
            this._dbusController.start();
        } catch (err) {
            this.disable();
            throw err;
        }
    }

    disable() {
        this._generation = (this._generation ?? 0) + 1;

        if (this._restackIdleId) {
            GLib.Source.remove(this._restackIdleId);
            this._restackIdleId = 0;
        }

        if (this._timeoutIds) {
            for (const id of this._timeoutIds)
                GLib.Source.remove(id);
            this._timeoutIds.clear();
            this._timeoutIds = null;
        }

        if (this._windowCreatedId) {
            global.display.disconnect(this._windowCreatedId);
            this._windowCreatedId = 0;
        }
        if (this._grabOpBeginId) {
            global.display.disconnect(this._grabOpBeginId);
            this._grabOpBeginId = 0;
        }
        if (this._restackedId) {
            global.display.disconnect(this._restackedId);
            this._restackedId = 0;
        }

        this._dbusController?.stop();
        this._dbusController = null;

        this._policy?.destroy();
        this._policy = null;
    }

    _scheduleRestackCheck(generation) {
        if (this._restackIdleId || !this._policy?.isSuppressed)
            return;
        this._restackIdleId = GLib.idle_add(GLib.PRIORITY_DEFAULT_IDLE, () => {
            this._restackIdleId = 0;
            if (this._generation === generation)
                this._policy?.enforceOverlayStacking();
            return GLib.SOURCE_REMOVE;
        });
    }
}
