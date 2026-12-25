from __future__ import annotations

import logging
import re

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFontComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME
from ..audio import devices as audio_devices
from ..config import SUPPORTED_LANGUAGES, Config

log = logging.getLogger(__name__)

COMPUTE_LABELS = [
    ("cpu", "CPU only (recommended)"),
    ("cuda", "NVIDIA GPU (CUDA)"),
    ("directml", "DirectML GPU (Windows)"),
    ("coreml", "CoreML (macOS)"),
]

FILTER_LABELS = [
    ("strict", "Strict - show only checked languages"),
    ("lenient", "Lenient - keep uncertain words"),
    ("off", "Off - show everything the model hears"),
]

LABEL_MODE_LABELS = [
    ("auto", "Only when system audio + microphone are both on"),
    ("always", "Always show [System] / [You]"),
    ("never", "Never"),
]


def parse_color(value: str) -> QColor:
    v = (value or "").strip()
    m = re.match(r"^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$", v, re.I)
    if m:
        r, g, b = (int(round(float(m.group(i)))) for i in (1, 2, 3))
        a = float(m.group(4)) if m.group(4) is not None else 1.0
        return QColor(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)), int(round(max(0.0, min(1.0, a)) * 255)))
    if v.startswith("#"):
        hexv = v[1:]
        if len(hexv) == 3:
            hexv = "".join(c * 2 for c in hexv)
        if len(hexv) == 6:
            c = QColor("#" + hexv)
            c.setAlpha(255)
            return c
        if len(hexv) == 8:
            c = QColor("#" + hexv[:6])
            c.setAlpha(int(hexv[6:8], 16))
            return c
    c = QColor(v)
    return c if c.isValid() else QColor("#FFFFFF")


def format_color(c: QColor, with_alpha: bool) -> str:
    if with_alpha:
        return f"rgba({c.red()}, {c.green()}, {c.blue()}, {round(c.alphaF(), 2)})"
    return f"#{c.red():02X}{c.green():02X}{c.blue():02X}"


class SettingsDialog(QDialog):
    config_changed = Signal(dict)

    def __init__(self, config: Config, parent=None):
        super().__init__(parent)
        self._cfg = config
        self._loading = False
        self._device_cache: dict[str, list] = {}
        self.setWindowTitle(f"{APP_NAME} - Settings")
        self.setMinimumSize(620, 560)
        self.setModal(False)
        self.setWindowFlag(Qt.WindowContextHelpButtonHint, False)

        root = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._build_languages_tab(), "Languages")
        self.tabs.addTab(self._build_audio_tab(), "Audio")
        self.tabs.addTab(self._build_engine_tab(), "Engine")
        self.tabs.addTab(self._build_transcript_tab(), "Transcript")
        self.tabs.addTab(self._build_appearance_tab(), "Appearance")

        bottom = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.status_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        bottom.addWidget(self.status_label, 1)
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        bottom.addWidget(close_btn)
        root.addLayout(bottom)

        self._sync_from_config()
        self.refresh_devices()

    # helpers
    def _note(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setWordWrap(True)
        lbl.setStyleSheet("color: palette(placeholder-text);")
        return lbl

    def _save(self, key: str, value) -> None:
        if self._loading:
            return
        if key == "active-languages" and not value:
            return
        if self._cfg.save({key: value}):
            self.config_changed.emit({key: self._cfg.get(key)})
            self._sync_from_config()

    def _sync_from_config(self) -> None:
        self._loading = True
        try:
            cfg = self._cfg
            # languages
            active = set(cfg.active_languages)
            for i in range(self.lang_list.count()):
                item = self.lang_list.item(i)
                item.setCheckState(Qt.Checked if item.data(Qt.UserRole) in active else Qt.Unchecked)
            self._set_combo(self.filter_combo, cfg.get("language-filter"))
            # audio
            self.sys_check.setChecked(cfg.get_bool("system-audio-enabled"))
            self.mic_check.setChecked(cfg.get_bool("mic-enabled"))
            self._set_combo(self.labels_combo, cfg.get("show-source-labels"))
            self._select_device(self.sys_combo, cfg.get("system-audio-device"))
            self._select_device(self.mic_combo, cfg.get("mic-device"))
            self.mic_combo.setEnabled(cfg.get_bool("mic-enabled"))
            self.sys_combo.setEnabled(cfg.get_bool("system-audio-enabled"))
            # engine
            self._set_combo(self.compute_combo, cfg.get("compute-mode"))
            self.threads_spin.setValue(cfg.get_int("cpu-threads"))
            self.silence_spin.setValue(cfg.get_int("silence-ms"))
            self.partial_spin.setValue(cfg.get_int("partial-interval-ms"))
            self.vad_spin.setValue(cfg.get_float("vad-threshold"))
            self.maxseg_spin.setValue(cfg.get_float("max-segment-seconds"))
            # transcript
            self.transcript_check.setChecked(cfg.get_bool("save-transcript"))
            self.transcript_dir.setText(cfg.get("transcript-dir"))
            self._set_combo(self.transcript_fmt, cfg.get("transcript-format"))
            # appearance
            self.bg_check.setChecked(cfg.get_bool("background-enabled"))
            self.font_combo.setCurrentFont(cfg.get("font-family"))
            self.font_spin.setValue(cfg.get_int("font-size"))
            self.weight_spin.setValue(cfg.get_int("font-weight"))
            self.radius_spin.setValue(cfg.get_int("border-radius"))
            self.padding_spin.setValue(cfg.get_int("padding"))
            self.width_spin.setValue(cfg.get_int("max-width-percent"))
            self.lines_spin.setValue(cfg.get_int("max-lines"))
            self.overlay_w_spin.setValue(cfg.get_int("overlay-width"))
            self.overlay_h_spin.setValue(cfg.get_int("overlay-height"))
            self.idle_check.setChecked(cfg.get_bool("auto-hide-enabled"))
            self.idle_spin.setValue(cfg.get_int("auto-hide-seconds"))
            self.idle_spin.setEnabled(cfg.get_bool("auto-hide-enabled"))
            self._style_color_button(self.bg_color_btn, cfg.get("background-color"))
            self._style_color_button(self.text_color_btn, cfg.get("text-color"))
            self._style_color_button(self.partial_color_btn, cfg.get("partial-text-color"))
        finally:
            self._loading = False

    @staticmethod
    def _set_combo(combo: QComboBox, value: str) -> None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)

    def _select_device(self, combo: QComboBox, device_id: str) -> None:
        idx = combo.findData(device_id)
        if idx < 0:
            combo.addItem(f"Unavailable device ({device_id}) - using default", device_id)
            idx = combo.count() - 1
        combo.setCurrentIndex(idx)

    # tabs
    def _build_languages_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.addWidget(self._note(
            "Parakeet TDT 0.6B v3 recognises 25 European languages, detects the language automatically "
            "and handles sentences that mix several languages. Only the checked languages are shown - "
            "words or lines in unchecked languages are filtered out. Toggle live while the app runs."
        ))
        self.lang_list = QListWidget()
        self.lang_list.setMinimumHeight(280)
        for code, name in sorted(SUPPORTED_LANGUAGES.items(), key=lambda kv: kv[1]):
            item = QListWidgetItem(f"{name}  ({code})")
            item.setData(Qt.UserRole, code)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Unchecked)
            self.lang_list.addItem(item)
        self.lang_list.itemChanged.connect(self._on_language_changed)
        lay.addWidget(self.lang_list, 1)
        row = QHBoxLayout()
        reset_btn = QPushButton("English only")
        reset_btn.clicked.connect(lambda: self._save("active-languages", "en"))
        row.addWidget(reset_btn)
        row.addStretch(1)
        row.addWidget(QLabel("Filter:"))
        self.filter_combo = QComboBox()
        for value, label in FILTER_LABELS:
            self.filter_combo.addItem(label, value)
        self.filter_combo.currentIndexChanged.connect(lambda: self._save("language-filter", self.filter_combo.currentData()))
        row.addWidget(self.filter_combo)
        lay.addLayout(row)
        return w

    def _on_language_changed(self, item: QListWidgetItem) -> None:
        if self._loading:
            return
        codes = []
        for i in range(self.lang_list.count()):
            it = self.lang_list.item(i)
            if it.checkState() == Qt.Checked:
                codes.append(it.data(Qt.UserRole))
        if not codes:
            self._loading = True
            item.setCheckState(Qt.Checked)
            self._loading = False
            self.status_label.setText("At least one language must stay enabled.")
            return
        ordered = [c for c in SUPPORTED_LANGUAGES if c in codes]
        self._save("active-languages", ",".join(ordered))

    def _build_audio_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        sys_box = QGroupBox("System audio (meeting playback)")
        f1 = QFormLayout(sys_box)
        self.sys_check = QCheckBox("Capture system audio")
        self.sys_check.toggled.connect(lambda v: self._save("system-audio-enabled", bool(v)))
        f1.addRow(self.sys_check)
        row1 = QHBoxLayout()
        self.sys_combo = QComboBox()
        self.sys_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.sys_combo.setMinimumContentsLength(30)
        self.sys_combo.currentIndexChanged.connect(lambda: self._save_device("system-audio-device", self.sys_combo))
        row1.addWidget(self.sys_combo, 1)
        b1 = QPushButton("Refresh")
        b1.clicked.connect(self.refresh_devices)
        row1.addWidget(b1)
        f1.addRow("Device:", row1)
        lay.addWidget(sys_box)

        mic_box = QGroupBox("Microphone (your own voice)")
        f2 = QFormLayout(mic_box)
        self.mic_check = QCheckBox("Enable microphone capture")
        self.mic_check.toggled.connect(lambda v: self._save("mic-enabled", bool(v)))
        f2.addRow(self.mic_check)
        row2 = QHBoxLayout()
        self.mic_combo = QComboBox()
        self.mic_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.mic_combo.setMinimumContentsLength(30)
        self.mic_combo.currentIndexChanged.connect(lambda: self._save_device("mic-device", self.mic_combo))
        row2.addWidget(self.mic_combo, 1)
        b2 = QPushButton("Refresh")
        b2.clicked.connect(self.refresh_devices)
        row2.addWidget(b2)
        f2.addRow("Device:", row2)
        f2.addRow(self._note(
            "The microphone is opened in shared mode, so Zoom, Google Meet, Discord or the browser can keep "
            "using it at the same time. With both sources active, lines are prefixed [System] and [You]."
        ))
        lay.addWidget(mic_box)

        labels_row = QHBoxLayout()
        labels_row.addWidget(QLabel("Source labels:"))
        self.labels_combo = QComboBox()
        for value, label in LABEL_MODE_LABELS:
            self.labels_combo.addItem(label, value)
        self.labels_combo.currentIndexChanged.connect(lambda: self._save("show-source-labels", self.labels_combo.currentData()))
        labels_row.addWidget(self.labels_combo, 1)
        lay.addLayout(labels_row)
        lay.addStretch(1)
        return w

    def _save_device(self, key: str, combo: QComboBox) -> None:
        if self._loading:
            return
        self._save(key, combo.currentData() or "default")

    def refresh_devices(self) -> None:
        self._loading = True
        try:
            for kind, combo, key in (
                ("loopback", self.sys_combo, "system-audio-device"),
                ("mic", self.mic_combo, "mic-device"),
            ):
                combo.clear()
                try:
                    devs = audio_devices.list_devices(kind)
                except Exception as exc:
                    log.warning("device enumeration failed: %s", exc)
                    devs = []
                for d in devs:
                    combo.addItem(d.name, d.id)
                self._select_device(combo, self._cfg.get(key))
        finally:
            self._loading = False

    def _build_engine_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        eng = QGroupBox("Inference engine")
        f = QFormLayout(eng)
        self.compute_combo = QComboBox()
        import sys as _sys

        for value, label in COMPUTE_LABELS:
            if value == "directml" and _sys.platform != "win32":
                continue
            if value == "coreml" and _sys.platform != "darwin":
                continue
            self.compute_combo.addItem(label, value)
        self.compute_combo.currentIndexChanged.connect(lambda: self._save("compute-mode", self.compute_combo.currentData()))
        f.addRow("Compute mode:", self.compute_combo)
        restart_note = self._note("Requires an app restart to apply. All other settings apply immediately.")
        restart_note.setStyleSheet("color: #C77C00;")
        f.addRow("", restart_note)
        self.threads_spin = QSpinBox()
        self.threads_spin.setRange(0, 64)
        self.threads_spin.setSpecialValueText("Auto")
        self.threads_spin.valueChanged.connect(lambda v: self._save("cpu-threads", int(v)))
        f.addRow("CPU threads (0 = auto):", self.threads_spin)
        self.model_label = QLabel("")
        self.model_label.setWordWrap(True)
        self.model_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f.addRow("Model:", self.model_label)
        lay.addWidget(eng)

        tune = QGroupBox("Live tuning (applies immediately)")
        f2 = QFormLayout(tune)
        self.silence_spin = QSpinBox()
        self.silence_spin.setRange(150, 1500)
        self.silence_spin.setSingleStep(10)
        self.silence_spin.setSuffix(" ms")
        self.silence_spin.valueChanged.connect(lambda v: self._save("silence-ms", int(v)))
        f2.addRow("Pause that ends a line:", self.silence_spin)
        self.partial_spin = QSpinBox()
        self.partial_spin.setRange(150, 1500)
        self.partial_spin.setSingleStep(25)
        self.partial_spin.setSuffix(" ms")
        self.partial_spin.valueChanged.connect(lambda v: self._save("partial-interval-ms", int(v)))
        f2.addRow("Live text refresh interval:", self.partial_spin)
        self.vad_spin = QDoubleSpinBox()
        self.vad_spin.setRange(0.10, 0.95)
        self.vad_spin.setSingleStep(0.05)
        self.vad_spin.setDecimals(2)
        self.vad_spin.valueChanged.connect(lambda v: self._save("vad-threshold", float(v)))
        f2.addRow("Voice activity threshold:", self.vad_spin)
        self.maxseg_spin = QDoubleSpinBox()
        self.maxseg_spin.setRange(2.0, 20.0)
        self.maxseg_spin.setSingleStep(0.5)
        self.maxseg_spin.setDecimals(1)
        self.maxseg_spin.setSuffix(" s")
        self.maxseg_spin.valueChanged.connect(lambda v: self._save("max-segment-seconds", float(v)))
        f2.addRow("Longest decode segment:", self.maxseg_spin)
        lay.addWidget(tune)
        lay.addStretch(1)
        return w

    def _build_transcript_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        self.transcript_check = QCheckBox("Save session transcript")
        self.transcript_check.toggled.connect(lambda v: self._save("save-transcript", bool(v)))
        lay.addWidget(self.transcript_check)
        row = QHBoxLayout()
        row.addWidget(QLabel("Folder:"))
        self.transcript_dir = QLineEdit()
        self.transcript_dir.editingFinished.connect(self._on_transcript_dir)
        row.addWidget(self.transcript_dir, 1)
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse_transcript_dir)
        row.addWidget(browse)
        open_btn = QPushButton("Open")
        open_btn.clicked.connect(lambda: self._open_path(self.transcript_dir.text()))
        row.addWidget(open_btn)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("Format:"))
        self.transcript_fmt = QComboBox()
        self.transcript_fmt.addItem("Plain text (.txt)", "txt")
        self.transcript_fmt.addItem("Markdown (.md)", "md")
        self.transcript_fmt.currentIndexChanged.connect(lambda: self._save("transcript-format", self.transcript_fmt.currentData()))
        row2.addWidget(self.transcript_fmt)
        row2.addStretch(1)
        lay.addLayout(row2)
        self.transcript_info = self._note("Each enabled session writes transcript-<date>-<time>.txt with "
                                          "[HH:MM:SS] [System]/[You] lines as soon as a line is finalised.")
        lay.addWidget(self.transcript_info)
        lay.addStretch(1)
        return w

    def _on_transcript_dir(self) -> None:
        self._save("transcript-dir", self.transcript_dir.text().strip())

    def _browse_transcript_dir(self) -> None:
        start = self._cfg.get("transcript-dir")
        path = QFileDialog.getExistingDirectory(self, "Choose transcript folder", start)
        if path:
            self._save("transcript-dir", path)

    def _build_appearance_tab(self) -> QWidget:
        w = QWidget()
        outer = QVBoxLayout(w)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        f = QFormLayout(inner)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)

        self.font_combo = QFontComboBox()
        self.font_combo.setFontFilters(QFontComboBox.ScalableFonts)
        self.font_combo.currentFontChanged.connect(
            lambda font: self._save("font-family", font.family()) if not self._loading else None
        )
        f.addRow("Font family:", self.font_combo)
        self.font_spin = QSpinBox()
        self.font_spin.setRange(8, 96)
        self.font_spin.setSuffix(" px")
        self.font_spin.valueChanged.connect(lambda v: self._save("font-size", int(v)))
        f.addRow("Font size:", self.font_spin)
        self.weight_spin = QSpinBox()
        self.weight_spin.setRange(300, 900)
        self.weight_spin.setSingleStep(100)
        self.weight_spin.valueChanged.connect(lambda v: self._save("font-weight", int(v)))
        f.addRow("Font weight:", self.weight_spin)

        self.bg_check = QCheckBox("Caption card background (off = text-only with drop shadow)")
        self.bg_check.toggled.connect(lambda v: self._save("background-enabled", bool(v)))
        f.addRow("", self.bg_check)
        self.bg_color_btn = QPushButton()
        self.bg_color_btn.clicked.connect(lambda: self._pick_color("background-color", True))
        f.addRow("Background colour:", self.bg_color_btn)
        self.text_color_btn = QPushButton()
        self.text_color_btn.clicked.connect(lambda: self._pick_color("text-color", False))
        f.addRow("Text colour:", self.text_color_btn)
        self.partial_color_btn = QPushButton()
        self.partial_color_btn.clicked.connect(lambda: self._pick_color("partial-text-color", False))
        f.addRow("Live (unfinished) text colour:", self.partial_color_btn)

        self.radius_spin = QSpinBox()
        self.radius_spin.setRange(0, 64)
        self.radius_spin.setSuffix(" px")
        self.radius_spin.valueChanged.connect(lambda v: self._save("border-radius", int(v)))
        f.addRow("Corner radius:", self.radius_spin)
        self.padding_spin = QSpinBox()
        self.padding_spin.setRange(0, 80)
        self.padding_spin.setSuffix(" px")
        self.padding_spin.valueChanged.connect(lambda v: self._save("padding", int(v)))
        f.addRow("Padding:", self.padding_spin)
        self.width_spin = QSpinBox()
        self.width_spin.setRange(20, 100)
        self.width_spin.setSuffix(" %")
        self.width_spin.valueChanged.connect(lambda v: self._save("max-width-percent", int(v)))
        f.addRow("Max width (% of screen):", self.width_spin)
        self.lines_spin = QSpinBox()
        self.lines_spin.setRange(1, 12)
        self.lines_spin.valueChanged.connect(lambda v: self._save("max-lines", int(v)))
        f.addRow("Visible lines:", self.lines_spin)

        self.overlay_w_spin = QSpinBox()
        self.overlay_w_spin.setRange(0, 10000)
        self.overlay_w_spin.setSingleStep(20)
        self.overlay_w_spin.setSuffix(" px")
        self.overlay_w_spin.setSpecialValueText("Auto")
        self.overlay_w_spin.valueChanged.connect(lambda v: self._save("overlay-width", int(v)))
        f.addRow("Window width:", self.overlay_w_spin)
        self.overlay_h_spin = QSpinBox()
        self.overlay_h_spin.setRange(0, 10000)
        self.overlay_h_spin.setSingleStep(10)
        self.overlay_h_spin.setSuffix(" px")
        self.overlay_h_spin.setSpecialValueText("Auto")
        self.overlay_h_spin.valueChanged.connect(lambda v: self._save("overlay-height", int(v)))
        f.addRow("Window height:", self.overlay_h_spin)
        f.addRow(self._note(
            "Hold Alt over the overlay to highlight its border, then drag an edge or a corner to resize. "
            "The size is saved in these two fields (0 = Auto)."
        ))

        self.idle_check = QCheckBox("Fade out the overlay when there is no new speech")
        self.idle_check.toggled.connect(lambda v: self._save("auto-hide-enabled", bool(v)))
        f.addRow("", self.idle_check)
        self.idle_spin = QSpinBox()
        self.idle_spin.setRange(5, 3600)
        self.idle_spin.setSingleStep(5)
        self.idle_spin.setSuffix(" s")
        self.idle_spin.valueChanged.connect(lambda v: self._save("auto-hide-seconds", int(v)))
        f.addRow("Fade out after:", self.idle_spin)

        buttons = QHBoxLayout()
        b_open = QPushButton("Open config folder")
        b_open.clicked.connect(lambda: self._open_path(str(self._cfg.dir)))
        buttons.addWidget(b_open)
        b_qss = QPushButton("Edit style.qss")
        b_qss.clicked.connect(self._edit_qss)
        buttons.addWidget(b_qss)
        b_reload = QPushButton("Reload from disk")
        b_reload.clicked.connect(self.reload_from_disk)
        buttons.addWidget(b_reload)
        buttons.addStretch(1)
        outer.addLayout(buttons)
        return w

    def _style_color_button(self, btn: QPushButton, value: str) -> None:
        c = parse_color(value)
        pm = QPixmap(16, 16)
        pm.fill(c)
        btn.setIcon(QIcon(pm))
        btn.setText(value)

    def _pick_color(self, key: str, with_alpha: bool) -> None:
        from PySide6.QtWidgets import QColorDialog

        current = parse_color(self._cfg.get(key))
        opts = QColorDialog.ShowAlphaChannel if with_alpha else QColorDialog.ColorDialogOptions()
        color = QColorDialog.getColor(current, self, "Choose colour", opts)
        if color.isValid():
            self._save(key, format_color(color, with_alpha))

    def _open_path(self, path: str) -> None:
        if path:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _edit_qss(self) -> None:
        try:
            self._cfg.ensure_files()
        except OSError:
            pass
        self._open_path(str(self._cfg.qss_path))

    def reload_from_disk(self) -> None:
        self._cfg.load()
        self._sync_from_config()
        self.config_changed.emit({k: self._cfg.get(k) for k in self._cfg.values})

    # external updates
    def refresh(self) -> None:
        self._sync_from_config()

    def set_status(self, text: str) -> None:
        self.status_label.setText(text)

    def set_model_info(self, text: str) -> None:
        self.model_label.setText(text)

    def set_transcript_info(self, text: str) -> None:
        self.transcript_info.setText(text)

    def showEvent(self, ev):
        super().showEvent(ev)
        self._sync_from_config()
        self.refresh_devices()
