#!/usr/bin/env python3
"""Fake-Gegenstelle fuer gnos-ng.

Startet eine headless gnos-ng-Instanz (Default DL2ABC an Mercury-Port 8101)
und beantwortet eingehende Chatzeilen, Mails und Dateien automatisch.
Damit lassen sich alle Kommandos der eigenen Station testen, ohne ein
zweites Terminal manuell zu bedienen.

    python3 tools/fake_mercury.py
    python3 tools/fake_station.py
    python3 -m gnos_ng --config examples/station_a.ini
"""

from __future__ import annotations

import argparse
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gnos_ng import convers as convmod
from gnos_ng.app import GnosApp
from gnos_ng.config import Config
from gnos_ng.util import setup_logging


class FakeStation(GnosApp):
    """gnos-ng mit automatischen Antworten auf Chat, Mail und Dateien."""

    def __init__(self, cfg: Config, logger, name: str) -> None:
        super().__init__(cfg, logger)
        self.name = name
        self._greeted_peers: set[str] = set()

    # -- Chat ----------------------------------------------------------
    def on_chat_text(self, peer: str, text: str) -> None:
        super().on_chat_text(peer, text)
        print(f"[{self.name}] Chat von {peer}: {text}", flush=True)
        if not self.link or not self.link.connected or self.mode != "chat":
            return
        low = text.lower()
        if "hilfe" in low or "help" in low:
            reply = ("DL2ABC Bot: c/connect, d/disconnect, m/mail, bbs, "
                     "mheard, monitor, status, send <datei>, beacon, win")
        elif "73" in low:
            reply = "73 von DL2ABC, bis zum naechsten Mal!"
        elif "status" in low:
            reply = "DL2ABC Bot ist QRV."
        else:
            reply = f"DL2ABC hier, empfangen: {text}"
        # Keine Selbstgespraeche und keine Antwort auf die eigene Antwort.
        if not text.startswith("DL2ABC hier"):
            self.link.send_data(f"GNOS/1 CHAT {reply}\n".encode("utf-8", "replace"))
            self.win.add(f"TX> {reply}", "tx")

    # -- Convers -------------------------------------------------------
    def on_convers_message(self, peer: str, channel: str, nick: str, text: str) -> None:
        print(f"[{self.name}] Convers {channel} {nick}: {text}", flush=True)
        if not self.link or not self.link.connected or not self.convers:
            return
        reply = f"{self.convers.nick} hier im Raum {channel}: {text}"
        self.link.send_data(convmod.msg_line(
            channel, self.convers.nick, reply).encode())
        self.win.add(f"[{channel}] {self.convers.nick}> {reply}", "tx")

    # -- Mail ----------------------------------------------------------
    def on_mail_received(self, text: str) -> None:
        super().on_mail_received(text)
        print(f"[{self.name}] Mail: {text}", flush=True)
        inbox = self.store.list_inbox(limit=1)
        if not inbox:
            return
        msg = inbox[0]
        if msg.from_call == self.cfg.base_call:
            return
        body = (
            "Hallo %s,\n\n"
            "dies ist die automatische Antwort von %s.\n"
            "Deine Mail mit Betreff '%s' ist angekommen.\n\n"
            "73, DL2ABC (Fake-Station)\n"
        ) % (msg.from_call, self.cfg.local_call, msg.subject)
        reply = self.store.queue_outgoing(
            self.cfg.base_call, msg.from_call, f"Re: {msg.subject}", body
        )
        print(f"[{self.name}] Antwortmail #{reply.id} an {msg.from_call} "
              f"in die Warteschlange gelegt", flush=True)
        # Der SMTP-Server belegt den Kanal noch; der Dispatcher wartet selbst,
        # bis die Verbindung frei ist.
        threading.Timer(0.5, lambda: self.dispatcher.schedule(msg.from_call)).start()

    # -- Dateien -------------------------------------------------------
    def on_file_end(self, tid: str) -> None:
        receive_dir = self.file_receiver.receive_dir
        before = {p.name for p in receive_dir.glob("*") if p.is_file()}
        super().on_file_end(tid)
        after = {p.name for p in receive_dir.glob("*") if p.is_file()}
        new_files = sorted(after - before)
        if new_files and self.link and self.link.connected:
            text = f"Datei '{new_files[0]}' empfangen, danke! 73 von DL2ABC"
            self.link.send_data(f"GNOS/1 CHAT {text}\n".encode())
            self.win.add(f"TX> {text}", "tx")
            print(f"[{self.name}] Datei empfangen: {new_files[0]}", flush=True)

    # -- Begruessung ---------------------------------------------------
    def on_link_state(self, state: str, info: dict, *, port=None) -> None:
        super().on_link_state(state, info, port=port)
        peer = info.get("peer", "")
        if state == "connected" and self.mode == "chat" and peer and peer not in self._greeted_peers:
            self._greeted_peers.add(peer)

            def greet() -> None:
                time.sleep(0.5)
                if self.link and self.link.connected and self.mode == "chat":
                    text = "DL2ABC Bot QRV. 'hilfe' fuer die Testkommandos."
                    self.link.send_data(f"GNOS/1 CHAT {text}\n".encode())
                    self.win.add(f"TX> {text}", "tx")

            threading.Thread(target=greet, daemon=True).start()


def main() -> int:
    ap = argparse.ArgumentParser(description="Automatische gnos-ng-Gegenstelle")
    ap.add_argument("--config", "-c", default="examples/station_fake.ini",
                    help="INI-Konfiguration (Default examples/station_fake.ini)")
    ap.add_argument("--callsign", default=None, help="Rufzeichen ueberschreiben")
    ap.add_argument("--mercury", default=None, metavar="HOST:PORT",
                    help="Mercury-Endpunkt ueberschreiben")
    ap.add_argument("--name", default="DL2ABC", help="Name fuer Logausgaben")
    args = ap.parse_args()

    cfg = Config(args.config)
    if args.callsign:
        base, _, ssid = args.callsign.upper().partition("-")
        cfg.set("station", "callsign", base)
        if ssid:
            cfg.set("station", "ssid", ssid)
    if args.mercury:
        host, _, port = args.mercury.partition(":")
        if host:
            cfg.set("mercury", "host", host)
        if port:
            cfg.set("mercury", "port", port)

    logger = setup_logging(cfg.log_path, console=True)
    app = FakeStation(cfg, logger, args.name)
    stop = threading.Event()

    def shutdown(signum=None, frame=None) -> None:
        stop.set()
        app.running = False

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)

    app.start()
    print(f"Fake-Station {cfg.local_call} auf Mercury "
          f"{cfg.get('mercury', 'host')}:{cfg.get('mercury', 'port')}", flush=True)
    print("Beantwortet Chat, Mail und Dateien. Strg-C beendet.", flush=True)
    try:
        while app.running and not stop.is_set():
            time.sleep(0.5)
    finally:
        app.stop()
        print("Fake-Station beendet.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
