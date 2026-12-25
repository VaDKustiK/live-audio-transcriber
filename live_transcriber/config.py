from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path

APP_DIR_NAME = "live-transcriber"

SUPPORTED_LANGUAGES: dict[str, str] = {
    "bg": "Bulgarian",
    "hr": "Croatian",
    "cs": "Czech",
    "da": "Danish",
    "nl": "Dutch",
    "en": "English",
    "et": "Estonian",
    "fi": "Finnish",
    "fr": "French",
    "de": "German",
    "el": "Greek",
    "hu": "Hungarian",
    "it": "Italian",
    "lv": "Latvian",
    "lt": "Lithuanian",
    "mt": "Maltese",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "es": "Spanish",
    "sv": "Swedish",
    "uk": "Ukrainian",
}


def default_font_family() -> str:
    if sys.platform == "win32":
        return "Segoe UI"
    if sys.platform == "darwin":
        return "Helvetica Neue"
    return "Cantarell"


def default_transcript_dir() -> str:
    return str(Path.home() / "Documents" / "LiveTranscriber")

@dataclass(frozen=True)
class KeySpec:
    key: str
    default: str
    kind: str = "str"  # str | bool | int | float | list | color | choice | path
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    comment: str = ""
    section: str = ""


def _specs() -> list[KeySpec]:
    return [
        # appearance
        KeySpec("font-family", default_font_family(), "str",
                comment="Subtitle font family (any font installed on the system).", section="Appearance"),
        KeySpec("font-size", "20", "int", minimum=8, maximum=96,
                comment="Subtitle font size in pixels.", section="Appearance"),
        KeySpec("font-weight", "600", "int", minimum=300, maximum=900,
                comment="Subtitle font weight (400 regular, 600 semibold, 700 bold).", section="Appearance"),
        KeySpec("text-color", "#F5F5F7", "color",
                comment="Subtitle text colour (#RRGGBB).", section="Appearance"),
        KeySpec("partial-text-color", "#C9D3E6", "color",
                comment="Colour of the not-yet-final (live) text; same as text-color for no difference.",
                section="Appearance"),
        KeySpec("background-enabled", "true", "bool",
                comment="true = dark caption card, false = text-only captions with a drop shadow.",
                section="Appearance"),
        KeySpec("background-color", "rgba(15, 15, 18, 0.82)", "color",
                comment="Card background (#RRGGBB, #RRGGBBAA or rgba(r, g, b, a)).", section="Appearance"),
        KeySpec("border-radius", "12", "int", minimum=0, maximum=64,
                comment="Corner radius of the caption card in pixels.", section="Appearance"),
        KeySpec("padding", "14", "int", minimum=0, maximum=80,
                comment="Inner padding of the caption card in pixels.", section="Appearance"),
        KeySpec("max-width-percent", "90", "int", minimum=20, maximum=100,
                comment="Maximum overlay width as a percentage of the current screen's work area.",
                section="Appearance"),
        KeySpec("max-lines", "4", "int", minimum=1, maximum=12,
                comment="How many subtitle lines stay visible (the live line is always the last one).",
                section="Appearance"),
        KeySpec("auto-hide-enabled", "true", "bool",
                comment="Fade the overlay out after a period without new speech.", section="Appearance"),
        KeySpec("auto-hide-seconds", "60", "int", minimum=5, maximum=3600,
                comment="Seconds without new speech before the overlay fades out.", section="Appearance"),
        KeySpec("show-source-labels", "auto", "choice", choices=("auto", "always", "never"),
                comment="Prefix lines with [You] / [System]. auto = only while both sources are active.",
                section="Appearance"),

        # window
        KeySpec("overlay-x", "-1", "int", minimum=-100000, maximum=100000,
                comment="Last overlay position in screen coordinates (-1 = automatic bottom-centre).",
                section="Window"),
        KeySpec("overlay-y", "-1", "int", minimum=-100000, maximum=100000,
                comment="Last overlay position in screen coordinates (-1 = automatic bottom-centre).",
                section="Window"),
        KeySpec("overlay-width", "0", "int", minimum=0, maximum=10000,
                comment="Overlay width in pixels (0 = automatic; Alt+drag an edge on the overlay to resize).",
                section="Window"),
        KeySpec("overlay-height", "0", "int", minimum=0, maximum=10000,
                comment="Overlay height in pixels (0 = automatic, fits the visible lines).",
                section="Window"),

        # audio
        KeySpec("system-audio-enabled", "true", "bool",
                comment="Capture the PC's playback audio (meeting output).", section="Audio"),
        KeySpec("system-audio-device", "default", "str",
                comment="Playback device to capture, or 'default' for the current default output.",
                section="Audio"),
        KeySpec("mic-enabled", "false", "bool",
                comment="Also capture a microphone (opened in shared mode; meeting apps keep working).",
                section="Audio"),
        KeySpec("mic-device", "default", "str",
                comment="Microphone device id, or 'default' for the system default input.", section="Audio"),

        # engine
        KeySpec("compute-mode", "cpu", "choice", choices=("cpu", "cuda", "directml", "coreml"),
                comment="cpu | cuda | directml | coreml. Requires an app restart to apply.", section="Engine"),
        KeySpec("cpu-threads", "4", "int", minimum=0, maximum=64,
                comment="Inference threads (0 = automatic).", section="Engine"),
        KeySpec("active-languages", "en", "list",
                comment="Languages that may appear in the subtitles (comma separated codes, e.g. en,de,ru).",
                section="Engine"),
        KeySpec("language-filter", "strict", "choice", choices=("strict", "lenient", "off"),
                comment="strict = drop text not in an active language; lenient = keep uncertain text; off = keep all.",
                section="Engine"),
        KeySpec("vad-threshold", "0.5", "float", minimum=0.1, maximum=0.95,
                comment="Voice activity threshold (higher = less sensitive).", section="Engine"),
        KeySpec("silence-ms", "300", "int", minimum=150, maximum=1500,
                comment="Silence that ends a subtitle line; lower = lower latency, more line breaks.",
                section="Engine"),
        KeySpec("partial-interval-ms", "300", "int", minimum=150, maximum=1500,
                comment="How often the live (unfinished) text is refreshed while someone speaks.",
                section="Engine"),
        KeySpec("max-segment-seconds", "6.0", "float", minimum=2.0, maximum=20.0,
                comment="Longest single decode segment before it is force-split at a pause.", section="Engine"),

        # transcript
        KeySpec("save-transcript", "false", "bool",
                comment="Append finalised lines to a session transcript file.", section="Transcript"),
        KeySpec("transcript-dir", default_transcript_dir(), "path",
                comment="Folder for session transcripts.", section="Transcript"),
        KeySpec("transcript-format", "txt", "choice", choices=("txt", "md"),
                comment="txt or md.", section="Transcript"),
    ]


SPECS: list[KeySpec] = _specs()
SPEC_BY_KEY: dict[str, KeySpec] = {s.key: s for s in SPECS}
SECTION_ORDER: list[str] = []
for _s in SPECS:
    if _s.section not in SECTION_ORDER:
        SECTION_ORDER.append(_s.section)

_COLOR_RE = re.compile(
    r"^(#[0-9a-fA-F]{3,8}|rgba?\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*(,\s*[\d.]+\s*)?\))$"
)


def config_dir(override: str | os.PathLike | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_DIR_NAME
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / APP_DIR_NAME


def parse_kv(text: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip().lower()
        value = value.strip()
        if " #" in value and not _COLOR_RE.match(value.split(" #", 1)[0].strip()):
            value = value.split(" #", 1)[0].strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            result[key] = value
    return result


def generate_template(include_values: dict[str, str] | None = None) -> str:
    values = include_values or {}
    lines: list[str] = [
        "# Live Audio Transcriber configuration",
        "# Plain 'key = value' text. Edited live from the Settings window;",
        "# you may also edit this file by hand while the app is running -",
        "# valid changes are picked up within a second.",
        "#",
        "# Style overrides live in style.qss next to this file.",
    ]
    current_section = None
    for spec in SPECS:
        if spec.section != current_section:
            current_section = spec.section
            lines.append("")
            lines.append(f"# --- {spec.section} ---")
        if spec.comment:
            lines.append(f"# {spec.comment}")
        value = values.get(spec.key, spec.default)
        lines.append(f"{spec.key} = {value}")
    lines.append("")
    return "\n".join(lines)


def update_text(text: str, changes: dict[str, str]) -> str:
    remaining = dict(changes)
    out: list[str] = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip().lower()
            if key in remaining:
                out.append(f"{key} = {remaining.pop(key)}")
                continue
        out.append(raw)
    if remaining:
        if out and out[-1].strip():
            out.append("")
        for key, value in remaining.items():
            out.append(f"{key} = {value}")
    result = "\n".join(out)
    if not result.endswith("\n"):
        result += "\n"
    return result


def normalize_value(spec: KeySpec, value: object) -> str:
    if isinstance(value, bool):
        raw = "true" if value else "false"
    elif isinstance(value, (list, tuple, set)):
        raw = ",".join(str(v) for v in value)
    else:
        raw = str(value).strip()

    kind = spec.kind
    if kind == "bool":
        low = raw.lower()
        if low in ("true", "1", "yes", "on"):
            return "true"
        if low in ("false", "0", "no", "off"):
            return "false"
        return spec.default
    if kind in ("int", "float"):
        try:
            num = int(raw) if kind == "int" else float(raw)
        except (TypeError, ValueError):
            return spec.default
        if spec.minimum is not None and num < spec.minimum:
            num = spec.minimum if kind == "int" else float(spec.minimum)
        if spec.maximum is not None and num > spec.maximum:
            num = spec.maximum if kind == "int" else float(spec.maximum)
        return str(int(num)) if kind == "int" else f"{num:.2f}".rstrip("0").rstrip(".") or "0"
    if kind == "choice":
        low = raw.lower()
        return low if low in spec.choices else spec.default
    if kind == "color":
        return raw if _COLOR_RE.match(raw) else spec.default
    if kind == "list":
        items: list[str] = []
        for part in re.split(r"[,\s]+", raw):
            code = part.strip().lower()
            if code in SUPPORTED_LANGUAGES and code not in items:
                items.append(code)
        if not items:
            items = [c.strip() for c in spec.default.split(",") if c.strip()]
        return ",".join(items)
    if kind == "path":
        return raw or spec.default
    return raw if raw != "" else spec.default


def normalize_all(raw: dict[str, str]) -> dict[str, str]:
    values: dict[str, str] = {}
    for spec in SPECS:
        values[spec.key] = normalize_value(spec, raw.get(spec.key, spec.default))
    return values


DEFAULT_STYLE_QSS = """/* Live Audio Transcriber - user stylesheet (Qt Style Sheets).
 *
 * Loaded after the colours/fonts generated from 'config', so any rule here
 * overrides the matching config value. Edit while the app is stopped (or while
 * it runs - it is reloaded within a second).
 *
 * Useful selectors:
 *   #subtitleCard        the rounded caption card (background, border, radius)
 *   #subtitleCard[textonly="true"]   card in text-only mode
 *   #subtitleText        the QTextEdit holding the captions (colour, font)
 *   #sourceTag           the [System] / [You] prefix
 *   #statusLine          small status/error line at the bottom
 */

#sourceTag {
    color: rgba(160, 190, 255, 0.85);
    font-weight: 500;
}

#subtitleText {
    selection-background-color: rgba(90, 140, 255, 0.55);
    selection-color: #ffffff;
}

#statusLine {
    color: rgba(245, 245, 247, 0.70);
}
"""


class Config:

    def __init__(self, directory: str | os.PathLike | None = None):
        self.dir: Path = config_dir(directory)
        self.path: Path = self.dir / "config"
        self.qss_path: Path = self.dir / "style.qss"
        self.values: dict[str, str] = normalize_all({})
        self.last_changed: list[str] = []

    def ensure_files(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            self._atomic_write(self.path, generate_template(self.values))
        if not self.qss_path.exists():
            self._atomic_write(self.qss_path, DEFAULT_STYLE_QSS)

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(tmp, path)

    def load(self) -> None:
        self.ensure_files()
        try:
            text = self.path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        raw = parse_kv(text)
        values = normalize_all(raw)
        if text and any(spec.key not in raw for spec in SPECS):
            merged = update_text(text, values)
            try:
                self._atomic_write(self.path, merged)
            except OSError:
                pass
        self.values = values

    def read_style_qss(self) -> str:
        try:
            return self.qss_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def get(self, key: str) -> str:
        return self.values.get(key, SPEC_BY_KEY[key].default)

    def get_bool(self, key: str) -> bool:
        return self.get(key) == "true"

    def get_int(self, key: str) -> int:
        try:
            return int(float(self.get(key)))
        except ValueError:
            return int(float(SPEC_BY_KEY[key].default))

    def get_float(self, key: str) -> float:
        try:
            return float(self.get(key))
        except ValueError:
            return float(SPEC_BY_KEY[key].default)

    def get_list(self, key: str) -> list[str]:
        return [p for p in (s.strip() for s in self.get(key).split(",")) if p]

    @property
    def active_languages(self) -> list[str]:
        langs = self.get_list("active-languages")
        return langs or ["en"]

    def save(self, changes: dict[str, object]) -> bool:
        normalized: dict[str, str] = {}
        for key, value in changes.items():
            if key not in SPEC_BY_KEY:
                continue
            normalized[key] = normalize_value(SPEC_BY_KEY[key], value)
        changed = {k: v for k, v in normalized.items() if self.values.get(k) != v}
        if not changed:
            return False
        self.last_changed = list(changed.keys())
        self.values.update(changed)
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            text = self.path.read_text(encoding="utf-8", errors="replace") if self.path.exists() else ""
            if not text.strip():
                text = generate_template(self.values)
            else:
                text = update_text(text, changed)
            self._atomic_write(self.path, text)
        except OSError:
            pass
        return True

    def overlay_qss(self, style_qss: str | None = None) -> str:
        font = self.get("font-family").replace('"', "")
        size = self.get_int("font-size")
        weight = self.get_int("font-weight")
        text_color = self.get("text-color")
        partial_color = self.get("partial-text-color")
        bg = self.get("background-color")
        radius = self.get_int("border-radius")
        if style_qss is None:
            style_qss = self.read_style_qss()
        return f"""
#subtitleCard {{
    background-color: {bg};
    border-radius: {radius}px;
}}
#subtitleCard[textonly="true"] {{
    background-color: rgba(0, 0, 0, 0);
    border-radius: 0px;
}}
#subtitleCard[textonly="true"] #subtitleText {{
    color: {text_color};
}}
#subtitleText {{
    background-color: transparent;
    border: none;
    color: {text_color};
    font-family: "{font}";
    font-size: {size}px;
    font-weight: {weight};
}}
#subtitleText .partial {{
    color: {partial_color};
}}
#sourceTag {{
    color: rgba(160, 190, 255, 0.85);
    font-weight: 500;
}}
#subtitleText {{
    selection-background-color: rgba(90, 140, 255, 0.55);
    selection-color: #ffffff;
}}
#statusLine {{
    color: rgba(245, 245, 247, 0.70);
    background-color: transparent;
    font-family: "{font}";
    font-size: {max(10, int(size * 0.55))}px;
}}
/* ---- user style.qss ---- */
{style_qss}
"""


def platform_summary() -> str:
    return f"{platform.system()} {platform.release()}"
