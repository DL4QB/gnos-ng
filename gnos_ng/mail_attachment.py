"""Ein kleiner Dateianhang im bestehenden, weiterleitbaren Mailtext.

Base85 haelt 20 kB Binaerdaten unter dem bisherigen 64-KiB-Limit.
Alte Stationen koennen den Text unveraendert speichern und weiterleiten.
Eingehende Anhaenge frueherer Staende (bis 50 kB) werden weiter gelesen.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import textwrap

MAX_ATTACHMENT = 20_000
MAX_ATTACHMENT_LEGACY = 50_000
MARKER = "\n\nGNOS-ATTACHMENT/1 "
END = "\nGNOS-ATTACHMENT-END"


def filename(value: str) -> str:
    name = str(value).replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if ord(c) >= 32 and ord(c) != 127).strip()
    if not name or name in (".", "..") or len(name.encode("utf-8")) > 240:
        raise ValueError("Invalid attachment filename.")
    return name


def pack(body: str, upload: dict) -> str:
    if not isinstance(upload, dict) or not isinstance(upload.get("data"), str):
        raise ValueError("Invalid attachment.")
    encoded = upload["data"]
    if len(encoded) > ((MAX_ATTACHMENT + 2) // 3) * 4:
        raise ValueError("Attachment exceeds 20 kB (20,000 bytes).")
    try:
        data = base64.b64decode(encoded, validate=True)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Invalid attachment data.") from exc
    if len(data) > MAX_ATTACHMENT:
        raise ValueError("Attachment exceeds 20 kB (20,000 bytes).")
    meta = {"name": filename(upload.get("name", "")), "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}
    payload = "\n".join(textwrap.wrap(base64.b85encode(data).decode("ascii"), 100,
                                      break_on_hyphens=False))
    return body + MARKER + json.dumps(meta, ensure_ascii=True) + "\n" + payload + END


def unpack(body: str) -> tuple:
    """Fehlerhafte/fremde Anhangdaten bleiben sichtbar als Originaltext."""
    text, sep, tail = body.rpartition(MARKER)
    if not sep or not tail.rstrip("\r\n").endswith(END):
        return body, None
    try:
        header, payload = tail.rstrip("\r\n")[:-len(END)].split("\n", 1)
        if len(header) > 1600 or len(payload) > 65_000:
            return body, None
        meta = json.loads(header)
        name = filename(meta["name"])
        encoded = payload.replace("\r", "").replace("\n", "")
        if not re.fullmatch(r"[!-~]*", encoded):
            return body, None
        data = base64.b85decode(encoded)
        if len(data) > MAX_ATTACHMENT_LEGACY or len(data) != meta["size"] \
                or hashlib.sha256(data).hexdigest() != meta["sha256"]:
            return body, None
        return text, {"name": name, "size": len(data), "data": data}
    except (ValueError, KeyError, TypeError, AttributeError, UnicodeError):
        return body, None
