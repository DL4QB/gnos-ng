"""Validierung und dauerhafte Ablage von Codec2-Chatnachrichten."""
from pathlib import Path
import os
import re
import secrets


def duration(data: bytes, name: str):
    if not name.lower().endswith('.c2') or data[:4] != b'C2\x0c\x80':
        return None
    n = len(data) - 4
    if n <= 0 or n > 6000 or n % 8:
        return None
    return n / 8 * 0.02


def voice_dir(app):
    return Path(app.cfg.get('files', 'receive_dir')).expanduser().parent / 'chat-voice'


def store_voice(app, name, data):
    seconds = duration(data, name)
    if seconds is None:
        return None
    directory = voice_dir(app)
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    ref = secrets.token_hex(16) + '.c2'
    fd = os.open(str(directory / ref), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(data)
    return {'ref': ref, 'name': Path(name).name, 'size': len(data), 'duration': seconds}


def voice_file(app, ref):
    if not re.fullmatch(r'[0-9a-f]{32}\.c2', str(ref or '')):
        return None
    directory = voice_dir(app).resolve()
    path = (directory / ref).resolve()
    return path if path.parent == directory and path.is_file() else None
