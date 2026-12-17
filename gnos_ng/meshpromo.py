"""Kurze Hinweise des Servers an alle im MeshCom (nur auf der CSL/DB0SEP).

Aktiv nur, wenn neben der ``gnos.ini`` eine Datei ``meshpromo.txt`` liegt
(eine Nachricht je Zeile, ``#`` = Kommentar; Vorlage
``examples/meshpromo.txt``).  Gesendet wird viermal am Tag zu zufaelligen
Zeiten zwischen 08:00 und 23:00 (mindestens 2 h Abstand) an ``*``.  Die
Texte werden zuerst der Reihe nach abgearbeitet, danach immer wieder in
zufaelliger Reihenfolge (keiner doppelt, bevor alle dran waren).  Zustand in
``meshpromo.json`` (uebersteht Neustarts, nichts wird doppelt gesendet).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import random
import time
from pathlib import Path
from typing import Optional

PROMO_FILE = "meshpromo.txt"
STATE_FILE = "meshpromo.json"
PER_DAY = 4
START_HOUR = 8
END_HOUR = 23
MIN_GAP = 2 * 3600            # s zwischen zwei Hinweisen eines Tages
MAX_BYTES = 100               # je Text (eine MeshCom-Zeile)
TARGET = "*"
LATE_LIMIT = 30 * 60          # verpasster Termin: nur so spaet noch senden


def load_texts(path: Path) -> list[str]:
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    out = []
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        out.append(line.encode("utf-8")[:MAX_BYTES].decode("utf-8", "ignore"))
    return out


def day_plan(day: dt.date, rng: random.Random) -> list[float]:
    """PER_DAY zufaellige Zeitpunkte zwischen 08 und 23 Uhr, mind. 2 h Abstand."""
    start = dt.datetime.combine(day, dt.time(START_HOUR)).timestamp()
    end = dt.datetime.combine(day, dt.time(END_HOUR)).timestamp()
    span = end - start - (PER_DAY - 1) * MIN_GAP
    picks = sorted(rng.uniform(0, span) for _ in range(PER_DAY))
    return [start + p + i * MIN_GAP for i, p in enumerate(picks)]


class MeshPromo:
    """Plan und Reihenfolge; ``due`` liefert den naechsten Text oder None."""

    def __init__(self, folder: Path, rng: Optional[random.Random] = None) -> None:
        self.text_path = folder / PROMO_FILE
        self.state_path = folder / STATE_FILE
        self.rng = rng or random.Random()
        self.state = self._load()

    def enabled(self) -> bool:
        return self.text_path.is_file()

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

    def _plan_for(self, now: float) -> list[float]:
        day = dt.date.fromtimestamp(now).isoformat()
        # Anzahl je Tag geaendert und heute noch nichts gesendet: neu planen
        replan = (self.state.get("day") == day
                  and len(self.state.get("plan") or []) != PER_DAY
                  and not self.state.get("done"))
        if self.state.get("day") != day or replan:
            self.state["day"] = day
            self.state["done"] = []
            self.state["plan"] = day_plan(dt.date.fromtimestamp(now), self.rng)
            self._save()
        return [float(t) for t in self.state.get("plan", [])]

    def next_text(self, texts: list[str]) -> str:
        """Naechster Text: erste Runde der Reihe nach, dann gemischt."""
        digest = hashlib.sha256("\n".join(texts).encode()).hexdigest()[:16]
        order = [i for i in self.state.get("order") or [] if 0 <= i < len(texts)]
        if self.state.get("digest") != digest:
            # neue oder geaenderte Datei: erste Runde der Reihe nach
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

    def due(self, now: float) -> Optional[str]:
        """Text, wenn jetzt ein Termin faellig ist (und merkt ihn als erledigt)."""
        if not self.enabled():
            return None
        plan = self._plan_for(now)
        done = [float(t) for t in self.state.get("done", [])]
        open_slots = [t for t in plan if t <= now and t not in done]
        if not open_slots:
            return None
        self.state["done"] = [t for t in done if t in plan] + open_slots
        slot = max(open_slots)
        if now - slot > LATE_LIMIT:            # z. B. nach langem Stillstand
            self._save()
            return None
        texts = load_texts(self.text_path)
        if not texts:
            self._save()
            return None
        text = self.next_text(texts)
        self._save()
        return text

    def status(self, now: float) -> str:
        plan = self._plan_for(now)
        done = set(float(t) for t in self.state.get("done", []))
        times = [dt.datetime.fromtimestamp(t).strftime("%H:%M") + (" (sent)" if t in done else "")
                 for t in plan]
        left = len(self.state.get("order") or [])
        return f"plan today {', '.join(times)}; {left} text(s) left in this round"


class MeshPromoMixin:
    """Anbindung an die App: Zeitgeber, Senden an ``*``."""

    def _meshpromo(self) -> MeshPromo:
        promo = getattr(self, "_meshpromo_obj", None)
        if promo is None:
            promo = self._meshpromo_obj = MeshPromo(self.cfg.path.resolve().parent)
        return promo

    def _tick_meshpromo(self, now: float) -> None:
        if now < getattr(self, "_meshpromo_next", 0.0):
            return
        self._meshpromo_next = now + 30.0
        if not self.meshcom:
            return
        promo = self._meshpromo()
        if not promo.enabled():
            return
        text = promo.due(now)
        if not text:
            return
        from . import meshcom as meshmod
        try:
            lines = meshmod.build_lines(text, own_call=self.cfg.mesh_call,
                                        reply_prefix=False, test_prefix="",
                                        max_bytes=self._mesh_max_bytes())
        except ValueError as exc:
            self.log.info("meshpromo: not sent (%s)", exc)
            return
        self.meshcom.send_lines(TARGET, lines[:2], track=False)
        if hasattr(self, "_append_mesh_stream"):
            self._append_mesh_stream(now, "Me", TARGET, text, True, origin="local")
            if hasattr(self, "_stats_daily"):
                self._stats_daily("mesh_live")
        else:
            self._mesh_stream_entries.append((now, "Me", TARGET, text, True))
        win = self._mesh_stream_window()
        if win is not None:
            ts_str = time.strftime("%H:%M", time.localtime(now))
            win.add(f"{ts_str} Me> {text}", "tx")
        self.log.info("meshpromo: sent to %s: %s", TARGET, text)
        self._log_monitor("SYS", None, error=f"MeshCom hint to {TARGET}: {text}")


__all__ = ["MeshPromo", "MeshPromoMixin", "load_texts", "day_plan"]
