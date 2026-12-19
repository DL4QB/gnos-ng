"""Web-Schnittstelle fuer Benutzer-Backups und Wiederherstellung."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Optional

from .. import __version__, userbackup

MAX_UPLOAD_BYTES = 8 * 1024 * 1024 * 1024
UPLOAD_KEEP_SECONDS = 24 * 3600


class UploadError(Exception):
    def __init__(self, message: str, status: int = 400, lines=None):
        super().__init__(message)
        self.status = status
        self.lines = lines or []


def compatibility_message(error: str) -> str:
    """Klartext fuer Versionsabweichungen einer Sicherung (englisch)."""
    if error == "newer_version":
        return "Backup comes from a newer GNOS version; update GNOS first."
    if error == "older_version":
        return ("Backup comes from an older GNOS version; only backups "
                "from the installed version can be restored.")
    return ""


def _web_state(app) -> dict:
    st = getattr(app, "_web_backup_state", None)
    if st is None:
        st = {"lock": threading.Lock(), "job": None, "uploads": {}, "restore": False}
        app._web_backup_state = st
    return st


def _log(app, text: str) -> None:
    log = getattr(app, "log", None)
    if log is not None:
        try:
            log.info("backup: %s", text)
        except Exception:
            pass


def _job_snapshot(job: Optional[dict]) -> Optional[dict]:
    if not job:
        return None
    out = {k: v for k, v in job.items() if k != "thread"}
    return out


def uploads_dir(app) -> Path:
    path = Path(app.cfg.mailbox_path).parent / "backup-uploads"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def _cleanup_uploads(app, st: dict) -> None:
    now = time.time()
    folder = Path(app.cfg.mailbox_path).parent / "backup-uploads"
    if not folder.is_dir():
        return
    with st["lock"]:
        for token, item in list(st["uploads"].items()):
            if now - float(item.get("time", 0)) > UPLOAD_KEEP_SECONDS:
                try:
                    Path(item["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
                st["uploads"].pop(token, None)
    for path in folder.iterdir():
        try:
            if path.is_file() and now - path.stat().st_mtime > UPLOAD_KEEP_SECONDS:
                path.unlink()
        except OSError:
            pass


def auto_restart_available(app) -> bool:
    if os.name != "nt":
        return True
    return bool(os.environ.get("GNOS_LAUNCHER")
                and getattr(app, "_ui_kind", "") == "background")


def status_payload(app) -> dict:
    st = _web_state(app)
    _cleanup_uploads(app, st)
    cfg = app.cfg
    folder = Path(cfg.backup_export_dir)
    backups = userbackup.list_backups(folder, compatible_only=True)
    cfg_dir = Path(cfg.path).resolve().parent
    with st["lock"]:
        job = _job_snapshot(st.get("job"))
    return {
        "ok": True,
        "version": __version__,
        "platform": "windows" if os.name == "nt" else "linux",
        "backup_dir": str(folder),
        "default_dir": str(folder),
        "backups": backups,
        "job": job,
        "last_restore": userbackup.read_restore_status(cfg_dir),
        "max_upload": MAX_UPLOAD_BYTES,
        "auto_restart": auto_restart_available(app),
    }


def set_dir(app, raw: Any) -> dict:
    text = str(raw or "").strip()
    if text == "":
        value = ""
        path = app.cfg.backup_export_dir
    else:
        if "\x00" in text:
            return {"ok": False, "error": "invalid_path",
                    "lines": [{"text": "Invalid folder path.", "tag": "warn"}]}
        expanded = os.path.expandvars(os.path.expanduser(text))
        path = Path(expanded)
        if not path.is_absolute():
            return {"ok": False, "error": "relative_path",
                    "lines": [{"text": "Please enter a full folder path.", "tag": "warn"}]}
        path = Path(os.path.normpath(str(path)))
        try:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(path, 0o700)
        except OSError as exc:
            return {"ok": False, "error": "folder",
                    "lines": [{"text": f"Cannot create folder: {exc}", "tag": "err"}]}
        if not path.is_dir():
            return {"ok": False, "error": "folder",
                    "lines": [{"text": "The target is not a folder.", "tag": "warn"}]}
        value = str(path)
    try:
        with app.cfg.transaction():
            app.cfg.set("paths", "backup_export_dir", value)
            app.cfg.save()
    except OSError as exc:
        return {"ok": False, "error": "save",
                "lines": [{"text": f"Could not save folder: {exc}", "tag": "err"}]}
    _log(app, f"backup folder set to {app.cfg.backup_export_dir}")
    data = status_payload(app)
    data["ok"] = True
    data["lines"] = [{"text": f"Backup folder: {data['backup_dir']}", "tag": "ok"}]
    return data


def start_export(app, include_logs: bool = True) -> tuple[int, dict]:
    st = _web_state(app)
    with st["lock"]:
        job = st.get("job")
        if job and job.get("state") == "running":
            return 409, {"ok": False, "error": "busy",
                         "lines": [{"text": "A backup is already running.", "tag": "warn"}]}
        job = {"state": "running", "started": time.time(), "step": "starting",
               "include_logs": bool(include_logs), "result": None, "error": ""}
        st["job"] = job
    cfg = app.cfg
    log = getattr(app, "log", None)

    def progress(step: str) -> None:
        with st["lock"]:
            if st.get("job") is job:
                job["step"] = step

    def worker() -> None:
        try:
            res = userbackup.export_backup(cfg, include_logs=bool(include_logs),
                                           log=log, progress=progress)
            with st["lock"]:
                job.update(state="done", finished=time.time(), result=res,
                           step="done", error="")
        except Exception as exc:
            if log is not None:
                log.exception("backup: export failed")
            with st["lock"]:
                job.update(state="error", finished=time.time(), step="error",
                           error=str(exc) or exc.__class__.__name__)

    thread = threading.Thread(target=worker, name="web-backup-export", daemon=True)
    thread.start()
    return 200, {"ok": True, "job": _job_snapshot(job)}


def backup_path(app, name: str) -> Optional[Path]:
    raw = str(name or "")
    if not raw or raw != Path(raw).name or "/" in raw or "\\" in raw or "\x00" in raw:
        return None
    if not raw.lower().endswith(userbackup.SUFFIX):
        return None
    folder = Path(app.cfg.backup_export_dir).resolve()
    path = (folder / raw).resolve()
    try:
        path.relative_to(folder)
    except ValueError:
        return None
    return path if path.is_file() else None


def delete_backup(app, name: str) -> tuple[int, dict]:
    """Eine einzelne Sicherung aus dem Backup-Ordner loeschen."""
    path = backup_path(app, name)
    if path is None:
        return 404, {"ok": False, "error": "not_found",
                     "lines": [{"text": "Backup file not found.", "tag": "warn"}]}
    try:
        path.unlink()
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc),
                     "lines": [{"text": f"Could not delete backup: {exc}", "tag": "err"}]}
    _log(app, f"deleted backup {path.name}")
    return 200, {"ok": True, "deleted": 1, "name": path.name,
                 "lines": [{"text": f"Backup deleted: {path.name}", "tag": "ok"}]}


def delete_all_backups(app) -> tuple[int, dict]:
    """Alle vorhandenen .gnosbackup-Dateien im Backup-Ordner loeschen."""
    folder = Path(app.cfg.backup_export_dir)
    if not folder.is_dir():
        return 200, {"ok": True, "deleted": 0,
                     "lines": [{"text": "No backups found.", "tag": "ok"}]}
    deleted = 0
    errors = []
    try:
        entries = sorted(folder.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc),
                     "lines": [{"text": f"Could not read backup folder: {exc}", "tag": "err"}]}
    for path in entries:
        if path.is_symlink() or not path.is_file():
            continue
        if path.suffix.lower() != userbackup.SUFFIX:
            continue
        try:
            path.unlink()
            deleted += 1
        except OSError as exc:
            errors.append(f"{path.name}: {exc}")
    if errors:
        _log(app, f"could not delete {len(errors)} backup(s): {'; '.join(errors)}")
        return 500, {"ok": False, "deleted": deleted, "error": "; ".join(errors),
                     "lines": [{"text": "Some backups could not be deleted: " + "; ".join(errors),
                                "tag": "err"}]}
    _log(app, f"deleted {deleted} backup(s)")
    return 200, {"ok": True, "deleted": deleted,
                 "lines": [{"text": f"Backups deleted: {deleted}", "tag": "ok"}]}


def save_upload(app, source, length: int, filename: str) -> dict:
    st = _web_state(app)
    _cleanup_uploads(app, st)
    if length <= 0:
        raise UploadError("empty upload")
    if length > MAX_UPLOAD_BYTES:
        raise UploadError("upload too large", 413)
    raw_name = str(filename or "backup.gnosbackup")
    name = Path(raw_name.replace("\\", "/")).name
    if not name.lower().endswith(userbackup.SUFFIX):
        name = f"{name or 'backup'}{userbackup.SUFFIX}"
    token = secrets.token_hex(16)
    folder = uploads_dir(app)
    final = folder / f"{token}{userbackup.SUFFIX}"
    part = folder / f".{token}.part"
    remaining = length
    try:
        with part.open("wb") as out:
            while remaining > 0:
                chunk = source.read(min(1024 * 1024, remaining))
                if not chunk:
                    break
                out.write(chunk)
                remaining -= len(chunk)
        if remaining != 0:
            raise UploadError("upload incomplete")
        if os.name != "nt":
            os.chmod(part, 0o600)
        os.replace(part, final)
        info = userbackup.inspect_archive(final)
        if not info.get("valid"):
            error = str(info.get("error") or "invalid backup")
            msg = compatibility_message(error)
            if msg:
                raise UploadError(error, lines=[{"text": msg, "tag": "warn"}])
            raise UploadError(error)
        info.update(token=token, upload=True)
        with st["lock"]:
            st["uploads"][token] = {"path": str(final), "name": name,
                                    "time": time.time(), "info": info}
        _log(app, f"upload accepted: {name} ({length} bytes)")
        return {"ok": True, "upload": token, "summary": info}
    except Exception:
        part.unlink(missing_ok=True)
        final.unlink(missing_ok=True)
        raise


def _blockers(app) -> list[dict]:
    from . import stationsetup as websetup
    try:
        return websetup._restart_blockers(app, False)
    except Exception:
        return []


def _trigger_restore_async(app, plan: dict) -> None:
    """Nach der HTTP-Antwort den sicheren Stopp fuer die Wiederherstellung ausloesen."""
    time.sleep(0.4)
    try:
        app._web_save_sessions(app._web_restart_sessions_path())
    except Exception:
        pass
    app.restore_plan = plan
    app.restore_requested = True
    app.running = False
    if (os.name != "nt" and getattr(app, "_ui_kind", "") == "headless"
            and threading.current_thread() is not threading.main_thread()):
        time.sleep(2.0)
        if not getattr(app, "_shutdown_incomplete", False):
            try:
                import signal
                os.kill(os.getpid(), signal.SIGINT)
            except OSError:
                pass


def request_restore(app, body: dict) -> tuple[int, dict]:
    st = _web_state(app)
    with st["lock"]:
        if st.get("restore") or getattr(app, "restore_plan", None):
            return 409, {"ok": False, "error": "restore_running",
                         "lines": [{"text": "A restore is already running.", "tag": "warn"}]}
    file_name = body.get("file")
    token = body.get("upload")
    if file_name:
        path = backup_path(app, str(file_name))
        if path is None:
            return 404, {"ok": False, "error": "not_found",
                         "lines": [{"text": "Backup file not found.", "tag": "warn"}]}
        source_name = path.name
    elif token:
        with st["lock"]:
            item = st["uploads"].get(str(token))
        if not item or not Path(item["path"]).is_file():
            return 404, {"ok": False, "error": "not_found",
                         "lines": [{"text": "Uploaded backup not found.", "tag": "warn"}]}
        path = Path(item["path"])
        source_name = item.get("name") or path.name
    else:
        return 400, {"ok": False, "error": "missing_file",
                     "lines": [{"text": "Please choose a backup file.", "tag": "warn"}]}
    info = userbackup.inspect_archive(path)
    if not info.get("valid"):
        error = str(info.get("error") or "invalid backup")
        reason = compatibility_message(error) or f"Backup not usable: {error}"
        return 400, {"ok": False, "error": error,
                     "lines": [{"text": reason, "tag": "warn"}], "summary": info}
    from ..txguard import seal_for_stop
    blockers = seal_for_stop(app, lambda: _blockers(app))
    if blockers:
        return 409, {"ok": False, "blocked": True, "blockers": blockers,
                     "lines": [{"text": "Restore is blocked by active radio traffic or connections.",
                                "tag": "warn"}]}
    auto = auto_restart_available(app)
    plan = {"archive": str(path), "source": source_name, "auto_restart": auto,
            "manual_restart": not auto, "upload_token": str(token or "")}
    with st["lock"]:
        st["restore"] = True
    app.restore_plan = plan
    _log(app, f"restore requested from {source_name}")
    threading.Thread(target=_trigger_restore_async, args=(app, plan),
                     name="gnos-restore-stop", daemon=True).start()
    return 200, {
        "ok": True,
        "restore": True,
        "restarting": auto,
        "manual_restart": not auto,
        "summary": info,
        "lines": [{"text": "Restore started; GNOS restarts.", "tag": "ok"}],
    }


def cleanup_upload(app, token: str) -> None:
    st = _web_state(app)
    with st["lock"]:
        item = st["uploads"].pop(str(token or ""), None)
    if item:
        try:
            Path(item["path"]).unlink(missing_ok=True)
        except OSError:
            pass
