from __future__ import annotations

import json
import logging
import subprocess
import sys
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AudioDevice:
    id: str
    name: str
    kind: str  # "loopback" | "mic"
    is_default: bool = False
    detail: str = ""


def _clean_loopback_name(name: str) -> str:
    return name.replace(" [Loopback]", "").strip()


def _win_loopback_devices() -> list[AudioDevice]:
    from .capture import get_pyaudio

    p = get_pyaudio()
    out: list[AudioDevice] = []
    default_name = ""
    try:
        default_name = _clean_loopback_name(p.get_default_wasapi_loopback()["name"])
    except Exception as exc:
        log.debug("no default loopback device: %s", exc)
    out.append(
        AudioDevice("default", f"Default playback (WASAPI loopback) - {default_name}" if default_name else "Default playback (WASAPI loopback)", "loopback", True)
    )
    try:
        for d in p.get_loopback_device_info_generator():
            name = _clean_loopback_name(d["name"])
            rate = int(round(float(d.get("defaultSampleRate", 0))))
            out.append(AudioDevice(str(d["index"]), f"{name} ({rate} Hz)", "loopback", False))
    except Exception as exc:
        log.debug("loopback enumeration failed: %s", exc)
    return out


def _sd_mic_devices() -> list[AudioDevice]:
    import sounddevice as sd

    try:
        devices = list(sd.query_devices())
        hostapis = [sd.query_hostapis(i)["name"] for i in range(len(sd.query_hostapis()))]
    except Exception as exc:
        log.warning("microphone enumeration failed: %s", exc)
        return [AudioDevice("default", "Default microphone", "mic", True)]

    def is_loopback(d) -> bool:
        return "[loopback]" in d["name"].lower() or bool(d.get("isLoopbackDevice"))

    default_id = None
    try:
        default_id = sd.default.device[0]
    except Exception:
        pass

    pool = []
    for i, d in enumerate(devices):
        if int(d.get("max_input_channels", 0)) <= 0 or is_loopback(d):
            continue
        api = hostapis[d["hostapi"]] if d["hostapi"] < len(hostapis) else ""
        pool.append((i, d, api))

    if sys.platform == "win32":
        preferred = [p for p in pool if "wasapi" in p[2].lower()]
        if preferred:
            pool = preferred
    else:
        preferred = [p for p in pool if "pulse" in p[2].lower() or "pipewire" in p[2].lower()]
        pool = preferred or [p for p in pool if "monitor" not in p[1]["name"].lower()]

    out: list[AudioDevice] = []
    default_name = ""
    if default_id is not None:
        try:
            default_name = sd.query_devices(int(default_id))["name"]
        except Exception:
            default_name = ""
    out.append(
        AudioDevice("default", f"Default microphone - {default_name}" if default_name else "Default microphone", "mic", True)
    )
    seen_names: set[str] = set()
    for i, d, api in pool:
        name = d["name"].strip()
        key = name.lower()
        if key in seen_names:
            continue
        seen_names.add(key)
        rate = int(round(float(d.get("default_samplerate", 0))))
        out.append(AudioDevice(str(i), f"{name} ({rate} Hz)", "mic", False, detail=api))
    return out


def _pactl_json(args: list[str]):
    r = subprocess.run(["pactl", "--format=json", *args], capture_output=True, text=True, timeout=4)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or f"pactl exited with {r.returncode}")
    return json.loads(r.stdout)


def _linux_loopback_devices() -> list[AudioDevice]:
    out = [AudioDevice("default", "Default output monitor (system audio)", "loopback", True)]
    try:
        sources = _pactl_json(["list", "sources"])
        default_sink = ""
        try:
            default_sink = _pactl_json(["get-default-sink"]).get("name", "")
        except Exception:
            pass
    except Exception as exc:
        log.debug("pactl source listing failed: %s", exc)
        return out

    for s in sources or []:
        name = s.get("name", "")
        mon_sink = s.get("monitor_of_sink_name") or ""
        if not (name.endswith(".monitor") or (mon_sink and mon_sink != "n/a")):
            continue
        sink_name = mon_sink if mon_sink and mon_sink != "n/a" else name[: -len(".monitor")]
        desc = s.get("description") or (s.get("properties") or {}).get("device.description") or sink_name
        is_default = bool(default_sink) and sink_name == default_sink
        label = f"{desc} - monitor"
        if is_default:
            label += " (current default)"
        out.append(AudioDevice(name, label, "loopback", False, detail=sink_name))
    return out


def _linux_mic_devices() -> list[AudioDevice]:
    import sounddevice as sd

    try:
        devices = list(sd.query_devices())
        hostapis = [sd.query_hostapis(i)["name"] for i in range(len(sd.query_hostapis()))]
    except Exception as exc:
        log.warning("microphone enumeration failed: %s", exc)
        return [AudioDevice("default", "Default microphone", "mic", True)]

    out = [AudioDevice("default", "Default microphone", "mic", True)]
    seen: set[str] = set()
    candidates = []
    for i, d in enumerate(devices):
        if int(d.get("max_input_channels", 0)) <= 0:
            continue
        name = d["name"].strip()
        if "monitor" in name.lower():
            continue
        api = hostapis[d["hostapi"]] if d["hostapi"] < len(hostapis) else ""
        candidates.append((i, name, api, d))


    def _preferred(c):
        api_low = c[2].lower()
        name_low = c[1].lower()
        return "pulse" in api_low or "pipewire" in api_low or name_low in ("pulse", "default", "pipewire")

    pool = [c for c in candidates if _preferred(c)] or candidates
    for i, name, api, d in pool:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        rate = int(round(float(d.get("default_samplerate", 0))))
        out.append(AudioDevice(str(i), f"{name} ({rate} Hz)", "mic", False, detail=api))
    return out


def list_devices(kind: str) -> list[AudioDevice]:
    try:
        if kind == "loopback":
            if sys.platform == "win32":
                return _win_loopback_devices()
            if sys.platform.startswith("linux"):
                return _linux_loopback_devices()
            return []
        return _sd_mic_devices()
    except Exception as exc:
        log.warning("device listing (%s) failed: %s", kind, exc)
        fallback = "Default playback (system audio)" if kind == "loopback" else "Default microphone"
        return [AudioDevice("default", fallback, kind, True)]


def device_exists(kind: str, device_id: str) -> bool:
    if not device_id or device_id == "default":
        return True
    return any(d.id == device_id for d in list_devices(kind))
