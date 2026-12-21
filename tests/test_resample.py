import numpy as np
import pytest

from live_transcriber.audio.resample import StreamResampler, downmix_mono


def sine(freq: float, rate: int, seconds: float, amp: float = 0.5) -> np.ndarray:
    t = np.arange(int(rate * seconds), dtype=np.float64) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def est_freq(x: np.ndarray, rate: int) -> float:
    # zero-crossing estimate (robust for a pure sine)
    x = x - np.mean(x)
    crossings = np.where(np.diff(np.signbit(x)))[0]
    if len(crossings) < 3:
        return 0.0
    periods = (crossings[-1] - crossings[0]) / (len(crossings) - 1) * 2
    return rate / periods


@pytest.mark.parametrize("in_rate", [48000, 44100, 32000, 24000])
@pytest.mark.parametrize("chunk", [512, 1000, 4096])
def test_stream_resampler_soxr_length_and_frequency(in_rate, chunk):
    rs = StreamResampler(in_rate, 16000)
    x = sine(440.0, in_rate, 2.0)
    out = []
    for i in range(0, len(x), chunk):
        out.append(rs.process(x[i : i + chunk]))
    out.append(rs.flush())
    y = np.concatenate(out)
    assert abs(len(y) - 32000) <= 200
    assert abs(est_freq(y[2000:-2000], 16000) - 440.0) < 5.0
    rms = float(np.sqrt(np.mean(y[2000:-2000] ** 2)))
    assert abs(rms - 0.5 / np.sqrt(2)) < 0.02


def test_bypass_when_same_rate():
    rs = StreamResampler(16000, 16000)
    x = np.arange(100, dtype=np.float32)
    assert rs.process(x) is x or np.array_equal(rs.process(x), x)


def test_fallback_resampler_matches_length_and_frequency():
    rs = StreamResampler(48000, 16000)
    rs._rs = None  # force the dependency-free fallback
    x = sine(440.0, 48000, 2.0)
    out = [rs.process(x[i : i + 700]) for i in range(0, len(x), 700)]
    y = np.concatenate(out)
    assert abs(len(y) - 32000) <= 60
    assert abs(est_freq(y[4000:-4000], 16000) - 440.0) < 5.0


def test_fallback_handles_tiny_chunks():
    rs = StreamResampler(44100, 16000)
    rs._rs = None
    x = sine(300.0, 44100, 1.0)
    y = np.concatenate([rs.process(x[i : i + 7]) for i in range(0, len(x), 7)])
    assert abs(len(y) - 16000) <= 20


def test_downmix_mono():
    stereo = np.array([[1.0, 0.0], [0.5, 0.5], [-1.0, 1.0]], dtype=np.float32).reshape(-1)
    mono = downmix_mono(stereo, 2)
    assert np.allclose(mono, [0.5, 0.5, 0.0])
    assert downmix_mono(np.arange(6, dtype=np.float32).reshape(-1), 1).shape == (6,)
    assert downmix_mono(np.zeros(3, dtype=np.float32), 2).size == 1  # trailing partial frame ignored
