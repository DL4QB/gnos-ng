### Die Weboberfläche im Browser öffnen

Nach dem Setup bedienst du gnos-ng im **Browser** (Firefox, Chrome, Edge
oder Safari), nicht mehr im Setup-Fenster. Die Weboberfläche läuft auf
deinem gnos-Rechner und ist über eine Webadresse erreichbar:

- Auf **demselben Rechner**: `https://localhost:8780/`
- Von **einem anderen Gerät im Heimnetz** (nur wenn du beim Setup „auch im
  Heimnetz“ gewählt hast): `https://<IP-Adresse-des-gnos-Rechners>:8780/`,
  zum Beispiel `https://192.168.1.50:8780/` (die Adresse ist nur ein
  Beispiel). Die IP-Adresse findest du in der Geräteliste deines Routers
  oder mit `ipconfig` (Windows) bzw. `hostname -I` (Linux).

Wichtig: Schreibe `https://` mit **s** und hänge `:8780` an. gnos-ng muss
laufen, solange du den Browser benutzt. Die Weboberfläche gehört **nur ins
Heimnetz**. Von unterwegs greifst du nur über ein VPN zu, niemals über eine
Portweiterleitung am Router.

### Zertifikatswarnung bestätigen (einmalig)

![Zertifikatswarnung im Browser beim ersten Aufruf](images/S_31_browser_zertifikat.png)

gnos-ng verschlüsselt die Verbindung mit einem **selbst ausgestellten
Zertifikat** (das ist der „Ausweis“ der Verbindung). Weil es von keiner
öffentlichen Stelle stammt, warnt der Browser beim ersten Besuch mit
① **„Dies ist keine sichere Verbindung“** (oder ähnlich). Im eigenen
Heimnetz ist das unbedenklich: Die Verbindung zu deinem eigenen Rechner ist
trotzdem verschlüsselt. Klicke auf ② **Erweitert**.

![Zertifikatswarnung nach Klick auf Erweitert](images/S_32_browser_zertifikat_erweitert.png)

Klicke danach auf ① **Weiter zu … (unsicher)**. Der Browser merkt sich die
Ausnahme; auf diesem Gerät kommt die Warnung dann nicht wieder. Auf jedem
weiteren Gerät (Handy, Tablet) musst du sie einmal bestätigen.

### Das erste Passwort festlegen

![Pflicht zum Passwortwechsel bei der ersten Anmeldung](images/S_33_browser_passwort_pflicht.png)

Bei einer **Neuinstallation** gilt zunächst das Standardpasswort `admin`.
Damit niemand dieses bekannte Passwort benutzt, verlangt gnos-ng sofort
einen Wechsel (Seite **Passwort festlegen**), falls du im Setup kein eigenes
Passwort gesetzt hast:

1. ① **Aktuelles Passwort:** `admin` eintragen.
2. ② **Neues Passwort:** dein eigenes Passwort. Es muss **mindestens
   8 Zeichen** und **mindestens 2 Sonderzeichen** (zum Beispiel `!`, `-`,
   `_`, `#`) enthalten. Das Beispiel im Bild ist nur ein Beispiel.
3. ③ **Neues Passwort wiederholen:** dasselbe Passwort noch einmal.
4. Auf **Passwort speichern und anmelden** klicken.

Der Knopf **Aus Backup wiederherstellen** ist für den Fall gedacht, dass du
gnos-ng neu aufsetzt und eine früher gesicherte Konfiguration einspielen
willst. Bei einer ersten Einrichtung brauchst du ihn nicht.

Notiere dir das Passwort an einem sicheren Ort. Hast du im Setup selbst ein
Passwort gesetzt, siehst du stattdessen sofort die Anmeldeseite und gibst
dein Passwort dort ein.

### Die Startseite und die Funktionskontrolle

![Startseite Übersicht einer frischen Installation](images/S_35_browser_start.png)

Nach der Anmeldung siehst du die **Übersicht** mit dem Menü links: ①
**Übersicht**, Kommunikation, Post, Station und ② **Einstellungen**. Eine
frische Installation hat noch keine Nachrichten, deshalb stehen überall
Nullen. Prüfe zum Abschluss diese Punkte:

- Oben links steht die **Versionsnummer** von gnos-ng (die du installiert
  hast).
- Unter dem Titel **Übersicht** steht dein **Rufzeichen** („Station …“).
- Die Kachel **Alles in Ordnung** zeigt **OK**. Zeigt sie eine Warnung,
  steht darunter, welcher Weg nicht arbeitet (zum Beispiel ein Funkgerät
  ohne Verbindung).
- Unter **Station → Funk-Ports & Modem** siehst du für jeden eingerichteten
  Weg (UKW, Kurzwelle, MeshCom, HAMNET) den Zustand. Ein Weg, der läuft,
  ist grün bzw. als verbunden gekennzeichnet.
- Unter **Station → Gehörte Stationen** erscheinen nach einigen Minuten
  Rufzeichen, sobald dein Funkgerät oder dein MeshCom-Knoten Verkehr
  empfängt. Das ist der einfachste Beweis, dass der Empfang funktioniert.
- Im **Monitor** unten laufen die Meldungen mit. Rote Fehlermeldungen
  zeigen, wo etwas klemmt.

Öffne danach **Einstellungen** und prüfe, ob Rufzeichen und Wege stimmen.
Eine ausführliche Bedienung der Seiten beschreibt das Handbuch „Die
Weboberfläche“.

### Wenn der Browser nichts anzeigt

- **„Website nicht erreichbar“:** Läuft gnos-ng noch? Stimmen
  `https://` und `:8780`? Auf einem anderen Gerät muss beim Setup „auch im
  Heimnetz“ gewählt worden sein, und die Firewall des Rechners muss den
  Port 8780 im Heimnetz erlauben.
- **Passwort vergessen:** Das Passwort lässt sich nicht auslesen. Ist es
  verloren, richte gnos-ng mit dem Setup noch einmal ein oder frage den
  Betreiber deiner Station um Hilfe; deine Daten gehen dabei nicht verloren
  (das Setup sichert sie vorher).
