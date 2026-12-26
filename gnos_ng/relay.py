"""Hop-by-hop text relay protocol."""
from dataclasses import dataclass
import re
import secrets
import threading
import time

RELAY_SSID = 15
PREFIX = "GNOS/1 RELAY "
ALLOWED_DATA_COMMANDS = ("HELLO", "CHAT", "TYPING", "NOTICE")
MAX_LINE, MAX_DATA = 480, 320
INGRESS_TIMEOUT, SETUP_TIMEOUT = 15.0, 120.0
MAX_QUEUE_LINES, MAX_QUEUE_BYTES, PENDING_LIMIT = 16, 2048, 12
CLOSED_CACHE_S = 60.0
_SID = re.compile(r"[a-f0-9]{8,16}\Z")
_CALL = re.compile(r"[A-Z0-9]{1,6}(?:-(?:[0-9]|1[0-5]))?\Z")
_REASON = re.compile(r"[a-z][a-z0-9_]{0,23}\Z")

@dataclass(frozen=True)
class RelayMessage:
    kind: str
    sid: str
    src: str = ""
    dst: str = ""
    hops: tuple = ()
    ttl: int = 0
    host: str = ""
    reason: str = ""
    data: str = ""

@dataclass
class RelayCircuit:
    sid: str
    role: str
    src: str
    dst: str
    hops: tuple = ()
    state: str = "opening"
    created: float = 0.0
    deadline: float = 0.0
    upstream: tuple = ()
    downstream: tuple = ()
    closed_at: float = 0.0

def _call(value):
    if not isinstance(value, str):
        value = str(value)
    value = value.upper()
    if not _CALL.fullmatch(value):
        raise ValueError("invalid callsign")
    base, sep, ssid = value.partition('-')
    return base if not sep or int(ssid) == 0 else base + '-' + str(int(ssid))

def relay_address(call):
    return _call(call).split('-')[0] + '-15'

def is_relay_address(addr, base_call):
    try:
        return _call(addr) == relay_address(base_call)
    except (ValueError, TypeError):
        return False

def new_sid():
    return secrets.token_hex(4)

def valid_data_line(line):
    if not isinstance(line, str) or len(line) > MAX_DATA or not all(c.isprintable() for c in line):
        return False
    parts = line.split(' ', 2)
    return len(parts) >= 2 and parts[0] == 'GNOS/1' and parts[1] in ALLOWED_DATA_COMMANDS

def parse_line(text):
    try:
        if not isinstance(text, str) or len(text) > MAX_LINE or not text.startswith(PREFIX) or not all(c.isprintable() for c in text):
            return None
        p = text[len(PREFIX):].split(' ')
        if len(p) < 2 or not _SID.fullmatch(p[1]):
            return None
        kind, sid = p[:2]
        if kind == 'OPEN' and len(p) == 6:
            src, dst = _call(p[2]), _call(p[3])
            if not re.fullmatch(r'[0-9]+', p[4]): return None
            ttl = int(p[4])
            hops = () if p[5] == '-' else tuple(_call(h) for h in p[5].split(','))
            if not 1 <= ttl <= 20 or ttl != len(hops) + 1 or len(hops) > 16: return None
            return RelayMessage(kind, sid, src, dst, hops, ttl)
        if kind == 'OK' and len(p) == 3:
            return RelayMessage(kind, sid, host=_call(p[2]))
        if kind == 'FAIL' and len(p) == 3 and _REASON.fullmatch(p[2]):
            return RelayMessage(kind, sid, reason=p[2])
        if kind == 'CLOSE' and len(p) == 2:
            return RelayMessage(kind, sid)
        if kind == 'DATA' and len(p) >= 3:
            data = ' '.join(p[2:])
            if valid_data_line(data): return RelayMessage(kind, sid, data=data)
    except (ValueError, TypeError, OverflowError):
        pass
    return None

def _encode(text):
    if parse_line(text) is None: raise ValueError('invalid relay message')
    return text + '\n'

def encode_open(sid, src, dst, hops, ttl=None):
    hops = tuple(_call(h) for h in hops)
    return _encode(f"{PREFIX}OPEN {sid} {_call(src)} {_call(dst)} {len(hops)+1 if ttl is None else ttl} {','.join(hops) or '-'}")
def encode_ok(sid, host): return _encode(f'{PREFIX}OK {sid} {_call(host)}')
def encode_fail(sid, reason): return _encode(f'{PREFIX}FAIL {sid} {reason}')
def encode_data(sid, line): return _encode(f'{PREFIX}DATA {sid} {line}')
def encode_close(sid): return _encode(f'{PREFIX}CLOSE {sid}')

class RelayLineError(ValueError):
    pass

class LineAssembler:
    def __init__(self): self.reset()
    def reset(self): self._buf = bytearray(); self._cr = False
    def feed(self, data):
        lines = []
        for b in data:
            if b in (10, 13):
                if b == 10 and self._cr:
                    self._cr = False
                    continue
                try: line = self._buf.decode('utf-8')
                except UnicodeDecodeError as exc:
                    self.reset(); raise RelayLineError('invalid UTF-8') from exc
                if len(line) > MAX_LINE:
                    self.reset(); raise RelayLineError('line too long')
                lines.append(line); self._buf.clear(); self._cr = b == 13
            else:
                self._cr = False; self._buf.append(b)
                if len(self._buf) > MAX_LINE * 4:
                    self.reset(); raise RelayLineError('line too long')
                try:
                    if len(self._buf.decode('utf-8', 'ignore')) > MAX_LINE:
                        self.reset(); raise RelayLineError('line too long')
                except UnicodeError:
                    self.reset(); raise RelayLineError('invalid UTF-8')
        return lines

class RelayManager:
    def __init__(self, app, clock=time.time):
        self.app, self.clock = app, clock
        self.lock = threading.RLock()
        self.circuits, self.slots, self.ingress, self.assemblers, self.queues, self.closed = {}, {}, {}, {}, {}, {}
        self._opened = set()

    def _hook(self, name, *args):
        # Hooks koennen synchron in den Manager zurueckrufen.
        self.lock.release()
        try: return getattr(self.app, 'relay_hook_' + name)(*args)
        finally: self.lock.acquire()

    def _bind(self, slot, c):
        self.slots[slot] = c
        self.assemblers.setdefault(slot, LineAssembler())

    def attach_incoming(self, port_name, slot_index):
        slot = (port_name, slot_index)
        with self.lock:
            if slot not in self.slots and slot not in self.ingress:
                self.ingress[slot] = self.clock() + INGRESS_TIMEOUT
                self.assemblers[slot] = LineAssembler()

    def _send(self, slot, text, c=None):
        if not slot: return False
        text = text.rstrip('\n')
        q = self.queues.setdefault(slot, [])
        if not q and self._hook('pending', *slot) < PENDING_LIMIT:
            if self._hook('send_line', *slot, text): return True
        if len(q) >= MAX_QUEUE_LINES or sum(len(s.encode('utf-8')) for s in q) + len(text.encode('utf-8')) > MAX_QUEUE_BYTES:
            if c and c.state != 'closed':
                self._finish(c, 'overflow', notify_other=True, source=slot)
            return False
        q.append(text)
        return True

    def _start(self, c, next_call):
        if not self._hook('resolve_port', next_call): return 'no_port'
        if c.state == 'closed': return 'closed'
        slot = self._hook('start_link', c, 'down', next_call)
        if not slot: return 'busy'
        slot = tuple(slot)
        if c.state == 'closed':
            self._hook('close_link', *slot, 'closed'); return 'closed'
        if slot in self.slots or slot in self.ingress:
            return 'busy'
        c.downstream = slot; self._bind(slot, c)
        return ''

    def start_call(self, target, intermediates):
        with self.lock:
            try:
                dst = _call(target); src = _call(self.app.cfg.local_call)
                hops = tuple(_call(h) for h in intermediates)
                if len(hops) > 16 or len(set((src,) + hops + (dst,))) != len(hops) + 2: raise ValueError()
            except (ValueError, TypeError): return {'ok': False, 'error': 'bad_request'}
            sid = new_sid()
            while sid in self.circuits or sid in self.closed: sid = new_sid()
            now = self.clock(); c = RelayCircuit(sid, 'caller', src, dst, hops, created=now, deadline=now+SETUP_TIMEOUT)
            self.circuits[sid] = c
            error = self._start(c, hops[0] if hops else dst)
            if error:
                self._finish(c, error, endpoint=False)
                return {'ok': False, 'error': error}
            return {'ok': True, 'sid': sid, 'port': c.downstream[0], 'slot': c.downstream[1], 'circuit': c}

    def _endpoint(self, c, event, reason=''):
        slot = c.downstream if c.role == 'caller' else c.upstream
        peer = c.dst if c.role == 'caller' else c.src
        info = {'role': c.role, 'peer': peer, 'port': slot[0] if slot else '', 'slot': slot[1] if slot else -1}
        if event != 'connected': info['reason'] = reason
        if event == 'closed': info['was_active'] = True
        self._hook('endpoint', c, event, info)

    def _finish(self, c, reason, notify_other=False, source=(), endpoint=True, close_message=False):
        if c.state == 'closed': return
        active = c.state == 'active'; c.state = 'closed'; c.closed_at = self.clock()
        self.closed[c.sid] = c.closed_at; self.circuits.pop(c.sid, None); self._opened.discard(c.sid)
        for slot in (c.upstream, c.downstream):
            if slot: self.slots.pop(slot, None); self.ingress.pop(slot, None)
        if notify_other:
            other = c.downstream if source == c.upstream else c.upstream
            if other:
                msg = encode_close(c.sid) if source == c.upstream or close_message or (active and c.role != 'transit') else encode_fail(c.sid, reason if _REASON.fullmatch(reason) else 'closed')
                self._send(other, msg)
        for slot in (c.upstream, c.downstream):
            if slot:
                self.queues.pop(slot, None); self.assemblers.pop(slot, None)
                self._hook('close_link', *slot, reason)
        if endpoint and c.role != 'transit': self._endpoint(c, 'closed' if active else 'failed', reason)

    def on_link_state(self, port_name, slot_index, state, info):
        slot = (port_name, slot_index)
        with self.lock:
            c = self.slots.get(slot)
            if state == 'connected' and c and c.state == 'opening' and slot == c.downstream and c.sid not in self._opened:
                self._opened.add(c.sid)
                self._send(slot, encode_open(c.sid, c.src, c.dst, c.hops), c)
            elif state == 'disconnected':
                if c:
                    self._finish(c, 'closed', True, slot)
                elif slot in self.ingress or slot in self.assemblers or slot in self.queues:
                    self.ingress.pop(slot, None); self.assemblers.pop(slot, None)
                    self.queues.pop(slot, None)
                    self._hook('close_link', *slot, 'closed')

    def _reject(self, slot, sid, reason):
        self._send(slot, encode_fail(sid, reason))
        self.ingress.pop(slot, None); self.assemblers.pop(slot, None); self.queues.pop(slot, None)
        self._hook('close_link', *slot, reason)

    def _open(self, slot, m):
        existing = self.circuits.get(m.sid)
        if existing:
            if slot == existing.upstream and (m.src, m.dst) == (existing.src, existing.dst): return
            self._reject(slot, m.sid, 'duplicate'); return
        if m.sid in self.closed: return
        if slot not in self.ingress: return
        local = _call(self.app.cfg.local_call)
        def matches(call): return call == local or ('-' not in call and call == local.split('-')[0])
        if len(set((m.src,) + m.hops + (m.dst,))) != len(m.hops) + 2:
            self._reject(slot, m.sid, 'loop'); return
        if m.hops:
            if not matches(m.hops[0]): self._reject(slot, m.sid, 'bad_request'); return
            rest = m.hops[1:]
            if any(matches(x) for x in (m.src, m.dst) + rest): self._reject(slot, m.sid, 'loop'); return
            role = 'transit'
        else:
            alias = False
            try: alias = self.app.cfg.getbool('ax25', 'chat_base_alias', False)
            except (AttributeError, TypeError): pass
            if m.dst != local and not (alias and m.dst == local.split('-')[0]):
                self._reject(slot, m.sid, 'bad_request'); return
            rest = (); role = 'target'
        now = self.clock(); c = RelayCircuit(m.sid, role, m.src, m.dst, rest, created=now, deadline=now+SETUP_TIMEOUT, upstream=slot)
        self.ingress.pop(slot, None); self.circuits[c.sid] = c; self._bind(slot, c)
        if role == 'transit':
            error = self._start(c, rest[0] if rest else m.dst)
            if error: self._finish(c, error, True)
        else:
            sent = self._send(slot, encode_ok(c.sid, local), c)
            if sent and c.state == 'opening':
                c.state = 'active'
                self._endpoint(c, 'connected')

    def _message(self, slot, m):
        if m.kind == 'OPEN': self._open(slot, m); return
        c = self.slots.get(slot)
        if not c or c.sid != m.sid or c.state == 'closed': return
        other = c.downstream if slot == c.upstream else c.upstream
        if m.kind == 'OK':
            if c.state != 'opening' or slot != c.downstream: return
            c.state = 'active'
            if c.role == 'transit': self._send(other, encode_ok(c.sid, m.host), c)
            else: self._endpoint(c, 'connected')
        elif m.kind == 'FAIL':
            if c.role == 'transit' and other: self._send(other, encode_fail(c.sid, m.reason))
            self._finish(c, m.reason)
        elif m.kind == 'CLOSE': self._finish(c, 'closed', True, slot, close_message=True)
        elif m.kind == 'DATA' and c.state == 'active':
            if c.role == 'transit': self._send(other, encode_data(c.sid, m.data), c)
            else: self._hook('deliver', c, *slot, m.data)

    def on_link_data(self, port_name, slot_index, data):
        slot = (port_name, slot_index)
        with self.lock:
            assembler = self.assemblers.get(slot)
            if not assembler: return
            try: lines = assembler.feed(data)
            except (RelayLineError, TypeError):
                c = self.slots.get(slot)
                if c: self._finish(c, 'bad_request', True, slot)
                else:
                    self.ingress.pop(slot, None); self.assemblers.pop(slot, None); self._hook('close_link', *slot, 'bad_request')
                return
            for line in lines:
                m = parse_line(line)
                if m: self._message(slot, m)

    def send_from_endpoint(self, port_name, slot_index, line):
        slot = (port_name, slot_index)
        with self.lock:
            c = self.slots.get(slot)
            if not c or c.role == 'transit' or c.state != 'active' or not valid_data_line(line): return False
            return self._send(slot, encode_data(c.sid, line), c)

    def disconnect_slot(self, port_name, slot_index):
        slot = (port_name, slot_index)
        with self.lock:
            c = self.slots.get(slot)
            if c:
                for s in (c.upstream, c.downstream):
                    if s: self._send(s, encode_close(c.sid))
                self._finish(c, 'manual')
            elif slot in self.ingress:
                self.ingress.pop(slot, None); self.assemblers.pop(slot, None); self._hook('close_link', *slot, 'manual')

    def circuit_for_slot(self, port_name, slot_index):
        with self.lock: return self.slots.get((port_name, slot_index))
    def peer_for_slot(self, port_name, slot_index):
        with self.lock:
            c = self.slots.get((port_name, slot_index))
            return c.dst if c and c.role == 'caller' else c.src if c and c.role == 'target' else ''
    def is_relay_slot(self, port_name, slot_index):
        with self.lock: return (port_name, slot_index) in self.slots or (port_name, slot_index) in self.ingress
    def tick(self, now=None):
        with self.lock:
            now = self.clock() if now is None else now
            for slot, deadline in list(self.ingress.items()):
                if now > deadline:
                    self.ingress.pop(slot, None); self.assemblers.pop(slot, None); self._hook('close_link', *slot, 'timeout')
            for c in list(self.circuits.values()):
                if c.state == 'opening' and now > c.deadline: self._finish(c, 'timeout', True)
            for sid, when in list(self.closed.items()):
                if now - when > CLOSED_CACHE_S: self.closed.pop(sid, None)
            for slot, q in list(self.queues.items()):
                while q and self._hook('pending', *slot) < PENDING_LIMIT:
                    if not self._hook('send_line', *slot, q[0]): break
                    q.pop(0)
    def shutdown(self):
        with self.lock:
            for c in list(self.circuits.values()): self._finish(c, 'closed', endpoint=False)
            for slot in list(self.ingress):
                self.ingress.pop(slot, None); self.assemblers.pop(slot, None); self._hook('close_link', *slot, 'closed')
