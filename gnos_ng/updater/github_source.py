"""Zugriff auf GitHub-Releases fuer das Selbst-Update (nur lesen).

GitHub wird zweite, spaeter einzige Quelle fuer Release-Pakete.  Die
Signaturpruefung (``SHA256SUMS`` + ``SHA256SUMS.sig``) bleibt unveraendert
und quellenunabhaengig; hier werden nur Release-Liste, kleine Dateien und
das Archiv geladen.

Kein Token, kein Authorization-Header: Downloads werden zu fremden Hosts
umgeleitet, ein mitgeschickter Bearer wuerde dort abgelehnt.  Weiterleitungen
werden nur auf ``https://`` gefolgt (``http://`` nur fuer 127.0.0.1/localhost,
Tests); alles andere wird abgelehnt.
"""

from __future__ import annotations

import http.client
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .source import (
    DOWNLOAD_RESUMES,
    RESUME_PAUSE,
    Release,
    SourceError,
    _CHUNK,
    _is_cert_error,
    archive_name,
    warm_windows_roots,
)
from .version import parse_version


class _NetworkError(SourceError):
    """Netzfehler; fuer den API-Rueckfall von anderen Fehlern unterscheidbar."""


class _ApiFallback(Exception):
    """Signalisiert: API-Abfrage fehlgeschlagen, Rueckfall ohne API versuchen."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _scheme_ok(url):
    """True, wenn das Schema erlaubt ist (https oder lokales http fuer Tests)."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme == "https":
        return True
    if parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost"):
        return True
    return False


class _GithubRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Folgt Weiterleitungen nur auf erlaubte Schemata."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _scheme_ok(newurl):
            raise SourceError("redirect to disallowed URL")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Folgt Weiterleitungen nicht (fuer ``releases/latest``)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GithubSource:
    """Nur lesender Zugriff auf GitHub-Releases."""

    origin = "github"

    def __init__(self, repo="DL4QB/gnos-ng", api="https://api.github.com",
                 web="https://github.com", timeout=30.0,
                 user_agent="gnos-ng-updater", log=None):
        self.repo = repo
        self.api = api.rstrip("/")
        self.web = web.rstrip("/")
        self.timeout = timeout
        self.user_agent = user_agent
        self.log = log
        self._skipped = []   # (tag, grund) der letzten API-Abfrage, fuer die INFO-Zeile

    # -- Logging -------------------------------------------------------
    def _info(self, msg, *args):
        if self.log is not None:
            self.log.info("update[github] " + msg, *args)

    def _warning(self, msg, *args):
        if self.log is not None:
            self.log.warning("update[github] " + msg, *args)

    def _debug(self, msg, *args):
        if self.log is not None:
            self.log.debug("update[github] " + msg, *args)

    # -- HTTP ----------------------------------------------------------
    def _open_raw(self, url, headers=None, follow_redirect=True):
        """Oeffnet eine Anfrage (Stream); Rueckgabe: Response-Objekt.

        Bei Zertifikatsfehler unter Windows wird einmal ``warm_windows_roots``
        ausgeloest und wiederholt.  HTTPError wird durchgereicht, Netzfehler
        als ``_NetworkError`` gemeldet.
        """
        hdrs = {"User-Agent": self.user_agent}
        if headers:
            hdrs.update(headers)
        req = urllib.request.Request(url, headers=hdrs)
        handler = _GithubRedirectHandler() if follow_redirect else _NoRedirectHandler()
        opener = urllib.request.build_opener(handler)
        try:
            try:
                return opener.open(req, timeout=self.timeout)
            except urllib.error.URLError as exc:
                if (isinstance(exc, urllib.error.HTTPError)
                        or not _is_cert_error(exc)
                        or not warm_windows_roots(url)):
                    raise
                return opener.open(req, timeout=self.timeout)
        except urllib.error.HTTPError:
            raise
        except urllib.error.URLError as exc:
            if _is_cert_error(exc):
                raise SourceError("certificate check failed (%s)"
                                  % (getattr(exc.reason, "verify_message", "") or "TLS")) from exc
            raise _NetworkError("network error") from exc
        except (TimeoutError, OSError) as exc:
            raise _NetworkError("network error") from exc

    def _get(self, url, headers=None):
        """GET mit vollem Body; Rueckgabe ``(status, headers, body)``.

        ``headers`` ist ein dict mit kleingeschriebenen Namen.
        """
        try:
            resp = self._open_raw(url, headers, follow_redirect=True)
        except urllib.error.HTTPError as exc:
            return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read()
        with resp:
            status = resp.status
            resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read()
        return status, resp_headers, body

    def _open_stream(self, url, headers=None):
        """Oeffnet eine Antwort zum Streamen (fuer den Download)."""
        try:
            return self._open_raw(url, headers, follow_redirect=True)
        except urllib.error.HTTPError as exc:
            raise SourceError("download failed (HTTP %d)" % exc.code) from exc

    @staticmethod
    def _display_url(url):
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))

    @staticmethod
    def _rate_limited(headers):
        remaining = headers.get("x-ratelimit-remaining")
        if remaining is not None and str(remaining).strip() == "0":
            return True
        return headers.get("retry-after") is not None

    def _web_url_ok(self, url):
        """True, wenn ``url`` unter ``web`` liegt (gleiches Schema + Host)."""
        base = urllib.parse.urlsplit(self.web)
        parts = urllib.parse.urlsplit(url)
        return (parts.scheme == base.scheme
                and parts.hostname == base.hostname
                and parts.port == base.port)

    def _asset_url(self, release, name):
        if release.assets and name in release.assets:
            return release.assets[name]
        return "%s/%s/releases/download/v%s/%s" % (self.web, self.repo,
                                                   release.version, name)

    # -- API-Liste -----------------------------------------------------
    def _list_api(self, platform):
        url = "%s/repos/%s/releases?per_page=30" % (self.api, self.repo)
        headers = {"Accept": "application/vnd.github+json",
                   "X-GitHub-Api-Version": "2022-11-28"}
        try:
            status, resp_headers, body = self._get(url, headers)
        except _NetworkError as exc:
            raise _ApiFallback("network error") from exc
        remaining = resp_headers.get("x-ratelimit-remaining")
        if remaining is not None:
            self._info("rate limit remaining: %s", remaining)
        if status != 200:
            if status in (403, 429) and self._rate_limited(resp_headers):
                raise _ApiFallback("rate limited")
            if 500 <= status < 600:
                raise _ApiFallback("list failed (HTTP %d)" % status)
            raise SourceError("list failed (HTTP %d)" % status)
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise SourceError("invalid response") from exc
        if not isinstance(payload, list):
            raise SourceError("invalid response")
        releases = []
        self._skipped = []
        for item in payload:
            release = self._parse_api_release(item, platform)
            if release is not None:
                releases.append(release)
        releases.sort(key=lambda r: parse_version(r.version), reverse=True)
        skipped = ", ".join("%s %s" % (tag, why) for tag, why in self._skipped[:8])
        self._info("api: %d release(s), %d usable for %s, highest %s%s",
                   len(payload), len(releases), platform,
                   releases[0].version if releases else "none",
                   (", skipped: " + skipped) if skipped else "")
        return releases

    def _skip(self, tag, why):
        self._skipped.append((str(tag), why))
        self._debug("skip release %s: %s", tag, why)
        return None

    def _parse_api_release(self, item, platform):
        """Ein API-Release -> ``Release`` oder ``None`` (uebersprungen)."""
        if not isinstance(item, dict):
            return None
        tag = item.get("tag_name")
        if item.get("draft"):
            return self._skip(tag, "draft")
        if item.get("prerelease"):
            return self._skip(tag, "prerelease")
        if not isinstance(tag, str) or not tag.startswith("v"):
            return self._skip(tag, "invalid tag")
        version = tag[1:]
        if parse_version(version) is None:
            return self._skip(tag, "invalid version")
        archive = archive_name(platform, version)
        needed = {archive: 0, "SHA256SUMS": 0, "SHA256SUMS.sig": 0}
        assets = {}
        for asset in item.get("assets") or []:
            if not isinstance(asset, dict):
                continue
            name = asset.get("name")
            if name not in needed:
                continue
            if asset.get("state") != "uploaded":
                self._debug("skip asset %s: state != uploaded", name)
                continue
            url = asset.get("browser_download_url")
            if not isinstance(url, str) or not self._web_url_ok(url):
                self._debug("skip asset %s: bad host", name)
                continue
            try:
                size = int(asset.get("size", 0))
            except (TypeError, ValueError):
                size = 0
            if size <= 0:
                self._debug("skip asset %s: bad size", name)
                continue
            needed[name] = size
            assets[name] = url
        for name, size in needed.items():
            if size <= 0:
                return self._skip(tag, "missing asset %s" % name)
        return Release(version=version, platform=platform, folder="",
                       archive=archive, archive_size=needed[archive],
                       origin="github", assets=assets)

    # -- Rueckfall ohne API -------------------------------------------
    def _latest_location(self, url):
        try:
            resp = self._open_raw(url, follow_redirect=False)
        except urllib.error.HTTPError as exc:
            return exc.headers.get("Location")
        except SourceError:
            return None
        with resp:
            return resp.headers.get("Location")

    def _asset_size(self, url):
        """Groesse eines Assets ueber ``Range: bytes=0-0``; 0 bei Fehler."""
        headers = {"Range": "bytes=0-0"}
        try:
            status, resp_headers, body = self._get(url, headers)
        except SourceError:
            return 0
        if status not in (200, 206):
            return 0
        content_range = resp_headers.get("content-range", "")
        if "/" in content_range:
            total = content_range.rsplit("/", 1)[1].strip()
        else:
            total = str(resp_headers.get("content-length", "")).strip()
        try:
            size = int(total)
        except (TypeError, ValueError):
            return 0
        return size if size > 0 else 0

    def _list_fallback(self, platform):
        """Ein Release aus ``releases/latest`` (ohne API); ``[]`` bei Fehler."""
        latest_url = "%s/%s/releases/latest" % (self.web, self.repo)
        location = self._latest_location(latest_url)
        if not location:
            self._debug("fallback: no latest redirect")
            return []
        tag = location.rstrip("/").rsplit("/", 1)[-1]
        if not tag.startswith("v"):
            self._debug("fallback: unexpected location %r", location)
            return []
        version = tag[1:]
        if parse_version(version) is None:
            self._debug("fallback: invalid version %r", tag)
            return []
        archive = archive_name(platform, version)
        names = (archive, "SHA256SUMS", "SHA256SUMS.sig")
        assets = {}
        sizes = {}
        for name in names:
            url = "%s/%s/releases/download/v%s/%s" % (self.web, self.repo,
                                                      version, name)
            size = self._asset_size(url)
            if size <= 0:
                self._debug("fallback: asset %s missing or empty", name)
                return []
            assets[name] = url
            sizes[name] = size
        return [Release(version=version, platform=platform, folder="",
                        archive=archive, archive_size=sizes[archive],
                        origin="github", assets=assets)]

    # -- oeffentliche Methoden ----------------------------------------
    def list_releases(self, platform):
        """Alle gueltigen Releases der Plattform, absteigend sortiert."""
        if platform not in ("linux", "windows"):
            return []
        try:
            return self._list_api(platform)
        except _ApiFallback as exc:
            self._warning("api unavailable, using redirect fallback")
            releases = self._list_fallback(platform)
            if releases:
                return releases
            raise SourceError(exc.message) from exc

    def latest(self, platform):
        releases = self.list_releases(platform)
        return releases[0] if releases else None

    def fetch_small(self, release, name, limit=1_000_000):
        """Kleine Datei (SHA256SUMS, Signatur) komplett laden."""
        url = self._asset_url(release, name)
        status, _resp_headers, body = self._get(url)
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
        url = self._asset_url(release, release.archive)
        start_time = time.monotonic()
        self._info("download start: %s (%d bytes)",
                   self._display_url(url), release.archive_size)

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

        done = have
        total = release.archive_size
        last_progress = time.monotonic()
        host_logged = False

        def _open():
            headers = {"User-Agent": self.user_agent}
            if done > 0:
                headers["Range"] = "bytes=%d-" % done
            return self._open_stream(url, headers)

        resumes = 0
        while True:
            try:
                resp = _open()
                with resp:
                    status = resp.status
                    if not host_logged:
                        self._info("redirected to %s",
                                   urllib.parse.urlsplit(resp.geturl()).netloc)
                        host_logged = True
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
                    raise
                if resumes >= DOWNLOAD_RESUMES:
                    if isinstance(exc, SourceError):
                        raise
                    raise SourceError("network error") from exc
            else:
                if done >= total:
                    break
                if resumes >= DOWNLOAD_RESUMES:
                    raise SourceError("network error")    # .part bleibt zum Fortsetzen
            resumes += 1
            self._info("resume %d/%d at %d bytes", resumes, DOWNLOAD_RESUMES, done)
            if part.is_file():
                done = part.stat().st_size
            if on_retry is not None:
                try:
                    on_retry(resumes, DOWNLOAD_RESUMES, done)
                except Exception:
                    pass
            time.sleep(RESUME_PAUSE * resumes)

        if done != total:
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
