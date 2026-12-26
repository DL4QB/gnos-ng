"""MHeard-Tabelle: welche Stationen wurden im Netzwerkverkehr gehoert?

Historisch fuehrte der TNC eine Liste der gehoerten Stationen (AX.25
maxheard).  gnos-ng baut sie aus jedem empfangenen AX.25-Frame auf und nutzt
sie als Ausloeser fuer den SMTP-Versand: Post wird erst dann aktiv zugestellt,
wenn die Zielstation tatsaechlich auf dem Kanal erscheint.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .ax25 import Address, parse_call

_VERSION_RE = re.compile(r"^\d{1,3}\.\d{1,3}\.\d{1,3}$")
_SERVICE_SSIDS = (7, 10, 11)


def validate_version(version: object) -> str:
    """gnos-Version streng pruefen (nur x.y.z), sonst leer."""
    text = str(version or "").strip()
    return text if _VERSION_RE.fullmatch(text) else ""


def _is_valid_mheard_call(call: str, ssid: int) -> bool:
    """Nur gueltige Rufzeichen in MHeard aufnehmen (defekte Pakete filtern)."""
    from .config import is_valid_callsign

    station = f"{call}-{ssid}" if ssid else call
    return is_valid_callsign(station, allow_mesh_ssid=False)


@dataclass
class MheardEntry:
    call: str
    ssid: int
    first_heard: float
    last_heard: float
    count: int = 1
    last_type: str = ""
    via: str = ""
    frames: dict[str, int] = field(default_factory=dict)
    # Funk-Port, auf dem die Station zuletzt gehoert wurde (Phase 3).
    port: str = ""
    # Port -> Zeitpunkt des letzten Hoerens (eine Station kann auf zwei
    # Ports gleichzeitig gehoert werden; ``port`` ist der juengste).
    ports: dict[str, float] = field(default_factory=dict)
    version: str = ""

    @property
    def station(self) -> str:
        return f"{self.call}-{self.ssid}" if self.ssid else self.call

    def age(self, now: Optional[float] = None) -> float:
        return (now or time.time()) - self.last_heard

    def heard_at(self, port_name: str) -> float:
        """Zeitpunkt des letzten Hoerens auf ``port_name`` (0.0 = nie).

        ``last_heard`` ist die massgebliche Zeit des Ports, auf dem zuletzt
        gehoert wurde (``port``).  Die anderen Ports tragen ihren eigenen
        Zeitstempel in ``ports``.  Aeltere Eintraege ohne ``port`` gelten
        fuer jeden Port wie bisher ueber ``last_heard``.
        """
        name = (port_name or "").strip().lower()
        if not self.port or name == self.port:
            return self.last_heard
        return self.ports.get(name, 0.0)


class MheardTable:
    def __init__(self, max_entries: int = 20,
                 on_new: Optional[Callable[[MheardEntry], None]] = None,
                 port_provider: Optional[Callable[[], str]] = None,
                 keep_seconds: float = 7 * 86400.0,
                 on_heard: Optional[Callable[[MheardEntry], None]] = None) -> None:
        self.max_entries = max(1, max_entries)
        # Nicht mehr gehoerte Stationen fallen nach dieser Zeit heraus und
        # erscheinen erst wieder, wenn sie neu gehoert werden (0 = nie).
        self.keep_seconds = max(0.0, keep_seconds)
        self.on_new = on_new
        self.on_heard = on_heard
        # Liefert den Port des aktuellen GnosApp-Kontexts (Phase 3).
        self.port_provider = port_provider
        self._entries: dict[str, MheardEntry] = {}
        self._pending_versions: dict[str, str] = {}
        self._lock = threading.RLock()

    def expire(self, now: Optional[float] = None) -> int:
        """Zu alte Eintraege entfernen; Anzahl."""
        if self.keep_seconds <= 0:
            return 0
        limit = (time.time() if now is None else now) - self.keep_seconds
        with self._lock:
            old = [k for k, e in self._entries.items() if e.last_heard < limit]
            for key in old:
                del self._entries[key]
            return len(old)

    def clear(self) -> int:
        """Alle Eintraege leeren; liefert die bisherige Anzahl."""
        with self._lock:
            n = len(self._entries)
            self._entries.clear()
            self._pending_versions.clear()
            return n

    def heard(self, addr: Address, frame_type: str = "", via: str = "",
              port: Optional[str] = None) -> tuple[Optional[MheardEntry], bool]:
        if not _is_valid_mheard_call(addr.call, addr.ssid):
            return None, False
        key = str(addr)
        now = time.time()
        if port is None and self.port_provider is not None:
            try:
                port = self.port_provider() or ""
            except Exception:
                port = ""
        port = (port or "").strip().lower()
        is_new = False
        self.expire(now)
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = MheardEntry(
                    call=addr.call,
                    ssid=addr.ssid,
                    first_heard=now,
                    last_heard=now,
                    last_type=frame_type,
                    via=via,
                    port=port,
                    ports={port: now} if port else {},
                )
                self._entries[key] = entry
                is_new = True
                # Aeltesten Eintrag entfernen, wenn die Tabelle voll ist.
                if len(self._entries) > self.max_entries:
                    oldest_key = min(self._entries,
                                     key=lambda k: self._entries[k].last_heard)
                    self._entries.pop(oldest_key, None)
            else:
                entry.last_heard = now
                entry.count += 1
                entry.ssid = addr.ssid
                entry.last_type = frame_type
                # 0.47.75: letzter Empfangsweg - direkter Frame setzt via
                # zurueck (sonst bliebe ein alter Digipeater-Weg stehen).
                entry.via = via or ""
                if port:
                    entry.port = port
                    entry.ports[port] = now
            if not entry.version:
                pending = self._pending_versions.pop(key, "")
                if pending:
                    entry.version = pending
                elif addr.ssid in _SERVICE_SSIDS:
                    entry.version = self._find_base_version(addr.call)
            entry.frames[frame_type] = entry.frames.get(frame_type, 0) + 1
            snapshot = entry
        if is_new and self.on_new:
            try:
                self.on_new(snapshot)
            except Exception:
                pass
        if self.on_heard:
            try:
                self.on_heard(snapshot)
            except Exception:
                pass
        return snapshot, is_new

    def _find_base_version(self, base_call: str) -> str:
        """Bekannte Version zu einem Grundrufzeichen suchen (fuer Dienst-SSIDs)."""
        base = base_call.upper()
        same = [e for e in self._entries.values()
                if e.call.upper() == base and e.version]
        if same:
            best = max(same, key=lambda e: (e.ssid == 0, e.last_heard))
            return best.version
        for k, v in reversed(list(self._pending_versions.items())):
            if k == base or k.startswith(f"{base}-"):
                return v
        return ""

    def set_version(self, call: str, version: str) -> bool:
        """gnos-Version fuer ein Rufzeichen setzen (inkl. Dienst-SSIDs 7, 10, 11)."""
        ver = validate_version(version)
        if not ver:
            return False
        try:
            addr = parse_call(call)
        except ValueError:
            return False
        if not _is_valid_mheard_call(addr.call, addr.ssid):
            return False
        key = str(addr).upper()
        base = addr.call.upper()
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None:
                entry.version = ver
            else:
                self._pending_versions[key] = ver
                limit = max(100, self.max_entries * 4)
                while len(self._pending_versions) > limit:
                    oldest = next(iter(self._pending_versions))
                    self._pending_versions.pop(oldest, None)
            for svc_ssid in _SERVICE_SSIDS:
                svc_key = f"{base}-{svc_ssid}"
                svc_entry = self._entries.get(svc_key)
                if svc_entry is not None and not svc_entry.version:
                    svc_entry.version = ver
        return True

    def touch(self, call: str, frame_type: str = "HEARD") -> Optional[MheardEntry]:
        try:
            addr = Address(call.upper().split("-")[0], 0)
        except ValueError:
            return None
        entry, _ = self.heard(addr, frame_type)
        return entry

    def has(self, call: str, max_age: Optional[float] = None) -> bool:
        base = call.upper().split("-")[0]
        self.expire()
        with self._lock:
            same = [e for e in self._entries.values()
                    if e.call.upper() == base]
            if max_age is not None:
                same = [e for e in same if e.age() <= max_age]
            return bool(same)

    def get(self, call: str) -> Optional[MheardEntry]:
        full = call.upper()
        base = full.split("-")[0]
        self.expire()
        with self._lock:
            same = [e for e in self._entries.values()
                    if e.call.upper() == base]
            if not same:
                return None
            # Exakten Eintrag nehmen, wenn er der neueste ist; sonst den
            # neuesten gleichen Basisrufs (andere SSID).
            return max(same, key=lambda e: e.last_heard)

    def get_exact(self, call: str, fallback_base: bool = True) -> Optional[MheardEntry]:
        """Exakten SSID-Eintrag liefern, optional mit Fallback auf den neuesten Basisruf."""
        full = call.upper()
        base = full.split("-")[0]
        self.expire()
        with self._lock:
            exact = self._entries.get(full)
            if exact is not None:
                return exact
            if not fallback_base:
                return None
            same = [e for e in self._entries.values()
                    if e.call.upper() == base]
            if not same:
                return None
            return max(same, key=lambda e: e.last_heard)

    def candidates(self, call: str, max_age: Optional[float] = None) -> list[str]:
        """Zielstationen fuer ``call``: exakte SSID zuerst (falls gehoert),
        danach alle anderen gehoerten SSIDs desselben Basisrufs, neueste zuerst."""
        full = call.upper()
        base = full.split("-")[0]
        self.expire()
        with self._lock:
            same = [e for e in self._entries.values() if e.call.upper() == base]
        if max_age is not None:
            same = [e for e in same if e.age() <= max_age]
        same.sort(key=lambda e: e.last_heard, reverse=True)
        out = [e.station.upper() for e in same]
        if full in out:
            out.remove(full)
            out.insert(0, full)
        return out

    def snapshot(self) -> list[MheardEntry]:
        self.expire()
        with self._lock:
            return sorted(self._entries.values(), key=lambda e: e.last_heard, reverse=True)

    # -- Persistenz -----------------------------------------------------
    def save(self, path: Path | str) -> None:
        path = Path(path).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.expire()
        with self._lock:
            data = [
                {
                    "call": e.call,
                    "ssid": e.ssid,
                    "first_heard": e.first_heard,
                    "last_heard": e.last_heard,
                    "count": e.count,
                    "last_type": e.last_type,
                    "via": e.via,
                    "frames": e.frames,
                    "port": e.port,
                    "ports": e.ports,
                    "version": e.version,
                }
                for e in self._entries.values()
            ]
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def load(self, path: Path | str) -> int:
        path = Path(path).expanduser()
        if not path.is_file():
            return 0
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return 0
        loaded = 0
        with self._lock:
            for item in data if isinstance(data, list) else []:
                try:
                    call = str(item["call"]).upper()
                    ssid = int(item.get("ssid", 0))
                    if not call or not 0 <= ssid <= 15:
                        continue
                    if not _is_valid_mheard_call(call, ssid):
                        continue
                    entry = MheardEntry(
                        call=call,
                        ssid=ssid,
                        first_heard=float(item.get("first_heard", 0)),
                        last_heard=float(item.get("last_heard", 0)),
                        count=int(item.get("count", 1)),
                        last_type=str(item.get("last_type", "")),
                        via=str(item.get("via", "")),
                        frames=dict(item.get("frames", {})),
                        port=str(item.get("port", "") or "").lower(),
                        ports={str(k).lower(): float(v) for k, v in
                               dict(item.get("ports", {}) or {}).items()},
                        version=validate_version(item.get("version", "")),
                    )
                except (KeyError, TypeError, ValueError):
                    continue
                if (self.keep_seconds > 0
                        and entry.last_heard < time.time() - self.keep_seconds):
                    continue
                self._entries[entry.station] = entry
                loaded += 1
            if len(self._entries) > self.max_entries:
                for e in sorted(self._entries.values(), key=lambda x: x.last_heard)[
                    : len(self._entries) - self.max_entries
                ]:
                    self._entries.pop(e.station, None)
        return loaded

    def __len__(self) -> int:
        self.expire()
        with self._lock:
            return len(self._entries)
