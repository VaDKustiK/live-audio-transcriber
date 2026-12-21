import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Run Qt tests without a display
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(["pytest"])
    return app


@pytest.fixture()
def tmp_config(tmp_path):
    from live_transcriber.config import Config

    cfg = Config(tmp_path / "cfg")
    cfg.load()
    return cfg
