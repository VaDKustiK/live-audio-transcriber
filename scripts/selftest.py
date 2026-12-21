#!/usr/bin/env python3
"""End-to-end self test for Live Audio Transcriber.

Stage "pipeline": feeds real speech (the model's test wavs: en/de/es/fr) through
the complete VAD -> segmenter -> decode scheduler -> language filter path and
checks the transcripts and the latency.

Stage "app": starts the real application (offscreen Qt platform), plays the
wavs through the default speakers and checks that the loopback capture picks
them up and produces subtitle lines.

Usage:
    python scripts/selftest.py                # both stages
    python scripts/selftest.py --stage pipeline --languages en
    python scripts/selftest.py --stage app
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from live_transcriber import paths  # noqa: E402
from live_transcriber.asr.segmenter import SegmenterParams  # noqa: E402
from live_transcriber.asr.service import AsrService  # noqa: E402
from live_transcriber.asr.stream import StreamProcessor  # noqa: E402
from live_transcriber.audio.resample import StreamResampler  # noqa: E402

EXPECTED = {
    "en.wav": "Ask not what your country can do for you",
    "de.wav": "Alles hat ein Ende",
    "es.wav": "No preguntes",
    "fr.wav": "Ne vous demandez pas",
}
GAPS = {"en.wav": 0.7, "de.wav": 0.7, "es.wav": 0.7, "fr.wav": 0.7}


def load_wav_16k(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        sr, ch, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    assert width == 2
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        data = data.reshape(-1, ch).mean(axis=1)
    if sr != 16000:
        rs = StreamResampler(sr, 16000)
        data = np.concatenate([rs.process(data), rs.flush()])
    return data.astype(np.float32)


def build_meeting(samples_dir: Path) -> tuple[np.ndarray, list[tuple[float, float, str]]]:
    """silence + wav + silence ... Returns audio and a list of (start, end, name)."""
    parts: list[np.ndarray] = []
    marks: list[tuple[float, float, str]] = []
    t = 0.0
    parts.append(np.zeros(int(0.6 * 16000), dtype=np.float32))
    t += 0.6
    for name in ("en.wav", "de.wav", "es.wav", "fr.wav"):
        wav = load_wav_16k(samples_dir / name)
        # fade-in/out 20 ms to avoid clicks at the joins
        fade = int(0.02 * 16000)
        wav = wav.copy()
        wav[:fade] *= np.linspace(0, 1, fade)
        wav[-fade:] *= np.linspace(1, 0, fade)
        marks.append((t, t + len(wav) / 16000, name))
        parts.append(wav)
        t += len(wav) / 16000
        gap = int(GAPS[name] * 16000)
        parts.append(np.zeros(gap, dtype=np.float32))
        t += GAPS[name]
    return np.concatenate(parts), marks


def stage_pipeline(languages: str, realtime: bool = True, debug: bool = False) -> int:
    from PySide6.QtCore import QCoreApplication, QObject, Slot

    from live_transcriber.languages import normalize_active

    files = paths.find_models()
    if files is None:
        print("Models not found - run: python scripts/download_models.py")
        return 1
    samples_dir = files.model_dir / "test_wavs"
    audio, marks = build_meeting(samples_dir)
    active = normalize_active(languages.split(","))
    print(f"[pipeline] languages={active} test audio={len(audio)/16000:.1f}s")

    app = QCoreApplication.instance() or QCoreApplication(["selftest"])

    class Collector(QObject):
        def __init__(self):
            super().__init__()
            self.partials: list[tuple[float, str, int, str]] = []
            self.finals: list[tuple[float, str, int, str]] = []
            self.ready = threading.Event()
            self.t0 = time.monotonic()

        @Slot(str, int, str)
        def on_partial(self, source, seq, text):
            self.partials.append((time.monotonic() - self.t0, source, seq, text))

        @Slot(str, int, str)
        def on_final(self, source, seq, text):
            self.finals.append((time.monotonic() - self.t0, source, seq, text))

        @Slot(str, str)
        def on_state(self, state, detail):
            print(f"[pipeline] asr state: {state} - {detail}")
            if state in ("ready", "error"):
                self.ready.set()

    collector = Collector()
    asr = AsrService(files, compute_mode="cpu", num_threads=4, languages=active, filter_mode="strict", debug=debug)
    asr.signals.partial.connect(collector.on_partial)
    asr.signals.final.connect(collector.on_final)
    asr.signals.state.connect(collector.on_state)
    asr.start()
    while not collector.ready.wait(0.05):
        app.processEvents()
    if not asr.is_ready:
        print("[pipeline] FAILED: model did not load")
        return 1

    params = SegmenterParams(start_threshold=0.5, stop_threshold=0.35, min_silence_s=0.3, partial_interval_s=0.3, max_segment_s=6.0)
    proc = StreamProcessor("system", str(files.vad), asr, params, debug=debug)
    proc.start()
    collector.t0 = time.monotonic()
    t_start = time.monotonic()

    def feeder():
        chunk = int(0.04 * 16000)
        for i in range(0, len(audio), chunk):
            piece = audio[i : i + chunk]
            if realtime:
                due = t_start + i / 16000
                delay = due - time.monotonic()
                if delay > 0:
                    time.sleep(delay)
            proc.submit(piece)
        if not realtime:
            time.sleep(1.0)

    th = threading.Thread(target=feeder, daemon=True)
    th.start()
    end_time = time.monotonic() + (len(audio) / 16000 if realtime else 4.0) + 3.0
    while time.monotonic() < end_time:
        app.processEvents()
        time.sleep(0.01)
        if th.is_alive() is False and len(collector.finals) >= 4 and (time.monotonic() - t_start) > 2.0:
            # give stragglers (max-length splits) a moment
            if time.monotonic() - collector.finals[-1][0] - (t_start) > 1.5:
                break
    app.processEvents()
    proc.stop()
    proc.join(timeout=1.0)
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    asr.stop()

    # ---- report -----------------------------------------------------------
    print("\n[pipeline] partials (first 12):")
    for ts, src, seq, text in collector.partials[:12]:
        print(f"  t={ts:6.2f}s seq={seq} {text!r}")
    print("[pipeline] finals:")
    for ts, src, seq, text in collector.finals:
        print(f"  t={ts:6.2f}s seq={seq} {text!r}")

    expected_names = [name for name in ("en.wav", "de.wav", "es.wav", "fr.wav")]
    expected_langs = {"en.wav": "en", "de.wav": "de", "es.wav": "es", "fr.wav": "fr"}
    ok = True
    print("\n[pipeline] checks:")
    for name in expected_names:
        lang = expected_langs[name]
        should_appear = lang in active
        needle = EXPECTED[name].lower()
        found = [f for f in collector.finals if needle[:18].lower() in f[3].lower()]
        if should_appear and not found:
            ok = False
            print(f"  FAIL {name}: expected text containing {EXPECTED[name]!r}")
        elif should_appear:
            start, end, _ = marks[[m[2] for m in marks].index(name)]
            t_final = max(f[0] for f in found)  # a wav with an internal pause can yield several finals
            latency = t_final - end
            print(f"  ok   {name}: final {latency:+.2f}s after the speech ended -> {found[-1][3]!r}")
        else:
            foreign = "".join(f[3] for f in collector.finals).lower()
            if needle[:12] in foreign:
                ok = False
                print(f"  FAIL {name}: text leaked although {lang} is not active")
            else:
                print(f"  ok   {name}: correctly filtered out ({lang} not active)")
    # sanity: unfiltered words of other languages must not appear
    if active == ["en"]:
        joined = " ".join(f[3] for f in collector.finals)
        for bad in ("Alles", "Ende", "Wurst", "preguntes", "demandez"):
            if bad in joined:
                ok = False
                print(f"  FAIL language filter: {bad!r} leaked: {joined!r}")
    lat = [max(f[0] for f in collector.finals if EXPECTED[name][:18].lower() in f[3].lower())
           - marks[[m[2] for m in marks].index(name)][1]
           for name in expected_names if expected_langs[name] in active
           and any(EXPECTED[name][:18].lower() in f[3].lower() for f in collector.finals)]
    # fr.wav contains an internal pause, so its first final is emitted *before* the wav
    # ends (two lines are produced); only non-negative values describe the endpoint latency.
    lat = [v for v in lat if v > -0.5]
    if lat:
        print(f"\n[pipeline] final latency after speech end: avg {sum(lat)/len(lat):.2f}s, max {max(lat):.2f}s "
              f"(includes the {params.min_silence_s:.2f}s silence endpoint)")
    stats = asr.stats
    if stats["decodes"]:
        print(f"[pipeline] decodes={stats['decodes']} ({stats['final_decodes']} final, {stats['partial_decodes']} partial) "
              f"avg decode {stats['decode_ms']/stats['decodes']:.0f} ms")
    print("[pipeline] RESULT:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


def build_clip(samples_dir: Path, names: list[str], gap: float = 0.9) -> np.ndarray:
    parts = [np.zeros(int(0.5 * 16000), dtype=np.float32)]
    for name in names:
        wav = load_wav_16k(samples_dir / name)
        fade = int(0.02 * 16000)
        wav = wav.copy()
        wav[:fade] *= np.linspace(0, 1, fade)
        wav[-fade:] *= np.linspace(1, 0, fade)
        parts.extend([wav, np.zeros(int(gap * 16000), dtype=np.float32)])
    return np.concatenate(parts)


def stage_app(languages: str = "en,de", debug: bool = False, wavs: str = "en.wav", volume: float = 0.5) -> int:
    """Start the real app offscreen, play speech to the speakers, check captions."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication

    from live_transcriber.app import TranscriberApp
    from live_transcriber.config import Config

    files = paths.find_models()
    if files is None:
        print("Models not found - run: python scripts/download_models.py")
        return 1
    cfg_dir = tempfile.mkdtemp(prefix="lat-selftest-")
    cfg = Config(cfg_dir)
    cfg.load()
    cfg.save({
        "active-languages": languages,
        "system-audio-enabled": "true",
        "system-audio-device": "default",
        "mic-enabled": "false",
        "save-transcript": "true",
        "transcript-dir": os.path.join(cfg_dir, "transcripts"),
    })
    qapp = QApplication.instance() or QApplication(["selftest"])
    qapp.setQuitOnLastWindowClosed(False)
    app = TranscriberApp(qapp, cfg, debug=debug)
    app.start()
    print("[app] started; status:", app._status_text())

    audio = build_clip(files.model_dir / "test_wavs", [w.strip() for w in wavs.split(",") if w.strip()])
    audio = (audio * float(volume)).astype(np.float32)
    lines: list[str] = []

    def on_changed():
        vis = app.model.visible(10)
        lines[:] = [f"{l.label}: {l.text}{'' if l.final else '  [live]'}" for l in vis]

    app.model.changed.connect(on_changed)

    import sounddevice as sd

    def play():
        print("[app] playing test audio to the default output ...")
        sd.play(audio, samplerate=16000)

    def finish():
        try:
            sd.stop()
        except Exception:
            pass
        print("[app] asr state:", app._asr_state, "| source state:", app._source_state)
        print("[app] caption lines:")
        for line in lines:
            print("   ", line)
        all_final = " ".join(l.text for l in app.model._lines if l.final).lower()
        log_text = app.logger.path.read_text(encoding="utf-8").lower() if app.logger.path else ""
        print("[app] transcript log:", app.logger.path)
        for row in log_text.splitlines()[:8]:
            print("    ", row)
        ok = "ask not what your country" in all_final and "ask not what your country" in log_text
        print("[app] RESULT:", "PASS" if ok else "FAIL")
        app.quit()
        QTimer.singleShot(200, qapp.quit)

    QTimer.singleShot(1800, play)
    QTimer.singleShot(int((len(audio) / 16000 + 4.5) * 1000), finish)
    QTimer.singleShot(int((len(audio) / 16000 + 20) * 1000), lambda: (print("[app] TIMEOUT"), qapp.quit()))
    return int(qapp.exec())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("pipeline", "app", "all"), default="all")
    ap.add_argument("--languages", default="en,de,es,fr")
    ap.add_argument("--app-languages", default="en,de")
    ap.add_argument("--app-wavs", default="en.wav", help="comma separated test wavs played in the app stage")
    ap.add_argument("--volume", type=float, default=0.5)
    ap.add_argument("--fast", action="store_true", help="feed pipeline audio as fast as possible")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    if args.stage == "all":
        # separate processes: the pipeline stage needs a QCoreApplication while
        # the app stage needs a QApplication (and the offscreen platform)
        import subprocess

        rc = 0
        for stage in ("pipeline", "app"):
            cmd = [sys.executable, str(Path(__file__).resolve()), "--stage", stage,
                   "--languages", args.languages, "--app-languages", args.app_languages,
                   "--app-wavs", args.app_wavs, "--volume", str(args.volume)]
            if args.fast:
                cmd.append("--fast")
            if args.debug:
                cmd.append("--debug")
            print(f"\n===== selftest stage: {stage} =====", flush=True)
            rc |= subprocess.call(cmd)
        return rc
    if args.stage == "pipeline":
        return stage_pipeline(args.languages, realtime=not args.fast, debug=args.debug)
    if args.fast:
        return 0
    return stage_app(args.app_languages, debug=args.debug, wavs=args.app_wavs, volume=args.volume)


if __name__ == "__main__":
    raise SystemExit(main())
