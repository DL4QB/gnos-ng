# Änderungsprotokoll

Neue Einträge ab 26.12.2026. Ältere Versionen stehen in der Git-Historie.

## Unveröffentlicht

## 0.47.85 – 27.12.2026

- Sprachnachrichten im 1:1-Funk-Chat (Web): Mikrofonsymbol, Aufnahme max. 15 s mit Restzeitanzeige, Codec2 3200, Versand über die bestehende Dateiübertragung.
- Eingehende und gesendete `.c2`-Sprachdateien erscheinen als direkt abspielbare Sprachblasen; sichere Ablage unter `chat-voice`, Abruf über `/api/chat/voice` (nur angemeldet, nur Funkprofil).
- Gemeinsames Format mit gnos-mobile (C2-Kopf, 3200 bps, max. 6004 Byte/15 s); ungültige oder zu lange `.c2`-Dateien bleiben normale Dateien; Tests inkl. Versandsimulation zwischen zwei GnosApp-Instanzen.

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
