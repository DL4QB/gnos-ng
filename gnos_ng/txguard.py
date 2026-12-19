"""Gemeinsamer Sendeschutz fuer Webaktionen und Update-Neustarts."""

import time
import threading


class TransmitGate:
    def __init__(self):
        self.lock = threading.RLock()
        self.closed = False


def seal_for_stop(app, get_blockers):
    gate = getattr(app, "_transmit_gate", None)
    if gate is None:
        return get_blockers()
    with gate.lock:
        blockers = get_blockers()
        if not blockers:
            gate.closed = True
        return blockers


def tx_blockers(app, quiet=5.0):
    now = time.time()
    busy_ports = []
    for port in list(getattr(app, "ports", {}).values()):
        mode = getattr(port, "effective_modem", "") or getattr(getattr(port, "cfg", None), "modem", "")
        if mode in ("hamnet", "hamnet-server", "none"):
            continue
        busy = any(_transport_busy(transport) for transport in
                   (getattr(port, "transport", None), getattr(port, "beacon_kiss", None)))
        channel = getattr(port, "channel", None)
        until = getattr(channel, "busy_until", None)
        if callable(until):
            busy = busy or until() > now
        if busy:
            busy_ports.append(str(getattr(port, "name", "")))
    if busy_ports:
        return [{"kind": "tx", "detail": ", ".join(busy_ports)}]
    if now - float(getattr(app, "_last_tx_ts", 0) or 0) < quiet:
        return [{"kind": "tx", "detail": ""}]
    return []


def _transport_busy(transport):
    if getattr(transport, "ptt", False) or getattr(transport, "buffer_bytes", 0):
        return True
    backlog = getattr(transport, "tx_backlog_bytes", None)
    if callable(backlog) and backlog() > 0:
        return True
    queue = getattr(transport, "_sendq", None)
    return queue is not None and not queue.empty()
