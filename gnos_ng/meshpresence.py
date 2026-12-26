"""MeshCom-Serverlisten: wer ist im MeshCom-Netz online?

Die MeshCom-Server (z. B. https://meshcom.oevsv.at/ und
http://meshcom.hamnet.network/) liefern seit Server 4.40 unter
``nodes.json`` alle Knoten mit dem Zeitpunkt ihres letzten Pakets als
Unix-Epoch (``generated`` und ``list[].time``).  Aeltere Server haben nur
``nodes.html`` (Spalte ``LASTTIME``).  gnos fragt die Listen in festen
Abstaenden ab (Standard 30 min) und nutzt sie als dritte Quelle fuer die
Mail-Zustellung per MeshCom-DM: Eine entfernte Station, die weder auf HF
noch im UDP-Strom des eigenen Knotens gehoert wurde, ist ueber das
Internet-Gateway des Knotens trotzdem erreichbar, wenn sie laut Serverliste
kuerzlich aktiv war.  So wird nicht blind an ausgeschaltete Stationen
gesendet.  Die Listen ruft nur die Mailserver-Zentrale ab (``hub_mode`` in
``app._start_mesh_presence``).

Die JSON-Schnittstelle ist ein undokumentiertes Dashboard-Internum; HTML
dient nur als Rueckfall fuer aeltere Server.  Beim HTML werden die Spalten
``LASTTIME`` und ``CALL`` (per Kopfzeile gesucht) sowie die Serverzeit aus
``REGISTERED (...)`` oder ``license check omitted (...)`` gelesen; das Alter
eines Eintrags ergibt sich als Serverzeit minus ``LASTTIME`` und ist damit
unabhaengig von der Zeitzone.
"""
from __future__ import annotations

import html
import json
import math
import re
import ssl
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Callable, Optional

_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S | re.I)
_CELL_RE = re.compile(r"<t[hd][^>]*>(.*?)</t[hd]>", re.S | re.I)
_TAG_RE = re.compile(r"<[^>]+>")
_STAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2}:\d{2})")
_REF_RE = re.compile(
    r"(?:REGISTERED|license check omitted)[^<]*?(\d{4}-\d{2}-\d{2})\s+(\d{1,2}:\d{2}:\d{2})",
    re.I)
_CALL_RE = re.compile(r"^[A-Z0-9]{1,6}(-\d{1,2})?$")

# Je Liste Alternativen mit "|": die erste erreichbare gilt.  Die JSON-Endpunkte
# der neuen Server sind kleiner/robuster als die HTML-Tabelle; DL bietet kein
# HTTPS an, deshalb Hostname und Direkt-IP als HTTP-Alternativen.
DEFAULT_URLS = (
    "https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, "
    "http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json"
)


def _cells(row: str) -> list[str]:
    return [html.unescape(_TAG_RE.sub("", c)).replace("\xa0", " ").strip()
            for c in _CELL_RE.findall(row)]


def _stamp(text: str) -> Optional[datetime]:
    m = _STAMP_RE.search(text or "")
    if not m:
        return None
    try:
        return datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def parse_nodes_html(text: str) -> tuple[Optional[datetime], dict[str, datetime]]:
    """Liefert (Serverzeit, {RUFZEICHEN: letzte Aktivitaet}) einer nodes.html.

    Wirft ``ValueError``, wenn die Tabelle nicht erkannt wird (Seite
    geaendert oder keine Knotenliste).
    """
    ref = None
    m = _REF_RE.search(html.unescape(_TAG_RE.sub(" ", text)))
    if m:
        ref = _stamp(f"{m.group(1)} {m.group(2)}")
    col_time = col_call = None
    nodes: dict[str, datetime] = {}
    for row in _ROW_RE.findall(text):
        cells = _cells(row)
        if col_call is None:
            upper = [c.upper() for c in cells]
            if "LASTTIME" in upper and "CALL" in upper:
                col_time, col_call = upper.index("LASTTIME"), upper.index("CALL")
            continue
        if len(cells) <= max(col_time, col_call):
            continue
        call = cells[col_call].upper()
        if not _CALL_RE.match(call):
            continue
        ts = _stamp(cells[col_time])
        if ts is None:
            continue
        if call not in nodes or ts > nodes[call]:
            nodes[call] = ts
    if col_call is None:
        raise ValueError("no node table (columns LASTTIME/CALL) found")
    return ref, nodes


def _epoch(value) -> Optional[float]:
    """Endliche, positive Unix-Epoch-Zahl oder None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        return None
    return number


def parse_nodes_json(text: str) -> tuple[Optional[datetime], dict[str, datetime]]:
    """Liefert (Serverzeit, {RUFZEICHEN: letzte Aktivitaet}) einer nodes.json.

    Top-Level ``generated`` und ``list[].time`` sind Unix-Epoch-Sekunden.
    Fehlt ``generated`` (oder ist es ungueltig), bleibt die Serverzeit None;
    der Aufrufer nimmt dann die lokale Abrufzeit.  Ungueltige Zeilen werden
    uebersprungen, bei doppelten Rufzeichen gewinnt der juengste Zeitpunkt.
    Wirft ``ValueError``, wenn keine Knotenliste erkannt wird.
    """
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        raise ValueError("no node list in JSON (list missing)")
    generated = _epoch(data.get("generated"))
    ref = None
    if generated is not None:
        try:
            ref = datetime.fromtimestamp(generated)
        except (OverflowError, OSError, ValueError):
            ref = None
    nodes: dict[str, datetime] = {}
    for row in data["list"]:
        if not isinstance(row, dict):
            continue
        call = str(row.get("call", "")).strip().upper()
        if not _CALL_RE.match(call):
            continue
        stamp = _epoch(row.get("time"))
        if stamp is None:
            continue
        try:
            ts = datetime.fromtimestamp(stamp)
        except (OverflowError, OSError, ValueError):
            continue
        if call not in nodes or ts > nodes[call]:
            nodes[call] = ts
    if not nodes:
        raise ValueError("list is empty")
    return ref, nodes


def parse_nodes(text: str) -> tuple[Optional[datetime], dict[str, datetime]]:
    """Erkennt das Format (JSON oder HTML) am Inhalt."""
    if (text or "").lstrip().startswith("{"):
        return parse_nodes_json(text)
    return parse_nodes_html(text)


def normalize_url(url: str) -> str:
    """Basisadresse -> Knotenliste (``https://host/`` -> ``https://host/nodes.json``).
    Ohne Schema wird https angenommen (siehe ``expand_url``)."""
    url = url.strip()
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    path = parts.path or "/"
    if path.endswith("/"):
        path += "nodes.json"
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path, parts.query, ""))


def _html_fallback_url(url: str) -> Optional[str]:
    """``.../nodes.json`` -> ``.../nodes.html`` fuer aeltere Server, sonst None."""
    if url.lower().endswith("/nodes.json"):
        return url[:-len("nodes.json")] + "nodes.html"
    return None


def expand_url(url: str) -> list[str]:
    """Adresse ohne Schema -> erst https, dann http; sonst unveraendert."""
    url = url.strip()
    if not url:
        return []
    if "://" in url:
        return [normalize_url(url)]
    secure = normalize_url("https://" + url)
    return [secure, "http://" + secure[len("https://"):]]


def parse_urls(value: str) -> list[list[str]]:
    """``presence_urls`` -> Listen, je Liste die Alternativen in Reihenfolge.

    Listen trennt ein Komma (oder Leerraum), Alternativen derselben Liste
    ein ``|``: ``https://a/nodes.html | http://a/nodes.html, b.example``.
    """
    groups: list[list[str]] = []
    for chunk in re.split(r"[,;\n]+", value or ""):
        parts = chunk.split("|") if "|" in chunk else chunk.split()
        if "|" in chunk:
            alts: list[str] = []
            for part in parts:
                for url in expand_url(part):
                    if url not in alts:
                        alts.append(url)
            cand = [alts] if alts else []
        else:
            cand = [expand_url(part) for part in parts if part.strip()]
        for alts in cand:
            if alts and alts not in groups:
                groups.append(alts)
    return groups


def _http_get(url: str, timeout: float, user_agent: str) -> str:
    scheme = urllib.parse.urlsplit(url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("presence lookup requires HTTP or HTTPS")
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    if scheme == "https":
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()) as resp:
            if urllib.parse.urlsplit(resp.geturl()).scheme.lower() != "https":
                raise ValueError("unverified presence redirect")
            data = resp.read(8 * 1024 * 1024)
            charset = resp.headers.get_content_charset() or "utf-8"
    else:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if urllib.parse.urlsplit(resp.geturl()).scheme.lower() not in ("http", "https"):
                raise ValueError("unverified presence redirect")
            data = resp.read(8 * 1024 * 1024)
            charset = resp.headers.get_content_charset() or "utf-8"
    return data.decode(charset, "replace")


class PresenceList:
    """Periodisch abgefragte MeshCom-Serverlisten.

    ``on_status(url, ok, detail)`` wird bei jedem Wechsel zwischen
    erreichbar/nicht erreichbar einer Liste aufgerufen (auch beim ersten
    Abruf), damit die Oberflaeche einen Hinweis zeigen kann.
    """

    def __init__(self, urls, interval: float = 1800.0,
                 timeout: float = 20.0, user_agent: str = "gnos-ng",
                 on_status: Optional[Callable[[str, bool, str], None]] = None,
                 logger=None,
                 fetch: Optional[Callable[[str], str]] = None) -> None:
        # Je Liste die Alternativen; eine einzelne Adresse ist eine Liste
        # ohne Alternative.
        self.groups: list[list[str]] = [[u] if isinstance(u, str) else list(u) for u in urls]
        self.urls = [g[0] for g in self.groups]     # Kennung je Liste (erste Adresse)
        self._preferred: dict[str, str] = {}        # Liste -> zuletzt erreichbare Adresse
        self._source: dict[str, str] = {}           # Liste -> Host der genutzten Adresse
        self.interval = max(60.0, float(interval))
        self.timeout = timeout
        self.user_agent = user_agent
        self.on_status = on_status
        self.log = logger
        self._fetch = fetch or (lambda u: _http_get(u, self.timeout, self.user_agent))
        self._lock = threading.Lock()
        # url -> {CALL: Zeitpunkt (epoch) der letzten Aktivitaet}
        self._seen: dict[str, dict[str, float]] = {}
        # url -> (ok, detail, zeitpunkt des letzten Abrufs)
        self.status: dict[str, tuple[bool, str, float]] = {}
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- Abruf ------------------------------------------------------------
    def refresh(self, now: Optional[float] = None) -> None:
        """Alle Listen einmal abrufen (blockiert; im eigenen Thread nutzen)."""
        for group in self.groups:
            key = group[0]
            t = time.time() if now is None else now
            pref = self._preferred.get(key)
            order = ([pref] if pref in group else []) + [u for u in group if u != pref]
            errors = []
            for url in order:
                try:
                    seen = self._load(url, t)
                except Exception as exc:  # Netz, HTTP, TLS, Format
                    errors.append(f"{url}: {str(exc) or exc.__class__.__name__}")
                    continue
                with self._lock:
                    self._seen[key] = seen
                    self._preferred[key] = url
                    self._source[key] = urllib.parse.urlsplit(url).netloc or url
                via = "" if url == key else f" via {url}"
                self._set_status(key, True, f"{len(seen)} nodes{via}", t)
                break
            else:
                self._set_status(key, False, "; ".join(errors)[:400], t)

    def _load(self, url: str, t: float) -> dict[str, float]:
        try:
            text = self._fetch(url)
            ref, nodes = parse_nodes(text)
        except Exception:
            # Aeltere Server kennen nodes.json noch nicht: gleiche Basis als
            # nodes.html versuchen.  Bei expliziten HTML-Adressen gibt es
            # keinen zweiten Versuch.
            fallback = _html_fallback_url(url)
            if fallback is None:
                raise
            text = self._fetch(fallback)
            ref, nodes = parse_nodes_html(text)
        if not nodes:
            raise ValueError("list is empty")
        ref_epoch = ref.timestamp() if ref else None
        seen = {}
        for call, ts in nodes.items():
            if ref_epoch is not None:
                age = max(0.0, ref_epoch - ts.timestamp())
            else:
                # Ohne Serverzeit: Ortszeit des Servers = eigene Ortszeit.
                age = max(0.0, t - ts.timestamp())
            seen[call] = t - age
        return seen

    def _set_status(self, url: str, ok: bool, detail: str, t: float) -> None:
        with self._lock:
            before = self.status.get(url)
            self.status[url] = (ok, detail, t)
        if self.log:
            (self.log.info if ok else self.log.warning)(
                "MeshCom server list %s: %s (%s)", url, "ok" if ok else "ERROR", detail)
        if before is None or before[0] != ok:
            if self.on_status:
                try:
                    self.on_status(url, ok, detail)
                except Exception:
                    if self.log:
                        self.log.exception("MeshCom server list: status")

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, name="mesh-presence",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.refresh()
            except Exception:
                if self.log:
                    self.log.exception("MeshCom server list: fetch")
            self._stop.wait(self.interval)

    # -- Abfrage ----------------------------------------------------------
    def last_seen(self, call: str, max_age: float,
                  now: Optional[float] = None) -> Optional[tuple[str, float, str]]:
        """Zuletzt aktives passendes Rufzeichen innerhalb ``max_age``.

        Wie ``MeshStream.last_heard``: mit SSID genau dieses Rufzeichen,
        ohne SSID das zuletzt aktive mit gleichem Grundrufzeichen.
        Liefert ``(call, zeit, quelle)`` (Quelle = Host der Liste).
        """
        now = time.time() if now is None else now
        want = call.strip().upper()
        if want.endswith("-0"):
            want = want[:-2]
        best = None
        with self._lock:
            for key, seen in self._seen.items():
                src = self._source.get(key) or urllib.parse.urlsplit(key).netloc or key
                for c, ts in seen.items():
                    if now - ts > max_age:
                        continue
                    ok = (c == want) if "-" in want else (c == want or c.split("-")[0] == want)
                    if ok and (best is None or ts > best[1]):
                        best = (c, ts, src)
        return best

    def recent(self, max_age: float,
               now: Optional[float] = None) -> list[tuple[str, float, str]]:
        """Alle Rufzeichen der Listen, die in ``max_age`` aktiv waren
        (neueste zuerst; je Rufzeichen der juengste Eintrag)."""
        now = time.time() if now is None else now
        best: dict[str, tuple[str, float, str]] = {}
        with self._lock:
            for key, seen in self._seen.items():
                src = self._source.get(key) or urllib.parse.urlsplit(key).netloc or key
                for c, ts in seen.items():
                    if now - ts <= max_age and (c not in best or ts > best[c][1]):
                        best[c] = (c, ts, src)
        return sorted(best.values(), key=lambda e: e[1], reverse=True)

    def summary(self) -> list[str]:
        out = []
        with self._lock:
            for group in self.groups:
                key = group[0]
                label = " | ".join(group)
                st = self.status.get(key)
                if st is None:
                    out.append(f"{label}: not fetched yet")
                    continue
                ok, detail, t = st
                when = time.strftime("%H:%M", time.localtime(t))
                out.append(f"{label}: {'ok' if ok else 'NOT REACHABLE'} ({detail}, {when})")
        return out
