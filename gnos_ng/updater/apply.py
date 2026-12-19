"""Neustart-Phase des Selbst-Updates (laeuft im alten Prozess nach ``app.stop()``).

Ablauf (gnos ist vollstaendig gestoppt, Terminal-Oberflaeche beendet):
1. eigene Dateien des alten Programmordners (Konfiguration, Daten,
   Instanzen, Startskripte) in den neuen Ordner uebernehmen,
2. Windows: Pfade in ``etc\\*.ini``/``*.json`` auf den neuen Ordner umschreiben,
3. kleine Sicherung (Konfiguration und Datenbanken) als ZIP,
4. Zustandsdatei ``phase = trial`` schreiben,
5. umschalten (Linux: Symlink des Startpfads; Windows: Verknuepfungen),
6. Waechter losgeloest starten,
7. Linux: ``exec`` der neuen Version im selben Terminal/tmux/Dienst;
   Windows: Prozess beenden, der Waechter startet den neuen Starter.

Scheitert ein Schritt, wird alles zurueckgenommen und die alte Version
startet wieder (Linux per ``exec``, Windows ueber den alten Starter).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Callable, Optional

from . import paths
from . import watchdog as wd

# Oberste Eintraege des alten Ordners, die immer vom Benutzer stammen
# (gewinnen gegen das Paket).
OWN_DIRS = ("etc", "var", "instances")
OWN_FILES = ("start.sh", "gnos-desktop.sh", "setup-debug.log", "gnos-service-debug.log")
SKIP_NAMES = ("__pycache__", ".git", paths.MARK_DIR, paths.MARK_INCOMPLETE)
# unveraenderliche, grosse Daten: Hardlink statt Kopie
LINK_DIRS = ("backup", "received", "files")

WIN_FLAGS_DETACH = (wd.DETACHED_PROCESS | wd.CREATE_NEW_PROCESS_GROUP
                    | wd.CREATE_BREAKAWAY_FROM_JOB)


class ApplyError(Exception):
    pass


# ------------------------------------------------------------------ Kopieren
def _copy_file(src: Path, dst: Path, link_ok: bool) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() or dst.is_symlink():
        if dst.is_dir() and not dst.is_symlink():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    if src.is_symlink():
        os.symlink(os.readlink(src), dst)
        return
    if link_ok:
        try:
            os.link(src, dst)
            return
        except OSError:
            pass
    shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path, link_ok: bool = False) -> int:
    """Rekursiv kopieren, vorhandene Dateien ueberschreiben (src gewinnt)."""
    count = 0
    if src.is_symlink() or src.is_file():
        _copy_file(src, dst, link_ok)
        return 1
    dst.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        if entry.name in SKIP_NAMES:
            continue
        child_link = link_ok or entry.name in LINK_DIRS
        if entry.is_dir() and not entry.is_symlink():
            count += _copy_tree(entry, dst / entry.name, child_link)
        else:
            # unter backup/received/files alles verlinken ausser halbfertigen
            # Dateien, die die neue Version weiterschreibt
            _copy_file(entry, dst / entry.name, child_link and not entry.name.endswith(".part"))
            count += 1
    try:
        shutil.copystat(src, dst)
    except OSError:
        pass
    return count


def transfer_local(old: Path, new: Path, pkg_top, log: logging.Logger) -> int:
    """Eigene Dateien des alten Programmordners in den neuen uebernehmen."""
    pkg_top = set(pkg_top)
    total = 0
    for entry in sorted(old.iterdir(), key=lambda p: p.name):
        name = entry.name
        if name in SKIP_NAMES or name.startswith(".gnos-update"):
            continue
        own = (name in OWN_DIRS or name in OWN_FILES
               or (entry.is_file() and name.lower().endswith(".ini")))
        if not own and name in pkg_top:
            continue                      # kommt neu aus dem Paket
        n = _copy_tree(entry, new / name)
        total += n
        log.info("update: carried over %s (%d files)", name, n)
    return total


def rewrite_paths(new: Path, old: Path, log: logging.Logger) -> list:
    """Absolute Pfade des alten Ordners in Konfigurationsdateien umschreiben
    (Windows; Linux nutzt den festen Startpfad)."""
    changed = []
    etc = new / "etc"
    if not etc.is_dir():
        return changed
    old_s = str(old).rstrip("\\/")
    variants = {old_s, old_s.replace("\\", "/"), old_s.replace("\\", "\\\\")}
    new_s = str(new).rstrip("\\/")
    repl = {old_s: new_s, old_s.replace("\\", "/"): new_s.replace("\\", "/"),
            old_s.replace("\\", "\\\\"): new_s.replace("\\", "\\\\")}
    for path in etc.rglob("*"):
        if not path.is_file() or path.suffix.lower() not in (".ini", ".json", ".conf", ".txt"):
            continue
        try:
            raw = path.read_bytes()
            text = raw.decode("utf-8-sig")
        except (OSError, UnicodeDecodeError):
            continue
        out = text
        for v in sorted(variants, key=len, reverse=True):
            out = re.sub(re.escape(v), lambda m, v=v: repl[v], out, flags=re.IGNORECASE)
        if out != text:
            path.write_bytes(out.encode("utf-8"))
            changed.append(str(path))
    if changed:
        log.info("update: paths rewritten in %s", ", ".join(changed))
    return changed


# ------------------------------------------------------------------ Sicherung
def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _snap_file(zf, path: Path, entry: str, scratch: Path) -> None:
    if path.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        with path.open("rb") as source:
            is_sqlite = source.read(16) == b"SQLite format 3\x00"
        if is_sqlite:
            from ..backup import _copy_database
            copy = scratch / "snapshot.db"
            try:
                _copy_database(path, copy)
                os.chmod(copy, path.stat().st_mode & 0o777)
                zf.write(copy, entry)
            finally:
                copy.unlink(missing_ok=True)
            return
    zf.write(path, entry)


def make_snapshot(work: Path, old_dir: Path, ext_dirs: list, version: str,
                  log: logging.Logger, keep: int = 3, *, media_dirs=()) -> tuple:
    """Kleine Sicherung: Konfiguration und Daten (ohne grosse Ordner).

    ``ext_dirs``: Ordner ausserhalb des Programmordners (werden beim
    Ruecksprung zurueckgeschrieben).  Aus dem Programmordner selbst werden
    ``etc``/``var``/``instances`` nur zur Information mitgesichert (der alte
    Ordner bleibt beim Update unveraendert).
    """
    out_dir = work / "backups"
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + f"-{time.time_ns()}"
    out = out_dir / f"gnos-vor-update-{version}-{stamp}.zip"
    external = []
    tmp = out.with_suffix(".zip.part")
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with (os.fdopen(fd, "wb") as stream,
              zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as zf,
              tempfile.TemporaryDirectory(dir=out_dir) as scratch):
            for index, base in enumerate(ext_dirs):
                media = [str(d) for d in media_dirs if _inside(Path(d), base)]
                record = {"dir": str(base)}
                if media:
                    record["media_dirs"] = media
                external.append(record)
                for path in wd.snapshot_files(base, media_dirs=media):
                    _snap_file(zf, path, f"ext{index}/{path.relative_to(base).as_posix()}", Path(scratch))
            for name in OWN_DIRS:
                base = old_dir / name
                if base.is_dir():
                    for path in wd.snapshot_files(base):
                        _snap_file(zf, path, f"program/{name}/{path.relative_to(base).as_posix()}", Path(scratch))
            zf.writestr("info.json", json.dumps({"version": version, "time": time.time(),
                                                 "program": str(old_dir),
                                                 "external": external}, indent=1))
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    # alte Sicherungen begrenzen
    snaps = sorted(out_dir.glob("gnos-vor-update-*.zip"), key=lambda p: p.stat().st_mtime)
    for old in snaps[:-keep]:
        try:
            old.unlink()
        except OSError:
            pass
    log.info("update: backup %s (%d bytes)", out, out.stat().st_size)
    return out, external


def external_dirs(cfg_file: Path, data_dir: Path, old_dir: Path, extra=()) -> list:
    """Konfigurations- und Datenordner ausserhalb des Programmordners."""
    out = []
    for cand in [cfg_file.parent if cfg_file else None, data_dir, *extra]:
        if not cand:
            continue
        cand = Path(cand)
        if not cand.is_dir() or _inside(cand, old_dir):
            continue
        if any(_inside(cand, Path(o)) for o in out):
            continue
        out = [o for o in out if not _inside(Path(o), cand)]
        out.append(cand)
    return out


# ------------------------------------------------------------------ Startart
def capture_context(launch: Path, argv: list) -> dict:
    """Wie lief gnos?  (Dienst, tmux, Desktop-Terminal, ohne Terminal)"""
    ctx = {"python": sys.executable, "args": list(argv), "cwd": str(launch)}
    if paths.platform_name() == "windows":
        ctx["kind"] = "windows"
        return ctx
    try:
        cgroup = Path("/proc/self/cgroup").read_text()
    except OSError:
        cgroup = ""
    m = re.search(r"/([\w@.-]+\.service)\s*$", cgroup, re.MULTILINE)
    if m and m.group(1) not in ("user@1000.service",) and "gnos" in m.group(1):
        ctx["kind"] = "service"
        ctx["unit"] = m.group(1)
    elif os.environ.get("GNOS_SERVICE") == "1":
        ctx["kind"] = "service"
        ctx["unit"] = os.environ.get("GNOS_SERVICE_UNIT") or "gnos-ng.service"
    elif "--background" in argv:
        ctx["kind"] = "background"
    elif os.environ.get("TMUX"):
        ctx["kind"] = "tmux"
        try:
            res = subprocess.run(["tmux", "display-message", "-p", "#S"],
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=5)
            ctx["tmux_session"] = res.stdout.decode().strip() or "gnos"
        except (OSError, subprocess.SubprocessError):
            ctx["tmux_session"] = "gnos"
    elif sys.stdin is not None and sys.stdin.isatty() and (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        ctx["kind"] = "desktop"
    else:
        ctx["kind"] = "detached"
    # vom Startskript gestartet?  Dann beim Ruecksprung wieder darueber
    try:
        parent = Path(f"/proc/{os.getppid()}/cmdline").read_bytes().split(b"\0")
        parent = [p.decode("utf-8", "replace") for p in parent if p]
        script = next((p for p in parent if p.endswith("start.sh")), "")
        if script:
            idx = parent.index(script)
            ctx["start_sh"] = [str(launch / "start.sh")] + parent[idx + 1:]
    except (OSError, ValueError):
        pass
    return ctx


# ------------------------------------------------------------------ Windows
_PS_FIND_LINKS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$s = New-Object -ComObject WScript.Shell
$root = $env:GNOS_OLD_ROOT.TrimEnd('\')
$out = @()
foreach ($f in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'),
                 [Environment]::GetFolderPath('Startup'))) {
  if (-not $f -or -not (Test-Path $f)) { continue }
  foreach ($l in Get-ChildItem -LiteralPath $f -Filter *.lnk -File) {
    $t = [string]$s.CreateShortcut($l.FullName).TargetPath
    if ($t -and $t.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase)) {
      $out += @{ path = $l.FullName; target = $t }
    }
  }
}
ConvertTo-Json -InputObject @($out) -Compress
"""


def find_shortcuts(old: Path, new: Path, log: logging.Logger) -> list:
    if os.name != "nt":
        return []
    env = dict(os.environ, GNOS_OLD_ROOT=str(old))
    try:
        res = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy",
                              "Bypass", "-Command", _PS_FIND_LINKS],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                             timeout=60, creationflags=0x08000000)
        data = json.loads(res.stdout.decode("utf-8", "replace") or "[]")
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("update: shortcuts not found: %s", exc)
        return []
    if isinstance(data, dict):
        data = [data]
    items = []
    for it in data or []:
        target = Path(it.get("target", ""))
        try:
            rel = target.relative_to(old)
        except ValueError:
            continue
        items.append({"path": it.get("path"), "old_target": str(target),
                      "new_target": str(new / rel), "old_dir": str(old), "new_dir": str(new)})
    return items


def can_breakaway(python: Path) -> bool:
    """Darf dieser Prozess Kinder ausserhalb des Job-Objekts starten?
    (gnos-ng.exe ab 0.42.0 erlaubt das; aeltere Starter nicht.)"""
    if os.name != "nt":
        return True
    try:
        proc = subprocess.Popen([str(python), "-c", "pass"],
                                creationflags=WIN_FLAGS_DETACH | 0x08000000,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        proc.wait(30)
        return True
    except OSError:
        return False


def _windows_launcher_pid() -> int:
    return os.getppid() if hasattr(os, "getppid") else 0


# ------------------------------------------------------------------ Hauptablauf
def spawn_watchdog(new_dir: Path, state_file: Path, log: logging.Logger) -> None:
    if paths.platform_name() == "windows":
        runtime = state_file.parent / "runtime"
        py_src = new_dir / "python"
        py_dst = runtime / "python"
        wd_src = new_dir / "gnos_ng" / "updater" / "watchdog.py"
        wd_dst = runtime / "watchdog.py"
        try:
            if runtime.exists():
                shutil.rmtree(runtime)
            runtime.mkdir(parents=True, exist_ok=True)
            shutil.copytree(py_src, py_dst)
            shutil.copy2(wd_src, wd_dst)
        except OSError as exc:
            raise ApplyError(f"cannot prepare watchdog runtime: {exc}") from exc
        py = py_dst / "pythonw.exe"
        if not py.exists():
            py = py_dst / "python.exe"
        subprocess.Popen([str(py), "-I", str(wd_dst), str(state_file)],
                         cwd=str(state_file.parent), creationflags=WIN_FLAGS_DETACH,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
    else:
        script = new_dir / "gnos_ng" / "updater" / "watchdog.py"
        subprocess.Popen([sys.executable, "-I", str(script), str(state_file)],
                         cwd=str(state_file.parent), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, close_fds=True)
    log.info("update: watchdog started")


def _exec(launch: Path, args: list, log: logging.Logger) -> None:
    """Linux: diesen Prozess durch gnos aus ``launch`` ersetzen."""
    for h in list(logging.getLogger().handlers) + list(log.handlers):
        try:
            h.flush()
        except Exception:
            pass
    sys.stdout.flush()
    sys.stderr.flush()
    os.chdir(str(launch))
    # Neustart durch Selbst-Update: keinen zusaetzlichen Browser-Tab oeffnen
    os.environ["GNOS_NO_BROWSER"] = "1"
    os.execv(sys.executable, [sys.executable, "-m", "gnos_ng"] + list(args))


def run_restart(plan: dict, args: list, log: logging.Logger,
                progress: Optional[Callable[[str, str], None]] = None) -> int:
    """Neustart-Phase.  Kehrt unter Linux bei Erfolg nicht zurueck (exec).

    plan: vom UpdateManager (``old_dir``, ``new_dir``, ``launch``, ``work``,
    ``from``, ``to``, ``pkg_top``, ``config_file``, ``data_dir``, ``timeout``).
    """
    step = progress or (lambda s, st: None)
    work = Path(plan["work"])
    state_file = paths.state_path(work)
    old_dir = Path(plan["old_dir"])
    new_dir = Path(plan["new_dir"])
    launch = Path(plan["launch"])
    plat = paths.platform_name()
    renamed_from = None
    shortcuts = []
    snap, external = "", []
    ulog = _attach_update_log(work, log)
    log.info("update: restart phase %s -> %s (%s)", plan["from"], plan["to"], new_dir)
    try:
        step("copy", "running")
        transfer_local(old_dir, new_dir, plan.get("pkg_top", []), log)
        step("copy", "ok")
        step("backup", "running")
        ext = external_dirs(Path(plan["config_file"]) if plan.get("config_file") else None,
                            Path(plan["data_dir"]), old_dir, plan.get("extra_data_dirs", ()))
        snap, external = make_snapshot(work, old_dir, ext, plan["from"], log,
                                       media_dirs=plan.get("media_dirs", ()))
        step("backup", "ok")
        migrate_new(plan, old_dir, new_dir, log)
        try:
            (work / "start-error.log").unlink()           # nur Abstuerze dieses Versuchs
        except OSError:
            pass
        ctx = capture_context(launch, args)
        state = {
            "phase": "trial", "platform": plat, "from": plan["from"], "to": plan["to"],
            "old_dir": str(old_dir), "new_dir": str(new_dir), "launch": str(launch),
            "snapshot": str(snap), "external": external, "started": time.time(),
            "timeout": float(plan.get("timeout", 240)),
            "deadline": time.time() + float(plan.get("timeout", 240)),
            "attempts": 0, "pid": os.getpid() if plat != "windows" else None,
            "old_pid": os.getpid(), "ctx": ctx, "report_built": False,
            "log": str(work / "update.log"),
            "logs": plan.get("logs", []),
        }
        step("switch", "running")
        if plat == "windows":
            state["win"] = {"launcher_pid": _windows_launcher_pid()}
            paths.write_json(state_file, state)
        else:
            if launch.is_symlink():
                paths.write_json(state_file, state)
                wd.switch_link(launch, new_dir)
            else:
                # erstes Update: echter Ordner wird zum Versionsordner, der
                # Startpfad zum Symlink
                if launch.resolve() != old_dir.resolve():
                    raise ApplyError(f"launch path {launch} is not the program folder")
                target = launch.with_name(_old_name(launch.name, plan["from"]))
                if target.exists():
                    raise ApplyError(f"{target} exists already")
                os.rename(old_dir, target)
                renamed_from = old_dir
                old_dir = target
                state["old_dir"] = str(old_dir)
                state["renamed_from"] = str(renamed_from)
                try:
                    (old_dir / paths.MARK_DIR).write_text(plan["from"] + "\n")
                except OSError:
                    pass
                paths.write_json(state_file, state)
                wd.switch_link(launch, new_dir)
            paths.remember_launch(launch, work)
        step("switch", "ok")
        log.info("update: switched to %s", new_dir)
        step("restart", "running")
        spawn_watchdog(new_dir, state_file, log)
    except Exception as exc:
        log.exception("update: restart phase failed")
        errors = wd.restore_snapshot(str(snap), external, state_file, rescue=False)
        if errors:
            wd.update_state(state_file, phase="rollback_failed", reason=str(exc),
                            rollback_errors=errors, snapshot=str(snap), external=external)
            log.error("update: recovery failed: %s", "; ".join(errors))
            return 1
        if not _undo(plan, state_file, old_dir, renamed_from, launch, shortcuts, str(exc), log):
            return 1
        return _restart_old(renamed_from or old_dir, launch, args, log)
    finally:
        _detach_update_log(ulog, log)
    if plat == "windows":
        log.info("update: handing over to the watchdog")
        return 0
    _exec(launch, args, log)
    return 0                                   # nicht erreicht


def migrate_new(plan: dict, old_dir: Path, new_dir: Path, log: logging.Logger) -> None:
    """Einstellungen mit dem Code der neuen Version nachziehen (fehlende
    Schluessel, Versionsschritte).  Laeuft nach der Sicherung und vor dem
    Umschalten: ein Fehler laesst die alte Version weiterlaufen."""
    if not (new_dir / "gnos_ng" / "updater" / "migrate.py").exists():
        return
    cfg = Path(plan["config_file"]) if plan.get("config_file") else None
    external = None
    if cfg is not None and _inside(cfg, old_dir):
        cfg = new_dir / cfg.resolve().relative_to(old_dir.resolve())
    elif cfg is not None and cfg.is_file():
        external = cfg.resolve()
    if cfg is None:
        return
    py = paths.python_for(new_dir)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env["GNOS_UPDATE_DISABLE"] = "1"
    staged = None
    try:
        if external is not None:
            fd, name = tempfile.mkstemp(prefix=".gnos-migrate-", suffix=".ini",
                                        dir=external.parent)
            os.close(fd)
            staged = cfg = Path(name)
            shutil.copyfile(external, cfg)
        cmd = [str(py), "-m", "gnos_ng.updater.migrate", "apply", "--config", str(cfg),
               "--from", plan["from"], "--to", plan["to"]]
        res = subprocess.run(cmd, cwd=str(new_dir), env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, timeout=300,
                             creationflags=0x08000000 if os.name == "nt" else 0)
        text = res.stdout.decode("utf-8", "replace").strip()
        for line in text.splitlines()[-20:]:
            log.info("update: migrate: %s", line)
        if res.returncode != 0 or "migration ok" not in text:
            last = (text.splitlines() or ["no output"])[-1]
            raise ApplyError(f"settings migration failed: {last[:200]}")
        if staged is not None:
            shutil.copymode(external, staged)
            os.replace(staged, external)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def _old_name(base: str, version: str) -> str:
    if version in base:
        return base + "-prev"
    return f"{base}-{version}"


def _undo(plan, state_file: Path, old_dir: Path, renamed_from, launch: Path,
          shortcuts, error: str, log: logging.Logger) -> bool:
    try:
        if paths.platform_name() == "windows":
            wd._set_shortcuts(shortcuts, True, state_file)
        elif renamed_from is not None:
            if launch.is_symlink():
                launch.unlink()
            os.rename(old_dir, renamed_from)
        elif launch.is_symlink():
            wd.switch_link(launch, old_dir)
    except OSError as exc:
        log.error("update: undo failed: %s", exc)
        wd.update_state(state_file, phase="rollback_failed", reason=error,
                        rollback_errors=[str(exc)])
        return False
    paths.write_json(state_file, {
        "phase": "failed_apply", "platform": paths.platform_name(),
        "from": plan["from"], "to": plan["to"], "old_dir": str(renamed_from or old_dir),
        "new_dir": plan["new_dir"], "reason": error, "time": time.time(),
        "report_built": False, "log": str(Path(plan["work"]) / "update.log"),
        "logs": plan.get("logs", []),
    })
    return True


def _restart_old(old_dir: Path, launch: Path, args: list, log: logging.Logger) -> int:
    if paths.platform_name() == "windows":
        try:
            env = dict(os.environ, GNOS_NO_BROWSER="1")
            subprocess.Popen([str(old_dir / "gnos-ng.exe")], cwd=str(old_dir),
                             env=env,
                             creationflags=wd.CREATE_NEW_CONSOLE | wd.CREATE_BREAKAWAY_FROM_JOB,
                             startupinfo=wd.minimized_startupinfo(),
                             close_fds=True)
        except OSError as exc:
            log.error("update: cannot restart old version: %s", exc)
        return 0
    _exec(launch if launch.exists() else old_dir, args, log)
    return 0


def _attach_update_log(work: Path, log: logging.Logger):
    try:
        work.mkdir(parents=True, exist_ok=True)
        h = logging.FileHandler(work / "update.log", encoding="utf-8")
        h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        log.addHandler(h)
        return h
    except OSError:
        return None


def _detach_update_log(handler, log: logging.Logger) -> None:
    if handler is not None:
        try:
            handler.flush()
            log.removeHandler(handler)
            handler.close()
        except Exception:
            pass
