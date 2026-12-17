# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.22 – 17.12.2026 (Quittung in der Mailliste, noch nicht veroeffentlicht)

- Die Web-Mailliste (Gesendet und Mailansicht) zeigt die Quittung vom Ziel: gruener Haken "zugestellt, Quittung vom Ziel", gelb "uebergeben, Quittung steht aus"; vorher nur in der Mail-Pruefung ([ui] mail_review).

## 0.47.21 – 17.12.2026 (kick all ohne Hinweisflut, veroeffentlicht)

- "Alle jetzt versuchen" / `kick all` erzwingt keine MeshCom-Abholhinweise mehr; Faelligkeit, Sperre und 60-s-Abstand der Hinweise bleiben. Ein gezielter `kick <nr>` erzwingt den Hinweis weiterhin.

## 0.47.20 – 17.12.2026 (Routen-Auffrischung, veroeffentlicht)

- Solange eine Verbindung zu einem Nachbarn offen ist (Abgleich, Mail, Chat), bleiben dieser Nachbar und alle Routen ueber ihn gueltig; sie laufen erst nach dem Ende der Verbindung normal ab.
- Nur bereits per HELLO bestaetigte Nachbarn auf demselben Medium werden gefrischt; aus einer Verbindung entstehen nie neue Nachbarn.

