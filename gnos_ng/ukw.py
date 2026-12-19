"""Begrenzte, stationsweise Fairness auf gemeinsamem UKW-Kanal."""

from __future__ import annotations

import threading
import time
import re

from . import bcadmin

UKW_PREFIX = "GNOS/1 UKW "
UKW_CONTROLLERS = {"DL4QB", "DB0SEP"}
DEFAULT_LEASE_S = 90
RATE_WINDOW_S = 30.0
RECENT_DEMAND_S = 6.0
MIN_RATE_BYTES = 250
MAX_PACE_MS = 500
MAX_DOWNLINK_PACE_MS = 250
ADJUST_INTERVAL_S = 8.0


def is_controller_call(call: str = "") -> bool:
    """Prueft, ob das Rufzeichen zu den zentralen Steuerstationen gehoert."""
    base = str(call or "").strip().upper().split("-", 1)[0]
    return base in UKW_CONTROLLERS


def should_advertise_capability(peer: str, controller_authorized: bool,
                                modem: str) -> bool:
    """Client meldet UKW-Faehigkeit nur an die Zentrale ueber Direwolf."""
    call = str(peer or "").strip().upper().split("-", 1)[0]
    return (not controller_authorized and call in UKW_CONTROLLERS
            and str(modem or "").strip().lower() == "direwolf")


def client_ignores_control(local_call: str = "",
                           link_local: str = "") -> bool:
    """Zentralen (DL4QB/DB0SEP) uebernehmen niemals Client-Drosselvorgaben.

    Normale Clients mit Mailforwarder DL4QB/DB0SEP werden hiervon explizit
    nicht ausgeschlossen, damit sie von der Zentrale geregelt werden koennen.
    """
    return is_controller_call(local_call) or is_controller_call(link_local)


def compute_client_pace(
    old_pace: int,
    own_rate: int,
    total_rate: int,
    demand_count: int,
    elapsed_since_change: float = ADJUST_INTERVAL_S,
    max_pace: int = MAX_PACE_MS,
) -> int:
    """Berechnet einen sanft steigenden und sauber rueckkehrenden Pace (Uplink/Downlink).

    - Ohne Konkurrenz (``demand_count <= 1``) wird sofort auf 0 geloest.
    - Im fairen Band (0,90..1,15 vom Sollanteil) bleibt der Wert stabil.
    - Bei anhaltender Ueberlastung steigt der Pace schrittweise bis ``max_pace``.
    - Sinkt der eigene Anteil darunter, faehrt der Pace schrittweise zurueck.
    """
    cap = max(50, int(max_pace or MAX_PACE_MS))
    old = max(0, min(cap, int(old_pace or 0)))
    if demand_count <= 1 or total_rate <= 0:
        return 0
    target_rate = total_rate / max(1, demand_count)
    if target_rate <= 0:
        return 0
    ratio = own_rate / target_rate
    if old > 0 and elapsed_since_change < ADJUST_INTERVAL_S:
        return old
    if ratio > 1.15 and total_rate >= MIN_RATE_BYTES and own_rate > 0:
        if old == 0:
            return min(cap, min(150, max(70, int(120 * (ratio - 1.0)))))
        step = min(160, max(60, int(150 * (ratio - 1.0))))
        return min(cap, old + step)
    if ratio < 0.90 and old > 0:
        down = 150 if ratio < 0.60 else 100
        return max(0, old - down)
    return old


def compute_kiss_backoff(
    pace_ms: int,
    base_slottime: int = 20,
    base_persist: int = 35,
) -> tuple[int, int]:
    """Berechnet dynamisches KISS-Backoff (SLOTTIME/PERSIST) bei UKW-Drosselung.

    Da Direwolf keinen KISS-Befehl fuer DWAIT besitzt, weicht ein gedrosselter
    Client ueber laengeres SLOTTIME und geringeres PERSIST zusaetzlich zurueck,
    damit ruhigere/uebersprochene Stationen und der CSL zuerst senden koennen.
    """
    slottime = max(5, min(255, int(base_slottime or 20)))
    persist = max(1, min(255, int(base_persist or 35)))
    pace = max(0, int(pace_ms or 0))
    if pace <= 0:
        return slottime, persist
    extra_slots = max(5, round(pace / 20))
    new_slottime = min(60, slottime + extra_slots)
    new_persist = max(18, persist - round(pace / 33))
    return new_slottime, new_persist


def build_capability(nonce: str, cap_seq: int = 1, pending: int = 0) -> str:
    if not re.fullmatch(r"[0-9a-f]{16}", nonce):
        raise ValueError("bad session nonce")
    cap_seq = max(1, min(2**31 - 1, int(cap_seq)))
    pending = max(0, min(999, int(pending)))
    return f"{UKW_PREFIX}CAP {nonce} {cap_seq} {pending}"


def parse_capability(line: str):
    match = re.fullmatch(r"GNOS/1 UKW CAP ([0-9a-f]{16}) ([1-9][0-9]{0,9}) ([0-9]{1,3})", line.strip())
    return (match.group(1), int(match.group(2)), int(match.group(3))) if match else None


def _command_fields(target: str, nonce: str, seq: int,
                    pace_ms: int, lease_s: int) -> str:
    target = target.strip().upper()
    if not re.fullmatch(r"[A-Z0-9]{1,6}(?:-[0-9]{1,2})?", target):
        raise ValueError("bad target")
    if not re.fullmatch(r"[0-9a-f]{16}", nonce):
        raise ValueError("bad session nonce")
    if not 1 <= int(seq) <= 2**31 - 1:
        raise ValueError("bad sequence")
    if not 0 <= int(pace_ms) <= 500 or not 1 <= int(lease_s) <= 90:
        raise ValueError("bad limit")
    return f"GNOS/1 UKW SET {target} {nonce} {int(seq)} {int(pace_ms)} {int(lease_s)}"


def build_command(secret: bytes, target: str, nonce: str, seq: int,
                  pace_ms: int, lease_s: int = 60) -> str:
    fields = _command_fields(target, nonce, seq, pace_ms, lease_s)
    signature = bcadmin.ed_sign(secret, fields.encode("ascii"))
    import base64
    return f"{fields} {base64.b85encode(signature).decode('ascii')}"


def parse_command(line: str):
    match = re.fullmatch(
        r"GNOS/1 UKW SET ([A-Z0-9]{1,6}(?:-[0-9]{1,2})?) "
        r"([0-9a-f]{16}) ([1-9][0-9]{0,9}) ([0-9]{1,3}) ([0-9]{1,2}) (\S{80})",
        line.strip())
    if not match:
        return None
    target, nonce, seq, pace_ms, lease_s, encoded = match.groups()
    try:
        import base64
        sig = base64.b85decode(encoded.encode("ascii"))
        fields = _command_fields(target, nonce, int(seq), int(pace_ms), int(lease_s))
    except (ValueError, UnicodeError):
        return None
    if not bcadmin.ed_verify(bcadmin.PUBLIC_KEY, fields.encode("ascii"), sig):
        return None
    return target, nonce, int(seq), int(pace_ms), int(lease_s)


class FairScheduler:
    """Airtime-Defizitregler fuer neue I-Frames.

    Der Scheduler gruppiert Links ohne SSID, bewertet Verluste im 60-s-Fenster
    und gibt bei Bedarf einen kleinen Bonus. Steuer- und Wiederholungsframes
    umgehen ihn. Die Zeitanteile werden in geschaetzter Funkzeit gerechnet;
    pro Zuteilung darf eine Station bis zu ``BURST_FRAMES`` Rahmen am Stueck
    senden, bevor auf eine wartende Gegenstation umgeschaltet wird.
    """

    BURST_FRAMES = 3

    def __init__(self, baud: int = 0, enabled: bool = False,
                 clock=time.monotonic, logger=None) -> None:
        self.baud = max(0, int(baud))
        self.enabled = bool(enabled and baud > 0)
        self._clock = clock
        self._logger = logger
        self._lock = threading.Lock()
        self._pending: dict[object, tuple[str, float]] = {}
        self._credits: dict[str, float] = {}
        self._active_station = ""
        self._burst_used = 0
        self._cooldown_until: dict[str, float] = {}
        self._air_end_mono = 0.0
        self._stats: dict[str, dict[str, float]] = {}
        self._comp_active = False
        self._last_comp_log = 0.0

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.enabled = bool(enabled and self.baud > 0)
            if not self.enabled:
                self._pending.clear()

    def note_ack(self, link, frames: int) -> None:
        if frames <= 0:
            return
        station = self._station(link)
        with self._lock:
            if not self.enabled:
                return
            state = self._stats.setdefault(station, self._new_stats())
            state["acked"] += frames
            state["ack_events"].append((self._clock(), frames))

    def note_retry(self, link, frames: int) -> None:
        if frames <= 0:
            return
        station = self._station(link)
        with self._lock:
            if not self.enabled:
                return
            state = self._stats.setdefault(station, self._new_stats())
            state["retries"] += frames
            state["retry_events"].append((self._clock(), frames))

    @staticmethod
    def _new_stats() -> dict:
        return {"frames": 0.0, "airtime": 0.0, "last_grant": 0.0,
                "acked": 0.0, "retries": 0.0,
                "ack_events": [], "retry_events": []}

    @staticmethod
    def _station(link) -> str:
        peer = getattr(link, "peer", None)
        call = str(peer or "").upper().split("-", 1)[0]
        return call or f"LINK-{id(link)}"

    @staticmethod
    def _active_dl_pace(ql, mono_now: float) -> int:
        pace = int(getattr(ql, "_ukw_dl_pace_ms", 0) or 0)
        lease = float(getattr(ql, "_ukw_dl_lease_until", 0.0) or 0.0)
        if pace > 0 and lease > 0.0 and mono_now >= lease:
            ql._ukw_dl_pace_ms = 0
            ql._ukw_dl_lease_until = 0.0
            return 0
        return max(0, min(MAX_DOWNLINK_PACE_MS, pace))

    def _link_can_send(self, ql, station: str, mono_now: float) -> bool:
        if getattr(ql, "state", "connected") != "connected":
            return False
        if getattr(ql, "_peer_busy", False):
            return False
        unacked = getattr(ql, "_unacked", None)
        maxf = getattr(ql, "maxframe", None)
        if unacked is not None and maxf is not None and len(unacked) >= maxf:
            return False
        pace = getattr(ql, "_ukw_pace_ms", 0)
        next_data = getattr(ql, "_ukw_next_data", 0.0)
        if pace and next_data > mono_now:
            return False
        # Inter-Burst-Pause gilt erst vor dem naechsten Burst (nicht mitten im Burst).
        if not (station == self._active_station and 0 < self._burst_used < self.BURST_FRAMES):
            if self._active_dl_pace(ql, mono_now) > 0:
                if mono_now < self._cooldown_until.get(station, 0.0):
                    return False
        return True

    def set_pending(self, link, pending: bool) -> None:
        with self._lock:
            if pending:
                self._pending[link] = (self._station(link), self._clock())
            else:
                self._pending.pop(link, None)
                active = {station for station, _ in self._pending.values()}
                if self._active_station and self._active_station not in active:
                    self._active_station = ""
                    self._burst_used = 0
                if len(active) < 2 and self._comp_active:
                    self._comp_active = False
                    if self._logger is not None:
                        self._logger.info("UKW fairness scheduler: competition ended")
                self._credits = {name: credit for name, credit in self._credits.items()
                                 if name in active}
                self._cooldown_until = {
                    name: ts for name, ts in self._cooldown_until.items()
                    if name in active}

    def _record_grant_airtime(self, link, station: str, frame_bytes: int,
                              mono_now: float, competing: bool, stations: list[str]) -> None:
        now = self._clock()
        airtime = (max(0, int(frame_bytes)) + 26) * 8 / self.baud * 1.15
        self._air_end_mono = max(mono_now, self._air_end_mono) + airtime
        state = self._stats.setdefault(station, self._new_stats())
        state["frames"] += 1
        state["airtime"] += airtime
        state["last_grant"] = now
        if competing:
            self._credits[station] = self._credits.get(station, 0.0) - airtime
        self._burst_used += 1
        dl_pace = self._active_dl_pace(link, mono_now)
        unacked = getattr(link, "_unacked", None)
        maxf = getattr(link, "maxframe", None)
        window_full = (unacked is not None and maxf is not None
                       and len(unacked) + 1 >= maxf)
        queue_empty = not getattr(link, "_sendq", None)
        burst_done = (
            self._burst_used >= self.BURST_FRAMES
            or (competing and self._credits.get(station, 0.0) <= 0.0)
            or window_full
            or queue_empty
        )
        if dl_pace > 0 and burst_done and (not competing or self._burst_used >= 2):
            self._cooldown_until[station] = self._air_end_mono + dl_pace / 1000.0
            if not competing:
                self._active_station = ""
                self._burst_used = 0
        if not competing:
            if burst_done:
                self._active_station = ""
                self._burst_used = 0
            return
        if not self._comp_active or now - self._last_comp_log >= 15.0:
            self._comp_active = True
            self._last_comp_log = now
            if self._logger is not None:
                self._logger.info(
                    "UKW fairness scheduler: active competition (%s), grant=%s",
                    ", ".join(stations), station)

    def allow(self, link, frame_bytes: int) -> bool:
        if not self.enabled:
            return True
        with self._lock:
            for queued_link in list(self._pending):
                if getattr(queued_link, "state", "") != "connected":
                    self._pending.pop(queued_link, None)
            item = self._pending.get(link)
            if item is None:
                return True
            station = item[0]
            mono_now = self._clock()
            stations = sorted({s for s, _ in self._pending.values()})
            if len(stations) < 2:
                if self._comp_active:
                    self._comp_active = False
                    if self._logger is not None:
                        self._logger.info("UKW fairness scheduler: competition ended")
                dl_pace = self._active_dl_pace(link, mono_now)
                if dl_pace <= 0:
                    self._active_station = ""
                    self._burst_used = 0
                    self._cooldown_until.pop(station, None)
                    return True
                if not (station == self._active_station and 0 < self._burst_used < self.BURST_FRAMES):
                    if mono_now < self._cooldown_until.get(station, 0.0):
                        return False
                    self._active_station = station
                    self._burst_used = 0
                self._record_grant_airtime(link, station, frame_bytes, mono_now, False, stations)
                return True
            eligible = sorted({
                q_station
                for q_link, (q_station, _q_at) in self._pending.items()
                if self._link_can_send(q_link, q_station, mono_now)
            })
            if not eligible:
                return False
            if (self._active_station not in eligible
                    or self._burst_used >= self.BURST_FRAMES
                    or self._credits.get(self._active_station, 0.0) <= 0.0):
                self._active_station = ""
                self._burst_used = 0
            if not self._active_station:
                station_costs = {name: [] for name in stations}
                for queued_link, (queued_station, _queued_at) in self._pending.items():
                    paclen = max(32, int(getattr(queued_link, "paclen", frame_bytes)))
                    station_costs[queued_station].append(
                        (paclen + 44) * 8 / self.baud * 1.15)
                # Maximaler Bonus 2:1, abgeleitet aus T1-Wiederholungen gegenueber
                # bestaetigten Frames. Ungeklaerte/offene Frames geben keinen Bonus.
                weights = {}
                for name in stations:
                    stats = self._stats.setdefault(name, self._new_stats())
                    cutoff = self._clock() - 60.0
                    stats["ack_events"][:] = [e for e in stats["ack_events"] if e[0] >= cutoff]
                    stats["retry_events"][:] = [e for e in stats["retry_events"] if e[0] >= cutoff]
                    acked = sum(count for _, count in stats["ack_events"])
                    retries = sum(count for _, count in stats["retry_events"])
                    loss = retries / max(1.0, acked + retries)
                    weights[name] = 1.0 + min(0.5, loss)
                if max(self._credits.get(name, 0.0) for name in eligible) <= 0.0:
                    for name in stations:
                        costs = station_costs.get(name) or [0.5]
                        avg_cost = sum(costs) / len(costs)
                        quantum = weights[name] * self.BURST_FRAMES * avg_cost
                        self._credits[name] = min(
                            quantum * 2.0,
                            self._credits.get(name, 0.0) + quantum)
                self._active_station = min(
                    eligible, key=lambda n: (-self._credits.get(n, 0.0), n))
                self._burst_used = 0
            if station != self._active_station:
                return False
            self._record_grant_airtime(link, station, frame_bytes, mono_now, True, stations)
            return True

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "enabled": self.enabled,
                "waiting_stations": sorted({s for s, _ in self._pending.values()}),
                "stations": {k: {name: value for name, value in v.items()
                                  if not name.endswith("_events")}
                             for k, v in self._stats.items()},
            }
