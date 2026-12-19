"""Sicherung der Mail-Datenbanken, Konfiguration und Zustaende beim Start
und taeglich.

Je Stand ein Ordner ``<backup>/JJJJMMTT-HHMMSS/`` mit ``mailbox.db``
(persoenliche Mails), ``bbs.db`` (Mailbox), ``bbs-files/`` (Anhaenge),
optional weiteren Datenbanken (z. B. ``mailgw.db``) sowie den Unterordnern
``config/`` (Konfigurationsdateien: INIs, ``meshpromo.txt``, Direwolf-
Konfigurationen, Web-Zertifikat/Schluessel) und ``state/``
(Zustandsdateien), jeweils mit restriktiven Rechten (700/600).

Ein neuer Stand entsteht nur, wenn sich am Inhalt der Datenbanken, den
Namen der Anhaenge, den Dateien in ``config/`` oder ``state/broadcasts.json``
etwas geaendert hat; die uebrigen Zustandsdateien werden bei jedem neuen
Stand mitgesichert, loesen aber keinen eigenen Stand aus.  Behalten werden
die letzten ``keep`` Staende.

Anhaenge werden nie veraendert, nur angelegt oder geloescht; sie werden
daher als harte Verknuepfung abgelegt (kein zusaetzlicher Platz), notfalls
kopiert.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path
from typing import Optional

STAMP_RE = re.compile(r"^\d{8}-\d{6}(-\d+)?$")
# Betriebszustand, der sich staendig aendert und keinen neuen Stand ausloest.
IGNORED_TABLES = {"radio_state", "stamps", "sync_state", "gw_state", "sqlite_sequence",
                  "mail_transfers", "img_sync_log"}
FILES = "bbs-files"
IMAGES_DIR = "images"
CONFIG_DIR = "config"
STATE_DIR = "state"
EXTRA_FINGERPRINT_DIRS = ("bbs-7plus", "received")


def _restrict_mode(path: Path, mode: int) -> None:
    """Rechte einschraenken (z. B. 700/600); unter Windows still ignorieren."""
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass


def _unique_name(name: str, used: set[str]) -> str:
    """Eindeutigen Namen liefern: ``name``, ``stem-2.suffix``, ``stem-3.suffix`` …"""
    if name not in used:
        used.add(name)
        return name
    stem, dot, suffix = name.rpartition(".")
    base = stem if dot else name
    ext = f".{suffix}" if dot else ""
    number = 2
    while True:
        candidate = f"{base}-{number}{ext}"
        if candidate not in used:
            used.add(candidate)
            return candidate
        number += 1


def _copy_group(files: tuple, target_dir: Path, log) -> None:
    """Vorhandene Dateien mit Rechten 600/700 nach target_dir kopieren.

    Gleichnamige Dateien (z. B. mehrere ``direwolf.conf``) werden unter
    einem eindeutigen Namen abgelegt.
    """
    created = False
    used: set[str] = set()
    for raw in files:
        if raw is None:
            continue
        src = Path(raw)
        try:
            if not src.is_file():
                continue
            if not created:
                target_dir.mkdir(exist_ok=True)
                _restrict_mode(target_dir, 0o700)
                created = True
            dst = target_dir / _unique_name(src.name, used)
            shutil.copy2(src, dst)
            _restrict_mode(dst, 0o600)
        except OSError as exc:
            if log:
                log.warning("backup: could not copy %s: %s", src, exc)
    if created and not any(target_dir.iterdir()):
        try:
            target_dir.rmdir()
        except OSError:
            pass


# ``-c <pfad>`` in einem Direwolf-Startbefehl; der Pfad darf in
# Anfuehrungszeichen stehen, Leerzeichen und Windows-Backslashes enthalten.
_DW_C_RE = re.compile(r'(?:^|\s)-c\s+(?:"([^"]*)"|\'([^\']*)\'|([^\s"\']+))')


def extract_direwolf_config(command: str) -> Optional[str]:
    """Pfad aus ``-c <pfad>`` eines Direwolf-Startbefehls, sonst ``None``."""
    if not command:
        return None
    match = _DW_C_RE.search(command)
    if not match:
        return None
    return match.group(1) or match.group(2) or match.group(3)


def _direwolf_commands(port) -> tuple[str, str]:
    """Startbefehle eines Ports, die Direwolf betreffen (primärer zuerst)."""
    modem = getattr(port, "modem", "")
    command = getattr(port, "command", "") or ""
    direwolf_command = getattr(port, "direwolf_command", "") or ""
    if modem == "direwolf":
        return (command, direwolf_command)
    return (direwolf_command, command)


def _resolve_config_path(raw: str, config_dir: Path) -> Path:
    """Pfad aus einem Startbefehl aufloesen (relative Pfade gegen config_dir)."""
    path = Path(os.path.expandvars(raw.strip())).expanduser()
    return path if path.is_absolute() else config_dir / path


def direwolf_config_paths(ports, config_dir: Path) -> list[Path]:
    """Direwolf-Konfigurationen fuer die Sicherung, vorhandene nur einmal.

    Je Port mit ``modem = direwolf`` oder ``auto`` der Pfad aus ``-c <pfad>``
    in ``direwolf_command``/``command``; ohne ``-c`` das ``direwolf.conf``
    neben der gnos.ini, falls vorhanden.
    """
    paths: list[Path] = []
    for port in ports:
        if getattr(port, "modem", "") not in ("direwolf", "auto"):
            continue
        path = None
        for command in _direwolf_commands(port):
            raw = extract_direwolf_config(command)
            if raw:
                path = _resolve_config_path(raw, config_dir)
                break
        if path is None:
            path = config_dir / "direwolf.conf"
        if path.is_file() and path not in paths:
            paths.append(path)
    return paths


def _link_or_copy_dir(src_dir: Path, dst_dir: Path) -> None:
    """Unveraenderliche Binaerdateien per Hardlink (sonst Kopie) sichern."""
    if not src_dir.is_dir():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    _restrict_mode(dst_dir, 0o700)
    for item in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if item.is_symlink() or not item.is_file():
            continue
        dst = dst_dir / item.name
        try:
            os.link(item, dst)
        except OSError:
            try:
                shutil.copy2(item, dst)
            except FileNotFoundError:
                pass               # im laufenden Betrieb geloescht


def _link_or_copy_tree(src_dir: Path, dst_dir: Path) -> None:
    """Ordner rekursiv per Hardlink (sonst Kopie) sichern."""
    if not src_dir.is_dir():
        return
    dst_dir.mkdir(parents=True, exist_ok=True)
    _restrict_mode(dst_dir, 0o700)
    for item in sorted(src_dir.iterdir(), key=lambda p: p.name):
        if item.is_symlink():
            continue
        if item.is_dir():
            _link_or_copy_tree(item, dst_dir / item.name)
        elif item.is_file():
            dst = dst_dir / item.name
            try:
                os.link(item, dst)
            except OSError:
                try:
                    shutil.copy2(item, dst)
                except FileNotFoundError:
                    pass


def _copy_database(source: Path, target: Path) -> None:
    """Konsistente Kopie ueber die SQLite-Sicherungsschnittstelle."""
    src = sqlite3.connect(str(source), timeout=10)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _hash_file(digest, path: Path) -> None:
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)


def _check_attachments(work: Path) -> None:
    bbs = work / "bbs.db"
    if bbs.is_file():
        conn = sqlite3.connect(str(bbs))
        try:
            columns = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
            if "att_file" in columns:
                for (name,) in conn.execute("SELECT att_file FROM messages WHERE att_file <> ''"):
                    if Path(name).name != name or not (work / FILES / name).is_file():
                        raise OSError(f"attachment missing from backup: {name}")
        finally:
            conn.close()
    meta = work / IMAGES_DIR / "meta.json"
    if meta.is_file():
        for item in json.loads(meta.read_text(encoding="utf-8")).get("images", ()):
            if item.get("has_body"):
                name = str(item.get("id", "")) + ".bin"
                if Path(name).name != name or not (meta.parent / "bodies" / name).is_file():
                    raise OSError(f"media body missing from backup: {name}")


def _fingerprint(state: Path) -> str:
    """Inhalt eines Stands (Datenbankzeilen und Namen der Anhaenge)."""
    digest = hashlib.sha256()
    for path in sorted(state.glob("*.db")):
        digest.update(path.name.encode())
        conn = sqlite3.connect(str(path))
        try:
            tables = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            for table in tables:
                if table in IGNORED_TABLES:
                    continue
                digest.update(table.encode())
                quoted = '"' + table.replace('"', '""') + '"'
                for row in conn.execute(f'SELECT * FROM {quoted} ORDER BY rowid'):
                    digest.update(repr(row).encode("utf-8", "surrogateescape"))
        finally:
            conn.close()
    files = state / FILES
    if files.is_dir():
        for path in sorted(files.iterdir()):
            digest.update(b"files/" + path.name.encode("utf-8", "surrogateescape") + b"\x00")
            _hash_file(digest, path)
    img_bodies = state / IMAGES_DIR / "bodies"
    if img_bodies.is_dir():
        for path in sorted(img_bodies.iterdir()):
            digest.update(b"images/bodies/" + path.name.encode("utf-8", "surrogateescape") + b"\x00")
            _hash_file(digest, path)
    for name in EXTRA_FINGERPRINT_DIRS:
        extra = state / name
        if extra.is_dir():
            for path in sorted(extra.rglob("*")):
                if path.is_file():
                    digest.update(name.encode() + b"/" + path.relative_to(extra).as_posix().encode(
                        "utf-8", "surrogateescape") + b"\x00")
                    _hash_file(digest, path)
    cfg = state / CONFIG_DIR
    if cfg.is_dir():
        for path in sorted(cfg.iterdir()):
            if path.is_file():
                digest.update(b"config/" + path.name.encode("utf-8", "surrogateescape") + b"\x00")
                digest.update(path.read_bytes())
    bc = state / STATE_DIR / "broadcasts.json"
    if bc.is_file():
        digest.update(b"state/broadcasts.json\x00")
        digest.update(bc.read_bytes())
    return digest.hexdigest()


def states(backup_dir: Path) -> list[Path]:
    """Vorhandene Staende, aeltester zuerst."""
    if not backup_dir.is_dir():
        return []

    def order(path: Path):
        parts = path.name.split("-")
        return parts[0], parts[1], int(parts[2]) if len(parts) > 2 else 0

    return sorted((p for p in backup_dir.iterdir()
                   if p.is_dir() and STAMP_RE.match(p.name)), key=order)


def backup(backup_dir: Path, mailbox: Path, bbs_dir: Optional[Path] = None,
           keep: int = 20, log=None, now: Optional[float] = None,
           extra: tuple = (), config_files: tuple = (),
           state_files: tuple = (), images_dir: Optional[Path] = None,
           extra_dirs: tuple = ()) -> Optional[Path]:
    """Neuen Stand anlegen; ``None``, wenn nichts zu sichern war oder sich
    nichts geaendert hat.  Fehler werden nur gemeldet, nie weitergereicht:
    eine misslungene Sicherung darf den Start nicht verhindern."""
    if keep <= 0:
        return None
    # extra: weitere Datenbanken unter eigenem Namen (z. B. mailgw.db)
    sources = [p for p in (mailbox, bbs_dir / "bbs.db" if bbs_dir else None, *extra)
               if p is not None and p.is_file()]
    if not sources:
        return None
    work = None
    try:
        backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=".neu-", dir=backup_dir))
        for source in sources:
            name = ("bbs.db" if bbs_dir and source == bbs_dir / "bbs.db"
                    else source.name if source in extra else "mailbox.db")
            _copy_database(source, work / name)
            _restrict_mode(work / name, 0o600)
        if bbs_dir:
            _link_or_copy_dir(bbs_dir / "files", work / FILES)
        if images_dir and images_dir.is_dir():
            meta = images_dir / "meta.json"
            if meta.is_file():
                (work / IMAGES_DIR).mkdir(exist_ok=True)
                _restrict_mode(work / IMAGES_DIR, 0o700)
                shutil.copy2(meta, work / IMAGES_DIR / "meta.json")
                _restrict_mode(work / IMAGES_DIR / "meta.json", 0o600)
            _link_or_copy_dir(images_dir / "bodies", work / IMAGES_DIR / "bodies")
        for extra_src, extra_name in extra_dirs:
            if extra_name and Path(extra_src).is_dir():
                _link_or_copy_tree(Path(extra_src), work / str(extra_name))
        _check_attachments(work)
        _copy_group(config_files, work / CONFIG_DIR, log)
        _copy_group(state_files, work / STATE_DIR, log)
        existing = states(backup_dir)
        if existing:
            try:
                unchanged = _fingerprint(existing[-1]) == _fingerprint(work)
            except (OSError, sqlite3.Error):
                unchanged = False          # letzter Stand beschaedigt
            if unchanged:
                shutil.rmtree(work, ignore_errors=True)
                return None
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        target, number = backup_dir / stamp, 1
        while target.exists():
            number += 1
            target = backup_dir / f"{stamp}-{number}"
        work.rename(target)
        for old in states(backup_dir)[:-keep]:
            shutil.rmtree(old, ignore_errors=True)
        if log:
            log.info("mail databases saved to %s", target)
        return target
    except (OSError, sqlite3.Error, ValueError) as exc:
        if work is not None:
            shutil.rmtree(work, ignore_errors=True)
        if log:
            log.warning("backup of the mail databases failed: %s", exc)
        return None
