from __future__ import annotations

import logging
import sys

log = logging.getLogger(__name__)

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

# action -> (modifiers, virtual-key)
DEFAULT_HOTKEYS: dict[str, tuple[int, int]] = {
    "toggle-background": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("B")),
    "font-increase": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0xBB),  # '=' / '+'
    "font-decrease": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 0xBD),  # '-'
    "toggle-overlay": (MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, ord("H")),
}


class HotkeyManager:
    """Platform hotkey registrar.  On non-Windows platforms this is a no-op
    (Linux uses in-app shortcuts, the GNOME helper's D-Bus signals, or the
    ``--action`` CLI wired to a desktop custom shortcut)."""

    def __init__(self):
        self._actions: dict[int, str] = {}
        self.enabled = False

    def install(self, hwnd: int) -> list[str]:
        if sys.platform != "win32":
            return []
        import ctypes
        from ctypes import wintypes

        warnings: list[str] = []
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        hid = 0
        for action, (mods, vk) in DEFAULT_HOTKEYS.items():
            hid += 1
            ok = user32.RegisterHotKey(hwnd, hid, mods, vk)
            if ok:
                self._actions[hid] = action
            else:
                err = ctypes.get_last_error()
                reason = "already registered by another application" if err == 1409 else f"error {err}"
                warnings.append(f"Hotkey for {action} could not be registered: {reason}")
        self.enabled = bool(self._actions)
        return warnings

    def uninstall(self, hwnd: int | None = None) -> None:
        if sys.platform != "win32" or not self._actions:
            return
        import ctypes

        user32 = ctypes.windll.user32
        for hid in list(self._actions):
            try:
                if hwnd is not None:
                    user32.UnregisterHotKey(ctypes.c_void_p(int(hwnd)), hid)
                else:
                    user32.UnregisterHotKey(None, hid)
            except Exception:
                pass
        self._actions.clear()

    def handle_native_message(self, message_ptr) -> str | None:
        if sys.platform != "win32":
            return None
        import ctypes
        from ctypes import wintypes

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", ctypes.c_size_t),
                ("lParam", ctypes.c_ssize_t),
                ("time", wintypes.DWORD),
                ("pt_x", wintypes.LONG),
                ("pt_y", wintypes.LONG),
            ]

        try:
            msg = MSG.from_address(int(message_ptr))
        except Exception:
            return None
        if msg.message == WM_HOTKEY:
            return self._actions.get(int(msg.wParam))
        return None
