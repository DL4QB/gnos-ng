"""Kennung fuer Rundrufe (``GNOS/1 BROADCAST``).

``check`` liefert ``ok``, ``none`` (aeltere Version) oder ``bad`` (verwerfen).
"""

from __future__ import annotations

import hashlib
import random
import re

_SALT = "gnos-ng/bc/1:4f1c9a"
NONCES = 10
_TAIL = re.compile(r" ~(\d{4})$")


def _code(call: str, text: str, nonce: int) -> str:
    raw = f"{_SALT}|{nonce}|{call.strip().upper()}|{text}".encode("utf-8")
    return f"{int(hashlib.sha256(raw).hexdigest()[:8], 16) % 10000:04d}"


def sign(call: str, text: str, nonce: int | None = None) -> str:
    """Text mit angehaengter Pruefziffer `` ~NNNN``."""
    if nonce is None:
        nonce = random.SystemRandom().randrange(NONCES)
    return f"{text} ~{_code(call, text, nonce)}"


def split(msg: str) -> tuple[str, str | None]:
    """Trennt die Pruefziffer ab: (Text, Ziffern oder None)."""
    m = _TAIL.search(msg)
    if not m:
        return msg, None
    return msg[:m.start()], m.group(1)


def check(call: str, msg: str) -> tuple[str, str]:
    """Prueft einen empfangenen Rundruftext (nach dem Rufzeichen).

    Rueckgabe: (Ergebnis ``ok``/``none``/``bad``, Text ohne Pruefziffer).
    """
    text, code = split(msg)
    if code is None:
        return "none", msg
    for n in range(NONCES):
        if _code(call, text, n) == code:
            return "ok", text
    return "bad", text
