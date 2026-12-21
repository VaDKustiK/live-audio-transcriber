from __future__ import annotations

from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from .icons import make_icon


class TrayIcon(QSystemTrayIcon):
    def __init__(self, parent=None):
        super().__init__(make_icon(64), parent)
        self.setToolTip("Live Audio Transcriber")
        menu = QMenu()
        self.status_action = menu.addAction("Starting…")
        self.status_action.setEnabled(False)
        menu.addSeparator()
        self.show_action = menu.addAction("Hide overlay")
        self.bg_action = menu.addAction("Toggle background")
        self.settings_action = menu.addAction("Settings…")
        self.config_action = menu.addAction("Open config folder")
        menu.addSeparator()
        self.quit_action = menu.addAction("Quit")
        self.setContextMenu(menu)
        self._menu = menu

    def set_status(self, text: str) -> None:
        self.status_action.setText(text or "Running")
        self.setToolTip(f"Live Audio Transcriber\n{text}" if text else "Live Audio Transcriber")

    def set_show_text(self, visible: bool) -> None:
        self.show_action.setText("Hide overlay" if visible else "Show overlay")

    def set_bg_text(self, background_enabled: bool) -> None:
        self.bg_action.setText("Switch to text-only mode" if background_enabled else "Show caption background")
