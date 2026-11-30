import Meta from 'gi://Meta';

const SUSPENDABLE_WINDOW_TYPES = new Set([
    Meta.WindowType.NORMAL,
    Meta.WindowType.DIALOG,
    Meta.WindowType.MODAL_DIALOG,
    Meta.WindowType.UTILITY,
]);

export function isSuspendableWindow(win) {
    return Boolean(
        win &&
        SUSPENDABLE_WINDOW_TYPES.has(win.get_window_type()) &&
        !win.is_skip_taskbar() &&
        win.can_minimize()
    );
}

export class LidWorkspacePolicy {
    #workspaceManager;
    #display;
    #getMonitors;
    #isScreenShieldActive;
    #lidClosed = false;
    #parked = null;

    constructor({workspaceManager, display, getMonitors, isScreenShieldActive}) {
        this.#workspaceManager = workspaceManager;
        this.#display = display;
        this.#getMonitors = getMonitors;
        this.#isScreenShieldActive = isScreenShieldActive;
    }

    get isParked() {
        return this.#parked !== null;
    }

    hasExternalMonitor() {
        return this.#getMonitors().some(
            monitor => !monitor.is_builtin() && !monitor.is_virtual() && monitor.is_active()
        );
    }

    shouldPark() {
        return this.#lidClosed && !this.hasExternalMonitor() && !this.#isScreenShieldActive();
    }

    setLidClosed(closed) {
        this.#lidClosed = Boolean(closed);
        this.sync();
    }

    sync() {
        if (this.shouldPark()) {
            if (!this.#parked)
                this.#park();
            else
                this.#parkStrayStickyWindows();
        } else if (this.#parked) {
            this.#restore();
        }
    }

    onWindowCreated(win) {
        if (!this.#parked || !isSuspendableWindow(win))
            return;

        if (win.is_on_all_workspaces()) {
            if (!win.minimized) {
                this.#parked.minimizedStickyIds.add(win.get_id());
                win.minimize();
            }
            return;
        }

        const parkingWs = this.#workspaceManager.get_workspace_by_index(
            this.#parked.parkingWorkspaceIndex
        );
        if (!parkingWs || !win.located_on_workspace(parkingWs))
            return;

        const maxIdx = Math.max(0, this.#workspaceManager.get_n_workspaces() - 1);
        const targetIdx = Math.min(Math.max(0, this.#parked.savedWorkspaceIndex), maxIdx);
        if (targetIdx !== this.#parked.parkingWorkspaceIndex)
            win.change_workspace_by_index(targetIdx, false);
    }

    destroy() {
        this.#restore();
    }

    #hasVisibleWorkspaceWindows(ws, allWindows) {
        return allWindows.some(
            win =>
                !win.is_on_all_workspaces() &&
                !win.minimized &&
                isSuspendableWindow(win) &&
                win.located_on_workspace(ws)
        );
    }

    #parkStrayStickyWindows() {
        for (const win of this.#display.list_all_windows()) {
            if (win.is_on_all_workspaces() && !win.minimized && isSuspendableWindow(win)) {
                this.#parked.minimizedStickyIds.add(win.get_id());
                win.minimize();
            }
        }
    }

    #park() {
        const nWorkspaces = this.#workspaceManager.get_n_workspaces();
        if (nWorkspaces <= 0)
            return;

        const timestamp = this.#display.get_current_time();
        const savedWorkspaceIndex = this.#workspaceManager.get_active_workspace_index();
        const focusWin = this.#display.get_focus_window();
        const savedFocusId = focusWin ? focusWin.get_id() : null;
        const allWindows = this.#display.list_all_windows();

        const lastIdx = nWorkspaces - 1;
        const lastWs = this.#workspaceManager.get_workspace_by_index(lastIdx);
        let parkingWs = lastWs;
        let parkingWorkspaceIndex = lastIdx;
        let createdTempWorkspace = false;

        if (!lastWs || this.#hasVisibleWorkspaceWindows(lastWs, allWindows)) {
            parkingWs = this.#workspaceManager.append_new_workspace(false, timestamp);
            parkingWorkspaceIndex = parkingWs.index();
            createdTempWorkspace = true;
        }

        const minimizedStickyIds = new Set();
        for (const win of allWindows) {
            if (win.is_on_all_workspaces() && !win.minimized && isSuspendableWindow(win)) {
                minimizedStickyIds.add(win.get_id());
                win.minimize();
            }
        }

        if (parkingWs && parkingWorkspaceIndex !== savedWorkspaceIndex)
            parkingWs.activate(timestamp);

        this.#parked = {
            savedWorkspaceIndex,
            parkingWorkspaceIndex,
            createdTempWorkspace,
            savedFocusId,
            minimizedStickyIds,
        };
    }

    #restore() {
        const state = this.#parked;
        this.#parked = null;
        if (!state)
            return;

        const timestamp = this.#display.get_current_time();
        const allWindows = this.#display.list_all_windows();

        for (const win of allWindows) {
            if (state.minimizedStickyIds.has(win.get_id()) && win.minimized)
                win.unminimize();
        }

        const nWorkspaces = this.#workspaceManager.get_n_workspaces();
        if (nWorkspaces > 0) {
            const targetIdx = Math.min(Math.max(0, state.savedWorkspaceIndex), nWorkspaces - 1);
            const targetWs = this.#workspaceManager.get_workspace_by_index(targetIdx);
            if (targetWs) {
                const focusWin = state.savedFocusId !== null
                    ? allWindows.find(
                        win =>
                            win.get_id() === state.savedFocusId &&
                            !win.minimized &&
                            (win.is_on_all_workspaces() || win.located_on_workspace(targetWs))
                    )
                    : null;
                if (focusWin)
                    targetWs.activate_with_focus(focusWin, timestamp);
                else
                    targetWs.activate(timestamp);
            }
        }

        if (state.createdTempWorkspace) {
            const tempWs = this.#workspaceManager.get_workspace_by_index(
                state.parkingWorkspaceIndex
            );
            if (
                tempWs &&
                this.#workspaceManager.get_active_workspace_index() !== state.parkingWorkspaceIndex &&
                tempWs.list_windows().every(win => win.is_on_all_workspaces())
            ) {
                this.#workspaceManager.remove_workspace(tempWs, timestamp);
            }
        }
    }
}
