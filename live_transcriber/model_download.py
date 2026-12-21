from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path

RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models"

PARAKEET = {
    "name": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8",
    "url": f"{RELEASE}/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2",
    "filename": "sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2",
    "sha256": "a2bc508667e1016024d4a335627c1f3d866a0b9e70a2279fed299b18e756e3d1",
    "size": 488251891,
    "kind": "tar.bz2",
    "required_files": ["encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"],
}
SILERO = {
    "name": "silero_vad.onnx",
    "url": f"{RELEASE}/silero_vad.onnx",
    "filename": "silero_vad.onnx",
    "sha256": "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
    "size": 643854,
    "kind": "file",
    "required_files": [],
}

MANIFEST_NAME = ".installed.json"


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def _download(url: str, dest: Path, expected_size: int, expected_sha: str, verify: bool, quiet: bool) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    existing = part.stat().st_size if part.exists() else 0
    if existing > expected_size > 0:
        part.unlink()
        existing = 0
    headers = {"User-Agent": "live-transcriber-model-downloader/1.0"}
    if existing:
        headers["Range"] = f"bytes={existing}-"
    req = urllib.request.Request(url, headers=headers)
    try:
        resp = urllib.request.urlopen(req, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code == 416:  # already complete
            resp = None
        else:
            raise
    mode = "ab" if (existing and resp is not None and resp.status == 206) else "wb"
    if resp is not None and mode == "wb":
        existing = 0
    total = expected_size or 0
    done = existing
    last_print = 0.0
    if resp is not None:
        with part.open(mode) as fh:
            while True:
                block = resp.read(1 << 20)
                if not block:
                    break
                fh.write(block)
                done += len(block)
                if not quiet and time.monotonic() - last_print > 0.5:
                    last_print = time.monotonic()
                    pct = f"{done / total * 100:5.1f}%" if total else f"{_human(done)}"
                    print(f"\r  {dest.name}: {pct} ({_human(done)})", end="", flush=True)
        if not quiet:
            print()
    if verify:
        actual = sha256_file(part)
        if actual != expected_sha:
            raise RuntimeError(
                f"SHA-256 mismatch for {dest.name}: expected {expected_sha}, got {actual}. "
                "Delete the file or re-run with --skip-verify if you trust the download."
            )
    if dest.exists():
        dest.unlink()
    part.replace(dest)


def _is_installed(target_dir: Path, required: list[str]) -> bool:
    return all((target_dir / f).is_file() for f in required)


def ensure_models(
    models_dir: Path,
    force: bool = False,
    offline: bool = False,
    skip_verify: bool = False,
    quiet: bool = False,
    keep_archive: bool = False,
) -> int:
    models_dir = Path(models_dir).expanduser().resolve()
    models_dir.mkdir(parents=True, exist_ok=True)
    downloads = models_dir / "_downloads"
    manifest_path = models_dir / MANIFEST_NAME
    manifest = {}
    if manifest_path.is_file():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            manifest = {}

    def log(msg: str) -> None:
        if not quiet:
            print(msg, flush=True)

    para_dir = models_dir / PARAKEET["name"]
    if force or not _is_installed(para_dir, PARAKEET["required_files"]):
        if offline:
            print(f"ERROR: {para_dir} is missing or incomplete and --offline was given.", file=sys.stderr)
            return 1
        archive = downloads / PARAKEET["filename"]
        if force or not archive.is_file() or (not skip_verify and sha256_file(archive) != PARAKEET["sha256"]):
            log(f"Downloading {PARAKEET['name']} (~{_human(PARAKEET['size'])}) ...")
            try:
                _download(PARAKEET["url"], archive, PARAKEET["size"], PARAKEET["sha256"], not skip_verify, quiet)
            except Exception as exc:
                print(f"ERROR: download of {PARAKEET['name']} failed: {exc}", file=sys.stderr)
                return 1
        log(f"Extracting {archive.name} ...")
        try:
            with tarfile.open(archive, "r:bz2") as tar:
                tar.extractall(models_dir, filter="data")
        except Exception as exc:
            print(f"ERROR: could not extract {archive}: {exc}", file=sys.stderr)
            return 1
        if not _is_installed(para_dir, PARAKEET["required_files"]):
            if not _is_installed(models_dir, PARAKEET["required_files"]):
                print(f"ERROR: extracted archive does not contain {PARAKEET['required_files']}", file=sys.stderr)
                return 1
        manifest[PARAKEET["name"]] = {"sha256": PARAKEET["sha256"], "url": PARAKEET["url"], "files": PARAKEET["required_files"]}
        if not keep_archive and archive.exists():
            archive.unlink()

    vad_path = models_dir / SILERO["filename"]
    if force or not vad_path.is_file() or (not skip_verify and sha256_file(vad_path) != SILERO["sha256"]):
        if offline:
            print(f"ERROR: {vad_path} is missing or corrupt and --offline was given.", file=sys.stderr)
            return 1
        log("Downloading silero_vad.onnx ...")
        try:
            _download(SILERO["url"], vad_path, SILERO["size"], SILERO["sha256"], not skip_verify, quiet)
        except Exception as exc:
            print(f"ERROR: download of silero_vad.onnx failed: {exc}", file=sys.stderr)
            return 1
        manifest[SILERO["name"]] = {"sha256": SILERO["sha256"], "url": SILERO["url"]}

    try:
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        if downloads.is_dir() and not any(downloads.iterdir()):
            downloads.rmdir()
    except OSError:
        pass
    log(f"Models ready in {models_dir}")
    return 0


def default_models_dir() -> Path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from live_transcriber.paths import models_dir

    return models_dir()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Download and verify the ONNX models for Live Audio Transcriber")
    ap.add_argument("--models-dir", default=None, help="target directory (default: <project>/models)")
    ap.add_argument("--force", action="store_true", help="re-download and re-extract everything")
    ap.add_argument("--offline", action="store_true", help="verify only; never touch the network")
    ap.add_argument("--skip-verify", action="store_true", help="skip SHA-256 verification")
    ap.add_argument("--keep-archive", action="store_true", help="keep the downloaded .tar.bz2")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    target = Path(args.models_dir).expanduser() if args.models_dir else default_models_dir()
    return ensure_models(target, force=args.force, offline=args.offline, skip_verify=args.skip_verify,
                         quiet=args.quiet, keep_archive=args.keep_archive)


if __name__ == "__main__":
    raise SystemExit(main())
