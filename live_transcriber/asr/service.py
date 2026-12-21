from __future__ import annotations

import logging
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np

from .. import languages as langmod
from ..paths import ModelFiles

log = logging.getLogger(__name__)


def _signals_class():
    from PySide6.QtCore import QObject, Signal

    class AsrSignals(QObject):
        partial = Signal(str, int, str)  # source, seq, text
        final = Signal(str, int, str)  # source, seq, text
        state = Signal(str, str)  # "loading" | "ready" | "warning" | "error", detail

    return AsrSignals


@dataclass
class _Job:
    source: str
    seq: int
    samples: np.ndarray
    kind: str  # "final" | "partial"
    enqueued: float


class AsrService:

    def __init__(
        self,
        files: ModelFiles,
        compute_mode: str = "cpu",
        num_threads: int = 4,
        languages=("en",),
        filter_mode: str = "strict",
        debug: bool = False,
    ):
        self.files = files
        self.compute_mode = compute_mode
        self.num_threads = num_threads
        self._langs = langmod.normalize_active(list(languages))
        self._filter_mode = filter_mode
        self._debug = debug
        self.signals = _signals_class()()
        self._cond = threading.Condition()
        self._finals: deque[_Job] = deque()
        self._partials: dict[str, _Job] = {}
        self._final_seq: dict[str, int] = {}
        self._stop = False
        self._ready = False
        self._load_failed = False
        self._engine = None
        self._thread: threading.Thread | None = None
        self.stats = {"decodes": 0, "partial_decodes": 0, "final_decodes": 0, "decode_ms": 0.0, "dropped": 0}
        self.active_provider = "cpu"

    # lifecycle
    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="asr-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    @property
    def is_ready(self) -> bool:
        return self._ready

    # live settings
    def set_languages(self, languages, filter_mode: str | None = None) -> None:
        with self._cond:
            self._langs = langmod.normalize_active(list(languages))
            if filter_mode is not None:
                self._filter_mode = filter_mode

    # job submission
    def submit_partial(self, source: str, seq: int, samples: np.ndarray) -> None:
        if seq < self._final_seq.get(source, 0):
            return
        job = _Job(source, seq, samples, "partial", time.monotonic())
        with self._cond:
            self._partials[source] = job
            self._cond.notify()

    def submit_final(self, source: str, seq: int, samples: np.ndarray) -> None:
        job = _Job(source, seq, samples, "final", time.monotonic())
        with self._cond:
            self._finals.append(job)
            self._final_seq[source] = max(self._final_seq.get(source, 0), seq)
            pending = self._partials.get(source)
            if pending is not None and pending.seq <= seq:
                del self._partials[source]
            self._cond.notify()

    def discard_source(self, source: str) -> None:
        with self._cond:
            self._partials.pop(source, None)
            self._finals = deque(j for j in self._finals if j.source != source)
            self._final_seq[source] = 0

    # worker
    def _load(self):
        from .engine import AsrEngine

        self.signals.state.emit("loading", "Loading speech model (Parakeet TDT 0.6B v3)…")
        engine = None
        provider = self.compute_mode
        try:
            engine = AsrEngine(self.files, provider, self.num_threads, debug=self._debug)
        except Exception as exc:
            # cpu/gpu
            if provider != "cpu":
                log.warning("ASR provider %s failed (%s); falling back to CPU", provider, exc)
                self.signals.state.emit("warning", f"{provider} is not available - using CPU instead.")
                try:
                    engine = AsrEngine(self.files, "cpu", self.num_threads, debug=self._debug)
                    provider = "cpu"
                except Exception as exc2:
                    exc = exc2
            if engine is None:
                log.exception("Failed to load speech model: %s", exc)
                self._load_failed = True
                self.signals.state.emit("error", f"Speech model could not be loaded: {exc}")
                return
        self._engine = engine
        self.active_provider = provider
        try:
            langmod.warm_up()
        except Exception:
            log.exception("language filter warm-up failed")
        self._ready = True
        self.signals.state.emit("ready", f"Model ready ({provider})")

    def _run(self) -> None:
        self._load()
        while True:
            with self._cond:
                while not self._stop and not self._ready and not self._load_failed:
                    self._cond.wait(0.2)
                if self._stop:
                    return
                while not self._stop and self._ready and not self._finals and not self._partials:
                    self._cond.wait(0.2)
                if self._stop:
                    return
                if self._load_failed:
                    self._finals.clear()
                    self._partials.clear()
                    continue
                if self._finals:
                    job = self._finals.popleft()
                    final_seq = self._final_seq.get(job.source, 0)
                else:
                    src = min(self._partials, key=lambda s: self._partials[s].enqueued)
                    job = self._partials.pop(src)
                    final_seq = self._final_seq.get(job.source, 0)
            if job.kind == "partial" and job.seq < final_seq:
                self.stats["dropped"] += 1
                continue

            t0 = time.perf_counter()
            text = ""
            try:
                text = self._engine.decode(job.samples)
            except Exception:
                log.exception("decode failed (source=%s seq=%s)", job.source, job.seq)
            raw_len = len(text)
            with self._cond:
                langs = tuple(self._langs)
                mode = self._filter_mode
            if text and mode != "off":
                try:
                    text = langmod.filter_text(text, langs, mode)
                except Exception:
                    log.exception("language filter failed; passing text through")
            dt = time.perf_counter() - t0
            self.stats["decodes"] += 1
            self.stats["decode_ms"] += dt * 1000.0
            self.stats["final_decodes" if job.kind == "final" else "partial_decodes"] += 1
            if self._debug:
                audio_s = len(job.samples) / 16000.0
                log.debug(
                    "decode %s src=%s seq=%d audio=%.2fs took=%.0fms chars=%d->%d",
                    job.kind, job.source, job.seq, audio_s, dt * 1000, raw_len, len(text),
                )
            if job.kind == "final":
                self.signals.final.emit(job.source, job.seq, text)
            else:
                if text:
                    self.signals.partial.emit(job.source, job.seq, text)
