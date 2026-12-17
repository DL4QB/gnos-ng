"""Kleine Hilfsfunktionen, die nichts ueber AX.25 oder die UI wissen."""

from __future__ import annotations

import base64
import logging
import logging.handlers
import sys
import time
from pathlib import Path
from typing import Optional


def setup_logging(path: Optional[Path] = None, level: int = logging.INFO,
                  console: bool = True, max_bytes: int = 1_000_000,
                  backups: int = 5) -> logging.Logger:
    logger = logging.getLogger("gnos_ng")
    logger.setLevel(level)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")

    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        sh.setLevel(logging.WARNING)  # Konsole nicht mit Debug zumuellen
        logger.addHandler(sh)

    if path:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                path, maxBytes=max(0, max_bytes), backupCount=max(0, backups),
                encoding="utf-8")
            fh.setFormatter(fmt)
            fh.setLevel(level)
            logger.addHandler(fh)
        except OSError:
            pass
    return logger


def b64e(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def b64d(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"), validate=False)


def now_hms() -> str:
    return time.strftime("%H:%M:%S")


def stamp() -> float:
    return time.time()


def human_age(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d{(seconds % 86400) // 3600:02d}h"


def wrap_text(text: str, width: int) -> list[str]:
    """Bricht Text auf eine feste Breite um, ohne Woerter zu zerschneiden
    (ausser ein Wort ist laenger als die Zeile)."""
    if width <= 0:
        return [text]
    out: list[str] = []
    for raw in text.split("\n"):
        if raw == "":
            out.append("")
            continue
        line = ""
        for word in raw.split(" "):
            if len(word) > width:
                if line:
                    out.append(line)
                    line = ""
                while len(word) > width:
                    out.append(word[:width])
                    word = word[width:]
                line = word
                continue
            candidate = word if not line else line + " " + word
            if len(candidate) <= width:
                line = candidate
            else:
                out.append(line)
                line = word
        out.append(line)
    return out or [""]


def clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))
