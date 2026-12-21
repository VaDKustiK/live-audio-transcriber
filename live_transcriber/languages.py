from __future__ import annotations

import math
import re
import threading

from .config import SUPPORTED_LANGUAGES

SCRIPT_BY_LANG: dict[str, str] = {"ru": "cyrillic", "uk": "cyrillic", "bg": "cyrillic", "el": "greek"}
LATIN_LANGS = [c for c in SUPPORTED_LANGUAGES if c not in SCRIPT_BY_LANG]
CYRILLIC_LANGS = ["bg", "ru", "uk"]
GREEK_LANGS = ["el"]

_LINGUA_MEMBER = {
    "bg": "BULGARIAN", "hr": "CROATIAN", "cs": "CZECH", "da": "DANISH", "nl": "DUTCH",
    "en": "ENGLISH", "et": "ESTONIAN", "fi": "FINNISH", "fr": "FRENCH", "de": "GERMAN",
    "el": "GREEK", "hu": "HUNGARIAN", "it": "ITALIAN", "lv": "LATVIAN", "lt": "LITHUANIAN",
    "pl": "POLISH", "pt": "PORTUGUESE", "ro": "ROMANIAN", "ru": "RUSSIAN", "sk": "SLOVAK",
    "sl": "SLOVENE", "es": "SPANISH", "sv": "SWEDISH", "uk": "UKRAINIAN",
}
LINGUA_LANGS = list(_LINGUA_MEMBER)

_MALTESE_MARKERS = ("ċ", "ġ", "ħ", "ż", "għ")

_LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u04ff]")
_GREEK_RE = re.compile(r"[\u0370-\u03ff]")

_TOKEN_RE = re.compile(r"\S+")
_STRIP_CHARS = " \t.,!?;:\"'()[]{}<>«»„“”‘’…–—–-—/\\|*_~`^+=%$#@&"
_SPACE_BEFORE_PUNCT_RE = re.compile(r"\s+([,.;:!?%])")


def script_of(text: str) -> str | None:
    """Dominant writing system of *text* or None when it has no letters."""
    lat = len(_LATIN_RE.findall(text))
    cyr = len(_CYRILLIC_RE.findall(text))
    grk = len(_GREEK_RE.findall(text))
    best = max(lat, cyr, grk)
    if best == 0:
        return None
    if best == lat:
        return "latin"
    if best == cyr:
        return "cyrillic"
    return "greek"


def langs_for_script(script: str) -> list[str]:
    if script == "cyrillic":
        return CYRILLIC_LANGS
    if script == "greek":
        return GREEK_LANGS
    return LATIN_LANGS


def language_script(code: str) -> str:
    return SCRIPT_BY_LANG.get(code, "latin")


def normalize_active(codes) -> list[str]:
    out: list[str] = []
    for c in codes or []:
        c = str(c).strip().lower()
        if c in SUPPORTED_LANGUAGES and c not in out:
            out.append(c)
    return out or ["en"]


class LanguageFilter:
    """Post-decoding filter that keeps only text in the active languages."""

    SWITCH_PENALTY = 1.0  # nats; cost of changing language between words
    WORD_FLOOR = 0.012  # probability floor for unseen word/language pairs
    ACTIVE_BONUS = 2.0  # multiplier for languages that are switched on
    LENIENT_BONUS = 6.0  # stronger pull towards active languages in lenient mode
    OOV_TOP = 0.2  # below this top confidence a word is treated as out-of-vocabulary

    def __init__(self):
        self._lock = threading.Lock()
        self._detector = None
        self._codes: list[str] = []
        self._word_cache: dict[str, dict[str, float]] = {}

    def _ensure_detector(self):
        if self._detector is not None:
            return self._detector
        from lingua import Language, LanguageDetectorBuilder

        langs = [getattr(Language, _LINGUA_MEMBER[c]) for c in LINGUA_LANGS]
        self._detector = LanguageDetectorBuilder.from_languages(*langs).build()
        self._codes = list(LINGUA_LANGS)
        return self._detector

    def warm_up(self) -> None:
        with self._lock:
            det = self._ensure_detector()
            try:
                det.compute_language_confidence_values("Hello, this is a warm up sentence.")
            except Exception:
                pass

    def _conf_values(self, text: str) -> dict[str, float]:
        det = self._ensure_detector()
        out: dict[str, float] = {}
        try:
            for cv in det.compute_language_confidence_values(text):
                out[cv.language.iso_code_639_1.name.lower()] = float(cv.value)
        except Exception:
            pass
        return out

    def _word_conf(self, word: str) -> dict[str, float]:
        key = word.lower()
        cached = self._word_cache.get(key)
        if cached is not None:
            return cached
        conf = self._conf_values(word)
        if len(self._word_cache) > 6000:
            self._word_cache.clear()
        self._word_cache[key] = conf
        return conf

    @staticmethod
    def _maltese_bonus(word: str) -> bool:
        low = word.lower()
        return any(m in low for m in _MALTESE_MARKERS)

    def _viterbi_words(self, words: list[str], script: str, active_set: set[str], bonus: float) -> list[str]:
        langs = langs_for_script(script)
        n = len(words)
        if n == 0:
            return []
        if len(langs) == 1:
            return [langs[0]] * n
        n_l = len(langs)
        floor = self.WORD_FLOOR
        active_bonus = bonus
        flat = 1.0 / n_l
        emissions: list[list[float]] = []
        for w in words:
            conf = self._word_conf(w)
            top = max(conf.values()) if conf else 0.0
            short = len(w) <= 2
            row = []
            for code in langs:
                if code == "mt":
                    p = 0.5 if self._maltese_bonus(w) else 0.004
                else:
                    p = conf.get(code, 0.0)
                if short:
                    p = 0.35 * p + 0.65 * flat
                elif top < self.OOV_TOP:
                    p = 0.5 * p + 0.5 * flat
                if code in active_set:
                    p *= active_bonus
                row.append(math.log(max(p, floor)))
            emissions.append(row)

        neg_inf = float("-inf")
        dp = [emissions[0][j] for j in range(n_l)]
        back: list[list[int]] = []
        penalty = self.SWITCH_PENALTY
        for i in range(1, n):
            new = [neg_inf] * n_l
            bp = [0] * n_l
            for j in range(n_l):
                best_prev = -1
                best_score = neg_inf
                for k in range(n_l):
                    s = dp[k] - (0.0 if k == j else penalty)
                    if s > best_score:
                        best_score = s
                        best_prev = k
                new[j] = best_score + emissions[i][j]
                bp[j] = best_prev
            dp = new
            back.append(bp)
        last = max(range(n_l), key=lambda j: dp[j])
        path = [last]
        for bp in reversed(back):
            last = bp[last]
            path.append(last)
        path.reverse()
        return [langs[j] for j in path]

    def filter_text(self, text: str, active: list[str] | tuple[str, ...], mode: str = "strict") -> str:
        if not text or not text.strip():
            return text or ""
        mode = (mode or "strict").lower()
        active_codes = normalize_active(active)
        if mode == "off":
            return text
        active_set = set(active_codes)
        active_scripts = {language_script(c) for c in active_set}

        tokens = list(_TOKEN_RE.finditer(text))
        if not tokens:
            return ""
        info: list[dict] = []
        for m in tokens:
            raw = m.group(0)
            core = raw.strip(_STRIP_CHARS)
            info.append({"raw": raw, "core": core, "script": script_of(core) if core else None, "keep": True})

        last_script: str | None = None
        for item in info:
            if item["script"] is None:
                item["script"] = last_script
            else:
                last_script = item["script"]
        nxt: str | None = None
        for item in reversed(info):
            if item["script"] is None:
                item["script"] = nxt
            else:
                nxt = item["script"]

        runs: list[tuple[str, list[int]]] = []
        for idx, item in enumerate(info):
            sc = item["script"]
            if sc is None:
                continue
            if runs and runs[-1][0] == sc:
                runs[-1][1].append(idx)
            else:
                runs.append((sc, [idx]))

        bonus = self.ACTIVE_BONUS if mode != "lenient" else self.LENIENT_BONUS
        for script, idxs in runs:
            if script not in active_scripts:
                for i in idxs:
                    info[i]["keep"] = False
                continue
            
            word_positions = [i for i in idxs if info[i]["core"] and script_of(info[i]["core"]) == script]
            labels = self._viterbi_words([info[i]["core"] for i in word_positions], script, active_set, bonus)
            label_map = dict(zip(word_positions, labels))
            current = labels[0] if labels else None
            for i in idxs:
                if i in label_map:
                    current = label_map[i]
                info[i]["keep"] = current in active_set if current is not None else False

        out_tokens = [item["raw"] for item in info if item["keep"]]
        dropped_any = any(not item["keep"] for item in info)
        result = " ".join(out_tokens)
        if dropped_any:
            result = _SPACE_BEFORE_PUNCT_RE.sub(r"\1", result)
            result = re.sub(r"\s{2,}", " ", result).strip()
            result = re.sub(r"^[,.;:!?%\-\s]+", "", result)
            result = re.sub(r"([,.;:!?])(?:\s*[,.;:!?])+", r"\1", result)
        else:
            result = result.strip()
        return result


_filter: LanguageFilter | None = None
_filter_lock = threading.Lock()


def get_filter() -> LanguageFilter:
    global _filter
    if _filter is None:
        with _filter_lock:
            if _filter is None:
                _filter = LanguageFilter()
    return _filter


def warm_up() -> None:
    get_filter().warm_up()


def filter_text(text: str, active, mode: str = "strict") -> str:
    if not text or not text.strip() or (mode or "strict").lower() == "off":
        return text
    return get_filter().filter_text(text, active, mode)
