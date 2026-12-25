from __future__ import annotations

import contextlib
import io
import logging
import os
import sys
import threading

from PySide6.QtCore import QFileSystemWatcher, QObject, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QGuiApplication

from . import model_download, paths
from .asr.service import AsrService
from .asr.stream import StreamProcessor, segmenter_params_from_config
from .audio.capture import CaptureSource, create_capture_source
from .config import Config
from .hotkeys import HotkeyManager
from .integration.window_backend import create_backend
from .ipc import IpcServer
from .transcript import TranscriptLogger, TranscriptModel
from .ui.overlay import OverlayWindow
from .ui.settings import SettingsDialog

log = logging.getLogger(__name__)

SOURCE_NAMES = {"system": "System audio", "mic": "Microphone"}
APPEARANCE_KEYS = {
    "font-family", "font-size", "font-weight", "text-color", "partial-text-color",
    "background-enabled", "background-color", "border-radius", "padding",
    "max-width-percent", "max-lines", "show-source-labels",
    "overlay-width", "overlay-height", "auto-hide-enabled", "auto-hide-seconds",
}
ENGINE_LIVE_KEYS = {"vad-threshold", "silence-ms", "partial-interval-ms", "max-segment-seconds"}
TRANSCRIPT_KEYS = {"save-transcript", "transcript-dir", "transcript-format"}


class SourceRunner(QObject):
    status_changed = Signal(str, str, str)  # kind, state ("running"|"error"|"stopped"), detail
    _capture_error = Signal(str)

    def __init__(self, kind: str, device_id: str, vad_path: str, asr: AsrService, params_fn, debug: bool = False, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.device_id = device_id
        self._vad_path = vad_path
        self._asr = asr
        self._params_fn = params_fn
        self._debug = debug
        self._enabled = False
        self._source: CaptureSource | None = None
        self._processor: StreamProcessor | None = None
        self._seq_base = 0
        self._retry_count = 0
        self._retry_timer = QTimer(self)
        self._retry_timer.setSingleShot(True)
        self._retry_timer.timeout.connect(self._start_attempt)
        self._capture_error.connect(self._on_capture_error)

    def start(self) -> None:
        self._enabled = True
        self._retry_count = 0
        self._start_attempt()

    def stop(self) -> None:
        self._enabled = False
        self._retry_timer.stop()
        self._teardown()
        self.status_changed.emit(self.kind, "stopped", "")

    def restart(self, device_id: str | None = None) -> None:
        if device_id is not None:
            self.device_id = device_id
        if not self._enabled:
            return
        self._retry_count = 0
        self._start_attempt()

    def update_params(self) -> None:
        if self._processor is not None:
            self._processor.update_params(self._params_fn())

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def description(self) -> str:
        return self._source.description if self._source is not None else ""

    def _teardown(self) -> None:
        src, self._source = self._source, None
        if src is not None:
            try:
                src.stop()
            except Exception:
                log.exception("capture stop failed")
        proc, self._processor = self._processor, None
        if proc is not None:
            proc.stop()
            proc.join(timeout=1.0)

    def _start_attempt(self) -> None:
        if not self._enabled:
            return
        if self._asr is None:
            return
        self._teardown()
        proc = StreamProcessor(
            self.kind, self._vad_path, self._asr, self._params_fn(),
            debug=self._debug, seq_start=self._seq_base,
        )
        self._seq_base += 100_000
        proc.start()

        def sink(chunk):
            proc.submit(chunk)

        def on_error(msg: str):
            self._capture_error.emit(msg)

        try:
            src = create_capture_source(self.kind, self.device_id, sink, on_error)
            src.start()
        except Exception as exc:
            proc.stop()
            proc.join(timeout=0.5)
            reason = str(exc)
            log.warning("%s capture failed to start: %s", self.kind, reason)
            self._fail(reason)
            return
        self._source = src
        self._processor = proc
        self.status_changed.emit(self.kind, "running", src.description)

    def _on_capture_error(self, msg: str) -> None:
        if not self._enabled:
            return
        self._teardown()
        self._fail(msg)

    def _fail(self, msg: str) -> None:
        self.status_changed.emit(self.kind, "error", msg)
        if self._enabled:
            self._retry_count += 1
            delay = min(8000, 2500 + 500 * self._retry_count)
            self._retry_timer.start(delay)


class TranscriberApp(QObject):
    def __init__(self, qapp: QGuiApplication, config: Config, debug: bool = False):
        super().__init__()
        self.qapp = qapp
        self.cfg = config
        self.debug = debug
        self._quitting = False
        self._dialog: SettingsDialog | None = None
        self._asr: AsrService | None = None
        self._runners: dict[str, SourceRunner] = {}
        self._source_state: dict[str, tuple[str, str]] = {"system": ("stopped", ""), "mic": ("stopped", "")}
        self._asr_state = ("loading", "Waiting for speech model…")
        self._asr_warning = ""
        self._warning_until = 0.0
        self._labels_visible = False
        self._files = None
        self._model_download = None
        self._tray = None
        self._hotkeys = HotkeyManager()
        self._hotkeys_installed = False

        self.model = TranscriptModel(parent=self)
        self.logger = TranscriptLogger(
            enabled=config.get_bool("save-transcript"),
            directory=config.get("transcript-dir"),
            fmt=config.get("transcript-format"),
        )

        self.overlay = OverlayWindow(config, self.model, None)
        self.backend = create_backend(self.overlay)
        self.overlay.attach_backend(self.backend)
        if self.backend.name == "gnome-helper":
            self.backend.action_received.connect(self.handle_action)
            self.backend.set_action_handler(self.backend.action_received.emit)

        self.overlay.action_requested.connect(self.handle_action)
        self.overlay.moved.connect(self._on_overlay_moved)
        self.overlay.resized.connect(self._on_overlay_resized)
        self.overlay.auto_hidden_changed.connect(lambda _hidden: self._sync_tray())
        self.model.finalized.connect(self._on_line_finalized)

        self._save_pos_timer = QTimer(self)
        self._save_pos_timer.setSingleShot(True)
        self._save_pos_timer.setInterval(400)
        self._save_pos_timer.timeout.connect(self._save_overlay_position)
        self._pending_pos: tuple[int, int] | None = None

        self._warning_timer = QTimer(self)
        self._warning_timer.setSingleShot(True)
        self._warning_timer.timeout.connect(self._refresh_status)

        self.ipc = IpcServer(self)
        self.ipc.action_received.connect(self.handle_action)
        if not self.ipc.listen():
            log.warning("could not listen for single-instance actions")

        self._qss_snapshot = ""
        self._watcher = QFileSystemWatcher(self)
        self._watch_debounce = QTimer(self)
        self._watch_debounce.setSingleShot(True)
        self._watch_debounce.setInterval(220)
        self._watch_debounce.timeout.connect(self._reload_from_disk)
        self._watcher.fileChanged.connect(self._on_watch_event)
        self._watcher.directoryChanged.connect(self._on_watch_event)

    def start(self, show_settings: bool = False) -> None:
        self.qapp.setWindowIcon(_app_icon())
        try:
            self.cfg.ensure_files()
        except OSError as exc:
            log.warning("cannot write config dir: %s", exc)
        self._qss_snapshot = self.cfg.read_style_qss()
        self._watch_config_files()

        self.overlay.apply_config()
        self.overlay.show()
        self._setup_tray()
        self._install_hotkeys()
        self._setup_sources()
        self._setup_watcher_connections()
        self._refresh_status()

        if self._files is None:
            # first run without models: offer to download them once the overlay is up
            QTimer.singleShot(350, self._offer_model_download)

        if show_settings:
            self.show_settings()

    def _setup_sources(self) -> None:
        self._files = paths.find_models()
        if self._files is None:
            log.error("speech models not found in %s", paths.models_dir())
            self._asr = None
            self._refresh_status()
            if self._dialog:
                self._dialog.set_model_info(self._model_info_text())
            return
        if self._runners:
            for runner in self._runners.values():
                runner.stop()
            self._runners.clear()
        threads = self.cfg.get_int("cpu-threads") or min(6, os.cpu_count() or 4)
        self._asr = AsrService(
            self._files,
            compute_mode=self.cfg.get("compute-mode"),
            num_threads=threads,
            languages=self.cfg.active_languages,
            filter_mode=self.cfg.get("language-filter"),
            debug=self.debug,
        )
        self._asr.signals.state.connect(self._on_asr_state)
        self._asr.signals.partial.connect(self.model.on_partial)
        self._asr.signals.final.connect(self.model.on_final)
        self._asr.start()

        for kind in ("system", "mic"):
            runner = SourceRunner(
                kind, self._device_for(kind), str(self._files.vad), self._asr,
                self._params, debug=self.debug, parent=self,
            )
            runner.status_changed.connect(self._on_source_status)
            self._runners[kind] = runner
        self._update_label_visibility()
        self._apply_capture_config(changed=["system-audio-enabled", "system-audio-device", "mic-enabled", "mic-device"])

    def _device_for(self, kind: str) -> str:
        if kind == "system":
            return self.cfg.get("system-audio-device")
        return self.cfg.get("mic-device")

    def _params(self):
        return segmenter_params_from_config(self.cfg)

    def _offer_model_download(self) -> None:
        if self._files is not None or self._model_download is not None or self._quitting:
            return
        from PySide6.QtWidgets import QMessageBox

        box = QMessageBox(
            QMessageBox.Question,
            "Download speech models?",
            "Live Audio Transcriber needs the speech-recognition models, which are not installed yet.\n\n"
            "Parakeet TDT 0.6B v3 + Silero VAD (~490 MB) are downloaded once, SHA-256 verified, "
            "and from then on transcription runs fully offline.\n\nDownload them now?",
            QMessageBox.Yes | QMessageBox.No,
        )
        box.setDefaultButton(QMessageBox.Yes)
        box.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        if box.exec() != QMessageBox.Yes:
            return
        self._start_model_download()

    def _start_model_download(self) -> None:
        from PySide6.QtWidgets import QMessageBox, QProgressDialog

        progress = QProgressDialog(
            "Downloading speech models (~490 MB)…\n"
            "This happens only once — the app starts as soon as the download finishes.",
            "", 0, 0, None,
        )
        progress.setWindowTitle("Live Audio Transcriber")
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.ApplicationModal)
        progress.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        progress.setMinimumDuration(0)
        progress.setMinimumWidth(480)
        progress.show()
        self._model_download = progress

        result: dict = {}

        def work() -> None:
            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    result["code"] = model_download.ensure_models(paths.models_dir(), quiet=True)
            except Exception as exc:
                result["code"] = 1
                result["error"] = f"{type(exc).__name__}: {exc}"
            result["stderr"] = err.getvalue().strip()

        threading.Thread(target=work, name="model-download", daemon=True).start()

        timer = QTimer(self)
        timer.setInterval(250)

        def poll() -> None:
            if "code" not in result:
                return
            timer.stop()
            timer.deleteLater()
            progress.close()
            progress.deleteLater()
            self._model_download = None
            if result["code"] == 0:
                log.info("speech models installed in %s", paths.models_dir())
                self._setup_sources()
                self._refresh_status()
                if self._dialog is not None:
                    self._dialog.set_model_info(self._model_info_text())
                return
            raw = result.get("error") or result.get("stderr") or "unknown error"
            log.error("model download failed: %s", raw)
            detail = raw.splitlines()[-1] if raw else "unknown error"
            cmd = "LiveTranscriber.exe --download-models" if getattr(sys, "frozen", False) else "uv run live-transcriber --download-models"
            warn = QMessageBox(
                QMessageBox.Warning,
                "Download failed",
                "The speech models could not be downloaded:\n\n" + detail +
                "\n\nCheck the internet connection and try again, or run in a terminal:\n    " + cmd,
            )
            warn.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            warn.exec()

        timer.timeout.connect(poll)
        timer.start()

    def handle_action(self, action: str) -> None:
        log.debug("action: %s", action)
        if action == "font-increase":
            self._zoom(1)
        elif action == "font-decrease":
            self._zoom(-1)
        elif action == "font-reset":
            self._save({"font-size": "20"})
        elif action == "toggle-background":
            self._save({"background-enabled": not self.cfg.get_bool("background-enabled")})
        elif action == "toggle-overlay":
            self._toggle_overlay()
        elif action == "show-settings":
            self.show_settings()
        elif action == "reload-config":
            self._reload_from_disk()
        elif action == "quit":
            self.quit()

    def _zoom(self, delta: int) -> None:
        size = max(8, min(96, self.cfg.get_int("font-size") + delta))
        self._save({"font-size": size})

    def _toggle_overlay(self) -> None:
        if self.overlay.isVisible():
            self.overlay.hide_overlay()
        else:
            self.overlay.reveal()
        self._sync_tray()

    def _save(self, changes: dict) -> None:
        if self.cfg.save(changes):
            changed = list(self.cfg.last_changed)
            self._apply_changes(changed)
            if self._dialog is not None:
                self._dialog.refresh()

    def _on_dialog_changed(self, changed: dict) -> None:
        self._apply_changes(list(changed.keys()))

    def _apply_changes(self, keys: list[str]) -> None:
        keyset = set(keys) & set(self.cfg.values.keys())
        if not keyset:
            return
        if keyset & APPEARANCE_KEYS:
            self.overlay.apply_config()
            self._update_label_visibility()
        if keyset & {"overlay-x", "overlay-y"}:
            self.overlay.apply_config(reposition=True)
        if keyset & {"active-languages", "language-filter"} and self._asr is not None:
            self._asr.set_languages(self.cfg.active_languages, self.cfg.get("language-filter"))
        if keyset & ENGINE_LIVE_KEYS:
            for runner in self._runners.values():
                runner.update_params()
        if keyset & {"system-audio-enabled", "system-audio-device", "mic-enabled", "mic-device"}:
            self._apply_capture_config(keyset)
        if keyset & TRANSCRIPT_KEYS:
            self._apply_transcript_config()
        if keyset & {"show-source-labels"}:
            self._update_label_visibility()
        self._refresh_status()

    def _apply_capture_config(self, changed) -> None:
        for kind, enabled_key, device_key in (
            ("system", "system-audio-enabled", "system-audio-device"),
            ("mic", "mic-enabled", "mic-device"),
        ):
            runner = self._runners.get(kind)
            if runner is None:
                continue
            enabled = self.cfg.get_bool(enabled_key)
            device = self.cfg.get(device_key)
            restart_needed = device != runner.device_id
            runner.device_id = device
            if enabled and not runner.enabled:
                runner.start()
            elif not enabled and runner.enabled:
                runner.stop()
            elif enabled and restart_needed:
                runner.restart(device)
        self._update_label_visibility()

    def _apply_transcript_config(self) -> None:
        self.logger.configure(
            self.cfg.get_bool("save-transcript"),
            self.cfg.get("transcript-dir"),
            self.cfg.get("transcript-format"),
        )
        if self._dialog is not None:
            self._dialog.set_transcript_info(self._transcript_info_text())

    def _transcript_info_text(self) -> str:
        if self.logger.last_error:
            return f"⚠ Transcript error: {self.logger.last_error}"
        if self.logger.enabled and self.logger.path:
            return f"Saving to: {self.logger.path}"
        if self.logger.enabled:
            return "Saving the next finalised line to a new session file…"
        return ("Off. When enabled, a session file transcript-<date>-<time>.txt/.md is created in the folder "
                "above and every finalised line is appended with a timestamp.")

    def _update_label_visibility(self) -> None:
        mode = self.cfg.get("show-source-labels")
        if mode == "always":
            show = True
        elif mode == "never":
            show = False
        else:
            show = self.cfg.get_bool("system-audio-enabled") and self.cfg.get_bool("mic-enabled")
        self._labels_visible = show
        self.overlay.set_show_labels(show)

    def _watch_config_files(self) -> None:
        for p in (str(self.cfg.path), str(self.cfg.qss_path), str(self.cfg.dir)):
            if p not in self._watcher.files() and p not in self._watcher.directories():
                self._watcher.addPath(p)

    def _setup_watcher_connections(self) -> None:
        for s in QGuiApplication.screens():
            try:
                s.availableGeometryChanged.connect(self._on_screen_changed)
            except Exception:
                pass
        app = QGuiApplication.instance()
        try:
            app.screenAdded.connect(lambda _s: self._on_screen_changed())
            app.screenRemoved.connect(lambda _s: self._on_screen_changed())
        except Exception:
            pass

    def _on_screen_changed(self, *_args) -> None:
        if not self.overlay.isVisible():
            return
        QTimer.singleShot(50, lambda: self.overlay._relayout(anchor_bottom=False, keep_pos=True))

    def _on_watch_event(self, _path: str = "") -> None:
        self._watch_debounce.start()

    def _reload_from_disk(self) -> None:
        old = dict(self.cfg.values)
        self._watch_config_files()
        try:
            self.cfg.load()
        except Exception:
            log.exception("config reload failed")
            return
        changed = [k for k in old if old[k] != self.cfg.values.get(k)]
        qss = self.cfg.read_style_qss()
        qss_changed = qss != self._qss_snapshot
        self._qss_snapshot = qss
        if changed or qss_changed:
            log.info("config changed on disk: %s%s", changed, " + style.qss" if qss_changed else "")
            self.cfg.last_changed = changed
            self._apply_changes(changed)
            if qss_changed and not (set(changed) & APPEARANCE_KEYS):
                self.overlay.apply_config()
                self._update_label_visibility()
            if self._dialog is not None:
                self._dialog.refresh()

    def _on_asr_state(self, state: str, detail: str) -> None:
        if state == "warning":
            self._asr_warning = detail
            return
        self._asr_state = (state, detail)
        if state == "ready" and self._asr_warning:
            self._warning_timer.start(9000)
        self._refresh_status()
        if self._dialog is not None:
            self._dialog.set_model_info(self._model_info_text())

    def _on_source_status(self, kind: str, state: str, detail: str) -> None:
        self._source_state[kind] = (state, detail)
        self._update_label_visibility()
        self._refresh_status()

    def _model_info_text(self) -> str:
        if self._files is None:
            return (
                f"Models not found in {paths.models_dir()}. Run:  python scripts/download_models.py"
            )
        state, detail = self._asr_state
        text = f"Parakeet TDT 0.6B v3 int8 (sherpa-onnx) + Silero VAD\n{self._files.model_dir}\n"
        if state == "ready":
            threads = self.cfg.get_int("cpu-threads") or min(6, os.cpu_count() or 4)
            text += f"Loaded - provider: {detail}, threads: {threads}"
        elif state == "error":
            text += f"{detail}"
        else:
            text += detail
        if self._asr_warning:
            text += f"\n{self._asr_warning}"
        return text

    def _status_text(self) -> tuple[str, bool]:
        if self._files is None:
            return ("Speech models not found — run scripts/download_models.py", True)
        state, detail = self._asr_state
        if state == "loading":
            return (detail or "Loading speech model…", False)
        if state == "error":
            return (f"{detail}", True)
        if self._asr_warning and self._warning_timer.isActive():
            return (f"{self._asr_warning}", True)
        errors = []
        running = []
        for kind in ("system", "mic"):
            st, det = self._source_state.get(kind, ("stopped", ""))
            name = SOURCE_NAMES[kind]
            if st == "error":
                errors.append(f"{name}: {det}")
            elif st == "running":
                running.append(name)
        if errors:
            return (f"{'; '.join(errors)} — retrying…", True)
        if not running:
            return ("Audio capture is off — enable system audio or the microphone in Settings", False)
        labels = " + ".join(running)
        return (f"● Listening — {labels}", False)

    def _refresh_status(self) -> None:
        if self._quitting:
            return
        text, alert = self._status_text()
        self.overlay.set_status(text, alert)
        if self._dialog is not None:
            if self._files is None:
                dialog_text = "⚠ " + text
            else:
                dialog_text = ("⚠ " if alert else "") + text
            if getattr(self.backend, "note", ""):
                dialog_text += "\n" + self.backend.note
            self._dialog.set_status(dialog_text)
            self._dialog.set_model_info(self._model_info_text())
            self._dialog.set_transcript_info(self._transcript_info_text())
        self._sync_tray(text)

    def _sync_tray(self, status_text: str | None = None) -> None:
        if self._tray is None:
            return
        if status_text is None:
            status_text, _ = self._status_text()
        self._tray.set_status(status_text)
        self._tray.set_show_text(self.overlay.isVisible())
        self._tray.set_bg_text(self.cfg.get_bool("background-enabled"))

    def _setup_tray(self) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon

        if not QSystemTrayIcon.isSystemTrayAvailable():
            log.info("no system tray available; use the overlay context menu (right click) for settings")
            return
        from .ui.tray import TrayIcon

        tray = TrayIcon(self)
        tray.show_action.triggered.connect(self._toggle_overlay)
        tray.bg_action.triggered.connect(lambda: self.handle_action("toggle-background"))
        tray.settings_action.triggered.connect(self.show_settings)
        tray.config_action.triggered.connect(lambda: self._open_path(str(self.cfg.dir)))
        tray.quit_action.triggered.connect(self.quit)
        tray.activated.connect(self._on_tray_activated)
        tray.show()
        self._tray = tray
        self._sync_tray()

    def _on_tray_activated(self, reason) -> None:
        from PySide6.QtWidgets import QSystemTrayIcon

        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            self.show_settings()

    def _open_path(self, path: str) -> None:
        QDesktopServices.openUrl(QUrl.fromLocalFile(path))

    def _install_hotkeys(self) -> None:
        if sys.platform != "win32":
            return
        try:
            warnings = self._hotkeys.install(int(self.overlay.winId()))
        except Exception:
            log.exception("hotkey installation failed")
            return
        self.overlay.set_native_hotkey_handler(self._hotkeys.handle_native_message)
        self._hotkeys_installed = True
        for w in warnings:
            log.warning("hotkey: %s", w)

    def show_settings(self) -> None:
        if self._dialog is None:
            self._dialog = SettingsDialog(self.cfg)
            self._dialog.config_changed.connect(self._on_dialog_changed)
            self._dialog.set_model_info(self._model_info_text())
            self._dialog.set_transcript_info(self._transcript_info_text())
        self._refresh_status()
        self._dialog.show()
        self._dialog.raise_()
        self._dialog.activateWindow()

    def _on_line_finalized(self, line) -> None:
        if self.logger.enabled:
            self.logger.log(line, include_label=self._labels_visible)
            if self._dialog is not None and self._dialog.isVisible():
                self._dialog.set_transcript_info(self._transcript_info_text())

    def _on_overlay_moved(self, x: int, y: int) -> None:
        self._pending_pos = (x, y)
        self._save_pos_timer.start()

    def _on_overlay_resized(self, width: int, height: int) -> None:
        self._save({"overlay-width": width, "overlay-height": height})

    def _save_overlay_position(self) -> None:
        if self._pending_pos is None:
            return
        x, y = self._pending_pos
        self._pending_pos = None
        if self.cfg.save({"overlay-x": x, "overlay-y": y}) and self._dialog is not None:
            self._dialog.refresh()

    def quit(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        self.overlay.set_quit_flag()
        try:
            if self._pending_pos is not None:
                self._save_pos_timer.stop()
                x, y = self._pending_pos
                self._pending_pos = None
                self.cfg.save({"overlay-x": x, "overlay-y": y})
        except Exception:
            pass
        for runner in self._runners.values():
            try:
                runner.stop()
            except Exception:
                pass
        if self._asr is not None:
            try:
                self._asr.stop(timeout=1.5)
            except Exception:
                pass
        if self._hotkeys_installed:
            try:
                self._hotkeys.uninstall(int(self.overlay.winId()))
            except Exception:
                pass
        try:
            self.backend.unregister()
        except Exception:
            pass
        self.ipc.close()
        try:
            self._watcher.deleteLater()
        except Exception:
            pass
        if self._tray is not None:
            self._tray.hide()
        if self._dialog is not None:
            self._dialog.close()
        self.overlay.hide()
        self.qapp.quit()


def _app_icon():
    from .ui.icons import make_icon

    return make_icon(128)
