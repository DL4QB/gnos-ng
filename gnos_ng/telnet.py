"""Telnet-Gateway fuer mehrere lokale Convers-Benutzer.

Ein normales `telnet` von einem anderen Linux-Terminal verbindet sich zum
gnos-ng-Rechner.  Anmeldung:

    Rufzeichen: DL9TEST
    Passwort:   DL9TEST

Das Passwort ist absichtlich das Rufzeichen selbst (wie im Auftrag
gefordert).  Danach ist der Benutzer Teilnehmer des lokalen Convers-Raums.
Mehrere Telnet-Benutzer koennen gleichzeitig teilnehmen, obwohl die
Mercury-Strecke nur 1:1 kann: sie teilen sich die eine gnos-ng-Instanz.
Nachrichten werden lokal verteilt und - wenn eine AX.25-Verbindung steht -
als `GNOS/1 CONVERS MSG` ueber Mercury weitergegeben.

Der Telnet-Zugang ist ein einfacher Textdienst ohne TLS.  Er sollte nur in
vertrauenswuerdigen Netzen oder ueber einen SSH-Tunnel benutzt werden.
"""

from __future__ import annotations

import queue
import re
import os
import socket
import threading
import time
from typing import Optional

from . import ax25
from . import convers as convmod
from .util import human_age


class TelnetClient:
    def __init__(self, server: "TelnetServer", conn: socket.socket, addr) -> None:
        self.server = server
        self.conn = conn
        self.addr = addr
        self.nick = ""
        self.channel = ""
        self.alive = True
        self.lock = threading.Lock()
        self._rxbuf = bytearray()
        # Ausgabe ueber eine eigene Warteschlange und einen Schreib-Thread:
        # send() blockiert nie.  Vorher schrieb z. B. der KISS-/VARA-
        # Empfangsthread (Convers-Bruecke) direkt in den Socket und hing bei
        # einem stockenden Telnet-Client bis zu 600 s (Review 28.11.).
        self._outq: "queue.Queue[Optional[bytes]]" = queue.Queue(self.OUTQ_MAX)
        self._writer = threading.Thread(target=self._write_loop,
                                        name="telnet-writer", daemon=True)
        self._writer.start()

    OUTQ_MAX = 500          # Zeilen; voll = Client liest nicht mehr -> trennen

    def send(self, text: str) -> None:
        if not self.alive:
            return
        try:
            self._outq.put_nowait((text + "\r\n").encode("utf-8", "replace"))
        except queue.Full:
            # Haengender Client: abmelden statt den Absender aufzuhalten.
            self.alive = False
            self._shutdown_socket()

    def _write_loop(self) -> None:
        while True:
            try:
                data = self._outq.get(timeout=0.5)
            except queue.Empty:
                if not self.alive:
                    return
                continue
            if data is None:
                return
            try:
                with self.lock:
                    self.conn.sendall(data)
            except OSError:
                self.alive = False
                return

    def flush(self, timeout: float = 2.0) -> None:
        """Ausstehende Zeilen noch schreiben (z. B. "73!" vor dem Trennen)."""
        deadline = time.time() + timeout
        while self.alive and not self._outq.empty() and time.time() < deadline:
            time.sleep(0.02)

    def prompt(self) -> None:
        if self.channel:
            self.send(f"{self.nick}@{self.channel}> ")
        else:
            self.send(f"{self.nick}> ")

    @staticmethod
    def _strip_iac(raw: bytes) -> bytes:
        """Telnet-IAC-Sequenzen auf Byte-Ebene vor UTF-8-Dekodierung entfernen (K15)."""
        if 0xFF not in raw:
            return raw
        out = bytearray()
        i = 0
        n = len(raw)
        while i < n:
            b = raw[i]
            if b != 0xFF:
                out.append(b)
                i += 1
                continue
            if i + 1 >= n:
                break
            cmd = raw[i + 1]
            if cmd == 0xFF:
                out.append(0xFF)
                i += 2
            elif cmd == 0xFA:
                # Subnegotiation IAC SB ... IAC SE (FF F0) ueberspringen
                i += 2
                while i < n:
                    if raw[i] == 0xFF and i + 1 < n and raw[i + 1] == 0xF0:
                        i += 2
                        break
                    i += 1
            elif 0xFB <= cmd <= 0xFE:
                # WILL / WONT / DO / DONT + 1 Optionsbyte
                i += 3
            else:
                i += 2
        return bytes(out)

    def readline(self) -> Optional[str]:
        try:
            self.conn.settimeout(600)
            while b"\n" not in self._rxbuf:
                chunk = self.conn.recv(4096)
                if not chunk:
                    if not self._rxbuf:
                        return None
                    break
                self._rxbuf.extend(chunk)
                if len(self._rxbuf) > 16384:
                    break
        except (OSError, ValueError):
            return None
        nl = self._rxbuf.find(b"\n")
        if nl >= 0:
            raw = bytes(self._rxbuf[:nl])
            del self._rxbuf[: nl + 1]
        else:
            raw = bytes(self._rxbuf)
            self._rxbuf.clear()
        raw = self._strip_iac(raw).rstrip(b"\r")
        line = raw.decode("utf-8", "replace")
        line = "".join(ch for ch in line if ch == "\t" or ch >= " ")
        return line

    def run(self) -> None:
        try:
            self.conn.settimeout(60)
            self.send("gnos-ng Convers-Gateway")
            self.send("Login with your amateur radio callsign.")
            self.send("Callsign: ")
            nick = self.readline()
            if nick is None:
                return
            nick = nick.strip().upper()
            self.send("Password (callsign): ")
            password = self.readline()
            if password is None:
                return
            ok, message, nick = self.server.app.telnet_authenticate(
                nick, password.strip())
            if not ok:
                self.send(f"Login failed: {message}")
                return
            if not self.server.register(self, nick):
                self.send("This callsign is already logged in.")
                return
            self.nick = nick
            self.send(f"Welcome {nick}.")
            self.send(self.server.app.telnet_welcome())
            ok, msg = self.server.app.telnet_join(
                self, self.server.default_channel, announce=True
            )
            self.send(msg)
            self.send("Commands: /help /who /convers /invite /leave /topic /me "
                      "/msg /status /bbs /read N /quit")
            while self.alive and self.server.running:
                self.prompt()
                line = self.readline()
                if line is None:
                    break
                line = line.strip()
                if not line:
                    continue
                if line.startswith("/"):
                    if not self.server.command(self, line):
                        break
                else:
                    answer = self.server.app.telnet_message(self, line)
                    if answer:
                        self.send(answer)
        finally:
            self.close(flush=True)
            self.server.unregister(self)

    def _shutdown_socket(self) -> None:
        try:
            self.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def close(self, flush: bool = False) -> None:
        if flush:
            self.flush()
        self.alive = False
        try:
            self._outq.put_nowait(None)
        except queue.Full:
            pass
        self._shutdown_socket()
        try:
            self.conn.close()
        except OSError:
            pass


class TelnetServer:
    def __init__(self, app, cfg, logger=None) -> None:
        self.app = app
        self.cfg = cfg
        self.log = logger
        self.host = cfg.get("telnet", "host", "127.0.0.1")
        self.port = cfg.getint("telnet", "port", 2323)
        self.default_channel = convmod.DEFAULT_CHANNEL
        try:
            self.default_channel = convmod.normalize_channel(
                cfg.get("telnet", "default_channel", convmod.DEFAULT_CHANNEL)
            )
        except ValueError:
            pass
        self.clients: set[TelnetClient] = set()
        # Alle offenen Verbindungen -- auch die, die noch an der Anmeldung
        # stehen und deshalb nicht in clients registriert sind.
        self.connections: set[TelnetClient] = set()
        self.client_threads: set[threading.Thread] = set()
        self.lock = threading.RLock()
        self.running = False
        self.server: Optional[socket.socket] = None
        self.thread: Optional[threading.Thread] = None

    @property
    def enabled(self) -> bool:
        return self.cfg.getbool("telnet", "enabled", True)

    def start(self) -> bool:
        self.running = True
        try:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            if os.name == "nt":
                # Windows: SO_REUSEADDR erlaubt einen zweiten bind auf einen
                # belegten Port (live 26.11.: zwei Instanzen auf 2323).
                exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
                if exclusive is not None:
                    srv.setsockopt(socket.SOL_SOCKET, exclusive, 1)
            else:
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            srv.bind((self.host, self.port))
            srv.listen(16)
            srv.settimeout(0.5)
        except OSError as exc:
            self.running = False
            try:
                srv.close()
            except OSError:
                pass
            if self.log:
                self.log.warning("Telnet server could not start: %s", exc)
            return False
        self.server = srv
        if self.host not in ("127.0.0.1", "::1", "localhost"):
            if self.log:
                self.log.warning("Telnet is bound to %s - the mailbox (%s) "
                                 "is reachable in the network; only use it in "
                                 "trusted networks.", self.host, self.port)
        self.thread = threading.Thread(target=self._accept_loop, name="telnet-accept", daemon=True)
        self.thread.start()
        if self.log:
            self.log.info("Telnet server on %s:%s", self.host, self.port)
        return True

    def _accept_loop(self) -> None:
        while self.running and self.server:
            try:
                conn, addr = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            client = TelnetClient(self, conn, addr)
            t = threading.Thread(target=self._run_client, args=(client,),
                                 name=f"telnet-{addr[0]}", daemon=True)
            with self.lock:
                self.connections.add(client)
                self.client_threads.add(t)
            t.start()

    def _run_client(self, client: TelnetClient) -> None:
        try:
            client.run()
        finally:
            with self.lock:
                self.client_threads.discard(threading.current_thread())
                self.connections.discard(client)

    def register(self, client: TelnetClient, nick: str) -> bool:
        with self.lock:
            if any(c.nick.upper() == nick.upper() and c.alive for c in self.clients):
                return False
            self.clients.add(client)
        return True

    def unregister(self, client: TelnetClient) -> None:
        with self.lock:
            self.clients.discard(client)
        self.app.telnet_leave(client)

    def broadcast(self, text: str, channel: str = "", exclude: Optional[TelnetClient] = None) -> None:
        with self.lock:
            clients = list(self.clients)
        for c in clients:
            if c is exclude or not c.alive:
                continue
            if not channel or c.channel == channel:
                c.send(text)
                c.prompt()

    def send_to_nick(self, nick: str, text: str) -> bool:
        with self.lock:
            target = next((c for c in self.clients
                           if c.nick.upper() == nick.upper() and c.alive), None)
        if target is None:
            return False
        # Senden ausserhalb der Server-Sperre (send() blockiert ohnehin nie).
        target.send(text)
        target.prompt()
        return True

    def who(self, channel: str = "") -> list[str]:
        with self.lock:
            return sorted(c.nick for c in self.clients
                          if c.alive and (not channel or c.channel == channel))

    def command(self, client: TelnetClient, line: str) -> bool:
        cmd, _, rest = line[1:].partition(" ")
        cmd = cmd.lower()
        rest = rest.strip()
        app = self.app
        if cmd in ("quit", "exit", "bye"):
            client.send("73!")
            return False
        if cmd == "help":
            for text in convmod.help_lines():
                client.send(text)
            client.send("Telnet: /status /bbs /read N /who /convers [#channel] "
                        "/invite [#channel] /quit")
            return True
        if cmd in ("who", "names"):
            client.send(app.telnet_who(client))
            return True
        if cmd == "convers":
            ok, msg = app.telnet_join(client, rest or self.default_channel, announce=True)
            client.send(msg)
            client.send(f"Local room. Invite HF with: /invite {client.channel}")
            return True
        if cmd in ("invite", "bridge"):
            client.send(app.telnet_invite(client, rest))
            return True
        if cmd == "leave":
            client.send(app.telnet_leave(client))
            return True
        if cmd == "topic":
            client.send(app.telnet_topic(client, rest))
            return True
        if cmd == "me":
            client.send(app.telnet_action(client, rest))
            return True
        if cmd == "msg":
            target, _, text = rest.partition(" ")
            client.send(app.telnet_private(client, target, text))
            return True
        if cmd == "status":
            client.send(app.telnet_status(client))
            return True
        if cmd == "bbs":
            for text in app.telnet_bbs_list():
                client.send(text)
            return True
        if cmd == "read":
            client.send(app.telnet_bbs_read(rest))
            return True
        client.send(f"Unknown command: /{cmd}  (/help)")
        return True

    def stop(self, join_timeout: float = 3.0) -> None:
        self.running = False
        if self.server:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        with self.lock:
            clients = list(self.clients | self.connections)
            self.clients.clear()
            self.connections.clear()
        for c in clients:
            c.close()
        # Client-Threads geordnet beenden, bevor die App ihre Referenz
        # freigibt -- sonst laufen sie in telnet_leave() ins Leere.
        deadline = time.time() + join_timeout
        with self.lock:
            threads = list(self.client_threads)
        for t in threads:
            remaining = deadline - time.time()
            if remaining <= 0:
                break
            t.join(remaining)
        with self.lock:
            self.client_threads.clear()
        if self.log:
            self.log.info("Telnet server stopped")
