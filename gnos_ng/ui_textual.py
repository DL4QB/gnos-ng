"""Moderne, plattformuebergreifende Textual-Oberflaeche.

Die Oberflaeche bildet die bisherige curses-Ansicht nach:

  Zeile 0      Kommandozeile
  Zeile 1      roter Statusstreifen (Version rechts)
  Mitte        Ausgabe/Chat des aktiven Fensters
  Trennlinie   blaue Fensterleiste
  unten        Monitor

Die Anwendungslogik bleibt unveraendert; die UI liest den Zustand von
GnosApp und ruft submit()/set_active()/adjust_monitor() auf.
"""

from __future__ import annotations

import time
from typing import Optional

from rich.style import Style
from rich.text import Text
from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.events import Click
from textual.widgets import Input, RichLog, Static

from . import ui_chat
from .app import GnosApp
from .ui_common import find_urls, fit_status, monitor_tag, tab_at, tab_bar
from .util import now_hms


def clean_text(text: str) -> str:
    """Entfernt NUL aus Anzeigetext (binaere I-Frames im Monitor/Chat)."""
    return text.replace("\x00", "") if "\x00" in text else text


class CmdInput(Input):
    """Eingabezeile mit Rueckfall fuer Alt-Tasten (seit 0.22.3).

    Unter Windows (Konsole im VT-Modus, live in der VM) kommen Alt+1 und
    Alt+Pfeil als ESC gefolgt von "1" bzw. Pfeil an und werden nicht als
    alt+... erkannt.  ESC und danach binnen kurzer Zeit eine Ziffer 1-9
    bzw. Pfeil links/rechts wechselt deshalb ebenfalls das Fenster."""

    ESC_WINDOW = 0.6

    _esc_at = 0.0

    async def _on_key(self, event) -> None:
        key = event.key
        if key == "escape":
            self._esc_at = time.monotonic()
            event.prevent_default()
            event.stop()
            return
        if time.monotonic() - self._esc_at <= self.ESC_WINDOW:
            self._esc_at = 0.0
            app = self.app
            if len(key) == 1 and key in "123456789":
                event.prevent_default()
                event.stop()
                app.action_switch_window(int(key))
                return
            if key in ("left", "right"):
                event.prevent_default()
                event.stop()
                (app.action_prev_window if key == "left" else app.action_next_window)()
                return
        await super()._on_key(event)

# Dezente, gut lesbare Toene auf dunklem Grund (Kontrast mindestens 6:1).
COLORS = {
    "text": "#d0d0d0", "dim": "#9a9a9a", "green": "#afd7af", "yellow": "#e0c080",
    "red": "#e88f8f", "cyan": "#87c5d6", "magenta": "#c9a5d8", "blue": "#8fb2e8",
    "line": "#484848", "bright": "#f5f5f5",
}


def soft(style: str) -> str:
    """Farbnamen eines Stils durch die Toene aus ``COLORS`` ersetzen."""
    return " ".join(COLORS.get(word, word) for word in style.split())


TAG_STYLE = {
    "sys": "dim",
    "info": "",
    "ok": "green",
    "warn": "yellow",
    "err": "bold red",
    "tx": "cyan",
    "rx": "text",
    "mail": "cyan",
    "beacon": "yellow",
    "broadcast": "bold yellow",
    "new": "bold black on yellow",
    "sep": "line",
}
TAG_STYLE = {tag: soft(style) for tag, style in TAG_STYLE.items()}


class TextualUI(App):
    """Textual-Variante der gnos-ng-Oberflaeche."""

    CSS = """
    Screen { layout: vertical; }
    #inputrow { height: 2; background: #1c1c38; }
    #prompt { width: auto; height: 1; padding: 0 1 0 0; background: #1c1c38;
              color: #ffff60; text-style: bold; }
    #cmd { width: 1fr; height: 2; border: none; padding: 0 1;
           background: #1c1c38; color: #ffffff;
           border-bottom: solid #5f87ff; }
    #cmd:focus { border-bottom: solid #ffff60; }
    #cmd > .input--cursor { background: #ffff60; color: #000000; text-style: bold; }
    #cmd > .input--placeholder { color: #8080a0; }
    #status { height: 1; background: #a00000; color: #ffffff; text-style: bold; }
    #chathead { height: 2; background: #101010; color: #ffffff; }
    #output { height: 1fr; background: #101010; color: #d0d0d0; }
    #chatevent { height: 1; background: #101010; }
    #chatgap { height: 1; background: #101010; }
    #tabs { height: 1; background: #000080; color: #ffffff; text-style: bold; }
    #monitor { height: 10; background: #181818; color: #b0b0b0; }
    """

    BINDINGS = [
        Binding("f1", "switch_window(1)", "Window 1", show=False),
        Binding("f2", "switch_window(2)", "Window 2", show=False),
        Binding("f3", "switch_window(3)", "Window 3", show=False),
        Binding("alt+1", "switch_window(1)", "Window 1", show=False, priority=True),
        Binding("alt+2", "switch_window(2)", "Window 2", show=False, priority=True),
        Binding("alt+3", "switch_window(3)", "Window 3", show=False, priority=True),
        Binding("alt+f1", "switch_window(1)", "", show=False, priority=True),
        Binding("alt+f2", "switch_window(2)", "", show=False, priority=True),
        Binding("alt+f3", "switch_window(3)", "", show=False, priority=True),
        Binding("f4", "switch_window(4)", "Window 4", show=False),
        Binding("alt+4", "switch_window(4)", "Window 4", show=False, priority=True),
        Binding("f5", "switch_window(5)", "Window 5", show=False),
        Binding("alt+5", "switch_window(5)", "Window 5", show=False, priority=True),
        Binding("f6", "switch_window(6)", "Window 6", show=False),
        Binding("alt+6", "switch_window(6)", "Window 6", show=False, priority=True),
        Binding("f7", "switch_window(7)", "Window 7", show=False),
        Binding("alt+7", "switch_window(7)", "Window 7", show=False, priority=True),
        Binding("f8", "switch_window(8)", "Window 8", show=False),
        Binding("alt+8", "switch_window(8)", "Window 8", show=False, priority=True),
        Binding("f9", "switch_window(9)", "Window 9", show=False),
        Binding("alt+9", "switch_window(9)", "Window 9", show=False, priority=True),
        Binding("f10", "switch_window(10)", "Window 10", show=False),
        Binding("alt+left", "prev_window", "Previous window", show=False, priority=True),
        Binding("alt+right", "next_window", "Next window", show=False, priority=True),
        Binding("ctrl+left", "prev_window", "", show=False, priority=True),
        Binding("ctrl+right", "next_window", "", show=False, priority=True),
        Binding("ctrl+tab", "next_window", "", show=False, priority=True),
        Binding("ctrl+shift+tab", "prev_window", "", show=False, priority=True),
        Binding("pageup", "monitor_up", "Monitor larger", show=False),
        Binding("pagedown", "monitor_down", "Monitor smaller", show=False),
        Binding("ctrl+c", "ctrl_c", "", show=False, priority=True),
        Binding("ctrl+q", "quit_app", "", show=False, priority=True),
    ]

    def __init__(self, gnos: GnosApp, color: bool = True) -> None:
        super().__init__()
        self.gnos = gnos
        self.color = color
        # Befehl copy [n] schreibt ueber diese Oberflaeche in die Zwischenablage
        gnos.clipboard_hook = self.copy_to_clipboard
        self._out_index: Optional[int] = None
        self._out_seq = 0
        self._out_key = None
        self._mon_key = None
        self._hint = ""
        self._hint_until = 0.0
        self._last_ctrl = 0.0
        self._tab_spans: list[tuple[int, int, int, bool]] = []

    # -- Aufbau --------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical():
            with Horizontal(id="inputrow"):
                yield Static("", id="prompt", markup=False)
                yield CmdInput(id="cmd",
                            placeholder="type here - Enter sends, 'help' shows the commands")
            yield Static("", id="status", markup=False)
            yield Static("", id="chathead", markup=False)
            yield RichLog(id="output", wrap=False, auto_scroll=False, markup=False)
            yield Static("", id="chatevent", markup=False)
            yield Static("", id="chatgap", markup=False)
            yield Static("", id="tabs", markup=False)
            yield RichLog(id="monitor", wrap=False, auto_scroll=False, markup=False)

    def on_mount(self) -> None:
        # Nur das Eingabefeld nimmt Tastatur an: ein Klick in Ausgabe oder
        # Monitor darf ihm den Fokus nicht wegnehmen (Windows-Befund 22.11.:
        # Eingabe ging nur bei genauem Klick in die Zeile).
        for wid in ("#output", "#monitor"):
            self.query_one(wid).can_focus = False
        inp = self.query_one("#cmd", Input)
        inp.cursor_blink = True
        inp.focus()
        self._apply_monitor_height()
        self.set_interval(0.1, self._tick)
        self._refresh_all(force=True)

    def on_unmount(self) -> None:
        try:
            self.gnos.stop()
        except Exception:
            pass

    # -- Eingabe -------------------------------------------------------
    @on(Input.Submitted, "#cmd")
    def _submitted(self, event: Input.Submitted) -> None:
        line = event.value
        event.input.value = ""
        self.gnos.submit(line)
        self._refresh_all(force=True)
        event.input.focus()

    def action_switch_window(self, number: int) -> None:
        if number > len(self.gnos.visible_windows()):
            return
        self.gnos.select_window(number)
        self._refresh_all(force=True)
        self.query_one("#cmd", Input).focus()

    def action_next_window(self) -> None:
        self.gnos.cycle_window(+1)
        self._refresh_all(force=True)
        self.query_one("#cmd", Input).focus()

    def action_prev_window(self) -> None:
        self.gnos.cycle_window(-1)
        self._refresh_all(force=True)
        self.query_one("#cmd", Input).focus()

    @on(Click, "#tabs")
    def _tab_click(self, event: Click) -> None:
        number = tab_at(self._tab_spans, event.x)
        if number is not None:
            self.action_switch_window(number)

    def action_monitor_up(self) -> None:
        if self.gnos.win.transport in ("review", "mheard"):
            self.query_one("#output", RichLog).scroll_page_up(animate=False)
            return
        self.gnos.adjust_monitor(+1)
        self._apply_monitor_height()
        self._refresh_all(force=True)

    def action_monitor_down(self) -> None:
        if self.gnos.win.transport in ("review", "mheard"):
            self.query_one("#output", RichLog).scroll_page_down(animate=False)
            return
        self.gnos.adjust_monitor(-1)
        self._apply_monitor_height()
        self._refresh_all(force=True)

    def copy_to_clipboard(self, text: str) -> None:
        """OSC 52 (Textual) und unter Windows zusaetzlich clip.exe: die
        klassische Windows-Konsole versteht OSC 52 nicht (seit 0.22.3)."""
        super().copy_to_clipboard(text)
        import sys
        if sys.platform.startswith("win"):
            import subprocess
            subprocess.run(["clip.exe"], input=text.encode("utf-16-le"), check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def action_ctrl_c(self) -> None:
        try:
            selection = self.screen.get_selected_text()
        except Exception:
            selection = None
        if selection:
            # Markierter Text: kopieren statt Eingabe loeschen/Beenden.
            self.copy_to_clipboard(selection)
            self.screen.clear_selection()
            self._hint = "copied"
            self._hint_until = time.time() + 2.0
            self._refresh_all(force=True)
            return
        inp = self.query_one("#cmd", Input)
        if inp.value:
            inp.value = ""
            return
        now = time.time()
        if now - self._last_ctrl < 1.5:
            self.exit()
            return
        self._last_ctrl = now
        self._hint = "Ctrl-C again to quit"
        self._hint_until = now + 2.0
        self._refresh_all(force=True)

    def action_quit_app(self) -> None:
        self.exit()

    # -- Anzeige -------------------------------------------------------
    def _apply_monitor_height(self) -> None:
        monitor = self.query_one("#monitor", RichLog)
        monitor.styles.height = max(4, min(30, self.gnos.monitor_height))
        # MeshCom-Client ohne Protokoll: Bereich ganz ausblenden (0.20.0).
        monitor.display = not self.gnos.monitor_hidden()

    def _tick(self) -> None:
        if not self.gnos.running:
            self.exit()
            return
        self.gnos.sound_ui = True
        if self.gnos.bell_pending:
            self.gnos.bell_pending = 0
            self.bell()
        self._keep_input_focus()
        inp = self.query_one("#cmd", Input)
        if inp.value.strip() and self.gnos.mode == "chat":
            self.gnos.notify_local_typing(self.gnos.win)
        if self.query_one("#monitor", RichLog).display == self.gnos.monitor_hidden():
            self._apply_monitor_height()          # "monitor on|off" im Betrieb
        self._refresh_all()

    def _keep_input_focus(self) -> None:
        inp = self.query_one("#cmd", Input)
        if self.focused is not inp and not self.screen_stack[1:]:
            inp.focus()

    def on_click(self, event: Click) -> None:
        self.call_after_refresh(self._keep_input_focus)

    def _refresh_all(self, force: bool = False) -> None:
        width = max(20, self.size.width)
        self.query_one("#prompt", Static).update(self.gnos.prompt())
        masked = self.gnos.input_masked()       # web passwd: verdeckt
        inp = self.query_one("#cmd", Input)
        if inp.password != masked:
            inp.password = masked
        self._refresh_status(width)
        self._refresh_tabs(width)
        self._refresh_output(force)
        self._refresh_monitor(width)

    def _refresh_status(self, width: int) -> None:
        app = self.gnos
        port = app.window_port(app.win)
        link = app.window_link(app.win)
        session = app.window_session(app.win)
        state = link.state if link else "n/a"
        tx = link.tx_frames if link else 0
        rx = link.rx_frames if link else 0
        multi = len([p for p in app.ports.values()
                     if getattr(p, "running", False)]) > 1
        port_tag = f"{port.name} " if multi else ""
        middle = (f"{port_tag}{state}  TX {tx}  RX {rx}  "
                  f"Mail {app.store.count_unread()}  "
                  f"Queue {app.store.count_pending()}")
        if session is not None and session.file_progress:
            middle = port_tag + app.file_progress_middle(width, port)
        elif app.notice and time.time() - app.notice_time < 8:
            middle = port_tag + app.notice
        elif app.simple_ui:
            middle = app.simple_status()
        else:
            telemetry = app.transport_telemetry(port)
            if telemetry:
                middle += f"  {telemetry}"
        status = f"A|{now_hms()}|{app.status_callsign()}|{middle}"
        if app.pending_invite:
            status += f"  [Convers {app.pending_invite.channel}: :join | :no]"
        elif app.pending_dm:
            status += f"  [{app.dm_status_text()}]"
        elif app.bridge_channel:
            status += f"  [HF bridge {app.bridge_channel}]"
        if self._hint and time.time() < self._hint_until:
            status += f"  [{self._hint}]"
        self.query_one("#status", Static).update(fit_status(status, width))

    def _refresh_tabs(self, width: int) -> None:
        mon = "" if self.gnos.monitor_hidden() else "PgUp/PgDn Monitor  "
        fill, self._tab_spans, _limit = tab_bar(self.gnos, width, mon)
        line = Text(fill)
        # Neue Nachricht: Reiter in allen Fenstern dezent hellgrau, ohne Blinken;
        # der Tastenhinweis rechts bleibt frei.
        for start, end, _number, new in self._tab_spans:
            if new:
                line.stylize("#1a1a1a on #b8b8b8", start, end)
        self.query_one("#tabs", Static).update(line)

    def _refresh_output(self, force: bool) -> None:
        width = max(20, self.size.width)
        win = self.gnos.win
        head = self.query_one("#chathead", Static)
        rule = "\u2500" * max(1, width - 1)
        head.update(Text(clean_text(ui_chat.header_text(win)), style="bold")
                    + Text("\n" + rule, style="dim"))
        event, style = ui_chat.event_text(win)
        self.query_one("#chatevent", Static).update(
            Text(clean_text(event), style=soft(style or "dim")))
        log = self.query_one("#output", RichLog)

        key = (win.index, win.seq, win.status, win.connected_at,
               win.event, width, win.scroll)
        if force or key != self._out_key:
            rows = ui_chat.build_rows(win, max(10, width - 2))
            log.clear()
            is_box = getattr(self.gnos, "_is_box_window", lambda w: False)(win)
            bright = ui_chat.bright_window(self.gnos, win)
            for item in rows[-400:]:
                text = " " * (1 + item.indent) + item.text[: max(1, width - 2 - item.indent)]
                text = clean_text(text)
                if item.kind == "sender":
                    style = soft(f"bold {item.color or 'white'}")
                elif item.kind == "sys":
                    style = (COLORS["bright"] if bright and item.tag in ui_chat.BRIGHT_TAGS
                             else TAG_STYLE.get(item.tag, ""))
                elif item.kind == "sep":
                    style = COLORS["dim"]
                else:
                    style = COLORS["bright"] if bright else ""
                try:
                    rich_text = Text(text, style=style)
                    if not is_box:
                        for start, end, url in find_urls(text):
                            rich_text.stylize(
                                Style(
                                    underline=True,
                                    color=COLORS["cyan"],
                                    link=url,
                                    meta={"@click": f"app.open_url('{url}')"},
                                ),
                                start,
                                end,
                            )
                    log.write(rich_text)
                except ValueError:
                    # Nie an einem Anzeigetext scheitern (NUL/Steuerzeichen).
                    pass
            if win.newest_first:
                log.scroll_home(animate=False)
            else:
                log.scroll_end(animate=False)
            self._out_key = key
        return

    def _refresh_monitor(self, width: int) -> None:
        height = max(4, min(30, self.gnos.monitor_height))
        entries = self.gnos.monitor_snapshot()[-height:]
        key = (height, tuple((e["ts"], e["text"]) for e in entries))
        if key == self._mon_key:
            return
        self._mon_key = key
        log = self.query_one("#monitor", RichLog)
        log.clear()
        if not entries:
            return
        for entry in entries:
            stamp = time.strftime("%H:%M:%S", time.localtime(entry["ts"]))
            marker = "[F]" if entry.get("fake") else "   "
            tag = monitor_tag(entry)
            if not tag:
                tag = "tx" if entry["dir"] == "TX" else "sys"
            line = f"{stamp} {marker} {entry['dir']:<3} {entry['text']}"
            cleaned = clean_text(line[: max(1, width - 1)])
            try:
                rich_text = Text(cleaned, style=TAG_STYLE.get(tag, ""))
                for start, end, url in find_urls(cleaned):
                    rich_text.stylize(
                        Style(
                            underline=True,
                            color=COLORS["cyan"],
                            link=url,
                            meta={"@click": f"app.open_url('{url}')"},
                        ),
                        start,
                        end,
                    )
                log.write(rich_text)
            except ValueError:
                pass
        log.scroll_end(animate=False)
