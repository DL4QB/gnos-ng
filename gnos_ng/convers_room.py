"""Convers-Raum unter eigenem Rufzeichen (``[convers] room_enabled``).

Wer das Raum-Rufzeichen (Standard ``<Call>-11``) anruft, ist sofort im
Convers-Kanal (Standard ``#gnos``) und kann schreiben.  Der Raum ist ein
weiterer Weg in denselben Kanal: Funk-Convers, Telnet und MeshCom-
Teilnehmer sehen sich gegenseitig.

Der Verlauf (hoechstens ``room_history_kb``) liegt in einer Textdatei und
uebersteht Neustarts.  ``/up`` blaettert seitenweise zurueck, ``/live``
kehrt zum laufenden Kanal zurueck.

Ping-Pong-Convers (``[convers] pingpong_host``, Betreiber 05.12.2026): wer im
Raum ist, wechselt mit ``/join <Nummer>`` in einen Kanal des conversd-Netzes;
gnos meldet ihn dort mit seinem Rufzeichen an (eigene Sitzung) und reicht die
Zeilen durch, ``/join #gnos`` bzw. ``/leave`` fuehrt zurueck.  Mit
``pingpong_channel`` ist der Raumkanal zusaetzlich dauerhaft unter dem
Raum-Rufzeichen mit diesem Kanal verbunden.

Alle Zustaende werden nur von EINEM Arbeits-Thread veraendert: Funkverbin-
dungen, Telnet und Zeitgeber legen Auftraege in eine Warteschlange.  So
koennen sich zwei gleichzeitig schreibende Verbindungen nie gegenseitig
sperren.
"""

from __future__ import annotations

import os
import queue
import re
import threading
import time
from pathlib import Path
from typing import Callable, Optional

from . import ax25
from . import convers as convmod
from .mailbox_box.conn import BusyConnection, clean, decode
from .mailbox_box.store import base_call

# "mailbox": so reichen auch aeltere gnos-Clients Zeilen mit "/" an die
# Gegenstelle weiter, statt sie als eigene Befehle zu deuten.
ROOM_CAPS = "caps=zlib,mailbox,room"
# Wartezeit auf das HELLO eines gnos-Clients, bevor der Raum Klartext (CR)
# schickt.  6 s reichten nicht: geht das erste I-Frame verloren, wiederholt
# der Client erst nach T1 (~11 s bei 2400 Bd, Befund Pi 04.12.2026).
HELLO_WAIT = 15.0
CLOSE_WAIT = 60.0
MAX_TEXT = 256          # Zeichen je Nachricht
MAX_STORED = 400        # Zeichen je Verlaufszeile (auch fremde Zugaenge)
JOIN_LINES = 3          # so viel Verlauf beim Betreten (mehr mit /up)
MAX_LINE = 1024
# Eine gnos-Gegenstelle trennt nach [station] chat_timeout (15 min) ohne
# Daten.  Lebenszeichen davor: ein PONG ohne vorheriges PING verwerfen alle
# Versionen kommentarlos (andere unbekannte Zeilen zeigten sie als Text).
KEEPALIVE = 600.0
KEEPALIVE_LINE = b"GNOS/1 PONG keep\n"
BACKLOG_HIGH = 16       # Rahmen unterwegs: Live-Zeilen auslassen
BACKLOG_LOW = 4
HELP = (
    "Einfach schreiben - alle im Kanal lesen mit.",
    "/up  eine Seite aelter     /live  zurueck zum laufenden Kanal",
    "/who wer ist da            /topic [Text]  Thema",
    "/me <Text>  Aktion         /msg <Name> <Text>  privat",
    "/quit  Verbindung beenden",
)
HINT = "Einfach schreiben. /up aelter, /live aktuell, /who, /help, /quit"
PP_HELP = (
    "/list  Kanaele im Ping-Pong-Convers   /join <Nr> oder /pp  dorthin wechseln",
)
PP_INSIDE = (
    "Ping-Pong-Convers: Einfach schreiben - alle im Kanal lesen mit.",
    "/join <Nr>  anderer Kanal     /gnos, /join #gnos oder /leave  zurueck in #gnos",
    "/who, /msg <Name> <Text> und andere /Befehle gehen an den Convers-Server.",
    "/quit  Verbindung beenden",
)
PP_MAX_CHANNEL = 32767
# Ping-Pong-Netz: "*** x@y joined/left channel N ..." gilt nur fuer Kanal N
_PP_PRESENCE = re.compile(r"\b(?:joined|left)\s+channel\s+(\d+)\b", re.I)
PP_REPEAT_WINDOW = 60.0  # s: gleiche Systemzeile nur einmal weiterreichen


def pp_presence_channel(body: str) -> Optional[int]:
    """Kanal einer Ping-Pong-Anwesenheitszeile (joined/left), sonst None."""
    m = _PP_PRESENCE.search(body or "")
    return int(m.group(1)) if m else None


class RepeatFilter:
    """Unterdrueckt dieselbe Zeile innerhalb von ``window`` Sekunden
    (das Ping-Pong-Netz meldet Abgaenge bei Linkausfall mehrfach)."""

    def __init__(self, window: float = PP_REPEAT_WINDOW, limit: int = 200) -> None:
        self.window = window
        self.limit = limit
        self._seen: dict[str, float] = {}

    def fresh(self, text: str, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        key = (text or "").strip().lower()
        last = self._seen.get(key)
        if last is not None and now - last < self.window:
            return False
        if len(self._seen) >= self.limit:
            self._seen = {k: t for k, t in self._seen.items() if now - t < self.window}
        self._seen[key] = now
        return True


def one_line(text: str) -> str:
    """Eine Zeile ohne Steuerzeichen, begrenzt - eine ueberlange Zeile von
    aussen verdraengte sonst den ganzen Verlauf."""
    return clean(text.replace("\n", " "))[:MAX_STORED]


# Teilnehmer-Chatzeile: <CALL> bzw. [Kanal] <CALL> (auch <kanal:call>)
# gefolgt von ':' oder '>'.  Alles andere (***, *-Zeilen, Tabellen, Hilfe,
# Begruessung, eingerueckte Fortsetzungen) ist Klartext und wird im Web
# nicht als Sprechblase gezeigt (Betreiber, Auftrag O1).
_CALL = r"[A-Z0-9]{1,3}[0-9][A-Z0-9]{1,4}(?:-[0-9]{1,2})?"
_TS = r"(?:\d{1,2}\.\d{1,2}(?:\.\d{2})?\s+\d{1,2}:\d{2}\s+)?"
_SPEAKER = "(?:<" + _CALL + ">|<[^<>]+:" + _CALL + ">|" + _CALL + ")"
_CHAT_RE = re.compile(
    "^" + _TS + r"(?:\[\S+?\]\s+)?" + _SPEAKER + r"\s*([:>])\s+",
    re.IGNORECASE,
)


def is_chat_line(text: str) -> bool:
    """True, wenn ``text`` eine Teilnehmer-Chatzeile ist (Sprechblase im Web):
    ``CALL: Text``, ``CALL> Text`` oder ``[Kanal] CALL> Text`` - sonst
    Klartext (System, Tabellen, Hilfe, Begruessung, Fortsetzungen)."""
    return bool(_CHAT_RE.match(clean(text).lstrip()))


class History:
    """Verlauf als Zeilenliste mit fortlaufender Nummer, in einer Datei."""

    def __init__(self, path: Path, limit_bytes: int, log=None) -> None:
        self.path = Path(path)
        self.limit = max(1024, limit_bytes)
        self.log = log
        self.lines: list[tuple[int, str]] = []
        self._next = 1
        self._size = 0
        self._file_size = 0
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            data = b""
        except OSError as exc:
            data = b""
            if log:
                log.warning("convers history not readable: %s", exc)
        for line in data.decode("utf-8", "replace").split("\n"):
            if line:
                self._append(line)
        self._file_size = len(data)
        # abgeschnittene letzte Zeile (Stromausfall) sauber abschliessen
        if data and not data.endswith(b"\n"):
            self._rewrite()

    def _append(self, line: str) -> None:
        self.lines.append((self._next, line))
        self._next += 1
        self._size += len(line.encode("utf-8")) + 1
        while self._size > self.limit and len(self.lines) > 1:
            _seq, old = self.lines.pop(0)
            self._size -= len(old.encode("utf-8")) + 1

    def add(self, text: str, now: Optional[float] = None) -> int:
        stamp = time.strftime("%d.%m %H:%M", time.localtime(now))
        line = f"{stamp} {one_line(text)}"
        self._append(line)
        raw = (line + "\n").encode("utf-8")
        try:
            # Datei darf etwas ueberlaufen, dann wird sie neu geschrieben.
            if self._file_size + len(raw) > self.limit + self.limit // 4:
                self._rewrite()
            else:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "ab") as handle:
                    handle.write(raw)
                self._file_size += len(raw)
        except OSError as exc:
            if self.log:
                self.log.warning("convers history not saved: %s", exc)
        return self.lines[-1][0]

    def _rewrite(self) -> None:
        data = "".join(line + "\n" for _seq, line in self.lines).encode("utf-8")
        temp = self.path.with_name(self.path.name + ".neu")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp.write_bytes(data)
            os.replace(temp, self.path)
            self._file_size = len(data)
        except OSError as exc:
            if self.log:
                self.log.warning("convers history not saved: %s", exc)

    def before(self, seq: int, count: int) -> list[tuple[int, str]]:
        """Die ``count`` Zeilen vor Nummer ``seq`` (aelteste zuerst)."""
        older = [item for item in self.lines if item[0] < seq]
        return older[-count:]

    def after(self, seq: int) -> list[tuple[int, str]]:
        return [item for item in self.lines if item[0] > seq]

    @property
    def last_seq(self) -> int:
        return self.lines[-1][0] if self.lines else 0

    @property
    def next_seq(self) -> int:
        return self._next


class Member:
    """Ein Teilnehmer am Raum (Funkverbindung oder Sysop an der Tastatur).

    ``io`` bietet ``send(lines)``, ``disconnect()`` und ``pending()``.
    """

    def __init__(self, room: "Room", call: str, io, timeout: float = 0.0) -> None:
        self.room = room
        self.call = call.strip().upper()
        self.nick = base_call(self.call)
        self.io = io
        self.timeout = timeout
        self.joined = False
        self.closed = False
        self.last_input = time.time()
        self.view: Optional[int] = None      # None = live, sonst Blaettern
        self.paused_at = 0                   # letzte Zeile beim ersten /up
        self.shown_from = 0                  # aelteste Zeile vom Empfang
        self.skipped = 0
        self.pp = None                       # Sitzung im Ping-Pong-Convers
        self._pp_repeat = RepeatFilter()     # gleiche ***-Zeilen nur einmal
        self.pp_channel: Optional[int] = None

    # -- Ausgabe ------------------------------------------------------------
    def say(self, *lines: str) -> None:
        if not self.closed and lines:
            self.io.send(list(lines))

    def echo(self, text: str) -> None:
        """Eigene Zeile an den Absender zurueckgeben, falls noetig (z. B. lokaler
        Sysop-Dialog ohne eigenes lokales Echo).  Funkverbindungen zeigen ihr
        Echo lokal an und bekommen kein Echo ueber Funk zurueck."""
        if getattr(self.io, "echo_enabled", False):
            self.say(text)

    def live(self, text: str) -> None:
        """Zeile aus dem Kanal; beim Blaettern und bei Stau nicht senden."""
        if self.closed or not self.joined or self.view is not None or self.pp is not None:
            return
        waiting = self.io.pending()
        if waiting > BACKLOG_HIGH:
            self.skipped += 1
            return
        if self.skipped and waiting <= BACKLOG_LOW:
            self.say(f"*** {self.skipped} Zeile(n) ausgelassen (langsame "
                     f"Verbindung) - /up zum Nachlesen")
            self.skipped = 0
        self.say(text)

    # -- Beginn und Ende ----------------------------------------------------
    def join(self) -> None:
        if self.joined or self.closed:
            return
        self.joined = True
        room = self.room
        pp_chan = room.pp_channel()
        if pp_chan is not None and room.pp_server() is not None:
            self.say(f"*** Convers {room.channel} auf {room.call} - willkommen, {self.nick}")
            self._pp_start(pp_chan)
            return
        recent = room.history.lines[-JOIN_LINES:]
        self.shown_from = recent[0][0] if recent else room.history.next_seq
        lines = [f"*** Convers {room.channel} auf {room.call} - willkommen, {self.nick}",
                 f"*** Im Kanal: {', '.join(room.who(without=self)) or 'noch niemand'}"]
        if room.topic:
            lines.append(f"*** Thema: {room.topic}")
        lines.append(f"*** {HINT}")
        if recent:
            lines += ["--- bisher ---", *(line for _s, line in recent), "--- live ---"]
        self.say(*lines)
        if room.pp_configured():
            if room.pp_server() is None:
                self.say("*** HAMNET nicht erreichbar.")
            elif pp_chan is None:
                self.say(f"*** Kein Ping-Pong-Standardkanal konfiguriert - du bist im lokalen Kanal {room.channel}. (/join <Nr>)")
        room.presence(self, "ist da")

    def leave(self) -> None:
        if self.closed:
            return
        self.closed = True
        self._pp_stop()
        if self.joined:
            self.room.presence(self, "ist gegangen")

    # -- Eingabe ------------------------------------------------------------
    def line(self, text: str) -> None:
        if self.closed:
            return
        self.last_input = time.time()
        self.join()
        text = clean(text).strip()
        if not text or text in ("\x1a",):
            return
        if self.pp is not None:
            self._pp_input(text)
            return
        if not text.startswith("/"):
            self._post(text)
            return
        if text.startswith("//"):
            self._post(text[1:])
            return
        word, _, rest = text[1:].partition(" ")
        word, rest = word.lower(), rest.strip()
        if word in ("up", "u"):
            self.up()
        elif word in ("live", "l"):
            self.back_to_live()
        elif word in ("who", "w", "names"):
            self.say(f"*** Im Kanal: {', '.join(self.room.who()) or 'niemand'}")
        elif word == "topic":
            if rest:
                self.room.set_topic(self, rest[:MAX_TEXT])
            else:
                self.say(f"*** Thema: {self.room.topic or '(keins)'}")
        elif word == "me":
            if rest:
                self.room.action(self, rest[:MAX_TEXT])
        elif word == "msg":
            target, _, message = rest.partition(" ")
            if not target or not message.strip():
                self.say("*** /msg <Name> <Text>")
            elif not self.room.private(self, target, message.strip()[:MAX_TEXT]):
                self.say(f"*** {target.upper()} ist nicht da (/who)")
        elif word in ("join", "j") and rest.strip().isdigit():
            if self.room.pp_server():
                self._pp_start(int(rest.strip()))
            elif self.room.pp_configured():
                self.say("*** HAMNET nicht erreichbar.")
            else:
                self.say("*** Hier gibt es nur den Raum " + self.room.channel)
        elif word == "gnos" or (word in ("join", "j") and rest.strip().lower() in ("", self.room.channel.lower())):
            self.say(f"*** Du bist im Raum {self.room.channel}.")
        elif word == "pp":
            pp_chan = self.room.pp_channel()
            if not self.room.pp_configured():
                self.say(f"*** Hier gibt es nur den Raum {self.room.channel}")
            elif self.room.pp_server() is None:
                self.say("*** HAMNET nicht erreichbar.")
            elif pp_chan is None:
                self.say("*** Kein Ping-Pong-Standardkanal konfiguriert - /join <Nr>")
            else:
                self._pp_start(pp_chan)
        elif word in ("join", "j"):
            self.say("*** /join <Nummer> wechselt in einen Ping-Pong-Kanal" if self.room.pp_configured()
                     else "*** Hier gibt es nur den Raum " + self.room.channel)
        elif word == "list" and self.room.pp_configured():
            self.room.pp_list(self)
        elif word in ("help", "h", "?"):
            self.say(*HELP)
            if self.room.pp_configured():
                self.say(*PP_HELP)
        elif word in ("quit", "q", "bye", "exit", "leave"):
            self.say("73!")
            self.leave()
            self.io.disconnect()
        else:
            self.say(f"*** Unbekannter Befehl /{word[:12]} - /help")

    # -- Ping-Pong-Convers ----------------------------------------------------
    def _pp_start(self, channel: int) -> None:
        if channel > PP_MAX_CHANNEL:
            self.say(f"*** Kanal 0..{PP_MAX_CHANNEL}")
            return
        server = self.room.pp_server()
        if server is None:
            return
        from .pingpong import PPSession
        host, port = server
        self.pp_channel = channel
        session = PPSession(host, port, self.nick.lower(), channel,
                            on_line=lambda *a: self.room.post(self._pp_line, session, *a),
                            on_state=lambda st, det: self.room.post(self._pp_state, session, st, det),
                            log=self.room.log)
        self.pp = session
        self.say(f"*** Verbinde mit Ping-Pong-Convers {host}, Kanal {channel} ...")
        self.room.pp_presence(self, f"wechselt in Ping-Pong-Kanal {channel}")
        session.start()

    def _pp_stop(self, back: bool = False, why: str = "") -> None:
        session, self.pp = self.pp, None
        if session is None:
            return
        try:
            session.stop()
        except Exception:
            pass
        if back and not self.closed:
            self.say(f"*** {why or 'Ping-Pong-Convers verlassen'} - zurueck im Raum {self.room.channel}")
            self.room.pp_presence(self, "ist zurueck im Raum")

    def _pp_input(self, text: str) -> None:
        if text.startswith("/") and not text.startswith("//"):
            word, _, rest = text[1:].partition(" ")
            word, rest = word.lower(), rest.strip()
            if word in ("leave", "gnos") or (word in ("join", "j") and rest.lower()
                                             in (self.room.channel.lower(), "gnos", "")):
                self._pp_stop(back=True)
                return
            if word in ("join", "j") and rest.isdigit():
                if int(rest) > PP_MAX_CHANNEL:
                    self.say(f"*** Kanal 0..{PP_MAX_CHANNEL}")
                    return
                self.pp_channel = int(rest)
                self.pp.join(int(rest))
                return
            if word == "pp":
                pp_chan = self.room.pp_channel()
                if rest.isdigit():
                    ch = int(rest)
                    if ch > PP_MAX_CHANNEL:
                        self.say(f"*** Kanal 0..{PP_MAX_CHANNEL}")
                        return
                    self.pp_channel = ch
                    self.pp.join(ch)
                elif pp_chan is not None and self.pp_channel != pp_chan:
                    self.pp_channel = pp_chan
                    self.pp.join(pp_chan)
                else:
                    self.say(f"*** Du bist im Ping-Pong-Kanal {self.pp_channel}.")
                return
            if word in ("help", "h", "?"):
                self.say(*PP_INSIDE)
                return
            if word in ("quit", "q", "bye", "exit"):
                self.say("73!")
                self.leave()
                self.io.disconnect()
                return
        elif text.startswith("//"):
            text = text[1:]
        if not self.pp.send(text[:MAX_TEXT]):
            self.say("*** Noch nicht verbunden - einen Moment.")
        elif not text.startswith("/"):
            self.echo(f"{self.nick}> {text[:MAX_TEXT]}")

    def _pp_line(self, session, kind: str, nick: str, channel: str, body: str) -> None:
        if session is not self.pp or self.closed:
            return
        if kind == "msg":
            # aktueller Kanal ohne Vorsatz (Web zeigt dann eine Sprechblase)
            prefix = f"[{channel}] " if channel and channel != str(self.pp_channel) else ""
            line = f"{prefix}{nick.upper()}> {body}"
        elif kind == "priv":
            line = f"*privat* {nick.upper()}> {body}"
        elif kind == "sys":
            chan = pp_presence_channel(body)
            if chan is not None and chan != self.pp_channel:
                return                      # Kommen/Gehen in fremden Kanaelen
            if not self._pp_repeat.fresh(body):
                return
            line = f"*** {body}"
        elif kind == "cont":
            line = f"    {body}"
        else:
            line = body
        if line.strip():
            self.say(one_line(line) if kind != "cont" else line[:MAX_STORED])

    def _pp_state(self, session, state: str, detail: str) -> None:
        if session is not self.pp or self.closed:
            return
        if state == "connected":
            self.say(f"*** Im Ping-Pong-Convers, Kanal {self.pp_channel}. /help, zurueck mit /gnos oder /leave")
        else:
            if self.room.pp_configured() and self.room.pp_server() is None:
                reason = "HAMNET nicht erreichbar"
            elif detail:
                reason = f"Ping-Pong-Verbindung beendet ({detail})"
            else:
                reason = "Ping-Pong-Verbindung beendet"
            self._pp_stop(back=True, why=reason)

    def _post(self, text: str) -> None:
        if self.view is not None:
            self.back_to_live()            # wer schreibt, ist wieder live
        self.room.message(self, text[:MAX_TEXT])

    # -- Blaettern ------------------------------------------------------------
    def up(self) -> None:
        history, count = self.room.history, self.room.page_lines
        if self.view is None:
            end = self.shown_from
            self.paused_at = history.last_seq
            # Seit dem Empfang kam viel Neues: davor ansetzen.
            if len(history.after(self.shown_from - 1)) > 2 * count:
                end = history.lines[-count][0]
        else:
            end = self.view
        page = history.before(end, count)
        if not page:
            self.say("*** Anfang des Verlaufs erreicht." +
                     (" /live zurueck" if self.view is not None else ""))
            return
        self.view = page[0][0]
        older = history.before(self.view, 1)
        self.say(f"--- aelter: {len(page)} Zeilen ---",
                 *(line for _s, line in page),
                 "--- /up noch aelter, /live zurueck ---" if older
                 else "--- Anfang des Verlaufs, /live zurueck ---")

    def back_to_live(self) -> None:
        if self.view is None:
            self.say("*** Du bist schon live.")
            return
        self.view = None
        missed = self.room.history.after(self.paused_at)
        count = self.room.page_lines
        lines = [f"--- wieder live, {len(missed)} neue Zeile(n) ---"]
        lines += [line for _s, line in missed[-count:]]
        self.say(*lines)

    def tick(self, now: float) -> None:
        if self.closed or not self.joined or self.timeout <= 0:
            return
        if now - self.last_input >= self.timeout:
            self.say(f"Zeit abgelaufen ({round(self.timeout / 60)} Min. ohne "
                     f"Eingabe). 73!")
            self.leave()
            self.io.disconnect()


class Room:
    """Der Raum: Teilnehmer, Verlauf und die Warteschlange.

    ``bridge`` verbindet mit den anderen Wegen in den Kanal:
    ``publish(kind, nick, text)``, ``private(sender, target, text) -> bool``
    und ``others() -> list[str]``.
    """

    def __init__(self, call: str, channel: str, history: History, bridge,
                 page_lines: int = 15, log=None) -> None:
        self.call = call
        self.channel = channel
        self.history = history
        self.bridge = bridge
        self.page_lines = max(3, page_lines)
        self.log = log
        self.topic = ""
        self.members: list[Member] = []
        self._queue: "queue.Queue" = queue.Queue(maxsize=1024)
        self._closing = threading.Event()
        self._post_lock = threading.Lock()
        self._thread = threading.Thread(target=self._run, name="convers-room",
                                        daemon=True)
        self._thread.start()

    # -- Warteschlange -------------------------------------------------------
    def post(self, func: Callable, *args) -> bool:
        # Die letzten Plaetze fuer Steuerereignisse reservieren.
        control = func in (self.add, self.remove, self.pp_kick_all) or getattr(
            func, "__name__", "") in ("join", "_pp_stop", "_pp_state")
        with self._post_lock:
            if self._closing.is_set():
                return False
            limit = self._queue.maxsize - (0 if control else 32)
            if self._queue.qsize() < limit:
                self._queue.put_nowait((func, args))
                return True
        if self.log:
            self.log.warning("Convers queue full: %s", func)
        return False

    def _run(self) -> None:
        while True:
            if self._closing.is_set() and self._queue.empty():
                return
            item = self._queue.get()
            try:
                if item is None:
                    return
                item[0](*item[1])
            except Exception:
                if self.log:
                    self.log.exception("convers room")
            finally:
                self._queue.task_done()

    def drain(self, timeout: float = 5.0) -> bool:
        """Warten, bis alles abgearbeitet ist (nicht aus dem Raum-Thread)."""
        done = threading.Event()
        return self.post(done.set) and done.wait(timeout)

    def stop(self) -> None:
        with self._post_lock:
            self._closing.set()
            try:
                self._queue.put_nowait(None)
            except queue.Full:
                pass
        self._thread.join(5.0)

    # -- ab hier nur im Raum-Thread -----------------------------------------
    def add(self, member: Member) -> None:
        self.members.append(member)

    def remove(self, member: Member) -> None:
        member.leave()
        if member in self.members:
            self.members.remove(member)

    def nicks(self) -> list[str]:
        return sorted({m.nick for m in list(self.members)
                       if m.joined and not m.closed and m.pp is None})

    def who(self, without: Optional[Member] = None) -> list[str]:
        names = {m.nick for m in self.members
                 if m.joined and not m.closed and m is not without and m.pp is None}
        names.update(self.bridge.others())
        return sorted(names)

    # -- Ping-Pong-Convers ----------------------------------------------------
    def pp_server(self):
        """(host, port) des Ping-Pong-Convers oder None."""
        get = getattr(self.bridge, "pp_server", None)
        return get() if callable(get) else None

    def pp_channel(self) -> Optional[int]:
        """Vorgegebener Ping-Pong-Kanal oder None."""
        get = getattr(self.bridge, "pp_channel", None)
        return get() if callable(get) else None

    def pp_configured(self) -> bool:
        """True, wenn ein Ping-Pong-Server konfiguriert ist."""
        get = getattr(self.bridge, "pp_configured", None)
        return bool(get()) if callable(get) else bool(self.pp_server())

    def pp_kick_all(self, why: str) -> None:
        """Alle Ping-Pong-Teilnehmer in den lokalen Raum zurueckholen."""
        for member in list(self.members):
            if member.pp is not None and not member.closed:
                member._pp_stop(back=True, why=why)

    def pp_presence(self, member: Member, what: str) -> None:
        self._deliver(f"*** {member.nick} {what}", member)

    def pp_list(self, member: Member) -> None:
        """Kanaele mit Teilnehmern (ohne Anmeldung abgefragt, im Hintergrund)."""
        server = self.pp_server()
        if server is None:
            if self.pp_configured():
                member.say("*** HAMNET nicht erreichbar.")
            return
        member.say(f"*** Frage {server[0]} nach den Kanaelen ...")

        def work() -> None:
            from .pingpong import online_channels
            try:
                chans = online_channels(*server)
            except OSError as exc:
                self.post(member.say, f"*** Ping-Pong-Convers nicht erreichbar ({exc})")
                return
            lines = [f"*** Kanal {ch}: {', '.join(n.upper() for n in names)}"
                     for ch, names in sorted(chans.items())] or ["*** Niemand online."]
            lines.append("*** Wechseln mit /join <Nr>, zurueck mit /leave")
            self.post(member.say, *lines)

        threading.Thread(target=work, name="pp-list", daemon=True).start()

    def _deliver(self, text: str, exclude: Optional[Member] = None) -> None:
        for member in list(self.members):
            if member is not exclude:
                member.live(text)

    def external(self, text: str, store: bool = True) -> None:
        """Zeile von ausserhalb (Funk-Convers, Telnet, MeshCom)."""
        text = one_line(text)
        if store:
            self.history.add(text)
        self._deliver(text)

    def message(self, member: Member, text: str) -> None:
        line = f"{member.nick}> {text}"
        self.history.add(line)
        member.echo(line)
        self._deliver(line, member)
        self.bridge.publish("msg", member.nick, text)

    def action(self, member: Member, text: str) -> None:
        line = f"* {member.nick} {text}"
        self.history.add(line)
        member.echo(line)
        self._deliver(line, member)
        self.bridge.publish("action", member.nick, text)

    def set_topic(self, member: Member, text: str) -> None:
        self.topic = text
        line = f"*** Thema ({member.nick}): {text}"
        self.history.add(line)
        self._deliver(line)
        self.bridge.publish("topic", member.nick, text)

    def presence(self, member: Member, what: str) -> None:
        self._deliver(f"*** {member.nick} {what}", member)
        self.bridge.publish("join" if what == "ist da" else "leave", member.nick, "")

    def private_to_member(self, sender: str, target: str, text: str) -> bool:
        found = False
        for member in self.members:
            if member.joined and not member.closed and member.nick == base_call(target):
                member.say(f"*privat* {sender}> {text}")
                found = True
        return found

    def private(self, member: Member, target: str, text: str) -> bool:
        sent = (self.private_to_member(member.nick, target, text)
                or self.bridge.private(member.nick, target, text))
        if sent:
            member.echo(f"*privat an {base_call(target)}* {text}")
        return sent



class RoomConnection:
    """Eine Funkverbindung zum Raum.

    ``link``: ``send(bytes)``, ``connected()``, ``pending()``,
    ``disconnect()``.  Dieselbe Schnittstelle wie eine Mailbox-Verbindung
    (``feed``, ``tick``, ``closed``), damit die Anbindung dieselbe ist.
    """

    def __init__(self, room: Room, call: str, link, timeout: float,
                 hello_wait: float = HELLO_WAIT) -> None:
        self.room = room
        self.link = link
        self.call = call.upper()
        self.started = time.time()
        self.hello_wait = hello_wait
        self.gnos = False
        self.closing = 0.0
        self.dead = False
        self.last_sent = time.time()
        self._buf = b""
        self._skip_lf = False
        self.member = Member(room, call, self, timeout)
        room.post(room.add, self.member)

    # -- io des Teilnehmers (Raum-Thread) -----------------------------------
    def send(self, lines) -> None:
        if self.dead:
            return
        if self.gnos:
            data = "".join(f"GNOS/1 CHAT {clean(l)}\n" for l in lines)
        else:
            data = "".join(f"{clean(l)}\r" for l in lines)
        self.last_sent = time.time()
        self.link.send(data.encode("utf-8", "replace"))

    def pending(self) -> int:
        return self.link.pending()

    def disconnect(self) -> None:
        if not self.closing:
            self.closing = time.time()

    # -- Eingang (Thread der Funkverbindung) --------------------------------
    def feed(self, data: bytes) -> None:
        if self.dead or self.closing:
            return
        self._buf += data
        while self._buf:
            if self._skip_lf:
                self._skip_lf = False
                if self._buf[:1] == b"\n":
                    self._buf = self._buf[1:]
                    continue
            ends = [i for i in (self._buf.find(b"\r"), self._buf.find(b"\n"))
                    if i >= 0]
            if not ends:
                if len(self._buf) > MAX_LINE * 4:
                    self._buf = b""
                return
            end = min(ends)
            self._skip_lf = self._buf[end:end + 1] == b"\r"
            line, self._buf = self._buf[:end], self._buf[end + 1:]
            self._line(line[:MAX_LINE])

    def _line(self, raw: bytes) -> None:
        post = self.room.post
        if not raw.startswith(b"GNOS/1 "):
            post(self.member.line, decode(raw))
            return
        cmd, _, rest = raw[7:].partition(b" ")
        cmd, arg = cmd.upper(), decode(rest)
        if cmd == b"HELLO":
            post(self._hello)
        elif cmd == b"CHAT":
            if not self.gnos:
                # Verspaeteter/verlorener HELLO: erste GNOS-Chatzeile weist
                # die Gegenstelle als gnos aus und holt HELLO (caps=mailbox)
                # nach, damit /who und alle /-Befehle ankommen.
                post(self._hello)
            post(self.member.line, arg)
        elif cmd == b"PING":
            self.link.send(f"GNOS/1 PONG {arg.strip()}\n".encode())
        elif cmd == b"FILE":
            tid = arg.split()[0] if arg.split() else ""
            if tid:
                self.link.send(f"GNOS/1 FACK {tid} ERR "
                               f"{_b64('keine Dateien im Convers')}\n".encode())

    def _hello(self) -> None:
        if not self.gnos:
            self.gnos = True
            self.link.send(f"GNOS/1 HELLO {self.room.call} convers "
                           f"{ROOM_CAPS}\n".encode())
        self.member.join()

    # -- Zeit und Ende -------------------------------------------------------
    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if self.dead:
            return
        if self.closing:
            if not self.link.pending() or now - self.closing > CLOSE_WAIT:
                self.link.disconnect()
            return
        if not self.member.joined and now - self.started >= self.hello_wait:
            self.room.post(self.member.join)
        if (self.gnos and self.member.joined and now - self.last_sent >= KEEPALIVE
                and not self.link.pending()):
            self.last_sent = now
            self.link.send(KEEPALIVE_LINE)
        self.room.post(self.member.tick, now)

    def closed(self) -> None:
        if not self.dead:
            self.dead = True
            self.room.post(self.room.remove, self.member)


def _b64(text: str) -> str:
    from .files import b64e
    return b64e(text.encode("utf-8"))


class _SysopIO:
    gnos = True
    echo_enabled = True

    def __init__(self, app, win) -> None:
        self.app, self.win = app, win
        self.done = False

    def send(self, lines) -> None:
        for line in lines:
            text = clean(line)
            self.win.add_chat(self.app.cfg.room_call, text, own=False,
                              plain=not is_chat_line(text))

    def pending(self) -> int:
        return 0

    def disconnect(self) -> None:
        self.done = True


class _Bridge:
    """Raum -> andere Wege in den Kanal (laeuft im Raum-Thread)."""

    def __init__(self, app) -> None:
        self.app = app

    def publish(self, kind: str, nick: str, text: str) -> None:
        self.app._room_publish(kind, nick, text)

    def private(self, sender: str, target: str, text: str) -> bool:
        return self.app._room_private_out(sender, target, text)

    def others(self) -> list[str]:
        return self.app._room_other_nicks()

    def pp_server(self):
        return self.app._pp_server()

    def pp_channel(self):
        return self.app._pp_channel()

    def pp_configured(self) -> bool:
        return self.app._pp_configured()


class ConversRoomMixin:
    """Anbindung an ``GnosApp``; steht vor ``MailboxMixin``."""

    def _init_room(self) -> None:
        self._room_obj: Optional[Room] = None
        self._room_stopped = False
        self._room_lock = threading.RLock()
        self._sysop_room = None            # (Member, _SysopIO)
        self._pp_bridge = None             # Raumkanal <-> Ping-Pong-Kanal
        self._hamnet_watch = None

    def convers_room(self) -> Optional[Room]:
        if not self.cfg.room_enabled or self._room_stopped:
            return None
        with self._room_lock:
            if self._room_obj is None:
                history = History(self.cfg.room_history_path,
                                  self.cfg.getint("convers", "room_history_kb", 50)
                                  * 1024, log=self.log)
                self._room_obj = Room(
                    self.cfg.room_call, self.cfg.room_channel, history,
                    _Bridge(self),
                    page_lines=self.cfg.getint("convers", "room_page_lines", 15),
                    log=self.log)
                self._start_hamnet_watch()
                self._pp_bridge_start()
            return self._room_obj

    # -- Funk ----------------------------------------------------------------
    def _is_room_call(self, call: str) -> bool:
        if not self.cfg.room_enabled:
            return False
        try:
            return ax25.parse_call(call) == ax25.parse_call(self.cfg.room_call)
        except ValueError:
            return False

    def _is_room_connect(self, info: dict, port) -> bool:
        if not self.cfg.room_enabled:
            return False
        if self._has_cap("vara", port):
            return self._is_room_call(info.get("dst", "") or "-")
        local = getattr(self.link, "local", None)
        return local is not None and self._is_room_call(str(local))

    def _room_connected(self, peer: str, port) -> None:
        from .mailbox_box.mixin import _LinkIO
        port = port or self._ctx_port()
        if isinstance(port, str):
            port = self.ports.get(port) or self._default_port()
        io = _LinkIO(self, port, getattr(self._local, "slot", 0), self.link)
        self.link_purpose = "box"        # kein Chatfenster, kein Chat-Timeout
        used = sum(1 for _p, _s, c in self._box_slots()
                   if isinstance(c, RoomConnection))
        limit = max(1, self.cfg.getint("convers", "room_max_sessions", 5))
        if used >= limit:
            self.log.info("convers room: %s rejected - busy (%d/%d)", peer, used, limit)
            busy = BusyConnection(io, used, limit, "Convers")
            self.box = busy
            return
        try:
            room = self.convers_room()
        except Exception:
            self.log.exception("convers room not usable")
            room = None
        if room is None:
            self.link.disconnect()
            return
        self.box = RoomConnection(
            room, peer, io,
            max(0.0, self.cfg.getfloat("convers", "room_timeout_min", 60.0)) * 60)
        if hasattr(self, "_stats_daily"):
            self._stats_daily("conn_convers")
        self.log.info("convers room: connect %s [%s]", peer, port.name)
        # Nur im Monitor: kein Fenster, schon gar nicht ein laufender Chat.
        self._log_monitor("SYS", None, error=f"Convers room: {peer} connected "
                                             f"({used + 1}/{limit})")

    def _box_disconnected(self, peer: str, reason: str) -> None:
        conn = self.box
        if isinstance(conn, RoomConnection):
            conn.closed()
            self.log.info("convers room: disconnect %s (%s)", conn.call,
                          reason or "disconnected")
            self._log_monitor("SYS", None,
                              error=f"Convers room: {conn.call} disconnected")
        super()._box_disconnected(peer, reason)

    # -- Kanal -> Raum ----------------------------------------------------------
    def _room_feed(self, channel: str, text: str, store: bool = True) -> None:
        """Zeile aus Funk-Convers, Telnet oder MeshCom in den Raum geben."""
        if not self.cfg.room_enabled or (channel or "").lower() != self.cfg.room_channel:
            return
        room = self.convers_room()
        if room is not None:
            room.post(room.external, text, store)
            if store and not text.lstrip().startswith("***"):
                self._pp_bridge_send(text)

    # -- Ping-Pong-Convers ---------------------------------------------------------
    def _start_hamnet_watch(self) -> None:
        if self._hamnet_watch is not None or self._room_stopped:
            return
        host = self.cfg.get("convers", "pingpong_host", "").strip()
        if not host:
            return
        from .hamnetwatch import HamnetWatch
        port = self.cfg.getint("convers", "pingpong_port", 3600)
        backup = self.cfg.get("convers", "pingpong_backup", "").strip()
        watch = HamnetWatch(
            host, port, backup,
            log=self.log,
            on_monitor=lambda msg: self._log_monitor("SYS", None, error=msg),
            on_change=self._on_hamnet_change,
        )
        self._hamnet_watch = watch
        watch.start()

    def _pp_configured(self) -> bool:
        return bool(self.cfg.get("convers", "pingpong_host", "").strip())

    def _pp_channel(self) -> Optional[int]:
        chan = self.cfg.get("convers", "pingpong_channel", "").strip()
        return int(chan) if chan.isdigit() else None

    def _pp_server(self):
        host = self.cfg.get("convers", "pingpong_host", "").strip()
        if not host:
            return None
        watch = self._hamnet_watch
        if watch is not None and watch.enabled:
            return watch.active_target()
        return host, self.cfg.getint("convers", "pingpong_port", 3600)

    def _on_hamnet_change(self, available: bool, target) -> None:
        if self._room_stopped:
            return
        room = self._room_obj
        if not available and room is not None:
            room.post(room.pp_kick_all, "HAMNET nicht erreichbar")
        bridge = self._pp_bridge
        if not available or target is None:
            if bridge is not None:
                self._pp_bridge = None
                bridge.stop()
            return
        if bridge is not None and (bridge.host, bridge.port) == target:
            return
        if bridge is not None:
            self._pp_bridge = None
            bridge.stop()
        self._pp_bridge_start()

    def _pp_bridge_start(self) -> None:
        """Raumkanal dauerhaft mit ``pingpong_channel`` verbinden (Raum-Rufzeichen)."""
        server = self._pp_server()
        chan = self.cfg.get("convers", "pingpong_channel", "").strip()
        if server is None or not chan.isdigit() or self._pp_bridge is not None:
            return
        from .pingpong import PPSession
        name = self.cfg.room_call.lower()
        self._pp_bridge = PPSession(server[0], server[1], name, int(chan),
                                    on_line=self._pp_bridge_line,
                                    on_state=self._pp_bridge_state,
                                    log=self.log, reconnect=True)
        self._pp_bridge.start()

    def _pp_bridge_send(self, text: str) -> None:
        bridge = self._pp_bridge
        if bridge is not None:
            bridge.send(text)

    def _pp_bridge_state(self, state: str, detail: str) -> None:
        server = self._pp_server() or ("?", 0)
        chan = self.cfg.get("convers", "pingpong_channel", "")
        text = (f"Ping-Pong convers {server[0]} channel {chan}: connected" if state == "connected"
                else f"Ping-Pong convers {server[0]}: {state} {detail}".rstrip())
        self.log.info("%s", text)
        self._log_monitor("SYS", None, error=text)
        if state == "connected":
            topic = self.cfg.get("convers", "pingpong_topic", "").strip()
            if topic:
                self._pp_bridge_send(f"/topic {topic}")

    def _pp_bridge_line(self, kind: str, nick: str, channel: str, body: str) -> None:
        """Zeile aus dem Ping-Pong-Kanal in den Raumkanal (alle Wege)."""
        room = self._room_obj
        if room is None or not body.strip():
            return
        own = self.cfg.room_call.lower()
        if kind == "msg" and nick.lower() != own:
            nick = nick.upper()
            room.post(room.external, f"{nick}> {body}")
            self._room_publish("msg", nick, body, to_pp=False)
        elif kind == "sys" and not body.lower().startswith(own + "@"):
            chan = pp_presence_channel(body)
            want = self.cfg.get("convers", "pingpong_channel", "").strip()
            # nur Kommen/Gehen im eigenen Kanal, jede Meldung nur einmal
            if chan is None or str(chan) != want:
                return
            rep = getattr(self, "_pp_bridge_repeat", None)
            if rep is None:
                rep = self._pp_bridge_repeat = RepeatFilter()
            if rep.fresh(body):
                room.post(room.external, f"*** {body}", False)


    def _room_private_in(self, sender: str, target: str, text: str) -> bool:
        """Private Zeile von aussen an einen Teilnehmer im Raum."""
        room = self._room_obj
        if room is None or base_call(target) not in room.nicks():
            return False
        return room.post(room.private_to_member, sender, target, text)

    def _room_nicks(self, channel: str) -> list[str]:
        room = self._room_obj
        if room is None or channel != room.channel:
            return []
        return room.nicks()

    # -- Raum -> Kanal (Raum-Thread) ---------------------------------------------
    def _room_other_nicks(self) -> list[str]:
        channel = self.cfg.room_channel
        names = set(self._convers_member_nicks(channel, room=False))
        if self.telnet:
            names.update(n.upper() for n in self.telnet.who(channel))
        return sorted(names)

    def _room_publish(self, kind: str, nick: str, text: str, to_pp: bool = True) -> None:
        channel = self.cfg.room_channel
        if to_pp and kind == "msg":
            self._pp_bridge_send(f"{nick}> {text}")
        elif to_pp and kind == "action":
            self._pp_bridge_send(f"* {nick} {text}")
        builders = {"msg": lambda: convmod.msg_line(channel, nick, text),
                    "action": lambda: convmod.action_line(channel, nick, text),
                    "topic": lambda: convmod.topic_line(channel, text),
                    "join": lambda: convmod.join_line(channel, nick),
                    "leave": lambda: convmod.leave_line(channel, nick)}
        shown = {"msg": f"[{channel}] {nick}> {text}",
                 "action": f"[{channel}] * {nick} {text}",
                 "topic": f"[{channel}] Topic: {text or '(leer)'}",
                 "join": f"[{channel}] *** {nick} has joined",
                 "leave": f"[{channel}] *** {nick} has left"}[kind]
        self._convers_seen(channel, kind.upper(), nick, text, source="room")
        ports = self._convers_ports_in_channel(channel)
        if ports:
            if kind == "topic":
                for port in ports:
                    port.session.convers.topic = text
            with self.port_context(ports[0]):
                if kind in ("msg", "action"):
                    self._chat_add(self._convers_win(), shown, "rx")
                else:
                    self._convers_win().add(shown, "info")
                self._convers_forward(channel, builders[kind]())
        if self.telnet:
            self.telnet.broadcast(shown, channel)
        if self.mesh_convers and getattr(self, "_mesh_convers_channel", "") == channel:
            self._mesh_convers_out(shown)
        self._log_monitor("SYS", None, error=f"Room {shown}")

    def _room_private_out(self, sender: str, target: str, text: str) -> bool:
        channel = self.cfg.room_channel
        line = f"[{channel}] *private* {sender}> {text}"
        if self.telnet and self.telnet.send_to_nick(target, line):
            return True
        if self._mesh_convers_priv(target, line):
            return True
        ports = self._convers_target_ports(channel, target)
        if ports:
            with self.port_context(ports[0]):
                self._convers_forward(
                    channel, convmod.priv_line(channel, sender, target, text),
                    targets=ports)
            return True
        return False

    # -- Sysop an der Tastatur --------------------------------------------
    def open_room(self) -> None:
        if not self.cfg.room_enabled:
            self.system("Convers room is off - set [convers] room_enabled = yes "
                        "and restart.", "warn")
            return
        if self._sysop_room is not None:
            self.set_active(self._sysop_room[1].win.index - 1)
            return
        room = self.convers_room()
        win = self._new_box_window(self.cfg.room_call)
        self.set_active(win.index - 1)
        io = _SysopIO(self, win)
        member = Member(room, self.cfg.base_call, io)
        self._sysop_room = (member, io)
        room.post(room.add, member)
        room.post(member.join)
        room.drain()

    def _room_window_active(self) -> bool:
        return self._sysop_room is not None and self.win is self._sysop_room[1].win

    def _is_box_window(self, win) -> bool:
        if self._sysop_room is not None and win is self._sysop_room[1].win:
            return True
        return super()._is_box_window(win)

    def _box_window_active(self) -> bool:
        return self._room_window_active() or super()._box_window_active()

    def box_input(self, line: str) -> None:
        if not self._room_window_active():
            super().box_input(line)
            return
        member, io = self._sysop_room
        io.win.ensure_sep()
        member.room.post(member.line, line)
        member.room.drain()
        if io.done:
            self.close_room()

    def close_box(self) -> None:
        if self._room_window_active():
            self.close_room()
        else:
            super().close_box()

    def close_room(self) -> None:
        if self._sysop_room is None:
            return
        member, io = self._sysop_room
        self._sysop_room = None
        member.room.post(member.room.remove, member)
        win = io.win
        # Der Raum lag nur geliehen in einem Funkfenster; der Funk-Chat ist
        # 1:1, darum bleibt dort kein Raumverlauf stehen (Betreiber 04.12.2026)
        win.release_call()
        win.clear_view()
        win.unread = 0

    def _shutdown_room(self) -> None:
        self._room_stopped = True        # spaete Meldungen legen nichts neu an
        watch, self._hamnet_watch = self._hamnet_watch, None
        if watch is not None:
            watch.stop()
        bridge, self._pp_bridge = self._pp_bridge, None
        if bridge is not None:
            bridge.stop()
        room = self._room_obj
        if room is not None:
            for member in list(room.members):
                room.post(member._pp_stop)
        self._sysop_room = None
        room, self._room_obj = self._room_obj, None
        if room is not None:
            room.drain(2.0)
            room.stop()
