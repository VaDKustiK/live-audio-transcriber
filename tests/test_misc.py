"""Small cross-cutting tests: paths, ipc, helpers."""
from __future__ import annotations

import os

from live_transcriber import ipc, paths
from live_transcriber.ui.overlay import clamp_position, css_color


def test_css_color():
    assert css_color("#F5F5F7") == "#F5F5F7"
    assert css_color("#abc") == "#abc"
    assert css_color("#11223344") == "#112233"
    assert css_color("rgba(15, 15, 18, 0.82)") == "#0f0f12"
    assert css_color("rgb(255, 0, 128)") == "#ff0080"
    assert css_color("garbage") == "#FFFFFF"


def test_find_models_layouts(tmp_path):
    from live_transcriber.paths import MODEL_DIR_NAME, VAD_FILE_NAME

    assert paths.find_models(tmp_path / "nope") is None

    mdir = tmp_path / MODEL_DIR_NAME
    mdir.mkdir()
    for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (mdir / name).write_bytes(b"x")
    # VAD missing -> not usable
    assert paths.find_models(tmp_path) is None
    (tmp_path / VAD_FILE_NAME).write_bytes(b"vad")
    files = paths.find_models(tmp_path)
    assert files is not None
    assert files.encoder.name == "encoder.int8.onnx"
    assert files.vad == tmp_path / VAD_FILE_NAME
    # fp32 variant + VAD inside the model folder
    mdir2 = tmp_path / "flat"
    mdir2.mkdir()
    for name in ("encoder.onnx", "decoder.onnx", "joiner.onnx", "tokens.txt", VAD_FILE_NAME):
        (mdir2 / name).write_bytes(b"x")
    files2 = paths.find_models(mdir2)
    assert files2 is not None and files2.encoder.name == "encoder.onnx"


def test_paths_respect_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("LIVE_TRANSCRIBER_MODELS", str(tmp_path / "custom"))
    assert paths.models_dir() == tmp_path / "custom"


def test_ipc_send_without_server_returns_false(monkeypatch):
    monkeypatch.setattr(ipc, "server_name", lambda: f"live-transcriber-test-none-{os.getpid()}")
    assert ipc.send_action("noop", timeout_ms=100) is False


def test_clamp_position_edges():
    from PySide6.QtCore import QRect

    avail = QRect(-1920, 0, 1920, 1080)  # left-hand secondary monitor with negative coordinates
    assert clamp_position(-2500, -50, 300, 100, avail) == (-1920, 0)
    assert clamp_position(0, 5000, 300, 100, avail) == (-300, 980)


def test_user_data_dir_name():
    assert paths.user_data_dir().name in ("LiveAudioTranscriber", "live-audio-transcriber")


def test_frozen_models_dir_prefers_folder_next_to_exe(tmp_path, monkeypatch):
    import sys
    from live_transcriber.paths import MODEL_DIR_NAME

    exe_dir = tmp_path / "app"
    exe_dir.mkdir()
    monkeypatch.delenv("LIVE_TRANSCRIBER_MODELS", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "LiveTranscriber.exe"))
    assert paths.models_dir() == exe_dir / "models"
    # models shipped next to the executable are found without any env var
    mdir = exe_dir / "models" / MODEL_DIR_NAME
    mdir.mkdir(parents=True)
    for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (mdir / name).write_bytes(b"x")
    (exe_dir / "models" / "silero_vad.onnx").write_bytes(b"vad")
    assert paths.find_models() is not None


def test_frozen_models_dir_falls_back_to_user_folder_when_read_only(tmp_path, monkeypatch):
    import sys

    exe_dir = tmp_path / "program files"
    exe_dir.mkdir()
    monkeypatch.delenv("LIVE_TRANSCRIBER_MODELS", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe_dir / "LiveTranscriber.exe"))
    monkeypatch.setattr(paths, "_is_writable", lambda p: p != exe_dir / "models")
    data = tmp_path / "userdata"
    monkeypatch.setattr(paths, "user_data_dir", lambda: data)
    # the install folder is read-only -> models are downloaded to the per-user folder
    assert paths.models_dir() == data / "models"
    # ... and a model set living in the per-user folder is still found
    from live_transcriber.paths import MODEL_DIR_NAME

    mdir = data / "models" / MODEL_DIR_NAME
    mdir.mkdir(parents=True)
    for name in ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"):
        (mdir / name).write_bytes(b"x")
    (data / "models" / "silero_vad.onnx").write_bytes(b"vad")
    assert paths.find_models() is not None
