"""Remote MHeard sync (GNOS/1 MHSYNC inside bcsync + 2x5s GNOS/1 MHEARD UI)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import ax25
from .bcsync import ANSWER_WAIT, MAX_PARTS, MHEARD_AGE, decode_parts
from .config import is_valid_callsign
from .mheard import validate_version

MHEARD_KEEP = 7 * 86400.0
MHEARD_TOLERANCE = 600.0
MHEARD_ANNOUNCE_INTERVAL = 600.0
MHEARD_REPEAT_DELAY = 5.0
MAX_ITEMS = 1000


def _base(call: str) -> str:
    return (call or "").strip().upper().split("-")[0]


def export_mheard(entries: Iterable, since: float = 0.0,
                  port_kind: Optional[Callable[[str], str]] = None) -> list[dict]:
    """Export MHeard entries with ``last_heard >= since``."""
    out: list[dict] = []
    for e in entries:
        if isinstance(e, dict):
            call = str(e.get("call", "")).strip().upper()
            last = float(e.get("last") or 0.0)
            port = str(e.get("port", "") or "").strip().lower()
            via = str(e.get("via", "") or "").strip().upper()
            kind = str(e.get("kind", "") or "").strip().upper()
            ver = validate_version(e.get("version", ""))
        else:
            call = str(getattr(e, "station", "") or "").strip().upper()
            last = float(getattr(e, "last_heard", 0.0) or 0.0)
            port = str(getattr(e, "port", "") or "").strip().lower()
            via = str(getattr(e, "via", "") or "").strip().upper()
            kind = ""
            ver = validate_version(getattr(e, "version", ""))
        if not call or last < since:
            continue
        if not kind and callable(port_kind) and port:
            kind = str(port_kind(port) or "").strip().upper()
        row = {
            "call": call,
            "last": round(last, 1),
            "port": port,
            "kind": kind,
            "via": via,
        }
        if ver:
            row["version"] = ver
        out.append(row)
    out.sort(key=lambda x: x["last"], reverse=True)
    return out[:MAX_ITEMS]


def clean_remote_mheard(items: list, since: float = 0.0,
                        now: Optional[float] = None) -> list[dict]:
    """Validate, clean and deduplicate remote MHeard entries by uppercase call."""
    now = time.time() if now is None else now
    by_call: dict[str, dict] = {}
    for item in items[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        try:
            last = float(item.get("last") or 0.0)
        except (TypeError, ValueError):
            continue
        call = str(item.get("call", "")).strip().upper()[:12]
        if (not is_valid_callsign(call, allow_mesh_ssid=False)
                or last < since - MHEARD_TOLERANCE
                or last > now + MHEARD_TOLERANCE):
            continue
        port = "".join(ch for ch in str(item.get("port", "") or "")
                       if ch.isprintable()).strip().lower()[:32]
        kind = "".join(ch for ch in str(item.get("kind", "") or "")
                       if ch.isprintable()).strip().upper()[:16]
        via = "".join(ch for ch in str(item.get("via", "") or "")
                      if ch.isprintable()).strip().upper()[:64]
        ver = validate_version(item.get("version", ""))
        prev = by_call.get(call)
        if prev is None or last > prev["last"]:
            row = {
                "call": call,
                "last": last,
                "port": port,
                "kind": kind,
                "via": via,
            }
            if ver:
                row["version"] = ver
            by_call[call] = row
    out = list(by_call.values())
    out.sort(key=lambda x: x["last"], reverse=True)
    return out


class MheardSyncMixin:
    """Remote MHeard sync over MHSYNC (bcsync) and GNOS/1 MHEARD UI frames."""

    def _mhsync_setup(self) -> None:
        self._rmh_lock = threading.RLock()
        self.remote_mheard: dict[str, dict] = {}
        mheard_path = getattr(self, "mheard_path", None)
        bc_path = getattr(self, "_broadcasts_path", None)
        if mheard_path is not None:
            self._rmh_path = Path(mheard_path).with_name("remote_mheard.json")
        elif bc_path is not None:
            self._rmh_path = Path(bc_path).with_name("remote_mheard.json")
        else:
            self._rmh_path = Path(self.cfg.mailbox_path).expanduser().with_name("remote_mheard.json")
        self._mh_announced: dict[str, float] = {}
        self._mh_last_dump: float = 0.0
        self._mh_rx: Optional[dict] = None
        self._mh_where = None
        self._load_remote_mheard()

    def _load_remote_mheard(self) -> None:
        try:
            raw = self._rmh_path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, ValueError):
            return
        if not isinstance(data, list):
            return
        cutoff = time.time() - MHEARD_KEEP
        with self._rmh_lock:
            for item in data:
                if not isinstance(item, dict):
                    continue
                call = str(item.get("call", "")).strip().upper()
                try:
                    last = float(item.get("last") or 0.0)
                except (TypeError, ValueError):
                    continue
                if not call or last < cutoff:
                    continue
                if not is_valid_callsign(call, allow_mesh_ssid=False):
                    continue
                prev = self.remote_mheard.get(call)
                if prev is None or last > float(prev.get("last") or 0.0):
                    self.remote_mheard[call] = {
                        "call": call,
                        "last": last,
                        "port": str(item.get("port", "") or "").strip().lower(),
                        "kind": str(item.get("kind", "") or "").strip().upper(),
                        "via": str(item.get("via", "") or "").strip().upper(),
                        "source": str(item.get("source", "") or "").strip().upper(),
                        "version": validate_version(item.get("version", "")),
                    }

    def _save_remote_mheard(self) -> None:
        try:
            self._rmh_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._rmh_path.with_suffix(".json.tmp")
            with self._rmh_lock:
                entries = sorted(self.remote_mheard.values(),
                                 key=lambda e: float(e.get("last") or 0.0),
                                 reverse=True)
            tmp.write_text(
                json.dumps(entries, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            os.replace(tmp, self._rmh_path)
        except OSError:
            pass

    def _mhsync_port_kind(self, port_name: str) -> str:
        pk = getattr(self, "port_kind", None)
        if callable(pk):
            return str(pk(port_name) or "")
        port_obj = getattr(self, "ports", {}).get(port_name)
        if port_obj is not None:
            from .web.state import port_kind as _port_kind
            return _port_kind(port_obj)
        return ""

    # -- Server (Mailbox) ----------------------------------------------
    def mhsync_export(self, since: float = 0.0) -> list[dict]:
        return export_mheard(
            self.mheard.snapshot(),
            since=since,
            port_kind=self._mhsync_port_kind,
        )

    # -- Merge / Query -------------------------------------------------
    def mhsync_merge(self, remote: list[dict], source: str = "") -> int:
        """Merge remote MHeard entries deduplicated by uppercase callsign."""
        now = time.time()
        cutoff = now - MHEARD_KEEP
        src = (source or "").strip().upper()
        changed = 0
        pruned = 0
        with self._rmh_lock:
            for item in remote:
                if not isinstance(item, dict):
                    continue
                call = str(item.get("call", "")).strip().upper()
                if not call or not is_valid_callsign(call, allow_mesh_ssid=False):
                    continue
                try:
                    last = float(item.get("last") or 0.0)
                except (TypeError, ValueError):
                    continue
                if last < cutoff:
                    continue
                port = str(item.get("port", "") or "").strip().lower()
                kind = str(item.get("kind", "") or "").strip().upper()
                via = str(item.get("via", "") or "").strip().upper()
                ver = validate_version(item.get("version", ""))
                existing = self.remote_mheard.get(call)
                if existing is None:
                    self.remote_mheard[call] = {
                        "call": call,
                        "last": last,
                        "port": port,
                        "kind": kind,
                        "via": via,
                        "source": src,
                        "version": ver,
                    }
                    changed += 1
                elif last > float(existing.get("last") or 0.0):
                    existing["last"] = last
                    existing["port"] = port or existing.get("port", "")
                    existing["kind"] = kind or existing.get("kind", "")
                    existing["via"] = via
                    existing["source"] = src or existing.get("source", "")
                    if ver:
                        existing["version"] = ver
                    changed += 1
                elif ver and not existing.get("version"):
                    existing["version"] = ver
                    changed += 1
            stale = [k for k, v in self.remote_mheard.items()
                     if float(v.get("last") or 0.0) < cutoff]
            for k in stale:
                del self.remote_mheard[k]
                pruned += 1
        if changed or pruned:
            self._save_remote_mheard()
        return changed

    def mhsync_merge_one(self, call: str, ts: float, port: str = "",
                         kind: str = "", via: str = "",
                         source: str = "", version: str = "") -> bool:
        """Merge a single remote MHeard entry (e.g. from GNOS/1 MHEARD UI)."""
        call_u = (call or "").strip().upper()
        if not is_valid_callsign(call_u, allow_mesh_ssid=False):
            return False
        own_local = (getattr(self.cfg, "local_call", "") or "").strip().upper()
        own_base = _base(getattr(self.cfg, "base_call", "") or own_local)
        if call_u == own_local or (own_base and _base(call_u) == own_base):
            return False
        port_l = (port or "").strip().lower()
        kind_u = (kind or "").strip().upper()
        via_u = (via or "").strip().upper()
        src_u = (source or "").strip().upper()
        ver = validate_version(version)
        ts_f = float(ts)
        cutoff = time.time() - MHEARD_KEEP
        if ts_f < cutoff:
            return False
        with self._rmh_lock:
            existing = self.remote_mheard.get(call_u)
            if existing is not None:
                ex_last = float(existing.get("last") or 0.0)
                if ts_f < ex_last:
                    return False
                if (ts_f == ex_last
                        and port_l == existing.get("port", "")
                        and via_u == existing.get("via", "")
                        and (not ver or ver == existing.get("version", ""))):
                    return False
                if not ver:
                    ver = validate_version(existing.get("version", ""))
            self.remote_mheard[call_u] = {
                "call": call_u,
                "last": ts_f,
                "port": port_l,
                "kind": kind_u,
                "via": via_u,
                "source": src_u,
                "version": ver,
            }
            stale = [k for k, v in self.remote_mheard.items()
                     if float(v.get("last") or 0.0) < cutoff]
            for k in stale:
                del self.remote_mheard[k]
        self._save_remote_mheard()
        emit = getattr(self, "_emit_web_event", None)
        if callable(emit):
            emit("activity")
        return True

    def remote_mheard_snapshot(self, limit: int = 1000) -> list[dict]:
        with self._rmh_lock:
            entries = sorted(self.remote_mheard.values(),
                             key=lambda e: float(e.get("last") or 0.0),
                             reverse=True)
            return [dict(e) for e in entries[:limit]]

    def remote_mheard_label(self) -> str:
        target = self._bcsync_target() if hasattr(self, "_bcsync_target") else ""
        base = _base(target)
        return base or "DB0SEP"

    # -- Server UI Broadcast (2x5s) ------------------------------------
    def _has_hamnet_server(self) -> bool:
        for port in getattr(self, "ports", {}).values():
            if getattr(getattr(port, "cfg", None), "modem", "") == "hamnet-server":
                return True
        return False

    def _is_mheard_broadcaster(self) -> bool:
        is_server = (self.cfg.getint("bbs", "telnet_port", 0) > 0
                     or self._has_hamnet_server())
        return bool(is_server and self.cfg.getbool("bbs", "mheard_broadcast", True))

    def _send_ui_payload(self, info: str) -> bool:
        try:
            frame = ax25.ui(
                ax25.parse_call(self.cfg.local_call),
                ax25.parse_call("BEACON"),
                info.encode("utf-8", "replace"),
            )
        except ValueError:
            return False
        sent = False
        kiss = getattr(self, "kiss", None)
        if kiss is not None and getattr(kiss, "is_connected", lambda: True)():
            sent = bool(kiss.send_ax25(frame.to_bytes()))
        bridge = getattr(self, "_bridge_broadcast", None)
        ctx_port = self._ctx_port() if hasattr(self, "_ctx_port") else None
        if callable(bridge) and ctx_port is not None:
            bridge(frame, ctx_port)
            sent = True
        return sent

    def request_remote_mheard(self) -> tuple[bool, str]:
        """Client: per UI-Frame einmalige MHeard-Aussendung von DB0SEP anfordern."""
        if self._send_ui_payload("GNOS/1 MHEARD REQ"):
            return True, "MHeard request sent."
        return False, "No active radio/KISS port."

    def handle_mheard_ui_line(self, src_call: str, payload: str) -> None:
        src_upper = (src_call or "").strip().upper()
        if not src_upper or src_upper.split("-")[0] == self.cfg.base_call:
            return
        text = (payload or "").strip()
        if not text:
            return
        upper = text.upper()
        if upper == "REQ":
            self.handle_mheard_ui_request(src_upper)
            return
        if upper.startswith("BATCH "):
            items = []
            for raw_item in text[6:].split(";"):
                fields = raw_item.split("|")
                if len(fields) < 2:
                    continue
                call = fields[0].strip().upper()
                try:
                    ts = float(fields[1])
                except ValueError:
                    continue
                port_name = "" if len(fields) < 3 or fields[2] == "-" else fields[2]
                kind = "" if len(fields) < 4 or fields[3] == "-" else fields[3]
                via = "" if len(fields) < 5 or fields[4] == "-" else fields[4]
                if ts > 0:
                    items.append({
                        "call": call, "last": ts, "port": port_name,
                        "kind": kind, "via": via,
                    })
            if items:
                cleaned = clean_remote_mheard(items, 0.0)
                if cleaned:
                    self.mhsync_merge(cleaned, src_upper)
                    emit = getattr(self, "_emit_web_event", None)
                    if callable(emit):
                        emit("activity")
            return
        parts = text.split()
        if len(parts) >= 2:
            station = parts[0].upper()
            try:
                ts = float(parts[1])
            except ValueError:
                ts = 0.0
            if ts > 0:
                port_name = "" if len(parts) < 3 or parts[2] == "-" else parts[2]
                kind = "" if len(parts) < 4 or parts[3] == "-" else parts[3]
                via = "" if len(parts) < 5 or parts[4] == "-" else " ".join(parts[4:])
                self.mhsync_merge_one(station, ts, port=port_name, kind=kind,
                                      via=via, source=src_upper)

    def handle_mheard_ui_request(self, src_call: str) -> bool:
        """Server: auf UI-Anfrage einmalig komplette MHeard senden (5-Min-Sperre)."""
        if not self._is_mheard_broadcaster():
            return False
        now = time.time()
        with self._rmh_lock:
            if self._mh_last_dump and (now - self._mh_last_dump) < 300.0:
                return False
            self._mh_last_dump = now
        threading.Thread(
            target=self._send_mheard_dump_ui,
            name="mh-ui-dump",
            daemon=True,
        ).start()
        return True

    def _send_mheard_dump_ui(self) -> None:
        mheard_tbl = getattr(self, "mheard", None)
        if mheard_tbl is None:
            return
        entries = mheard_tbl.snapshot()
        if not entries:
            return
        prefix = "GNOS/1 MHEARD BATCH "
        max_len = 210
        batch: list[str] = []
        frames: list[str] = []
        for e in entries:
            port_name = (getattr(e, "port", "") or "").strip()
            kind = self._mhsync_port_kind(port_name) if port_name else ""
            via = (getattr(e, "via", "") or "").strip()
            tok = f"{e.station}|{int(e.last_heard)}|{port_name or '-'}|{kind or '-'}|{via or '-'}"
            cand = prefix + ";".join(batch + [tok])
            if batch and len(cand) > max_len:
                frames.append(prefix + ";".join(batch))
                batch = [tok]
            else:
                batch.append(tok)
        if batch:
            frames.append(prefix + ";".join(batch))
        stop_ev = getattr(self, "_stop", None)
        for idx, info in enumerate(frames):
            if idx > 0:
                if stop_ev is not None:
                    if stop_ev.wait(0.35):
                        return
                else:
                    time.sleep(0.35)
            self._send_ui_payload(info)

    def _maybe_broadcast_mheard(self, entry) -> None:
        if not self._is_mheard_broadcaster():
            return
        if _base(getattr(entry, "call", "")) == _base(self.cfg.base_call):
            return
        station = entry.station
        now = time.time()
        last_ann = self._mh_announced.get(station)
        if last_ann is not None and (now - last_ann) < MHEARD_ANNOUNCE_INTERVAL:
            return
        self._mh_announced[station] = now
        threading.Thread(
            target=self._send_mheard_ui_twice,
            args=(entry,),
            name=f"mh-ui-{station}",
            daemon=True,
        ).start()

    def _send_mheard_ui_twice(self, entry) -> None:
        port_name = (getattr(entry, "port", "") or "").strip()
        kind = self._mhsync_port_kind(port_name) if port_name else ""
        via = (getattr(entry, "via", "") or "").strip()
        info = (f"GNOS/1 MHEARD {entry.station} {int(entry.last_heard)} "
                f"{port_name or '-'} {kind or '-'} {via or '-'}")
        try:
            frame = ax25.ui(
                ax25.parse_call(self.cfg.local_call),
                ax25.parse_call("BEACON"),
                info.encode("utf-8", "replace"),
            )
        except ValueError:
            return

        def _send_once() -> None:
            kiss = getattr(self, "kiss", None)
            if kiss is not None and getattr(kiss, "is_connected", lambda: True)():
                kiss.send_ax25(frame.to_bytes())
            bridge = getattr(self, "_bridge_broadcast", None)
            ctx_port = self._ctx_port() if hasattr(self, "_ctx_port") else None
            if callable(bridge) and ctx_port is not None:
                bridge(frame, ctx_port)

        _send_once()
        stop_ev = getattr(self, "_stop", None)
        if stop_ev is not None:
            if stop_ev.wait(MHEARD_REPEAT_DELAY):
                return
        else:
            time.sleep(MHEARD_REPEAT_DELAY)
        _send_once()

    # -- Client MHSYNC RX ----------------------------------------------
    def _mhsync_rx_fetch(self, since: float) -> Optional[list]:
        rx = {"since": since, "parts": {}, "total": 0, "done": None,
              "last": time.time()}
        self._mh_rx = rx
        self._mh_where = getattr(self, "_bc_where", None)
        try:
            self.link.send_data(f"GNOS/1 MHSYNC GET {int(since)}\n".encode())
            if not self._bcsync_wait(lambda: rx["done"] is not None, ANSWER_WAIT, rx):
                return None
            if rx["done"] is not True:
                return None
            try:
                return decode_parts([rx["parts"][i] for i in range(1, rx["total"] + 1)])
            except Exception:
                return None
        finally:
            self._mh_rx = None
            self._mh_where = None

    def on_mhsync(self, peer: str, arg: str) -> None:
        """``GNOS/1 MHSYNC ...`` der Mailbox an den laufenden Abgleich."""
        where = getattr(self, "_mh_where", None)
        if where is None:
            where = getattr(self, "_bc_where", None)
        rx = self._mh_rx
        if where is None or rx is None:
            return
        port = self._ctx_port()
        if port is not where[0] or self._ctx_slot(port) != where[1]:
            return
        rx["last"] = time.time()
        from .link import SYNC_LINK_RETRY
        fn = getattr(getattr(self, "link", None), "set_sync_retry", None)
        if callable(fn):
            fn(SYNC_LINK_RETRY)
        parts = arg.split()
        if not parts:
            return
        verb = parts[0].upper()
        try:
            if verb == "PART" and len(parts) >= 4:
                i, n = int(parts[1]), int(parts[2])
                if 1 <= i <= n <= MAX_PARTS:
                    rx["total"] = n
                    rx["parts"][i] = parts[3]
            elif verb == "PART" and len(parts) == 3:
                i, n = int(parts[1]), int(parts[2])
                if 1 <= i <= n <= MAX_PARTS:
                    rx["total"] = n
                    rx["parts"][i] = ""
            elif verb == "END" and len(parts) >= 2:
                n = int(parts[1])
                if n != rx["total"] or len(rx["parts"]) != n:
                    rx["done"] = f"incomplete ({len(rx['parts'])}/{n} parts)"
                else:
                    rx["done"] = True
            elif verb == "ERR":
                rx["done"] = " ".join(parts[1:])[:80] or "refused"
        except ValueError:
            return


__all__ = ["MheardSyncMixin", "export_mheard", "clean_remote_mheard"]
