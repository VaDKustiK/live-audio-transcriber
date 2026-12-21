from __future__ import annotations

from dataclasses import dataclass

import numpy as np

SAMPLE_RATE = 16000
WINDOW = 512  # Silero VAD v4 window at 16 kHz (32 ms)
WINDOW_S = WINDOW / SAMPLE_RATE


@dataclass
class SegmenterParams:
    start_threshold: float = 0.5
    stop_threshold: float = 0.35
    min_speech_s: float = 0.2
    min_silence_s: float = 0.3
    max_segment_s: float = 6.0
    partial_interval_s: float = 0.3
    pre_roll_s: float = 0.2
    min_partial_s: float = 0.35
    tail_keep_s: float = 0.08
    lookback_s: float = 1.2
    carry_over_s: float = 0.24
    partial_hold_s: float = 0.12  # stop sending partials once this much silence accumulated


@dataclass
class SegmentEvent:
    kind: str  # "partial" | "final"
    seq: int
    samples: np.ndarray
    reason: str = ""  # finals: "silence" | "max_length" | "flush"


class SpeechSegmenter:
    def __init__(self, params: SegmenterParams | None = None, seq_start: int = 0):
        self.params = params or SegmenterParams()
        self._seq = int(seq_start)
        self._active = False
        self._chunks: list[np.ndarray] = []
        self._length = 0
        self._silence_run = 0
        self._since_partial = 0
        self._frames: list[tuple[int, float]] = []
        self._idle_tail = np.zeros(0, dtype=np.float32)

    # helpers
    def _thresholds(self) -> tuple[float, float]:
        p = self.params
        start = float(np.clip(p.start_threshold, 0.05, 0.95))
        stop = float(np.clip(p.stop_threshold, 0.05, start - 0.01)) if start > 0.06 else 0.05
        return start, stop

    def _audio(self) -> np.ndarray:
        if not self._chunks:
            return np.zeros(0, dtype=np.float32)
        if len(self._chunks) == 1:
            return self._chunks[0]
        return np.concatenate(self._chunks)

    def _set_audio(self, samples: np.ndarray) -> None:
        self._chunks = [samples] if len(samples) else []
        self._length = len(samples)

    def _reset(self) -> None:
        self._active = False
        self._chunks = []
        self._length = 0
        self._silence_run = 0
        self._since_partial = 0
        self._frames = []

    def _max_len(self) -> int:
        return int(self.params.max_segment_s * SAMPLE_RATE)

    def _min_silence(self) -> int:
        return max(WINDOW, int(self.params.min_silence_s * SAMPLE_RATE))

    def _min_speech(self) -> int:
        return int(self.params.min_speech_s * SAMPLE_RATE)

    # public API
    def push(self, window: np.ndarray, prob: float) -> list[SegmentEvent]:
        p = self.params
        window = np.asarray(window, dtype=np.float32).reshape(-1)
        if window.size == 0:
            return []
        start_th, stop_th = self._thresholds()
        events: list[SegmentEvent] = []

        if not self._active:
            pre_roll_n = int(p.pre_roll_s * SAMPLE_RATE)
            if prob < start_th:
                if pre_roll_n > 0:
                    self._idle_tail = np.concatenate((self._idle_tail, window))[-pre_roll_n:]
                else:
                    self._idle_tail = np.zeros(0, dtype=np.float32)
                return events
            self._seq += 1
            self._active = True
            self._chunks = [self._idle_tail, window] if self._idle_tail.size else [window]
            self._length = int(sum(len(c) for c in self._chunks))
            self._idle_tail = np.zeros(0, dtype=np.float32)
            self._silence_run = 0
            self._since_partial = 0
            self._frames = [(self._length, prob)]
        else:
            self._chunks.append(window)
            self._length += len(window)
            self._frames.append((self._length, prob))
            self._since_partial += len(window)
            if prob < stop_th:
                self._silence_run += len(window)
            else:
                self._silence_run = 0

        if self._silence_run >= self._min_silence():
            speech_end = self._length - self._silence_run
            if speech_end >= self._min_speech():
                cut = min(self._length, speech_end + int(p.tail_keep_s * SAMPLE_RATE))
                audio = self._audio()
                events.append(SegmentEvent("final", self._seq, audio[:cut].copy(), "silence"))
                tail_src = audio[cut:]
                pre_roll_n = int(p.pre_roll_s * SAMPLE_RATE)
                self._idle_tail = tail_src[-pre_roll_n:].copy() if pre_roll_n > 0 and tail_src.size else np.zeros(0, dtype=np.float32)
            else:
                self._idle_tail = self._audio()[-max(1, int(p.pre_roll_s * SAMPLE_RATE)):].copy()
            self._reset()
            return events

        if self._length >= self._max_len():
            cut = self._find_split_point()
            audio = self._audio()
            if cut < int(p.min_speech_s * SAMPLE_RATE):
                cut = min(self._length, max(cut, self._length - int(p.carry_over_s * SAMPLE_RATE)))
            events.append(SegmentEvent("final", self._seq, audio[:cut].copy(), "max_length"))
            rest = audio[cut:].copy()
            remainder_frames = [(off - cut, pr) for off, pr in self._frames if off > cut]
            old_speech_end = self._length - self._silence_run
            new_silence = max(0, self._length - max(old_speech_end, cut))
            self._seq += 1
            self._chunks = [rest] if rest.size else []
            self._length = len(rest)
            self._frames = remainder_frames
            self._silence_run = min(new_silence, self._length)
            self._since_partial = 0
            if self._length == 0:
                self._reset()
                return events
        else:
            if (
                self._since_partial >= int(p.partial_interval_s * SAMPLE_RATE)
                and self._length >= int(p.min_partial_s * SAMPLE_RATE)
                and self._silence_run < int(p.partial_hold_s * SAMPLE_RATE)
            ):
                events.append(SegmentEvent("partial", self._seq, self._audio().copy(), "interval"))
                self._since_partial = 0
        return events

    def flush(self) -> list[SegmentEvent]:
        events: list[SegmentEvent] = []
        if self._active and self._length > 0:
            speech_len = self._length - self._silence_run
            if speech_len >= self._min_speech():
                events.append(SegmentEvent("final", self._seq, self._audio().copy(), "flush"))
            self._reset()
        return events

    # internals
    def _find_split_point(self) -> int:
        p = self.params
        lookback = int(p.lookback_s * SAMPLE_RATE)
        _, stop_th = self._thresholds()
        best = None
        for off, prob in reversed(self._frames):
            if self._length - off > lookback:
                break
            if prob < stop_th and off > 0:
                best = off
                break
        if best is not None:
            return best
        carry = int(p.carry_over_s * SAMPLE_RATE)
        return max(0, self._length - carry)
