import numpy as np
import pytest

from live_transcriber.asr.segmenter import SAMPLE_RATE, WINDOW, SegmenterParams, SpeechSegmenter

FRAME_S = WINDOW / SAMPLE_RATE  # 0.032 s


def feed(seg: SpeechSegmenter, seconds: float, prob: float, value: float | None = None):
    """Push *seconds* worth of 512-sample windows with VAD probability *prob*.
    Every sample carries *value* (default: the window index) so tests can see
    exactly which audio ended up in an event."""
    events = []
    n = int(round(seconds / FRAME_S))
    for i in range(n):
        w = np.full(WINDOW, float(i) if value is None else value, dtype=np.float32)
        events.extend(seg.push(w, prob))
    return events


def finals(events):
    return [e for e in events if e.kind == "final"]


def partials(events):
    return [e for e in events if e.kind == "partial"]


def test_silence_produces_nothing():
    seg = SpeechSegmenter()
    assert feed(seg, 2.0, 0.01) == []
    assert seg.flush() == []


def test_partials_then_silence_final():
    seg = SpeechSegmenter(SegmenterParams())
    ev = feed(seg, 1.0, 0.9)
    ps = partials(ev)
    assert 2 <= len(ps) <= 3                     # refreshed about every 300 ms
    assert all(e.seq == 1 for e in ps)
    assert finals(ev) == []

    ev2 = feed(seg, 0.5, 0.02)
    fs = finals(ev2)
    assert len(fs) == 1
    f = fs[0]
    assert f.reason == "silence" and f.seq == 1
    dur = len(f.samples) / SAMPLE_RATE
    assert 1.0 <= dur <= 1.2                     # speech + tail_keep, trailing silence trimmed
    # the kept tail comes from the short silence window (values 0..15), not from the speech (up to 30)
    assert float(np.mean(f.samples[-int(0.05 * SAMPLE_RATE):])) < 3.0
    # the speech windows (values 0..30) are all still there
    assert float(np.max(f.samples)) == pytest.approx(30.0)


def test_partial_payload_is_window_aligned():
    seg = SpeechSegmenter()
    ev = feed(seg, 0.8, 0.9)
    ps = partials(ev)
    assert ps
    assert all(len(p.samples) % WINDOW == 0 for p in ps)
    assert len(ps[-1].samples) < 0.8 * SAMPLE_RATE  # still shorter than the utterance


def test_short_blip_is_dropped():
    seg = SpeechSegmenter(SegmenterParams(min_speech_s=0.2))
    feed(seg, 0.1, 0.9)
    ev = feed(seg, 0.5, 0.01)
    assert finals(ev) == []
    assert seg.flush() == []


def test_pre_roll_included():
    seg = SpeechSegmenter(SegmenterParams(pre_roll_s=0.2, tail_keep_s=0.0))
    feed(seg, 1.0, 0.01, value=0.0)   # idle audio (zeros)
    feed(seg, 0.6, 0.9, value=1.0)    # speech (ones)
    ev = feed(seg, 0.5, 0.01, value=0.0)
    fs = finals(ev)
    assert len(fs) == 1
    audio = fs[0].samples
    assert len(audio) / SAMPLE_RATE == pytest.approx(0.8, abs=0.07)
    assert float(np.mean(audio[: int(0.15 * SAMPLE_RATE)])) == 0.0
    assert float(np.mean(audio[int(0.25 * SAMPLE_RATE): int(0.7 * SAMPLE_RATE)])) == 1.0


def test_second_segment_gets_new_seq():
    seg = SpeechSegmenter()
    feed(seg, 0.5, 0.9)
    feed(seg, 0.4, 0.01)
    ev = feed(seg, 0.5, 0.9)
    assert ev and all(e.seq == 2 for e in ev)
    feed(seg, 0.4, 0.01)
    assert seg.flush() == []  # nothing open


def test_max_segment_splits_at_low_probability_frame():
    params = SegmenterParams(max_segment_s=2.0, min_silence_s=0.3, partial_interval_s=0.5, lookback_s=1.0)
    seg = SpeechSegmenter(params)
    ev = feed(seg, 1.0, 0.9)                    # 31 windows = 0.992 s of speech
    assert finals(ev) == []
    ev = feed(seg, 0.128, 0.2)                  # 4 low-prob windows (a short pause, below min_silence)
    assert finals(ev) == []
    ev = feed(seg, 1.2, 0.9)                    # pushes past 2.0 s -> split at the pause
    fs = finals(ev)
    assert len(fs) == 1
    assert fs[0].reason == "max_length"
    cut_s = len(fs[0].samples) / SAMPLE_RATE
    assert cut_s == pytest.approx(1.12, abs=0.04)   # cut right after the pause
    # the remainder continues as a new segment and finalises on the next silence
    fs2 = finals(feed(seg, 0.5, 0.01))
    assert len(fs2) == 1
    assert fs2[0].seq == fs[0].seq + 1
    assert fs2[0].reason == "silence"


def feed_windows(seg: SpeechSegmenter, n: int, prob: float, value: float | None = None):
    events = []
    for i in range(n):
        w = np.full(WINDOW, float(i) if value is None else value, dtype=np.float32)
        events.extend(seg.push(w, prob))
    return events


def test_max_segment_hard_cap_without_pause():
    params = SegmenterParams(max_segment_s=2.0, carry_over_s=0.24, lookback_s=1.0)
    seg = SpeechSegmenter(params)
    ev = feed_windows(seg, 62, 0.95)   # 1.984 s (below the 2.0 s cap)
    assert finals(ev) == []
    ev = feed_windows(seg, 1, 0.95)    # 63rd window crosses 2.0 s
    fs = finals(ev)
    assert len(fs) == 1 and fs[0].reason == "max_length"
    assert len(fs[0].samples) == 63 * WINDOW - int(0.24 * SAMPLE_RATE)
    flushed = seg.flush()
    assert len(flushed) == 1 and flushed[0].seq == fs[0].seq + 1
    # no audio lost: cut + carried remainder == everything that was fed
    assert len(fs[0].samples) + len(flushed[0].samples) == 63 * WINDOW


def test_partial_hold_stops_partials_during_pause():
    seg = SpeechSegmenter(SegmenterParams(min_silence_s=0.6, partial_interval_s=0.2, partial_hold_s=0.1))
    feed(seg, 0.6, 0.9)
    ev = feed(seg, 0.3, 0.1)           # silence shorter than min_silence
    assert partials(ev) == []          # no partial decodes once the speaker stopped
    assert finals(ev) == []


def test_flush_returns_open_segment_once():
    seg = SpeechSegmenter()
    feed(seg, 0.6, 0.9)
    out = seg.flush()
    assert len(out) == 1 and out[0].kind == "final" and out[0].reason == "flush"
    assert seg.flush() == []


def test_seq_start_offset():
    seg = SpeechSegmenter(seq_start=500)
    feed(seg, 0.5, 0.9)
    ev = feed(seg, 0.4, 0.01)
    assert [e.seq for e in finals(ev)] == [501]


def test_consecutive_utterances_keep_order_and_audio():
    seg = SpeechSegmenter(SegmenterParams(min_silence_s=0.3, tail_keep_s=0.08))
    feed(seg, 0.6, 0.9)
    ev = feed(seg, 0.4, 0.01)
    ev += feed(seg, 0.6, 0.9)
    ev += feed(seg, 0.4, 0.01)
    fs = finals(ev)
    assert len(fs) == 2
    assert fs[0].seq + 1 == fs[1].seq
    assert all(len(f.samples) >= int(0.6 * SAMPLE_RATE) for f in fs)
