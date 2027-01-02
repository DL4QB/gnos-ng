"""Selbst-Update: Daten und Einstellungen auf die neue Version heben.

Dieses Modul laeuft immer mit dem Code der NEUEN Version (eigener Prozess
aus dem neuen Programmordner), damit es deren Datenbankschema und
Standardwerte kennt:

``check``  (beim Vorbereiten, alte Version laeuft noch): kopiert alle
           Datenbanken (SQLite-Backup-API, nur lesend) in einen Pruefordner,
           oeffnet die Kopien mit den Klassen der neuen Version (dabei laufen
           deren Migrationen), prueft ``PRAGMA integrity_check`` und dass
           keine Tabelle Zeilen verliert.  Scheitert das, wird das Update
           nicht angeboten - die echten Daten bleiben unberuehrt.
``apply``  (Neustart-Phase, nach der Sicherung, vor dem Umschalten):
           fehlende Schluessel der neuen Version in die gnos.ini eintragen
           (Werte werden nie geaendert) und die Versionsschritte ``STEPS``
           ausfuehren.  Scheitert das, bleibt die alte Version.

Die eigentlichen Datenbank-Migrationen (``ALTER TABLE``) fuehrt wie bisher
die neue Version beim Oeffnen aus.  Beim Ruecksprung schreibt der Waechter
die Sicherung zurueck, die alte Version sieht also nie ein neueres Schema.

Regel fuer kuenftige Versionen (VORGANGSSTAND 4.3): Was das Setup beim
Upgrade erledigt (neue Abschnitte, Umbenennungen, Standardwerte bestehender
Stationen), braucht hier einen Schritt in ``STEPS``.  Was nur mit
Administratorrechten geht (Pakete, Firewall, Dienste, udev), kann das
Selbst-Update nicht: dann ``SETUP_REQUIRED_BELOW`` setzen - Stationen
darunter bekommen den Hinweis, einmal das Setup zu benutzen.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

# Stationen mit einer Version kleiner als diese muessen einmal das Setup
# (Upgrade) benutzen; "" = keine Grenze.  Beispiel: "0.43.0".
SETUP_REQUIRED_BELOW = ""

MARK_ADDED = "; added by update to {version} (default values, change as needed)"


def _ver(v):
    try:
        return tuple(int(x) for x in str(v).split("."))
    except ValueError:
        return (0,)


# ---------------------------------------------------------------- Schritte
def _step_noop(ctx):
    """Platzhalter: 0.42.0 braucht ausser dem Nachtrag keine Schritte."""
    return "nothing to do"


def _swap_value(line: str, key: str, old: str, new: str):
    """Wert ``key = old`` in einer INI-Zeile durch ``new`` ersetzen.

    Liefert die geaenderte Zeile oder ``None``, wenn die Zeile nicht genau
    diesem Schluessel mit genau diesem Wert entspricht (Kommentar und
    Leerraum bleiben erhalten).
    """
    m = re.match(r"^(\s*" + re.escape(key) + r"\s*=\s*)(\S+)(.*)$",
                 line, re.IGNORECASE)
    if m and m.group(2) == old:
        return m.group(1) + new + m.group(3)
    return None


def _step_ax25_air(ctx):
    """UKW-AX.25-Ports: paclen 256 -> 200, t3_ms 30000 -> 180000.

    FX.25 (RS 255,239) schuetzt nur Rahmen, deren Info-Feld inkl. Kopf in
    200 Byte passt; T3 30 s belegte den 2400-Bd-Kanal im Leerlauf.  Nur
    Abschnitte ``[port:<name>]`` mit ``modem`` direwolf/auto/kiss und nur,
    wenn der Wert genau dem alten Standard entspricht (eigene Werte bleiben).
    Format, Kommentare, CRLF und Dateirechte bleiben erhalten.
    """
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    changes = []
    for section, (start, end, _keys) in _sections(lines).items():
        if section == "ax25":
            # Ports ohne eigene Angabe erben paclen/t3_ms aus [ax25]
            # (HAMNET setzt eigene Vorgaben, Mercury nutzt sie nicht).
            modem = "ax25"
        elif not section.startswith("port:"):
            continue
        else:
            modem = None
        for i in range(start, end):
            if modem == "ax25":
                break
            m = re.match(r"^\s*modem\s*=\s*(\S+)", lines[i], re.IGNORECASE)
            if m:
                modem = m.group(1).lower()
                break
        if modem not in ("ax25", "direwolf", "auto", "kiss"):
            continue
        for i in range(start, end):
            for key, old, new in (("paclen", "256", "200"),
                                  ("t3_ms", "30000", "180000")):
                swapped = _swap_value(lines[i], key, old, new)
                if swapped is not None and swapped != lines[i]:
                    lines[i] = swapped
                    changes.append(f"{section} {key} {old}->{new}")
                    break
    if not changes:
        return "nothing to do"
    text = nl.join(lines) + nl
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    return ", ".join(changes)


def _step_chat_relay_on(ctx):
    """[mesh_route] chat_relay = no auf yes setzen (0.47.78).

    Der 1:1-Chat nutzt standardmaessig die Relay-Knotenkette; alte Stationen
    im Pfad fallen automatisch auf via zurueck.  Fehlende Schluessel setzt
    der Nachtrag aus DEFAULTS (dort ebenfalls yes)."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("mesh_route")
    if not sec:
        return "nothing to do"
    changed = False
    for i in range(sec[0], sec[1]):
        swapped = _swap_value(lines[i], "chat_relay", "no", "yes")
        if swapped is not None:
            lines[i] = swapped
            changed = True
    if not changed:
        return "nothing to do"
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    return "chat_relay no->yes"


def _step_mesh_timing(ctx):
    """[mesh_route]: alte Standardzeiten durch die neuen ersetzen.

    hello_interval 180/300 -> 200, neighbor_valid 720/1200 -> 700, route_ttl
    720/1200 -> 700.  Nur Werte, die genau einem alten Standard entsprechen
    (eigene Werte bleiben); fehlende Schluessel setzt der Nachtrag.
    """
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("mesh_route")
    if not sec:
        return "nothing to do"
    changes = []
    table = (("hello_interval", ("180", "300"), "200"),
             ("neighbor_valid", ("720", "1200"), "700"),
             ("route_ttl", ("720", "1200"), "700"))
    for i in range(sec[0], sec[1]):
        for key, olds, new in table:
            for old in olds:
                swapped = _swap_value(lines[i], key, old, new)
                if swapped is not None:
                    lines[i] = swapped
                    changes.append(f"{key} {old}->{new}")
    if not changes:
        return "nothing to do"
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    return ", ".join(changes)


def _step_linux_service(ctx):
    """Linux: gnos-service.sh ausfuehrbar machen und start.sh (falls von
    setup.sh erzeugt) um --service ergaenzen."""
    if os.name == "nt":
        return "windows skipped"
    app_dir = Path(ctx.get("app_dir") or Path(__file__).resolve().parents[2])
    if (app_dir / ".git").exists():
        return "dev checkout untouched"
    notes = []
    svc_sh = app_dir / "gnos-service.sh"
    if svc_sh.is_file():
        try:
            mode = svc_sh.stat().st_mode & 0o777
            if (mode & 0o111) != 0o111:
                os.chmod(svc_sh, mode | 0o755)
                notes.append("chmod +x gnos-service.sh")
        except OSError as exc:
            notes.append(f"chmod skipped: {exc}")
    try:
        from .. import service as svc_mod
        changed, msg = svc_mod.patch_start_sh(app_dir)
        if changed:
            notes.append(msg)
    except Exception as exc:
        notes.append(f"start.sh skipped: {exc}")
    return ", ".join(notes) if notes else "nothing to do"


def _step_disable_internal_backup(ctx):
    """0.43.55: alte interne Start-Sicherung standardmaessig abschalten.

    Nur der bisherige Standardwert ``backup_keep = 20`` wird auf 0 gesetzt;
    eigene Werte bleiben erhalten.  Format, Kommentare, CRLF und Rechte
    bleiben wie bei den anderen Schritten erhalten.
    """
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    changes = []
    for section, (start, end, _keys) in _sections(lines).items():
        if section != "paths":
            continue
        for i in range(start, end):
            swapped = _swap_value(lines[i], "backup_keep", "20", "0")
            if swapped is not None and swapped != lines[i]:
                lines[i] = swapped
                changes.append("paths backup_keep 20->0")
    if not changes:
        return "nothing to do"
    text = nl.join(lines) + nl
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    return ", ".join(changes)


def _step_secure_web(ctx, restore_lan=False):
    from ..config import Config
    from ..web.server import is_loopback

    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    cfg = Config(path)
    if not cfg.getbool("web", "enabled", False):
        return "web disabled"
    host = cfg.get("web", "host", "0.0.0.0").strip() or "0.0.0.0"
    local = is_loopback(host)
    if local:
        if not restore_lan:
            return "local web listener"
        cfg.set("web", "host", "0.0.0.0")
    if not cfg.getbool("web", "https", True):
        cfg.set("web", "https", "yes")
    elif not local:
        return "network web listener already secured"
    cfg.save()
    if local:
        return "restored HTTPS access on the LAN"
    return "enabled HTTPS for the network listener"


def _step_restore_web_lan(ctx):
    # 0.43.43 konnte LAN-Bindungen auf Loopback umstellen. Die alte
    # Adresse ist danach nicht mehr in der INI rekonstruierbar.
    return _step_secure_web(ctx, restore_lan=_ver(ctx["from"]) >= _ver("0.43.43"))


# (Version, Beschreibung, Funktion(ctx) -> Meldung).  Ausgefuehrt werden alle
# Schritte mit  von < Version <= neu, in dieser Reihenfolge.  ctx: dict mit
# config (Path der gnos.ini), from, to, log (Funktion).
def _step_digipeat_on(ctx):
    """[ax25] digipeat = no -> yes (Betreiberentscheidung 19.12.2026: alle
    Stationen reichen 1:1-Verbindungen mit Via-Pfad weiter; Rundrufe
    wiederholt nur die Zentrale).  Nur der alte Standardwert ``no``;
    Kommentar und Format bleiben."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    changed = False
    for section, (start, end, _keys) in _sections(lines).items():
        if section != "ax25":
            continue
        for i in range(start, end):
            swapped = _swap_value(lines[i], "digipeat", "no", "yes")
            if swapped is not None and swapped != lines[i]:
                lines[i] = swapped
                changed = True
    if not changed:
        return "nothing to do"
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    return "ax25 digipeat no->yes"


def _step_presence_http_fallback(ctx):
    """[meshcom] presence_urls: defekte 0.47.34-0.47.36-Vorgabe ohne HTTP-
    Rueckfall wieder mit HTTP-Alternative fuer 192.68.17.26 versehen.
    Eigene Benutzerwerte bleiben unveraendert."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    old_val = "https://meshcom.oevsv.at/nodes.html, https://192.68.17.26/nodes.html"
    new_val = ("https://meshcom.oevsv.at/nodes.html | http://meshcom.oevsv.at/nodes.html, "
               "https://192.68.17.26/nodes.html | http://192.68.17.26/nodes.html")
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("meshcom")
    if not sec:
        return "no [meshcom] section"
    start, end, _keys = sec
    changed = False
    for i in range(start + 1, end):
        m = re.match(r"^(\s*presence_urls\s*=\s*)([^;#\r\n]*)(.*)$", lines[i], re.IGNORECASE)
        if m and m.group(2).strip() == old_val:
            lines[i] = m.group(1) + new_val + m.group(3)
            changed = True
            break
    if not changed:
        return "nothing to change"
    mode = path.stat().st_mode & 0o777
    trailing = nl if raw.endswith(("\n", "\r")) else ""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes((nl.join(lines) + trailing).encode("utf-8"))
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return "presence_urls updated"


def _step_presence_json(ctx):
    """[meshcom] presence_urls: alte Standard-HTML-Adressen auf nodes.json
    umstellen (Server 4.40).  Eigene Benutzerwerte bleiben unveraendert."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    old_full = ("https://meshcom.oevsv.at/nodes.html | http://meshcom.oevsv.at/nodes.html, "
                "https://192.68.17.26/nodes.html | http://192.68.17.26/nodes.html")
    old_34 = "https://meshcom.oevsv.at/nodes.html, https://192.68.17.26/nodes.html"
    old_oe = "https://meshcom.oevsv.at/nodes.html | http://meshcom.oevsv.at/nodes.html"
    old_dl = "https://192.68.17.26/nodes.html | http://192.68.17.26/nodes.html"
    new_full = ("https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, "
                "http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json")
    new_oe = ("https://meshcom.oevsv.at/nodes.json | "
              "http://meshcom.oevsv.at/nodes.json")
    new_dl = ("http://meshcom.hamnet.network/nodes.json | "
              "http://192.68.17.26/nodes.json")
    mapping = {old_full: new_full, old_34: new_full,
               old_oe: new_oe, old_dl: new_dl}
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("meshcom")
    if not sec:
        return "no [meshcom] section"
    start, end, _keys = sec
    changed = False
    for i in range(start + 1, end):
        m = re.match(r"^(\s*presence_urls\s*=\s*)([^;#\r\n]*)(.*)$", lines[i], re.IGNORECASE)
        if m:
            raw_val = m.group(2)
            new_val = mapping.get(raw_val.strip())
            if new_val is not None:
                trail = raw_val[len(raw_val.rstrip()):]
                lines[i] = m.group(1) + new_val + trail + m.group(3)
                changed = True
            break
    if not changed:
        return "nothing to change"
    mode = path.stat().st_mode & 0o777
    trailing = nl if raw.endswith(("\n", "\r")) else ""
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes((nl.join(lines) + trailing).encode("utf-8"))
    os.chmod(tmp, mode)
    os.replace(tmp, path)
    return "presence_urls updated to nodes.json"


def _step_clear_technik_default(ctx):
    """Alte bbs_sync.ini-Vorgabe (rubrics = Technik) bei Bestandsstationen leeren.

    Seit 0.47.30 legt GNOS neue bbs_sync.ini ohne abonnierte Rubrik an.  Bei
    aelteren Stationen steht noch die fruehere Vorgabe ``[bbs_sync]
    rubrics = Technik``; sie wird hier einmalig geleert, damit kein dauernder
    Rubrik-Abgleich mehr angefragt wird.  Eigene Listen (mehr als nur Technik)
    und die Weboberflaechen-Form ``[rubrics]`` bleiben unveraendert.  Format,
    Kommentare, Zeilenenden und Rechte bleiben erhalten.
    """
    cfg_path = Path(ctx["config"])
    path = cfg_path.resolve().parent / "bbs_sync.ini"
    if not path.is_file():
        return "no bbs_sync.ini"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sections = _sections(lines)
    if "rubrics" in sections:
        return "custom [rubrics] kept"
    sec = sections.get("bbs_sync")
    if not sec:
        return "nothing to do"
    start, end, _keys = sec
    changed = False
    for i in range(start + 1, end):
        m = re.match(r"^(\s*rubrics\s*=\s*)([^;#\r\n]*)(.*)$", lines[i], re.IGNORECASE)
        if not m:
            continue
        value = m.group(2).strip()
        tokens = [tok for tok in re.split(r"[,;\s]+", value) if tok]
        if len(tokens) == 1 and tokens[0].lower() == "technik":
            rest = m.group(3)
            suffix = (" " + rest.lstrip()) if rest.strip() else ""
            lines[i] = m.group(1).rstrip() + suffix
            changed = True
    if not changed:
        return "nothing to do"
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    return "old default rubric Technik removed"


def _step_pickup_hold_168(ctx):
    """[meshcom] pickup_hold: alte Werte 72 (3 Tage, Standard) und 720
    (30 Tage, Zentrale) auf 168 (7 Tage) setzen (Betreiberentscheidung
    26.12.2026: MeshCom-Abholhinweis-Mails nach 7 Tagen ohne Zustellung
    verwerfen, ohne Rueckmeldung an den Absender).  Eigene Werte bleiben."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("meshcom")
    if not sec:
        return "nothing to do"
    changes = []
    for i in range(sec[0], sec[1]):
        for old in ("72", "720"):
            swapped = _swap_value(lines[i], "pickup_hold", old, "168")
            if swapped is not None:
                lines[i] = swapped
                changes.append(f"pickup_hold {old}->168")
                break
    if not changes:
        return "nothing to do"
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    return ", ".join(changes)


def _step_hello_max_hamnet_1200(ctx):
    """0.47.92: [mesh_route] hello_max_hamnet alten Standard 3600 auf 1200 s
    senken (offline Stationen sollen nicht viele Stunden in den Tabellen
    bleiben); eigene Werte bleiben unveraendert."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("mesh_route")
    if not sec:
        return "nothing to do"
    changes = []
    for i in range(sec[0], sec[1]):
        swapped = _swap_value(lines[i], "hello_max_hamnet", "3600", "1200")
        if swapped is not None:
            lines[i] = swapped
            changes.append("hello_max_hamnet 3600->1200")
            break
    if not changes:
        return "nothing to do"
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    return ", ".join(changes)


def _step_chat_timeout_3600(ctx):
    """[station] chat_timeout: alten Standard 900 s (15 min) auf 3600 s
    (60 min) setzen (Betreiberentscheidung 27.12.2026: offener Chat soll
    erst nach einer Stunde ohne Nutzdaten getrennt werden).  Eigene Werte
    bleiben unveraendert."""
    path = Path(ctx["config"])
    if not path.is_file():
        return "no config"
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    sec = _sections(lines).get("station")
    if not sec:
        return "nothing to do"
    changes = []
    for i in range(sec[0], sec[1]):
        swapped = _swap_value(lines[i], "chat_timeout", "900", "3600")
        if swapped is not None:
            lines[i] = swapped
            changes.append("chat_timeout 900->3600")
            break
    if not changes:
        return "nothing to do"
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(nl.join(lines) + nl)
    try:
        os.chmod(tmp, path.stat().st_mode & 0o777)
    except OSError:
        pass
    os.replace(tmp, path)
    return ", ".join(changes)


STEPS = [
    ("0.42.0", "self-update support", _step_noop),
    ("0.42.6", "AX.25 air defaults", _step_ax25_air),
    ("0.43.38", "Linux system service helper", _step_linux_service),
    ("0.43.44", "HTTPS for network access", _step_secure_web),
    ("0.43.46", "Restore HTTPS access on the LAN", _step_restore_web_lan),
    ("0.43.55", "Disable internal backup by default", _step_disable_internal_backup),
    # Auch Stationen, die 0.43.55 ueber die Windows-Uebernahme ohne Migration
    # bezogen haben, ziehen backup_keep = 20 hier sicher nach.
    ("0.43.56", "Ensure internal backup stays disabled", _step_disable_internal_backup),
    ("0.47.9", "Mesh routing timing defaults", _step_mesh_timing),
    ("0.47.29", "Digipeat on by default", _step_digipeat_on),
    ("0.47.37", "MeshCom presence HTTP fallback", _step_presence_http_fallback),
    ("0.47.42", "Clear old default Technik BBS subscription", _step_clear_technik_default),
    ("0.47.78", "1:1 chat relay on by default", _step_chat_relay_on),
    ("0.47.82", "MeshCom presence nodes.json", _step_presence_json),
    ("0.47.83", "MeshCom pickup hold 7 days", _step_pickup_hold_168),
    ("0.47.84", "Chat timeout 1 hour", _step_chat_timeout_3600),
    ("0.47.92", "Mesh routing HAMNET HELLO max 1200 s",
     _step_hello_max_hamnet_1200),
]


# ------------------------------------------------------------- INI-Nachtrag
def _sections(lines):
    """{abschnitt_klein: (start, end, {schluessel_klein})} der INI-Zeilen."""
    out = {}
    cur = None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if cur:
                out[cur][1] = i
            cur = s[1:-1].strip().lower()
            out.setdefault(cur, [i, len(lines), set()])
            out[cur][0] = i
            out[cur][1] = len(lines)
            continue
        if cur and s and not s.startswith((";", "#")) and "=" in s:
            out[cur][2].add(s.split("=", 1)[0].strip().lower())
    return {k: tuple(v) for k, v in out.items()}


def backfill_ini(path: Path, version: str, defaults=None) -> list:
    """Fehlende Schluessel aus DEFAULTS eintragen.  Werte und Kommentare
    bleiben, Port-Abschnitte werden nicht angefasst.  Rueckgabe: Liste
    ``abschnitt.schluessel`` der ergaenzten Eintraege."""
    if defaults is None:
        from ..config import DEFAULTS as defaults
    path = Path(path)
    # binaer lesen: read_text wuerde \r\n schon in \n wandeln
    raw = path.read_bytes().decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    lines = raw.splitlines()
    added = []
    mark = MARK_ADDED.format(version=version)
    for section, values in defaults.items():
        info = _sections(lines)
        if section.lower() in info:
            start, end, present = info[section.lower()]
            missing = [(k, v) for k, v in values.items() if k.lower() not in present]
            if not missing:
                continue
            at = end
            while at > start + 1 and not lines[at - 1].strip():
                at -= 1
            block = [mark] + [f"{k} = {v}" for k, v in missing]
            lines[at:at] = block
        else:
            missing = list(values.items())
            if lines and lines[-1].strip():
                lines.append("")
            lines += [f"[{section}]", mark] + [f"{k} = {v}" for k, v in missing]
        added += [f"{section}.{k}" for k, _v in missing]
    if not added:
        return []
    text = nl.join(lines) + nl
    mode = None
    try:
        mode = path.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".gnos-update")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    os.replace(tmp, path)
    return added


# ------------------------------------------------------------ Datenbanken
def database_paths(config_file: Path) -> dict:
    """{name: Path} aller Datenbanken der Station (nur vorhandene)."""
    from ..config import Config
    cfg = Config(config_file)
    mailbox = Path(cfg.mailbox_path)
    out = {"mailbox.db": mailbox,
           "mailgw.db": mailbox.parent / "mailgw.db",
           "bbs.db": Path(cfg.bbs_data_dir) / "bbs.db",
           "images.db": mailbox.parent / "images" / "images.db",
           "aprs.db": mailbox.parent / "aprs.db"}
    return {k: v for k, v in out.items() if v.is_file()}


def _copy_db(src: Path, dst: Path) -> None:
    """Konsistente Kopie einer (evtl. gerade benutzten) SQLite-Datenbank."""
    uri = "file:" + src.resolve().as_posix() + "?mode=ro"
    s = sqlite3.connect(uri, uri=True, timeout=30)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
        finally:
            d.close()
    finally:
        s.close()


def _counts(path: Path) -> dict:
    con = sqlite3.connect(str(path))
    try:
        names = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {n: con.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}
    finally:
        con.close()


def _integrity(path: Path) -> str:
    con = sqlite3.connect(str(path))
    try:
        return str(con.execute("PRAGMA integrity_check").fetchone()[0])
    finally:
        con.close()


def _open_with_new_code(name: str, path: Path) -> None:
    if name == "mailbox.db":
        from ..mail import MailStore
        store = MailStore(path)
    elif name == "bbs.db":
        from ..mailbox_box.store import BoxStore
        store = BoxStore(path.parent, seed=False)
    elif name == "mailgw.db":
        from ..mailgw.queue import GatewayQueue
        store = GatewayQueue(path)
    elif name == "images.db":
        from ..imagesync import ImageBoardStore
        store = ImageBoardStore(path.parent)
    elif name == "aprs.db":
        from ..aprs.store import AprsStore
        store = AprsStore(path)
    else:
        return
    close = getattr(store, "close", None)
    if callable(close):
        close()


def check_databases(config_file: Path, tmp: Path) -> dict:
    """Probelauf der Datenbank-Migration an Kopien.  Rueckgabe: Bericht
    ``{"ok": bool, "databases": {...}, "error": str}``."""
    report = {"ok": True, "databases": {}, "error": ""}
    for name, src in database_paths(config_file).items():
        entry = {"path": str(src)}
        report["databases"][name] = entry
        work = tmp / name.replace(".db", "")
        work.mkdir(parents=True, exist_ok=True)
        dst = work / name
        try:
            _copy_db(src, dst)
            before = _counts(dst)
            _open_with_new_code(name, dst)
            after = _counts(dst)
            integrity = _integrity(dst)
        except Exception as exc:                       # noqa: BLE001
            entry["error"] = f"{type(exc).__name__}: {exc}"
            report.update(ok=False, error=f"{name}: {entry['error']}")
            continue
        lost = {t: (n, after.get(t, 0)) for t, n in before.items() if after.get(t, 0) < n}
        entry.update(tables=len(after), rows=sum(after.values()), integrity=integrity)
        if integrity != "ok":
            report.update(ok=False, error=f"{name}: integrity check: {integrity}")
        elif lost:
            entry["lost"] = lost
            report.update(ok=False, error=f"{name}: rows lost in {', '.join(sorted(lost))}")
    return report


# ---------------------------------------------------------------- Ablauf
def setup_required(from_version: str) -> str:
    if SETUP_REQUIRED_BELOW and _ver(from_version) < _ver(SETUP_REQUIRED_BELOW):
        return (f"this update needs the setup once (stations older than "
                f"{SETUP_REQUIRED_BELOW}); please install it with the setup (upgrade)")
    return ""


def run_steps(config_file: Path, from_version: str, to_version: str, log=print,
              app_dir: Path | None = None) -> list:
    # Bewusst ohne Datenordner: Daten (Datenbanken, JSON) hebt die neue
    # Version selbst beim Oeffnen an.  Schritte aendern nur Einstellungen -
    # die liegen hier schon in der Kopie bzw. sind gesichert.
    ctx = {"config": Path(config_file), "from": from_version, "to": to_version,
           "log": log, "app_dir": app_dir or Path(__file__).resolve().parents[2]}
    done = []
    for version, title, func in STEPS:
        if _ver(from_version) < _ver(version) <= _ver(to_version):
            msg = func(ctx)
            log(f"step {version} ({title}): {msg}")
            done.append(version)
    return done


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="gnos_ng.updater.migrate")
    ap.add_argument("action", choices=("check", "apply"))
    ap.add_argument("--config", required=True)
    ap.add_argument("--from", dest="from_version", required=True)
    ap.add_argument("--to", dest="to_version", default="")
    ap.add_argument("--tmp", default="")
    ap.add_argument("--setup", action="store_true",
                    help="run as the setup/upgrade (ignore SETUP_REQUIRED_BELOW for apply)")
    ap.add_argument("--web-lan", action="store_true",
                    help="explicitly enable the HTTPS listener on the LAN")
    args = ap.parse_args(argv)
    from .. import __version__
    to_version = args.to_version or __version__
    cfg = Path(args.config)
    if args.action == "check":
        need = setup_required(args.from_version)
        if need:
            print(json.dumps({"ok": False, "error": need, "setup_required": True}))
            return 3
        if not cfg.is_file():
            print(json.dumps({"ok": True, "databases": {}, "note": "no config"}))
            print("migration check ok")
            return 0
        tmp = Path(args.tmp) if args.tmp else Path(tempfile.mkdtemp(prefix="gnos-migcheck-"))
        try:
            report = check_databases(cfg, tmp)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        print(json.dumps(report, indent=1))
        if not report["ok"]:
            return 1
        print("migration check ok")
        return 0
    # apply
    if not args.setup:
        need = setup_required(args.from_version)
        if need:
            print(json.dumps({"ok": False, "error": need, "setup_required": True}))
            return 3
    added = []
    if cfg.is_file():
        added = backfill_ini(cfg, to_version)
        print(f"config: {len(added)} new keys" + (f" ({', '.join(added)})" if added else ""))
    done = run_steps(cfg, args.from_version, to_version)
    if args.web_lan:
        from ..config import Config
        if not cfg.is_file():
            return 1
        station = Config(cfg)
        station.set("web", "enabled", "yes")
        station.set("web", "host", "0.0.0.0")
        station.set("web", "https", "yes")
        station.save()
        print("web: HTTPS enabled on the LAN")
    print(json.dumps({"added": added, "steps": done}))
    print("migration ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
