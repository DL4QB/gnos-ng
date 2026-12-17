"""Convers-Modus: konferenzartiger Chat ueber eine AX.25-Verbindung.

Das historische Convers ist ein Mehrbenutzer-Chatdienst.  Mercury kann nur
eine Gegenstelle gleichzeitig, daher bildet gnos-ng Convers als Konferenz
ueber die bestehende 1:1-Strecke ab: zwei Stationen treten einem Kanal bei,
sehen sich gegenseitig und koennen Topic, Aktionen und private Nachrichten
austauschen.

Seit Phase 3 (Runde 4) laeuft ein Kanal auch ueber mehrere Funk-Ports
gleichzeitig: Ein Port ist die Strecke zu einer Gegenstelle, mehrere Ports
(plus MeshCom und die Telnet-Bruecke) bilden gemeinsam den Kanal.  Jede
Port-Session fuehrt ihren eigenen Zustand; die kanalweite Teilnehmerliste
liegt in ``GnosApp``.

Protokoll (zeilenbasiert, wie Chat/SMTP):

    GNOS/1 CONVERS JOIN   <channel> <nick>
    GNOS/1 CONVERS MSG    <channel> <nick> <text>
    GNOS/1 CONVERS ACTION <channel> <nick> <text>
    GNOS/1 CONVERS PRIV   <channel> <from> <to> <text>
    GNOS/1 CONVERS TOPIC  <channel> <text>
    GNOS/1 CONVERS LEAVE  <channel> <nick>
    GNOS/1 CONVERS WHO    <channel>
    GNOS/1 CONVERS NAMES  <channel> <nick1,nick2,...>
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DEFAULT_CHANNEL = "#gnos"
CHANNEL_RE = re.compile(r"^[#&][A-Za-z0-9_-]{1,23}$")
NICK_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")


def normalize_channel(text: str, default: str = DEFAULT_CHANNEL) -> str:
    text = (text or "").strip()
    if not text:
        return default
    if not text.startswith(("#", "&")):
        text = "#" + text
    if not CHANNEL_RE.match(text):
        raise ValueError(f"Invalid channel: {text}")
    return text.lower()


def normalize_nick(text: str, default: str = "N0CALL") -> str:
    text = (text or "").strip()
    if not text:
        return default
    if not NICK_RE.match(text):
        text = re.sub(r"[^A-Za-z0-9_-]", "", text)[:16]
    return text or default


@dataclass
class ConversState:
    channel: str = DEFAULT_CHANNEL
    nick: str = ""
    topic: str = ""
    peer_nick: str = ""
    members: set[str] = field(default_factory=set)

    def join(self, nick: str) -> None:
        self.nick = normalize_nick(nick)
        self.members = {self.nick}

    def peer_joined(self, nick: str) -> None:
        self.peer_nick = normalize_nick(nick)
        self.members.add(self.peer_nick)

    def peer_left(self) -> None:
        if self.peer_nick:
            self.members.discard(self.peer_nick)
        self.peer_nick = ""

    def member_left(self, nick: str) -> None:
        nick = normalize_nick(nick)
        self.members.discard(nick)
        if self.peer_nick and self.peer_nick.upper() == nick.upper():
            self.peer_nick = ""


def line(verb: str, *parts: str) -> str:
    body = " ".join([verb.upper(), *[str(p) for p in parts]])
    return f"GNOS/1 CONVERS {body}\n"


def parse(arg: str) -> tuple[str, list[str]]:
    parts = arg.strip().split()
    if not parts:
        return "", []
    return parts[0].upper(), parts[1:]


def invite_line(invite_id: str, channel: str, nick: str, topic: str = "") -> str:
    parts = ["INVITE", invite_id, channel, nick]
    if topic:
        parts.append(topic.replace("\n", " "))
    return line(*parts)


def accept_line(invite_id: str, channel: str, nick: str) -> str:
    return line("ACCEPT", invite_id, channel, nick)


def decline_line(invite_id: str, reason: str = "declined") -> str:
    return line("DECLINE", invite_id, reason.replace("\n", " "))


def join_line(channel: str, nick: str) -> str:
    return line("JOIN", channel, nick)


def msg_line(channel: str, nick: str, text: str) -> str:
    return line("MSG", channel, nick, text.replace("\n", " "))


def action_line(channel: str, nick: str, text: str) -> str:
    return line("ACTION", channel, nick, text.replace("\n", " "))


def priv_line(channel: str, sender: str, target: str, text: str) -> str:
    return line("PRIV", channel, sender, target, text.replace("\n", " "))


def topic_line(channel: str, topic: str) -> str:
    return line("TOPIC", channel, topic.replace("\n", " "))


def leave_line(channel: str, nick: str) -> str:
    return line("LEAVE", channel, nick)


def who_line(channel: str) -> str:
    return line("WHO", channel)


def names_line(channel: str, members) -> str:
    return line("NAMES", channel, ",".join(sorted(members)))


def help_lines() -> list[str]:
    return [
        "Convers commands:",
        "  /join #channel    change channel",
        "  /leave, /quit     leave convers",
        "  /topic [text]     show/set topic",
        "  /who, /names      show members",
        "  /msg <nick> text  private message",
        "  /me <action>      show an action",
        "  /nick <name>      change own name",
        "  /help             this help",
        "  text              send to the channel",
    ]
