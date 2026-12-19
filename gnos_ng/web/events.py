"""Ereignisse fuer die Weboberflaeche (Server-Sent Events).

Der Kern bleibt wie fuer curses und Textual: Fenster (``Window.seq``),
Monitor (``GnosApp.monitor``) und Zustand werden abgefragt.  Der
``StatePoller`` vergleicht im Halbsekundentakt und legt Aenderungen als
nummerierte Ereignisse in den ``EventHub``; jede Browser-Sitzung liest
ab ihrer letzten Nummer (``Last-Event-ID``) weiter.
"""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from typing import Optional

from . import state as webstate


class EventHub:
    """Ringpuffer nummerierter Ereignisse, Warten mit Bedingung."""

    def __init__(self, size: int = 1000) -> None:
        self._events: deque = deque(maxlen=size)
        self._next = 1
        self._cond = threading.Condition()

    @property
    def last_id(self) -> int:
        with self._cond:
            return self._next - 1

    def publish(self, kind: str, data: dict) -> int:
        with self._cond:
            eid = self._next
            self._next += 1
            self._events.append((eid, kind, json.dumps(data, ensure_ascii=False)))
            self._cond.notify_all()
            return eid

    def since(self, last_id: int, timeout: float = 1.0) -> list:
        """Ereignisse nach ``last_id``; wartet hoechstens ``timeout`` s."""
        with self._cond:
            if self._next - 1 <= last_id:
                self._cond.wait(timeout)
            return [e for e in self._events if e[0] > last_id]


class StatePoller:
    """Vergleicht den Zustand des Kerns und meldet Aenderungen."""

    INTERVAL = 0.5
    STATUS_EVERY = 2.0
    STATS_EVERY = 60.0          # Lagezentrum: Statistik einmal je Minute
    ACTIVITY_MAX = 50

    def __init__(self, app, hub: EventHub) -> None:
        self.app = app
        self.hub = hub
        self.activity: deque = deque(maxlen=self.ACTIVITY_MAX)
        self._win_seq: dict[int, int] = {}
        # letzter sichtbarer Chat-Eintrag je Fenster (Hinweispunkt nur bei Chattext)
        self._win_vis: dict[int, object] = {}
        self._mon_seq = 0
        self._status_json = ""
        self._status_at = 0.0
        self._stats_at = 0.0
        self._room_seq = 0
        self._img_seq = 0
        self._img_prog_seq = 0
        self._update_rev = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.prime()

    def prime(self) -> None:
        """Startpunkt: nur Neues ab jetzt melden."""
        for win in list(self.app.windows):
            self._win_seq[id(win)] = win.seq
            try:
                if self.app.web_window_kind(win):
                    meta = self.app.web_window_meta(win)
                    self._win_vis[id(win)] = self.app.web_has_chat_news(win, meta, None)[0]
            except Exception:
                pass
        mon = self.app.monitor_snapshot()
        self._mon_seq = mon[-1].get("seq", 0) if mon else 0
        inbox = self.app.store.list_inbox(1)
        self._mail_seen = inbox[0].id if inbox else 0
        self._out_sig = self._outbox_sig()
        for entry in mon[-10:]:
            item = webstate.monitor_item(entry)
            if item["dir"] in ("SYS", "MESH"):
                self.activity.append(item)
        self.app._web_meshgroups().poll()
        self._room_seq = self._room_last()
        upd = getattr(self.app, "updater", None)
        self._update_rev = getattr(upd, "revision", None) if upd is not None else None

    def _room_last(self) -> int:
        """Letzte Zeilennummer im Verlauf des Convers-Raums (0 = kein Raum).
        Der Raum wird hier nicht erst angelegt."""
        room = getattr(self.app, "_room_obj", None)
        hist = getattr(room, "history", None)
        return hist.lines[-1][0] if hist is not None and hist.lines else 0

    def _outbox_sig(self) -> tuple:
        return tuple((m.id, m.state, m.attempts) for m in self.app.store.list_outbox(30))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="web-poller", daemon=True)
        self._thread.start()

    def stop(self) -> bool:
        self._stop.set()
        if self._thread is None:
            return True
        if self._thread is not threading.current_thread():
            self._thread.join(3.0)
        return not self._thread.is_alive()

    def recent(self, n: int = 10) -> list:
        with self._lock:
            return list(self.activity)[-n:]

    def _run(self) -> None:
        while not self._stop.wait(self.INTERVAL):
            try:
                self.poll()
            except Exception:                         # nie den Thread verlieren
                self.app.log.exception("web: poller error")

    def poll(self) -> None:
        app = self.app
        # Monitor
        for entry in app.monitor_snapshot():
            seq = entry.get("seq", 0)
            if seq <= self._mon_seq:
                continue
            self._mon_seq = seq
            item = webstate.monitor_item(entry)
            self.hub.publish("monitor", item)
            if item["dir"] in ("SYS", "MESH"):
                with self._lock:
                    self.activity.append(item)
                self.hub.publish("activity", item)
        # Fenster: nur die Aenderung melden, der Browser holt den Verlauf
        for win in list(app.windows):
            if self._win_seq.get(id(win)) == win.seq:
                continue
            self._win_seq[id(win)] = win.seq
            if win is app.windows[2]:
                # Broadcast-Fenster: Seite "Rundruf & Bake" sofort neu laden
                self.hub.publish("window", {"index": win.index, "kind": "broadcast", "seq": win.seq})
                continue
            if win.transport == "mail":
                # Mail-Monitor-Fenster: Web-Ansicht sofort neu laden
                self.hub.publish("window", {"index": win.index, "kind": "mail_monitor", "seq": win.seq})
                continue
            if not app.web_window_kind(win):
                continue
            meta = app.web_window_meta(win)
            last, news = app.web_has_chat_news(win, meta, self._win_vis.get(id(win)))
            self._win_vis[id(win)] = last
            # news = False: nur Statuszeilen/Zustand geaendert, kein Hinweispunkt
            meta["news"] = news
            self.hub.publish("window", meta)
        # Verlauf des Convers-Raums: neue Zeilen auch ohne beigetretenen
        # Sysop melden (Seite Convers laedt die letzten Zeilen neu)
        room_seq = self._room_last()
        if room_seq != self._room_seq:
            self._room_seq = room_seq
            self.hub.publish("window", {"index": -1, "kind": "room_history", "seq": room_seq})
        # Mesh-Gruppenkanaele
        for meta in app._web_meshgroups().poll():
            self.hub.publish("window", meta)
        # Bild-Pinnwand
        img_store = getattr(app, "image_store", None)
        if img_store is not None and img_store.seq != self._img_seq:
            self._img_seq = img_store.seq
            self.hub.publish("images", img_store.counts())
        if hasattr(app, "get_img_progress"):
            prog = app.get_img_progress()
            if prog.get("seq", 0) != self._img_prog_seq:
                self._img_prog_seq = prog.get("seq", 0)
                self.hub.publish("images_progress", prog)
        # Selbst-Update: Status bei Aenderung von revision senden
        upd = getattr(app, "updater", None)
        if upd is not None:
            rev = getattr(upd, "revision", None)
            if rev != self._update_rev:
                self._update_rev = rev
                self.hub.publish("update", upd.status())
        # Neue Mail im Eingang
        inbox = app.store.list_inbox(5)
        for m in reversed(inbox):
            if m.id <= self._mail_seen:
                continue
            self._mail_seen = m.id
            item = {"ts": m.created, "dir": "MAIL",
                    "text": f"Mail #{m.id} from {m.from_call}: {m.subject}", "mail": m.id}
            with self._lock:
                self.activity.append(item)
            self.hub.publish("activity", item)
            self.hub.publish("mail", {"id": m.id, "folder": "inbox"})
        sig = self._outbox_sig()
        if sig != self._out_sig:
            self._out_sig = sig
            self.hub.publish("mail", {"folder": "out"})
        # Statistik und Ampel (Lagezentrum)
        now_stats = time.time()
        if now_stats - self._stats_at >= self.STATS_EVERY and getattr(app, "stats", None):
            self._stats_at = now_stats
            from . import stats as webstats
            self.hub.publish("stats", webstats.stats(app, now_stats))
        # Zustand (Karten der Uebersicht), hoechstens alle STATUS_EVERY s
        now = time.time()
        if now - self._status_at >= self.STATUS_EVERY:
            self._status_at = now
            data = webstate.status(app)
            text = json.dumps(data, sort_keys=True, ensure_ascii=False)
            if text != self._status_json:
                self._status_json = text
                self.hub.publish("status", data)
