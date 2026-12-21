"""App/tray icon asset loading."""
from __future__ import annotations

import struct

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from live_transcriber.ui import icons

def test_active_assets_exist():
    assets = icons.assets_dir()
    master = icons.asset_path()
    assert master is not None and master.name == icons.ACTIVE_ICON == "appicon.png"
    m = QImage(str(master))
    assert (m.width(), m.height()) == (1024, 1024)
    assert m.hasAlphaChannel()
    # transparent canvas corners; artwork centred inside the rounded tile
    assert m.pixelColor(0, 0).alpha() == 0
    assert m.pixelColor(512, 512).alpha() == 255
    for sz in icons.HINTED_SIZES:
        p = assets / f"appicon-{sz}.png"
        assert p.is_file(), f"missing hinted rendition {p.name}"
        h = QImage(str(p))
        assert (h.width(), h.height()) == (sz, sz)
    # the old blue placeholder icon / candidate must be gone
    assert not (assets / "appicon-alt.png").exists()


def test_make_icon_has_all_sizes(qapp):
    icon = icons.make_icon()
    assert not icon.isNull()
    sizes = {(s.width(), s.height()) for s in icon.availableSizes()}
    for expected in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        assert (expected, expected) in sizes
    assert not icon.pixmap(32, 32).isNull()


def test_make_pixmap_uses_asset_alpha_margin(qapp):
    pm = icons.make_pixmap(64)
    assert pm.width() == 64 and pm.height() == 64
    img = pm.toImage()
    # rounded tile: corners stay transparent, the centre is opaque artwork
    assert img.pixelColor(0, 0).alpha() == 0
    assert img.pixelColor(32, 32).alpha() == 255
    assert img.pixelColor(1, 32).alpha() == 0


def _rgba(img: QImage) -> bytes:
    return bytes(img.convertToFormat(QImage.Format_RGBA8888).constBits())


def test_small_sizes_use_hinted_renditions(qapp):
    # 16 px comes from the 1:1 hinted drawing (3 waveform bars), i.e. appicon-16.png
    pm16 = icons.make_pixmap(16).toImage()
    hinted = QImage(str(icons.assets_dir() / "appicon-16.png"))
    scaled = QImage(str(icons.asset_path())).scaled(16, 16, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    a, b, c = _rgba(pm16), _rgba(hinted), _rgba(scaled)
    # same drawing (the pixmap round-trip may shift a channel by a few units)
    assert max(abs(x - y) for x, y in zip(a, b)) <= 8
    # ... and clearly not the downscaled 5-bar master (which blurs at 16 px)
    assert sum(abs(x - y) for x, y in zip(a, c)) > 1500


def test_fallback_without_asset(qapp, tmp_path, monkeypatch):
    empty = tmp_path / "assets"
    empty.mkdir()
    monkeypatch.setattr(icons, "assets_dir", lambda: empty)
    icons._load_image.cache_clear()
    try:
        assert icons.asset_path() is None
        icon = icons.make_icon()
        assert not icon.isNull()
        pm = icons.make_pixmap(48)
        assert pm.width() == 48 and not pm.isNull()
        assert pm.toImage().pixelColor(24, 24).alpha() == 255
    finally:
        monkeypatch.undo()
        icons._load_image.cache_clear()


def test_windows_ico_asset_is_valid():
    ico = icons.assets_dir() / "appicon.ico"
    assert ico.is_file(), "missing appicon.ico in live_transcriber/assets"
    data = ico.read_bytes()
    reserved, typ, count = struct.unpack("<HHH", data[:6])
    assert (reserved, typ) == (0, 1)
    sizes = []
    for i in range(count):
        w, h, _cc, _res, _planes, bpp, size, off = struct.unpack("<BBBBHHII", data[6 + 16 * i : 6 + 16 * (i + 1)])
        assert bpp == 32
        assert data[off : off + 4] == b"\x89PNG"  # PNG-compressed entry
        assert off + size <= len(data)
        sizes.append(w or 256)
    assert sizes == [16, 24, 32, 48, 64, 128, 256]
