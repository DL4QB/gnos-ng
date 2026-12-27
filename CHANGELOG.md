# Änderungsprotokoll

Neue Einträge ab 26.12.2026. Ältere Versionen stehen in der Git-Historie.

## Unveröffentlicht

## 0.47.84 – 27.12.2026

- Chat-Leerlaufzeit `[station] chat_timeout`: Standard 1 Stunde (3600 s) statt 15 Minuten (900 s); ein offener Chat wird erst nach 60 min ohne Nutzdaten getrennt.
- Migration setzt den alten Standardwert 900 auf 3600 (eigene Werte bleiben); Setup, Windows-Setup, Beispiele und Referenz angepasst.

## 0.47.83 – 26.12.2026

- MeshCom-Abholhinweis-Mails: `pickup_hold` Standard 7 Tage (168 h).
- Nach 7 Tagen ohne Abholung oder wenn das Ziel nicht erreichbar war, wird die Mail verworfen - ohne Rueckmeldung an den Absender.
- Gilt auch fuer nie angekuendigte Mails an MeshCom-Ziele; die Weiterleitungsfrist greift fuer sie nicht mehr.
- Migration setzt alte Werte 72/720 h auf 168 h; Setup und Beispiele angepasst.

## 0.47.82 – 26.12.2026

- MeshCom-Serverlisten kommen aus nodes.json (Epoch, Status); nodes.html bleibt Rueckfall fuer aeltere Server.
- Abruf nur auf der Mailserver-Zentrale (hub_mode); normale Stationen fragen die Listen nicht mehr ab.
- Intervall 1800 s bleibt (1-h-Fenster minus 30-min-Beacon); Default-URLs, Setup/Beispiele und Migration auf nodes.json.
