from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np

from .segmenter import WINDOW, SegmenterParams, SpeechSegmenter
from .vad import SileroVad

log = logging.getLogger(__name__)


def segmenter_params_from_config(cfg) -> SegmenterParams:
    threshold = cfg.get_float("vad-threshold")
    return SegmenterParams(
        start_threshold=threshold,
        stop_threshold=max(0.1, threshold - 0.15),
        min_silence_s=cfg.get_int("silence-ms") / 1000.0,
        partial_interval_s=cfg.get_int("partial-interval-ms") / 1000.0,
        max_segment_s=cfg.get_float("max-segment-seconds"),
    )


class StreamProcessor(threading.Thread):
    def __init__(self, source_id: str, vad_model_path: str, asr_service, params: SegmenterParams, debug: bool = False, seq_start: int = 0):
        super().__init__(name=f"stream-{source_id}", daemon=True)
        self.source_id = source_id
        self.vad_model_path = str(vad_model_path)
        self.asr = asr_service
        self._params = params
        self._params_lock = threading.Lock()
        self._seq_start = int(seq_start)
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=300)
        self._stop_evt = threading.Event()
        self._pending = np.zeros(0, dtype=np.float32)
        self._debug = debug
        self.error: str = ""
        self.stats = {"chunks": 0, "dropped": 0, "seconds": 0.0}
        self._last_log = 0.0

    # producer side
    def submit(self, chunk: np.ndarray) -> None:
        try:
            self._queue.put_nowait(chunk)
        except queue.Full:
            try:
                self._queue.get_nowait()
                self._queue.put_nowait(chunk)
            except Exception:
                pass
            self.stats["dropped"] += 1

    def update_params(self, params: SegmenterParams) -> None:
        with self._params_lock:
            self._params = params

    def stop(self) -> None:
        self._stop_evt.set()

    # consumer side
    def run(self) -> None:
        try:
            vad = SileroVad(self.vad_model_path, threads=1)
        except Exception as exc:
            self.error = f"VAD model failed to load: {exc}"
            log.exception(self.error)
            return
        with self._params_lock:
            segmenter = SpeechSegmenter(self._params, seq_start=self._seq_start)
        last_params = self._params
        while not self._stop_evt.is_set():
            try:
                chunk = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if chunk is None or len(chunk) == 0:
                continue
            self.stats["chunks"] += 1
            self.stats["seconds"] += len(chunk) / 16000.0
            with self._params_lock:
                params = self._params
            if params != last_params:
                segmenter.params = params
                last_params = params
            self._pending = np.concatenate((self._pending, chunk)) if self._pending.size else chunk
            pos = 0
            total = len(self._pending)
            while total - pos >= WINDOW:
                window = self._pending[pos : pos + WINDOW]
                pos += WINDOW
                try:
                    prob = vad.prob(window)
                except Exception as exc:
                    self.error = f"VAD inference failed: {exc}"
                    log.exception(self.error)
                    return
                for ev in segmenter.push(window, prob):
                    if ev.kind == "partial":
                        self.asr.submit_partial(self.source_id, ev.seq, ev.samples)
                    else:
                        self.asr.submit_final(self.source_id, ev.seq, ev.samples)
            self._pending = self._pending[pos:].copy() if pos < total else np.zeros(0, dtype=np.float32)
            self._debug_log()
        for ev in segmenter.flush():
            self.asr.submit_final(self.source_id, ev.seq, ev.samples)

    def _debug_log(self) -> None:
        if not self._debug:
            return
        now = time.monotonic()
        if now - self._last_log > 10.0:
            self._last_log = now
            log.debug("stream %s: chunks=%d dropped=%d audio=%.1fs", self.source_id, self.stats["chunks"], self.stats["dropped"], self.stats["seconds"])
