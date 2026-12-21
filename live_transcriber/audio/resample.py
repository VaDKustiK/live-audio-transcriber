from __future__ import annotations

import numpy as np

TARGET_RATE = 16000


def downmix_mono(interleaved: np.ndarray, channels: int) -> np.ndarray:
    if channels <= 1:
        return np.ascontiguousarray(interleaved, dtype=np.float32).reshape(-1)
    usable = (len(interleaved) // channels) * channels
    if usable == 0:
        return np.zeros(0, dtype=np.float32)
    frames = np.asarray(interleaved[:usable], dtype=np.float32).reshape(-1, channels)
    return np.ascontiguousarray(frames.mean(axis=1, dtype=np.float32))


class StreamResampler:

    def __init__(self, in_rate: int, out_rate: int = TARGET_RATE):
        self.in_rate = int(in_rate)
        self.out_rate = int(out_rate)
        self._bypass = self.in_rate == self.out_rate
        self._rs = None
        if not self._bypass:
            try:
                import soxr

                self._rs = soxr.ResampleStream(self.in_rate, self.out_rate, 1, dtype="float32", quality="HQ")
            except Exception:
                self._rs = None
        # fallback state
        self._step = self.in_rate / float(self.out_rate) if not self._bypass else 1.0
        self._tail = np.zeros(1, dtype=np.float32)  # last sample of previous chunk (global index abs_end - 1)
        self._abs_end = 0  # number of input samples received so far
        self._next_pos = 0.0  # global fractional input position of the next output sample
        self._box_kernel = max(1, int(round(self._step))) if self._step > 1.5 else 1
        self._box_tail = np.zeros(max(0, self._box_kernel - 1), dtype=np.float64)

    def process(self, samples: np.ndarray) -> np.ndarray:
        x = np.ascontiguousarray(samples, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return x
        if self._bypass:
            return x
        if self._rs is not None:
            y = self._rs.resample_chunk(x, last=False)
            return np.asarray(y, dtype=np.float32).reshape(-1)
        return self._process_fallback(x)

    def flush(self) -> np.ndarray:
        if self._bypass:
            return np.zeros(0, dtype=np.float32)
        if self._rs is not None:
            try:
                y = self._rs.resample_chunk(np.zeros(0, dtype=np.float32), last=True)
                return np.asarray(y, dtype=np.float32).reshape(-1)
            except Exception:
                return np.zeros(0, dtype=np.float32)
        return np.zeros(0, dtype=np.float32)

    def _process_fallback(self, x: np.ndarray) -> np.ndarray:
        data = x
        kernel = self._box_kernel
        if kernel > 1:
            ext = np.concatenate((self._box_tail, x.astype(np.float64)))
            self._box_tail = ext[-(kernel - 1):].copy()
            c = np.cumsum(np.concatenate(([0.0], ext)))
            data = ((c[kernel:kernel + len(x)] - c[:len(x)]) / kernel).astype(np.float32)
        buf = np.concatenate((self._tail, data))
        buf_start = self._abs_end - 1
        self._abs_end += len(data)
        last_valid_p = self._abs_end - 2
        if last_valid_p < self._next_pos:
            self._tail = buf[-1:]
            return np.zeros(0, dtype=np.float32)
        n_out = int(np.floor((last_valid_p - self._next_pos) / self._step)) + 1
        positions = self._next_pos + self._step * np.arange(n_out, dtype=np.float64)
        floor = np.floor(positions)
        frac = (positions - floor).astype(np.float32)
        idx = np.clip((floor - buf_start).astype(np.int64), 0, len(buf) - 2)
        y = buf[idx] * (1.0 - frac) + buf[idx + 1] * frac
        self._next_pos += n_out * self._step
        self._tail = buf[-1:]
        return y.astype(np.float32)
