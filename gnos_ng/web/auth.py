"""Anmeldung der Weboberflaeche: Passwort-Hash, Sitzungen, Sperre.

Nur Standardbibliothek.  Das Passwort selbst wird nie gespeichert oder
geloggt; in der INI steht nur ``pbkdf2_sha256$<iter>$<salt>$<hash>``.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

SCHEME = "pbkdf2_sha256"
ITERATIONS = 200_000
MIN_LENGTH = 8
MIN_SPECIAL = 2

# Ohne eigenes Passwort (password_hash leer) gilt das Standard-Passwort
# "admin" (Betreibervorgabe 04.12.2026: Weboberflaeche nur intern).
DEFAULT_PASSWORD = "admin"
DEFAULT_HASH = "pbkdf2_sha256$200000$Z25vcy1uZy1kZWZhdWx0IQ==$RYSwxQSbG6g8ez3vOzv7Mp4u1l68k33hHs8TaXiccZw="

# Bremse gegen Passwortraten: nach MAX_FAILS Fehlversuchen je IP LOCK_SECONDS
MAX_FAILS = 5
LOCK_SECONDS = 300

MIN_SESSION_MINUTES = 120
MAX_SESSION_MINUTES = 10080
DEFAULT_SESSION_MINUTES = 120


def normalize_session_minutes(value, log=None) -> int:
    """Normalisiert die Sitzungsdauer auf 120..10080 Minuten (Vorgabe 120)."""
    try:
        minutes = int(str(value).strip())
    except (TypeError, ValueError):
        if log is not None:
            log.info("web: invalid session_minutes %r - using %d",
                     value, DEFAULT_SESSION_MINUTES)
        return DEFAULT_SESSION_MINUTES
    if minutes < MIN_SESSION_MINUTES:
        if log is not None:
            log.info("web: session_minutes %d raised to minimum %d",
                     minutes, MIN_SESSION_MINUTES)
        return MIN_SESSION_MINUTES
    if minutes > MAX_SESSION_MINUTES:
        if log is not None:
            log.info("web: session_minutes %d limited to maximum %d",
                     minutes, MAX_SESSION_MINUTES)
        return MAX_SESSION_MINUTES
    return minutes


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def hash_password(password: str, iterations: int = ITERATIONS,
                  salt: Optional[bytes] = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{SCHEME}${iterations}${_b64(salt)}${_b64(digest)}"


def valid_hash(stored: str) -> bool:
    parts = (stored or "").strip().split("$")
    if len(parts) != 4 or parts[0] != SCHEME:
        return False
    try:
        return int(parts[1]) >= 1000 and bool(base64.b64decode(parts[2], validate=True)) \
            and bool(base64.b64decode(parts[3], validate=True))
    except ValueError:
        return False


def effective_hash(stored: str) -> str:
    """Gespeicherter Hash oder, wenn leer, der des Standard-Passworts."""
    stored = (stored or "").strip()
    return stored or DEFAULT_HASH


def uses_default(stored: str) -> bool:
    return not (stored or "").strip()


def password_change_required(stored: str, flag: bool) -> bool:
    """True, wenn bei einer Neuinstallation zuerst das Standard-Passwort geaendert werden muss."""
    return bool(flag) and uses_default(stored)


def verify_password(password: str, stored: str) -> bool:
    """Passwort gegen den gespeicherten Hash pruefen (zeitkonstant)."""
    if not valid_hash(stored):
        return False
    _scheme, iters, salt, digest = stored.strip().split("$")
    calc = hashlib.pbkdf2_hmac("sha256", (password or "").encode("utf-8"),
                               base64.b64decode(salt), int(iters))
    return hmac.compare_digest(calc, base64.b64decode(digest))


def special_char_count(password: str) -> int:
    """Zaehlt druckbare Sonderzeichen (weder Buchstabe/Ziffer noch Leerraum)."""
    return sum(1 for ch in (password or "") if not ch.isalnum() and not ch.isspace())


def password_problem(password: str, min_special: int = 0) -> str:
    """Leer, wenn das Passwort taugt, sonst der Grund (englisch)."""
    pw = password or ""
    if len(pw) < MIN_LENGTH:
        if min_special > 0:
            return f"at least {MIN_LENGTH} characters and {min_special} special characters"
        return f"at least {MIN_LENGTH} characters"
    if min_special > 0 and special_char_count(pw) < min_special:
        return f"at least {min_special} special characters"
    return ""


def web_password_problem(password: str) -> str:
    """Prueft ein Web-Passwort (mind. 8 Zeichen und mind. 2 Sonderzeichen)."""
    return password_problem(password, min_special=MIN_SPECIAL)


@dataclass
class Session:
    sid: str
    csrf: str
    ip: str
    created: float = field(default_factory=time.time)
    last: float = field(default_factory=time.time)


class Sessions:
    """Angemeldete Browser-Sitzungen (nur im Speicher)."""

    def __init__(self, minutes: int = DEFAULT_SESSION_MINUTES, log=None) -> None:
        self.minutes = normalize_session_minutes(minutes, log=log)
        self.timeout = self.minutes * 60
        self._items: dict[str, Session] = {}
        self._lock = threading.Lock()

    def set_minutes(self, minutes: int, log=None) -> int:
        """Aendert die Sitzungsdauer sofort fuer alle bestehenden Sitzungen."""
        new_minutes = normalize_session_minutes(minutes, log=log)
        with self._lock:
            self.minutes = new_minutes
            self.timeout = new_minutes * 60
        return new_minutes

    def create(self, ip: str) -> Session:
        sess = Session(sid=secrets.token_urlsafe(32), csrf=secrets.token_urlsafe(24), ip=ip)
        with self._lock:
            self._items[sess.sid] = sess
        return sess

    def get(self, sid: str, touch: bool = True) -> Optional[Session]:
        if not sid:
            return None
        now = time.time()
        with self._lock:
            sess = self._items.get(sid)
            if sess is None:
                return None
            if now - sess.last > self.timeout:
                del self._items[sid]
                return None
            if touch:
                sess.last = now
            return sess

    def drop(self, sid: str) -> None:
        with self._lock:
            self._items.pop(sid, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def active(self) -> list[Session]:
        now = time.time()
        with self._lock:
            for sid in [s for s, v in self._items.items() if now - v.last > self.timeout]:
                del self._items[sid]
            return list(self._items.values())

    def export_items(self) -> list[dict]:
        """Aktive Sitzungen fuer die Uebergabe ueber einen Neustart."""
        now = time.time()
        with self._lock:
            out = []
            for s in self._items.values():
                if now - s.last <= self.timeout:
                    out.append({
                        "sid": s.sid,
                        "csrf": s.csrf,
                        "ip": s.ip,
                        "created": s.created,
                        "last": s.last,
                    })
            return out

    def import_items(self, items: list, max_age_s: float = 900) -> int:
        """Gueltige, nicht abgelaufene Sitzungen aus einem Export uebernehmen."""
        if not isinstance(items, list):
            return 0
        now = time.time()
        count = 0
        with self._lock:
            for entry in items:
                if not isinstance(entry, dict):
                    continue
                sid = entry.get("sid")
                csrf = entry.get("csrf")
                ip = entry.get("ip")
                created = entry.get("created")
                last = entry.get("last")
                if not (isinstance(sid, str) and sid and isinstance(csrf, str) and csrf
                        and isinstance(ip, str) and ip):
                    continue
                if (isinstance(created, bool) or not isinstance(created, (int, float))
                        or isinstance(last, bool) or not isinstance(last, (int, float))):
                    continue
                age = now - float(last)
                if age > max_age_s or age > self.timeout:
                    continue
                self._items[sid] = Session(
                    sid=sid, csrf=csrf, ip=ip,
                    created=float(created), last=float(last),
                )
                count += 1
        return count


class LoginThrottle:
    """Fehlversuche je IP zaehlen und sperren."""

    def __init__(self, max_fails: int = MAX_FAILS, lock_seconds: int = LOCK_SECONDS) -> None:
        self.max_fails = max_fails
        self.lock_seconds = lock_seconds
        self._fails: dict[str, tuple] = {}     # ip -> (anzahl, ablauf, gesperrt)
        self._inflight: set[str] = set()
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        for ip, (_, expires, _) in list(self._fails.items()):
            if expires <= now:
                del self._fails[ip]

    def locked_for(self, ip: str) -> int:
        """Restsekunden der Sperre (0 = frei)."""
        with self._lock:
            now = time.time()
            self._expire(now)
            _, expires, locked = self._fails.get(ip, (0, now, False))
            return math.ceil(expires - now) if locked else 0

    def begin(self, ip: str) -> int:
        with self._lock:
            now = time.time()
            self._expire(now)
            _, expires, locked = self._fails.get(ip, (0, now, False))
            if locked:
                return math.ceil(expires - now)
            if ip in self._inflight or (ip not in self._fails and
                    len(self._fails) + len(self._inflight) >= 4096):
                return 1
            self._inflight.add(ip)
            return 0

    def end(self, ip: str) -> None:
        with self._lock:
            self._inflight.discard(ip)

    def failed(self, ip: str) -> int:
        """Fehlversuch merken; liefert die Sperrzeit (0 = noch nicht gesperrt)."""
        with self._lock:
            now = time.time()
            self._expire(now)
            count, _, _ = self._fails.get(ip, (0, now, False))
            locked = count + 1 >= self.max_fails
            self._fails[ip] = (count + 1, now + self.lock_seconds, locked)
            return self.lock_seconds if locked else 0

    def success(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)
