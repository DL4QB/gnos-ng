"""Dateitransfer ueber die bestehende gnos-Verbindung (Mercury/KISS).

Protokoll (zeilenbasiert, wie Chat/SMTP):

    GNOS/1 FILE  <id> <size> <sha256> <name_b64> [zlib:<csize>]
    GNOS/1 FDATA <id> <seq> <chunk_b64>
    GNOS/1 FEND  <id>
    GNOS/1 FACK  <id> OK|ERR <meldung_b64> [START|END]

Die optionale Phase am Ende einer FACK-Zeile sagt, worauf sich die
Bestaetigung bezieht: START = Annahme des FILE-Kopfes, END = Abschluss
nach FEND (Groesse und SHA geprueft).  Aeltere Stationen senden keine
Phase; der Sender faellt dann auf Zaehlen der wiederholten Koepfe zurueck.

Binaere Bloecke (Gegenstelle meldet ``caps=...,fbin``, nur Mercury-Link):

    GNOS/1 FBIN <id> <seq> <len>\n<len rohe Bytes>

ersetzt FDATA und spart den Base64-Aufschlag (~33 %).

Fuenftes Feld ``zlib:<csize>``: die FDATA-Bloecke enthalten den
zlib-komprimierten Strom (csize Byte); size/sha256 beziehen sich auf das
Original.  Seit 0.17.2 wird jede Datei komprimiert gesendet (unabhaengig
von Gegenstelle und Gewinn); unkomprimierte Starts werden weiter
angenommen.

Die Datei wird in kleine Bloecke zerlegt, damit jede Zeile in einen
Rahmen passt.  Die Uebertragung ist an die zuverlaessige Strecke
delegiert; am Ende wird Groesse und SHA-256 geprueft.
"""

from __future__ import annotations

import base64
import hashlib
import os
import re
import threading
import time
import uuid
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, Optional

MAX_CHUNK = 512
WIN_RESERVED = {"CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4",
                "COM5", "COM6", "COM7", "COM8", "COM9", "LPT1", "LPT2",
                "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9"}
TRANSFER_RE = re.compile(r"^[0-9a-f]{8,32}$")


def safe_filename(name: str) -> str:
    """Windows-tauglicher Dateiname ohne ADS/Geraetenamen."""
    name = Path(name).name.replace("\x00", "").strip()
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.rstrip(" .")
    stem = name.split(".")[0].upper()
    if not name or name in (".", "..") or stem in WIN_RESERVED:
        name = "transfer.bin"
    return name


def b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def b64d(text: str) -> bytes:
    pad = "=" * ((4 - len(text) % 4) % 4)
    return base64.urlsafe_b64decode((text + pad).encode("ascii"))


@dataclass
class FileSender:
    path: Path
    max_size: int = 1024 * 1024
    chunk_size: int = 96
    transfer_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    filename: str = ""
    size: int = 0
    sha256: str = ""
    data: bytes = b""
    compress: bool = True
    payload: bytes = b""
    compressed: bool = False
    binary: bool = False

    def __post_init__(self) -> None:
        self.path = Path(self.path).expanduser()
        self.chunk_size = max(16, min(MAX_CHUNK, self.chunk_size))

    def prepare(self) -> None:
        if not self.path.is_file():
            raise FileNotFoundError(str(self.path))
        self.size = self.path.stat().st_size
        if self.size > self.max_size:
            raise ValueError(f"file too large ({self.size} > {self.max_size} bytes)")
        self.filename = self.path.name
        self.data = self.path.read_bytes()
        self.sha256 = hashlib.sha256(self.data).hexdigest()
        self.payload = self.data
        self.compressed = False
        if self.compress:
            # Immer komprimieren (Betreiberentscheidung 0.17.2), auch wenn
            # der Strom bei schon gepackten Daten minimal groesser wird.
            self.payload = zlib.compress(self.data, 9)
            self.compressed = True

    @property
    def wire_size(self) -> int:
        return len(self.payload)

    @property
    def total_chunks(self) -> int:
        return (self.wire_size + self.chunk_size - 1) // self.chunk_size

    def start_line(self) -> str:
        line = (f"GNOS/1 FILE {self.transfer_id} {self.size} {self.sha256} "
                f"{b64e(self.filename.encode('utf-8', 'replace'))}")
        if self.compressed:
            line += f" zlib:{self.wire_size}"
        return line

    def iter_chunks(self) -> Iterator[tuple[int, str]]:
        seq = 0
        for offset in range(0, self.wire_size, self.chunk_size):
            chunk = self.payload[offset : offset + self.chunk_size]
            yield seq, f"GNOS/1 FDATA {self.transfer_id} {seq} {b64e(chunk)}"
            seq += 1

    def iter_frames(self) -> Iterator[tuple[int, bytes]]:
        """Fertige Sendeeinheiten (FBIN binaer oder FDATA-Zeile)."""
        if not self.binary:
            for seq, line in self.iter_chunks():
                yield seq, (line + "\n").encode()
            return
        seq = 0
        for offset in range(0, self.wire_size, self.chunk_size):
            chunk = self.payload[offset : offset + self.chunk_size]
            head = f"GNOS/1 FBIN {self.transfer_id} {seq} {len(chunk)}\n"
            yield seq, head.encode() + chunk
            seq += 1

    def end_line(self) -> str:
        return f"GNOS/1 FEND {self.transfer_id}"


@dataclass
class IncomingFile:
    transfer_id: str
    filename: str
    size: int
    sha256: str
    temp_path: Path
    final_path: Path
    received: int = 0
    expected_seq: int = 0
    started: float = field(default_factory=time.time)
    last_activity: float = field(default_factory=time.time)
    handle: Optional[object] = None
    wire_size: int = -1          # >=0: zlib-Strom dieser Laenge

    @property
    def expected(self) -> int:
        return self.wire_size if self.wire_size >= 0 else self.size


class FileReceiver:
    def __init__(self, receive_dir: Path | str, max_size: int = 1024 * 1024,
                 logger=None) -> None:
        self.receive_dir = Path(receive_dir).expanduser()
        self.receive_dir.mkdir(parents=True, exist_ok=True)
        self.max_size = max_size
        self.log = logger
        self._transfers: dict[str, IncomingFile] = {}
        # Reservierte Zielnamen: verhindern, dass zwei parallele Empfaenge
        # denselben Endpfad waehlen und sich beim os.replace() ueberschreiben.
        self._reserved: set[Path] = set()
        self._aborted: set[str] = set()
        self._lock = threading.RLock()

    @staticmethod
    def parse_start(arg: str) -> Optional[tuple[str, int, str, str]]:
        parsed = FileReceiver.parse_start_ex(arg)
        return parsed[:4] if parsed else None

    @staticmethod
    def parse_start_ex(arg: str) -> Optional[tuple[str, int, str, str, int]]:
        """Wie parse_start, zusaetzlich Laenge des zlib-Stroms (-1 = roh)."""
        parts = arg.split()
        if len(parts) not in (4, 5):
            return None
        wire = -1
        if len(parts) == 5:
            enc, _, csize_s = parts[4].partition(":")
            if enc.lower() != "zlib":
                return None
            try:
                wire = int(csize_s)
            except ValueError:
                return None
            if wire < 0:
                return None
        tid, size_s, sha, name_b64 = parts[:4]
        if not TRANSFER_RE.match(tid):
            return None
        try:
            size = int(size_s)
            name = b64d(name_b64).decode("utf-8", "replace")
        except Exception:
            return None
        if size < 0:
            return None
        return tid, size, sha.lower(), name, wire

    def start(self, arg: str) -> tuple[bool, str]:
        parsed = self.parse_start_ex(arg)
        if not parsed:
            return False, "invalid FILE header"
        tid, size, sha, name, wire = parsed
        if size > self.max_size or wire > self.max_size:
            return False, f"file too large ({size} > {self.max_size})"
        name = safe_filename(name)
        with self._lock:
            existing = self._transfers.get(tid)
            if existing is not None:
                if (existing.size == size and existing.sha256 == sha
                        and existing.filename == name
                        and existing.wire_size == wire):
                    return True, "transfer already active (idempotent)"
                return False, "transfer ID already active with other data"
            self._aborted.discard(tid)
            temp = self.receive_dir / f".{tid}.part"
            final = self._reserve_path(name)
            try:
                handle = temp.open("wb")
            except OSError as exc:
                # Reservierung freigeben, sonst bleibt der Name blockiert.
                self._reserved.discard(final)
                return False, f"cannot write: {exc}"
            self._transfers[tid] = IncomingFile(
                transfer_id=tid, filename=name, size=size, sha256=sha,
                temp_path=temp, final_path=final, handle=handle,
                wire_size=wire,
            )
        if wire >= 0:
            return True, f"{name} ({size} bytes, compressed {wire} bytes)"
        return True, f"{name} ({size} bytes)"

    def data(self, arg: str) -> tuple[bool, str]:
        parts = arg.split()
        if len(parts) != 3:
            return False, "invalid FDATA record"
        tid, seq_s, chunk_b64 = parts
        try:
            seq = int(seq_s)
            chunk = b64d(chunk_b64)
        except Exception:
            return False, "invalid FDATA data"
        return self.data_raw(tid, seq, chunk)

    def data_raw(self, tid: str, seq: int, chunk: bytes) -> tuple[bool, str]:
        with self._lock:
            tr = self._transfers.get(tid)
            if not tr:
                return False, "unknown transfer ID"
            if seq != tr.expected_seq:
                return False, f"sequence {seq} expected {tr.expected_seq}"
            if tr.received + len(chunk) > tr.expected:
                return False, "more data than announced"
            try:
                tr.handle.write(chunk)  # type: ignore[union-attr]
            except OSError as exc:
                return False, f"write error: {exc}"
            tr.received += len(chunk)
            tr.expected_seq += 1
            tr.last_activity = time.time()
        return True, ""

    def progress(self, tid: str) -> Optional[tuple[str, int, int]]:
        """(Dateiname, empfangene Bytes, Gesamtgroesse) oder None."""
        with self._lock:
            tr = self._transfers.get(tid)
            if not tr:
                return None
            return tr.filename, tr.received, tr.expected

    def finish(self, tid: str) -> tuple[bool, str]:
        with self._lock:
            tr = self._transfers.get(tid)
            if not tr:
                return False, "unknown transfer ID"
            try:
                tr.handle.close()  # type: ignore[union-attr]
            except OSError:
                pass
            if tr.received != tr.expected:
                self._abort_locked(tid)
                return False, f"wrong size ({tr.received} != {tr.expected})"
            try:
                content = tr.temp_path.read_bytes()
            except OSError as exc:
                self._abort_locked(tid)
                return False, f"cannot check: {exc}"
            if tr.wire_size >= 0:
                try:
                    dec = zlib.decompressobj()
                    # Begrenzen: kein Entpacken ueber die angekuendigte Groesse.
                    content = dec.decompress(content, tr.size + 1)
                    ok_stream = dec.eof and not dec.unconsumed_tail
                except zlib.error:
                    ok_stream = False
                if not ok_stream or len(content) != tr.size:
                    self._abort_locked(tid)
                    return False, "decompression failed"
                try:
                    tr.temp_path.write_bytes(content)
                except OSError as exc:
                    self._abort_locked(tid)
                    return False, f"write error: {exc}"
            digest = hashlib.sha256(content).hexdigest()
            if digest != tr.sha256:
                self._abort_locked(tid)
                return False, "SHA-256 does not match"
            try:
                os.replace(tr.temp_path, tr.final_path)
            except OSError as exc:
                self._abort_locked(tid)
                return False, f"cannot rename: {exc}"
            path = tr.final_path
            self._reserved.discard(tr.final_path)
            del self._transfers[tid]
        return True, str(path)

    def abort(self, tid: str) -> None:
        with self._lock:
            self._abort_locked(tid)

    def _abort_locked(self, tid: str) -> None:
        tr = self._transfers.pop(tid, None)
        if not tr:
            return
        self._aborted.add(tid)
        try:
            if tr.handle:
                tr.handle.close()  # type: ignore[union-attr]
        except OSError:
            pass
        self._reserved.discard(tr.final_path)
        try:
            tr.temp_path.unlink(missing_ok=True)
        except OSError:
            pass

    def abort_all(self) -> list[str]:
        """Alle laufenden Empfaenge abbrechen; liefert die Dateinamen."""
        aborted: list[str] = []
        with self._lock:
            for tid in list(self._transfers):
                tr = self._transfers.get(tid)
                if tr is not None:
                    aborted.append(tr.filename)
                self._abort_locked(tid)
        return aborted

    def is_aborted(self, tid: str) -> bool:
        with self._lock:
            return tid in self._aborted

    def ids(self) -> list[str]:
        with self._lock:
            return list(self._transfers)

    def abort_stale(self, timeout: float) -> list[str]:
        """Bricht Empfaenge ab, von denen laenger als timeout nichts kam."""
        if timeout <= 0:
            return []
        now = time.time()
        aborted: list[str] = []
        with self._lock:
            for tid, tr in list(self._transfers.items()):
                if now - tr.last_activity > timeout:
                    aborted.append(tr.filename)
                    self._abort_locked(tid)
        return aborted

    def _reserve_path(self, name: str) -> Path:
        """Eindeutigen Zielpfad waehlen und bis zum Abschluss reservieren.

        Prueft sowohl vorhandene Dateien als auch laufende Transfers, deren
        .part-Datei noch unsichtbar ist.  Aufruf nur unter self._lock.
        """
        def taken(path: Path) -> bool:
            return path.exists() or path in self._reserved

        candidate = self.receive_dir / name
        if not taken(candidate):
            self._reserved.add(candidate)
            return candidate
        stem, suffix = candidate.stem, candidate.suffix
        for i in range(1, 1000):
            alt = self.receive_dir / f"{stem} ({i}){suffix}"
            if not taken(alt):
                self._reserved.add(alt)
                return alt
        alt = self.receive_dir / f"{stem}-{uuid.uuid4().hex[:6]}{suffix}"
        self._reserved.add(alt)
        return alt


ACK_PHASES = ("START", "END")


def parse_ack_phase(arg: str) -> Optional[tuple[str, bool, str, Optional[str]]]:
    """FACK zerlegen: (tid, ok, meldung, phase|None)."""
    parts = arg.split()
    if len(parts) < 2:
        return None
    tid, status = parts[0], parts[1].upper()
    message = ""
    phase: Optional[str] = None
    if len(parts) >= 3:
        try:
            message = b64d(parts[2]).decode("utf-8", "replace")
        except Exception:
            message = parts[2]
    if len(parts) >= 4 and parts[3].upper() in ACK_PHASES:
        phase = parts[3].upper()
    return tid, status == "OK", message, phase


def parse_ack(arg: str) -> Optional[tuple[str, bool, str]]:
    parsed = parse_ack_phase(arg)
    if not parsed:
        return None
    tid, ok, message, _phase = parsed
    return tid, ok, message


def ack_line(tid: str, ok: bool, message: str = "",
             phase: Optional[str] = None) -> str:
    status = "OK" if ok else "ERR"
    if ok and phase in ACK_PHASES:
        # Meldung nie leer, sonst waere die Phase das dritte Feld.
        text = b64e((message or "ok").encode("utf-8", "replace"))
        return f"GNOS/1 FACK {tid} {status} {text} {phase}"
    return f"GNOS/1 FACK {tid} {status} {b64e(message.encode('utf-8', 'replace'))}"
