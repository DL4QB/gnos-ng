# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.37 – 20.12.2026

- MeshCom-Präsenzlisten lassen für rein lesende öffentliche Knotenlisten wieder explizite HTTP-Rückfälle zu (behebt Abruf von `192.68.17.26`); HTTPS bleibt mit Zertifikatsprüfung und Redirect-Schutz erhalten.
- Vorgaben in `config.py`, `meshpresence.py`, `setup.sh`, `windows/setup-common.ps1` und `examples/*.ini` wieder auf `https | http`.
- Updater-Migration (`migrate.py`) ergänzt den HTTP-Rückfall idempotent für Stationen mit der 0.47.34–0.47.36-Standardvorgabe.

## 0.47.36 – 20.12.2026

- Menü-Schalter unten links (`#ui-toggle`) wechselt direkt zwischen Normal (`/`) und Kompakt (`/compact`) unter Erhalt der aktuellen Unterseite.
- Umschaltknopf „Zur klassischen Ansicht“ aus dem Menü entfernt (klassische Ansicht bleibt vollständig im Code und in den Einstellungen erhalten).
- Separaten Link aus den Einstellungen und doppelten Rückkehr-Link aus `compact.html` entfernt.

## 0.47.35 – 20.12.2026

- Alternative kompakte Weboberfläche unter `/compact` für kleine Auflösungen (ab 1280×720) und Browser-Zoom (110–175 %).
- Gleiches HUD-/Classic-Design mit schmaler/einklappbarer Seitenleiste (Icon-Rail, bei <= 760 px Drawer mit Backdrop).
- Monitor-Dock unten standardmäßig ausgeblendet und per Kopfzeilen-Knopf jederzeit ein-/ausblendbar (eigener Browserspeicher).
- Bestehende Standard-Oberfläche (`/`) bleibt unverändert; Link zum Öffnen unter Einstellungen → Darstellung.
