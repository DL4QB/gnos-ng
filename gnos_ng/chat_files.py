"""Regeln fuer Dateianhaenge im 1:1-Chat: max. 10 KB und nur Text.

Sprachnachrichten (.c2, gueltiger Codec2-3200-Kopf, max. 15 s) bleiben als
intern erzeugte Chat-Sprachdateien zusaetzlich erlaubt.
"""
from __future__ import annotations

from . import chat_voice

MAX_CHAT_FILE_BYTES = 10 * 1024

TEXT_EXTENSIONS = frozenset({
    "txt", "text", "md", "markdown", "csv", "tsv", "log", "json", "xml",
    "ini", "cfg", "conf", "yaml", "yml", "nmea", "htm", "html",
})

REJECT_TEXT = "only text files up to 10 KB are allowed in chat"


def extension(name: str) -> str:
    clean = str(name or "").strip()
    return clean.rsplit(".", 1)[-1].lower() if "." in clean else ""


def is_text_name(name: str) -> bool:
    return extension(name) in TEXT_EXTENSIONS


def is_voice_name(name: str) -> bool:
    return str(name or "").lower().endswith(".c2")


def is_potential_chat_file(name: str) -> bool:
    return is_text_name(name) or is_voice_name(name)


def is_text_bytes(data: bytes) -> bool:
    if not data:
        return False
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    for ch in text:
        cp = ord(ch)
        if cp in (9, 10, 12, 13):
            continue
        if cp < 32 or cp == 127 or 128 <= cp <= 159:
            return False
    return True


def is_allowed_chat_file(name: str, data: bytes) -> bool:
    if not data or len(data) > MAX_CHAT_FILE_BYTES:
        return False
    if chat_voice.duration(data, name) is not None:
        return True
    return is_text_name(name) and is_text_bytes(data)


def reject_reason(name: str, data: bytes):
    if not data:
        return "file is empty"
    if len(data) > MAX_CHAT_FILE_BYTES:
        return f"file too large (max. {MAX_CHAT_FILE_BYTES} bytes)"
    if not is_allowed_chat_file(name, data):
        return REJECT_TEXT
    return None
