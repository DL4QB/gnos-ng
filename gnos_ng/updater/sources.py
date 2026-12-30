"""Mehrere Update-Quellen: ``MultiSource`` und ``build_source``.

GitHub ist die primaere Quelle; HiDrive (wird abgeschaltet) ist nur noch
Rueckfall.  ``build_source`` waehlt die Quellen je nach Modus und Testkanal,
``MultiSource`` befragt die Quellen in ihrer Reihenfolge und nimmt die erste
mit gueltigen Releases; erst wenn diese fehlt oder keine gueltige Version
liefert, kommt die naechste Quelle zum Zug.  Beim Download wird bei einem
Fehler auf dieselbe Version der anderen Quelle zurueckgefallen.  Die
Signaturpruefung bleibt unveraendert und quellenunabhaengig.
"""

from __future__ import annotations

import threading
from pathlib import Path

from .github_source import GithubSource
from .source import HiDriveSource, SourceError
from .version import parse_version


def _normalize_root(root):
    root = (root or "").strip()
    if not root:
        return "/"
    return "/" + root.strip("/")


def _combined(errors):
    return "; ".join("%s: %s" % (origin, message) for origin, message in errors)


def build_source(share, root, mode="auto", github_repo="DL4QB/gnos-ng", log=None,
                 hidrive_api=None, github_api=None, github_web=None):
    """Baut die Update-Quelle(n) fuer Share/Root und Modus.

    ``mode``: ``"auto"`` (Vorgabe, unbekannte Werte wie auto) -> bei Root ``/``
    ``[GithubSource, HiDriveSource]`` in dieser Reihenfolge (GitHub primaer,
    HiDrive nur Rueckfall), sonst (Testkanal) nur HiDrive.  ``"github"`` -> nur
    GitHub, ``"hidrive"`` -> nur HiDrive.  Bei nur einer Quelle wird diese
    direkt zurueckgegeben, sonst ``MultiSource``.  ``*_api``/``github_web``
    sind nur zum Testen (an die Konstruktoren durchgereicht); ``log`` geht an
    alle Quellen.
    """
    mode = (mode or "auto").strip().lower()

    def make_github():
        return GithubSource(repo=github_repo,
                            api=github_api or "https://api.github.com",
                            web=github_web or "https://github.com",
                            log=log)

    def make_hidrive():
        return HiDriveSource(share, root,
                             api=hidrive_api or "https://my.hidrive.com/api",
                             log=log)

    if mode == "github":
        return make_github()
    if mode == "hidrive":
        return make_hidrive()
    # auto (und unbekannte Werte wie auto)
    if _normalize_root(root) == "/":
        return MultiSource([make_github(), make_hidrive()], log=log)
    return make_hidrive()


class MultiSource:
    """Befragt Quellen in ihrer Reihenfolge: erste Quelle mit Releases gewinnt.

    Die erste Quelle ist primaer; weitere sind nur Rueckfall, wenn die primaere
    nicht antwortet oder keine gueltige Version liefert.  Beim Download bzw.
    ``fetch_small`` wird bei einem Fehler auf genau dieselbe Version der
    anderen Quelle ausgewichen, falls sie sie anbietet.
    """

    def __init__(self, sources, log=None):
        self.sources = list(sources)
        self.log = log
        self._by_origin = {s.origin: s for s in self.sources}
        self._lock = threading.Lock()
        # platform -> {origin: [Release]} (nur erfolgreiche Abfragen)
        self._lists = {}
        # (version, platform) -> {origin: Release} (fuer Rueckfall gleicher Version)
        self._fallbacks = {}
        self._used = {}          # (version, platform) -> origin

    # -- Logging -------------------------------------------------------
    def _info(self, msg, *args):
        if self.log is not None:
            self.log.info("update[multi] " + msg, *args)

    def _warning(self, msg, *args):
        if self.log is not None:
            self.log.warning("update[multi] " + msg, *args)

    def _source_for(self, release):
        return self._by_origin.get(release.origin)

    # -- Sammlung ------------------------------------------------------
    def _list_source(self, source, platform):
        """Eine Quelle abfragen (Ergebnis je Plattform zwischengespeichert).

        Liefert ``(releases, error)``; ``releases`` ist absteigend sortiert.
        Fehler werden geloggt und nicht zwischengespeichert, damit ein
        spaeterer Rueckfall erneut fragen kann.
        """
        with self._lock:
            cached = self._lists.get(platform, {}).get(source.origin)
        if cached is not None:
            return list(cached), None
        try:
            releases = source.list_releases(platform)
        except SourceError as exc:
            self._warning("%s: %s (%r)", source.origin, exc, exc.__cause__)
            return None, str(exc)
        releases = sorted(releases, key=lambda r: parse_version(r.version), reverse=True)
        with self._lock:
            self._lists.setdefault(platform, {})[source.origin] = list(releases)
            for release in releases:
                self._fallbacks.setdefault(
                    (release.version, release.platform), {})[source.origin] = release
        return releases, None

    def _first_available(self, platform):
        """Erste Quelle mit gueltigen Releases (in Listenreihenfolge).

        Liefert ``(source, releases, errors, answered, versions)``.
        """
        errors = []
        versions = {}
        answered = False
        for source in self.sources:
            releases, error = self._list_source(source, platform)
            if error is not None:
                errors.append((source.origin, error))
                continue
            answered = True
            versions[source.origin] = releases[0].version if releases else None
            if releases:
                return source, releases, errors, answered, versions
        return None, [], errors, answered, versions

    def _same_version_fallbacks(self, release, exclude):
        """Weitere Quellen mit genau derselben Version/Plattform.

        ``exclude`` sind bereits versuchte Quellen (Origin-Namen).  Nicht
        zuletzt gefragte Quellen werden jetzt erst abgefragt.
        """
        out = []
        for source in self.sources:
            if source.origin in exclude:
                continue
            if source.origin == release.origin:
                out.append((source, release))
                continue
            with self._lock:
                candidate = self._fallbacks.get(
                    (release.version, release.platform), {}).get(source.origin)
            if candidate is None:
                releases, error = self._list_source(source, release.platform)
                if error is not None or not releases:
                    continue
                candidate = next(
                    (r for r in releases
                     if r.version == release.version
                     and r.platform == release.platform), None)
            if candidate is not None:
                out.append((source, candidate))
        return out

    def invalidate(self) -> None:
        """Verwirft die zwischengespeicherten Release-Listen.

        Wird vor jeder erneuten Pruefung aufgerufen, damit ein neues Release
        auch ohne Programmneustart gefunden wird.
        """
        with self._lock:
            self._lists.clear()
            self._fallbacks.clear()
            self._used.clear()

    # -- oeffentliche Methoden ----------------------------------------
    def latest(self, platform):
        source, releases, errors, answered, versions = self._first_available(platform)
        if source is None:
            if answered:
                return None
            raise SourceError(_combined(errors))
        best = releases[0]
        self._info("latest: %s primary -> %s", source.origin, best.version)
        for origin, version in versions.items():
            self._info("latest: %s -> %s", origin, version)
        return best

    def list_releases(self, platform):
        source, releases, errors, answered, _versions = self._first_available(platform)
        if source is None:
            if answered:
                return []
            raise SourceError(_combined(errors))
        return list(releases)

    def download(self, release, dest_dir, progress=None, cancel=None, on_retry=None):
        source = self._source_for(release)
        if source is None:
            raise SourceError("no source for release")
        pairs = [(source, release)]
        tried = {release.origin}
        index = 0
        last_error = None
        while True:
            if index >= len(pairs):
                more = self._same_version_fallbacks(release, tried)
                for src, candidate in more:
                    if src.origin not in tried:
                        tried.add(src.origin)
                        pairs.append((src, candidate))
                if index >= len(pairs):
                    break
            src, candidate = pairs[index]
            if index > 0:
                # Bytes verschiedener Quellen nie mischen.
                part = Path(dest_dir) / (candidate.archive + ".part")
                try:
                    part.unlink()
                except OSError:
                    pass
                self._info("falling back to %s", candidate.origin)
            try:
                result = src.download(candidate, dest_dir, progress=progress,
                                      cancel=cancel, on_retry=on_retry)
            except SourceError as exc:
                if str(exc) == "cancelled":
                    raise
                last_error = exc
                index += 1
                continue
            with self._lock:
                self._used[(release.version, release.platform)] = candidate.origin
                self._fallbacks.setdefault(
                    (release.version, release.platform), {})[candidate.origin] = candidate
            return result
        if last_error is not None:
            raise last_error
        raise SourceError("no source for release")

    def fetch_small(self, release, name, limit=1_000_000):
        key = (release.version, release.platform)
        with self._lock:
            used = self._used.get(key)
            known = dict(self._fallbacks.get(key, {}))
        primary_origin = used or release.origin
        if primary_origin == release.origin:
            primary_release = release
        else:
            primary_release = known.get(primary_origin)
        source = self._source_for(primary_release or release)
        pairs = []
        tried = set()
        if primary_release is not None and source is not None:
            pairs.append((source, primary_release))
            tried.add(primary_release.origin)
        index = 0
        last_error = None
        while True:
            if index >= len(pairs):
                more = self._same_version_fallbacks(release, tried)
                for src, candidate in more:
                    if src.origin not in tried:
                        tried.add(src.origin)
                        pairs.append((src, candidate))
                if index >= len(pairs):
                    break
            src, candidate = pairs[index]
            try:
                return src.fetch_small(candidate, name, limit=limit)
            except SourceError as exc:
                last_error = exc
                index += 1
                continue
        if last_error is not None:
            raise last_error
        raise SourceError("no source for release")
