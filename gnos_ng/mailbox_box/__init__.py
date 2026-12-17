"""GNOS-Mailbox (BBS) nach Vorbild der Packet-Radio-Mailboxen.

Eigener Connect-Kanal auf UKW/KW (``[bbs]``), ohne jede Verbindung zu
MeshCom, Convers oder Telnet.  Auftrag und Plan: auftragbbs.md,
auftragbbs-plan.md (28.11.2026).
"""

from .session import BoxLimits, BoxSession
from .store import BoxStore

__all__ = ["BoxLimits", "BoxSession", "BoxStore"]
