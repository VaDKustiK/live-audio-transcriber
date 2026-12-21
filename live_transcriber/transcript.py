from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QObject, Signal

SOURCE_LABELS = {"system": "System", "mic": "You"}


@dataclass
class Line:
    source: str
    seq: int
    text: str
    final: bool
    ts: float = field(default_factory=time.time)

    @property
    def label(self) -> str:
        return SOURCE_LABELS.get(self.source, self.source)


class TranscriptModel(QObject):
    changed = Signal()
    finalized = Signal(object)

    def __init__(self, max_entries: int = 400, parent=None):
        super().__init__(parent)
        self._lines: list[Line] = []
        self._max_entries = max_entries

    def on_partial(self, source: str, seq: int, text: str) -> None:
        for line in self._lines:
            if line.source == source and line.seq == seq and not line.final:
                if text:
                    if line.text != text:
                        line.text = text
                        self.changed.emit()
                else:
                    self._lines.remove(line)
                    self.changed.emit()
                return
        if text:
            self._lines.append(Line(source, seq, text, final=False))
            self.changed.emit()

    def on_final(self, source: str, seq: int, text: str) -> None:
        target = None
        for line in self._lines:
            if line.source == source and line.seq == seq:
                target = line
                break
        if target is not None:
            if text:
                target.text = text
                target.final = True
                target.ts = time.time()
                self._trim()
                self.finalized.emit(target)
            else:
                self._lines.remove(target)
            self.changed.emit()
            return
        if text:
            line = Line(source, seq, text, final=True)
            self._lines.append(line)
            self._trim()
            self.finalized.emit(line)
            self.changed.emit()

    def clear(self) -> None:
        if self._lines:
            self._lines.clear()
            self.changed.emit()

    def discard_source(self, source: str) -> None:
        before = len(self._lines)
        self._lines = [l for l in self._lines if l.source != source]
        if len(self._lines) != before:
            self.changed.emit()

    def visible(self, max_lines: int) -> list[Line]:
        max_lines = max(1, int(max_lines))
        partials = [l for l in self._lines if not l.final]
        finals = [l for l in self._lines if l.final]
        slots = max(0, max_lines - len(partials))
        chosen = finals[-slots:] if slots > 0 else []
        return chosen + partials

    def has_partial(self, source: str) -> bool:
        return any((not l.final) and l.source == source for l in self._lines)

    def __len__(self) -> int:
        return len(self._lines)

    def _trim(self) -> None:
        if len(self._lines) > self._max_entries:
            excess = len(self._lines) - self._max_entries
            kept: list[Line] = []
            for line in self._lines:
                if excess > 0 and line.final:
                    excess -= 1
                    continue
                kept.append(line)
            self._lines = kept


class TranscriptLogger:
    def __init__(self, enabled: bool = False, directory: str = "", fmt: str = "txt"):
        self._enabled = False
        self._dir = Path(directory).expanduser() if directory else Path.home() / "Documents" / "LiveTranscriber"
        self._fmt = fmt if fmt in ("txt", "md") else "txt"
        self._path: Path | None = None
        self.last_error: str = ""
        if enabled:
            self.configure(True, str(self._dir), self._fmt)

    @property
    def path(self) -> Path | None:
        return self._path if self._enabled else None

    @property
    def enabled(self) -> bool:
        return self._enabled

    def configure(self, enabled: bool, directory: str | None = None, fmt: str | None = None) -> None:
        new_dir = Path(directory).expanduser() if directory else self._dir
        new_fmt = fmt if fmt in ("txt", "md") else self._fmt
        reopening = enabled and (
            not self._enabled
            or new_dir != self._dir
            or new_fmt != self._fmt
            or self._path is None
        )
        self._dir, self._fmt = new_dir, new_fmt
        if not enabled:
            self._enabled = False
            self._path = None
            return
        if reopening:
            self._enabled = True
            self._open_new_session()

    def _open_new_session(self) -> None:
        self.last_error = ""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._path = self._dir / f"transcript-{stamp}.{self._fmt}"
            if self._fmt == "md":
                header = (
                    f"# Live transcript - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}\n\n"
                )
                self._path.write_text(header, encoding="utf-8")
            else:
                self._path.touch()
        except OSError as exc:
            self.last_error = str(exc)
            self._path = None
            self._enabled = False

    def log(self, line: Line, include_label: bool = True) -> None:
        if not self._enabled:
            return
        if self._path is None:
            self._open_new_session()
            if self._path is None:
                return
        ts = datetime.fromtimestamp(line.ts).strftime("%H:%M:%S")
        prefix = f"[{line.label}] " if include_label else ""
        entry = f"[{ts}] {prefix}{line.text}\n"
        try:
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(entry)
        except OSError as exc:
            self.last_error = str(exc)
