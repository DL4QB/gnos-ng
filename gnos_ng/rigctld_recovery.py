"""Begrenzte Wiederherstellung eines rigctld mit veraltetem USB-FD.

Nur der eindeutig erkannte, dedizierte systemd-Dienst eines inaktiven
Funkgeraets darf neu gestartet werden. Unit-Dateien und Profile bleiben
unveraendert; bei fehlenden Belegen wird ausschliesslich protokolliert.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from typing import Optional

from . import cat, rigdetect

_log = logging.getLogger(__name__)
_UNIT = re.compile(r"^rigctld-[A-Za-z0-9_.@-]+\.service$")
_SERIAL = re.compile(r"^/dev/tty(?:USB|ACM)\d+$")
_LAST_ATTEMPT: dict[tuple[int, str], float] = {}
_COOLDOWN = 300.0


def _unit_for_pid(pid: int, proc: str = "/proc") -> str:
    try:
        with open(f"{proc}/{pid}/cgroup", encoding="utf-8") as fh:
            units = [part.strip() for part in fh.read().split("/")
                     if _UNIT.fullmatch(part.strip())]
        return units[-1] if len(units) == 1 else ""
    except (OSError, ValueError):
        return ""


def _fd_state(pid: int, device: str, proc: str = "/proc") -> tuple[str, str]:
    """(Zustand, FD-Ziel): stale nur bei eindeutig geloeschtem Serial-FD."""
    if not device.startswith("/dev/serial/by-id/") or not os.path.exists(device):
        return "no_stable_device", ""
    current = os.path.realpath(device)
    serial_fds = []
    try:
        for entry in os.scandir(f"{proc}/{pid}/fd"):
            try:
                target = os.readlink(entry.path)
            except OSError:
                continue
            bare = target.removesuffix(" (deleted)")
            if _SERIAL.fullmatch(bare):
                serial_fds.append(target)
    except OSError:
        return "fd_unavailable", ""
    if len(serial_fds) != 1:
        return "fd_ambiguous", ", ".join(serial_fds[:3])
    fd = serial_fds[0]
    if fd == current:
        return "current", fd
    if fd.endswith(" (deleted)") and fd.removesuffix(" (deleted)") != current:
        return "stale", fd
    return "fd_mismatch", fd


def _systemd_state(unit: str) -> dict[str, str]:
    try:
        result = subprocess.run(
            ["systemctl", "show", unit, "--property=MainPID,ActiveState,FragmentPath"],
            capture_output=True, text=True, timeout=3, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if result.returncode:
        return {}
    return dict(line.split("=", 1) for line in result.stdout.splitlines()
                if "=" in line)


def _has_tcp_clients(port: int) -> Optional[bool]:
    """Unbekannter Verbindungszustand sperrt die Reparatur ebenfalls."""
    try:
        result = subprocess.run(["ss", "-H", "-tn", "state", "established"],
                                capture_output=True, text=True, timeout=2,
                                check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    for line in result.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-2].rsplit(":", 1)[-1] == str(port):
            return True
    return False


def _active_endpoint(app, endpoint: str) -> bool:
    try:
        ports = list(app.cfg.ports())
    except Exception:
        return True
    target = cat.parse_rig(endpoint)
    if target is None:
        return True
    for port in ports:
        used = cat.parse_rig(str(getattr(port, "rig", "") or ""))
        if (used is not None and used[1] == target[1]
                and rigdetect._connect_host(used[0]) ==
                rigdetect._connect_host(target[0])):
            return True
    return False


def recover_stale_rigctlds(app, blockers: list[dict]) -> dict:
    """Nur belegte stale-FDs nach lesender CAT-Pruefung neu starten."""
    warnings = []
    restarted = False
    if os.name == "nt":
        return {"restarted": False, "warnings": warnings}
    for info in rigdetect.foreign_rigctlds(include_own=True):
        pid = info.get("pid")
        device = str(info.get("device") or "")
        model = str(info.get("model") or "")
        if not isinstance(pid, int) or model in ("", "1", "2"):
            continue
        unit = _unit_for_pid(pid)
        if not unit:
            _log.info("rigctld recovery: pid=%s model=%s device=%r service unit not verified; no action",
                      pid, model, device)
            continue
        host = rigdetect._connect_host(str(info.get("host") or ""))
        try:
            port = int(info.get("port") or rigdetect.DEFAULT_PORT)
        except ValueError:
            continue
        endpoint = rigdetect._address(host, str(port))
        state, fd = _fd_state(pid, device)
        _log.info("rigctld recovery: pid=%s unit=%s model=%s baud=%s "
                  "endpoint=%s by_id=%r target=%r fd=%r state=%s blockers=%r",
                  pid, unit, model, info.get("baud"), endpoint, device,
                  os.path.realpath(device), fd, state, blockers)
        if state != "stale":
            continue
        try:
            cat.RigctldClient(host, port, timeout=1.5).frequency()
            _log.info("rigctld recovery: pid=%s endpoint=%s answers CAT; no action",
                      pid, endpoint)
            continue
        except (cat.CatError, OSError, ValueError) as exc:
            _log.warning("rigctld recovery: pid=%s endpoint=%s CAT failed: %s",
                         pid, endpoint, exc)
        if blockers or _active_endpoint(app, endpoint):
            warnings.append(f"rigctld {unit} has a stale USB port; repair deferred while radio is in use")
            continue
        status = _systemd_state(unit)
        if (status.get("ActiveState") != "active"
                or status.get("MainPID") != str(pid)
                or not status.get("FragmentPath", "").startswith("/etc/systemd/system/")):
            warnings.append(f"rigctld {unit} has a stale USB port; service ownership could not be verified")
            continue
        clients = _has_tcp_clients(port)
        if clients is not False:
            warnings.append(f"rigctld {unit} has a stale USB port; TCP clients could not be excluded")
            continue
        key = (pid, device)
        now = time.monotonic()
        if now - _LAST_ATTEMPT.get(key, -_COOLDOWN) < _COOLDOWN:
            warnings.append(f"rigctld {unit} recovery cooldown is active")
            continue
        _LAST_ATTEMPT[key] = now
        command = (["systemctl", "restart", unit] if os.geteuid() == 0
                   else ["sudo", "-n", "systemctl", "restart", unit])
        _log.warning("rigctld recovery: restarting stale service unit=%s pid=%s endpoint=%s",
                     unit, pid, endpoint)
        try:
            result = subprocess.run(command, capture_output=True, text=True,
                                    timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            warnings.append(f"rigctld {unit} restart failed: {type(exc).__name__}")
            _log.warning("rigctld recovery: restart failed unit=%s: %s", unit, exc)
            continue
        if result.returncode:
            warnings.append(f"rigctld {unit} restart denied or failed (status {result.returncode})")
            _log.warning("rigctld recovery: restart failed unit=%s status=%s detail=%s",
                         unit, result.returncode, result.stderr.strip()[:300])
        else:
            restarted = True
            _log.info("rigctld recovery: restart completed unit=%s old_pid=%s; CAT will be rescanned",
                      unit, pid)
    return {"restarted": restarted, "warnings": warnings}
