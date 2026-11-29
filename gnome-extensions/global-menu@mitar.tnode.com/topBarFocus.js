import Clutter from 'gi://Clutter';
import GLib from 'gi://GLib';
import Shell from 'gi://Shell';
import St from 'gi://St';

import * as Main from 'resource:///org/gnome/shell/ui/main.js';

import {hasModifiers, isWindowShortcut} from './util.js';

// The keys which choose the item which has the keyboard focus, as a click does.
const ACTIVATING_KEYS = new Set([Clutter.KEY_Return, Clutter.KEY_KP_Enter, Clutter.KEY_ISO_Enter, Clutter.KEY_space]);

// The keys which move the keyboard focus along the top bar.
const NAVIGATION_KEYS = new Set([Clutter.KEY_Left, Clutter.KEY_Right, Clutter.KEY_Tab, Clutter.KEY_ISO_Left_Tab]);

/**
 * Gives the keyboard to the top bar without taking the focus from the focused window when the Top Bar entry of the
 * switcher of Ctrl+Alt+Tab is chosen, so that the menu bar keeps showing the menus of that window. GNOME Shell's own
 * way takes the focus from the window, see CtrlAltTabManager.focusGroup(), and the menu bar shows nothing without a
 * focused window. The top bar holds a grab instead, as an open menu does, but in the action mode of the desktop, so
 * that the shortcuts of GNOME Shell, like Ctrl+Alt+Tab itself, keep working. The window loses its keyboard focus
 * meanwhile, as while a menu of GNOME Shell is open, and has it again while one of its own menus is open, see MenuBar.
 *
 * The arrow keys and Tab move along the top bar, and Return, Space and Down open the menu of the item with the
 * keyboard focus. The keyboard moves there also from an open menu onto the Activities button: GNOME Shell's empty menu
 * of that button would otherwise hold a grab with nothing shown, in which a click anywhere toggles the overview. The
 * keyboard returns to the focused window with Escape, an item chosen in a menu, a shortcut of the
 * window, which then reaches the window, a click outside the top bar, which reaches nothing else, as a click outside an
 * open menu only closes the menu, and when another window receives the focus, the overview opens, or the keyboard
 * focus moves out of the top bar, as to the dock with the switcher of Ctrl+Alt+Tab. While the screen is locked and in
 * the overview, the entry works as in GNOME Shell.
 */
export class TopBarFocus {
    constructor() {
        this._grab = null;
        this._active = true;
        this._checkId = 0;
        this._activated = false;
        // The entry of the top bar, which GNOME Shell adds when it creates the top bar, see Panel._init().
        this._item = Main.ctrlAltTabManager._items?.find(item => item.root === Main.panel) ?? null;
        if (!this._item) {
            console.warn('global-menu@mitar.tnode.com: the switcher of Ctrl+Alt+Tab has no entry for the top bar');
            return;
        }
        this._item.focusCallback = timestamp => this._focus(timestamp);
        this._activities = Main.panel.statusArea.activities ?? null;
        this._activitiesId = 0;
        this._activities?.menu.connectObject('open-state-changed', (menu, open) => {
            if (open)
                this._onActivitiesOpened();
        }, this);
    }

    destroy() {
        this._leave();
        this._activities?.menu.disconnectObject(this);
        if (this._activitiesId)
            GLib.source_remove(this._activitiesId);
        if (this._item)
            delete this._item.focusCallback;
    }

    /**
     * Whether the top bar has the keyboard.
     *
     * @type {boolean}
     */
    get active() {
        return !!this._grab;
    }

    /**
     * Gives the keyboard focus to an item of the top bar while the top bar has the keyboard, as when a menu closed back
     * to its title, which does not choose an item, also when Space or Return closed it.
     *
     * @param {Clutter.Actor} actor - the item
     */
    focus(actor) {
        actor.grab_key_focus();
        this._activated = false;
    }

    /**
     * Lets the top bar keep the focused window, or works as GNOME Shell does, which happens while the screen is locked.
     *
     * @param {boolean} active - whether the top bar keeps the focused window
     */
    setActive(active) {
        this._active = active;
        if (!active)
            this._leave();
    }

    _focus(timestamp) {
        if (!this._active || Main.overview.visible) {
            if (!Main.overview.visible)
                global.display.unset_input_focus(timestamp);
            Main.panel.navigate_focus(null, St.DirectionType.TAB_FORWARD, false);
            return;
        }
        this._enter();
        Main.panel.navigate_focus(null, St.DirectionType.TAB_FORWARD, false);
        // Return can choose the entry in the switcher, which does not choose an item of the top bar.
        this._activated = false;
    }

    _enter() {
        if (this._grab)
            return;
        this._grab = Main.pushModal(Main.panel, {actionMode: Shell.ActionMode.NORMAL});
        Main.panel.connectObject('captured-event', (actor, event) => this._onEvent(event), this);
        global.stage.connectObject('notify::key-focus', () => this._onKeyFocusChanged(), this);
        global.display.connectObject('notify::focus-window', () => this._leave(), this);
        Main.overview.connectObject('showing', () => this._leave(), this);
    }

    // GNOME Shell's menu manager opens the empty menu of the Activities button when the keyboard or the pointer moves
    // onto it from an open menu. The empty menu is closed once the menu manager is done, and after the keyboard the top
    // bar keeps it on the Activities button.
    _onActivitiesOpened() {
        const keyboard = Clutter.get_current_event()?.type() === Clutter.EventType.KEY_PRESS;
        if (this._activitiesId)
            GLib.source_remove(this._activitiesId);
        this._activitiesId = GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {
            this._activitiesId = 0;
            if (!this._activities.menu.isOpen)
                return GLib.SOURCE_REMOVE;
            this._activities.menu.close();
            if (keyboard && this._active && !Main.overview.visible) {
                this._enter();
                this.focus(this._activities);
            }
            return GLib.SOURCE_REMOVE;
        });
    }

    // Ends the grab, and the keyboard returns to the focused window. A keyboard focus which moved out of the top bar
    // stays there, as Main.popModal() gives the keyboard focus back to the actor which had it before the grab. That
    // actor is in the top bar when an empty menu of the Activities button had the keyboard focus there, which would
    // keep the keyboard from the window.
    _leave() {
        if (this._checkId)
            GLib.source_remove(this._checkId);
        this._checkId = 0;
        if (!this._grab)
            return;
        const grab = this._grab;
        this._grab = null;
        Main.panel.disconnectObject(this);
        global.stage.disconnectObject(this);
        global.display.disconnectObject(this);
        Main.overview.disconnectObject(this);
        const focus = global.stage.get_key_focus();
        Main.popModal(grab);
        const restored = global.stage.get_key_focus();
        if (focus && !Main.panel.contains(focus))
            global.stage.set_key_focus(focus);
        else if (restored && Main.panel.contains(restored))
            global.stage.set_key_focus(null);
    }

    // The events which the top bar receives while it has the keyboard and no menu is open.
    _onEvent(event) {
        if (global.stage.get_grab_actor() !== Main.panel)
            return Clutter.EVENT_PROPAGATE;
        const type = event.type();
        if (type === Clutter.EventType.BUTTON_PRESS || type === Clutter.EventType.TOUCH_BEGIN ||
            type === Clutter.EventType.SCROLL) {
            if (Main.panel.contains(global.stage.get_event_actor(event)))
                return Clutter.EVENT_PROPAGATE;
            this._leave();
            return Clutter.EVENT_STOP;
        }
        if (type !== Clutter.EventType.KEY_PRESS)
            return Clutter.EVENT_PROPAGATE;
        if (event.get_key_symbol() === Clutter.KEY_Escape && !hasModifiers(event)) {
            this._leave();
            return Clutter.EVENT_STOP;
        }
        if (typeof global.display.forward_key_event === 'function' && isWindowShortcut(event)) {
            this._leave();
            global.display.forward_key_event(event);
            return Clutter.EVENT_STOP;
        }
        // GNOME Shell moves the keyboard focus with the arrow keys and Tab in a handler of the stage, which receives no
        // events of the grab, as in an open menu, see PanelMenu.Button._onMenuKeyPress(). Up and Down reach the item
        // with the keyboard focus, whose menu opens with Down.
        if (NAVIGATION_KEYS.has(event.get_key_symbol()) && global.focus_manager.navigate_from_event(event))
            return Clutter.EVENT_STOP;
        return Clutter.EVENT_PROPAGATE;
    }

    // The keyboard focus moves within the top bar with the arrow keys, into a menu which opens, and back to its item in
    // the top bar when the menu closes. The changes are checked once they settle, as closing a menu moves the keyboard
    // focus back to the actor which had it before the menu opened, and then a menu of the menu bar can move it to its
    // title, see focus(). A menu closed with a click or with an item chosen ends the grab, and with Escape it does not.
    _onKeyFocusChanged() {
        const event = Clutter.get_current_event();
        const type = event?.type();
        if (type === Clutter.EventType.BUTTON_PRESS || type === Clutter.EventType.BUTTON_RELEASE ||
            type === Clutter.EventType.TOUCH_BEGIN || type === Clutter.EventType.TOUCH_END ||
            (type === Clutter.EventType.KEY_PRESS && ACTIVATING_KEYS.has(event.get_key_symbol())))
            this._activated = true;
        if (this._checkId)
            return;
        this._checkId = GLib.idle_add(GLib.PRIORITY_DEFAULT, () => {
            this._checkId = 0;
            const activated = this._activated;
            this._activated = false;
            // A menu, the selection of a title of the menu bar or a dialog has the keyboard above the top bar.
            if (!this._grab || global.stage.get_grab_actor() !== Main.panel)
                return GLib.SOURCE_REMOVE;
            const focus = global.stage.get_key_focus();
            if (!focus || !Main.panel.contains(focus) || activated)
                this._leave();
            return GLib.SOURCE_REMOVE;
        });
    }
}
