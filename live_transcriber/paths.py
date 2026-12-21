from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import NamedTuple

MODEL_DIR_NAME = "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"
VAD_FILE_NAME = "silero_vad.onnx"
APP_DIR_NAME = "LiveAudioTranscriber"


class ModelFiles(NamedTuple):
    model_dir: Path
    encoder: Path
    decoder: Path
    joiner: Path
    tokens: Path
    vad: Path
    bpe_vocab: Path | None = None


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "models").is_dir():
            return exe_dir
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            return Path(bundle)
        return exe_dir
    return Path(__file__).resolve().parent.parent


def user_data_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return Path(base) / APP_DIR_NAME
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(base) / "live-audio-transcriber"


def _has_models(base: Path) -> bool:
    return (base / MODEL_DIR_NAME).is_dir() or (base / VAD_FILE_NAME).is_file()


def _is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-test"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _frozen_models_bases() -> list[Path]:
    return [Path(sys.executable).resolve().parent / "models", user_data_dir() / "models"]


def models_dir() -> Path:
    env = os.environ.get("LIVE_TRANSCRIBER_MODELS")
    if env:
        return Path(env).expanduser()
    if getattr(sys, "frozen", False):
        portable, per_user = _frozen_models_bases()
        if _has_models(portable) or _is_writable(portable):
            return portable
        return per_user
    return app_root() / "models"


def _pick(directory: Path, *names: str) -> Path | None:
    for name in names:
        p = directory / name
        if p.is_file():
            return p
    return None


def _find_in(base: Path) -> ModelFiles | None:
    candidates = [base / MODEL_DIR_NAME, base]
    mdir = next((c for c in candidates if c.is_dir()), None)
    if mdir is None:
        return None
    encoder = _pick(mdir, "encoder.int8.onnx", "encoder.onnx", "encoder.fp16.onnx")
    decoder = _pick(mdir, "decoder.int8.onnx", "decoder.onnx")
    joiner = _pick(mdir, "joiner.int8.onnx", "joiner.onnx")
    tokens = _pick(mdir, "tokens.txt")
    vad = (
        _pick(base, VAD_FILE_NAME)
        or _pick(base / "silero-vad", VAD_FILE_NAME)
        or _pick(mdir, VAD_FILE_NAME)
    )
    if not all((encoder, decoder, joiner, tokens, vad)):
        return None
    return ModelFiles(
        model_dir=mdir,
        encoder=encoder,
        decoder=decoder,
        joiner=joiner,
        tokens=tokens,
        vad=vad,
        bpe_vocab=_pick(mdir, "bpe.vocab"),
    )


def _model_bases() -> list[Path]:
    env = os.environ.get("LIVE_TRANSCRIBER_MODELS")
    if env:
        return [Path(env).expanduser()]
    bases = [models_dir()]
    if getattr(sys, "frozen", False):
        for base in _frozen_models_bases():
            if base not in bases:
                bases.append(base)
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        bundled = Path(bundle) / "models"
        if bundled not in bases:
            bases.append(bundled)
    return bases


def find_models(directory: str | os.PathLike | None = None) -> ModelFiles | None:
    if directory:
        return _find_in(Path(directory).expanduser())
    for base in _model_bases():
        files = _find_in(base)
        if files is not None:
            return files
    return None
