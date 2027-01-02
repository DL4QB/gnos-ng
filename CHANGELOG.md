# Änderungsprotokoll

Neue Einträge ab 26.12.2026. Ältere Versionen stehen in der Git-Historie.

## Unveröffentlicht

## 0.48.2 – 02.01.2027

- Setup-/Upgrade-Vorlagen vervollstaendigt: `ax25.chat_base_alias` und `mesh_route.chat_routing` stehen jetzt in Linux-Setup, Windows-Setup (Vorlage und Backfill) sowie allen Stationsbeispielen; frische Installationen und Upgrades erhalten beide Schluessel vollstaendig (Standard jeweils `yes`).
- Veraltete HAMNET-Erwartung im Upgrade-Test an die optionale Schluesselmeldung angepasst (seit 0.47.78 muss kein HAMNET-Schluessel gesetzt sein).
- 1:1-Chat-Relay startet ohne aktive Mesh-Routen-Topologie keine DSR-Suche mehr, sondern ruft wie vorgesehen direkt ueber AX.25; `_relay_on()` prueft zusaetzlich `mesh_route.enabled` (Test in `tests/test_chat_base_alias.py`).

## 0.48.1 – 02.01.2027

- APRS-Vorgaben geschaerft: `[aprs]` ist in Setup, Windows-Setup und Beispielen standardmaessig aus (`enabled = no`) und enthaelt kein vorbelegtes Rufzeichen und keinen Passcode (`callsign =`, `passcode =`); jeder Nutzer traegt Rufzeichen und APRS-IS-Passcode selbst in den APRS-Einstellungen ein.
- APRS-Tests und interner Plan ohne konkrete Stations-/Passcode-Werte; Paket- und GitHub-Release-Stand 0.48.1.

## 0.48.0 – 02.01.2027

- Neues optionales APRS-Add-on (`[aprs] enabled = no`): Empfang ueber das lokale LoRa-iGate per KISS/TCP (nur Empfang, kein LoRa-Senden) und APRS-IS mit Dedup, eigener `aprs.db`, Stations- und Paketliste; APRS-Menue und -Seite nur bei aktiviertem Add-on, Abschalten stoppt Dienst und Verbindungen.
- Eigener APRS-Einstellungsbereich (Aktivierung, Rufzeichen, maskierter Passcode, Heimatkoordinaten, APRS-IS-Host/Port/Filter, iGate-Host/Port, Senden-Freigabe, Kartenmodus, iGate-Pruefung mit Whitelist); manuelles Senden nur ueber APRS-IS (Status/Nachricht) bei verifiziertem Login und `is_tx_enabled = yes`.
- APRS-Seite mit eingebetteter Leaflet-1.9.4-Karte (lokal gebuendelt, OSM-Kacheln, Ausklappen als Vollbild), Status-/Fehleranzeige, Stations- und Paketliste; CSP erlaubt nur `https://tile.openstreetmap.org`, Referrer-Policy `strict-origin-when-cross-origin`.
- Konfiguration, Setup, Beispiele und Windows-Backfill um `[aprs]` ergaenzt; `aprs.db` in Sicherung und Datenbank-Migration; `passcode` in `SECRET_WORDS`; 43 APRS-Tests (Parser, KISS, APRS-IS, Store, Service, Web/HTTP, Config, i18n/Leaflet).

## 0.47.101 – 31.12.2026

- Setup-Nachbesserung: Linux setzt DATA MOD auch mit `--yes` automatisch auf USB; Windows-Konsole setzt das Menue erst nach der PTT-Wahl und fuehrt den PTT-Test auch mit `-Yes` aus (ausser `-SkipPttTest`). Live-From-Scratch: Pi/IC-7100 DATA MOD 1→3 + PTT OK (during=1, after=0); Windows-VM/IC-9700 0/0→USB/USB(B) DTR + CI-V-PTT-Test OK.

## 0.47.100 – 31.12.2026

- Icom-Setup-Menuepruefung auf alle Icom-Modelle im Setup ausgeweitet: IC-7300 (DATA MOD 0067, USB SEND 0078 mit DTR/RTS), IC-7610 (DATA1 MOD 0092, USB SEND 0095 mit A/B DTR/RTS) zusaetzlich zu IC-705, IC-9700 und IC-7100; Windows-Mapping beruecksichtigt Einzel-COM-Port beim IC-7300.

## 0.47.99 – 31.12.2026

- Icom-Setup: USB SEND und DATA MOD werden per CI-V (1A 05) modellabhaengig gelesen (IC-705 0119/0125, IC-9700 0116/0120, IC-7100 0091 ohne USB SEND). Hinweis bei falscher Einstellung; Windows-GUI-Haken (und Konsolenabfrage) setzt DATA MOD = USB und passendes USB SEND, liest zurueck und prueft.
- `rigdetect`/`setup.sh`: DATA MOD-Menuepunkte generisch je Modell, `--set-datamod-usb` mit Adresse, `--set-usbsend`; Linux-Warnung modellbezogen.

## 0.47.98 – 30.12.2026

- Begruessungshistorie zaehlt jetzt ausschliesslich echte Verbindungen ueber die HAMNET- oder UKW-Schnittstelle (AX.25/HAMNET-Verbindungsereignisse in `gnos.log` samt Rotationen, Mail-Monitor nur fuer erlaubte Ports; MHeard-Eintraege ohne Verbindungsnachweis und Blockliste seeden nicht).
- MeshCom-Stationen, ueber das MeshCom-Mailgateway eingelieferte Mails, Mailbox-/Mesh-Datenbanken, Rundrufe, Convers-/Mesh-Logs und sonstige Textquellen werden nicht mehr in `welcome_seen.json` uebernommen. Historische UKW-Portnamen (z. B. `trx`) werden beruecksichtigt, solange sie nicht als KW-Port konfiguriert sind.
- Dateiformat von `welcome_seen.json` auf Version 2 angehoben; aeltere Dateien (Version 1) werden beim Start automatisch aus den korrekten Quellen neu aufgebaut. Tests `tests/test_welcome.py` entsprechend erweitert.

## 0.47.97 – 30.12.2026

- Begruessungsmail fuer neue Stationen: Nur die Mailserver-Zentrale (`[meshcom] hub_mode = yes`, z. B. DL4QB-2) verschickt bei der ersten Verbindung einer Station ueber HAMNET oder UKW automatisch eine Willkommensmail ins Postfach (`gnos_ng/welcome.py`, `WELCOME_SUBJECT`/`WELCOME_BODY` mit QRZ-DB0SEP- und Video-Link).
- Schluessel ist das Grundrufzeichen ohne SSID (`DL1ABC-7` = `DL1ABC`); bereits bekannte Stationen bekommen nie eine Mail, auch nach langer Pause nicht. Normaler Client (`hub_mode` aus) bleibt inaktiv.
- `welcome_seen.json` neben `mailbox.db` speichert bekannte Grundrufzeichen dauerhaft. Beim ersten Start werden Altstationen aus MHeard, Maildatenbank, Mesh-Datenbank, Rundrufen, Protokollen (`gnos.log` samt Rotationen) und weiteren lokalen Quellen uebernommen, damit bestehende Stationen keine Mail erhalten.
- Tests `tests/test_welcome.py` (Textgrenzen/Links, SSID-Dedup, Persistenz, Historienquellen, Master/Client, HAMNET-Hook, KW ausgeschlossen).

## 0.47.96 – 30.12.2026

- Update-Pruefung: Der Zwischenspeicher der Release-Liste wird vor jeder Pruefung verworfen (`MultiSource.invalidate()`), sodass „Jetzt pruefen“ und der regelmaessige Abgleich neue Releases auch ohne Programmneustart finden.
- Behebt, dass eine laufende Station nach der ersten erfolgreichen Abfrage dauerhaft die alte Release-Liste behielt (z. B. wurde 0.47.95 auf der GNOS-VM nicht angeboten). Tests in `test_updater_sources` und `test_updater_manager` ergaenzt.

## 0.47.95 – 30.12.2026

- Das wechselnde Motiv im linken Web-Menue folgt jetzt festen Datumsfenstern im Jahresverlauf: 13 Motivsaetze mit je zehn eigenen SVGs (Alltag als Rueckfall, Winter, Karneval, Fruehling, Ostern, 1. Mai, Sommer, Herbst, Halloween, Sankt Martin, Advent, Weihnachten, Silvester/Neujahr).
- Ueberlappungen gewinnen nach Prioritaet; Wechsel innerhalb eines Satzes alle 30 Minuten und zusaetzlich um Mitternacht (lokale Zeit).
- Kompaktansicht zeigt das Motiv verkleinert (64 px), in der schmalen Icon-Leiste 32 px; neuer Test `tests/test_web_motifs.py`.

## 0.47.94 – 30.12.2026

- Das wechselnde Motiv im linken Web-Menue zeigt jetzt zehn Silvester-/Neujahrsmotive (Feuerwerk, Sektglaeser, Flasche, Uhr, Partyhut, Konfetti, Luftballons, Wunderkerze, Kalender 1.1., Rakete) statt der Weihnachtsmotive; Wechselintervall bleibt 30 Minuten.

## 0.47.93 – 28.12.2026

- Mesh-Routing-Topologie zeigt nur noch die beste nicht gesperrte Route je Ziel (Alternativen bleiben in der Routentabelle/API); direkte Nachbarn bleiben je Medium getrennt, Folgeschritte ueber Gateways werden nicht mehr mit dem Routenmedium eingefaerbt, sondern neutral dargestellt (`mroute.topo.unknown`).
- Vermeidet falsche UKW-Knoten/-Linien fuer HAMNET-Stationen, die nur als UKW-Alternativroute ueber einen Gateway bekannt sind.

## 0.47.92 – 28.12.2026

- Mesh-Routing-Geisterrouten: HAMNET-Server-Keepalive hält nur noch die direkte Route zum angemeldeten Client frisch, keine Transit-/2-Hop-Routen mehr; abgemeldete HAMNET-Clients werden nach 60 s Kulanz mit Nachbarn und Routen auf dem Medium entfernt (`hamnet_client_gone`, ohne RERR/Kantensperre).
- 2-Hop-RIP-Routen halten nur noch `2.0 ×` den angekündigten HELLO-Takt (direkte Nachbarn weiter `3.5 ×`); `hello_max_hamnet` Standard von 3600 auf 1200 s gesenkt (Migration 3600→1200, eigene Werte bleiben).
- Routen zeigen „Bestätigt“ (`confirmed`/`confirmed_age`, Altbestand „–“); die Topologie zeichnet gesperrte Routen nicht mehr als Knoten. Referenz/Tests/Simulation (HAMNET-Server-Keepalive mit abgeschaltetem 2-Hop-Ziel) ergänzt.

## 0.47.91 – 28.12.2026

- Mesh-Routing-Mailweg: Eine direkte Route (auch unter einer anderen SSID desselben Grundrufzeichens) hat Vorrang vor einem 2-Hop-Umweg; `rmesh_next_hop` und `rmesh_prefers_mesh` wählen dann keinen Mesh-Hop über einen anderen Nachbarn.
- Zustellung direkt an das Ziel (z. B. `<Ziel>-7`): `rmesh_note_handed` speichert sie als `delivered` statt `handed`; keine Mesh-Quittungspflicht, keine Neusendung nach 30 min.
- Housekeeping heilt alte `handed`/`resend`-Einträge an das Ziel auf `delivered`; `_rmesh_resend` sendet nicht neu, wenn eine direkte Route besteht oder die bisherige Übergabe an dasselbe Grundrufzeichen ging.
- Behebt wiederholte Meldungen „no receipt – sending again via DL1UDO-2“ und unnötige Doppelzustellungen (z. B. IN3JGL, DL1YPJ).

## 0.47.90 – 28.12.2026

- MeshCom-Serverhinweise: 6× täglich statt 4×, verteilt zwischen 09:00 und 23:00 Uhr (weiterhin mindestens 2 h Abstand); deutsche und englische Fassung bleiben am selben Termin, Englisch 10 s später.

## 0.47.89 – 28.12.2026

- MeshCom-Serverhinweise (`meshpromo.txt`): Auf eine deutsche Textzeile kann direkt eine Zeile mit `en: ` als englische Fassung folgen; sie wird zum selben Termin 10 Sekunden nach dem deutschen Text an `*` gesendet (kein eigener Termin).
- Bestehende Dateien mit nur deutschen Zeilen funktionieren unverändert; `de:` am Zeilenanfang ist optional, der englische Text wird wie der deutsche auf 100 Byte begrenzt.

## 0.47.88 – 27.12.2026

- Update-Quelle: Bei `[update] source = auto` ist GitHub jetzt die primäre Quelle; HiDrive (wird abgeschaltet) wird nur noch als Rückfall gefragt, wenn GitHub nicht erreichbar ist oder keine gültige Version liefert.
- Der Download (und `SHA256SUMS`/`.sig`) fällt nur noch auf genau dieselbe Version der anderen Quelle zurück (`.part` wird verworfen); eine höhere Version von HiDrive verdrängt GitHub nicht mehr.
- Testkanal (`root` ≠ `/`), `github` und `hidrive` bleiben unverändert; Kommentare in Setup und Beispielen sowie die Referenz beschreiben das neue Verhalten.

## 0.47.87 – 27.12.2026

- Mesh-Routing-Grafik (nur Darstellung): Rufzeichen ohne SSID und je Medium (UKW, HAMNET, KW) nur einmal; gleiche Basis auf zwei Medien erscheint je Medium als eigener Knoten. Keine Änderung an Routing, Ermittlung oder Datenmodell.

## 0.47.86 – 27.12.2026

- Dateianhänge im 1:1-Chat: höchstens 10 KB und nur Textdateien (gültige .c2-Sprachnachrichten bleiben als interne Ausnahme erlaubt); Prüfung beim Senden (Konsole/Web-Upload), Empfangen und in der Dateiauswahl.
- Relay-Verbindungen: Beim Klick auf Datei oder Mikrofon erscheint ein Popup, das verständlich erklärt, dass Dateien/Sprachnachrichten nur in direkter 1:1-Verbindung auf demselben Medium (HAMNET oder UKW) funktionieren und über Relay nur Text übertragen wird.
- Hinweis: Relay-Dateitransfer selbst ist nicht implementiert; Mail-Weg für Sprachnachrichten wurde bewusst verworfen.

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
