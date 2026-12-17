"""Hintergrundbetrieb, Desktop-Symbol und Umzug aus dem alten Terminalfenster."""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

from .updater import paths as upd_paths
from .updater import watchdog as wd

DESKTOP_MARKER = "created by setup.sh"


def _desktop_dir() -> Optional[Path]:
    """Liefert den Desktop-Ordner des Benutzers, falls vorhanden."""
    desktop = ""
    if shutil.which("xdg-user-dir"):
        try:
            res = subprocess.run(
                ["xdg-user-dir", "DESKTOP"],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=5,
            )
            if res.returncode == 0:
                desktop = res.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            desktop = ""
    home = Path.home()
    if not desktop or Path(desktop) == home:
        cand = home / "Desktop"
    else:
        cand = Path(desktop)
    return cand if cand.is_dir() else None


def _applications_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "applications"


def _quote_dquote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def desktop_script_content(launch_dir: Path | str, terminal: bool = False) -> str:
    """Erzeugt den Inhalt von gnos-desktop.sh fuer ``launch_dir`` (ohne resolve)."""
    here = _quote_dquote(str(launch_dir))
    if terminal:
        return (
            "#!/usr/bin/env bash\n"
            "# created by setup.sh: started by the desktop icon\n"
            f'cd "{here}" || exit 1\n'
            "./start.sh\n"
            "RC=$?\n"
            'if [ "$RC" -ne 0 ]; then\n'
            "    echo\n"
            '    echo "gnos ended with an error ($RC). Press Enter to close this window."\n'
            "    read -r _\n"
            "fi\n"
            'exit "$RC"\n'
        )
    return (
        "#!/usr/bin/env bash\n"
        "# created by setup.sh: started by the desktop icon\n"
        f'cd "{here}" || exit 1\n'
        'if [ -f gnos_ng/launch.py ]; then exec python3 -m gnos_ng.launch "$@"; fi\n'
        "# aeltere Version (nach Ruecksprung): wie frueher im Terminal\n"
        "exec x-terminal-emulator -e ./start.sh\n"
    )


def desktop_entry_content(launch_dir: Path | str, terminal: bool = False) -> str:
    """Erzeugt den Inhalt der .desktop-Datei fuer ``launch_dir``."""
    launch = Path(launch_dir)
    icon_path = launch / "gnos-ng.png"
    icon = str(icon_path) if icon_path.is_file() else "utilities-terminal"
    script = f"{launch}/gnos-desktop.sh"
    if terminal:
        if shutil.which("lxterminal"):
            exec_line = f'lxterminal --title=gnos-ng --geometry=150x45 -e "{_quote_dquote(script)}"'
            term_val = "false"
        else:
            exec_line = f'"{_quote_dquote(script)}"'
            term_val = "true"
    else:
        exec_line = f'"{_quote_dquote(script)}"'
        term_val = "false"
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=gnos-ng\n"
        "Comment=Packet radio chat, mail and mailbox\n"
        f"Exec={exec_line}\n"
        f"Icon={icon}\n"
        f"Terminal={term_val}\n"
        "Categories=HamRadio;Network;\n"
    )


def _trust_desktop_file(path: Path) -> None:
    if shutil.which("gio"):
        try:
            subprocess.run(
                ["gio", "set", str(path), "metadata::trusted", "true"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass


def _write_if_changed(path: Path, content: str, mode: int = 0o644) -> bool:
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    try:
        os.chmod(path, mode)
    except OSError:
        pass
    return True


def _fixed_start_path(launch_dir: Path | str) -> Path:
    """Nach einem Selbst-Update ist der Startpfad ein Symlink auf den
    Versionsordner. Das Setup nennt den echten Ordner; Symbol und Skript
    muessen aber beim Symlink bleiben, sonst starten sie nach dem naechsten
    Update die alte Version."""
    launch = Path(launch_dir)
    if launch.is_symlink():
        return launch
    cand = upd_paths.launch_path(launch)
    return cand if cand.is_symlink() else launch


def write_desktop(launch_dir: Path | str, terminal: bool = False) -> dict:
    """Schreibt gnos-desktop.sh sowie Menu- und Desktop-Eintrag."""
    launch = _fixed_start_path(launch_dir)
    script_path = launch / "gnos-desktop.sh"
    _write_if_changed(script_path, desktop_script_content(launch, terminal=terminal), 0o755)

    entry_text = desktop_entry_content(launch, terminal=terminal)
    app_file = _applications_dir() / "gnos-ng.desktop"
    _write_if_changed(app_file, entry_text, 0o644)

    desk_file = None
    desk_dir = _desktop_dir()
    if desk_dir is not None:
        desk_file = desk_dir / "gnos-ng.desktop"
        _write_if_changed(desk_file, entry_text, 0o755)
        _trust_desktop_file(desk_file)

    return {
        "script": str(script_path),
        "app_desktop": str(app_file),
        "desktop": str(desk_file) if desk_file else "",
    }


def _desktop_belongs_to_launch(path: Path, launch: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    expected = {f"{launch}/gnos-desktop.sh", f"{launch.resolve()}/gnos-desktop.sh"}
    for line in text.splitlines():
        if line.startswith("Exec="):
            val = line[5:].strip()
            return any(e in val for e in expected)
    return False


def refresh_desktop(launch_dir: Path | str) -> bool:
    """Aktualisiert bestehende gnos-Desktop-Dateien idempotent (nur eigene)."""
    if os.name == "nt":
        return False
    launch = _fixed_start_path(launch_dir)
    changed = False

    script_path = launch / "gnos-desktop.sh"
    if script_path.is_file():
        try:
            old_script = script_path.read_text(encoding="utf-8")
        except OSError:
            old_script = ""
        if DESKTOP_MARKER in old_script:
            if _write_if_changed(script_path, desktop_script_content(launch, terminal=False), 0o755):
                changed = True

    entry_text = desktop_entry_content(launch, terminal=False)
    app_file = _applications_dir() / "gnos-ng.desktop"
    if app_file.is_file() and _desktop_belongs_to_launch(app_file, launch):
        if _write_if_changed(app_file, entry_text, 0o644):
            changed = True

    desk_dir = _desktop_dir()
    if desk_dir is not None:
        desk_file = desk_dir / "gnos-ng.desktop"
        if desk_file.is_file() and _desktop_belongs_to_launch(desk_file, launch):
            if _write_if_changed(desk_file, entry_text, 0o755):
                _trust_desktop_file(desk_file)
                changed = True

    return changed


def refresh_desktop_when_ready(
    launch_dir: Path | str,
    stop_event=None,
    poll_interval: float = 2.0,
) -> bool:
    """Wartet bis kein Update-Probebetrieb mehr laeuft und aktualisiert dann das Symbol."""
    if os.name == "nt":
        return False
    state_file = upd_paths.state_path()
    while True:
        st = wd.read_state(state_file)
        if st.get("phase") != "trial":
            break
        if stop_event is not None:
            if stop_event.wait(poll_interval):
                return False
        else:
            time.sleep(poll_interval)
    if stop_event is not None and stop_event.is_set():
        return False
    return refresh_desktop(launch_dir)


# ------------------------------------------------------------------ Umzug aus Terminal
_BLOCKING_FLAGS = {
    "--background",
    "--terminal",
    "--headless",
    "--ui",
    "--init-config",
    "--print-config",
    "--web-passwd",
    "--version",
    "--no-web",
    "--service",
}


def _has_blocking_flag(raw_args: list[str], args=None) -> bool:
    if args is not None:
        if (
            getattr(args, "background", False)
            or getattr(args, "terminal", False)
            or getattr(args, "headless", False)
            or getattr(args, "ui", None) is not None
            or getattr(args, "init_config", None) is not None
            or getattr(args, "print_config", False)
            or getattr(args, "web_passwd", False)
            or getattr(args, "web", None) is False
        ):
            return True
    for item in raw_args:
        head = item.split("=", 1)[0]
        if head in _BLOCKING_FLAGS:
            return True
    return False


def _in_gnos_systemd_service(proc_root: str = "/proc") -> bool:
    if proc_root == "/proc" and os.environ.get("GNOS_SERVICE") == "1":
        return True
    try:
        cgroup = Path(proc_root, "self", "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    m = re.search(r"/([\w@.-]+\.service)\s*$", cgroup, re.MULTILINE)
    return bool(m and m.group(1) not in ("user@1000.service",) and "gnos" in m.group(1))


def _read_ppid(pid: int, proc_root: str = "/proc") -> int:
    try:
        stat_text = Path(proc_root, str(pid), "stat").read_text(encoding="utf-8", errors="replace")
        rp = stat_text.rfind(")")
        if rp < 0:
            return 0
        fields = stat_text[rp + 2:].split()
        if len(fields) < 2:
            return 0
        return int(fields[1])
    except (OSError, ValueError):
        return 0


def _read_cmdline(pid: int, proc_root: str = "/proc") -> list[str]:
    try:
        raw = Path(proc_root, str(pid), "cmdline").read_bytes()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _matches_launch_script(arg: str, pid: int, target: Path, proc_root: str) -> bool:
    if not arg or Path(arg).name != target.name:
        return False
    cand = Path(arg)
    if not cand.is_absolute():
        try:
            cwd = Path(os.readlink(f"{proc_root}/{pid}/cwd"))
            cand = cwd / cand
        except OSError:
            return False
    try:
        if os.path.samefile(cand, target):
            return True
    except OSError:
        if os.path.normpath(str(cand)) == os.path.normpath(str(target)):
            return True
    return _in_sibling_program_folder(cand, target)


def _in_sibling_program_folder(cand: Path, target: Path) -> bool:
    """Nach einem Update laeuft das Skript noch aus dem alten Programmordner,
    der neben dem neuen liegt; der Startpfad zeigt schon auf den neuen."""
    try:
        old_dir = cand.resolve().parent
        new_dir = target.parent.resolve()
    except (OSError, RuntimeError):
        return False
    return old_dir.parent == new_dir.parent and (old_dir / "gnos_ng").is_dir()


def _find_script_ancestors(launch_dir: Path, proc_root: str = "/proc") -> list[tuple[int, str]]:
    """Findet Vorfahren, die gnos-desktop.sh oder start.sh im Programmordner sind (aelteste zuerst)."""
    start_sh = launch_dir / "start.sh"
    desktop_sh = launch_dir / "gnos-desktop.sh"
    found: list[tuple[int, str]] = []
    seen: set[int] = set()
    pid = os.getppid()
    while pid > 1 and pid not in seen:
        seen.add(pid)
        cmdline = _read_cmdline(pid, proc_root)
        for arg in cmdline:
            if _matches_launch_script(arg, pid, start_sh, proc_root):
                found.append((pid, "start.sh"))
                break
            if _matches_launch_script(arg, pid, desktop_sh, proc_root):
                found.append((pid, "gnos-desktop.sh"))
                break
        pid = _read_ppid(pid, proc_root)
    found.reverse()
    return found


def _pid_alive_posix(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
        if stat.rsplit(")", 1)[1].split()[0] == "Z":
            return False
    except (OSError, IndexError):
        pass
    return True


def maybe_detach_from_terminal(
    raw_args: list[str],
    args=None,
    proc_root: str = "/proc",
    launch_dir: Optional[Path] = None,
) -> bool:
    """Wechselt aus dem alten Terminalfenster in den Hintergrundbetrieb.

    Kehrt im Elternprozess nicht zurueck (os._exit(0)), wenn der Umzug
    erfolgreich eingeleitet wurde.  Gibt False zurueck, wenn normal im
    Terminal gestartet werden soll.
    """
    if os.name == "nt" or not sys.platform.startswith("linux"):
        return False
    if _has_blocking_flag(raw_args, args=args):
        return False
    if os.environ.get("GNOS_UI"):
        return False
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return False
    except (OSError, ValueError, AttributeError):
        return False
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        return False
    if os.environ.get("TMUX") or os.environ.get("STY"):
        return False
    if os.environ.get("SSH_CONNECTION") or os.environ.get("SSH_TTY"):
        return False
    if _in_gnos_systemd_service(proc_root=proc_root):
        return False

    launch = launch_dir if launch_dir is not None else upd_paths.launch_path()
    start_sh = launch / "start.sh"
    if not start_sh.is_file():
        return False

    ancestors = _find_script_ancestors(launch, proc_root=proc_root)
    if not any(name == "start.sh" for _pid, name in ancestors):
        return False

    # Endet das alte Terminal, schickt der Kern SIGHUP (und start.sh ein
    # SIGTERM) - der Elternprozess muss das ueberleben, bis der Umzug steht.
    saved = {}
    for signum in (signal.SIGHUP, signal.SIGTERM):
        try:
            saved[signum] = signal.signal(signum, signal.SIG_IGN)
        except (OSError, ValueError):
            pass

    def restore() -> None:
        for signum, handler in saved.items():
            try:
                signal.signal(signum, signal.SIG_DFL if handler is None else handler)
            except (OSError, ValueError):
                pass

    try:
        r_fd, w_fd = os.pipe()
        parent_pid = os.getpid()
        child_pid = os.fork()
    except OSError:
        restore()
        return False

    if child_pid > 0:
        os.close(w_fd)
        status = b""
        try:
            status = os.read(r_fd, 1)
        except OSError:
            pass
        finally:
            try:
                os.close(r_fd)
            except OSError:
                pass
        if status == b"1":
            os._exit(0)
        try:
            os.waitpid(child_pid, 0)
        except OSError:
            pass
        restore()
        return False

    # Kindprozess
    os.close(r_fd)
    try:
        os.setsid()
        devnull = os.open(os.devnull, os.O_RDWR)
        try:
            for fd in (0, 1, 2):
                os.dup2(devnull, fd)
        finally:
            if devnull > 2:
                os.close(devnull)

        # Bei Update-Probebetrieb zuerst die neue PID melden, damit der
        # Waechter den Prozess nicht fuer tot haelt.
        state_file = upd_paths.state_path()
        st = wd.read_state(state_file)
        if st.get("phase") == "trial":
            wd.update_state(state_file, pid=os.getpid())
    except Exception:
        try:
            os.write(w_fd, b"0")
            os.close(w_fd)
        except OSError:
            pass
        os._exit(1)

    # Vorfahren hart beenden (juengsten zuerst: start.sh), damit kein
    # EXIT-Trap laeuft und Mercury weiterlaeuft.
    for anc_pid, _name in reversed(ancestors):
        try:
            os.kill(anc_pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.write(w_fd, b"1")
        os.close(w_fd)
    except OSError:
        pass            # Elternprozess ist schon weg: trotzdem weitermachen

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline and _pid_alive_posix(parent_pid):
        time.sleep(0.02)

    # Ignorierte Signale wuerden an start.sh und gnos vererbt.
    for signum in (signal.SIGHUP, signal.SIGTERM):
        signal.signal(signum, signal.SIG_DFL)
    os.chdir(str(launch))
    os.execv(str(start_sh), [str(start_sh), "--background"] + list(raw_args))
    os._exit(1)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python3 -m gnos_ng.background <write-desktop|refresh-desktop> <launch_dir> [--terminal]",
              file=sys.stderr)
        return 2
    cmd = args[0]
    rest = args[1:]
    terminal = "--terminal" in rest
    rest = [a for a in rest if a != "--terminal"]
    if not rest:
        print("missing launch_dir", file=sys.stderr)
        return 2
    launch_dir = Path(rest[0])
    if cmd == "write-desktop":
        write_desktop(launch_dir, terminal=terminal)
        return 0
    if cmd == "refresh-desktop":
        refresh_desktop(launch_dir)
        return 0
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
