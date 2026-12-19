"""Lustige Sprueche ueber gnos-ng fuer den Broadcast-Kanal.

Genau 50 Sprueche, deutsch, freundlich, mit Amateurfunk-/Packet-/gnos-ng-
Humor.  Jeder Spruch ist reines ASCII (Umlaute als ae/oe/ue/ss) und hoechstens
``MAX_BYTES`` Byte lang.  Keine Beleidigungen, keine Werbung fuer
Fremdprodukte, keine politischen Inhalte.

Reihenfolge (siehe ``gnos_ng/hourly.py``): die erste Runde der Reihe nach,
danach immer wieder gemischt, keiner doppelt, bevor alle 50 dran waren.
"""
from __future__ import annotations

MAX_BYTES = 100

FUN_LINES = [
    "gnos-ng: Das Terminal, das noch bei S0 funktioniert.",
    "Packet Radio: Das Internet fuer Leute, die gerne warten.",
    "gnos-ng verbindet, wo andere nur rauschen.",
    "73 und bis gleich auf der Frequenz.",
    "Unser Backup heisst Bleistift und Papier.",
    "gnos-ng: Weniger ist manchmal genau richtig.",
    "Packet: Weil E-Mail auch ohne Internet geht.",
    "Hier spricht der Digipeater Ihres Vertrauens.",
    "gnos-ng laeuft auch auf dem Toaster, wenn er Python kann.",
    "S0 RST 599, Rest ist Hoerensagen.",
    "Wer langsam sendet, sendet zweimal.",
    "gnos-ng: Der Taschenrechner unter den Terminals.",
    "AX.25 ist wie Faxen, nur fuer Funker.",
    "Meine Antenne ist klein, mein Signal auch.",
    "gnos-ng: Seit 1990 kein Bluescreen mehr.",
    "Packet Radio: Da ist die Post noch puenktlich.",
    "Morse ist Sport, Packet ist Gemuetlichkeit.",
    "gnos-ng macht aus Funk wieder ein Abenteuer.",
    "Fuenf Watt und eine gute Antenne schlagen jedes Kilowatt.",
    "Wer mailt, der funkt noch lange nicht.",
    "gnos-ng: Das Betriebssystem fuer die Hosentasche.",
    "Packet: Der langsamste Chat der Welt, aber unserer.",
    "Gute Verbindung kommt von guter Erde.",
    "gnos-ng verbindet Generationen von Funkern.",
    "Wer den Aether liebt, braucht kein Internet.",
    "Mein Rechner funkt, mein Kaffee ist kalt.",
    "gnos-ng: Mail, Chat und ein bisschen Magie.",
    "Packet Radio: Weil SMS von gestern ist.",
    "Hier spricht die Bake, bitte nicht erschrecken.",
    "gnos-ng: Der Grund, warum dein Rig nachts laeuft.",
    "Funker warten nicht, sie hoeren zu.",
    "gnos-ng: Mehr Funk pro Watt als erlaubt.",
    "AX.25 und ein Traum, mehr braucht es nicht.",
    "Wer quittiert, der gewinnt.",
    "gnos-ng: Dein Rufzeichen, deine Regeln.",
    "Packet: Wo Daten noch ueber den Aether wandern.",
    "Meine SWR ist besser als mein Witz.",
    "gnos-ng: Weil Retro nie aus der Mode kommt.",
    "Hier ist der Server, er wuenscht gute Fahrt.",
    "Funk verbindet, gnos-ng haelt zusammen.",
    "gnos-ng: Das Schweizer Taschenmesser im Shack.",
    "Packet Radio: Wir senden, also sind wir.",
    "Wer langsam funkt, der funkt bestimmt.",
    "gnos-ng: Ein Terminal, dem du vertrauen kannst.",
    "Antenne hoch, Stimmung besser.",
    "gnos-ng: Der Kaffee unter den Funkprogrammen.",
    "Packet: Weil jeder Bit zaehlt.",
    "Hier ist die Zeitansage und danach der Witz.",
    "gnos-ng: Mailbox, Chat und gute Laune.",
    "73 an alle, die noch mitlesen.",
]

__all__ = ["FUN_LINES", "MAX_BYTES"]
