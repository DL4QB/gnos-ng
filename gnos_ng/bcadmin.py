"""Verwaltung von Rundrufen (``GNOS/1 BCDEL``)."""

from __future__ import annotations

import base64
import hashlib
import os
import re
import unicodedata
from pathlib import Path
from typing import Optional

PUBLIC_KEY = bytes.fromhex(
    "e813a683c2e5f9219550856bccac57d8f1f3c6cbe48e7719f76ae781ef2b8a54")
KEY_FILE = "bcadmin.key"
PREFIX = "GNOS/1 BCDEL "

# -- Ed25519 nach RFC 8032 ----------------------------------------------------
_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_I = pow(2, (_P - 1) // 4, _P)


def _recover_x(y: int, sign: int) -> Optional[int]:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _I % _P
    if (x * x - x2) % _P:
        return None
    return _P - x if (x & 1) != sign else x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _add(a, b):
    e = (a[1] - a[0]) * (b[1] - b[0]) % _P
    f = (a[1] + a[0]) * (b[1] + b[0]) % _P
    g = 2 * a[3] * b[3] * _D % _P
    h = 2 * a[2] * b[2] % _P
    x, y, z, w = f - e, h - g, h + g, f + e
    return (x * y % _P, z * w % _P, y * z % _P, x * w % _P)


def _mul(n: int, pt):
    res = (0, 1, 1, 0)
    while n:
        if n & 1:
            res = _add(res, pt)
        pt = _add(pt, pt)
        n >>= 1
    return res


def _encode(pt) -> bytes:
    zi = pow(pt[2], _P - 2, _P)
    x, y = pt[0] * zi % _P, pt[1] * zi % _P
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _decode(raw: bytes):
    n = int.from_bytes(raw, "little")
    y = n & ((1 << 255) - 1)
    x = _recover_x(y, n >> 255)
    return None if x is None else (x, y, 1, x * y % _P)


def _hint(*parts: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b"".join(parts)).digest(), "little") % _L


def _expand(secret: bytes):
    h = hashlib.sha512(secret).digest()
    a = int.from_bytes(h[:32], "little")
    a = (a & ((1 << 254) - 8)) | (1 << 254)
    return a, h[32:]


def public_key(secret: bytes) -> bytes:
    return _encode(_mul(_expand(secret)[0], _G))


def ed_sign(secret: bytes, msg: bytes) -> bytes:
    a, prefix = _expand(secret)
    pub = _encode(_mul(a, _G))
    r = _hint(prefix, msg)
    rs = _encode(_mul(r, _G))
    s = (r + _hint(rs, pub, msg) * a) % _L
    return rs + s.to_bytes(32, "little")


def ed_verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    if len(pub) != 32 or len(sig) != 64:
        return False
    a, r = _decode(pub), _decode(sig[:32])
    s = int.from_bytes(sig[32:], "little")
    if a is None or r is None or s >= _L:
        return False
    k = _hint(sig[:32], pub, msg)
    return _encode(_mul(s, _G)) == _encode(_add(r, _mul(k, a)))


# -- Rundrufe -----------------------------------------------------------------
def _base(call: str) -> str:
    return call.strip().upper().split("-")[0]


def _plain(text: str) -> str:
    text = text.strip()
    if text.startswith("[PRIO] "):
        text = text[7:]
    return text.strip()


def message_id(call: str, text: str) -> str:
    """Kennung genau einer Meldung (Grundrufzeichen und Text)."""
    raw = f"{_base(call)}\n{_plain(text)}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def pattern(call: str, text: str) -> str:
    """Muster fuer "gleiche Meldung": Zahlen und Symbole zaehlen nicht."""
    t = _plain(text).casefold()
    t = re.sub(r"[-+]?\d+(?:[.,]\d+)*", "#", t)
    t = "".join(c for c in t if unicodedata.category(c) not in ("So", "Mn", "Sk", "Cf"))
    t = " ".join(t.split())
    if sum(c.isalpha() for c in t) < 8:        # zu wenig Inhalt: nur exakt
        t = "=" + " ".join(_plain(text).casefold().split())
    return f"{_base(call)}|{t}"


# -- Widerruf -----------------------------------------------------------------
def load_secret(directory) -> Optional[bytes]:
    """Geheimer Schluessel, nur wenn er zum eingebauten passt."""
    try:
        raw = bytes.fromhex((Path(directory) / KEY_FILE).read_text("ascii").strip())
    except (OSError, ValueError):
        return None
    if len(raw) != 32 or public_key(raw) != PUBLIC_KEY:
        return None
    return raw


def _signed_part(call: str, mid: str) -> bytes:
    return f"gnos-bcdel/1|{call}|{mid}".encode("ascii")


def build_revoke(secret: bytes, call: str, mid: str) -> str:
    call = _base(call)
    sig = ed_sign(secret, _signed_part(call, mid))
    return f"{PREFIX}{call} {mid} {base64.b85encode(sig).decode('ascii')}"


def parse_revoke(line: str) -> Optional[tuple[str, str]]:
    """(Grundrufzeichen, Kennung) eines gueltig unterschriebenen Widerrufs."""
    m = re.match(r"^GNOS/1 BCDEL ([A-Z0-9]{1,9}) ([0-9a-f]{16}) (\S{80})\s*$", line)
    if not m:
        return None
    call, mid = m.group(1), m.group(2)
    try:
        sig = base64.b85decode(m.group(3))
    except ValueError:
        return None
    return (call, mid) if ed_verify(PUBLIC_KEY, _signed_part(call, mid), sig) else None


def new_key(directory) -> str:
    """Neuen Schluessel anlegen (nie ueberschreiben); liefert den oeffentlichen."""
    secret = os.urandom(32)
    fd = os.open(Path(directory) / KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(secret.hex() + "\n")
    return public_key(secret).hex()


if __name__ == "__main__":
    import sys
    print(new_key(sys.argv[1]))
    print("Publish this public key in compatible GNOS releases before using "
          "the new revocation key.", file=sys.stderr)
