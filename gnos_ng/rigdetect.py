"""Funkgeraet fuer das Linux-Setup erkennen (Icom CI-V, Yaesu CAT, nur lesend).

Wie ``Find-CivRadio`` im Windows-Setup: an jeder seriellen Schnittstelle die
bekannten CI-V-Adressen abfragen und beim ersten Treffer Modell, Frequenz und
beim IC-9700 die Menuepunkte DATA MOD (1A 05 01 16) und USB SEND
(1A 05 01 20) lesen.  Ausgabe als ``SCHLUESSEL=Wert``-Zeilen.

Laeuft schon ein fremder rigctld (anderer Dienst des Benutzers), haelt er die
serielle Schnittstelle.  ``--shared`` findet solche rigctld (ueber /proc),
fragt sie ueber TCP und gibt ``SHARED_*``-Zeilen aus: gnos nutzt diesen
rigctld dann mit (rigctld nimmt mehrere Clients an), statt ihn zu beenden.
``--skip GERAET`` laesst eine Schnittstelle bei der CI-V-Suche aus.

Antwortet kein Icom, werden dieselben Schnittstellen mit Yaesu-CAT (``ID;``,
``FA;``) abgefragt (wie ``Find-YaesuRadio`` unter Windows); Treffer mit
``ADDR=yaesu``.
"""

from __future__ import annotations

import glob
import logging
import os
import sys
from typing import Iterable, Optional

from . import cat, rigmode

_log = logging.getLogger(__name__)

# CI-V-Standardadresse -> (Name, Hamlib-Modell)
MODELS = {0x88: ("IC-7100", 3070), 0x94: ("IC-7300", 3073),
          0x98: ("IC-7610", 3078), 0xA4: ("IC-705", 3085),
          0xA2: ("IC-9700", 3081)}
# Betreiber (IC-7610) laeuft mit 38400 Bd; 38400 wird deshalb mitprobiert.
BAUDS = (19200, 115200, 38400, 9600)
YAESU_BAUDS = (38400, 19200, 9600, 4800)   # FT-991A ab Werk 4800


HAMLIB_NAMES = {hamlib: name for name, hamlib in MODELS.values()}
HAMLIB_NAMES[1035] = "Yaesu FT-991 / FT-991A"
DEFAULT_PORT = 4532


def parse_rigctld_args(argv: list[str]) -> dict:
    """Modell, Geraet, Baud, Adresse und Port aus einer rigctld-Befehlszeile."""
    keys = {"-m": "model", "--model": "model", "-r": "device",
            "--rig-file": "device", "-s": "baud", "--serial-speed": "baud",
            "-t": "port", "--port": "port", "-T": "host",
            "--listen-addr": "host"}
    info = {"model": "", "device": "", "baud": "", "host": "", "port": ""}
    i = 1
    while i < len(argv):
        arg = argv[i]
        key, value = arg, None
        if arg.startswith("--") and "=" in arg:
            key, value = arg.split("=", 1)
        elif not arg.startswith("--") and len(arg) > 2 and arg[:2] in keys:
            key, value = arg[:2], arg[2:]
        if key in keys:
            if value is None:
                i += 1
                value = argv[i] if i < len(argv) else ""
            info[keys[key]] = value
        i += 1
    if not info["port"]:
        info["port"] = str(DEFAULT_PORT)
    return info


def foreign_rigctlds(proc: str = "/proc",
                     skip_pids: Iterable[int] = (),
                     include_own: bool = False) -> list[dict]:
    """Laufende rigctld-Prozesse; GNOS-Unit nur mit include_own."""
    skip = {int(pid) for pid in skip_pids}
    found = []
    for entry in sorted(glob.glob(os.path.join(proc, "[0-9]*", "cmdline"))):
        pid = int(entry.split(os.sep)[-2])
        if pid in skip:
            continue
        try:
            with open(entry, "rb") as fh:
                argv = [a.decode("utf-8", "replace")
                        for a in fh.read().split(b"\0") if a]
        except OSError:
            continue
        # also copies such as rigctld-wsjtx (WSJT-X)
        if not argv or not os.path.basename(argv[0]).startswith("rigctld"):
            continue
        if not include_own and _own_service(os.path.dirname(entry)):
            continue
        info = parse_rigctld_args(argv)
        info["pid"] = pid
        info["cmdline"] = " ".join(argv)
        found.append(info)
    return found


OWN_UNIT = "rigctld-gnos.service"


def _own_service(proc_dir: str) -> bool:
    """rigctld von gnos selbst (systemd-Unit rigctld-gnos) ist nicht fremd."""
    try:
        with open(os.path.join(proc_dir, "cgroup"), encoding="utf-8",
                  errors="replace") as fh:
            return OWN_UNIT in fh.read()
    except OSError:
        return False


def _connect_host(host: str) -> str:
    return "127.0.0.1" if host in ("", "0.0.0.0", "::", "*", "localhost") else host


def _address(host: str, port: str) -> str:
    """host:port fuer rigctl/Direwolf; IPv6 in eckigen Klammern."""
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def shared(proc: str = "/proc", log=None) -> Optional[dict]:
    """Ersten fremden rigctld, der ueber TCP eine Frequenz liefert."""
    for info in foreign_rigctlds(proc):
        if info["model"] in ("", "1"):
            continue  # Hamlib-Dummy (auch rigctld ohne -m): kein Funkgeraet
        host = _connect_host(info["host"])
        try:
            freq = cat.RigctldClient(host, int(info["port"]), 3.0).frequency()
        except (cat.CatError, ValueError) as exc:
            if log:
                log(f"rigctld pid {info['pid']} ({info['cmdline']}): {exc}")
            continue
        model = info["model"]
        name = HAMLIB_NAMES.get(int(model), "") if model.isdigit() else ""
        if log:
            log(f"rigctld pid {info['pid']} answers: {freq} Hz")
        return {"SHARED_ADDR": _address(host, info["port"]),
                "SHARED_DEVICE": info["device"],
                "SHARED_REAL": os.path.realpath(info["device"]) if info["device"] else "",
                "SHARED_BAUD": info["baud"], "SHARED_MODEL": model,
                "SHARED_NAME": name or f"Hamlib model {model or '?'}",
                "SHARED_FREQ": freq, "SHARED_PID": info["pid"]}
    return None


def serial_devices(skip: Iterable[str] = ()) -> list[str]:
    """Serielle Geraete, stabile by-id-Namen zuerst, jedes nur einmal."""
    seen: set[str] = {os.path.realpath(d) for d in skip if d}
    found: list[str] = []
    for pattern in ("/dev/serial/by-id/*", "/dev/ttyUSB*", "/dev/ttyACM*"):
        for path in sorted(glob.glob(pattern)):
            real = os.path.realpath(path)
            if real not in seen:
                seen.add(real)
                found.append(path)
    return found


def _menu(radio: rigmode.Civ, high: int, low: int) -> int:
    try:
        reply = radio.command(bytes([0x1A, 0x05, high, low]))
    except cat.CatError:
        return -1
    return reply[4] if len(reply) >= 5 else -1


def port_busy_error(exc: BaseException) -> bool:
    """Windows-Fehler 5 (Zugriff verweigert): COM-Port ist bereits belegt.

    ``_WindowsSerial`` oeffnet COM-Ports exklusiv; haelt ein anderer Prozess
    den Port (z. B. Direwolf fuer PTT), verweigert Windows den zweiten Zugriff.
    POSIX-errno 5 ist dagegen EIO und bedeutet hier nicht "belegt".
    """
    if getattr(exc, "winerror", None) == 5:
        return True
    return os.name == "nt" and getattr(exc, "errno", None) == 5


def probe(device: str, baud: int, timeout: float = 0.25,
          error: Optional[list] = None) -> Optional[dict]:
    try:
        port = rigmode.open_serial(device, baud)
    except (OSError, AttributeError, ImportError, ValueError) as exc:
        if error is not None:
            error.append(exc)
        if port_busy_error(exc):
            _log.debug("radio CAT: protocol=CI-V port=%r baud=%s busy: %s: %s",
                       device, baud, type(exc).__name__, exc)
        else:
            _log.info("radio CAT: protocol=CI-V port=%r baud=%s open failed: %s: %s",
                      device, baud, type(exc).__name__, exc)
        return None
    try:
        failures = []
        for address, (name, hamlib) in MODELS.items():
            radio = rigmode.Civ(port, address, timeout=timeout)
            try:
                freq = radio.frequency()
            except (cat.CatError, OSError) as exc:
                failures.append(f"{address:02X}:{type(exc).__name__}:{exc}")
                continue
            info = {"DEVICE": device, "BAUD": baud, "ADDR": f"{address:02X}",
                    "MODEL": hamlib, "NAME": name, "FREQ": freq}
            if address == 0xA2:
                info["DATAMOD"] = _menu(radio, 0x01, 0x16)
                info["USBSEND"] = _menu(radio, 0x01, 0x20)
            _log.info("radio CAT: protocol=CI-V port=%r baud=%s address=%02X model=%s "
                      "name=%r frequency=%s Hz", device, baud, address, hamlib, name, freq)
            return info
        _log.info("radio CAT: protocol=CI-V port=%r baud=%s no response; attempts=%r",
                  device, baud, failures)
        return None
    finally:
        port.close()


def probe_yaesu(device: str, baud: int, timeout: float = 0.3,
                error: Optional[list] = None) -> Optional[dict]:
    """Yaesu per ``ID;`` und ``FA;`` fragen (nur lesend)."""
    try:
        port = rigmode.open_serial(device, baud)
    except (OSError, AttributeError, ImportError, ValueError) as exc:
        if error is not None:
            error.append(exc)
        if port_busy_error(exc):
            _log.debug("radio CAT: protocol=Yaesu port=%r baud=%s busy: %s: %s",
                       device, baud, type(exc).__name__, exc)
        else:
            _log.info("radio CAT: protocol=Yaesu port=%r baud=%s open failed: %s: %s",
                      device, baud, type(exc).__name__, exc)
        return None
    try:
        radio = rigmode.Yaesu(port, timeout=timeout)
        try:
            ident = radio.ident()
            freq = radio.frequency()
        except (cat.CatError, OSError) as exc:
            _log.info("radio CAT: protocol=Yaesu port=%r baud=%s query failed: %s: %s",
                      device, baud, type(exc).__name__, exc)
            return None
        if not (len(ident) == 4 and ident.isdigit()):
            _log.info("radio CAT: protocol=Yaesu port=%r baud=%s invalid ID=%r",
                      device, baud, ident)
            return None
        name, hamlib = rigmode.YAESU_IDS.get(ident, (f"Yaesu (ID {ident})", 0))
        if not name.startswith("Yaesu"):
            name = f"Yaesu {name}"
        _log.info("radio CAT: protocol=Yaesu port=%r baud=%s model=%s name=%r frequency=%s Hz",
                  device, baud, hamlib, name, freq)
        return {"DEVICE": device, "BAUD": baud, "ADDR": "yaesu",
                "MODEL": hamlib, "NAME": name, "FREQ": freq}
    finally:
        port.close()


def set_datamod_usb(device: str, baud: int, address: int = 0xA2) -> bool:
    """IC-9700: DATA MOD auf USB stellen (1A 05 01 16 = 3) und pruefen."""
    try:
        port = rigmode.open_serial(device, baud)
    except (OSError, AttributeError, ImportError, ValueError):
        return False
    try:
        radio = rigmode.Civ(port, address, timeout=0.5)
        try:
            radio.command(bytes([0x1A, 0x05, 0x01, 0x16, 0x03]))
        except cat.CatError:
            pass                       # nur OK-Antwort (FB) moeglich
        return _menu(radio, 0x01, 0x16) == 3
    finally:
        port.close()


def find(devices: Optional[list] = None, log=None,
         skip: Iterable[str] = ()) -> Optional[dict]:
    devices = list(devices if devices is not None else serial_devices(skip))
    for device in devices:
        for baud in BAUDS:
            result = probe(device, baud)
            if log:
                log(f"probe {device} at {baud}: "
                    f"{result['NAME'] if result else 'no answer'}")
            if result:
                return result
    # erst wenn kein Icom antwortet: Yaesu
    for device in devices:
        for baud in YAESU_BAUDS:
            result = probe_yaesu(device, baud)
            if log:
                log(f"yaesu {device} at {baud}: "
                    f"{result['NAME'] if result else 'no answer'}")
            if result:
                return result
    return None


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    log = lambda text: print(text, file=sys.stderr)  # noqa: E731
    if args[:1] == ["--set-datamod-usb"] and len(args) >= 3:
        return 0 if set_datamod_usb(args[1], int(args[2])) else 1
    if args[:1] == ["--shared"]:
        busy = [i["device"] for i in foreign_rigctlds() if i["device"]]
        for device in busy:
            print(f"BUSY={device}")
        result = shared(log=log)
        if not result:
            return 0 if busy else 1
    else:
        devices, skip = None, []
        while args:
            option = args.pop(0)
            if option == "--device" and args:
                devices = [args.pop(0)]
            elif option == "--skip" and args:
                skip.append(args.pop(0))
        result = find(devices, log=log, skip=skip)
    if not result:
        return 1
    for key, value in result.items():
        print(f"{key}={value}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
