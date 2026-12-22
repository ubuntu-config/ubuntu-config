import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';

import * as Signals from 'resource:///org/gnome/shell/misc/signals.js';

// How long a registration which ended is still used. Visual Studio Code ends the registration of its window shortly
// after it starts and makes it again 300 to 400 ms later, and in between the window would have no menu, so that its
// menus would disappear and come back.
const ENDED_GRACE_MS = 1000;

// A registration is used only once the application answered a call for the menu under its object path. Whenever one of
// its windows gains the focus, and often while one has it, Visual Studio Code sets its menu on all its windows and
// removes it from its editor windows right after, as they have no menu of their own. Electron then registers a menu for
// each editor window under an object path where no menu stays exported, and ends the registration a few milliseconds
// later, on a busy computer also 100 ms later or more. With such a registration, the top bar would show no titles for
// the editor window. The probe asks for the root item of the menu with GetLayout, which the application answers from
// its main thread, so only a menu which stays exported counts. Introspection, which GDBus answers without the main
// thread, can find the menu of an editor window exported for a moment. Electron registers the menu of a window before
// it exports the menu, so an object path without a menu is asked again after PROBE_RETRY_MS, with the wait doubled for
// each further try, at most PROBE_TRIES times in all, while the registration lasts.
const PROBE_RETRY_MS = 10;
const PROBE_TRIES = 10;

const NAME = 'local.GlobalMenuRegistrar';
const PATH = '/local/GlobalMenuRegistrar';
const INTERFACE = 'local.GlobalMenuRegistrar';
const MENU_INTERFACE = 'com.canonical.dbusmenu';

// The key of a registration, its sender and window ID, by which global-menu-registrar keeps registrations.
const keyOf = registration => `${registration.sender} ${registration.windowId}`;

// A text of the registrations which the windows can use, which differs whenever they differ.
const usableKey = registrations => JSON.stringify(registrations.filter(registration => registration.verified));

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
 * Signals: "changed" when the registrations which the windows can use change.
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
            // GNOME Shell keeps a window with a handler of connectObject() until the handler is disconnected, also once
            // the window is gone. It disconnects only the handlers of actors itself.
            window.connectObject(
                'shown', () => {
                    this._shownTimes.set(window, GLib.get_monotonic_time() / 1000);
                    window.disconnectObject(this);
                },
                'unmanaged', () => window.disconnectObject(this),
                this);
        }, this);
        // The timeout which drops each registration which ended, by its sender and window ID.
        this._ending = new Map();
        // The probe of each registration whose menu did not answer yet, see _probe(), by its sender and window ID.
        this._probes = new Map();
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
        for (const key of [...this._probes.keys()])
            this._stopProbe(key);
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

    // Uses the registrations global-menu-registrar lists, in its order, which has the most recent registration last.
    // Each registration keeps the time it was first seen, in milliseconds of the monotonic clock, and whether the
    // application answered for its menu, see _probe(). A registration made again continues the one before, also one
    // which ended and is still kept, and its menu counts as answered when the object path is the same.
    _set(listed) {
        const before = new Map(this._registrations.map(registration => [keyOf(registration), registration]));
        const since = this._listed ? GLib.get_monotonic_time() / 1000 : this._startTime;
        this._listed = true;
        listed = listed.map(registration => {
            const previous = before.get(keyOf(registration));
            return {
                ...registration,
                since: previous?.since ?? since,
                verified: previous?.path === registration.path && previous.verified,
            };
        });
        const listedKeys = new Set(listed.map(keyOf));
        for (const key of listedKeys) {
            if (this._ending.has(key)) {
                GLib.source_remove(this._ending.get(key));
                this._ending.delete(key);
            }
        }
        // A registration which ended is kept for ENDED_GRACE_MS, marked as ended, and dropped then, unless it was made
        // again. One whose menu never answered is dropped at once, as no window used it.
        const ended = this._registrations
            .filter(registration => !listedKeys.has(keyOf(registration)) && registration.verified)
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
        for (const [key, probe] of [...this._probes]) {
            if (!listed.some(registration => keyOf(registration) === key && registration.path === probe.path))
                this._stopProbe(key);
        }
        for (const registration of listed) {
            if (!registration.verified && !this._probes.has(keyOf(registration)))
                this._probe(registration, 0);
        }
        const registrations = [...ended, ...listed];
        const changed = usableKey(registrations) !== usableKey(this._registrations);
        this._registrations = registrations;
        if (changed)
            this.emit('changed');
    }

    // Asks the application for the root item of a registration's menu, and makes the registration usable once the
    // application answered, see PROBE_RETRY_MS.
    _probe(registration, tries) {
        const key = keyOf(registration);
        const {sender, path} = registration;
        const probe = {path, timeoutId: 0};
        this._probes.set(key, probe);
        Gio.DBus.session.call(sender, path, MENU_INTERFACE, 'GetLayout', new GLib.Variant('(iias)', [0, 0, []]), null,
            Gio.DBusCallFlags.NO_AUTO_START, -1, this._cancellable, (bus, result) => {
                let exported = false;
                try {
                    bus.call_finish(result);
                    exported = true;
                } catch (error) {
                    if (error.matches(Gio.IOErrorEnum, Gio.IOErrorEnum.CANCELLED))
                        return;
                }
                // A probe stopped meanwhile was for a registration which ended or moved to another object path.
                if (this._probes.get(key) !== probe)
                    return;
                if (!exported) {
                    // After the last try, the probe stays in _probes, so that the registration is not probed again
                    // while it lasts.
                    if (tries + 1 >= PROBE_TRIES)
                        return;
                    probe.timeoutId = GLib.timeout_add(GLib.PRIORITY_DEFAULT, PROBE_RETRY_MS * 2 ** tries, () => {
                        probe.timeoutId = 0;
                        this._probe(registration, tries + 1);
                        return GLib.SOURCE_REMOVE;
                    });
                    return;
                }
                this._probes.delete(key);
                const current = this._registrations.find(other =>
                    keyOf(other) === key && other.path === path && !other.ended);
                if (current) {
                    current.verified = true;
                    this.emit('changed');
                }
            });
    }

    _stopProbe(key) {
        const probe = this._probes.get(key);
        if (probe.timeoutId)
            GLib.source_remove(probe.timeoutId);
        this._probes.delete(key);
    }

    /**
     * Returns the menu registered for a window. A window under XWayland is found by its X11 window ID. Electron on
     * Wayland registers its windows with numbers of its own instead, so a Wayland window is found among the
     * registrations of the process which owns it. Only a registration whose menu answered is used, see PROBE_RETRY_MS.
     *
     * @param {Meta.Window} window - the window
     * @returns {{sender: string, path: string}|null} the D-Bus name and object path of the menu, or null without one
     */
    lookup(window) {
        const usable = this._registrations.filter(r => r.verified);
        if (window.get_client_type() === Meta.WindowClientType.X11) {
            const xid = window.get_xwindow?.() ?? parseInt(window.get_description(), 16);
            return usable.findLast(r => r.windowId === xid) ?? null;
        }
        const pid = window.get_pid();
        const matches = pid > 0 ? usable.filter(r => r.pid === pid) : [];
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
        // More registrations than windows come from a window which is gone, whose registration ended, and from a window
        // which Electron registered and mutter does not show yet, which has the highest number and whose registration
        // appeared after mutter showed the last window it shows. These are left out then, the latter only while there
        // are more registrations than windows: Electron can also register a window which mutter shows already, as when
        // it makes the registration of a window again after ENDED_GRACE_MS, or when the registrar starts later.
        let candidates = [...matches].sort((a, b) => a.windowId - b.windowId);
        if (candidates.length > windows.length) {
            candidates = candidates.filter(r => !r.ended);
            const lastShown = Math.max(0, ...windows.map(w => this._shownTimes.get(w) ?? 0));
            while (candidates.length > windows.length && candidates[candidates.length - 1].since > lastShown)
                candidates.pop();
        }
        if (windows.length === candidates.length && index >= 0)
            return candidates[index];
        return matches[matches.length - 1] ?? null;
    }
}
