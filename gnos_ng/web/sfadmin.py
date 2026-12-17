"""Web-API-Helfer fuer die S&F-Admin-Oberflaeche (Store and Forward).

Reine Funktionen ohne HTTP-Bezug: ``app`` ist die laufende gnos-Instanz,
von der Konfiguration, Mailbox, Benutzer und Forward-Scheduler abgefragt
bzw. gesteuert werden.  Alle Zugriffe sind defensiv (``getattr``), damit
die Funktionen auch mit Teil-Stubs getestet werden koennen.

Code-Kommentare deutsch ohne Umlaute; Programmmeldungen/Logs englisch.
"""

from __future__ import annotations

import configparser
import os
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from ..mailbox_box.fbbfwd import load_fwd_config, next_fwd_ts
from ..mailbox_box.store import base_call

DAYS = 14


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_ini(path) -> str:
    p = Path(path)
    if not p.is_file():
        return ""
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return ""


def _fwd_log_obj(app):
    """``app.fwd_log()``, falls vorhanden, sonst None."""
    factory = getattr(app, "fwd_log", None)
    if callable(factory):
        try:
            return factory()
        except Exception:
            return None
    return None


def _scheduler_next_run(app, call: str, default: float) -> float:
    """Naechster Lauf aus dem Scheduler, sonst aus dem Zeitplan berechnet."""
    sched = getattr(app, "_fwd_scheduler", None)
    nxt = getattr(sched, "_next", None) if sched is not None else None
    if isinstance(nxt, dict):
        key = (call or "").strip()
        if key and key in nxt:
            return float(nxt[key])
        base = base_call(key)
        for k, v in nxt.items():
            if base_call(k) == base:
                return float(v)
    return float(default)


def _telnet_status(app) -> dict:
    cfg = getattr(app, "cfg", None)
    port = 0
    host = "0.0.0.0"
    enabled = False
    if cfg is not None:
        get = getattr(cfg, "get", None)
        getint = getattr(cfg, "getint", None)
        if callable(getint):
            try:
                port = int(getint("bbs", "telnet_port", 0) or 0)
            except (TypeError, ValueError):
                port = 0
        elif callable(get):
            try:
                port = int(get("bbs", "telnet_port", "0") or 0)
            except (TypeError, ValueError):
                port = 0
        if callable(get):
            host = (get("bbs", "telnet_host", "0.0.0.0") or "0.0.0.0").strip() or "0.0.0.0"
        enabled = bool(getattr(cfg, "bbs_enabled", False)) and port > 0
    srv = getattr(app, "_bbs_telnet", None)
    listening = srv is not None
    clients = 0
    if srv is not None:
        counter = getattr(srv, "active_count", None)
        if callable(counter):
            try:
                clients = int(counter() or 0)
            except (TypeError, ValueError):
                clients = 0
    return {
        "enabled": bool(enabled),
        "listening": bool(listening),
        "host": host,
        "port": int(port),
        "clients": int(clients),
    }


def _find_partner_section(parser: configparser.ConfigParser, partner: str):
    """Abschnitt ``[partner:<x>]`` per Sektionsname oder ``call`` (ohne Gross/Klein)."""
    target = (partner or "").strip()
    if not target:
        return None
    for sec in parser.sections():
        if not sec.lower().startswith("partner:"):
            continue
        name = sec.split(":", 1)[1].strip()
        if name.lower() == target.lower():
            return sec
    for sec in parser.sections():
        if not sec.lower().startswith("partner:"):
            continue
        call = (parser.get(sec, "call", fallback="") or "").strip()
        if call.lower() == target.lower():
            return sec
    return None


def sf_overview(app) -> dict:
    """Uebersicht fuer die S&F-Admin-Oberflaeche."""
    now = time.time()
    stats = app.box_store().fwd_daily_stats(DAYS)

    log_obj = _fwd_log_obj(app)
    log_entries = log_obj.tail(100) if log_obj is not None else []
    errors = log_obj.daily_errors(DAYS) if log_obj is not None else {}

    days: list[dict] = []
    for i in range(DAYS):
        key = (date.today() - timedelta(days=i)).isoformat()
        st = stats.get(key, {"in": 0, "out": 0})
        days.append({
            "date": key,
            "in": int(st.get("in", 0)),
            "out": int(st.get("out", 0)),
            "errors": int(errors.get(key, 0)),
        })

    cfg = load_fwd_config(app.bbs_fwd_ini_path())
    partners = []
    for p in cfg.partners:
        partners.append({
            "call": p.call,
            "path": p.path,
            "enabled": bool(p.enabled),
            "schedule": p.schedule,
            "next_run": _scheduler_next_run(
                app, p.call, next_fwd_ts(p.schedule, now)),
        })

    users = [{"call": u.call, "role": u.role}
             for u in app.bbs_users().list_users()]

    return {
        "days": days,
        "today": {
            "in": days[0]["in"],
            "out": days[0]["out"],
            "errors": days[0]["errors"],
        },
        "log": log_entries,
        "partners": partners,
        "telnet": _telnet_status(app),
        "users": users,
        "ini": _read_ini(app.bbs_fwd_ini_path()),
    }


def sf_save_fwd_ini(app, content: str) -> dict:
    """Prueft ``content``, sichert die alte Datei und schreibt ``bbs_fwd.ini``."""
    text = content if isinstance(content, str) else str(content or "")
    parser = configparser.ConfigParser(allow_no_value=True)
    try:
        parser.read_string(text)
    except (configparser.Error, ValueError) as exc:
        return {"ok": False, "error": f"invalid config: {exc}"}

    path = Path(app.bbs_fwd_ini_path())
    bak = Path(str(path) + ".bak")
    if path.exists():
        try:
            bak.write_bytes(path.read_bytes())
            _chmod_600(bak)
        except OSError:
            pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    _chmod_600(tmp)
    tmp.replace(path)
    _chmod_600(path)

    reloader = getattr(app, "reload_fwd_scheduler", None)
    if callable(reloader):
        try:
            reloader()
        except Exception:
            pass

    cfg = load_fwd_config(path)
    return {"ok": True, "partners": len(cfg.partners)}


def sf_set_schedule(app, partner: str, schedule: str) -> dict:
    """Aktualisiert ``schedule`` eines Partners in ``bbs_fwd.ini`` (Rechte 600)."""
    path = Path(app.bbs_fwd_ini_path())
    parser = configparser.ConfigParser(allow_no_value=True)
    parser.optionxform = str
    if path.is_file():
        try:
            parser.read(path, encoding="utf-8")
        except configparser.Error:
            return {"ok": False, "error": "cannot read bbs_fwd.ini"}
    section = _find_partner_section(parser, partner)
    if section is None:
        return {"ok": False, "error": f"partner not found: {partner}"}
    parser.set(section, "schedule", schedule or "")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        parser.write(fh)
    _chmod_600(tmp)
    tmp.replace(path)
    _chmod_600(path)

    reloader = getattr(app, "reload_fwd_scheduler", None)
    if callable(reloader):
        try:
            reloader()
        except Exception:
            pass
    return {"ok": True, "partner": partner, "schedule": schedule}


def sf_kick(app, partner: str = "") -> dict:
    """Startet sofort einen Forward-Lauf fuer alle oder einen Partner."""
    target = (partner or "").strip()
    start = getattr(app, "_start_fwd_partner", None)
    if callable(start):
        cfg = load_fwd_config(app.bbs_fwd_ini_path())
        started = 0
        for p in cfg.partners:
            if not p.enabled:
                continue
            if target and p.call.upper() != target.upper():
                continue
            try:
                if start(p, cfg):
                    started += 1
            except Exception:
                pass
        return {"ok": True, "started": started, "partner": target}
    cmd = getattr(app, "cmd_bbsfwd", None)
    if callable(cmd):
        cmd(["now", target] if target else ["now"])
        return {"ok": True, "partner": target}
    return {"ok": False, "error": "no forward command available"}


def sf_user_action(app, action: str, call: str, password: str = "",
                   role: str = "user") -> dict:
    """``add``/``passwd``/``del`` gegen ``app.bbs_users()``."""
    users = app.bbs_users()
    action = (action or "").strip().lower()
    if action == "add":
        ok, msg = users.add_user(call, password, role=role)
    elif action == "passwd":
        ok, msg = users.set_password(call, password)
    elif action == "del":
        ok, msg = users.delete_user(call)
    else:
        return {"ok": False, "error": f"unknown action: {action}"}
    if ok:
        return {"ok": True, "message": msg}
    return {"ok": False, "error": msg}


def _clean_text(value: object, max_len: int = 200) -> str:
    """Entfernt Steuerzeichen und begrenzt Texte fuer die Web-Anzeige."""
    raw = str(value or "")
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 and ord(ch) != 127)
    return cleaned.strip()[:max_len]


def sf_inbox(app, scope: str = "all", limit: Optional[int] = None) -> dict:
    """Liefert eingegangene S&F-Nachrichten fuer die administrative Anzeige."""
    store = app.box_store()
    try:
        lim = int(limit) if limit is not None else 500
    except (TypeError, ValueError):
        lim = 500
    if lim <= 0:
        lim = 500   # fehlt limit in der Anfrage, liefert _int 0
    lim = min(lim, 2000)

    sc = (scope or "all").strip().lower()
    last_session = store.fwd_rx_last_session()
    if sc == "last":
        rows = (store.fwd_rx_list(limit=lim, session=last_session)
                if last_session is not None else [])
    else:
        rows = store.fwd_rx_list(limit=lim)

    items = [
        {
            "ts": r["ts"],
            "partner": _clean_text(r.get("partner", "")),
            "kind": _clean_text(r.get("kind", "bulletin"), 32),
            "rubric": _clean_text(r.get("rubric", "")),
            "title": _clean_text(r.get("title", "")),
            "sender": _clean_text(r.get("sender", "")),
            "recipient": _clean_text(r.get("recipient", "")),
            "bid": _clean_text(r.get("bid", "")),
            "session": r["session"],
        }
        for r in rows
    ]
    return {
        "items": items,
        "last_session": last_session,
        "count": len(items),
    }


def sf_hud_summary(app) -> dict:
    """Kompakte S&F-Uebersicht fuer die HUD-Kachel (heute + letzte 7 Tage)."""
    ov = sf_overview(app)
    today = ov.get("today") or {"in": 0, "out": 0, "errors": 0}
    days = (ov.get("days") or [])[:7]
    return {
        "in": int(today.get("in", 0) or 0),
        "out": int(today.get("out", 0) or 0),
        "errors": int(today.get("errors", 0) or 0),
        "days": days,
    }


__all__ = [
    "sf_overview", "sf_inbox", "sf_save_fwd_ini", "sf_set_schedule", "sf_kick",
    "sf_user_action", "sf_hud_summary",
]
