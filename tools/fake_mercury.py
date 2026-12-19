#!/usr/bin/env python3
"""Fake-Mercury: zwei KISS-TCP-Ports, die ueber eine simulierte Funkstrecke
miteinander verbunden sind.

Damit lassen sich zwei gnos-ng-Instanzen (Station A und B) auf einem Rechner
testen, ohne echte Mercury-Hardware und ohne Audio-Loopback:

    Terminal 1:  python3 tools/fake_mercury.py
    Terminal 2:  gnos-ng --config examples/station_a.ini
    Terminal 3:  gnos-ng --config examples/station_b.ini

Port A (8100) gehoert zu Station A, Port B (8101) zu Station B.  Jeder
KISS-Rahmen von A wird zu B weitergeleitet und umgekehrt - analog zu zwei
Mercury-Modems, deren Audio-Ein-/Ausgaenge zusammengeschaltet sind.
"""

from __future__ import annotations

import argparse
import queue
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gnos_ng.kiss import KissDecoder, encode_kiss  # noqa: E402


class Endpoint:
    def __init__(self, name: str, port: int, relay: "Relay", verbose: bool = False) -> None:
        self.name = name
        self.port = port
        self.relay = relay
        self.verbose = verbose
        self.server: socket.socket | None = None
        self.client: socket.socket | None = None
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.server.bind(("127.0.0.1", self.port))
        self.server.listen(1)
        self.server.settimeout(0.5)
        self.thread = threading.Thread(target=self._accept_loop, name=f"fake-{self.name}", daemon=True)
        self.thread.start()

    def _accept_loop(self) -> None:
        while not self.stop.is_set():
            try:
                conn, addr = self.server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self.lock:
                if self.client:
                    try:
                        self.client.close()
                    except OSError:
                        pass
                self.client = conn
            conn.settimeout(0.5)
            print(f"[{self.name}] Client verbunden: {addr[0]}:{addr[1]}")
            self._read_loop(conn)
            with self.lock:
                if self.client is conn:
                    self.client = None
            try:
                conn.close()
            except OSError:
                pass
            print(f"[{self.name}] Client getrennt")

    def _read_loop(self, conn: socket.socket) -> None:
        decoder = KissDecoder()
        while not self.stop.is_set():
            try:
                data = conn.recv(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            if not data:
                break
            for port, cmd, payload in decoder.feed(data):
                if self.verbose:
                    print(f"[{self.name}] TX {len(payload)} B KISS port={port} cmd={cmd}")
                self.relay.forward(self.name, port, cmd, payload)

    def send(self, data: bytes) -> None:
        with self.lock:
            conn = self.client
            if not conn:
                return
            try:
                conn.sendall(data)
            except OSError:
                try:
                    conn.close()
                except OSError:
                    pass
                self.client = None

    def close(self) -> None:
        self.stop.set()
        with self.lock:
            if self.client:
                try:
                    self.client.close()
                except OSError:
                    pass
            self.client = None
        if self.server:
            try:
                self.server.close()
            except OSError:
                pass


class Relay:
    def __init__(self, delay: float = 0.05, loss: float = 0.0, verbose: bool = False) -> None:
        self.delay = max(0.0, delay)
        self.loss = max(0.0, min(1.0, loss))
        self.verbose = verbose
        self.q: queue.Queue[tuple[str, int, int, bytes]] = queue.Queue()
        self.endpoints: dict[str, Endpoint] = {}
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.sent = 0
        self.dropped = 0

    def add(self, name: str, port: int) -> Endpoint:
        ep = Endpoint(name, port, self, self.verbose)
        self.endpoints[name] = ep
        return ep

    def start(self) -> None:
        for ep in self.endpoints.values():
            ep.start()
        self.thread = threading.Thread(target=self._relay_loop, name="relay", daemon=True)
        self.thread.start()

    def forward(self, source: str, port: int, cmd: int, payload: bytes) -> None:
        self.q.put((source, port, cmd, payload))

    def _relay_loop(self) -> None:
        import random

        while not self.stop.is_set():
            try:
                source, port, cmd, payload = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            if self.loss and random.random() < self.loss:
                self.dropped += 1
                if self.verbose:
                    print(f"[relay] Frame von {source} verworfen (loss)")
                continue
            target_name = "B" if source == "A" else "A"
            target = self.endpoints.get(target_name)
            if not target:
                continue
            if self.delay:
                time.sleep(self.delay)
            target.send(encode_kiss(payload, port=port, command=cmd))
            self.sent += 1

    def close(self) -> None:
        self.stop.set()
        for ep in self.endpoints.values():
            ep.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Zwei KISS-TCP-Ports ueber eine simulierte Funkstrecke verbinden")
    ap.add_argument("--port-a", type=int, default=8100, help="Port fuer Station A (Default 8100)")
    ap.add_argument("--port-b", type=int, default=8101, help="Port fuer Station B (Default 8101)")
    ap.add_argument("--delay", type=float, default=0.05, help="Verzoegerung in Sekunden pro Frame")
    ap.add_argument("--loss", type=float, default=0.0, help="Frame-Verlust 0..1")
    ap.add_argument("-v", "--verbose", action="store_true", help="Frames mitloggen")
    args = ap.parse_args()

    relay = Relay(delay=args.delay, loss=args.loss, verbose=args.verbose)
    relay.add("A", args.port_a)
    relay.add("B", args.port_b)
    relay.start()
    print(f"Fake-Mercury gestartet: A=127.0.0.1:{args.port_a}  B=127.0.0.1:{args.port_b}")
    print(f"Delay={args.delay}s  Loss={args.loss:.0%}  (Strg-C beendet)")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print(f"\nBeende. Frames weitergereicht: {relay.sent}, verworfen: {relay.dropped}")
    finally:
        relay.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
