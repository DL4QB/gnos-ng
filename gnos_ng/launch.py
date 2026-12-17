"""Desktop-Starter fuer gnos-ng (ohne Terminalfenster)."""

from __future__ import annotations

import argparse
import fcntl
import os
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from .config import Config
from .platform_support import open_url_detached
from .startcheck import StartCheckError, check_instance_lock
from .updater import paths as upd_paths

PING_TIMEOUT_S = 90.0
PING_POLL_S = 0.25


def _detect_launch_dir() -> Path:
    cwd = Path.cwd()
    if (cwd / "start.sh").is_file() and (cwd / "gnos_ng").is_dir():
        return cwd
    return upd_paths.launch_path()


def _config_from_start_sh(start_sh: Path) -> Optional[str]:
    try:
        text = start_sh.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for pat in (
        r'(?m)^GCONF="([^"$]+)"',
        r"(?m)^GCONF='([^'$]+)'",
        r'(?m)^GCONF=([^\s"$]+)',
        r'--config(?:=|\s+)"([^"$]+)"',
        r"--config(?:=|\s+)'([^'$]+)'",
        r'--config(?:=|\s+)([^\s"$]+)',
    ):
        m = re.search(pat, text)
        if m:
            return m.group(1)
    return None


def _web_endpoints(cfg: Config) -> tuple[str, str]:
    https_on = cfg.getbool("web", "https", True)
    scheme = "https" if https_on else "http"
    port = cfg.getint("web", "port", 8780)
    if not (1 <= port <= 65535):
        port = 8780
    host = (cfg.get("web", "host", "") or "").strip()
    if host in ("", "0.0.0.0", "::", "localhost"):
        host = "127.0.0.1"
    elif ":" in host:
        host = f"[{host}]"
    base = f"{scheme}://{host}:{port}"
    return f"{base}/api/ping", f"{base}/"


def _ping_web(ping_url: str, timeout: float = 2.0) -> bool:
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
    if ping_url.startswith("https://"):
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    req = urllib.request.Request(ping_url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return 200 <= resp.status < 300
    except (OSError, urllib.error.URLError, ValueError):
        return False


def _tail_lines(path: Path, count: int = 12) -> str:
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    if not lines:
        return ""
    return "\n".join(lines[-count:])


def _show_error(message: str) -> None:
    """Zeigt eine sichtbare Fehlermeldung auf dem Desktop (oder stderr)."""
    if shutil.which("zenity"):
        try:
            subprocess.run(
                ["zenity", "--error", "--title=gnos-ng", f"--text={message}"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("kdialog"):
        try:
            subprocess.run(
                ["kdialog", "--error", message, "--title", "gnos-ng"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("notify-send"):
        try:
            subprocess.run(
                ["notify-send", "-u", "critical", "gnos-ng", message],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    if shutil.which("xmessage"):
        try:
            subprocess.run(
                ["xmessage", "-center", message],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=30,
            )
            return
        except (OSError, subprocess.SubprocessError):
            pass
    print(f"gnos-ng: {message}", file=sys.stderr)


def _format_failure_message(reason: str, start_log: Path, gnos_log: Path) -> str:
    parts = [reason]
    tail = _tail_lines(start_log) or _tail_lines(gnos_log)
    log_ref = start_log if start_log.exists() else gnos_log
    parts.append(f"Log: {log_ref}")
    if tail:
        parts.append("")
        parts.append(tail)
    return "\n".join(parts)


def launch(
    argv: Optional[list[str]] = None,
    launch_dir: Optional[Path] = None,
    timeout_s: float = PING_TIMEOUT_S,
) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--config", "-c", default=None)
    known, rest = parser.parse_known_args(argv)

    l_dir = launch_dir if launch_dir is not None else _detect_launch_dir()
    start_sh = l_dir / "start.sh"

    cfg_path = known.config or _config_from_start_sh(start_sh)
    cfg = Config(cfg_path)
    ping_url, web_url = _web_endpoints(cfg)

    log_dir = cfg.log_path.parent
    log_dir.mkdir(parents=True, exist_ok=True)
    start_log = log_dir / "start.log"
    lock_file = log_dir / "launch.lock"

    fd = os.open(str(lock_file), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        waited_for_other = False
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            waited_for_other = True
            fcntl.flock(fd, fcntl.LOCK_EX)

        if waited_for_other:
            # Zweiter schneller Klick: warten bis ping antwortet, dann still enden.
            end = time.monotonic() + min(timeout_s, 15.0)
            while time.monotonic() < end:
                if _ping_web(ping_url):
                    return 0
                time.sleep(PING_POLL_S)
            return 0

        if _ping_web(ping_url):
            open_url_detached(web_url)
            return 0

        try:
            check_instance_lock(cfg)
        except StartCheckError:
            _show_error("gnos is already running in a terminal or as a service")
            return 1

        if not start_sh.is_file():
            _show_error(f"Start script not found: {start_sh}")
            return 1

        env = dict(os.environ)
        env["GNOS_OPEN_BROWSER"] = "1"
        env.pop("GNOS_NO_BROWSER", None)

        cmd = [str(start_sh), "--background"]
        if known.config:
            cmd.extend(["--config", known.config])
        cmd.extend(rest)

        with open(start_log, "a", encoding="utf-8") as log_fh:
            proc = subprocess.Popen(
                cmd,
                cwd=str(l_dir),
                env=env,
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                close_fds=True,
            )

        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if _ping_web(ping_url):
                return 0
            if proc.poll() is not None:
                _show_error(
                    _format_failure_message(
                        f"gnos exited during startup (code {proc.returncode}).",
                        start_log,
                        cfg.log_path,
                    )
                )
                return 1
            time.sleep(PING_POLL_S)

        _show_error(
            _format_failure_message(
                f"gnos did not respond on {ping_url} within {int(timeout_s)}s.",
                start_log,
                cfg.log_path,
            )
        )
        return 1
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        os.close(fd)


def main(argv: Optional[list[str]] = None) -> int:
    return launch(list(sys.argv[1:] if argv is None else argv))


if __name__ == "__main__":
    raise SystemExit(main())
