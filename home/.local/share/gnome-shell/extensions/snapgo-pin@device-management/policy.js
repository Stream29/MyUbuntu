import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';

export const BUS_NAME = 'org.snapgo.Pin1';
export const OBJECT_PATH = '/org/snapgo/Pin1';
export const INTERFACE_NAME = 'org.snapgo.Pin1';
export const APP_ID = 'org.snapgo.Snapgo';
export const PIN_TITLE_PREFIX = 'snapgo pin:';

export const IFACE_XML = `
<node>
  <interface name="${INTERFACE_NAME}">
    <method name="RegisterPin">
      <arg type="s" direction="in" name="token"/>
      <arg type="b" direction="in" name="place"/>
      <arg type="i" direction="in" name="x"/>
      <arg type="i" direction="in" name="y"/>
    </method>
    <method name="SetPinsAbove">
      <arg type="b" direction="in" name="above"/>
    </method>
  </interface>
</node>`;

const CANDIDATE_TIMEOUT_MS = 5000;
const CORRECTION_TIMEOUT_MS = 1500;

function safeCall(obj, method, ...args) {
    if (!obj || typeof obj[method] !== 'function')
        return undefined;
    try {
        return obj[method](...args);
    } catch (_e) {
        return undefined;
    }
}

function getWindowId(win) {
    const id = safeCall(win, 'get_id');
    return id !== undefined && id !== null ? id : win;
}

export function matchesSnapgoAppId(win) {
    if (!win)
        return false;
    const gtkAppId = safeCall(win, 'get_gtk_application_id') || '';
    const wmClass = safeCall(win, 'get_wm_class') || '';
    const wmInstance = safeCall(win, 'get_wm_class_instance') || '';
    return gtkAppId === APP_ID || wmClass === APP_ID || wmInstance === APP_ID;
}

export function isValidPinToken(token) {
    return typeof token === 'string' &&
        token.length > 0 &&
        token.length <= 128 &&
        !/[\r\n\0]/.test(token);
}

export function isWaylandPinWindow(win, registration) {
    if (!win || !registration)
        return false;
    if (safeCall(win, 'get_window_type') !== Meta.WindowType.NORMAL)
        return false;
    if (safeCall(win, 'get_client_type') !== Meta.WindowClientType.WAYLAND)
        return false;
    if (safeCall(win, 'get_pid') !== registration.pid)
        return false;
    if (!matchesSnapgoAppId(win))
        return false;
    return safeCall(win, 'get_title') === `${PIN_TITLE_PREFIX}${registration.token}`;
}

export function isSnapgoOverlayWindow(win, suppressorPids) {
    if (!win || !suppressorPids || suppressorPids.size === 0)
        return false;
    if (safeCall(win, 'get_window_type') !== Meta.WindowType.NORMAL)
        return false;
    if (!suppressorPids.has(safeCall(win, 'get_pid')))
        return false;
    if (!safeCall(win, 'is_fullscreen'))
        return false;
    if (!matchesSnapgoAppId(win))
        return false;
    return safeCall(win, 'get_title') === 'snapgo';
}

export function isLegacyX11PinWindow(win) {
    if (!win)
        return false;
    if (safeCall(win, 'get_window_type') !== Meta.WindowType.NORMAL)
        return false;
    if (safeCall(win, 'get_client_type') !== Meta.WindowClientType.X11)
        return false;
    const title = safeCall(win, 'get_title') || '';
    if (title !== 'snapgo pin' && !title.startsWith(PIN_TITLE_PREFIX))
        return false;
    const gtkAppId = safeCall(win, 'get_gtk_application_id') || '';
    const wmClass = safeCall(win, 'get_wm_class') || '';
    const wmInstance = safeCall(win, 'get_wm_class_instance') || '';
    return gtkAppId === APP_ID ||
        wmClass === APP_ID ||
        wmInstance === APP_ID ||
        wmClass.toLowerCase() === 'snapgo' ||
        wmInstance.toLowerCase() === 'snapgo';
}

function hasValidFrame(win) {
    const rect = safeCall(win, 'get_frame_rect');
    return Boolean(rect && rect.width > 0 && rect.height > 0);
}

function isReadyForPlacement(win) {
    const actor = safeCall(win, 'get_compositor_private');
    if (!actor)
        return false;
    if (actor.mapped === false)
        return false;
    return hasValidFrame(win);
}

/**
 * Pure state machine managing Snapgo native Wayland pins and overlay stacking.
 *
 * Timers and D-Bus I/O are injected so `gjs -m` tests can exercise every race
 * and failure path deterministically without a live GNOME Shell session.
 */
export class SnapgoPinPolicy {
    constructor({
        display,
        scheduleTimeout = null,
        cancelTimeout = null,
        candidateTimeoutMs = CANDIDATE_TIMEOUT_MS,
        correctionTimeoutMs = CORRECTION_TIMEOUT_MS,
    }) {
        this._display = display;
        this._scheduleTimeout = scheduleTimeout;
        this._cancelTimeout = cancelTimeout;
        this._candidateTimeoutMs = candidateTimeoutMs;
        this._correctionTimeoutMs = correctionTimeoutMs;

        // sender -> { sender, pid, token, place, x, y, windowId }
        this._registrations = new Map();
        // windowId -> ManagedEntry
        this._managed = new Map();
        // windowId -> CandidateTracker
        this._candidates = new Map();
        // sender -> { sender, pid }
        this._suppressors = new Map();
        // windowId -> { win, origAbove, unmanagedId }
        this._tuckedLegacy = new Map();
        this._enforcingStacking = false;
        this._destroyed = false;
    }

    get registrationCount() {
        return this._registrations.size;
    }

    get managedCount() {
        return this._managed.size;
    }

    get suppressorCount() {
        return this._suppressors.size;
    }

    get candidateCount() {
        return this._candidates.size;
    }

    get isSuppressed() {
        return this._suppressors.size > 0;
    }

    hasSender(sender) {
        return this._registrations.has(sender) || this._suppressors.has(sender);
    }

    scanExistingWindows() {
        if (this._destroyed)
            return;
        const windows = safeCall(this._display, 'list_all_windows') || [];
        for (const win of windows)
            this.onWindowCreated(win);
    }

    registerPin({ sender, pid, token, place, x, y }) {
        if (this._destroyed)
            throw new Error('SnapgoPinPolicy is destroyed');
        if (!sender || !Number.isInteger(pid) || pid <= 0)
            throw new Error('Invalid pin sender or pid');
        if (!isValidPinToken(token))
            throw new Error('Invalid pin token');

        const existing = this._registrations.get(sender);
        const reg = {
            sender,
            pid,
            token,
            place: Boolean(place),
            x: Math.trunc(Number(x) || 0),
            y: Math.trunc(Number(y) || 0),
            windowId: existing?.windowId ?? null,
        };
        this._registrations.set(sender, reg);

        // If this sender already owned a managed window with a different token,
        // detach the stale association cleanly before reconciling.
        if (existing && existing.windowId !== null && existing.token !== token) {
            const prev = this._managed.get(existing.windowId);
            if (prev && prev.sender === sender)
                this._releaseManagedWindow(existing.windowId, { restore: true });
            reg.windowId = null;
        }

        const windows = safeCall(this._display, 'list_all_windows') || [];
        for (const win of windows) {
            if (isWaylandPinWindow(win, reg)) {
                this._bindWindow(win, reg);
                return;
            }
            // Watch promising windows (same pid, normal Wayland) whose title/appId
            // may still be propagating.
            if (this._shouldTrackCandidate(win))
                this._trackCandidate(win);
        }
    }

    setPinsAbove({ sender, pid, above }) {
        if (this._destroyed)
            throw new Error('SnapgoPinPolicy is destroyed');
        if (!sender || !Number.isInteger(pid) || pid <= 0)
            throw new Error('Invalid suppressor sender or pid');

        const wasSuppressed = this._suppressors.size > 0;
        if (above) {
            this._suppressors.delete(sender);
        } else {
            this._suppressors.set(sender, { sender, pid });
        }
        const nowSuppressed = this._suppressors.size > 0;

        if (!wasSuppressed && nowSuppressed) {
            this._suppressAllPins();
        } else if (wasSuppressed && !nowSuppressed) {
            this._restoreAllPins();
        } else if (nowSuppressed) {
            this.enforceOverlayStacking();
        }
    }

    onSenderVanished(sender) {
        if (this._destroyed || !sender)
            return;

        const reg = this._registrations.get(sender);
        if (reg) {
            this._registrations.delete(sender);
            if (reg.windowId !== null) {
                const entry = this._managed.get(reg.windowId);
                if (entry && entry.sender === sender)
                    this._releaseManagedWindow(reg.windowId, { restore: false });
            }
        }

        if (this._suppressors.delete(sender) && this._suppressors.size === 0)
            this._restoreAllPins();
    }

    onWindowCreated(win) {
        if (this._destroyed || !win)
            return;

        // First see if it already matches any active registration.
        for (const reg of this._registrations.values()) {
            if (isWaylandPinWindow(win, reg)) {
                this._bindWindow(win, reg);
                return;
            }
        }

        if (this._shouldTrackCandidate(win))
            this._trackCandidate(win);

        if (this._suppressors.size > 0)
            this.enforceOverlayStacking();
    }

    onGrabOpBegin(win) {
        if (this._destroyed || !win)
            return;
        const entry = this._managed.get(getWindowId(win));
        if (!entry)
            return;
        entry.userGrabbed = true;
        this._clearPendingCorrection(entry);
    }

    enforceOverlayStacking() {
        if (this._destroyed || this._enforcingStacking || this._suppressors.size === 0)
            return;

        const allWindows = safeCall(this._display, 'list_all_windows') || [];
        const suppressorPids = new Set(
            Array.from(this._suppressors.values(), s => s.pid)
        );
        const overlays = allWindows.filter(w => isSnapgoOverlayWindow(w, suppressorPids));
        if (overlays.length === 0)
            return;

        const stacked = typeof this._display?.sort_windows_by_stacking === 'function'
            ? this._display.sort_windows_by_stacking(allWindows)
            : allWindows;

        const indexById = new Map();
        for (let i = 0; i < stacked.length; i++)
            indexById.set(getWindowId(stacked[i]), i);

        let minOverlayIdx = Infinity;
        for (const ov of overlays) {
            const idx = indexById.get(getWindowId(ov));
            if (idx !== undefined && idx < minOverlayIdx)
                minOverlayIdx = idx;
        }
        if (!Number.isFinite(minOverlayIdx))
            return;

        this._enforcingStacking = true;
        try {
            for (const [winId, entry] of this._managed.entries()) {
                const idx = indexById.get(winId);
                if (idx !== undefined && idx > minOverlayIdx) {
                    if (safeCall(entry.win, 'is_above'))
                        safeCall(entry.win, 'unmake_above');
                    safeCall(entry.win, 'lower');
                }
            }

            // Also guard against legacy XWayland pins popping above the overlay
            // (e.g., delayed 30ms/250ms EWMH placement from an older pin).
            for (const win of allWindows) {
                if (!isLegacyX11PinWindow(win))
                    continue;
                const winId = getWindowId(win);
                const idx = indexById.get(winId);
                if (idx === undefined || idx <= minOverlayIdx)
                    continue;
                this._tuckLegacyWindow(win);
            }
        } finally {
            this._enforcingStacking = false;
        }
    }

    destroy() {
        if (this._destroyed)
            return;
        this._destroyed = true;

        for (const winId of [...this._candidates.keys()])
            this._cleanupCandidate(winId);

        for (const winId of [...this._managed.keys()])
            this._releaseManagedWindow(winId, { restore: true });

        for (const winId of [...this._tuckedLegacy.keys()])
            this._restoreLegacyWindow(winId);

        this._registrations.clear();
        this._suppressors.clear();
    }

    _shouldTrackCandidate(win) {
        const winId = getWindowId(win);
        if (this._managed.has(winId) || this._candidates.has(winId))
            return false;
        if (safeCall(win, 'get_window_type') !== Meta.WindowType.NORMAL)
            return false;
        if (safeCall(win, 'get_client_type') !== Meta.WindowClientType.WAYLAND)
            return false;

        const pid = safeCall(win, 'get_pid');
        if (matchesSnapgoAppId(win))
            return true;
        for (const reg of this._registrations.values()) {
            if (reg.pid === pid)
                return true;
        }
        // Wayland metadata (gtk_application_id / title) may arrive slightly
        // after window-created; watch transiently when any registration exists
        // or when app identity has not populated yet.
        const gtkAppId = safeCall(win, 'get_gtk_application_id') || '';
        const wmClass = safeCall(win, 'get_wm_class') || '';
        return !gtkAppId && !wmClass;
    }

    _trackCandidate(win) {
        const winId = getWindowId(win);
        if (this._candidates.has(winId) || this._managed.has(winId))
            return;

        const tracker = {
            win,
            winSignals: [],
            actor: null,
            actorSignals: [],
            timeoutId: null,
        };
        this._candidates.set(winId, tracker);

        const tryReconcile = () => {
            if (this._destroyed || !this._candidates.has(winId))
                return;
            for (const reg of this._registrations.values()) {
                if (isWaylandPinWindow(win, reg)) {
                    this._cleanupCandidate(winId);
                    this._bindWindow(win, reg);
                    return;
                }
            }
            // If app identity is populated and definitely not Snapgo, drop early.
            const gtkAppId = safeCall(win, 'get_gtk_application_id') || '';
            const wmClass = safeCall(win, 'get_wm_class') || '';
            if ((gtkAppId || wmClass) && !matchesSnapgoAppId(win))
                this._cleanupCandidate(winId);
        };

        if (typeof win.connect === 'function') {
            for (const sig of [
                'notify::title',
                'notify::wm-class',
                'notify::gtk-application-id',
                'shown',
                'size-changed',
            ]) {
                try {
                    tracker.winSignals.push(win.connect(sig, tryReconcile));
                } catch (_e) {
                    // Signal may not exist on mock objects.
                }
            }
            try {
                tracker.winSignals.push(
                    win.connect('unmanaged', () => this._cleanupCandidate(winId))
                );
            } catch (_e) {}
        }

        const actor = safeCall(win, 'get_compositor_private');
        if (actor && typeof actor.connect === 'function') {
            tracker.actor = actor;
            try {
                tracker.actorSignals.push(actor.connect('first-frame', tryReconcile));
            } catch (_e) {}
        }

        if (this._scheduleTimeout && this._candidateTimeoutMs > 0) {
            tracker.timeoutId = this._scheduleTimeout(this._candidateTimeoutMs, () => {
                tracker.timeoutId = null;
                this._cleanupCandidate(winId);
            });
        }
    }

    _cleanupCandidate(winId) {
        const tracker = this._candidates.get(winId);
        if (!tracker)
            return;
        this._candidates.delete(winId);

        if (tracker.timeoutId !== null && this._cancelTimeout)
            this._cancelTimeout(tracker.timeoutId);

        for (const sigId of tracker.winSignals)
            safeCall(tracker.win, 'disconnect', sigId);
        if (tracker.actor) {
            for (const sigId of tracker.actorSignals)
                safeCall(tracker.actor, 'disconnect', sigId);
        }
    }

    _bindWindow(win, reg) {
        const winId = getWindowId(win);
        this._cleanupCandidate(winId);

        let entry = this._managed.get(winId);
        if (entry) {
            // Rebind (idempotent or extension/sender reconnect): keep original
            // snapshot intact and update current owner & placement desire.
            if (entry.sender !== reg.sender) {
                const oldReg = this._registrations.get(entry.sender);
                if (oldReg && oldReg.windowId === winId)
                    oldReg.windowId = null;
                entry.sender = reg.sender;
            }
            entry.token = reg.token;
            entry.reg = reg;
            if (!reg.place)
                this._clearPendingCorrection(entry);
            reg.windowId = winId;
            this._reconcileManagedWindow(entry, false);
            return;
        }

        entry = {
            winId,
            win,
            sender: reg.sender,
            token: reg.token,
            reg,
            origAbove: Boolean(safeCall(win, 'is_above')),
            origSticky: Boolean(safeCall(win, 'is_on_all_workspaces')),
            appliedInitial: false,
            placed: false,
            pendingCorrection: false,
            correctionTimeoutId: null,
            userGrabbed: false,
            winSignals: [],
            actor: null,
            actorSignals: [],
        };
        this._managed.set(winId, entry);
        reg.windowId = winId;

        if (typeof win.connect === 'function') {
            try {
                entry.winSignals.push(
                    win.connect('shown', () => this._reconcileManagedWindow(entry, false))
                );
            } catch (_e) {}
            try {
                entry.winSignals.push(
                    win.connect('size-changed', () => this._reconcileManagedWindow(entry, true))
                );
            } catch (_e) {}
            try {
                entry.winSignals.push(
                    win.connect('unmanaged', () => {
                        if (entry.reg && entry.reg.windowId === winId)
                            entry.reg.windowId = null;
                        this._releaseManagedWindow(winId, { restore: false });
                    })
                );
            } catch (_e) {}
        }

        this._attachActorFirstFrame(entry);
        this._reconcileManagedWindow(entry, false);
    }

    _attachActorFirstFrame(entry) {
        if (entry.actor)
            return;
        const actor = safeCall(entry.win, 'get_compositor_private');
        if (!actor || typeof actor.connect !== 'function')
            return;
        entry.actor = actor;
        try {
            entry.actorSignals.push(
                actor.connect('first-frame', () => this._reconcileManagedWindow(entry, false))
            );
        } catch (_e) {}
    }

    _reconcileManagedWindow(entry, fromSizeChanged) {
        if (this._destroyed || !this._managed.has(entry.winId))
            return;

        this._attachActorFirstFrame(entry);

        if (!isReadyForPlacement(entry.win))
            return;

        // Always keep pin sticky across workspaces once mapped.
        if (!safeCall(entry.win, 'is_on_all_workspaces'))
            safeCall(entry.win, 'stick');

        // Initial placement (only once, and never when place === false or user grabbed).
        if (entry.reg.place && !entry.placed && !entry.userGrabbed) {
            safeCall(entry.win, 'move_frame', false, entry.reg.x, entry.reg.y);
            entry.placed = true;
            entry.pendingCorrection = true;
            if (this._scheduleTimeout && this._correctionTimeoutMs > 0) {
                entry.correctionTimeoutId = this._scheduleTimeout(
                    this._correctionTimeoutMs,
                    () => {
                        entry.correctionTimeoutId = null;
                        entry.pendingCorrection = false;
                    }
                );
            }
        } else if (fromSizeChanged && entry.pendingCorrection && !entry.userGrabbed) {
            const rect = safeCall(entry.win, 'get_frame_rect');
            if (rect && rect.width > 0 && rect.height > 0) {
                this._clearPendingCorrection(entry);
                if (rect.x !== entry.reg.x || rect.y !== entry.reg.y)
                    safeCall(entry.win, 'move_frame', false, entry.reg.x, entry.reg.y);
            }
        }

        // Apply stacking state according to active suppression leases.
        if (this._suppressors.size > 0) {
            if (safeCall(entry.win, 'is_above'))
                safeCall(entry.win, 'unmake_above');
            safeCall(entry.win, 'lower');
        } else {
            if (!safeCall(entry.win, 'is_above'))
                safeCall(entry.win, 'make_above');
        }

        entry.appliedInitial = true;
    }

    _suppressAllPins() {
        for (const entry of this._managed.values()) {
            if (safeCall(entry.win, 'is_above'))
                safeCall(entry.win, 'unmake_above');
            safeCall(entry.win, 'lower');
        }
        // Snapshot & tuck any pre-existing legacy X11 pins immediately (even
        // before the capture overlay maps) so a crash restores them cleanly.
        const allWindows = safeCall(this._display, 'list_all_windows') || [];
        for (const win of allWindows) {
            if (isLegacyX11PinWindow(win))
                this._tuckLegacyWindow(win);
        }
        this.enforceOverlayStacking();
    }

    _restoreAllPins() {
        for (const entry of this._managed.values()) {
            if (!isReadyForPlacement(entry.win))
                continue;
            if (!safeCall(entry.win, 'is_above'))
                safeCall(entry.win, 'make_above');
        }
        for (const winId of [...this._tuckedLegacy.keys()])
            this._restoreLegacyWindow(winId);
    }

    _tuckLegacyWindow(win) {
        const winId = getWindowId(win);
        if (!this._tuckedLegacy.has(winId)) {
            const origAbove = Boolean(safeCall(win, 'is_above'));
            let unmanagedId = 0;
            if (typeof win.connect === 'function') {
                try {
                    unmanagedId = win.connect('unmanaged', () => {
                        this._tuckedLegacy.delete(winId);
                    });
                } catch (_e) {}
            }
            this._tuckedLegacy.set(winId, { win, origAbove, unmanagedId });
        }
        if (safeCall(win, 'is_above'))
            safeCall(win, 'unmake_above');
        safeCall(win, 'lower');
    }

    _restoreLegacyWindow(winId) {
        const item = this._tuckedLegacy.get(winId);
        if (!item)
            return;
        this._tuckedLegacy.delete(winId);
        if (item.unmanagedId)
            safeCall(item.win, 'disconnect', item.unmanagedId);
        if (item.origAbove && !safeCall(item.win, 'is_above'))
            safeCall(item.win, 'make_above');
    }

    _clearPendingCorrection(entry) {
        entry.pendingCorrection = false;
        if (entry.correctionTimeoutId !== null && this._cancelTimeout) {
            this._cancelTimeout(entry.correctionTimeoutId);
            entry.correctionTimeoutId = null;
        }
    }

    _releaseManagedWindow(winId, { restore }) {
        const entry = this._managed.get(winId);
        if (!entry)
            return;
        this._managed.delete(winId);
        this._clearPendingCorrection(entry);

        for (const sigId of entry.winSignals)
            safeCall(entry.win, 'disconnect', sigId);
        if (entry.actor) {
            for (const sigId of entry.actorSignals)
                safeCall(entry.actor, 'disconnect', sigId);
        }

        if (restore) {
            const curAbove = Boolean(safeCall(entry.win, 'is_above'));
            if (curAbove !== entry.origAbove) {
                if (entry.origAbove)
                    safeCall(entry.win, 'make_above');
                else
                    safeCall(entry.win, 'unmake_above');
            }
            const curSticky = Boolean(safeCall(entry.win, 'is_on_all_workspaces'));
            if (curSticky !== entry.origSticky) {
                if (entry.origSticky)
                    safeCall(entry.win, 'stick');
                else
                    safeCall(entry.win, 'unstick');
            }
        }
    }
}

/**
 * Private-connection D-Bus service controller for `org.snapgo.Pin1`.
 *
 * Kept in `policy.js` (using only GI Gio/GLib) so standalone `gjs -m` tests
 * can run real isolated `dbus-run-session` integration tests covering sender
 * watch lifetime, pipelined per-sender request queues, disconnect cleanup, and
 * cross-generation disable/enable isolation.
 */
export class SnapgoPinDbusController {
    constructor({ policy, busAddress = null, resolveSenderPid = null }) {
        this._policy = policy;
        this._busAddress = busAddress;
        this._customResolveSenderPid = resolveSenderPid;
        this._generation = 0;
        this._active = false;

        this._dbusConn = null;
        this._dbusImpl = null;
        this._ownerId = 0;
        this._senderQueues = null;
        this._senderPids = null;
        this._senderPending = null;
        this._senderWatches = null;
    }

    get generation() {
        return this._generation;
    }

    get watchCount() {
        return this._senderWatches?.size ?? 0;
    }

    get pidCacheCount() {
        return this._senderPids?.size ?? 0;
    }

    get pendingSenderCount() {
        return this._senderPending?.size ?? 0;
    }

    hasSenderWatch(sender) {
        return Boolean(this._senderWatches?.has(sender));
    }

    start() {
        this._generation += 1;
        this._active = true;
        this._senderQueues = new Map();
        this._senderPids = new Map();
        this._senderPending = new Map();
        this._senderWatches = new Map();

        try {
            // Use a dedicated private session bus connection so stop()/disable()
            // drops our unique bus owner cleanly without touching GNOME Shell's
            // shared bus.
            const busAddress = this._busAddress ??
                Gio.dbus_address_get_for_bus_sync(Gio.BusType.SESSION, null);
            this._dbusConn = Gio.DBusConnection.new_for_address_sync(
                busAddress,
                Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT |
                Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION,
                null,
                null
            );
            this._dbusConn.set_exit_on_close(false);

            this._dbusImpl = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
            this._dbusImpl.export(this._dbusConn, OBJECT_PATH);

            this._ownerId = Gio.bus_own_name_on_connection(
                this._dbusConn,
                BUS_NAME,
                Gio.BusNameOwnerFlags.NONE,
                null,
                null
            );
        } catch (err) {
            this.stop();
            throw err;
        }
    }

    stop() {
        this._generation += 1;
        this._active = false;

        if (this._senderWatches && this._dbusConn) {
            for (const subId of this._senderWatches.values()) {
                try {
                    this._dbusConn.signal_unsubscribe(subId);
                } catch (_e) {}
            }
            this._senderWatches.clear();
        }
        this._senderWatches = null;
        this._senderQueues?.clear();
        this._senderQueues = null;
        this._senderPids?.clear();
        this._senderPids = null;
        this._senderPending?.clear();
        this._senderPending = null;

        if (this._ownerId) {
            try {
                Gio.bus_unown_name(this._ownerId);
            } catch (_e) {}
            this._ownerId = 0;
        }

        if (this._dbusImpl) {
            try {
                this._dbusImpl.unexport();
            } catch (_e) {}
            this._dbusImpl = null;
        }

        if (this._dbusConn) {
            try {
                if (!this._dbusConn.is_closed())
                    this._dbusConn.close_sync(null);
            } catch (_e) {}
            this._dbusConn = null;
        }
    }

    _ensureSenderWatch(sender, generation) {
        if (
            !this._active ||
            this._generation !== generation ||
            !this._dbusConn ||
            !this._senderWatches ||
            this._senderWatches.has(sender)
        )
            return;

        // Watch NameOwnerChanged BEFORE resolving PID so a disconnect racing
        // with GetConnectionUnixProcessID is always observed and serialized.
        const subId = this._dbusConn.signal_subscribe(
            'org.freedesktop.DBus',
            'org.freedesktop.DBus',
            'NameOwnerChanged',
            '/org/freedesktop/DBus',
            sender,
            Gio.DBusSignalFlags.NONE,
            (_conn, _busSender, _path, _iface, _sig, params) => {
                if (!this._active || this._generation !== generation)
                    return;
                const [name, _oldOwner, newOwner] = params.deepUnpack();
                if (name === sender && !newOwner) {
                    this._enqueueForSender(sender, generation, async stale => {
                        if (stale || !this._active || this._generation !== generation)
                            return;
                        this._unwatchSender(sender, generation);
                        this._senderPids?.delete(sender);
                        this._policy?.onSenderVanished(sender);
                    });
                }
            }
        );
        this._senderWatches.set(sender, subId);
    }

    _unwatchSender(sender, generation) {
        if (this._generation !== generation || !this._senderWatches)
            return;
        const subId = this._senderWatches.get(sender);
        if (subId !== undefined) {
            this._senderWatches.delete(sender);
            try {
                this._dbusConn?.signal_unsubscribe(subId);
            } catch (_e) {}
        }
    }

    _enqueueForSender(sender, generation, task) {
        const queues = this._senderQueues;
        const prev = queues?.get(sender) ?? Promise.resolve();
        const next = prev
            .catch(() => {})
            .then(async () => {
                await task(!this._active || this._generation !== generation);
            })
            .finally(() => {
                if (this._generation === generation && queues?.get(sender) === next)
                    queues.delete(sender);
            });
        queues?.set(sender, next);
        return next;
    }

    _cleanupUnusedSender(sender, generation) {
        if (!this._active || this._generation !== generation)
            return;
        // Keep the watch alive whenever other requests from this sender are
        // still queued behind the finishing request.
        if ((this._senderPending?.get(sender) ?? 0) > 0)
            return;
        if (!this._policy?.hasSender(sender)) {
            this._unwatchSender(sender, generation);
            this._senderPids?.delete(sender);
        }
    }

    _resolveSenderPid(sender, generation) {
        if (!this._active || this._generation !== generation)
            return Promise.reject(new Error('Extension disabled'));

        const cached = this._senderPids?.get(sender);
        if (cached !== undefined)
            return Promise.resolve(cached);

        if (this._customResolveSenderPid) {
            return Promise.resolve()
                .then(() => this._customResolveSenderPid(sender, generation))
                .then(pid => {
                    if (!this._active || this._generation !== generation)
                        throw new Error('Extension disabled');
                    this._senderPids?.set(sender, pid);
                    return pid;
                });
        }

        const conn = this._dbusConn;
        if (!conn || conn.is_closed())
            return Promise.reject(new Error('D-Bus connection closed'));

        return new Promise((resolve, reject) => {
            conn.call(
                'org.freedesktop.DBus',
                '/org/freedesktop/DBus',
                'org.freedesktop.DBus',
                'GetConnectionUnixProcessID',
                new GLib.Variant('(s)', [sender]),
                new GLib.VariantType('(u)'),
                Gio.DBusCallFlags.NONE,
                1000,
                null,
                (_source, res) => {
                    try {
                        const reply = conn.call_finish(res);
                        if (!this._active || this._generation !== generation) {
                            reject(new Error('Extension disabled'));
                            return;
                        }
                        const [pid] = reply.deepUnpack();
                        this._senderPids?.set(sender, pid);
                        resolve(pid);
                    } catch (err) {
                        reject(err);
                    }
                }
            );
        });
    }

    _handleSenderRequest(invocation, handler) {
        const generation = this._generation;
        const sender = invocation.get_sender();
        const pendingMap = this._senderPending;

        if (!this._active || !pendingMap || !this._policy) {
            invocation.return_dbus_error(
                `${INTERFACE_NAME}.Unavailable`,
                'Extension is shutting down'
            );
            return;
        }

        pendingMap.set(sender, (pendingMap.get(sender) ?? 0) + 1);
        this._ensureSenderWatch(sender, generation);

        this._enqueueForSender(sender, generation, async stale => {
            try {
                if (stale || !this._active || this._generation !== generation || !this._policy) {
                    invocation.return_dbus_error(
                        `${INTERFACE_NAME}.Unavailable`,
                        'Extension is shutting down'
                    );
                    return;
                }
                this._ensureSenderWatch(sender, generation);
                const pid = await this._resolveSenderPid(sender, generation);
                if (!this._active || this._generation !== generation || !this._policy) {
                    invocation.return_dbus_error(
                        `${INTERFACE_NAME}.Unavailable`,
                        'Extension is shutting down'
                    );
                    return;
                }
                handler({ sender, pid });
                invocation.return_value(null);
            } catch (err) {
                if (!this._active || this._generation !== generation || !this._policy) {
                    invocation.return_dbus_error(
                        `${INTERFACE_NAME}.Unavailable`,
                        'Extension is shutting down'
                    );
                } else {
                    invocation.return_dbus_error(
                        `${INTERFACE_NAME}.Failed`,
                        String(err?.message ?? err)
                    );
                }
            } finally {
                if (this._generation === generation) {
                    const remaining = (pendingMap.get(sender) ?? 1) - 1;
                    if (remaining > 0)
                        pendingMap.set(sender, remaining);
                    else
                        pendingMap.delete(sender);
                    this._cleanupUnusedSender(sender, generation);
                }
            }
        });
    }

    RegisterPinAsync(params, invocation) {
        const [token, place, x, y] = params;
        this._handleSenderRequest(invocation, ({ sender, pid }) => {
            this._policy.registerPin({ sender, pid, token, place, x, y });
        });
    }

    SetPinsAboveAsync(params, invocation) {
        const [above] = params;
        this._handleSenderRequest(invocation, ({ sender, pid }) => {
            this._policy.setPinsAbove({ sender, pid, above: Boolean(above) });
        });
    }
}
