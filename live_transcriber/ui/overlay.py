from __future__ import annotations

import html
import logging
import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QPropertyAnimation, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QCursor, QFontMetricsF, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QMenu,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..config import Config
from .. import APP_NAME
from ..integration.window_backend import WindowBackend

log = logging.getLogger(__name__)

WINDOW_TITLE = "Live Transcriber"
TAG_COLOR = "#A0BEFF"
STATUS_COLOR = "rgba(245,245,247,0.72)"
ALERT_COLOR = "#FFC66D"
MIN_WIDTH = 160
MIN_HEIGHT = 40
RESIZE_EDGE = 14
ALT_POLL_MS = 90
FADE_MS = 350
ZONE_CURSORS = {
    "left": Qt.SizeHorCursor,
    "right": Qt.SizeHorCursor,
    "top": Qt.SizeVerCursor,
    "bottom": Qt.SizeVerCursor,
    "left-top": Qt.SizeFDiagCursor,
    "right-bottom": Qt.SizeFDiagCursor,
    "right-top": Qt.SizeBDiagCursor,
    "left-bottom": Qt.SizeBDiagCursor,
}


@dataclass(frozen=True)
class ContentState:
    entries: tuple[tuple[str, str, bool], ...]  # (label, text, final)
    show_labels: bool
    status: str = ""
    alert: bool = False


def clamp_position(x: int, y: int, w: int, h: int, avail: QRect) -> tuple[int, int]:
    min_x, min_y = avail.left(), avail.top()
    max_x = max(min_x, avail.left() + avail.width() - w)
    max_y = max(min_y, avail.top() + avail.height() - h)
    return int(min(max(x, min_x), max_x)), int(min(max(y, min_y), max_y))


class OverlayWindow(QWidget):
    action_requested = Signal(str)
    moved = Signal(int, int)  # user finished dragging the window
    resized = Signal(int, int)  # user resized the window (width, height; 0 = keep automatic)
    auto_hidden_changed = Signal(bool)

    def __init__(self, config: Config, model, backend: WindowBackend | None = None, parent=None):
        super().__init__(parent)
        self._cfg = config
        self._model = model
        self._backend = backend
        self._pos: QPoint | None = None
        self._size = QSize(MIN_WIDTH, 40)
        self._hovered = False
        self._pressed = False
        self._dragging = False
        self._drag_offset = QPoint(0, 0)
        self._resizing = False
        self._resize_zone = ""
        self._resize_start: tuple[QPoint, tuple[int, int, int, int]] | None = None
        self._override_w = 0
        self._override_h = 0
        self._alt_active = False
        self._auto_hidden = False
        self._in_layout = False
        self._registered = False
        self._register_attempts = 0
        self._show_labels = False
        self._pending = ContentState((), False, "")
        self._last_html = ""
        self._plain_lines: list[str] = []
        self._text_only = False
        self._shadow: QGraphicsDropShadowEffect | None = None
        self._quitting = False

        flags = Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
        if backend is not None and not backend_requires_helper(backend):
            flags |= Qt.Tool
        self.setWindowFlags(flags)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setWindowTitle(APP_NAME)
        self.setFocusPolicy(Qt.ClickFocus)

        # widgets
        self.card = QFrame(self)
        self.card.setObjectName("subtitleCard")
        self.card.setAttribute(Qt.WA_StyledBackground, True)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.setSizeConstraint(outer.SizeConstraint.SetNoConstraint)
        outer.addWidget(self.card)
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(14, 14, 14, 14)
        card_layout.setSpacing(0)

        self.text = QTextEdit(self.card)
        self.text.setObjectName("subtitleText")
        self.text.setReadOnly(True)
        self.text.setFrameShape(QFrame.NoFrame)
        self.text.setAcceptRichText(True)
        self.text.setUndoRedoEnabled(False)
        self.text.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self.text.setFocusPolicy(Qt.ClickFocus)
        self.text.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.text.setLineWrapMode(QTextEdit.WidgetWidth)
        self.text.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.text.setAutoFillBackground(False)
        self.text.viewport().setAutoFillBackground(False)
        self.text.setAttribute(Qt.WA_TranslucentBackground, True)
        self.text.viewport().setAttribute(Qt.WA_TranslucentBackground, True)
        self.text.document().setDocumentMargin(0)
        self.text.setContextMenuPolicy(Qt.CustomContextMenu)
        self.text.customContextMenuRequested.connect(self._show_context_menu_at)
        card_layout.addWidget(self.text)

        # event filters
        self.text.viewport().installEventFilter(self)
        self.text.installEventFilter(self)
        self.card.installEventFilter(self)

        # shortcuts (active while the overlay has focus)
        for seq, action in (
            ("Ctrl+=", "font-increase"),
            ("Ctrl++", "font-increase"),
            ("Ctrl+-", "font-decrease"),
            ("Ctrl+0", "font-reset"),
            ("Ctrl+B", "toggle-background"),
            ("Ctrl+H", "toggle-overlay"),
        ):
            sc = QShortcut(QKeySequence(seq), self)
            sc.setContext(Qt.WidgetWithChildrenShortcut)
            sc.activated.connect(lambda a=action: self.action_requested.emit(a))
        self.text.setAcceptDrops(False)

        # border highlight shown while Alt is held over the overlay
        self._resize_frame = QFrame(self)
        self._resize_frame.setObjectName("resizeFrame")
        self._resize_frame.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._resize_frame.hide()

        self._alt_timer = QTimer(self)
        self._alt_timer.setInterval(ALT_POLL_MS)
        self._alt_timer.timeout.connect(self._poll_alt)

        self._idle_timer = QTimer(self)
        self._idle_timer.setSingleShot(True)
        self._idle_timer.timeout.connect(self._on_idle_timeout)

        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(FADE_MS)
        self._fade.finished.connect(self._on_faded_out)

        self._model.changed.connect(self._on_model_changed)
        self._cfg_pos_loaded = False

    # setup
    def attach_backend(self, backend: WindowBackend) -> None:
        self._backend = backend
        if backend_requires_helper(backend):
            self.setWindowFlags(self.windowFlags() & ~Qt.Tool)
        else:
            self.setWindowFlags(self.windowFlags() | Qt.Tool)
        self._registered = bool(backend_requires_helper(backend)) is False

    def backend_requires_helper(self) -> bool:
        return backend_requires_helper(self._backend)

    def _requires_helper(self) -> bool:
        return backend_requires_helper(self._backend)

    def apply_config(self, reposition: bool = False) -> None:
        cfg = self._cfg
        style_qss = cfg.read_style_qss()
        self.setStyleSheet(cfg.overlay_qss(style_qss))

        # card / text-only state
        text_only = not cfg.get_bool("background-enabled")
        self._text_only = text_only
        self.card.setProperty("textonly", "true" if text_only else "false")
        for w in (self.card, self.text):
            w.style().unpolish(w)
            w.style().polish(w)
        self.text.viewport().update()
        self._apply_shadow(text_only)

        pad = cfg.get_int("padding")
        self.card.layout().setContentsMargins(pad, pad, pad, pad)

        font = self.text.font()
        self.text.document().setDefaultFont(font)

        if not self._cfg_pos_loaded:
            self._cfg_pos_loaded = True
            ox, oy = cfg.get_int("overlay-x"), cfg.get_int("overlay-y")
            if ox >= 0 and oy >= 0:
                self._pos = QPoint(ox, oy)
        if reposition:
            self._pos = None
            ox, oy = cfg.get_int("overlay-x"), cfg.get_int("overlay-y")
            if ox >= 0 and oy >= 0:
                self._pos = QPoint(ox, oy)

        if not self._resizing:
            self._override_w = 0
            self._override_h = 0
        self._update_resize_frame_style()
        self._apply_idle_config()

        self._pending = self._compose_state()
        self._last_html = ""
        self._render(force=True, keep_pos=self._pos is not None)

    def _update_resize_frame_style(self) -> None:
        color = css_color(self._cfg.get("text-color"))
        radius = 0 if self._text_only else self._cfg.get_int("border-radius")
        self._resize_frame.setStyleSheet(
            f"#resizeFrame {{ border: 2px solid {color}; border-radius: {radius}px; background-color: transparent; }}"
        )
        self._update_resize_frame_geometry()

    def _update_resize_frame_geometry(self) -> None:
        self._resize_frame.setGeometry(self.rect())

    def _apply_idle_config(self) -> None:
        if not self._cfg.get_bool("auto-hide-enabled") and self._auto_hidden:
            self.reveal()
        self._restart_idle_timer()

    def _apply_shadow(self, text_only: bool) -> None:
        if text_only:
            if self._shadow is None:
                eff = QGraphicsDropShadowEffect(self.text)
                eff.setBlurRadius(9.0)
                eff.setOffset(0.0, 1.0)
                eff.setColor(QColor(0, 0, 0, 245))
                self._shadow = eff
            self.text.setGraphicsEffect(self._shadow)
        else:
            if self._shadow is not None:
                self.text.setGraphicsEffect(None)
                self._shadow = None

    def set_show_labels(self, show: bool) -> None:
        if show == self._show_labels:
            return
        self._show_labels = show
        self._on_model_changed()

    def set_status(self, text: str, alert: bool = False) -> None:
        if self._pending.status == text and self._pending.alert == alert:
            return
        c = self._pending
        self._pending = ContentState(c.entries, c.show_labels, text, alert)
        if not self._is_frozen():
            self._render()

    def set_quit_flag(self) -> None:
        self._quitting = True
        self._idle_timer.stop()
        self._alt_timer.stop()
        self._fade.stop()

    # content model
    def _compose_state(self) -> ContentState:
        max_lines = self._cfg.get_int("max-lines")
        lines = self._model.visible(max_lines)
        entries = tuple(
            ((ln.label if self._show_labels else ""), ln.text, ln.final) for ln in lines
        )
        prev = self._pending
        return ContentState(entries, self._show_labels, prev.status, prev.alert)

    def _on_model_changed(self) -> None:
        prev = self._pending.entries
        self._pending = self._compose_state()
        if self._pending.entries != prev:
            self._note_activity()
        if not self._is_frozen():
            self._render()

    def _is_frozen(self) -> bool:
        return self._hovered or self._pressed or self._dragging or self._resizing

    def _flush_pending(self) -> None:
        if not self._is_frozen():
            self._render()

    # rendering
    def _compose_html(self) -> tuple[str, list[str]]:
        cfg = self._cfg
        entries, show_labels, status, alert = (
            self._pending.entries,
            self._pending.show_labels,
            self._pending.status,
            self._pending.alert,
        )
        partial_color = css_color(cfg.get("partial-text-color"))
        show_status = bool(status) and (not entries or alert)
        status_px = max(10, int(cfg.get_int("font-size") * 0.58))
        parts: list[str] = []
        plain: list[str] = []
        for label, text, final in entries:
            prefix = f"[{label}] " if (show_labels and label) else ""
            body = html.escape(text)
            color = "" if final else f"color:{partial_color};"
            style = f'margin:0; line-height:122%; {color}'.strip()
            if prefix:
                prefix_html = (
                    f'<span style="color:{TAG_COLOR}; font-weight:500;">{html.escape(prefix.strip())}</span>&nbsp;'
                )
            else:
                prefix_html = ""
            parts.append(f'<p style="{style}">{prefix_html}{body}</p>')
            plain.append(prefix + text)
        if show_status:
            col = ALERT_COLOR if alert else STATUS_COLOR
            parts.append(
                f'<p style="margin:0; color:{col}; font-size:{status_px}px;">{html.escape(status)}</p>'
            )
            plain.append(status)
        doc = (
            "<html><head><meta charset='utf-8'></head><body style='margin:0;'>"
            + "".join(parts)
            + "</body></html>"
        )
        return doc, plain

    def _render(self, force: bool = False, keep_pos: bool | None = None) -> None:
        if self._in_layout:
            return
        doc, plain = self._compose_html()
        if not force and doc == self._last_html:
            return
        self._last_html = doc
        self._plain_lines = plain or [""]
        self._in_layout = True
        try:
            self.text.setHtml(doc)
        finally:
            self._in_layout = False
        self.text.verticalScrollBar().setValue(0)
        self._relayout(anchor_bottom=True, keep_pos=bool(keep_pos) if keep_pos is not None else False)

    # geometry
    def _hint_point(self) -> QPoint:
        if self._pos is not None:
            return QPoint(self._pos.x() + self._size.width() // 2, self._pos.y() + self._size.height() // 2)
        screen = QGuiApplication.primaryScreen()
        return screen.availableGeometry().center()

    def _relayout(self, anchor_bottom: bool, keep_pos: bool) -> None:
        if self._in_layout:
            return
        self._in_layout = True
        try:
            cfg = self._cfg
            pad = cfg.get_int("padding")
            pct = max(20, min(100, cfg.get_int("max-width-percent")))
            hint = self._hint_point()
            avail = self._backend.available_geometry(hint)
            if not avail.contains(hint):
                avail = self._backend.available_geometry(QCursor.pos())
                keep_pos = False
            self._last_avail = avail

            fm = QFontMetricsF(self.text.font())
            max_w = max(MIN_WIDTH, int(avail.width() * pct / 100.0))
            max_w = min(max_w, max(MIN_WIDTH, avail.width() - 8))
            natural = max((fm.horizontalAdvance(line) for line in self._plain_lines), default=0.0)
            fixed_w, fixed_h = self._fixed_size()
            has_content = any(line.strip() for line in self._plain_lines)

            if fixed_w > 0:
                win_w = max(MIN_WIDTH, min(fixed_w, avail.width()))
                doc_w = max(40, win_w - 2 * pad - 2)
            else:
                width = int(math.ceil(min(max_w, max(MIN_WIDTH, natural + 2 * pad + 8))))
                doc_w = max(40, width - 2 * pad)
            self.text.setFixedWidth(doc_w)
            doc = self.text.document()
            doc.setTextWidth(doc_w)
            text_h = int(math.ceil(doc.size().height()))
            max_h = max(24, int(avail.height() * 0.6) - 2 * pad)
            text_h = max(int(fm.height()), min(text_h, max_h))
            if fixed_h > 0 and (has_content or self._override_h > 0):
                text_h = max(int(fm.height()), fixed_h - 2 * pad - 2)
                text_h = min(text_h, max(24, avail.height() - 2 * pad - 2))
            self.text.setFixedSize(doc_w, text_h)

            w = doc_w + 2 * pad + 2
            h = text_h + 2 * pad + 2
            w = min(w, avail.width())
            h = min(h, avail.height())

            if self._pos is None and not keep_pos:
                x = avail.x() + (avail.width() - w) // 2
                y = avail.y() + avail.height() - h - max(56, int(avail.height() * 0.07))
            elif keep_pos and self._pos is not None:
                x, y = self._pos.x(), self._pos.y()
                if not avail.contains(QPoint(x + w // 2, y + h // 2)):
                    x = avail.x() + (avail.width() - w) // 2
                    y = avail.y() + avail.height() - h - max(56, int(avail.height() * 0.07))
            elif anchor_bottom:
                x = self._pos.x() if self._pos is not None else avail.x() + (avail.width() - w) // 2
                bottom = (self._pos.y() + self._size.height()) if self._pos is not None else avail.bottom() + 1
                y = bottom - h
            else:
                x = self._pos.x() if self._pos is not None else avail.x() + (avail.width() - w) // 2
                y = self._pos.y() if self._pos is not None else avail.y() + avail.height() - h - 56

            x, y = clamp_position(x, y, w, h, avail)
            self._size = QSize(w, h)
            self._pos = QPoint(x, y)
            self._backend.move_resize(x, y, w, h)
        finally:
            self._in_layout = False

    def current_geometry(self) -> tuple[int, int, int, int]:
        return self._pos.x() if self._pos else 0, self._pos.y() if self._pos else 0, self._size.width(), self._size.height()

    def _fixed_size(self) -> tuple[int, int]:
        w = self._override_w or self._cfg.get_int("overlay-width")
        h = self._override_h or self._cfg.get_int("overlay-height")
        return w, h

    # auto-hide when idle
    def _restart_idle_timer(self) -> None:
        self._idle_timer.stop()
        if not self._cfg.get_bool("auto-hide-enabled") or self._quitting or not self.isVisible():
            return
        seconds = max(5, self._cfg.get_int("auto-hide-seconds"))
        self._idle_timer.start(int(seconds * 1000))

    def _note_activity(self) -> None:
        if self._auto_hidden:
            self.reveal()
        else:
            self._restart_idle_timer()

    def _on_idle_timeout(self) -> None:
        if self._quitting or self._auto_hidden or not self.isVisible():
            return
        if not self._cfg.get_bool("auto-hide-enabled") or self._is_frozen() or self._pending.alert:
            self._restart_idle_timer()
            return
        self._auto_hidden = True
        self._fade.stop()
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)
        self._fade.start()

    def _on_faded_out(self) -> None:
        if not self._auto_hidden or self._quitting:
            return
        self.hide()
        self.auto_hidden_changed.emit(True)

    def reveal(self) -> None:
        was_auto_hidden = self._auto_hidden
        self._auto_hidden = False
        self._fade.stop()
        self.setWindowOpacity(1.0)
        if self._quitting:
            return
        self.show()
        self.raise_()
        self._last_html = ""
        self._on_model_changed()
        self._restart_idle_timer()
        if was_auto_hidden:
            self.auto_hidden_changed.emit(False)

    def hide_overlay(self) -> None:
        self._auto_hidden = False
        self._fade.stop()
        self._idle_timer.stop()
        self.setWindowOpacity(1.0)
        self.hide()

    def reposition_to(self, x: int, y: int) -> None:
        self._pos = QPoint(x, y)
        self._relayout(anchor_bottom=False, keep_pos=True)

    def reset_position(self) -> None:
        self._pos = None
        self._relayout(anchor_bottom=False, keep_pos=False)

    # registration
    def register_with_backend(self) -> None:
        if self._registered or not self.backend_requires_helper():
            self._registered = True
            return
        if self._backend.register():
            self._registered = True
            self._relayout(anchor_bottom=False, keep_pos=True)
            return
        self._register_attempts += 1
        if self._register_attempts < 40 and not self._quitting:
            QTimer.singleShot(250, self.register_with_backend)

    def showEvent(self, ev):
        super().showEvent(ev)
        QTimer.singleShot(0, self.register_with_backend)
        self._update_resize_frame_geometry()
        self._restart_idle_timer()

    def hideEvent(self, ev):
        super().hideEvent(ev)
        self._alt_timer.stop()
        self._set_alt_active(False)

    # hover/drag
    def enterEvent(self, ev):
        self._hovered = True
        if not self._alt_timer.isActive():
            self._alt_timer.start()
            self._poll_alt()
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hovered = False
        self._alt_timer.stop()
        if not self._dragging and not self._resizing:
            self._set_alt_active(False)
        if not self._pressed and not self._dragging and not self._resizing:
            self._flush_pending()
        super().leaveEvent(ev)

    def _maybe_flush_after_release(self) -> None:
        if not self._hovered and not self._pressed and not self._dragging:
            self._flush_pending()

    def eventFilter(self, obj, ev):
        et = ev.type()
        if et == QEvent.Wheel and obj is self.text.viewport():
            if ev.modifiers() & Qt.ControlModifier:
                delta = ev.angleDelta().y()
                if delta:
                    self.action_requested.emit("font-increase" if delta > 0 else "font-decrease")
                return True
            return False
        if et == QEvent.MouseButtonPress and ev.button() == Qt.LeftButton:
            if ev.modifiers() & Qt.AltModifier:
                gpos = ev.globalPosition().toPoint()
                zone = self._resize_zone_at(gpos)
                if zone:
                    self._begin_resize(zone, gpos)
                else:
                    self._begin_drag(gpos)
                return True
            self._pressed = True
            return False
        if et == QEvent.MouseMove and self._resizing:
            self._resize_to(ev.globalPosition().toPoint())
            return True
        if et == QEvent.MouseMove and self._dragging:
            self._drag_to(ev.globalPosition().toPoint())
            return True
        if et == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton:
            if self._resizing:
                self._end_resize()
                return True
            if self._dragging:
                self._end_drag()
                return True
            if self._pressed:
                self._pressed = False
                QTimer.singleShot(0, self._maybe_flush_after_release)
            return False
        if et == QEvent.Leave and obj is self:
            return False
        return super().eventFilter(obj, ev)

    def _begin_drag(self, global_pos: QPoint) -> None:
        self._dragging = True
        self._drag_offset = global_pos - (self._pos if self._pos is not None else self.frameGeometry().topLeft())
        self.setCursor(QCursor(Qt.ClosedHandCursor))
        try:
            self.text.viewport().setCursor(QCursor(Qt.ClosedHandCursor))
        except Exception:
            pass

    def _drag_to(self, global_pos: QPoint) -> None:
        target = global_pos - self._drag_offset
        w, h = self._size.width(), self._size.height()
        avail = self._backend.available_geometry(global_pos)
        x, y = clamp_position(target.x(), target.y(), w, h, avail)
        if self._pos is not None and self._pos.x() == x and self._pos.y() == y:
            return
        self._pos = QPoint(x, y)
        self._last_avail = avail
        self._backend.move(x, y)

    def _end_drag(self) -> None:
        self._dragging = False
        self.unsetCursor()
        try:
            self.text.viewport().unsetCursor()
        except Exception:
            pass
        if self._pos is not None:
            self.moved.emit(self._pos.x(), self._pos.y())
        QTimer.singleShot(0, self._maybe_flush_after_release)

    # alt-hover highlight + alt-drag resize
    def _poll_alt(self) -> None:
        if not self._hovered:
            self._alt_timer.stop()
            return
        active = bool(QGuiApplication.queryKeyboardModifiers() & Qt.AltModifier)
        self._set_alt_active(active)
        if active:
            self._update_alt_cursor(QCursor.pos())

    def _set_alt_active(self, active: bool) -> None:
        if active == self._alt_active:
            return
        self._alt_active = active
        self._resize_frame.setVisible(active)
        if active:
            self._update_resize_frame_geometry()
            self._resize_frame.raise_()
        elif not self._resizing:
            self.unsetCursor()
            try:
                self.text.viewport().unsetCursor()
            except Exception:
                pass

    def _update_alt_cursor(self, global_pos: QPoint) -> None:
        shape = ZONE_CURSORS.get(self._resize_zone_at(global_pos), Qt.OpenHandCursor)
        self._set_cursor_everywhere(shape)

    def _set_cursor_everywhere(self, shape) -> None:
        self.setCursor(QCursor(shape))
        try:
            self.text.viewport().setCursor(QCursor(shape))
        except Exception:
            pass

    def _resize_zone_at(self, global_pos: QPoint) -> str:
        if self._pos is None:
            return ""
        w, h = self._size.width(), self._size.height()
        lx = global_pos.x() - self._pos.x()
        ly = global_pos.y() - self._pos.y()
        if lx < 0 or ly < 0 or lx > w or ly > h:
            return ""
        edge = min(RESIZE_EDGE, w // 4, h // 4)
        parts = []
        if lx <= edge:
            parts.append("left")
        elif lx >= w - edge:
            parts.append("right")
        if ly <= edge:
            parts.append("top")
        elif ly >= h - edge:
            parts.append("bottom")
        return "-".join(parts)

    def _begin_resize(self, zone: str, global_pos: QPoint) -> None:
        if self._pos is None:
            self._pos = self.frameGeometry().topLeft()
        self._resizing = True
        self._resize_zone = zone
        self._resize_start = (QPoint(global_pos), (self._pos.x(), self._pos.y(), self._size.width(), self._size.height()))
        self._set_cursor_everywhere(ZONE_CURSORS.get(zone, Qt.SizeHorCursor))

    def _resize_to(self, global_pos: QPoint) -> None:
        if self._resize_start is None:
            return
        start, (x0, y0, w0, h0) = self._resize_start
        dx = global_pos.x() - start.x()
        dy = global_pos.y() - start.y()
        avail = self._backend.available_geometry(global_pos)
        pad = self._cfg.get_int("padding")
        fm = QFontMetricsF(self.text.font())
        min_h = max(MIN_HEIGHT, int(math.ceil(fm.height())) + 2 * pad + 2)
        x, y, w, h = x0, y0, w0, h0
        zone = self._resize_zone
        if "left" in zone:
            w = max(MIN_WIDTH, min(w0 - dx, x0 + w0 - avail.left()))
            x = x0 + w0 - w
        elif "right" in zone:
            w = max(MIN_WIDTH, min(w0 + dx, avail.left() + avail.width() - x0))
        if "top" in zone:
            h = max(min_h, min(h0 - dy, y0 + h0 - avail.top()))
            y = y0 + h0 - h
        elif "bottom" in zone:
            h = max(min_h, min(h0 + dy, avail.top() + avail.height() - y0))
        if "left" in zone or "right" in zone:
            self._override_w = w
        if "top" in zone or "bottom" in zone:
            self._override_h = h
        self._pos = QPoint(x, y)
        self._last_avail = avail
        self._relayout(anchor_bottom=False, keep_pos=True)
        self._update_resize_frame_geometry()

    def _end_resize(self) -> None:
        if not self._resizing:
            return
        self._resizing = False
        self._resize_zone = ""
        self.unsetCursor()
        try:
            self.text.viewport().unsetCursor()
        except Exception:
            pass
        start = self._resize_start
        self._resize_start = None
        save_w = self._size.width() if self._override_w else self._cfg.get_int("overlay-width")
        save_h = self._size.height() if self._override_h else self._cfg.get_int("overlay-height")
        if start is not None:
            _, (x0, y0, _, _) = start
            if self._pos is not None and (self._pos.x(), self._pos.y()) != (x0, y0):
                self.moved.emit(self._pos.x(), self._pos.y())
        self.resized.emit(int(save_w), int(save_h))
        QTimer.singleShot(0, self._maybe_flush_after_release)

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and (ev.modifiers() & Qt.AltModifier):
            gpos = ev.globalPosition().toPoint()
            zone = self._resize_zone_at(gpos)
            if zone:
                self._begin_resize(zone, gpos)
            else:
                self._begin_drag(gpos)
            ev.accept()
            return
        if ev.button() == Qt.LeftButton:
            self._pressed = True
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._resizing:
            self._resize_to(ev.globalPosition().toPoint())
            ev.accept()
            return
        if self._dragging:
            self._drag_to(ev.globalPosition().toPoint())
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
        if self._resizing and ev.button() == Qt.LeftButton:
            self._end_resize()
            ev.accept()
            return
        if self._dragging and ev.button() == Qt.LeftButton:
            self._end_drag()
            ev.accept()
            return
        if self._pressed and ev.button() == Qt.LeftButton:
            self._pressed = False
            QTimer.singleShot(0, self._maybe_flush_after_release)
        super().mouseReleaseEvent(ev)

    def contextMenuEvent(self, ev):
        self._show_context_menu_at(ev.pos())

    def _show_context_menu_at(self, pos: QPoint) -> None:
        menu = QMenu(self)
        has_selection = bool(self.text.textCursor().hasSelection())
        copy_act = menu.addAction("Copy selection")
        copy_act.setEnabled(has_selection)
        copy_act.triggered.connect(self.text.copy)
        copy_all = menu.addAction("Copy all subtitles")
        copy_all.triggered.connect(lambda: QGuiApplication.clipboard().setText("\n".join(self._plain_lines))
                                   if QGuiApplication.clipboard() else None)
        menu.addSeparator()
        settings_act = menu.addAction("Settings…")
        settings_act.triggered.connect(lambda: self.action_requested.emit("show-settings"))
        bg_label = "Switch to text-only mode" if self._cfg.get_bool("background-enabled") else "Show caption background"
        bg_act = menu.addAction(bg_label)
        bg_act.triggered.connect(lambda: self.action_requested.emit("toggle-background"))
        hide_act = menu.addAction("Hide overlay")
        hide_act.triggered.connect(lambda: self.action_requested.emit("toggle-overlay"))
        menu.addSeparator()
        quit_act = menu.addAction("Quit")
        quit_act.triggered.connect(lambda: self.action_requested.emit("quit"))
        menu.exec(self.mapToGlobal(pos))

    # keys
    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key_Escape:
            self.action_requested.emit("toggle-overlay")
            ev.accept()
            return
        super().keyPressEvent(ev)

    def resizeEvent(self, ev):
        super().resizeEvent(ev)
        self._update_resize_frame_geometry()

    # native hotkeys (windows)
    def set_native_hotkey_handler(self, handler) -> None:
        self._native_hotkey_handler = handler

    def nativeEvent(self, event_type, message):
        handler = getattr(self, "_native_hotkey_handler", None)
        if handler is not None:
            try:
                action = handler(message)
            except Exception:
                action = None
            if action:
                self.action_requested.emit(action)
                return True, 0
        return super().nativeEvent(event_type, message)


def backend_requires_helper(backend) -> bool:
    return getattr(backend, "name", "native") == "gnome-helper"


def css_color(value: str) -> str:
    v = (value or "").strip()
    if v.startswith("#"):
        return v[:7] if len(v) >= 7 else v
    if v.lower().startswith("rgb"):
        nums = [p for p in v[v.find("(") + 1 : v.rfind(")")].replace("%", "").split(",") if p.strip()]
        try:
            r, g, b = (max(0, min(255, int(round(float(n))))) for n in nums[:3])
            return f"#{r:02x}{g:02x}{b:02x}"
        except Exception:
            return "#FFFFFF"
    return "#FFFFFF"
