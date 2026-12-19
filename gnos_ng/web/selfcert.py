"""Selbstsigniertes X.509-v3-Zertifikat (RSA 2048) in reinem Python.

Nur Standardbibliothek (kein openssl-Aufruf), damit auch das portable
Windows-Paket beim ersten Start ein Zertifikat fuer HTTPS erzeugen kann.
"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import math
import os
from pathlib import Path
import secrets
import socket
import ssl
import sys
import time
from typing import Iterable, Optional

CERT_FILENAME = "web-cert.pem"
KEY_FILENAME = "web-key.pem"
CA_FILENAME = "web-ca.pem"
VALIDITY_DAYS = 3650
RENEW_BEFORE_DAYS = 30
RSA_BITS = 2048
RSA_E = 65537

# SHA-256 DigestInfo-Vorspann fuer PKCS#1 v1.5 (RFC 8017)
_SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")

# Kleine Primzahlen fuer schnellen Vortest vor Miller-Rabin
_SMALL_PRIMES = (
    3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41, 43, 47, 53, 59, 61, 67, 71,
    73, 79, 83, 89, 97, 101, 103, 107, 109, 113, 127, 131, 137, 139, 149, 151,
    157, 163, 167, 173, 179, 181, 191, 193, 197, 199, 211, 223, 227, 229, 233,
    239, 241, 251, 257, 263, 269, 271, 277, 281, 283, 293, 307, 311, 313, 317,
    331, 337, 347, 349, 353, 359, 367, 373, 379, 383, 389, 397, 401, 409, 419,
    421, 431, 433, 439, 443, 449, 457, 461, 463, 467, 479, 487, 491, 499, 503,
    509, 521, 523, 541, 547, 557, 563, 569, 571, 577, 587, 593, 599, 601, 607,
    613, 617, 619, 631, 641, 643, 647, 653, 659, 661, 673, 677, 683, 691, 701,
    709, 719, 727, 733, 739, 743, 751, 757, 761, 769, 773, 787, 797, 809, 811,
    821, 823, 827, 829, 839, 853, 857, 859, 863, 877, 881, 883, 887, 907, 911,
    919, 929, 937, 941, 947, 953, 967, 971, 977, 983, 991, 997,
)


def _is_probable_prime(n: int, rounds: int = 40) -> bool:
    if n < 2:
        return False
    for p in _SMALL_PRIMES:
        if n == p:
            return True
        if n % p == 0:
            return False
    # n - 1 = d * 2^s
    d = n - 1
    s = 0
    while (d & 1) == 0:
        d >>= 1
        s += 1
    for _ in range(rounds):
        a = 2 + secrets.randbelow(n - 3)
        x = pow(a, d, n)
        if x == 1 or x == n - 1:
            continue
        for _ in range(s - 1):
            x = (x * x) % n
            if x == n - 1:
                break
        else:
            return False
    return True


def _random_prime(bits: int) -> int:
    """Zufaellige Primzahl mit gesetzten beiden hoechsten Bits (Produkt = 2*bits)."""
    high = (1 << (bits - 1)) | (1 << (bits - 2)) | 1
    while True:
        cand = secrets.randbits(bits) | high
        if (cand - 1) % RSA_E != 0 and _is_probable_prime(cand):
            return cand


def generate_rsa_key(bits: int = RSA_BITS) -> dict[str, int]:
    """Erzeugt ein RSA-Schluesselpaar (Standard: 2048 Bit, e=65537)."""
    half = bits // 2
    while True:
        p = _random_prime(half)
        q = _random_prime(half)
        if p == q or abs(p - q) < (1 << (half - 100)):
            continue
        if p < q:
            p, q = q, p
        n = p * q
        if n.bit_length() != bits:
            continue
        phi = (p - 1) * (q - 1)
        if math.gcd(RSA_E, phi) != 1:
            continue
        d = pow(RSA_E, -1, phi)
        return {
            "n": n,
            "e": RSA_E,
            "d": d,
            "p": p,
            "q": q,
            "dp": d % (p - 1),
            "dq": d % (q - 1),
            "qinv": pow(q, -1, p),
        }


# -- ASN.1 DER-Kodierung ---------------------------------------------------
def _der_len(length: int) -> bytes:
    if length < 128:
        return bytes([length])
    raw = length.to_bytes((length.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _der_tlv(tag: int, content: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(content)) + content


def _der_int(value: int) -> bytes:
    if value == 0:
        raw = b"\x00"
    else:
        raw = value.to_bytes((value.bit_length() + 7) // 8, "big")
        if raw[0] & 0x80:
            raw = b"\x00" + raw
    return _der_tlv(0x02, raw)


def _der_seq(items: Iterable[bytes]) -> bytes:
    return _der_tlv(0x30, b"".join(items))


def _der_set(items: Iterable[bytes]) -> bytes:
    return _der_tlv(0x31, b"".join(items))


def _der_bit_string(data: bytes, unused_bits: int = 0) -> bytes:
    return _der_tlv(0x03, bytes([unused_bits]) + data)


def _der_octet_string(data: bytes) -> bytes:
    return _der_tlv(0x04, data)


def _der_null() -> bytes:
    return b"\x05\x00"


def _der_bool(value: bool) -> bytes:
    return b"\x01\x01\xff" if value else b"\x01\x01\x00"


def _der_oid(oid: str) -> bytes:
    parts = [int(x) for x in oid.split(".")]
    out = bytearray([40 * parts[0] + parts[1]])
    for part in parts[2:]:
        if part == 0:
            out.append(0)
            continue
        buf = []
        while part:
            buf.append(part & 0x7F)
            part >>= 7
        for i in range(len(buf) - 1, 0, -1):
            out.append(buf[i] | 0x80)
        out.append(buf[0])
    return _der_tlv(0x06, bytes(out))


def _der_utf8(text: str) -> bytes:
    return _der_tlv(0x0C, text.encode("utf-8"))


def _der_time(dt: datetime) -> bytes:
    utc = dt.astimezone(timezone.utc)
    if utc.year <= 2049:
        return _der_tlv(0x17, utc.strftime("%y%m%d%H%M%SZ").encode("ascii"))
    return _der_tlv(0x18, utc.strftime("%Y%m%d%H%M%SZ").encode("ascii"))


def _der_explicit(tag_num: int, inner: bytes) -> bytes:
    return _der_tlv(0xA0 | tag_num, inner)


def _pem(label: str, der: bytes) -> str:
    b64 = base64.b64encode(der).decode("ascii")
    lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
    return f"-----BEGIN {label}-----\n" + "\n".join(lines) + f"\n-----END {label}-----\n"


def encode_pkcs1_private_key_pem(key: dict[str, int]) -> str:
    """Kodiert den privaten RSA-Schluessel als PKCS#1 PEM (RSA PRIVATE KEY)."""
    der = _der_seq([
        _der_int(0),
        _der_int(key["n"]),
        _der_int(key["e"]),
        _der_int(key["d"]),
        _der_int(key["p"]),
        _der_int(key["q"]),
        _der_int(key["dp"]),
        _der_int(key["dq"]),
        _der_int(key["qinv"]),
    ])
    return _pem("RSA PRIVATE KEY", der)


def _rsa_sign_sha256(key: dict[str, int], data: bytes) -> bytes:
    digest = hashlib.sha256(data).digest()
    t = _SHA256_DIGEST_INFO + digest
    k = (key["n"].bit_length() + 7) // 8
    ps_len = k - len(t) - 3
    if ps_len < 8:
        raise ValueError("RSA key too small for SHA-256 signature")
    em = b"\x00\x01" + (b"\xff" * ps_len) + b"\x00" + t
    sig_int = pow(int.from_bytes(em, "big"), key["d"], key["n"])
    return sig_int.to_bytes(k, "big")


def _lan_ipv4_addresses() -> list[str]:
    """Ermittelt eigene LAN-IPv4-Adressen (ohne Loopback)."""
    ips: list[str] = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # TEST-NET, nur Routenwahl
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


def _build_san_extension(dns_names: list[str], ip_addrs: list[str]) -> bytes:
    names: list[bytes] = []
    seen_dns: set[str] = set()
    for name in dns_names:
        clean = (name or "").strip()
        if not clean or clean.lower() in seen_dns:
            continue
        try:
            raw = clean.encode("ascii")
        except UnicodeEncodeError:
            continue
        seen_dns.add(clean.lower())
        names.append(_der_tlv(0x82, raw))        # dNSName [2] IA5String
    seen_ip: set[bytes] = set()
    for ip in ip_addrs:
        try:
            packed = ipaddress.ip_address(ip).packed
        except ValueError:
            continue
        if packed in seen_ip:
            continue
        seen_ip.add(packed)
        names.append(_der_tlv(0x87, packed))     # iPAddress [7] OCTET STRING
    return _der_seq([
        _der_oid("2.5.29.17"),
        _der_octet_string(_der_seq(names)),
    ])


def _random_serial() -> int:
    serial_bytes = bytearray(secrets.token_bytes(16))
    serial_bytes[0] &= 0x7F
    return int.from_bytes(serial_bytes, "big") or 1


def _spki(key: dict) -> bytes:
    rsa_pub = _der_seq([_der_int(key["n"]), _der_int(key["e"])])
    return _der_seq([
        _der_seq([_der_oid("1.2.840.113549.1.1.1"), _der_null()]),
        _der_bit_string(rsa_pub),
    ])


def _cn_name(cn: str) -> bytes:
    return _der_seq([_der_set([_der_seq([_der_oid("2.5.4.3"), _der_utf8(cn)])])])


def _build_cert_der(
    subject_cn: str,
    issuer_cn: str,
    subject_key: dict,
    issuer_key: dict,
    not_before: datetime,
    not_after: datetime,
    extensions: list[bytes],
) -> bytes:
    sig_alg = _der_seq([_der_oid("1.2.840.113549.1.1.11"), _der_null()])
    tbs = _der_seq([
        _der_explicit(0, _der_int(2)),           # v3
        _der_int(_random_serial()),
        sig_alg,
        _cn_name(issuer_cn),
        _der_seq([_der_time(not_before), _der_time(not_after)]),
        _cn_name(subject_cn),
        _spki(subject_key),
        _der_explicit(3, _der_seq(extensions)),
    ])
    sig = _rsa_sign_sha256(issuer_key, tbs)
    return _der_seq([tbs, sig_alg, _der_bit_string(sig)])


def create_local_ca_and_cert(
    hostname: Optional[str] = None,
    extra_ips: Iterable[str] = (),
    validity_days: int = VALIDITY_DAYS,
    now: Optional[datetime] = None,
) -> tuple[str, str, str]:
    """Erzeugt lokale CA + Serverzertifikat: (cert_chain_pem, key_pem, ca_pem)."""
    host = (hostname or socket.gethostname() or "gnos-ng").strip() or "gnos-ng"
    ca_cn = f"gnos-ng Local CA ({host})"

    ca_key = generate_rsa_key(RSA_BITS)
    srv_key = generate_rsa_key(RSA_BITS)
    key_pem = encode_pkcs1_private_key_pem(srv_key)

    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    not_before = ref - timedelta(days=1)
    not_after = ref + timedelta(days=validity_days)

    # CA: basicConstraints CA:TRUE (critical), keyUsage keyCertSign + cRLSign (0x06, 1 unused bit)
    ca_exts = [
        _der_seq([_der_oid("2.5.29.19"), _der_bool(True), _der_octet_string(_der_seq([_der_bool(True)]))]),
        _der_seq([_der_oid("2.5.29.15"), _der_bool(True), _der_octet_string(_der_bit_string(b"\x06", unused_bits=1))]),
    ]
    ca_der = _build_cert_der(ca_cn, ca_cn, ca_key, ca_key, not_before, not_after, ca_exts)
    ca_pem = _pem("CERTIFICATE", ca_der)

    dns_list = [host, "localhost"]
    ip_list = ["127.0.0.1", *_lan_ipv4_addresses(), *extra_ips]
    srv_exts = [
        _der_seq([_der_oid("2.5.29.19"), _der_bool(True), _der_octet_string(_der_seq([]))]),
        _der_seq([_der_oid("2.5.29.15"), _der_bool(True), _der_octet_string(_der_bit_string(b"\xa0", unused_bits=5))]),
        _der_seq([_der_oid("2.5.29.37"), _der_octet_string(_der_seq([_der_oid("1.3.6.1.5.5.7.3.1")]))]),
        _build_san_extension(dns_list, ip_list),
    ]
    srv_der = _build_cert_der(host, ca_cn, srv_key, ca_key, not_before, not_after, srv_exts)
    srv_pem = _pem("CERTIFICATE", srv_der)
    return srv_pem + ca_pem, key_pem, ca_pem


def create_self_signed_cert(
    hostname: Optional[str] = None,
    extra_ips: Iterable[str] = (),
    validity_days: int = VALIDITY_DAYS,
    now: Optional[datetime] = None,
) -> tuple[str, str]:
    """Erzeugt (cert_pem, key_pem) mit RSA 2048 und X.509 v3 (10 Jahre)."""
    cert_chain_pem, key_pem, _ = create_local_ca_and_cert(
        hostname=hostname, extra_ips=extra_ips, validity_days=validity_days, now=now,
    )
    return cert_chain_pem, key_pem


def _cert_valid_and_fresh(cert_path: Path, key_path: Path, min_days: int = RENEW_BEFORE_DAYS) -> bool:
    """Prueft, ob Zertifikat und Schluessel lesbar, passend und noch >= min_days gueltig sind."""
    if not cert_path.is_file() or not key_path.is_file():
        return False
    try:
        ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ctx.load_cert_chain(str(cert_path), str(key_path))
        info = ssl._ssl._test_decode_cert(str(cert_path))
        not_after = ssl.cert_time_to_seconds(info["notAfter"])
    except (OSError, ssl.SSLError, KeyError, ValueError):
        return False
    return (not_after - time.time()) >= min_days * 86400


def _write_secure(path: Path, content: str, mode: int) -> None:
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}")
    tmp.write_text(content, encoding="ascii")
    try:
        os.chmod(tmp, mode)
    except OSError:
        pass
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def ensure_self_signed(
    config_dir: Path,
    hostname: Optional[str] = None,
    log=None,
) -> tuple[Path, Path]:
    """Stellt web-cert.pem, web-key.pem und web-ca.pem im Konfigurationsordner bereit."""
    config_dir = Path(config_dir)
    cert_path = config_dir / CERT_FILENAME
    key_path = config_dir / KEY_FILENAME
    ca_path = config_dir / CA_FILENAME
    if ca_path.is_file() and _cert_valid_and_fresh(cert_path, key_path):
        return cert_path, key_path
    config_dir.mkdir(parents=True, exist_ok=True)
    cert_pem, key_pem, ca_pem = create_local_ca_and_cert(hostname=hostname)
    _write_secure(key_path, key_pem, 0o600)
    _write_secure(cert_path, cert_pem, 0o644)
    _write_secure(ca_path, ca_pem, 0o644)
    if log is not None:
        log.info("web: generated self-signed certificate %s", cert_path)
    return cert_path, key_path


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python3 -m gnos_ng.web.selfcert <config_dir>", file=sys.stderr)
        sys.exit(2)
    target = Path(sys.argv[1])
    ensure_self_signed(target)
    print(str(target / CA_FILENAME))
