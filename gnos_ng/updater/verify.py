"""Signatur- und Pruefsummenpruefung fuer Release-Pakete.

``SHA256SUMS`` wird vom Entwickler mit RSA (PKCS#1 v1.5, SHA-256) signiert
(``SHA256SUMS.sig``).  Die Pruefung laeuft in reinem Python: die Signatur
wird zu ``m = sig^e mod n`` entschluesselt und die gesamte EMSA-PKCS1-v1_5-
Kodierung (DigestInfo + Hash) mit ``hmac.compare_digest`` verglichen - nicht
nur das Hash-Suffix.
"""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path

from .release_key import RELEASE_KEYS

# DigestInfo fuer SHA-256 (DER): SEQUENCE { AlgorithmIdentifier { OID
# sha256, NULL }, OCTET STRING (32 Bytes) }; ohne die 32 Hash-Bytes.
_DIGEST_INFO_PREFIX = bytes.fromhex(
    "3031300d060960864801650304020105000420"
)


class VerifyError(Exception):
    """Signatur oder Pruefsumme eines Releases ist ungueltig."""


def sha256_file(path):
    """Hex-SHA-256 einer Datei (klein geschrieben)."""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_sums(text):
    """``SHA256SUMS`` -> ``{dateiname: hex}``; ungueltige Zeile -> VerifyError."""
    if isinstance(text, bytes):
        try:
            text = text.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise VerifyError("invalid sums file") from exc
    result = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        parts = stripped.split(None, 1)
        if len(parts) != 2:
            raise VerifyError("invalid sums line")
        digest, rest = parts
        if len(digest) != 64 or any(c not in "0123456789abcdefABCDEF"
                                    for c in digest):
            raise VerifyError("invalid checksum")
        name = rest.strip()
        if name.startswith("*"):
            name = name[1:].lstrip()
        if not name:
            raise VerifyError("invalid sums line")
        result[name] = digest.lower()
    return result


def _verify_emsa_pkcs1_v15(em, expected, k):
    """EM = 00 01 PS(FF.., >= 8) 00 T; T muss exakt ``expected`` sein."""
    if len(em) != k:
        return False
    if em[0] != 0x00 or em[1] != 0x01:
        return False
    sep = None
    for i in range(2, k):
        if em[i] == 0x00:
            sep = i
            break
    if sep is None or sep - 2 < 8:
        return False
    for i in range(2, sep):
        if em[i] != 0xFF:
            return False
    actual = em[sep + 1:]
    if len(actual) != len(expected):
        return False
    return hmac.compare_digest(actual, expected)


def verify_signature(data, sig, keys=None):
    """True, wenn ``sig`` eine gueltige PKCS#1-v1.5-SHA-256-Signatur ist."""
    if keys is None:
        keys = RELEASE_KEYS
    if not isinstance(data, bytes):
        data = bytes(data)
    if not isinstance(sig, bytes):
        sig = bytes(sig)
    digest = hashlib.sha256(data).digest()
    expected = _DIGEST_INFO_PREFIX + digest
    for n, e in keys:
        modulus_len = (n.bit_length() + 7) // 8
        if len(sig) != modulus_len:
            continue
        m = pow(int.from_bytes(sig, "big"), e, n)
        em = m.to_bytes(modulus_len, "big")
        if _verify_emsa_pkcs1_v15(em, expected, modulus_len):
            return True
    return False


def verify_release(archive, sums, sig, keys=None):
    """Prueft Signatur + Pruefsumme eines Archivs; Rueckgabe: hex-SHA-256."""
    if not verify_signature(sums, sig, keys):
        raise VerifyError("signature invalid")
    table = parse_sums(sums)
    name = Path(archive).name
    if name not in table:
        raise VerifyError("checksum missing")
    expected = table[name]
    actual = sha256_file(archive)
    if not hmac.compare_digest(actual, expected):
        raise VerifyError("checksum mismatch")
    return actual
