"""Eine Regel fuer die Frage "Funk oder (noch) nicht?" (seit 0.34.0).

Je Empfaenger (Grundrufzeichen) gibt es genau einen Zustand:

- eine **Runde** sind zwei Funkversuche im Abstand von ``PAUSE`` s; wurde
  die Station zuletzt vor hoechstens ``HEARD_RECENT`` s auf Funk gehoert,
  sind es bis zu ``ATTEMPTS_HEARD`` Versuche im Abstand von ``PAUSE_HEARD``
  s; der Zustellversuch selbst ist die Pruefung (kein eigener Ping),
- scheitert die Runde, ist Funk gesperrt: ``base`` (30 min), nach jeder
  weiteren Runde doppelt so lange, hoechstens ``LOCK_MAX``,
- danach gibt es eine neue Runde erst, wenn die Station seit dem
  Fehlschlag wieder gehoert wurde (Mailserver: immer),
- Erfolg, eine Verbindung oder Funk-Postfrage der Station und ``kick``
  loeschen den Zustand.

Solange die Antwort ``try`` oder ``wait`` ist, kommt MeshCom nicht dran;
erst bei ``no``.
"""

from __future__ import annotations

from dataclasses import dataclass

ATTEMPTS = 2
PAUSE = 60.0
# Station zuletzt frisch auf Funk gehoert: laengere Runde mit mehr Versuchen.
ATTEMPTS_HEARD = 6
PAUSE_HEARD = 120.0
HEARD_RECENT = 1800.0
LOCK_MAX = 6 * 3600.0
# Ein angefangener Versuchslauf ohne Fortsetzung verfaellt.
STALE = 900.0

TRY = "try"      # jetzt auf Funk zustellen
WAIT = "wait"    # Funk laeuft noch (zweiter Versuch steht aus): warten
NO = "no"        # Funk nicht (mehr) moeglich: MeshCom/Weiterleitung


@dataclass
class RadioState:
    tries: int = 0          # Fehlversuche der laufenden Runde
    rounds: int = 0         # gescheiterte Runden in Folge
    not_before: float = 0.0  # Pause bzw. Ende der Sperre
    failed_at: float = 0.0  # letzter Fehlversuch
    port: str = ""          # Port des letzten Fehlversuchs


def _open_tries(state: RadioState, now: float) -> int:
    return state.tries if now - state.failed_at <= STALE else 0


def step(state: RadioState, now: float, heard_at: float, always: bool) -> str:
    """``try``, ``wait`` oder ``no``.

    ``heard_at``: letzter Zeitpunkt, zu dem die Station auf Funk zu hoeren
    war (0 = nie im MHeard-Zeitraum).  ``always``: auch ohne Hoeren rufen
    (Mailserver, ``require_mheard = no``)."""
    if _open_tries(state, now):
        return TRY if now >= state.not_before else WAIT
    if not (always or heard_at):
        return NO
    if not state.rounds:
        return TRY
    if now < state.not_before:
        return NO
    return TRY if always or heard_at > state.failed_at else NO


def locked(state: RadioState, now: float) -> bool:
    return bool(state.rounds) and not _open_tries(state, now) and now < state.not_before


def after_failure(state: RadioState, now: float, port: str, base: float,
                  heard_at: float = 0.0) -> RadioState:
    """Neuer Zustand nach einem erfolglosen Funkversuch.

    ``heard_at``: letzter Zeitpunkt, zu dem die Station auf Funk zu hoeren
    war (0 = nie im MHeard-Zeitraum).  Das Limit der Runde wird bei JEDEM
    Fehlschlag neu bestimmt: wurde die Station zuletzt vor hoechstens
    ``HEARD_RECENT`` s gehoert, umfasst die Runde bis zu ``ATTEMPTS_HEARD``
    Versuche (Pause ``PAUSE_HEARD``), sonst ``ATTEMPTS`` (Pause ``PAUSE``)."""
    if locked(state, now):
        return state                       # schon gesperrt: nicht doppelt zaehlen
    tries = _open_tries(state, now) + 1
    heard = heard_at > 0 and now - heard_at <= HEARD_RECENT
    limit = ATTEMPTS_HEARD if heard else ATTEMPTS
    pause = PAUSE_HEARD if heard else PAUSE
    if tries < limit:
        return RadioState(tries, state.rounds, now + pause, now, port)
    return abandon(state, now, port, base)


def abandon(state: RadioState, now: float, port: str, base: float) -> RadioState:
    """Die ganze Runde ist gescheitert."""
    rounds = state.rounds + 1
    lock = min(max(60.0, base) * (2 ** min(rounds - 1, 10)), LOCK_MAX)
    return RadioState(0, rounds, now + lock, now, port)
