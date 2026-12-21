from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap

#: Master icon file inside the assets directory.
ACTIVE_ICON = "appicon.png"

#: Sizes that ship as their own 1:1 rendition (``appicon-16.png`` ...).
HINTED_SIZES = (16, 20, 24, 32, 48)

#: Sizes baked into every QIcon (tray, window, taskbar, Alt+Tab switches).
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def assets_dir() -> Path:
    here = Path(__file__).resolve().parent.parent / "assets"
    if here.is_dir():
        return here
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "live_transcriber" / "assets"
    return here


def asset_path(name: str | None = None) -> Path | None:
    p = assets_dir() / (name or ACTIVE_ICON)
    return p if p.is_file() else None


@lru_cache(maxsize=16)
def _load_image(name: str) -> QImage | None:
    path = asset_path(name)
    if path is None:
        return None
    img = QImage(str(path))
    return None if img.isNull() else img


def _fit(img: QImage, size: int) -> QImage:
    if img.width() == size and img.height() == size:
        return img
    return img.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


def _render_image(size: int) -> QImage | None:
    if size in HINTED_SIZES:
        hinted = _load_image(f"{Path(ACTIVE_ICON).stem}-{size}.png")
        if hinted is not None:
            return _fit(hinted, size)
    master = _load_image(ACTIVE_ICON)
    if master is None:
        return None
    return _fit(master, size)


def make_pixmap(size: int = 64) -> QPixmap:
    img = _render_image(size)
    return QPixmap.fromImage(img) if img is not None else _fallback_pixmap(size)


def make_icon(size: int | None = None) -> QIcon:
    icon = QIcon()
    for sz in ICON_SIZES:
        img = _render_image(sz)
        if img is not None:
            icon.addPixmap(QPixmap.fromImage(img))
        elif sz <= 128:
            icon.addPixmap(_fallback_pixmap(sz))
    return icon


def _fallback_pixmap(px: int) -> QPixmap:
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    s = px / 64.0
    rect = QRectF(2 * s, 2 * s, 60 * s, 60 * s)
    grad = QLinearGradient(rect.topLeft(), rect.bottomRight())
    grad.setColorAt(0.0, QColor("#5B7CFA"))
    grad.setColorAt(1.0, QColor("#7C4DFF"))
    path = QPainterPath()
    path.addRoundedRect(rect, 15 * s, 15 * s)
    p.fillPath(path, grad)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor(255, 255, 255, 240))
    for x, y, h in [(16, 26, 34), (22, 18, 40), (30, 30, 26), (38, 20, 44), (46, 28, 30)]:
        p.drawRoundedRect(QRectF(x * s, y * s, 5 * s, h * s), 2.5 * s, 2.5 * s)
    p.end()
    return pm
