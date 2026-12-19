"""Virtuelle Mesh-Gruppenkanaele ("MeshGrp 1..4") fuer die Weboberflaeche.

Vier feste Kanaele (Indizes 901..904) ohne echte ``Window``-Objekte im Kern.
Die Gruppenbelegung liegt in ``mesh_groups.json`` neben ``mailbox.db``, der
Verlauf kommt aus ``app._mesh_stream_entries``.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional

MESHGRP_BASE = 901
SLOT_COUNT = 4
DEFAULT_GROUPS = ("262", "", "", "")
MAX_ENTRIES = 300
MAX_TEXT_LEN = 500
_GROUP_RE = re.compile(r"^[A-Z0-9-]{1,9}$")


def is_group_index(index) -> Optional[int]:
    """Kanalnummer 1..4 liefern, wenn ``index`` 901..904 ist, sonst None."""
    try:
        idx = int(index)
    except (TypeError, ValueError):
        return None
    if MESHGRP_BASE <= idx < MESHGRP_BASE + SLOT_COUNT:
        return idx - MESHGRP_BASE + 1
    return None


def _clean(text, max_len: int = MAX_TEXT_LEN) -> str:
    """Eingabe bereinigen: Steuerzeichen entfernen, begrenzen."""
    s = str(text or "")
    s = "".join(ch for ch in s if ch == "\t" or (ord(ch) >= 32 and ord(ch) != 127))
    s = s.replace("\t", " ").strip()
    return s[:max_len]


class MeshGroups:
    """Zustand und API-Logik der vier Mesh-Gruppenkanaele."""

    def __init__(self, app) -> None:
        self.app = app
        self._lock = threading.Lock()
        self._slots = [
            {
                "slot": i + 1,
                "group": DEFAULT_GROUPS[i],
                "seq": 0,
                "unread": 0,
                "event": None,
            }
            for i in range(SLOT_COUNT)
        ]
        self._polled_once = False
        self._last_entry = None
        self._last_ts = 0.0
        self._reported_seq = [0] * SLOT_COUNT
        self._load()

    def enabled(self) -> bool:
        """True, wenn MeshCom aktiv/konfiguriert ist oder Mesh Live lesend laeuft."""
        return bool(
            getattr(self.app, "meshcom", None) is not None
            or self.app.cfg.getbool("meshcom", "enabled", False)
            or not self.app.simple_ui
        )

    def _path(self) -> Path:
        return Path(self.app.cfg.mailbox_path).parent / "mesh_groups.json"

    def _load(self) -> None:
        path = self._path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self.app.log.warning("mesh_groups.json could not be read: %s", exc)
            return
        try:
            data = json.loads(raw)
        except ValueError as exc:
            self.app.log.warning("Invalid mesh_groups.json (using defaults): %s", exc)
            return
        if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
            self.app.log.warning("Invalid mesh_groups.json format (using defaults).")
            return
        groups = data["groups"]
        if len(groups) != SLOT_COUNT:
            self.app.log.warning("Invalid mesh_groups.json length (using defaults).")
            return
        parsed: list[str] = []
        for item in groups:
            if not isinstance(item, str):
                self.app.log.warning("Invalid mesh_groups.json entry (using defaults).")
                return
            grp = _clean(item, 32).upper()
            if grp and not _GROUP_RE.match(grp):
                self.app.log.warning("Invalid group '%s' in mesh_groups.json (using defaults).", grp)
                return
            parsed.append(grp)
        with self._lock:
            for i, grp in enumerate(parsed):
                self._slots[i]["group"] = grp

    def _save_locked(self) -> None:
        path = self._path()
        tmp = path.with_suffix(".tmp")
        payload = {"groups": [s["group"] for s in self._slots]}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def _slot_locked(self, slot_num: int) -> dict:
        return self._slots[slot_num - 1]

    def _meta_locked(self, slot: dict) -> dict:
        return {
            "index": MESHGRP_BASE + slot["slot"] - 1,
            "number": 0,
            "title": f"MeshGrp {slot['slot']}",
            "kind": "mesh_group",
            "slot": slot["slot"],
            "group": slot["group"],
            "target": "",
            "call": "",
            "status": "idle",
            "unread": slot["unread"],
            "seq": slot["seq"],
            "dialog": False,
            "dialog_kind": "",
            "max_bytes": self.app._mesh_max_bytes(),
            "confirm": False,
            "readonly": not self.app.mesh_node_active(),
            "sync_server": self.app._meshsync_target() or "",
        }

    def metas(self) -> list[dict]:
        """Metadaten aller vier Kanaele (leer, wenn MeshCom aus ist)."""
        if not self.enabled():
            return []
        with self._lock:
            return [self._meta_locked(s) for s in self._slots]

    def meta(self, slot_num: int) -> Optional[dict]:
        """Metadaten eines Kanals (1..4) oder None."""
        if not (1 <= slot_num <= SLOT_COUNT) or not self.enabled():
            return None
        with self._lock:
            return self._meta_locked(self._slot_locked(slot_num))

    def view(self, index) -> Optional[dict]:
        """Ansicht fuer GET /api/window?index=901..904."""
        slot_num = is_group_index(index)
        if slot_num is None or not self.enabled():
            return None
        with self._lock:
            slot = self._slot_locked(slot_num)
            meta = self._meta_locked(slot)
            group = slot["group"]
            event = dict(slot["event"]) if slot["event"] else None
        entries: list[dict] = []
        if group:
            live = getattr(self.app, "_mesh_live_entries", None)
            lock = getattr(self.app, "_mesh_live_lock", None)
            if live and lock is not None:
                with lock:
                    items = [
                        (float(e["ts"]), e["src"], e["dst"], e["text"],
                         bool(e.get("own", False)), e.get("origin") == "sync")
                        for e in live
                    ]
            else:
                items = [
                    (ts, src, dst, text, own, False)
                    for ts, src, dst, text, own in list(self.app._mesh_stream_entries)
                ]
            for ts, src, dst, text, own, is_sync in items:
                if (dst or "").upper() == group:
                    if not own and hasattr(self.app, "_is_stream_ignored") and self.app._is_stream_ignored(text):
                        continue
                    shown = f"{text} \u21ba" if is_sync else text
                    entries.append({
                        "kind": "out" if own else "in",
                        "text": shown,
                        "tag": "tx" if own else "rx",
                        "sender": "Me" if own else src,
                        "ts": ts,
                        "status": "",
                    })
            if len(entries) > MAX_ENTRIES:
                entries = entries[-MAX_ENTRIES:]
        return {"window": meta, "event": event, "entries": entries}

    def _build_lines(self, text: str) -> list[str]:
        from .. import meshcom as meshmod
        prefix = self.app._mesh_live_prefix()
        return meshmod.build_lines(
            text,
            own_call=prefix or self.app.cfg.mesh_call,
            reply_prefix=bool(prefix),
            test_prefix=self.app.cfg.get("meshcom", "test_prefix", ""),
            max_bytes=self.app._mesh_max_bytes(),
        )

    def input(self, index, raw_text: str) -> dict:
        """Eingabe in einen Gruppenkanal: sofort an die Gruppe senden, ohne
        Rueckfrage (Betreiber 05.12.2026; anders als Mesh Live)."""
        with self.app._input_lock:
            slot_num = is_group_index(index)
            if slot_num is None or not self.enabled():
                return {"ok": False, "error": "window", "lines": []}
            if not self.app.mesh_node_active():
                server = self.app._meshsync_target() or "server"
                return {
                    "ok": False,
                    "lines": [(
                        f"Mesh Live is read-only here (no MeshCom node) - "
                        f"messages come from {server} via sync.",
                        "warn",
                    )],
                }
            if getattr(self.app, "meshcom", None) is None:
                return {"ok": False, "lines": [("MeshCom is not active.", "warn")]}
            text = _clean(raw_text)
            with self._lock:
                slot = self._slot_locked(slot_num)
                group = slot["group"]
            if not group:
                return {"ok": False, "lines": [("No group set for this channel.", "warn")]}
            if not text:
                return {"ok": False, "lines": [("Message must not be empty.", "warn")]}
            if text[0] in (":", "/"):
                return {"ok": False, "lines": [("Commands are not possible in a group channel.", "warn")]}
            try:
                lines = self._build_lines(text)
            except ValueError as exc:
                return {"ok": False, "lines": [(f"MeshCom: {exc}", "warn")]}
            if len(lines) > self.app.SHOUT_MAX_LINES:
                return {
                    "ok": False,
                    "lines": [(
                        f"MeshCom: too long ({len(lines)} lines, at most "
                        f"{self.app.SHOUT_MAX_LINES}) - nothing sent.",
                        "warn",
                    )],
                }
            self.app.meshcom.send_lines(group, lines, track=False)
            now = time.time()
            if hasattr(self.app, "_append_mesh_stream"):
                self.app._append_mesh_stream(now, "Me", group, text, True, origin="local")
                if hasattr(self.app, "_stats_daily"):
                    self.app._stats_daily("mesh_live")
            else:
                self.app._mesh_stream_entries.append((now, "Me", group, text, True))
            win = self.app._mesh_stream_window()
            if (win is not None and self.app._mesh_stream_enabled
                    and (self.app._mesh_stream_target or "").upper() == group):
                ts_str = time.strftime("%H:%M", time.localtime(now))
                win.add(f"{ts_str} Me> {text}", "tx")
            return {"ok": True, "lines": []}

    def cancel(self, index) -> dict:
        """Gruppenkanaele haben keine Rueckfrage: nichts abzubrechen."""
        if is_group_index(index) is None or not self.enabled():
            return {"ok": False, "error": "window", "lines": []}
        return {"ok": True, "lines": []}

    def seen(self, index) -> None:
        """Ungelesen-Zaehler eines Gruppenkanals auf 0 setzen."""
        slot_num = is_group_index(index)
        if slot_num is None:
            return
        with self._lock:
            self._slot_locked(slot_num)["unread"] = 0

    def set_group(self, slot_num, raw_group: str) -> dict:
        """Gruppe fuer Kanal 1..4 setzen und dauerhaft speichern."""
        try:
            num = int(slot_num)
        except (TypeError, ValueError):
            num = 0
        if not (1 <= num <= SLOT_COUNT):
            return {"ok": False, "lines": [("Invalid channel slot (1-4).", "warn")]}
        group = _clean(raw_group).upper()
        if group and not _GROUP_RE.match(group):
            return {
                "ok": False,
                "lines": [(f"Invalid group '{group}' - use A-Z, 0-9, '-' (max 9 chars).", "warn")],
            }
        with self._lock:
            slot = self._slot_locked(num)
            slot["group"] = group
            slot["unread"] = 0
            slot["seq"] += 1
            try:
                self._save_locked()
            except OSError as exc:
                self.app.log.warning("mesh_groups.json could not be saved: %s", exc)
            meta = self._meta_locked(slot)
        return {"ok": True, "window": meta}

    def poll(self) -> list[dict]:
        """Neue Eintraege in ``_mesh_stream_entries`` und geaenderte Kanaele melden."""
        if not self.enabled():
            return []
        entries = list(self.app._mesh_stream_entries)
        changed_slots: set[int] = set()
        with self._lock:
            if not self._polled_once:
                self._polled_once = True
                if entries:
                    self._last_entry = entries[-1]
                    self._last_ts = float(entries[-1][0])
            else:
                new_entries = []
                if entries:
                    if self._last_entry is None:
                        new_entries = entries
                    else:
                        idx = -1
                        for i in range(len(entries) - 1, -1, -1):
                            if entries[i] == self._last_entry:
                                idx = i
                                break
                        if idx >= 0:
                            new_entries = entries[idx + 1:]
                        else:
                            new_entries = [e for e in entries if float(e[0]) > self._last_ts]
                    self._last_entry = entries[-1]
                    self._last_ts = max(self._last_ts, float(entries[-1][0]))
                for _ts, _src, dst, text, own in new_entries:
                    dst_up = (dst or "").upper()
                    if not dst_up:
                        continue
                    if (not own and hasattr(self.app, "_is_stream_ignored")
                            and self.app._is_stream_ignored(text)):
                        continue
                    for slot in self._slots:
                        if slot["group"] == dst_up:
                            slot["seq"] += 1
                            if not own:
                                slot["unread"] += 1
                            changed_slots.add(slot["slot"])
            for i, slot in enumerate(self._slots):
                if slot["seq"] != self._reported_seq[i]:
                    self._reported_seq[i] = slot["seq"]
                    changed_slots.add(slot["slot"])
            return [
                self._meta_locked(self._slot_locked(num))
                for num in sorted(changed_slots)
            ]
