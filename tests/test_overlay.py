"""Offscreen tests for the overlay window: hover-freeze, selection, Alt-drag,
clamping, font zoom and rendering."""
from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QEnterEvent, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication

from live_transcriber.integration.window_backend import NativeBackend
from live_transcriber.transcript import TranscriptModel
from live_transcriber.ui.overlay import OverlayWindow, clamp_position


class FakeBackend(NativeBackend):
    """Native backend with a fixed work area so multi-monitor clamping can be tested."""

    def __init__(self, window, rect: QRect):
        super().__init__(window)
        self.rect = rect
        self.moves: list[tuple[int, int, int, int]] = []

    def available_geometry(self, hint: QPoint) -> QRect:
        return QRect(self.rect)

    def move_resize(self, x, y, w, h):
        self.moves.append((x, y, w, h))
        super().move_resize(x, y, w, h)


@pytest.fixture()
def overlay(qapp, tmp_config):
    model = TranscriptModel()
    ov = OverlayWindow(tmp_config, model, None)
    backend = FakeBackend(ov, QRect(0, 0, 1920, 1040))
    ov.attach_backend(backend)
    ov.apply_config()
    ov.show()
    qapp.processEvents()
    yield ov, model, backend, tmp_config
    ov.close()


def test_clamp_position_pure():
    avail = QRect(0, 0, 1920, 1040)
    assert clamp_position(100, 100, 400, 100, avail) == (100, 100)
    assert clamp_position(-500, -500, 400, 100, avail) == (0, 0)
    assert clamp_position(5000, 5000, 400, 100, avail) == (1520, 940)
    assert clamp_position(-100, 500, 3000, 100, avail) == (0, 500)
    second = QRect(1920, 0, 1920, 1040)
    assert clamp_position(1900, 300, 400, 100, second) == (1920, 300)


def test_initial_placement_is_bottom_centred_inside_work_area(overlay, qapp):
    ov, model, backend, cfg = overlay
    x, y, w, h = ov.current_geometry()
    assert w >= 160 and h > 20
    assert x == (1920 - w) // 2
    assert 0 <= y and y + h <= 1040
    # close to the bottom of the work area
    assert 1040 - (y + h) >= 50
    assert w <= int(1920 * 0.75) + 2


def test_text_is_rendered_and_partial_then_final(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_partial("system", 1, "Hello world")
    qapp.processEvents()
    assert "Hello world" in ov.text.toPlainText()
    assert "#subtitleText" not in ov.text.toPlainText()  # html rendered as text
    model.on_final("system", 1, "Hello world.")
    qapp.processEvents()
    assert "Hello world." in ov.text.toPlainText()
    assert "Hello world\n" not in ov.text.toPlainText()


def test_max_lines_limits_rendered_lines(overlay, qapp):
    ov, model, backend, cfg = overlay
    for i in range(1, 8):
        model.on_final("system", i, f"Sentence number {i}")
    qapp.processEvents()
    txt = ov.text.toPlainText()
    assert "Sentence number 7" in txt and "Sentence number 4" in txt
    assert "Sentence number 3" not in txt
    assert txt.count("Sentence number") == 4


def test_long_text_wraps_within_max_width_and_stays_on_screen(overlay, qapp):
    ov, model, backend, cfg = overlay
    long_text = " ".join(["word"] * 120)
    model.on_final("system", 1, long_text)
    qapp.processEvents()
    x, y, w, h = ov.current_geometry()
    assert w <= int(1920 * 0.75) + 3
    assert x >= 0 and x + w <= 1920 and y >= 0 and y + h <= 1040
    assert h > 60  # wrapped to several lines
    # the rich text document height matches what we reserved
    assert ov.text.height() == ov.text.document().size().height() or abs(ov.text.height() - ov.text.document().size().height()) <= 2


def test_source_label_prefix(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "From the meeting")
    ov.set_show_labels(True)
    qapp.processEvents()
    assert "[System]" in ov.text.toPlainText()
    model.on_final("mic", 1, "From me")
    qapp.processEvents()
    assert "[You]" in ov.text.toPlainText()
    ov.set_show_labels(False)
    qapp.processEvents()
    assert "[System]" not in ov.text.toPlainText()


def test_hover_freezes_text_and_leave_flushes(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "First line")
    qapp.processEvents()
    assert "First line" in ov.text.toPlainText()

    QApplication.sendEvent(ov, QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(50, 50)))
    assert ov._hovered is True
    model.on_partial("system", 2, "Second line")
    model.on_final("system", 2, "Second line final")
    qapp.processEvents()
    # frozen: the widget still shows the old text ...
    assert "Second line" not in ov.text.toPlainText()
    # ... but the newest state is buffered
    assert any("Second line final" == e[1] for e in ov._pending.entries)

    QApplication.sendEvent(ov, QEvent(QEvent.Leave))
    qapp.processEvents()
    assert ov._hovered is False
    assert "Second line final" in ov.text.toPlainText()


def test_selection_and_copy_while_hovered(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "Selectable subtitle text")
    qapp.processEvents()
    QApplication.sendEvent(ov, QEnterEvent(QPointF(5, 5), QPointF(5, 5), QPointF(50, 50)))
    model.on_partial("system", 2, "changing live text")
    qapp.processEvents()

    flags = ov.text.textInteractionFlags()
    assert flags & Qt.TextSelectableByMouse
    cursor = ov.text.textCursor()
    cursor.select(cursor.SelectionType.Document)
    ov.text.setTextCursor(cursor)
    assert "Selectable subtitle text" in ov.text.textCursor().selectedText()
    ov.text.copy()
    assert "Selectable subtitle text" in QApplication.clipboard().text()
    # the selection did not move when new text arrived while hovered
    assert "changing live text" not in ov.text.textCursor().selectedText()
    QApplication.sendEvent(ov, QEvent(QEvent.Leave))
    qapp.processEvents()


def _pt(pos) -> QPointF:
    return QPointF(float(pos[0]), float(pos[1]))


def _press(widget, global_pos, modifiers=Qt.AltModifier):
    local = QPointF(5, 5)
    ev = QMouseEvent(QEvent.MouseButtonPress, local, local, _pt(global_pos), Qt.LeftButton, Qt.LeftButton, modifiers)
    QApplication.sendEvent(widget, ev)


def _move(widget, global_pos, buttons=Qt.LeftButton):
    local = QPointF(5, 5)
    ev = QMouseEvent(QEvent.MouseMove, local, local, _pt(global_pos), Qt.NoButton, buttons, Qt.AltModifier)
    QApplication.sendEvent(widget, ev)


def _release(widget, global_pos):
    local = QPointF(5, 5)
    ev = QMouseEvent(QEvent.MouseButtonRelease, local, local, _pt(global_pos), Qt.LeftButton, Qt.NoButton, Qt.AltModifier)
    QApplication.sendEvent(widget, ev)


def test_alt_drag_moves_window_and_clamps(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "Drag me")
    qapp.processEvents()
    x0, y0, w, h = ov.current_geometry()
    moved = []
    ov.moved.connect(lambda x, y: moved.append((x, y)))

    _press(ov.text.viewport(), (x0 + 50, y0 + 20))
    assert ov._dragging is True
    _move(ov.text.viewport(), (x0 + 150, y0 + 70))   # +100, +50
    x1, y1, w1, h1 = ov.current_geometry()
    assert (x1, y1) == (x0 + 100, y0 + 50)
    _move(ov.text.viewport(), (-9000, -9000))        # far off-screen -> clamped to the top-left corner
    assert ov.current_geometry()[:2] == (0, 0)
    _move(ov.text.viewport(), (9000, 9000))          # far bottom-right -> clamped to the opposite corner
    x2, y2, w2, h2 = ov.current_geometry()
    assert (x2 + w2, y2 + h2) == (1920, 1040)
    assert tuple(ov.geometry().getRect()) == (x2, y2, w2, h2)  # Qt window really moved
    assert backend.moves[-1][2:] == (w2, h2)                   # size unchanged during drag
    _release(ov.text.viewport(), (9000, 9000))
    assert ov._dragging is False
    assert moved == [(x2, y2)]


def test_plain_click_does_not_drag(overlay, qapp):
    ov, model, backend, cfg = overlay
    x0, y0, w, h = ov.current_geometry()
    _press(ov.text.viewport(), (x0 + 50, y0 + 20), modifiers=Qt.NoModifier)
    assert ov._dragging is False and ov._pressed is True
    _move(ov.text.viewport(), (x0 + 250, y0 + 120), buttons=Qt.LeftButton)
    assert ov.current_geometry()[:2] == (x0, y0)
    _release(ov.text.viewport(), (x0 + 250, y0 + 120))
    assert ov._pressed is False


def test_drag_clamps_to_screen_under_cursor(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "Multi monitor")
    qapp.processEvents()
    x0, y0, w, h = ov.current_geometry()
    backend.rect = QRect(1920, 0, 1920, 1040)  # cursor moves onto the second monitor
    _press(ov.text.viewport(), (x0 + 50, y0 + 20))
    _move(ov.text.viewport(), (2100, 300))
    x1, y1, w1, h1 = ov.current_geometry()
    assert 1920 <= x1 and x1 + w1 <= 3840 and 0 <= y1 and y1 + h1 <= 1040
    _release(ov.text.viewport(), (2100, 300))


def test_ctrl_wheel_requests_font_zoom(overlay, qapp):
    ov, model, backend, cfg = overlay
    actions = []
    ov.action_requested.connect(actions.append)
    ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                     Qt.NoButton, Qt.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(ov.text.viewport(), ev)
    ev2 = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120),
                      Qt.NoButton, Qt.ControlModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(ov.text.viewport(), ev2)
    ev3 = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, 120),
                      Qt.NoButton, Qt.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(ov.text.viewport(), ev3)
    assert actions == ["font-increase", "font-decrease"]


def test_font_size_change_applies_and_resizes(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "Font size test")
    qapp.processEvents()
    _, _, w1, h1 = ov.current_geometry()
    cfg.save({"font-size": 40})
    ov.apply_config()
    qapp.processEvents()
    assert ov.text.font().pixelSize() == 40
    assert ov.text.document().defaultFont().pixelSize() == 40
    x, y, w2, h2 = ov.current_geometry()
    assert h2 > h1
    assert x >= 0 and x + w2 <= 1920 and y >= 0 and y + h2 <= 1040


def test_text_only_mode_switches_card_and_shadow(overlay, qapp):
    ov, model, backend, cfg = overlay
    model.on_final("system", 1, "Shadow test")
    qapp.processEvents()
    assert ov.card.property("textonly") == "false"
    assert ov.text.graphicsEffect() is None
    cfg.save({"background-enabled": False})
    ov.apply_config()
    qapp.processEvents()
    assert ov.card.property("textonly") == "true"
    assert ov.text.graphicsEffect() is not None
    cfg.save({"background-enabled": True})
    ov.apply_config()
    qapp.processEvents()
    assert ov.card.property("textonly") == "false"
    assert ov.text.graphicsEffect() is None


def test_status_line_visible_when_no_text_or_when_alert(overlay, qapp):
    ov, model, backend, cfg = overlay
    ov.set_status("Loading speech model…")
    qapp.processEvents()
    assert "Loading speech model" in ov.text.toPlainText()
    model.on_final("system", 1, "Some speech")
    qapp.processEvents()
    assert "Loading speech model" not in ov.text.toPlainText()  # hidden once captions exist
    ov.set_status("⚠ Microphone not found", alert=True)
    qapp.processEvents()
    assert "Microphone not found" in ov.text.toPlainText()
    ov.set_status("", alert=False)
    qapp.processEvents()
    assert "Microphone not found" not in ov.text.toPlainText()


def test_style_qss_changes_are_applied(overlay, qapp):
    ov, model, backend, cfg = overlay
    cfg.qss_path.write_text("#subtitleCard { border: 3px solid rgb(255, 0, 0); }\n", encoding="utf-8")
    ov.apply_config()
    assert "border: 3px solid rgb(255, 0, 0)" in ov.styleSheet()


def test_max_width_percent_and_position_are_respected_on_small_screen(overlay, qapp):
    ov, model, backend, cfg = overlay
    backend.rect = QRect(0, 0, 800, 600)
    cfg.save({"max-width-percent": 90, "font-size": 34})
    ov.apply_config(reposition=True)
    qapp.processEvents()
    model.on_final("system", 1, "A very long subtitle line " * 8)
    qapp.processEvents()
    x, y, w, h = ov.current_geometry()
    assert w <= int(800 * 0.90) + 3
    assert x >= 0 and x + w <= 800
    assert y >= 0 and y + h <= 600


def test_position_is_clamped_when_saved_position_is_offscreen(tmp_config, qapp):
    model = TranscriptModel()
    ov = OverlayWindow(tmp_config, model, None)
    backend = FakeBackend(ov, QRect(0, 0, 1280, 720))
    ov.attach_backend(backend)
    tmp_config.save({"overlay-x": 5000, "overlay-y": -300})
    ov.apply_config()
    ov.show()
    qapp.processEvents()
    x, y, w, h = ov.current_geometry()
    assert 0 <= x and x + w <= 1280 and 0 <= y and y + h <= 720
    ov.close()


def test_dragged_position_is_restored_from_config(tmp_config, qapp):
    model = TranscriptModel()
    ov = OverlayWindow(tmp_config, model, None)
    backend = FakeBackend(ov, QRect(0, 0, 1920, 1040))
    ov.attach_backend(backend)
    tmp_config.save({"overlay-x": 300, "overlay-y": 200})
    ov.apply_config()
    ov.show()
    qapp.processEvents()
    assert ov.current_geometry()[:2] == (300, 200)
    ov.close()
