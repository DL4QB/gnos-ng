"""Testrubriken beim Erststart (Auftrag, Abschnitt 2)."""

from __future__ import annotations

import time

CREATOR = "SYSOP"

SEED = [
    ("Technik", [("Messen ist besser als raten",
                  "SWR immer am Speisepunkt und am TRX vergleichen."),
                 ("Stecker pruefen", "Viele Fehler sitzen im PL-Stecker.")]),
]


def seed_store(store) -> None:
    base = time.time() - 3600
    step = 0
    for name, mails in SEED:
        bulletin = store.add_bulletin(name, CREATOR)
        for title, body in mails:
            step += 1
            store.add_message(bulletin.id, CREATOR, title, body, created=base + step)
