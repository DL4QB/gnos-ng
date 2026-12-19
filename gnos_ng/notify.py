"""Hinweistoene fuer eingehenden Chat, Rundruf und neue Mail.

Kurze, freundliche Toene (Sinus mit weichem Ein-/Ausklingen).  Wichtig ist,
wo sie erklingen:

* Nie auf der Soundkarte eines Funkgeraets.  Auf dem Pi ist das USB Audio
  CODEC des IC-9700 sogar das Standard-Ausgabegeraet von PipeWire; ein Ton
  dort landet im Sendesignal.  Ausgeschlossen werden die Karten aus den
  Modem-Konfigurationen (Direwolf ``ADEVICE``, Mercury ``input_device``/
  ``output_device``), typische Funk-Interfaces (CODEC, Digirig, SignaLink,
  C-Media ...) und ``[ui] notify_exclude``.  Die Ausgabe geht ausdruecklich
  auf eine andere Karte, nie auf "Standard".
* Laeuft gnos ueber SSH (auch in tmux mit SSH-Client) oder gibt es keine
  freie Karte, klingelt stattdessen die Terminal-Glocke - die hoert der
  Bediener an seinem Rechner.

``[ui] notify_sound``: ``auto`` (Standard), ``bell`` (nur Terminal-Glocke)
oder ein Geraet: ALSA (``plughw:CARD=PCH,DEV=0``), PulseAudio/PipeWire-Sink
oder unter Windows ein Teil des Geraetenamens.
"""

from __future__ import annotations

import io
import math
import os
import re
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Callable, Iterable, Optional

RATE = 44100

# (Frequenz Hz, Dauer s) - kurze Motive mit klar unterscheidbarem Rhythmus
TONES = {
    "chat": [(659.3, 0.11), (880.0, 0.20)],              # MeshCom/Connect
    "radio_chat": [(880.0, 0.09), (698.5, 0.16)],        # A5 -> F5
    "broadcast": [(587.3, 0.09), (587.3, 0.09),
                   (587.3, 0.15)],                        # drei kurze D5-Toene
    "mail": [(784.0, 0.09), (987.8, 0.09), (1174.7, 0.22)],  # G5 B5 D6
}

# Namen typischer Funk-Interfaces (Kartenname/ID/Geraetename, ohne
# Gross-/Kleinschreibung).  Lieber ein Headset zu viel ausschliessen als
# einen Ton ins Sendesignal zu mischen.
RADIO_PATTERNS = (
    "codec", "digirig", "signalink", "c-media", "cm108", "cm119", "cmedia",
    "rigblaster", "dra-", "ic-7", "ic7", "ic-9", "ic9", "ic-705", "ic705",
    "ft-991", "ft991", "ft-710", "ft710", "ts-590", "ts590", "ts-890",
    "radio",
)

MIN_GAP = 3.0           # gleicher Ton hoechstens alle 3 s


def tone_wav(notes: Iterable[tuple[float, float]], volume: float = 0.30) -> bytes:
    """WAV (16 bit mono) aus Noten; weicher Einsatz, ausklingend."""
    frames = bytearray()
    for freq, dur in notes:
        n = int(RATE * dur)
        attack = max(1, int(RATE * 0.008))
        for i in range(n):
            t = i / RATE
            env = min(1.0, i / attack) * math.exp(-3.2 * t / dur)
            # etwas Oberton fuer einen waermeren Klang
            s = math.sin(2 * math.pi * freq * t) + 0.18 * math.sin(4 * math.pi * freq * t)
            frames += struct.pack("<h", int(32767 * volume * env * s / 1.18))
        frames += b"\0\0" * int(RATE * 0.025)       # kurze Pause
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(RATE)
        w.writeframes(bytes(frames))
    return buf.getvalue()


# -- Funk-Soundkarten erkennen -------------------------------------------
def _modem_files(cfg) -> list[Path]:
    """Konfigurationsdateien der Modems aus den ``*command``-Optionen."""
    files: list[Path] = []
    cp = getattr(cfg, "cp", None)
    if cp is None:
        return files
    for section in cp.sections():
        for key, value in cp.items(section, raw=True):
            if not key.endswith("command") or not value.strip():
                continue
            try:
                argv = shlex.split(value, posix=os.name != "nt")
            except ValueError:
                argv = value.split()
            for i, arg in enumerate(argv[:-1]):
                if arg in ("-c", "-C", "--config"):
                    files.append(Path(argv[i + 1].strip('"')).expanduser())
    return files


def radio_devices(cfg) -> list[str]:
    """Audio-Geraete der Modems (wie in deren Konfiguration angegeben)."""
    found: list[str] = []
    for path in _modem_files(cfg):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            m = re.match(r"ADEVICE\d?\s+(.+)", line, re.I)
            if m:
                found.extend(m.group(1).split())
                continue
            m = re.match(r"(input_device|output_device|device_(?:in|out))\s*=\s*(.+)",
                         line, re.I)
            if m:
                found.append(m.group(2).strip().strip('"'))
    return [d for d in found if d and d not in ("-", "null", "stdin", "stdout")]


def _alsa_tokens(devices: Iterable[str]) -> set[str]:
    """Karten-IDs/-nummern aus ALSA-Namen (CARD=ic7100, hw:2, plughw:CODEC)."""
    out: set[str] = set()
    for dev in devices:
        m = re.search(r"CARD=([^,\s]+)", dev, re.I)
        if m:
            out.add(m.group(1).lower())
            continue
        m = re.match(r"(?:plug)?hw:([^,\s]+)", dev, re.I)
        if m:
            out.add(m.group(1).lower())
    return out


def alsa_cards(path: str = "/proc/asound/cards") -> list[dict]:
    cards = []
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return cards
    for i, line in enumerate(lines):
        m = re.match(r"\s*(\d+)\s+\[(\S+)\s*\]:\s*(.*)", line)
        if m:
            longname = lines[i + 1].strip() if i + 1 < len(lines) else ""
            cards.append({"num": m.group(1), "id": m.group(2),
                          "name": f"{m.group(3)} {longname}".strip()})
    return cards


def _is_radio(texts: Iterable[str], radio_tokens: set[str],
              patterns: Iterable[str]) -> bool:
    low = [t.lower() for t in texts if t]
    for t in low:
        if t in radio_tokens:
            return True
        if any(p in t for p in patterns):
            return True
    return False


def _rank(name: str) -> int:
    """Eingebaute Analogausgaenge zuerst, HDMI zuletzt."""
    low = name.lower()
    if any(k in low for k in ("hdmi", "displayport", "iec958", "s/pdif", "spdif",
                              "digital")):
        return 2
    if any(k in low for k in ("analog", "headphone", "speaker", "lautsprecher",
                              "pch", "hda")):
        return 0
    return 1


def _pulse_sinks(run=subprocess.run) -> Optional[list[dict]]:
    """Sinks von PulseAudio/PipeWire mit ALSA-Kartennummer; None = kein Server."""
    if not shutil.which("pactl"):
        return None
    try:
        out = run(["pactl", "list", "sinks"], capture_output=True, text=True,
                  timeout=3, env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    if out.returncode != 0:
        return None
    sinks, cur = [], None
    for line in out.stdout.splitlines():
        s = line.strip()
        if line.startswith("Sink #"):
            cur = {"name": "", "desc": "", "card": "", "card_name": ""}
            sinks.append(cur)
        elif cur is None:
            continue
        elif s.startswith("Name:"):
            cur["name"] = s.split(":", 1)[1].strip()
        elif s.startswith("Description:"):
            cur["desc"] = s.split(":", 1)[1].strip()
        elif s.startswith("alsa.card ="):
            cur["card"] = s.split("=", 1)[1].strip().strip('"')
        elif s.startswith("alsa.card_name ="):
            cur["card_name"] = s.split("=", 1)[1].strip().strip('"')
    return sinks


# -- Sitzung lokal oder ueber SSH? --------------------------------------
def _parent_chain(pid: int, proc: str = "/proc") -> list[str]:
    names = []
    for _ in range(30):
        try:
            stat = Path(proc, str(pid), "stat").read_text()
        except OSError:
            break
        comm = stat[stat.find("(") + 1:stat.rfind(")")]
        names.append(comm)
        rest = stat[stat.rfind(")") + 2:].split()
        try:
            pid = int(rest[1])
        except (IndexError, ValueError):
            break
        if pid <= 1:
            break
    return names


def remote_session(env=None, run=subprocess.run) -> bool:
    """True, wenn der Bediener ueber SSH zusieht (kein lokaler Zuhoerer)."""
    env = os.environ if env is None else env
    if env.get("SSH_CONNECTION") or env.get("SSH_TTY"):
        return True
    if env.get("TMUX") and shutil.which("tmux"):
        try:
            out = run(["tmux", "list-clients", "-F", "#{client_pid}"],
                      capture_output=True, text=True, timeout=2)
        except (OSError, subprocess.SubprocessError):
            return False
        pids = [int(p) for p in out.stdout.split() if p.isdigit()]
        if pids and all(any(n.startswith("sshd") for n in _parent_chain(p))
                        for p in pids):
            return True
    return False


# -- Ausgabe ---------------------------------------------------------------
class Notifier:
    """Spielt die Hinweistoene im Hintergrund; nie blockierend."""

    def __init__(self, cfg, bell: Callable[[], None], log=None,
                 platform: str = sys.platform) -> None:
        self.cfg = cfg
        self.bell = bell
        self.log = log
        self.platform = platform
        self._last: dict[str, float] = {}
        self._choice: Optional[tuple] = None
        self._choice_ts = 0.0
        self._files: dict[str, Path] = {}
        self._lock = threading.Lock()
        self._warned = False

    # Einstellungen
    @property
    def enabled(self) -> bool:
        return self.cfg.getbool("ui", "notify", True)

    def _setting(self) -> str:
        return (self.cfg.get("ui", "notify_sound", "auto") or "auto").strip()

    def _patterns(self) -> list[str]:
        extra = self.cfg.get("ui", "notify_exclude", "") or ""
        return list(RADIO_PATTERNS) + [p.strip().lower()
                                       for p in extra.split(",") if p.strip()]

    # Auswahl der Ausgabe: ("bell", grund) | ("pulse", sink, text)
    # | ("alsa", device, text) | ("win", device_id, text)
    def choose(self, force: bool = False) -> tuple:
        now = time.time()
        if not force and self._choice and now - self._choice_ts < 60:
            return self._choice
        choice = self._choose()
        self._choice, self._choice_ts = choice, now
        return choice

    def _choose(self) -> tuple:
        setting = self._setting()
        low = setting.lower()
        if low == "bell":
            return ("bell", "notify_sound = bell")
        if self.platform.startswith("win"):
            return self._choose_windows(None if low == "auto" else setting)
        if not self.platform.startswith("linux"):
            return ("bell", "no sound output on this system")
        if low != "auto":
            if setting.startswith(("hw:", "plughw:", "default", "sysdefault", "front")):
                return ("alsa", setting, setting) if shutil.which("aplay") else \
                    ("bell", "aplay missing")
            return ("pulse", setting, setting) if shutil.which("paplay") else \
                ("bell", "paplay missing")
        if remote_session():
            return ("bell", "remote session (SSH)")
        radio = radio_devices(self.cfg)
        tokens = _alsa_tokens(radio)
        patterns = self._patterns()
        cards = alsa_cards()
        radio_nums = {c["num"] for c in cards
                      if _is_radio([c["id"], c["num"], c["name"]], tokens, patterns)}
        sinks = _pulse_sinks()
        if sinks is not None and shutil.which("paplay"):
            safe = [s for s in sinks
                    if (not s["card"] or s["card"] not in radio_nums)
                    and "null" not in s["name"].lower()
                    and not _is_radio([s["name"], s["desc"], s["card_name"]],
                                      tokens, patterns)]
            safe.sort(key=lambda s: _rank(f"{s['desc']} {s['card_name']}"))
            if safe:
                return ("pulse", safe[0]["name"], safe[0]["desc"] or safe[0]["name"])
            return ("bell", "no sound card besides the radio")
        if shutil.which("aplay"):
            safe = [c for c in cards if c["num"] not in radio_nums]
            safe.sort(key=lambda c: _rank(c["name"]))
            if safe:
                c = safe[0]
                return ("alsa", f"plughw:CARD={c['id']},DEV=0", c["name"] or c["id"])
        return ("bell", "no sound card besides the radio")

    def _choose_windows(self, wanted: Optional[str]) -> tuple:
        try:
            devices = _win_devices()
        except Exception:
            return ("bell", "no sound output")
        radio = [d.lower() for d in radio_devices(self.cfg)]
        patterns = self._patterns()
        if wanted:
            for idx, name in devices:
                if wanted.lower() in name.lower():
                    return ("win", idx, name)
            return ("bell", f"device not found: {wanted}")
        preferred = _win_preferred()
        safe = [(i, n) for i, n in devices
                if not _is_radio([n], set(), patterns)
                and not any(r and (r in n.lower() or n.lower() in r) for r in radio)]
        safe.sort(key=lambda d: (d[0] != preferred, _rank(d[1])))
        if safe:
            return ("win", safe[0][0], safe[0][1])
        return ("bell", "no sound card besides the radio")

    def describe(self) -> str:
        c = self.choose(force=True)
        if c[0] == "bell":
            return f"terminal bell ({c[1]})"
        return f"{c[2]}"

    # Abspielen
    def play(self, kind: str, force: bool = False) -> None:
        if not force and not self.enabled:
            return
        now = time.time()
        with self._lock:
            if not force and now - self._last.get(kind, 0.0) < MIN_GAP:
                return
            self._last[kind] = now
        threading.Thread(target=self._play, args=(kind,), name="notify",
                         daemon=True).start()

    def _wav_file(self, kind: str) -> Path:
        path = self._files.get(kind)
        if path is None or not path.exists():
            fd, name = tempfile.mkstemp(prefix=f"gnos-{kind}-", suffix=".wav")
            with os.fdopen(fd, "wb") as fh:
                fh.write(tone_wav(TONES[kind]))
            path = self._files[kind] = Path(name)
        return path

    def _play(self, kind: str) -> None:
        try:
            choice = self.choose()
            if choice[0] == "bell":
                self.bell()
                return
            ok = False
            if choice[0] == "pulse":
                ok = self._run(["paplay", f"--device={choice[1]}",
                                str(self._wav_file(kind))])
            elif choice[0] == "alsa":
                ok = self._run(["aplay", "-q", "-D", choice[1],
                                str(self._wav_file(kind))])
            elif choice[0] == "win":
                ok = _win_play(choice[1], tone_wav(TONES[kind]))
            if not ok:
                if self.log and not self._warned:
                    self._warned = True
                    self.log.warning("notify: sound on %s failed - terminal bell instead",
                                     choice[2])
                self._choice = ("bell", "sound output failed")
                self.bell()
        except Exception:
            if self.log:
                self.log.exception("notify")

    @staticmethod
    def _run(argv: list[str]) -> bool:
        try:
            return subprocess.run(argv, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL, timeout=5).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def close(self) -> None:
        for path in self._files.values():
            try:
                path.unlink()
            except OSError:
                pass
        self._files.clear()


# -- Windows (winmm ueber ctypes: Ausgabe auf einem bestimmten Geraet) -----
def _winmm():
    import ctypes
    return ctypes.windll.winmm  # type: ignore[attr-defined]


def _win_devices() -> list[tuple[int, str]]:
    import ctypes
    from ctypes import wintypes

    class WAVEOUTCAPSW(ctypes.Structure):
        _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                    ("vDriverVersion", wintypes.UINT),
                    ("szPname", wintypes.WCHAR * 32),
                    ("dwFormats", wintypes.DWORD), ("wChannels", wintypes.WORD),
                    ("wReserved1", wintypes.WORD), ("dwSupport", wintypes.DWORD)]

    mm = _winmm()
    out = []
    for i in range(mm.waveOutGetNumDevs()):
        caps = WAVEOUTCAPSW()
        if mm.waveOutGetDevCapsW(i, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            out.append((i, caps.szPname))
    return out


def _win_preferred() -> int:
    """Windows-Standardgeraet (DRVM_MAPPER_PREFERRED_GET), -1 = unbekannt."""
    try:
        import ctypes
        from ctypes import wintypes
        dev, flags = wintypes.DWORD(0), wintypes.DWORD(0)
        res = _winmm().waveOutMessage(wintypes.HANDLE(-1), 0x2015,
                                      ctypes.byref(dev), ctypes.byref(flags))
        return int(dev.value) if res == 0 else -1
    except Exception:
        return -1


def _win_play(device: int, wav: bytes) -> bool:
    import ctypes
    from ctypes import wintypes

    class WAVEFORMATEX(ctypes.Structure):
        _fields_ = [("wFormatTag", wintypes.WORD), ("nChannels", wintypes.WORD),
                    ("nSamplesPerSec", wintypes.DWORD),
                    ("nAvgBytesPerSec", wintypes.DWORD),
                    ("nBlockAlign", wintypes.WORD), ("wBitsPerSample", wintypes.WORD),
                    ("cbSize", wintypes.WORD)]

    class WAVEHDR(ctypes.Structure):
        pass

    WAVEHDR._fields_ = [("lpData", ctypes.c_char_p), ("dwBufferLength", wintypes.DWORD),
                        ("dwBytesRecorded", wintypes.DWORD),
                        ("dwUser", ctypes.c_size_t), ("dwFlags", wintypes.DWORD),
                        ("dwLoops", wintypes.DWORD),
                        ("lpNext", ctypes.POINTER(WAVEHDR)),
                        ("reserved", ctypes.c_size_t)]

    with wave.open(io.BytesIO(wav)) as w:
        data = w.readframes(w.getnframes())
    mm = _winmm()
    fmt = WAVEFORMATEX(1, 1, RATE, RATE * 2, 2, 16, 0)
    handle = wintypes.HANDLE()
    if mm.waveOutOpen(ctypes.byref(handle), device, ctypes.byref(fmt), 0, 0, 0) != 0:
        return False
    buf = ctypes.create_string_buffer(data, len(data))
    hdr = WAVEHDR()
    hdr.lpData = ctypes.cast(buf, ctypes.c_char_p)
    hdr.dwBufferLength = len(data)
    try:
        if mm.waveOutPrepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
            return False
        if mm.waveOutWrite(handle, ctypes.byref(hdr), ctypes.sizeof(hdr)) != 0:
            return False
        end = time.time() + 5
        while not (hdr.dwFlags & 0x1) and time.time() < end:      # WHDR_DONE
            time.sleep(0.02)
        mm.waveOutUnprepareHeader(handle, ctypes.byref(hdr), ctypes.sizeof(hdr))
        return True
    finally:
        mm.waveOutClose(handle)
