"""Darstellung des mittleren Chatbereichs (curses und Textual gemeinsam).

Der Bereich liest sich wie ein Chatfenster:

    DL4QB-3 · verbunden seit 14:35
    ────────────────────────────────

    DL4QB-3
    moin

                         Ich
                 moin zurueck

    ↓ Datei empfangen · test (2).txt

    ████████████████████████████████   (farbiger Balken, davor eine Leerzeile)

Die Funktionen hier liefern nur Textzeilen und Zuordnungen; Farbschemata und
Positionen setzen die beiden Oberflaechen um.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from .app import ViewEntry, Window
from .util import wrap_text

# Feste, gut lesbare Farben pro Rufzeichen (Namen, keine Curses-Paare).
PALETTE = ["cyan", "magenta", "blue", "green", "yellow", "red"]
OWN_COLOR = "cyan"

def own_indent(width: int) -> int:
    """Sichtbare Einrueckung der eigenen Nachrichten (ein paar Spalten)."""
    return max(4, min(8, width // 10))


# Mailbox-Fenster: Ausgaben der Mailbox deutlich hell statt Terminal-Grau;
# farbige Hinweise (ok/warn/err) behalten ihre Farbe.
BRIGHT_TAGS = {"sys", "info", "rx", "text", ""}


def bright_window(app, win) -> bool:
    """Fenster der eingebauten Mailbox (lokal oder Sysop ``c bbs``)."""
    if getattr(win, "transport", "") == "mailbox":
        return True
    try:
        return bool(app._is_box_window(win))
    except Exception:
        return False


EVENT_STYLES = {
    "ok": "green",
    "warn": "yellow",
    "err": "bold red",
    "info": "dim",
}


@dataclass
class Row:
    text: str
    kind: str = "text"       # sender | text | sys | sep
    align: str = "left"      # beide Seiten links; "Ich" per indent versetzt
    color: str = ""          # Farbname fuer Absender/Status
    tag: str = "sys"          # bestehende Tags fuer Systemausgaben
    indent: int = 0           # zusaetzliche Spalten fuer eigene Nachrichten


def sender_color(sender: str) -> str:
    """Stabile Farbe pro vollstaendigem Rufzeichen; 'Ich' immer gleich."""
    if sender == "Me":
        return OWN_COLOR
    return PALETTE[sum(ord(ch) for ch in sender.upper()) % len(PALETTE)]


def header_text(win: Window) -> str:
    """Kopfzeile mit vollem Rufzeichen (inkl. SSID) und Status."""
    transport = getattr(win, "transport", "hf")
    if transport == "mheard":
        return "MHeard · heard stations (auto-refresh every 60s)"
    if transport == "mesh_dm":
        if win.full_call:
            return f"Mesh DM -> {win.full_call} · direct messages · switch: :dm <call|nr|last> or @<call> <text>"
        return "Mesh DM · direct messages · :dm <call|nr|last> or @<call> <text>"
    if transport == "mesh_stream":
        if win.title == "Mesh Live (off)":
            return "Mesh Live (off) · stream paused · :mesh on"
        target = win.full_call or "*"
        return f"Mesh Live ({target}) · live stream & group chat · :mesh <group|*|on|off>"
    if win.readonly:
        return "Broadcasts"
    if transport == "mail":
        return "Mail Monitor · delivery, pickup, submission · commands: bbs, mailq"
    if transport == "review":
        return "Mail Review · last 20 mails with text · del <nr> blocks a waiting mail"
    if transport == "mailbox":
        return "Mailbox · local BBS & rubric sync · :mb now | :mbtime HH:MM"
    call = win.full_call or win.target or ""
    if getattr(win, "transport", "hf") == "mesh":
        if win.status == "connected" and call:
            since = time.strftime("%H:%M", time.localtime(win.connected_at or time.time()))
            return f"MeshCom {call} · active since {since}"
        if call:
            return f"MeshCom {call} · ended · new: <call> <text>"
        return f"MeshCom-Chat {getattr(win, 'mesh_slot', 0) or win.index} · free · <call> <text> opens a channel"
    label = f"{win.port_prefix}:" if getattr(win, "port_prefix", "") else ""
    if win.status == "calling" and call:
        return f"{label}Connecting to {call}"
    if win.status == "incoming" and call:
        return f"{label}{call} is calling"
    if win.status == "connected" and call:
        since = time.strftime("%H:%M", time.localtime(win.connected_at or time.time()))
        typing = " · ✎ schreibt…" if time.time() < getattr(win, "typing_until", 0.0) else ""
        return f"{label}{call} · connected since {since}{typing}"
    if win.status == "disconnected" and call:
        return f"{label}{call} · disconnected"
    if call:
        return f"{label}{call} · ready"
    return f"{label}G-Chat {win.index} · free"


def event_text(win: Window) -> tuple[str, str]:
    """(Text, Stil) der Ereigniszeile; leer, wenn nichts anliegt."""
    if not win.event:
        return "", ""
    text = str(win.event.get("text", ""))
    level = win.event.get("level", "info")
    return text, EVENT_STYLES.get(level, "dim")


def layout(top: int, divider: int) -> dict[str, int]:
    """Feste Zeilen im mittleren Bereich.

    `divider` ist die farbige Trennlinie.  Direkt davor liegt immer eine
    ganze Leerzeile (`gap`), darueber die Ereigniszeile (`event`).
    """
    return {
        "header": top,
        "rule": top + 1,
        "conv_top": top + 2,
        "conv_bottom": divider - 3,
        "event": divider - 2,
        "gap": divider - 1,
    }


def _wrap(text: str, width: int) -> list[str]:
    return wrap_text(text, max(8, width))


def build_rows(win: Window, width: int) -> list[Row]:
    """Gesprächs-/Systemzeilen in Anzeigereihenfolge, bereits umbrochen."""
    rows: list[Row] = []
    if win.readonly:
        # Broadcast-Fenster: unveraendert zeilenweise, neueste zuerst.
        for text, tag in win.snapshot_lines():
            if tag == "sep" and text.startswith("\u2500"):
                text = "\u2500" * max(1, width * 2 // 5)     # 40 % der Breite
            rows.append(Row(text, "sys", "left", "", tag))
        return rows

    previous: Optional[str] = None
    for entry in win.snapshot_entries():
        if entry.kind == "sys":
            if entry.text == "" and entry.tag == "sep":
                rows.append(Row("", "sep", "left", "", "sep"))
            else:
                for part in _wrap(entry.text, width):
                    rows.append(Row(part, "sys", "left", "", entry.tag))
            previous = None
            continue

        own = entry.kind == "out"
        sender = entry.sender or ("Me" if own else "?")
        indent = own_indent(width) if own else 0
        if sender != previous:
            rows.append(Row(sender, "sender", "left",
                            sender_color(sender), indent=indent))
        wrap_width = max(8, width - indent - 2)
        text = entry.text
        status = getattr(entry, "status", "")
        if status:
            text = f"{text}  [{status}]"
        for part in _wrap(text, wrap_width):
            rows.append(Row(part, "text", "left", indent=indent))
        previous = sender
    return rows


def visible_rows(rows: list[Row], height: int, scroll: int = 0,
                 newest_first: bool = False) -> list[Row]:
    """Die sichtbaren Zeilen; scroll zaehlt von unten.

    ``newest_first`` (Broadcasts): die neuesten Zeilen stehen oben, bei vollem
    Fenster faellt das Ende weg.
    """
    if height <= 0:
        return []
    if newest_first:
        return rows[scroll:scroll + height]
    end = len(rows) - max(0, scroll)
    start = max(0, end - height)
    return rows[start:end]
