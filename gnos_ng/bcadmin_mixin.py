"""Admin-Werkzeuge fuer Rundrufe: Sperrliste und Widerruf (``GNOS/1 BCDEL``).

Nur die zentrale Station (Schluessel in ``bcadmin.key`` neben der gnos.ini)
kann Rundrufe sperren und widerrufen.  Alle Stationen loeschen widerrufene
Meldungen und merken deren Kennung 24 h, damit sie nicht erneut aufgenommen
werden (auch nicht per Broadcast-Abgleich).
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from . import ax25
from . import bcadmin

MAX_BLOCK = 200
REVOKE_KEEP = 24 * 3600.0
REVOKE_GAP = 600.0
REVOKE_DELAY = 4.0
REVOKE_MAX = 5
REVOKE_SPACING = 2.0
BROADCAST_DELETED = 300


def _base(call) -> str:
    return str(call or "").strip().upper().split("-")[0]


class BcAdminMixin:
    def _bcadmin_setup(self) -> None:
        cfg_dir = Path(self.cfg.path).resolve().parent
        self._bc_secret = bcadmin.load_secret(cfg_dir)
        self._bc_lock = threading.RLock()
        self._bc_block: dict[str, dict] = {}
        self._bc_revoked: dict[str, float] = {}
        self._bc_revoke_sent: dict[str, float] = {}
        self._bc_block_path = Path(self._broadcasts_path).with_name("bc_block.json")
        self._bc_revoke_path = Path(self._broadcasts_path).with_name("bc_revoke.json")
        self._bc_deleted_path = Path(self._broadcasts_path).with_name("bc_deleted.json")
        self._bc_deleted: list = []             # [Kennung, Zeitstempel]
        self._bcadmin_load()

    # -- Sperrliste ----------------------------------------------------
    def _bcadmin_is_admin(self) -> bool:
        return self._bc_secret is not None

    def _bcadmin_blocked(self, call, text) -> bool:
        if self._bc_secret is None:
            return False
        pat = bcadmin.pattern(call, text)
        with self._bc_lock:
            return pat in self._bc_block

    def _bcadmin_revoked(self, call, text) -> bool:
        mid = bcadmin.message_id(call, text)
        with self._bc_lock:
            return self._bc_revoked.get(mid, 0.0) > time.time()

    def _bcadmin_blocks(self) -> list[dict]:
        with self._bc_lock:
            items = [{"pattern": p, **dict(e)} for p, e in self._bc_block.items()]
        items.sort(key=lambda e: e.get("ts") or 0.0, reverse=True)
        return items

    # -- Dateien -------------------------------------------------------
    def _bcadmin_load(self) -> None:
        self._bcadmin_load_blocks()
        self._bcadmin_load_revoked()
        try:
            data = json.loads(self._bc_deleted_path.read_text(encoding="utf-8"))
            self._bc_deleted = [[str(m), float(t)] for m, t in data][-BROADCAST_DELETED:]
        except (OSError, ValueError, TypeError):
            pass

    # -- selbst geloescht (jede Station, nur lokal) ----------------------
    def _bcadmin_delete_web(self, call, text, ts) -> dict:
        try:
            ts = float(ts)
        except (TypeError, ValueError):
            ts = 0.0
        found = None
        with self._bc_lock:
            for i, b in enumerate(self.broadcasts):
                if (b.get("call") == call and b.get("text") == text
                        and abs(float(b.get("ts") or 0.0) - ts) < 1.0):
                    found = i
                    break
            if found is not None:
                b = self.broadcasts[found]
                del self.broadcasts[found]
                self._bc_deleted.append([bcadmin.message_id(call, text),
                                         float(b.get("ts") or 0.0)])
                del self._bc_deleted[:-BROADCAST_DELETED]
                payload = list(self._bc_deleted)
        if found is None:
            return {"ok": False, "lines": [("Broadcast not found.", "warn")]}
        self._rebuild_broadcasts()
        self._save_broadcasts()
        try:
            self._bc_deleted_path.write_text(json.dumps(payload), encoding="utf-8")
        except OSError:
            pass
        return {"ok": True, "lines": [("Broadcast deleted.", "ok")]}

    def _bcadmin_deleted(self, call, text, ts) -> bool:
        """Vom Benutzer geloescht: der Abgleich holt es nicht zurueck."""
        mid = bcadmin.message_id(call, text)
        with self._bc_lock:
            return any(m == mid and abs(t - ts) <= 600.0 for m, t in self._bc_deleted)

    def _bcadmin_load_blocks(self) -> None:
        try:
            data = json.loads(self._bc_block_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        for pat, e in data.items():
            if not isinstance(pat, str) or not isinstance(e, dict):
                continue
            call = str(e.get("call", ""))[:40]
            text = str(e.get("text", ""))[:300]
            try:
                ts = float(e.get("ts") or 0.0)
            except (TypeError, ValueError):
                continue
            if not pat or not call:
                continue
            self._bc_block[pat] = {"call": call, "text": text, "ts": ts}
            if len(self._bc_block) >= MAX_BLOCK:
                break

    def _bcadmin_save_blocks(self) -> None:
        try:
            self._bc_block_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._bc_block_path.with_suffix(".json.tmp")
            with self._bc_lock:
                payload = dict(self._bc_block)
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self._bc_block_path)
        except OSError:
            pass

    def _bcadmin_load_revoked(self) -> None:
        try:
            data = json.loads(self._bc_revoke_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        now = time.time()
        for mid, expiry in data.items():
            if not isinstance(mid, str):
                continue
            try:
                exp = float(expiry)
            except (TypeError, ValueError):
                continue
            if exp > now:
                self._bc_revoked[mid] = exp

    def _bcadmin_save_revoked(self) -> None:
        try:
            self._bc_revoke_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._bc_revoke_path.with_suffix(".json.tmp")
            with self._bc_lock:
                now = time.time()
                payload = {m: e for m, e in self._bc_revoked.items() if e > now}
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self._bc_revoke_path)
        except OSError:
            pass

    # -- Empfang -------------------------------------------------------
    def _bcadmin_ui(self, frame) -> bool:
        """True, wenn der Rahmen ein Widerruf war (bereits verarbeitet)."""
        full = frame.text(300).strip()
        if not full.startswith(bcadmin.PREFIX):
            return False
        self._bcadmin_on_revoke(full, frame)
        return True

    def _bcadmin_on_revoke(self, line: str, frame) -> None:
        parsed = bcadmin.parse_revoke(line)
        if parsed is None:
            self._log_monitor("RX", None, error=f"BCDEL invalid: {line[:80]}")
            return
        call, mid = parsed
        if self._bc_secret is None:
            self._bcadmin_apply_revoke(call, mid)
        # gueltige Widerrufe duerfen weitergegeben werden, ungueltige nie
        self._bcadmin_forward(frame)

    def _bcadmin_apply_revoke(self, call: str, mid: str) -> None:
        removed = 0
        with self._bc_lock:
            self._bc_revoked[mid] = time.time() + REVOKE_KEEP
            now = time.time()
            for k in [k for k, t in self._bc_revoked.items() if t <= now]:
                del self._bc_revoked[k]
            keep = []
            for b in list(self.broadcasts):
                if (_base(b.get("call", "")) == call
                        and bcadmin.message_id(b.get("call", ""),
                                               b.get("text", "")) == mid):
                    removed += 1
                    continue
                keep.append(b)
            if removed:
                self.broadcasts.clear()
                self.broadcasts.extend(keep)
        if removed:
            self._rebuild_broadcasts()
            self._save_broadcasts()
            self.log.info("bcadmin: %d broadcast(s) of %s revoked", removed, call)
        self._bcadmin_save_revoked()

    def _bcadmin_forward(self, frame) -> None:
        port = self._ctx_port()
        self._bridge_broadcast(frame, port, foreign=True)
        if self._may_digipeat(frame, port):
            threading.Thread(target=self._digipeat, args=(frame, port),
                             name="digipeat", daemon=True).start()

    # -- Sperren / Widerruf --------------------------------------------
    def _bcadmin_handle_broadcast(self, call, msg) -> bool:
        """True = Rundruf nicht aufnehmen und nicht weiterreichen."""
        if self._bc_secret is not None and self._bcadmin_blocked(call, msg):
            self.log.info("broadcast of %s blocked", call)
            self._bcadmin_schedule_revoke(call, msg)
            return True
        if self._bcadmin_revoked(call, msg):
            return True
        return False

    def _bcadmin_schedule_revoke(self, call, msg) -> None:
        mid = bcadmin.message_id(call, msg)
        now = time.time()
        with self._bc_lock:
            last = self._bc_revoke_sent.get(mid, 0.0)
            if now - last < REVOKE_GAP:
                return
            self._bc_revoke_sent[mid] = now
        threading.Thread(target=self._bcadmin_revoke_delayed, args=(call, mid),
                         name="bc-revoke", daemon=True).start()

    def _bcadmin_revoke_delayed(self, call, mid) -> None:
        if self._stop.wait(REVOKE_DELAY):
            return
        line = bcadmin.build_revoke(self._bc_secret, call, mid)
        self._bcadmin_send_revoke(call, mid, line)

    def _bcadmin_send_revoke(self, call, mid, line) -> None:
        info = line.encode("utf-8", "replace")
        try:
            frame = ax25.ui(ax25.parse_call(self.cfg.local_call),
                            ax25.parse_call("BEACON"), info)
        except ValueError:
            return
        for port in self._usable_ports():
            if self._has_cap("broadcast", port):
                transport = getattr(port, "beacon_kiss", None)
                legacy = True
            elif self._has_cap("ui", port):
                transport = getattr(port, "transport", None)
                legacy = False
            else:
                continue
            if self._bcadmin_send_on(transport, frame.to_bytes(legacy=legacy)):
                self.log.info("bcadmin: revoke for %s sent on %s", call, port.name)
        self._log_monitor("TX", None, error=f"BCDEL {call} {mid}")

    @staticmethod
    def _bcadmin_send_on(transport, data) -> bool:
        if transport is None:
            return False
        isc = getattr(transport, "is_connected", None)
        if isc is not None and not isc():
            return False
        send = getattr(transport, "send_ax25", None)
        if send is None:
            return False
        try:
            return bool(send(data))
        except Exception:
            return False

    # -- Web -----------------------------------------------------------
    def _bcadmin_block_web(self, call, text) -> dict:
        if self._bc_secret is None:
            return {"ok": False, "lines": [("Not available.", "warn")]}
        base = _base(call)
        text_clean = str(text or "").strip()
        if not base or not text_clean:
            return {"ok": False, "lines": [("Missing callsign or text.", "warn")]}
        pat = bcadmin.pattern(call, text_clean)
        now = time.time()
        matched = []
        with self._bc_lock:
            self._bc_block[pat] = {"call": base, "text": text_clean[:300], "ts": now}
            if len(self._bc_block) > MAX_BLOCK:
                oldest = sorted(self._bc_block,
                                key=lambda p: self._bc_block[p]["ts"])
                for p in oldest[: len(self._bc_block) - MAX_BLOCK]:
                    del self._bc_block[p]
            keep = []
            for b in list(self.broadcasts):
                if bcadmin.pattern(b.get("call", ""), b.get("text", "")) == pat:
                    matched.append(b)
                else:
                    keep.append(b)
            if matched:
                self.broadcasts.clear()
                self.broadcasts.extend(keep)
        if matched:
            self._rebuild_broadcasts()
            self._save_broadcasts()
        self._bcadmin_save_blocks()
        seen = {}
        for b in sorted(matched, key=lambda b: b.get("ts") or 0.0, reverse=True):
            mid = bcadmin.message_id(b.get("call", ""), b.get("text", ""))
            seen.setdefault(mid, (b.get("call", ""), mid))
        revokes = list(seen.values())[:REVOKE_MAX]
        if revokes:
            threading.Thread(target=self._bcadmin_send_revokes, args=(revokes,),
                             name="bc-revoke-list", daemon=True).start()
        self.log.info("bcadmin: %s blocked pattern %s (%d broadcast(s), %d revoke(s))",
                      base, pat, len(matched), len(revokes))
        return {"ok": True,
                "lines": [(f"Blocked {base}: {len(matched)} broadcast(s).", "ok")]}

    def _bcadmin_unblock_web(self, pattern) -> dict:
        if self._bc_secret is None:
            return {"ok": False, "lines": [("Not available.", "warn")]}
        pat = str(pattern or "").strip()
        if not pat:
            return {"ok": False, "lines": [("Pattern missing.", "warn")]}
        with self._bc_lock:
            gone = self._bc_block.pop(pat, None) is not None
        if not gone:
            return {"ok": False, "lines": [("Pattern not found.", "warn")]}
        self._bcadmin_save_blocks()
        self.log.info("bcadmin: pattern %s unblocked", pat)
        return {"ok": True, "lines": [("Pattern unblocked.", "ok")]}

    def _bcadmin_send_revokes(self, items) -> None:
        for i, (call, mid) in enumerate(items):
            if i and self._stop.wait(REVOKE_SPACING):
                return
            line = bcadmin.build_revoke(self._bc_secret, call, mid)
            self._bcadmin_send_revoke(call, mid, line)

    def _bcadmin_relay_ok(self, frame) -> bool:
        """Rahmen darf der HAMNET-Server an andere Clients weiterreichen."""
        if frame.type != "UI":
            return True
        full = frame.text(300).strip()
        if full.startswith(bcadmin.PREFIX):
            return bcadmin.parse_revoke(full) is not None
        if self._bc_secret is not None and full.startswith("GNOS/1 BROADCAST"):
            from . import bccheck
            rest = full[len("GNOS/1 BROADCAST "):].strip()
            call, _, msg = rest.partition(" ")
            call = (call or str(frame.src)).upper()
            check, clean = bccheck.check(call, msg)
            if check == "bad":
                return True
            if clean:
                return not self._bcadmin_blocked(call, clean)
        return True
