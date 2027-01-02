"""TNC2- und APRS-Payload-Parser (Stufe 1)."""

from __future__ import annotations

import re

_MSG_ID_RE = re.compile(r"^(.*)\{([A-Za-z0-9]{1,5})$")


def _is_valid_tnc2_token(token: str) -> bool:
    if not token:
        return False
    for ch in token:
        if ch.isspace() or ord(ch) < 33 or ord(ch) == 127:
            return False
    return True


def _validate_timestamp(ts: str) -> bool:
    if len(ts) != 7:
        return False
    digits = ts[:6]
    suffix = ts[6]
    if not digits.isdigit():
        return False
    if suffix in ("z", "/"):
        day = int(digits[0:2])
        hour = int(digits[2:4])
        minute = int(digits[4:6])
        return 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59
    if suffix == "h":
        hour = int(digits[0:2])
        minute = int(digits[2:4])
        sec = int(digits[4:6])
        return 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= sec <= 59
    return False


def _parse_coord_part(deg_str: str, min_str: str, hun_str: str, hemi: str, is_lat: bool):
    """Parst Breiten- oder Laengengrad inkl. Position-Ambiguity."""
    if not deg_str.isdigit():
        return None
    deg = int(deg_str)
    max_deg = 90 if is_lat else 180
    if not (0 <= deg <= max_deg):
        return None

    mh = min_str + hun_str
    if len(mh) != 4:
        return None

    spaces = 0
    seen_space = False
    norm_digits: list[str] = []
    for ch in mh:
        if ch == " ":
            seen_space = True
            spaces += 1
            norm_digits.append("0")
        elif ch.isdigit() and not seen_space:
            norm_digits.append(ch)
        else:
            return None

    norm_str = "".join(norm_digits)
    minutes = int(norm_str[:2]) + int(norm_str[2:]) / 100.0
    if minutes >= 60.0:
        return None

    val = deg + minutes / 60.0
    if val > float(max_deg):
        return None

    if is_lat:
        if hemi == "S":
            val = -val
        elif hemi != "N":
            return None
    else:
        if hemi == "W":
            val = -val
        elif hemi != "E":
            return None

    return val, spaces


def _parse_uncompressed_position(payload: str) -> dict | None:
    prefix = payload[0]
    if prefix in ("!", "="):
        offset = 1
    elif prefix in ("/", "@"):
        if len(payload) < 8 or not _validate_timestamp(payload[1:8]):
            return None
        offset = 8
    else:
        return None

    pos_str = payload[offset:]
    if len(pos_str) < 19:
        return None

    # Format: DDMM.hhN + sym_table + DDDMM.hhW + sym_code + comment
    if pos_str[4] != "." or pos_str[14] != ".":
        return None

    lat_res = _parse_coord_part(
        pos_str[0:2], pos_str[2:4], pos_str[5:7], pos_str[7], is_lat=True
    )
    if lat_res is None:
        return None
    lon_res = _parse_coord_part(
        pos_str[9:12], pos_str[12:14], pos_str[15:17], pos_str[17], is_lat=False
    )
    if lon_res is None:
        return None

    symbol_table = pos_str[8]
    symbol_code = pos_str[18]
    if not symbol_table.isprintable() or not symbol_code.isprintable():
        return None

    lat, lat_amb = lat_res
    lon, lon_amb = lon_res
    ambiguity = max(lat_amb, lon_amb)
    comment = pos_str[19:]
    return {
        "lat": round(lat, 6),
        "lon": round(lon, 6),
        "ambiguity": ambiguity,
        "symbol_table": symbol_table,
        "symbol_code": symbol_code,
        "comment": comment,
    }


def parse_line(raw: str) -> dict:
    """Parst eine TNC2-Zeile (ohne CR/LF) in ein strukturiertes Dict."""
    if not isinstance(raw, str):
        return {"ok": False, "raw": "", "error": "invalid line type"}

    if ":" not in raw:
        return {"ok": False, "raw": raw, "error": "missing ':' separator"}

    header, payload = raw.split(":", 1)
    if ">" not in header:
        return {"ok": False, "raw": raw, "error": "missing '>' separator"}

    src_raw, rest_header = header.split(">", 1)
    src = src_raw.strip().upper()
    if not _is_valid_tnc2_token(src):
        return {"ok": False, "raw": raw, "error": "invalid source callsign"}

    header_parts = rest_header.split(",")
    dst = header_parts[0].strip().upper()
    if not _is_valid_tnc2_token(dst):
        return {"ok": False, "raw": raw, "error": "invalid destination"}

    path: list[str] = []
    for elem in header_parts[1:]:
        cleaned = elem.strip().upper()
        if not _is_valid_tnc2_token(cleaned):
            return {"ok": False, "raw": raw, "error": "invalid path element"}
        path.append(cleaned)

    result = {
        "ok": True,
        "raw": raw,
        "src": src,
        "dst": dst,
        "path": path,
        "payload": payload,
        "kind": "other",
        "lat": None,
        "lon": None,
        "ambiguity": 0,
        "symbol_table": "",
        "symbol_code": "",
        "comment": "",
        "msg_to": "",
        "msg_text": "",
        "msg_id": "",
        "parse_status": "ok",
    }

    if not payload:
        return result

    first = payload[0]
    if first in ("!", "=", "/", "@"):
        pos = _parse_uncompressed_position(payload)
        if pos is not None:
            result["kind"] = "position"
            result.update(pos)
        else:
            result["parse_status"] = "bad_position"
        return result

    if first == ">":
        result["kind"] = "status"
        result["comment"] = payload[1:]
        return result

    if first == ":":
        if len(payload) >= 11 and payload[10] == ":":
            msg_to = payload[1:10].strip()
            if msg_to:
                body = payload[11:]
                msg_id = ""
                m = _MSG_ID_RE.match(body)
                if m:
                    body = m.group(1)
                    msg_id = m.group(2)
                result["kind"] = "message"
                result["msg_to"] = msg_to
                result["msg_text"] = body
                result["msg_id"] = msg_id
                return result
        result["parse_status"] = "bad_message"
        return result

    return result
