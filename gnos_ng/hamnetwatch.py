"""HAMNET-Waechter fuer Ping-Pong-Convers-Knoten.

Prueft per TCP-Connect (Standard-Timeout 10 s) den primaeren und optional
einen sekundaeren Ping-Pong-Convers-Knoten beim Start und alle 120 s.
HAMNET gilt als nicht verfuegbar, wenn alle konfigurierten Knoten 3-mal
hintereinander fehlschlugen, und wieder als verfuegbar ab dem ersten
erfolgreichen Connect irgendeines Knotens.
"""

from __future__ import annotations

import socket
import threading
import time
from typing import Callable, Optional

DEFAULT_INTERVAL = 120.0
DEFAULT_TIMEOUT = 10.0
DEFAULT_MAX_FAILURES = 3


def parse_host_port(spec: str, default_port: int = 3600) -> Optional[tuple[str, int]]:
    """Zerlegt ``host:port`` (oder ``[ipv6]:port``) in ``(host, port)``."""
    raw = (spec or "").strip()
    if not raw:
        return None
    if raw.startswith("["):
        end = raw.find("]")
        if end < 0:
            return None
        host = raw[1:end].strip()
        rest = raw[end + 1:].strip()
        if not rest:
            return (host, default_port) if host else None
        if not rest.startswith(":"):
            return None
        port_str = rest[1:].strip()
    elif ":" in raw:
        host, port_str = raw.rsplit(":", 1)
        host = host.strip()
        port_str = port_str.strip()
    else:
        return (raw, default_port)
    if not host or not port_str.isdigit():
        return None
    port = int(port_str)
    if not (1 <= port <= 65535):
        return None
    return (host, port)


def _tcp_probe(host: str, port: int, timeout: float) -> bool:
    """Standard-Pruefung per TCP-Connect."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _fmt_node(node: tuple[str, int]) -> str:
    return f"{node[0]}:{node[1]}"


class HamnetWatch:
    """Ueberwacht primaeren und sekundaeren Ping-Pong-Knoten per TCP-Connect."""

    def __init__(
        self,
        primary_host: str,
        primary_port: int = 3600,
        backup_spec: str = "",
        *,
        interval: float = DEFAULT_INTERVAL,
        timeout: float = DEFAULT_TIMEOUT,
        max_failures: int = DEFAULT_MAX_FAILURES,
        probe_fn: Optional[Callable[[str, int, float], bool]] = None,
        now_fn: Optional[Callable[[], float]] = None,
        log=None,
        on_monitor: Optional[Callable[[str], None]] = None,
        on_change: Optional[Callable[[bool, Optional[tuple[str, int]]], None]] = None,
    ) -> None:
        host = (primary_host or "").strip()
        self.primary: Optional[tuple[str, int]] = (host, int(primary_port)) if host else None
        self.backup: Optional[tuple[str, int]] = parse_host_port(backup_spec, int(primary_port)) if host else None
        if self.backup == self.primary:
            self.backup = None

        self._nodes: list[tuple[str, int]] = [n for n in (self.primary, self.backup) if n is not None]
        self._interval = max(0.01, float(interval))
        self._timeout = max(0.1, float(timeout))
        self._max_failures = max(1, int(max_failures))
        self._probe = probe_fn or _tcp_probe
        self._now = now_fn or time.time
        self._log = log
        self._on_monitor = on_monitor
        self._on_change = on_change

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

        self._failures: dict[tuple[str, int], int] = {n: 0 for n in self._nodes}
        self._available: bool = bool(self.primary is not None)
        self._since: Optional[float] = None
        self._active: Optional[tuple[str, int]] = self.primary

    @property
    def enabled(self) -> bool:
        return self.primary is not None

    @property
    def available(self) -> bool:
        with self._lock:
            return self._available

    @property
    def since(self) -> Optional[float]:
        with self._lock:
            return self._since

    def failures(self, node: tuple[str, int]) -> int:
        with self._lock:
            return self._failures.get(node, 0)

    def active_target(self) -> Optional[tuple[str, int]]:
        with self._lock:
            return self._active

    def status_dict(self) -> dict:
        with self._lock:
            if self.primary is None:
                return {"enabled": False, "available": False, "since": None, "target": ""}
            return {
                "enabled": True,
                "available": self._available,
                "since": self._since,
                "target": _fmt_node(self._active) if self._active is not None else "",
            }

    def start(self) -> None:
        if not self.enabled:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run, name="hamnet-watch", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        with self._lock:
            thread = self._thread
            self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def _run(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.check_once()
            except Exception:
                if self._log is not None:
                    self._log.exception("HAMNET watch check failed")
            if self._stop_event.wait(self._interval):
                break

    def _emit_msg(self, text: str, level: str = "info") -> None:
        if self._log is not None:
            getattr(self._log, level, self._log.info)("%s", text)
        if self._on_monitor is not None:
            try:
                self._on_monitor(text)
            except Exception:
                pass

    def check_once(self) -> bool:
        """Prueft alle konfigurierten Knoten einmal synchron. Liefert ``available``."""
        if not self.enabled:
            return False

        results: dict[tuple[str, int], bool] = {}
        for node in self._nodes:
            if self._stop_event.is_set():
                return self.available
            try:
                ok = bool(self._probe(node[0], node[1], self._timeout))
            except OSError:
                ok = False
            results[node] = ok

        messages: list[tuple[str, str]] = []
        changed = False
        new_available = False
        new_active: Optional[tuple[str, int]] = None

        with self._lock:
            prev_available = self._available
            prev_active = self._active

            for node, ok in results.items():
                if ok:
                    self._failures[node] = 0
                else:
                    self._failures[node] = self._failures.get(node, 0) + 1

            # Verfuegbarkeit bestimmen: nicht verfuegbar erst wenn ALLE Knoten
            # >= max_failures mal hintereinander fehlschlugen; wieder verfuegbar
            # ab dem ersten erfolgreichen Connect irgendeines Knotens.
            any_ok = any(results.values())
            all_failed = all(
                self._failures.get(n, 0) >= self._max_failures for n in self._nodes
            )
            if any_ok:
                new_available = True
            elif all_failed:
                new_available = False
            else:
                new_available = prev_available

            # Aktives Ziel bestimmen:
            # Immer primaer, solange er nicht max_failures mal hintereinander fehlschlug;
            # dann Backup, falls dieser erreichbar (letzte Pruefung erfolgreich);
            # sobald primaer wieder antwortet (failures == 0), wieder primaer.
            assert self.primary is not None
            pri_fails = self._failures[self.primary]
            if not new_available:
                new_active = None
            elif pri_fails < self._max_failures:
                new_active = self.primary
            elif self.backup is not None and results.get(self.backup, False):
                new_active = self.backup
            else:
                new_active = None

            if not new_available and prev_available:
                self._since = self._now()
            elif new_available:
                self._since = None

            self._available = new_available
            self._active = new_active

            # Meldungen fuer Zustandswechsel erzeugen
            pri_str = _fmt_node(self.primary)
            bak_str = _fmt_node(self.backup) if self.backup else ""
            if prev_available and not new_available:
                if self.backup is not None:
                    messages.append((
                        "warning",
                        f"HAMNET: convers unreachable (primary {pri_str} and backup {bak_str} failed {self._max_failures} attempts)",
                    ))
                else:
                    messages.append((
                        "warning",
                        f"HAMNET: convers node {pri_str} unreachable ({self._max_failures} attempts)",
                    ))
            elif not prev_available and new_available:
                if new_active == self.primary:
                    messages.append(("info", f"HAMNET: convers node {pri_str} reachable again"))
                elif new_active == self.backup:
                    messages.append(("info", f"HAMNET: convers reachable again via backup {bak_str}"))
            elif new_available and prev_active != new_active:
                if prev_active == self.primary and new_active == self.backup:
                    messages.append((
                        "warning",
                        f"HAMNET: convers node {pri_str} unreachable ({self._max_failures} attempts) - using backup {bak_str}",
                    ))
                elif prev_active == self.backup and new_active == self.primary:
                    messages.append((
                        "info",
                        f"HAMNET: primary convers node {pri_str} reachable again - switching back",
                    ))
                elif prev_active is not None and new_active is None:
                    messages.append((
                        "warning",
                        f"HAMNET: convers node {_fmt_node(prev_active)} unreachable",
                    ))
                elif prev_active is None and new_active is not None:
                    messages.append((
                        "info",
                        f"HAMNET: convers node {_fmt_node(new_active)} reachable",
                    ))

            changed = (prev_available != new_available) or (prev_active != new_active)

        for level, msg in messages:
            self._emit_msg(msg, level=level)

        if changed and self._on_change is not None:
            try:
                self._on_change(new_available, new_active)
            except Exception:
                if self._log is not None:
                    self._log.exception("HAMNET watch on_change callback failed")

        return new_available
