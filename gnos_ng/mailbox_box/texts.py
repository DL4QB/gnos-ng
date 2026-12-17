"""Texte der Mailbox: Deutsch, ohne Umlaute (Funkausgabe)."""

from __future__ import annotations


def size(n: int) -> str:
    if n < 1024:
        return f"{n} Byte"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


SHORT_HELP = [
    "dir Rubriken | cd <Name> waehlen | r <Nr> lesen | re antworten | c Neues",
    "s <Titel> schreiben | sp <Call> <Titel> privat | h Hilfe | q Ende",
]

HELP = [
    "Befehle (Befehlsmodus ohne /, nur /quit geht auch so):",
    " dir [*]      Rubriken bzw. Nachrichtenliste (dir * zurueck zur Uebersicht)",
    " cd <Rubrik>  Rubrik waehlen (Anfang genuegt) | cd .. zurueck",
    " r <Nr>       lesen (auch r 1-5, r *)",
    " c            neue Nachrichten (auch c 1-10)",
    " s <Titel>    Nachricht in der Rubrik schreiben",
    " re [Nr]      antworten (ohne Nr: auf die zuletzt gelesene)",
    " sp <Call> <Titel>  private Nachricht (3 Zeilen)",
    " mybbs [BBS]   Home-BBS zeigen oder setzen (nh = mybbs)",
    " mi <Adresse> <Titel>  Internet-Mail (mi = Hilfe)",
    " d <Nr>       eigene Nachricht loeschen (auch d 1-5, d *)",
    " mb <Name>    neue Rubrik anlegen",
    " h <Befehl>   Hilfe zu einem Befehl",
    " q, bye, /quit  Mailbox verlassen",
    "Im Textmodus gelten nur Befehle mit / (siehe /help).",
]

HELP_SYSOP = [
    "Sysop: d loescht jede Nachricht, rb <Rubrik> loescht eine Rubrik.",
]

TEXT_PROMPT = ("Bitte Text eingeben (Ende mit /save, Abbruch mit /abort, "
               "Hilfe mit /help):")

TEXT_HELP = [
    "Textmodus - jede Zeile ist Text, ausser:",
    " /save /s /sm  speichern (auch ***end oder Ctrl-Z)",
    " /upload /up   Datei anhaengen und speichern (nur mit GNOS)",
    " /abort        Entwurf verwerfen (auch ***abort)",
    " /help         diese Hilfe",
    " /quit         Mailbox verlassen",
]

DETAIL = {
    "h": ["h = Uebersicht, h <Befehl> = Hilfe zu einem Befehl."],
    "dir": ["dir (list, l): oben alle Rubriken mit Anzahl,",
            "in einer Rubrik die Nachrichten. A = Anhang (*)."],
    "cd": ["cd <Rubrik>: Rubrik waehlen, ein eindeutiger Anfang genuegt.",
           "cd .., cd, cd /, c ..: zurueck zur Uebersicht."],
    "r": ["r <Nr>, r 1-10, r *: Nachrichten der Rubrik lesen.",
          "Bei Anhang folgt die Frage nach dem Download (nur mit GNOS)."],
    "c": ["c: alle neuen Nachrichten seit dem letzten Besuch,",
          "sonst die letzten 5. c 1-10: die neuesten 10."],
    "s": ["s <Titel>: oeffentliche Nachricht in der aktuellen Rubrik.",
          "Danach Text, Ende mit /save."],
    "re": ["re: auf die zuletzt gelesene Nachricht antworten, re <Nr>: auf Nr.",
           "Die Antwort steht in derselben Rubrik, Titel mit 'Re:' (je Antwort",
           "eines mehr), der alte Text ist mit '>' vorbelegt. Ende mit /save."],
    "sp": ["sp <Call> <Titel>: private Nachricht ueber die Mail-Zustellung",
           "von GNOS. Max. 3 Zeilen a 100 Byte, Titel max. 60 Byte, kein Anhang.",
           "sp <Call> @ <BBS> <Titel> oder sp <Call>@<BBS> <Titel>: an das",
           "Home-BBS <BBS> des Rufzeichens (Store and Forward)."],
    "mybbs": ["mybbs: zeigt das eigene Home-BBS (nh = mybbs).",
              "mybbs <BBS>: setzt das Home-BBS fuer die private S&F-Zustellung,", 
              "z. B. mybbs DB0RES."],
    "mi": ["mi <Adresse> <Titel>: Mail ins Internet, z. B. mi name@example.org Gruss.",
           "Danach Text, Ende mit /save. Reiner Text, kein Anhang, nicht vertraulich.",
           "Rueckmeldung (zugestellt/fehlgeschlagen) kommt als Mail vom Gateway.",
           "mi status, mi queue, mi list, mi allow|deny <Adresse>."],
    "d": ["d <Nr>, d 1-5, d * (auch e): loeschen. Nur eigene Nachrichten;",
          "bei mehreren mit Rueckfrage."],
    "mb": ["mb <Name>: neue Rubrik, 2-16 Zeichen A-Z 0-9 - _ ."],
    "rb": ["rb <Rubrik>: Rubrik samt Inhalt loeschen (nur Sysop)."],
    "quit": ["q, bye, b, /quit: Mailbox verlassen."],
}
