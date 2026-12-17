#!/usr/bin/env python3
"""Mails der alten DB0SEP-BBS (mbox-Dateien aus /var/mail) in die gnos-
Mailbox uebernehmen (Migration DB0SEP-1 -> CSL, siehe docs/MIGRATION-DB0SEP.md).

Nur Standardbibliothek; kein Teil der gnos-Laufzeit.  Ohne ``--apply`` wird
nichts geschrieben (Probelauf mit Plan).  gnos muss beim Schreiben beendet
sein.

- Eingabe: Verzeichnis mit je einer mbox-Datei pro Postfach, Dateiname =
  Rufzeichen (Kopie von /var/mail).  Leere Dateien und ``--skip`` (pi, root)
  werden uebergangen.
- Postfaecher dieser Station (``--own``, Standard db0sep) -> Posteingang
  (``received``, an ``--mesh-call``).
- Alle anderen -> Warteschlange (``queued``/``out``) an das Rufzeichen des
  Postfachs; Abholung per ``m?``, Abholhinweis wie bei jeder gnos-Mail.
- Ablagezeit = Zeitpunkt der Migration (Alter 0); das Originaldatum steht
  auf Wunsch als ``(JJJJ-MM-TT)`` vor dem Text.
- Je Empfaenger zuerst eine Info-Mail zur neuen Syntax (Absender
  ``--mesh-call``).
- Keine Hinweisflut: der erste Abholhinweis je Empfaenger ist gestaffelt
  (``next_attempt`` = Start + i * ``--slot``); ``m?`` liefert trotzdem sofort.
- Wiederholbar: Mail-IDs sind aus dem Original abgeleitet, vorhandene
  werden uebersprungen.  Vor dem Schreiben wird die Datenbank gesichert.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import email.header
import email.utils
import hashlib
import mailbox
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:
    sys.path.insert(0, str(HERE.parent))

INFO_SUBJECT = "DB0SEP BBS: new syntax"
INFO_TEXT = ("The DB0SEP mailbox has moved to a new system with a new syntax. "
             "Read mail: m? (w = more, del = delete). Send: m:CALL:subject:text. "
             "Details: https://qrz.com/db/db0sep")
_CALL_RE = re.compile(r"^(?=[A-Z0-9]*\d)(?=[A-Z0-9]*[A-Z])[A-Z0-9]{3,7}(-\d{1,2})?$")


@dataclass
class OldMail:
    box: str
    from_call: str
    subject: str
    body: str
    orig_ts: float
    msgid: str


@dataclass
class Plan:
    queue: dict = field(default_factory=dict)      # Empfaenger -> [OldMail]
    inbox: list = field(default_factory=list)      # [OldMail]
    skipped: list = field(default_factory=list)    # (Postfach, Grund)


def _dec(value) -> str:
    if value is None:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(str(value)))).strip()
    except Exception:
        return str(value).strip()


def _body(msg) -> str:
    if msg.is_multipart():
        parts = [p for p in msg.walk() if p.get_content_type() == "text/plain"]
        msg = parts[0] if parts else None
        if msg is None:
            return ""
    raw = msg.get_payload(decode=True) or b""
    charset = msg.get_content_charset() or "utf-8"
    try:
        text = raw.decode(charset, "replace")
    except LookupError:
        text = raw.decode("utf-8", "replace")
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").split("\n")]
    return "\n".join(lines).strip()


def _sender(msg) -> str:
    addr = email.utils.parseaddr(_dec(msg.get("From")))[1] or ""
    if not addr:
        addr = (msg.get_from() or "").split(" ")[0]
    return addr.split("@")[0].strip().upper()


def _orig_ts(msg) -> float:
    try:
        return email.utils.parsedate_to_datetime(msg.get("Date")).timestamp()
    except Exception:
        return 0.0


def read_boxes(mbox_dir: Path, skip: set[str], own: set[str]) -> Plan:
    plan = Plan()
    for path in sorted(p for p in mbox_dir.iterdir() if p.is_file()):
        box = path.name.upper()
        if box.lower() in skip:
            plan.skipped.append((box, "ausgelassen (--skip)"))
            continue
        if path.stat().st_size == 0:
            continue
        if not _CALL_RE.match(box):
            plan.skipped.append((box, "Postfachname ist kein Rufzeichen"))
            continue
        for msg in mailbox.mbox(str(path), create=False):
            sender = _sender(msg)
            subject = " ".join(_dec(msg.get("Subject")).split()) or "-"
            body = _body(msg)
            ts = _orig_ts(msg)
            if not _CALL_RE.match(sender):
                plan.skipped.append((box, f"Absender {sender!r} ungueltig ({subject})"))
                continue
            key = (msg.get("Message-Id") or f"{sender}|{ts}|{subject}|{body}").strip()
            h = hashlib.sha1(f"{box}|{key}".encode("utf-8")).hexdigest()[:8]
            mail = OldMail(box, sender, subject, body, ts,
                           f"{int(ts)}.{h}@{sender.lower()}")
            if box.lower() in own:
                plan.inbox.append(mail)
            else:
                plan.queue.setdefault(box, []).append(mail)
    for mails in plan.queue.values():
        mails.sort(key=lambda m: m.orig_ts)
    plan.inbox.sort(key=lambda m: m.orig_ts)
    return plan


def _with_date(mail: OldMail, orig_date: bool) -> str:
    if not orig_date or not mail.orig_ts:
        return mail.body
    stamp = _dt.datetime.fromtimestamp(mail.orig_ts).strftime("%Y-%m-%d")
    return f"({stamp}) {mail.body}" if mail.body else f"({stamp})"


def build_rows(plan: Plan, *, mesh_call: str, start: float, slot: int, first_delay: int,
               info: bool, info_subject: str, info_text: str,
               orig_date: bool) -> list[dict]:
    """Zeilen fuer die Tabelle messages in Einfuege-Reihenfolge."""
    rows: list[dict] = []
    seq = 0

    def created() -> float:
        nonlocal seq
        seq += 1
        return start + seq * 0.001

    for i, box in enumerate(sorted(plan.queue)):
        due = start + first_delay + i * slot
        if info:
            h = hashlib.sha1(f"info|{box}".encode()).hexdigest()[:8]
            rows.append(dict(msgid=f"migr.{h}@{mesh_call.lower()}", from_call=mesh_call,
                             to_call=box, subject=info_subject, body=info_text,
                             created=created(), state="queued", direction="out",
                             next_attempt=due))
        for mail in plan.queue[box]:
            rows.append(dict(msgid=mail.msgid, from_call=mail.from_call, to_call=box,
                             subject=mail.subject, body=_with_date(mail, orig_date),
                             created=created(), state="queued", direction="out",
                             next_attempt=due))
    for mail in plan.inbox:
        rows.append(dict(msgid=mail.msgid, from_call=mail.from_call, to_call=mesh_call,
                         subject=mail.subject, body=_with_date(mail, orig_date),
                         created=created(), state="received", direction="in",
                         next_attempt=0.0))
    return rows


def gnos_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-f", r"^python3? -m gnos_ng|gnos-ng\.exe"],
                             capture_output=True, text=True)
    except FileNotFoundError:
        return False
    return out.returncode == 0


def apply_rows(db: Path, rows: list[dict]) -> tuple[int, int, Path]:
    """Schreibt die Zeilen (eine Transaktion), vorhandene Mail-IDs werden
    uebersprungen.  Liefert (neu, schon_da, sicherung)."""
    from gnos_ng.mail import MailStore
    backup = db.with_name(db.name + time.strftime(".bak-migration-%Y%m%d-%H%M%S"))
    n = 1
    while backup.exists():
        n += 1
        backup = db.with_name(db.name + time.strftime(f".bak-migration-%Y%m%d-%H%M%S-{n}"))
    if db.exists():
        shutil.copy2(db, backup)
    MailStore(db).close()          # Schema anlegen bzw. ergaenzen
    con = sqlite3.connect(str(db))
    new = dup = 0
    try:
        con.execute("BEGIN IMMEDIATE")
        for r in rows:
            if con.execute("SELECT 1 FROM messages WHERE msgid=?", (r["msgid"],)).fetchone():
                dup += 1
                continue
            con.execute(
                """INSERT INTO messages (msgid, from_call, to_call, subject, body, created,
                                         state, direction, next_attempt)
                   VALUES (:msgid, :from_call, :to_call, :subject, :body, :created,
                           :state, :direction, :next_attempt)""", r)
            new += 1
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()
    return new, dup, backup


def report(plan: Plan, rows: list[dict], start: float) -> str:
    out = []
    n_queue = sum(len(v) for v in plan.queue.values())
    n_info = sum(1 for r in rows if r["msgid"].startswith("migr."))
    out.append(f"Warteschlange: {n_queue} Mails an {len(plan.queue)} Empfaenger, "
               f"{n_info} Info-Mails; Posteingang: {len(plan.inbox)} Mails")
    for box in sorted(plan.queue):
        due = next(r["next_attempt"] for r in rows if r["to_call"] == box)
        out.append(f"  {box:<9} {len(plan.queue[box])} Mail(s), erster Abholhinweis ab "
                   f"{time.strftime('%d.%m. %H:%M', time.localtime(due))} "
                   f"(+{int((due - start) // 60)} min)")
    for mail in plan.inbox:
        out.append(f"  Posteingang: {mail.from_call}: {mail.subject}")
    for box, why in plan.skipped:
        out.append(f"  uebergangen: {box}: {why}")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--mbox-dir", required=True, type=Path,
                    help="Verzeichnis mit mbox-Dateien (Name = Rufzeichen)")
    ap.add_argument("--db", required=True, type=Path, help="gnos mailbox.db")
    ap.add_argument("--mesh-call", default="DB0SEP-2",
                    help="Rufzeichen der Station im Mesh (Absender Info-Mail, Posteingang)")
    ap.add_argument("--own", default="db0sep",
                    help="Postfaecher dieser Station -> Posteingang (kommagetrennt)")
    ap.add_argument("--skip", default="pi,root", help="nicht uebernehmen (kommagetrennt)")
    ap.add_argument("--slot", type=int, default=900,
                    help="Abstand der ersten Abholhinweise je Empfaenger in s (900)")
    ap.add_argument("--first-delay", type=int, default=0,
                    help="erster Empfaenger frueestens nach s (0)")
    ap.add_argument("--no-info", action="store_true", help="keine Info-Mail")
    ap.add_argument("--info-subject", default=INFO_SUBJECT)
    ap.add_argument("--info-text", default=INFO_TEXT)
    ap.add_argument("--no-orig-date", action="store_true",
                    help="Originaldatum nicht vor den Text setzen")
    ap.add_argument("--start", type=float, default=None, help=argparse.SUPPRESS)
    ap.add_argument("--apply", action="store_true", help="wirklich schreiben")
    ap.add_argument("--force", action="store_true",
                    help="auch schreiben, wenn ein gnos-Prozess zu laufen scheint")
    a = ap.parse_args(argv)

    if not a.mbox_dir.is_dir():
        print(f"Verzeichnis fehlt: {a.mbox_dir}", file=sys.stderr)
        return 2
    mesh_call = a.mesh_call.strip().upper()
    if not _CALL_RE.match(mesh_call):
        print(f"--mesh-call ungueltig: {mesh_call}", file=sys.stderr)
        return 2
    split = lambda v: {x.strip().lower() for x in v.split(",") if x.strip()}
    plan = read_boxes(a.mbox_dir, split(a.skip), split(a.own))
    start = a.start if a.start is not None else time.time()
    rows = build_rows(plan, mesh_call=mesh_call, start=start, slot=max(0, a.slot),
                      first_delay=max(0, a.first_delay), info=not a.no_info,
                      info_subject=a.info_subject, info_text=a.info_text,
                      orig_date=not a.no_orig_date)
    print(report(plan, rows, start))
    if not a.apply:
        print("Probelauf - nichts geschrieben (mit --apply schreiben).")
        return 0
    if gnos_running() and not a.force:
        print("gnos scheint zu laufen - erst beenden (oder --force).", file=sys.stderr)
        return 3
    new, dup, backup = apply_rows(a.db, rows)
    print(f"Geschrieben: {new} neu, {dup} schon vorhanden. Sicherung: {backup}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
