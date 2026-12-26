"""1:1-Verbindungen weiterreichen; Rundrufe wiederholt nur die Zentrale.

``[ax25] digipeat = yes`` (seit 0.47.29 standardmaessig an) reicht
1:1-Verbindungen mit Digipeater-Pfad (``c DL1ABC via DL1UDO``) weiter, wenn
das eigene Rufzeichen der naechste noch nicht wiederholte Eintrag im Pfad ist.
Gehoerte Rundrufe werden dagegen nur von der Zentrale (``[meshcom]
hub_mode = yes``) wiederholt; alle anderen Stationen lassen Rundrufe liegen
und reichen nur Verbindungen weiter.

Wiederholt wird wie bei einem AX.25-Digipeater: derselbe Rahmen mit dem
eigenen Rufzeichen und gesetztem H-Bit im Pfad.  Absender und Text bleiben
unveraendert, der Pfad ist zugleich die Kennung der Wiederholung.  Bereits
wiederholte Rundrufe (mit Pfad) werden nie erneut wiederholt; mehrere
Digipeater koennen sich daher nicht gegenseitig aufschaukeln.  Nur AX.25
(UKW), nie Mercury und nie HAMNET.

HAMNET-Bruecke (Betreiber 05.12.2026): Die Station mit HAMNET-Server
(``modem = hamnet-server``) reicht Broadcasts einmal zwischen HAMNET und
ihren AX.25-Funkports weiter (gehoerte und eigene), im selben Format wie der
Digipeater (eigenes Rufzeichen mit H-Bit im Pfad).  Rahmen mit Pfad werden
nie weitergereicht; dadurch keine Schleifen.

Kurzwelle (Betreiber 10.12.2026): Gehoerte fremde Rundrufe gehen zusaetzlich
von Kurzwelle (Mercury) nach UKW und HAMNET und von dort nach Kurzwelle.
Waehrend einer Kurzwellen-Verbindung wird dorthin nichts gesendet.
Selbst geschriebene Rundrufe gehen auch auf Kurzwelle (dort ggf. gekuerzt),
Zeitansage und Spruch nicht.

Verbindungs-Digipeater (Betreiber 05.12.2026, mit ``[ax25] digipeat``):
Rahmen mit Digipeater-Pfad (``c DL3MC DL4QB-2``), in dem das eigene
Rufzeichen der naechste noch nicht wiederholte Eintrag ist, gehen mit
gesetztem H-Bit wieder hinaus (AX.25 2.2).  Ueber die Frequenz hinaus reicht
die zentrale Station sie zwischen UKW und HAMNET weiter: dorthin, wo das
naechste Ziel (weiterer Digipeater bzw. Zielstation) erreichbar ist -
HAMNET-Verbindung zuerst, sonst MHeard, sonst dieselbe Frequenz.  Auf HAMNET
selbst wird nicht wiederholt (das verteilt der Server schon an alle).
"""

from __future__ import annotations

import random
import threading
import time
from typing import Optional

from . import ax25, bccheck

PREFIX = b"GNOS/1 BROADCAST "
BCDEL_PREFIX = b"GNOS/1 BCDEL "
REPEAT_WINDOW = 600.0       # s: so lange gehoeren Original und Wiederholung zusammen
RESEND_GUARD = 30.0         # s: denselben Rahmen nicht noch einmal wiederholen
MAX_INFO = 256
CHANNEL_WAIT = 60.0         # s auf freien Kanal, danach verfaellt die Wiederholung
PATH_WAIT = 10.0            # s: Verbindungsrahmen; laenger lohnt nicht (T1 der Gegenstelle)
PATH_DUP = 2.0              # s: derselbe Rahmen ueber zwei Wege nur einmal
HF_MAX_FRAME = 123          # Byte: mehr passt nicht in einen Mercury-Rundrufrahmen


def repeated_by(frame) -> str:
    """Rufzeichen des letzten Digipeaters, der den Rahmen gesendet hat."""
    done = [d for d in frame.digis if d.c_bit]
    return str(done[-1]) if done else ""


def _is_broadcast_like(info: bytes) -> bool:
    """Rundruf oder Widerruf (beide gehen als UI-Rahmen an BEACON)."""
    return info.startswith(PREFIX) or info.startswith(BCDEL_PREFIX)


class BroadcastFilter:
    """Zeigt jeden Broadcast einmal, auch wenn er mehrfach gehoert wird.

    Gezaehlt wird je Weg (direkt, ueber Digipeater X, je Port).  Neu ist eine
    Nachricht nur, wenn ein Weg sie oefter geliefert hat als schon gezeigt;
    so bleibt ein absichtlich zweimal gesendeter gleicher Text sichtbar.
    """

    def __init__(self) -> None:
        self._seen: dict[bytes, list] = {}      # Text -> [zuletzt, gezeigt, {Weg: n}]
        self._lock = threading.Lock()

    def is_new(self, info: bytes, way: tuple, now: Optional[float] = None) -> bool:
        """True = diesen Text anzeigen.

        Gezaehlt wird je Weg (Port, Digipeater).  Angezeigt wird ein Text nur,
        wenn ein Weg ihn oefter geliefert hat als jeder andere Weg zuvor:
        Kopien ueber weitere Wege/Medien (Bruecke, Digipeater) erscheinen
        nicht doppelt; ein absichtlich erneut auf demselben Weg gesendeter
        gleicher Text dagegen schon (0.47.71)."""
        now = time.time() if now is None else now
        with self._lock:
            for key in [k for k, v in self._seen.items() if now - v[0] > REPEAT_WINDOW]:
                del self._seen[key]
            entry = self._seen.setdefault(bytes(info), [now, 0, {}])
            entry[0] = now
            counts = entry[2]
            prev_max = max(counts.values(), default=0)
            counts[way] = counts.get(way, 0) + 1
            if counts[way] > prev_max:
                entry[1] += 1
                return True
            return False


class DigipeatMixin:
    """Digipeater-Teil von ``GnosApp``."""

    def _init_digipeat(self) -> None:
        self.broadcast_filter = BroadcastFilter()
        self._digipeated: dict[bytes, float] = {}
        self._digipeat_lock = threading.Lock()
        self._bridged: dict[bytes, float] = {}
        self._path_seen: dict[bytes, float] = {}

    @staticmethod
    def _is_hamnet(port) -> bool:
        return getattr(port, "effective_modem", "") == "hamnet"

    def _is_hf(self, port) -> bool:
        """Mercury-Port (Kurzwelle) mit eigenem Broadcast-Kanal."""
        return (getattr(port, "link_mode", "") == "mercury"
                and self._has_cap("broadcast", port))

    def _bridge_targets(self, port, foreign: bool = False) -> list:
        """Ports, auf die ein Broadcast von ``port`` weitergereicht wird.

        Seit 0.47.71 bruecken alle Stationen mit ``[meshcom] hub_mode = yes``
        (nicht nur der HAMNET-Server): zwischen allen AX.25-Ports, also UKW
        und HAMNET (Client- und Server-Kanal, auch als Kaskade).
        ``foreign``: gehoerter Rundruf einer anderen Station; nur der geht
        auch auf Kurzwelle (eigene und Zeitansagen nicht)."""
        ports = [p for p in getattr(self, "ports", {}).values()
                 if getattr(p, "running", False)]
        if not (self.hub_mode()
                or any(getattr(getattr(p, "cfg", None), "modem", "") == "hamnet-server"
                       for p in ports)):
            return []           # nur Zentrale (HAMNET-Server) oder hub_mode-Knoten bruecken
        ax = [p for p in ports if p is not port
              and getattr(p, "link_mode", "") == "ax25"
              and not self._has_cap("vara", p)]
        hf = [p for p in ports if p is not port and self._is_hf(p)] if foreign else []
        if self._is_hf(port):
            return ax if foreign else []
        return ax + hf

    def _bridge_broadcast(self, frame, port, foreign: bool = False) -> None:
        """Broadcast einmal zwischen den AX.25-Ports (UKW/HAMNET) weiterreichen.

        Eigenes Rufzeichen mit H-Bit an den vorhandenen Pfad anhaengen (bis
        MAX_DIGIS); ein bereits von uns gebrueckter oder voller Pfad wird
        nicht weitergegeben (Schleifenschutz)."""
        if (not _is_broadcast_like(frame.info)
                or len(frame.info) > MAX_INFO or port is None):
            return
        from .link import MAX_DIGIS
        me = ax25.parse_call(self.cfg.local_call)
        if any(d.call == me.call and d.ssid == me.ssid for d in frame.digis):
            return                      # schon durch uns gelaufen
        if len(frame.digis) >= MAX_DIGIS:
            return                      # Pfad voll
        targets = self._bridge_targets(port, foreign)
        if not targets:
            return
        now = time.time()
        with self._digipeat_lock:
            for key in [k for k, t in self._bridged.items() if now - t > RESEND_GUARD]:
                del self._bridged[key]
            if frame.info in self._bridged:
                return
            self._bridged[frame.info] = now
        for target in targets:
            threading.Thread(target=self._bridge_send, args=(frame, target),
                             name="bc-bridge", daemon=True).start()

    def _own_broadcast_to_hf(self, msg: str, prio: bool, port) -> None:
        """Selbst geschriebenen Rundruf der zentralen Station auch auf Kurzwelle."""
        ports = [p for p in getattr(self, "ports", {}).values()
                 if getattr(p, "running", False)]
        if not any(p.cfg.modem == "hamnet-server" for p in ports):
            return
        for target in ports:
            if target is not port and self._is_hf(target):
                frame = self._hf_broadcast_frame(msg, prio)
                threading.Thread(target=self._own_hf_send, args=(frame, target),
                                 name="bc-own-hf", daemon=True).start()

    def _hf_broadcast_frame(self, msg: str, prio: bool) -> bytes:
        """Rahmen fuer Kurzwelle; zu langen Text kuerzen (mit ``...``)."""
        call = self.cfg.local_call
        text, cut = msg, len(msg)
        while True:
            wire = bccheck.sign(call, f"[PRIO] {text}" if prio else text)
            data = ax25.ui(ax25.parse_call(call), ax25.parse_call("BEACON"),
                           f"GNOS/1 BROADCAST {call} {wire}".encode()
                           ).to_bytes(legacy=True)
            if len(data) <= HF_MAX_FRAME or cut <= 0:
                return data
            cut -= 1
            text = msg[:cut].rstrip() + "..."

    def _own_hf_send(self, data: bytes, target) -> None:
        if not target.wait_free_channel(CHANNEL_WAIT) or self._stop.is_set():
            self.log.info("broadcast to %s dropped, channel busy", target.name)
            return
        if self._link_connected(target):
            self.log.info("broadcast to %s dropped, connection active", target.name)
            return
        transport = getattr(target, "beacon_kiss", None)
        if transport is not None and transport.is_connected() and transport.send_ax25(data):
            self.log.info("broadcast also sent on %s", target.name)

    def _bridge_send(self, frame, target) -> None:
        if not self._is_hamnet(target):
            # Funk: wie der Digipeater auf freien Kanal warten
            if self._stop.wait(random.uniform(0.5, 1.5)):
                return
            if not target.wait_free_channel(CHANNEL_WAIT) or self._stop.is_set():
                self.log.info("bridge: broadcast of %s to %s dropped, channel busy",
                              frame.src, target.name)
                return
        me = ax25.parse_call(self.cfg.local_call)
        me.c_bit = True
        digis = [ax25.Address(d.call, d.ssid, c_bit=d.c_bit) for d in frame.digis]
        digis.append(me)
        out = ax25.Frame(dst=frame.dst, src=frame.src, control=frame.control,
                         pid=frame.pid, info=frame.info, digis=digis)
        hf = self._is_hf(target)
        if hf and self._link_connected(target):
            self.log.info("bridge: broadcast of %s to %s dropped, connection active",
                          frame.src, target.name)
            return
        # Mercury hat fuer Rundrufe einen eigenen Kanal und die alte Adressform
        transport = getattr(target, "beacon_kiss" if hf else "transport", None)
        if transport is None or not transport.is_connected():
            return
        if transport.send_ax25(out.to_bytes(legacy=hf)):
            self.log.info("bridge: broadcast of %s -> %s", frame.src, target.name)
            # Die Bruecken-Aussendung wie beim Digipeater im Monitor zeigen.
            log_monitor = getattr(self, "_log_monitor", None)
            if callable(log_monitor):
                try:
                    with self.port_context(target):
                        log_monitor("TX", out)
                except Exception:
                    try:
                        log_monitor("TX", out)
                    except Exception:
                        pass

    def _broadcast_heard(self, frame) -> bool:
        """Eingang eines Broadcasts; True = im Fenster anzeigen."""
        digi = repeated_by(frame)
        own = ax25.parse_call(self.cfg.local_call)
        if frame.src == own:
            # Eigener Broadcast kommt zurueck: nur das Haekchen setzen.
            if digi:
                self._mark_broadcast_repeated(frame.info)
            return False
        port = self._ctx_port()
        new = self.broadcast_filter.is_new(frame.info, (port.name, digi))
        self._bridge_broadcast(frame, port, foreign=True)
        if self._may_digipeat(frame, port):
            threading.Thread(target=self._digipeat, args=(frame, port),
                             name="digipeat", daemon=True).start()
        return new

    def _mark_broadcast_repeated(self, info: bytes) -> None:
        limit = time.time() - REPEAT_WINDOW
        for entry in reversed(list(self.broadcasts)):
            if entry["ts"] < limit:
                return
            wire = entry.get("wire") or entry["text"]     # mit Pruefziffer (ab 0.42.4)
            sent = PREFIX + f"{entry['call']} {wire}".encode()
            if entry["dir"] == "TX" and sent == info and not entry.get("rep"):
                entry["rep"] = True
                self._rebuild_broadcasts()
                self._save_broadcasts()
                return

    def _may_digipeat(self, frame, port) -> bool:
        if not self.cfg.getbool("ax25", "digipeat", False):
            return False
        # Rundrufe wiederholt nur die Zentrale (hub_mode), nicht jede Station.
        if (frame.digis or not _is_broadcast_like(frame.info)
                or len(frame.info) > MAX_INFO or self._has_cap("vara", port)
                or self._is_hamnet(port) or not self.hub_mode()):
            return False
        now = time.time()
        with self._digipeat_lock:
            for key in [k for k, t in self._digipeated.items() if now - t > RESEND_GUARD]:
                del self._digipeated[key]
            if frame.info in self._digipeated:
                return False
            self._digipeated[frame.info] = now
        return True

    def _digipeat(self, frame, port) -> None:
        # Der Absender braucht einen Moment, bis er wieder hoert.
        if self._stop.wait(random.uniform(0.5, 1.5)):
            return
        if not port.wait_free_channel(CHANNEL_WAIT) or self._stop.is_set():
            self.log.info("digipeat: %s dropped, channel busy", frame.src)
            return
        with self.port_context(port):
            # Inzwischen abgeschaltet oder Port auf Mercury umgestellt?
            if (self._has_cap("vara", port) or not self.kiss
                    or not self.cfg.getbool("ax25", "digipeat", False)):
                return
            me = ax25.parse_call(self.cfg.local_call)
            me.c_bit = True                 # H-Bit: schon wiederholt
            out = ax25.Frame(dst=frame.dst, src=frame.src, control=frame.control,
                             pid=frame.pid, info=frame.info, digis=[me])
            if self.kiss.send_ax25(out.to_bytes()):
                self._log_monitor("TX", out)
                self.log.info("digipeat: broadcast from %s repeated on %s",
                              frame.src, port.name)

    # -- Verbindungs-Digipeater (Pfad im Adressfeld) -------------------------
    def _digipeat_path(self, frame, port) -> bool:
        """Rahmen mit Pfad wiederholen, wenn wir der naechste Digipeater sind.
        True = wird wiederholt."""
        if port is None or not self.cfg.getbool("ax25", "digipeat", False):
            return False
        if not self.hub_mode():
            # Ohne Zentrale keine Rundruf-UI-Rahmen weiterreichen; 1:1-Rahmen
            # (auch UI an ein Rufzeichen) und Verbindungsrahmen bleiben.
            if frame.type == "UI" and (frame.dst.call in ("BEACON", "MESH")
                                       or _is_broadcast_like(frame.info)):
                return False
        pending = [i for i, d in enumerate(frame.digis) if not d.c_bit]
        if not pending:
            return False
        idx = pending[0]
        try:
            me = ax25.parse_call(self.cfg.local_call)
        except ValueError:
            return False
        if frame.digis[idx] != me or self._has_cap("vara", port):
            return False
        digis = [ax25.Address(d.call, d.ssid, c_bit=d.c_bit) for d in frame.digis]
        digis[idx].c_bit = True                 # H-Bit: von uns wiederholt
        out = ax25.Frame(dst=frame.dst, src=frame.src, control=frame.control,
                         pid=frame.pid, info=frame.info, digis=digis)
        nxt = digis[idx + 1] if idx + 1 < len(digis) else frame.dst
        target = self._path_out_port(nxt, port)
        if target is None:
            return False
        raw = out.to_bytes()
        now = time.time()
        with self._digipeat_lock:
            for key in [k for k, t in self._path_seen.items() if now - t > PATH_DUP]:
                del self._path_seen[key]
            if raw in self._path_seen:
                return False
            self._path_seen[raw] = now
        threading.Thread(target=self._path_send, args=(out, raw, port, target),
                         name="digi-path", daemon=True).start()
        return True

    def _hamnet_channel_has(self, port, base: str) -> bool:
        """Ist ``base`` im HAMNET-Client-Kanal bekannt (Nachbar oder MHeard)?"""
        want = (base or "").upper().split("-")[0]
        if not want:
            return False
        core = getattr(self, "_rmesh_core", None)
        if core is not None:
            try:
                pname = getattr(port, "name", "") or ""
                for nb in core.neighbors.neighbors():
                    if (str(getattr(nb, "medium", "")).split(":")[0] == "HAMNET"
                            and nb.call.upper().split("-")[0] == want
                            and (not pname or not getattr(nb, "port", "")
                                 or getattr(nb, "port", "") == pname)):
                        return True
            except Exception:
                pass
        name = getattr(port, "name", "").lower()
        try:
            get_exact = getattr(self.mheard, "get_exact", None)
            entry = get_exact(want) if callable(get_exact) else None
        except Exception:
            entry = None
        return bool(entry and (getattr(entry, "port", "") or "").lower() == name)

    def _is_hamnet_server_port(self, port) -> bool:
        return (self._is_hamnet(port)
                and getattr(getattr(port, "cfg", None), "modem", "") == "hamnet-server")

    def _path_out_port(self, nxt, port):
        """Port fuer den naechsten Abschnitt; None = nicht weiterreichen."""
        ports = [p for p in getattr(self, "ports", {}).values()
                 if getattr(p, "running", False) and getattr(p, "link_mode", "") == "ax25"
                 and not self._has_cap("vara", p)]
        from .hamnet import reachable_bases
        base = nxt.call.upper()
        target = next((p for p in ports if self._is_hamnet(p) and base in reachable_bases(p)), None)
        if target is None:
            # Direkter Mesh-Nachbar (auch ueber Medien hinweg): verlaesslicher
            # als MHeard, weil gespiegelte UKW-Rahmen auf HAMNET keine
            # rmesh-Nachbarn erzeugen und die Tabelle nicht auf 20 Eintraege
            # begrenzt ist.
            rm_fn = getattr(self, "rmesh_direct_ports", None)
            rm_ports = []
            if callable(rm_fn):
                try:
                    rm_ports = [str(n).lower() for n in rm_fn(str(nxt))]
                except Exception:
                    rm_ports = []
            for name in rm_ports:
                candidate = next((p for p in ports if p.name.lower() == name), None)
                if candidate is None:
                    continue
                if candidate is port and self._is_hamnet(port):
                    continue
                target = candidate
                break
        if target is None:
            # 0.47.71: Der HAMNET-Client-Kanal ist ein gemeinsamer Kanal wie
            # Funk.  Ein dort bekannter Nachbar (auch ohne bidir, z. B. Handy-
            # App) ist ueber den HAMNET-Client-Port erreichbar (Rueckweg-UA
            # an einen HAMNET-Client).  Der Server-Port verteilt selbst.
            for p in ports:
                if (self._is_hamnet(p)
                        and getattr(getattr(p, "cfg", None), "modem", "") == "hamnet"
                        and self._hamnet_channel_has(p, base)):
                    target = p
                    break
        if target is None:
            get_exact = getattr(self.mheard, "get_exact", None)
            entry = get_exact(str(nxt)) if callable(get_exact) else self.mheard.get(str(nxt))
            name = (getattr(entry, "port", "") or "").lower() if entry else ""
            target = next((p for p in ports if p.name.lower() == name
                           and not self._is_hamnet_server_port(p)), None)
        if target is None:
            target = port if port in ports else None
        if target is None or (target is port and self._is_hamnet(port)):
            return None                         # HAMNET verteilt der Server selbst
        return target

    def _path_send(self, out, raw: bytes, src_port, target) -> None:
        if not self._is_hamnet(target):
            if not target.wait_free_channel(PATH_WAIT) or self._stop.is_set():
                self.log.info("digipeat: %s>%s dropped, channel busy on %s",
                              out.src, out.dst, target.name)
                return
        transport = getattr(target, "transport", None)
        if transport is None or not transport.is_connected():
            return
        if not transport.send_ax25(raw):
            return
        with self.port_context(target):
            self._log_monitor("TX", out)
        way = (src_port.name if target is src_port
               else f"{src_port.name} -> {target.name}")
        if out.type in ("SABM", "DISC", "UA", "DM"):
            self.log.info("digipeat: %s %s>%s via %s", out.type, out.src, out.dst, way)
        elif hasattr(self.log, "debug"):
            self.log.debug("digipeat: %s %s>%s via %s", out.type, out.src, out.dst, way)

    def cmd_digipeat(self, args: list[str]) -> None:
        arg = args[0].lower() if args else ""
        if arg in ("on", "off"):
            self.cfg.set("ax25", "digipeat", "yes" if arg == "on" else "no")
            try:
                self.cfg.save()
            except OSError as exc:
                self.system(f"Could not save the configuration: {exc}", "warn")
        elif arg:
            self.system("Usage: digipeat on|off", "warn")
            return
        if self.cfg.getbool("ax25", "digipeat", False):
            msg = (f"Digipeat on - relays 1:1 connections via this station "
                   f"(c CALL via {self.cfg.local_call}).")
            if self.hub_mode():
                msg += " Broadcasts heard on VHF/UHF are repeated once."
            else:
                msg += " Broadcasts are not repeated."
            self.system(msg)
        else:
            self.system("Digipeat off.")
