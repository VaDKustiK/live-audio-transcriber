from __future__ import annotations

import argparse
import logging
import sys

from . import __version__

ACTIONS = (
    "toggle-background", "font-increase", "font-decrease", "font-reset",
    "toggle-overlay", "show-settings", "reload-config", "quit",
)


def _set_windows_app_id() -> None:
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("live-transcriber.app")
    except Exception:
        pass


def _configure_logging(debug: bool, log_file: str | None = None) -> None:
    level = logging.DEBUG if debug else logging.INFO
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        try:
            from logging.handlers import RotatingFileHandler
            from pathlib import Path

            Path(log_file).parent.mkdir(parents=True, exist_ok=True)
            handlers.append(RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=2, encoding="utf-8"))
        except OSError:
            pass
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
    )
    logging.getLogger("PIL").setLevel(logging.WARNING)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="live-transcriber", description="Live multilingual meeting subtitles overlay")
    parser.add_argument("--config-dir", default=None, help="override the config directory")
    parser.add_argument("--action", default=None, choices=ACTIONS,
                        help="send an action to the running instance and exit")
    parser.add_argument("--settings", action="store_true", help="open the settings window on start")
    parser.add_argument("--download-models", action="store_true", help="download/verify the ONNX models and exit")
    parser.add_argument("--debug", action="store_true", help="verbose logging")
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)

    if args.version:
        print(f"Live Audio Transcriber {__version__}")
        return 0
    if args.download_models:
        from .model_download import ensure_models
        from .paths import models_dir

        return ensure_models(models_dir())

    _set_windows_app_id()
    log_file = None
    if getattr(sys, "frozen", False):
        from .config import config_dir

        log_file = str(config_dir(args.config_dir) / "live-transcriber.log")
    _configure_logging(args.debug, log_file)
    log = logging.getLogger("live_transcriber")

    if args.action:
        from PySide6.QtCore import QCoreApplication

        from .ipc import send_action

        app = QCoreApplication([sys.argv[0]])
        if send_action(args.action):
            return 0
        print("Live Audio Transcriber is not running.", file=sys.stderr)
        return 1

    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from . import APP_NAME
    from .app import TranscriberApp
    from .config import Config
    from .ipc import send_action

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qapp = QApplication(sys.argv[:1])
    qapp.setApplicationName(APP_NAME)
    qapp.setApplicationDisplayName(APP_NAME)
    qapp.setOrganizationName("live-transcriber")
    qapp.setDesktopFileName("live-transcriber")  # Wayland app_id, used by the GNOME helper
    qapp.setQuitOnLastWindowClosed(False)

    if send_action("show-settings" if args.settings else "noop"):
        log.info("already running - asked the existing instance to show its settings")
        return 0

    config = Config(args.config_dir)
    try:
        config.load()
    except Exception:
        log.exception("failed to load config; using defaults")
        from .config import normalize_all

        config.values = normalize_all({})

    app = TranscriberApp(qapp, config, debug=args.debug)
    qapp.aboutToQuit.connect(app.quit)
    app.start(show_settings=args.settings)
    return int(qapp.exec())


if __name__ == "__main__":
    raise SystemExit(main())
