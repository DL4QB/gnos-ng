"""Ablaufsteuerung des Selbst-Updates (``app.updater``).

Zustaende: idle -> checking -> downloading -> ready -> preparing -> prepared
-> waiting -> restarting (dann Neustart-Phase in ``apply``).  Fehler beim
Vorbereiten: ``failed`` (mit Bericht).  Nach dem Neustart bestaetigt die neue
Version ihren gesunden Start (``phase = confirmed``); nach einem Ruecksprung
zeigt die alte Version das Ergebnis und bietet den Fehlerbericht an.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import threading
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Optional

from .. import __version__
from . import paths
from . import watchdog as wd

SETTLE_SECONDS = 20.0          # neue Version muss so lange laufen
CONFIRM_TIMEOUT = 150.0        # bis dahin muss die Weboberflaeche antworten
TRIAL_TIMEOUT = 300.0          # Waechter: Frist bis zur Bestaetigung
TX_QUIET = 10.0                # so lange keine Aussendung vor dem Neustart
FIRST_CHECK = (120, 360)       # erste Pruefung nach dem Start (s)
RETRY_AFTER_ERROR = (900, 1500)  # Netz-/Ladefehler: erneut nach 15-25 min, dann verdoppelt
STEP_IDS = ("download", "verify", "space", "extract", "preflight", "wait",
            "backup", "copy", "switch", "restart", "health")


def _migrate_error(text: str) -> str:
    """Fehlermeldung aus der JSON-Ausgabe von ``migrate check``."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return ""
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return ""
    if data.get("setup_required"):
        return str(data.get("error", ""))[:300]
    if data.get("error"):
        return ("data check of the new version failed, your data were not changed: "
                + str(data["error"])[:240])
    return ""


class UpdateStateError(Exception):
    """Aktion passt nicht zum Zustand (Web: HTTP 409)."""


def _bool(value, default=True) -> bool:
    text = str(value).strip().lower()
    if text in ("1", "yes", "true", "on", "ja"):
        return True
    if text in ("0", "no", "false", "off", "nein"):
        return False
    return default


class UpdateManager:
    def __init__(self, app, root: Optional[Path] = None, work: Optional[Path] = None,
                 source=None, supported: Optional[bool] = None) -> None:
        self.app = app
        self.log = app.log
        cfg = app.cfg
        self.enabled = _bool(cfg.get("update", "enabled", "yes"))
        try:
            self.check_hours = min(168.0, max(1.0, float(cfg.get("update", "check_hours", "6"))))
        except ValueError:
            self.check_hours = 6.0
        try:
            self.keep_versions = min(5, max(1, int(cfg.get("update", "keep_versions", "2"))))
        except ValueError:
            self.keep_versions = 2
        self.share = (cfg.get("update", "share", "2nyxm4gfpg") or "").strip()
        self.root_folder = (cfg.get("update", "root", "/") or "/").strip()
        # Quelle: auto (GitHub primaer, HiDrive nur Rueckfall), github, hidrive
        self.source_mode = (cfg.get("update", "source", "auto") or "auto").strip().lower()
        self.github_repo = (cfg.get("update", "github_repo", "DL4QB/gnos-ng")
                            or "DL4QB/gnos-ng").strip()
        self.platform = paths.platform_name()
        self.current = __version__
        self.root = (root or paths.install_root()).resolve()
        self.work = work or paths.work_dir(self.root)
        self.launch = paths.launch_path(self.root, self.work)
        self._source = source
        self.supported, self.reason = self._check_supported(supported)
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._cancel = threading.Event()
        self._restart_cancel = None
        self._stop = threading.Event()
        self.revision = 0
        self.state = "idle"
        self.available = None            # Release
        self.download = None
        self.changelog = ""
        self.changelog_full = ""
        self.changelog_kind = ""
        self.check_error = ""
        self.last_check = None
        self.next_check = time.time() + random.uniform(*FIRST_CHECK)
        self.steps = [{"id": s, "state": "pending", "detail": ""} for s in STEP_IDS]
        self.blockers: list = []
        self.result = None
        self.new_dir = ""
        self.plan: Optional[dict] = None
        self._archive: Optional[Path] = None
        self._sums = b""
        self._sig = b""
        self._report: Optional[Path] = None
        self._threads: list = []
        self._lease = None
        self._force = False
        self._load_memory()

    # ------------------------------------------------------------- Grundlagen
    def _check_supported(self, override) -> tuple:
        if override is not None:
            return bool(override), "" if override else "disabled"
        if os.environ.get("GNOS_UPDATE_DISABLE"):
            return False, "update disabled by environment (GNOS_UPDATE_DISABLE)"
        if paths.is_dev_checkout(self.root):
            return False, "development checkout (git) - no self-update"
        if not os.access(self.root.parent, os.W_OK):
            return False, f"no write access to {self.root.parent}"
        if self.platform == "windows":
            if not (self.root / "gnos-ng.exe").exists() or not (
                    self.root / "python" / "python.exe").exists():
                return False, "only the portable Windows package can update itself"
        return True, ""

    @property
    def source(self):
        if self._source is None:
            from .sources import build_source
            self._source = build_source(self.share, self.root_folder, self.source_mode,
                                        self.github_repo, log=self.log)
            self.log.info("update: sources ready (mode=%s, root=%s, repo=%s, version=%s, "
                          "platform=%s)", self.source_mode, self.root_folder,
                          self.github_repo, self.current, self.platform)
        return self._source

    def _changed(self) -> None:
        with self._lock:
            self.revision += 1

    def _set_state(self, state: str) -> None:
        with self._lock:
            self.state = state
        self._changed()

    def _step(self, step_id: str, state: str, detail: str = "") -> None:
        with self._lock:
            for item in self.steps:
                if item["id"] == step_id:
                    item["state"] = state
                    item["detail"] = str(detail)[:300]
        self._changed()

    def _reset_steps(self, done=()) -> None:
        with self._lock:
            for item in self.steps:
                item["state"] = "ok" if item["id"] in done else "pending"
                item["detail"] = ""
        self._changed()

    def _memory_path(self) -> Path:
        return self.work / "manager.json"

    def _load_memory(self) -> None:
        data = paths.read_json(self._memory_path()) or {}
        self.last_check = data.get("last_check")
        self.failed_version = data.get("failed_version") or ""
        res = data.get("result")
        if isinstance(res, dict) and not res.get("dismissed") and self._result_fits(res):
            self.result = res
            rep = res.get("report_file")
            if rep and Path(rep).is_file():
                self._report = Path(rep)

    def _result_fits(self, res: dict) -> bool:
        """Gehoert ein gespeichertes Ergebnis zur laufenden Version?  Erfolg:
        Update auf diese Version; Fehlschlag: Versuch von dieser Version aus.
        Sonst ist es alt (Neuinstallation, manuelles Up-/Downgrade)."""
        key = "to" if res.get("ok") else "from"
        return str(res.get(key) or "") == str(self.current)

    def _save_memory(self) -> None:
        try:
            data = paths.read_json(self._memory_path()) or {}
            data["last_check"] = self.last_check
            data["result"] = self.result
            data["failed_version"] = getattr(self, "failed_version", "")
            paths.write_json(self._memory_path(), data)
        except OSError as exc:
            self.log.warning("update: cannot save state: %s", exc)

    # ------------------------------------------------------------- Status
    def status(self) -> dict:
        with self._lock:
            avail = None
            if self.available is not None:
                avail = {"version": self.available.version, "size": self.available.archive_size,
                         "source": getattr(self.available, "origin", "hidrive")}
            result = None
            if self.result:
                result = {k: self.result.get(k) for k in
                          ("ok", "from", "to", "time", "error", "rolled_back")}
                result["report"] = bool(self._report and self._report.is_file())
            # Menue nur hervorheben, wenn etwas zu tun ist oder ein Fehler
            # vorliegt; ein Erfolg sieht sonst wie ein neues Update aus
            # (Befund Betreiber 09.12.2026)
            highlight = self.state in ("ready", "preparing", "prepared", "waiting",
                                       "restarting", "failed") or bool(
                result and result.get("ok") is False)
            return {
                "enabled": self.enabled, "supported": self.supported, "reason": self.reason,
                "platform": self.platform, "current": self.current, "state": self.state,
                "available": avail,
                "download": dict(self.download) if self.download else None,
                "last_check": self.last_check,
                "next_check": self.next_check if (self.enabled and self.supported) else None,
                "check_error": self.check_error, "changelog": self.changelog,
                "changelog_full": getattr(self, "changelog_full", ""),
                "changelog_kind": getattr(self, "changelog_kind", ""),
                "install_dir": str(self.launch if self.platform != "windows" else self.root),
                "new_dir": self.new_dir,
                "steps": [dict(s) for s in self.steps],
                "blockers": [dict(b) for b in self.blockers],
                "result": result, "highlight": highlight,
            }

    def report_path(self) -> Optional[Path]:
        rep = self._report
        return rep if rep and rep.is_file() else None

    # ------------------------------------------------------------- Aktionen
    def check_now(self) -> None:
        if not self.supported:
            raise UpdateStateError(self.reason or "update not supported")
        if self.state not in ("idle", "ready", "error", "failed"):
            raise UpdateStateError(f"busy ({self.state})")
        self._force = True
        self.next_check = time.time()
        self._wake.set()

    def prepare(self) -> None:
        with self._lock:
            if self.state not in ("ready", "failed") or self._archive is None:
                raise UpdateStateError(f"nothing to install ({self.state})")
            self.result = None
            self._report = None
            self._cancel.clear()
            self.state = "preparing"
        self._changed()
        self._spawn(self._prepare, "gnos-update-prepare")

    def restart(self, force: bool = False) -> None:
        with self._lock:
            if self.state == "waiting" and force and self.plan:
                # schon am Warten: nur noch Verbindungen ignorieren; Aussendungen
                # werden weiterhin abgewartet (PTT darf nie haengen bleiben)
                self._force_now = True
                return
            if self.state != "prepared" or not self.plan:
                raise UpdateStateError(f"not prepared ({self.state})")
            cancel = self._restart_cancel = threading.Event()
            self._force_now = False
            self.state = "waiting"
        self._changed()
        self._spawn(lambda: self._wait_and_restart(bool(force), cancel), "gnos-update-wait")

    def cancel(self) -> None:
        with self._lock:
            if self.state == "waiting":
                self._restart_cancel.set()
                self.state = "prepared"
                self.blockers = []
                self._step("wait", "pending")
            elif self.state == "preparing":
                self._cancel.set()
        self._changed()

    def dismiss(self) -> None:
        with self._lock:
            if self.result:
                self.result["dismissed"] = True
            self._save_memory()
            self.result = None
            if self.state == "failed":
                self.state = "ready" if self._archive else "idle"
        self._changed()

    # ------------------------------------------------------------- Lebenslauf
    def start(self) -> None:
        if self.supported:
            from ..startcheck import acquire_exclusive
            try:
                self._lease = acquire_exclusive(self.work / "manager.lock")
            except OSError as exc:
                self.supported = False
                self.reason = f"cannot claim update directory: {exc}"
                return
        self._after_restart()
        self._spawn(self._run, "gnos-update")

    def stop(self) -> None:
        self._stop.set()
        self._cancel.set()
        with self._lock:
            if self._restart_cancel is not None:
                self._restart_cancel.set()
        self._wake.set()
        with self._lock:
            if self._lease is not None:
                # Der Neustart bzw. Prozessausgang gibt die Sperre frei.
                # Ein gerade laufender Worker darf sie nicht vorzeitig verlieren.
                if not any(t.is_alive() for t in self._threads):
                    os.close(self._lease)
                    self._lease = None

    def _next_delay(self) -> float:
        """Abstand bis zur naechsten Pruefung; nach Fehlern frueher erneut
        versuchen (verdoppelnd, hoechstens der normale Abstand)."""
        normal = self.check_hours * 3600 * random.uniform(0.9, 1.1)
        if not self.check_error:
            self._error_runs = 0
            return normal
        self._error_runs = min(32, getattr(self, "_error_runs", 0) + 1)
        retry = random.uniform(*RETRY_AFTER_ERROR) * (2 ** (self._error_runs - 1))
        return min(normal, retry)

    def _spawn(self, fn, name: str) -> None:
        t = threading.Thread(target=fn, name=name, daemon=True)
        with self._lock:
            self._threads = [thread for thread in self._threads if thread.is_alive()]
            t.start()
            self._threads.append(t)

    def _run(self) -> None:
        while not self._stop.is_set():
            if (self.supported and (self.enabled or self._force)
                    and time.time() >= self.next_check
                    and self.state in ("idle", "ready", "error", "failed")):
                forced = self._force
                self._force = False
                try:
                    self._check(forced)
                except Exception as exc:          # nie den Thread verlieren
                    self.log.exception("update: check failed")
                    self.check_error = str(exc)[:200]
                    self._set_state("ready" if self._archive else "idle")
                self.next_check = time.time() + self._next_delay()
                self._changed()
            self._wake.wait(5.0)
            self._wake.clear()

    # ------------------------------------------------------------- Pruefen/Laden
    def _check(self, forced: bool) -> None:
        from .source import SourceError
        from .version import is_newer
        prev = self.state
        self._set_state("checking")
        self.check_error = ""
        invalidate = getattr(self.source, "invalidate", None)
        if callable(invalidate):
            invalidate()
        try:
            rel = self.source.latest(self.platform)
        except SourceError as exc:
            self.check_error = str(exc)
            self.log.info("update: check failed: %s (%r)", exc, exc.__cause__ or exc.__context__)
            self.last_check = time.time()
            self._save_memory()
            self._set_state(prev if prev in ("ready", "failed") else "idle")
            return
        self.last_check = time.time()
        self._save_memory()
        self.log.info("update: check result: latest=%s origin=%s current=%s",
                      rel.version if rel is not None else "none",
                      getattr(rel, "origin", "-") if rel is not None else "-", self.current)
        if rel is None or not is_newer(rel.version, self.current):
            self.log.info("update: no newer version (current %s)", self.current)
            with self._lock:
                self.available = None
                self._archive = None
                self.changelog = ""
                self.changelog_full = ""
                self.changelog_kind = ""
            self._set_state("idle")
            self._cleanup_downloads(keep=None)
            return
        if (not forced and rel.version == getattr(self, "failed_version", "")):
            self.log.info("update: %s failed before - not offered again automatically "
                          "(use 'check now')", rel.version)
            self._set_state(prev if prev in ("ready", "failed") else "idle")
            return
        if self._archive is not None and self.available and self.available.version == rel.version:
            self._set_state("ready" if prev != "failed" else "failed")
            return
        self._download(rel)

    def _download(self, rel) -> None:
        from .source import SourceError
        from .verify import VerifyError, verify_release
        dest = self.work / "downloads" / rel.version
        dest.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self.available = rel
            self.download = {"done": 0, "total": rel.archive_size}
        self._reset_steps()
        self._set_state("downloading")
        self._step("download", "running")
        self.log.info("update: downloading %s (%d bytes) from %s", rel.archive,
                      rel.archive_size, getattr(rel, "origin", "hidrive"))

        def progress(done, total):
            with self._lock:
                self.download = {"done": int(done), "total": int(total)}
            self._changed()
        def on_retry(n, limit, done):
            # Server antwortet nicht/bricht ab (z. B. frisch hochgeladene Datei
            # bei HiDrive): sichtbar machen statt scheinbarem Stillstand
            self.log.info("update: download stalled at %d bytes - retry %d/%d", done, n, limit)
            self._step("download", "running", f"retry {n}/{limit}")
            self._changed()

        try:
            archive = self.source.download(rel, dest, progress=progress, cancel=self._stop,
                                           on_retry=on_retry)
            sums = self.source.fetch_small(rel, rel.sums)
            sig = self.source.fetch_small(rel, rel.sig, limit=16384)
        except SourceError as exc:
            # Ursache (z. B. TLS, Zeitueberschreitung) ins Protokoll, sonst bleibt
            # nur "network error" und der Fehler ist nicht nachvollziehbar
            self.log.warning("update: download of %s failed: %s (%r)", rel.archive, exc,
                             exc.__cause__ or exc.__context__)
            self.check_error = str(exc)
            self._step("download", "failed", str(exc))
            self._set_state("idle")
            return
        self._step("download", "ok")
        self._step("verify", "running")
        try:
            digest = verify_release(archive, sums, sig)
        except VerifyError as exc:
            self.log.error("update: %s REJECTED: %s", rel.archive, exc)
            self.check_error = f"package rejected: {exc}"
            self._step("verify", "failed", str(exc))
            try:
                archive.unlink()
            except OSError:
                pass
            with self._lock:
                self.available = None
                self._archive = None
            self._set_state("idle")
            return
        (dest / rel.sums).write_bytes(sums)
        (dest / rel.sig).write_bytes(sig)
        self._step("verify", "ok", digest[:16])
        with self._lock:
            self._archive = archive
            self._sums, self._sig = sums, sig
            notes = self._read_release_notes(archive, rel.version)
            full = self._read_changelog(archive, rel.version)
            self.changelog_full = full
            if notes:
                self.changelog = notes
                self.changelog_kind = "notes"
            elif full:
                self.changelog = full
                self.changelog_kind = "full"
            else:
                self.changelog = ""
                self.changelog_kind = ""
        self._cleanup_downloads(keep=rel.version)
        self.log.info("update: %s ready (sha256 %s)", rel.version, digest)
        self._set_state("ready")

    def _cleanup_downloads(self, keep: Optional[str]) -> None:
        base = self.work / "downloads"
        if not base.is_dir():
            return
        for entry in base.iterdir():
            if entry.name != keep:
                shutil.rmtree(entry, ignore_errors=True)

    def _read_release_notes(self, archive: Path, version: str) -> str:
        """Liest die Kurzfassung (RELEASE-NOTES.md) aller neueren Versionen."""
        return self._read_archive_sections(archive, "RELEASE-NOTES.md", 4000)

    def _read_changelog(self, archive: Path, version: str) -> str:
        """Liest das ausfuehrliche CHANGELOG aller neueren Versionen."""
        return self._read_archive_sections(archive, "CHANGELOG.md", 8000)

    def _read_archive_sections(self, archive: Path, filename: str, limit: int) -> str:
        text = ""
        suffix = f"/{filename}"
        try:
            if archive.name.endswith(".zip"):
                with zipfile.ZipFile(archive) as zf:
                    name = next((n for n in zf.namelist() if n.count("/") == 1
                                 and n.endswith(suffix)), None)
                    if name:
                        text = zf.read(name).decode("utf-8", "replace")
            else:
                with tarfile.open(archive, "r:gz") as tf:
                    for m in tf:
                        if m.isfile() and m.name.count("/") == 1 and m.name.endswith(suffix):
                            f = tf.extractfile(m)
                            text = f.read().decode("utf-8", "replace") if f else ""
                            break
        except (OSError, tarfile.TarError, zipfile.BadZipFile, KeyError):
            return ""
        from .version import parse_version
        cur = parse_version(self.current)
        out, take = [], False
        for line in text.splitlines():
            if line.startswith("## "):
                ver = line[3:].split()[0] if line[3:].split() else ""
                pv = parse_version(ver)
                if pv is not None and cur is not None and pv <= cur:
                    break
                take = pv is not None
            if take:
                out.append(line)
        return "\n".join(out).strip()[:limit]

    # ------------------------------------------------------------- Vorbereiten
    def _fail_prepare(self, step_id: str, error: str) -> None:
        self.log.error("update: prepare failed at %s: %s", step_id, error)
        self._step(step_id, "failed", error)
        with self._lock:
            self.result = {"ok": False, "from": self.current,
                           "to": self.available.version if self.available else "",
                           "time": time.time(), "error": error, "rolled_back": False}
        self._build_report({"phase": "prepare", "step": step_id, "error": error})
        self._save_memory()
        self._set_state("failed")

    def _prepare(self) -> None:
        # Vorbereitung auch nach update.log im Arbeitsordner (kommt ins
        # Fehlerprotokoll-ZIP); nur eigene "update:"-Zeilen.
        handler = None
        try:
            import logging
            self.work.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(self.work / "update.log", encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            handler.addFilter(lambda r: str(r.msg).startswith("update:"))
            self.log.addHandler(handler)
            self.log.info("update: prepare %s -> %s on %s (python %s), root %s",
                          self.current, self.available.version if self.available else "?",
                          self.platform, sys.version.split()[0], self.root)
        except OSError:
            handler = None
        try:
            self._prepare_steps()
        finally:
            if handler is not None:
                try:
                    handler.flush()
                    self.log.removeHandler(handler)
                    handler.close()
                except Exception:
                    pass

    def _prepare_steps(self) -> None:
        from .extract import (ExtractError, FolderLockedError, move_into_place,
                              safe_extract)
        from .verify import VerifyError, verify_release
        rel = self.available
        archive = self._archive
        self._reset_steps(done=("download",))
        try:
            self._step("verify", "running")
            try:
                digest = verify_release(archive, self._sums, self._sig)
            except (VerifyError, OSError) as exc:
                return self._fail_prepare("verify", f"package check failed: {exc}")
            self._step("verify", "ok", digest[:16])

            self._step("space", "running")
            parent = self.root.parent
            extra = self._dir_size(self.root / "python") if self.platform == "windows" else 0
            need = rel.archive_size * 4 + self._own_size() + extra + 100 * 1024 * 1024
            free = shutil.disk_usage(parent).free
            if free < need:
                return self._fail_prepare("space", f"not enough disk space in {parent}: "
                                                   f"{free // 2**20} MB free, {need // 2**20} MB needed")
            self._step("space", "ok", f"{free // 2**20} MB free")
            if self._cancel.is_set():
                return self._cancelled()

            self._step("extract", "running")
            base = self.launch.name if self.platform != "windows" else self.root.name
            new_dir = parent / paths.version_dir_name(base, self.current, rel.version)
            if new_dir.resolve() == self.root:
                return self._fail_prepare("extract", f"target folder is the running one: {new_dir}")
            if new_dir.exists() or new_dir.is_symlink():
                if self._owns_version(new_dir) and (new_dir / paths.MARK_INCOMPLETE).exists() \
                        and not new_dir.is_symlink() and not self._is_known_old(new_dir):
                    shutil.rmtree(new_dir)
                else:
                    return self._fail_prepare("extract", f"folder exists already: {new_dir}")
            tmp = Path(tempfile.mkdtemp(prefix=".gnos-update-", dir=parent))
            t0 = time.monotonic()
            self.log.info("update: unpacking %s to %s", archive.name, tmp)
            try:
                top = safe_extract(archive, tmp)
                n_files = sum(len(f) for _d, _s, f in os.walk(top))
                self.log.info("update: unpacked %d files in %.1f s, moving to %s",
                              n_files, time.monotonic() - t0, new_dir)
                how = move_into_place(top, new_dir, self.log)
            except FolderLockedError as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                return self._fail_prepare("extract", str(exc))
            except (ExtractError, OSError) as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                return self._fail_prepare("extract", f"unpacking failed: {exc}")
            shutil.rmtree(tmp, ignore_errors=True)
            self.log.info("update: new folder ready by %s in %.1f s", how,
                          time.monotonic() - t0)
            (new_dir / paths.MARK_INCOMPLETE).write_text(rel.version + "\n")
            (new_dir / paths.MARK_DIR).write_text(rel.version + "\n")
            (new_dir / paths.MARK_OWNER).write_text(str(self.launch))
            pkg_top = sorted(p.name for p in new_dir.iterdir()
                             if not p.name.startswith(".gnos-update"))
            with self._lock:
                self.new_dir = str(new_dir)
            self._step("extract", "ok", str(new_dir))
            if self._cancel.is_set():
                return self._cancelled()

            self._step("preflight", "running")
            err = self._preflight(new_dir, rel.version)
            if err:
                return self._fail_prepare("preflight", err)
            self._step("preflight", "ok")
            cfg = self.app.cfg
            extra_data_dirs = []
            if getattr(cfg, "bbs_data_dir", None):
                extra_data_dirs.append(str(cfg.bbs_data_dir))
            received = cfg.get("files", "receive_dir", "")
            media_dirs = []
            if received:
                media_dirs.append(str(Path(received).expanduser().resolve()))
                extra_data_dirs.extend(media_dirs)
            logs = [str(cfg.log_path)] if getattr(cfg, "log_path", None) else []
            if self.platform == "windows" and logs:
                try:
                    logs.append(str(new_dir / Path(logs[0]).relative_to(self.root)))
                except ValueError:
                    pass
            with self._lock:
                self.plan = {
                    "from": self.current, "to": rel.version, "old_dir": str(self.root),
                    "new_dir": str(new_dir), "launch": str(self.launch), "work": str(self.work),
                    "pkg_top": pkg_top, "config_file": str(cfg.path),
                    "data_dir": str(cfg.mailbox_path.parent), "timeout": TRIAL_TIMEOUT,
                    "extra_data_dirs": extra_data_dirs, "media_dirs": media_dirs,
                    "logs": logs,
                }
            self.log.info("update: %s prepared in %s", rel.version, new_dir)
            self._set_state("prepared")
        except Exception as exc:
            self.log.exception("update: prepare crashed")
            self._fail_prepare("preflight", f"internal error: {exc}")

    def _cancelled(self) -> None:
        self.log.info("update: preparation cancelled")
        if self.new_dir:
            shutil.rmtree(self.new_dir, ignore_errors=True)
            self.new_dir = ""
        self._reset_steps(done=("download", "verify"))
        self._set_state("ready")

    def _is_known_old(self, path: Path) -> bool:
        st = wd.read_state(paths.state_path(self.work))
        return str(path) in (st.get("old_dir"), st.get("new_dir")) and st.get("phase") == "trial"

    def _owns_version(self, directory: Path) -> bool:
        try:
            return (directory / paths.MARK_OWNER).read_text() == str(self.launch)
        except OSError:
            return False

    @staticmethod
    def _dir_size(base: Path) -> int:
        if not base.is_dir():
            return 0
        total = 0
        for dirpath, _, files in os.walk(base):
            for f in files:
                try:
                    total += (Path(dirpath) / f).stat().st_size
                except OSError:
                    pass
        return total

    def _own_size(self) -> int:
        total = 0
        for name in ("etc", "var", "instances"):
            base = self.root / name
            if not base.is_dir():
                continue
            for dirpath, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d not in ("backup", "received", "files")]
                for f in files:
                    try:
                        total += (Path(dirpath) / f).stat().st_size
                    except OSError:
                        pass
        return total

    def _preflight(self, new_dir: Path, version: str) -> str:
        """Probelauf der neuen Version, ohne etwas zu starten."""
        py = paths.python_for(new_dir)
        if not py.exists():
            return f"python not found: {py}"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env["GNOS_UPDATE_DISABLE"] = "1"
        # Pruefung an den echten Daten: ${GNOS_HOME} der laufenden Version
        # (Pfade wie ${GNOS_HOME}/instances/.../mailbox.db, CSL) - sonst
        # zeigte es auf den neuen Ordner ohne Daten und die Pruefung liefe leer
        env["GNOS_HOME"] = os.environ.get("GNOS_HOME", str(self.root))
        env.pop("GNOS_HOME_AUTO", None)
        flags = 0x08000000 if os.name == "nt" else 0
        out_log = self.work / "preflight.log"
        checks = [
            ([str(py), "-m", "gnos_ng", "--version"], version),
            ([str(py), "-c", "import gnos_ng.app, gnos_ng.web.server, gnos_ng.updater.apply, "
                             "gnos_ng.updater.watchdog, gnos_ng.updater.guard, "
                             "gnos_ng.updater.manager; print('imports ok')"], "imports ok"),
        ]
        # Datenbank-Migration der neuen Version an Kopien der echten Daten
        cfg_file = Path(getattr(self.app.cfg, "path", "") or "")
        if (new_dir / "gnos_ng" / "updater" / "migrate.py").exists():
            checks.append(([str(py), "-m", "gnos_ng.updater.migrate", "check",
                            "--config", str(cfg_file), "--from", self.current,
                            "--tmp", str(self.work / "migcheck")], "migration check ok"))
        with open(out_log, "w", encoding="utf-8") as fh:
            for cmd, expect in checks:
                try:
                    res = subprocess.run(cmd, cwd=str(new_dir), env=env, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, timeout=180, creationflags=flags)
                except (OSError, subprocess.SubprocessError) as exc:
                    fh.write(f"$ {cmd}\n{exc}\n")
                    return f"test start failed: {exc}"
                text = res.stdout.decode("utf-8", "replace")
                fh.write(f"$ {' '.join(cmd)}\nrc={res.returncode}\n{text}\n")
                if res.returncode != 0 or expect not in text:
                    err = _migrate_error(text) if "migrate" in cmd else ""
                    if err:
                        return err
                    last = text.strip().splitlines()[-1:] or ["no output"]
                    return f"test start of the new version failed: {last[0][:200]}"
        if self.platform == "windows":
            if not (new_dir / "gnos-ng.exe").exists():
                return "gnos-ng.exe missing in the new package"
            py_size = self._dir_size(new_dir / "python")
            if py_size:
                work_base = self.work if self.work.exists() else self.work.parent
                free_work = shutil.disk_usage(work_base).free
                if free_work < py_size:
                    return (f"not enough disk space in {work_base} for watchdog runtime: "
                            f"{free_work // 2**20} MB free, {py_size // 2**20} MB needed")
            from .apply import _old_name, can_breakaway
            if not can_breakaway(paths.python_for(self.root)):
                return ("this gnos was started by an old launcher; please end gnos and "
                        "start it once with gnos-ng.exe of version 0.42.0 or newer")
            target = self.launch.with_name(_old_name(self.launch.name, self.current))
            if target.exists() and not wd._dir_empty(target):
                return f"folder for the old version exists already: {target}"
        else:
            if not self.launch.is_symlink():
                from .apply import _old_name
                target = self.launch.with_name(_old_name(self.launch.name, self.current))
                if target.exists():
                    return f"folder for the old version exists already: {target}"
        return ""

    # ------------------------------------------------------------- Neustart
    def _blockers(self, force: bool) -> list:
        app = self.app
        from ..txguard import tx_blockers
        out = tx_blockers(app, TX_QUIET)
        if force:
            return out
        for port in list(getattr(app, "ports", {}).values()):
            for slot in list(getattr(port, "slots", None) or [port]):
                link = getattr(slot, "link", None)
                if link is not None and getattr(link, "connected", False):
                    peer = getattr(link, "peer", None)
                    out.append({"kind": "link",
                                "detail": f"{port.name}: {peer}" if peer else str(port.name)})
                session = getattr(slot, "session", None)
                if session is not None and (getattr(session, "file_sender", None)
                                            or getattr(session, "smtp_client", None)):
                    kind = "transfer" if getattr(session, "file_sender", None) else "mail"
                    out.append({"kind": kind, "detail": str(port.name)})
        return out

    def _wait_and_restart(self, force: bool, cancel) -> None:
        from ..txguard import seal_for_stop
        with self._lock:
            if cancel is not self._restart_cancel or cancel.is_set():
                return
            self._step("wait", "running")
        while not cancel.is_set() and not self._stop.is_set():
            with self._lock:
                if cancel is not self._restart_cancel or cancel.is_set() or self._stop.is_set():
                    return
                blockers = seal_for_stop(self.app, lambda: self._blockers(force or self._force_now))
                changed = blockers != self.blockers
                self.blockers = blockers
                if not blockers:
                    self._set_state("restarting")
                    break
            if changed:
                self._changed()
            cancel.wait(1.0)
        if cancel.is_set() or self._stop.is_set():
            return
        self._step("wait", "ok")
        self.log.info("update: restarting gnos for %s -> %s", self.current, self.plan["to"])
        self._step("restart", "running")
        # Browser sollen "restarting" noch sehen, Sitzungen ueber den Neustart retten
        time.sleep(2.5)
        saver = getattr(self.app, "_web_save_sessions", None)
        if callable(saver):
            try:
                saver(self.work / "sessions.json")
            except Exception as exc:
                self.log.warning("update: sessions not saved: %s", exc)
        self.app.update_plan = dict(self.plan)
        self.app.running = False
        # nur die zeilenorientierte Oberflaeche (--headless) haengt evtl. in
        # input(): anstossen (Textual/curses pruefen app.running selbst)
        if (os.name != "nt" and getattr(self.app, "_ui_kind", "") == "headless"
                and threading.current_thread() is not threading.main_thread()):
            time.sleep(5.0)
            if not getattr(self.app, "_update_exiting", False):
                try:
                    os.kill(os.getpid(), signal.SIGINT)
                except OSError:
                    pass

    # ------------------------------------------------------------- nach dem Neustart
    def _remember_active(self) -> None:
        """Aktive Installation fuer Setup und Erkennung merken (install.json).
        Nicht im Probebetrieb: aktiv ist erst eine bestaetigte Version."""
        if not self.supported:
            return
        try:
            paths.remember_install(self.launch, self.root, self.current, self.work)
        except OSError as exc:
            self.log.warning("update: cannot write install.json: %s", exc)

    def _retire_failed_dir(self, st: dict) -> None:
        """Ordner eines zurueckgesprungenen Versuchs umbenennen, damit ihn
        weder Setup noch Benutzer fuer eine Installation halten (Inhalt bleibt
        fuer die Fehlersuche; hoechstens zwei werden aufgehoben)."""
        try:
            new_dir = Path(st.get("new_dir", ""))
            if not st.get("new_dir") or not (new_dir / paths.MARK_INCOMPLETE).exists():
                return
            if ".failed-" in new_dir.name:            # schon aufgehoben
                return
            if new_dir.resolve() == self.root:
                return
            target = new_dir.with_name(f"{new_dir.name}.failed-{time.strftime('%Y%m%d-%H%M%S')}")
            os.rename(new_dir, target)
            wd.update_state(paths.state_path(self.work), new_dir=str(target))
            self.log.info("update: failed attempt kept as %s", target)
            olds = sorted((p for p in new_dir.parent.glob("*.failed-*") if self._owns_version(p)),
                          key=lambda p: p.stat().st_mtime, reverse=True)
            for extra in olds[2:]:
                if (extra / paths.MARK_INCOMPLETE).exists():
                    shutil.rmtree(extra, ignore_errors=True)
        except OSError as exc:
            self.log.warning("update: cannot rename failed folder: %s", exc)

    def _is_running_trial_new(self, st: dict) -> bool:
        try:
            if self.platform == "windows" or st.get("platform") == "windows":
                swap = st.get("win", {}).get("swap", {})
                return bool(swap.get("done")) and self.root == Path(
                    swap.get("launch", st.get("launch", ""))).resolve()
            return self.root == Path(st.get("new_dir", "")).resolve()
        except OSError:
            return False

    def _after_restart(self) -> None:
        state_file = paths.state_path(self.work)
        st = wd.read_state(state_file)
        phase = st.get("phase")
        me_new = self._is_running_trial_new(st)
        if not (phase == "trial" and me_new):
            self._remember_active()
        if phase in ("rolled_back", "failed_apply"):
            self._retire_failed_dir(st)
            st = wd.read_state(state_file)
        if not phase:
            return
        if phase == "trial" and me_new:
            loader = getattr(self.app, "_web_load_sessions", None)
            if callable(loader):
                try:
                    loader(self.work / "sessions.json")
                except Exception:
                    pass
            self._spawn(lambda: self._confirm(state_file, st), "gnos-update-confirm")
            self._reset_steps(done=STEP_IDS[:-1])
            self._step("health", "running")
            self._set_state("restarting")
            return
        if phase in ("rolled_back", "failed_apply") and not st.get("report_built"):
            reason = st.get("reason") or "unknown error"
            with self._lock:
                self.result = {"ok": False, "from": st.get("from", ""), "to": st.get("to", ""),
                               "time": time.time(), "error": reason,
                               "rolled_back": phase == "rolled_back"}
                # automatische Pruefung bietet diese Version nicht wieder an
                self.failed_version = str(st.get("to") or "")
            self._build_report(st)
            self._save_memory()
            wd.update_state(state_file, report_built=True)
            self.log.error("update to %s failed, running %s again: %s",
                           st.get("to"), self.current, reason)
            self._changed()

    def _web_alive(self) -> bool:
        web = getattr(self.app, "web", None)
        if web is None:
            return not _bool(self.app.cfg.get("web", "enabled", "no"), False)
        try:
            if not web.running:
                return False
            url = web.local_url.rstrip("/") + "/api/ping"
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
            with opener.open(url, timeout=5) as r:
                data = json.loads(r.read(65536))
            return data.get("version") == self.current
        except Exception:
            return False

    def _confirm(self, state_file: Path, st: dict) -> None:
        deadline = time.monotonic() + CONFIRM_TIMEOUT
        healthy_since = None
        ok = False
        while time.monotonic() < deadline and not self._stop.is_set():
            if self._web_alive() and getattr(self.app, "running", False):
                now = time.monotonic()
                if healthy_since is None:
                    healthy_since = now
                if now - healthy_since >= SETTLE_SECONDS:
                    ok = True
                    break
            else:
                healthy_since = None
            self._stop.wait(2.0)
        if not ok:
            self.log.error("update: new version not healthy (web not answering)")
            self._step("health", "failed", "web interface not answering")
            return                    # Waechter springt zurueck
        if self._stop.is_set() or not getattr(self.app, "running", False):
            return
        lock = wd._acquire_lock(state_file)
        if lock is None:
            return
        try:
            cur = wd.read_state(state_file)
            if cur.get("phase") != "trial":
                return
            wd.update_state(state_file, phase="confirmed", confirmed_time=time.time())
        finally:
            lock.close()
        previous = st.get("win", {}).get("swap", {}).get("old_keep") or st.get("old_dir")
        if previous:
            prior_root = Path(previous)
            if prior_root.resolve() != self.root and (prior_root / paths.MARK_DIR).is_file():
                try:
                    (prior_root / paths.MARK_OWNER).write_text(str(self.launch))
                except OSError as exc:
                    self.log.warning("update: cannot record previous version owner: %s", exc)
        gate = getattr(self.app, "_transmit_gate", None)
        if gate is not None:
            with gate.lock:
                if getattr(self.app, "_trial_tx_hold", False):
                    self.app._trial_tx_hold = False
                    gate.closed = False
        try:
            (self.root / paths.MARK_INCOMPLETE).unlink()
        except OSError:
            pass
        self.log.info("update: %s -> %s confirmed", st.get("from"), self.current)
        with self._lock:
            self.result = {"ok": True, "from": st.get("from", ""), "to": self.current,
                           "time": time.time(), "error": "", "rolled_back": False}
        self._save_memory()
        self._remember_active()              # Setup/Erkennung: jetzt diese Version
        self._step("health", "ok")
        self._set_state("idle")
        self._cleanup_versions()
        self._cleanup_downloads(keep=None)

    def _cleanup_versions(self) -> None:
        """Alte, vom Updater angelegte Programmordner ueber ``keep_versions`` loeschen."""
        try:
            cands = []
            for entry in self.root.parent.iterdir():
                if entry.is_symlink() or not entry.is_dir() or entry.resolve() == self.root:
                    continue
                mark = entry / paths.MARK_DIR
                # Fehlversuche (*.failed-*, unvollstaendig) zaehlen nicht zu den
                # aufgehobenen Versionen - sonst verdraengten sie die letzte gute
                if (entry / paths.MARK_INCOMPLETE).exists() or ".failed-" in entry.name:
                    continue
                if mark.is_file() and self._owns_version(entry):
                    cands.append((mark.stat().st_mtime, entry))
            cands.sort(reverse=True)
            for _, entry in cands[self.keep_versions:]:
                self.log.info("update: removing old program folder %s", entry)
                shutil.rmtree(entry, ignore_errors=True)
        except OSError as exc:
            self.log.warning("update: cleanup failed: %s", exc)

    # ------------------------------------------------------------- Bericht
    def _build_report(self, info: dict) -> None:
        try:
            from .report import build_report
        except ImportError:
            return
        out_dir = self.work / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"gnos-update-report-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        files = []
        for name in ("update.log", "watchdog.log", "preflight.log", "start-error.log",
                     "state.json", "manager.json"):
            files.append((name, self.work / name))
        logs = list(info.get("logs") or [])
        if getattr(self.app.cfg, "log_path", None):
            logs.append(str(self.app.cfg.log_path))
        for i, log_file in enumerate(dict.fromkeys(logs)):
            files.append((f"gnos-{i}.log", Path(log_file)))
        ini_files = [("gnos.ini", Path(self.app.cfg.path))]
        meta = dict(info)
        meta.update({"current": self.current, "platform": self.platform,
                     "install_root": str(self.root), "python": sys.version})
        try:
            build_report(out, meta, files, ini_files)
        except Exception as exc:
            self.log.warning("update: report failed: %s", exc)
            return
        reports = sorted(out_dir.glob("gnos-update-report-*.zip"))
        for old in reports[:-5]:
            try:
                old.unlink()
            except OSError:
                pass
        self._report = out
        if self.result is not None:
            self.result["report_file"] = str(out)
        self._changed()
