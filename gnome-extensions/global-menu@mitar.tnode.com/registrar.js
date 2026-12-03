import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';

import * as Signals from 'resource:///org/gnome/shell/misc/signals.js';

// How long a registration which ended is still used. Visual Studio Code ends the registration of its window shortly
// after it starts and makes it again 300 to 400 ms later, and in between the window would have no menu, so that its
// menus would disappear and come back.
const ENDED_GRACE_MS = 1000;

// How long a registration has to exist before a window shown earlier uses it, and before the windows look for their
// menus again. Whenever one of its windows gains the focus, Visual Studio Code sets its menu on all its windows and
// removes it from its editor windows right after, as they have no menu of their own, and Electron registers a menu for
// each editor window and ends the registration 2 to 3 ms later, under an object path where it has no menu. Given to the
// editor window, that menu would be shown for ENDED_GRACE_MS, a whole second without titles. A registration which ends
// before SETTLE_MS is dropped at once. A new window still uses its registration at once, as Electron registers the menu
// of a window before mutter shows it. Only a window shown before its application sets its menu, like the window Claude
// Desktop shows when it starts, shows the menu SETTLE_MS later.
const SETTLE_MS = 100;

const NAME = 'local.GlobalMenuRegistrar';
const PATH = '/local/GlobalMenuRegistrar';
const INTERFACE = 'local.GlobalMenuRegistrar';

/**
 * Asks global-menu-registrar to give up com.canonical.AppMenu.Registrar for the rest of the session, so that
 * applications keep the menu bars in their windows. Nothing happens when the registrar does not run.
 */
export function deactivateRegistrar() {
    Gio.DBus.session.call(NAME, PATH, INTERFACE, 'Deactivate', null, null, Gio.DBusCallFlags.NO_AUTO_START, -1, null,
        (bus, result) => {
            try {
                bus.call_finish(result);
            } catch {
                // The registrar does not run, so it owns nothing.
            }
        });
}

/**
 * Follows the menus applications registered with global-menu-registrar, which Electron and the applications under
 * XWayland register there.
 *
 * Signals: "changed" when the registrations change.
 */
export class RegistrarClient extends Signals.EventEmitter {
    constructor() {
        super();
        this._registrations = [];
        // When mutter first showed each window, in milliseconds of the monotonic clock. The windows there are already,
        // and the registrations listed first, see _set(), count from now.
        this._startTime = GLib.get_monotonic_time() / 1000;
        this._listed = false;
        this._shownTimes = new WeakMap();
        for (const window of global.display.list_all_windows())
            this._shownTimes.set(window, this._startTime);
        global.display.connectObject('window-created', (_display, window) => {
            window.connectObject('shown', () => {
                if (!this._shownTimes.has(window))
                    this._shownTimes.set(window, GLib.get_monotonic_time() / 1000);
            }, this);
        }, this);
        // The timeout which drops each registration which ended, by its sender and window ID.
        this._ending = new Map();
        // The timeout after which the windows look for their menus again, see SETTLE_MS.
        this._settleTimeoutId = 0;
        this._cancellable = new Gio.Cancellable();
        this._signalId = Gio.DBus.session.signal_subscribe(NAME, INTERFACE, 'RegistrationsChanged', PATH, null,
            Gio.DBusSignalFlags.NONE, () => this._refresh());
        this._watchId = Gio.bus_watch_name(Gio.BusType.SESSION, NAME, Gio.BusNameWatcherFlags.NONE,
            () => this._refresh(), () => this._set([]));
    }

    destroy() {
        global.display.disconnectObject(this);
        for (const window of global.display.list_all_windows())
            window.disconnectObject(this);
        for (const timeoutId of this._ending.values())
            GLib.source_remove(timeoutId);
        this._ending.clear();
        if (this._settleTimeoutId)
            GLib.source_remove(this._settleTimeoutId);
        this._settleTimeoutId = 0;
        this._cancellable.cancel();
        Gio.DBus.session.signal_unsubscribe(this._signalId);
        Gio.bus_unwatch_name(this._watchId);
    }

    _refresh() {
        Gio.DBus.session.call(NAME, PATH, INTERFACE, 'ListRegistrations', null, new GLib.VariantType('(a(suuo))'),
            Gio.DBusCallFlags.NO_AUTO_START, -1, this._cancellable, (bus, result) => {
                let list;
                try {
                    [list] = bus.call_finish(result).deepUnpack();
                } catch (error) {
                    if (!error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        this._set([]);
                    return;
                }
                this._set(list.map(([sender, pid, windowId, path]) => ({sender, pid, windowId, path, ended: false})));
            });
    }

    // Uses the registrations global-menu-registrar lists, in its order, which has the most recent registration last. A
    // registration which ended is kept for ENDED_GRACE_MS before it, marked as ended, and dropped then, unless it was
    // made again. Each registration keeps the time it was first seen, in milliseconds of the monotonic clock.
    _set(listed) {
        const keyOf = registration => `${registration.sender} ${registration.windowId}`;
        const seen = new Map(this._registrations.map(registration => [keyOf(registration), registration.since]));
        const now = GLib.get_monotonic_time() / 1000;
        const since = this._listed ? now : this._startTime;
        this._listed = true;
        listed = listed.map(registration => ({...registration, since: seen.get(keyOf(registration)) ?? since}));
        const listedKeys = new Set(listed.map(keyOf));
        for (const key of listedKeys) {
            if (this._ending.has(key)) {
                GLib.source_remove(this._ending.get(key));
                this._ending.delete(key);
            }
        }
        // A registration which ends before SETTLE_MS is dropped at once.
        const ended = this._registrations
            .filter(registration => !listedKeys.has(keyOf(registration)) && this._settled(registration, now))
            .map(registration => ({...registration, ended: true}));
        for (const registration of ended) {
            const key = keyOf(registration);
            if (this._ending.has(key))
                continue;
            this._ending.set(key, GLib.timeout_add(GLib.PRIORITY_DEFAULT, ENDED_GRACE_MS, () => {
                this._ending.delete(key);
                this._registrations = this._registrations.filter(other => keyOf(other) !== key);
                this.emit('changed');
                return GLib.SOURCE_REMOVE;
            }));
        }
        // The windows look for their menus again once the new registrations existed for SETTLE_MS.
        const settling = listed.filter(registration => !this._settled(registration, now));
        if (settling.length) {
            if (this._settleTimeoutId)
                GLib.source_remove(this._settleTimeoutId);
            const left = Math.max(...settling.map(registration => registration.since + SETTLE_MS - now));
            this._settleTimeoutId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, Math.ceil(left), () => {
                this._settleTimeoutId = 0;
                this.emit('changed');
                return GLib.SOURCE_REMOVE;
            });
        }
        const registrations = [...ended, ...listed];
        const settledKey = list => JSON.stringify(list.filter(registration => this._settled(registration, now)));
        const changed = settledKey(registrations) !== settledKey(this._registrations);
        this._registrations = registrations;
        if (changed)
            this.emit('changed');
    }

    // Whether a registration existed for SETTLE_MS, was listed first, or ended.
    _settled(registration, now) {
        return registration.ended || registration.since <= this._startTime || now - registration.since >= SETTLE_MS;
    }

    /**
     * Returns the menu registered for a window. A window under XWayland is found by its X11 window ID. Electron on
     * Wayland registers its windows with numbers of its own instead, so a Wayland window is found among the
     * registrations of the process which owns it.
     *
     * @param {Meta.Window} window - the window
     * @returns {{sender: string, path: string}|null} the D-Bus name and object path of the menu, or null without one
     */
    lookup(window) {
        if (window.get_client_type() === Meta.WindowClientType.X11) {
            const xid = window.get_xwindow?.() ?? parseInt(window.get_description(), 16);
            return this._registrations.findLast(r => r.windowId === xid) ?? null;
        }
        const pid = window.get_pid();
        const now = GLib.get_monotonic_time() / 1000;
        // A registration which appeared after mutter showed the window is used only once it existed for SETTLE_MS.
        const shown = this._shownTimes.get(window) ?? Infinity;
        const matches = pid > 0
            ? this._registrations.filter(r => r.pid === pid && (r.since <= shown || this._settled(r, now)))
            : [];
        // Electron numbers its windows in the order it creates them, counting from 1, and mutter's window IDs grow in
        // the order mutter creates the windows, so with as many normal windows of the process as registrations, the
        // windows match the registrations in these orders. Otherwise the most recent registration is used.
        // TODO: Drop this matching once the applications ship an Electron which announces menus on Wayland.
        //       Electron pull request 54629 announces the menu of each window with org_kde_kwin_appmenu on Wayland, as
        //       Chromium does, and source.js finds such a menu by the window's KDE appmenu properties before it asks
        //       the registrar.
        const windows = global.display.list_all_windows()
            .filter(w => w.get_pid() === pid && w.get_window_type() === Meta.WindowType.NORMAL &&
                w.get_client_type() === Meta.WindowClientType.WAYLAND)
            .sort((a, b) => Number(a.get_id() - b.get_id()));
        const index = windows.indexOf(window);
        // More registrations than windows come from a window which Electron registered and mutter does not show yet,
        // whose registration appeared after mutter showed the last window it shows, as Electron registers a window
        // before mutter shows it, and from a window which is gone, whose registration ended. These are left out then.
        let candidates = matches;
        if (matches.length > windows.length) {
            const lastShown = Math.max(0, ...windows.map(w => this._shownTimes.get(w) ?? 0));
            candidates = matches.filter(r => !r.ended && r.since <= lastShown);
        }
        if (candidates.length > 0 && windows.length === candidates.length && index >= 0)
            return [...candidates].sort((a, b) => a.windowId - b.windowId)[index];
        return matches[matches.length - 1] ?? null;
    }
}
