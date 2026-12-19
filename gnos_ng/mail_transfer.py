"""Persistente Mailbloecke und Zeitueberwachung fuer AX.25/Mercury.

Bestaetigt wird erst nach SQLite-Commit. Pro Gegenstelle und SHA-256 bleibt
nur ein zusammenhaengender Praefix erhalten, auch nach einem Neustart.
"""
from __future__ import annotations

import base64
import hashlib
import logging
import re
import time
import zlib

log = logging.getLogger(__name__)
CHUNK = 1024
CACHE_DAYS = 7
CACHE_ENTRIES = 64


class SendProgress:
    """Stillstandsfrist statt einer festen Gesamtlaufzeit des Sendens."""
    def __init__(self, link, timeout):
        self.link = link
        self.timeout = max(1.0, float(timeout))
        self.last = time.monotonic()
        self.pending = self._pending()

    def _pending(self):
        try:
            value = getattr(self.link, 'buffer_bytes', None)
            if value is not None:
                return int(value() if callable(value) else value)
            value = getattr(self.link, 'pending_frames', None)
            return int(value()) if callable(value) else None
        except (ValueError, TypeError, OSError):
            return None

    def remaining(self):
        pending = self._pending()
        if pending is not None and self.pending is not None and pending < self.pending:
            self.last = time.monotonic()
        self.pending = pending
        return self.timeout - (time.monotonic() - self.last)


class MailTransferCache:
    def __init__(self, connection, lock):
        self.db = connection
        self.lock = lock
        with lock:
            self.db.execute('''CREATE TABLE IF NOT EXISTS mail_transfers (
                peer TEXT NOT NULL, digest TEXT NOT NULL, total INTEGER NOT NULL,
                codec TEXT NOT NULL, data BLOB NOT NULL, updated REAL NOT NULL,
                complete INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(peer,digest))''')
            self.db.commit()

    @staticmethod
    def _validate(digest):
        if not re.fullmatch(r'[0-9a-f]{64}', digest):
            raise ValueError('invalid mail transfer hash')

    def begin(self, peer, digest, total, codec, limit):
        self._validate(digest)
        if not peer or codec not in ('plain', 'zlib') or not 0 < total <= limit:
            raise ValueError('invalid mail transfer size or codec')
        with self.lock:
            with self.db:
                self.db.execute('DELETE FROM mail_transfers WHERE updated < ?',
                                (time.time() - CACHE_DAYS * 86400,))
                row = self.db.execute('SELECT total,codec,length(data) FROM mail_transfers '
                                      'WHERE peer=? AND digest=?', (peer, digest)).fetchone()
                if row:
                    if (row[0], row[1]) != (total, codec):
                        raise ValueError('inconsistent mail transfer')
                    self.db.execute('UPDATE mail_transfers SET updated=? WHERE peer=? AND digest=?',
                                    (time.time(), peer, digest))
                    return row[2]
                active = self.db.execute('SELECT count(*) FROM mail_transfers '
                                         'WHERE peer=? AND complete=0', (peer,)).fetchone()[0]
                if active >= 8:
                    raise ValueError('too many incomplete mails from this peer')
                count = self.db.execute('SELECT count(*) FROM mail_transfers').fetchone()[0]
                if count >= CACHE_ENTRIES:
                    self.db.execute('DELETE FROM mail_transfers WHERE rowid IN '
                                    '(SELECT rowid FROM mail_transfers WHERE complete=1 '
                                    'ORDER BY updated LIMIT 1)')
                    if self.db.execute('SELECT count(*) FROM mail_transfers').fetchone()[0] >= CACHE_ENTRIES:
                        raise ValueError('mail resume cache full')
                self.db.execute('INSERT INTO mail_transfers VALUES (?,?,?,?,?,?,0)',
                                (peer, digest, total, codec, b'', time.time()))
                return 0

    def append(self, peer, digest, offset, encoded):
        self._validate(digest)
        if len(encoded) > ((CHUNK + 2) // 3) * 4:
            raise ValueError('mail block too large')
        block = base64.b64decode(encoded, validate=True)
        if not 0 < len(block) <= CHUNK or offset < 0:
            raise ValueError('invalid mail block')
        with self.lock:
            with self.db:
                row = self.db.execute('SELECT total,data FROM mail_transfers WHERE peer=? AND digest=?',
                                      (peer, digest)).fetchone()
                if row is None:
                    raise ValueError('mail transfer not started')
                data = bytes(row[1])
                if offset < len(data) and data[offset:offset+len(block)] == block:
                    return len(data)
                if offset != len(data) or offset + len(block) > row[0]:
                    raise ValueError('unexpected mail block offset')
                data += block
                self.db.execute('UPDATE mail_transfers SET data=?,updated=? WHERE peer=? AND digest=?',
                                (data, time.time(), peer, digest))
                return len(data)

    def finish(self, peer, digest, limit):
        self._validate(digest)
        with self.lock:
            row = self.db.execute('SELECT total,codec,data FROM mail_transfers WHERE peer=? AND digest=?',
                                  (peer, digest)).fetchone()
        if row is None or len(row[2]) != row[0]:
            raise ValueError('mail incomplete')
        data = bytes(row[2])
        if hashlib.sha256(data).hexdigest() != digest:
            # Defekte Daten duerfen nicht bei jedem Neuversuch denselben Offset liefern.
            with self.lock, self.db:
                self.db.execute('DELETE FROM mail_transfers WHERE peer=? AND digest=?', (peer, digest))
            raise ValueError('mail checksum mismatch')
        if row[1] == 'zlib':
            dec = zlib.decompressobj()
            data = dec.decompress(data, limit + 1)
            if not dec.eof or dec.unused_data or len(data) > limit:
                raise ValueError('invalid compressed mail')
        if len(data) > limit:
            raise ValueError('mail too large')
        return data

    def completed(self, peer, digest):
        with self.lock, self.db:
            self.db.execute('UPDATE mail_transfers SET complete=1,updated=? WHERE peer=? AND digest=?',
                            (time.time(), peer, digest))


def send_blocks(data, send, expect):
    """Aushandlung, persistierte Praefixlaenge und blockweise Bestaetigung."""
    packed = zlib.compress(data, 9)
    codec = 'zlib' if len(packed) + 16 < len(data) else 'plain'
    wire = packed if codec == 'zlib' else data
    digest = hashlib.sha256(wire).hexdigest()
    send(f'BEGIN {digest} {len(wire)} {codec}')
    reply = expect('354').split()
    if len(reply) != 4 or reply[1:3] != ['RESUME', digest]:
        raise ValueError('invalid mail resume response')
    offset = int(reply[3])
    if not 0 <= offset <= len(wire):
        raise ValueError('invalid mail resume offset')
    resumed = offset
    log.info('mail transfer: hash=%s wire_bytes=%s codec=%s resume_offset=%s',
             digest, len(wire), codec, offset)
    while offset < len(wire):
        block = wire[offset:offset + CHUNK]
        send(f'BLOCK {digest} {offset} {base64.b64encode(block).decode("ascii")}')
        reply = expect('250').split()
        expected = offset + len(block)
        if len(reply) != 4 or reply[1:3] != ['BLOCK', digest] or int(reply[3]) != expected:
            raise ValueError('invalid mail block acknowledgement')
        offset = expected
    log.info('mail transfer: all blocks confirmed hash=%s resumed=%s sent=%s',
             digest, resumed, len(wire) - resumed)
    return digest, resumed, len(wire)
