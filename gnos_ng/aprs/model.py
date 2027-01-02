"""Datenmodell fuer geparste APRS-Pakete."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AprsPacket:
    """Repraesentiert ein empfangenes oder gesendetes APRS-Paket."""

    raw: str = ""
    transport: str = ""          # "is", "kiss", "is-tx"
    rx_ts: float = 0.0
    src: str = ""
    dst: str = ""
    path: list[str] = field(default_factory=list)
    payload: str = ""
    kind: str = "other"          # position | status | message | other
    lat: float | None = None
    lon: float | None = None
    ambiguity: int = 0           # 0 = genau, >0 = unscharf
    symbol_table: str = ""
    symbol_code: str = ""
    comment: str = ""
    msg_to: str = ""
    msg_text: str = ""
    msg_id: str = ""
    parse_status: str = "ok"
