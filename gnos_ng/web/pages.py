"""Weboberflaeche Phase 3: Daten und Aktionen der uebrigen Seiten.

Mailbox, Convers, Rundruf & Bake, Dateien, Internet-Mail, Funk-Ports &
Modem, Gehoerte Stationen, Monitor & Logs, Einstellungen.

Wo es einen Befehl gibt, laeuft die Aktion ueber ihn (``web_command``),
damit nichts doppelt umgesetzt ist.  Direkt auf Daten greifen nur die
Lesefunktionen und die Mailbox (deren Befehle sind ein Dialog fuer
Funknutzer, die Regeln - eigene Nachrichten, Sysop - gelten hier gleich).
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

from . import state as webstate
from .. import ukw
from ..bcsync import PRIO_TTL, prio_expired

# Werte dieser Schluessel zeigt die Oberflaeche nie
SECRET_WORDS = ("password", "passwd", "secret", "token", "hash", "passcode")
LOG_TAIL_BYTES = 256 * 1024
MONITOR_LIMIT = 500
MONITOR_MAX = 2000          # wie der Monitorpuffer des Kerns


def is_secret(key: str) -> bool:
    k = key.lower()
    return any(w in k for w in SECRET_WORDS)


def _clean(text, keep_space: bool = False) -> str:
    from .mixin import _clean as clean
    return clean(text, keep_space)


def _body_lines(text: str) -> list:
    lines = [_clean(l, keep_space=True).rstrip()
             for l in str(text or "").replace("\r\n", "\n").split("\n")]
    while lines and not lines[-1].strip():
        lines.pop()
    return lines


# -- Mailbox (BBS) -------------------------------------------------------------
def bbs_available(app) -> bool:
    return bool(app.cfg.bbs_enabled or app._bbs_sync_target())


def bbs_sysop(app) -> bool:
    # wie die lokale Mailbox-Sitzung: Sysop nur ohne Sync-Ziel (Server)
    return not bool(app._bbs_sync_target())


def bbs_overview(app) -> dict:
    store = app.box_store()
    target = app._bbs_sync_target()
    srv_cat = app.bbs_server_rubrics() if target else {"updated_at": 0.0, "rubrics": []}
    return {
        "call": app.cfg.bbs_call,
        "enabled": bool(app.cfg.bbs_enabled),
        "sysop": bbs_sysop(app),
        "may_create": bbs_sysop(app),
        "sync": {"target": target, "time": app._bbs_sync_time() if target else "",
                 "line": app.mailbox_status_text() if target else "",
                 "rubrics": app.bbs_sync_rubrics() if target else [],
                 "server_rubrics": srv_cat.get("rubrics", []),
                 "server_rubrics_updated": srv_cat.get("updated_at", 0.0)},
        "keep_days": app._bbs_keep_days(),
        "max_attach": bbs_attach_limit(app),
        "max_attach_7plus": bbs_7plus_limit(app),
        "mybbs": store.get_mybbs(app.cfg.base_call) or "",
        "rubrics": [{"id": b.id, "name": b.name, "count": b.count} for b in store.bulletins()],
    }


def _box_item(app, m, body: bool = False) -> dict:
    me = app.cfg.base_call
    data = {"id": m.id, "rubric": m.bulletin, "rubric_name": m.rubric, "no": m.no,
            "creator": m.creator, "title": m.title, "created": m.created,
            "att_name": m.att_name, "att_size": m.att_size,
            "mine": m.owned_by(me), "deletable": bbs_sysop(app) or m.owned_by(me)}
    if body:
        data["body"] = m.body
        from ..mailbox_box.sevenplus import _package_id, parse_7plus_part
        info = parse_7plus_part(m.body)
        if info is not None:
            pkg_id = _package_id(info.hdrname, info.total_parts, info.total_bytes)
            pkg = {}
            if hasattr(app, "sevenplus_manager"):
                try:
                    mgr = app.sevenplus_manager()
                    pkgs = mgr.list_packages()
                    if not pkgs:
                        pkgs = mgr.scan_and_assemble()
                    pkg = next((p for p in pkgs if p.get("id") == pkg_id), {})
                except Exception:
                    pkg = {}
            data["sevenplus"] = {
                "id": pkg_id,
                "filename": info.filename,
                "part_no": info.part_no,
                "total_parts": info.total_parts,
                "total_bytes": info.total_bytes,
                "complete": pkg.get("complete", False),
                "present_count": len(pkg.get("present_parts", [])),
                "missing_parts": pkg.get("missing_parts", []),
                "is_image": pkg.get("is_image", False),
            }
    return data


def bbs_list(app, rubric: int) -> Optional[dict]:
    store = app.box_store()
    b = store.bulletin(rubric)
    if b is None:
        return None
    msgs = sorted(store.messages(b.id), key=lambda m: m.no, reverse=True)
    return {"rubric": {"id": b.id, "name": b.name, "count": b.count},
            "messages": [_box_item(app, m) for m in msgs]}


def bbs_visit(app) -> dict:
    """Besuch der Mailbox-Seite vermerken (wie ein Connect); liefert den
    Zeitpunkt des vorigen Besuchs fuer "c" (neu seit dem letzten Besuch)."""
    with app._input_lock:
        since = app.box_store().connect_user(app.cfg.base_call)
    return {"ok": True, "since": since}


def bbs_check(app, since: float, last: int = 0) -> dict:
    """Wie ``c`` in der Mailbox: neu seit ``since`` aller Rubriken, ohne
    Neues die letzten 5; ``last`` > 0 = die neuesten ``last`` (``c 1-N``)."""
    from ..mailbox_box.session import DEFAULT_CHECK
    store = app.box_store()
    if last > 0:
        msgs, mode = store.latest(min(last, 1000)), "latest"
    else:
        msgs, mode = store.newer_than(max(0.0, since)), "new"
        if not msgs:
            msgs, mode = store.latest(DEFAULT_CHECK), "nothing_new"
    return {"mode": mode, "since": since, "count": len(msgs) if mode == "new" else 0,
            "messages": [_box_item(app, m) for m in msgs]}


def bbs_message(app, rubric: int, no: int):
    return app.box_store().message(rubric, no)


_ATT_TOKEN = re.compile(r"^[0-9a-f]{32}$")
ATT_MAX_AGE = 3600


def bbs_attach_limit(app) -> int:
    """Grenze fuer Anhaenge wie im lokalen Mailbox-Fenster (/upload)."""
    return app._bbs_sync_max_attach()


def bbs_7plus_limit(app) -> int:
    """Grenze fuer 7PLUS-Uploads in Mailbox BBS (Standard 500 KB)."""
    cfg = getattr(app, "cfg", None)
    if cfg is not None and hasattr(cfg, "getint"):
        return max(1, cfg.getint("bbs", "sevenplus_max_kb", 500)) * 1024
    return 500 * 1024


def bbs_store_upload(app, data: bytes) -> str:
    """Anhang aus dem Browser zwischenlagern; Rueckgabe: Kennung fuer bbs_post."""
    folder = app.box_store().incoming
    folder.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for old in folder.glob("web-*"):
        try:
            if now - old.stat().st_mtime > ATT_MAX_AGE:
                old.unlink()
        except OSError:
            pass
    token = secrets.token_hex(16)
    (folder / f"web-{token}").write_bytes(data)
    return token


def _bbs_upload_path(app, token: str) -> Optional[Path]:
    if not _ATT_TOKEN.match(token or ""):
        return None
    path = app.box_store().incoming / f"web-{token}"
    return path if path.is_file() else None


def bbs_post(app, rubric: int, title: str, body: str, att_token: str = "",
             att_name: str = "", dist: str = "") -> dict:
    from ..files import safe_filename
    from ..mailbox_box.session import REPLY_TITLE_CHARS
    store = app.box_store()
    attachment = None
    if att_token:
        path = _bbs_upload_path(app, att_token)
        name = safe_filename(_clean(att_name))[:120]
        if path is None or not name:
            return _fail("Attachment missing - please choose the file again.")
        if path.stat().st_size > bbs_attach_limit(app):
            return _fail(f"Attachment too large (max. {bbs_attach_limit(app) // 1024} KB).")
        attachment = (path, name)
    title = _clean(title)
    lines = _body_lines(body)
    text = "\n".join(lines)
    limit = max(1, app.cfg.getint("bbs", "max_text_kb_vhf", 16)) * 1024
    if not title:
        return _fail("Title missing.")
    if len(title) > REPLY_TITLE_CHARS:
        return _fail(f"Title too long (max. {REPLY_TITLE_CHARS} characters).")
    if not text.strip():
        return _fail("Text missing.")
    if len(text.encode("utf-8")) > limit:
        return _fail(f"Text too long (max. {limit // 1024} KB).")
    dist_norm = _clean(dist).upper().lstrip("@")
    if dist_norm not in ("", "DL", "WW", "EU", "LOCAL"):
        return _fail("Invalid distribution.")
    with app._input_lock:
        b = store.bulletin(rubric)
        if b is None:
            return _fail("The rubric no longer exists.")
        msg = store.add_message(b.id, app.cfg.base_call, title, text,
                                attachment=attachment, dist=dist_norm, source="local")
        app.log.info("mailbox: %s posted %s #%d: %s%s (web)", app.cfg.base_call,
                     b.name, msg.no, title,
                     f" with {msg.att_name} ({msg.att_size} B)" if attachment else "")
        app._on_local_box_changed(dirty=True)
    return {"ok": True, "no": msg.no, "lines": [(f"Saved: {b.name} no. {msg.no}.", "ok")]}


def bbs_delete(app, rubric: int, no: int) -> dict:
    store = app.box_store()
    with app._input_lock:
        msg = store.message(rubric, no)
        if msg is None:
            return _fail("Message not found.")
        sysop = bbs_sysop(app)
        if not (sysop or msg.owned_by(app.cfg.base_call)):
            return _fail(f"No. {no}: not your message.")
        if not store.delete_message(msg.id, deleted_by=app.cfg.base_call, by_sysop=sysop):
            return _fail("Message not found.")
        app.log.info("mailbox: %s deleted %s #%d from %s: %s (web)", app.cfg.base_call,
                     msg.rubric, msg.no, msg.creator, msg.title)
        app._on_local_box_changed(dirty=True)
    return {"ok": True, "lines": [(f"Deleted: {msg.rubric} no. {msg.no}.", "ok")]}


def bbs_create_rubric(app, name: str) -> dict:
    if not bbs_sysop(app):
        return _fail("Only the mailbox server creates rubrics.")
    name = _clean(name)
    with app._input_lock:
        try:
            b = app.box_store().add_bulletin(name, app.cfg.base_call)
        except ValueError as exc:
            return _fail(str(exc) or "Invalid name.")
        app.log.info("mailbox: rubric %s created (web)", b.name)
        app._on_local_box_changed(dirty=True)
    return {"ok": True, "id": b.id, "lines": [(f"Rubric {b.name} created.", "ok")]}


def bbs_save_sync_rubrics(app, rubrics: list) -> dict:
    """Abonnierte Sync-Rubriken eines Clients in ``bbs_sync.ini`` speichern."""
    from ..mailbox_box.sync import save_sync_rubrics
    if not app._bbs_sync_target():
        return _fail("Sync is not configured on this station.")
    if not isinstance(rubrics, list):
        return _fail("Invalid rubric list.")
    valid = re.compile(r"^[A-Za-z0-9_-]{1,30}$")
    cleaned: list[str] = []
    for raw in rubrics:
        name = _clean(str(raw)).strip()
        if not name:
            continue
        if not valid.match(name):
            return _fail(f"Invalid rubric name: {name}")
        cleaned.append(name)
    with app._input_lock:
        saved = save_sync_rubrics(app.bbs_sync_ini_path(), cleaned)
        store = app.box_store()
        for name in saved:
            try:
                store.ensure_bulletin(name, app.cfg.base_call)
            except ValueError:
                pass
        app.refresh_mailbox_status()
        app.log.info("mailbox: sync rubrics updated (%s) (web)", ", ".join(saved) or "-")
    return {"ok": True, "rubrics": saved, "lines": [(f"Sync rubrics saved ({len(saved)}).", "ok")]}


def bbs_set_mybbs(app, mybbs: str) -> dict:
    """Heimat-BBS (MYBBS) fuer das eigene Rufzeichen setzen."""
    val = _clean(mybbs).strip().upper()
    if not re.match(r"^[A-Z0-9]{3,7}(?:-[0-9]{1,2})?(?:\.#[A-Z0-9.]+)?$", val):
        return _fail("Invalid BBS callsign (e.g. DB0SEP or DB0RES.#NRW.DEU.EU).")
    with app._input_lock:
        app.box_store().set_mybbs(app.cfg.base_call, val, source="local")
        app.log.info("mailbox: MYBBS for %s set to %s (web)", app.cfg.base_call, val)
    return {"ok": True, "mybbs": val, "lines": [(f"MYBBS set to {val}.", "ok")]}


def bbs_attachment(app, rubric: int, no: int) -> Optional[tuple]:
    msg = app.box_store().message(rubric, no)
    if msg is None or not msg.att_file:
        return None
    path = app.box_store().attachment_path(msg)
    return (path, msg.att_name) if path.is_file() else None


def bbs_7plus_list(app) -> dict:
    pkgs = app.sevenplus_manager().scan_and_assemble()
    out = []
    for pkg in pkgs:
        item = dict(pkg)
        if "parts_detail" in item and isinstance(item["parts_detail"], dict):
            item["parts_detail"] = {str(k): v for k, v in item["parts_detail"].items()}
        out.append(item)
    return {"ok": True, "packages": out}


def bbs_7plus_download(app, pkg_id: str) -> Optional[tuple[Path, str]]:
    pkg_id = str(pkg_id or "").strip()
    if not pkg_id:
        return None
    mgr = app.sevenplus_manager()
    pkgs = mgr.list_packages()
    if not pkgs:
        pkgs = mgr.scan_and_assemble()
    for pkg in pkgs:
        if pkg.get("id") == pkg_id:
            if not pkg.get("complete") or not pkg.get("assembled_path"):
                return None
            path = Path(pkg["assembled_path"])
            return (path, pkg["filename"]) if path.is_file() else None
    return None


def bbs_7plus_post(app, rubric: int, title: str, body: str, att_token: str,
                   att_name: str, dist: str = "", parts: int = 0,
                   max_lines: int = 60) -> dict:
    from ..files import safe_filename
    from ..mailbox_box.session import REPLY_TITLE_CHARS
    from ..mailbox_box.sevenplus import encode_7plus

    path = _bbs_upload_path(app, att_token)
    name = safe_filename(_clean(att_name))[:120]
    if path is None or not name:
        return _fail("Attachment missing - please choose the file again.")
    if path.stat().st_size > bbs_7plus_limit(app):
        return _fail(f"Attachment too large (max. {bbs_7plus_limit(app) // 1024} KB).")

    dist_norm = _clean(dist).upper().lstrip("@")
    if dist_norm not in ("", "DL", "WW", "EU", "LOCAL"):
        return _fail("Invalid distribution.")

    parts_n = max(0, min(99, int(parts or 0)))
    max_lines_n = max(10, min(500, int(max_lines or 60)))

    title_clean = _clean(title).strip()
    comment_text = "\n".join(_body_lines(body)).strip()

    data = path.read_bytes()
    encoded = encode_7plus(data, name, parts=parts_n, max_lines=max_lines_n)

    store = app.box_store()
    nos: list[int] = []
    with app._input_lock:
        b = store.bulletin(rubric)
        if b is None:
            return _fail("The rubric no longer exists.")
        for p in encoded:
            if title_clean:
                base_title = title_clean if title_clean.lower().startswith("7+") else f"7+ {title_clean}"
                if p.total_parts > 1:
                    part_title = f"{base_title} {p.part_no}/{p.total_parts}"
                else:
                    part_title = base_title
            else:
                part_title = f"7+ {p.hdrname} {p.part_no}/{p.total_parts}"
            part_title = part_title[:REPLY_TITLE_CHARS]

            msg_text = f"{comment_text}\n\n{p.text}" if (p.part_no == 1 and comment_text) else p.text
            msg = store.add_message(b.id, app.cfg.base_call, part_title, msg_text,
                                    dist=dist_norm, source="local")
            nos.append(msg.no)
        app.log.info("mailbox: %s posted 7PLUS %s %d part(s) (#%d..#%d) (web)",
                     app.cfg.base_call, b.name, len(encoded), nos[0], nos[-1])
        app._on_local_box_changed(dirty=True)

    return {
        "ok": True,
        "parts": len(encoded),
        "nos": nos,
        "no": nos[0],
        "lines": [(f"7PLUS: {b.name} {len(encoded)} part(s) saved (#{nos[0]}..#{nos[-1]}).", "ok")],
    }


def bbs_7plus_delete(app, pkg_id: str) -> dict:
    pkg_id = _clean(pkg_id)
    if not pkg_id:
        return _fail("Package id missing.")
    with app._input_lock:
        res = app.sevenplus_manager().delete_package(
            pkg_id, deleted_by=app.cfg.base_call, by_sysop=bbs_sysop(app)
        )
        if not res.get("ok"):
            return _fail("7PLUS package not found.")
        deleted = int(res.get("deleted_messages") or 0)
        if deleted > 0:
            app._on_local_box_changed(dirty=True)
        app.log.info("mailbox: %s deleted 7PLUS %s (msgs=%d, dismissed=%s) (web)",
                     app.cfg.base_call, pkg_id, deleted, bool(res.get("dismissed")))
    return {"ok": True, "deleted_messages": deleted,
            "lines": [(f"7PLUS deleted ({deleted} message(s)).", "ok")]}


# -- Convers ---------------------------------------------------------------------
def convers_state(app) -> dict:
    cfg = app.cfg
    room = app.convers_room() if cfg.room_enabled else None
    data = {"room_enabled": bool(cfg.room_enabled), "room_call": cfg.room_call,
            "channel": cfg.room_channel if cfg.room_enabled else "",
            "topic": "", "members": [], "joined": False, "window": None, "history": [],
            **webstate.connect_targets(app)}
    if room is not None:
        data["topic"] = room.topic
        data["members"] = room.nicks()
        joined = app._sysop_room is not None
        data["joined"] = joined
        if joined:
            data["window"] = app._sysop_room[1].win.index
        else:
            hist = room.history
            data["history"] = [line for _seq, line in hist.before(hist.next_seq, 40)]
    try:
        data["radio_channels"] = list(app._convers_channels_in_use())
    except Exception:
        data["radio_channels"] = []
    return data


def convers_join(app) -> dict:
    """Wie ``c convers`` an der Konsole, aber ohne das aktive Fenster der
    Konsole umzuschalten."""
    from ..convers_room import Member, _SysopIO
    if not app.cfg.room_enabled:
        return _fail("Convers room is off - set [convers] room_enabled = yes and restart.")
    with app._input_lock:
        if app._sysop_room is None:
            room = app.convers_room()
            if room is None:
                return _fail("Convers room is not running.")
            win = app._new_box_window(app.cfg.room_call)
            io = _SysopIO(app, win)
            member = Member(room, app.cfg.base_call, io)
            app._sysop_room = (member, io)
            room.post(room.add, member)
            room.post(member.join)
            room.drain()
        win = app._sysop_room[1].win
    return {"ok": True, "window": win.index, "lines": []}


def convers_leave(app) -> dict:
    with app._input_lock:
        app.close_room()
    return {"ok": True, "lines": [("Left the convers room.", "info")]}


# -- Rundruf & Bake ------------------------------------------------------------------
PRIO_PIN_SECONDS = int(PRIO_TTL)
CALL_FILTER_RE = re.compile(r"[A-Z0-9*-]{1,20}\Z")
DAY_RE = re.compile(r"\d{4}-\d{2}-\d{2}\Z")


def _base_call(call) -> str:
    """Grundrufzeichen ohne SSID (Teil vor dem ersten Bindestrich), gross."""
    return str(call or "").strip().upper().split("-", 1)[0]


def _local_day(ts) -> tuple:
    """Ortsdatum (Jahr, Monat, Tag) eines Zeitstempels."""
    t = time.localtime(float(ts or 0.0))
    return (t.tm_year, t.tm_mon, t.tm_mday)


def _day_tuple(day: str) -> tuple:
    """``YYYY-MM-DD`` als (Jahr, Monat, Tag); der Wert ist bereits geprueft."""
    dt = datetime.strptime(day, "%Y-%m-%d")
    return (dt.year, dt.month, dt.day)


def _normalize_call(value, field: str = "call") -> str:
    """Rufzeichenfilter gross und pruefen; ValueError(field) bei ungueltig."""
    call = str(value or "").strip().upper()
    if not call:
        return ""
    if not CALL_FILTER_RE.fullmatch(call):
        raise ValueError(field)
    return call


def _normalize_query(value) -> str:
    """Stichwortsuche pruefen: hoechstens 80 Zeichen nach strip, keine Steuerzeichen."""
    query = str(value or "").strip()
    if not query:
        return ""
    if len(query) > 80:
        raise ValueError("q")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in query):
        raise ValueError("q")
    return query


def _normalize_day(value) -> str:
    """Datumsfilter ``YYYY-MM-DD`` pruefen; ValueError('date') bei ungueltig."""
    day = str(value or "").strip()
    if not day:
        return ""
    if not DAY_RE.fullmatch(day):
        raise ValueError("date")
    try:
        datetime.strptime(day, "%Y-%m-%d")
    except ValueError:
        raise ValueError("date")
    return day


def broadcast_filter(q) -> dict:
    """Filter der Broadcast-Liste aus Query-Parametern; ValueError mit dem
    Fehlercode bei ungueltigen Werten."""
    call = _normalize_call(q.get("call"), "call")
    call2 = _normalize_call(q.get("call2"), "call2")
    query = _normalize_query(q.get("q"))
    from_day = _normalize_day(q.get("from"))
    to_day = _normalize_day(q.get("to"))
    if from_day and to_day and _day_tuple(from_day) > _day_tuple(to_day):
        raise ValueError("date")
    return {"call": call, "call2": call2, "q": query, "from": from_day, "to": to_day}


def _call_matches(call: str, pattern: str) -> bool:
    """Passt das (grosse) Rufzeichen auf den Filter?"""
    if not pattern:
        return True
    if "*" in pattern:
        return fnmatch.fnmatchcase(call, pattern)
    if "-" in pattern:
        return call == pattern
    return _base_call(call) == pattern


def _calls_match(call: str, pattern1: str, pattern2: str) -> bool:
    """Passt das Absender-Rufzeichen auf mindestens eines der gesetzten Felder?"""
    if not pattern1 and not pattern2:
        return True
    if pattern1 and _call_matches(call, pattern1):
        return True
    if pattern2 and _call_matches(call, pattern2):
        return True
    return False


def _calls_summary(entries) -> list:
    """Grundrufzeichen des ungefilterten Bestands mit Anzahl, sortiert."""
    counts: dict[str, int] = {}
    for b in entries:
        base = _base_call(b.get("call"))
        if base:
            counts[base] = counts.get(base, 0) + 1
    return [{"call": c, "count": n} for c, n in sorted(counts.items())]


def _days_summary(entries) -> list:
    """Tage mit Broadcasts (Ortszeit), neueste zuerst."""
    days = set()
    for b in entries:
        ts = float(b.get("ts") or 0.0)
        if ts:
            y, m, d = _local_day(ts)
            days.add(f"{y:04d}-{m:02d}-{d:02d}")
    return sorted(days, reverse=True)


def broadcasts(app, limit: int = 300, call: str = "", from_day: str = "",
               to_day: str = "", call2: str = "", query: str = "") -> dict:
    now = time.time()
    call = str(call or "").strip().upper()
    call2 = str(call2 or "").strip().upper()
    query = str(query or "").strip()
    words = [w.casefold() for w in query.split()]
    from_day = str(from_day or "").strip()
    to_day = str(to_day or "").strip()
    prune = getattr(app, "_prune_broadcasts", None)
    if callable(prune):
        prune(now)
    with app._bc_lock:
        entries = list(app.broadcasts)
    entries = [b for b in entries if not prio_expired(b, now)]
    total = len(entries)
    items = entries[-limit:]
    from_t = _day_tuple(from_day) if from_day else None
    to_t = _day_tuple(to_day) if to_day else None
    out = []
    for b in reversed(items):
        bcall = str(b.get("call") or "").upper()
        if not _calls_match(bcall, call, call2):
            continue
        if from_t is not None or to_t is not None:
            day = _local_day(b.get("ts"))
            if from_t is not None and day < from_t:
                continue
            if to_t is not None and day > to_t:
                continue
        ts = float(b.get("ts") or 0.0)
        text = str(b.get("text") or "")
        prio = bool(b.get("prio"))
        if text.upper().startswith("[PRIO] "):
            prio = True
            text = text[7:].lstrip()
        if prio and prio_expired({"ts": ts, "prio": True}, now):
            continue
        if words:
            text_cf = text.casefold()
            if not all(w in text_cf for w in words):
                continue
        pinned = prio
        out.append({
            "ts": b.get("ts", 0.0),
            "call": b.get("call", ""),
            "text": text,
            "dir": b.get("dir", "RX"),
            "rep": bool(b.get("rep")),
            "sync": bool(b.get("sync")),
            "uv": bool(b.get("uv")),
            "new": not b.get("seen", True),
            "prio": pinned,
            "pinned": pinned,
        })
    out.sort(key=lambda item: (0 if item["pinned"] else 1, -float(item["ts"] or 0.0)))
    result = {"broadcasts": out,
              "digipeat": app.cfg.getbool("ax25", "digipeat", False),
              "beacon_interval": app.cfg.getint("beacon", "interval", 900),
              "total": total,
              "shown": len(out),
              "filter": {"call": call, "call2": call2, "q": query,
                         "from": from_day, "to": to_day},
              "calls": _calls_summary(entries),
              "days": _days_summary(entries)}
    is_admin = getattr(app, "_bcadmin_is_admin", None)
    if is_admin is not None and is_admin():
        result["admin"] = True
        result["blocks"] = app._bcadmin_blocks()
    return result


def broadcasts_seen(app) -> None:
    with app._bc_lock:
        for b in app.broadcasts:
            b["seen"] = True
    app.windows[2].unread = 0


def run_in_window(app, win, line: str) -> list:
    """Befehl im Kontext eines Fensters (z. B. Broadcast-Fenster); liefert
    neue Zeilen und die Ereigniszeile des Fensters."""
    before = win.snapshot_lines()
    ev_before = dict(win.event) if win.event else None
    app._web_run(win, lambda: app.submit(":" + line))
    lines = app._new_lines(win, before)
    ev = dict(win.event) if win.event else None
    if ev and ev != ev_before and ev.get("text"):
        lines.append((ev["text"], ev.get("level", "info")))
    return lines


# -- Dateien -------------------------------------------------------------------------
def receive_dir(app) -> Path:
    return Path(app.cfg.get("files", "receive_dir")).expanduser()


def upload_dir(app) -> Path:
    return receive_dir(app).parent / "web-send"


def received_files(app) -> list:
    d = receive_dir(app)
    out = []
    try:
        for p in d.iterdir():
            if p.is_file() and not p.name.startswith("."):
                st = p.stat()
                out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime})
    except OSError:
        pass
    return sorted(out, key=lambda f: f["mtime"], reverse=True)


def received_file(app, name: str) -> Optional[Path]:
    """Nur Dateinamen aus der Liste - kein Pfad, kein Traversal."""
    name = str(name or "")
    if not name or "/" in name or "\\" in name or name in (".", "..") or "\x00" in name:
        return None
    d = receive_dir(app).resolve()
    p = (d / name).resolve()
    if p.parent != d or not p.is_file():
        return None
    return p


def store_upload(app, name: str, data: bytes) -> Path:
    from ..files import safe_filename
    d = upload_dir(app)
    d.mkdir(parents=True, exist_ok=True)
    # alte Uploads (aelter als ein Tag) wegraeumen
    for old in d.iterdir():
        try:
            if old.is_file() and time.time() - old.stat().st_mtime > 86400:
                old.unlink()
        except OSError:
            pass
    path = d / safe_filename(name)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    return path


def transfers(app) -> list:
    """Laufende Dateiuebertragungen je Funkfenster (Fortschrittstext)."""
    out = []
    for win in list(app.windows):
        if app.web_window_kind(win) != "radio":
            continue
        port = app.window_port(win)
        try:
            with app.port_context(port, app._window_slot(win)):
                text = app.file_progress
        except Exception:
            text = ""
        if text:
            out.append({"window": win.index, "call": win.full_call or win.target or "",
                        "text": text})
    return out


# -- Internet-Mail -------------------------------------------------------------------------
def internet_state(app) -> dict:
    gw = getattr(app, "mailgw", None)
    fwd = app._mailgw_forward_call()
    rejected = []
    users = []
    if gw is not None:
        try:
            for row in gw.queue.recent_rejected(10):
                stamp = time.strftime("%d.%m. %H:%M", time.localtime(row["at"]))
                reason = row.get("reason") or ""
                text = (f"{stamp} {row.get('sender') or '?'} -> "
                        f"{row.get('call') or '?'}: {row.get('result') or 'rejected'}"
                        + (f" ({reason})" if reason else ""))
                rejected.append({"text": text, "tag": "warn"})
        except Exception:
            rejected = []
        try:
            gw.users.refresh()
            # nur manuell freigeschaltete Rufzeichen oder erlaubte Absender
            for call in sorted(gw.users.entries):
                entry = gw.users.entries[call]
                if not (entry.send or entry.allowed_senders):
                    continue
                users.append({
                    "call": call,
                    "send": bool(entry.send),
                    "daily_limit": entry.daily_limit,
                    "allowed_senders": list(entry.allowed_senders),
                })
        except Exception:
            users = []
    return {"local": gw is not None, "forward": fwd if gw is None else "",
            "active": bool(gw is not None and getattr(gw, "active", False)),
            "rejected": rejected, "users": users}


def mailbook_get(app) -> dict:
    from .mailbook import MailBook
    return MailBook(Path(app.cfg.mailbox_path).expanduser().parent / "web_mailbook.json").get()


def mailbook_save(app, contacts, lists) -> dict:
    from .mailbook import MailBook
    if not isinstance(contacts, list) or not isinstance(lists, list):
        return {"ok": False, "lines": [("Invalid address book.", "warn")]}
    book = MailBook(Path(app.cfg.mailbox_path).expanduser().parent / "web_mailbook.json")
    try:
        data = book.save(contacts, lists)
    except (OSError, ValueError) as exc:
        return {"ok": False, "lines": [(f"Address book could not be saved: {exc}", "warn")]}
    return {"ok": True, "data": data, "lines": [("Address book saved.", "ok")]}


def mailbook_send(app, recipients, subject, body, reply_to=None, attachment=None) -> dict:
    """Send one normal queued mail per recipient, validating the whole batch first."""
    import re
    if not isinstance(recipients, list):
        recipients = re.split(r"[,;\s]+", str(recipients or ""))
    calls = []
    if len(recipients) > 1000:
        return {"ok": False, "lines": [("Too many recipients.", "warn")]}
    for raw in recipients:
        call = str(raw or "").strip().upper()
        if not call or call in calls:
            continue
        calls.append(call)
    if not calls or len(calls) > 50:
        return {"ok": False, "lines": [("Enter between 1 and 50 recipients.", "warn")]}
    invalid = [(call, app._mail_call_error(call)) for call in calls]
    invalid = [(call, err) for call, err in invalid if err]
    if invalid:
        return {"ok": False, "lines": [(f"Invalid callsign {call}: {err}", "warn")
                                        for call, err in invalid]}
    if reply_to is not None and len(calls) != 1:
        return {"ok": False, "lines": [("A reply can only have one recipient.", "warn")]}
    if attachment is not None:
        from ..mail_attachment import pack
        try:
            body = pack(body, attachment)
            # Platz fuer die Transportkoepfe und den Weiterleitungspfad lassen.
            limit = app.cfg.getint("smtp", "max_mail_size", 65536)
            if len(body.encode("utf-8")) + len(str(subject).encode("utf-8")) + 1024 > limit:
                raise ValueError("Mail with attachment is too large; shorten the message text.")
        except ValueError as exc:
            return {"ok": False, "lines": [(str(exc), "warn")]}
    queued, delivered, failed = [], [], []
    for call in calls:
        result = app.web_send_mail(call, subject, body,
                                   reply_to if len(calls) == 1 else None)
        if result.get("ok"):
            queued.append(call)
            if result.get("local"):
                delivered.append(call)
        else:
            failed.append((call, result.get("lines", [])))
    remote = [call for call in queued if call not in delivered]
    lines = []
    if delivered:
        lines.append((f"Delivered to own inbox: {', '.join(delivered)}.", "ok"))
    if remote:
        lines.append((f"Queued {len(remote)} mail(s): {', '.join(remote)}.", "ok"))
    for call, messages in failed:
        detail = "; ".join(text for text, _tag in messages) or "Could not queue mail."
        lines.append((f"{call}: {detail}", "warn"))
    return {"ok": bool(queued) and not failed, "queued": queued, "failed": [c for c, _ in failed],
            "lines": lines}


def internet_send(app, to: str, subject: str, body: str, attachment=None) -> dict:
    """Internet-Mail wie ``mi <adresse>`` an der Konsole (gleicher Abschluss)."""
    from ..app import ComposeState, Window
    from ..mailgw.address import is_valid_address
    out = Window(index=0, title="Web")
    to = _clean(to)
    subject = _clean(subject)[:200]
    lines = _body_lines(body)
    result = {"ok": False}
    if attachment is not None:
        from ..mail_attachment import pack
        try:
            body = pack(body, attachment)
        except ValueError as exc:
            return {"ok": False, "lines": [(str(exc), "warn")]}
        lines = body.split("\n")

    def run():
        if app._dialog_blocks_new():
            return
        if not to or "@" not in to or not is_valid_address(to):
            out.add(f"Invalid address: {to}", "warn")
            return
        if not "\n".join(lines).strip() and attachment is None:
            out.add("Text missing.", "warn")
            return
        if app.mailgw is None and not app._mailgw_forward_call():
            out.add(app._mailgw_elsewhere(), "warn")
            return
        if app.mailgw is not None:
            refused = app.mailgw.precheck(app.cfg.local_call, to, sysop=True)
            if refused is not None:
                out.add(refused.message(), "warn")
                return
        port = app.window_port(out)
        app._local.in_submit = True
        try:
            with app.port_context(port, app._window_slot(out)):
                app.compose = ComposeState(stage="body", to_call=to,
                                           subject=subject or "(no subject)",
                                           body=lines, internet=True,
                                           return_mode=app._dialog_origin())
                app.mode = "compose"
                app.finish_mail()
        finally:
            app._local.in_submit = False
            if app._dialog_window is out:
                app._dialog_window = None
    app._web_run(out, run)
    got = [(t, g) for t, g in out.snapshot_lines() if t.strip()]
    result["ok"] = any(g == "ok" for _t, g in got) and not any(
        g in ("warn", "err") for _t, g in got)
    result["lines"] = got
    return result


INTERNET_ACTIONS = ("status", "queue", "list", "requests", "test", "fetch",
                    "enable", "disable", "reload", "grant", "reject", "allow", "deny")


# -- Gehoerte Stationen ----------------------------------------------------------------------
def mheard_full(app) -> dict:
    data = {"radio": webstate.mheard(app, limit=1000) if not app.simple_ui else []}
    if not app.simple_ui and hasattr(app, "remote_mheard_snapshot"):
        data["remote"] = app.remote_mheard_snapshot(limit=1000)
        data["remote_call"] = app.remote_mheard_label()
    else:
        data["remote"] = []
        data["remote_call"] = "DB0SEP"
    pres = getattr(app, "mesh_presence", None)
    mesh = {"enabled": pres is not None, "lists": [], "stations": []}
    if pres is not None:
        mesh["lists"] = pres.summary()
        limit = app.cfg.getint("meshcom", "presence_max_age", 3600)
        mesh["max_age"] = limit
        mesh["stations"] = [{"call": c, "last": ts, "source": src}
                            for c, ts, src in pres.recent(limit)][:1000]
    data["mesh"] = mesh
    return data


def mheard_request(app) -> dict:
    ok, msg = app.request_remote_mheard()
    return {"ok": ok, "lines": [(msg, "ok" if ok else "warn")]}


# -- Monitor & Logs -------------------------------------------------------------------
def monitor_group(item: dict) -> str:
    d = (item.get("dir") or "").upper()
    return d if d in ("TX", "RX", "MESH") else "SYS"


def monitor_items(app, limit: int = MONITOR_LIMIT) -> list:
    out = []
    for entry in app.monitor_snapshot()[-limit:]:
        item = webstate.monitor_item(entry)
        item["group"] = monitor_group(item)
        out.append(item)
    return out


def log_tail(app, lines: int = 300) -> dict:
    path = app.cfg.log_path
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - LOG_TAIL_BYTES))
            raw = fh.read()
    except OSError as exc:
        return {"path": str(path), "lines": [], "error": str(exc)}
    text = raw.decode("utf-8", errors="replace").splitlines()
    if size > LOG_TAIL_BYTES and text:
        text = text[1:]                        # angeschnittene erste Zeile
    return {"path": str(path), "lines": text[-max(1, min(lines, 2000)):]}


# -- Einstellungen ----------------------------------------------------------------------
def config_sections(app) -> list:
    cp = app.cfg.cp
    out = []
    for section in cp.sections():
        if section == "ukw" and not getattr(app, "_ukw_controller_authorized", lambda: False)():
            continue
        keys = []
        for key, value in cp.items(section, raw=True):
            secret = is_secret(key)
            keys.append({"key": key, "value": "" if secret else value, "secret": secret,
                         "set": bool(value) if secret else None})
        out.append({"name": section, "keys": keys})
    return out


def _ukw_history(app, limit: int = 50) -> list:
    log_path = getattr(getattr(app, "cfg", None), "log_path", None)
    if not log_path:
        return []
    audit_path = Path(log_path).expanduser().parent / "ukw_fairness.jsonl"
    if not audit_path.is_file():
        return []
    out = []
    try:
        lines = audit_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for raw in reversed(lines[-max(1, int(limit)):]):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
            if isinstance(entry, dict):
                out.append({
                    "ts": str(entry.get("ts", "")),
                    "dir": str(entry.get("dir", "ul") or "ul"),
                    "peer": str(entry.get("peer", "")),
                    "old_pace_ms": int(entry.get("old_pace_ms", 0) or 0),
                    "new_pace_ms": int(entry.get("new_pace_ms", 0) or 0),
                    "lease_s": int(entry.get("lease_s", 0) or 0),
                    "seq": int(entry.get("seq", 0) or 0),
                    "remote_pending": int(entry.get("remote_pending", 0) or 0),
                    "demand_count": int(entry.get("demand_count", 0) or 0),
                    "own_rate": int(entry.get("own_rate", 0) or 0),
                    "target_rate": float(entry.get("target_rate", 0.0) or 0.0),
                    "total_rate": int(entry.get("total_rate", 0) or 0),
                })
        except (ValueError, TypeError):
            continue
    return out


def ukw_state(app) -> dict:
    authorized = bool(getattr(app, "_ukw_controller_authorized", lambda: False)())
    channels = {}
    history = []
    if authorized:
        now = time.monotonic()
        for name, port in getattr(app, "ports", {}).items():
            channel = getattr(port, "channel", None)
            scheduler = getattr(channel, "fair_scheduler", None)
            if scheduler is not None:
                state = scheduler.snapshot()
                state["baud"] = int(getattr(channel, "baud", 0) or 0)
                window_s = ukw.RATE_WINDOW_S
                clients = []
                for slot in getattr(port, "slots", ()):
                    link = getattr(slot, "link", None)
                    if not link or getattr(link, "state", "") != "connected":
                        continue
                    rx_events = [
                        v for ts, v in getattr(link, "_ukw_rx_events", [])
                        if ts >= now - window_s
                    ]
                    tx_events = [
                        v for ts, v in getattr(link, "_ukw_tx_events", [])
                        if ts >= now - window_s
                    ]
                    last_cap = float(getattr(link, "_ukw_last_cap_at", 0.0) or 0.0)
                    clients.append({
                        "call": str(link.peer or ""),
                        "local": str(getattr(link, "local", "") or ""),
                        "incoming": bool(getattr(link, "incoming", False)),
                        "supported": bool(getattr(link, "_ukw_remote_nonce", "")),
                        "pending": int(getattr(link, "_ukw_remote_pending", 0) or 0),
                        "received": int(sum(rx_events)),
                        "sent": int(sum(tx_events)),
                        "rx_total": int(getattr(link, "rx_data", 0) or 0),
                        "tx_total": int(getattr(link, "tx_data", 0) or 0),
                        "sendq": len(getattr(link, "_sendq", ()) or ()),
                        "maxframe": int(getattr(link, "maxframe", 0) or 0),
                        "pace_ms": int(getattr(link, "_ukw_last_pace", 0) or 0),
                        "dl_pace_ms": int(getattr(link, "_ukw_dl_pace_ms", 0) or 0),
                        "lease_s": max(0, int(max(
                            getattr(link, "_ukw_remote_lease_until", 0.0),
                            getattr(link, "_ukw_dl_lease_until", 0.0),
                        ) - now)),
                        "seq": int(getattr(link, "_ukw_remote_seq", 0) or 0),
                        "last_cap_s": max(0, int(now - last_cap)) if last_cap > 0.0 else None,
                    })
                state["clients"] = clients
                channels[name] = state
        history = _ukw_history(app, limit=50)
    return {"available": authorized,
            "enabled": bool(app.cfg.getbool("ukw", "dynamic", False)) if authorized else False,
            "channels": channels,
            "history": history}


def set_ukw(app, enabled: bool) -> dict:
    if not getattr(app, "_ukw_controller_authorized", lambda: False)():
        return _fail("This setting is only available on the authorized central station.")
    value = "yes" if bool(enabled) else "no"
    lines = app.web_command(f"set ukw.dynamic {value}")
    ok = any(t.endswith("saved.") for t, _g in lines)
    if ok:
        app._ukw_refresh_scheduler()
    return {"ok": ok, "enabled": bool(enabled), "lines": lines}


def config_set(app, section: str, key: str, value: str) -> dict:
    section = _clean(section).lower()
    key = _clean(key).lower()
    value = _clean(value)
    if not section or not key or " " in section or " " in key or "." in key:
        return _fail("Invalid setting.")
    if section == "ukw" and (key != "dynamic" or
            not getattr(app, "_ukw_controller_authorized", lambda: False)()):
        return _fail("This setting is only available on the authorized central station.")
    if is_secret(key):
        return _fail("Passwords and keys cannot be changed here.")
    if not value:
        return _fail("Value missing.")
    lines = app.web_command(f"set {section}.{key} {value}")
    ok = any(t.endswith("saved.") for t, _g in lines)
    if ok and section == "images" and key == "retention_days":
        store = getattr(app, "image_store", None)
        if store is not None:
            try:
                store.retention_days = max(1, int(value))
                store.prune()
            except ValueError:
                pass
    if ok and section == "ukw" and key == "dynamic":
        refresh = getattr(app, "_ukw_refresh_scheduler", None)
        if callable(refresh):
            refresh()
    return {"ok": ok, "lines": lines}


def change_password(app, current: str, new: str, repeat: str) -> dict:
    from . import auth
    stored = app.cfg.get("web", "password_hash", "")
    if not auth.verify_password(current, auth.effective_hash(stored)):
        return _fail("The current password is wrong.")
    if new != repeat:
        return _fail("The two new passwords differ.")
    problem = auth.web_password_problem(new)
    if problem:
        return _fail(f"Password: {problem}.")
    if auth.password_change_required(stored, app.cfg.getbool("web", "password_change_required", False)) \
            and (new == current or new == auth.DEFAULT_PASSWORD):
        return _fail("Password must differ from the default password.")
    out_lines = []
    with app._input_lock:
        from ..app import Window
        out = Window(index=0, title="Web")
        ok = app._web_run(out, lambda: app.web_set_password(new))
        out_lines = [(t, g) for t, g in out.snapshot_lines() if t.strip()]
    return {"ok": bool(ok), "lines": out_lines}


def _fail(text: str) -> dict:
    return {"ok": False, "lines": [(text, "warn")]}


def voice_dir(app):
    from ..chat_voice import voice_dir as get_dir
    return get_dir(app)


def store_voice(app, name, data):
    from ..chat_voice import store_voice as store
    return store(app, name, data)


def voice_file(app, ref):
    from ..chat_voice import voice_file as find
    return find(app, ref)
