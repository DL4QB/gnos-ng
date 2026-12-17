"""7PLUS (7+) binary-to-text encoder, parser, multi-part assembler, and BBS manager.

Implements the classic amateur packet-radio 7PLUS v2.1/v2.2 radix-216 format
(62 binary bytes -> 64 encoded characters + 3 chars line-number/CRC-14 +
2 chars CRC-15 = 69-byte code lines, with ``go_7+.`` header and ``stop_7+.``
footer) compatible with OpenBCM / FBB forwarding and ``BoxStore``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional

from .fbbfwd import decode_fwd_bytes

# ---------------------------------------------------------------------------
# 7PLUS v2.1 / v2.2 radix-216 character tables and CRC-16/14/15
# ---------------------------------------------------------------------------

def _build_code_table() -> bytes:
    """Build the 216-byte 7PLUS encoding table (from ``utils.c``)."""
    table = bytearray()
    table.extend(range(0x21, 0x2A))   # 9
    table.extend(range(0x2B, 0x7F))   # 84
    table.extend(range(0x80, 0x91))   # 17
    table.append(0x92)                # 1
    table.extend(range(0x94, 0xFD))   # 105
    assert len(table) == 216
    return bytes(table)


CODE_TABLE: bytes = _build_code_table()
DECODE_TABLE: dict[int, int] = {b: idx for idx, b in enumerate(CODE_TABLE)}

_BIT_REMAINDERS = (
    0x9188, 0x48C4, 0x2462, 0x1231,
    0x8108, 0x4084, 0x2042, 0x1021,
)


def _build_crc_table() -> tuple[int, ...]:
    """Build the 256-entry 7PLUS CRC lookup table (from ``utils.c``)."""
    table: list[int] = []
    for n in range(256):
        r = 0
        for m in range(8):
            if n & (0x80 >> m):
                r ^= _BIT_REMAINDERS[m]
        table.append(r)
    return tuple(table)


CRC_TABLE: tuple[int, ...] = _build_crc_table()

_IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"})

_GO_RE = re.compile(
    r"^\s*go_7\+\.\s+(\d+)\s+of\s+(\d+)\s+(\S+)\s+(\d+)\s+([0-9A-Fa-f]+)\s+([0-9A-Fa-f]+)\s+\(7PLUS\s+([^)]+)\)"
)
_STOP_RE = re.compile(
    r"^\s*stop_7\+\.\s+\(([^)]+)\)(?:\s+\[([0-9A-Fa-f]+)\])?"
)


def _crc_calc(crc: int, byte_val: int) -> int:
    """Update 16-bit 7PLUS CRC with one byte."""
    return CRC_TABLE[(crc >> 8) & 0xFF] ^ (((crc & 0xFF) << 8) | (byte_val & 0xFF))


def _calc_mcrc(line: bytes) -> Optional[int]:
    """Compute mini-CRC (mod 216) over header/footer up to ``\\xb0\\xb1\\xb2<ext>``."""
    idx = line.find(b"\xb0\xb1")
    if idx < 0 or idx + 4 >= len(line):
        return None
    j = idx + 4
    crc = 0
    for i in range(j):
        crc = _crc_calc(crc, line[i])
    return crc % 216


def _add_crc2(line67: bytearray) -> bytes:
    """Append 2-byte CRC-15 (``add_crc2`` in ``utils.c``) to a 67-byte buffer."""
    crc = 0
    for i in range(66, -1, -1):
        crc = _crc_calc(crc, line67[i])
    crc &= 0x7FFF
    return bytes(line67[:67]) + bytes((CODE_TABLE[crc % 216], CODE_TABLE[crc // 216]))


def _verify_crc2(line: bytes) -> bool:
    """Verify the 2-byte CRC-15 at indices 67..68 of a 69-byte line."""
    if len(line) < 69:
        return False
    d0 = DECODE_TABLE.get(line[67])
    d1 = DECODE_TABLE.get(line[68])
    if d0 is None or d1 is None:
        return False
    expected = 216 * d1 + d0
    crc = 0
    for i in range(66, -1, -1):
        crc = _crc_calc(crc, line[i])
    crc &= 0x7FFF
    return crc == expected


def _line_to_bytes(line: str) -> bytes:
    """Convert a decoded text line back to raw 8-bit 7PLUS bytes.

    Handles both UTF-8-decoded Latin-1 codepoints (``U+0080..U+00FC``, as in
    OpenBCM captures) and CP437-decoded Unicode characters (when ``decode_fwd_bytes``
    fell back to CP437).
    """
    if not line:
        return b""
    # Fast path: all codepoints fit in Latin-1 (0x00..0xFF)
    try:
        return line.encode("latin-1")
    except UnicodeEncodeError:
        pass
    out = bytearray()
    for ch in line:
        o = ord(ch)
        if o <= 0xFF:
            out.append(o)
        else:
            try:
                out.extend(ch.encode("cp437"))
            except UnicodeEncodeError:
                out.append(0x3F)  # '?'
    return bytes(out)


def sanitize_7plus_filename(filename: str) -> tuple[str, str, bool]:
    """Return ``(hdrname_8_3_upper, clean_basename, needs_extended)``.

    ``hdrname_8_3_upper`` is an uppercase 8.3 filename suitable for the 12-char
    ``go_7+.`` header field. ``needs_extended`` is True if ``clean_basename``
    differs from ``hdrname_8_3_upper`` beyond simple case folding.
    """
    base = Path(filename.replace("\\", "/")).name.strip() or "FILE.BIN"
    # Replace whitespace/control chars in clean_basename
    clean = re.sub(r"[\x00-\x1f/\\:*?\"<>|\s]+", "_", base).strip("_") or "FILE.BIN"
    if "." in clean:
        stem_raw, ext_raw = clean.rsplit(".", 1)
    else:
        stem_raw, ext_raw = clean, ""
    stem_8 = re.sub(r"[^A-Za-z0-9_\-$!#%&()@^`{}~]", "_", stem_raw).upper()[:8] or "FILE"
    ext_3 = re.sub(r"[^A-Za-z0-9_\-$!#%&()@^`{}~]", "_", ext_raw).upper()[:3]
    hdrname = f"{stem_8}.{ext_3}" if ext_3 else stem_8
    needs_extended = clean.upper() != hdrname
    return hdrname, clean, needs_extended


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SevenPlusPart:
    """One encoded 7PLUS part ready for BBS posting / forwarding."""

    part_no: int
    total_parts: int
    filename: str
    hdrname: str
    total_bytes: int
    blocklines: int
    block_crc: str
    text: str


@dataclass
class SevenPlusPartInfo:
    """Parsed metadata and lines from a single 7PLUS part message."""

    part_no: int
    total_parts: int
    filename: str
    hdrname: str
    total_bytes: int
    blocksize_hex: int
    blocklines: int
    version: str
    block_crc: str
    data_lines: list[bytes]
    valid_lines: dict[int, bytes]
    corrupt_lines: list[int]
    header_mcrc_ok: bool
    footer_mcrc_ok: bool
    has_stop: bool


@dataclass
class SevenPlusAssemblyResult:
    """Result of assembling one or more 7PLUS parts."""

    ok: bool
    filename: str
    data: bytes
    total_bytes: int
    total_parts: int
    present_parts: list[int]
    missing_parts: list[int]
    corrupt_lines: dict[int, list[int]] = field(default_factory=dict)
    error: str = ""


# ---------------------------------------------------------------------------
# Encoder
# ---------------------------------------------------------------------------

def _encode_62_bytes(chunk: bytes, line_no: int) -> bytes:
    """Encode up to 62 binary bytes into a 69-byte 7PLUS code line."""
    padded = chunk.ljust(62, b"\x00")
    after = [0] * 16

    for grp in range(2):
        offset = grp * 31
        af = [0] * 8
        pos = offset
        for j in range(8):
            count = 3 if j == 7 else 4
            val = 0
            for _ in range(count):
                val = (val << 8) | padded[pos]
                pos += 1
            af[j] = val

        af[7] = af[7] | ((af[6] & 0x7F) << 24)
        af[6] = (af[6] >> 7) | ((af[5] & 0x3F) << 25)
        af[5] = (af[5] >> 6) | ((af[4] & 0x1F) << 26)
        af[4] = (af[4] >> 5) | ((af[3] & 0x0F) << 27)
        af[3] = (af[3] >> 4) | ((af[2] & 0x07) << 28)
        af[2] = (af[2] >> 3) | ((af[1] & 0x03) << 29)
        af[1] = (af[1] >> 2) | ((af[0] & 0x01) << 30)
        af[0] = af[0] >> 1

        base = grp * 8
        for j in range(8):
            after[base + j] = af[j]

    line = bytearray(67)
    idx = 0
    for i in range(16):
        v = after[i]
        line[idx] = CODE_TABLE[v % 216]
        v //= 216
        line[idx + 1] = CODE_TABLE[v % 216]
        v //= 216
        line[idx + 2] = CODE_TABLE[v % 216]
        line[idx + 3] = CODE_TABLE[v // 216]
        idx += 4

    cseq = 0
    for i in range(64):
        cseq = _crc_calc(cseq, line[i])

    meta = ((line_no & 0x1FF) << 14) | (cseq & 0x3FFF)
    line[64] = CODE_TABLE[meta % 216]
    meta //= 216
    line[65] = CODE_TABLE[meta % 216]
    line[66] = CODE_TABLE[meta // 216]

    return _add_crc2(line)


def _decode_62_bytes(line: bytes, length: int = 62) -> Optional[bytes]:
    """Decode a 7PLUS code line (at least 64 valid code bytes) into ``length`` bytes."""
    if len(line) < 64:
        return None
    after = [0] * 16
    k = 0
    for i in range(3, 64, 4):
        val = 0
        for j in range(i, i - 4, -1):
            d = DECODE_TABLE.get(line[j])
            if d is None:
                return None
            val = val * 216 + d
        after[k] = val
        k += 1

    out = bytearray()
    rem = length
    for grp in range(2):
        base = grp * 8
        af = [
            ((after[base + 0] << 1) | (after[base + 1] >> 30)) & 0xFFFFFFFF,
            ((after[base + 1] << 2) | (after[base + 2] >> 29)) & 0xFFFFFFFF,
            ((after[base + 2] << 3) | (after[base + 3] >> 28)) & 0xFFFFFFFF,
            ((after[base + 3] << 4) | (after[base + 4] >> 27)) & 0xFFFFFFFF,
            ((after[base + 4] << 5) | (after[base + 5] >> 26)) & 0xFFFFFFFF,
            ((after[base + 5] << 6) | (after[base + 6] >> 25)) & 0xFFFFFFFF,
            ((after[base + 6] << 7) | (after[base + 7] >> 24)) & 0xFFFFFFFF,
            (after[base + 7] << 8) & 0xFFFFFFFF,
        ]
        for j in range(8):
            for shift in (24, 16, 8):
                if rem <= 0:
                    break
                out.append((af[j] >> shift) & 0xFF)
                rem -= 1
            if j == 7 or rem <= 0:
                break
            out.append(af[j] & 0xFF)
            rem -= 1
    return bytes(out)


def _build_header_line(
    part_no: int,
    total_parts: int,
    hdrname: str,
    total_bytes: int,
    blocklines: int,
    extended: bool,
) -> bytes:
    """Build a valid ``go_7+.`` header line with ``mcrc`` and ``crc2``."""
    ext_byte = ord("*") if extended else 0xDB
    block_hex = blocklines * 64
    prefix = (
        f" go_7+. {part_no:03d} of {total_parts:03d} {hdrname:<12s} "
        f"{total_bytes:07d} {block_hex:04X} {blocklines:03X} (7PLUS v2.1) "
    ).encode("ascii")
    buf = bytearray(prefix + bytes((0xB0, 0xB1, 0xB2, ext_byte, 0x20)))
    # Ensure exact 67-byte base before crc2 (prefix is 62 bytes + 4 marker + 1 mcrc = 67)
    mcrc = _calc_mcrc(bytes(buf))
    assert mcrc is not None
    buf[66] = CODE_TABLE[mcrc]
    return _add_crc2(buf)


def _build_ext_filename_line(clean_name: str) -> bytes:
    """Build the extended-filename line emitted after ``go_7+.`` in part 1."""
    name_bytes = clean_name.encode("ascii", errors="replace")[:60]
    buf = bytearray(b"/" * 62 + b"\xb0\xb1\xb2* ")
    buf[1 : 1 + len(name_bytes)] = name_bytes
    mcrc = _calc_mcrc(bytes(buf))
    assert mcrc is not None
    buf[66] = CODE_TABLE[mcrc]
    return _add_crc2(buf)


def _build_footer_line(
    hdrname: str,
    part_no: int,
    total_parts: int,
    crc32_val: int,
) -> bytes:
    """Build a valid ``stop_7+.`` footer line with ``mcrc`` and ``crc2``."""
    stem = hdrname.rsplit(".", 1)[0]
    if total_parts > 1:
        tag = f"{stem}.P{part_no:02X}/{total_parts:02X}"
    else:
        tag = f"{stem}.7PL"
    head = f" stop_7+. ({tag}) [{crc32_val:08X}]".encode("ascii")
    buf = bytearray(b" " * 62 + b"\xb0\xb1\xb2\xdb ")
    copy_len = min(len(head), 62)
    buf[:copy_len] = head[:copy_len]
    mcrc = _calc_mcrc(bytes(buf))
    assert mcrc is not None
    buf[66] = CODE_TABLE[mcrc]
    return _add_crc2(buf)


def encode_7plus(
    data: bytes,
    filename: str,
    *,
    parts: int = 0,
    max_lines: int = 60,
    comment: str = "",
) -> list[SevenPlusPart]:
    """Encode binary ``data`` into one or more 7PLUS v2.1 text parts.

    Args:
        data: Raw binary payload.
        filename: Original filename (sanitized to 8.3 uppercase in header).
        parts: Desired number of parts (if ``> 0``); otherwise split by ``max_lines``.
        max_lines: Maximum data lines per part when ``parts <= 0`` (default 60).
        comment: Optional comment line placed before ``go_7+.``.

    Returns:
        List of :class:`SevenPlusPart` objects in part order ``1..N``.
    """
    hdrname, clean_name, needs_ext = sanitize_7plus_filename(filename)
    total_bytes = len(data)
    total_lines = max(1, (total_bytes + 61) // 62) if total_bytes > 0 else 1

    if parts > 0:
        blocklines = max(1, math.ceil(total_lines / parts))
    else:
        blocklines = max(1, max_lines)
    # 7PLUS line number field is 9 bits (0..511), so cap blocklines at 511
    blocklines = min(blocklines, 511)

    total_parts = max(1, math.ceil(total_lines / blocklines))
    crc32_val = zlib.crc32(data) & 0xFFFFFFFF
    crc32_hex = f"{crc32_val:08X}"

    result: list[SevenPlusPart] = []
    for part_idx in range(total_parts):
        part_no = part_idx + 1
        start_line = part_idx * blocklines
        end_line = min(total_lines, start_line + blocklines)

        raw_lines: list[bytes] = []
        raw_lines.append(
            _build_header_line(
                part_no, total_parts, hdrname, total_bytes, blocklines, needs_ext
            )
        )
        if part_no == 1 and needs_ext:
            raw_lines.append(_build_ext_filename_line(clean_name))

        for rel_idx, global_line in enumerate(range(start_line, end_line)):
            offset = global_line * 62
            chunk = data[offset : offset + 62]
            raw_lines.append(_encode_62_bytes(chunk, rel_idx))

        raw_lines.append(_build_footer_line(hdrname, part_no, total_parts, crc32_val))

        body_text = "\n".join(line.decode("latin-1") for line in raw_lines)
        if comment:
            text = f"{comment.rstrip()}\n\n{body_text}\n"
        else:
            text = f"{body_text}\n"

        result.append(
            SevenPlusPart(
                part_no=part_no,
                total_parts=total_parts,
                filename=clean_name,
                hdrname=hdrname,
                total_bytes=total_bytes,
                blocklines=blocklines,
                block_crc=crc32_hex,
                text=text,
            )
        )
    return result


# ---------------------------------------------------------------------------
# Parser & Assembler
# ---------------------------------------------------------------------------

def _extract_crc_and_linenum(line: bytes) -> Optional[tuple[int, int]]:
    """Extract ``(line_no, crc14)`` from bytes 64..66 of a 7PLUS code line."""
    if len(line) < 67:
        return None
    d0 = DECODE_TABLE.get(line[64])
    d1 = DECODE_TABLE.get(line[65])
    d2 = DECODE_TABLE.get(line[66])
    if d0 is None or d1 is None or d2 is None:
        return None
    cs = 0xB640 * d2 + 0xD8 * d1 + d0
    return (cs >> 14), (cs & 0x3FFF)


def _verify_data_line(line: bytes) -> Optional[int]:
    """Verify a data line's CRC-14 (and CRC-15 if 69 bytes).

    Returns the 0-based line number within the part if valid, else ``None``.
    """
    extracted = _extract_crc_and_linenum(line)
    if extracted is None:
        return None
    line_no, expected_crc14 = extracted
    cseq = 0
    for i in range(64):
        cseq = _crc_calc(cseq, line[i])
    if (cseq & 0x3FFF) != expected_crc14:
        return None
    if len(line) >= 69 and not _verify_crc2(line):
        return None
    return line_no


def parse_7plus_part(text: str | bytes) -> Optional[SevenPlusPartInfo]:
    """Parse a 7PLUS part from a BBS message body or raw bytes.

    Tolerates ``R:`` routing headers, ``From:``/``To:`` lines, leading spaces
    before ``go_7+.`` / ``stop_7+.``, and UTF-8 / CP437 / Latin-1 encodings.
    Returns ``None`` if no ``go_7+.`` header is found.
    """
    if isinstance(text, bytes):
        text = decode_fwd_bytes(text)
    if not text:
        return None

    # Split strictly on LF/CRLF; str.splitlines() would split on 0x85 (NEL), which is a valid 7PLUS byte!
    lines = [line.rstrip("\r") for line in text.split("\n")]
    go_idx = -1
    go_match: Optional[re.Match[str]] = None
    for idx, line in enumerate(lines):
        m = _GO_RE.match(line)
        if m:
            go_idx = idx
            go_match = m
            break
    if go_match is None:
        return None

    part_no = int(go_match.group(1))
    total_parts = int(go_match.group(2))
    hdrname = go_match.group(3).strip()
    total_bytes = int(go_match.group(4))
    blocksize_hex = int(go_match.group(5), 16)
    blocklines = int(go_match.group(6), 16)
    version = f"7PLUS {go_match.group(7).strip()}"

    if part_no < 1 or total_parts < 1 or part_no > total_parts:
        return None

    hdr_bytes = _line_to_bytes(lines[go_idx])
    hdr_mcrc = _calc_mcrc(hdr_bytes)
    header_mcrc_ok = False
    ext_flag = False
    b0_idx = hdr_bytes.find(b"\xb0\xb1")
    if b0_idx >= 0 and b0_idx + 4 < len(hdr_bytes):
        ext_flag = hdr_bytes[b0_idx + 3] == ord("*")
        if hdr_mcrc is not None:
            header_mcrc_ok = DECODE_TABLE.get(hdr_bytes[b0_idx + 4]) == hdr_mcrc

    filename = hdrname
    cur_idx = go_idx + 1

    # Check optional extended filename line in part 1
    if part_no == 1 and ext_flag and cur_idx < len(lines):
        ext_line_bytes = _line_to_bytes(lines[cur_idx])
        if ext_line_bytes.startswith(b"/") and b"\xb0\xb1\xb2*" in ext_line_bytes:
            ext_mcrc = _calc_mcrc(ext_line_bytes)
            eb0 = ext_line_bytes.find(b"\xb0\xb1")
            if (
                ext_mcrc is not None
                and eb0 >= 0
                and eb0 + 4 < len(ext_line_bytes)
                and DECODE_TABLE.get(ext_line_bytes[eb0 + 4]) == ext_mcrc
            ):
                raw_name = ext_line_bytes[1:eb0].split(b"/", 1)[0]
                decoded_name = raw_name.decode("latin-1").strip()
                if decoded_name:
                    filename = decoded_name
            cur_idx += 1

    data_lines: list[bytes] = []
    valid_lines: dict[int, bytes] = {}
    corrupt_lines: list[int] = []
    has_stop = False
    footer_mcrc_ok = False
    block_crc = ""

    for idx in range(cur_idx, len(lines)):
        line = lines[idx]
        sm = _STOP_RE.match(line)
        if sm:
            has_stop = True
            block_crc = (sm.group(2) or "").upper()
            ftr_bytes = _line_to_bytes(line)
            ftr_mcrc = _calc_mcrc(ftr_bytes)
            fb0 = ftr_bytes.find(b"\xb0\xb1")
            if ftr_mcrc is not None and fb0 >= 0 and fb0 + 4 < len(ftr_bytes):
                footer_mcrc_ok = DECODE_TABLE.get(ftr_bytes[fb0 + 4]) == ftr_mcrc
            break

        if not line.strip():
            continue

        raw_line = _line_to_bytes(line)
        line_seq = len(data_lines)
        data_lines.append(raw_line)
        verified_no = _verify_data_line(raw_line)
        if verified_no is None:
            corrupt_lines.append(line_seq)
        else:
            valid_lines[verified_no] = raw_line

    return SevenPlusPartInfo(
        part_no=part_no,
        total_parts=total_parts,
        filename=filename,
        hdrname=hdrname,
        total_bytes=total_bytes,
        blocksize_hex=blocksize_hex,
        blocklines=blocklines,
        version=version,
        block_crc=block_crc,
        data_lines=data_lines,
        valid_lines=valid_lines,
        corrupt_lines=corrupt_lines,
        header_mcrc_ok=header_mcrc_ok,
        footer_mcrc_ok=footer_mcrc_ok,
        has_stop=has_stop,
    )


def assemble_7plus(part_texts: Iterable[str | bytes]) -> SevenPlusAssemblyResult:
    """Assemble and decode a complete 7PLUS file from its parts.

    Verifies that all parts ``1..total_parts`` are present, all expected data
    lines pass CRC-14/CRC-15 verification, and the decoded payload matches
    ``total_bytes``.
    """
    parsed_by_no: dict[int, SevenPlusPartInfo] = {}
    for raw in part_texts:
        info = parse_7plus_part(raw)
        if info is not None and info.part_no not in parsed_by_no:
            parsed_by_no[info.part_no] = info

    if not parsed_by_no:
        return SevenPlusAssemblyResult(
            ok=False,
            filename="",
            data=b"",
            total_bytes=0,
            total_parts=0,
            present_parts=[],
            missing_parts=[],
            error="No valid 7PLUS parts found.",
        )

    # Use part 1 as canonical metadata if present, otherwise first available part
    ref = parsed_by_no.get(1) or next(iter(sorted(parsed_by_no.items())))[1]
    total_parts = ref.total_parts
    total_bytes = ref.total_bytes
    blocklines = ref.blocklines
    filename = ref.filename

    present_parts = sorted(p for p in parsed_by_no if 1 <= p <= total_parts)
    missing_parts = [p for p in range(1, total_parts + 1) if p not in parsed_by_no]
    corrupt_map: dict[int, list[int]] = {}
    for pno in present_parts:
        pinfo = parsed_by_no[pno]
        if pinfo.corrupt_lines:
            corrupt_map[pno] = list(pinfo.corrupt_lines)

    if missing_parts:
        return SevenPlusAssemblyResult(
            ok=False,
            filename=filename,
            data=b"",
            total_bytes=total_bytes,
            total_parts=total_parts,
            present_parts=present_parts,
            missing_parts=missing_parts,
            corrupt_lines=corrupt_map,
            error=f"Missing parts: {missing_parts}",
        )

    if corrupt_map:
        return SevenPlusAssemblyResult(
            ok=False,
            filename=filename,
            data=b"",
            total_bytes=total_bytes,
            total_parts=total_parts,
            present_parts=present_parts,
            missing_parts=[],
            corrupt_lines=corrupt_map,
            error=f"Corrupt lines in parts: {sorted(corrupt_map)}",
        )

    total_expected_lines = max(1, (total_bytes + 61) // 62) if total_bytes > 0 else 1
    out = bytearray()
    remaining = total_bytes

    for pno in range(1, total_parts + 1):
        pinfo = parsed_by_no[pno]
        if pinfo.total_parts != total_parts or pinfo.total_bytes != total_bytes:
            return SevenPlusAssemblyResult(
                ok=False,
                filename=filename,
                data=b"",
                total_bytes=total_bytes,
                total_parts=total_parts,
                present_parts=present_parts,
                missing_parts=[],
                error=f"Part {pno} header metadata mismatch.",
            )

        start_global = (pno - 1) * blocklines
        expected_in_part = min(blocklines, max(0, total_expected_lines - start_global))
        for rel_no in range(expected_in_part):
            line_bytes = pinfo.valid_lines.get(rel_no)
            if line_bytes is None:
                corrupt_map.setdefault(pno, []).append(rel_no)
                continue
            take = min(62, remaining) if remaining > 0 else 0
            decoded = _decode_62_bytes(line_bytes, take)
            if decoded is None:
                corrupt_map.setdefault(pno, []).append(rel_no)
                continue
            out.extend(decoded)
            remaining -= len(decoded)

    if corrupt_map:
        return SevenPlusAssemblyResult(
            ok=False,
            filename=filename,
            data=b"",
            total_bytes=total_bytes,
            total_parts=total_parts,
            present_parts=present_parts,
            missing_parts=[],
            corrupt_lines=corrupt_map,
            error=f"Missing or undecodable lines in parts: {sorted(corrupt_map)}",
        )

    if len(out) != total_bytes:
        return SevenPlusAssemblyResult(
            ok=False,
            filename=filename,
            data=b"",
            total_bytes=total_bytes,
            total_parts=total_parts,
            present_parts=present_parts,
            missing_parts=[],
            error=f"Decoded length {len(out)} != expected {total_bytes}.",
        )

    return SevenPlusAssemblyResult(
        ok=True,
        filename=filename,
        data=bytes(out),
        total_bytes=total_bytes,
        total_parts=total_parts,
        present_parts=present_parts,
        missing_parts=[],
        corrupt_lines={},
    )


# ---------------------------------------------------------------------------
# BBS 7PLUS Package Manager
# ---------------------------------------------------------------------------

def _package_id(hdrname: str, total_parts: int, total_bytes: int) -> str:
    """Deterministic URL-safe package identifier."""
    key = f"{hdrname.upper()}|{total_parts}|{total_bytes}".encode("utf-8")
    digest = hashlib.sha1(key).hexdigest()[:10]
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", hdrname).strip("_") or "file"
    return f"{digest}_{stem}"


class SevenPlusManager:
    """Scans ``BoxStore`` bulletins for 7PLUS parts and auto-assembles files."""

    def __init__(self, bbs_store: Any, output_dir: Path | str) -> None:
        self.store = bbs_store
        self.output_dir = Path(output_dir)
        self._packages: dict[str, dict[str, Any]] = {}
        self._dismissed_path = self.output_dir / "dismissed.json"

    def _load_dismissed(self) -> set[str]:
        try:
            if self._dismissed_path.is_file():
                data = json.loads(self._dismissed_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return {str(x) for x in data if x}
        except Exception:
            pass
        return set()

    def _save_dismissed(self, ids: set[str]) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self._dismissed_path.write_text(
            json.dumps(sorted(ids), indent=2), encoding="utf-8"
        )

    def scan_and_assemble(self) -> list[dict[str, Any]]:
        """Scan all messages in ``bbs_store``, group 7PLUS parts, and assemble complete files."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        grouped: dict[tuple[str, int, int], dict[str, Any]] = {}

        for bulletin in self.store.bulletins():
            for msg in self.store.messages(bulletin.id):
                info = parse_7plus_part(msg.body)
                if info is None:
                    continue
                norm_key = (info.hdrname.upper(), info.total_parts, info.total_bytes)
                pkg = grouped.get(norm_key)
                if pkg is None:
                    pkg = {
                        "hdrname": info.hdrname,
                        "filename": info.filename,
                        "total_bytes": info.total_bytes,
                        "total_parts": info.total_parts,
                        "parts": {},
                        "parts_detail": {},
                        "rubric": bulletin.name,
                        "creator": msg.creator,
                        "created": float(msg.created),
                    }
                    grouped[norm_key] = pkg

                if info.part_no == 1 and info.filename:
                    pkg["filename"] = info.filename
                if msg.created < pkg["created"]:
                    pkg["created"] = float(msg.created)

                if info.part_no not in pkg["parts"]:
                    pkg["parts"][info.part_no] = msg.body
                    pkg["parts_detail"][info.part_no] = {
                        "rubric_id": bulletin.id,
                        "rubric_name": bulletin.name,
                        "no": msg.no,
                        "creator": msg.creator,
                        "created": float(msg.created),
                        "msgid": msg.msgid,
                        "corrupt_lines": list(info.corrupt_lines),
                    }

        dismissed = self._load_dismissed()
        seen_ids: set[str] = set()
        packages: dict[str, dict[str, Any]] = {}
        for (hdrname, total_parts, total_bytes), pkg in grouped.items():
            pkg_id = _package_id(hdrname, total_parts, total_bytes)
            seen_ids.add(pkg_id)
            if pkg_id in dismissed:
                continue
            filename = pkg["filename"]
            present_parts = sorted(p for p in pkg["parts"] if 1 <= p <= total_parts)
            missing_parts = [p for p in range(1, total_parts + 1) if p not in pkg["parts"]]
            is_image = Path(filename).suffix.lower() in _IMAGE_EXTENSIONS

            assembled_path: Optional[str] = None
            complete = False

            if not missing_parts:
                ordered_texts = [pkg["parts"][p] for p in range(1, total_parts + 1)]
                res = assemble_7plus(ordered_texts)
                if res.ok:
                    safe_filename = Path(res.filename or filename).name
                    safe_filename = re.sub(r"[^A-Za-z0-9._-]+", "_", safe_filename) or "file.bin"
                    out_file = self.output_dir / f"{pkg_id}_{safe_filename}"
                    out_file.write_bytes(res.data)
                    meta_file = self.output_dir / f"{pkg_id}_{safe_filename}.meta.json"
                    meta_payload = {
                        "id": pkg_id,
                        "filename": res.filename or filename,
                        "total_bytes": total_bytes,
                        "total_parts": total_parts,
                        "rubric": pkg["rubric"],
                        "creator": pkg["creator"],
                        "created": pkg["created"],
                        "is_image": is_image,
                    }
                    meta_file.write_text(json.dumps(meta_payload, indent=2), encoding="utf-8")
                    assembled_path = str(out_file)
                    complete = True

            packages[pkg_id] = {
                "id": pkg_id,
                "filename": filename,
                "total_bytes": total_bytes,
                "total_parts": total_parts,
                "present_parts": present_parts,
                "missing_parts": missing_parts,
                "complete": complete,
                "assembled_path": assembled_path,
                "is_image": is_image,
                "parts_detail": pkg["parts_detail"],
                "rubric": pkg["rubric"],
                "creator": pkg["creator"],
                "created": pkg["created"],
            }

        if dismissed and not dismissed.issubset(seen_ids):
            self._save_dismissed(dismissed & seen_ids)

        self._packages = packages
        return self.list_packages()

    def delete_package(
        self, pkg_id: str, *, deleted_by: str = "", by_sysop: bool = False
    ) -> dict[str, Any]:
        """Delete an assembled 7PLUS package and its underlying BBS parts (if allowed)."""
        pkg_id = str(pkg_id or "").strip()
        if not pkg_id:
            return {"ok": False, "deleted_messages": 0}

        if self.output_dir.is_dir():
            for p in self.output_dir.iterdir():
                if p.is_file() and p.name.startswith(f"{pkg_id}_"):
                    p.unlink(missing_ok=True)

        deleted_msgs = 0
        remaining_msgs = 0
        for bulletin in self.store.bulletins():
            for msg in list(self.store.messages(bulletin.id)):
                info = parse_7plus_part(msg.body)
                if info is None:
                    continue
                if _package_id(info.hdrname, info.total_parts, info.total_bytes) != pkg_id:
                    continue
                if by_sysop or (deleted_by and msg.owned_by(deleted_by)):
                    if self.store.delete_message(
                        msg.id, deleted_by=deleted_by, by_sysop=by_sysop
                    ):
                        deleted_msgs += 1
                    else:
                        remaining_msgs += 1
                else:
                    remaining_msgs += 1

        if remaining_msgs > 0:
            dismissed = self._load_dismissed()
            dismissed.add(pkg_id)
            self._save_dismissed(dismissed)

        self._packages.pop(pkg_id, None)
        return {
            "ok": True,
            "deleted_messages": deleted_msgs,
            "dismissed": remaining_msgs > 0,
        }

    def list_packages(self) -> list[dict[str, Any]]:
        """Return all discovered 7PLUS packages sorted by creation time (newest first)."""
        return sorted(
            self._packages.values(),
            key=lambda p: (-float(p["created"]), p["filename"]),
        )
