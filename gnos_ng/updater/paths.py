"""Pfade und Zustandsdatei des Selbst-Updates.

Programmordner (``install_root``) ist der echte Ordner, in dem ``gnos_ng``
liegt.  Unter Linux starten Dienst, ``start.sh`` und Desktop-Symbol ueber
einen festen Pfad (``launch_path``); nach dem ersten Update ist das ein
Symlink auf den versionierten Ordner (``gnos-ng-0.42.1``).  Unter Windows
liegt jede Version in einem eigenen Ordner neben der alten
(``C:\\gnos\\gnos-ng-0.42.1``), Verknuepfungen werden umgestellt.

Der Arbeitsordner (Downloads, Zustand, Logs, Sicherungen) liegt ausserhalb
der Programmordner: Linux ``~/.local/share/gnos-ng/updates``, Windows
``<Elternordner>\\gnos-ng-updates`` (portabel: nichts ausserhalb von
``C:\\gnos``).  ``GNOS_UPDATE_WORK`` ueberschreibt ihn (Tests).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Optional

import gnos_ng

STATE_NAME = "state.json"
MARK_DIR = ".gnos-update-dir"            # Ordner vom Updater angelegt
MARK_INCOMPLETE = ".gnos-update-incomplete"
MARK_OWNER = ".gnos-update-owner"


def platform_name() -> str:
    return "windows" if os.name == "nt" else "linux"


def install_root() -> Path:
    """Echter Programmordner (Elternordner des Pakets ``gnos_ng``)."""
    override = os.environ.get("GNOS_UPDATE_ROOT")
    if override:
        return Path(override).resolve()
    return Path(gnos_ng.__file__).resolve().parent.parent


def _legacy_work_dir(root: Path) -> Path:
    if platform_name() == "windows":
        return root.parent / "gnos-ng-updates"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "gnos-ng" / "updates"


def work_dir(root: Optional[Path] = None) -> Path:
    override = os.environ.get("GNOS_UPDATE_WORK")
    if override:
        return Path(override)
    root = (root or install_root()).resolve()
    legacy = _legacy_work_dir(root)
    state = read_json(legacy / STATE_NAME) or {}
    if state.get("phase") in ("trial", "rolling_back", "rollback_failed") and any(
        state.get(field) and Path(state[field]).resolve() == root
        for field in ("old_dir", "new_dir", "launch")
    ):
        return legacy
    launch = launch_path(root, legacy)
    key = hashlib.sha256(os.fsencode(os.path.normcase(str(launch)))).hexdigest()[:24]
    return legacy / key


def state_path(work: Optional[Path] = None) -> Path:
    return (work or work_dir()) / STATE_NAME


def launch_path(root: Optional[Path] = None, work: Optional[Path] = None) -> Path:
    """Fester Startpfad: Symlink im Elternordner, der auf ``root`` zeigt.

    Gemerkt in ``install.json`` des Arbeitsordners; sonst wird im
    Elternordner nach einem Symlink auf ``root`` gesucht; sonst ``root``.
    """
    root = (root or install_root()).resolve()
    if platform_name() == "windows":
        return root
    work = work or work_dir(root)
    try:
        data = json.loads((work / "install.json").read_text(encoding="utf-8"))
        cand = Path(data.get("launch", ""))
        if cand.is_symlink() and cand.resolve() == root:
            return cand
    except (OSError, ValueError, TypeError):
        pass
    try:
        for entry in root.parent.iterdir():
            if entry.is_symlink():
                try:
                    if entry.resolve() == root:
                        return entry
                except OSError:
                    continue
    except OSError:
        pass
    return root


def remember_launch(launch: Path, work: Optional[Path] = None) -> None:
    work = work or work_dir()
    data = read_json(work / "install.json") or {}
    data.update(launch=str(launch), time=time.time())
    write_json(work / "install.json", data)


def remember_install(launch: Path, active: Path, version: str,
                     work: Optional[Path] = None) -> None:
    """Startpfad und aktive (bestaetigte) Installation merken; liest das
    Setup ueber ``updater/locate.py``."""
    work = work or work_dir()
    data = read_json(work / "install.json") or {}
    data.update(launch=str(launch), active=str(Path(active).resolve()), version=version,
                platform=platform_name(), time=time.time())
    if data != (read_json(work / "install.json") or {}):
        write_json(work / "install.json", data)


def version_dir_name(base_name: str, old: str, new: str) -> str:
    """Name des neuen Programmordners: Version im Namen ersetzen, sonst anhaengen.

    Steht eine andere Versionsnummer am Namensende (Ordner wurde z. B. vom
    Setup in-place aktualisiert), wird diese ersetzt statt eine zweite
    anzuhaengen.
    """
    if old and old in base_name:
        return base_name.replace(old, new)
    m = re.search(r"\d+\.\d+\.\d+$", base_name)
    if m:
        return base_name[:m.start()] + new
    return f"{base_name}-{new}"


def read_json(path: Path) -> Optional[dict]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json(path: Path, data: dict) -> None:
    """Atomar schreiben (tmp + replace), Rechte 600."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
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


def python_for(root: Path) -> Path:
    """Python-Interpreter fuer einen Programmordner."""
    if platform_name() == "windows":
        return root / "python" / "python.exe"
    return Path(sys.executable)


def is_dev_checkout(root: Path) -> bool:
    return (root / ".git").exists()
