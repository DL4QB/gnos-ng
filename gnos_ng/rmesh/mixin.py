"""Mesh-Routing: Anbindung an GnosApp (Phase 1: passiv, kein Mailforwarding).

Aufgaben:
- HELLO-Frames (``GNOS/1 MESH H1``) auf UKW-Ports aussenden, Mesh-Frames
  (HELLO, RREQ, RREP, RERR) an den ``MeshCore`` geben,
- Zustand in ``mesh.db`` neben der Mailbox sichern,
- ``rmesh_snapshot()`` fuer die Weboberflaeche liefern.

UKW-Nachbarn entstehen nur aus Frames von echten Funkports; Frames von
HAMNET-Ports werden fuer die UKW-Nachbarschaft nicht ausgewertet.
"""
from __future__ import annotations

import random
import threading
import time
from pathlib import Path
from typing import Optional

from . import frames as mf
from .core import MeshCore, MeshSettings
from .store import MeshStore
from .. import ax25
from ..ports import _link_active as _port_link_active

SECTION = "mesh_route"
MAIL_SEARCH_ACTIVE_MAX = 4      # gleichzeitig laufende Mail-Suchen (Sturmschutz)
SAVE_INTERVAL = 60.0
FIRST_HELLO_MIN = 5.0
FIRST_HELLO_SPREAD = 25.0
BUSY_RETRY = (5.0, 15.0)
HAMNET_LOGOUT_GRACE = 60.0      # s Kulanz nach HAMNET-Abmeldung (Reconnect)


class RMeshMixin:
    """Mesh-Routing-Teil von ``GnosApp``."""

    # -- Einrichtung ----------------------------------------------------
    def _rmesh_setup(self) -> None:
        self._rmesh_on = False
        self._rmesh_core: Optional[MeshCore] = None
        self._rmesh_store: Optional[MeshStore] = None
        self._rmesh_next: dict[str, float] = {}
        self._rmesh_last_save = time.monotonic()
        self._rmesh_stats = {"mirror_skipped": 0}
        if not self.cfg.getbool(SECTION, "enabled", False):
            return
        try:
            settings = MeshSettings.from_config(self.cfg, SECTION)
            core = MeshCore((self.cfg.local_call or "").upper(), self._rmesh_send,
                            settings, media=tuple(self._rmesh_media()))
            mbox = Path(self.cfg.mailbox_path).expanduser()
            # Standard: mesh.db neben mailbox.db; andere Postfachnamen bekommen eine eigene Datei
            path = mbox.with_name("mesh.db" if mbox.stem == "mailbox"
                                  else mbox.stem + "-mesh.db")
            self._rmesh_store = MeshStore(path)
            nbrs, routes = self._rmesh_store.load()
            core.restore(nbrs, routes)
            self._rmesh_core = core
            self._rmesh_stats = core.stats       # digipeat zaehlt hier mit
            self._rmesh_on = True
        except Exception:
            self.log.exception("mesh routing: setup failed, disabled")
            self._rmesh_on = False

    def _rmesh_media(self) -> set[str]:
        raw = self.cfg.get(SECTION, "media", "ukw") or "ukw"
        names = {w.strip().upper() for w in raw.replace(";", ",").split(",")}
        names = {n for n in names if n in ("UKW", "HAMNET")}
        # eigener Schalter, damit bestehende Konfigurationen (media = ukw) ihn per
        # Ergaenzung fehlender Schluessel bekommen, ohne dass ein Wert umgeschrieben wird
        if self.cfg.getbool(SECTION, "hamnet", True):
            names.add("HAMNET")
        return names

    def _rmesh_kind(self, port) -> str:
        """Mesh-Medium eines Ports.  Mit ``[mesh_route] hamnet_port_split = yes``
        bekommt jeder HAMNET-Port ein eigenes Medium ``HAMNET:<PORTNAME>``.
        Nur fuer eine Kaskade noetig (mehrere HAMNET-Ports an einem Knoten,
        z. B. Client zu einer Zentrale und eigener HAMNET-Server); im
        Normalbetrieb mit einem HAMNET-Port (Stern) NICHT benoetigt - dann
        bleibt der Standard aus."""
        from ..web.state import port_kind
        kind = port_kind(port)
        if kind == "HAMNET" and self._hamnet_split():
            name = (getattr(port, "name", "") or "").strip().upper()
            if name:
                return "HAMNET:" + name
        return kind

    def _hamnet_split(self) -> bool:
        try:
            return self.cfg.getbool(SECTION, "hamnet_port_split", False)
        except Exception:
            return False

    @staticmethod
    def _rmesh_family(medium: str) -> str:
        return (medium or "").upper().split(":", 1)[0]

    def _rmesh_media_ok(self, kind: str) -> bool:
        media = self._rmesh_media()
        kind = (kind or "").upper()
        return kind in media or (self._rmesh_family(kind) == "HAMNET" and "HAMNET" in media)

    def rmesh_stop(self) -> None:
        """Beim Beenden Zustand sichern (nie fatal)."""
        if not getattr(self, "_rmesh_on", False):
            return
        try:
            self._rmesh_save()
            if self._rmesh_store is not None:
                self._rmesh_store.close()
        except Exception:
            self.log.exception("mesh routing: stop failed")

    # -- Empfang --------------------------------------------------------
    def _rmesh_rx(self, frame, port) -> bool:
        """Frame auswerten; True = Mesh-Frame verbraucht (nicht weiter verteilen)."""
        if not self._rmesh_on:
            return False
        try:
            kind = self._rmesh_kind(port)
            name = getattr(port, "name", "") or ""
            src = str(frame.src).upper()
            direct = not frame.digis
            if frame.type == "UI" and mf.is_mesh_text(frame.text(300)):
                assume_bidir = False
                modem = getattr(getattr(port, "cfg", None), "modem", "")
                if self._rmesh_family(kind) == "HAMNET" and modem == "hamnet-server":
                    try:
                        from ..hamnet import reachable_bases
                        assume_bidir = src.split("-")[0] in reachable_bases(port)
                    except Exception:
                        assume_bidir = False
                elif self._rmesh_family(kind) == "HAMNET" and modem == "hamnet":
                    # 0.47.72: Gemeinsamer HAMNET-Client-Kanal.  Der Server
                    # verteilt eigene Frames an alle angemeldeten Clients;
                    # Sender im Kanal sind daher bidirektional erreichbar,
                    # auch minimale Handy-Clients ohne eigene HELLO-Items
                    # (the_hear_me fehlt sonst -> keine 2-Hop-Route zu ihnen).
                    try:
                        tr = getattr(port, "transport", None)
                        assume_bidir = bool(tr is not None and tr.is_connected())
                    except Exception:
                        assume_bidir = False
                return self._rmesh_core.on_text(frame.text(300), src, name, kind,
                                                direct, assume_bidir=assume_bidir)
            self._rmesh_core.observe_frame(src, name, kind, direct)
        except Exception:
            self.log.exception("mesh routing: rx failed")
        return False

    # -- Aussendung -----------------------------------------------------
    def _rmesh_src(self) -> str:
        """Feste Absenderadresse aller Mesh-Frames (= Mesh-Kennung im Pfad)."""
        return (self.cfg.local_call or "").upper()

    def _rmesh_send(self, text: str, port_name: Optional[str] = None) -> None:
        """Mesh-Frame als UI senden: auf einem Port oder auf allen HELLO-Ports."""
        data = text.encode("ascii", "replace")
        for pname, port in list(getattr(self, "ports", {}).items()):
            if port_name is not None and pname != port_name:
                continue
            if not getattr(port, "running", False) or getattr(port, "tx_hold", False):
                continue
            if not self._rmesh_media_ok(self._rmesh_kind(port)) or "ui" not in getattr(port, "caps", ()):
                continue
            link = getattr(port, "link", None)
            if link is None:
                continue
            try:
                link.send_ui("MESH", data, src=self._rmesh_src())
            except Exception:
                self.log.exception("mesh routing: send failed")

    def _tick_rmesh(self, now: float) -> None:
        if not self._rmesh_on:
            return
        core = self._rmesh_core
        mono = time.monotonic()
        for _pname in core.pop_hello_requests():
            # 0.47.72: Schnell-HELLO auf allen HELLO-Ports (auch anderen
            # Medien), damit entfernte Stationen neue 2-Hop-Routen sofort
            # lernen (z. B. UKW-Clients einen neuen HAMNET-Nachbarn).
            for other, port in list(getattr(self, "ports", {}).items()):
                if (not getattr(port, "running", False)
                        or not self._rmesh_media_ok(self._rmesh_kind(port))
                        or "ui" not in getattr(port, "caps", ())):
                    continue
                due = self._rmesh_next.get(other)
                fast_due = mono + random.uniform(5.0, 30.0)
                if due is None or fast_due < due:
                    self._rmesh_next[other] = fast_due
        for pname, port in list(getattr(self, "ports", {}).items()):
            if not getattr(port, "running", False):
                continue
            kind = self._rmesh_kind(port)
            if not self._rmesh_media_ok(kind) or "ui" not in getattr(port, "caps", ()):
                continue
            due = self._rmesh_next.get(pname)
            if due is None:
                self._rmesh_next[pname] = mono + FIRST_HELLO_MIN + \
                    random.uniform(0.0, FIRST_HELLO_SPREAD)
                continue
            if mono < due:
                continue
            # HAMNET ist TCP: kein belegter Kanal, eine offene Verbindung stoert nicht
            wired = self._rmesh_family(kind) == "HAMNET"
            if getattr(port, "tx_hold", False) or (not wired and (
                    getattr(port, "dcd", "") == "busy" or self._link_connected(port))):
                self._rmesh_next[pname] = mono + random.uniform(*BUSY_RETRY)
                continue
            if self._rmesh_send_hello(port, pname, kind):
                self._rmesh_next[pname] = mono + core.next_hello_delay(pname, kind)
            else:
                self._rmesh_next[pname] = mono + random.uniform(*BUSY_RETRY)
        self._rmesh_links_alive()
        self._rmesh_hamnet_clients_alive()
        core.tick()
        for msg in core.pop_hello_logs():
            self.log.info(msg)
        self._rmesh_kick_mail()
        if mono - self.__dict__.get("_rmesh_house", 0.0) >= 60.0:
            self._rmesh_house = mono
            try:
                self._rmesh_housekeeping()
            except Exception:
                self.log.exception("mesh routing: housekeeping failed")
        if mono - self._rmesh_last_save >= SAVE_INTERVAL:
            self._rmesh_save()

    def _rmesh_send_hello(self, port, pname: str, kind: str) -> bool:
        """Ein HELLO auf einem Port senden (True = gesendet)."""
        link = getattr(port, "link", None)
        if link is None or not self._rmesh_on:
            return False
        core = self._rmesh_core
        try:
            ok = bool(link.send_ui(
                "MESH", core.hello_text(pname, kind).encode("ascii", "replace"),
                src=self._rmesh_src()))
        except Exception:
            self.log.exception("mesh routing: hello send failed")
            return False
        if ok:
            core.note_hello_sent()
        return ok

    def _rmesh_hamnet_clients_alive(self) -> None:
        """Angemeldete HAMNET-Server-Clients halten ihren Mesh-Nachbarn frisch.

        Der HAMNET-Server verteilt unsere HELLOs an alle angemeldeten Clients;
        ein minimaler Client (z. B. gnos-mobile) sendet sein HELLO aber nicht
        periodisch. Solange die TCP-Anmeldung besteht, gelten vorhandene
        HAMNET-Nachbarn dieses Grundrufzeichens deshalb weiter als aktiv.
        Seit 0.47.92 wird dabei nur die direkte Route zum Client gehalten
        (keine Transit-/2-Hop-Routen); nach einer Abmeldung werden Nachbar und
        Routen des Clients auf dem Medium nach kurzer Kulanz entfernt."""
        try:
            from ..hamnet import reachable_bases
            core = self._rmesh_core
            if core is None:
                return
            mono = time.monotonic()
            ports_by_medium: dict[str, set[str]] = {}
            port_active: dict[tuple[str, str], set[str]] = {}
            for pname, port in list(getattr(self, "ports", {}).items()):
                if getattr(getattr(port, "cfg", None), "modem", "") != "hamnet-server":
                    continue
                medium = self._rmesh_kind(port)
                if not self._rmesh_media_ok(medium):
                    continue
                ports_by_medium.setdefault(medium, set()).add(pname)
                # Gestoppte Ports bleiben mit leerer Aktivliste erfasst, damit
                # ihre Nachbarn nach der Kulanz aufgeraeumt werden.
                bases = (set(reachable_bases(port))
                         if getattr(port, "running", False) else set())
                port_active[(pname, medium)] = bases
                for base in bases:
                    try:
                        core.link_alive(base, medium, direct_only=True,
                                        ports={pname})
                    except Exception:
                        pass
            gone = self.__dict__.setdefault("_rmesh_hamnet_gone", {})
            active_keys = {(pname, med, base)
                           for (pname, med), bases in port_active.items()
                           for base in bases}
            for key in list(gone):
                if key in active_keys:
                    gone.pop(key, None)
            # Nachbarn auf Server-Ports ohne aktive Anmeldung: Kulanz starten
            for nb in core.neighbors.neighbors():
                med = (nb.medium or "").upper()
                server_ports = ports_by_medium.get(med)
                if not server_ports or nb.port not in server_ports:
                    continue
                base = nb.call.split("-")[0]
                if base in port_active.get((nb.port, med), set()):
                    continue
                gone.setdefault((nb.port, med, base), mono)
            for key, since in list(gone.items()):
                pname, med, base = key
                if base in port_active.get((pname, med), set()):
                    gone.pop(key, None)
                    continue
                if mono - since < HAMNET_LOGOUT_GRACE:
                    continue
                try:
                    core.hamnet_client_gone(base, med, ports={pname})
                except Exception:
                    self.log.exception("mesh routing: hamnet logout cleanup failed")
                    continue
                gone.pop(key, None)
        except Exception:
            self.log.exception("mesh routing: hamnet keepalive failed")

    def _rmesh_links_alive(self) -> None:
        """Offene Verbindungen (Abgleich, Mail, Chat) halten Nachbar und Routen frisch."""
        for pname, port in list(getattr(self, "ports", {}).items()):
            if not getattr(port, "running", False):
                continue
            kind = self._rmesh_kind(port)
            if not self._rmesh_media_ok(kind):
                continue
            for slot in list(getattr(port, "slots", None) or []):
                link = getattr(slot, "link", None)
                peer = (getattr(link, "peer_call", "") or "") if link is not None else ""
                if not peer or not _port_link_active(link):
                    continue
                try:
                    self._rmesh_core.link_alive(peer, kind)
                except Exception:
                    self.log.exception("mesh routing: link keepalive failed")

    def _rmesh_kick_mail(self) -> None:
        """Route fuer eine wartende Mail gefunden: Mailweg sofort neu rechnen."""
        if not self._rmesh_mail_on():
            return
        done = self.__dict__.setdefault("_rmesh_kicked", set())
        fire = False
        for item in self._rmesh_core.dsr.searches():
            key = (item.get("target"), item.get("rid"))
            if item.get("reason") in ("mail", "failover") \
                    and item.get("state") == "found" and key not in done:
                done.add(key)
                fire = True
        if len(done) > 200:
            done.clear()
        if fire:
            threading.Thread(target=self._check_pending_mail, name="rmesh-kick",
                             daemon=True).start()

    def _rmesh_save(self) -> None:
        self._rmesh_last_save = time.monotonic()
        if self._rmesh_store is None or self._rmesh_core is None:
            return
        try:
            self._rmesh_store.save(*self._rmesh_core.export())
        except Exception:
            self.log.exception("mesh routing: save failed")

    # -- 1:1-Chat: Digipeater-Weg aus der Route ---------------------------
    def _rmesh_chat_on(self) -> bool:
        return bool(getattr(self, "_rmesh_on", False)
                    and self.cfg.getbool(SECTION, "chat_routing", True))

    def _rmesh_relay_on(self) -> bool:
        return bool(getattr(self, "_rmesh_on", False)
                    and self.cfg.getbool(SECTION, "chat_relay", True))

    def rmesh_relay_routes(self, dest: str) -> list:
        """Passende Mesh-Routen fuer 1:1-Chat-Relay ohne MAX_DIGIS-Deckel.

        Nur Routen mit mindestens 2 Hops bis ``settings.max_hops`` (Standard 16);
        direkte Nachbarn (``hops < 2``) werden ignoriert.  Clients duerfen Ziel
        sein, aber keine Zwischenstation (``path[:-1]``).
        """
        if not self._rmesh_relay_on():
            return []
        try:
            dest_u = (dest or "").strip().upper()
            if not dest_u:
                return []
            cands = self._rmesh_routes_for(dest_u)
            if not cands or any(route.hops < 2 for route in cands):
                return []
            core = self._rmesh_core
            max_hops = max(2, int(getattr(core.settings, "max_hops", 16) or 16))
            max_alt = max(1, self.cfg.getint(SECTION, "max_alternatives", 3))
            out, seen = [], set()
            for route in cands:
                if route.hops < 2 or route.hops > max_hops:
                    continue
                intermediates = list(route.path[:-1])
                if not intermediates:
                    continue
                if any(core.is_client(str(call)) for call in intermediates):
                    continue
                try:
                    for call in intermediates:
                        ax25.parse_call(str(call))
                except ValueError:
                    continue
                key = tuple(intermediates)
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    "intermediates": intermediates,
                    "target": dest_u,
                    "medium": route.medium,
                    "source": route.source,
                    "hops": route.hops,
                    "first_hop": route.next_hop,
                    "path": list(route.path),
                })
                if len(out) >= max_alt:
                    break
            return out
        except Exception:
            self.log.exception("mesh routing: relay routes failed")
            return []

    def rmesh_relay_next_port(self, call: str) -> str:
        """Portname fuer einen direkt erreichbaren naechsten Relay-Hop."""
        if not getattr(self, "_rmesh_on", False):
            return ""
        want = (call or "").strip().upper()
        if want.endswith("-0"):
            want = want[:-2]
        if not want:
            return ""
        want_base = want.split("-", 1)[0]

        def _port_ok(port_name: str) -> bool:
            if not port_name:
                return False
            port = getattr(self, "ports", {}).get(port_name)
            if port is None or not getattr(port, "running", False):
                return False
            if hasattr(self, "_usable_ports"):
                usable = {getattr(p, "name", "") for p in self._usable_ports()}
                if port_name not in usable:
                    return False
            if getattr(port, "link_mode", "") != "ax25":
                return False
            if hasattr(self, "_has_cap") and self._has_cap("vara", port):
                return False
            return True

        try:
            core = getattr(self, "_rmesh_core", None)
            if core is not None:
                cands = []
                for nb in core.neighbors.neighbors():
                    if getattr(nb, "heard_only", False) or not getattr(nb, "port", ""):
                        continue
                    nb_call = (getattr(nb, "call", "") or "").strip().upper()
                    if nb_call == want:
                        exact = 1
                    elif nb_call.split("-", 1)[0] == want_base:
                        exact = 0
                    else:
                        continue
                    if not _port_ok(nb.port):
                        continue
                    cands.append((
                        1 if getattr(nb, "bidir", False) else 0,
                        exact,
                        float(getattr(nb, "last_heard", 0.0)),
                        nb.port,
                    ))
                if cands:
                    cands.sort(reverse=True)
                    return cands[0][3]
            mheard = getattr(self, "mheard", None)
            if mheard is not None:
                entry = mheard.get_exact(want) if hasattr(mheard, "get_exact") else None
                if entry is None and hasattr(mheard, "get"):
                    entry = mheard.get(want)
                if entry and getattr(entry, "port", "") and _port_ok(entry.port):
                    return entry.port
        except Exception:
            pass
        return ""

    def rmesh_chat_routes(self, dest: str) -> list:
        """Passende Mesh-Routen als AX.25-Digipeaterpfad (max. MAX_DIGIS).

        Nur Routen mit mindestens 2 Hops; ein direkter Nachbar braucht keinen
        Digipeater.  Das Ziel selbst ist kein Digipeater (``path[:-1]``).
        """
        if not self._rmesh_chat_on():
            return []
        try:
            from ..link import MAX_DIGIS
            cands = self._rmesh_routes_for((dest or "").upper())
            # Ein direkter Nachbar (auch als Basis-Treffer ueber eine andere SSID)
            # braucht keinen Digipeater; er hat Vorrang vor allen via-Routen.
            if not cands or any(route.hops < 2 for route in cands):
                return []
            out, seen = [], set()
            for route in cands:
                if route.hops < 2 or route.hops > MAX_DIGIS + 1:
                    continue
                digis = list(route.path[:-1])
                if not digis or len(digis) > MAX_DIGIS:
                    continue
                try:
                    for call in digis:
                        ax25.parse_call(str(call))
                except ValueError:
                    continue
                key = tuple(digis)
                if key in seen:
                    continue
                seen.add(key)
                out.append({
                    "digis": digis,
                    "medium": route.medium,
                    "source": route.source,
                    "hops": route.hops,
                    "first_hop": route.next_hop,
                    "path": list(route.path),
                })
                if len(out) >= max(1, self.cfg.getint(SECTION,
                                                      "max_alternatives", 3)):
                    break
            return out
        except Exception:
            self.log.exception("mesh routing: chat routes failed")
            return []

    def rmesh_chat_port(self, first_hop: str, medium: str) -> str:
        """Portname fuer den ersten Hop einer Chat-Route (Nachbar/Medium)."""
        if not getattr(self, "_rmesh_on", False):
            return ""
        medium = (medium or "").upper()
        try:
            core = self._rmesh_core
            nb = core.neighbors.get(str(first_hop), medium)
            if nb is not None and nb.bidir and nb.port:
                port = getattr(self, "ports", {}).get(nb.port)
                if port is not None and self._rmesh_kind(port) == medium:
                    return nb.port
            for route in core.routes.alternatives(str(first_hop)):
                if route.hops != 1 or route.medium != medium:
                    continue
                nb = core.neighbors.get(route.next_hop, medium)
                if nb is not None and nb.bidir and nb.port:
                    port = getattr(self, "ports", {}).get(nb.port)
                    if port is not None and self._rmesh_kind(port) == medium:
                        return nb.port
            matches = [p.name for p in self._usable_ports()
                       if self._rmesh_kind(p) == medium
                       and getattr(p, "link_mode", "") == "ax25"
                       and not self._has_cap("vara", p)]
            if len(matches) == 1:
                return matches[0]
            entry = self.mheard.get_exact(str(first_hop))
            if entry and entry.port:
                port = getattr(self, "ports", {}).get(entry.port)
                if port is not None and self._rmesh_kind(port) == medium:
                    return entry.port
        except Exception:
            pass
        return ""

    def rmesh_direct_ports(self, call: str) -> list:
        """Ports, auf denen ``call`` aktuell bidirektionaler Mesh-Nachbar ist.

        Ohne SSID zaehlt auch eine andere SSID desselben Grundrufzeichens
        (Basisalias).  Beste (zuletzt gehoerte) zuerst.
        """
        if not getattr(self, "_rmesh_on", False):
            return []
        want = (call or "").strip().upper()
        if want.endswith("-0"):
            want = want[:-2]
        if not want:
            return []
        try:
            out = []
            for nb in self._rmesh_core.neighbors.neighbors():
                if not nb.bidir or not nb.port:
                    continue
                if nb.call == want or ("-" not in want
                                       and nb.call.split("-")[0] == want):
                    out.append((nb.last_heard, nb.port))
            out.sort(reverse=True)
            seen, ports = set(), []
            for _ts, name in out:
                if name not in seen:
                    seen.add(name)
                    ports.append(name)
            return ports
        except Exception:
            return []

    # -- Mailweg (nur mit [mesh_route] mail_routing = yes) ----------------
    def _rmesh_mail_on(self) -> bool:
        return bool(getattr(self, "_rmesh_on", False)
                    and self.cfg.getbool(SECTION, "mail_routing", False))

    def rmesh_mail_hops(self) -> int:
        """Hoechste Zahl Stationen im Mailpfad (mindestens der alte Wert 5)."""
        base = int(getattr(self, "MAX_MAIL_HOPS", 5))
        if not self._rmesh_mail_on():
            return base
        return max(base, self.cfg.getint(SECTION, "mail_max_hops", 8))

    def _rmesh_routes_for(self, dest: str) -> list:
        """Routen zum Ziel; die SSID ist egal: gibt es keine Route zur genauen SSID
        (z. B. Mail an DL3RBW-7), zaehlt eine Route zu einer anderen SSID desselben
        Grundrufzeichens (die Mesh-Station DL3RBW-1 stellt die Mail zu)."""
        core = self._rmesh_core
        cands = core.routes.alternatives(dest)
        if not cands:
            base = dest.split("-")[0]
            cands = sorted((r for r in core.routes.routes()
                            if r.dest.split("-")[0] == base), key=core.routes.score)
        return cands

    def _rmesh_mail_routes_for(self, dest: str) -> list:
        """Routen fuer Mails: Clients (z. B. Handy-App) nie als Transit.

        Eine Route zum Client selbst (Ziel) bleibt zulaessig; nur die
        Zwischenstationen in ``path[:-1]`` werden geprueft."""
        core = self._rmesh_core
        out = []
        for route in self._rmesh_routes_for(dest):
            if any(core.is_client(call) for call in route.path[:-1]):
                continue
            out.append(route)
        return out

    def _rmesh_route_via_forwarder(self, msg, route) -> bool:
        """Route nutzt den (gescheiterten) Mailforwarder als Zwischenstation?"""
        try:
            if not hasattr(self, "_forwarder_failed") or not self._forwarder_failed(msg):
                return False
        except Exception:
            return False
        names = set()
        fwd = self._forwarder() if hasattr(self, "_forwarder") else ""
        fwd_hf = self._forwarder_hf() if hasattr(self, "_forwarder_hf") else ""
        for call in (fwd, fwd_hf):
            base = (call or "").strip().upper().split("-")[0]
            if base:
                names.add(base)
        if not names:
            return False
        return any((call or "").strip().upper().split("-")[0] in names
                   for call in route.path[:-1])

    def rmesh_next_hop(self, msg) -> str:
        """Naechste Station fuer eine Mail laut Mesh-Routing ("" = alter Weg).

        Nur Ziele mit mindestens 2 Hops: direkte Nachbarn bedient der
        bisherige Funkweg.  Gibt es zu einer SSID desselben Grundrufzeichens
        eine direkte Route (1 Hop), wird kein 2-Hop-Umweg ueber einen anderen
        Nachbarn gewaehlt.  Stationen, die die Mail schon hatten, und
        Routen ueber sie werden uebersprungen (Schleifenschutz)."""
        if not self._rmesh_mail_on():
            return ""
        try:
            core = self._rmesh_core
            dest = (msg.to_call or "").upper()
            own = (self.cfg.local_call or "").upper()
            visited = {c.strip() for c in (msg.path or "").upper().split(",") if c.strip()}
            visited.add(own)
            avoid = set()
            rec = self._rmesh_store.delivery_get(msg.msgid)
            if rec is not None and rec["state"] == "resend":
                avoid.add(rec["via"])          # Neusendung: anderen ersten Hop nehmen
            cands = self._rmesh_mail_routes_for(dest)
            # Direkte Route (auch unter anderer SSID desselben Grundrufzeichens)
            # hat Vorrang: kein Umweg ueber einen 2-Hop-Nachbarn.
            if any(route.hops <= 1 for route in cands):
                return ""
            room = self.rmesh_mail_hops() - len(visited)
            for route in cands:
                if route.hops < 2 or route.hops > room:
                    continue
                if visited & set(route.path) or route.next_hop in avoid:
                    continue
                if core.is_client(route.next_hop):
                    continue
                if self._rmesh_route_via_forwarder(msg, route):
                    continue
                return route.next_hop
        except Exception:
            self.log.exception("mesh routing: next hop failed")
        return ""

    MESH_TRIES = 4      # Versuche ueber das Mesh, danach wieder der Mailforwarder

    def _rmesh_decision_log(self, msg, text: str) -> None:
        """Entscheidung je Mail ins Log (nur bei Aenderung; fuer die Fehlersuche)."""
        seen = self.__dict__.setdefault("_rmesh_decided", {})
        if seen.get(getattr(msg, "id", 0)) != text:
            seen[getattr(msg, "id", 0)] = text
            self.log.info("mesh routing: mail #%s to %s: %s", getattr(msg, "id", "?"),
                          (getattr(msg, "to_call", "") or "").upper(), text)

    def rmesh_prefers_mesh(self, msg) -> bool:
        """Darf fuer diese Mail jetzt der Mesh-Weg (Alternative) genutzt werden?

        Regel (Betreiber 22.12.2026): Der eingetragene Mailforwarder hat
        immer Vorrang.  Erst wenn er nicht mehr erreichbar ist (Funkrunde
        gescheitert/gesperrt), darf die Mail den Mesh-Weg bzw. direkt das Ziel
        nehmen.  Clients (Handy-App, Flag ``c``) sind kein Transit."""
        if not self._rmesh_mail_on():
            self._rmesh_decision_log(msg, "mail routing off - forwarder")
            return False
        try:
            fwd = self._forced_relay(msg) if hasattr(self, "_forced_relay") else ""
            if fwd and hasattr(self, "_forwarder_failed"):
                if not self._forwarder_failed(msg):
                    self._rmesh_decision_log(
                        msg, "mailforwarder %s first - mesh only after failure" % fwd)
                    return False
            core = self._rmesh_core
            dest = (msg.to_call or "").upper()
            visited = {c.strip() for c in (msg.path or "").upper().split(",") if c.strip()}
            visited.add((self.cfg.local_call or "").upper())
            cands = self._rmesh_mail_routes_for(dest)
            if any(r.hops <= 1 for r in cands):
                self._rmesh_decision_log(msg, "direct route exists - no mesh hop")
                return False
            room = self.rmesh_mail_hops() - len(visited)
            good = [r for r in cands if r.hops <= room
                    and not (visited & set(r.path))
                    and not self._rmesh_route_via_forwarder(msg, r)]
            if not good:
                known = ", ".join(f"{r.dest} via {r.next_hop} ({r.hops} hop)" for r in cands)
                self._rmesh_decision_log(
                    msg, "no usable route (known: %s; max hops left %d) - forwarder"
                    % (known or "none", room))
                return False
            # Fehlversuche zaehlen erst ab dem Zeitpunkt, an dem die Alternative
            # erstmals geprueft wird: Versuche ueber den Forwarder davor duerfen
            # die Mesh-Alternative nicht sofort aussperren.
            attempts = int(getattr(msg, "attempts", 0) or 0)
            base = self.__dict__.setdefault("_rmesh_try_base", {})
            first = base.setdefault(msg.id, attempts)
            used = attempts - first
            best = good[0]
            if used >= self.MESH_TRIES:
                self._rmesh_decision_log(
                    msg, "route %s via %s exists but %d mesh attempts failed - forwarder"
                    % (best.dest, best.next_hop, used))
                return False
            if fwd:
                self._rmesh_decision_log(
                    msg, "mailforwarder %s failed - route %s via %s (%d hop), "
                    "mesh attempt %d of %d"
                    % (fwd, best.dest, best.next_hop, best.hops, used + 1,
                       self.MESH_TRIES))
            else:
                self._rmesh_decision_log(
                    msg, "route %s via %s (%d hop), mesh attempt %d of %d"
                    % (best.dest, best.next_hop, best.hops, used + 1,
                       self.MESH_TRIES))
            return True
        except Exception:
            self.log.exception("mesh routing: prefers mesh failed")
            return False

    def rmesh_multihop_only(self, call: str) -> bool:
        """Ist ``call`` nur ueber mindestens 2 Hops erreichbar (und kein direkter
        Nachbar)?  Dann gibt es keinen Funkversuch direkt zu ihr: ein Tage alter
        MHeard-Eintrag (``mheard_keep_days``, Standard 7) taeuscht sonst
        Reichweite vor, und die Mail geht an den Nachbarn auf der Route."""
        if not self._rmesh_mail_on():
            return False
        try:
            base = (call or "").upper().split("-")[0]
            hops = [r.hops for r in self._rmesh_core.routes.routes()
                    if r.dest.split("-")[0] == base]
            return bool(hops) and min(hops) >= 2
        except Exception:
            return False

    def rmesh_mail_search(self, msg) -> None:
        """Fuer eine wartende Mail im Hintergrund eine Route suchen."""
        if not self._rmesh_mail_on():
            return
        to = (msg.to_call or "").upper()
        if self.cfg.get(SECTION, "mail_search", "known").strip().lower() != "all":
            # Reihenfolge wie bisher: mheard, dann MeshCom; das Mesh nur fuer
            # Stationen, die erkennbar am GNOS-Mesh teilnehmen.
            try:
                # nur frisch gehoert (wie die Funkwege): ein Tage alter Eintrag
                # darf die Mesh-Suche nicht verhindern
                max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
                if self.mheard.has(to, max_age) or self._mesh_heard(to):
                    return
            except Exception:
                pass
            if not self._rmesh_core.is_known(to):
                self._rmesh_core._count("search_skipped")
                return
        # Sturmschutz (0.47.70): hoechstens MAIL_SEARCH_ACTIVE_MAX gleichzeitig
        # laufende Mail-Suchen; die RREQ-Rate begrenzt zusaetzlich search_rate
        # in der DSR-Engine, je Ziel greift der Such-Backoff.
        try:
            active = sum(1 for s in self._rmesh_core.dsr.searches()
                         if s.get("reason") == "mail" and s.get("state") == "searching")
        except Exception:
            active = 0
        if active >= MAIL_SEARCH_ACTIVE_MAX:
            self._rmesh_core._count("search_skipped")
            return
        try:
            self._rmesh_core.find(to.split("-")[0], reason="mail")   # SSID egal
        except Exception:
            self.log.exception("mesh routing: mail search failed")

    def rmesh_link_failed(self, call: str) -> None:
        """Funkrunde zu ``call`` gescheitert: Mesh-Link sperren (Umleitung)."""
        if not (self._rmesh_mail_on() or self._rmesh_chat_on()):
            return
        try:
            if self._rmesh_core.note_link_failure(call):
                self.log.info("mesh routing: link to %s marked down", call)
                if self._rmesh_mail_on():
                    self._rmesh_failover_search(call)
        except Exception:
            self.log.exception("mesh routing: link failure note failed")

    def rmesh_has_alternative(self, call: str) -> bool:
        """Gibt es fuer eine wartende Mail, deren Route ueber ``call`` (erster
        Hop) laeuft, eine Alternative mit anderem, frisch gehoertem erstem Hop?
        Fehler werden geschluckt und als ``False`` gewertet."""
        return bool(self._rmesh_alternative_hop(call))

    def _rmesh_alternative_hop(self, call: str) -> str:
        """Erster Hop einer Alternative zu ``call`` ("" = keine).

        Nur wenn ``[mesh_route] fast_failover`` an ist und Mesh-Mail-Routing
        aktiv ist.  Eine Alternative zaehlt, wenn es zu einem Ziel, das eine
        wartende Mail ueber ``call`` fuehrt, eine weitere nicht blockierte
        Route mit anderem erstem Hop gibt und dieser erste Hop innerhalb
        ``mheard_max_age`` gehoert wurde."""
        if not self._rmesh_mail_on():
            return ""
        if not self.cfg.getbool(SECTION, "fast_failover", True):
            return ""
        try:
            base = (call or "").upper().split("-")[0]
            if not base:
                return ""
            max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
            for msg in self.store.list_outbox(500):
                if msg.state not in ("queued", "deferred"):
                    continue
                cands = self._rmesh_routes_for((msg.to_call or "").upper())
                if not any(r.next_hop.split("-")[0] == base for r in cands):
                    continue
                for r in cands:
                    if r.next_hop.split("-")[0] == base:
                        continue
                    if self.mheard.has(r.next_hop, max_age):
                        return r.next_hop
        except Exception:
            self.log.exception("mesh routing: alternative check failed")
        return ""

    def _rmesh_failover_search(self, call: str) -> None:
        """Nach Linkausfall zu ``call`` sofort eine Route fuer wartende Mails
        suchen, die jetzt keinen nutzbaren Weg mehr haben."""
        if not self.cfg.getbool(SECTION, "fast_failover", True):
            return
        try:
            base = (call or "").upper().split("-")[0]
            if not base:
                return
            max_age = self.cfg.getint("smtp", "mheard_max_age", 960)
            searched: set[str] = set()
            for msg in self.store.list_outbox(500):
                if msg.state not in ("queued", "deferred"):
                    continue
                dest = (msg.to_call or "").upper()
                db = dest.split("-")[0]
                if db == base or db in searched:
                    continue
                if self._rmesh_routes_for(dest):
                    continue
                if self.mheard.has(dest, max_age) or self._mesh_heard(dest):
                    continue
                if not self._rmesh_core.is_known(db):
                    continue
                searched.add(db)
                self.log.info("mesh routing: failover search for %s after "
                              "link to %s down", dest, call)
                try:
                    self._rmesh_core.find(db, reason="failover")
                except Exception:
                    self.log.exception("mesh routing: failover search failed")
        except Exception:
            self.log.exception("mesh routing: failover search failed")

    # -- Zustellbestaetigung und Duplikat-Register -----------------------
    ACK_PREFIX = "GNOS-ACK "
    SEEN_KEEP = 30 * 86400.0

    def _rmesh_own_bases(self) -> set:
        return {(self.cfg.local_call or "").upper().split("-")[0]}

    def rmesh_wants_ack(self, msg) -> bool:
        """Soll der Umschlag eine Zustellbestaetigung verlangen?

        Eigene Mails (Ursprung hier) und Mails, bei denen ein vorheriger
        Knoten sie verlangt hat.  Quittungsmails selbst nie."""
        if not self._rmesh_mail_on() or (msg.subject or "").startswith(self.ACK_PREFIX):
            return False
        if (msg.from_call or "").upper().split("-")[0] in self._rmesh_own_bases():
            # nur wenn die Mail wirklich ueber das Mesh (>= 2 Hops) laeuft; bei einem
            # direkten Nachbarn ist MAILOK schon die Bestaetigung des Ziels
            return bool(self.rmesh_next_hop(msg))
        try:
            return self._rmesh_store.ack_req_get(msg.msgid) is not None
        except Exception:
            return False

    def rmesh_envelope_extra(self, msg) -> str:
        """Zusaetzlicher Briefkopf; aeltere Stationen ignorieren ihn."""
        return "X-Mesh-Ack: 1\n" if self.rmesh_wants_ack(msg) else ""

    @staticmethod
    def _rmesh_header(text: str, name: str) -> str:
        head = (text or "").partition("\n\n")[0]
        for line in head.splitlines():
            key, sep, value = line.partition(":")
            if sep and key.strip().lower() == name:
                return value.strip()
        return ""

    @staticmethod
    def _rmesh_same_base(a: str, b: str) -> bool:
        """True, wenn beide Rufzeichen dasselbe (nichtleere) Grundrufzeichen haben."""
        ba = (a or "").strip().upper().split("-")[0]
        bb = (b or "").strip().upper().split("-")[0]
        return bool(ba) and ba == bb

    def rmesh_note_handed(self, msg, peer: str = "") -> None:
        """Eigene Mail dem naechsten Knoten uebergeben (MAILOK): Status merken."""
        if not self._rmesh_mail_on():
            return
        try:
            if (msg.from_call or "").upper().split("-")[0] not in self._rmesh_own_bases():
                return
            if not self.rmesh_wants_ack(msg):
                return
            peer = (peer or getattr(self.link, "peer_call", "") or "").upper()
            old = self._rmesh_store.delivery_get(msg.msgid)
            now = time.time()
            if peer and self._rmesh_same_base(peer, msg.to_call or ""):
                # Direkte Endzustellung an das Ziel (z.B. <Ziel>-7): SMTP/MAILOK
                # ist die Bestaetigung; keine Mesh-Quittung noetig, kein Resend.
                self._rmesh_store.delivery_set(
                    msg.msgid, (msg.to_call or "").upper(), peer, "delivered", now,
                    restart=bool(old and old["state"] == "resend"))
                return
            self._rmesh_store.delivery_set(
                msg.msgid, (msg.to_call or "").upper(), peer, "handed", now,
                restart=bool(old and old["state"] == "resend"))
        except Exception:
            self.log.exception("mesh routing: note handed failed")

    def rmesh_duplicate(self, msgid: str) -> bool:
        if not msgid or not self._rmesh_mail_on():
            return False
        try:
            return self._rmesh_store.seen_has(msgid)
        except Exception:
            return False

    def rmesh_note_incoming(self, text: str, msg) -> None:
        """Mail angenommen: ID ins Register, Quittungswunsch merken, ggf. quittieren."""
        if not self._rmesh_mail_on() or not msg or not msg.msgid:
            return
        try:
            now = time.time()
            self._rmesh_store.seen_add(msg.msgid, now)
            wants = self._rmesh_header(text, "x-mesh-ack") == "1"
            if not wants or (msg.subject or "").startswith(self.ACK_PREFIX):
                return
            target = (msg.to_call or "").upper().split("-")[0]
            if msg.direction == "in" and target in self._rmesh_own_bases():
                self._rmesh_send_receipt(msg)
            elif msg.direction == "out":
                self._rmesh_store.ack_req_set(msg.msgid, msg.from_call, now)
        except Exception:
            self.log.exception("mesh routing: note incoming failed")

    def rmesh_smtp_pre(self, sender: str, rcpt: str, subject: str, msgid: str) -> str:
        """SMTP-Annahme: "receipt" (Quittung verbraucht), "dup" (schon gesehen) oder ""."""
        if not self._rmesh_mail_on():
            return ""
        if self.rmesh_consume_receipt(sender, subject, msgid):
            return "receipt"
        if msgid and self.store.find_by_msgid(msgid) is None and self.rmesh_duplicate(msgid):
            return "dup"
        return ""

    def rmesh_smtp_done(self, msgid: str, ack: bool) -> None:
        """SMTP-Annahme erfolgreich: Register und Quittung wie bei GNOS/1 MAIL."""
        if not self._rmesh_mail_on() or not msgid:
            return
        msg = self.store.find_by_msgid(msgid)
        if msg is not None:
            self.rmesh_note_incoming("X-Mesh-Ack: 1\n\n" if ack else "", msg)

    def _rmesh_send_receipt(self, msg) -> None:
        """Empfangsbestaetigung als kleine Mail an den Absender."""
        self.store.queue_outgoing(
            self.cfg.local_call.upper(), msg.from_call,
            self.ACK_PREFIX + msg.msgid, "Delivery receipt (GNOS mesh routing).")
        threading.Thread(target=self._check_pending_mail, name="rmesh-ack",
                         daemon=True).start()

    def rmesh_receipt_state(self, msg) -> str:
        """Zustellstatus einer eigenen Mail fuer die Anzeige: "delivered" (Quittung
        vom Ziel da), "handed" (uebergeben, Quittung steht aus), "unconfirmed",
        "resend" oder "" (kein Mesh-Eintrag)."""
        try:
            if not self._rmesh_mail_on() or not getattr(msg, "msgid", ""):
                return ""
            rec = self._rmesh_store.delivery_get(msg.msgid)
            return rec["state"] if rec is not None else ""
        except Exception:
            return ""

    def rmesh_consume_receipt(self, from_call: str, subject: str, msgid: str) -> bool:
        """Eingehende Quittungsmail verbrauchen (kein Posteingang)."""
        if not self._rmesh_mail_on() or not (subject or "").startswith(self.ACK_PREFIX):
            return False
        try:
            orig = subject[len(self.ACK_PREFIX):].strip()
            rec = self._rmesh_store.delivery_get(orig)
            if rec is not None and rec["dest"].split("-")[0] == from_call.upper().split("-")[0]:
                self._rmesh_store.delivery_set(orig, rec["dest"], rec["via"],
                                               "delivered", time.time())
                self.mail_status(f"Mail to {rec['dest']} delivered (receipt from "
                                 f"{from_call}).", "ok")
            if msgid:
                self._rmesh_store.seen_add(msgid, time.time())
            return True
        except Exception:
            self.log.exception("mesh routing: receipt failed")
            return False

    def _rmesh_housekeeping(self) -> None:
        """Quittungen ueberwachen und alte Register-Eintraege loeschen."""
        if not self._rmesh_mail_on():
            return
        now = time.time()
        wait = self.cfg.getint(SECTION, "ack_timeout", 21600)
        resend_after = self.cfg.getint(SECTION, "resend_after", 1800)
        max_resends = self.cfg.getint(SECTION, "max_resends", 2)
        for rec in self._rmesh_store.deliveries(100):
            if (rec["state"] in ("handed", "resend")
                    and self._rmesh_same_base(rec.get("via", ""), rec.get("dest", ""))):
                # Altlast/frueherer Stand: direkte Zustellung an das Ziel wurde
                # faelschlich als "uebergeben" mit Quittungspflicht gespeichert.
                self._rmesh_store.delivery_set(rec["msgid"], rec["dest"], rec["via"],
                                               "delivered", now)
                continue
            if (rec["state"] == "handed" and rec["tries"] < max_resends
                    and now - rec["handed"] > resend_after
                    and self._rmesh_resend(rec, now)):
                continue
            if rec["state"] == "handed" and now - rec["handed"] > wait:
                self._rmesh_store.delivery_set(rec["msgid"], rec["dest"], rec["via"],
                                               "unconfirmed", now)
                self.mail_status(f"Mail to {rec['dest']}: no delivery receipt after "
                                 f"{int(wait / 60)} min.", "warn")
        self._rmesh_store.prune(now, self.SEEN_KEEP, self.SEEN_KEEP, 14 * 86400.0)

    def _rmesh_resend(self, rec: dict, now: float) -> bool:
        """Quittung blieb aus: Mail ueber einen anderen ersten Hop neu senden.

        Der erste Relay haelt die Mail als gesendet und wuerde dieselbe Kopie
        als Duplikat verschlucken; deshalb nur mit alternativem ersten Hop."""
        msg = self.store.find_by_msgid(rec["msgid"])
        if msg is None or msg.state != "sent":
            return False
        if self._rmesh_same_base(rec.get("via", ""), rec.get("dest", "")):
            return False
        routes = self._rmesh_routes_for(rec["dest"])
        # Direkte Route vorhanden: keine Neusendung ueber einen Umweg.
        if any(r.hops <= 1 for r in routes):
            return False
        alts = [r for r in routes
                if r.hops >= 2 and r.next_hop != rec["via"]]
        if not alts or not self.store.requeue(msg.id):
            return False
        self._rmesh_store.delivery_set(rec["msgid"], rec["dest"], rec["via"], "resend",
                                       now, tries=rec["tries"] + 1, restart=True)
        self.mail_status(f"Mail to {rec['dest']}: no receipt - sending again via "
                         f"{alts[0].next_hop}.", "warn")
        threading.Thread(target=self._check_pending_mail, name="rmesh-resend",
                         daemon=True).start()
        return True

    def _rmesh_queue(self) -> list:
        """Wartende Mails fuer die Seite Mesh-Routing."""
        out = []
        try:
            for msg in self.store.list_outbox(50):
                if msg.state not in ("queued", "deferred"):
                    continue
                hop = self.rmesh_next_hop(msg)
                if not hop:
                    continue
                out.append({"dest": msg.to_call, "state": f"#{msg.id} via {hop} ({msg.attempts}x)"})
            names = {"handed": "handed over", "delivered": "delivered",
                     "unconfirmed": "no receipt", "resend": "sending again"}
            for rec in self._rmesh_store.deliveries(20):
                out.append({"dest": rec["dest"], "state": f"{names.get(rec['state'], rec['state'])}"
                                                           f" via {rec['via'] or '-'}"})
        except Exception:
            self.log.exception("mesh routing: queue failed")
        return out

    # -- Anzeige und Suche ---------------------------------------------
    def rmesh_kick(self) -> dict:
        """Sofort: HELLO senden (hoechstens alle 30 s) und alle wartenden Mails neu
        nach der aktuellen Wegwahl pruefen (hebt auch die Funksperren auf)."""
        if not self._rmesh_on:
            return {"ok": False, "error": "disabled"}
        self.__dict__.pop("_rmesh_try_base", None)      # Versuchszaehler fuers Mesh neu
        mono = time.monotonic()
        sent = 0
        limited = mono - self.__dict__.get("_rmesh_kick_at", -1e9) < 30.0
        if not limited:
            self._rmesh_kick_at = mono
            self._rmesh_core.hello_reset()
            for pname, port in list(getattr(self, "ports", {}).items()):
                kind = self._rmesh_kind(port)
                if (not getattr(port, "running", False) or not self._rmesh_media_ok(kind)
                        or "ui" not in getattr(port, "caps", ())
                        or getattr(port, "tx_hold", False)):
                    continue
                if self._rmesh_send_hello(port, pname, kind):
                    sent += 1
                    self._rmesh_next[pname] = mono + self._rmesh_core.next_hello_delay(pname, kind)
            for msg in self._rmesh_core.pop_hello_logs():
                self.log.info(msg)
        mails = 0
        try:
            mails = len([m for m in self.store.list_outbox(limit=500)
                         if m.state in ("queued", "deferred")])
            if mails:
                self.cmd_kick(["all"])
        except Exception:
            self.log.exception("mesh routing: kick failed")
        return {"ok": True, "hello": sent, "limited": limited, "mails": mails}

    def rmesh_find(self, call: str) -> dict:
        """Routensuche nach einem Rufzeichen (Web, manuell)."""
        if not self._rmesh_on:
            return {"state": "error", "error": "disabled"}
        return self._rmesh_core.find(call, reason="manual")

    def rmesh_snapshot(self) -> dict:
        ports = []
        for pname, port in getattr(self, "ports", {}).items():
            kind = self._rmesh_kind(port)
            if kind:
                ports.append({"name": pname, "kind": kind,
                              "hello": self._rmesh_media_ok(kind)})
        if not self._rmesh_on:
            return {"enabled": False, "own_call": (self.cfg.local_call or "").upper(),
                    "ports": ports, "neighbors": [], "routes": [], "down_links": [],
                    "searches": [], "queue": [], "stats": {}}
        data = self._rmesh_core.snapshot(ports, True)
        data["queue"] = self._rmesh_queue()
        return data
