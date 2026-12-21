"""Tests for the model downloader (local HTTP server, small fake archives)."""
from __future__ import annotations

import hashlib
import http.server
import io
import tarfile
import threading

import pytest

from live_transcriber import model_download as md

SAMPLE_FILES = {
    "encoder.int8.onnx": b"ENCODER" * 1000,
    "decoder.int8.onnx": b"DECODER" * 100,
    "joiner.int8.onnx": b"JOINER" * 100,
    "tokens.txt": b"a b c\n",
}


def make_parakeet_archive(path, extra_members: dict[str, bytes] | None = None, top=True) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:bz2") as tar:
        prefix = f"{md.PARAKEET['name']}/" if top else ""
        for name, data in SAMPLE_FILES.items():
            info = tarfile.TarInfo(prefix + name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, data in (extra_members or {}).items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    raw = buf.getvalue()
    path.write_bytes(raw)
    return raw


@pytest.fixture()
def server(tmp_path):
    serve_dir = tmp_path / "www"
    serve_dir.mkdir()
    make_parakeet_archive(serve_dir / "parakeet.tar.bz2")
    (serve_dir / "vad.onnx").write_bytes(b"VADMODEL" * 500)

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(serve_dir), **kwargs)

        def log_message(self, *args):  # silence request logging
            pass

    class Quiet(http.server.ThreadingHTTPServer):
        daemon_threads = True

    httpd = Quiet(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield serve_dir, serve_dir, base
    httpd.shutdown()


def _patch_specs(monkeypatch, base: str, para_bytes: bytes, vad_bytes: bytes):
    monkeypatch.setitem(md.PARAKEET, "url", f"{base}/parakeet.tar.bz2")
    monkeypatch.setitem(md.PARAKEET, "sha256", hashlib.sha256(para_bytes).hexdigest())
    monkeypatch.setitem(md.PARAKEET, "size", len(para_bytes))
    monkeypatch.setitem(md.SILERO, "url", f"{base}/vad.onnx")
    monkeypatch.setitem(md.SILERO, "sha256", hashlib.sha256(vad_bytes).hexdigest())
    monkeypatch.setitem(md.SILERO, "size", len(vad_bytes))


def test_download_extract_verify_and_manifest(server, tmp_path, monkeypatch):
    serve_dir, _www, base = server
    para = (serve_dir / "parakeet.tar.bz2").read_bytes()
    vad = (serve_dir / "vad.onnx").read_bytes()
    _patch_specs(monkeypatch, base, para, vad)
    models = tmp_path / "models"
    assert md.ensure_models(models, quiet=True) == 0
    pdir = models / md.PARAKEET["name"]
    for name in SAMPLE_FILES:
        assert (pdir / name).read_bytes() == SAMPLE_FILES[name]
    assert (models / "silero_vad.onnx").read_bytes() == vad
    assert (models / md.MANIFEST_NAME).is_file()
    assert not (models / "_downloads" / "parakeet.tar.bz2").exists()  # archive cleaned up
    assert not (models / "_downloads").exists()
    # a second run without --force is a no-op (offline check passes)
    assert md.ensure_models(models, offline=True, quiet=True) == 0


def test_corrupt_file_is_replaced(server, tmp_path, monkeypatch):
    serve_dir, _, base = server
    para = (serve_dir / "parakeet.tar.bz2").read_bytes()
    vad = (serve_dir / "vad.onnx").read_bytes()
    _patch_specs(monkeypatch, base, para, vad)
    models = tmp_path / "models"
    assert md.ensure_models(models, quiet=True) == 0
    (models / "silero_vad.onnx").write_bytes(b"garbage")  # simulates a truncated/corrupt file
    assert md.ensure_models(models, quiet=True) == 0
    assert (models / "silero_vad.onnx").read_bytes() == vad


def test_hash_mismatch_is_rejected(server, tmp_path, monkeypatch):
    serve_dir, _, base = server
    para = (serve_dir / "parakeet.tar.bz2").read_bytes()
    _patch_specs(monkeypatch, base, para, b"something else")
    models = tmp_path / "models"
    assert md.ensure_models(models, quiet=True) == 1
    # the corrupt VAD download is rejected (only a .part file may remain), nothing usable is installed
    assert not (models / "silero_vad.onnx").exists()
    assert not (models / md.MANIFEST_NAME).exists()


def test_offline_without_models_fails(tmp_path):
    assert md.ensure_models(tmp_path / "models", offline=True, quiet=True) == 1


def test_archive_without_top_level_directory(server, tmp_path, monkeypatch):
    serve_dir, _www, base = server
    make_parakeet_archive(serve_dir / "flat.tar.bz2", top=False)
    para = (serve_dir / "flat.tar.bz2").read_bytes()
    vad = (serve_dir / "vad.onnx").read_bytes()
    monkeypatch.setitem(md.PARAKEET, "url", f"{base}/flat.tar.bz2")
    monkeypatch.setitem(md.PARAKEET, "sha256", hashlib.sha256(para).hexdigest())
    monkeypatch.setitem(md.PARAKEET, "size", len(para))
    monkeypatch.setitem(md.SILERO, "url", f"{base}/vad.onnx")
    monkeypatch.setitem(md.SILERO, "sha256", hashlib.sha256(vad).hexdigest())
    monkeypatch.setitem(md.SILERO, "size", len(vad))
    models = tmp_path / "models"
    assert md.ensure_models(models, quiet=True) == 0
    # a flat archive is extracted into models/ directly; find_models accepts that layout
    from live_transcriber.paths import find_models

    found = find_models(models)
    assert found is not None and found.encoder.read_bytes() == SAMPLE_FILES["encoder.int8.onnx"]


def test_path_traversal_archive_is_rejected(server, tmp_path, monkeypatch):
    serve_dir, _www, base = server
    make_parakeet_archive(serve_dir / "evil.tar.bz2", extra_members={"../evil.txt": b"pwned"})
    para = (serve_dir / "evil.tar.bz2").read_bytes()
    vad = (serve_dir / "vad.onnx").read_bytes()
    monkeypatch.setitem(md.PARAKEET, "url", f"{base}/evil.tar.bz2")
    monkeypatch.setitem(md.PARAKEET, "sha256", hashlib.sha256(para).hexdigest())
    monkeypatch.setitem(md.PARAKEET, "size", len(para))
    monkeypatch.setitem(md.SILERO, "url", f"{base}/vad.onnx")
    monkeypatch.setitem(md.SILERO, "sha256", hashlib.sha256(vad).hexdigest())
    monkeypatch.setitem(md.SILERO, "size", len(vad))
    models = tmp_path / "models"
    rc = md.ensure_models(models, quiet=True)
    assert rc == 1
    assert not (tmp_path / "evil.txt").exists()
