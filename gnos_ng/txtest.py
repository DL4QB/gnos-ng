"""Sendepegel-Test: PTT tasten und einen 1-kHz-Ton ueber die Funk-Soundkarte spielen.

Der Benutzer kann damit am Funkgeraet (oder an der Gegenstelle) die
Sendelautstaerke einstellen.  Die PTT wird spaetestens nach 15 Sekunden wieder
losgelassen - unter allen Umstaenden (Abbruch, Timeout, Web-Client weg, Fehler
beim Tonausgang).  Ein Watchdog erzwingt das auch dann, wenn der eigentliche
Ablauf haengt.

Nur reine Logik: PTT, ``aplay`` und ``winmm`` laufen ueber kleine austauschbare
Backends (Parameter ``player=``/``ptt=``), damit Tests ohne Hardware laufen.
Es wird nie ``~/.config/gnos-ng/gnos.ini`` geladen oder eine echte Soundkarte
angesprochen.
"""

from __future__ import annotations

import array
import ctypes
import logging
import math
import os
import re
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from typing import Any, Optional

from . import audiolevel, hwdetect, radiodetect, rigmode, stationsetup
from .web import radios as web_radios
from .web import stationsetup as websetup

_log = logging.getLogger(__name__)


class TxTestError(Exception):
    """Fehler beim Tonausgang (aplay/winmm)."""


# -- Grenzen ---------------------------------------------------------------
MIN_SECONDS = 1
MAX_SECONDS = 15
DEFAULT_SECONDS = 10
HARD_LIMIT = 15.5        # hartes Maximum ab PTT-AN (Watchdog)

TONE_RATE = 48000
TONE_FREQ = 1000
TONE_PEAK = 0.8
TONE_FADE = 0.050        # Ein-/Ausblendung in Sekunden

_SERIAL_BAUD = 19200

# ALSA-Kennung fuer aplay: nur "plughw:"/"hw:" mit sicheren Zeichen.
_ADEVICE_RE = re.compile(r"(?:plug)?hw:[A-Za-z0-9_,.=-]{1,60}")
_WIN_SERIAL_RE = re.compile(r"^COM\d{1,3}$", re.IGNORECASE)
_LINUX_SERIAL_RE = re.compile(r"^/dev/[A-Za-z0-9_./+-]+$")

_EMPTY_MERCURY = {
    "input_device": "",
    "output_device": "",
    "ptt_method": "",
    "ptt_device": "",
    "ptt_line": "",
    "hamlib_model": "",
    "hamlib_serial_speed": "",
    "cm108_gpio": "",
}

# Globaler Zustand: es laeuft immer nur ein Test gleichzeitig.
_LOCK = threading.Lock()
_RELEASE_LOCK = threading.Lock()
_STOP = threading.Event()
_STATE: dict[str, Any] = {
    "running": False,
    "state": "idle",
    "seconds": 0,
    "remaining": 0.0,
    "device": "",
    "ptt": "none",
    "error": "",
    "finished": None,
    "_run_id": 0,
    "_started_at": None,
    "_deadline": None,
}
# Aktueller Lauf-Kontext fuer Watchdog/shutdown (PTT/Ton/Modems sicher aus).
_CUR: dict[str, Any] = {
    "app": None, "held": [], "released": False, "ptt": None, "player": None,
}
_RUN_SEQ = 0
_SHUTTING_DOWN = False     # gnos wird beendet: Modems nicht mehr neu starten
_PUBLIC_KEYS = ("running", "state", "seconds", "remaining", "device",
                "ptt", "error", "finished")


# ---------------------------------------------------------------------------
# Ton erzeugen
# ---------------------------------------------------------------------------
def _wav_header(data_len: int, rate: int) -> bytes:
    byte_rate = rate * 2                      # mono, 16 bit
    return (
        b"RIFF" + struct.pack("<I", 36 + data_len) + b"WAVE"
        + b"fmt " + struct.pack("<IHHIIHH", 16, 1, 1, rate, byte_rate, 2, 16)
        + b"data" + struct.pack("<I", data_len)
    )


def tone_wav(seconds, rate: int = TONE_RATE, freq: int = TONE_FREQ,
             peak: float = TONE_PEAK) -> bytes:
    """WAV (PCM 16 bit, mono) mit ``seconds`` Sinus ``freq`` und 50 ms Fade.

    Ein-/Ausblendung ueber eine Halb-Cosinus-Rampe, damit kein Knacken beim
    Start/Stopp entsteht.
    """
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        seconds = 1.0
    if seconds < 0:
        seconds = 0.0
    rate = int(rate)
    freq = int(freq)
    peak = float(peak)
    total = int(round(rate * seconds))
    fade = int(round(rate * TONE_FADE))
    if fade > total // 2:
        fade = total // 2

    samples = array.array("h")
    for i in range(total):
        t = i / rate
        v = peak * math.sin(2.0 * math.pi * freq * t)
        env = 1.0
        if fade:
            if i < fade:
                env = 0.5 * (1.0 - math.cos(math.pi * i / fade))
            elif i >= total - fade:
                env = 0.5 * (1.0 + math.cos(math.pi * (i - (total - fade)) / fade))
        samples.append(int(round(v * env * 32767.0)))
    if sys.byteorder == "big":
        samples.byteswap()
    return _wav_header(samples.itemsize * len(samples), rate) + samples.tobytes()


# ---------------------------------------------------------------------------
# PTT-Art bestimmen
# ---------------------------------------------------------------------------
def _find_device(app, device_id: str) -> Optional[dict]:
    for dev in audiolevel.active_audio_devices(app):
        if dev.get("id") == device_id:
            return dev
    return None


def _valid_serial_port(port: str) -> bool:
    if not port:
        return False
    if os.name == "nt":
        return bool(_WIN_SERIAL_RE.fullmatch(port))
    return bool(_LINUX_SERIAL_RE.fullmatch(port))


def _valid_hid_path(value: str) -> bool:
    if not value:
        return False
    return bool(stationsetup._valid_hid(value, None))


def _ptt_kind_direwolf(raw: str) -> dict:
    """PTT-Art aus dem Rest einer Direwolf-``PTT ...``-Zeile."""
    raw = (raw or "").strip()
    if not raw:
        return {"kind": "none"}
    first = raw.split(None, 1)[0].upper()
    if first == "CM108":
        parts = stationsetup._cm108_from_value(raw)
        hid = parts.get("hid_device", "")
        gpio = parts.get("gpio", "3")
        if not _valid_hid_path(hid):
            return {"kind": "unsupported", "reason": "invalid CM108 device"}
        try:
            g = int(gpio)
        except (TypeError, ValueError):
            return {"kind": "unsupported", "reason": "invalid CM108 GPIO"}
        if not 1 <= g <= 8:
            return {"kind": "unsupported", "reason": "invalid CM108 GPIO"}
        return {"kind": "cm108", "hid": hid, "gpio": g}
    if first in ("RIG", "HAMLIB", "CAT", "OMSC"):
        return {"kind": "unsupported", "reason": "CAT/Hamlib PTT is not supported"}
    if first == "GPIO":
        return {"kind": "unsupported", "reason": "GPIO pin PTT is not supported"}
    # Seriell: "<port> [RTS|DTR|-RTS|-DTR]" - invertiert zaehlt nur die Linie.
    parts = raw.split()
    port = parts[0]
    line = "RTS"
    if len(parts) > 1:
        tok = parts[1].upper().lstrip("-")
        if tok in ("RTS", "DTR"):
            line = tok
    if not _valid_serial_port(port):
        return {"kind": "unsupported", "reason": "invalid serial PTT port"}
    return {"kind": "serial", "port": port, "line": line}


def _ptt_kind_mercury(mc: dict) -> dict:
    """PTT-Art aus den geparsten Mercury-INI-Daten."""
    try:
        state = stationsetup._ptt_from_mercury(mc)
    except Exception:
        state = {"method": "vox"}
    method = state.get("method", "vox")
    if method == "cat":
        return {"kind": "unsupported", "reason": "CAT/Hamlib PTT is not supported"}
    if method == "cm108":
        hid = state.get("hid_device", "")
        gpio = state.get("gpio", "3")
        if not _valid_hid_path(hid):
            return {"kind": "unsupported", "reason": "invalid CM108 device"}
        try:
            g = int(gpio)
        except (TypeError, ValueError):
            return {"kind": "unsupported", "reason": "invalid CM108 GPIO"}
        if not 1 <= g <= 8:
            return {"kind": "unsupported", "reason": "invalid CM108 GPIO"}
        return {"kind": "cm108", "hid": hid, "gpio": g}
    if method == "serial":
        port = state.get("serial_port", "")
        line = (state.get("serial_line", "RTS") or "RTS").upper()
        if not _valid_serial_port(port):
            return {"kind": "unsupported", "reason": "invalid serial PTT port"}
        return {"kind": "serial", "port": port, "line": line}
    return {"kind": "none"}


def _resolve_ptt(dev: dict, cfg) -> dict:
    modem = (dev.get("modem") or "").strip().lower()
    if modem == "direwolf":
        try:
            dw = stationsetup._parse_direwolf_conf(
                stationsetup.resolve_direwolf_path(cfg))
        except Exception:
            dw = {"ptt": ""}
        return _ptt_kind_direwolf(dw.get("ptt", ""))
    if modem == "mercury":
        try:
            mc = stationsetup._parse_mercury_ini(
                stationsetup.resolve_mercury_path(cfg))
        except Exception:
            mc = {}
        merged = dict(_EMPTY_MERCURY)
        merged.update(mc or {})
        return _ptt_kind_mercury(merged)
    return {"kind": "unsupported", "reason": "PTT is not available for this port"}


def resolve_ptt(app, device_id: str) -> dict:
    """PTT-Art des Geraets ``device_id`` (aus Direwolf-Konf bzw. Mercury-ini).

    Rueckgabe ``{"kind": "cm108"|"serial"|"none"|"unsupported", ...}``; bei
    ``unsupported`` zusaetzlich ``reason``.
    """
    dev = _find_device(app, device_id)
    if dev is None:
        return {"kind": "unsupported", "reason": "unknown device"}
    return _resolve_ptt(dev, app.cfg)


# ---------------------------------------------------------------------------
# Ausgabegeraet fuer den Ton
# ---------------------------------------------------------------------------
def _valid_adevice(value: str) -> bool:
    return bool(value) and bool(_ADEVICE_RE.fullmatch((value or "").strip()))


def _direwolf_output_index(audio: str) -> Optional[int]:
    """Windows: zweite Zahl der Direwolf-Kennung ``"<ein> <aus>"``."""
    parts = (audio or "").split()
    if len(parts) >= 2 and parts[1].isdigit():
        idx = int(parts[1])
        if 0 <= idx <= 63:
            return idx
    return None


def _mercury_output_index(audio: str) -> Optional[int]:
    v = (audio or "").strip()
    if v.isdigit():
        idx = int(v)
        if 0 <= idx <= 63:
            return idx
    return None


def _output_device(app, dev: dict) -> dict:
    """``{"device": <aplay-Kennung|WinMM-Index>, "error": ""}``."""
    modem = (dev.get("modem") or "").strip().lower()
    cfg = app.cfg
    audio = ""
    if modem == "direwolf":
        try:
            dw = stationsetup._parse_direwolf_conf(
                stationsetup.resolve_direwolf_path(cfg))
        except Exception:
            dw = {"adevice": ""}
        audio = (dw.get("adevice") or "").strip()
    elif modem == "mercury":
        try:
            mc = stationsetup._parse_mercury_ini(
                stationsetup.resolve_mercury_path(cfg))
        except Exception:
            mc = {}
        audio = (mc.get("output_device") or "").strip()
    else:
        return {"device": "", "error": "no fixed sound card"}
    if os.name == "nt":
        idx = (_direwolf_output_index(audio) if modem == "direwolf"
               else _mercury_output_index(audio))
        if idx is None:
            return {"device": 0, "error": "no fixed sound card"}
        return {"device": idx, "error": ""}
    if not _valid_adevice(audio):
        return {"device": "", "error": "no fixed sound card"}
    return {"device": audio, "error": ""}


def available(app, device_id: str) -> dict:
    """Verfuegbarkeit des Sendepegel-Tests fuer die Web-Schicht."""
    dev = _find_device(app, device_id)
    if dev is None:
        return {"available": False, "ptt": "unsupported", "reason": "unknown device"}
    pinfo = _resolve_ptt(dev, app.cfg)
    kind = pinfo.get("kind", "none")
    if kind == "unsupported":
        return {"available": False, "ptt": kind,
                "reason": pinfo.get("reason", "PTT not supported")}
    out = _output_device(app, dev)
    if out.get("error"):
        return {"available": False, "ptt": kind, "reason": out["error"]}
    return {"available": True, "ptt": kind}


# ---------------------------------------------------------------------------
# PTT-Backends
# ---------------------------------------------------------------------------
class _NoPtt:
    def on(self) -> None:
        pass

    def off(self) -> None:
        pass

    def close(self) -> None:
        pass


class _Cm108Ptt:
    def __init__(self, hid: str, gpio: int) -> None:
        self.hid = hid
        self.gpio = int(gpio)
        self._fd = None

    def on(self) -> None:
        if os.name == "nt":
            hwdetect.cm108_ptt_write(self.hid, self.gpio, 1)
        else:
            self._fd = os.open(self.hid, os.O_RDWR | os.O_NONBLOCK)
            os.write(self._fd, hwdetect.cm108_report(self.gpio, 1))

    def off(self) -> None:
        if os.name == "nt":
            hwdetect.cm108_ptt_write(self.hid, self.gpio, 0)
        elif self._fd is not None:
            os.write(self._fd, hwdetect.cm108_report(self.gpio, 0))

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None


class _SerialPtt:
    def __init__(self, port: str, line: str) -> None:
        self.port = port
        self.line = (line or "RTS").upper()
        self._s = None

    def on(self) -> None:
        self._s = rigmode.open_serial(self.port, _SERIAL_BAUD)
        radiodetect._set_ptt_line(self._s, self.line, True)

    def off(self) -> None:
        if self._s is not None:
            radiodetect._set_ptt_line(self._s, self.line, False)

    def close(self) -> None:
        if self._s is not None:
            try:
                self._s.close()
            finally:
                self._s = None


def _default_ptt(pinfo: dict):
    kind = pinfo.get("kind", "none")
    if kind == "cm108":
        return _Cm108Ptt(pinfo["hid"], pinfo["gpio"])
    if kind == "serial":
        return _SerialPtt(pinfo["port"], pinfo["line"])
    return _NoPtt()


# ---------------------------------------------------------------------------
# Ton-Backends (Player)
# ---------------------------------------------------------------------------
class _AplayPlayer:
    """Linux: ``aplay -q -D <device> -`` (WAV ueber stdin, kein Shell)."""

    def __init__(self, device: str, popen=None) -> None:
        self._device = device
        self._popen = popen or subprocess.Popen
        self._proc = None
        self._error: Optional[Exception] = None

    def start(self, wav: bytes) -> None:
        cmd = ["aplay", "-q", "-D", self._device, "-"]
        try:
            self._proc = self._popen(cmd, stdin=subprocess.PIPE)
        except OSError as exc:
            self._error = TxTestError(f"cannot start aplay: {exc}")
            return
        try:
            self._proc.stdin.write(wav)
            self._proc.stdin.close()
        except (OSError, BrokenPipeError) as exc:
            self._error = TxTestError(f"cannot write audio: {exc}")
            self.stop()

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=2)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    @property
    def error(self) -> Optional[Exception]:
        return self._error


class _WaveFormatEx(ctypes.Structure):
    _fields_ = [
        ("wFormatTag", wintypes.WORD),
        ("nChannels", wintypes.WORD),
        ("nSamplesPerSec", wintypes.DWORD),
        ("nAvgBytesPerSec", wintypes.DWORD),
        ("nBlockAlign", wintypes.WORD),
        ("wBitsPerSample", wintypes.WORD),
        ("cbSize", wintypes.WORD),
    ]


class _WaveHdr(ctypes.Structure):
    _fields_ = [
        ("lpData", ctypes.c_char_p),
        ("dwBufferLength", wintypes.DWORD),
        ("dwBytesRecorded", wintypes.DWORD),
        ("dwUser", ctypes.c_size_t),
        ("dwFlags", wintypes.DWORD),
        ("dwLoops", wintypes.DWORD),
        ("lpNext", ctypes.c_void_p),
        ("reserved", wintypes.DWORD),
    ]


_WHDR_DONE = 0x00000001
_CALLBACK_NULL = 0x00000000


class _WinmmPlayer:
    """Windows: WAV ueber ``winmm`` abspielen (eigener Thread, stoppbar).

    ``waveOutOpen``/``waveOutPrepareHeader``/``waveOutWrite``, Fertig-Abfrage
    ueber ``WHDR_DONE``; ``waveOutReset`` bricht ab.  Fehler werden als
    ``TxTestError`` ueber ``.error`` gemeldet.
    """

    def __init__(self, index: int, ctypes_module=None) -> None:
        self._index = int(index)
        self._ct = ctypes_module or ctypes
        self._stop = threading.Event()
        self._thread = None
        self._wav = b""
        self._error: Optional[Exception] = None

    def start(self, wav: bytes) -> None:
        self._wav = bytes(wav)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="txtest-winmm")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    @property
    def error(self) -> Optional[Exception]:
        return self._error

    def _run(self) -> None:
        try:
            self._play()
        except Exception as exc:                      # noqa: BLE001
            self._error = exc if isinstance(exc, TxTestError) else TxTestError(str(exc))

    def _play(self) -> None:
        ct = self._ct
        windll = ct.WinDLL("winmm")
        windll.waveOutOpen.restype = wintypes.UINT
        windll.waveOutOpen.argtypes = [
            ctypes.POINTER(wintypes.HANDLE), wintypes.UINT,
            ctypes.POINTER(_WaveFormatEx), ctypes.c_size_t,
            ctypes.c_size_t, wintypes.DWORD,
        ]
        windll.waveOutPrepareHeader.restype = wintypes.UINT
        windll.waveOutPrepareHeader.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_WaveHdr), wintypes.UINT]
        windll.waveOutWrite.restype = wintypes.UINT
        windll.waveOutWrite.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_WaveHdr), wintypes.UINT]
        windll.waveOutReset.restype = wintypes.UINT
        windll.waveOutReset.argtypes = [wintypes.HANDLE]
        windll.waveOutUnprepareHeader.restype = wintypes.UINT
        windll.waveOutUnprepareHeader.argtypes = [
            wintypes.HANDLE, ctypes.POINTER(_WaveHdr), wintypes.UINT]
        windll.waveOutClose.restype = wintypes.UINT
        windll.waveOutClose.argtypes = [wintypes.HANDLE]

        fmt = _WaveFormatEx()
        fmt.wFormatTag = 1
        fmt.nChannels = 1
        fmt.nSamplesPerSec = TONE_RATE
        fmt.nAvgBytesPerSec = TONE_RATE * 2
        fmt.nBlockAlign = 2
        fmt.wBitsPerSample = 16
        fmt.cbSize = 0

        hwo = wintypes.HANDLE(0)
        if windll.waveOutOpen(ct.byref(hwo), self._index, ct.byref(fmt),
                              _CALLBACK_NULL, 0, _CALLBACK_NULL) != 0:
            raise TxTestError("waveOutOpen failed")
        try:
            hdr = _WaveHdr()
            hdr.lpData = self._wav
            hdr.dwBufferLength = len(self._wav)
            if windll.waveOutPrepareHeader(
                    hwo, ct.byref(hdr), ct.sizeof(hdr)) != 0:
                raise TxTestError("waveOutPrepareHeader failed")
            try:
                if windll.waveOutWrite(hwo, ct.byref(hdr), ct.sizeof(hdr)) != 0:
                    raise TxTestError("waveOutWrite failed")
                while not (hdr.dwFlags & _WHDR_DONE):
                    if self._stop.is_set():
                        windll.waveOutReset(hwo)
                    self._stop.wait(0.05)
            finally:
                windll.waveOutUnprepareHeader(hwo, ct.byref(hdr), ct.sizeof(hdr))
        finally:
            windll.waveOutClose(hwo)


def _default_player(device_ref):
    if os.name == "nt":
        return _WinmmPlayer(int(device_ref))
    return _AplayPlayer(str(device_ref))


# ---------------------------------------------------------------------------
# Ablauf
# ---------------------------------------------------------------------------
def _clamp_seconds(seconds) -> int:
    try:
        n = int(seconds)
    except (TypeError, ValueError):
        n = DEFAULT_SECONDS
    return max(MIN_SECONDS, min(MAX_SECONDS, n))


def _next_run_id() -> int:
    global _RUN_SEQ
    _RUN_SEQ += 1
    return _RUN_SEQ


def _set_state(**kw) -> None:
    with _LOCK:
        _STATE.update(kw)


def _finish_state(device_id, pinfo, seconds, run_id, error: str = "") -> None:
    with _LOCK:
        if _STATE.get("_run_id") != run_id:
            return
        _STATE["running"] = False
        _STATE["state"] = "idle"
        _STATE["seconds"] = seconds
        _STATE["remaining"] = 0.0
        _STATE["device"] = device_id
        _STATE["ptt"] = pinfo.get("kind", "none")
        _STATE["error"] = error
        _STATE["finished"] = time.time()
        _STATE["_started_at"] = None
        _STATE["_deadline"] = None


def _release_held(ctx: dict) -> None:
    with _RELEASE_LOCK:
        if ctx.get("released"):
            return
        ctx["released"] = True
        if _SHUTTING_DOWN:
            return
        app = ctx.get("app")
        held = list(ctx.get("held") or [])
    if not app or not held:
        return
    try:
        _release_modems(app, held)
    except Exception:
        _log.exception("txtest: could not release modems")


def _force_off() -> None:
    """Erzwungenes Ende (Watchdog/shutdown): PTT aus, Ton stoppen, Modems frei."""
    _STOP.set()
    ctx = _CUR
    ptt_obj = ctx.get("ptt")
    if ptt_obj is not None:
        try:
            ptt_obj.off()
        except Exception:
            pass
    player_obj = ctx.get("player")
    if player_obj is not None:
        try:
            player_obj.stop()
        except Exception:
            pass
    _release_held(ctx)


def _exc_text(exc: Exception) -> str:
    return str(exc) or type(exc).__name__


def _hold_modems(app) -> list:
    return web_radios._hold_modems(app)


def _release_modems(app, held: list) -> None:
    web_radios._release_modems(app, held)


def _run(app, device_id, dev, pinfo, out, seconds, player_factory,
         ptt_factory, run_id) -> None:
    held: list = []
    ptt_obj = None
    player_obj = None
    watchdog = None
    error_msg = ""
    _CUR["ptt"] = None
    _CUR["player"] = None
    try:
        _set_state(running=True, state="preparing", seconds=seconds,
                   remaining=float(seconds), device=device_id,
                   ptt=pinfo.get("kind", "none"), error="", finished=None,
                   _started_at=None, _deadline=None)
        try:
            held = _hold_modems(app)
            _CUR["held"] = held
        except Exception:
            _log.exception("txtest: could not hold modems")
        time.sleep(0.5)

        # Stopp waehrend der Vorbereitung: gar nicht erst tasten.
        if _STOP.is_set():
            error_msg = ""
        else:
            # PTT AN
            try:
                ptt_obj = ptt_factory(pinfo)
                _CUR["ptt"] = ptt_obj
                ptt_obj.on()
            except Exception as exc:
                error_msg = _exc_text(exc)
            else:
                started_at = time.monotonic()
                deadline = started_at + seconds
                _set_state(state="sending", _started_at=started_at,
                           _deadline=deadline)
                watchdog = threading.Timer(HARD_LIMIT, _force_off)
                watchdog.daemon = True
                watchdog.start()

                wav = tone_wav(seconds)
                try:
                    player_obj = player_factory(out["device"])
                    _CUR["player"] = player_obj
                    player_obj.start(wav)
                except Exception as exc:
                    error_msg = _exc_text(exc)
                else:
                    while not _STOP.is_set():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                        _STOP.wait(min(remaining, 0.2))
                    err = getattr(player_obj, "error", None)
                    if err is not None:
                        error_msg = _exc_text(err)
    finally:
        try:
            if player_obj is not None:
                player_obj.stop()
        except Exception:
            pass
        try:
            if watchdog is not None:
                watchdog.cancel()
        except Exception:
            pass
        try:
            if ptt_obj is not None:
                ptt_obj.off()
        except Exception:
            pass
        try:
            if ptt_obj is not None:
                ptt_obj.close()
        except Exception:
            pass
        _release_held(_CUR)
        _CUR["ptt"] = None
        _CUR["player"] = None
        _finish_state(device_id, pinfo, seconds, run_id, error=error_msg)


def start(app, device_id, seconds, *, player=_default_player,
          ptt=_default_ptt):
    """Sendepegel-Test starten; Antwort sofort, Ablauf im Hintergrund-Thread."""
    n = _clamp_seconds(seconds)
    dev = _find_device(app, device_id)
    if dev is None:
        return 400, {"ok": False, "error": "unknown device"}
    pinfo = _resolve_ptt(dev, app.cfg)
    if pinfo.get("kind") == "unsupported":
        return 400, {"ok": False, "error": pinfo.get("reason", "PTT not supported")}
    out = _output_device(app, dev)
    if out.get("error"):
        return 400, {"ok": False, "error": out["error"]}

    blocked = web_radios._tx_blocked(app)
    if blocked:
        return 409, blocked
    busy = websetup._restart_blockers(app, False)
    if busy:
        return 409, {"ok": False, "blocked": True, "can_force": False,
                     "blockers": busy}

    with _LOCK:
        if _STATE["running"]:
            return 409, {"ok": False, "error": "busy"}
        run_id = _next_run_id()
        _STATE["_run_id"] = run_id
        _STATE.update(running=True, state="preparing", seconds=n,
                      remaining=float(n), device=device_id,
                      ptt=pinfo.get("kind", "none"), error="", finished=None,
                      _started_at=None, _deadline=None)
        _STOP.clear()
        _CUR["app"] = app
        _CUR["held"] = []
        _CUR["released"] = False
        _CUR["ptt"] = None
        _CUR["player"] = None
        threading.Thread(
            target=_run,
            args=(app, device_id, dev, pinfo, out, n, player, ptt, run_id),
            daemon=True, name="txtest-run").start()
    return 200, {"ok": True, "seconds": n}


def stop(app):
    """Stopp-Ereignis setzen; PTT geht innerhalb von ~0,5 s aus."""
    with _LOCK:
        running = _STATE["running"]
        if running:
            _STATE["state"] = "stopping"
    if not running:
        return 200, {"ok": True, "running": False}
    _STOP.set()
    return 200, {"ok": True}


def status() -> dict:
    """Zustand des Sendepegel-Tests (auch der letzte Ergebnis-Zustand)."""
    with _LOCK:
        s = {k: _STATE[k] for k in _PUBLIC_KEYS}
        running = _STATE["running"]
        started = _STATE.get("_started_at")
        deadline = _STATE.get("_deadline")
    if running and started is not None and deadline is not None:
        s["remaining"] = max(0.0, deadline - time.monotonic())
    return s


def shutdown() -> None:
    """Stopp + PTT sicher aus (wird beim Beenden von gnos aufgerufen).

    Die Modems werden dabei nicht wieder gestartet (gnos faehrt herunter)."""
    global _SHUTTING_DOWN
    _SHUTTING_DOWN = True
    _STOP.set()
    _force_off()
