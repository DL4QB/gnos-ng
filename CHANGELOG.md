# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.33 – 19.12.2026 (Windows: Start nach Neustart, Digirig)

- Verwaiste `var/gnos.lock` nach Windows-Neustart blockiert den Start nicht mehr, wenn die PID inzwischen einem fremden Programm gehoert (live: `SearchIndexer.exe`).
- Fehlt das in `direwolf.conf` eingetragene CM108-Geraet (Digirig), startet Direwolf nicht mehr auf der Ersatz-Soundkarte; der Watchdog versucht es weiter.
- Digirig Lite: verschobene Windows-Soundkartennummern in `ADEVICE` werden beim Start nachgezogen (neues Modul `winsound_guard.py`).

## 0.47.32 – 19.12.2026 (Pakete ohne Entwicklerunterlagen)

- Pakete ohne `docs/`, `TESTANLEITUNG.md`, `ARCHITEKTUR.md`, `PLATTFORMEN.md`, `ukw.md`, `tests/` und `tools/github_*`; am Programm aendert sich nichts.

## 0.47.31 – 19.12.2026 (Digipeat nur fuer Via-Verbindungen)

- Korrektur zu 0.47.29: `[ax25] digipeat = yes` reicht auf normalen Stationen nur noch 1:1-Verbindungen mit Via-Pfad weiter (`c DL1ABC via DL1UDO`); Rundrufe (auch mit Via-Pfad) wiederholt nur die Zentrale. INI und Migration unveraendert, keine Handarbeit.
- Web-Knopf und `:digipeat`-Meldung benennen die Via-Verbindungen; Kommentare in Setup und Vorlagen angepasst.
