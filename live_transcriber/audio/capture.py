from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time
from typing import Callable

import numpy as np

from .resample import TARGET_RATE, StreamResampler, downmix_mono

log = logging.getLogger(__name__)

Sink = Callable[[np.ndarray], None]
ErrorCb = Callable[[str], None]

TARGET = TARGET_RATE


class CaptureSource:

    kind = "generic"

    def __init__(self, device_id: str, sink: Sink, on_error: ErrorCb):
        self.device_id = (device_id or "default").strip() or "default"
        self._sink = sink
        self._on_error = on_error
        self._stop_evt = threading.Event()
        self._started = False
        self._error_reported = threading.Event()
        self.description = ""

    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def _emit(self, samples: np.ndarray) -> None:
        if samples is None or len(samples) == 0:
            return
        try:
            self._sink(np.ascontiguousarray(samples, dtype=np.float32))
        except Exception:
            log.exception("audio sink failed")

    def _fail(self, message: str) -> None:
        if self._error_reported.is_set() or self._stop_evt.is_set():
            return
        self._error_reported.set()
        log.warning("%s capture error: %s", self.kind, message)
        try:
            self._on_error(message)
        except Exception:
            log.exception("on_error callback failed")

_pa_instance = None
_pa_lock = threading.Lock()


def get_pyaudio():
    global _pa_instance
    with _pa_lock:
        if _pa_instance is None:
            import pyaudiowpatch

            _pa_instance = pyaudiowpatch.PyAudio()
        return _pa_instance


class WindowsLoopbackSource(CaptureSource):
    kind = "system"

    def __init__(self, device_id: str, sink: Sink, on_error: ErrorCb):
        super().__init__(device_id, sink, on_error)
        self._stream = None
        self._reader: threading.Thread | None = None
        self._filler: threading.Thread | None = None
        self._last_data = 0.0
        self._rate = 0
        self._channels = 0

    def _resolve_device(self):

        p = get_pyaudio()
        if self.device_id in ("default", ""):
            try:
                return p.get_default_wasapi_loopback()
            except Exception as exc:
                raise RuntimeError(f"No default playback device for loopback capture: {exc}") from exc
        try:
            idx = int(self.device_id)
        except ValueError as exc:
            raise RuntimeError(f"Invalid loopback device id: {self.device_id!r}") from exc
        try:
            info = p.get_device_info_by_index(idx)
        except Exception as exc:
            raise RuntimeError(f"Loopback device {idx} is no longer available: {exc}") from exc
        if not info.get("isLoopbackDevice", False):
            name = info.get("name", "")
            for cand in p.get_loopback_device_info_generator():
                if name and name in cand["name"]:
                    return cand
            raise RuntimeError(f"Device {idx} ({name}) is not a loopback device")
        return info

    def start(self) -> None:
        import pyaudiowpatch as pa

        dev = self._resolve_device()
        idx = int(dev["index"])
        self._rate = int(round(float(dev["defaultSampleRate"])))
        self._channels = max(1, int(dev["maxInputChannels"]))
        self.description = f"{dev['name']} ({self._rate} Hz)"
        frames_per_buffer = max(256, int(self._rate * 0.04))
        try:
            self._stream = get_pyaudio().open(
                format=pa.paFloat32,
                channels=self._channels,
                rate=self._rate,
                input=True,
                input_device_index=idx,
                frames_per_buffer=frames_per_buffer,
            )
        except Exception as exc:
            raise RuntimeError(
                f"Could not open loopback device '{dev['name']}' ({self._rate} Hz, {self._channels} ch): {exc}"
            ) from exc
        self._frames_per_buffer = frames_per_buffer
        self._resampler = StreamResampler(self._rate, TARGET)
        self._stop_evt.clear()
        self._last_data = time.monotonic()
        self._started = True
        self._reader = threading.Thread(target=self._read_loop, name="wasapi-loopback-reader", daemon=True)
        self._filler = threading.Thread(target=self._fill_loop, name="wasapi-loopback-filler", daemon=True)
        self._reader.start()
        self._filler.start()

    def _read_loop(self) -> None:
        stream = self._stream
        ch = self._channels
        max_frames = max(self._frames_per_buffer * 4, int(self._rate * 0.2))
        while not self._stop_evt.is_set():
            try:
                avail = int(stream.get_read_available())
                if avail <= 0:
                    self._stop_evt.wait(0.008)
                    continue
                data = stream.read(min(avail, max_frames), exception_on_overflow=False)
            except Exception as exc:
                if not self._stop_evt.is_set():
                    self._fail(f"Loopback read failed: {exc}")
                break
            if not data:
                continue
            arr = np.frombuffer(data, dtype=np.float32)
            mono = downmix_mono(arr, ch)
            if mono.size == 0:
                continue
            y = self._resampler.process(mono)
            if y.size:
                self._last_data = time.monotonic()
                self._emit(y)

    def _fill_loop(self) -> None:
        while not self._stop_evt.wait(0.05):
            gap = time.monotonic() - self._last_data
            if gap > 0.12:
                n = int(min(gap, 0.3) * TARGET)
                if n > 0:
                    self._last_data += n / TARGET
                    self._emit(np.zeros(n, dtype=np.float32))
                else:
                    self._last_data = time.monotonic()

    def stop(self) -> None:
        self._stop_evt.set()
        self._started = False
        if self._reader is not None:
            self._reader.join(timeout=1.5)
            self._reader = None
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                if hasattr(stream, "stop_stream"):
                    stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if self._filler is not None:
            self._filler.join(timeout=1.0)
            self._filler = None

class ParecLoopbackSource(CaptureSource):
    kind = "system"

    def __init__(self, device_id: str, sink: Sink, on_error: ErrorCb):
        super().__init__(device_id, sink, on_error)
        self._proc: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None

    def start(self) -> None:
        parec = shutil.which("parec")
        if not parec:
            raise RuntimeError("'parec' not found. Install pulseaudio-utils (works with PipeWire's pulse server).")
        dev = "@DEFAULT_MONITOR@" if self.device_id in ("default", "") else self.device_id
        self.description = dev
        cmd = [
            parec,
            f"--device={dev}",
            "--format=float32le",
            f"--rate={TARGET}",
            "--channels=1",
            "--raw",
            "--latency-msec=20",
        ]
        try:
            self._proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, bufsize=0
            )
        except OSError as exc:
            raise RuntimeError(f"Could not start parec: {exc}") from exc
        self._stop_evt.clear()
        self._started = True
        self._reader = threading.Thread(target=self._read_loop, name="parec-reader", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        remainder = b""
        chunk_bytes = 4096 - (4096 % 4)
        while not self._stop_evt.is_set():
            try:
                data = proc.stdout.read(chunk_bytes)
            except Exception as exc:
                if not self._stop_evt.is_set():
                    self._fail(f"parec read failed: {exc}")
                break
            if not data:
                if not self._stop_evt.is_set():
                    err = ""
                    try:
                        if proc.stderr is not None:
                            err = proc.stderr.read().decode("utf-8", "replace").strip()
                    except Exception:
                        pass
                    self._fail(f"parec stopped unexpectedly{': ' + err.splitlines()[-1] if err else ''}")
                break
            buf = remainder + data
            usable = len(buf) - (len(buf) % 4)
            remainder = buf[usable:]
            if usable:
                self._emit(np.frombuffer(buf[:usable], dtype=np.float32).copy())

    def stop(self) -> None:
        self._stop_evt.set()
        self._started = False
        proc, self._proc = self._proc, None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if self._reader is not None:
            self._reader.join(timeout=1.0)
            self._reader = None

class SoundDeviceMicSource(CaptureSource):
    kind = "mic"

    def __init__(self, device_id: str, sink: Sink, on_error: ErrorCb):
        super().__init__(device_id, sink, on_error)
        self._stream = None
        self._resampler: StreamResampler | None = None
        self._channels = 1

    def _resolve_device(self):
        import sounddevice as sd

        if self.device_id in ("default", ""):
            return None
        try:
            idx = int(self.device_id)
        except ValueError as exc:
            raise RuntimeError(f"Invalid microphone device id: {self.device_id!r}") from exc
        try:
            info = sd.query_devices(idx)
        except Exception as exc:
            raise RuntimeError(f"Microphone device {idx} is not available: {exc}") from exc
        if int(info.get("max_input_channels", 0)) <= 0:
            raise RuntimeError(f"Device {idx} ({info.get('name')}) has no input channels")
        return idx

    def start(self) -> None:
        import sounddevice as sd

        device = self._resolve_device()
        try:
            info = sd.query_devices(device, "input") if device is None else sd.query_devices(device)
        except Exception as exc:
            raise RuntimeError(f"No microphone available: {exc}") from exc
        default_rate = int(round(float(info.get("default_samplerate", TARGET_RATE))))
        self.description = f"{info.get('name', 'microphone')}"

        last_exc: Exception | None = None
        for rate in (TARGET, default_rate, 48000, 44100):
            if rate <= 0:
                continue
            resampler = None if rate == TARGET else StreamResampler(rate, TARGET)
            try:
                stream = sd.InputStream(
                    device=device,
                    channels=1,
                    samplerate=rate,
                    dtype="float32",
                    blocksize=max(160, int(rate * 0.03)),
                    callback=self._make_callback(resampler, rate),
                    latency="low",
                )
                self._stream = stream
                self._resampler = resampler
                self._rate = rate
                self._stop_evt.clear()
                self._started = True
                stream.start()
                return
            except Exception as exc:
                last_exc = exc
                try:
                    stream.close()
                except Exception:
                    pass
        raise RuntimeError(f"Could not open microphone '{info.get('name')}': {last_exc}")

    def _make_callback(self, resampler: StreamResampler | None, rate: int):
        def callback(indata, frames, time_info, status):
            try:
                if indata is None or frames == 0:
                    return
                x = np.asarray(indata[:, 0], dtype=np.float32)
                y = resampler.process(x) if resampler is not None else x
                if y.size:
                    self._emit(y.copy())
            except Exception as exc:
                self._fail(f"Microphone callback error: {exc}")

        return callback

    def stop(self) -> None:
        self._stop_evt.set()
        self._started = False
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass


def create_capture_source(kind: str, device_id: str, sink: Sink, on_error: ErrorCb) -> CaptureSource:
    import sys

    if kind == "system":
        if sys.platform == "win32":
            return WindowsLoopbackSource(device_id, sink, on_error)
        if sys.platform.startswith("linux"):
            return ParecLoopbackSource(device_id, sink, on_error)
        raise RuntimeError(f"System audio capture is not supported on {sys.platform}")
    if kind == "mic":
        return SoundDeviceMicSource(device_id, sink, on_error)
    raise ValueError(f"Unknown capture kind: {kind}")
