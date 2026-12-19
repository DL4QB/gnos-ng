"""Zugangsdatei bbs_users.ini fuer den BBS-Telnet-Port 4719.

Verwaltet Rufzeichen, Passwort-Hashes (PBKDF2-SHA256 wie web.auth) und
Rollen (``user`` oder ``forward``).  Ohne gueltige Datei ist keine Anmeldung
ueber Port 4719 moeglich.
"""

from __future__ import annotations

import configparser
import getpass
import os
import re
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..web.auth import hash_password, password_problem, valid_hash, verify_password
from .store import base_call

ROLES = ("user", "forward")
_CALL_RE = re.compile(r"^(?=.*[A-Z])(?=.*\d)[A-Z0-9]{3,7}(?:-(?:[0-9]|1[0-5]))?$")
_BBS_ADDR_CHARS_RE = re.compile(r"^[A-Z0-9.#-]+$")


def normalize_call(call: str) -> str:
    return (call or "").strip().upper()


def valid_call(call: str) -> bool:
    return bool(_CALL_RE.match(normalize_call(call)))


def valid_bbs_address(bbs: str) -> bool:
    """Prueft eine Home-BBS-Adresse (Rufzeichen vor erstem Punkt, max. 64 Zeichen)."""
    val = normalize_call(bbs)
    if not val or len(val) > 64 or not _BBS_ADDR_CHARS_RE.match(val):
        return False
    first = val.split(".", 1)[0]
    return valid_call(first)


def _chmod_600(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


@dataclass
class BbsUser:
    call: str
    password_hash: str
    role: str = "user"


class BbsUsers:
    """Liest, prueft und pflegt ``bbs_users.ini`` (Rechte 600)."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._users: dict[str, BbsUser] = {}
        self._mtime: Optional[float] = None
        self.exists = False
        self.error = ""
        self.reload()

    def reload(self) -> bool:
        with self._lock:
            self._users = {}
            self.error = ""
            if not self.path.exists():
                self.exists = False
                self._mtime = None
                return False
            self.exists = True
            try:
                self._mtime = self.path.stat().st_mtime
                cp = configparser.ConfigParser(interpolation=None)
                cp.optionxform = str.lower
                with self.path.open("r", encoding="utf-8-sig") as fh:
                    cp.read_file(fh)
            except Exception as exc:
                self.error = str(exc)
                return False
            for sec in cp.sections():
                call = normalize_call(sec)
                if not valid_call(call):
                    continue
                phash = (cp.get(sec, "password_hash", fallback="") or "").strip()
                role = (cp.get(sec, "role", fallback="user") or "user").strip().lower()
                if role not in ROLES or not valid_hash(phash):
                    continue
                self._users[call] = BbsUser(call=call, password_hash=phash, role=role)
            return True

    def _maybe_reload(self) -> None:
        with self._lock:
            try:
                mtime = self.path.stat().st_mtime if self.path.exists() else None
            except OSError:
                mtime = None
            if mtime != self._mtime:
                self.reload()

    def count(self) -> int:
        self._maybe_reload()
        with self._lock:
            return len(self._users)

    def list_users(self) -> list[BbsUser]:
        self._maybe_reload()
        with self._lock:
            return sorted(self._users.values(), key=lambda u: u.call)

    def authenticate(self, call: str, password: str) -> Optional[BbsUser]:
        """Prueft Rufzeichen und Passwort.

        ``role = forward`` verlangt die genaue SSID; ``role = user`` erlaubt
        das Grundrufzeichen mit jeder SSID.
        """
        self._maybe_reload()
        norm = normalize_call(call)
        if not valid_call(norm) or not password:
            return None
        with self._lock:
            exact = self._users.get(norm)
            if exact is not None:
                if verify_password(password, exact.password_hash):
                    return exact
                return None
            base = base_call(norm)
            for entry in self._users.values():
                if entry.role == "user" and base_call(entry.call) == base:
                    if verify_password(password, entry.password_hash):
                        return entry
            return None

    def _save_locked(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            "# Zugangsdaten fuer den BBS-Telnet-Port 4719 (Rechte 600)",
            "# Nicht von Hand bearbeiten, sondern mit 'bbsuser' pflegen.",
            "",
        ]
        for u in sorted(self._users.values(), key=lambda item: item.call):
            lines.append(f"[{u.call}]")
            lines.append(f"password_hash = {u.password_hash}")
            lines.append(f"role = {u.role}")
            lines.append("")
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text("\n".join(lines), encoding="utf-8")
        _chmod_600(tmp)
        tmp.replace(self.path)
        _chmod_600(self.path)
        self.exists = True
        self.error = ""
        try:
            self._mtime = self.path.stat().st_mtime
        except OSError:
            self._mtime = None

    def add_user(self, call: str, password: str, role: str = "user") -> tuple[bool, str]:
        norm = normalize_call(call)
        role = (role or "user").strip().lower()
        if not valid_call(norm):
            return False, f"invalid callsign: {call}"
        if role not in ROLES:
            return False, f"invalid role {role!r} (expected user or forward)"
        prob = password_problem(password)
        if prob:
            return False, f"invalid password: {prob}"
        with self._lock:
            self._maybe_reload()
            if norm in self._users:
                return False, f"user {norm} already exists"
            self._users[norm] = BbsUser(
                call=norm,
                password_hash=hash_password(password),
                role=role,
            )
            self._save_locked()
        return True, f"added {norm} ({role})"

    def set_password(self, call: str, password: str) -> tuple[bool, str]:
        norm = normalize_call(call)
        prob = password_problem(password)
        if prob:
            return False, f"invalid password: {prob}"
        with self._lock:
            self._maybe_reload()
            user = self._users.get(norm)
            if user is None:
                return False, f"user {norm} not found"
            user.password_hash = hash_password(password)
            self._save_locked()
        return True, f"password updated for {norm}"

    def delete_user(self, call: str) -> tuple[bool, str]:
        norm = normalize_call(call)
        with self._lock:
            self._maybe_reload()
            if norm not in self._users:
                return False, f"user {norm} not found"
            del self._users[norm]
            self._save_locked()
        return True, f"deleted {norm}"


def _read_password_stdin() -> str:
    if sys.stdin.isatty():
        pw1 = getpass.getpass("Password: ")
        pw2 = getpass.getpass("Repeat password: ")
        if pw1 != pw2:
            raise ValueError("passwords do not match")
        return pw1
    line = sys.stdin.readline()
    return line.rstrip("\r\n")


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python3 -m gnos_ng.mailbox_box.users [--file PATH] <add|passwd|del|list> ...", file=sys.stderr)
        return 2
    path = Path("bbs_users.ini")
    if len(args) >= 2 and args[0] == "--file":
        path = Path(args[1])
        args = args[2:]
    if not args:
        print("missing command", file=sys.stderr)
        return 2
    cmd = args[0].lower()
    store = BbsUsers(path)
    if cmd == "list":
        users = store.list_users()
        if not users:
            print("no users")
            return 0
        for u in users:
            print(f"{u.call}\t{u.role}")
        return 0
    if len(args) < 2:
        print(f"usage: {cmd} <CALL>", file=sys.stderr)
        return 2
    call = args[1]
    if cmd == "del":
        ok, msg = store.delete_user(call)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if cmd == "add":
        role = args[2] if len(args) >= 3 else "user"
        try:
            pw = _read_password_stdin()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        ok, msg = store.add_user(call, pw, role=role)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if cmd == "passwd":
        try:
            pw = _read_password_stdin()
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        ok, msg = store.set_password(call, pw)
        print(msg, file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    print(f"unknown command: {cmd}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
