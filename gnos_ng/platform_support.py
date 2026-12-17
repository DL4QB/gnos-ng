"""Plattformabhaengige Betriebssystem-Zugriffe (gekapselt)."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import webbrowser

CREATE_BREAKAWAY_FROM_JOB = 0x01000000
CREATE_NO_WINDOW = 0x08000000


def _proc_alive_not_zombie(pid: int) -> bool:
    """True, solange ``pid`` in ``/proc`` existiert und kein Zombie ('Z') ist."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read()
    except OSError:
        return False
    rparen = raw.rfind(b")")
    if rparen >= 0:
        rest = raw[rparen + 1 :].strip().split(None, 1)
        if rest and rest[0] == b"Z":
            return False
    return True


def terminate_mercury(match: str, logger=None) -> list[int]:
    """Beendet Mercury-Prozesse, deren Kommandozeile `match` enthaelt.

    Linux: ueber /proc.  Windows/macOS: der portable Launcher bzw. das
    Betriebssystem uebernimmt das; hier wird nichts getan.
    """
    if not sys.platform.startswith("linux") or not match:
        return []
    pids: list[int] = []
    try:
        entries = os.listdir("/proc")
    except OSError:
        return []
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/cmdline", "rb") as fh:
                argv = fh.read().decode("utf-8", "replace").split("\0")
        except OSError:
            continue
        if not argv or "mercury" not in os.path.basename(argv[0]).lower():
            continue
        if match in " ".join(argv):
            pids.append(int(entry))
    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
            if logger:
                logger.info("Mercury stopped (PID %s, %s)", pid, match)
        except OSError:
            pass
    deadline = time.time() + 8.0
    while time.time() < deadline and any(_proc_alive_not_zombie(p) for p in pids):
        time.sleep(0.2)
    for pid in pids:
        if not _proc_alive_not_zombie(pid):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
    return pids


def _neutral_cwd() -> str:
    """Neutrales Arbeitsverzeichnis fuer gestartete Fremdprozesse (Windows).

    Browser/Editor duerfen den Programmordner nicht als Arbeitsverzeichnis
    erben, sonst halten sie ihn offen und das Selbst-Update kann ihn nicht
    umbenennen.  Benutzerverzeichnis, sonst SystemRoot, sonst Laufwerkswurzel.
    """
    home = os.path.expanduser("~")
    if home and os.path.isdir(home):
        return home
    root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if root and os.path.isdir(root):
        return root
    return os.path.abspath(os.sep)


def _open_url_fallback(url: str) -> bool:
    """Rueckfall ohne Breakaway; auf Windows mit neutralem cwd, soweit die
    Python-Version es erlaubt (kein os.chdir im laufenden Prozess)."""
    if os.name == "nt" and hasattr(os, "startfile"):
        cwd = _neutral_cwd()
        try:
            os.startfile(url, cwd=cwd)
            return True
        except (TypeError, OSError):
            pass
    return bool(webbrowser.open(url))


def open_url_detached(url: str) -> bool:
    """Oeffnet eine http/https-URL im Standardbrowser.

    Unter Windows loest ``CREATE_BREAKAWAY_FROM_JOB`` den gestarteten
    Browser aus dem Job-Objekt des Starters, damit er dessen Ende
    (z. B. beim Selbst-Update) ueberlebt.  Gestartet wird mit einem
    neutralen Arbeitsverzeichnis (Benutzerverzeichnis, sonst SystemRoot),
    damit der Browser nicht den Programmordner offen haelt.  Bei ``OSError``
    (aelterer Starter ohne ``BREAKAWAY_OK``) Rueckfall auf ``webbrowser.open``.
    """
    if not isinstance(url, str) or not (
        url.startswith("http://") or url.startswith("https://")
    ):
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return False
    if sys.platform.startswith("linux") and not (
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    ):
        return False
    if os.name == "nt" or sys.platform.startswith("win"):
        cwd = _neutral_cwd()
        try:
            subprocess.Popen(
                ["rundll32.exe", "url.dll,FileProtocolHandler", url],
                cwd=cwd,
                creationflags=CREATE_BREAKAWAY_FROM_JOB | CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
            return True
        except OSError:
            return _open_url_fallback(url)
    return bool(webbrowser.open(url))
