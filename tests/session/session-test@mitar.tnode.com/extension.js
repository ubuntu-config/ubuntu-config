import Clutter from 'gi://Clutter';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import Meta from 'gi://Meta';
import Shell from 'gi://Shell';
import St from 'gi://St';

import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import * as PanelMenu from 'resource:///org/gnome/shell/ui/panelMenu.js';
import {ExtensionState} from 'resource:///org/gnome/shell/misc/extensionUtils.js';
import * as Util from 'resource:///org/gnome/shell/misc/util.js';

// The virtual keyboard and pointer, kept for as long as GNOME Shell runs. GNOME Shell disables and enables this extension
// too when it disables or enables one it enabled earlier, and the devices of a disabled instance would be removed
// whenever the garbage collector runs. An application whose seat has lost its keyboard can consider its focused window
// inactive, and Electron then drops the action of a menu item which acts on the window.
const virtualDevices = {keyboard: null, pointer: null, pointerReady: null};

/**
 * Returns the window with the given ID.
 *
 * @param {number} id - the window's ID, as windows() reports it
 * @returns {Meta.Window} the window
 * @throws {Error} when there is no such window
 */
function windowById(id) {
    const window = global.get_window_actors().map(actor => actor.meta_window).find(w => w.get_id() === id);
    if (!window)
        throw new Error(`No window ${id}`);
    return window;
}

/**
 * @returns {Meta.Window[]} the desktop windows of every workspace
 */
function desktopWindows() {
    return global.display.get_tab_list(Meta.TabList.DOCKS, null).filter(w => w.get_window_type() === Meta.WindowType.DESKTOP);
}

/**
 * Returns the application with the given ID.
 *
 * @param {string} appId - the ID of the application's desktop file, such as org.gnome.TextEditor.desktop
 * @returns {Shell.App} the application
 * @throws {Error} when there is no such application
 */
function appById(appId) {
    const app = Shell.AppSystem.get_default().lookup_app(appId);
    if (!app)
        throw new Error(`No application ${appId}`);
    return app;
}

/**
 * Returns the icon of an application in the Ubuntu Dock. The dock shows an icon for every favorite and running
 * application.
 *
 * @param {string} appId - the ID of the application's desktop file
 * @returns {Promise<object>} the icon, a DockAppIcon of the dock's appIcons.js
 * @throws {Error} when the dock is not running or shows no icon for the application
 */
async function dockAppIcon(appId) {
    const dock = Main.extensionManager.lookup('ubuntu-dock@ubuntu.com');
    if (!dock)
        throw new Error('No Ubuntu Dock');
    // The same module the dock imported, which holds the running dock.
    const {DockManager} = await import(`file://${dock.path}/docking.js`);
    const icon = DockManager.getDefault().mainDock.dash.getAppIcons().find(i => i.app?.get_id() === appId);
    if (!icon)
        throw new Error(`No dock icon for ${appId}`);
    return icon;
}

/**
 * Waits for a while.
 *
 * @param {number} ms - how long, in milliseconds
 * @returns {Promise<void>} resolved after the time
 */
function sleep(ms) {
    return new Promise(resolve => GLib.timeout_add(GLib.PRIORITY_DEFAULT, ms, () => {
        resolve();
        return GLib.SOURCE_REMOVE;
    }));
}

/**
 * Returns the buttons of the global menu in the top bar (gnome-extensions/global-menu@mitar.tnode.com), the first
 * being the one with the application's name, without the overflow button, which globalMenuOverflow() returns.
 *
 * @returns {object[]|null} the buttons, or null when the extension shows no menu bar
 */
function globalMenuButtons() {
    const bar = Main.panel._leftBox.get_children().find(child => child.has_style_class_name?.('global-menu-bar'));
    return bar ? bar.get_children().map(container => container.get_child())
        .filter(button => !button.has_style_class_name('global-menu-overflow')) : null;
}

/**
 * @returns {object|null} the overflow button of the global menu, which has the menus which do not fit
 */
function globalMenuOverflow() {
    const bar = Main.panel._leftBox.get_children().find(child => child.has_style_class_name?.('global-menu-bar'));
    return bar?.get_children().map(container => container.get_child())
        .find(button => button.has_style_class_name('global-menu-overflow')) ?? null;
}

/**
 * Describes the items of a menu for the tests: a separator as "---", an item by its label, a submenu as an object with
 * its label and items, and a checked item with a leading "[x] ".
 *
 * @param {object} menu - the menu
 * @returns {Array} the items
 */
function describeItems(menu) {
    return menu._getMenuItems().map(item => {
        if (item.menu)
            return {label: item.label.text, open: item.menu.isOpen, items: describeItems(item.menu)};
        if (item.has_style_class_name('popup-separator-menu-item'))
            return '---';
        const checked = item._ornament === 1 || item._ornament === 2;
        return `${checked ? '[x] ' : ''}${item.label.text}${item.sensitive ? '' : ' (disabled)'}`;
    });
}

/**
 * Describes where the labels of the items of a menu start, which items have an icon, and which labels underline the
 * letter of their mnemonic, which the global menu does with markup, also for the items of its open submenus.
 *
 * @param {object} menu - the menu
 * @returns {object[]} each item with a label, as {label, x, icon, underlined}, and an open submenu also with its items
 */
function describeLayout(menu) {
    return menu._getMenuItems()
        .filter(item => item.label && !item.has_style_class_name('popup-separator-menu-item'))
        .map(item => ({
            label: item.label.text,
            x: Math.round(item.label.get_transformed_position()[0]),
            icon: item.get_children().some(child => child instanceof St.Icon && child.gicon &&
                child.has_style_class_name('popup-menu-icon')),
            underlined: item.label.clutter_text.use_markup,
            // A submenu which opened stays folded for a moment.
            ...item.menu?.isOpen && item.menu.actor.height > 0 ? {items: describeLayout(item.menu)} : {},
        }));
}

/**
 * @param {Clutter.Actor} actor - an actor
 * @returns {{x: number, y: number, width: number, height: number}} where the actor is on the stage, rounded
 */
function describeBounds(actor) {
    const [x, y] = actor.get_transformed_position();
    const [width, height] = actor.get_transformed_size();
    return {x: Math.round(x), y: Math.round(y), width: Math.round(width), height: Math.round(height)};
}

/**
 * Finds an item of an open menu by its label, also in its open submenus.
 *
 * @param {object} menu - the menu
 * @param {string} label - the label
 * @returns {object|null} the item
 */
function findItem(menu, label) {
    for (const item of menu._getMenuItems()) {
        if (item.label?.text === label)
            return item;
        if (item.menu?.isOpen) {
            const found = findItem(item.menu, label);
            if (found)
                return found;
        }
    }
    return null;
}

// How many focus changes and raises of windows windowEvents() reports, the last ones.
const WINDOW_EVENTS = 40;

/**
 * Returns the JavaScript function whose call emitted the signal being handled, for a signal handler which calls this
 * itself.
 *
 * @returns {string|null} the function, as function@file:line:column, or null when mutter emitted the signal on its
 *   own, as it does for a window an application activates
 */
function signalCaller() {
    // The frames are this function, the handler and then the caller, and a signal which mutter emits on its own enters
    // JavaScript through init.js.
    const frames = new Error().stack.split('\n').slice(2).filter(frame => frame && !frame.includes('/ui/init.js:'));
    return frames[0] ?? null;
}

/**
 * The methods the session tests call through Eval, as globalThis.sessionTest.<method>(...). Every method returns a
 * value which JSON can represent.
 */
class SessionTest {
    constructor() {
        this._windowEvents = [];
        global.display.connectObject(
            'notify::focus-window', () => this._recordWindowEvent('focus', global.display.focus_window, signalCaller()),
            'window-created', (_display, window) => this._watchWindow(window),
            'window-demands-attention', (_display, window) => this._recordWindowEvent('attention', window, signalCaller()),
            this);
        global.display.list_all_windows().forEach(window => this._watchWindow(window));
    }

    destroy() {
        global.display.disconnectObject(this);
        global.display.list_all_windows().forEach(window => window.disconnectObject(this));
    }

    _watchWindow(window) {
        // GNOME Shell keeps a window with a handler of connectObject() until the handler is disconnected, also once the
        // window is gone. It disconnects only the handlers of actors itself.
        window.connectObject(
            'raised', () => this._recordWindowEvent('raised', window, signalCaller()),
            'unmanaged', () => window.disconnectObject(this),
            this);
    }

    _recordWindowEvent(event, window, caller) {
        const time = new Date().toISOString().slice(11, 23);
        this._windowEvents.push({time, event, window: window?.get_id() ?? null, caller});
        this._windowEvents.splice(0, this._windowEvents.length - WINDOW_EVENTS);
    }

    /**
     * Returns the last focus changes and raises of windows since GNOME Shell enabled the extension, and the windows
     * which began to demand attention. In the details of a failed check, they show which window took the focus and
     * whether GNOME Shell or an application asked for it.
     *
     * @returns {object[]} the changes, oldest first, each as {time, event, window, caller}: the time of day in UTC, the
     *   event "focus", "raised" or "attention", the ID of the window which received the focus, or null for none, which
     *   was raised or which demands attention, and the JavaScript function whose call caused the change, see
     *   signalCaller()
     */
    windowEvents() {
        return this._windowEvents;
    }

    /**
     * @returns {boolean} whether GNOME Shell has finished starting up
     */
    ready() {
        return !Main.layoutManager._startingUp;
    }

    /**
     * @returns {object[]} the normal windows and dialogs, each with the properties the tests check
     */
    windows() {
        const tracker = Shell.WindowTracker.get_default();
        return global.get_window_actors().map(actor => actor.meta_window).filter(w => !w.is_override_redirect()).map(w => {
            const rect = w.get_frame_rect();
            const workspace = w.get_workspace();
            return {
                id: w.get_id(),
                title: w.get_title(),
                wmClass: w.get_wm_class(),
                gtkApplicationId: w.get_gtk_application_id(),
                app: tracker.get_window_app(w)?.get_id() ?? null,
                pid: w.get_pid(),
                type: w.get_window_type(),
                workspace: workspace ? workspace.index() : null,
                onAllWorkspaces: w.is_on_all_workspaces(),
                monitor: w.get_monitor(),
                x: rect.x,
                y: rect.y,
                width: rect.width,
                height: rect.height,
                focused: w.has_focus(),
                demandsAttention: w.demands_attention,
                minimized: w.minimized,
                maximized: w.get_maximize_flags() === Meta.MaximizeFlags.BOTH,
                fullscreen: w.is_fullscreen(),
            };
        });
    }

    /**
     * @returns {{count: number, active: number}} the number of workspaces and the index of the active one
     */
    workspaces() {
        const manager = global.workspace_manager;
        return {count: manager.get_n_workspaces(), active: manager.get_active_workspace_index()};
    }

    /**
     * Switches to a workspace, as the workspace switcher does.
     *
     * @param {number} index - the index of the workspace
     */
    activateWorkspace(index) {
        global.workspace_manager.get_workspace_by_index(index).activate(global.get_current_time());
    }

    /**
     * Moves a window to a workspace, as its window menu does, without switching to it.
     *
     * @param {number} id - the window's ID
     * @param {number} index - the index of the workspace
     */
    moveWindowToWorkspace(id, index) {
        windowById(id).change_workspace_by_index(index, false);
    }

    /**
     * Moves and resizes a window, as dragging it and its edges does.
     *
     * @param {number} id - the window's ID
     * @param {number} x - where its frame's left edge goes, in stage coordinates
     * @param {number} y - where its frame's top edge goes
     * @param {number} width - the width of its frame
     * @param {number} height - the height of its frame
     */
    moveResizeWindow(id, x, y, width, height) {
        windowById(id).move_resize_frame(true, x, y, width, height);
    }

    /**
     * Activates a window, switching to its workspace, as clicking it in the overview does.
     *
     * @param {number} id - the window's ID
     */
    activateWindow(id) {
        Main.activateWindow(windowById(id));
    }

    /**
     * Marks a window as demanding attention, the mark mutter sets on a window whose activation it refuses.
     *
     * @param {number} id - the window's ID
     */
    setDemandsAttention(id) {
        windowById(id).set_demands_attention();
    }

    /**
     * @returns {object[]} the desktop windows, one for each monitor, which Desktop Icons NG shows its icons in and
     *     windows() leaves out, each with its ID, title, monitor and whether it has the focus
     */
    desktopWindows() {
        return desktopWindows().map(w => ({id: w.get_id(), title: w.get_title(), monitor: w.get_monitor(), focused: w.has_focus()}));
    }

    /**
     * Activates a desktop window, as choosing a Desktop entry in the switcher of Ctrl+Alt+Tab does.
     *
     * @param {number} id - the window's ID, as desktopWindows() reports it
     */
    activateDesktopWindow(id) {
        const window = desktopWindows().find(w => w.get_id() === id);
        if (!window)
            throw new Error(`No desktop window ${id}`);
        Main.activateWindow(window);
    }

    /**
     * Saves a screenshot of an area of the screen, without the pointer, as a PNG file. The file appears once it is
     * complete.
     *
     * @param {number} x - the left edge of the area, in stage coordinates
     * @param {number} y - the top edge of the area
     * @param {number} width - the width of the area
     * @param {number} height - the height of the area
     * @param {string} path - the path of the file
     */
    screenshotArea(x, y, width, height, path) {
        const part = Gio.File.new_for_path(`${path}.part`);
        const stream = part.replace(null, false, Gio.FileCreateFlags.NONE, null);
        new Shell.Screenshot().screenshot_area(x, y, width, height, stream, (shooter, result) => {
            try {
                shooter.screenshot_area_finish(result);
                stream.close(null);
                part.move(Gio.File.new_for_path(path), Gio.FileCopyFlags.OVERWRITE, null, null);
            } catch (e) {
                logError(e, `Saving a screenshot as ${path} failed`);
            }
        });
    }

    /**
     * Starts an application or activates it, as clicking it in the overview or in the dash does.
     *
     * @param {string} appId - the ID of the application's desktop file
     */
    activateApp(appId) {
        appById(appId).activate();
    }

    /**
     * Opens a new window of an application, as the New Window item of its menu in the dash does.
     *
     * @param {string} appId - the ID of the application's desktop file
     */
    async openNewWindow(appId) {
        await this._duringClick(() => appById(appId).open_new_window(-1));
    }

    /**
     * Clicks an application's icon in the Ubuntu Dock with the virtual pointer, and the dock then does what its settings
     * say. The dock shows an icon for every favorite and running application.
     *
     * @param {string} appId - the ID of the application's desktop file
     * @param {number} button - the mouse button, 1 for the left one and 2 for the middle one
     */
    async clickDockIcon(appId, button = 1) {
        const [x, y, width, height] = await this._placeOf(await dockAppIcon(appId));
        await this.clickAt(x + width / 2, y + height / 2, button === 2 ? Clutter.BUTTON_MIDDLE : Clutter.BUTTON_PRIMARY);
    }

    /**
     * @param {string} appId - the ID of the application's desktop file
     * @returns {Promise<number>} the number of the application's windows which the Ubuntu Dock shows, and which the
     *   Quit item of the menu of its icon counts
     */
    async dockWindowCount(appId) {
        return (await dockAppIcon(appId)).getInterestingWindows().length;
    }

    /**
     * Opens the menu of an application's icon in the Ubuntu Dock, the menu which a right click opens, and chooses its
     * Quit item.
     *
     * @param {string} appId - the ID of the application's desktop file
     * @returns {Promise<string>} the label of the Quit item, such as "Quit 2 Windows"
     * @throws {Error} when the menu shows no Quit item
     */
    async quitFromDock(appId) {
        const icon = await dockAppIcon(appId);
        icon.popupMenu();
        await sleep(500);
        const item = icon._menu._quitMenuItem;
        if (!icon._menu.isOpen || !item.visible)
            throw new Error(`No Quit item in the dock's menu of ${appId}`);
        const label = item.label.get_text();
        item.activate(Clutter.get_current_event());
        return label;
    }

    /**
     * Clicks Quit in the menu of the application's icon in the dock with the virtual pointer, as the user does, so that
     * the application receives an activation token which mutter accepts.
     *
     * @param {string} appId - the ID of the application's desktop file
     * @throws {Error} when the menu shows no Quit item
     */
    async clickQuitInDock(appId) {
        const icon = await dockAppIcon(appId);
        icon.popupMenu();
        const item = icon._menu._quitMenuItem;
        const [x, y, width, height] = await this._placeOf(item);
        await this.clickAt(x + width / 2, y + height / 2);
    }

    /**
     * Clicks the first result which the search provider of an application has for the text in the search of the overview,
     * once it was the first one for a second, as the results change with each letter typed.
     *
     * @param {string} appId - the ID of the application
     * @returns {Promise<boolean>} whether there was such a result within about 6 seconds
     */
    async clickSearchResult(appId) {
        const results = Main.overview._overview.controls._searchController._searchResults;
        let first = null;
        let since = 0;
        for (let i = 0; i < 30; i++) {
            // Web Search Provider has the ID of the browser, and is not remote.
            const provider = results._providers.find(p => p.isRemoteProvider && p.id === appId);
            const result = provider?.display?.visible ? provider.display.getFirstResult() : null;
            if (result !== first) {
                first = result;
                since = i;
            }
            if (first?.mapped && i - since >= 5) {
                try {
                    // eslint-disable-next-line no-await-in-loop
                    await this._click(first);
                    return true;
                } catch {
                    // GNOME Shell replaced the result before the click.
                    first = null;
                }
            }
            // eslint-disable-next-line no-await-in-loop
            await sleep(200);
        }
        return false;
    }

    /**
     * @returns {Promise<string>} the text in the clipboard, as the next paste would insert it
     */
    clipboardText() {
        return new Promise(resolve => {
            St.Clipboard.get_default().get_text(St.ClipboardType.CLIPBOARD, (_clipboard, text) => resolve(text));
        });
    }

    /**
     * Replaces the content of the clipboard with an empty text.
     */
    clearClipboard() {
        St.Clipboard.get_default().set_text(St.ClipboardType.CLIPBOARD, '');
    }

    /**
     * @returns {Promise<string>} a new activation token, as GNOME Shell requests one for an application the user launches
     */
    async activationToken() {
        let token = null;
        await this._duringClick(() => {
            token = global.create_app_launch_context(0, -1).get_startup_notify_id(null, []);
        });
        return token;
    }

    /**
     * Runs a command, as the Alt+F2 dialog does.
     *
     * @param {string} commandLine - the command, which is parsed as a shell would
     */
    async spawnCommandLine(commandLine) {
        await this._duringClick(() => Util.trySpawnCommandLine(commandLine));
    }

    /**
     * Presses and releases a key with modifiers on a virtual keyboard, which goes to the focused window as a key of a
     * real keyboard does.
     *
     * @param {string} key - the name of the key's keysym, such as Return or F2
     * @param {string[]} modifiers - the names of the modifiers' keysyms held meanwhile, such as Control_L
     */
    async pressKey(key, modifiers = []) {
        await this._ensureKeyboard();
        const keyvals = [...modifiers, key].map(name => {
            const keyval = Clutter[`KEY_${name}`];
            if (keyval === undefined)
                throw new Error(`No key ${name}`);
            return keyval;
        });
        const time = () => GLib.get_monotonic_time();
        for (const keyval of keyvals)
            virtualDevices.keyboard.notify_keyval(time(), keyval, Clutter.KeyState.PRESSED);
        for (const keyval of keyvals.reverse())
            virtualDevices.keyboard.notify_keyval(time(), keyval, Clutter.KeyState.RELEASED);
    }

    /**
     * @returns {object[]} the open modal dialogs, such as the one asking to confirm logging out, with their title and,
     *     for that one, the applications it lists as busy or with unsaved work
     */
    dialogs() {
        return Main.layoutManager.modalDialogGroup.get_children().filter(d => d.visible && d.state !== undefined).map(d => ({
            type: d.constructor.name,
            state: d.state,
            title: d._messageDialogContent?.title ?? null,
            applications: d._applicationSection?.list.get_children().map(item => item.title) ?? [],
        }));
    }

    /**
     * Confirms the open dialog which asks to confirm logging out, restarting or powering off, as its button does.
     *
     * @param {string} signal - the D-Bus signal the button emits, ConfirmedLogout, ConfirmedReboot or ConfirmedShutdown
     * @returns {boolean} whether such a dialog was open
     */
    confirmEndSession(signal = 'ConfirmedLogout') {
        const dialog = Main.layoutManager.modalDialogGroup.get_children().find(d => d.visible && d._confirm && d._type !== undefined);
        if (!dialog)
            return false;
        dialog._confirm(signal).catch(logError);
        return true;
    }

    /**
     * @param {string} uuid - the extension's UUID
     * @returns {?{state: string, error: string}} the extension's state, such as ACTIVE, and its error, or null when
     *     GNOME Shell does not know the extension
     */
    extensionState(uuid) {
        const extension = Main.extensionManager.lookup(uuid);
        if (!extension)
            return null;
        const name = Object.keys(ExtensionState).find(key => ExtensionState[key] === extension.state) ?? `${extension.state}`;
        return {state: name, error: `${extension.error ?? ''}`};
    }

    /**
     * GNOME Shell enables extensions one after another once it has started up, and V-Shell opens a modal dialog for half
     * a second while it enables.
     *
     * @returns {boolean} whether every extension to enable has been enabled or failed, no modal dialog is open, and no
     *     modal of GNOME Shell is pushed
     */
    extensionsSettled() {
        const manager = Main.extensionManager;
        const done = [ExtensionState.ACTIVE, ExtensionState.ERROR, ExtensionState.OUT_OF_DATE];
        return (manager._enabledExtensions ?? []).every(uuid => {
            const extension = manager.lookup(uuid);
            return !extension || done.includes(extension.state);
        }) && this.dialogs().length === 0 && Main.modalCount === 0;
    }

    /**
     * @returns {object} the top bar's width and its left, center and right boxes, each with its position, its width, its
     *     natural width and its visible items in order: an item of the status area by its role, such as dateMenu, the
     *     global menu as globalMenu, and anything else by its class
     */
    topBar() {
        const roles = new Map(Object.entries(Main.panel.statusArea).map(([role, item]) => [item.container, role]));
        const describe = box => ({
            x: Math.round(box.get_transformed_position()[0]),
            width: Math.round(box.width),
            naturalWidth: Math.round(box.get_preferred_width(-1)[1]),
            items: box.get_children().filter(child => child.visible).map(child => roles.get(child) ??
                (child.has_style_class_name?.('global-menu-bar') ? 'globalMenu' : child.constructor.name)),
        });
        return {
            width: Math.round(Main.panel.width),
            left: describe(Main.panel._leftBox),
            center: describe(Main.panel._centerBox),
            right: describe(Main.panel._rightBox),
        };
    }

    /**
     * @returns {boolean} whether GNOME Shell's input method has the focus of a text field, to which it sends the text it
     *     composes
     */
    inputMethodFocused() {
        return !!Main.inputMethod?.currentFocus;
    }

    /**
     * Adds an indicator to the start of the top bar's status area, as an extension adds one, with the given width.
     *
     * @param {number} width - the width of its content, in pixels
     */
    addStatusIndicator(width) {
        this.removeStatusIndicator();
        this._indicator = new PanelMenu.Button(0.5, 'session-test-indicator', true);
        this._indicator.add_child(new St.Widget({width}));
        Main.panel.addToStatusArea('session-test-indicator', this._indicator, 0, 'right');
    }

    /**
     * Removes the indicator addStatusIndicator() added, if any.
     */
    removeStatusIndicator() {
        this._indicator?.destroy();
        this._indicator = null;
    }

    /**
     * @returns {object[]} the chrome GNOME Shell tracks, the dock and the top bar for example, each with its position,
     *     its size and whether it reserves space for itself
     */
    trackedChrome() {
        return Main.layoutManager._trackedActors.map(({actor, affectsStruts}) => {
            const [x, y] = actor.get_transformed_position();
            const [width, height] = actor.get_transformed_size();
            return {name: actor.name ?? null, type: actor.constructor.name, affectsStruts: !!affectsStruts,
                x: Math.round(x), y: Math.round(y), width: Math.round(width), height: Math.round(height),
                mapped: actor.mapped};
        });
    }

    /**
     * Maximizes a window, as double-clicking its title bar does.
     *
     * @param {number} id - the window's ID
     */
    maximizeWindow(id) {
        windowById(id).maximize(Meta.MaximizeFlags.BOTH);
    }

    /**
     * @returns {{button: ?boolean, open: boolean}} whether the screenshot button of quick settings is visible, null when
     *     there is none, and whether the screenshot UI is open
     */
    screenshotState() {
        const buttons = [];
        const walk = actor => {
            if (actor.constructor.name === 'ScreenshotItem')
                buttons.push(actor);
            actor.get_children().forEach(walk);
        };
        walk(Main.panel.statusArea.quickSettings.menu.actor);
        return {button: buttons.length ? buttons[0].visible : null, open: Main.screenshotUI.visible};
    }

    /**
     * Returns GNOME Shell's lock screen. GNOME Shell creates it only when GDM and logind run, which the test session
     * has neither of, so then one of its own is created here, which locks the screen the same way.
     *
     * @returns {Promise<object>} the lock screen
     */
    async _screenShield() {
        if (Main.screenShield)
            return Main.screenShield;
        if (!this._ownScreenShield) {
            const {ScreenShield} = await import('resource:///org/gnome/shell/ui/screenShield.js');
            this._ownScreenShield = new ScreenShield();
        }
        return this._ownScreenShield;
    }

    /**
     * Unlocks the screen, as authenticating on the lock screen does.
     */
    async unlock() {
        (await this._screenShield()).deactivate(false);
    }

    /**
     * Locks the screen, as Super+L does.
     */
    async lock() {
        (await this._screenShield()).lock(false);
    }

    /**
     * Locks the screen soon after returning, and blocks GNOME Shell for a while right after it announced that the lock
     * screen is active, as when the session is frozen for a suspend at that moment.
     *
     * @param {number} seconds - how long GNOME Shell answers nothing
     */
    async lockAndBlock(seconds) {
        const screenShield = await this._screenShield();
        const id = screenShield.connect('active-changed', () => {
            screenShield.disconnect(id);
            GLib.usleep(seconds * 1000000);
        });
        GLib.timeout_add(GLib.PRIORITY_DEFAULT, 200, () => {
            screenShield.lock(false);
            return GLib.SOURCE_REMOVE;
        });
    }

    /**
     * Shows the lock screen again and asks gsd-power to turn the screen on, as GNOME Shell does when logind announces that
     * the machine resumed, which it does not listen to in the test session.
     */
    async wakeUpScreen() {
        (await this._screenShield())._wakeUpScreen();
    }

    /**
     * @returns {boolean} whether the screen is locked
     */
    locked() {
        return Main.sessionMode.isLocked;
    }

    /**
     * @returns {object} the global menu in the top bar: whether the extension shows it, the titles of its buttons, the
     *     first being the application's name, the titles of the menus which do not fit and are in the overflow button,
     *     the title of the open menu, which is the label of the overflow button for it, the title which has the
     *     keyboard focus, which the global menu selects after Space closed its menu, the open menu's items, see
     *     describeItems(), where they are, see describeLayout(), where the menu is on the stage, the label of the item
     *     which has the keyboard focus, and the key which names the menu shown, different for each menu an application
     *     exports
     */
    globalMenu() {
        this._ensurePointer();
        const buttons = globalMenuButtons();
        if (!buttons)
            return {
                shown: false, titles: [], overflowed: [], open: null, selected: null, items: null, focus: null,
                menuKey: null,
            };
        const overflow = globalMenuOverflow();
        const open = [...buttons, overflow].find(button => button?.menu.isOpen);
        const focus = global.stage.get_key_focus();
        return {
            shown: buttons[0].get_parent().get_parent().visible,
            titles: buttons.map(button => button.label.text),
            overflowed: buttons.slice(1).filter(button => !button.reactive).map(button => button.label.text),
            open: open?.label.text ?? null,
            selected: [...buttons, overflow].find(button => button?.has_key_focus())?.label.text ?? null,
            items: open ? describeItems(open.menu) : null,
            layout: open ? describeLayout(open.menu) : null,
            bounds: open ? describeBounds(open.menu.actor) : null,
            underlinedTitles: buttons.filter(button => button.label.clutter_text.use_markup)
                .map(button => button.label.text),
            focus: focus?.label?.text ?? null,
            menuKey: Main.extensionManager.lookup('global-menu@mitar.tnode.com')?.stateObj?._menuBar?._modelKey ?? null,
        };
    }

    /**
     * Sets how long a menu or a submenu of the global menu stays invisible after it opened, so that a test does not depend
     * on how fast the application changes its items meanwhile.
     *
     * @param {number} ms - the time in milliseconds
     */
    async setGlobalMenuDrawDelay(ms) {
        const {path} = Main.extensionManager.lookup('global-menu@mitar.tnode.com');
        // The same module the extension imported.
        const {drawDelay} = await import(`file://${path}/util.js`);
        drawDelay.ms = ms;
    }

    /**
     * Starts recording the items of the open menu of the global menu each time GNOME Shell paints, or ends the
     * recording and returns it, so that a test sees also what the menu showed for a moment only.
     *
     * @param {boolean} start - true to start, false to end
     * @returns {Array|null} at the end, the items of the open menu after each paint which changed them, see
     *     describeLayout(), or null while no menu was open
     */
    recordGlobalMenu(start) {
        if (this._menuRecording) {
            global.stage.disconnect(this._menuRecording.id);
            this._menuRecording.id = 0;
        }
        if (!start) {
            const states = this._menuRecording?.states ?? [];
            this._menuRecording = null;
            return states;
        }
        const recording = {states: [], last: null, id: 0};
        recording.id = global.stage.connect('after-paint', () => {
            // A menu which opened is invisible for a moment.
            const open = [...globalMenuButtons() ?? [], globalMenuOverflow()].find(
                button => button?.menu.isOpen && button.menu.actor.get_paint_opacity() > 0);
            const items = open ? describeLayout(open.menu) : null;
            const key = JSON.stringify(items);
            if (key !== recording.last) {
                recording.last = key;
                recording.states.push(items);
            }
        });
        this._menuRecording = recording;
        return null;
    }

    /**
     * Starts recording the menu the global menu shows in the top bar each time GNOME Shell paints, or ends the
     * recording and returns it, so that a test sees also a menu bar shown for a moment only.
     *
     * @param {boolean} start - true to start, false to end
     * @returns {Promise<object[]|null>} at the end, the menu bar after each paint which changed it, until one more
     *     paint which records the menu bar of the moment, as {menuKey, titles, focus, time}, with the key of the menu
     *     shown, see globalMenu(), the titles of its top-level menus, the ID of the window which has the focus, and the
     *     time of the paint in milliseconds of the monotonic clock
     */
    async recordGlobalMenuTitles(start) {
        if (!start && this._titlesRecording) {
            // The handler of the recording was connected first, so it runs first in this paint.
            await new Promise(resolve => {
                const id = global.stage.connect('after-paint', () => {
                    global.stage.disconnect(id);
                    resolve();
                });
                global.stage.queue_redraw();
            });
        }
        if (this._titlesRecording) {
            global.stage.disconnect(this._titlesRecording.id);
            this._titlesRecording.id = 0;
        }
        if (!start) {
            const states = this._titlesRecording?.states ?? [];
            this._titlesRecording = null;
            return states;
        }
        const recording = {states: [], last: null, id: 0};
        recording.id = global.stage.connect('after-paint', () => {
            const menuBar = Main.extensionManager.lookup('global-menu@mitar.tnode.com')?.stateObj?._menuBar;
            const state = {
                menuKey: menuBar?._modelKey ?? null,
                titles: (globalMenuButtons() ?? []).slice(1).map(button => button.label.text),
                focus: global.display.focus_window?.get_id() ?? null,
            };
            const key = JSON.stringify(state);
            if (key !== recording.last) {
                recording.last = key;
                recording.states.push({...state, time: GLib.get_monotonic_time() / 1000});
            }
        });
        this._titlesRecording = recording;
        return null;
    }

    async _ensureKeyboard() {
        if (virtualDevices.keyboard)
            return;
        const seat = Clutter.get_default_backend().get_default_seat();
        virtualDevices.keyboard = seat.create_virtual_device(Clutter.InputDeviceType.KEYBOARD_DEVICE);
        // Keys sent before the new device is set up are lost.
        await sleep(500);
    }

    /**
     * Creates the virtual pointer and moves it to the middle of the screen. A pointer created while a menu is open
     * does not click its items, its press closes the menu instead, so the tests of the global menu create it before
     * they open a menu, by asking for its state.
     *
     * @returns {Promise<void>} resolved once the pointer is ready
     */
    _ensurePointer() {
        if (!virtualDevices.pointerReady) {
            // The new pointer appears in the hot corner, which would open the overview, or close it while it is open.
            const setCornerSize = size => Main.layoutManager.hotCorners.forEach(corner => corner?.setBarrierSize(size));
            setCornerSize(0);
            const seat = Clutter.get_default_backend().get_default_seat();
            virtualDevices.pointer = seat.create_virtual_device(Clutter.InputDeviceType.POINTER_DEVICE);
            virtualDevices.pointerReady = sleep(500).then(() => {
                virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), global.stage.width / 2,
                    global.stage.height / 2);
                return sleep(300);
            }).then(() => setCornerSize(Main.layoutManager.panelBox.height));
        }
        return virtualDevices.pointerReady;
    }

    /**
     * Moves the virtual pointer to the bottom of the screen, away from the menus, so that a menu which opens does not
     * open under it, where the item under it would receive the keyboard focus.
     */
    async movePointerAway() {
        await this._ensurePointer();
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), global.stage.width / 2,
            global.stage.height - 2);
        await sleep(100);
    }

    /**
     * Clicks the middle of the screen with the virtual pointer, away from the top bar.
     */
    async clickAway() {
        await this._ensurePointer();
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), global.stage.width / 2,
            global.stage.height / 2);
        await sleep(200);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        await sleep(50);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
    }

    /**
     * Clicks a point of the stage with the virtual pointer.
     *
     * @param {number} x - the point, in stage coordinates
     * @param {number} y - the point
     * @param {number} button - the button, as Clutter numbers them
     */
    async clickAt(x, y, button = Clutter.BUTTON_PRIMARY) {
        await this._ensurePointer();
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), x, y);
        await sleep(200);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), button, Clutter.ButtonState.PRESSED);
        await sleep(50);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), button, Clutter.ButtonState.RELEASED);
    }

    /**
     * Runs a function while GNOME Shell handles a click of the virtual pointer on a button added for it, as the code does
     * which runs when the user clicks or presses something. An activation token requested in it has the time of that click.
     * Mutter refuses a token without one, and with focus-new-windows set to strict, the window then opens without the focus.
     *
     * @param {Function} callback - the function
     * @throws {Error} when the click does not reach the button, as while a menu or a dialog is open
     */
    async _duringClick(callback) {
        const button = new St.Button({width: 40, height: 40});
        const {primaryMonitor} = Main.layoutManager;
        const [x, y] = [primaryMonitor.x + primaryMonitor.width - 40, primaryMonitor.y + primaryMonitor.height - 40];
        Main.layoutManager.addTopChrome(button);
        button.set_position(x, y);
        try {
            const clicked = new Promise((resolve, reject) => {
                button.connect('clicked', () => {
                    try {
                        resolve(callback());
                    } catch (e) {
                        reject(e);
                    }
                });
            });
            await this.clickAt(x + 20, y + 20);
            await Promise.race([clicked, sleep(3000).then(() => {
                throw new Error('The click did not reach the button');
            })]);
        } finally {
            button.destroy();
        }
    }

    /**
     * Moves the virtual pointer to a place on the stage.
     *
     * @param {number} x - the horizontal position
     * @param {number} y - the vertical position
     */
    async movePointer(x, y) {
        await this._ensurePointer();
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), x, y);
        await sleep(200);
    }

    /**
     * Clicks the secondary button of the virtual pointer at a place on the stage, which opens a context menu.
     *
     * @param {number} x - the horizontal position
     * @param {number} y - the vertical position
     */
    async rightClick(x, y) {
        await this.movePointer(x, y);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_SECONDARY, Clutter.ButtonState.PRESSED);
        await sleep(50);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_SECONDARY, Clutter.ButtonState.RELEASED);
    }

    /**
     * Clicks the middle of a window with the virtual pointer.
     *
     * @param {number} id - the window's ID
     */
    async clickWindow(id) {
        await this._ensurePointer();
        const rect = windowById(id).get_frame_rect();
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), rect.x + rect.width / 2, rect.y + rect.height / 2);
        await sleep(200);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        await sleep(50);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
    }

    /**
     * Waits until an actor is shown at a place on the stage which stayed the same for a moment, or for at most 3
     * seconds when it keeps moving, and returns that place.
     *
     * @param {Clutter.Actor} actor - the actor
     * @returns {Promise<number[]>} the actor's position and size on the stage, as [x, y, width, height]
     * @throws {Error} when the actor is not shown, or has no place on the stage after 3 seconds
     */
    async _placeOf(actor) {
        // A submenu opens with an animation, which moves the items below it, so a place counts only once it stayed the
        // same for a moment. Clutter allocates an actor at the next layout, and until then the allocation of a new
        // actor, as of a button or an item the global menu added a moment ago, is infinite, so its position and size
        // are NaN. A loaded machine can delay the next layout by more than the moment.
        let place = null;
        for (let i = 0; i < 30; i++) {
            const current = [...actor.get_transformed_position(), ...actor.get_transformed_size()];
            const finite = current.every(Number.isFinite);
            if (finite && actor.mapped && place?.every((value, index) => value === current[index]))
                break;
            place = finite ? current : null;
            // eslint-disable-next-line no-await-in-loop
            await sleep(100);
        }
        // An item which the menu replaced or closed meanwhile is not shown anywhere, and a click at its old place would
        // fall on something else.
        if (!actor.mapped)
            throw new Error(`${actor.label?.text ?? 'The item'} is not shown anymore`);
        const bounds = [...actor.get_transformed_position(), ...actor.get_transformed_size()];
        if (!bounds.every(Number.isFinite))
            throw new Error(`${actor.label?.text ?? 'The item'} has no place on the stage`);
        return bounds;
    }

    async _click(actor) {
        await this._ensurePointer();
        // An application can change its menu right after it opened, which moves the items below the change. Firefox does so
        // when its File menu opens for the first time. The click would then fall on another item, so the pointer follows
        // the actor until the actor stays where the pointer is.
        let place = await this._placeOf(actor);
        for (let i = 0; i < 5; i++) {
            const [x, y, width, height] = place;
            virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), x + width / 2, y + height / 2);
            // eslint-disable-next-line no-await-in-loop
            await sleep(200);
            // eslint-disable-next-line no-await-in-loop
            place = await this._placeOf(actor);
            if (place[0] === x && place[1] === y)
                break;
        }
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.PRESSED);
        await sleep(50);
        virtualDevices.pointer.notify_button(GLib.get_monotonic_time(), Clutter.BUTTON_PRIMARY, Clutter.ButtonState.RELEASED);
    }

    /**
     * Clicks a title of the global menu with a virtual pointer, which opens its menu, or closes it when it is open.
     *
     * @param {string} title - the title, or the application's name for its menu
     */
    async clickGlobalMenu(title) {
        const overflow = globalMenuOverflow();
        const button = title === overflow?.label.text ? overflow : globalMenuButtons()?.find(b => b.label.text === title);
        if (!button)
            throw new Error(`No global menu ${title}`);
        // A menu which does not fit is a submenu of the overflow button.
        if (!button.reactive) {
            if (!overflow.menu.isOpen)
                await this._click(overflow);
            await this.clickGlobalMenuItem(title);
            return;
        }
        await this._click(button);
    }

    /**
     * Clicks an item of the open global menu with a virtual pointer, also an item of an open submenu, and clicking a
     * submenu opens it.
     *
     * @param {string} label - the label of the item
     */
    async clickGlobalMenuItem(label) {
        const open = [...globalMenuButtons() ?? [], globalMenuOverflow()].find(button => button?.menu.isOpen);
        let item = open && findItem(open.menu, label);
        // The submenu which has the item can still be opening.
        for (let i = 0; i < 20 && open && !item; i++) {
            // eslint-disable-next-line no-await-in-loop
            await sleep(100);
            item = findItem(open.menu, label);
        }
        if (!open)
            throw new Error(`No global menu is open, so it has no item ${label}`);
        if (!item) {
            throw new Error(`No item ${label} in the open global menu, which has ` +
                `${JSON.stringify(describeItems(open.menu))}`);
        }
        await this._click(item);
    }

    /**
     * Moves the virtual pointer onto a button of the top bar, without a click. While a menu of the top bar is open,
     * GNOME Shell opens the menu of the button the pointer enters instead.
     *
     * @param {string} target - a title of the global menu, or the role of an item of the top bar's status area, such
     *     as dateMenu
     */
    async hoverTopBar(target) {
        const button = Object.hasOwn(Main.panel.statusArea, target)
            ? Main.panel.statusArea[target] : globalMenuButtons()?.find(b => b.label.text === target);
        if (!button)
            throw new Error(`No button ${target} in the top bar`);
        await this._ensurePointer();
        const [x, y, width, height] = await this._placeOf(button);
        virtualDevices.pointer.notify_absolute_motion(GLib.get_monotonic_time(), x + width / 2, y + height / 2);
        await sleep(200);
    }

    /**
     * @returns {string[]} the roles of the items of the top bar's status area whose menu is open, such as dateMenu
     */
    openTopBarMenus() {
        return Object.entries(Main.panel.statusArea).filter(([, item]) => item?.menu?.isOpen).map(([role]) => role);
    }

    /**
     * Presses the keys of a shortcut and releases them one after another, as fingers do.
     *
     * @param {string[]} keys - the names of the keys' keysyms, in the order in which they are pressed
     * @param {string[]} released - the same names in the order in which the keys are released
     * @param {number} held - for how many milliseconds all keys are held
     * @param {number} apart - how many milliseconds pass between two releases
     */
    async pressShortcut(keys, released, held, apart) {
        for (const key of keys)
            await this.setKey(key, true);
        await sleep(held);
        for (const key of released) {
            await this.setKey(key, false);
            await sleep(apart);
        }
    }

    /**
     * Presses a key and releases it later, so that the key is held meanwhile, as pressKey() does not do.
     *
     * @param {string} key - the name of the key's keysym
     * @param {boolean} pressed - whether to press or release it
     */
    async setKey(key, pressed) {
        await this._ensureKeyboard();
        const keyval = Clutter[`KEY_${key}`];
        if (keyval === undefined)
            throw new Error(`No key ${key}`);
        virtualDevices.keyboard.notify_keyval(GLib.get_monotonic_time(), keyval,
            pressed ? Clutter.KeyState.PRESSED : Clutter.KeyState.RELEASED);
    }
}

export default class SessionTestExtension extends Extension {
    enable() {
        // Eval works only in unsafe mode, which is otherwise turned on only from Looking Glass.
        global.context.unsafe_mode = true;
        globalThis.sessionTest = new SessionTest();
    }

    disable() {
        globalThis.sessionTest.destroy();
        delete globalThis.sessionTest;
        global.context.unsafe_mode = false;
    }
}
