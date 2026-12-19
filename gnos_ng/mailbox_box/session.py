"""Zustandsautomat einer Mailbox-Sitzung (ohne Funk-E/A).

Die Sitzung bekommt Eingabezeilen (:meth:`line`) und liefert Ausgabe ueber
das ``io``-Objekt.  Dasselbe Verhalten gilt per Funk und beim Sysop
(``:c bbs``).  Funkausgabe auf Deutsch ohne Umlaute.

Das ``io``-Objekt bietet:

``send(lines)``, ``disconnect()``, ``log(text)``,
``can_download()`` (Gegenstelle ist GNOS), ``can_upload()`` (GNOS, das der
Upload-Aufforderung folgt),
``request_upload(max_bytes)``,
``start_download(path, name)`` -> bool (Ergebnis ueber
:meth:`BoxSession.download_done`), ``describe_transfer(path)``,
``check_call(call)`` -> Fehlertext oder "",
``private_mail(sender, to, title, body)`` -> Fehlertext oder "",
``private_check(sender, title, body)`` -> Fehlertext oder "".
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from . import texts
from .store import BoxMessage, BoxStore, Bulletin, base_call
from .users import valid_bbs_address

PRIVATE_LINES = 3
PRIVATE_LINE_BYTES = 100      # statt 110: sonst > 6 Mesh-Zeilen (Plan, B)
PRIVATE_TITLE_BYTES = 60
TITLE_CHARS = 60
REPLY_TITLE_CHARS = 200      # "Re: Re: ..." darf laenger werden
QUOTE = "> "
LINE_CHARS = 79
DEFAULT_CHECK = 5

_RANGE_RE = re.compile(r"^(\d+)(?:\s*-\s*(\d+))?$")


@dataclass
class BoxLimits:
    callsign: str
    max_text: int = 16 * 1024
    max_attach: int = 256 * 1024
    timeout: float = 600.0
    user_create: bool = True
    max_bulletins: int = 50


def parse_range(text: str) -> Optional[tuple[int, int]]:
    """``5`` -> (5, 5), ``1-10`` -> (1, 10), ``*`` -> (1, sehr gross)."""
    text = text.strip()
    if text == "*":
        return 1, 10 ** 9
    m = _RANGE_RE.match(text)
    if not m:
        return None
    first = int(m.group(1))
    last = int(m.group(2) or first)
    if first < 1 or last < first:
        return None
    return first, last


def parse_command(line: str) -> tuple[str, str]:
    """(Befehl, Argument); Befehl klein, Aliase vereinheitlicht.

    ``c`` ist der Check, ``c ..``/``cd..``/``cd``/``cd /`` fuehren zurueck.
    """
    text = line.strip()
    if not text:
        return "", ""
    word, _, arg = text.partition(" ")
    word, arg = word.lower(), arg.strip()
    if word in ("cd..", "c..", "cd/"):
        return "up", ""
    if word == "cd" and arg in ("", "..", "/"):
        return "up", ""
    if word == "c" and arg in ("..", "/"):
        return "up", ""
    aliases = {
        "help": "h", "?": "h", "list": "dir", "l": "dir", "read": "r",
        "rep": "re", "e": "d", "/quit": "quit", "q": "quit", "bye": "quit",
        "b": "quit", "check": "c", "nh": "mybbs",
    }
    return aliases.get(word, word), arg


def clip(text: str, width: int) -> str:
    return text if len(text) <= width else text[: max(0, width - 2)] + ".."


def stamp(ts: float, clock: bool = False) -> str:
    return time.strftime("%d.%m.%y %H:%M" if clock else "%d.%m.%y", time.localtime(ts))


class BoxSession:
    def __init__(self, store: BoxStore, call: str, limits: BoxLimits, io,
                 sysop: bool = False) -> None:
        self.store = store
        self.call = call.strip().upper()
        self.limits = limits
        self.io = io
        self.sysop = sysop
        self.state = "new"       # command|text|confirm|draft|upload|download|closed
        self.bulletin_id: Optional[int] = None
        self.draft: Optional[dict] = None
        self.last_activity = time.time()
        self.since = 0.0
        self._out: list[str] = []
        self._on_yes: Optional[Callable[[], None]] = None
        self._on_no: Optional[Callable[[], None]] = None
        self._read_queue: list = []           # noch zu lesen: (Rubrik, Nr)
        self._last_read: Optional[tuple] = None   # fuer "re" ohne Nummer
        self._read_hint = False
        self._prompted = False                # Prompt in dieser Eingabe schon da

    # -- Ausgabe ------------------------------------------------------------
    def say(self, *lines: str) -> None:
        self._out.extend(lines)

    def prompt(self) -> str:
        bulletin = self._current()
        return f"BBS {bulletin.name}>" if bulletin else "BBS>"

    def _flush(self, prompt: bool = True) -> None:
        if prompt and self.state == "command":
            self._out.append(self.prompt())
            self._prompted = True
        if self._out:
            out, self._out = self._out, []
            self.io.send(out)

    def _current(self) -> Optional[Bulletin]:
        if self.bulletin_id is None:
            return None
        bulletin = self.store.bulletin(self.bulletin_id)
        if bulletin is None:              # inzwischen vom Sysop geloescht
            self.bulletin_id = None
        return bulletin

    @property
    def closed(self) -> bool:
        return self.state == "closed"

    # -- Beginn und Ende ----------------------------------------------------
    def start(self) -> None:
        self.since = self.store.connect_user(self.call)
        new = len(self.store.newer_than(self.since))
        self.say(f"Willkommen in der Mailbox {self.limits.callsign}, {self.call}"
                 f"{' (Sysop)' if self.sysop else ''}",
                 f"Zeit: {stamp(time.time(), True)}   "
                 f"Neu seit dem letzten Besuch: {new}",
                 *texts.SHORT_HELP)
        self.state = "command"
        draft = self.store.draft(self.call)
        if draft and draft.get("lines") is not None:
            self.draft = draft
            self.state = "draft"
            self.say("", f"Unvollstaendiger Entwurf: '{clip(draft.get('title', ''), 40)}' "
                         f"({len(draft['lines'])} Zeilen).",
                     "(f)ortsetzen, (s)peichern oder (v)erwerfen?")
        self._flush()

    def connection_lost(self) -> None:
        """Verbindung weg: Entwurf behalten, nichts mehr senden."""
        if self.state != "closed" and self.draft is not None:
            self.store.save_draft(self.call, self.draft)
            self.io.log(f"mailbox: draft of {self.call} kept (connection lost)")
        self.state = "closed"
        self._out = []

    def _quit(self, *farewell: str) -> None:
        self.say(*(farewell or ("73 und bis bald!",)))
        self.state = "closed"
        self._flush(prompt=False)
        self.io.disconnect()

    def tick(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        if self.state in ("new", "closed") or self.limits.timeout <= 0:
            return
        if now - self.last_activity < self.limits.timeout:
            return
        minutes = max(1, round(self.limits.timeout / 60))
        lines = [f"Zeit abgelaufen ({minutes} Min. ohne Eingabe)."]
        if self.draft is not None:
            self.store.save_draft(self.call, self.draft)
            lines.append("Ihr Entwurf wurde gesichert.")
        self.io.log(f"mailbox: timeout for {self.call}")
        self._quit(*lines, "73!")

    def touch(self) -> None:
        self.last_activity = time.time()

    # -- Eingabe ------------------------------------------------------------
    def line(self, text: str) -> None:
        if self.state in ("new", "closed"):
            return
        self.touch()
        handler = {"command": self._command, "text": self._text,
                   "confirm": self._confirm_answer, "draft": self._draft_answer,
                   "upload": self._upload_input,
                   "download": self._busy_input}[self.state]
        self._prompted = False
        handler(text)
        # Ein sofort fertiger Download hat den Prompt schon ausgegeben.
        if self.state != "closed" and not (self._prompted and not self._out):
            self._flush()

    def _ask(self, question: str, on_yes: Callable[[], None],
             on_no: Optional[Callable[[], None]] = None) -> None:
        self.say(f"{question} (j/n)")
        self.state = "confirm"
        self._on_yes, self._on_no = on_yes, on_no

    def _confirm_answer(self, text: str) -> None:
        answer = text.strip().lower()
        if answer in ("/quit", "bye"):
            self._quit()
            return
        if answer in ("j", "ja", "y", "yes"):
            action = self._on_yes
        elif answer in ("n", "nein", "no"):
            action = self._on_no
        else:
            self.say("Bitte j oder n.")
            return
        self._on_yes = self._on_no = None
        self.state = "command"
        if action:
            action()
        else:
            self.say("Abgebrochen.")

    # -- Befehle ------------------------------------------------------------
    def _command(self, text: str) -> None:
        cmd, arg = parse_command(text)
        if not cmd:
            return
        handlers = {
            "h": self._help, "dir": self._dir, "cd": self._cd, "up": self._up,
            "r": self._read, "c": self._check, "mb": self._make_bulletin,
            "s": self._send_public, "re": self._reply, "sp": self._send_private,
            "mi": self._internet, "mybbs": self._mybbs,
            "d": self._delete, "rb": self._remove_bulletin, "quit": lambda _a: self._quit(),
        }
        handler = handlers.get(cmd)
        if handler is None:
            self.say(f"Unbekannter Befehl '{clip(cmd, 20)}' - h = Hilfe")
            return
        handler(arg)

    def _help(self, arg: str) -> None:
        if not arg:
            self.say(*texts.HELP)
            if self.sysop:
                self.say(*texts.HELP_SYSOP)
            return
        key, _ = parse_command(arg)
        detail = texts.DETAIL.get({"up": "cd"}.get(key, key))
        self.say(*(detail or [f"Keine Hilfe zu '{clip(arg, 20)}' - h = Uebersicht"]))

    def _dir(self, arg: str) -> None:
        if arg.strip() in ("*", "..", "/"):
            self.bulletin_id = None
        bulletin = self._current()
        if bulletin is None:
            self.say(f"{'Rubrik':<18}{'Anz.':>4}")
            for item in self.store.bulletins():
                self.say(f"{item.name:<18}{item.count:>4}")
            return
        msgs = self.store.messages(bulletin.id)
        if not msgs:
            self.say(f"Keine Nachrichten in {bulletin.name}.")
            return
        # Titel auf 44 Zeichen: die Zeile bleibt unter 80 (Packet-Terminals)
        self.say(f"{'Nr':<5}{'Datum':<16}{'Ersteller':<11}A  Titel")
        for msg in msgs:
            self.say(f"{msg.no:<5}{stamp(msg.created, True):<16}{msg.creator:<11}"
                     f"{'*' if msg.att_name else ' '}  {clip(msg.title, 44)}")

    def _cd(self, arg: str) -> None:
        hits = self.store.find_bulletins(arg)
        if not hits:
            self.say(f"Rubrik '{clip(arg, 16)}' gibt es nicht - dir zeigt alle.")
        elif len(hits) > 1:
            self.say("Nicht eindeutig: " + ", ".join(b.name for b in hits))
        else:
            self.bulletin_id = hits[0].id

    def _up(self, arg: str) -> None:
        self.bulletin_id = None

    def _need_bulletin(self) -> Optional[Bulletin]:
        bulletin = self._current()
        if bulletin is None:
            self.say("Erst eine Rubrik waehlen: cd <Name> (dir zeigt alle).")
        return bulletin

    def _selection(self, arg: str, usage: str) -> Optional[list[BoxMessage]]:
        bulletin = self._need_bulletin()
        if bulletin is None:
            return None
        span = parse_range(arg)
        if span is None:
            self.say(f"Aufruf: {usage} - h = Hilfe")
            return None
        msgs = [m for m in self.store.messages(bulletin.id) if span[0] <= m.no <= span[1]]
        if not msgs:
            self.say("Keine passende Nachricht.")
            return None
        return msgs

    # -- Lesen ----------------------------------------------------------------
    def _read(self, arg: str) -> None:
        msgs = self._selection(arg, "r <Nr> | r 1-10 | r *")
        if msgs:
            self._read_queue = [(m.bulletin, m.no) for m in msgs]
            self._read_hint = True
            self._read_next()

    def _read_next(self) -> None:
        while self._read_queue:
            bulletin_id, no = self._read_queue.pop(0)
            msg = self.store.message(bulletin_id, no)
            if msg is None:
                continue
            self._last_read = (msg.bulletin, msg.no)
            self.say(f"--- {msg.rubric} Nr {msg.no} ---",
                     f"Von: {msg.creator}   Datum: {stamp(msg.created, True)}",
                     f"Titel: {msg.title}", *msg.body.split("\n"))
            if not msg.att_name:
                continue
            if not self.io.can_download():
                self.say(f"Anhang: {msg.att_name}, {texts.size(msg.att_size)}",
                         "Anhang vorhanden - Download nur mit GNOS moeglich.")
                continue
            path = self.store.attachment_path(msg)
            if not path.is_file():
                self.say(f"Anhang {msg.att_name} fehlt auf dem Server.")
                continue
            self._ask(f"Anhang: {msg.att_name}, {self.io.describe_transfer(path)} "
                      f"Uebertragen?",
                      lambda p=path, n=msg.att_name: self._download(p, n),
                      self._read_next)
            return
        if self._read_hint and self._last_read and self.state == "command":
            self._read_hint = False
            self.say(f"re = auf Nr {self._last_read[1]} antworten")

    def _download(self, path: Path, name: str) -> None:
        self.state = "download"
        self.say(f"Uebertrage {name} ...")
        self._flush(prompt=False)
        if not self.io.start_download(path, name):
            self.download_done(False, "Start nicht moeglich")

    def download_done(self, ok: bool, message: str = "") -> None:
        if self.state != "download":
            return
        self.touch()
        self.say("Uebertragung fertig." if ok else f"Uebertragung fehlgeschlagen: {message}")
        self.state = "command"
        self._read_next()
        self._flush()

    def _busy_input(self, text: str) -> None:
        if parse_command(text)[0] == "quit":
            self._quit()
        else:
            self.say("Bitte warten, die Uebertragung laeuft.")

    # -- Check ------------------------------------------------------------------
    def _check(self, arg: str) -> None:
        if arg:
            span = parse_range(arg)
            if span is None or arg.strip() == "*":
                self.say("Aufruf: c | c 1-10 - h = Hilfe")
                return
            first, last = (1, span[1]) if "-" not in arg else span
            msgs = self.store.latest(min(last, 1000))[first - 1:]
            title = "Die neuesten Nachrichten:"
        else:
            msgs = self.store.newer_than(self.since)
            title = f"Neu seit dem letzten Besuch ({len(msgs)}):"
            if not msgs:
                msgs = self.store.latest(DEFAULT_CHECK)
                title = f"Nichts Neues - die letzten {DEFAULT_CHECK}:"
        if not msgs:
            self.say("Keine Nachrichten.")
            return
        self.say(title, f"{'Rubrik':<17}{'Nr':<5}{'Datum':<10}{'Ersteller':<11}A  Titel")
        for msg in msgs:
            self.say(f"{msg.rubric:<17}{msg.no:<5}{stamp(msg.created):<10}"
                     f"{msg.creator:<11}{'*' if msg.att_name else ' '}  "
                     f"{clip(msg.title, 33)}")

    # -- Rubriken und Loeschen -----------------------------------------------
    def _make_bulletin(self, arg: str) -> None:
        if not self.sysop and not self.limits.user_create:
            self.say("Neue Rubriken legt hier nur der Sysop an.")
            return
        if len(self.store.bulletins()) >= self.limits.max_bulletins:
            self.say(f"Maximale Anzahl Rubriken ({self.limits.max_bulletins}) erreicht.")
            return
        try:
            bulletin = self.store.add_bulletin(arg, self.call)
        except ValueError as exc:
            self.say("Diese Rubrik gibt es schon." if str(exc) == "exists" else
                     "Name ungueltig: 2-16 Zeichen A-Z 0-9 - _ ohne Leerzeichen.")
            return
        self.bulletin_id = bulletin.id
        self.say(f"Rubrik {bulletin.name} angelegt.")
        self.io.log(f"mailbox: {self.call} created rubric {bulletin.name}")

    def _remove_bulletin(self, arg: str) -> None:
        if not self.sysop:
            self.say("rb darf nur der Sysop.")
            return
        hits = [b for b in self.store.bulletins() if b.name.lower() == arg.lower()]
        if not hits:
            self.say("Aufruf: rb <Rubrik> (voller Name)")
            return
        bulletin = hits[0]

        def remove() -> None:
            count = self.store.delete_bulletin(bulletin.id)
            if self.bulletin_id == bulletin.id:
                self.bulletin_id = None
            self.say(f"Rubrik {bulletin.name} mit {count} Nachrichten geloescht.")
            self.io.log(f"mailbox: {self.call} deleted rubric {bulletin.name} "
                        f"({count} messages)")

        self._ask(f"Rubrik {bulletin.name} mit {bulletin.count} Nachrichten und "
                  f"Anhaengen loeschen?", remove)

    def _may_delete(self, msg: BoxMessage) -> bool:
        return self.sysop or msg.owned_by(self.call)

    def _delete(self, arg: str) -> None:
        msgs = self._selection(arg, "d <Nr> | d 1-5 | d *")
        if not msgs:
            return
        many = arg.strip() == "*" or "-" in arg

        def run() -> None:
            done, skipped = 0, 0
            for msg in msgs:
                if not self._may_delete(msg):
                    skipped += 1
                elif self.store.delete_message(msg.id, deleted_by=self.call,
                                               by_sysop=self.sysop):
                    done += 1
                    self.io.log(f"mailbox: {self.call} deleted {msg.rubric} #{msg.no} "
                                f"from {msg.creator}: {msg.title}")
            text = f"{done} geloescht"
            if skipped:
                text += f", {skipped} uebersprungen - nicht Ihre Nachrichten"
            self.say(text + ".")

        if not many:
            if not self._may_delete(msgs[0]):
                self.say(f"Nr {msgs[0].no}: nicht Ihre Nachricht.")
                return
            run()
            return
        self._ask(f"{len(msgs)} Nachrichten loeschen?", run)

    # -- Schreiben --------------------------------------------------------------
    def _new_draft(self, kind: str, title: str, bulletin: Optional[Bulletin] = None,
                   to: str = "", intro: Optional[list] = None) -> None:
        self.draft = {"kind": kind, "title": title, "to": to,
                      "bulletin": bulletin.id if bulletin else None, "lines": []}
        self.store.save_draft(self.call, None)
        self.state = "text"
        if kind == "private":
            self.say(f"Private Nachricht: max. {PRIVATE_LINES} Zeilen a "
                     f"{PRIVATE_LINE_BYTES} Byte (MeshCom-kompatibel).")
        elif kind == "internet":
            self.say(f"Internet-Mail an {to}, reiner Text, kein Anhang. Nicht "
                     f"vertraulich.")
        if intro:
            self.say(*intro)
        self.say(texts.TEXT_PROMPT)

    def _title(self, arg: str, usage: str) -> str:
        title = " ".join(arg.split())
        if not title:
            self.say(f"Aufruf: {usage}")
        elif len(title) > TITLE_CHARS:
            self.say(f"Titel zu lang (max. {TITLE_CHARS} Zeichen).")
            return ""
        return title

    def _send_public(self, arg: str) -> None:
        bulletin = self._need_bulletin()
        if bulletin is None:
            return
        title = self._title(arg, "s <Titel>")
        if title:
            self._new_draft("public", title, bulletin)

    def _reply(self, arg: str) -> None:
        """Antwort in die Rubrik der Nachricht (nicht an den Absender), Titel
        mit einem weiteren "Re:", alter Text als Zitat vorbelegt."""
        if arg:
            if not arg.isdigit():
                self.say("Aufruf: re | re <Nr>")
                return
            msgs = self._selection(arg, "re <Nr>")
            if not msgs:
                return
            msg = msgs[0]
        elif self._last_read:
            msg = self.store.message(*self._last_read)
            if msg is None:
                self.say("Die gelesene Nachricht gibt es nicht mehr.")
                return
        else:
            self.say("Erst eine Nachricht lesen (r <Nr>) oder re <Nr>.")
            return
        bulletin = self.store.bulletin(msg.bulletin)
        self.bulletin_id = bulletin.id
        title = clip(f"Re: {msg.title}", REPLY_TITLE_CHARS)
        quoted = self._quote(msg.body)
        self._new_draft("public", title, bulletin,
                        intro=[f"Antwort an Rubrik {bulletin.name}: {title}", *quoted])
        self.draft["lines"] = list(quoted)
        self.draft["quoted"] = len(quoted)

    def _quote(self, body: str) -> list[str]:
        """Zitat des alten Textes, hoechstens das halbe Textlimit."""
        out, used = [], 0
        for line in body.split("\n"):
            text = (QUOTE + line).rstrip()
            used += len(text.encode("utf-8")) + 1
            if used > self.limits.max_text // 2:
                out.append(QUOTE + "[...]")
                break
            out.append(text)
        return out

    def _mybbs(self, arg: str) -> None:
        """mybbs zeigt das eigene Home-BBS, mybbs <BBS> setzt es (nh = mybbs)."""
        if not arg.strip():
            current = self.store.get_mybbs(self.call)
            self.say(f"MYBBS: {current}" if current else "MYBBS: not set")
            return
        bbs = arg.strip().upper()
        if not valid_bbs_address(bbs):
            self.say(f"Invalid MYBBS address: {bbs}")
            return
        self.store.set_mybbs(self.call, bbs, source="local")
        self.say(f"MYBBS set to {bbs}.")

    def _send_private(self, arg: str) -> None:
        # sp <Rufzeichen> <Titel>
        # sp <Rufzeichen>@<BBS> <Titel>
        # sp <Rufzeichen> @ <BBS> <Titel>
        target, _, rest = arg.partition(" ")
        target = target.strip()
        bbs = ""
        if "@" in target:
            if target.count("@") != 1:
                self.say("Fuer Internet-Mail bitte mi verwenden: mi <Adresse> <Titel>.")
                return
            call, _, bbs = target.partition("@")
            call = call.strip()
            bbs = bbs.strip()
            rest = rest.strip()
        else:
            call = target
            stripped = rest.lstrip()
            if stripped.startswith("@"):
                after = stripped[1:].lstrip()
                bbs, _, rest = after.partition(" ")
                bbs = bbs.strip()
                rest = rest.strip()
        to = call.upper()
        if not to or not rest.strip():
            self.say("Aufruf: sp <Rufzeichen> <Titel>")
            return
        if bbs:
            # @-Ziel: nur mit gueltigem Rufzeichen davor (sonst Internet-Mail)
            if self.io.check_call(to):
                self.say("Fuer Internet-Mail bitte mi verwenden: mi <Adresse> <Titel>.")
                return
            draft_to = f"{to}@{bbs.upper()}"
        else:
            error = self.io.check_call(to)
            if error:
                self.say(f"Rufzeichen ungueltig: {clip(to, 12)}")
                return
            draft_to = to
        title = self._title(rest, "sp <Rufzeichen> <Titel>")
        if not title:
            return
        if len(title.encode("utf-8")) > PRIVATE_TITLE_BYTES:
            self.say(f"Titel zu lang (max. {PRIVATE_TITLE_BYTES} Byte).")
            return
        self._new_draft("private", title, to=draft_to)

    def _internet(self, arg: str) -> None:
        """mi <Adresse> <Titel>: Internet-Mail; sonst Hilfe und Unterbefehle."""
        first, _, rest = arg.partition(" ")
        if "@" not in first:
            self.say(*self.io.internet_command(self.call, arg, self.sysop))
            return
        error = self.io.internet_check(self.call, first, self.sysop)
        if error:
            self.say(error)
            return
        title = self._title(rest, "mi <Adresse> <Titel>")
        if title:
            self._new_draft("internet", title, to=first)

    # -- Textmodus ---------------------------------------------------------------
    def _text(self, text: str) -> None:
        if "\x1a" in text:                       # Ctrl-Z: speichern
            before = text.split("\x1a", 1)[0]
            if before.strip():
                if not self._add_line(before):
                    return
            self._save()
            return
        word = text.strip().lower()
        if word == "***end":
            self._save()
        elif word == "***abort":
            self._abort()
        elif text.startswith("/"):
            self._text_command(word.split()[0] if word else "/")
        else:
            self._add_line(text)

    def _text_command(self, cmd: str) -> None:
        if cmd in ("/save", "/s", "/sm"):
            self._save()
        elif cmd == "/abort":
            self._abort()
        elif cmd == "/help":
            self.say(*texts.TEXT_HELP)
        elif cmd == "/quit":
            def leave() -> None:
                self._drop_draft()
                self._quit()
            self._ask("Entwurf verwerfen und Mailbox verlassen?", leave, self._resume)
        elif cmd in ("/upload", "/up"):
            self._upload()
        else:
            self.say("Unbekannt - /help zeigt die Befehle im Textmodus.")

    def _add_line(self, text: str) -> bool:
        draft = self.draft
        if draft["kind"] == "private":
            if not text.strip():
                return True
            if len(draft["lines"]) >= PRIVATE_LINES:
                self.say("Maximum erreicht. /save zum Senden, /abort zum Verwerfen.")
                return False
            used = len(text.encode("utf-8"))
            if used > PRIVATE_LINE_BYTES:
                self.say(f"Zeile zu lang ({used}/{PRIVATE_LINE_BYTES} Byte), "
                         f"bitte kuerzer eingeben.")
                return False
            draft["lines"].append(text)
            if len(draft["lines"]) == PRIVATE_LINES:
                self.say("Maximum erreicht. /save zum Senden, /abort zum Verwerfen.")
            return True
        total = sum(len(l.encode("utf-8")) + 1 for l in draft["lines"] + [text])
        if total > self.limits.max_text:
            self.say(f"Textlimit {texts.size(self.limits.max_text)} erreicht, Zeile "
                     f"nicht uebernommen. /save oder /abort.")
            return False
        draft["lines"].append(text)
        return True

    def _resume(self) -> None:
        self.state = "text"
        self.say("Weiter mit dem Text (/save, /abort, /help).")

    def _drop_draft(self) -> None:
        self.draft = None
        self.store.save_draft(self.call, None)

    def _abort(self) -> None:
        def drop() -> None:
            self._drop_draft()
            self.say("Entwurf verworfen.")
        self._ask("Entwurf verwerfen?", drop, self._resume)

    def _save(self, attachment: Optional[tuple[Path, str]] = None) -> bool:
        draft = self.draft
        body = "\n".join(draft["lines"]).rstrip("\n")
        only_quote = draft.get("quoted") and not any(
            l.strip() for l in draft["lines"][draft["quoted"]:])
        if (not body.strip() or only_quote) and attachment is None:
            self.state = "text"
            self.say("Noch kein Text - weiter schreiben oder /abort.")
            return False
        if draft["kind"] == "private":
            return self._save_private(draft, body)
        if draft["kind"] == "internet":
            return self._save_internet(draft, body)
        bulletin = self.store.bulletin(draft["bulletin"])
        if bulletin is None:
            self._drop_draft()
            self.state = "command"
            self.say("Die Rubrik gibt es nicht mehr - Entwurf verworfen.")
            return False
        msg = self.store.add_message(bulletin.id, self.call, draft["title"], body,
                                     attachment=attachment, source="local")
        self._drop_draft()
        self.state = "command"
        extra = f" mit Anhang {msg.att_name}" if msg.att_name else ""
        if extra:
            self.say(f"*** Upload erfolgreich: {msg.att_name} "
                     f"({texts.size(msg.att_size)}) ist angekommen. ***")
        self.say(f"Gespeichert: {bulletin.name} Nr {msg.no}{extra}.")
        self.io.log(f"mailbox: {self.call} posted {bulletin.name} #{msg.no}: {msg.title}"
                    + (f" [attachment {msg.att_name}, {msg.att_size} B]" if extra else ""))
        return True

    def _save_private(self, draft: dict, body: str) -> bool:
        lines = body.split("\n")
        # technische Sicherung vor der Uebergabe an die Queue
        too_big = (len(lines) > PRIVATE_LINES
                   or any(len(l.encode("utf-8")) > PRIVATE_LINE_BYTES for l in lines)
                   or len(draft["title"].encode("utf-8")) > PRIVATE_TITLE_BYTES)
        error = ("Limit ueberschritten" if too_big else
                 self.io.private_check(self.call, draft["title"], body)
                 or self.io.private_mail(self.call, draft["to"], draft["title"], body))
        if error:
            self.state = "text"
            self.say(f"Nicht gesendet: {error}. /abort zum Verwerfen.")
            return False
        self._drop_draft()
        self.state = "command"
        self.say(f"Private Nachricht an {draft['to']} an GNOS uebergeben.")
        return True

    def _save_internet(self, draft: dict, body: str) -> bool:
        ok, text = self.io.internet_mail(self.call, draft["to"], draft["title"], body,
                                         self.sysop)
        if not ok:
            self.state = "text"
            self.say(f"Nicht gesendet: {text} /abort zum Verwerfen.")
            return False
        self._drop_draft()
        self.state = "command"
        self.say(f"Internet-Mail an {draft['to']}: {text}",
                 "Die Rueckmeldung kommt als Mail vom Gateway.")
        self.io.log(f"mailbox: {self.call} internet mail to {draft['to']}")
        return True

    def _draft_answer(self, text: str) -> None:
        # nur klare Antworten: "s Titel" darf den alten Entwurf nicht speichern
        word = text.strip().lower()
        if word in ("/quit", "q", "bye"):
            self._quit()
            return
        answer = {"f": "f", "fortsetzen": "f", "s": "s", "speichern": "s",
                  "v": "v", "verwerfen": "v"}.get(word, "")
        if answer == "f":
            self.state = "text"
            self.store.save_draft(self.call, None)
            self.say(*self.draft["lines"], texts.TEXT_PROMPT)
        elif answer == "s":
            self.state = "text"
            self._save()
        elif answer == "v":
            self._drop_draft()
            self.state = "command"
            self.say("Entwurf verworfen.")
        else:
            self.say("(f)ortsetzen, (s)peichern oder (v)erwerfen?")

    # -- Upload ------------------------------------------------------------------
    def _upload(self) -> None:
        if self.draft["kind"] in ("private", "internet"):
            self.say("Private Nachrichten und Internet-Mail haben keinen Anhang.")
            return
        if not self.io.can_upload():
            self.say("Upload nur mit aktuellem GNOS moeglich.")
            return
        self.state = "upload"
        self.say(f"Bitte lokalen Dateipfad eingeben (max. "
                 f"{texts.size(self.limits.max_attach)}, Abbruch mit /abort):")
        self._flush(prompt=False)
        self.io.request_upload(self.limits.max_attach)

    def _upload_input(self, text: str) -> None:
        word = text.strip().lower()
        if word in ("/abort", "***abort"):
            self._resume()
        elif word == "/quit":
            self.state = "text"
            self._text_command("/quit")
        else:
            self.say("Warte auf die Datei - /abort bricht den Upload ab.")

    def upload_done(self, path: Path, name: str) -> None:
        if self.state != "upload":
            return
        self.touch()
        self._save(attachment=(path, name))
        self._flush()

    def upload_failed(self, reason: str) -> None:
        if self.state != "upload":
            return
        self.touch()
        self.state = "text"
        self.say(f"Upload fehlgeschlagen: {reason}",
                 "Der Text bleibt erhalten: /save ohne Anhang oder erneut /upload.")
        self.io.log(f"mailbox: upload of {self.call} failed: {reason}")
        self._flush()


__all__ = ["BoxLimits", "BoxSession", "parse_command", "parse_range", "base_call"]
