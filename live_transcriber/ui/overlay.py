from __future__ import annotations

import html
import logging
import math
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, Signal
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

        self._pending = self._compose_state()
        self._last_html = ""
        self._render(force=True, keep_pos=self._pos is not None)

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
        self._pending = self._compose_state()
        if not self._is_frozen():
            self._render()

    def _is_frozen(self) -> bool:
        return self._hovered or self._pressed or self._dragging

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
            width = int(math.ceil(min(max_w, max(MIN_WIDTH, natural + 2 * pad + 8))))
            doc_w = max(40, width - 2 * pad)
            self.text.setFixedWidth(doc_w)
            doc = self.text.document()
            doc.setTextWidth(doc_w)
            text_h = int(math.ceil(doc.size().height()))
            max_h = max(24, int(avail.height() * 0.6) - 2 * pad)
            text_h = max(int(fm.height()), min(text_h, max_h))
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

    # hover/drag
    def enterEvent(self, ev):
        self._hovered = True
        super().enterEvent(ev)

    def leaveEvent(self, ev):
        self._hovered = False
        if not self._pressed and not self._dragging:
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
                self._begin_drag(ev.globalPosition().toPoint())
                return True
            self._pressed = True
            return False
        if et == QEvent.MouseMove and self._dragging:
            self._drag_to(ev.globalPosition().toPoint())
            return True
        if et == QEvent.MouseButtonRelease and ev.button() == Qt.LeftButton:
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

    def mousePressEvent(self, ev):
        if ev.button() == Qt.LeftButton and (ev.modifiers() & Qt.AltModifier):
            self._begin_drag(ev.globalPosition().toPoint())
            ev.accept()
            return
        if ev.button() == Qt.LeftButton:
            self._pressed = True
        super().mousePressEvent(ev)

    def mouseMoveEvent(self, ev):
        if self._dragging:
            self._drag_to(ev.globalPosition().toPoint())
            ev.accept()
            return
        super().mouseMoveEvent(ev)

    def mouseReleaseEvent(self, ev):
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
