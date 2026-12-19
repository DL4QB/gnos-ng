#!/usr/bin/env python3
"""Fake-VARA: zwei Mercury-ARQ-Endpunkte ueber eine simulierte Funkstrecke.

Jeder Endpunkt bietet Control- (Basisport) und Data-Port (Basisport+1) wie
Mercury.  Ein CONNECT des einen Clients wird zum anderen Endpunkt
weitergeleitet; Datenframes werden im laengenpraefigierten Format von
gnos_ng.vara zwischen den Data-Ports ausgetauscht.

    Terminal 1:  python3 tools/fake_vara.py
    Terminal 2:  python3 -m gnos_ng --config examples/station_a_vara.ini
    Terminal 3:  python3 -m gnos_ng --config examples/station_b_vara.ini

Damit laesst sich der echte ARQ-Pfad (Control 8300/8301) ohne Mercury-
Hardware testen.  Der KISS-Broadcast-Port 8100 wird nicht benutzt.
"""

from __future__ import annotations

import argparse
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class VaraEndpoint:
    def __init__(self, name: str, base_port: int, relay: "VaraRelay", verbose: bool = False) -> None:
        self.name = name
        self.base_port = base_port
        self.relay = relay
        self.verbose = verbose
        self.call = ""
        self.listening = False
        self.control: socket.socket | None = None
        self.data: socket.socket | None = None
        self.control_srv: socket.socket | None = None
        self.data_srv: socket.socket | None = None
        self.peer: "VaraEndpoint | None" = None
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.threads: list[threading.Thread] = []
        self.data_ready = threading.Event()

    def start(self) -> None:
        self.control_srv = self._listen(self.base_port, self._control_loop)
        self.data_srv = self._listen(self.base_port + 1, self._data_loop)

    def _listen(self, port: int, handler) -> socket.socket:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", port))
        srv.listen(1)
        srv.settimeout(0.5)
        t = threading.Thread(target=handler, args=(srv,), daemon=True)
        t.start()
        self.threads.append(t)
        return srv

    def _control_loop(self, srv: socket.socket) -> None:
        while not self.stop.is_set():
            try:
                conn, addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                self.control = conn
            conn.settimeout(0.2)
            self._print(f"Control verbunden: {addr[0]}:{addr[1]}")
            buf = b""
            while not self.stop.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not data:
                    break
                buf += data
                while b"\r" in buf or b"\n" in buf:
                    idx = min([i for i in (buf.find(b"\r"), buf.find(b"\n")) if i >= 0])
                    line = buf[:idx].decode("ascii", "replace").strip()
                    buf = buf[idx + 1 :].lstrip(b"\r\n")
                    if line:
                        self._handle_line(line)
            with self.lock:
                self.control = None
            try:
                conn.close()
            except OSError:
                pass
            self._print("Control getrennt")
            self.relay.endpoint_closed(self)

    def _handle_line(self, line: str) -> None:
        upper = line.upper()
        if self.verbose:
            self._print(f"< {line}")
        if upper.startswith("MYCALL"):
            parts = line.split()
            self.call = parts[1].upper() if len(parts) > 1 else ""
            self.listening = True
            self._send_control("OK")
            if self.call:
                self._send_control(f"REGISTERED {self.call}")
        elif upper.startswith("LISTEN"):
            self.listening = "OFF" not in upper
            self._send_control("OK")
        elif upper.startswith("BW"):
            self._send_control("OK")
        elif upper.startswith("CONNECT"):
            parts = line.split()
            src = parts[1].upper() if len(parts) > 1 else self.call
            dst = parts[2].upper() if len(parts) > 2 else ""
            self.relay.request_connect(self, src, dst)
        elif upper.startswith("DISCONNECT"):
            self._send_control("OK")
            self.relay.end_session(self, "DISCONNECT")
        elif upper in ("ABORT", "LISTEN OFF"):
            self._send_control("OK")
            self.relay.end_session(self, "ABORT")
        else:
            self._send_control("OK")

    def _data_loop(self, srv: socket.socket) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with self.lock:
                self.data = conn
            conn.settimeout(0.2)
            self.data_ready.set()
            self._print("Data verbunden")
            while not self.stop.is_set():
                try:
                    chunk = conn.recv(8192)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                self.relay.forward_data(self, chunk)
            with self.lock:
                self.data = None
            self.data_ready.clear()
            try:
                conn.close()
            except OSError:
                pass
            self._print("Data getrennt")
            return

    def _send_control(self, line: str) -> None:
        with self.lock:
            conn = self.control
            if not conn:
                return
            try:
                conn.sendall((line + "\r").encode("ascii", "replace"))
            except OSError:
                pass
        if self.verbose:
            self._print(f"> {line}")

    def send_data(self, chunk: bytes) -> None:
        with self.lock:
            conn = self.data
            if not conn:
                return
            try:
                conn.sendall(chunk)
            except OSError:
                pass

    def _print(self, text: str) -> None:
        print(f"[{self.name}] {text}", flush=True)

    def close(self) -> None:
        self.stop.set()
        for sock in (self.control, self.data):
            if sock:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    sock.close()
                except OSError:
                    pass
        for srv in (self.control_srv, self.data_srv):
            if srv:
                try:
                    srv.close()
                except OSError:
                    pass


class VaraRelay:
    def __init__(self, verbose: bool = False) -> None:
        self.verbose = verbose
        self.endpoints: dict[str, VaraEndpoint] = {}
        self.sessions: list[tuple[VaraEndpoint, VaraEndpoint]] = []
        self.lock = threading.RLock()
        self.stop = threading.Event()

    def add(self, name: str, base_port: int) -> VaraEndpoint:
        ep = VaraEndpoint(name, base_port, self, self.verbose)
        self.endpoints[name] = ep
        return ep

    def start(self) -> None:
        for ep in self.endpoints.values():
            ep.start()

    def _find_by_call(self, call: str) -> VaraEndpoint | None:
        base = call.upper().split("-")[0]
        for ep in self.endpoints.values():
            if ep.call.split("-")[0] == base:
                return ep
        return None

    def request_connect(self, caller: VaraEndpoint, src: str, dst: str) -> None:
        target = self._find_by_call(dst)
        if not target or target is caller:
            caller._send_control("BUSY")
            return
        if not target.listening:
            caller._send_control("BUSY")
            return
        with self.lock:
            # Eine bestehende Sitzung des Rufers beenden.
            self._drop_sessions_of(caller)
            self.sessions.append((caller, target))
            caller.peer, target.peer = target, caller
        caller._send_control("OK")
        target._send_control("PENDING")
        line = f"CONNECTED {src} {dst} 2300"
        caller._send_control(line)
        target._send_control(line)
        print(f"[relay] {src} <-> {dst} verbunden", flush=True)

    def end_session(self, endpoint: VaraEndpoint, reason: str) -> None:
        with self.lock:
            pair = None
            for a, b in self.sessions:
                if endpoint is a or endpoint is b:
                    pair = (a, b)
                    break
            if not pair:
                endpoint._send_control("DISCONNECTED")
                return
            self.sessions.remove(pair)
            a, b = pair
            a.peer = b.peer = None
        a._send_control("DISCONNECTED")
        b._send_control("DISCONNECTED")
        print(f"[relay] Sitzung beendet ({reason})", flush=True)

    def _drop_sessions_of(self, endpoint: VaraEndpoint) -> None:
        for pair in list(self.sessions):
            if endpoint in pair:
                self.sessions.remove(pair)
                a, b = pair
                a.peer = b.peer = None

    def endpoint_closed(self, endpoint: VaraEndpoint) -> None:
        self.end_session(endpoint, "Client getrennt")

    def forward_data(self, source: VaraEndpoint, chunk: bytes) -> None:
        with self.lock:
            peer = source.peer
        if peer:
            peer.send_data(chunk)

    def close(self) -> None:
        self.stop.set()
        for ep in self.endpoints.values():
            ep.close()


def main() -> int:
    ap = argparse.ArgumentParser(description="Zwei VARA-ARQ-Endpunkte simuliert verbinden")
    ap.add_argument("--port-a", type=int, default=8300, help="ARQ-Basisport A (Default 8300)")
    ap.add_argument("--port-b", type=int, default=8400, help="ARQ-Basisport B (Default 8400)")
    ap.add_argument("-v", "--verbose", action="store_true", help="Kommandos mitloggen")
    args = ap.parse_args()

    relay = VaraRelay(verbose=args.verbose)
    relay.add("A", args.port_a)
    relay.add("B", args.port_b)
    relay.start()
    print(f"Fake-VARA gestartet: A=127.0.0.1:{args.port_a}/{args.port_a + 1}  "
          f"B=127.0.0.1:{args.port_b}/{args.port_b + 1}")
    print("MYCALL der Clients muss zu DL1ABC bzw. DL2ABC passen. Strg-C beendet.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nBeende.")
    finally:
        relay.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
