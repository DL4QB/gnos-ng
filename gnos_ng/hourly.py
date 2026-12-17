"""Zeitansage alle 6 Stunden (0, 6, 12, 18 Uhr) und lustige Sprueche im
Broadcast-Kanal.

Zwei optionale Rundrufe (``[beacon]``, Vorgabe ``no``; die CSL schaltet sie
spaeter ein):

- ``time_broadcast``: alle 6 Stunden zu den vollen Stunden 0, 6, 12, 18 Uhr
  (lokale Zeit, innerhalb der ersten 90 s, je Stunde hoechstens einmal) der
  Text ``Es ist HH:00 Uhr Ortszeit.``
- ``fun_broadcast``: alle 4 Stunden (zu den vollen Stunden 0/4/8/12/16/20,
  2 min nach der Zeitansage) ein Spruch aus ``gnos_ng/funlines.py``.

Beides laeuft ueber denselben Weg wie der Befehl ``broadcast <text>``
(inklusive HAMNET-Bruecke und Broadcast-Fenster), aber **nur** ueber
Funk/HAMNET (AX.25), **nie** ueber Mercury/Kurzwelle.  Gesendet wird nur,
wenn mindestens ein solcher Port laeuft (Fake-Modus ausgenommen).

Zustand in ``hourly_broadcast.json`` neben der ``mailbox.db``, damit nach
einem Neustart nichts doppelt gesendet wird.  Reihenfolge der Sprueche wie in
``meshpromo.py``: erste Runde der Reihe nach, danach immer wieder gemischt,
keiner doppelt, bevor alle 50 dran waren.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import time
from pathlib import Path
from typing import Optional

from .funlines import FUN_LINES, MAX_BYTES

STATE_FILE = "hourly_broadcast.json"
TIME_WINDOW = 90                # s: Zeitansage nur in den ersten 90 s der Stunde
FUN_MINUTE = 2                  # min: Spruch 2 min nach der vollen Stunde
FUN_HOURS = frozenset({0, 4, 8, 12, 16, 20})
TIME_HOURS = frozenset({0, 6, 12, 18})   # Zeitansage nur alle 6 h (Betreiber 06.12.2026)

__all__ = ["HourlyBroadcast", "HourlyBroadcastMixin", "STATE_FILE", "TIME_WINDOW",
           "FUN_MINUTE", "FUN_HOURS", "TIME_HOURS"]


class HourlyBroadcast:
    """Zeitplan und Spruchreihenfolge; ``time_due``/``fun_due`` liefern den
    naechsten Text oder ``None`` und merken sich das Versenden dauerhaft."""

    def __init__(self, folder: Path, rng: Optional[random.Random] = None) -> None:
        self.state_path = folder / STATE_FILE
        self.rng = rng or random.Random()
        self.state = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except (OSError, ValueError):
            pass
        return {}

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        try:
            tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.state_path)
        except OSError:
            pass

    @staticmethod
    def _slot_key(now: float) -> str:
        lt = time.localtime(now)
        return f"{lt.tm_year}-{lt.tm_mon:02d}-{lt.tm_mday:02d} {lt.tm_hour:02d}"

    def time_due(self, now: float) -> Optional[str]:
        """Ortszeit-Text, wenn jetzt eine neue volle Stunde zu senden ist."""
        lt = time.localtime(now)
        if lt.tm_hour not in TIME_HOURS:
            return None
        if lt.tm_min * 60 + lt.tm_sec > TIME_WINDOW:
            return None
        key = self._slot_key(now)
        if self.state.get("time_hour") == key:
            return None
        self.state["time_hour"] = key
        self._save()
        return f"Es ist {lt.tm_hour:02d}:00 Uhr Ortszeit."

    def fun_due(self, now: float) -> Optional[str]:
        """Naechster Spruch, wenn jetzt der 2-min-Termin einer vollen
        4-Stunden-Stunde erreicht ist, sonst ``None``."""
        lt = time.localtime(now)
        if lt.tm_hour not in FUN_HOURS:
            return None
        if lt.tm_min != FUN_MINUTE:
            return None
        key = self._slot_key(now)
        if self.state.get("fun_slot") == key:
            return None
        self.state["fun_slot"] = key
        text = self._next_line()
        self._save()
        return text

    def _next_line(self) -> str:
        """Naechster Spruch: erste Runde der Reihe nach, dann gemischt."""
        texts = FUN_LINES
        digest = hashlib.sha256("\n".join(texts).encode()).hexdigest()[:16]
        order = [i for i in self.state.get("order") or [] if 0 <= i < len(texts)]
        if self.state.get("digest") != digest:
            order = list(range(len(texts)))
            self.state["digest"] = digest
            self.state["round"] = 1
        elif not order:
            order = list(range(len(texts)))
            self.rng.shuffle(order)
            self.state["round"] = int(self.state.get("round") or 1) + 1
        index = order.pop(0)
        self.state["order"] = order
        return texts[index]


class HourlyBroadcastMixin:
    """Anbindung an die App: Zeitgeber und Versand ueber ``cmd_broadcast``."""

    def _hourly_broadcast(self) -> HourlyBroadcast:
        obj = getattr(self, "_hourly_bc_obj", None)
        if obj is None:
            folder = Path(self.cfg.mailbox_path).expanduser().parent
            obj = self._hourly_bc_obj = HourlyBroadcast(folder)
        return obj

    def _hourly_broadcast_port(self):
        """Ein laufender Funk-/HAMNET-Port (AX.25), sonst ``None``.

        Mercury/Kurzwelle hat die Faehigkeit ``broadcast`` statt ``ui`` und
        wird bewusst ausgelassen."""
        for port in getattr(self, "ports", {}).values():
            if getattr(port, "running", False) and "ui" in getattr(port, "caps", set()):
                return port
        return None

    def _tick_hourly_broadcast(self, now: float) -> None:
        if getattr(self, "fake_enabled", False):
            return                      # Fake-Modus: keine Aussendung
        port = self._hourly_broadcast_port()
        if port is None:
            return
        hb = self._hourly_broadcast()
        if self.cfg.getbool("beacon", "time_broadcast", False):
            text = hb.time_due(now)
            if text:
                self._hourly_send(port, text)
        if self.cfg.getbool("beacon", "fun_broadcast", False):
            text = hb.fun_due(now)
            if text:
                self._hourly_send(port, text)

    def _hourly_send(self, port, text: str) -> None:
        ctx = port if port is not None else self._default_port()
        with self.port_context(ctx):
            self.cmd_broadcast(text, auto=True)
        self.log.info("hourly broadcast: %s", text)
