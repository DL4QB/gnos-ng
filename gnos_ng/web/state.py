"""Zustand des Kerns als JSON-taugliche Daten (nur lesend).

Alle Texte, die von aussen kommen (Rufzeichen, Mesh-Texte), gehen als
reine Daten an den Browser; der setzt sie nur als Text ein.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path

from .. import __version__
from . import update as webupdate


def port_kind(port) -> str:
    """KW oder UKW aus dem (wirksamen) Modem, sonst leer."""
    modem = (getattr(port, "effective_modem", "") or getattr(port, "modem", "") or "").lower()
    if modem == "mercury":
        return "KW"
    if modem == "hamnet":
        return "HAMNET"
    if modem in ("direwolf", "ax25", "kiss"):
        return "UKW"
    return ""


def connect_targets(app) -> dict:
    """Server wie beim Broadcast-Abgleich (Sync-Ziel bzw. Internet-Gateway);
    leer auf dem Server selbst und im Profil meshcom."""
    box = "" if app.simple_ui else app._bcsync_target()
    if not box:
        return {"connect_default": "", "connect_targets": []}
    base = box.split("-")[0]
    room, mailbox = f"{base}-11", f"{base}-10"
    return {"connect_default": room,
            "connect_targets": [{"kind": "convers", "call": room}, {"kind": "mailbox", "call": box}]}


def ports(app) -> list:
    out = []
    for name, port in list(app.ports.items()):
        try:
            active = port.active_links()
        except Exception:
            active = []
        out.append({
            "name": name,
            "kind": port_kind(port),
            "modem": port.modem_text(),
            "setting": (getattr(port, "modem", "") or "").lower(),
            "link_mode": getattr(port, "link_mode", ""),
            "links": len(active),
            "max_links": getattr(port, "max_links", 1),
            "peers": [getattr(l, "peer_call", "") or "?" for l in active],
            "connected": [getattr(l, "peer_call", "") or "?" for l in active
                          if getattr(l, "connected", False)],
            "busy": any(getattr(s, "busy", False) for s in getattr(port, "slots", [])),
            "dcd": port.dcd_status(),
            "running": bool(getattr(port, "running", False)),
        })
    # Konfigurierte, aber nicht aktive Ports zeigen (Schalter zum Wiedereinschalten).
    try:
        known = set(app.ports)
        for name in app.cfg.inactive_port_names():
            if name in known:
                continue
            pcfg = app.cfg.port_config(name)
            out.append({
                "name": name,
                "kind": port_kind(pcfg),
                "modem": pcfg.modem,
                "setting": (getattr(pcfg, "modem", "") or "").lower(),
                "link_mode": "",
                "links": 0,
                "max_links": getattr(pcfg, "max_links", 1),
                "peers": [],
                "connected": [],
                "busy": False,
                "dcd": "unknown",
                "running": False,
            })
    except Exception:
        # Zusatzanzeige darf die Statusabfrage nie stoeren
        pass
    return out


def mheard(app, limit: int = 10) -> list:
    kinds = {name: port_kind(p) for name, p in app.ports.items()}
    entries = sorted(app.mheard.snapshot(), key=lambda e: e.last_heard, reverse=True)
    return [{"call": e.station, "port": e.port, "kind": kinds.get(e.port, ""),
             "via": e.via, "version": e.version, "last": e.last_heard}
            for e in entries[:limit]]


def meshcom(app) -> dict:
    cfg = app.cfg
    gw = getattr(app, "meshcom", None)
    enabled = cfg.getbool("meshcom", "enabled", False)
    return {
        "enabled": enabled,
        "active": gw is not None,
        "live": bool(not app.simple_ui or enabled),
        "readonly": not app.mesh_node_active(),
        "sync_server": app._meshsync_target() or "",
        "node_call": (getattr(gw, "node_call", "") or cfg.get("meshcom", "node_call", "")
                      or "").upper(),
        "node_ip": getattr(gw, "node_ip", "") or cfg.get("meshcom", "node_ip", "") or "",
        "mesh_call": cfg.mesh_call,
    }


def mail(app) -> dict:
    store = app.store
    return {
        "unread": store.count_unread(),
        "pending": store.count_pending(),
        "next_attempt": store.next_attempt(),
    }


def dialogs(app) -> dict:
    dm = getattr(app, "pending_dm", None)
    inv = getattr(app, "pending_invite", None)
    return {
        "dm": {"call": dm.get("call", ""), "count": dm.get("count", 1)} if dm else None,
        "invite": {"channel": getattr(inv, "channel", ""), "nick": getattr(inv, "nick", ""),
                   "direction": getattr(inv, "direction", "")} if inv else None,
    }


def unread(app) -> dict:
    """Ungelesenes je Bereich (Zaehler im Menue)."""
    out = {"radio": 0, "mesh": 0,
           "broadcast": 0 if app.simple_ui else app.windows[2].unread}
    for win in list(app.windows):
        kind = app.web_window_kind(win)
        if kind == "radio":
            out["radio"] += win.unread
        elif kind.startswith("mesh"):
            out["mesh"] += win.unread
    return out


def chat_dialog(app) -> dict:
    """Offener Mail-/Postfach-Dialog an der Konsole (sperrt neue Dialoge)."""
    win = app._dialog_window
    if app._ui_mode in ("compose", "bbs") and win is not None:
        return {"mode": app._ui_mode, "window": win.index, "title": win.display_title}
    return {}


def summary(app, port_list: list) -> str:
    """Kurzer Zustand fuer die Kopfzeile (deutsch, die Oberflaeche ist deutsch)."""
    connected = [c for p in port_list for c in p["connected"]]
    if connected:
        return "verbunden mit " + ", ".join(connected)
    if any(p["links"] for p in port_list):
        return "Verbindungsaufbau"
    if not app.running:
        return "angehalten"
    return "bereit"


def _runs_as_gnos_service() -> bool:
    """True, wenn gnos unter systemd laeuft und die Unit ``gnos`` im Namen
    traegt (Vorbild ``gnos_ng/updater/apply.capture_context``)."""
    if os.name == "nt":
        return False
    if os.environ.get("GNOS_SERVICE") == "1":
        return True
    try:
        cgroup = Path("/proc/self/cgroup").read_text()
    except OSError:
        return False
    m = re.search(r"/([\w@.-]+\.service)\s*$", cgroup, re.MULTILINE)
    if not m:
        return False
    unit = m.group(1)
    if re.match(r"^user@\d+\.service$", unit):
        return False
    return "gnos" in unit


def can_quit(app) -> bool:
    """Knopf "gnos beenden" in der Weboberflaeche anzeigen.

    Immer sichtbar, auch wenn gnos als systemd-Dienst laeuft; der Dienst-Hinweis
    kommt dann beim Klick ueber ``quit_blocked_by_service``/``/api/quit``."""
    return True


def quit_blocked_by_service() -> bool:
    """True, wenn gnos als systemd-Dienst laeuft und /api/quit ablehnen muss."""
    return _runs_as_gnos_service()


def _radio_trial(app):
    """Probebetrieb eines Funkgeraets (Balken auf jeder Seite)."""
    try:
        from . import radios as webradios
        return webradios.trial_summary(app)
    except Exception:
        return None


def _radio_mismatch(app):
    """Funkgeraet weicht ab (Hintergrundpruefung); nur bei echtem Konflikt."""
    check = getattr(app, "_radio_check", None)
    if not check or check.get("unknown") or check.get("ok"):
        return None
    out = {"expected": check.get("expected", ""),
           "found": check.get("found", []),
           "profile_id": "", "profile_name": ""}
    # Gibt es fuer ein gefundenes Geraet schon ein Profil? Dann kann die
    # Oberflaeche gleich das Umschalten anbieten (gnos schaltet nie selbst).
    try:
        from .. import radios as radiomod
        data = radiomod._load(app.cfg) or {}
        models = [str(m) for m in (check.get("found_models") or []) if m]
        for p in data.get("profiles", []):
            if p.get("id") == data.get("active"):
                continue
            ident = (p.get("ident") or {})
            if str(ident.get("model") or "") in models:
                out["profile_id"] = p.get("id", "")
                out["profile_name"] = p.get("name", "")
                break
    except Exception:
        pass
    return out


def status(app, sessions: int = 0) -> dict:
    cfg = app.cfg
    plist = ports(app)
    return {
        "version": __version__,
        "station": cfg.local_call,
        "mesh_call": cfg.mesh_call if cfg.getbool("meshcom", "enabled", False) else "",
        "profile": "meshcom" if app.simple_ui else "advanced",
        "summary": summary(app, plist),
        "ports": plist if not app.simple_ui else [],
        "meshcom": meshcom(app),
        "mail": mail(app),
        "dialogs": dialogs(app),
        "mheard": mheard(app) if not app.simple_ui else [],
        # Vorbelegung "Verbinden": Convers-Raum (-11) des Servers, dazu die
        # Mailbox (-10) als Schnellwahl
        **connect_targets(app),
        "bbs": (cfg.bbs_call if (cfg.bbs_enabled or app._bbs_sync_target())
                and not app.simple_ui else ""),
        "room": cfg.room_call if cfg.room_enabled and not app.simple_ui else "",
        "transfers": _transfers(app),
        "unread": unread(app),
        "chat_dialog": chat_dialog(app),
        "internet_mail": internet_available(app),
        "mail_monitor": mail_monitor_enabled(app),
        "mail_review": mail_review_enabled(app),
        "bbs_admin": bbs_admin_enabled(app),
        "ukw_admin": ukw_admin_enabled(app),
        "images": (app.image_store.counts() if getattr(app, "image_store", None)
                   else {"count": 0, "unread": 0, "urgent": 0}),
        "hamnet_watch": hamnet_watch(app),
        "aprs": aprs_summary(app),
        "update": webupdate.status_summary(app),
        "can_quit": can_quit(app),
        "radio_trial": _radio_trial(app),
        "radio_mismatch": _radio_mismatch(app),
        "time": time.time(),
    }


def aprs_summary(app) -> dict:
    from . import aprs as webaprs
    return webaprs.status_summary(app)


def hamnet_watch(app) -> dict:
    watch = getattr(app, "_hamnet_watch", None)
    if watch is None or not watch.enabled:
        return {"enabled": False, "available": False, "since": None, "target": ""}
    return watch.status_dict()


def mail_monitor_enabled(app) -> bool:
    from .mailviews import mail_monitor_enabled as _enabled
    return _enabled(app)


def mail_review_enabled(app) -> bool:
    from .mailviews import mail_review_enabled as _enabled
    return _enabled(app)


def bbs_admin_enabled(app) -> bool:
    return bool(app.cfg.getbool("web", "bbs_admin", False))


def ukw_admin_enabled(app) -> bool:
    return bool(getattr(app, "_ukw_controller_authorized", lambda: False)())


def internet_available(app) -> bool:
    return bool(getattr(app, "mailgw", None)
                or (app.cfg.get("smtp", "internet_gateway", "") or "").strip())


def _transfers(app) -> list:
    from .pages import transfers
    return transfers(app) if not app.simple_ui else []


def monitor_item(entry: dict) -> dict:
    return {
        "seq": entry.get("seq", 0),
        "ts": entry.get("ts", 0.0),
        "dir": entry.get("dir", ""),
        "type": entry.get("type", ""),
        "text": entry.get("text", ""),
        "peer": entry.get("peer", ""),
        "fake": bool(entry.get("fake", False)),
    }


# -- Postfach -------------------------------------------------------------------
FOLDERS = ("inbox", "sent", "queue", "blocked")


def mail_item(m, body: bool = False, app=None) -> dict:
    data = {
        "id": m.id, "from": m.from_call, "to": m.to_call, "subject": m.subject,
        "created": m.created, "state": m.state, "direction": m.direction,
        "unread": m.is_unread, "attempts": m.attempts, "next_attempt": m.next_attempt,
        "last_attempt": m.last_attempt, "last_error": m.last_error, "via": m.via,
    }
    if app is not None and m.direction == "out" and m.state == "sent":
        # Quittung vom Ziel (Mesh-Routing): "delivered", "handed", "resend", ...
        data["receipt"] = app.rmesh_receipt_state(m)
    if body:
        data.update(body=m.body, path=m.path, read_at=m.read_at, msgid=m.msgid,
                    mesh_notices=m.mesh_notices, mesh_first=m.mesh_first,
                    mesh_last=m.mesh_last)
        from ..mail_attachment import unpack
        data["body"], attachment = unpack(m.body)
        if attachment is not None:
            data["attachment"] = {"name": attachment["name"], "size": attachment["size"]}
    return data


def mail_folder(app, folder: str, limit: int = 200) -> list:
    store = app.store
    if folder == "inbox":
        msgs = store.list_inbox(limit)
    else:
        out = store.list_outbox(500)
        if folder == "queue":
            msgs = [m for m in out if m.state in ("queued", "deferred")]
        elif folder == "blocked":
            msgs = [m for m in out if m.state == "failed"]
        else:
            msgs = [m for m in out if m.state == "sent"]
        msgs = msgs[:limit]
    return [mail_item(m, app=app) for m in msgs]


def mail_counts(app) -> dict:
    out = app.store.list_outbox(500)
    return {
        "inbox": app.store.count_unread(),
        "queue": sum(1 for m in out if m.state in ("queued", "deferred")),
        "blocked": sum(1 for m in out if m.state == "failed"),
    }


def search(app, query: str, limit: int = 20) -> dict:
    """Stationen (gehoert, Mail-Partner) und Mails zu einem Suchtext."""
    q = (query or "").strip().casefold()
    if len(q) < 2:
        return {"stations": [], "mails": []}
    stations: dict[str, dict] = {}
    if not app.simple_ui:
        for e in app.mheard.snapshot():
            if q in e.station.casefold():
                stations.setdefault(e.station, {"call": e.station, "port": e.port,
                                                "last": e.last_heard, "source": "mheard"})
    mails = []
    msgs = app.store.list_inbox(300) + app.store.list_outbox(300)
    for m in sorted(msgs, key=lambda m: m.created, reverse=True):
        partner = m.from_call if m.direction == "in" else m.to_call
        if q in partner.casefold() and partner not in stations:
            stations[partner] = {"call": partner, "port": "", "last": m.created,
                                 "source": "mail"}
        if len(mails) < limit and (q in m.subject.casefold() or q in partner.casefold()
                                   or q in m.body.casefold()):
            mails.append(mail_item(m, app=app))
    found = sorted(stations.values(), key=lambda s: s["last"], reverse=True)[:limit]
    return {"stations": found, "mails": mails}
