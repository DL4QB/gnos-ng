"""Mehrere Update-Quellen: ``MultiSource`` und ``build_source``.

HiDrive wird bald abgeschaltet; GitHub wird zweite, spaeter einzige Quelle.
``build_source`` waehlt die Quellen je nach Modus und Testkanal, ``MultiSource``
fragt sie der Reihe nach und faellt beim Laden auf Alternativen zurueck.  Die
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
    ``[GithubSource, HiDriveSource]`` in dieser Reihenfolge, sonst (Testkanal)
    nur HiDrive.  ``"github"`` -> nur GitHub, ``"hidrive"`` -> nur HiDrive.
    Bei nur einer Quelle wird diese direkt zurueckgegeben, sonst ``MultiSource``.
    ``*_api``/``github_web`` sind nur zum Testen (an die Konstruktoren
    durchgereicht); ``log`` geht an alle Quellen.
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
    """Fragt mehrere Quellen der Reihe nach und faellt auf Alternativen zurueck."""

    def __init__(self, sources, log=None):
        self.sources = list(sources)
        self.log = log
        self._by_origin = {s.origin: s for s in self.sources}
        self._lock = threading.Lock()
        self._alternatives = {}  # (version, platform) -> [Release, ...]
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
    def _collect(self, platform):
        """Fragt alle Quellen ab; liefert (merged, errors, answered, versions).

        ``merged`` ist die vereinigte Liste (je Version das Release der
        frueheren Quelle), absteigend sortiert.  ``answered`` ist True, wenn
        mindestens eine Quelle ohne Fehler geantwortet hat.
        """
        alternatives = {}
        versions = {}
        errors = []
        answered = False
        for source in self.sources:
            try:
                releases = source.list_releases(platform)
            except SourceError as exc:
                self._warning("%s: %s (%r)", source.origin, exc, exc.__cause__)
                errors.append((source.origin, str(exc)))
                continue
            answered = True
            versions[source.origin] = releases[0].version if releases else None
            for release in releases:
                key = (release.version, release.platform)
                alternatives.setdefault(key, []).append(release)
        merged = [alts[0] for alts in alternatives.values()]
        merged.sort(key=lambda r: parse_version(r.version), reverse=True)
        with self._lock:
            self._alternatives = alternatives
        return merged, errors, answered, versions

    def _candidates(self, release):
        """Alternativen dieser Version/Plattform (gewinnende zuerst)."""
        with self._lock:
            alts = self._alternatives.get((release.version, release.platform))
        if alts:
            return list(alts)
        return [release]

    def _ordered(self, release, fetch=False):
        """Geordnete Paare ``(source, candidate_release)``.

        Fuer den Download: Alternativen der Reihe nach (gewinnende zuerst).
        Fuer ``fetch_small``: zuerst die zuletzt benutzte Quelle (oder
        ``release.origin``), dann die uebrigen Alternativen.
        """
        with self._lock:
            used = self._used.get((release.version, release.platform))
        candidates = self._candidates(release)
        if fetch:
            primary_origin = used or release.origin
            primary = None
            for candidate in candidates:
                if candidate.origin == primary_origin:
                    primary = candidate
                    break
            ordered = []
            if primary is not None:
                ordered.append(primary)
            for candidate in candidates:
                if candidate is not primary:
                    ordered.append(candidate)
        else:
            ordered = candidates
        pairs = []
        for candidate in ordered:
            source = self._source_for(candidate)
            if source is not None:
                pairs.append((source, candidate))
        return pairs

    # -- oeffentliche Methoden ----------------------------------------
    def latest(self, platform):
        merged, errors, answered, versions = self._collect(platform)
        if not merged:
            if answered:
                return None
            raise SourceError(_combined(errors))
        best = merged[0]
        self._info("latest: %s wins (%s)", best.origin, best.version)
        for source in self.sources:
            if source.origin in versions:
                self._info("latest: %s -> %s", source.origin, versions[source.origin])
        return best

    def list_releases(self, platform):
        merged, errors, answered, _versions = self._collect(platform)
        if not answered:
            raise SourceError(_combined(errors))
        return merged

    def download(self, release, dest_dir, progress=None, cancel=None, on_retry=None):
        pairs = self._ordered(release, fetch=False)
        if not pairs:
            raise SourceError("no source for release")
        last_error = None
        for index, (source, candidate) in enumerate(pairs):
            if index > 0:
                # Bytes verschiedener Quellen nie mischen.
                part = Path(dest_dir) / (candidate.archive + ".part")
                try:
                    part.unlink()
                except OSError:
                    pass
                self._info("falling back to %s", candidate.origin)
            try:
                result = source.download(candidate, dest_dir, progress=progress,
                                         cancel=cancel, on_retry=on_retry)
            except SourceError as exc:
                if str(exc) == "cancelled":
                    raise
                last_error = exc
                continue
            with self._lock:
                self._used[(release.version, release.platform)] = candidate.origin
            return result
        raise last_error

    def fetch_small(self, release, name, limit=1_000_000):
        pairs = self._ordered(release, fetch=True)
        if not pairs:
            raise SourceError("no source for release")
        last_error = None
        for source, candidate in pairs:
            try:
                return source.fetch_small(candidate, name, limit=limit)
            except SourceError as exc:
                last_error = exc
        raise last_error
