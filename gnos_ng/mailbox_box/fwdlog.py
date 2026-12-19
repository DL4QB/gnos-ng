"""JSONL-Protokoll fuer Store and Forward (S&F-Admin-Oberflaeche).

Jede Zeile ist ein JSON-Objekt ``{"ts": float, "partner": str, "kind": str,
"text": str}``.  ``kind`` ist einer von ``ok``, ``rx``, ``tx``, ``error``
und ``info``.  Die Datei traegt Rechte ``0600`` (Partner, Texte und Zeiten
sind nicht oeffentlich).

Code-Kommentare deutsch ohne Umlaute; Programmmeldungen/Logs englisch.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Optional

KINDS = ("ok", "rx", "tx", "error", "info")


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


class FwdLog:
    """Haengt an eine JSONL-Datei an und haelt sie klein (Anzahl, Alter)."""

    def __init__(self, path: Path | str, max_entries: int = 2000,
                 max_days: int = 30) -> None:
        self.path = Path(path)
        self.max_entries = max(0, int(max_entries))
        self.max_days = max(0, int(max_days))
        self._lock = threading.RLock()

    # -- interne Helfer ----------------------------------------------------
    def _iter_entries(self):
        """Liefert die gueltigen Eintraege der Datei (kaputte Zeilen ueberlesen)."""
        if not self.path.is_file():
            return
        with self.path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict) and "ts" in obj:
                    yield obj

    def _trim(self) -> None:
        """Entfernt Eintraege aelter als ``max_days`` und kuerzt auf ``max_entries``."""
        cutoff = time.time() - self.max_days * 86400.0 if self.max_days > 0 else None
        entries = list(self._iter_entries())
        kept = [e for e in entries
                if cutoff is None or float(e.get("ts", 0)) >= cutoff]
        if self.max_entries > 0 and len(kept) > self.max_entries:
            kept = kept[-self.max_entries:]
        if len(kept) == len(entries):
            return
        tmp = Path(str(self.path) + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for entry in kept:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _chmod_600(tmp)
        tmp.replace(self.path)
        _chmod_600(self.path)

    # -- oeffentliche API ---------------------------------------------------
    def append(self, partner: str, kind: str, text: str,
               ts: Optional[float] = None) -> None:
        """Haengt einen Eintrag an und trimmt bei Bedarf."""
        kind = (kind or "").strip() or "info"
        if kind not in KINDS:
            kind = "info"
        entry = {
            "ts": time.time() if ts is None else float(ts),
            "partner": str(partner or ""),
            "kind": kind,
            "text": str(text or ""),
        }
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
            _chmod_600(self.path)
            self._trim()

    def tail(self, limit: int = 100) -> list[dict]:
        """Liefert die letzten ``limit`` Eintraege, aelteste zuerst."""
        limit = max(0, int(limit))
        with self._lock:
            entries = list(self._iter_entries())
        if limit == 0:
            return []
        return entries[-limit:]

    def daily_errors(self, days: int = 14) -> dict[str, int]:
        """``YYYY-MM-DD`` -> Anzahl Eintraege mit ``kind == "error"``."""
        days = max(1, int(days))
        cutoff = time.time() - days * 86400.0
        result: dict[str, int] = {}
        with self._lock:
            entries = list(self._iter_entries())
        for obj in entries:
            if obj.get("kind") != "error":
                continue
            ts = float(obj.get("ts", 0))
            if ts < cutoff:
                continue
            key = time.strftime("%Y-%m-%d", time.localtime(ts))
            result[key] = result.get(key, 0) + 1
        return result


__all__ = ["FwdLog"]
