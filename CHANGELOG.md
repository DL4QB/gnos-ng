# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.26 – 18.12.2026 (Mesh-Routing: seltenere HELLO, schnelleres Umschwenken; enthaelt die nie veroeffentlichte 0.47.25)

- Adaptiver HELLO-Takt: bei Ruhe waechst der Abstand von 200 s bis 900 s (UKW) bzw. 3600 s (HAMNET), bei vielen UKW-Nachbarn waechst der Mindestabstand mit; jedes HELLO kuendigt seinen Takt an (Flags `v`/`w`). Mit einem aelteren Nachbarn bleibt es bei 200 s. Neue Schluessel `hello_adaptive`, `hello_max_ukw`, `hello_max_hamnet`, `hello_density`, `fast_hello`.
- Neuer Nachbar: Schnell-HELLO nach 5-30 s; Fenster-HELLO bei langen Nachbarlisten laesst die Gegenseite nicht mehr flackern.
- Schnelleres Umschwenken (`fast_failover`): Faellt der erste Hop aus und gibt es einen gehoerten zweiten Weg, endet die Funkrunde nach dem ersten Fehlversuch; ohne Restroute startet sofort eine Ersatzsuche (ohne Backoff, ohne Ringstufe 1).
- MeshCom-Mail-Auftraege `m:` an fremde Rufzeichen und `mi:` nimmt nur noch die Zentrale an; normale Stationen antworten "mail service not available here".
- Fehler behoben: kaputte Zeilen in `[mesh_route]` in `setup.sh`, Windows-Setup und Beispiel-INIs (seit 0.47.8; neue `gnos.ini` ließ sich nicht laden); `reply_pattern` und `mailgw.ini.example` nennen nur noch `example.org`.

## 0.47.24 – 17.12.2026 (Testversion fuer das Update von GitHub)

- Keine Funktionsaenderung; nur auf GitHub veroeffentlicht, um das Web-Update ohne HiDrive zu pruefen.

## 0.47.23 – 17.12.2026 (GitHub als zweite Update-Quelle, veroeffentlicht)

- Selbst-Update mit zwei Quellen: GitHub (oeffentliche Releases, kein Token, Liste per API, bei Rate-Limit Rueckfall ueber `releases/latest`) und HiDrive; die hoechste gueltige Version gewinnt, bei Gleichstand GitHub, beim Download Rueckfall auf die andere Quelle (`updater/github_source.py`, `updater/sources.py`).
- Neue Schluessel `[update] source` (auto, github, hidrive) und `github_repo`; ein anderes `root` als `/` (Testkanal) bleibt nur HiDrive. Setup, Beispiele und Migration tragen sie nach.
- Signatur und Pruefsumme unveraendert und quellenunabhaengig; die Update-Seite meldet die Quelle (`available.source`).
- `gnos.log`: `update[github]`, `update[hidrive]`, `update[multi]` mit Quelle, Dauer, Fortsetzungen, uebersprungenen Releases (mit Grund) und verbleibendem API-Kontingent.
