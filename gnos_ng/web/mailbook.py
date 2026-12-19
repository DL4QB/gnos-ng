"""Lokale Kontakte und Mailverteiler fuer die Weboberflaeche."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path

_LOCK = threading.RLock()
_CALL_RE = re.compile(r"^[A-Z0-9]{2,7}(?:-[0-9]{1,2})?$")


def _clean(value, limit: int) -> str:
    text = "".join(c for c in str(value or "") if ord(c) >= 32 and ord(c) != 127)
    return text.strip()[:limit]


def _calls(value) -> list[str]:
    if not isinstance(value, list):
        return []
    calls = []
    for raw in value[:100]:
        call = _clean(raw, 16).upper()
        if _CALL_RE.fullmatch(call) and call not in calls:
            calls.append(call)
    return calls


class MailBook:
    """JSON-Speicher fuer benannte Kontakte und Verteiler."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def get(self) -> dict:
        with _LOCK:
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
            contacts = data.get("contacts", []) if isinstance(data, dict) else []
            lists = data.get("lists", []) if isinstance(data, dict) else []
            return {"contacts": self._contacts(contacts), "lists": self._lists(lists)}

    @staticmethod
    def _contacts(raw) -> list[dict]:
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw[:200]:
            if not isinstance(item, dict):
                continue
            name, call = _clean(item.get("name"), 60), _clean(item.get("call"), 16).upper()
            if name and _CALL_RE.fullmatch(call):
                out.append({"name": name, "call": call})
        return out

    @staticmethod
    def _lists(raw) -> list[dict]:
        if not isinstance(raw, list):
            return []
        out = []
        for item in raw[:100]:
            if not isinstance(item, dict):
                continue
            name = _clean(item.get("name"), 60)
            calls = _calls(item.get("calls"))
            if name and calls:
                out.append({"name": name, "calls": calls})
        return out

    def save(self, contacts, lists) -> dict:
        clean = {"contacts": self._contacts(contacts), "lists": self._lists(lists)}
        if len(clean["contacts"]) > 200 or len(clean["lists"]) > 100:
            raise ValueError("Too many contacts or distribution lists.")
        with _LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        return clean
