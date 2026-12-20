"""Waechter und Ruecksprung des Selbst-Updates.

Laeuft als eigener, losgeloester Prozess (``python -I watchdog.py <state>``)
und ist deshalb **eigenstaendig** (nur Standardbibliothek, keine Importe aus
``gnos_ng``).  Dieselben Funktionen nutzt der Start-Schutz (``guard``).

Aufgaben:
- Windows: warten, bis der alte Starter (gnos-ng.exe) beendet ist, dann den
  neuen Starter in einem neuen Konsolenfenster starten.
- Bis ``deadline`` warten, dass die neue Version ``phase = confirmed``
  schreibt.  Stirbt sie vorher oder meldet sie sich nicht: beenden,
  zuruekspringen (``rollback``) und die alte Version wieder starten.
"""

from __future__ import annotations

import configparser
import fnmatch
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

POLL = 0.5
ROLLBACK_RETRY = 15.0
RENAME_TIMEOUT = 30.0
MOVE_FALLBACK = 10.0          # max. Wartezeit, bevor auf Einzelverschieben ausgewichen wird
MARK_DIR = ".gnos-update-dir"
SNAP_GLOBS = ("*.ini", "*.db", "*.sqlite", "*.sqlite3", "*.json", "*.jsonl",
              "*.pem", "*.conf", "*.txt", "*.log")
SNAP_MEDIA_DIRS = {"images", "files", "received"}
SNAP_SKIP_DIRS = {"backup", "updates", "__pycache__", "tmp"}

# Windows-Prozessflags
CREATE_NEW_CONSOLE = 0x00000010
STARTF_USESHOWWINDOW = 0x00000001
SW_SHOWMINNOACTIVE = 7


def minimized_startupinfo():
    """Windows: neues Konsolenfenster minimiert und ohne Fokus oeffnen, damit
    es nach einem Update nicht vor den Browser springt (Befund Betreiber
    09.12.2026).  Andere Systeme: None."""
    si_cls = getattr(subprocess, "STARTUPINFO", None)
    if si_cls is None:
        return None
    si = si_cls()
    si.dwFlags |= STARTF_USESHOWWINDOW
    si.wShowWindow = SW_SHOWMINNOACTIVE
    return si


BROWSER_CLASSES = ("Chrome_WidgetWin_1", "MozillaWindowClass")   # Edge/Chrome, Firefox
FOCUS_AFTER = (2.0, 6.0, 12.0)           # s nach dem Start der neuen Version


def focus_browser(state_file=None, title_part: str = "gnos-ng") -> bool:
    """Windows: Browserfenster mit der gnos-Seite nach vorn holen.

    Beendet sich das alte gnos, gibt Windows den Fokus an das naechste
    Fenster (z. B. den Explorer, aus dem das Setup lief); dann waere das
    Fenster 'Update abgeschlossen' verdeckt (Befund Betreiber 09.12.2026).
    Hintergrundprozesse duerfen den Fokus nur ueber den Eingabe-Thread des
    Vordergrundfensters wechseln (AttachThreadInput); keine Tastendruecke.
    """
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32")
        HWND = wintypes.HWND
        user32.GetForegroundWindow.restype = HWND
        user32.GetWindowThreadProcessId.argtypes = (HWND, ctypes.c_void_p)
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
        for name in ("IsWindowVisible", "IsIconic", "BringWindowToTop",
                     "SetForegroundWindow", "GetWindowTextLengthW"):
            getattr(user32, name).argtypes = (HWND,)
        user32.ShowWindow.argtypes = (HWND, ctypes.c_int)
        user32.GetWindowTextW.argtypes = (HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.argtypes = (HWND, wintypes.LPWSTR, ctypes.c_int)
        found = []
        enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, HWND, wintypes.LPARAM)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            title = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, title, n + 1)
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            if title_part in title.value and cls.value in BROWSER_CLASSES:
                found.append(hwnd)
            return True

        user32.EnumWindows(enum_proc(_cb), 0)        # Z-Reihenfolge: oberstes zuerst
        if not found:
            return False
        hwnd = found[0]
        fg = user32.GetForegroundWindow()
        # Auch wenn der Browser schon aktiv ist, kann ein anderes Fenster
        # darueber liegen (Explorer im umbenannten Programmordner springt
        # nach oben, ohne den Fokus zu nehmen) - immer ganz nach oben legen
        msg = wintypes.MSG()                          # Nachrichtenschlange anlegen
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
        me = kernel32.GetCurrentThreadId()
        other = user32.GetWindowThreadProcessId(fg, None) if fg else 0
        attached = bool(other and other != me and user32.AttachThreadInput(me, other, True))
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)            # SW_RESTORE
            user32.SetWindowPos.argtypes = (HWND, HWND, ctypes.c_int, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, wintypes.UINT)
            # HWND_TOP, ohne Groesse/Lage zu aendern (SWP_NOSIZE|SWP_NOMOVE|SWP_SHOWWINDOW)
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(me, other, False)
        top = []

        def _top(h, _lparam):
            if user32.IsWindowVisible(h) and user32.GetWindowTextLengthW(h) > 0:
                top.append(h)
                return False                          # nur das oberste
            return True

        user32.EnumWindows(enum_proc(_top), 0)
        ok = user32.GetForegroundWindow() == hwnd and bool(top) and top[0] == hwnd
        if state_file is not None:
            log(Path(state_file), f"browser to front: {'ok' if ok else 'refused'}")
        return ok
    except Exception as exc:                          # nie am Fokus scheitern
        if state_file is not None:
            log(Path(state_file), f"browser to front failed: {exc!r}")
        return False
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000


def _find_gnos_ini(st: dict) -> Path | None:
    """Sucht etc/gnos.ini ueber die Startargumente oder den launch-Ordner."""
    args = list(st.get("ctx", {}).get("args", []) or [])
    for i, arg in enumerate(args):
        if arg == "--config" and i + 1 < len(args):
            cand = Path(args[i + 1])
            if cand.is_file():
                return cand
        elif isinstance(arg, str) and arg.startswith("--config="):
            cand = Path(arg.split("=", 1)[1])
            if cand.is_file():
                return cand
    swap_launch = st.get("win", {}).get("swap", {}).get("launch")
    for base in (swap_launch, st.get("launch"), st.get("old_dir")):
        if not base:
            continue
        cand = Path(base) / "etc" / "gnos.ini"
        if cand.is_file():
            return cand
    return None


def open_web_url(state_file: Path) -> bool:
    """Windows: lokale Web-URL oeffnen, wenn [web] enabled und open_browser aktiv."""
    state_file = Path(state_file)
    st = read_state(state_file)
    cfg = _find_gnos_ini(st)
    if cfg is None:
        return False
    cp = configparser.ConfigParser(interpolation=None)
    try:
        with open(cfg, "r", encoding="utf-8-sig") as f:
            cp.read_file(f)
    except (OSError, UnicodeDecodeError, configparser.Error):
        return False
    try:
        enabled = cp.getboolean("web", "enabled", fallback=False)
        open_browser = cp.getboolean("web", "open_browser", fallback=False)
        if not (enabled and open_browser):
            log(state_file, "no browser window, web off - not opened")
            return False
        https_val = cp.get("web", "https", fallback="yes").strip().lower()
        scheme = "http" if https_val in ("no", "false", "0", "off") else "https"
        port = cp.getint("web", "port", fallback=8780)
        if not (1 <= port <= 65535):
            port = 8780
    except (configparser.Error, ValueError):
        return False
    url = f"{scheme}://127.0.0.1:{port}/"
    try:
        os.startfile(url)
    except (AttributeError, OSError) as exc:
        log(state_file, f"browser open failed: {exc}")
        return False
    log(state_file, f"browser opened {url}")
    return True


# ------------------------------------------------------------------ Hilfen
def _now() -> float:
    return time.time()


def log(state_file: Path, text: str) -> None:
    try:
        path = Path(state_file).with_name("watchdog.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + f"[{os.getpid()}] {text}\n")
    except OSError:
        pass


def read_state(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_state(path: Path, data: dict) -> None:
    path = Path(path)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, sort_keys=True)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def update_state(path: Path, **changes) -> dict:
    data = read_state(path)
    data.update(changes)
    write_state(path, data)
    return data


def pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            h = k32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
            if not h:
                return False
            code = wintypes.DWORD()
            ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
            k32.CloseHandle(h)
            return bool(ok) and code.value == 259     # STILL_ACTIVE
        except Exception:
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    # Zombie (eigenes Kind, noch nicht abgeholt) zaehlt als tot
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
        if stat.rsplit(")", 1)[1].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def kill_pid(pid, wait: float = 20.0, tree: bool = False) -> None:
    """Prozess beenden: erst freundlich, dann hart."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return
    if not pid_alive(pid):
        return
    if os.name == "nt":
        args = ["taskkill", "/PID", str(pid), "/F"]
        if tree:
            args.insert(3, "/T")
        subprocess.run(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=0x08000000)       # CREATE_NO_WINDOW
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    end = _now() + wait
    while _now() < end and pid_alive(pid):
        time.sleep(0.3)
    if pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _acquire_lock(state_file: Path):
    # Der Watchdog laeuft auch als eigenstaendiges Skript ohne Paketimporte.
    try:
        handle = Path(state_file).with_name("rollback.lock").open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BaseException:
            handle.close()
            raise
        return handle
    except OSError as exc:
        log(state_file, f"rollback lock unavailable: {exc}")
        return None


# ------------------------------------------------------------------ Umschalten
def switch_link(launch: Path, target: Path) -> None:
    """Symlink ``launch`` atomar auf ``target`` (relativ, wenn Nachbar) setzen."""
    launch = Path(launch)
    target = Path(target)
    rel = target.name if target.parent.resolve() == launch.parent.resolve() else str(target)
    tmp = launch.with_name(f".{launch.name}.{os.getpid()}.lnk")
    try:
        tmp.unlink()
    except OSError:
        pass
    os.symlink(rel, tmp)
    os.replace(tmp, launch)


def snapshot_files(base: Path, *, rescue: bool = False, media_dirs=()):
    media_paths = {Path(path).resolve() for path in media_dirs}
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in SNAP_SKIP_DIRS and not d.startswith(".")]
        folder = Path(root)
        media = (base.name in SNAP_MEDIA_DIRS
                 or SNAP_MEDIA_DIRS.intersection(folder.relative_to(base).parts)
                 or any(path == folder or path in folder.parents for path in media_paths))
        for name in files:
            path = Path(root) / name
            lower = name.lower()
            if name.startswith(".") or path.is_symlink() or not path.is_file():
                continue
            if lower.endswith(("-wal", "-shm", "-journal")):
                if rescue:
                    yield path
            elif media or any(fnmatch.fnmatch(lower, pattern) for pattern in SNAP_GLOBS):
                yield path


def _rescue_trial_data(snapshot: str, external: list, state_file: Path, program: str = "") -> None:
    """Vor dem Zurueckschreiben den Stand der neuen Version aufheben
    (Mails, die waehrend des Probelaufs kamen, gehen so nicht verloren)."""
    dest = Path(state_file).parent / "backups" / ("gnos-nach-probelauf-" + Path(snapshot).name)
    if dest.exists():
        return
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=dest.parent, suffix=".zip.part")
    try:
        with os.fdopen(fd, "wb") as stream, zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as out:
            for index, item in enumerate(external):
                base = Path(item["dir"])
                for src in snapshot_files(base, rescue=True, media_dirs=item.get("media_dirs", ())):
                    out.write(src, f"ext{index}/{src.relative_to(base).as_posix()}")
            if program:
                root = Path(program)
                for directory in ("etc", "var", "instances"):
                    base = root / directory
                    for src in snapshot_files(base, rescue=True):
                        out.write(src, f"program/{src.relative_to(root).as_posix()}")
        os.replace(name, dest)
        log(state_file, f"trial data saved: {dest}")
    finally:
        Path(name).unlink(missing_ok=True)


def restore_snapshot(snapshot: str, external: list, state_file: Path, *,
                     rescue: bool = True, program: str = "") -> list:
    """Externe Ordner (Konfiguration/Daten ausserhalb des Programmordners)
    aus der Sicherung zurueckschreiben.  Rueckgabe: Fehlerliste."""
    errors = []
    if not snapshot:
        return errors
    try:
        zf = zipfile.ZipFile(snapshot)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f"snapshot unreadable: {exc}"]
    with zf:
        if rescue:
            try:
                _rescue_trial_data(snapshot, external, state_file, program)
            except (OSError, zipfile.BadZipFile) as exc:
                return [f"cannot preserve trial data: {exc}"]
        for index, item in enumerate(external):
            base = Path(item["dir"]).resolve()
            prefix = f"ext{index}/"
            for info in zf.infolist():
                if not info.filename.startswith(prefix) or info.is_dir():
                    continue
                rel = info.filename[len(prefix):]
                parts = Path(rel).parts
                if not rel or rel.startswith("/") or ".." in parts:
                    continue
                dest = base / rel
                tmp = None
                try:
                    dest.resolve().relative_to(base)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".gnos-restore")
                    with os.fdopen(fd, "wb") as out, zf.open(info) as src:
                        shutil.copyfileobj(src, out)
                    mode = (info.external_attr >> 16) & 0o777
                    if mode:
                        os.chmod(tmp, mode)
                    os.replace(tmp, dest)
                    if dest.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
                        for side in ("-wal", "-shm", "-journal"):
                            dest.with_name(dest.name + side).unlink(missing_ok=True)
                except (OSError, ValueError, zipfile.BadZipFile) as exc:
                    errors.append(f"{dest}: {exc}")
                finally:
                    if tmp is not None:
                        Path(tmp).unlink(missing_ok=True)
    log(state_file, f"snapshot restored ({len(errors)} errors)")
    return errors


def _set_shortcuts(items: list, use_old: bool, state_file: Path) -> None:
    """Windows: Verknuepfungen auf den alten bzw. neuen Starter setzen."""
    if os.name != "nt" or not items:
        return
    lines = ["$s = New-Object -ComObject WScript.Shell"]
    for it in items:
        target = it.get("old_target") if use_old else it.get("new_target")
        wdir = it.get("old_dir") if use_old else it.get("new_dir")
        path = it.get("path", "")
        if not (target and path):
            continue
        q = lambda v: "'" + str(v).replace("'", "''") + "'"   # noqa: E731
        lines.append(f"$l = $s.CreateShortcut({q(path)}); $l.TargetPath = {q(target)}; "
                     f"$l.WorkingDirectory = {q(wdir)}; $l.Save()")
    run_powershell("; ".join(lines), state_file)


def run_powershell(script: str, state_file: Path, timeout: float = 60.0) -> int:
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout,
            creationflags=0x08000000)
        if res.returncode != 0:
            log(state_file, "powershell: " + res.stdout.decode("utf-8", "replace")[-500:])
        return res.returncode
    except (OSError, subprocess.SubprocessError) as exc:
        log(state_file, f"powershell failed: {exc}")
        return -1


def _old_name(base: str, version: str) -> str:
    if version and version in base:
        return base + "-prev"
    return f"{base}-{version}"


def _rename_with_retry(src: Path, dst: Path, timeout: float = None) -> None:
    """Ordner mit os.rename umbenennen; bei Sperren bis timeout wiederholen."""
    limit = RENAME_TIMEOUT if timeout is None else timeout
    end = _now() + limit
    last_exc = None
    while True:
        try:
            os.rename(src, dst)
            return
        except OSError as exc:
            last_exc = exc
            if _now() >= end:
                raise last_exc
            time.sleep(POLL)


def _dir_empty(path: Path) -> bool:
    """True, wenn path ein vorhandener, leerer Ordner ist."""
    try:
        return path.is_dir() and not any(path.iterdir())
    except OSError:
        return False


def _move_dir(src: Path, dst: Path, state_file: Path) -> None:
    """Ordner von src nach dst verschieben, notfalls Eintrag fuer Eintrag.

    Ein fremder Prozess kann den Ordner selbst offen halten (z. B. als
    Arbeitsverzeichnis): dann laesst Windows ihn nicht umbenennen, seinen
    Inhalt aber sehr wohl verschieben.  Der Ausweichweg legt dst an (falls
    noetig), verschiebt jeden Eintrag einzeln und entfernt danach den leeren
    Quellordner; scheitert das rmdir, weil der Ordner gehalten wird, ist das
    unkritisch.  dst darf nur leer sein; Dateien werden nie ueberschrieben,
    geloescht werden nur leere Ordner.  Scheitert ein Eintrag, wird alles
    zurueckgeschoben und der Fehler nennt den gesperrten Eintrag.
    """
    src = Path(src)
    dst = Path(dst)
    # Steht dst schon leer da (gehaltener Ordner aus Schritt 1), nicht erst
    # vergeblich auf das Umbenennen warten
    if not _dir_empty(dst):
        try:
            _rename_with_retry(src, dst, timeout=MOVE_FALLBACK)
            return
        except OSError:
            pass
    log(state_file, f"swap fallback: move entries {src} -> {dst}")
    created = False
    if dst.exists() or dst.is_symlink():
        if dst.is_symlink() or not dst.is_dir() or not _dir_empty(dst):
            raise OSError(f"target folder not empty: {dst}")
    else:
        dst.mkdir()
        created = True
    moved = []
    entry = None
    try:
        for entry in sorted(src.iterdir(), key=lambda p: p.name):
            target = dst / entry.name
            _rename_with_retry(entry, target)
            moved.append((entry, target))
    except OSError as exc:
        for moved_entry, target in reversed(moved):
            try:
                _rename_with_retry(target, moved_entry)
            except OSError:
                pass
        if created:
            try:
                dst.rmdir()
            except OSError:
                pass
        name = entry.name if entry is not None else src.name
        raise OSError(f"cannot move {name}: {exc}") from exc
    try:
        src.rmdir()
    except OSError:
        pass


def _kill_procs_in_dirs(dirs: list, state_file: Path) -> None:
    """Windows: alle Prozesse beenden, deren Programmpfad in einem der Ordner liegt."""
    prefixes = []
    for d in dirs:
        s = str(d or "").rstrip("\\/")
        if s:
            prefixes.append(s + "\\")
    if not prefixes:
        return
    q = lambda v: "'" + str(v).replace("'", "''") + "'"   # noqa: E731
    arr = ", ".join(q(p) for p in prefixes)
    script = (
        f"$dirs = @({arr}); "
        "Get-CimInstance Win32_Process | Where-Object { "
        "$ep = $_.ExecutablePath; "
        "if (-not $ep -or $_.ProcessId -eq $PID) { return $false }; "
        "foreach ($d in $dirs) { "
        "if ($ep.StartsWith($d, [StringComparison]::OrdinalIgnoreCase)) { return $true } "
        "}; return $false "
        "} | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    run_powershell(script, state_file)


def _swap_windows_dirs(state_file: Path, st: dict) -> tuple:
    """Windows: launch -> old_keep, new_dir -> launch.  Bei Fehler Ruecksprung."""
    launch = Path(st.get("launch") or st.get("old_dir", ""))
    new_dir = Path(st.get("new_dir", ""))
    old_keep = launch.with_name(_old_name(launch.name, st.get("from", "")))
    try:
        _move_dir(launch, old_keep, state_file)
    except OSError as exc:
        log(state_file, f"swap step 1 failed ({launch} -> {old_keep}): {exc}")
        rollback(state_file, f"program folder is in use ({exc})")
        return False, st
    try:
        _move_dir(new_dir, launch, state_file)
    except OSError as exc:
        log(state_file, f"swap step 2 failed ({new_dir} -> {launch}): {exc}")
        try:
            _move_dir(old_keep, launch, state_file)
        except OSError as undo_exc:
            log(state_file, f"swap undo failed ({old_keep} -> {launch}): {undo_exc}")
            # Startordner fehlt: Ruecksprung soll die alte Version aus old_keep starten
            win = dict(st.get("win", {}))
            win["swap"] = {"launch": str(launch), "old_keep": str(old_keep),
                           "new_dir": str(new_dir), "done": True}
            st = update_state(state_file, win=win)
        rollback(state_file, f"program folder is in use ({exc})")
        return False, st
    try:
        (old_keep / MARK_DIR).write_text(str(st.get("from", "")) + "\n")
    except OSError:
        pass
    win = dict(st.get("win", {}))
    win["swap"] = {
        "launch": str(launch),
        "old_keep": str(old_keep),
        "new_dir": str(new_dir),
        "done": True,
    }
    st = update_state(state_file, win=win)
    log(state_file, f"swapped folders: {launch} -> {old_keep}, {new_dir} -> {launch}")
    return True, st


def rollback(state_file: Path, reason: str, relaunch: bool = True, *,
             stop_trial: bool = False) -> bool:
    """Zurueck auf die alte Version.  Idempotent (Sperrdatei).

    relaunch: alte Version neu starten (False, wenn der Aufrufer das selbst
    tut, z. B. der Start-Schutz per exec).
    """
    state_file = Path(state_file)
    lock = _acquire_lock(state_file)
    if lock is None:
        return False
    try:
        st = read_state(state_file)
        if st.get("phase") not in ("trial", "restarting", "rolling_back", "rollback_failed"):
            log(state_file, f"rollback skipped, phase={st.get('phase')}")
            return False
        log(state_file, f"ROLLBACK: {reason}")
        errors = []
        old_dir = Path(st.get("old_dir", ""))
        win = st.get("win", {})
        swap = win.get("swap", {})
        pids = []
        if swap.get("done"):
            pids = [p for p in (win.get("new_launcher_pid"), st.get("pid"))
                    if p and p != st.get("old_pid")]
        elif stop_trial and st.get("pid"):
            pids.append(st["pid"])
        if any(pid_alive(pid) for pid in pids):
            if not st.get("trial_tx_hold_pid") or st.get("pid") != st.get("trial_tx_hold_pid"):
                log(state_file, "rollback deferred; trial transmit hold is unverified")
                return False
            for pid in pids:
                kill_pid(pid, tree=bool(swap.get("done")))
            if any(pid_alive(pid) for pid in pids):
                log(state_file, "rollback deferred; trial processes still running")
                return False
        update_state(state_file, phase="rolling_back")
        trial_dir = swap.get("launch") if swap.get("done") else st.get("new_dir")
        restore_errors = restore_snapshot(st.get("snapshot", ""), st.get("external", []),
                                          state_file, program=trial_dir or "")
        if restore_errors:
            update_state(state_file, phase="rollback_failed", reason=reason,
                         rollback_errors=restore_errors, report_built=False)
            return False
        if st.get("platform") == "windows":
            win = st.get("win", {})
            swap = win.get("swap", {})
            if swap.get("done"):
                launch = Path(swap.get("launch", ""))
                old_keep = Path(swap.get("old_keep", ""))
                new_dir = Path(swap.get("new_dir", ""))
                step_a_ok = False
                try:
                    _move_dir(launch, new_dir, state_file)
                    step_a_ok = True
                    log(state_file, f"rollback swap: {launch} -> {new_dir}")
                except OSError as exc:
                    msg = f"swap back failed ({launch} -> {new_dir}): {exc}"
                    log(state_file, f"ROLLBACK ERROR: {msg}")
                    errors.append(msg)
                if step_a_ok:
                    try:
                        _move_dir(old_keep, launch, state_file)
                        log(state_file, f"rollback swap: {old_keep} -> {launch}")
                        try:
                            (launch / MARK_DIR).unlink()
                        except OSError:
                            pass
                    except OSError as exc:
                        msg = f"swap back failed ({old_keep} -> {launch}): {exc}"
                        log(state_file, f"ROLLBACK ERROR: {msg}")
                        errors.append(msg)
            else:
                _set_shortcuts(win.get("shortcuts", []), True, state_file)
        else:
            launch = st.get("launch")
            if launch and old_dir.is_dir():
                try:
                    switch_link(Path(launch), old_dir)
                    log(state_file, f"launch path {launch} -> {old_dir}")
                except OSError as exc:
                    errors.append(f"switch back failed: {exc}")
        swap = st.get("win", {}).get("swap", {})
        old_keep = swap.get("old_keep")
        fallback_available = (st.get("platform") == "windows" and old_keep
                              and (Path(old_keep) / "gnos-ng.exe").is_file())
        recovered = not errors or fallback_available
        st = update_state(state_file, phase="rolled_back" if recovered else "rollback_failed", reason=reason,
                          rollback_errors=errors, rollback_time=_now(),
                          report_built=False)
        if relaunch and recovered:
            relaunch_old(state_file, st)
        return bool(recovered)
    finally:
        lock.close()


# ------------------------------------------------------------------ Neustart
def _shell_cmd(st: dict) -> str:
    ctx = st.get("ctx", {})
    cwd = ctx.get("cwd") or st.get("launch") or st.get("old_dir")
    if ctx.get("start_sh"):
        cmd = shlex.join(ctx["start_sh"])
    else:
        cmd = shlex.join([ctx.get("python") or sys.executable, "-m", "gnos_ng"]
                         + list(ctx.get("args", [])))
    return f"cd {shlex.quote(str(cwd))} && exec {cmd}"


def relaunch_old(state_file: Path, st: dict) -> None:
    """Alte Version so starten, wie gnos vorher lief."""
    plat = st.get("platform")
    old_dir = Path(st.get("old_dir", ""))
    # Neustart nach Ruecksprung: keinen zusaetzlichen Browser-Tab oeffnen
    env = dict(os.environ, GNOS_NO_BROWSER="1")
    env.pop("GNOS_UPDATE_TRIAL", None)
    if plat == "windows":
        swap = st.get("win", {}).get("swap", {})
        if swap.get("done"):
            launch = Path(swap.get("launch", ""))
            old_keep = Path(swap.get("old_keep", ""))
            if old_keep.is_dir() and (old_keep / "gnos-ng.exe").exists():
                target_dir = old_keep
            else:
                target_dir = launch
        else:
            target_dir = old_dir
        exe = target_dir / "gnos-ng.exe"
        try:
            subprocess.Popen([str(exe)], cwd=str(target_dir), env=env,
                             creationflags=CREATE_NEW_CONSOLE, close_fds=True,
                             startupinfo=minimized_startupinfo())
            log(state_file, f"started old launcher {exe}")
            if os.name == "nt":                   # Fenster 'Update nicht gelungen'
                focused = False
                for pause in (3.0, 5.0):
                    time.sleep(pause)
                    if focus_browser(state_file):
                        focused = True
                if not focused:
                    open_web_url(state_file)
        except OSError as exc:
            log(state_file, f"cannot start old launcher: {exc}")
        return
    ctx = st.get("ctx", {})
    kind = ctx.get("kind", "detached")
    if kind == "service":
        # systemd startet den Dienst selbst neu (Restart=always)
        log(state_file, "service: systemd restarts the old version")
        return
    if kind == "background":
        try:
            if ctx.get("start_sh"):
                args = list(ctx["start_sh"])
            else:
                args = [ctx.get("python") or sys.executable, "-m", "gnos_ng"] + list(ctx.get("args", []))
                if "--background" not in args:
                    args.append("--background")
            subprocess.Popen(
                args,
                cwd=str(ctx.get("cwd") or old_dir),
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            log(state_file, "relaunched in background")
        except OSError as exc:
            log(state_file, f"relaunch background failed: {exc}")
        return
    cmd = _shell_cmd(st)
    session = ctx.get("tmux_session") or "gnos"
    if kind == "desktop" and shutil.which("x-terminal-emulator") and (
            os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        try:
            subprocess.Popen(["x-terminal-emulator", "-e", "bash", "-c", cmd],
                             env=env, start_new_session=True, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log(state_file, "relaunched in a new terminal window")
            return
        except OSError as exc:
            log(state_file, f"terminal failed: {exc}")
    if shutil.which("tmux"):
        # vorhandene Sitzung (z. B. Pane mit remain-on-exit) ersetzen
        end = _now() + 10
        while _now() < end and subprocess.run(
                ["tmux", "has-session", "-t", f"={session}"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            time.sleep(0.5)
        subprocess.run(["tmux", "kill-session", "-t", f"={session}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        tmux_cmd = f"export GNOS_NO_BROWSER=1 && {cmd}"
        rc = subprocess.run(["tmux", "new-session", "-d", "-s", session, "-x", "160", "-y", "45",
                             "bash", "-c", tmux_cmd],
                            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        log(state_file, f"relaunched in tmux session {session} (rc={rc})")
        return
    try:
        args = [ctx.get("python") or sys.executable, "-m", "gnos_ng"] + list(ctx.get("args", []))
        if "--headless" not in args:
            args.append("--headless")
        subprocess.Popen(args, cwd=str(ctx.get("cwd") or old_dir), env=env,
                         start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        log(state_file, "relaunched headless")
    except OSError as exc:
        log(state_file, f"relaunch failed: {exc}")


def start_new_windows(state_file: Path, st: dict) -> int:
    swap = st.get("win", {}).get("swap", {})
    if swap.get("done") and swap.get("launch"):
        target_dir = Path(swap["launch"])
    else:
        target_dir = Path(st.get("new_dir", ""))
    exe = target_dir / "gnos-ng.exe"
    # GNOS_UPDATE_TRIAL: der Starter zeigt bei einem Absturz kein Fehlerfenster,
    # damit der Ruecksprung nicht auf einen Klick wartet.
    env = dict(os.environ, GNOS_NO_BROWSER="1", GNOS_UPDATE_TRIAL="1")
    proc = subprocess.Popen([str(exe)], cwd=str(target_dir), env=env,
                            creationflags=CREATE_NEW_CONSOLE, close_fds=True,
                             startupinfo=minimized_startupinfo())
    log(state_file, f"started new launcher {exe} pid={proc.pid}")
    return proc.pid


# ------------------------------------------------------------------ Hauptschleife
def watch(state_file: Path) -> int:
    state_file = Path(state_file)
    st = read_state(state_file)
    log(state_file, f"watchdog start phase={st.get('phase')} {st.get('from')} -> {st.get('to')}")
    if st.get("phase") != "trial":
        return 0
    windows = st.get("platform") == "windows"
    if windows:
        old_launcher = st.get("win", {}).get("launcher_pid")
        end = _now() + 60
        while _now() < end and (pid_alive(st.get("old_pid")) or pid_alive(old_launcher)):
            time.sleep(POLL)
        if pid_alive(old_launcher):
            log(state_file, "old launcher still alive - terminating it")
            kill_pid(old_launcher, tree=True)
        if pid_alive(st.get("old_pid")):
            log(state_file, "old gnos still alive - terminating it")
            kill_pid(st.get("old_pid"), tree=True)
        _kill_procs_in_dirs([st.get("launch") or st.get("old_dir"), st.get("new_dir")],
                            state_file)
        ok, st = _swap_windows_dirs(state_file, st)
        if not ok:
            return 1
        try:
            new_pid = start_new_windows(state_file, st)
        except OSError as exc:
            rollback(state_file, f"cannot start new version: {exc}")
            return 1
        win = dict(st.get("win", {}))
        win["new_launcher_pid"] = new_pid
        st = update_state(state_file, win=win, deadline=_now() + float(st.get("timeout", 240)))
    deadline = float(st.get("deadline") or (_now() + 240))
    dead_since = None
    started = _now()
    focus_due = [started + d for d in FOCUS_AFTER] if windows else []
    browser_opened = False
    while True:
        time.sleep(POLL)
        st = read_state(state_file)
        phase = st.get("phase")
        if focus_due and _now() >= focus_due[0]:
            focus_due.pop(0)
            focus_browser(state_file)
        if phase != "trial":
            if windows and phase == "confirmed":
                if not focus_browser(state_file):
                    time.sleep(3.0)
                    if not focus_browser(state_file) and not browser_opened:
                        open_web_url(state_file)
                        browser_opened = True
            log(state_file, f"watchdog end: phase={phase}")
            return 0
        if windows:
            alive = pid_alive(st.get("win", {}).get("new_launcher_pid")) or pid_alive(
                st.get("pid") if st.get("pid") != st.get("old_pid") else None)
        else:
            alive = pid_alive(st.get("pid"))
        if st.get("guard_gave_up"):
            if not alive or _now() - (dead_since or _now()) >= 3.0:
                rollback(state_file,
                         f"new version failed to start {st.get('attempts', '?')} times")
                return 1
            dead_since = dead_since or _now()
            continue
        if not alive:
            # kurz warten: Dienst/Start-Schutz koennen gerade neu starten
            dead_since = dead_since or _now()
            if _now() - dead_since >= 3.0:
                rollback(state_file, "new version exited during start")
                return 1
            continue
        dead_since = None
        if _now() > deadline:
            if rollback(state_file, "new version did not confirm a healthy start in time",
                        stop_trial=True):
                return 1
            deadline = _now() + ROLLBACK_RETRY


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        print("usage: watchdog.py <state.json>", file=sys.stderr)
        return 2
    if os.name != "nt":
        try:
            os.setsid()
        except OSError:
            pass
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        return watch(Path(argv[0]))
    except Exception as exc:          # nie still sterben
        log(Path(argv[0]), f"watchdog crashed: {exc!r}")
        try:
            rollback(Path(argv[0]), f"watchdog error: {exc}")
        except Exception:
            pass
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
