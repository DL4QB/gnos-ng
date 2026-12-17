"""Zugriff auf die HiDrive-Freigabe des Entwicklers (nur lesen).

Die Freigabe ist oeffentlich: ein Token wird ueber ``POST /api/share/token``
geholt und fuer die uebrigen Aufrufe im ``Authorization: Bearer``-Header
mitgeschickt.  Das Token wird gecacht und erst kurz vor Ablauf neu geholt.

Namen in den Antworten sind URL-kodiert (``unquote``), Pfad-Parameter werden
mit ``urllib.parse.urlencode`` kodiert.  ``api`` ist ueberschreibbar, damit
Tests einen lokalen Nachbau benutzen koennen; ``http://`` ist nur fuer
``127.0.0.1``/``localhost`` erlaubt (Tests), sonst immer HTTPS mit
Zertifikatspruefung.
"""

from __future__ import annotations

import http.client
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

from .version import parse_version

PLATFORM_FOLDERS = {"linux": "GNOS Linux", "windows": "GNOS Windows"}

DOWNLOAD_RESUMES = 5
RESUME_PAUSE = 2.0
_CHUNK = 64 * 1024
_TOKEN_MARGIN = 30.0  # Sekunden vor Ablauf neu holen


def archive_name(platform, version):
    """Dateiname des Archivs fuer Plattform + Version."""
    if platform == "linux":
        return f"gnos-ng-install-{version}.tar.gz"
    if platform == "windows":
        return f"gnos-ng-windows-portable-{version}.zip"
    raise ValueError(f"unknown platform: {platform!r}")


def _is_cert_error(exc):
    """True, wenn ein URLError auf eine fehlgeschlagene Zertifikatspruefung zurueckgeht."""
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, ssl.SSLCertVerificationError)


_roots_lock = threading.Lock()
_roots_tried = set()


def warm_windows_roots(url, timeout=25):
    """Windows laedt fehlende Stammzertifikate erst nach, wenn ein Windows-eigener
    Abruf sie braucht; Python sieht nur den lokalen Speicher. Einmal je Host
    einen verdeckten PowerShell-Abruf ausloesen.  Die Pruefung selbst bleibt
    unveraendert an.  Rueckgabe True, wenn der Versuch gelaufen ist."""
    if sys.platform != "win32":
        return False
    host = urllib.parse.urlsplit(url).hostname or ""
    if not host:
        return False
    with _roots_lock:
        if host in _roots_tried:
            return False
        _roots_tried.add(host)
    target = "https://%s/" % host
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
           "try { Invoke-WebRequest -UseBasicParsing -Method Head -TimeoutSec 20 "
           "-Uri '%s' | Out-Null } catch { }" % target.replace("'", "")]
    try:
        subprocess.run(cmd, timeout=timeout, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return False
    return True


@dataclass(frozen=True)
class Release:
    """Ein veroeffentlichtes Paket (HiDrive oder GitHub)."""

    version: str
    platform: str
    folder: str          # voller Pfad <root>/<Plattform>/<version> (HiDrive)
    archive: str
    archive_size: int
    sums: str = "SHA256SUMS"
    sig: str = "SHA256SUMS.sig"
    origin: str = "hidrive"  # "hidrive" oder "github"
    assets: dict = field(default_factory=dict, compare=False)


class SourceError(Exception):
    """Fehler beim Zugriff auf die HiDrive-Freigabe."""


class HiDriveSource:
    """Nur lesender Zugriff auf die Release-Freigabe."""

    origin = "hidrive"

    def __init__(self, share_id, root="/", api="https://my.hidrive.com/api",
                 timeout=30.0, user_agent="gnos-ng-updater", log=None):
        self.share_id = share_id
        self.root = self._normalize_root(root)
        self.api = api.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent
        self.log = log
        self._token = None  # (token, expires_at)
        self._token_lock = threading.Lock()

    # -- Logging -------------------------------------------------------
    def _info(self, msg, *args):
        if self.log is not None:
            self.log.info("update[hidrive] " + msg, *args)

    def _warning(self, msg, *args):
        if self.log is not None:
            self.log.warning("update[hidrive] " + msg, *args)

    # -- Pfade ---------------------------------------------------------
    @staticmethod
    def _normalize_root(root):
        root = (root or "").strip()
        if not root:
            return "/"
        return "/" + root.strip("/")

    def _join(self, base, name):
        if base == "/":
            return "/" + name
        return base + "/" + name

    def _folder(self, platform, version):
        base = self._join(self.root, PLATFORM_FOLDERS[platform])
        return self._join(base, version)

    # -- HTTPS/HTTP ----------------------------------------------------
    def _ssl_context(self):
        if self.api.startswith("http://"):
            # Nur lokale Testadressen; alles andere muss HTTPS sein.
            if (self.api.startswith("http://127.0.0.1")
                    or self.api.startswith("http://localhost")):
                return None
            raise SourceError("insecure api url")
        return ssl.create_default_context()

    # -- Token ---------------------------------------------------------
    def _fetch_token(self):
        url = self.api + "/share/token"
        data = urllib.parse.urlencode({"id": self.share_id}).encode("ascii")
        headers = {"Content-Type": "application/x-www-form-urlencoded",
                   "User-Agent": self.user_agent}
        req = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST")
        try:
            try:
                with urllib.request.urlopen(req, timeout=self.timeout,
                                            context=self._ssl_context()) as resp:
                    body = resp.read()
            except urllib.error.URLError as exc:
                # Windows: fehlendes Stammzertifikat nachladen lassen, dann
                # einmal mit frischem Kontext (liest den Speicher neu) wiederholen
                if (isinstance(exc, urllib.error.HTTPError) or not _is_cert_error(exc)
                        or not warm_windows_roots(url)):
                    raise
                with urllib.request.urlopen(req, timeout=self.timeout,
                                            context=self._ssl_context()) as resp:
                    body = resp.read()
        except urllib.error.HTTPError as exc:
            raise SourceError("token request failed (HTTP %d)" % exc.code) from exc
        except urllib.error.URLError as exc:
            if _is_cert_error(exc):
                raise SourceError("certificate check failed (%s)"
                                  % (getattr(exc.reason, "verify_message", "") or "TLS")) from exc
            raise SourceError("network error") from exc
        except (TimeoutError, OSError) as exc:
            raise SourceError("network error") from exc
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceError("invalid token response") from exc
        token = payload.get("access_token")
        if not token:
            raise SourceError("token missing")
        try:
            expires_in = int(payload.get("expires_in", 3600))
        except (TypeError, ValueError):
            expires_in = 3600
        return token, expires_in

    def _get_token(self, force=False):
        with self._token_lock:
            if not force and self._token is not None:
                token, expires_at = self._token
                if time.time() < expires_at:
                    return token
            token, expires_in = self._fetch_token()
            self._token = (token, time.time() + expires_in - _TOKEN_MARGIN)
            return token

    # -- HTTP-Helfer ---------------------------------------------------
    def _api_get(self, path, headers=None):
        """GET auf die API; bei HTTP 401 wird das Token einmal neu geholt."""
        hdrs = {"User-Agent": self.user_agent}
        if headers:
            hdrs.update(headers)
        for attempt in (0, 1):
            token = self._get_token(force=(attempt == 1))
            context = self._ssl_context()          # nach dem Token: Speicher ggf. neu
            hdrs["Authorization"] = "Bearer " + token
            req = urllib.request.Request(self.api + path, headers=hdrs)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout,
                                            context=context) as resp:
                    return resp.status, resp.read()
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0:
                    continue
                return exc.code, exc.read()
            except urllib.error.URLError as exc:
                raise SourceError("network error") from exc
            except (TimeoutError, OSError) as exc:
                raise SourceError("network error") from exc
        raise SourceError("unauthorized")

    def _list_dir(self, folder):
        query = urllib.parse.urlencode({
            "path": folder,
            "members": "all",
            "fields": "members.name,members.size,members.type",
        })
        status, body = self._api_get("/dir?" + query)
        if status != 200:
            raise SourceError("list failed")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceError("invalid response") from exc
        members = payload.get("members") or []
        result = []
        for item in members:
            if not isinstance(item, dict):
                continue
            name = item.get("name")
            if name is None:
                continue
            name = urllib.parse.unquote(str(name))
            try:
                size = int(item.get("size", 0))
            except (TypeError, ValueError):
                size = 0
            result.append((name, item.get("type"), size))
        return result

    # -- oeffentliche Methoden ----------------------------------------
    def list_releases(self, platform):
        """Alle gueltigen Releases der Plattform, absteigend sortiert."""
        if platform not in PLATFORM_FOLDERS:
            return []
        start = time.monotonic()
        base = self._join(self.root, PLATFORM_FOLDERS[platform])
        releases = []
        for name, mtype, _size in self._list_dir(base):
            if mtype != "dir" or parse_version(name) is None:
                continue
            folder = self._join(base, name)
            entries = self._list_dir(folder)
            files = {n: (t, s) for n, t, s in entries}
            archive = archive_name(platform, name)
            arch = files.get(archive)
            if arch is None or arch[0] != "file" or arch[1] <= 0:
                continue
            sums = files.get("SHA256SUMS")
            sig = files.get("SHA256SUMS.sig")
            if sums is None or sums[0] != "file" or sums[1] <= 0:
                continue
            if sig is None or sig[0] != "file" or sig[1] <= 0:
                continue
            releases.append(Release(
                version=name, platform=platform, folder=folder,
                archive=archive, archive_size=arch[1],
                origin="hidrive"))
        releases.sort(key=lambda r: parse_version(r.version), reverse=True)
        highest = releases[0].version if releases else None
        self._info("list_releases: %d release(s), highest %s (%.2fs)",
                   len(releases), highest, time.monotonic() - start)
        return releases

    def latest(self, platform):
        releases = self.list_releases(platform)
        return releases[0] if releases else None

    def fetch_small(self, release, name, limit=1_000_000):
        """Kleine Datei (SHA256SUMS, Signatur) komplett laden."""
        path = self._join(release.folder, name)
        query = urllib.parse.urlencode({"path": path})
        status, body = self._api_get("/file?" + query)
        if status != 200:
            raise SourceError("file request failed")
        if len(body) > limit:
            raise SourceError("file too large")
        return body

    def download(self, release, dest_dir, progress=None, cancel=None, on_retry=None):
        """Archiv laden (mit Fortsetzen) und unter ``dest_dir`` ablegen."""
        dest_dir = Path(dest_dir)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / release.archive
        part = dest_dir / (release.archive + ".part")
        start_time = time.monotonic()
        self._info("download start: %s (%d bytes)", release.archive,
                   release.archive_size)

        # Bereits fertig vorhanden -> nichts laden.
        if target.is_file() and target.stat().st_size == release.archive_size:
            if progress is not None:
                progress(release.archive_size, release.archive_size)
            self._info("download done: %s (%d bytes, %.2fs, 0 resume(s))",
                       release.archive, release.archive_size,
                       time.monotonic() - start_time)
            return target

        have = 0
        if part.is_file():
            have = part.stat().st_size
            if have == release.archive_size:
                os.replace(part, target)
                if progress is not None:
                    progress(release.archive_size, release.archive_size)
                self._info("download done: %s (%d bytes, %.2fs, 0 resume(s))",
                           release.archive, release.archive_size,
                           time.monotonic() - start_time)
                return target
            if have > release.archive_size:
                have = 0
                part.unlink()

        path = self._join(release.folder, release.archive)
        query = urllib.parse.urlencode({"path": path})
        url = self.api + "/file?" + query
        context = self._ssl_context()

        done = have
        total = release.archive_size
        last_progress = time.monotonic()

        def _open():
            for attempt in (0, 1):
                token = self._get_token(force=(attempt == 1))
                context = self._ssl_context()
                headers = {"User-Agent": self.user_agent,
                           "Authorization": "Bearer " + token}
                if done > 0:
                    headers["Range"] = "bytes=%d-" % done
                req = urllib.request.Request(url, headers=headers)
                try:
                    return urllib.request.urlopen(req, timeout=self.timeout,
                                                  context=context)
                except urllib.error.HTTPError as exc:
                    if exc.code == 401 and attempt == 0:
                        continue
                    raise SourceError(
                        "download failed (HTTP %d)" % exc.code) from exc
                except urllib.error.URLError as exc:
                    raise SourceError("network error") from exc
                except (TimeoutError, OSError) as exc:
                    raise SourceError("network error") from exc
            raise SourceError("unauthorized")

        # Abriss mitten im Strom (Zeitueberschreitung, Verbindung zu frueh
        # zu): an derselben Stelle per Range weitermachen, nicht neu pruefen
        resumes = 0
        while True:
            try:
                resp = _open()
                with resp:
                    status = resp.status
                    if status == 206:
                        mode = "ab"
                    elif status == 200:
                        done = 0
                        mode = "wb"
                    else:
                        raise SourceError("download failed (HTTP %d)" % status)
                    with open(part, mode) as out:
                        while True:
                            if cancel is not None and cancel.is_set():
                                raise SourceError("cancelled")
                            chunk = resp.read(_CHUNK)
                            if not chunk:
                                break
                            out.write(chunk)
                            done += len(chunk)
                            now = time.monotonic()
                            if progress is not None and now - last_progress >= 0.25:
                                progress(done, total)
                                last_progress = now
            except (SourceError, TimeoutError, OSError, http.client.HTTPException) as exc:
                cause = exc.__cause__ if isinstance(exc, SourceError) else exc
                if isinstance(cause, urllib.error.HTTPError) and cause.code == 416:
                    break                      # Server hat nicht mehr: Groesse pruefen
                if isinstance(exc, SourceError) and (
                        cause is None or isinstance(cause, urllib.error.HTTPError)
                        or not isinstance(cause, (TimeoutError, OSError,
                                                  http.client.HTTPException))):
                    self._warning("download failed: %s (%r)", exc, exc.__cause__)
                    raise
                if resumes >= DOWNLOAD_RESUMES:
                    self._warning("download failed: %s (%r)", exc, exc.__cause__)
                    if isinstance(exc, SourceError):
                        raise
                    raise SourceError("network error") from exc
            else:
                if done >= total:
                    break
                if resumes >= DOWNLOAD_RESUMES:
                    self._warning("download incomplete after %d resume(s)", resumes)
                    raise SourceError("network error")    # .part bleibt zum Fortsetzen
            resumes += 1
            if part.is_file():
                done = part.stat().st_size
            if on_retry is not None:
                try:
                    on_retry(resumes, DOWNLOAD_RESUMES, done)
                except Exception:
                    pass
            time.sleep(RESUME_PAUSE * resumes)

        if done != total:
            self._warning("download size mismatch for %s (%d != %d)",
                          release.archive, done, total)
            try:
                part.unlink()
            except OSError:
                pass
            raise SourceError("size mismatch")

        os.replace(part, target)
        if progress is not None:
            progress(total, total)
        self._info("download done: %s (%d bytes, %.2fs, %d resume(s))",
                   release.archive, total, time.monotonic() - start_time, resumes)
        return target
