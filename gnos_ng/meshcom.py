"""MeshCom-Anbindung ueber EXTUDP (Firmware 4.40, UDP 1799, JSON).

Empfang: Der MeshCom-Knoten (z. B. DB0SEP-12) schickt jede empfangene
Nachricht als JSON-Datagramm an diesen Rechner.  Nur DMs an den Knoten der
Form ``hf:<eigenes Rufzeichen> <Text>`` werden an gnos weitergereicht.

Senden: ``{"type":"msg","dst":<Rufzeichen>,"msg":<Text>}`` an den Knoten,
Port 1799.  Alle Zeilen laufen durch eine gemeinsame Warteschlange mit
Sendebremse (Standard 10 s pro Zeile), weil der Knotenpuffer klein ist.

Bewusst ohne gnos-Abhaengigkeiten, damit es isoliert testbar ist.
Analyse in ``docs/meshcom-phase1.md``.
"""

from __future__ import annotations

import json
import os
import queue
import re
import socket
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

DEFAULT_PORT = 1799
MAX_MSG_BYTES = 150        # Firmware-Grenze fuer "msg" per EXTUDP
DEFAULT_LINE_BYTES = 110   # Zeilenlaenge ins Mesh (inkl. Absenderkennung)
MAX_DST_LEN = 9

_MSGNUM_RE = re.compile(r"\{(\d{1,5})$")
_ACK_RE = re.compile(r"^\S+\s*:(ack|rej)\d+$", re.IGNORECASE)
# Amateurfunk-Rufzeichen: mindestens ein Buchstabe und eine Ziffer im
# Grundrufzeichen (Befund V2: weist z. B. "Y", "N", "J", "M" ab).
_CALL_RE = re.compile(r"^(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{2,7}(-[0-9]{1,2})?$")


@dataclass
class MeshMessage:
    src: str           # Absender (erstes Element des Wegs), gross
    text: str          # Nutztext ohne Kennung und ohne {NNN
    msg_id: str
    msgnum: str        # NNN aus {NNN, sonst ""
    path: str          # kompletter Weg wie empfangen
    opened: bool = False   # mit Kennung "hf:<call>" (oeffnet den Kanal)


@dataclass
class Outgoing:
    """Eine Zeile ins Mesh samt Zustellverfolgung.

    Ablauf (live belegt, docs/meshcom-phase1.md): Der Knoten meldet seine
    Aussendung als ``src_type:"node"`` mit ``msg:"<text>{NNN"`` zurueck; der
    Empfaenger quittiert mit ``msg:"<KNOTEN>:ackNNN"`` an den Knoten.
    """
    oid: int
    dst: str
    text: str
    tag: object = None
    queued: float = 0.0
    sent_at: float = 0.0
    attempts: int = 0
    nums: list = None
    ids: list = None           # msg_id der Knoten-Echos (fuer {"type":"ack"})
    awaiting_echo: bool = False
    state: str = "queued"      # queued | sent | acked | failed

    def __post_init__(self) -> None:
        if self.nums is None:
            self.nums = []
        if self.ids is None:
            self.ids = []


_ACK_FOR_RE = re.compile(r"^(\S+?)\s*:ack(\d+)$", re.IGNORECASE)
# Firmware-Steuersaetze der MeshCom-Knoten, keine Chat-Anfrage:
# ``DF4QB-1  :sto892 DB0SEP-12``, ``DB0SEP-12:ack053``.
_NODE_CTRL_RE = re.compile(
    r"^[A-Z0-9]{1,7}(?:-[0-9]{1,2})?\s*:[A-Za-z]{2,4}[0-9]{1,4}"
    r"(?:\s+\S+)?$", re.IGNORECASE)
_TIME_MSG_RE = re.compile(r"^\{[A-Z]{2,6}\}\s*\d{4}-\d{2}-\d{2}")


@dataclass
class StreamMessage:
    """Gefilterte Textnachricht aus dem EXTUDP-Rohstrom (fuer Fenster 5)."""
    src: str
    dst: str
    text: str
    msg_id: str
    msgnum: str
    path: str
    src_type: str


def parse_stream_datagram(data: bytes) -> Optional[StreamMessage]:
    """Filtert echte Benutzer-Textnachrichten aus dem EXTUDP-Stream.

    Verwirft Status-, Positions- (``pos``), Telemetrie- (``tele``),
    Ack-Pakete, Knoten-Steuersaetze (``:ack``/``:sto``), Zeitsignale
    (``{CET}...``) sowie eigene Knotenechos (``src_type == "node"``).
    """
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    if obj.get("type") != "msg":
        return None
    src_type = str(obj.get("src_type", "")).strip().lower()
    if src_type == "node":
        return None
    dst = str(obj.get("dst", "")).strip().upper()
    if not dst:
        return None
    path = str(obj.get("src", "")).strip()
    src = norm_call(path.split(",")[0].strip())
    if not src or not valid_call(src):
        return None
    raw = str(obj.get("msg", ""))
    body, num = split_msgnum(raw)
    body = strip_aprs_prefix(body).strip()
    if not body:
        return None
    if _ACK_RE.match(body) or _NODE_CTRL_RE.match(body):
        return None
    if _TIME_MSG_RE.match(body):
        return None
    return StreamMessage(
        src=src,
        dst=dst,
        text=body,
        msg_id=str(obj.get("msg_id", "")),
        msgnum=num,
        path=path,
        src_type=src_type,
    )


def valid_call(call: str) -> bool:
    return bool(_CALL_RE.match(call.upper()))


def split_msgnum(msg: str) -> tuple[str, str]:
    """Trennt die MeshCom-Nachrichtennummer ``{NNN`` am Textende ab."""
    m = _MSGNUM_RE.search(msg)
    if not m:
        return msg, ""
    return msg[: m.start()], m.group(1)


# Textmeldungen aus der APRS-IS-Cloud kommen ueber die MeshCom-Bruecke mit
# einer oder mehreren vorangestellten Kennungen ``APRS-FI:`` an, je
# Durchlauf/Wiederholung eine mehr (z. B. ``APRS-FI:APRS-FI:m?``).
_APRS_FI_RE = re.compile(r"^\s*(?:APRS-FI\s*:\s*)+", re.IGNORECASE)


def strip_aprs_prefix(text: str) -> str:
    """Entfernt vorangestellte APRS-FI:-Kennungen, Text ohne bleibt gleich."""
    return _APRS_FI_RE.sub("", text or "")


def norm_call(call: str) -> str:
    """Rufzeichen vergleichbar machen (gross, ``-0`` entfaellt)."""
    call = call.strip().upper()
    return call[:-2] if call.endswith("-0") else call


def parse_datagram(data: bytes, node_call: str, own_call: str,
                   prefix: str = "hf:",
                   is_open: Optional[Callable[[str], bool]] = None,
                   pickup_ok: Optional[Callable[[str, str], bool]] = None,
                   alt_calls: tuple = (),
                   dst_alias: tuple = (),
                   ) -> tuple[Optional[MeshMessage], str]:
    """Wertet ein EXTUDP-Datagramm aus.

    Eine DM an den Knoten mit ``hf:<eigenes Rufzeichen> [Text]`` oeffnet
    den Kanal; ``alt_calls`` sind weitere angenommene Kennungen (z. B. das
    HF-Rufzeichen, wenn im Mesh ein anderes gilt).  Solange
    ``is_open(absender)`` wahr ist, gehen auch DMs ohne Kennung an gnos.
    DMs an ein Ziel aus ``dst_alias`` (z. B. das Grundrufzeichen des
    Knotens) gelten nur, wenn ``pickup_ok`` sie annimmt.  Liefert
    (Nachricht, "") oder (None, Grund); Gruende dienen nur der Diagnose im
    Log.
    """
    try:
        obj = json.loads(data.decode("utf-8", "replace"))
    except ValueError:
        return None, "no JSON"
    if not isinstance(obj, dict):
        return None, "no JSON object"
    if obj.get("type") != "msg":
        return None, f"type {obj.get('type')!r}"
    dst = str(obj.get("dst", "")).strip().upper()
    alias = dst != node_call.upper()
    if alias and dst not in {str(a).strip().upper() for a in dst_alias if a}:
        return None, f"destination {dst or '-'}"
    path = str(obj.get("src", "")).strip()
    src = path.split(",")[0].strip().upper()
    if not valid_call(src):
        return None, f"sender {src!r} invalid"
    raw = str(obj.get("msg", ""))
    body, num = split_msgnum(raw)
    body = strip_aprs_prefix(body).strip()
    if _ACK_RE.match(body):
        return None, "Ack"
    low = body.lower()
    mid = str(obj.get("msg_id", ""))
    if alias:
        # Nebenziel (z. B. DB0SEP statt DB0SEP-12): nur bekannte Steuertexte
        # (alte BBS-Befehle, m?), nie Kanal oder Kennung.
        if pickup_ok is not None and not low.startswith(prefix.lower()) \
                and pickup_ok(src, body):
            return MeshMessage(src=src, text=body, msg_id=mid, msgnum=num, path=path), ""
        return None, f"destination {dst}"
    if not low.startswith(prefix.lower()):
        # Abholung "m?" ohne Kennung: nur von Stationen, fuer die gnos Post
        # hat (Antwort auf den Abholhinweis); andere DMs an den Knoten bleiben
        # beim Knotenbetreiber.
        if pickup_ok is not None and pickup_ok(src, body):
            return MeshMessage(src=src, text=body, msg_id=mid, msgnum=num, path=path), ""
        if is_open is not None and is_open(src):
            if not body:
                return None, "empty text"
            return MeshMessage(src=src, text=body, msg_id=mid, msgnum=num,
                               path=path), ""
        return None, "without tag"
    rest = body[len(prefix):].lstrip()
    target, _, text = rest.partition(" ")
    own = {norm_call(own_call)} | {norm_call(c) for c in alt_calls if c}
    if norm_call(target) not in own:
        return None, f"tag for {target.upper() or '-'}"
    return MeshMessage(src=src, text=text.strip(), msg_id=mid, msgnum=num,
                       path=path, opened=True), ""


class Dedup:
    """Verwirft Wiederholungen.

    Die Firmware wiederholt mit *neuer* msg_id, daher gilt als Schluessel
    zuerst (Absender, {NNN}); fehlt die Nummer, (Absender, Text) mit
    kurzem Fenster.  Zusaetzlich wird die msg_id gemerkt.
    """

    def __init__(self, ttl: float = 3600.0, text_ttl: float = 60.0,
                 path: Optional[str] = None, save_every: float = 5.0) -> None:
        self.ttl = ttl
        self.text_ttl = text_ttl
        self._seen: dict[tuple, float] = {}
        self._lock = threading.Lock()
        # Auf Platte gemerkt (seit 0.19.8): der Knoten liefert unquittierte
        # DMs auch nach einem Neustart von gnos erneut (live 22.11. 20:29:
        # alte Kanaloeffnung -> erneut "Hf channel open").
        self.path = path
        self.save_every = save_every
        self._last_save = 0.0

    def load(self, now: Optional[float] = None) -> int:
        """Gemerkte Schluessel laden (abgelaufene entfallen)."""
        if not self.path:
            return 0
        now = time.time() if now is None else now
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return 0
        n = 0
        with self._lock:
            for item in data if isinstance(data, list) else []:
                try:
                    key, until = item
                    until = float(until)
                except (TypeError, ValueError):
                    continue
                if until > now and isinstance(key, list):
                    self._seen[tuple(key)] = until
                    n += 1
        return n

    def save(self, now: Optional[float] = None) -> None:
        if not self.path:
            return
        now = time.time() if now is None else now
        with self._lock:
            data = [[list(k), t] for k, t in self._seen.items() if t > now]
            self._last_save = now
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def is_dup(self, msg: MeshMessage, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        keys = []
        if msg.msg_id:
            keys.append((("id", msg.msg_id), self.ttl))
        if msg.msgnum:
            keys.append((("num", msg.src, msg.msgnum), self.ttl))
        else:
            keys.append((("txt", msg.src, msg.text), self.text_ttl))
        with self._lock:
            for key in [k for k, t in self._seen.items() if t < now]:
                del self._seen[key]
            dup = any(k in self._seen for k, _ in keys)
            for k, ttl in keys:
                self._seen[k] = now + ttl
            due = self.path and now - self._last_save >= self.save_every
        if due:
            self.save(now)
        return dup


def sanitize(text: str) -> str:
    # Doppelte Anfuehrungszeichen kommen per EXTUDP nicht durch (FW, vgl.
    # MeshDash); Steuerzeichen raus.
    text = text.replace('"', "``")
    return "".join(ch if ch >= " " else " " for ch in text).strip()


def split_text(text: str, max_bytes: int) -> list[str]:
    """Teilt Text an Wortgrenzen in Stuecke von hoechstens max_bytes (UTF-8)."""
    words = text.split()
    out: list[str] = []
    cur = ""
    for word in words:
        while len(word.encode("utf-8")) > max_bytes:
            # Ueberlanges Wort hart teilen (zeichenweise, bytegenau).
            cut = ""
            for ch in word:
                if len((cut + ch).encode("utf-8")) > max_bytes:
                    break
                cut += ch
            if not cut:
                # Mehrbytiges Zeichen > max_bytes: mindestens ein Zeichen
                # fortschreiten, sonst Endlosschleife (Befund K3).
                cut = word[0]
            if cur:
                out.append(cur)
                cur = ""
            out.append(cut)
            word = word[len(cut):]
        cand = f"{cur} {word}" if cur else word
        if len(cand.encode("utf-8")) <= max_bytes:
            cur = cand
        else:
            out.append(cur)
            cur = word
    if cur:
        out.append(cur)
    return out


def build_lines(text: str, *, own_call: str, reply_prefix: bool,
                test_prefix: str, max_bytes: int = MAX_MSG_BYTES) -> list[str]:
    """Erzeugt die einzelnen Mesh-Zeilen inklusive Praefixen."""
    head = ""
    if test_prefix:
        head += test_prefix.strip() + " "
    if reply_prefix:
        head += own_call.lower() + ": "
    room = max_bytes - len(head.encode("utf-8"))
    if room < 20:
        raise ValueError("prefix too long")
    return [head + part for part in split_text(sanitize(text), room)]


MAIL_FORMAT = "m:call:subject:text"
PICKUP_COMMAND = "m?"
_PICKUP_RE = re.compile(r"^\s*m\s*\?\s*$", re.IGNORECASE)


_PAGE_RE = re.compile(r"^\s*(w|weiter|more|(?:del|delete)\s+all|del|delete|stopp|stop)\s*$",
                      re.IGNORECASE)
PAGE_PROMPT = "Reply: w = next, del = delete this mail, del all = delete all mail"


def page_command(text: str) -> str:
    """``w``/``weiter``/``more`` -> "w", ``del``/``delete``/``stop``/``stopp``
    -> "del" (diese Mail loeschen), ``del all``/``delete all`` -> "delall",
    sonst ""."""
    m = _PAGE_RE.match(text or "")
    if not m:
        return ""
    word = " ".join(m.group(1).lower().split())
    if word.endswith(" all"):
        return "delall"
    return "w" if word in ("w", "weiter", "more") else "del"


_GNOS_PICKUP_RE = re.compile(r"^\s*m\s*\?\s*g\s*$", re.IGNORECASE)
GNOS_PICKUP_COMMAND = "m?g"


def is_gnos_pickup_command(text: str) -> bool:
    """``m?g``: Abholung durch eine gnos-Station (Uebertragung als gm:)."""
    return bool(_GNOS_PICKUP_RE.match(text or ""))


def is_pickup_command(text: str) -> bool:
    """``m?``: Mail abholen (Antwort auf den Abholhinweis von gnos)."""
    return bool(_PICKUP_RE.match(text or ""))


def pickup_notice(count: int, to_call: str, from_call: str, subject: str,
                  max_bytes: int = MAX_MSG_BYTES, sender: str = "gnos") -> str:
    """Kurzer Abholhinweis, passt in eine Mesh-Zeile (englisch seit 0.21.0;
    gnos-Stationen erkennen ihn an ``mail(s) for <call>`` + ``read: m?``,
    aeltere Hinweise an ``fuer`` + ``abholen``).  ``sender`` steht vorn
    (seit 0.21.3 das Grundrufzeichen des Mailservers, z. B. "DB0SEP")."""
    sender = (sender or "gnos").strip()
    head = (f"{sender} mail for {to_call.upper()}: " if count == 1
            else f"{sender}: {count} mails for {to_call.upper()}, last ")
    tail = f" - read: {PICKUP_COMMAND}"
    subject = " ".join((subject or "-").split())
    text = f"{head}from {from_call.upper()}: {subject}{tail}"
    while len(text.encode("utf-8")) > max_bytes and len(subject) > 1:
        subject = subject[:-2] + "~"
        text = f"{head}from {from_call.upper()}: {subject}{tail}"
    return text


def legacy_command(text: str, words) -> bool:
    """Befehl einer alten BBS (Uebergang): beginnt mit einem der ``words``
    (z. B. ``db0sep``), optional mit SSID, danach Leerzeichen und ein
    beliebiges Wort oder nichts: ``db0sep l``, ``DB0SEP-12 r 1``,
    ``Db0sep mbH``, ``db0sep``.  Nicht: ``DB0SEP-12:ack414`` (Quittung),
    ``DB0SEP-12:sto386`` (Knotenbefehl), ``db0sepl``."""
    alts = [re.escape(w.strip()) for w in words if w and w.strip()]
    if not alts:
        return False
    # MeshCom-Geraete schreiben die Null teils als Ø/ø (live 25.12.:
    # "dbØsep add") - fuer den Vergleich wie "0" behandeln.
    probe = (text or "").replace("Ø", "0").replace("ø", "0")
    pat = r"^\s*(?:" + "|".join(alts) + r")(?:-\d{1,2})?(?:\s+\S.*)?\s*$"
    return bool(re.match(pat, probe, re.IGNORECASE | re.DOTALL))
_MAIL_RE = re.compile(r"^\s*m\s*:", re.IGNORECASE)


def is_mail_command(text: str) -> bool:
    """``m:...`` im Mesh-Chat ist ein Mail-Auftrag."""
    return bool(_MAIL_RE.match(text or ""))


def parse_mail_command(text: str) -> tuple[str, str, str]:
    """``m:<call>:<betreff>:<text>`` zerlegen.

    Liefert ``(call, betreff, text)``; der Text darf Doppelpunkte
    enthalten.  Fehler als ``ValueError`` mit kurzer englischer Ursache
    (geht als Rueckmeldung ins Mesh).
    """
    rest = _MAIL_RE.sub("", text or "", count=1)
    parts = rest.split(":", 2)
    call = parts[0].strip()
    if not call:
        raise ValueError("call missing")
    base = call.split("-")[0]
    # MeshCom-SSIDs gehen bis 99 (z. B. OE6POD-21), nicht nur 0..15 wie
    # bei AX.25 (live 23.11.: "invalid call oe6pod-21").
    if not (valid_call(call) and re.search(r"\d", base)
            and re.search(r"[A-Za-z]", base) and base.isalnum()):
        raise ValueError(f"invalid call {call}")
    subject = parts[1].strip() if len(parts) > 1 else ""
    if not subject:
        raise ValueError("subject missing")
    body = parts[2].strip() if len(parts) > 2 else ""
    if not body:
        raise ValueError("text missing")
    return norm_call(call), subject, body


INTERNET_FORMAT = "mi:address:subject:text"
_INTERNET_RE = re.compile(r"^\s*mi\s*:", re.IGNORECASE)


_INTERNET_REQUEST_RE = re.compile(
    r"^\s*mi\s*:\s*(?:antrag|request|freischalten|freischaltung)\s*[:.!]?\s*$",
    re.IGNORECASE)


def is_internet_request(text: str) -> bool:
    """``mi:antrag``: Freischaltung fuer Internet-Mail beantragen."""
    return bool(_INTERNET_REQUEST_RE.match(text or ""))


def is_internet_command(text: str) -> bool:
    """``mi:...`` ist ein Auftrag fuer das Internet-Mail-Gateway."""
    return bool(_INTERNET_RE.match(text or ""))


# Internet-Mail-Auftrag ohne ``mi:``-Praefix: adresse@domain:betreff:text
# (live 25.12.: DK9MS-12 schickte "dk6ix@gmx.de:Testmail1:Hallo ..." vom
# MeshCom-Geraet an den Knoten).  Gehoert zum Mailweg, nicht ins DM-Fenster.
_BARE_INTERNET_RE = re.compile(
    r"^\s*([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})\s*:(.*)$",
    re.DOTALL)


def is_bare_internet_command(text: str) -> bool:
    """True fuer ``adresse:betreff:text`` ohne ``mi:`` (alle drei Teile)."""
    m = _BARE_INTERNET_RE.match(text or "")
    if not m:
        return False
    rest = m.group(2)
    subject, sep, body = rest.partition(":")
    return bool(sep and subject.strip() and body.strip())


def parse_internet_command(text: str) -> tuple[str, str, str]:
    """``mi:<adresse>:<betreff>:<text>`` -> (adresse, betreff, text).

    Der Text darf Doppelpunkte enthalten; Fehler als ``ValueError``.
    """
    rest = _INTERNET_RE.sub("", text or "", count=1)
    parts = rest.split(":", 2)
    address = parts[0].strip()
    if not address:
        raise ValueError("address missing")
    subject = parts[1].strip() if len(parts) > 1 else ""
    if not subject:
        raise ValueError("subject missing")
    body = parts[2].strip() if len(parts) > 2 else ""
    if not body:
        raise ValueError("text missing")
    return address, subject, body


CONVERS_HELP = "c:q = leave, c:w = who"
_CONVERS_RE = re.compile(r"^\s*c\s*:\s*(\S*)\s*$", re.IGNORECASE)
_CONVERS_VERBS = {"": "join", "j": "join", "join": "join",
                  "q": "leave", "quit": "leave", "leave": "leave",
                  "w": "who", "who": "who"}


def is_convers_command(text: str) -> bool:
    """``c:``, ``c:q``, ``c:w`` ... (ein Wort) steuern das Convers."""
    return bool(_CONVERS_RE.match(text or ""))


def parse_convers_command(text: str) -> str:
    """Liefert ``join``, ``leave``, ``who`` oder ``""`` (unbekannt)."""
    m = _CONVERS_RE.match(text or "")
    if not m:
        return ""
    return _CONVERS_VERBS.get(m.group(1).lower(), "")


def encode_send(dst: str, msg: str) -> bytes:
    return json.dumps({"type": "msg", "dst": dst, "msg": msg},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")


class MeshStream:
    """Rohstrom des Knotens der letzten ``keep`` Sekunden plus Mesh-MHeard.

    Jedes angenommene Datagramm wird mit Zeit und IP an eine Textdatei
    angehaengt; alle ``rewrite_every`` Sekunden wird die Datei auf das
    Zeitfenster gekuerzt (ueberschrieben).  Beim Start wird sie wieder
    eingelesen, damit "gehoert" einen Neustart uebersteht.

    Als gehoert gilt der Urheber eines Pakets (erstes Element von ``src``),
    ausser dem Knoten selbst und Rundsprueche/Gruppen ohne Absender.
    """

    def __init__(self, path=None, *, node_call: str = "", keep: float = 1800.0,
                 rewrite_every: float = 300.0, logger=None) -> None:
        from collections import deque
        self.path = path
        self.node_call = norm_call(node_call)
        self.keep = float(keep)
        self.rewrite_every = float(rewrite_every)
        self.log = logger
        self._lock = threading.Lock()
        self._lines: "deque[tuple[float, str, str]]" = deque()
        self.heard: dict[str, tuple[float, str]] = {}
        self._last_rewrite = time.time()
        if path is not None:
            self._load()

    @staticmethod
    def _origin(raw: str) -> tuple[str, str]:
        try:
            obj = json.loads(raw)
        except ValueError:
            return "", ""
        if not isinstance(obj, dict):
            return "", ""
        path = str(obj.get("src") or "")
        first = path.split(",")[0].strip()
        return norm_call(first), path

    def _note(self, ts: float, raw: str) -> None:
        call, path = self._origin(raw)
        if not call or call == self.node_call or not _CALL_RE.match(call):
            return
        old = self.heard.get(call)
        if old is None or old[0] <= ts:
            self.heard[call] = (ts, path)

    def _load(self) -> None:
        try:
            with open(self.path, encoding="utf-8", errors="replace") as fh:
                rows = fh.read().splitlines()
        except OSError:
            return
        limit = time.time() - self.keep
        for row in rows:
            parts = row.split("\t", 2)
            if len(parts) != 3:
                continue
            try:
                ts = float(parts[0])
            except ValueError:
                continue
            if ts < limit:
                continue
            self._lines.append((ts, parts[1], parts[2]))
            self._note(ts, parts[2])

    def add(self, data: bytes, ip: str, ts: Optional[float] = None) -> None:
        ts = time.time() if ts is None else ts
        raw = data.decode("utf-8", "replace").replace("\n", " ").replace("\t", " ")
        with self._lock:
            self._lines.append((ts, ip, raw))
            self._note(ts, raw)
            if self.path is not None:
                try:
                    with open(self.path, "a", encoding="utf-8") as fh:
                        fh.write(f"{ts:.3f}\t{ip}\t{raw}\n")
                except OSError:
                    if self.log:
                        self.log.debug("MeshCom: stream file not writable")
            if ts - self._last_rewrite >= self.rewrite_every:
                self._trim(ts)

    def _trim(self, now: float) -> None:
        limit = now - self.keep
        while self._lines and self._lines[0][0] < limit:
            self._lines.popleft()
        for call in [c for c, (t, _) in self.heard.items() if t < limit]:
            del self.heard[call]
        self._last_rewrite = now
        if self.path is None:
            return
        tmp = f"{self.path}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                for ts, ip, raw in self._lines:
                    fh.write(f"{ts:.3f}\t{ip}\t{raw}\n")
            import os
            os.replace(tmp, self.path)
        except OSError:
            if self.log:
                self.log.debug("MeshCom: stream file cannot be truncated")

    def trim(self, now: Optional[float] = None) -> None:
        with self._lock:
            self._trim(time.time() if now is None else now)

    def __len__(self) -> int:
        return len(self._lines)

    def last_heard(self, call: str, max_age: float,
                   now: Optional[float] = None) -> Optional[tuple[str, float, str]]:
        """Zuletzt gehoertes passendes Rufzeichen innerhalb ``max_age``.

        Mit SSID nur genau dieses Rufzeichen, ohne SSID das zuletzt
        gehoerte mit gleichem Grundrufzeichen.  Liefert ``(call, zeit, weg)``.
        """
        now = time.time() if now is None else now
        want = norm_call(call)
        best = None
        with self._lock:
            for c, (ts, path) in self.heard.items():
                if now - ts > max_age:
                    continue
                if "-" in want:
                    ok = c == want
                else:
                    ok = c == want or c.split("-")[0] == want
                if ok and (best is None or ts > best[1]):
                    best = (c, ts, path)
        return best


def mail_text(from_call: str, subject: str, body: str) -> str:
    """Mail als eine Mesh-Nachricht (wird von ``build_lines`` umbrochen)."""
    body = " / ".join(line.strip() for line in body.splitlines() if line.strip())
    text = f"mail from {from_call.upper()}: {subject.strip() or '-'}"
    return f"{text} / {body}" if body else text


def limit_lines(lines: list[str], max_lines: int, marker: str = " ...") -> list[str]:
    """Hoechstens ``max_lines`` Zeilen; Kuerzung am Ende kenntlich machen."""
    if max_lines <= 0 or len(lines) <= max_lines:
        return lines
    out = lines[:max_lines]
    last = out[-1]
    limit = len(last.encode("utf-8"))
    while last and len((last + marker).encode("utf-8")) > limit:
        last = last[:-1]
    out[-1] = last.rstrip() + marker
    return out


class MeshComGateway:
    """UDP-Empfang und gebremster Versand zu einem MeshCom-Knoten."""

    def __init__(self, *, node_ip: str, node_call: str, own_call,
                 port: int = DEFAULT_PORT, tx_port: int = DEFAULT_PORT,
                 bind: str = "0.0.0.0",
                 accept_ips: tuple[str, ...] = (), monitor_ips: tuple[str, ...] = (),
                 prefix: str = "hf:", tx_delay: float = 10.0,
                 ack_timeout: float = 120.0, retries: int = 0,
                 on_message: Callable[[MeshMessage], None],
                 on_status: Optional[Callable[["Outgoing", str], None]] = None,
                 on_sent: Optional[Callable[[str, str], None]] = None,
                 on_trace: Optional[Callable[[str], None]] = None,
                 on_raw: Optional[Callable[[bytes, str], None]] = None,
                 logger=None) -> None:
        self.node_ip = node_ip
        self.node_call = node_call.upper()
        # (alt, neu): node_call passte nicht zum Knoten unter node_ip und
        # wurde aus dessen eigenen Aussendungen uebernommen (seit 0.19.11).
        self.on_node_call: Optional[Callable[[str, str], None]] = None
        # own_call darf ein Callable sein: das gnos-Rufzeichen (inkl. SSID)
        # wird dann bei jedem Datagramm frisch gelesen.
        self._own_call = own_call
        self.is_open: Optional[Callable[[str], bool]] = None
        # (absender, text) -> True: DM ohne Kennung trotzdem an gnos
        # (m?, w/stopp beim Blaettern, Antworten des Mailforwarders, ...)
        self.pickup_ok: Optional[Callable[[str, str], bool]] = None
        # Weitere Kennungen hf:<call> (z. B. HF-Rufzeichen neben mesh_call)
        # und Nebenziele fuer bekannte Steuertexte (z. B. DB0SEP neben
        # DB0SEP-12, alte BBS-Befehle); seit 0.21.0.
        self.alt_calls: tuple = ()
        self.dst_alias: tuple = ()
        # Mailbox-Rufzeichen: Anrufe darueber werden nur protokolliert
        self.box_call = ""
        self.port = int(port)
        self.tx_port = int(tx_port)
        self.bind = bind
        self.accept_ips = set(accept_ips) or {node_ip}
        self.monitor_ips = set(monitor_ips)
        self.prefix = prefix
        self.tx_delay = max(0.0, tx_delay)
        self.on_message = on_message
        self.on_status = on_status
        # DM ohne Kennung wurde zurueckgehalten: (Absender, Text) fuer die
        # Rueckfrage in der App (seit 0.22.18).
        self.on_held: Optional[Callable[[str, str], None]] = None
        # Haltezeit je Absender in Sekunden; ohne Callable gilt early_window.
        self.hold_window: Optional[Callable[[str], float]] = None
        self.ack_timeout = ack_timeout
        self.retries = max(0, retries)
        self._track: list[Outgoing] = []
        # Als "failed" gemeldete Zeilen bleiben late_window s quittierbar:
        # Quittungen kommen im Mesh teils Minuten spaeter (live beobachtet).
        self.late_window = 900.0
        # DMs ohne Kennung von Absendern ohne offenen Kanal kurz aufheben:
        # im Mesh ueberholen sich Nachrichten (live 22.11.: "c:" kam 38 s vor
        # dem "hf:" an).  Oeffnet der Absender in der Zeit, werden sie nach
        # Mesh-Nummer sortiert nachgeliefert.
        self.early_window = 180.0
        # Nachgeliefert wird nur, was nach dem Oeffner abgeschickt wurde
        # (Mesh-Nummer hoechstens early_span hinter dessen Nummer), ohne
        # Nummer nur, was hoechstens early_nonum s vor ihm ankam.  Aeltere
        # DMs waren an den Knotenbetreiber gerichtet und bleiben dort.
        self.early_span = 10
        self.early_nonum = 60.0
        self._early: dict[str, list[tuple[float, bytes]]] = {}
        self._late: list[Outgoing] = []
        self._track_lock = threading.Lock()
        self._oid = 0
        self.on_sent = on_sent
        self.on_trace = on_trace
        self.on_raw = on_raw
        self.log = logger
        self.dedup = Dedup()
        self._sock: Optional[socket.socket] = None
        self._txq: "queue.Queue[Outgoing]" = queue.Queue(maxsize=1024)
        self._enqueue_lock = threading.Lock()
        self._sending = None
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._last_tx = 0.0
        self.rx_count = 0
        self.last_rx_at = 0.0
        self.tx_count = 0

    # -- Lebenszyklus ---------------------------------------------------
    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((self.bind, self.port))
        except OSError:
            sock.close()
            raise
        sock.settimeout(0.5)
        self._sock = sock
        for target, name in ((self._rx_loop, "meshcom-rx"),
                             (self._tx_loop, "meshcom-tx")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(1.5)
        self.dedup.save()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    @property
    def own_call(self) -> str:
        call = self._own_call() if callable(self._own_call) else self._own_call
        return str(call).upper()

    @property
    def pending(self) -> int:
        return self._txq.qsize()

    def unsent(self) -> list[Outgoing]:
        """Zeilen, die noch in der Sendewarteschlange stehen (beim Beenden
        nicht mehr gesendet)."""
        with self._txq.mutex:
            items = list(self._txq.queue)
        if self._sending is not None:
            items.append(self._sending)
        return [i for i in items if i.state == "queued" and i.attempts == 0]

    # -- Senden ---------------------------------------------------------
    def send_lines(self, dst: str, lines: list[str], tag: object = None,
                   track: bool = True) -> list[Outgoing]:
        with self._enqueue_lock:
            if self._stop.is_set() or self._txq.qsize() + len(lines) > self._txq.maxsize:
                self._trace(f"MESH send queue full or stopped: {dst}")
                return []
            return self._enqueue_lines(dst, lines, tag, track)

    def _enqueue_lines(self, dst, lines, tag, track):
        now = time.time()
        out = []
        dst_up = dst.upper()
        # Broadcasts (*) und Gruppen (z. B. 262) werden im Mesh nicht quittiert.
        ack_expected = dst_up != "*" and valid_call(dst_up)
        for line in lines:
            with self._track_lock:
                self._oid += 1
                item = Outgoing(self._oid, dst_up, line, tag, queued=now)
                if ack_expected:
                    if track:
                        self._track.append(item)
                    else:
                        # nur fuer die Anzeige: auch ihre Quittung im Monitor
                        self._watched().append(item)
            self._txq.put_nowait(item)
            out.append(item)
        return out

    def _watched(self) -> list:
        """Nicht verfolgte DMs (keine Wiederholung, nur Anzeige)."""
        watch = getattr(self, "_watch", None)
        if watch is None:
            watch = self._watch = []
        del watch[:-50]
        return watch

    def _check_watched(self, now: float) -> None:
        silent = []
        with self._track_lock:
            for item in list(self._watched()):
                if item.state == "sent" and now - item.sent_at >= self.ack_timeout:
                    silent.append(item)
                    item.state = "failed"      # bleibt spaet quittierbar
        for item in silent:
            self._trace(f"MESH no ack from {item.dst} after "
                        f"{int(self.ack_timeout)} s for: {item.text}")

    def _status(self, item: Outgoing, state: str) -> None:
        if self.on_status and item.tag is not None:
            try:
                self.on_status(item, state)
            except Exception:
                if self.log:
                    self.log.exception("MeshCom: status callback")

    def _tx_loop(self) -> None:
        while not self._stop.is_set():
            self.check_acks()
            try:
                item = self._txq.get(timeout=0.5)
            except queue.Empty:
                continue
            self._sending = item
            # Jede Zeile frühestens tx_delay nach dem Einreihen und nach
            # der vorherigen Zeile (globale Sendebremse ueber alle Chats).
            due = max(item.queued, self._last_tx) + self.tx_delay
            while not self._stop.is_set() and time.time() < due:
                time.sleep(min(0.2, max(0.0, due - time.time())))
                self.check_acks()
            if self._stop.is_set():
                return
            if item.state == "acked":
                continue        # spaete Quittung kam noch vor der Wiederholung
            data = encode_send(item.dst, item.text)
            try:
                if self._sock:
                    self._sock.sendto(data, (self.node_ip, self.tx_port))
                self.tx_count += 1
                self._trace(f"MESH TX -> {self.node_ip}: {data.decode('utf-8')}")
                with self._track_lock:
                    item.attempts += 1
                    item.sent_at = time.time()
                    item.awaiting_echo = True
                    item.state = "sent"
                self._status(item, "sent" if item.attempts == 1 else "resent")
                if self.on_sent:
                    self.on_sent(item.dst, item.text)
            except OSError as exc:
                # Nicht gesendet: nicht ewig auf "wartet" stehen lassen.
                self._trace(f"MESH TX error: {exc}")
                with self._track_lock:
                    item.state = "error"
                    if item in self._track:
                        self._track.remove(item)
                self._status(item, "error")
            self._last_tx = time.time()

    def check_acks(self, now: Optional[float] = None) -> None:
        """Wiederholt unquittierte Zeilen einmal, meldet danach Fehlschlag."""
        now = time.time() if now is None else now
        self._check_watched(now)
        retry, failed = [], []
        with self._track_lock:
            for item in self._track:
                if item.state != "sent" or now - item.sent_at < self.ack_timeout:
                    continue
                if item.attempts <= self.retries:
                    item.state = "queued"
                    item.queued = now - self.tx_delay   # sofort faellig (Bremse gilt)
                    retry.append(item)
                else:
                    item.state = "failed"
                    failed.append(item)
            self._track = [i for i in self._track if i.state in ("queued", "sent")]
            self._late = [i for i in self._late
                          if now - i.sent_at < self.late_window] + failed
        for item in retry:
            self._trace(f"MESH no ack from {item.dst} after "
                        f"{int(self.ack_timeout)} s, repeating: {item.text}")
            with self._enqueue_lock:
                try:
                    self._txq.put_nowait(item)
                except queue.Full:
                    with self._track_lock:
                        if item.state == "queued":
                            item.state = "failed"
                            if item in self._track:
                                self._track.remove(item)
                            failed.append(item)
                    continue
            self._status(item, "retry")
        for item in failed:
            self._trace(f"MESH no ack from {item.dst} for: {item.text}")
            self._status(item, "failed")

    def _mark_acked(self, pred, why: str) -> None:
        hit = None
        shown = None
        with self._track_lock:
            for item in self._watched():
                if item.state != "acked" and pred(item):
                    item.state = "acked"
                    shown = item
                    break
            for item in ([] if shown else self._track + self._late):
                if item.state != "acked" and pred(item):
                    item.state = "acked"
                    hit = item
                    break
            self._track = [i for i in self._track if i.state in ("queued", "sent")]
            self._late = [i for i in self._late if i.state != "acked"]
        if hit:
            self._trace(f"MESH ack from {hit.dst} ({why}) for: {hit.text}"
                        f"{self._ack_age(hit)}")
            self._status(hit, "acked")
        elif shown:
            self._trace(f"MESH ack from {shown.dst} ({why}) for: {shown.text}"
                        f"{self._ack_age(shown)}")

    @staticmethod
    def _ack_age(item) -> str:
        sent = getattr(item, "sent_at", 0.0) or 0.0
        return f" - after {int(time.time() - sent)} s" if sent else ""

    def _learn_node_call(self, obj: dict) -> None:
        """Eigene Aussendung des Knotens (``src_type: node``, von node_ip):
        ihr Absender ist das Rufzeichen des Knotens.  Weicht ``node_call``
        ab (live 22.11.: Setup liess DB0SEP-12 stehen, Knoten war DF4QB-1),
        verwirft gnos sonst jede DM an den eigenen Knoten."""
        if obj.get("src_type") != "node" or obj.get("type") not in ("msg", "pos", "tele"):
            return
        src = str(obj.get("src", "")).split(",")[0].strip().upper()
        if not valid_call(src) or norm_call(src) == norm_call(self.node_call):
            return
        old, self.node_call = self.node_call, src
        self._trace(f"MESH node at {self.node_ip} is {src}, not {old} - "
                    f"taken over (correct node_call in gnos.ini)")
        if self.on_node_call:
            try:
                self.on_node_call(old, src)
            except Exception:
                if self.log:
                    self.log.exception("MeshCom: node callsign")

    def _handle_tracking(self, obj: dict) -> bool:
        """Echo des Knotens bzw. Quittung des Empfaengers auswerten."""
        if obj.get("type") == "ack":
            # Knotenmeldung {"type":"ack","msg_id":<Echo-ID>,"status":2,"from":X}
            # status 2 = Peer-ACK (Empfaenger hat quittiert), live belegt.
            mid = str(obj.get("msg_id", ""))
            frm = str(obj.get("from", "")).upper()
            if mid and obj.get("status") == 2:
                self._mark_acked(lambda i: mid in i.ids and (not frm or frm == i.dst),
                                 f"node ack {mid}")
            return True
        if obj.get("type") != "msg":
            return False
        src = str(obj.get("src", "")).split(",")[0].strip().upper()
        dst = str(obj.get("dst", "")).strip().upper()
        body, num = split_msgnum(str(obj.get("msg", "")))
        body = body.strip()
        if obj.get("src_type") == "node" and src == self.node_call and num:
            with self._track_lock:
                for item in self._track + self._watched():
                    if (item.awaiting_echo and item.dst == dst
                            and item.text.strip() == body):
                        item.awaiting_echo = False
                        item.nums.append(num)
                        if obj.get("msg_id"):
                            item.ids.append(str(obj["msg_id"]))
                        self._trace(f"MESH node sends to {dst} as no. {num}")
                        return True
            return False
        m = _ACK_FOR_RE.match(body)
        if m and dst == self.node_call and m.group(1).upper() == self.node_call:
            ack = m.group(2)
            self._mark_acked(lambda i: i.dst == src and ack in i.nums, f"Nr. {ack}")
            return True
        return False

    # -- Empfang --------------------------------------------------------
    def _rx_loop(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                return
            try:
                data, addr = sock.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                if self._stop.is_set():
                    return
                time.sleep(0.5)
                continue
            try:
                self.handle_datagram(data, addr[0])
            except Exception:
                # Ein Fehler bei einer Nachricht darf den Empfang nicht
                # beenden (sonst kommen bis zum Neustart keine DMs mehr an).
                if self.log:
                    self.log.exception("MeshCom: error processing a datagram")

    def handle_datagram(self, data: bytes, ip: str) -> Optional[MeshMessage]:
        if ip not in self.accept_ips:
            if ip in self.monitor_ips:
                self._trace(f"MESH RX {ip} (analysis only): "
                            f"{data[:200].decode('utf-8', 'replace')}")
            elif self.log:
                self.log.debug("MeshCom: datagram from foreign IP %s dropped", ip)
            return None
        self.rx_count += 1
        self.last_rx_at = time.time()
        if self.on_raw:
            try:
                self.on_raw(data, ip)
            except Exception:
                if self.log:
                    self.log.exception("MeshCom: raw stream")
        try:
            obj = json.loads(data.decode("utf-8", "replace"))
        except ValueError:
            obj = None
        if isinstance(obj, dict) and ip == self.node_ip:
            self._learn_node_call(obj)
        if isinstance(obj, dict) and self._handle_tracking(obj):
            return None
        msg, reason = parse_datagram(data, self.node_call, self.own_call, self.prefix,
                                     is_open=self.is_open, pickup_ok=self.pickup_ok,
                                     alt_calls=self.alt_calls, dst_alias=self.dst_alias)
        if msg is None:
            if reason == "without tag":
                self._hold_early(data)
            if self.log:
                if self.box_call and reason == f"destination {self.box_call}":
                    self.log.info("MeshCom: message to mailbox %s rejected - "
                                  "mailbox is radio only", self.box_call)
                else:
                    self.log.debug("MeshCom: ignored (%s)", reason)
            return None
        if not self._deliver(msg):
            return None
        if msg.opened:
            self._replay_early(msg.src, opener=msg.msgnum)
        return msg

    def _deliver(self, msg: "MeshMessage") -> bool:
        if self.dedup.is_dup(msg):
            self._trace(f"MESH RX duplicate from {msg.src} dropped")
            return False
        self._trace(f"MESH RX {msg.src}: {msg.text}")
        self.on_message(msg)
        return True

    def _hold_early(self, data: bytes, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        probe, _ = parse_datagram(data, self.node_call, self.own_call, self.prefix,
                                  is_open=lambda _c: True, alt_calls=self.alt_calls)
        if probe is None:
            return
        text = probe.text.strip()
        if _ACK_FOR_RE.match(text) or _NODE_CTRL_RE.match(text):
            # Knotenquittung fuer eine fremde Zeile ("DB0SEP-12:ack053") oder
            # Firmware-Steuersatz ("DF4QB-1  :sto892 DB0SEP-12"): keine
            # vorausgeeilte Nachricht (live 22.11. 18:57 und 25.11. 07:54).
            return
        if not text:
            return
        if self.hold_window is not None:
            with self._track_lock:
                keys = list(self._early)
            windows = {k: self._hold_seconds(k) for k in keys}
        else:
            windows = None
        with self._track_lock:
            for src in [k for k, v in self._early.items()
                        if (windows is None or k in windows)
                        and all(now - t > (windows[k] if windows is not None else self.early_window)
                                for t, _ in v)]:
                del self._early[src]
            box = self._early.setdefault(probe.src, [])
            box.append((now, data))
            del box[:-10]
        self._notify_held(probe.src, probe.text)

    def _hold_seconds(self, src: str) -> float:
        """Haltezeit fuer ``src`` (Callback ``hold_window``, sonst early_window)."""
        if self.hold_window is not None:
            try:
                value = self.hold_window(src)
                if value is not None:
                    return max(0.0, float(value))
            except Exception:
                if self.log:
                    self.log.exception("MeshCom: hold window")
        return self.early_window

    def _notify_held(self, src: str, text: str) -> None:
        if self.on_held is None:
            return
        try:
            self.on_held(src, text)
        except Exception:
            if self.log:
                self.log.exception("MeshCom: held callback")

    def release_held(self, src: str, now: Optional[float] = None) -> int:
        """Alle zurueckgehaltenen DMs von ``src`` nachliefern (Chat angenommen).

        Ohne den ``_overtook``-Filter: der Nutzer hat die DMs ausdruecklich
        angenommen, also gilt auch, was vor dem Oeffner abgeschickt wurde.
        Liefert die Anzahl der nachgelieferten Nachrichten.
        """
        now = time.time() if now is None else now
        src = src.upper()
        with self._track_lock:
            box = self._early.pop(src, [])
        window = self._hold_seconds(src)
        msgs = []
        for t, data in box:
            if now - t > window:
                continue
            m, _ = parse_datagram(data, self.node_call, self.own_call, self.prefix,
                                  is_open=lambda _c: True, alt_calls=self.alt_calls)
            if m is not None:
                msgs.append(m)

        def order(m):
            return (0, int(m.msgnum)) if m.msgnum.isdigit() else (1, 0)
        for m in sorted(msgs, key=order):
            self._trace(f"MESH RX {m.src}: released after accepted DM chat")
            self._deliver(m)
        return len(msgs)

    def drop_held(self, src: str) -> None:
        """Zurueckgehaltene DMs von ``src`` verwerfen (Chat abgelehnt)."""
        with self._track_lock:
            self._early.pop(src.upper(), None)

    def _overtook(self, held: "MeshMessage", held_at: float, opener: str,
                  now: float) -> bool:
        """Wurde ``held`` nach dem Oeffner abgeschickt (Mesh-Ueberholung)?"""
        if held.msgnum.isdigit() and opener.isdigit():
            # Nummern laufen dreistellig um (999 -> 000).
            diff = (int(held.msgnum) - int(opener)) % 1000
            return 0 < diff <= self.early_span
        return now - held_at <= self.early_nonum

    def _replay_early(self, src: str, now: Optional[float] = None,
                      opener: str = "") -> None:
        now = time.time() if now is None else now
        # Kanal nicht geoeffnet (z. B. alle Mesh-Fenster belegt): Nachrichten
        # liegen lassen statt sie stillschweigend zu verwerfen.
        # Nachreichen, wenn der Kanal offen ist ODER gnos fuer diesen Absender
        # gerade etwas erwartet (z. B. laufende Einlieferung gm:, die keinen
        # Kanal oeffnet; live 22.11. 18:41: Textzeile ueberholte den Kopf).
        expecting = False
        if self.pickup_ok is not None:
            try:
                expecting = bool(self.pickup_ok(src, ""))
            except Exception:
                expecting = False
        if not expecting and (self.is_open is None or not self.is_open(src)):
            return
        with self._track_lock:
            box = self._early.pop(src, [])
        window = self._hold_seconds(src)
        msgs = []
        skipped = 0
        for t, data in box:
            if now - t > window:
                continue
            m, _ = parse_datagram(data, self.node_call, self.own_call, self.prefix,
                                  is_open=lambda _c: True, alt_calls=self.alt_calls)
            if m is None:
                continue
            if self._overtook(m, t, opener, now):
                msgs.append(m)
            else:
                skipped += 1
        if skipped:
            self._trace(f"MESH RX {src}: {skipped} earlier DM(s) without tag "
                        f"not assigned (sent before opening)")

        def order(m):
            if m.msgnum.isdigit() and opener.isdigit():
                return (0, (int(m.msgnum) - int(opener)) % 1000)
            return (1, 0)
        for m in sorted(msgs, key=order):
            self._trace(f"MESH RX {m.src}: assigned late (came before opening)")
            self._deliver(m)

    def _trace(self, text: str) -> None:
        if self.log:
            self.log.info("%s", text)
        if self.on_trace:
            try:
                self.on_trace(text)
            except Exception:
                pass
