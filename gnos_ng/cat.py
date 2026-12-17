"""CAT-Automatik: Frequenz und Betriebsart ueber rigctld lesen.

Phase 4 des AX.25-Forks.  Ein Port mit ``modem = auto`` fragt hier nur
lesend ``f`` (Frequenz) und ``m`` (Mode, Passband) ab und waehlt daraus das
Modem.  Es wird nie etwas an das Funkgeraet geschrieben.

Die Zuordnung ist eine reine Funktion (:func:`choose_modem`) und damit ohne
Netz testbar.  Bandgrenzen und Mode-Namen stehen als Konstanten oben.
"""

from __future__ import annotations

import socket
from typing import Optional


# Bandgrenzen in Hz (einschliesslich).  Nur diese Bereiche sind belegt:
# KW fuer Mercury, die UKW/SHF-Paketbaender fuer Direwolf (nur in FM).
HF_MIN_HZ = 1_800_000
HF_MAX_HZ = 30_000_000
VHF_MIN_HZ = 144_000_000
VHF_MAX_HZ = 146_000_000
UHF_MIN_HZ = 430_000_000
UHF_MAX_HZ = 440_000_000
SHF_MIN_HZ = 1_240_000_000
SHF_MAX_HZ = 1_300_000_000

# rigctld-Standardport, wenn ``rig`` nur einen Host nennt.
DEFAULT_RIGCTLD_PORT = 4532

# Packet-FM.  ``WFM`` (Rundfunk) gehoert bewusst nicht dazu.  Hamlib meldet
# je nach Icom-Geraet auch Datenvarianten wie ``FM-D``; ``PKTFM`` ist die
# allgemeine Hamlib-Bezeichnung fuer Packet-FM.
FM_MODES = frozenset({"FM", "FMN", "PKTFM", "FM-D", "FM-DN", "FM-DP"})


class CatError(Exception):
    """CAT-Abfrage fehlgeschlagen (rigctld nicht erreichbar/ungueltig)."""


def parse_rig(value: str) -> Optional[tuple[str, int]]:
    """``host:port`` aus ``[port:<name>] rig``; leer -> ``None``.

    Ohne Portangabe gilt der rigctld-Standard 4532.
    """
    text = (value or "").strip()
    if not text:
        return None
    host, port = text, DEFAULT_RIGCTLD_PORT
    if ":" in text:
        host, raw_port = text.rsplit(":", 1)
        try:
            port = int(raw_port.strip())
        except ValueError:
            return None
    host = host.strip() or "127.0.0.1"
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if not (0 < port < 65536):
        return None
    return host, port


def is_fm_mode(mode: str) -> bool:
    """True fuer Packet-FM (FM, FMN, PKTFM und Icom-Datenvarianten)."""
    name = (mode or "").strip().upper()
    if not name or name.startswith("WFM"):
        return False
    if name in FM_MODES:
        return True
    # hamlib haengt bei Datenbetrieb z. B. "-D" an: FM-D, FMN-D, PKTFM-D.
    return (name.startswith("FM-") or name.startswith("FMN-")
            or name.startswith("PKTFM"))


def choose_modem(freq_hz: int, mode: str) -> Optional[str]:
    """Modem zu Frequenz und Betriebsart (``mercury``/``direwolf``/``None``).

    * 1,8-30 MHz: Mercury (VARA-ARQ).
    * 144-146, 430-440 und 1240-1300 MHz in Packet-FM: Direwolf (AX.25).
    * alles andere: ``None`` - der Port laesst das laufende Modem stehen und
      warnt einmal je neuem Zustand.
    """
    try:
        freq = int(freq_hz)
    except (TypeError, ValueError):
        return None
    if HF_MIN_HZ <= freq <= HF_MAX_HZ:
        return "mercury"
    in_packet_band = (
        VHF_MIN_HZ <= freq <= VHF_MAX_HZ
        or UHF_MIN_HZ <= freq <= UHF_MAX_HZ
        or SHF_MIN_HZ <= freq <= SHF_MAX_HZ
    )
    if in_packet_band and is_fm_mode(mode):
        return "direwolf"
    return None


class RigctldClient:
    """Kleine, nur lesende rigctld-Verbindung (``f`` und ``m``).

    Jede Abfrage baut eine kurze TCP-Verbindung auf und schliesst sie wieder;
    damit bleibt der Client zustandslos und ein abgebrochener rigctld wird
    beim naechsten Poll neu verbunden.
    """

    def __init__(self, host: str, port: int = DEFAULT_RIGCTLD_PORT,
                 timeout: float = 2.0) -> None:
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)

    def _request(self, command: str, lines: int = 1) -> list[str]:
        try:
            with socket.create_connection((self.host, self.port),
                                          timeout=self.timeout) as sock:
                sock.settimeout(self.timeout)
                sock.sendall((command + "\n").encode("ascii", "replace"))
                reader = sock.makefile("rb")
                try:
                    result = []
                    for _ in range(max(1, lines)):
                        raw = reader.readline()
                        if not raw:
                            raise CatError(
                                f"rigctld {self.host}:{self.port} closed the "
                                f"connection for '{command}'")
                        result.append(raw.decode("ascii", "replace").strip())
                    return result
                finally:
                    reader.close()
        except CatError:
            raise
        except OSError as exc:
            raise CatError(
                f"rigctld {self.host}:{self.port}: {exc}") from exc

    def frequency(self) -> int:
        """Aktuelle Frequenz in Hz (rigctld-Befehl ``f``)."""
        lines = self._request("f", 1)
        text = lines[0].strip()
        if text.upper().startswith("RPRT"):
            raise CatError(f"rigctld frequency error: {text}")
        try:
            return int(text)
        except ValueError as exc:
            raise CatError(f"rigctld frequency invalid: {text!r}") from exc

    def mode(self) -> tuple[str, int]:
        """Betriebsart und Passband (rigctld-Befehl ``m``, zwei Zeilen)."""
        lines = self._request("m", 2)
        mode = lines[0].strip()
        if not mode or mode.upper().startswith("RPRT"):
            raise CatError(f"rigctld mode error: {mode or 'empty'}")
        try:
            passband = int(lines[1].strip())
        except (IndexError, ValueError):
            passband = 0
        return mode, passband

    def read_state(self) -> tuple[int, str]:
        """Frequenz und Mode aus **einer** Verbindung/Abfrage.

        Verhindert die Mischung zweier Zeitpunkte in der Anzeige (frueher
        konnte z. B. "7.074 MHz FM-D" aus zwei getrennten Abfragen entstehen).
        Beide Befehle gehen in derselben TCP-Sitzung an rigctld."""
        lines = self._request("f\nm", 3)
        text = lines[0].strip()
        if text.upper().startswith("RPRT"):
            raise CatError(f"rigctld frequency error: {text}")
        try:
            freq = int(text)
        except ValueError as exc:
            raise CatError(f"rigctld frequency invalid: {text!r}") from exc
        mode = lines[1].strip() if len(lines) > 1 else ""
        if not mode or mode.upper().startswith("RPRT"):
            raise CatError(f"rigctld mode error: {mode or 'empty'}")
        return freq, mode
