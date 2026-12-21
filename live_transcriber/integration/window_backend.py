from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time

from PySide6.QtCore import QObject, QPoint, QRect, Signal
from PySide6.QtGui import QGuiApplication

log = logging.getLogger(__name__)

DBUS_NAME = "org.gnome.Shell.Extensions.LiveTranscriber"
DBUS_PATH = "/org/gnome/Shell/Extensions/LiveTranscriber"
DBUS_IFACE = "org.gnome.Shell.Extensions.LiveTranscriber"


def _is_wayland() -> bool:
    if os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return True
    return bool(os.environ.get("WAYLAND_DISPLAY")) and os.environ.get("XDG_SESSION_TYPE", "").lower() != "x11"


class WindowBackend(QObject):
    name = "native"
    note = ""
    wayland_fallback = False
    action_received = Signal(str)

    def __init__(self, window):
        super().__init__(window)
        self._window = window

    # overridden by subclasses
    def available_geometry(self, hint: QPoint) -> QRect:
        raise NotImplementedError

    def register(self) -> bool:
        return True

    def unregister(self) -> None:
        pass

    def move_resize(self, x: int, y: int, w: int, h: int) -> None:
        self._window.setGeometry(int(x), int(y), int(w), int(h))

    def move(self, x: int, y: int) -> None:
        self._window.move(int(x), int(y))

    def set_above(self, above: bool) -> None:
        pass


class NativeBackend(WindowBackend):
    name = "native"

    def available_geometry(self, hint: QPoint) -> QRect:
        screen = QGuiApplication.screenAt(hint)
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def set_above(self, above: bool) -> None:
        from PySide6.QtCore import Qt

        win = self._window
        if bool(win.windowFlags() & Qt.WindowStaysOnTopHint) == bool(above):
            return
        was_visible = win.isVisible()
        win.setWindowFlag(Qt.WindowStaysOnTopHint, above)
        if was_visible:
            win.show()


class GnomeWaylandBackend(WindowBackend):
    name = "gnome-helper"

    def __init__(self, window):
        super().__init__(window)
        from jeepney import DBusAddress
        from jeepney.io.blocking import open_dbus_connection

        self._conn = open_dbus_connection(bus="SESSION")
        self._addr = DBusAddress(DBUS_PATH, bus_name=DBUS_NAME, interface=DBUS_IFACE)
        self._win_id = 0
        self._lock = threading.Lock()
        self._signal_thread: threading.Thread | None = None
        self._action_cb = None
        self._stopped = False
        self._call("GetWorkAreaAt", "ii", (0, 0))

    # D-Bus helpers
    def _call(self, method: str, signature: str | None, body: tuple = ()):
        from jeepney import new_method_call

        msg = new_method_call(self._addr, method, signature, tuple(body))
        with self._lock:
            reply = self._conn.send_and_get_reply(msg, timeout=1.5)
        return reply.body

    # WindowBackend API
    def available_geometry(self, hint: QPoint) -> QRect:
        try:
            body = self._call("GetWorkAreaAt", "ii", (int(hint.x()), int(hint.y())))
            data = json.loads(body[0])
            w, h = int(data.get("width", 0)), int(data.get("height", 0))
            if w > 0 and h > 0:
                return QRect(int(data.get("x", 0)), int(data.get("y", 0)), w, h)
        except Exception as exc:
            log.debug("GetWorkAreaAt failed: %s", exc)
        screen = QGuiApplication.screenAt(hint) or QGuiApplication.primaryScreen()
        return screen.availableGeometry()

    def register(self) -> bool:
        win = self._window
        title = win.windowTitle() or "Live Audio Transcriber"
        wm_class = "live-transcriber"
        try:
            body = self._call("RegisterWindow", "ssi", (title, wm_class, os.getpid()))
            wid = int(body[0]) if body else 0
        except Exception as exc:
            log.warning("RegisterWindow failed: %s", exc)
            wid = 0
        self._win_id = wid
        if wid:
            log.info("registered overlay window with the GNOME helper (id=%s)", wid)
        return bool(wid)

    def unregister(self) -> None:
        self._stopped = True
        if self._win_id:
            try:
                self._call("UnregisterWindow", "u", (self._win_id,))
            except Exception:
                pass
            self._win_id = 0

    def move_resize(self, x: int, y: int, w: int, h: int) -> None:
        self._window.resize(int(w), int(h))
        if not self._win_id:
            return
        try:
            self._call("MoveResize", "uiiii", (self._win_id, int(x), int(y), int(w), int(h)))
        except Exception as exc:
            log.debug("MoveResize failed: %s", exc)

    def move(self, x: int, y: int) -> None:
        self.move_resize(int(x), int(y), self._window.width(), self._window.height())

    def set_above(self, above: bool) -> None:
        if self._win_id:
            try:
                self._call("SetAbove", "ub", (self._win_id, bool(above)))
            except Exception as exc:
                log.debug("SetAbove failed: %s", exc)

    # hotkey actions
    def set_action_handler(self, callback) -> None:
        self._action_cb = callback
        if self._signal_thread is not None:
            return
        self._signal_thread = threading.Thread(target=self._signal_loop, name="gnome-helper-signals", daemon=True)
        self._signal_thread.start()

    def _signal_loop(self) -> None:
        from collections import deque

        from jeepney import HeaderFields, MatchRule
        from jeepney.io.blocking import open_dbus_connection

        while not self._stopped:
            conn = None
            try:
                conn = open_dbus_connection(bus="SESSION")
                q: deque = deque()
                conn.filter(MatchRule(type="signal", interface=DBUS_IFACE, member="Action"), queue=q)
                while not self._stopped:
                    msg = conn.recv_until_filtered(q, timeout=1.0)
                    if msg is None:
                        continue
                    fields = msg.header.fields
                    if fields.get(HeaderFields.member) == "Action" and msg.body:
                        action = msg.body[0]
                        if isinstance(action, (bytes, bytearray)):
                            action = action.decode("utf-8", "replace")
                        if self._action_cb:
                            try:
                                self._action_cb(str(action))
                            except Exception:
                                log.exception("action handler failed")
            except Exception as exc:
                if self._stopped:
                    break
                log.debug("GNOME helper signal connection lost (%s); retrying", exc)
                try:
                    if conn is not None:
                        conn.close()
                except Exception:
                    pass
                time.sleep(1.0)


def gnome_helper_available() -> bool:
    try:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        conn = open_dbus_connection(bus="SESSION")
        try:
            addr = DBusAddress("/org/freedesktop/DBus", bus_name="org.freedesktop.DBus", interface="org.freedesktop.DBus")
            msg = new_method_call(addr, "NameHasOwner", "s", (DBUS_NAME,))
            reply = conn.send_and_get_reply(msg, timeout=1.0)
            return bool(reply.body and reply.body[0])
        finally:
            conn.close()
    except Exception:
        return False


def create_backend(window) -> WindowBackend:
    if sys.platform.startswith("linux") and _is_wayland():
        try:
            return GnomeWaylandBackend(window)
        except Exception as exc:
            log.info("GNOME helper extension not reachable (%s); falling back to native window flags", exc)
            backend = NativeBackend(window)
            backend.wayland_fallback = True
            backend.note = (
                "GNOME Wayland: always-on-top and exact positioning need the helper extension. "
                "Run 'bash gnome-extension/install_gnome_extension.sh' and log in again."
            )
            return backend
    return NativeBackend(window)
