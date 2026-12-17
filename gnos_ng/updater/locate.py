"""Bestehende gnos-Installation sicher erkennen (fuer setup.sh und das
Windows-Setup beim Upgrade).

Seit dem Selbst-Update (0.42.0) koennen mehrere Programmordner nebeneinander
liegen: die aktive Version, aufgehobene alte Versionen (Marker
``.gnos-update-dir``) und ein zurueckgesprungener Versuch (Marker
``.gnos-update-incomplete``).  Unter Linux zeigt der feste Startpfad als
Symlink auf die aktive Version.  Dieses Modul waehlt daraus genau die
aktive Installation oder meldet, warum es keine eindeutige gibt - es wird
nie geraten.

Eigenstaendig (nur Standardbibliothek, keine Paket-Importe), damit das
Setup es direkt aus dem neuen Paket starten kann:

    python3 -I gnos_ng/updater/locate.py --here <paketordner> [--work DIR] [KANDIDAT ...]

Ausgabe (JSON): ``installs`` (gefundene, je ``root``, ``version``,
``launch``, ``reason``), ``excluded`` (``root``, ``why``), ``error``
(nicht leer = Setup muss abbrechen) und ``choice`` (eindeutige Wahl oder
leer).  Rueckgabe 0 = eindeutig, 1 = keine Installation, 2 = nicht
eindeutig, 3 = Fehlbedienung erkannt.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

MARK_DIR = ".gnos-update-dir"
MARK_INCOMPLETE = ".gnos-update-incomplete"
_VERSION_RE = re.compile(r'__version__\s*=\s*"([^"]+)"')


def is_windows() -> bool:
    return os.name == "nt"


def read_version(root: Path) -> str:
    try:
        text = (root / "gnos_ng" / "__init__.py").read_text(encoding="utf-8")
    except OSError:
        return ""
    m = _VERSION_RE.search(text)
    return m.group(1) if m else ""


def _real(path: Path) -> Path:
    try:
        return Path(os.path.realpath(str(path)))
    except OSError:
        return path


def _same(a: Path, b: Path) -> bool:
    sa, sb = str(_real(a)), str(_real(b))
    if is_windows():
        return sa.rstrip("\\").lower() == sb.rstrip("\\").lower()
    return sa.rstrip("/") == sb.rstrip("/")


def default_work_dirs(cands) -> list:
    """Moegliche Arbeitsordner des Selbst-Updates (install.json)."""
    out = []
    env = os.environ.get("GNOS_UPDATE_WORK")
    if env:
        out.append(Path(env))
    if is_windows():
        for c in cands:
            out.append(_real(Path(c)).parent / "gnos-ng-updates")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
        out.append(Path(base) / "gnos-ng" / "updates")
    return out


def read_install_records(work_dirs) -> list:
    recs = []
    for w in work_dirs:
        root = Path(w)
        for file in [root / "install.json", *sorted(root.glob("*/install.json"))]:
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict):
                data["_work"] = str(file.parent)
                recs.append(data)
    return recs


def looks_like_install(root: Path) -> bool:
    """Programmordner mit Version und eigener Einrichtung (nicht nur ein
    entpacktes Paket)."""
    if not read_version(root):
        return False
    if is_windows():
        return (root / "etc" / "gnos.ini").is_file() and (
            (root / "gnos-ng.exe").is_file() or (root / "gnos_ng" / "__main__.py").is_file())
    return (root / "start.sh").is_file() or (root / "etc" / "gnos.ini").is_file() or (
        root / "instances").is_dir()


def _guess_active(launch: Path) -> str:
    """Ohne Angabe in install.json: neuester vom Update angelegter, fertiger
    Versionsordner neben dem Startpfad (nur fuer die Fehlermeldung)."""
    best = None
    try:
        for entry in launch.parent.iterdir():
            if (entry.name.startswith(launch.name + "-") and entry.is_dir()
                    and (entry / MARK_DIR).exists() and not (entry / MARK_INCOMPLETE).exists()):
                mt = (entry / MARK_DIR).stat().st_mtime
                if best is None or mt > best[0]:
                    best = (mt, entry)
    except OSError:
        return ""
    return str(best[1]) if best else ""


def locate(here: Path, candidates, work_dirs=None, explicit: bool = False) -> dict:
    """``explicit``: der Benutzer hat den Ordner selbst genannt - dann genuegt
    ein Programmordner mit Version (Konfiguration kann z. B. in ~/.config
    liegen); ausgeschlossene Versionsordner bleiben ausgeschlossen."""
    here = Path(here)
    cands = [Path(c) for c in candidates if c]
    if work_dirs is None:
        work_dirs = default_work_dirs(cands + [here])
    records = read_install_records(work_dirs)
    result = {"installs": [], "excluded": [], "error": "", "choice": ""}

    # Aktive Installation(en) laut Selbst-Update; ihr Startpfad zaehlt mit.
    active = []
    for rec in records:
        a = rec.get("active") or ""
        launch = rec.get("launch") or ""
        if launch and not a and Path(launch).is_symlink():
            # vom Update gemerkter Startpfad: sein Ziel ist die aktive Version
            a = str(_real(Path(launch)))
        if launch:
            lp = Path(launch)
            # Fehlbedienung: neues Paket ueber den Startpfad entpackt -
            # tar hat den Symlink durch einen echten Ordner ersetzt.
            if _same(lp, here) and not lp.is_symlink() and not a:
                a = _guess_active(lp)
            if (_same(lp, here) and not lp.is_symlink() and a
                    and not _same(Path(a), here) and not Path(a).exists()):
                # Programmordner geloescht, Notiz des Selbst-Updates blieb
                # stehen: Benutzer muss die veraltete install.json loeschen
                stale = Path(rec.get("_work") or "") / "install.json"
                cmd = (f'del "{stale}"' if is_windows() else f'rm "{stale}"')
                result["error"] = (
                    f"The recorded installation {a} no longer exists (program folder "
                    f"deleted?). The file {stale} still points to it. Nothing was "
                    f"changed. Please delete this file:  {cmd}  and run the setup "
                    f"again (settings and data are kept).")
                result["stale_record"] = str(stale)
                return result
            if _same(lp, here) and not lp.is_symlink() and a and not _same(Path(a), here):
                result["error"] = (
                    f"The new package was unpacked over the start path {lp} of the "
                    f"installation (active version: {a}). Nothing was changed. "
                    f"Please delete {lp}, restore it with:  ln -s {Path(a).name} {lp}  "
                    f"and unpack the package into a separate folder, then run the "
                    f"setup again.")
                return result
            cands.append(lp)
        if a:
            cands.append(Path(a))
            active.append(_real(Path(a)))

    seen = []
    via = {}
    for c in cands:
        if not c.exists():
            continue
        real = _real(c)
        if c.is_symlink():
            via[str(real)] = str(c)
        if any(_same(real, s) for s in seen):
            continue
        seen.append(real)

    for real in seen:
        launch = via.get(str(real), "")
        if _same(real, here):
            continue                                   # das neue Paket selbst
        if not read_version(real):
            continue
        if (real / MARK_INCOMPLETE).exists():
            result["excluded"].append({"root": str(real),
                                       "why": "unfinished or rolled back self-update"})
            continue
        if real.name.startswith((".gnos-upgrade.", ".gnos-stage-", ".gnos-previous-")):
            result["excluded"].append({"root": str(real), "why": "manual upgrade staging or backup"})
            continue
        if ".failed-" in real.name:
            # umbenannter Fehlversuch; Marker kann fehlen, der Name bleibt eindeutig
            result["excluded"].append({"root": str(real), "why": "failed self-update attempt"})
            continue
        is_active = any(_same(real, a) for a in active)
        if not (is_active or explicit or looks_like_install(real)):
            continue
        if active and not is_active and (real / MARK_DIR).exists():
            result["excluded"].append({"root": str(real),
                                       "why": "older version kept by the self-update"})
            continue
        reason = "active (self-update)" if is_active else (
            "start path" if launch else "found")
        result["installs"].append({"root": str(real), "version": read_version(real),
                                   "launch": launch, "reason": reason})

    if len(result["installs"]) == 1:
        result["choice"] = result["installs"][0]["root"]
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="locate.py")
    ap.add_argument("--here", required=True, help="folder of the new package")
    ap.add_argument("--work", action="append", default=None,
                    help="self-update work folder (install.json); default: standard places")
    ap.add_argument("--explicit", action="store_true",
                    help="the user named the folder (config may live elsewhere)")
    ap.add_argument("candidates", nargs="*")
    args = ap.parse_args(argv)
    work = [Path(w) for w in args.work] if args.work else None
    res = locate(Path(args.here), args.candidates, work, explicit=args.explicit)
    print(json.dumps(res, indent=1))
    if res["error"]:
        return 3
    if not res["installs"]:
        return 1
    return 0 if res["choice"] else 2


if __name__ == "__main__":
    sys.exit(main())
