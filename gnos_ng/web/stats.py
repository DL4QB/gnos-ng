"""Lagezentrum: Statistik und Ampel fuer /api/stats (nur lesend).

Keine erfundenen Werte: Ein Weg, der nicht eingerichtet ist, bekommt keinen
Ring und keine Balken; ohne Kanaldaten gibt es keinen Kanalverlauf.
"""

from __future__ import annotations

import time
from typing import Optional

from .state import port_kind

WAY_LABEL = {"hf": "KW", "vhf": "UKW", "mesh": "MeshCom", "mail": "Mail"}
START_GRACE = 90.0          # so lange nach dem Start ist ein Modem "startet" (gelb)
WEB_ERROR_WINDOW = 3600.0


def configured_ways(app) -> list[str]:
    """Eingerichtete Funkwege: KW/UKW aus den Ports, MeshCom aus der INI."""
    ways = []
    if not app.simple_ui:
        settings = {(getattr(p, "modem", "") or "").lower() for p in app.ports.values()}
        kinds = {port_kind(p) for p in app.ports.values()}
        if "KW" in kinds or settings & {"mercury", "auto"}:
            ways.append("hf")
        if "UKW" in kinds or settings & {"direwolf", "ax25", "kiss", "auto"}:
            ways.append("vhf")
    if app.cfg.getbool("meshcom", "enabled", False):
        ways.append("mesh")
    return ways


def _has_hamnet_server(app) -> bool:
    for p in getattr(app, "ports", {}).values():
        cfg = getattr(p, "cfg", None)
        if getattr(cfg, "modem", "") == "hamnet-server":
            return True
    return False


def _hamnet_online_count(app) -> int:
    try:
        from ..hamnet import reachable_bases
    except Exception:
        return 0
    bases: set[str] = set()
    for p in getattr(app, "ports", {}).values():
        cfg = getattr(p, "cfg", None)
        if getattr(cfg, "modem", "") == "hamnet-server":
            try:
                bases.update(reachable_bases(p))
            except Exception:
                pass
    return len(bases)


def daily(app, now: Optional[float] = None) -> dict:
    """Tagesbilanz fuer die Karte 'Heute' (nur eingerichtete Bereiche)."""
    snap = app.stats.daily_snapshot(now)
    days = snap["days"]
    today_d = days[-1]
    counts = snap["counts"]
    y_counts = snap["y_counts"]
    t_counts = counts.get(today_d, {})
    rows: list[dict] = []

    def add_sum(key: str, parts: tuple[str, ...], extra: Optional[dict] = None) -> None:
        rows.append({
            "key": key,
            "today": sum(t_counts.get(k, 0) for k in parts),
            "yesterday": sum(y_counts.get(k, 0) for k in parts),
            "series": [sum(counts[d].get(k, 0) for k in parts) for d in days],
            "extra": extra or {},
        })

    radio = not getattr(app, "simple_ui", False)
    if radio:
        add_sum("broadcasts", ("bc_rx", "bc_tx"),
                {"rx": t_counts.get("bc_rx", 0), "tx": t_counts.get("bc_tx", 0)})
        h = snap["heard"]
        rows.append({
            "key": "heard",
            "today": h["today"],
            "yesterday": h["yesterday"],
            "series": h["series"],
            "extra": {"new": h["new"]},
        })
        add_sum("connections", ("conn_total",),
                {"box": t_counts.get("conn_box", 0),
                 "convers": t_counts.get("conn_convers", 0)})
    if getattr(app.cfg, "bbs_enabled", False):
        add_sum("bbs", ("bbs_msg",),
                {"local": t_counts.get("bbs_msg_local", 0),
                 "sync": t_counts.get("bbs_msg_sync", 0),
                 "sf": t_counts.get("bbs_msg_sf", 0)})
    add_sum("mail", ("mail_in", "mail_out", "mail_rx"),
            {"in": t_counts.get("mail_in", 0),
             "out": t_counts.get("mail_out", 0),
             "rx": t_counts.get("mail_rx", 0)})
    if app.cfg.getbool("meshcom", "enabled", False):
        add_sum("mesh_live", ("mesh_live",))
    if radio and _has_hamnet_server(app):
        hn = snap["hamnet"]
        rows.append({
            "key": "hamnet",
            "today": hn["today"],
            "yesterday": hn["yesterday"],
            "series": hn["series"],
            "extra": {"online": _hamnet_online_count(app)},
        })
    if radio:
        add_sum("beacons", ("beacons",))
    return {"days": days, "rows": rows}


def stats(app, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    st = app.stats
    ways = configured_ways(app)
    hours = st.hours(now)
    rows = []
    totals = dict.fromkeys(ways + ["mail"], 0)
    for h in hours:
        row = {"start": h["start"]}
        for w in ways:
            row[w] = h[f"{w}_tx"] + h[f"{w}_rx"]
            totals[w] += row[w]
        row["mail"] = h["mail_in"] + h["mail_out"] + h["mail_rx"]
        totals["mail"] += row["mail"]
        rows.append(row)
    radio_total = sum(totals[w] for w in ways)
    share = {w: (round(100 * totals[w] / radio_total) if radio_total else 0) for w in ways}
    mail24 = {k: sum(h[f"mail_{k}"] for h in hours) for k in ("in", "out", "rx")}
    sf = None
    if app.cfg.getbool("web", "bbs_admin", False):
        try:
            from .sfadmin import sf_hud_summary
            sf = sf_hud_summary(app)
        except Exception:
            sf = None
    return {
        "updated": now,
        "ways": [{"key": w, "label": WAY_LABEL[w]} for w in ways],
        "hours": rows,
        "totals": totals,
        "share": share,
        "rings": {w: st.ring(w, now) for w in ways},
        "mail24": mail24,
        "daily": daily(app, now),
        "channels": [c for c in st.channels(now)
                     if any(x in ("free", "busy") for x in c["dcd"]) or c["snr"]],
        "alarm": alarm(app, now),
        "sf": sf,
        "since": st.started,
        "load_problem": st.load_problem if st.load_problem != "missing" else "",
    }


# -- Ampel --------------------------------------------------------------------------
def alarm(app, now: Optional[float] = None) -> dict:
    """Gruen = alle eingerichteten Wege in Ordnung, Gelb = eingeschraenkt,
    Rot = Fehler.  Gruende als Liste (englisch wie die Programmmeldungen,
    der Browser zeigt sie so an)."""
    now = time.time() if now is None else now
    reasons: list[dict] = []

    def add(level: str, text: str) -> None:
        reasons.append({"level": level, "text": text})

    started = getattr(getattr(app, "stats", None), "started", now)
    starting = now - started < START_GRACE
    if not app.simple_ui:
        for name, port in list(app.ports.items()):
            if not getattr(port, "running", False):
                add("yellow", f"Port {name} is off.")
                continue
            effective = (getattr(port, "effective_modem", "") or "").lower()
            if effective == "none":
                add("yellow", f"Port {name}: no modem active (frequency/mode not assigned).")
                continue
            transport = getattr(port, "transport", None)
            check = getattr(transport, "is_connected", None)
            if callable(check) and not check():
                modem = {"KW": "Mercury", "HAMNET": "HAMNET"}.get(port_kind(port),
                                                                  "Direwolf/KISS")
                if starting:
                    add("yellow", f"Port {name}: {modem} is starting.")
                else:
                    add("red", f"Port {name}: {modem} not reachable.")
    if app.cfg.getbool("meshcom", "enabled", False) and getattr(app, "meshcom", None) is None:
        add("red", "MeshCom is enabled but not running.")
    watch = getattr(app, "_hamnet_watch", None)
    if watch is not None and watch.enabled and not watch.available:
        add("red", "HAMNET not reachable.")
    gw = getattr(app, "mailgw", None)
    if gw is not None and getattr(gw.cfg, "exists", False):
        why = gw.disabled_reason
        if why:
            add("yellow", f"Internet mail gateway off: {why}.")
    try:
        retrying = app.store.count_retrying()
    except Exception:
        retrying = 0
    if retrying:
        add("yellow", f"{retrying} mail(s) in the queue with failed attempts.")
    web = getattr(app, "web", None)
    errors = [t for t in getattr(web, "errors", []) if now - t < WEB_ERROR_WINDOW]
    if errors:
        add("red", f"Web server: {len(errors)} error(s) in the last hour (see log).")
    level = "red" if any(r["level"] == "red" for r in reasons) else \
        "yellow" if reasons else "green"
    return {"level": level, "reasons": reasons}
