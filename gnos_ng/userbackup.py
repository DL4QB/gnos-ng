"""Portables Benutzer-Backup und Wiederherstellung.

Ein Benutzer-Backup ist eine einzelne ZIP-Datei ``*.gnosbackup`` mit
Manifest, Pruefsummen und den verwalteten Konfigurations-, Daten- und
Zustandsdateien.  Die Datei ist plattformuebergreifend lesbar; beim
Einspielen werden die logischen Rollen in die aktiven Pfade der aktuellen
Installation abgebildet und verwaltete Pfadangaben in ``gnos.ini``
angepasst.

Das interne Start-Backup (``backup.py``) bleibt als schneller, lokaler
Stand erhalten.  Fuer die manuelle Sicherung wird der aktuelle Stand neu
erfasst; Datenbanken werden dabei ueber die SQLite-Sicherungsschnittstelle
konsistent kopiert.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import threading
import time
import zipfile
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from . import __version__
from .backup import direwolf_config_paths

FORMAT_VERSION = 1
SUFFIX = ".gnosbackup"
MANIFEST_NAME = "manifest.json"
STATUS_NAME = "restore-status.json"
PREFIX = "gnos-backup"

CONFIG_SUFFIXES = (".ini", ".conf", ".cfg", ".json", ".txt", ".pem", ".key",
                   ".crt", ".log")
DATA_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".json", ".jsonl", ".txt",
                 ".log", ".ini", ".conf", ".pem", ".key")
SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3")
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
# Automatisch erzeugte HTTPS-Dateien: die Vertrauensstellung gilt je
# Installation/Setup. Beim Einspielen bleiben die Dateien des Zielsystems
# erhalten, sonst bricht die bestehende Browser-Sitzung nach dem Neustart ab.
BUILTIN_TLS_NAMES = {"web-cert.pem", "web-key.pem", "web-ca.pem"}
ROLE_PREFIXES = ("config", "data", "bbs", "received", "logs")
SKIP_NAMES = {
    "gnos.lock", "web-restart-sessions.json", STATUS_NAME,
}
SKIP_PATTERNS = ("*.tmp", "*.part", "*.gnos-restore", "*.gnos-restore-old-*",
                 "*.part-*")
EXCLUDE_DIR_NAMES = {"backup", "updates", "backup-uploads", "__pycache__"}

_EXPORT_LOCK = threading.Lock()


class BackupError(Exception):
    """Benutzer-Backup oder Wiederherstellung nicht moeglich."""


def _mode(path: Path, default: int = 0o600) -> int:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return default


def _restrict(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except (OSError, NotImplementedError):
        pass


def _unique(name: str, used: set[str]) -> str:
    if name not in used:
        used.add(name)
        return name
    p = PurePosixPath(name)
    parent = str(p.parent)
    leaf = p.name
    stem, dot, suffix = leaf.rpartition(".")
    base = stem if dot else leaf
    ext = f".{suffix}" if dot else ""
    n = 2
    while True:
        cand_leaf = f"{base}-{n}{ext}"
        cand = cand_leaf if parent == "." else f"{parent}/{cand_leaf}"
        if cand not in used:
            used.add(cand)
            return cand
        n += 1


def _unique_basename(name: str, used: set[str]) -> str:
    name = PurePosixPath(name).name or "file"
    if name not in used:
        used.add(name)
        return name
    stem, dot, suffix = name.rpartition(".")
    base = stem if dot else name
    ext = f".{suffix}" if dot else ""
    n = 2
    while True:
        cand = f"{base}-{n}{ext}"
        if cand not in used:
            used.add(cand)
            return cand
        n += 1


def _skip_file(name: str) -> bool:
    low = name.lower()
    if name.startswith(".") or name in SKIP_NAMES:
        return True
    if low.endswith(SQLITE_SIDECARS):
        return True
    return any(fnmatch.fnmatch(low, pat) for pat in SKIP_PATTERNS)


def _walk_files(root: Path, *, skip_dirs: set[str] = frozenset(),
                suffix_filter: Optional[tuple] = None, recursive: bool = True):
    """Regulaere Dateien unter root in stabiler Reihenfolge."""
    if not root.is_dir():
        return
    if not recursive:
        try:
            entries = sorted(root.iterdir(), key=lambda p: p.name)
        except OSError:
            return
        for item in entries:
            if item.is_dir() or item.is_symlink() and not item.is_file():
                continue
            if not item.is_file():
                continue
            if _skip_file(item.name):
                continue
            if suffix_filter is not None and item.suffix.lower() not in suffix_filter:
                continue
            yield item, item.name
        return
    for current, dirs, files in os.walk(root):
        folder = Path(current)
        rel_dir = folder.relative_to(root)
        dirs[:] = sorted(
            d for d in dirs
            if d not in skip_dirs and not d.startswith(".")
            and not (folder / d).is_symlink()
            and not any(fnmatch.fnmatch(d.lower(), pat) for pat in SKIP_PATTERNS)
        )
        for name in sorted(files):
            path = folder / name
            if path.is_symlink() or not path.is_file():
                continue
            if _skip_file(name):
                continue
            if suffix_filter is not None and path.suffix.lower() not in suffix_filter:
                continue
            rel = (rel_dir / name).as_posix() if str(rel_dir) != "." else name
            yield path, rel


def _is_sqlite(path: Path) -> bool:
    if path.suffix.lower() not in SQLITE_SUFFIXES:
        return False
    try:
        with path.open("rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def _expand_path(raw: str, base: Path, fallback: Path | None = None) -> Path:
    text = (raw or "").strip()
    if not text:
        if fallback is not None:
            return fallback
        text = str(base)
    p = Path(os.path.expandvars(os.path.expanduser(text)))
    if not p.is_absolute():
        p = base / p
    return Path(os.path.normpath(str(p)))


def _config_path_value(cfg, section: str, key: str) -> str:
    try:
        return cfg.cp.get(section, key, raw=True) or ""
    except Exception:
        return ""


def _cfg_roots(cfg) -> dict:
    cfg_path = Path(cfg.path).expanduser()
    cfg_dir = cfg_path.parent.resolve()
    mailbox = Path(cfg.mailbox_path).expanduser()
    data_dir = mailbox.parent.resolve()
    bbs_dir = Path(cfg.bbs_data_dir).expanduser().resolve()
    recv_raw = cfg.get("files", "receive_dir", "").strip()
    recv = _expand_path(recv_raw, cfg_dir, data_dir / "received")
    log_path = Path(cfg.log_path).expanduser()
    log_dir = log_path.parent.resolve()
    log_path = Path(os.path.normpath(str(log_dir / log_path.name)))
    try:
        room = Path(cfg.room_history_path).expanduser()
        room = Path(os.path.normpath(str(room if room.is_absolute() else cfg_dir / room)))
    except Exception:
        room = cfg_dir / "convers_room.log"
    cert_raw = cfg.get("web", "cert_file", "").strip()
    key_raw = cfg.get("web", "key_file", "").strip()
    cert = _expand_path(cert_raw, cfg_dir) if cert_raw else None
    key = _expand_path(key_raw, cfg_dir) if key_raw else None
    stream_raw = cfg.get("meshcom", "stream_file", "").strip()
    stream = _expand_path(stream_raw, cfg_dir) if stream_raw else None
    backup_dir = Path(cfg.backup_dir).expanduser().resolve()
    export_raw = cfg.get("paths", "backup_export_dir", "").strip()
    export_dir = _expand_path(export_raw, cfg_dir) if export_raw else cfg.backup_export_dir
    program_dir = Path(__file__).resolve().parent.parent
    return {
        "config_path": cfg_path,
        "config_dir": cfg_dir,
        "mailbox": mailbox.resolve() if mailbox.exists() else Path(os.path.normpath(str(mailbox))),
        "data_dir": data_dir,
        "bbs_dir": bbs_dir,
        "receive_dir": Path(os.path.normpath(str(recv))),
        "log_path": log_path,
        "log_dir": log_dir,
        "images_dir": data_dir / "images",
        "room_history": Path(os.path.normpath(str(room))),
        "web_cert": cert,
        "web_key": key,
        "mesh_stream": stream,
        "backup_internal": backup_dir,
        "backup_export": export_dir,
        "program_dir": program_dir,
    }


def collect_inventory(cfg, include_logs: bool = True) -> dict:
    """Verwaltete Dateien mit logischen Rollen und Zielpfaden erfassen.

    Rueckgabe: ``{"roots": ..., "managed": ..., "entries": [...]}``.
    ``entries`` sind Dictionaries mit ``role``, ``rel``, ``arcname``,
    ``source`` und ``original``.
    """
    roots = _cfg_roots(cfg)
    cfg_dir = roots["config_dir"]
    data_dir = roots["data_dir"]
    bbs_dir = roots["bbs_dir"]
    recv_dir = roots["receive_dir"]
    log_dir = roots["log_dir"]
    entries: list[dict] = []
    seen: dict[Path, dict] = {}
    used: dict[str, set[str]] = {role: set() for role in ROLE_PREFIXES}

    def add(role: str, path: Path, rel: Optional[str] = None, *, original: Optional[Path] = None,
            must_exist: bool = True) -> Optional[dict]:
        path = Path(path)
        if must_exist and (not path.is_file()):
            return None
        try:
            resolved = path.resolve()
        except OSError:
            resolved = Path(os.path.abspath(str(path)))
        if resolved in seen:
            return seen[resolved]
        if rel is None:
            rel = path.name
        rel = PurePosixPath(str(rel).replace("\\", "/")).as_posix()
        if rel.startswith("/") or ".." in PurePosixPath(rel).parts:
            rel = PurePosixPath(path.name).as_posix()
        rel = _unique(rel, used[role])
        arcname = f"{role}/{rel}"
        entry = {
            "role": role,
            "rel": rel,
            "arcname": arcname,
            "source": path,
            "original": str(original if original is not None else path),
            "sqlite": _is_sqlite(path),
        }
        entries.append(entry)
        seen[resolved] = entry
        return entry

    def inside(path: Optional[Path], root: Path) -> Optional[str]:
        if path is None:
            return None
        try:
            return path.resolve().relative_to(root.resolve()).as_posix()
        except (ValueError, OSError):
            return None

    def add_named(role: str, path: Optional[Path], root: Optional[Path] = None) -> Optional[dict]:
        if path is None:
            return None
        rel = inside(path, root) if root is not None else None
        if rel is None:
            rel = path.name
        return add(role, path, rel, original=path)

    # Konfigurationsdateien (oberste Ebene des Konfigurationsordners).
    for path, rel in _walk_files(cfg_dir, suffix_filter=CONFIG_SUFFIXES, recursive=False):
        add("config", path, rel, original=path)

    # Explizit referenzierte Konfigurationsdateien ausserhalb des Ordners.
    explicit_cfg: list[Optional[Path]] = [
        roots["web_cert"], roots["web_key"],
        roots["room_history"],
        *direwolf_config_paths(cfg.ports(), cfg_dir),
    ]
    for path in explicit_cfg:
        if path is not None:
            add_named("config", path, cfg_dir)

    # Datenbanken und Zustandsdateien.
    mailbox_e = add_named("data", roots["mailbox"], data_dir)
    mheard_raw = cfg.get("paths", "mheard", "").strip()
    mheard_path = _expand_path(mheard_raw, cfg_dir, data_dir / "mheard.json") if mheard_raw else data_dir / "mheard.json"
    mheard_e = add_named("data", mheard_path, data_dir)

    for path, rel in _walk_files(data_dir, suffix_filter=DATA_SUFFIXES, recursive=False):
        if path.suffix.lower() == ".log" and not include_logs:
            continue
        add("data", path, rel, original=path)

    # Bilder (inklusive images.db, meta.json und Bodies).
    for path, rel in _walk_files(roots["images_dir"]):
        add("data", path, f"images/{rel}", original=path)

    # BBS-Datenordner (tmp/ sind unfertige Uploads).
    for path, rel in _walk_files(bbs_dir, skip_dirs={"tmp"}):
        add("bbs", path, rel, original=path)

    # Empfangene Dateien.
    for path, rel in _walk_files(recv_dir, skip_dirs={"tmp"}):
        add("received", path, rel, original=path)

    # Logdateien und Protokolle (optional, aber standardmaessig dabei).
    log_e = add_named("logs", roots["log_path"], log_dir) if include_logs else None
    if include_logs and log_dir.is_dir():
        for path, rel in _walk_files(log_dir):
            if path.suffix.lower() in (".log", ".gz", ".jsonl") or ".log." in path.name:
                add("logs", path, rel, original=path)

    # MeshCom-Streamdatei, falls konfiguriert.
    stream_e = add_named("data", roots["mesh_stream"], data_dir) if roots["mesh_stream"] else None

    # Konfigurationsordner-Dateien, die nur als externe Pfade referenziert sind.
    try:
        config_e = seen.get(Path(roots["config_path"]).resolve()) if roots["config_path"].exists() else None
    except OSError:
        config_e = None
    # managed: Originalwerte und Archivzuordnung fuer das Pfad-Remapping.
    managed = {
        "config": {"raw": str(cfg.path), "original": str(roots["config_path"]),
                   "arcname": config_e["arcname"] if config_e else "config/gnos.ini"},
        "mailbox": {"raw": _config_path_value(cfg, "paths", "mailbox"),
                    "original": str(roots["mailbox"]),
                    "arcname": mailbox_e["arcname"] if mailbox_e else None},
        "mheard": {"raw": _config_path_value(cfg, "paths", "mheard"),
                   "original": str(mheard_path),
                   "arcname": mheard_e["arcname"] if mheard_e else None},
        "log": {"raw": _config_path_value(cfg, "paths", "log"),
                "original": str(roots["log_path"]),
                "arcname": log_e["arcname"] if log_e else None},
        "receive_dir": {"raw": _config_path_value(cfg, "files", "receive_dir"),
                        "original": str(roots["receive_dir"])},
        "bbs_data_dir": {"raw": _config_path_value(cfg, "bbs", "data_dir"),
                         "original": str(roots["bbs_dir"])},
        "room_history": {"raw": _config_path_value(cfg, "convers", "room_history"),
                         "original": str(roots["room_history"]),
                         "arcname": (seen.get(roots["room_history"].resolve()) or {}).get("arcname")
                         if roots["room_history"].exists() else None},
        "web_cert": {"raw": _config_path_value(cfg, "web", "cert_file"),
                     "original": str(roots["web_cert"]) if roots["web_cert"] else "",
                     "arcname": (seen.get(roots["web_cert"].resolve()) or {}).get("arcname")
                     if roots["web_cert"] and roots["web_cert"].exists() else None},
        "web_key": {"raw": _config_path_value(cfg, "web", "key_file"),
                    "original": str(roots["web_key"]) if roots["web_key"] else "",
                    "arcname": (seen.get(roots["web_key"].resolve()) or {}).get("arcname")
                    if roots["web_key"] and roots["web_key"].exists() else None},
        "mesh_stream": {"raw": _config_path_value(cfg, "meshcom", "stream_file"),
                        "original": str(roots["mesh_stream"]) if roots["mesh_stream"] else "",
                        "arcname": stream_e["arcname"] if stream_e else None},
        "backup_dir": {"raw": _config_path_value(cfg, "paths", "backup_dir"),
                       "original": str(roots["backup_internal"])},
        "backup_export_dir": {"raw": _config_path_value(cfg, "paths", "backup_export_dir"),
                              "original": str(roots["backup_export"])},
    }
    root_info = {k: str(v) for k, v in roots.items() if v is not None}
    return {"roots": root_info, "managed": managed, "entries": entries}


def _sqlite_snapshot(source: Path, target: Path) -> None:
    src = sqlite3.connect(str(source), timeout=30)
    try:
        dst = sqlite3.connect(str(target))
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _hash_stream(stream, out=None) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    while True:
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        digest.update(chunk)
        if out is not None:
            out.write(chunk)
    return digest.hexdigest(), size


def _zip_add_file(zf: zipfile.ZipFile, arcname: str, source: Path, mode: int,
                  scratch: Optional[Path] = None) -> tuple[str, int]:
    """Datei in das ZIP schreiben und dabei SHA-256/Groesse berechnen."""
    info = zipfile.ZipInfo(arcname, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = (mode & 0xFFFF) << 16
    info.create_system = 3
    with zf.open(info, "w") as out:
        if source.suffix.lower() in SQLITE_SUFFIXES and _is_sqlite(source):
            if scratch is None:
                raise BackupError("internal error: no scratch directory")
            snap = scratch / "snapshot.db"
            try:
                _sqlite_snapshot(source, snap)
                with snap.open("rb") as inp:
                    return _hash_stream(inp, out)
            finally:
                snap.unlink(missing_ok=True)
        with source.open("rb") as inp:
            return _hash_stream(inp, out)
    return "", 0


def _write_manifest(zf: zipfile.ZipFile, manifest: dict) -> None:
    raw = json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode("utf-8")
    info = zipfile.ZipInfo(MANIFEST_NAME, date_time=time.localtime()[:6])
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o600 << 16
    info.create_system = 3
    with zf.open(info, "w") as out:
        out.write(raw)


def export_backup(cfg, dest_dir: Optional[Path | str] = None, *,
                  include_logs: bool = True, now: Optional[float] = None,
                  log=None, progress: Optional[Callable[[str], None]] = None,
                  prefix: str = PREFIX) -> dict:
    """Vollstaendiges Benutzer-Backup erzeugen und Pfad zurueckgeben."""
    if not _EXPORT_LOCK.acquire(blocking=False):
        raise BackupError("a backup is already running")
    tmp_path: Optional[Path] = None
    scratch_dir: Optional[Path] = None
    try:
        target_dir = Path(dest_dir).expanduser() if dest_dir is not None else Path(cfg.backup_export_dir)
        target_dir = target_dir.resolve() if target_dir.exists() else Path(os.path.abspath(str(target_dir)))
        try:
            target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            _restrict(target_dir, 0o700)
        except OSError as exc:
            raise BackupError(f"backup folder cannot be created: {target_dir}: {exc}") from exc
        if not target_dir.is_dir():
            raise BackupError(f"backup target is not a folder: {target_dir}")
        if progress:
            progress("collecting")
        inv = collect_inventory(cfg, include_logs=include_logs)
        entries = inv["entries"]
        if not entries:
            raise BackupError("no data to back up")
        stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(now))
        base = f"{prefix}-{__version__}-{stamp}"
        final = target_dir / f"{base}{SUFFIX}"
        n = 2
        while final.exists():
            final = target_dir / f"{base}-{n}{SUFFIX}"
            n += 1
        tmp_path = target_dir / f".{final.name}.{os.getpid()}.part"
        scratch_dir = Path(tempfile.mkdtemp(prefix=".gnos-backup-", dir=str(target_dir)))
        manifest = {
            "format": FORMAT_VERSION,
            "manifest_version": 1,
            "app_version": __version__,
            "platform": "windows" if os.name == "nt" else "linux",
            "created": time.time() if now is None else float(now),
            "roots": inv["roots"],
            "managed": inv["managed"],
            "files": [],
        }
        fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        try:
            stream = os.fdopen(fd, "wb")
        except Exception:
            os.close(fd)
            raise
        try:
            with stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                total = len(entries)
                for index, entry in enumerate(entries, 1):
                    source = Path(entry["source"])
                    if not source.is_file():
                        if source.suffix.lower() in SQLITE_SUFFIXES:
                            raise BackupError(f"database missing during backup: {source}")
                        if log:
                            log.warning("backup: file disappeared: %s", source)
                        continue
                    if progress:
                        progress(f"file {index}/{total}")
                    mode = _mode(source) or 0o600
                    digest, size = _zip_add_file(zf, entry["arcname"], source, mode,
                                                 scratch_dir)
                    item = {k: entry[k] for k in ("arcname", "role", "rel", "original")}
                    item.update(sha256=digest, size=size, mode=mode,
                                sqlite=bool(entry.get("sqlite")))
                    manifest["files"].append(item)
                manifest["counts"] = {
                    "files": len(manifest["files"]),
                    "bytes": sum(item["size"] for item in manifest["files"]),
                    "databases": sum(1 for item in manifest["files"] if item["sqlite"]),
                }
                _write_manifest(zf, manifest)
            os.replace(tmp_path, final)
            tmp_path = None
            _restrict(final, 0o600)
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
        if log:
            log.info("backup: created %s (%d files, %d bytes)", final,
                     manifest["counts"]["files"], manifest["counts"]["bytes"])
        return {
            "ok": True,
            "path": str(final),
            "name": final.name,
            "folder": str(target_dir),
            "size": final.stat().st_size,
            "created": manifest["created"],
            "version": __version__,
            "platform": manifest["platform"],
            "files": manifest["counts"]["files"],
            "bytes": manifest["counts"]["bytes"],
            "databases": manifest["counts"]["databases"],
        }
    except BackupError:
        raise
    except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile) as exc:
        raise BackupError(str(exc)) from exc
    finally:
        if scratch_dir is not None:
            shutil.rmtree(scratch_dir, ignore_errors=True)
        _EXPORT_LOCK.release()


# ------------------------------------------------------------------ Lesen/Pruefen
def _safe_arcname(name: str) -> bool:
    if not name or "\\" in name or name.startswith("/") or "\x00" in name:
        return False
    p = PurePosixPath(name)
    if p.is_absolute() or any(part in ("", ".", "..") for part in p.parts):
        return False
    if len(p.parts) < 2 or p.parts[0] not in ROLE_PREFIXES:
        return False
    return True


def _version_tuple(value: str) -> tuple:
    try:
        parts = []
        for part in str(value).strip().split("."):
            m = re.match(r"^(\d+)", part)
            if not m:
                raise ValueError
            parts.append(int(m.group(1)))
        return tuple(parts) if parts else (0,)
    except ValueError:
        return (0,)


def read_manifest(path: Path | str) -> dict:
    """Manifest lesen und formal pruefen (ohne Dateien zu entpacken)."""
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if len(names) != len(set(names)):
                raise BackupError("archive contains duplicate entries")
            if MANIFEST_NAME not in names:
                raise BackupError("manifest missing")
            info = zf.getinfo(MANIFEST_NAME)
            if info.file_size > 4 * 1024 * 1024:
                raise BackupError("manifest too large")
            raw = zf.read(info)
    except BackupError:
        raise
    except (OSError, zipfile.BadZipFile, KeyError) as exc:
        raise BackupError(f"archive not readable: {exc}") from exc
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise BackupError("manifest invalid") from exc
    if not isinstance(manifest, dict):
        raise BackupError("manifest invalid")
    fmt = manifest.get("format")
    if fmt != FORMAT_VERSION:
        raise BackupError(f"unsupported backup format: {fmt!r}")
    version = manifest.get("app_version")
    if not isinstance(version, str) or not version:
        raise BackupError("backup version missing")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise BackupError("backup contains no files")
    seen = set()
    for item in files:
        if not isinstance(item, dict):
            raise BackupError("manifest file entry invalid")
        arcname = item.get("arcname")
        if not isinstance(arcname, str) or not _safe_arcname(arcname):
            raise BackupError(f"unsafe path in archive: {arcname!r}")
        if arcname in seen:
            raise BackupError(f"duplicate archive path: {arcname}")
        seen.add(arcname)
        if not isinstance(item.get("sha256"), str) or len(item["sha256"]) != 64:
            raise BackupError(f"checksum missing: {arcname}")
        if not isinstance(item.get("size"), int) or item["size"] < 0:
            raise BackupError(f"size invalid: {arcname}")
    if not isinstance(manifest.get("managed"), dict) or not isinstance(manifest.get("roots"), dict):
        raise BackupError("manifest roots or managed paths missing")
    return manifest


def check_compatibility(manifest: dict, installed: Optional[str] = None) -> tuple[bool, str]:
    installed = installed or __version__
    backup_version = str(manifest.get("app_version", ""))
    bver = _version_tuple(backup_version)
    iver = _version_tuple(installed)
    if bver > iver:
        return False, "newer_version"
    if bver < iver:
        return False, "older_version"
    return True, ""


def inspect_archive(path: Path | str, installed: Optional[str] = None) -> dict:
    """Kurzinfo fuer Anzeige/Auswahl; prueft Manifest und Version."""
    path = Path(path)
    out = {"name": path.name, "path": str(path), "valid": False, "error": ""}
    try:
        manifest = read_manifest(path)
    except BackupError as exc:
        out["error"] = str(exc)
        return out
    ok, error = check_compatibility(manifest, installed)
    out.update({
        "valid": ok,
        "error": error,
        "version": manifest.get("app_version", ""),
        "platform": manifest.get("platform", ""),
        "created": manifest.get("created", 0.0),
        "files": len(manifest.get("files", [])),
        "bytes": sum(int(x.get("size", 0)) for x in manifest.get("files", [])),
        "format": manifest.get("format"),
    })
    try:
        out["size"] = path.stat().st_size
        out["mtime"] = path.stat().st_mtime
    except OSError:
        pass
    return out


def list_backups(directory: Path | str, *, compatible_only: bool = False,
                 installed: Optional[str] = None) -> list[dict]:
    """Vorhandene Backup-Dateien in einem Ordner auflisten, neueste zuerst.

    Mit ``compatible_only`` werden Sicherungen anderer GNOS-Versionen
    ausgeblendet; angezeigt werden nur Sicherungen der installierten Version.
    """
    directory = Path(directory)
    if not directory.is_dir():
        return []
    items = []
    try:
        files = [p for p in directory.iterdir()
                 if p.is_file() and p.name.lower().endswith(SUFFIX)]
    except OSError:
        return []
    for path in files:
        info = inspect_archive(path, installed)
        if compatible_only and info.get("error") in ("older_version", "newer_version"):
            continue
        items.append(info)
    items.sort(key=lambda item: (float(item.get("mtime") or 0.0),
                                 str(item.get("name") or "")), reverse=True)
    return items


def verify_archive(path: Path | str, manifest: Optional[dict] = None,
                   extract_to: Optional[Path] = None) -> dict:
    """Archiv lesen, optional in extract_to entpacken und alle Pruefsummen pruefen."""
    path = Path(path)
    manifest = manifest or read_manifest(path)
    try:
        zf = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise BackupError(f"archive not readable: {exc}") from exc
    expected = {item["arcname"]: item for item in manifest["files"]}
    try:
        with zf:
            names = set(zf.namelist())
            extra = names - set(expected) - {MANIFEST_NAME}
            if extra:
                raise BackupError(f"unexpected entries in archive: {sorted(extra)[:3]}")
            missing = set(expected) - names
            if missing:
                raise BackupError(f"entries missing in archive: {sorted(missing)[:3]}")
            for arcname, item in expected.items():
                info = zf.getinfo(arcname)
                if info.is_dir():
                    raise BackupError(f"directory entry instead of file: {arcname}")
                mode_bits = (info.external_attr >> 16) & 0xFFFF
                if stat.S_ISLNK(mode_bits):
                    raise BackupError(f"symlink in archive: {arcname}")
                if info.file_size != item["size"]:
                    raise BackupError(f"size mismatch: {arcname}")
                digest = hashlib.sha256()
                size = 0
                target = None
                out_stream = None
                if extract_to is not None:
                    target = Path(extract_to) / PurePosixPath(arcname)
                    root = Path(extract_to).resolve()
                    try:
                        target.resolve().relative_to(root)
                    except (ValueError, OSError) as exc:
                        raise BackupError(f"unsafe extraction path: {arcname}") from exc
                    target.parent.mkdir(parents=True, exist_ok=True)
                    out_stream = target.open("wb")
                try:
                    with zf.open(info) as src:
                        while True:
                            chunk = src.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            digest.update(chunk)
                            if out_stream is not None:
                                out_stream.write(chunk)
                finally:
                    if out_stream is not None:
                        out_stream.close()
                if size != item["size"] or digest.hexdigest() != item["sha256"]:
                    raise BackupError(f"checksum mismatch: {arcname}")
                if target is not None:
                    _restrict(target, 0o600)
    finally:
        pass
    return manifest


# ------------------------------------------------------------------ Wiederherstellen
def _validate_staged(stage: Path) -> None:
    # SQLite-Integritaet aller enthaltenen Datenbanken.
    for current, dirs, files in os.walk(stage):
        for name in files:
            path = Path(current) / name
            if path.suffix.lower() in SQLITE_SUFFIXES and _is_sqlite(path):
                try:
                    con = sqlite3.connect(str(path))
                    try:
                        res = con.execute("PRAGMA integrity_check").fetchone()
                    finally:
                        con.close()
                except sqlite3.Error as exc:
                    raise BackupError(f"database unreadable in backup: {path.name}: {exc}") from exc
                if not res or str(res[0]).lower() != "ok":
                    raise BackupError(f"database integrity check failed: {path.name}")
            elif path.suffix.lower() in SQLITE_SUFFIXES:
                raise BackupError(f"not a sqlite database: {path.name}")
    # Anhaenge und Bildkoerper wie im internen Backup pruefen.
    bbs = stage / "bbs" / "bbs.db"
    if bbs.is_file():
        try:
            con = sqlite3.connect(str(bbs))
            try:
                cols = {row[1] for row in con.execute("PRAGMA table_info(messages)")}
                if "att_file" in cols:
                    for (name,) in con.execute("SELECT att_file FROM messages WHERE att_file <> ''"):
                        if Path(name).name != name or not (stage / "bbs" / "files" / name).is_file():
                            raise BackupError(f"attachment missing from backup: {name}")
            finally:
                con.close()
        except sqlite3.Error as exc:
            raise BackupError(f"bbs database invalid: {exc}") from exc
    meta = stage / "data" / "images" / "meta.json"
    if meta.is_file():
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise BackupError(f"image metadata invalid: {exc}") from exc
        for item in data.get("images", ()):
            if item.get("has_body"):
                name = str(item.get("id", "")) + ".bin"
                if Path(name).name != name or not (meta.parent / "bodies" / name).is_file():
                    raise BackupError(f"media body missing from backup: {name}")
    # Gnos.ini muss lesbar sein.
    ini = stage / "config" / "gnos.ini"
    if ini.is_file():
        from .config import Config
        try:
            Config(ini)
        except Exception as exc:
            raise BackupError(f"configuration in backup invalid: {exc}") from exc


def _replace_path_text(text: str, old: str, new: str) -> str:
    if not old or not new or old == new:
        return text
    variants = {old, old.replace("\\", "/"), old.replace("/", "\\"),
                old.replace("\\", "\\\\")}
    out = text
    for variant in sorted(variants, key=len, reverse=True):
        if not variant:
            continue
        if os.name == "nt":
            out = re.sub(re.escape(variant), lambda _m: new, out, flags=re.IGNORECASE)
        else:
            out = out.replace(variant, new)
    return out


def _target_for_arc(arcname: Optional[str], target_roots: dict) -> Optional[Path]:
    if not arcname:
        return None
    parts = PurePosixPath(arcname).parts
    if len(parts) < 2:
        return None
    role, rel = parts[0], Path(*parts[1:])
    base = {
        "config": target_roots["config_dir"],
        "data": target_roots["data_dir"],
        "bbs": target_roots["bbs_dir"],
        "received": target_roots["receive_dir"],
        "logs": target_roots["log_dir"],
    }.get(role)
    return base / rel if base is not None else None


def _rewrite_config(stage_cfg: Path, manifest: dict, target_roots: dict,
                    external_map: dict[str, Path]) -> None:
    from .config import Config
    cfg = Config(stage_cfg)
    old_roots = manifest.get("roots", {})
    pairs: list[tuple[str, str]] = []
    for key in ("config_dir", "data_dir", "program_dir", "bbs_dir",
                "receive_dir", "log_dir", "images_dir"):
        old = old_roots.get(key)
        new = target_roots.get({"images_dir": "images_dir"}.get(key, key))
        if old and new and str(old) != str(new):
            pairs.append((str(old), str(new)))
    for old, new in external_map.items():
        pairs.append((str(old), str(new)))
    pairs.sort(key=lambda x: len(x[0]), reverse=True)

    # Alle vorhandenen Werte auf die neuen Wurzelpfade umschreiben.
    for section in cfg.cp.sections():
        for key in list(cfg.cp.options(section)):
            try:
                raw = cfg.cp.get(section, key, raw=True)
            except Exception:
                continue
            if not isinstance(raw, str) or not raw:
                continue
            new = raw
            for old, replacement in pairs:
                new = _replace_path_text(new, old, replacement)
            if new != raw:
                cfg.set(section, key, new)

    managed = manifest.get("managed", {})

    def arc_target(key: str) -> Optional[Path]:
        info = managed.get(key) or {}
        return _target_for_arc(info.get("arcname"), target_roots)

    # Explizite Pfade der aktuellen Installation setzen.
    mb = arc_target("mailbox")
    if mb is not None:
        cfg.set("paths", "mailbox", str(mb))
    mh = arc_target("mheard")
    if mh is not None:
        cfg.set("paths", "mheard", str(mh))
    lg = arc_target("log")
    if lg is not None:
        cfg.set("paths", "log", str(lg))
    elif str((managed.get("log") or {}).get("raw") or "").strip():
        log_name = Path(str((managed.get("log") or {}).get("original") or "gnos.log")).name
        cfg.set("paths", "log", str(target_roots["log_dir"] / log_name))
    recv = managed.get("receive_dir") or {}
    if recv.get("raw") is not None:
        cfg.set("files", "receive_dir", str(target_roots["receive_dir"]))
    bbs_m = managed.get("bbs_data_dir") or {}
    raw_bbs = str(bbs_m.get("raw") or "").strip()
    if raw_bbs:
        if Path(raw_bbs).is_absolute():
            cfg.set("bbs", "data_dir", str(target_roots["bbs_dir"]))
        else:
            cfg.set("bbs", "data_dir", raw_bbs)
    room = managed.get("room_history") or {}
    if str(room.get("raw") or "").strip():
        room_t = arc_target("room_history")
        if room_t is not None:
            cfg.set("convers", "room_history", str(room_t))
    for key, section, ckey in (("web_cert", "web", "cert_file"),
                               ("web_key", "web", "key_file"),
                               ("mesh_stream", "meshcom", "stream_file")):
        info = managed.get(key) or {}
        if not str(info.get("raw") or "").strip():
            continue
        t = arc_target(key)
        if t is not None:
            cfg.set(section, ckey, str(t))
    bdir = managed.get("backup_dir") or {}
    if str(bdir.get("raw") or "").strip():
        old = str(bdir.get("original") or "")
        raw = str(bdir.get("raw") or "")
        new_val = raw
        try:
            rel = Path(raw).expanduser().resolve().relative_to(Path(old_roots.get("data_dir", "")).resolve())
            new_val = str(target_roots["data_dir"] / rel)
        except Exception:
            for old_r, new_r in pairs:
                new_val = _replace_path_text(new_val, old_r, new_r)
        cfg.set("paths", "backup_dir", new_val)
    exp = managed.get("backup_export_dir") or {}
    if str(exp.get("raw") or "").strip():
        val = str(exp.get("raw"))
        for old_r, new_r in pairs:
            val = _replace_path_text(val, old_r, new_r)
        cfg.set("paths", "backup_export_dir", val)
    cfg.save()


def _is_runtime_log(path: Path) -> bool:
    """Laufzeit-Logdateien: beim Einspielen nicht offene Dateien ersetzen."""
    name = path.name.lower()
    return name.endswith(".log") or ".log." in name


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1, sort_keys=True)
        _restrict(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_restore_status(cfg_dir: Path | str, status: dict) -> None:
    try:
        _write_json_atomic(Path(cfg_dir) / STATUS_NAME, status)
    except OSError:
        pass


def read_restore_status(cfg_dir: Path | str) -> Optional[dict]:
    try:
        raw = (Path(cfg_dir) / STATUS_NAME).read_text(encoding="utf-8")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def run_restore_after_stop(plan: dict, cfg_path: Optional[Path | str], log=None) -> bool:
    """Wiederherstellung nach dem Beenden von GNOS ausfuehren.

    Schreibt bei Fehler einen Status fuer die Weboberflaeche.  Muss offline
    aufgerufen werden; die Datenlocks duerfen nicht geprueft werden, weil
    der aufrufende Prozess selbst noch existiert.
    """
    cfg_dir = Path(cfg_path).expanduser().resolve().parent if cfg_path else None
    archive = Path(plan.get("archive", ""))
    try:
        res = restore_archive(archive, cfg_path, check_locks=False, log=log)
        # Hochgeladene Zwischendatei nach Erfolg entfernen.
        if plan.get("upload_token"):
            try:
                archive.unlink(missing_ok=True)
            except OSError:
                pass
        if log:
            log.info("restore: finished (%d files, safety %s)",
                     res.get("files", 0), res.get("safety") or "-")
        return True
    except Exception as exc:
        if log:
            log.exception("restore: failed")
        if cfg_dir is not None:
            write_restore_status(cfg_dir, {
                "ok": False,
                "time": time.time(),
                "archive": str(archive),
                "source": plan.get("source", ""),
                "error": str(exc),
            })
        return False


def restore_archive(archive_path: Path | str, cfg_path: Optional[Path | str] = None,
                    *, check_locks: bool = True, log=None,
                    safety_dir: Optional[Path | str] = None,
                    now: Optional[float] = None) -> dict:
    """Backup in die Installation einspielen.

    Erwartet eine gestoppte Instanz.  Prueft das Archiv vollstaendig, legt
    eine Sicherung des aktuellen Stands ab und ersetzt die Dateien
    transaktional.  Bei einem Fehler bleiben die aktiven Dateien erhalten.
    """
    from .config import Config
    cfg = Config(cfg_path)
    if check_locks:
        from contextlib import ExitStack
        from .startcheck import StartCheckError, acquire_data_locks, check_instance_lock
        try:
            with ExitStack() as locks:
                acquire_data_locks(cfg, locks)
                check_instance_lock(cfg)
                return restore_archive(archive_path, cfg.path, check_locks=False,
                                       log=log, safety_dir=safety_dir, now=now)
        except StartCheckError as exc:
            raise BackupError(f"gnos is running or data is locked: {exc}") from exc
    archive = Path(archive_path).expanduser()
    if not archive.is_file():
        raise BackupError(f"backup file not found: {archive}")
    manifest = read_manifest(archive)
    ok, why = check_compatibility(manifest)
    if not ok:
        if why == "newer_version":
            raise BackupError("backup comes from a newer GNOS version; update GNOS first")
        if why == "older_version":
            raise BackupError("backup comes from an older GNOS version; "
                              "only backups from the installed version can be restored")
        raise BackupError(f"backup not compatible: {why}")

    before_roots = _cfg_roots(cfg)
    # Zielwurzeln aus der aktuellen (frischen) Installation.
    managed = manifest.get("managed", {})
    cfg_dir = before_roots["config_dir"]
    src_cert_raw = str((managed.get("web_cert") or {}).get("raw") or "").strip()
    src_key_raw = str((managed.get("web_key") or {}).get("raw") or "").strip()
    dst_cert_raw = str(cfg.get("web", "cert_file", "") or "").strip()
    dst_key_raw = str(cfg.get("web", "key_file", "") or "").strip()
    preserve_builtin_tls = not (src_cert_raw or src_key_raw or dst_cert_raw or dst_key_raw)
    data_dir = before_roots["data_dir"]
    raw_bbs = str((managed.get("bbs_data_dir") or {}).get("raw") or "").strip()
    if raw_bbs and not Path(raw_bbs).is_absolute():
        bbs_dir = Path(os.path.normpath(str(cfg_dir / raw_bbs)))
    else:
        bbs_dir = before_roots["bbs_dir"]
    target_roots = {
        "config_dir": cfg_dir,
        "data_dir": data_dir,
        "bbs_dir": bbs_dir,
        "receive_dir": before_roots["receive_dir"],
        "log_dir": before_roots["log_dir"],
        "images_dir": data_dir / "images",
        "program_dir": before_roots["program_dir"],
    }

    staging_parent = data_dir.parent if data_dir.parent.is_dir() else None
    try:
        stage = Path(tempfile.mkdtemp(prefix=".gnos-restore-", dir=str(staging_parent) if staging_parent else None))
    except OSError:
        stage = Path(tempfile.mkdtemp(prefix=".gnos-restore-"))
    rollback_dir: Optional[Path] = None
    try:
        if log:
            log.info("restore: verifying %s", archive)
        verify_archive(archive, manifest, extract_to=stage)
        _validate_staged(stage)

        # Zielspezifische Pfadabbildung vorbereiten.
        external_map: dict[str, Path] = {}
        for entry in manifest["files"]:
            role = entry.get("role")
            arcname = entry.get("arcname")
            target = _target_for_arc(arcname, target_roots)
            if target is None:
                raise BackupError(f"cannot map archive path: {arcname}")
            original = str(entry.get("original") or "")
            if original and original != str(target):
                external_map[original] = target

        stage_ini = stage / "config" / "gnos.ini"
        if stage_ini.is_file():
            _rewrite_config(stage_ini, manifest, target_roots, external_map)

        # Sicherung des aktuellen Stands vor dem Ersetzen.
        safety_path = None
        safety_err = ""
        sdir = Path(safety_dir).expanduser() if safety_dir is not None else Path(cfg.backup_export_dir)
        try:
            safety = export_backup(cfg, dest_dir=sdir, include_logs=True, now=now,
                                   prefix="gnos-vor-wiederherstellung",
                                   log=log)
            safety_path = safety["path"]
        except BackupError as exc:
            raise BackupError(f"safety backup failed: {exc}") from exc

        # Dateiliste inklusive umgeschriebener gnos.ini.
        plan: list[tuple[Path, Path, str]] = []
        for entry in manifest["files"]:
            arcname = entry["arcname"]
            role = entry["role"]
            rel = entry["rel"]
            staged = stage / PurePosixPath(arcname)
            if stage_ini.is_file() and arcname == "config/gnos.ini":
                staged = stage_ini
            orig = str(entry.get("original") or "")
            target = external_map.get(orig)
            if target is None:
                target = _target_for_arc(arcname, target_roots)
            if target is None:
                raise BackupError(f"cannot map archive path: {arcname}")
            if (preserve_builtin_tls and role == "config"
                    and target.parent.resolve() == cfg_dir
                    and target.name in BUILTIN_TLS_NAMES):
                # Lokales selbstsigniertes Zertifikat und CA des Zielsystems
                # behalten: Setup hat dessen CA im Browser/System hinterlegt.
                # Ein mitgesichertes Zertifikat wuerde die Vertrauensstellung
                # nach dem Neustart ungueltig machen (TLS-Handshake scheitert,
                # Seite bleibt im Wiederherstellungs-Overlay haengen).
                if log:
                    log.info("restore: keeping target web certificate file %s", target)
                continue
            # Ziel bleibt innerhalb der erwarteten Wurzel.
            root = {
                "config": target_roots["config_dir"],
                "data": target_roots["data_dir"],
                "bbs": target_roots["bbs_dir"],
                "received": target_roots["receive_dir"],
                "logs": target_roots["log_dir"],
            }[role]
            try:
                target.resolve().relative_to(root.resolve())
            except (ValueError, OSError) as exc:
                raise BackupError(f"target path escapes data folder: {target}") from exc
            plan.append((staged, target, arcname))

        rollback_dir = Path(tempfile.mkdtemp(prefix=".gnos-restore-old-",
                                             dir=str(staging_parent) if staging_parent else None))
        moved: list[tuple[Path, Path]] = []
        placed: list[Path] = []
        counter = 0

        def stash(path: Path) -> None:
            nonlocal counter
            if not (path.exists() or path.is_symlink()):
                return
            counter += 1
            backup = rollback_dir / f"old-{counter}"
            os.replace(path, backup)
            moved.append((path, backup))

        # Auch bei automatischem Dienstneustart keine gemischten Daten oeffnen.
        marker = cfg.path.resolve().with_name("." + cfg.path.name + ".restore-incomplete")
        marker.parent.mkdir(parents=True, exist_ok=True)
        with marker.open("x", encoding="utf-8") as handle:
            handle.write(f"Recovery: {rollback_dir}\nSafety backup: {safety_path}\n")
        try:
            for staged, target, _arc in plan:
                target.parent.mkdir(parents=True, exist_ok=True)
                if _is_runtime_log(target):
                    # Laufzeit-Logs nicht ersetzen: Windows haelt z. B.
                    # var\console.log und gnos.log ueber offene Handles.
                    # Vorhandene Logs bleiben erhalten; fehlende werden
                    # bestmoeglich kopiert, Fehler brechen die Wiederherstellung
                    # nicht ab.
                    if target.exists() or target.is_symlink():
                        if log:
                            log.info("restore: keeping current log file %s", target)
                        continue
                    counter += 1
                    temp_target = target.with_name(f".{target.name}.gnos-restore-{os.getpid()}-{counter}")
                    try:
                        shutil.copy2(staged, temp_target)
                        _restrict(temp_target, 0o600)
                        os.replace(temp_target, target)
                        placed.append(target)
                    except OSError as exc:
                        if log:
                            log.warning("restore: log file not restored %s: %s", target, exc)
                    finally:
                        temp_target.unlink(missing_ok=True)
                    continue
                if target.suffix.lower() in SQLITE_SUFFIXES:
                    for side in SQLITE_SIDECARS:
                        stash(target.with_name(target.name + side))
                stash(target)
                counter += 1
                temp_target = target.with_name(f".{target.name}.gnos-restore-{os.getpid()}-{counter}")
                try:
                    shutil.copy2(staged, temp_target)
                    _restrict(temp_target, 0o600)
                    os.replace(temp_target, target)
                finally:
                    temp_target.unlink(missing_ok=True)
                placed.append(target)
            # Sitzungsdatei und Lock des frischen Stands nicht in den neuen Stand tragen.
            stash(target_roots["config_dir"] / "web-restart-sessions.json")
            # Bei Erfolg alte Dateien verwerfen und Status schreiben.
            write_restore_status(target_roots["config_dir"], {
                "ok": True,
                "time": time.time() if now is None else float(now),
                "archive": str(archive),
                "version": manifest.get("app_version", ""),
                "files": len(plan),
                "safety": safety_path or "",
                "safety_error": safety_err,
            })
            marker.unlink()
        except BaseException as failure:
            errors = []
            for target in reversed(placed):
                try:
                    target.unlink(missing_ok=True)
                except OSError as exc:
                    errors.append(f"{target}: {exc}")
            for original, backup in reversed(moved):
                try:
                    original.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(backup, original)
                except OSError as exc:
                    errors.append(f"{backup} -> {original}: {exc}")
            if errors:
                recovery = rollback_dir
                rollback_dir = None
                try:
                    with marker.open("a", encoding="utf-8") as handle:
                        handle.write("\n".join(errors))
                except OSError:
                    pass
                raise BackupError(f"rollback incomplete, preserved {recovery}, "
                                  f"safety backup {safety_path}: " + "; ".join(errors)) from failure
            marker.unlink(missing_ok=True)
            raise
        if log:
            log.info("restore: restored %d files from %s", len(plan), archive)
        return {
            "ok": True,
            "archive": str(archive),
            "version": manifest.get("app_version", ""),
            "files": len(plan),
            "safety": safety_path or "",
            "safety_error": safety_err,
        }
    except BackupError:
        raise
    except (OSError, sqlite3.Error, ValueError, zipfile.BadZipFile, KeyError) as exc:
        raise BackupError(str(exc)) from exc
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        if rollback_dir is not None:
            shutil.rmtree(rollback_dir, ignore_errors=True)
