"""Daten der Kontrollansichten Mail-Monitor und Mail-Review (Weboberflaeche)."""

from __future__ import annotations

import time
from typing import Optional

MONITOR_DEFAULT = 2000
MONITOR_MAX = 20000
REVIEW_DAYS = 30
REVIEW_MAX = 500
REVIEW_BODY_CHARS = 4000


def mail_monitor_enabled(app) -> bool:
    """True, wenn [ui] mail_monitor aktiv und ein Verlauf vorhanden ist."""
    return bool(
        not app.simple_ui
        and app.cfg.getbool("ui", "mail_monitor", False)
        and getattr(app, "mail_monitor_log", None) is not None
    )


def mail_review_enabled(app) -> bool:
    """True, wenn [ui] mail_review aktiv ist."""
    return bool(app.cfg.getbool("ui", "mail_review", False))


def mail_monitor_data(app, limit: int = 0) -> Optional[dict]:
    """Eintraege fuer GET /api/mailmonitor oder None wenn abgeschaltet."""
    if not mail_monitor_enabled(app):
        return None
    want = min(MONITOR_MAX, limit) if limit > 0 else MONITOR_DEFAULT
    return {"entries": app.mail_monitor_log.entries(want)}


def _internet_review_status(item) -> str:
    """Englischer Statustext fuer Gateway-Eintraege wie _review_status."""
    if item.state == "sent":
        ts = time.strftime("%d.%m.%y %H:%M", time.localtime(item.finished)) if item.finished else "-"
        return f"internet, sent {ts}"
    if item.state == "failed":
        return "internet, failed" + (f": {item.last_error}" if item.last_error else "")
    st = "internet, waiting"
    if item.attempts:
        st += f", {item.attempts} attempt(s)"
    return st


def mail_review_data(app) -> Optional[dict]:
    """Mails der letzten 30 Tage fuer GET /api/mailreview oder None."""
    if not mail_review_enabled(app):
        return None
    since = time.time() - REVIEW_DAYS * 86400.0
    msgs = app.store.list_since(since, REVIEW_MAX)
    items = []
    for m in msgs:
        body = m.body or ""
        if len(body) > REVIEW_BODY_CHARS:
            body = body[:REVIEW_BODY_CHARS]
        items.append({
            "kind": "mail",
            "id": m.id,
            "created": m.created,
            "from": m.from_call,
            "to": m.to_call,
            "subject": m.subject,
            "status": app._review_status(m),
            "receipt": app.rmesh_receipt_state(m) if m.direction != "in" else "",
            "state": m.state,
            "direction": m.direction,
            "via": m.via,
            "origin": m.origin,
            "body": body,
        })
    gw = getattr(app, "mailgw", None)
    if gw is not None and getattr(gw, "queue", None) is not None:
        try:
            gw_items = gw.queue.list_since(since, REVIEW_MAX)
        except Exception:
            if getattr(app, "log", None) is not None:
                app.log.exception("mail_review: reading mailgw.db failed")
        else:
            for g in gw_items:
                body = g.body or ""
                if len(body) > REVIEW_BODY_CHARS:
                    body = body[:REVIEW_BODY_CHARS]
                items.append({
                    "kind": "internet",
                    "id": g.gid,
                    "created": g.created,
                    "from": g.call,
                    "to": g.recipient,
                    "subject": g.subject,
                    "status": _internet_review_status(g),
                    "state": g.state,
                    "direction": "out",
                    "via": "",
                    "origin": g.origin,
                    "body": body,
                })
    items.sort(key=lambda e: (e["created"], str(e["id"])), reverse=True)
    return {"mails": items[:REVIEW_MAX], "days": REVIEW_DAYS}
