"""Dauerhaftes Protokoll fuer das Fenster "Mail Monitor" (30 Tage).

Speichert Meldungen als JSON-Zeilen (``mail_monitor.jsonl``) neben der
``mailbox.db``, damit der Verlauf ueber Neustarts hinweg erhalten bleibt
und in der Weboberflaeche durchsuchbar ist.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections import deque
from pathlib import Path
from typing import Optional


class MailMonitorLog:
    """Thread-sicheres 30-Tage-Protokoll fuer Mail-Monitor-Meldungen."""

    COMPACT_INTERVAL = 86400.0

    def __init__(self, path, days: int = 30, max_entries: int = 20000, log=None) -> None:
        self.path = Path(path).expanduser()
        self.days = max(1, int(days))
        self.max_entries = max(1, int(max_entries))
        self.log = log
        self._lock = threading.Lock()
        self._entries: deque[dict] = deque(maxlen=self.max_entries)
        self._file_lines = 0
        self._last_compact = 0.0

    def _warn(self, msg: str, *args) -> None:
        if self.log is not None:
            try:
                self.log.warning(msg, *args)
            except Exception:
                pass

    def _cutoff(self, now: Optional[float] = None) -> float:
        return (time.time() if now is None else now) - self.days * 86400.0

    def _write_compact_locked(self, items: list[dict]) -> None:
        """Schreibt ``items`` atomar ueber eine Temp-Datei und ``os.replace``."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".mail_monitor.",
                suffix=".tmp",
                dir=str(self.path.parent),
            )
            try:
                try:
                    os.chmod(tmp_name, 0o600)
                except OSError:
                    pass
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    for item in items:
                        fh.write(json.dumps(item, ensure_ascii=False) + "\n")
                os.replace(tmp_name, self.path)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
                self._file_lines = len(items)
                self._last_compact = time.time()
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
        except OSError as exc:
            self._warn("mail_monitor: write failed (%s): %s", self.path, exc)

    def load(self) -> list[dict]:
        """Laedt die JSONL-Datei, verwirft Altlasten und schreibt kompakt neu."""
        with self._lock:
            self._entries.clear()
            self._file_lines = 0
            now = time.time()
            cutoff = self._cutoff(now)
            if not self.path.exists():
                self._last_compact = now
                return []
            loaded: list[dict] = []
            try:
                with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                    for raw in fh:
                        line = raw.strip()
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except (ValueError, TypeError):
                            continue
                        if not isinstance(obj, dict):
                            continue
                        try:
                            ts = float(obj.get("ts"))
                        except (TypeError, ValueError):
                            continue
                        text = obj.get("text")
                        if not isinstance(text, str):
                            continue
                        tag = obj.get("tag", "sys")
                        if not isinstance(tag, str) or not tag:
                            tag = "sys"
                        if ts < cutoff:
                            continue
                        loaded.append({"ts": ts, "text": text, "tag": tag})
            except OSError as exc:
                self._warn("mail_monitor: read failed (%s): %s", self.path, exc)
                self._last_compact = now
                return []

            if len(loaded) > self.max_entries:
                loaded = loaded[-self.max_entries:]
            self._entries.extend(loaded)
            self._write_compact_locked(loaded)
            return list(self._entries)

    def add(self, text: str, tag: str = "sys", ts: Optional[float] = None) -> dict:
        """Fuegt einen Eintrag thread-sicher hinzu und haengt ihn an die Datei an."""
        now_wall = time.time()
        entry = {
            "ts": float(ts) if ts is not None else now_wall,
            "text": str(text),
            "tag": str(tag or "sys"),
        }
        with self._lock:
            self._entries.append(entry)
            need_compact = (
                self._file_lines >= 2 * self.max_entries
                or (self._last_compact > 0.0 and now_wall - self._last_compact >= self.COMPACT_INTERVAL)
            )
            if need_compact:
                cutoff = self._cutoff(now_wall)
                kept = [e for e in self._entries if e["ts"] >= cutoff]
                if len(kept) > self.max_entries:
                    kept = kept[-self.max_entries:]
                self._entries.clear()
                self._entries.extend(kept)
                self._write_compact_locked(kept)
            else:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    fd = os.open(
                        str(self.path),
                        os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                        0o600,
                    )
                    try:
                        os.chmod(self.path, 0o600)
                    except OSError:
                        pass
                    try:
                        fh = os.fdopen(fd, "w", encoding="utf-8")
                    except Exception:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                        raise
                    with fh:
                        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
                    self._file_lines += 1
                    if self._last_compact == 0.0:
                        self._last_compact = now_wall
                except OSError as exc:
                    self._warn("mail_monitor: append failed (%s): %s", self.path, exc)
        return dict(entry)

    def entries(self, limit: Optional[int] = None) -> list[dict]:
        """Liefert Eintraege juenger als ``days`` (aelteste zuerst)."""
        cutoff = self._cutoff()
        with self._lock:
            items = [dict(e) for e in self._entries if e["ts"] >= cutoff]
        if limit is not None:
            n = int(limit)
            if n <= 0:
                return []
            items = items[-n:]
        return items
