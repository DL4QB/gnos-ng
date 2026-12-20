"""Schutz vor Direwolf-Start auf falscher Soundkarte unter Windows.

Prueft vor dem Start von Direwolf, ob das in ``direwolf.conf`` konfigurierte
CM108-HID-Geraet (z. B. Digirig Lite) unter Windows wirklich vorhanden ist.
Fehlt es, wuerde Direwolf mit numerischem ``ADEVICE`` auf der eingebauten
Soundkarte starten; in diesem Fall wird der Start verhindert.  Beim Digirig
Lite (``vid_0d8c&pid_0012``) werden zudem verschobene Windows-Soundkarten-
nummern in ``ADEVICE`` automatisch nachgezogen, wenn eindeutig genau ein
``USB Audio Device`` vorhanden ist.
"""

from __future__ import annotations

import ctypes
import os
import tempfile
from pathlib import Path
from typing import Callable, Optional

_ERROR_FILE_NOT_FOUND = 2
_ERROR_PATH_NOT_FOUND = 3
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_DIGIRIG_LITE_VID_PID = "vid_0d8c&pid_0012"

_MSG_MISSING_HID = (
    "USB sound interface with CM108 PTT (e.g. Digirig) is not connected - "
    "Direwolf not started, it would use another sound card"
)


def _split_windows_args(command: str) -> list[str]:
    """Zerlegt eine Windows-Befehlszeile ohne POSIX-Escape-Regeln.

    Backslashes bleiben woertlich erhalten; doppelte Anfuehrungszeichen
    klammern Argumente mit Leerzeichen.
    """
    tokens: list[str] = []
    buf: list[str] = []
    in_quotes = False
    has_token = False
    for ch in command:
        if ch == '"':
            in_quotes = not in_quotes
            has_token = True
        elif ch.isspace() and not in_quotes:
            if has_token:
                tokens.append("".join(buf))
                buf.clear()
                has_token = False
        else:
            buf.append(ch)
            has_token = True
    if has_token:
        tokens.append("".join(buf))
    return tokens


def _extract_config_path(command: str) -> Optional[Path]:
    """Liest den Konfigurationspfad hinter ``-c`` aus der Befehlszeile."""
    args = _split_windows_args(command or "")
    for idx, arg in enumerate(args):
        if arg == "-c" and idx + 1 < len(args):
            raw = args[idx + 1].strip()
            return Path(raw) if raw else None
        if arg.startswith("-c") and len(arg) > 2:
            raw = arg[2:].strip()
            return Path(raw) if raw else None
    return None


def _windows_hid_present(hid_path: str) -> bool:
    """Prueft per ``CreateFileW``, ob ein Windows-HID-Geraetepfad existiert.

    Nur Fehler 2 (``ERROR_FILE_NOT_FOUND``) und 3 (``ERROR_PATH_NOT_FOUND``)
    gelten als "nicht vorhanden".  Alle anderen Fehler (z. B. Zugriff
    verweigert / bereits geoeffnet) zaehlen als vorhanden, damit ein
    belegtes Geraet den Start nicht faelschlich blockiert.
    """
    try:
        from ctypes import wintypes

        windll = getattr(ctypes, "WinDLL", None)
        if windll is None:
            return True
        kernel32 = windll("kernel32", use_last_error=True)
        create = kernel32.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE

        close = kernel32.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL

        invalid = wintypes.HANDLE(-1).value
        handle = create(
            hid_path,
            0,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE,
            None,
            _OPEN_EXISTING,
            0,
            None,
        )
        if handle == invalid:
            err = ctypes.get_last_error()
            return err not in (_ERROR_FILE_NOT_FOUND, _ERROR_PATH_NOT_FOUND)
        close(handle)
        return True
    except Exception:
        return True


def _split_line_eol(raw_line: bytes) -> tuple[bytes, bytes]:
    """Trennt eine rohe Zeile in Inhalt und Zeilenende (CRLF/LF/leer)."""
    if raw_line.endswith(b"\r\n"):
        return raw_line[:-2], b"\r\n"
    if raw_line.endswith(b"\n"):
        return raw_line[:-1], b"\n"
    if raw_line.endswith(b"\r"):
        return raw_line[:-1], b"\r"
    return raw_line, b""


def _parse_direwolf_config(lines: list[bytes]) -> tuple[str, Optional[int], str, str]:
    """Sucht aktiven CM108-HID-Pfad und numerisches ``ADEVICE`` in den Zeilen.

    Rueckgabe: ``(hid_path, adevice_idx, adevice_id, adevice_spec)``.
    ``adevice_id`` ist ``"<ein> <aus>"`` (z. B. ``"0 0"`` fuer ``ADEVICE 0``).
    """
    hid_path = ""
    adevice_idx: Optional[int] = None
    adevice_id = ""
    adevice_spec = ""

    for idx, raw_line in enumerate(lines):
        body, _ = _split_line_eol(raw_line)
        text = body.decode("utf-8", errors="replace")
        if idx == 0:
            text = text.lstrip("\ufeff")
        stripped = text.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split()
        kw = parts[0].upper()
        if kw == "PTT" and len(parts) >= 3 and parts[1].upper() == "CM108":
            for tok in parts[2:]:
                cleaned = tok.strip().strip('"')
                if cleaned.lower().startswith(r"\\?\hid#"):
                    hid_path = cleaned
                    break
        elif kw == "ADEVICE" and len(parts) >= 2:
            if len(parts) == 2 and parts[1].isdigit():
                adevice_idx = idx
                adevice_id = f"{parts[1]} {parts[1]}"
                adevice_spec = parts[1]
            elif len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
                adevice_idx = idx
                adevice_id = f"{parts[1]} {parts[2]}"
                adevice_spec = f"{parts[1]} {parts[2]}"

    return hid_path, adevice_idx, adevice_id, adevice_spec


def _rewrite_adevice_line(conf_path: Path, lines: list[bytes],
                          adevice_idx: int, new_id: str) -> None:
    """Schreibt nur die ``ADEVICE``-Zeile atomar neu; Rest bleibt bytegenau."""
    body, eol = _split_line_eol(lines[adevice_idx])
    bom = (
        b"\xef\xbb\xbf"
        if adevice_idx == 0 and body.startswith(b"\xef\xbb\xbf")
        else b""
    )
    text = body[len(bom):].decode("utf-8", errors="replace")
    leading_ws_len = len(text) - len(text.lstrip())
    indent = text[:leading_ws_len].encode("utf-8")
    new_line = bom + indent + f"ADEVICE {new_id}".encode("ascii") + eol

    new_lines = list(lines)
    new_lines[adevice_idx] = new_line
    payload = b"".join(new_lines)

    tmp_fd, tmp_name = tempfile.mkstemp(
        dir=str(conf_path.parent),
        prefix=".direwolf-",
        suffix=".tmp",
    )
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(payload)
            fh.flush()
        os.replace(tmp_name, conf_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _device_container(interface: str) -> bytes:
    """Geraeteschnittstelle -> Instanz -> physischer Windows-Container."""
    from uuid import UUID
    from ctypes import byref, c_ulong, sizeof
    cm = ctypes.WinDLL("cfgmgr32")
    # DEVPROPKEY aus devpkey.h (GUID + DWORD).
    def key(guid, pid):
        return ctypes.create_string_buffer(UUID(guid).bytes_le + pid.to_bytes(4, "little"))

    instance_key = key("78c34fc8-104a-4aca-9ea4-524d52996e57", 256)
    container_key = key("8c7ed206-3f8a-4827-b3ab-ae9e1faefc6c", 2)
    instance = ctypes.create_unicode_buffer(512)
    kind, size, node = c_ulong(), c_ulong(sizeof(instance)), c_ulong()
    if cm.CM_Get_Device_Interface_PropertyW(interface, instance_key, byref(kind),
                                             instance, byref(size), 0) or kind.value != 18:
        return b""
    if cm.CM_Locate_DevNodeW(byref(node), instance, 0):
        return b""
    container = ctypes.create_string_buffer(16)
    size.value = sizeof(container)
    if cm.CM_Get_DevNode_PropertyW(node, container_key, byref(kind), container,
                                  byref(size), 0) or kind.value != 13 or size.value != 16:
        return b""
    return container.raw if any(container.raw) else b""


def _wave_matches(hid_path: str) -> tuple[list[int], list[int]]:
    target = _device_container(hid_path)
    if not target:
        return [], []
    winmm = ctypes.WinDLL("winmm")

    def matches(count, message):
        found = []
        for index in range(count()):
            size = ctypes.c_uint()
            # DRV_QUERYDEVICEINTERFACESIZE und DRV_QUERYDEVICEINTERFACE.
            if message(index, 0x080D, ctypes.byref(size), 0) or not 0 < size.value <= 65536:
                continue
            path = ctypes.create_unicode_buffer(size.value // 2 + 1)
            if not message(index, 0x080C, path, size.value) and _device_container(path.value) == target:
                found.append(index)
        return found

    return (matches(winmm.waveInGetNumDevs, winmm.waveInMessage),
            matches(winmm.waveOutGetNumDevs, winmm.waveOutMessage))


def check_direwolf_sound(
    command: str,
    device_present: Optional[Callable[[str], bool]] = None,
    wave_names: Optional[tuple[list[str], list[str]]] = None,
) -> tuple[bool, str]:
    """Prueft CM108-HID-Verfuegbarkeit und Soundkartennummer vor Direwolf-Start.

    Rueckgabe ``(start, message)``:
    - ``start=False`` blockiert den Start, wenn das CM108-HID-Geraet fehlt.
    - ``start=True`` erlaubt den Start (optional mit Hinweismeldung, wenn
      ``ADEVICE`` fuer einen Digirig Lite angepasst wurde).
    - Bei unklarer Digirig-Zuordnung auf erneute Pruefung warten.
    """
    try:
        conf_path = _extract_config_path(command)
        if conf_path is None:
            return (True, "")
        try:
            raw = conf_path.read_bytes()
        except OSError:
            return (True, "")

        lines = raw.splitlines(keepends=True)
        hid_path, adevice_idx, adevice_id, adevice_spec = _parse_direwolf_config(lines)
        if not hid_path:
            return (True, "")

        present_fn = device_present if device_present is not None else _windows_hid_present
        if not present_fn(hid_path):
            return (False, _MSG_MISSING_HID)

        if _DIGIRIG_LITE_VID_PID not in hid_path.lower():
            return (True, "")
        if adevice_idx is None or not adevice_id:
            return (True, "")

        if wave_names is None:
            in_matches, out_matches = _wave_matches(hid_path)
        else:
            # Synthetische Endpunkte nur fuer Tests ohne Windows.
            in_matches, out_matches = (
                [i for i, name in enumerate(names) if "usb audio dev" in name.lower()]
                for names in wave_names
            )
        if len(in_matches) != 1 or len(out_matches) != 1:
            return False, "Digirig audio endpoints missing or ambiguous. Direwolf not started."

        target_id = f"{in_matches[0]} {out_matches[0]}"
        if target_id == adevice_id:
            return (True, "")

        _rewrite_adevice_line(conf_path, lines, adevice_idx, target_id)
        return (
            True,
            f"Sound card numbers changed in Windows: ADEVICE {adevice_spec} -> {target_id}",
        )
    except Exception as exc:
        return False, f"Sound device check failed: {exc}. Direwolf not started."
