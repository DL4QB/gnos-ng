"""Fehlerprotokoll als ZIP fuer das Selbst-Update.

``build_report`` packt ``info.json`` plus Diagnose-Dateien (Logs, Konfiguration)
in ein ZIP.  INI-Dateien werden vorher geschwaerzt (``redact_ini_text``), damit
keine Geheimnisse (Passwoerter, Schluessel, Tokens) im Protokoll landen.
"""

from __future__ import annotations

import json
import os
import platform
import re
import time
import zipfile
from pathlib import Path

SECRET_KEYS = ("password", "password_hash", "secret", "secrets", "token",
               "key", "passwd")

_MAX_FILE = 5 * 1024 * 1024  # 5 MiB

_KEY_VALUE = re.compile(r"^(\s*)([A-Za-z0-9_.\-]+)(\s*[=:]\s*)(.*)$")


def _redact_line(line):
    match = _KEY_VALUE.match(line)
    if match is None:
        return line
    key = match.group(2)
    if any(secret in key.lower() for secret in SECRET_KEYS):
        return match.group(1) + key + match.group(3) + "***"
    return line


def redact_ini_text(text):
    """Werte geheimer Schluessel in einem INI-Text durch ``***`` ersetzen."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    return "\n".join(_redact_line(line) for line in text.splitlines())


def _log_bytes(data, tail_lines, max_bytes):
    """Log kuerzen: nur die letzten ``tail_lines`` Zeilen, hoechstens 5 MiB."""
    if len(data) > max_bytes:
        data = data[-max_bytes:]
    text = data.decode("utf-8", "replace")
    lines = text.splitlines()
    if len(lines) > tail_lines:
        text = "\n".join(lines[-tail_lines:])
    return text.encode("utf-8")


def _chmod_600(path):
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def build_report(out_path, info, files, ini_files=(), tail_lines=3000):
    """Fehlerprotokoll-ZIP schreiben; Rueckgabe: ``out_path``."""
    out_path = Path(out_path)
    data = dict(info)
    data.setdefault("python", platform.python_version())
    data.setdefault("platform", platform.platform())
    data.setdefault("time", time.time())

    missing = []
    for name, path in list(files) + list(ini_files):
        if not Path(path).is_file():
            missing.append(name)
    if missing:
        data["missing"] = sorted(missing)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, path in files:
            p = Path(path)
            if not p.is_file():
                continue
            with p.open("rb") as src:
                src.seek(max(0, os.fstat(src.fileno()).st_size - _MAX_FILE))
                zf.writestr(name, _log_bytes(src.read(_MAX_FILE), tail_lines, _MAX_FILE))
        for name, path in ini_files:
            p = Path(path)
            if not p.is_file():
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            zf.writestr(name, redact_ini_text(text).encode("utf-8"))
        zf.writestr("info.json", json.dumps(data, indent=2, sort_keys=True))

    _chmod_600(out_path)
    return out_path
