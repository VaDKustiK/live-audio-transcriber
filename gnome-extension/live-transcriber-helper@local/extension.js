/* Live Transcriber Helper - GNOME Shell extension (GNOME 45 - 49).
 *
 * Exposes the D-Bus interface org.gnome.Shell.Extensions.LiveTranscriber on
 * the session bus at /org/gnome/Shell/Extensions/LiveTranscriber so the
 * Live Audio Transcriber Python app can, on GNOME Wayland where clients
 * cannot do these things themselves:
 *
 *   RegisterWindow(title, wm_class, pid) -> window id
 *       finds the overlay window, makes it always-on-top, hides it from the
 *       taskbar / overview / Alt+Tab and pins it to all workspaces
 *   UnregisterWindow(id)
 *   SetAbove(id, above)
 *   MoveResize(id, x, y, width, height)   compositor-side move (Wayland!)
 *   GetRect(id) -> JSON {x, y, width, height}
 *   GetWorkAreaAt(x, y) -> JSON {x, y, width, height, scale}
 *
 * and emits the signal Action(name) for global hotkeys defined in the
 * extension's GSettings schema (toggle-background, font-increase,
 * font-decrease, toggle-overlay).
 */
import GLib from 'gi://GLib';
import Gio from 'gi://Gio';
import Meta from 'gi://Meta';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';

const BUS_NAME = 'org.gnome.Shell.Extensions.LiveTranscriber';
const OBJECT_PATH = '/org/gnome/Shell/Extensions/LiveTranscriber';
const IFACE_XML = `
<node>
  <interface name="org.gnome.Shell.Extensions.LiveTranscriber">
    <method name="RegisterWindow">
      <arg type="s" direction="in" name="title"/>
      <arg type="s" direction="in" name="wm_class"/>
      <arg type="i" direction="in" name="pid"/>
      <arg type="u" direction="out" name="window_id"/>
    </method>
    <method name="UnregisterWindow">
      <arg type="u" direction="in" name="window_id"/>
    </method>
    <method name="SetAbove">
      <arg type="u" direction="in" name="window_id"/>
      <arg type="b" direction="in" name="above"/>
    </method>
    <method name="MoveResize">
      <arg type="u" direction="in" name="window_id"/>
      <arg type="i" direction="in" name="x"/>
      <arg type="i" direction="in" name="y"/>
      <arg type="i" direction="in" name="width"/>
      <arg type="i" direction="in" name="height"/>
    </method>
    <method name="GetRect">
      <arg type="u" direction="in" name="window_id"/>
      <arg type="s" direction="out" name="rect_json"/>
    </method>
    <method name="GetWorkAreaAt">
      <arg type="i" direction="in" name="x"/>
      <arg type="i" direction="in" name="y"/>
      <arg type="s" direction="out" name="area_json"/>
    </method>
    <signal name="Action">
      <arg type="s" name="action"/>
    </signal>
  </interface>
</node>`;

const KEYBINDINGS = ['toggle-background', 'font-increase', 'font-decrease', 'toggle-overlay'];

export default class LiveTranscriberHelperExtension extends Extension {
    enable() {
        this._windows = new Map(); // id -> { win, patched: bool }
        this._nextId = 1;
        this._dbus = null;
        this._settings = this.getSettings();
        this._busId = Gio.bus_own_name(
            Gio.BusType.SESSION,
            BUS_NAME,
            Gio.BusNameOwnerFlags.NONE,
            (connection) => {
                try {
                    this._dbus = Gio.DBusExportedObject.wrapJSObject(IFACE_XML, this);
                    this._dbus.export(connection, OBJECT_PATH);
                } catch (e) {
                    logError(e, 'LiveTranscriber: D-Bus export failed');
                }
            },
            null,
            null
        );
        for (const name of KEYBINDINGS) {
            try {
                global.display.add_keybinding(
                    name, this._settings, Meta.KeyBindingFlags.NONE,
                    () => this._emitAction(name));
            } catch (e) {
                logError(e, `LiveTranscriber: could not add keybinding ${name}`);
            }
        }
    }

    disable() {
        for (const name of KEYBINDINGS) {
            try {
                global.display.remove_keybinding(name);
            } catch (e) {
                // ignore
            }
        }
        for (const id of [...this._windows.keys()])
            this._restoreWindow(id);
        this._windows.clear();
        if (this._dbus) {
            try {
                this._dbus.unexport();
            } catch (e) {
                // ignore
            }
            this._dbus = null;
        }
        if (this._busId) {
            Gio.bus_unown_name(this._busId);
            this._busId = 0;
        }
        this._settings = null;
    }

    // ------------------------------------------------------------ D-Bus API
    RegisterWindow(title, wmClass, pid) {
        const win = this._findWindow(title || '', wmClass || '', pid || 0);
        if (!win)
            return 0;
        const id = this._nextId++;
        const entry = {win, patched: false};
        this._windows.set(id, entry);
        this._makeAbove(win, true);
        this._pinWorkspace(win, true);
        entry.patched = this._hideFromLists(win);
        // the window may be re-mapped later; re-apply above when it is raised
        try {
            const compositor = win.get_compositor_private();
            if (compositor) {
                entry.signals = [];
                entry.signals.push([compositor, compositor.connect('unmanaged', () => {
                    entry.win = null;
                })]);
            }
        } catch (e) {
            // ignore
        }
        return id;
    }

    UnregisterWindow(id) {
        this._restoreWindow(id);
        this._windows.delete(id);
    }

    SetAbove(id, above) {
        const entry = this._windows.get(id);
        if (!entry || !entry.win)
            return;
        this._makeAbove(entry.win, !!above);
    }

    MoveResize(id, x, y, width, height) {
        const entry = this._windows.get(id);
        if (!entry || !entry.win)
            return;
        const win = entry.win;
        try {
            const w = Math.max(1, Math.round(width));
            const h = Math.max(1, Math.round(height));
            // move_resize_frame(user_op, x, y, w, h): executed by the compositor,
            // which is the only way to position a Wayland client window.
            win.move_resize_frame(true, Math.round(x), Math.round(y), w, h);
            // moving may re-stack; keep it on top
            this._makeAbove(win, true);
        } catch (e) {
            logError(e, 'LiveTranscriber: MoveResize failed');
        }
    }

    GetRect(id) {
        const entry = this._windows.get(id);
        if (!entry || !entry.win)
            return JSON.stringify({x: 0, y: 0, width: 0, height: 0});
        try {
            const r = entry.win.get_frame_rect();
            return JSON.stringify({x: r.x, y: r.y, width: r.width, height: r.height});
        } catch (e) {
            return JSON.stringify({x: 0, y: 0, width: 0, height: 0});
        }
    }

    GetWorkAreaAt(x, y) {
        try {
            const monitor = this._monitorAt(x, y);
            const geom = global.display.get_monitor_geometry(monitor);
            let area = geom;
            try {
                const wa = global.workspace_manager.get_work_area_for_monitor(monitor);
                if (wa && wa.width > 0)
                    area = wa;
            } catch (e) {
                // fall back to the full monitor geometry
            }
            return JSON.stringify({
                x: area.x, y: area.y, width: area.width, height: area.height,
                scale: global.display.get_monitor_scale(monitor),
            });
        } catch (e) {
            logError(e, 'LiveTranscriber: GetWorkAreaAt failed');
            return JSON.stringify({x: 0, y: 0, width: 0, height: 0, scale: 1});
        }
    }

    // ------------------------------------------------------------ internals
    _emitAction(name) {
        try {
            if (this._dbus)
                this._dbus.emit_signal('Action', new GLib.Variant('(s)', [name]));
        } catch (e) {
            logError(e, 'LiveTranscriber: emitting Action failed');
        }
    }

    _allWindows() {
        const out = [];
        const seen = new Set();
        try {
            for (const w of global.display.get_tab_list(Meta.TabList.NORMAL_ALL, null)) {
                if (!seen.has(w)) {
                    seen.add(w);
                    out.push(w);
                }
            }
        } catch (e) {
            // ignore
        }
        // also sweep every workspace (tab list can omit helper windows)
        try {
            const n = global.workspace_manager.get_n_workspaces();
            for (let i = 0; i < n; i++) {
                for (const w of global.workspace_manager.get_workspace_by_index(i).list_windows()) {
                    if (!seen.has(w)) {
                        seen.add(w);
                        out.push(w);
                    }
                }
            }
        } catch (e) {
            // ignore
        }
        return out;
    }

    _findWindow(title, wmClass, pid) {
        const wins = this._allWindows();
        const lower = s => (s || '').toLowerCase();
        // 1) exact title match (the app sets a unique title for the overlay)
        let win = wins.find(w => w.get_title() === title);
        // 2) wm_class / app id match
        if (!win && wmClass) {
            win = wins.find(w =>
                lower(w.get_wm_class()) === lower(wmClass) ||
                lower(w.get_wm_class_instance?.()) === lower(wmClass) ||
                lower(w.get_gtk_application_id?.()) === lower(wmClass));
        }
        // 3) process id (works for X11 and most Wayland clients)
        if (!win && pid > 0) {
            win = wins.find(w => {
                try {
                    return w.get_pid() === pid;
                } catch (e) {
                    return false;
                }
            });
        }
        return win || null;
    }

    _makeAbove(win, above) {
        try {
            if (above)
                win.make_above();
            else
                win.unmake_above();
        } catch (e) {
            logError(e, 'LiveTranscriber: make_above failed');
        }
    }

    _pinWorkspace(win, stick) {
        try {
            if (stick)
                win.stick();
            else
                win.unstick();
        } catch (e) {
            // ignore
        }
    }

    /* Hide the window from the dash, Alt+Tab, the overview and workspace
     * thumbnails.  GNOME 49+ has Meta.Window.hide_from_window_list(); on
     * GNOME 45-48 the Wayland skip-taskbar property is read-only, so the JS
     * window object is made to answer skip_taskbar = true (this is what the
     * shell's switchers, dash and overview read).  Returns true if patched. */
    _hideFromLists(win) {
        try {
            if (typeof win.hide_from_window_list === 'function') {
                win.hide_from_window_list();
                return false;
            }
        } catch (e) {
            // fall through to the JS override
        }
        try {
            Object.defineProperty(win, 'skip_taskbar', {
                configurable: true,
                enumerable: false,
                get: () => true,
            });
            return true;
        } catch (e) {
            logError(e, 'LiveTranscriber: could not hide window from lists');
            return false;
        }
    }

    _restoreWindow(id) {
        const entry = this._windows.get(id);
        if (!entry)
            return;
        const win = entry.win;
        if (win) {
            try {
                if (typeof win.show_in_window_list === 'function')
                    win.show_in_window_list();
            } catch (e) {
                // ignore
            }
            if (entry.patched) {
                try {
                    delete win.skip_taskbar;
                } catch (e) {
                    // ignore
                }
            }
            this._makeAbove(win, false);
            this._pinWorkspace(win, false);
        }
        try {
            for (const [obj, sigId] of entry.signals || [])
                obj.disconnect(sigId);
        } catch (e) {
            // ignore
        }
        entry.win = null;
    }

    _monitorAt(x, y) {
        let best = -1;
        let bestIndex = global.display.get_primary_monitor();
        try {
            const n = global.display.get_n_monitors();
            for (let i = 0; i < n; i++) {
                const g = global.display.get_monitor_geometry(i);
                if (x >= g.x && x < g.x + g.width && y >= g.y && y < g.y + g.height)
                    return i;
                // fall back to the nearest monitor (largest overlap of a 1x1 point)
                const dx = Math.max(g.x - x, 0, x - (g.x + g.width));
                const dy = Math.max(g.y - y, 0, y - (g.y + g.height));
                const dist = dx * dx + dy * dy;
                if (best < 0 || dist < best) {
                    best = dist;
                    bestIndex = i;
                }
            }
        } catch (e) {
            // ignore
        }
        return bestIndex;
    }
}
