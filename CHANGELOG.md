# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.23 – 17.12.2026 (GitHub als zweite Update-Quelle)

- Selbst-Update mit zwei Quellen: GitHub (oeffentliche Releases, kein Token, Liste per API, bei Rate-Limit Rueckfall ueber `releases/latest`) und HiDrive; die hoechste gueltige Version gewinnt, bei Gleichstand GitHub, beim Download Rueckfall auf die andere Quelle (`updater/github_source.py`, `updater/sources.py`).
- Neue Schluessel `[update] source` (auto, github, hidrive) und `github_repo`; ein anderes `root` als `/` (Testkanal) bleibt nur HiDrive. Setup, Beispiele und Migration tragen sie nach.
- Signatur und Pruefsumme unveraendert und quellenunabhaengig; die Update-Seite meldet die Quelle (`available.source`).
- `gnos.log`: `update[github]`, `update[hidrive]`, `update[multi]` mit Quelle, Dauer, Fortsetzungen, uebersprungenen Releases (mit Grund) und verbleibendem API-Kontingent.

## 0.47.22 – 17.12.2026 (Quittung in der Mailliste, veroeffentlicht)

- Die Web-Mailliste (Gesendet und Mailansicht) zeigt die Quittung vom Ziel: gruener Haken "zugestellt, Quittung vom Ziel", gelb "uebergeben, Quittung steht aus"; vorher nur in der Mail-Pruefung ([ui] mail_review).

## 0.47.21 – 17.12.2026 (kick all ohne Hinweisflut, veroeffentlicht)

- "Alle jetzt versuchen" / `kick all` erzwingt keine MeshCom-Abholhinweise mehr; Faelligkeit, Sperre und 60-s-Abstand der Hinweise bleiben. Ein gezielter `kick <nr>` erzwingt den Hinweis weiterhin.

