"""Sicheres Entpacken von Release-Archiven (``.tar.gz`` oder ``.zip``).

Regeln: keine absoluten Pfade, keine Laufwerksangaben (``C:``), kein ``..``,
keine Symlinks/Hardlinks/Geraete (tar), kein Backslash-Trick (zip).  Jedes
Ziel muss unter ``dest`` liegen.  Das Archiv hat genau EINEN obersten Ordner
(``gnos-ng-install/`` bzw. ``gnos-ng/``); dieser wird zurueckgegeben.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
import time
import zipfile
from pathlib import Path

_MAX_TOTAL = 2 * 1024 * 1024 * 1024  # 2 GiB
_MAX_ENTRIES = 50000


class ExtractError(Exception):
    """Das Archiv konnte nicht sicher entpackt werden."""


def _parts(name):
    return [p for p in re.split(r"[/\\]", name) if p not in ("", ".")]


def _check(name, reject_backslash):
    if reject_backslash and "\\" in name:
        raise ExtractError("invalid path")
    if name.startswith("/") or name.startswith("\\"):
        raise ExtractError("absolute path")
    if len(name) >= 2 and name[1] == ":":
        raise ExtractError("drive path")
    for part in re.split(r"[/\\]", name):
        if part == "..":
            raise ExtractError("path traversal")
    return name


def _is_under(path, root):
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _prepare_dest(dest):
    dest = Path(dest)
    if dest.exists():
        if not dest.is_dir():
            raise ExtractError("destination is not a directory")
        if any(dest.iterdir()):
            raise ExtractError("destination not empty")
    else:
        dest.mkdir(parents=True, exist_ok=True)
    return dest


def _apply_mode(target, mode):
    # Nur "0o755/0o644-artig", keine setuid/setgid/sticky.
    os.chmod(target, 0o755 if (mode & 0o111) else 0o644)


def _prepare_root(entries, dest, roots):
    roots = {r for r in roots if r}
    if len(roots) != 1:
        raise ExtractError("archive must have exactly one top-level folder")
    root_name = roots.pop()
    if not any(is_dir and rel == root_name for _m, rel, is_dir in entries):
        raise ExtractError("top-level is not a folder")
    dest_root = (dest / root_name).resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    return dest_root


def _extract_tar(archive, dest):
    dest = _prepare_dest(dest)
    with tarfile.open(archive, "r:gz") as tf:
        entries = []
        roots = set()
        for member in tf.getmembers():
            name = member.name
            if name in ("", "."):
                continue
            if member.isdir():
                rel = _check(name.rstrip("/"), reject_backslash=False)
                roots.add(_parts(rel)[0])
                entries.append((member, rel, True))
                continue
            if member.issym() or member.islnk() or member.ischr() \
                    or member.isblk() or member.isfifo():
                raise ExtractError("unsupported entry")
            if not member.isfile():
                raise ExtractError("unsupported entry")
            rel = _check(name, reject_backslash=False)
            roots.add(_parts(rel)[0])
            entries.append((member, rel, False))

        dest_root = _prepare_root(entries, dest, roots)
        total = 0
        count = 0
        for member, rel, is_dir in entries:
            count += 1
            if count > _MAX_ENTRIES:
                raise ExtractError("too many entries")
            target = (dest / rel).resolve()
            if target != dest_root and not _is_under(target, dest_root):
                raise ExtractError("path escapes destination")
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += member.size
            if total > _MAX_TOTAL:
                raise ExtractError("archive too large")
            target.parent.mkdir(parents=True, exist_ok=True)
            src = tf.extractfile(member)
            with src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 65536)
            _apply_mode(target, member.mode & 0o777)
        return dest_root


def _extract_zip(archive, dest):
    dest = _prepare_dest(dest)
    with zipfile.ZipFile(archive) as zf:
        entries = []
        roots = set()
        for info in zf.infolist():
            name = info.filename
            if not name:
                continue
            is_dir = name.endswith("/")
            rel = _check(name.rstrip("/") if is_dir else name,
                         reject_backslash=True)
            if not rel:
                continue
            roots.add(_parts(rel)[0])
            entries.append((info, rel, is_dir))

        dest_root = _prepare_root(entries, dest, roots)
        total = 0
        count = 0
        for info, rel, is_dir in entries:
            count += 1
            if count > _MAX_ENTRIES:
                raise ExtractError("too many entries")
            target = (dest / rel).resolve()
            if target != dest_root and not _is_under(target, dest_root):
                raise ExtractError("path escapes destination")
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            total += info.file_size
            if total > _MAX_TOTAL:
                raise ExtractError("archive too large")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 65536)
            _apply_mode(target, (info.external_attr >> 16) & 0o777)
        return dest_root


def safe_extract(archive, dest):
    """Entpackt ``archive`` nach ``dest``; Rueckgabe: oberster Ordner."""
    archive = Path(archive)
    if archive.name.endswith(".tar.gz"):
        return _extract_tar(archive, dest)
    if archive.name.endswith(".zip"):
        return _extract_zip(archive, dest)
    raise ExtractError("unsupported archive")


# -- Ordner an seinen Platz bringen (Windows: Virenscanner sperrt Dateien) --
#
# Befund DL1UDO 09.12.2026: Direkt nach dem Entpacken scheiterte das
# Umbenennen des Ordners mit WinError 5 (Zugriff verweigert), weil ein
# Virenscanner die frischen .exe/.dll noch offen hielt.  Deshalb: bis
# MOVE_WAIT Sekunden wiederholen, dann Kopieren statt Umbenennen; bleibt es
# gesperrt, die gesperrten Dateien ins Log und eine klare Meldung.

MOVE_WAIT = 30.0
_replace = os.replace          # in Tests ersetzbar
_copytree = shutil.copytree
_sleep = time.sleep
_clock = time.monotonic


class FolderLockedError(ExtractError):
    """Dateien im entpackten Ordner sind von einem anderen Programm gesperrt."""


def _err_text(exc):
    win = getattr(exc, "winerror", None)
    return (f"{type(exc).__name__} errno={getattr(exc, 'errno', None)} "
            f"winerror={win} {exc}")


def find_locked(folder, limit=5, budget=10.0):
    """Sucht Dateien, die sich nicht umbenennen lassen (offen gehalten).

    Benennt jede Datei kurz um und sofort zurueck; liefert hoechstens
    ``limit`` relative Pfade.  Bricht nach ``budget`` Sekunden ab.
    """
    folder = Path(folder)
    found = []
    end = _clock() + budget
    for dirpath, _dirs, files in os.walk(folder):
        for name in files:
            if len(found) >= limit or _clock() > end:
                return found
            path = Path(dirpath) / name
            probe = path.with_name(name + ".gnos-lockprobe")
            try:
                _replace(path, probe)
            except OSError as exc:
                found.append(f"{path.relative_to(folder)} ({_err_text(exc)})")
                continue
            try:
                _replace(probe, path)
            except OSError as exc:
                found.append(f"{path.relative_to(folder)} (probe stuck: {exc})")
    return found


def move_into_place(src, dst, log=None, wait=MOVE_WAIT):
    """Bringt den entpackten Ordner ``src`` nach ``dst``.

    1. Umbenennen, bei OSError bis ``wait`` s mit wachsendem Abstand erneut.
    2. Sonst Kopieren (Lesen ist trotz Scanner erlaubt), ``src`` wird
       danach so gut es geht entfernt.
    3. Scheitert auch das: ``FolderLockedError`` mit den gesperrten Dateien.
    Rueckgabe: ``"rename"`` oder ``"copy"``.
    """
    src, dst = Path(src), Path(dst)
    start = _clock()
    delay = 0.5
    attempt = 0
    last = None
    while True:
        attempt += 1
        try:
            _replace(src, dst)
            if log and attempt > 1:
                log.info("update: folder moved after %d attempts (%.1f s)",
                         attempt, _clock() - start)
            return "rename"
        except OSError as exc:
            last = exc
            if log:
                log.warning("update: rename %s -> %s blocked (attempt %d): %s",
                            src, dst, attempt, _err_text(exc))
        if _clock() - start + delay > wait:
            break
        _sleep(delay)
        delay = min(delay * 2, 4.0)
    if log:
        locked = find_locked(src)
        log.warning("update: rename still blocked after %.1f s; locked files: %s",
                    _clock() - start, "; ".join(locked) or "none found")
        log.info("update: copying %s -> %s instead of renaming", src, dst)
    try:
        _copytree(src, dst, symlinks=True)
    except (OSError, shutil.Error) as exc:
        shutil.rmtree(dst, ignore_errors=True)
        locked = find_locked(src)
        if log:
            log.error("update: copy failed: %s; locked files: %s",
                      _err_text(exc) if isinstance(exc, OSError) else exc,
                      "; ".join(locked) or "none found")
        hint = f" Locked: {locked[0]}." if locked else ""
        raise FolderLockedError(
            "files in the unpacked update are locked by another program "
            "(virus scanner, backup or sync tool?) - "
            f"{_err_text(last) if last else ''}.{hint} Nothing was changed. "
            "Please wait a minute and click 'Install update' again.") from exc
    shutil.rmtree(src, ignore_errors=True)
    if log:
        log.info("update: folder copied to %s (%.1f s)", dst, _clock() - start)
    return "copy"
