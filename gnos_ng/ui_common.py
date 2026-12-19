"""Gemeinsame UI-Hilfen ohne Terminalabhaengigkeit."""

from __future__ import annotations

import re

from . import __version__

URL_RE = re.compile(r"https?://[^\s<>\"'()\[\]]+", re.IGNORECASE)


def find_urls(text: str) -> list[tuple[int, int, str]]:
    """Findet alle HTTP(S)-Links in einem Text als (start, end, url)."""
    urls: list[tuple[int, int, str]] = []
    for m in URL_RE.finditer(text):
        raw = m.group(0)
        url = raw.rstrip(".,;:!?'\")")
        if url:
            urls.append((m.start(), m.start() + len(url), url))
    return urls


def fit_status(text: str, width: int, version: str = __version__) -> str:
    """Statuszeile links, Versionsnummer rechtsbuendig."""
    suffix = f"v{version}"
    if width <= len(suffix):
        return suffix[:width]
    avail = width - len(suffix) - 1
    return text[:avail].ljust(avail) + " " + suffix


def tab_bar(app, width: int, mon: str = "") -> tuple[str, list[tuple[int, int, int, bool]], int]:
    """Reiterleiste fuer beide Oberflaechen.

    Liefert (Zeile, Reiter, Grenze): Reiter als (start, ende, nummer, neu),
    Grenze = erste Spalte des Tastenhinweises rechts.  Jeder Reiter muss
    sichtbar und anklickbar bleiben: Reicht die Breite nicht, faellt erst
    der Hinweis weg, dann werden die Titel gekuerzt (bis auf die Nummer).
    """
    visible = app.visible_windows()
    n_win = len(visible)
    items = []
    for win in visible:
        mark = "*" if win is app.win else " "
        items.append((app.window_number(win), mark, win.display_title, win.unread))
    hints = (f" {mon}F1..F{n_win} / Alt+1..{min(n_win, 9)} windows ",
             f" F1..F{n_win} ", "")
    longest = max((len(t) for _, _, t, _ in items), default=0)
    # (Hinweis, Titellaenge oder None = voll, Abstand)
    levels = [(h, None, 2) for h in hints]
    levels += [("", k, 2) for k in range(longest - 1, 3, -1)]
    levels += [("", k, 1) for k in (3, 2, 1, 0)]
    for hint, cut, gap in levels:
        texts = []
        for number, mark, title, unread in items:
            if cut is None:
                extra = f" ({unread} new)" if unread else ""
                texts.append(f"{number}{mark}{title}{extra}")
            else:
                # ganz schmal nur die Nummer; Neues zeigt dann die Farbe
                extra = f"({unread})" if unread and cut else ""
                texts.append(f"{number}{mark}{title[:cut]}{extra}")
        left = " " + (" " * gap).join(texts)
        if len(left) + len(hint) <= width:
            break
    spans = []
    pos = 1
    for (number, _mark, _title, unread), text in zip(items, texts):
        spans.append((pos, pos + len(text), number, bool(unread)))
        pos += len(text) + gap
    limit = max(0, width - len(hint))
    left = left[:limit]
    line = (left + " " * max(0, width - len(left) - len(hint)) + hint)[:width]
    return line, [(a, min(b, limit), n, u) for a, b, n, u in spans if a < limit], limit


def tab_at(spans, x: int):
    """Nummer des Reiters unter Spalte x oder None."""
    for start, end, number, _new in spans:
        if start <= x < end:
            return number
    return None


def monitor_tag(entry: dict) -> str:
    """Tag fuer eine Monitorzeile: Broadcast hell, Beacon dezent."""
    if entry.get("fake"):
        return "mail"
    text = entry.get("text", "")
    if text.startswith("BROADCAST"):
        return "broadcast"
    if text.startswith("BEACON"):
        return "beacon"
    return ""
