"""Minimales IPv4/TCP/UDP/ICMP fuer Fake-Traffic und Monitoranzeige.

Es wird kein vollstaendiger TCP/IP-Stack implementiert.  Die Funktionen
erzeugen syntaktisch korrekte Pakete (inkl. Pruefsummen), damit der Monitor
echte, in AX.25 eingebettete IP-Pakete zeigen kann.
"""

from __future__ import annotations

import ipaddress
import struct
from typing import Optional

PROTO_ICMP = 1
PROTO_TCP = 6
PROTO_UDP = 17

_TCP_FLAG_NAMES = [
    (0x01, "FIN"), (0x02, "SYN"), (0x04, "RST"), (0x08, "PSH"),
    (0x10, "ACK"), (0x20, "URG"), (0x40, "ECE"), (0x80, "CWR"),
]


def checksum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\x00"
    total = 0
    for i in range(0, len(data), 2):
        total += (data[i] << 8) + data[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def _ip_bytes(addr: str) -> bytes:
    return ipaddress.IPv4Address(addr).packed


def _ip_header(src: str, dst: str, proto: int, payload_len: int,
               ident: int = 1, ttl: int = 64) -> bytes:
    total = 20 + payload_len
    header = struct.pack(
        "!BBHHHBBH4s4s",
        0x45, 0, total, ident & 0xFFFF, 0x4000, ttl, proto, 0,
        _ip_bytes(src), _ip_bytes(dst),
    )
    csum = checksum(header)
    header = header[:10] + struct.pack("!H", csum) + header[12:]
    return header


def _pseudo(src: str, dst: str, proto: int, length: int) -> bytes:
    return _ip_bytes(src) + _ip_bytes(dst) + struct.pack("!BBH", 0, proto, length)


def build_tcp(src: str, dst: str, sport: int, dport: int, flags: int = 0x02,
              payload: bytes = b"", seq: int = 1, ack: int = 0,
              ident: int = 1, ttl: int = 64) -> bytes:
    tcp = struct.pack("!HHIIBBHHH", sport, dport, seq, ack, 5 << 4,
                      flags, 8192, 0, 0) + payload
    csum = checksum(_pseudo(src, dst, PROTO_TCP, len(tcp)) + tcp)
    tcp = tcp[:16] + struct.pack("!H", csum) + tcp[18:]
    return _ip_header(src, dst, PROTO_TCP, len(tcp), ident, ttl) + tcp


def build_udp(src: str, dst: str, sport: int, dport: int,
              payload: bytes = b"", ident: int = 1, ttl: int = 64) -> bytes:
    udp = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload
    csum = checksum(_pseudo(src, dst, PROTO_UDP, len(udp)) + udp)
    if csum == 0:
        csum = 0xFFFF
    udp = udp[:6] + struct.pack("!H", csum) + udp[8:]
    return _ip_header(src, dst, PROTO_UDP, len(udp), ident, ttl) + udp


def build_icmp(src: str, dst: str, icmp_type: int = 8, code: int = 0,
               ident: int = 1, seq: int = 1, payload: bytes = b"gnos-ng fake",
               ip_id: int = 1, ttl: int = 64) -> bytes:
    body = struct.pack("!BBHHH", icmp_type, code, 0, ident, seq) + payload
    csum = checksum(body)
    body = body[:2] + struct.pack("!H", csum) + body[4:]
    return _ip_header(src, dst, PROTO_ICMP, len(body), ip_id, ttl) + body


def tcp_flags_string(flags: int) -> str:
    return ",".join(name for bit, name in _TCP_FLAG_NAMES if flags & bit) or "-"


def parse(packet: bytes) -> Optional[dict]:
    if len(packet) < 20:
        return None
    version = packet[0] >> 4
    ihl = (packet[0] & 0x0F) * 4
    if version != 4 or ihl < 20 or len(packet) < ihl:
        return None
    total_len = struct.unpack("!H", packet[2:4])[0]
    if total_len < ihl or len(packet) < total_len:
        return None
    proto = packet[9]
    src = str(ipaddress.IPv4Address(packet[12:16]))
    dst = str(ipaddress.IPv4Address(packet[16:20]))
    payload = packet[ihl:total_len]
    info: dict = {
        "version": 4, "ihl": ihl, "total_len": total_len,
        "proto": proto, "src": src, "dst": dst, "ttl": packet[8],
        "id": struct.unpack("!H", packet[4:6])[0],
        "payload": payload, "payload_len": len(payload),
    }
    if proto == PROTO_TCP:
        if len(payload) < 20:
            return None
        sport, dport, seq, ack, off_flags, flags = struct.unpack(
            "!HHIIBB", payload[:14]
        )
        info.update({
            "sport": sport, "dport": dport, "seq": seq, "ack": ack,
            "flags": flags, "offset": (off_flags >> 4) * 4,
            "payload_len": max(0, len(payload) - (off_flags >> 4) * 4),
        })
    elif proto == PROTO_UDP:
        if len(payload) < 8:
            return None
        sport, dport, ulen = struct.unpack("!HHH", payload[:6])
        info.update({"sport": sport, "dport": dport,
                     "payload_len": max(0, ulen - 8)})
    elif proto == PROTO_ICMP:
        if len(payload) < 8:
            return None
        info.update({
            "icmp_type": payload[0], "icmp_code": payload[1],
            "payload_len": max(0, len(payload) - 8),
        })
    return info


def summarize(packet: bytes) -> str:
    info = parse(packet)
    if not info:
        return ""
    proto = info["proto"]
    base = f"{info['src']} > {info['dst']} "
    if proto == PROTO_TCP:
        flags = tcp_flags_string(info["flags"])
        return (f"{base}TCP {info['sport']}>{info['dport']} "
                f"[{flags}] len={info['payload_len']}")
    if proto == PROTO_UDP:
        return (f"{base}UDP {info['sport']}>{info['dport']} "
                f"len={info['payload_len']}")
    if proto == PROTO_ICMP:
        names = {0: "echo-reply", 3: "unreachable", 8: "echo-request",
                 11: "time-exceeded"}
        kind = names.get(info["icmp_type"], f"type {info['icmp_type']}")
        return f"{base}ICMP {kind} len={info['payload_len']}"
    return f"{base}IP proto {proto} len={info['payload_len']}"
