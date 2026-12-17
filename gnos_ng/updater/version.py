"""Versionsnummern fuer das Selbst-Update.

Eine gueltige Version ist genau ``MAJOR.MINOR.PATCH`` mit Dezimalziffern,
z. B. ``0.42.0``.  Alles andere (Prae-Release, ``v``-Praefix, Leerraum) ist
ungueltig und wird verworfen.
"""

from __future__ import annotations

import re

_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")


def parse_version(s):
    """``parse_version("0.42.0") -> (0, 42, 0)``; ungueltig -> ``None``."""
    if not isinstance(s, str) or not _VERSION_RE.match(s):
        return None
    return tuple(int(part) for part in s.split("."))


def is_newer(a, b):
    """True, wenn ``a`` echt groesser als ``b`` ist; ungueltig -> False."""
    av = parse_version(a)
    bv = parse_version(b)
    if av is None or bv is None:
        return False
    return av > bv
