"""Curses-Oberflaeche: dreigeteilter Bildschirm wie im historischen gnos.

  Zeile 0        Kommandozeile
  Zeile 1        roter Statusstreifen
  Mitte          Ausgabe/Chat des aktiven Fensters
  Trennlinie     blau, per Bild-auf/ab verschiebbar
  unten          Monitor mit durchlaufendem AX.25-Verkehr
"""

from __future__ import annotations

import curses
import time
from typing import Optional

from .app import GnosApp
from . import ui_chat
from .ui_common import find_urls, fit_status, monitor_tag, tab_at, tab_bar
from .util import clamp, now_hms, wrap_text

TAG_ATTR = {
    "sys": 0,
    "info": 0,
    "ok": 3,
    "warn": 5,
    "err": 6,
    "tx": 4,
    "rx": 0,
    "mail": 4,
    "beacon": 5,
    "broadcast": 5,
    "new": 8,
    "sep": 0,
}


def text_colors(count: int) -> dict[int, int]:
    """Textfarben (Paar -> Farbnummer): gruen, cyan, gelb, rot, magenta, blau.

    Wie in der Textual-Oberflaeche dezent und hell; ohne 256 Farben die hellen
    Grundfarben, im 8-Farben-Terminal statt Dunkelgruen/-blau Cyan.
    """
    if count >= 256:
        return {11: 247, 12: 238, 3: 151, 4: 116, 5: 180, 6: 174, 7: 182, 9: 111,
                13: 255}
    if count >= 16:
        return {3: 14, 4: 14, 5: 11, 6: 9, 7: 13, 9: 12, 13: 15}
    return {3: curses.COLOR_CYAN, 4: curses.COLOR_CYAN, 5: curses.COLOR_YELLOW,
            6: curses.COLOR_RED, 7: curses.COLOR_MAGENTA, 9: curses.COLOR_CYAN,
            13: curses.COLOR_WHITE}


class UI:
    def __init__(self, app: GnosApp, color: bool = True) -> None:
        self.app = app
        self.color = color
        self.input = ""
        self.cursor = 0
        self.ctrl_c_at = 0.0
        self.scr = None
        self.status_hint = ""
        # Reiterleiste fuer Mausklicks (Zeile, (start, ende, nummer, neu))
        self._tab_row = -1
        self._tab_spans: list = []
        # Cache fuer die gerenderten Chatzeilen (Key: Fenster/seq/Breite/Scroll/Hoehe)
        self._rows_key = None
        self._rows_cache = []

    # ------------------------------------------------------------------
    def run(self) -> None:
        curses.wrapper(self._main)

    def _main(self, scr) -> None:
        self.scr = scr
        curses.curs_set(1)
        scr.keypad(True)
        scr.timeout(100)
        try:
            # Nur Linksklick: Reiter waehlen.  Markieren zum Kopieren geht im
            # Terminal weiter mit gedrueckter Umschalttaste.
            curses.mousemask(curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED)
            curses.mouseinterval(0)
        except (curses.error, AttributeError):
            pass
        if self.color:
            try:
                curses.start_color()
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_WHITE, curses.COLOR_RED)
                curses.init_pair(2, curses.COLOR_WHITE, curses.COLOR_BLUE)
                for pair, number in text_colors(curses.COLORS).items():
                    curses.init_pair(pair, number, -1)
                curses.init_pair(8, curses.COLOR_BLACK, curses.COLOR_YELLOW)
                curses.init_pair(10, curses.COLOR_BLACK, curses.COLOR_WHITE)
            except curses.error:
                self.color = False
        self.app.sound_ui = True
        while self.app.running:
            if self.app.bell_pending:
                self.app.bell_pending = 0
                try:
                    curses.beep()
                except curses.error:
                    pass
            self.draw()
            try:
                ch = scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                self.handle_ctrl_c()
                continue
            if ch == curses.KEY_RESIZE:
                continue
            self.handle_key(ch)
        scr.timeout(-1)

    # ------------------------------------------------------------------
    def _dim_attr(self) -> int:
        """Nebensaechliches: festes Grau, ohne 256 Farben A_DIM."""
        if self.color and curses.COLORS >= 256:
            return curses.color_pair(11)
        return curses.A_DIM

    def _bright_attr(self) -> int:
        """Mailbox-Ausgaben: helles Weiss (8 Farben: Weiss fett)."""
        if not self.color:
            return curses.A_BOLD
        attr = curses.color_pair(13)
        if curses.COLORS < 16:
            attr |= curses.A_BOLD
        return attr

    def _attr(self, tag: str, bold: bool = False) -> int:
        attr = 0
        if self.color and tag in TAG_ATTR and TAG_ATTR[tag]:
            attr = curses.color_pair(TAG_ATTR[tag])
        if tag == "sys":
            attr |= self._dim_attr()
        if tag == "sep":                    # Trennstrich: dunkles Grau
            attr |= (curses.color_pair(12) if self.color and curses.COLORS >= 256
                     else curses.A_DIM)
        if tag in ("broadcast", "new"):
            attr |= curses.A_BOLD
        if bold:
            attr |= curses.A_BOLD
        return attr

    def _safe(self, y: int, x: int, text: str, attr: int = 0) -> None:
        """Schreibt Text, ohne die Oberflaeche an Sonderzeichen zu verlieren.

        Binaere I-Frames im Monitor enthalten NUL; curses lehnt das mit
        ``ValueError: embedded null character`` ab.  NUL wird entfernt,
        ``curses.error`` (Rand) und ``ValueError`` werden geschluckt.
        """
        if "\x00" in text:
            text = text.replace("\x00", "")
        try:
            self.scr.addstr(y, x, text, attr)
        except (curses.error, ValueError):
            pass

    def _fill(self, y: int, attr: int, text: str = "") -> None:
        h, w = self.scr.getmaxyx()
        line = (text + " " * w)[:w]
        self._safe(y, 0, line, attr)

    # ------------------------------------------------------------------
    def draw(self) -> None:
        app = self.app
        scr = self.scr
        scr.erase()
        h, w = scr.getmaxyx()
        if h < 8 or w < 20:
            self._safe(0, 0, "Terminal too small (min. 20x8)", curses.A_BOLD)
            scr.refresh()
            return

        # MeshCom-Client ohne Protokoll: kein Monitorbereich (0.20.0).
        hidden = app.monitor_hidden()
        monitor_h = 0 if hidden else clamp(app.monitor_height, 4, max(4, h - 8))
        divider = h - monitor_h - 1
        content_top = 2
        content_h = max(0, divider - content_top)

        # -- Kommandozeile ---------------------------------------------
        prompt = app.prompt()
        width = max(1, w - len(prompt) - 1)
        text = self.input
        cur = self.cursor
        offset = 0
        if cur > width:
            offset = cur - width
        shown = text[offset : offset + width]
        if app.input_masked():                 # web passwd: verdeckt
            shown = "*" * len(shown)
        self._safe(0, 0, prompt, curses.A_BOLD)
        self._safe(0, len(prompt), shown)
        try:
            scr.move(0, min(w - 1, len(prompt) + cur - offset))
        except curses.error:
            pass

        # -- roter Statusstreifen --------------------------------------
        port = app.window_port(app.win)
        link = app.window_link(app.win)
        session = app.window_session(app.win)
        state = link.state if link else "n/a"
        tx = link.tx_frames if link else 0
        rx = link.rx_frames if link else 0
        unread = app.store.count_unread()
        pend = app.store.count_pending()
        now = now_hms()
        multi = len([p for p in app.ports.values()
                     if getattr(p, "running", False)]) > 1
        port_tag = f"{port.name} " if multi else ""
        if session is not None and session.file_progress:
            middle = port_tag + app.file_progress_middle(w, port)
        elif app.notice and time.time() - app.notice_time < 8:
            middle = port_tag + app.notice
        elif app.simple_ui:
            middle = app.simple_status()
        else:
            middle = f"{port_tag}{state}  TX {tx}  RX {rx}  Mail {unread}  Queue {pend}"
            telemetry = app.transport_telemetry(port)
            if telemetry:
                middle += f"  {telemetry}"
        status = f"A|{now}|{app.status_callsign()}|{middle}"
        if self.status_hint:
            status += f"  [{self.status_hint}]"
        if app.pending_invite:
            status += f"  [Convers {app.pending_invite.channel}: :join | :no]"
        elif app.pending_dm:
            status += f"  [{app.dm_status_text()}]"
        elif app.bridge_channel:
            status += f"  [HF bridge {app.bridge_channel}]"
        attr = curses.color_pair(1) if self.color else curses.A_REVERSE
        self._fill(1, attr | curses.A_BOLD, fit_status(status, w))

        # -- aktives Fenster: Kopfzeile, Gespraech, Ereigniszeile ------
        win = app.win
        lay = ui_chat.layout(content_top, divider)
        if lay["header"] < divider - 1:
            self._safe(lay["header"], 0,
                       ui_chat.header_text(win)[: w - 1], curses.A_BOLD)
        if lay["rule"] < divider - 1:
            self._safe(lay["rule"], 0, "\u2500" * (w - 1), curses.A_DIM)

        conv_h = lay["conv_bottom"] - lay["conv_top"] + 1
        if conv_h > 0:
            key = (win.index, win.seq, w, win.scroll, conv_h)
            if key != self._rows_key:
                all_rows = ui_chat.build_rows(win, max(10, w - 4))
                self._rows_total = len(all_rows)
                self._rows_cache = ui_chat.visible_rows(
                    all_rows, conv_h, win.scroll, win.newest_first)
                self._rows_key = key
            self._conv_h = conv_h
            rows = self._rows_cache
            row = lay["conv_top"]
            for item in rows:
                x = 1 + item.indent
                text = item.text[: max(1, w - x - 1)]
                bright = ui_chat.bright_window(app, win)
                if item.kind == "sender":
                    attr = self._sender_attr(item.color)
                elif item.kind == "sys":
                    attr = (self._bright_attr()
                            if bright and item.tag in ui_chat.BRIGHT_TAGS
                            else self._attr(item.tag))
                else:
                    attr = self._bright_attr() if bright else 0

                is_box = getattr(app, "_is_box_window", lambda w: False)(win)
                urls = find_urls(text) if not is_box else []
                if not urls:
                    self._safe(row, x, text, attr)
                else:
                    cur_x = x
                    last_idx = 0
                    for start, end, url in urls:
                        if start > last_idx:
                            self._safe(row, cur_x, text[last_idx:start], attr)
                            cur_x += len(text[last_idx:start])
                        link_attr = attr | curses.A_UNDERLINE
                        if self.color:
                            link_attr = link_attr | curses.color_pair(4)
                        self._safe(row, cur_x, url, link_attr)
                        cur_x += len(url)
                        last_idx = end
                    if last_idx < len(text):
                        self._safe(row, cur_x, text[last_idx:], attr)
                row += 1

        # Ereigniszeile und die vorgeschriebene Leerzeile vor dem Balken.
        event, style = ui_chat.event_text(win)
        if lay["event"] >= content_top and event:
            self._safe(lay["event"], 1, event[: w - 2], self._event_attr(style))
        if lay["gap"] >= content_top:
            self._safe(lay["gap"], 0, " " * (w - 1))

        # -- Trennlinie ------------------------------------------------
        mon = ("PgUp/PgDn scroll  " if app.win.transport in ("review", "mheard")
               else "" if hidden else "PgUp/PgDn Monitor  ")
        fill, spans, _limit = tab_bar(app, w, mon)
        # fuer Mausklicks auf die Reiter
        self._tab_row, self._tab_spans = divider, spans
        divider_attr = curses.color_pair(2) if self.color else curses.A_REVERSE
        self._fill(divider, divider_attr | curses.A_BOLD, fill)
        # Neue Nachricht: Reiter in allen Fenstern dezent hellgrau, ohne Blinken.
        # Ohne Farbe ist die Leiste selbst invertiert: dort normal darstellen.
        attr = curses.color_pair(10) if self.color else curses.A_NORMAL
        for start, end, _number, new in spans:
            if new:
                self._safe(divider, start, fill[start:end], attr)

        # -- Monitor ---------------------------------------------------
        if hidden:
            pass
        elif not app.monitor_enabled:
            for i in range(monitor_h):
                self._safe(divider + 1 + i, 0, " " * (w - 1))
            self._safe(divider + 1, 1, "Monitor off  (monitor on)", curses.A_DIM)
        else:
            entries = app.monitor_snapshot()[-monitor_h:]
            blank = monitor_h - len(entries)
            for i in range(blank):
                self._safe(divider + 1 + i, 0, " " * (w - 1))
            for i, entry in enumerate(entries):
                stamp = time.strftime("%H:%M:%S", time.localtime(entry["ts"]))
                direction = entry["dir"]
                marker = "[F]" if entry.get("fake") else "   "
                line = f"{stamp} {marker} {direction:<3} {entry['text']}"
                tag = self._monitor_tag(entry)
                line = line[: w - 1]
                urls = find_urls(line)
                if not urls:
                    self._safe(divider + 1 + blank + i, 0, line, self._attr(tag))
                else:
                    cur_x = 0
                    last_idx = 0
                    m_row = divider + 1 + blank + i
                    base_attr = self._attr(tag)
                    for start, end, url in urls:
                        if start > last_idx:
                            self._safe(m_row, cur_x, line[last_idx:start], base_attr)
                            cur_x += len(line[last_idx:start])
                        link_attr = base_attr | curses.A_UNDERLINE
                        if self.color:
                            link_attr = link_attr | curses.color_pair(4)
                        self._safe(m_row, cur_x, url, link_attr)
                        cur_x += len(url)
                        last_idx = end
                    if last_idx < len(line):
                        self._safe(m_row, cur_x, line[last_idx:], base_attr)
        scr.refresh()

    def _sender_attr(self, color: str) -> int:
        if not self.color:
            return curses.A_BOLD
        pair = {"cyan": 4, "magenta": 7, "blue": 9, "green": 3,
                "yellow": 5, "red": 6}.get(color, 0)
        return curses.color_pair(pair) if pair else 0

    def _event_attr(self, style: str) -> int:
        if not self.color:
            return curses.A_BOLD
        if style == "green":
            return curses.color_pair(3)
        if style == "yellow":
            return curses.color_pair(5)
        if style == "bold red":
            return curses.color_pair(6) | curses.A_BOLD
        return self._dim_attr()

    def _monitor_tag(self, entry: dict) -> str:
        tag = monitor_tag(entry)
        if tag:
            return tag
        if entry["dir"] == "TX":
            return "tx"
        if entry["type"] in ("SABM", "DISC", "UA", "DM"):
            return "warn"
        if entry["type"] == "I":
            return "ok"
        if entry["type"] == "UI":
            return "rx"
        return "sys"

    # ------------------------------------------------------------------
    def handle_key(self, ch) -> None:
        app = self.app
        if ch == "\x03":  # Strg-C
            self.handle_ctrl_c()
            return
        self.ctrl_c_at = 0.0 if ch != "\x03" else self.ctrl_c_at
        if ch == getattr(curses, "KEY_MOUSE", None):
            self.handle_mouse()
            return

        if ch in ("\n", "\r", curses.KEY_ENTER):
            line = self.input
            self.input = ""
            self.cursor = 0
            app.submit(line)
            return
        if ch in ("\x7f", "\b", curses.KEY_BACKSPACE):
            if self.cursor > 0:
                self.input = self.input[: self.cursor - 1] + self.input[self.cursor :]
                self.cursor -= 1
            return
        if ch == curses.KEY_DC:
            self.input = self.input[: self.cursor] + self.input[self.cursor + 1 :]
            return
        if ch == curses.KEY_LEFT:
            self.cursor = max(0, self.cursor - 1)
            return
        if ch == curses.KEY_RIGHT:
            self.cursor = min(len(self.input), self.cursor + 1)
            return
        if ch in (curses.KEY_HOME, "\x01"):
            self.cursor = 0
            return
        if ch in (curses.KEY_END, "\x05"):
            self.cursor = len(self.input)
            return
        if ch in (curses.KEY_UP,):
            self.history_move(-1)
            return
        if ch in (curses.KEY_DOWN,):
            self.history_move(1)
            return
        if ch in (curses.KEY_PPAGE, curses.KEY_NPAGE) and app.win.transport in ("review", "mheard"):
            # Fenster Pruefung: blaettern statt Monitorgroesse.
            app.scroll_review(1 if ch == curses.KEY_PPAGE else -1,
                              getattr(self, "_conv_h", 10), getattr(self, "_rows_total", 0))
            return
        if ch == curses.KEY_PPAGE:
            app.adjust_monitor(+1)
            return
        if ch == curses.KEY_NPAGE:
            app.adjust_monitor(-1)
            return
        if ch == "\x0c":  # Strg-L
            self.scr.clear()
            return
        if ch == "\x15":  # Strg-U
            self.input = ""
            self.cursor = 0
            return
        if ch == "\x17":  # Strg-W
            left = self.input[: self.cursor].rstrip()
            idx = left.rfind(" ")
            self.input = (left[: idx + 1] if idx >= 0 else "") + self.input[self.cursor :]
            self.cursor = idx + 1 if idx >= 0 else 0
            return
        if isinstance(ch, str) and ch == "\x1b":
            self.handle_escape()
            return
        if isinstance(ch, int) and curses.KEY_F1 <= ch <= curses.KEY_F12:
            app.select_window(ch - curses.KEY_F1 + 1)
            return
        if ch == "\t":
            return
        if isinstance(ch, str) and ch.isprintable():
            self.input = self.input[: self.cursor] + ch + self.input[self.cursor :]
            self.cursor += 1
            if app.mode == "chat":
                app.notify_local_typing(app.win)

    def handle_mouse(self) -> None:
        """Klick auf einen Reiter waehlt das Fenster (wie in Textual)."""
        try:
            _id, x, y, _z, bstate = curses.getmouse()
        except curses.error:
            return
        self.click(x, y, bstate)

    def click(self, x: int, y: int, bstate: int = 0) -> None:
        if bstate and not bstate & (curses.BUTTON1_CLICKED | curses.BUTTON1_PRESSED):
            return
        if y != self._tab_row:
            return
        number = tab_at(self._tab_spans, x)
        if number is not None:
            self.app.select_window(number)

    def handle_escape(self) -> None:
        """ALT+F1..F4 und Shift/Alt-Bildtasten als Rohsequenz lesen."""
        seq = ""
        self.scr.timeout(20)
        for _ in range(8):
            try:
                c = self.scr.get_wch()
            except curses.error:
                break
            if isinstance(c, str) and (c.isdigit() or c in "[;~OPQRS"):
                seq += c
            else:
                break
        self.scr.timeout(100)
        mapping = {
            "[1;3P": 1, "[1;3Q": 2, "[1;3R": 3,
            "[11;3~": 1, "[12;3~": 2, "[13;3~": 3,
            "1": 1, "2": 2, "3": 3,
            "[1;3S": 4, "[15;3~": 5, "[17;3~": 6, "[18;3~": 7, "[19;3~": 8,
            "[20;3~": 9, "[14;3~": 4,
            "4": 4, "5": 5, "6": 6, "7": 7, "8": 8, "9": 9,
        }
        if seq in ("[1;3C", "[1;5C"):
            self.app.cycle_window(+1)
            return
        if seq in ("[1;3D", "[1;5D"):
            self.app.cycle_window(-1)
            return
        if seq in mapping:
            self.app.select_window(mapping[seq])
            return
        if seq == "[1;2A":
            self.app.adjust_monitor(+1)
        elif seq == "[1;2B":
            self.app.adjust_monitor(-1)
        elif seq == "[5;3~":
            self.app.adjust_monitor(+2)
        elif seq == "[6;3~":
            self.app.adjust_monitor(-2)
        elif seq in ("OP", "OQ", "OR"):
            # F1..F3 als SS3-Folge (ESC O P/Q/R); vorher fuehrte F3 zu einem
            # ValueError ("OPQ".index("R")).
            self.app.select_window("PQR".index(seq[1]) + 1)

    def history_move(self, delta: int) -> None:
        win = self.app.win
        if not win.history:
            return
        win.hist_pos = clamp(win.hist_pos + delta, 0, len(win.history))
        if win.hist_pos == len(win.history):
            self.input = ""
        else:
            self.input = win.history[win.hist_pos]
        self.cursor = len(self.input)

    def handle_ctrl_c(self) -> None:
        now = time.time()
        if now - self.ctrl_c_at < 1.5:
            self.app.running = False
            return
        self.ctrl_c_at = now
        if self.app.mode != "command":
            self.app.cancel_mode()
            self.status_hint = "cancelled"
            return
        if self.input:
            self.input = ""
            self.cursor = 0
            self.status_hint = "Input cleared"
            return
        self.status_hint = "Ctrl-C again to quit"
