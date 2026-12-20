# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.36 – 20.12.2026

- Menü-Schalter unten links (`#ui-toggle`) wechselt direkt zwischen Normal (`/`) und Kompakt (`/compact`) unter Erhalt der aktuellen Unterseite.
- Umschaltknopf „Zur klassischen Ansicht“ aus dem Menü entfernt (klassische Ansicht bleibt vollständig im Code und in den Einstellungen erhalten).
- Separaten Link aus den Einstellungen und doppelten Rückkehr-Link aus `compact.html` entfernt.

## 0.47.35 – 20.12.2026

- Alternative kompakte Weboberfläche unter `/compact` für kleine Auflösungen (ab 1280×720) und Browser-Zoom (110–175 %).
- Gleiches HUD-/Classic-Design mit schmaler/einklappbarer Seitenleiste (Icon-Rail, bei <= 760 px Drawer mit Backdrop).
- Monitor-Dock unten standardmäßig ausgeblendet und per Kopfzeilen-Knopf jederzeit ein-/ausblendbar (eigener Browserspeicher).
- Bestehende Standard-Oberfläche (`/`) bleibt unverändert; Link zum Öffnen unter Einstellungen → Darstellung.

## 0.47.34 – 20.12.2026

- Sicherungen und Updates prüfen Sperren und bewahren bei Fehlern den Rückweg.
- Vor der ersten Passwortänderung ist die Wiederherstellung nur lokal möglich.
- Windows wartet bei unklarer Digirig-Audiozuordnung. Modemfehler blockieren den Neustart.
- Mailbox und Internet-Mail behandeln Anhänge, Abbrüche und Bestätigungen zuverlässiger.
- MeshCom prüft HTTPS, sortiert Zeilen am Nummernumlauf und sichert offene Abholhinweise.
