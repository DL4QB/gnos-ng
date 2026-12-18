# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.25 – 18.12.2026 (Mail-Auftraege nur auf der Zentrale, Setup-Vorlage repariert)

- MeshCom-Mail-Auftraege `m:` an fremde Rufzeichen und `mi:` nimmt nur noch die Zentrale an; normale Stationen antworten "mail service not available here" (`m:` an die eigene Station und das Menue "Internet-Mail" arbeiten wie bisher).
- Fehler behoben: In `setup.sh`, im Windows-Setup und in den Beispiel-INIs standen seit 0.47.8 im Block `[mesh_route]` kaputte Zeilen; eine frisch installierte `gnos.ini` liess sich nicht laden. Selbst-Update und vorhandene Installationen waren nicht betroffen.
- `mailgw.ini.example` und die Vorgabe `reply_pattern` nennen nur noch die Beispieladresse `example.org`.

## 0.47.24 – 17.12.2026 (Testversion fuer das Update von GitHub)

- Keine Funktionsaenderung; nur auf GitHub veroeffentlicht, um das Web-Update ohne HiDrive zu pruefen.

## 0.47.23 – 17.12.2026 (GitHub als zweite Update-Quelle, veroeffentlicht)

- Selbst-Update mit zwei Quellen: GitHub (oeffentliche Releases, kein Token, Liste per API, bei Rate-Limit Rueckfall ueber `releases/latest`) und HiDrive; die hoechste gueltige Version gewinnt, bei Gleichstand GitHub, beim Download Rueckfall auf die andere Quelle (`updater/github_source.py`, `updater/sources.py`).
- Neue Schluessel `[update] source` (auto, github, hidrive) und `github_repo`; ein anderes `root` als `/` (Testkanal) bleibt nur HiDrive. Setup, Beispiele und Migration tragen sie nach.
- Signatur und Pruefsumme unveraendert und quellenunabhaengig; die Update-Seite meldet die Quelle (`available.source`).
- `gnos.log`: `update[github]`, `update[hidrive]`, `update[multi]` mit Quelle, Dauer, Fortsetzungen, uebersprungenen Releases (mit Grund) und verbleibendem API-Kontingent.
