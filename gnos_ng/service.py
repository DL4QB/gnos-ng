"""Verwaltung und Diagnose fuer den Linux-Systemdienst (systemd + tmux)."""

from __future__ import annotations

import argparse
import configparser
import getpass
import grp
import json
import os
import pwd
import re
import shlex
import shutil
import signal
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from . import launch as launch_mod
from . import platform_support
from . import startcheck
from .updater import paths as upd_paths

SERVICE_NAME = "gnos-ng.service"
SERVICE_PATH = Path("/etc/systemd/system") / SERVICE_NAME
MANAGED_MARKER = "# Managed by gnos-service.sh"
TMUX_SESSION = "gnos"
SERVICE_START_MARKER = "# gnos-service-arg-handled"


class ServiceError(RuntimeError):
    """Verstaendlicher Fehler bei Einrichtung oder Steuerung des Systemdienstes."""


def is_linux() -> bool:
    return os.name != "nt" and sys.platform.startswith("linux")


def systemd_running() -> bool:
    return is_linux() and Path("/run/systemd/system").is_dir() and bool(shutil.which("systemctl"))


def resolve_launch_dir(hint_dir: Optional[Path] = None) -> Path:
    """Ermittelt den festen Startpfad (Symlink bleibt erhalten, kein Aufloesen
    auf einen versionierten Update-Unterordner)."""
    cand = Path(os.path.abspath(str(hint_dir))) if hint_dir else None
    if cand is not None:
        if cand.is_symlink() and (cand / "gnos_ng" / "__init__.py").is_file():
            return cand
        resolved = cand.resolve()
        lp = upd_paths.launch_path(root=resolved)
        if lp.is_symlink() and lp.resolve() == resolved:
            return lp
        if (cand / "gnos_ng" / "__init__.py").is_file():
            return cand
        return resolved
    return upd_paths.launch_path()


def validate_install_dir(launch_dir: Path) -> None:
    """Prueft, ob ``launch_dir`` eine gueltige, aktive gnos-ng-Installation ist."""
    if not is_linux():
        raise ServiceError("Systemd service management is only available on Linux.")
    if not launch_dir.is_dir() or not (launch_dir / "gnos_ng" / "__init__.py").is_file():
        raise ServiceError(
            f"Not a gnos-ng program directory: {launch_dir}. "
            "Run this script inside your installed gnos-ng directory."
        )
    if ".failed-" in launch_dir.name or (launch_dir / upd_paths.MARK_INCOMPLETE).exists():
        raise ServiceError(
            f"{launch_dir} is an incomplete or rolled-back update folder. "
            "Use the active installation directory instead."
        )
    real = launch_dir.resolve()
    inst = upd_paths.read_json(upd_paths.work_dir(real) / "install.json")
    if inst and inst.get("active"):
        try:
            active_real = Path(inst["active"]).resolve()
        except OSError:
            active_real = None
        if active_real and active_real.is_dir() and active_real != real:
            hint = inst.get("launch") or str(active_real)
            raise ServiceError(
                f"{launch_dir} is an older version folder. "
                f"Active installation is {hint} - run {hint}/gnos-service.sh instead."
            )


def config_from_start_sh(start_sh: Path, base_dir: Path) -> Optional[Path]:
    """Liest den Konfigurationspfad aus ``start.sh`` (analog zu launch.py)."""
    raw = launch_mod._config_from_start_sh(start_sh)
    if not raw:
        return None
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        p = base_dir / p
    return Path(os.path.abspath(str(p)))


def _parse_ini_check(path: Path) -> configparser.ConfigParser:
    if not path.is_file():
        raise ServiceError(f"Configuration file not found: {path}")
    cp = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        raw = path.read_text(encoding="utf-8-sig")
        cp.read_string(raw)
    except (OSError, configparser.Error, UnicodeDecodeError) as exc:
        raise ServiceError(f"Cannot read configuration {path}: {exc}") from exc
    if not cp.sections():
        raise ServiceError(f"Configuration file {path} is empty or invalid.")
    return cp


def detect_config_path(launch_dir: Path, explicit_cfg: Optional[str] = None) -> tuple[Path, configparser.ConfigParser]:
    """Findet und prueft die gnos.ini der Installation."""
    if explicit_cfg:
        cand = Path(os.path.expanduser(explicit_cfg))
        if not cand.is_absolute():
            cand = Path.cwd() / cand
        cand = Path(os.path.abspath(str(cand)))
        return cand, _parse_ini_check(cand)

    start_sh = launch_dir / "start.sh"
    if start_sh.is_file():
        from_sh = config_from_start_sh(start_sh, launch_dir)
        if from_sh is not None:
            return from_sh, _parse_ini_check(from_sh)

    inst_inis = sorted(launch_dir.glob("instances/*/gnos.ini"))
    if len(inst_inis) == 1:
        cand = inst_inis[0]
        return cand, _parse_ini_check(cand)
    if len(inst_inis) > 1:
        listed = ", ".join(str(p) for p in inst_inis)
        raise ServiceError(
            f"Multiple instance configurations found ({listed}). "
            "Specify one with --config <path>."
        )

    for cand in (launch_dir / "etc" / "gnos.ini", Path.home() / ".config" / "gnos-ng" / "gnos.ini"):
        if cand.is_file():
            return cand, _parse_ini_check(cand)

    raise ServiceError(
        "No gnos.ini configuration found (checked start.sh, instances/*/gnos.ini, "
        f"{launch_dir / 'etc' / 'gnos.ini'}, and ~/.config/gnos-ng/gnos.ini). "
        "Run ./setup.sh first or pass --config <path>."
    )


def parse_service_unit(unit_path: Path = SERVICE_PATH) -> dict:
    """Liest Metadaten einer vorhandenen systemd-Unit-Datei."""
    info = {
        "exists": False,
        "managed": False,
        "user": "",
        "working_dir": "",
        "exec_start": "",
    }
    if not unit_path.is_file():
        return info
    try:
        text = unit_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return info
    info["exists"] = True
    info["managed"] = MANAGED_MARKER in text
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("User="):
            info["user"] = s.split("=", 1)[1].strip()
        elif s.startswith("WorkingDirectory="):
            info["working_dir"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("ExecStart="):
            info["exec_start"] = s.split("=", 1)[1].strip()
    return info


def _has_radio_ports(cp: configparser.ConfigParser) -> bool:
    for sec in cp.sections():
        if sec.lower().startswith("port:"):
            modem = cp.get(sec, "modem", fallback="").strip().lower()
            if modem in ("mercury", "direwolf", "ax25", "kiss", "auto"):
                return True
    transport = cp.get("mercury", "transport", fallback="").strip().lower()
    return transport not in ("", "none", "off", "no")


def _missing_radio_groups(username: str, cp: configparser.ConfigParser) -> list[str]:
    if not _has_radio_ports(cp):
        return []
    try:
        pw = pwd.getpwnam(username)
    except KeyError:
        return []
    user_groups = {g.gr_name for g in grp.getgrall() if username in g.gr_mem}
    try:
        user_groups.add(grp.getgrgid(pw.pw_gid).gr_name)
    except KeyError:
        pass
    missing = []
    for req in ("dialout", "audio"):
        try:
            grp.getgrnam(req)
        except KeyError:
            continue
        if req not in user_groups:
            missing.append(req)
    return missing


def _web_summary(cp: configparser.ConfigParser) -> dict:
    enabled_raw = cp.get("web", "enabled", fallback="no").strip().lower()
    enabled = enabled_raw in ("yes", "true", "1", "on")
    https_on = cp.get("web", "https", fallback="yes").strip().lower() not in ("no", "false", "0", "off")
    scheme = "https" if https_on else "http"
    try:
        port = cp.getint("web", "port", fallback=8780)
    except ValueError:
        port = 8780
    if not (1 <= port <= 65535):
        port = 8780
    host = cp.get("web", "host", fallback="127.0.0.1").strip() or "127.0.0.1"
    local_host = "127.0.0.1" if host in ("0.0.0.0", "::", "localhost", "") else host
    local_url = f"{scheme}://{local_host}:{port}/"
    reachable = False
    if enabled:
        reachable = launch_mod._ping_web(f"{local_url}api/ping", timeout=1.5)
    return {
        "enabled": enabled,
        "host": host,
        "port": port,
        "scheme": scheme,
        "local_url": local_url,
        "reachable": reachable,
    }


def _systemd_quote(val: str) -> str:
    return '"' + str(val).replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_service_unit(
    username: str,
    groupname: str,
    launch_dir: Path,
    cfg_path: Path,
    python_exe: Path,
    extra_args: list[str] | tuple[str, ...] = (),
    has_rigctld: bool = False,
    unit_name: str = SERVICE_NAME,
) -> str:
    """Erzeugt den Inhalt von /etc/systemd/system/gnos-ng.service."""
    after_units = ["network-online.target", "sound.target"]
    wants_units = ["network-online.target"]
    if has_rigctld:
        after_units.append("rigctld-gnos.service")
        wants_units.append("rigctld-gnos.service")

    py_dir = str(python_exe.parent)
    default_path = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
    env_lines = [
        "Environment=TERM=xterm-256color",
        "Environment=GNOS_SERVICE=1",
        f"Environment=GNOS_SERVICE_UNIT={unit_name}",
        "Environment=GNOS_NO_BROWSER=1",
        f"Environment={_systemd_quote(f'GNOS_SERVICE_CONFIG={cfg_path}')}",
        f"Environment={_systemd_quote(f'GNOS_PYTHON={python_exe}')}",
    ]
    if py_dir not in default_path.split(":"):
        env_lines.append(f"Environment={_systemd_quote(f'PATH={py_dir}:{default_path}')}")
    if extra_args:
        joined = " ".join(shlex.quote(str(a)) for a in extra_args)
        env_lines.append(f"Environment={_systemd_quote(f'GNOS_SERVICE_ARGS={joined}')}")

    exec_start = f'/bin/bash "{launch_dir}/gnos-service.sh" _run'
    lines = [
        f"{MANAGED_MARKER} (re-run ./gnos-service.sh enable to update)",
        "[Unit]",
        f'Description=gnos-ng Service (tmux session "{TMUX_SESSION}")',
        f"After={' '.join(after_units)}",
        f"Wants={' '.join(wants_units)}",
        "StartLimitIntervalSec=300",
        "StartLimitBurst=10",
        "",
        "[Service]",
        "Type=simple",
        f"User={username}",
        f"Group={groupname}",
        f"WorkingDirectory={launch_dir}",
        *env_lines,
        f"ExecStart={exec_start}",
        "Restart=always",
        "RestartSec=10",
        "KillMode=mixed",
        "SendSIGKILL=no",
        "TimeoutStopSec=infinity",
        "",
        "[Install]",
        "WantedBy=multi-user.target",
        "",
    ]
    return "\n".join(lines)


def _pid_in_gnos_service(pid: int, proc_root: str = "/proc") -> bool:
    try:
        cgroup = Path(proc_root, str(pid), "cgroup").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    m = re.search(r"/([\w@.-]+\.service)\s*$", cgroup, re.MULTILINE)
    if m and m.group(1) not in ("user@1000.service",) and "gnos" in m.group(1):
        return True
    try:
        raw = Path(proc_root, str(pid), "environ").read_bytes()
        for item in raw.split(b"\0"):
            if item == b"GNOS_SERVICE=1":
                return True
    except OSError:
        pass
    return False


def find_conflicting_processes(
    cfg_path: Path,
    launch_dir: Optional[Path] = None,
    proc_root: str = "/proc",
) -> list[dict]:
    """Findet laufende gnos-Instanzen ausserhalb des systemd-Dienstes."""
    from .config import Config

    cfg = Config(str(cfg_path))
    conflicts: list[dict] = []
    seen_pids: set[int] = set()

    # 1. Startcheck: Datenpfade / Instanz-Lock
    try:
        foreign = startcheck.find_foreign_instances(cfg, proc_root=proc_root)
    except Exception:
        foreign = []
    for inst in foreign:
        if _pid_in_gnos_service(inst.pid, proc_root=proc_root):
            continue
        seen_pids.add(inst.pid)
        conflicts.append({"pid": inst.pid, "cmd": inst.cmdline, "reason": "same data paths"})

    # 2. Gleiche Konfiguration oder gleicher Programmordner
    cfg_resolved = cfg_path.resolve()
    launch_resolved = launch_dir.resolve() if launch_dir else None
    own = os.getpid()
    if os.path.isdir(proc_root):
        for entry in os.listdir(proc_root):
            if not entry.isdigit():
                continue
            pid = int(entry)
            if pid == own or pid in seen_pids:
                continue
            args = startcheck._read_args(proc_root, entry)
            if not startcheck._is_gnos_process(args):
                continue
            if _pid_in_gnos_service(pid, proc_root=proc_root):
                continue
            other_cfg_arg = startcheck._config_argument(args)
            cwd = startcheck._read_cwd(proc_root, entry)
            same = False
            if other_cfg_arg:
                env = startcheck._read_environ(proc_root, entry)
                other_cfg = startcheck._expand_foreign_path(other_cfg_arg, cwd or Path("/"), env)
                if other_cfg and other_cfg == cfg_resolved:
                    same = True
            elif launch_resolved and cwd and cwd.resolve() == launch_resolved:
                same = True
            if same:
                seen_pids.add(pid)
                conflicts.append({"pid": pid, "cmd": " ".join(args), "reason": "same config/install"})

    return conflicts


def stop_processes_gracefully(pids: list[int], timeout_s: float = 15.0) -> list[int]:
    """Beendet laufende Fremdprozesse geordnet mit SIGTERM (nie sofort SIGKILL)."""
    targets = [int(p) for p in pids if int(p) > 0]
    for pid in targets:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + max(1.0, float(timeout_s))
    while time.monotonic() < deadline:
        alive = [p for p in targets if platform_support._proc_alive_not_zombie(p)]
        if not alive:
            return []
        time.sleep(0.25)
    return [p for p in targets if platform_support._proc_alive_not_zombie(p)]


def patch_start_sh(launch_dir: Path) -> tuple[bool, str]:
    """Ergaenzt ein von setup.sh erzeugtes ``start.sh`` idempotent um ``--service``
    und nicht-interaktives ``sudo -n`` im Dienstbetrieb.

    Benutzereigene Skripte ohne ``# created by setup.sh`` bleiben unberuehrt.
    """
    start_sh = launch_dir / "start.sh"
    if not start_sh.is_file():
        return False, "no start.sh"
    try:
        raw = start_sh.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        return False, f"read failed: {exc}"
    if "# created by setup.sh" not in raw:
        return False, "custom start.sh untouched"

    nl = "\r\n" if "\r\n" in raw else "\n"
    out = raw
    changed = False

    if SERVICE_START_MARKER not in out:
        lines = out.splitlines()
        block = [
            SERVICE_START_MARKER,
            'if [ "${GNOS_SERVICE:-0}" != "1" ]; then',
            '    for _gnos_arg in "$@"; do',
            '        if [ "$_gnos_arg" = "--service" ]; then',
            '            _GNOS_SH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -L)"',
            '            exec "$_GNOS_SH_DIR/gnos-service.sh" start',
            "        fi",
            "    done",
            "fi",
        ]
        # Direkt nach 'set -u' (oder Header-Kommentaren) einfuegen, noch vor Mercury/rigctld.
        insert_at = None
        for idx, line in enumerate(lines):
            if line.strip() == "set -u":
                insert_at = idx + 1
                break
        if insert_at is None:
            insert_at = 1 if lines and lines[0].startswith("#!") else 0
        lines[insert_at:insert_at] = block
        out = nl.join(lines) + nl
        changed = True

    old_sudo = "sudo systemctl start rigctld-gnos.service 2>/dev/null || true"
    new_sudo = (
        'if [ "${GNOS_SERVICE:-0}" = "1" ]; then '
        "sudo -n systemctl start rigctld-gnos.service >/dev/null 2>&1 || true; "
        "else sudo systemctl start rigctld-gnos.service 2>/dev/null || true; fi"
    )
    if old_sudo in out and new_sudo not in out:
        out = out.replace(old_sudo, new_sudo)
        changed = True

    if not changed:
        return False, "already up to date"

    mode = None
    try:
        mode = start_sh.stat().st_mode & 0o777
    except OSError:
        pass
    tmp = start_sh.with_name(start_sh.name + ".gnos-service.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        fh.write(out)
    bash = shutil.which("bash")
    if bash:
        chk = subprocess.run([bash, "-n", str(tmp)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if chk.returncode != 0:
            tmp.unlink(missing_ok=True)
            return False, f"bash -n rejected patched start.sh: {chk.stderr.decode('utf-8', 'replace').strip()}"
    if mode is not None:
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
    else:
        os.chmod(tmp, 0o755)
    os.replace(tmp, start_sh)
    return True, "start.sh updated for --service"


def inspect_environment(
    hint_dir: Optional[Path] = None,
    explicit_cfg: Optional[str] = None,
    extra_args: list[str] | tuple[str, ...] = (),
) -> dict:
    """Sammelt Installations-, Konfigurations- und Dienststatus als Dictionary."""
    launch_dir = resolve_launch_dir(hint_dir)
    validate_install_dir(launch_dir)
    cfg_path, cp = detect_config_path(launch_dir, explicit_cfg=explicit_cfg)
    username = getpass.getuser()
    pw = pwd.getpwnam(username)
    groupname = grp.getgrgid(pw.pw_gid).gr_name
    python_exe = Path(os.path.abspath(sys.executable))
    has_rigctld = Path("/etc/systemd/system/rigctld-gnos.service").is_file()
    unit_info = parse_service_unit(SERVICE_PATH)
    conflicts = find_conflicting_processes(cfg_path, launch_dir=launch_dir)
    web = _web_summary(cp)
    missing_groups = _missing_radio_groups(username, cp)
    unit_text = render_service_unit(
        username=username,
        groupname=groupname,
        launch_dir=launch_dir,
        cfg_path=cfg_path,
        python_exe=python_exe,
        extra_args=extra_args,
        has_rigctld=has_rigctld,
    )
    return {
        "ok": True,
        "launch_dir": str(launch_dir),
        "real_dir": str(launch_dir.resolve()),
        "config_path": str(cfg_path),
        "user": username,
        "group": groupname,
        "python": str(python_exe),
        "has_start_sh": (launch_dir / "start.sh").is_file(),
        "has_rigctld": has_rigctld,
        "has_radio": _has_radio_ports(cp),
        "missing_groups": missing_groups,
        "web": web,
        "unit": unit_info,
        "conflicts": conflicts,
        "unit_text": unit_text,
    }


def cli_start_service(raw_args: list[str], launch_hint: Optional[Path] = None) -> int:
    """Wird aufgerufen, wenn ``gnos-ng --service`` ausserhalb von systemd startet."""
    if not is_linux():
        print("gnos-ng: --service is only supported on Linux.", file=sys.stderr)
        return 2
    launch_dir = resolve_launch_dir(launch_hint or Path(__file__).resolve().parent.parent)
    svc_script = launch_dir / "gnos-service.sh"
    if not SERVICE_PATH.is_file():
        hint = f"{svc_script} enable" if svc_script.is_file() else "./gnos-service.sh enable"
        print(
            f"gnos-ng: systemd service ({SERVICE_NAME}) is not installed yet.\n"
            f"Enable it first with: {hint}",
            file=sys.stderr,
        )
        return 1
    if svc_script.is_file():
        res = subprocess.run(["/bin/bash", str(svc_script), "start"], cwd=str(launch_dir))
        return res.returncode
    if os.geteuid() == 0:
        cmd = ["systemctl", "start", SERVICE_NAME]
    else:
        cmd = ["sudo", "systemctl", "start", SERVICE_NAME]
    res = subprocess.run(cmd)
    return res.returncode


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="gnos_ng.service")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_dir = sub.add_parser("resolve-dir")
    p_dir.add_argument("hint", nargs="?", default=None)

    p_insp = sub.add_parser("inspect")
    p_insp.add_argument("--dir", dest="hint_dir", default=None)
    p_insp.add_argument("--config", default=None)
    p_insp.add_argument("--args", dest="extra_args", default="")

    p_stop = sub.add_parser("stop-conflicts")
    p_stop.add_argument("--timeout", type=float, default=15.0)
    p_stop.add_argument("pids", nargs="*", type=int)

    p_patch = sub.add_parser("patch-start-sh")
    p_patch.add_argument("dir")

    args = ap.parse_args(argv)
    if args.cmd == "resolve-dir":
        print(resolve_launch_dir(Path(args.hint) if args.hint else None))
        return 0
    if args.cmd == "inspect":
        try:
            extra = shlex.split(args.extra_args) if args.extra_args else []
        except ValueError as exc:
            print(json.dumps({"ok": False, "error": f"Invalid --args syntax: {exc}"}))
            return 1
        try:
            data = inspect_environment(
                hint_dir=Path(args.hint_dir) if args.hint_dir else None,
                explicit_cfg=args.config,
                extra_args=extra,
            )
            print(json.dumps(data))
            return 0
        except ServiceError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return 1
    if args.cmd == "stop-conflicts":
        remaining = stop_processes_gracefully(args.pids, timeout_s=args.timeout)
        print(json.dumps({"remaining": remaining}))
        return 0 if not remaining else 1
    if args.cmd == "patch-start-sh":
        changed, msg = patch_start_sh(Path(args.dir))
        print(json.dumps({"changed": changed, "message": msg}))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
