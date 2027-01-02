# Was ist neu

## Unveröffentlicht

## 0.48.2 – 02.01.2027

- Setup und Upgrade schreiben wieder alle Konfigurationsschluessel: chat_base_alias und chat_routing fehlten in Vorlagen und Beispielen.
- 1:1-Chat versucht ohne aktives Mesh-Routing keine Routensuche mehr, sondern verbindet direkt.

## 0.48.1 – 02.01.2027

- APRS ist in neuen Installationen standardmaessig aus und enthaelt kein vorbelegtes Rufzeichen und keinen Passcode.
- Rufzeichen und APRS-IS-Passcode traegt jeder Nutzer selbst in den APRS-Einstellungen ein.

## 0.48.0 – 02.01.2027

- Neues optionales APRS-Add-on (standardmaessig aus): Empfang ueber lokales LoRa-iGate (KISS/TCP, nur Empfang) und APRS-IS samt Stations- und Paketliste.
- APRS-Seite mit eingebetteter Leaflet-Karte (OpenStreetMap), Ausklappen als Vollbild und Statusanzeige.
- Eigener APRS-Einstellungsbereich mit maskiertem Passcode sowie iGate- und APRS-IS-Daten; APRS-Menue nur bei aktiviertem Add-on.
- Manuelles Senden ueber APRS-IS (Status/Nachricht) optional freigebbar; kein Senden ueber LoRa/433 MHz.

## 0.47.101 – 31.12.2026

- Linux- und Windows-Setup setzen Icom-DATA-MOD/USB-SEND zuverlässig und pruefen die PTT-Tastung auch im automatischen Ablauf.

## 0.47.100 – 31.12.2026

- Icom-Menuepruefung fuer alle im Setup unterstuetzten Icom-Modelle erweitert (zusaetzlich IC-7300 und IC-7610).

## 0.47.99 – 31.12.2026

- Icom-Setup liest USB SEND und DATA MOD per CI-V und warnt bei falschen Einstellungen (IC-705, IC-9700, IC-7100).
- Windows-Setup kann die passenden Menuewerte per Haken/Konsolenabfrage setzen und prueft sie zurueck.

## 0.47.98 – 30.12.2026

- Begruessungen nur noch fuer Stationen, die nachweislich ueber HAMNET oder UKW verbunden waren.
- MeshCom-Stationen und Mails ueber das MeshCom-Mailgateway werden nicht mehr in die Bekannt-Liste uebernommen.
- Alte welcome_seen.json (Version 1) wird beim Start automatisch korrekt neu aufgebaut.

## 0.47.97 – 30.12.2026

- Neue Stationen bekommen nur an der Mailserver-Zentrale (hub_mode) bei der ersten Verbindung ueber HAMNET oder UKW eine Begruessungsmail.
- SSID wird ignoriert (nur Grundrufzeichen); jede Station erhaelt die Mail genau einmal. Vorhandene Stationen aus MHeard, Mail und Logs werden uebernommen.
- Text mit Anlaufadresse https://www.qrz.com/db/DB0SEP und Video-Tutorial; KW bleibt ausgeschlossen, Clients bleiben inaktiv.

## 0.47.96 – 30.12.2026

- Update-Pruefung verwirft vor jeder Abfrage die zwischengespeicherte Release-Liste.
- „Jetzt pruefen“ und der automatische Abgleich finden damit neue Versionen auch ohne Neustart.

## 0.47.95 – 30.12.2026

- Das wechselnde Motiv im linken Web-Menue folgt jetzt festen Datumsfenstern im Jahresverlauf.
- 13 Motivsaetze mit je zehn eigenen SVGs (u. a. Winter, Ostern, Sommer, Halloween, Advent, Weihnachten, Silvester/Neujahr), Alltag als Rueckfall.
- Wechsel alle 30 Minuten und um Mitternacht; in der Kompaktansicht 64 px, in der Icon-Leiste 32 px.

## 0.47.93 – 28.12.2026

- Mesh-Routing-Grafik zeigt nur die beste Route je Ziel; Alternativrouten bleiben in der Tabelle.
- Folgeschritte über Gateways werden neutral dargestellt; HAMNET-Stationen erscheinen nicht mehr fälschlich als UKW-Knoten.

## 0.47.92 – 28.12.2026

- Mesh-Routing: HAMNET-Server-Keepalive hält nur noch die direkte Route; abgemeldete Clients fliegen nach 60 s Kulanz aus Nachbarn und Routen.
- 2-Hop-RIP-Routen laufen nach höchstens 2,0x HELLO-Takt ab; HAMNET-HELLO-Höchstabstand Standard 1200 s (Migration 3600→1200).
- Routentabelle zeigt "Bestätigt" statt Erstlernzeit, Topologie ohne gesperrte Routen.

## 0.47.91 – 28.12.2026

- Mesh-Routing-Mailweg: direkte Routen (auch unter anderer SSID desselben Grundrufzeichens) haben Vorrang vor 2-Hop-Umwegen.
- Direkt an das Ziel zugestellte Mails gelten sofort als zugestellt; keine Mesh-Quittung und keine Neusendung.
- Alte falsche "handed"-Eintraege an das Ziel heilt das Housekeeping auf "delivered"; keine Doppelzustellungen mehr.

## 0.47.90 – 28.12.2026

- MeshCom-Serverhinweise jetzt 6x am Tag zwischen 09:00 und 23:00 Uhr (mindestens 2 h Abstand).
- Deutsche und englische Fassung eines Textes bleiben am selben Termin, Englisch 10 Sekunden spaeter.

## 0.47.89 – 28.12.2026

- MeshCom-Hinweise: Auf eine deutsche Textzeile darf eine englische Fassung folgen (Folgezeile mit en: ...).
- Der englische Text wird 10 Sekunden spaeter zum selben Termin gesendet und belegt keinen eigenen Tagesslot.
- Dateien ohne englische Zeilen bleiben unveraendert gueltig.

## 0.47.88 – 27.12.2026

- Updates: GitHub ist die primaere Quelle; HiDrive ist nur noch Rueckfall, wenn GitHub nicht erreichbar ist oder keine gueltige Version liefert.
- Scheitert der Download einer Version, wird nur dieselbe Version von der anderen Quelle versucht (keine hoehere HiDrive-Version mehr).
- Testkanal und die festen Quellen github/hidrive bleiben unveraendert.

## 0.47.87 – 27.12.2026

- Mesh-Routing-Grafik zeigt Rufzeichen ohne SSID und je Medium (UKW, HAMNET, KW) nur einmal; reine Darstellungsaenderung ohne Aenderung am Routing.

## 0.47.86 – 27.12.2026

- Dateianhaenge im 1:1-Chat: hoechstens 10 KB und nur Textdateien; gueltige .c2-Sprachnachrichten bleiben als interne Ausnahme erlaubt.
- Relay-Verbindungen: Popup erklaert, dass Datei und Sprache nur direkt im selben Medium (HAMNET oder UKW) gehen; ueber Relay nur Text.
- Pruefung beim Senden, Empfangen und in der Dateiauswahl; keine Aenderung am Relay-Protokoll und kein Mail-Weg fuer Sprachnachrichten.

## 0.47.85 – 27.12.2026

- Sprachnachrichten im 1:1-Funk-Chat: Mikrofonsymbol, Aufnahme max. 15 s mit Restzeitanzeige, Codec2 3200 ueber die bestehende Dateiuebertragung.
- Eingehende und gesendete .c2-Sprachdateien erscheinen im Web-Chat als direkt abspielbare Sprachblasen; Ablage geschuetzt unter chat-voice.
- Gemeinsames Format mit gnos-mobile (C2-Kopf, 3200 bps, max. 6004 Byte); ungueltige oder zu lange Dateien bleiben normale Dateien.

## 0.47.84 – 27.12.2026

- Chat-Leerlaufzeit: offener Funk-Chat trennt erst nach 60 min ohne Nutzdaten (chat_timeout Standard 3600 s statt 900 s).
- Migration setzt den alten Standardwert 900 auf 3600 s; eigene Werte bleiben unveraendert.
- Setup, Windows-Setup und Beispiele verwenden 3600 s.

## 0.47.83 – 26.12.2026

- MeshCom-Abholhinweis-Mails: Frist pickup_hold Standard 7 Tage (168 h).
- Nach 7 Tagen ohne Abholung oder bei nicht erreichbarem Ziel wird die Mail ohne Rueckmeldung an den Absender verworfen.
- Gilt auch fuer nie angekuendigte Mails an MeshCom-Ziele; Weiterleitungsfrist greift fuer sie nicht.
- Migration setzt alte Werte 72/720 h auf 168 h; Setup und Beispiele angepasst.

## 0.47.82 – 26.12.2026

- MeshCom-Serverlisten kommen aus nodes.json (Epoch-Zeiten, Status); aeltere Server nutzen weiter nodes.html als Rueckfall.
- Die Listen ruft nur die Mailserver-Zentrale ab; normale Stationen starten keinen Abruf und keine HTTP-Verbindung.
- Abfrage alle 30 min bleibt (1-h-Fenster minus 30-min-Beacon); Standard-URLs auf OE-JSON und DL-Hostname/IP umgestellt, Migration fuer bestehende INIs.

## 0.47.81 – 26.12.2026

- MeshCom: max. 3 Mail-Einlieferungen je Grundrufzeichen in 15 min (m:, mi:, gm:), danach Hinweis; HAMNET/UKW bleiben unbegrenzt.
- gm:-Handover und -Empfang auf max. 6 Textzeilen begrenzt; Kuerzungshinweis bei zu langen Mails.
- READMEs (gnos-ng, gnos-mobile) und Setup-Handbuecher: MeshCom only ist stark eingeschraenkt, alle Funktionen erst mit UKW- oder HAMNET-Verbindung.

## 0.47.80 – 26.12.2026

- Ohne Mailforwarder sendet eine normale Station nicht mehr direkt per MeshCom; die Mail bleibt lokal in der Warteschlange, bis ein Forwarder eingetragen ist.
- Die Mailserver-Zentrale (hub_mode = yes) bleibt unveraendert; Hinweis beim Schreiben angepasst.

## 0.47.79 – 26.12.2026

- Sperrliste fuer Rufzeichen (alle SSIDs) auf der Zentrale: keine Mail/Abfragen und kein HAMNET-, Mailbox-/BBS- oder SMTP-Verkehr; Hinweis mit dl4qb@darc.de.
- Verwaltung nur im Admin-Web unter Funk-Ports & Modem: Liste sichtbar, Sperren und Freigeben (API /api/blocklist).
- MeshCom: m? und m?g gemeinsam max. 3 Abfragen je Grundrufzeichen, dann 15 min Sperre mit Kontakt-Hinweis.
- Handbuecher aktualisiert: HAMNET-Schluessel optional (Setup Linux/Windows, Web, Funktionen, Mailwege, Netzszenarien DE/EN), neue Hinweise und Bilder.

## 0.47.78 – 26.12.2026

- 1:1-Chat-Relay (FlexNet-nahe Knotenkette) standardmaessig aktiv; alte Stationen/Fehler -> Via-Fallback.
- Desktop-Chat startet bei unbekannter Route automatisch eine DSR-Suche; manueller Digipeater-Weg hat Vorrang.
- HAMNET-Zugang ohne Schluessel (require_key = no Standard); gueltige Schluessel bleiben erlaubt, require_key = yes erzwingt sie wieder.
- HAMNET-Clients verbinden auch ohne secret; Verteiler im Postfach-Adressbuch nachtraeglich bearbeitbar; Setup, Beispiele, Web-Hinweise und READMEs angepasst.

## 0.47.77 – 26.12.2026

- Neue Option [mesh_route] chat_relay (Standard no, nur Text): 1:1-Chat ueber Knotenketten FlexNet-nah; erst Ziel-OK schaltet auf connected.
- Jeder Abschnitt eigene AX.25-Verbindung (Hop-to-Hop-ARQ), Zwischenknoten unsichtbar, Abbruch bei Linkverlust, Fallback auf via.
- Web-Verbindungsdialog und Einstellungen um Relay-Auswahl ergaenzt; setup.sh, Windows-Setup und Beispiel-INIs mit chat_relay = no.

## 0.47.76 – 26.12.2026

- Neue Option [mesh_route] hamnet_port_split (Standard no): HAMNET-Ports fuer Kaskaden getrennt als Medium HAMNET:<PORT>; Stern unveraendert.
- Web-Einstellungen: Karte "Mesh-Routing (HAMNET-Ports)" mit Hinweis nur fuer Kaskade; setup.sh, Windows-Setup und Beispiel-INIs ergaenzt.
- RERR sperrt die Kante mediumuebergreifend, lokale Linkausfaelle bleiben portgenau; neuer Test tests/test_rmesh_port_split.py.

## 0.47.75 – 26.12.2026

- Via-Pfad/Digipeat bis 3 Digipeater (MAX_DIGIS 3); Chat-Routing bis 4 Hops.
- Broadcast-Bruecke fuer hub_mode-Knoten ueber alle AX.25-Ports (UKW/HAMNET, Kaskaden), Pfad mit H-Bit, keine Doppel; Via-Rueckweg zu HAMNET-Clients.
- HAMNET-Client-Kanal bidirektional (Handy-Clients), Schnell-HELLO alle Ports; mail_search Standard known (all optional, Sturmschutz).
- Via-DISC beim manuellen Trennen mit Via-Pfad; via-MHeard nicht als direkt erreichbar (Mail nutzt Mesh-Route).

## 0.47.69 – 26.12.2026

- Mesh-Routing: RERR-Backoff je Kante (10 s bis 600 s), globale RERR-Limits, veraltete Nachbarn (> 1 h) beim Laden verworfen.

## 0.47.68 – 26.12.2026

- Mesh-Routing: abgelaufener Nachbar auf einem Medium meldet keinen RERR und sperrt keine Routen, wenn der Link ueber ein anderes Medium aktiv ist.

## 0.47.67 – 26.12.2026

- HAMNET-Server laesst Digipeat-Rahmen eines angemeldeten Knotens mit fremder Quelle zu, wenn der Knoten mit H-Bit im AX.25-Pfad steht; sonst verworfen.

## 0.47.66 – 25.12.2026

- MeshCom-DM-Fenster zeigt pro gewaehltem Partner nur dessen Verlauf; Umschalten wechselt den Inhalt, fremde DMs kommen als Hinweis.
- Alte BBS-Befehle (auch mit Ø/ø) und Internet-Mail im Format adresse:betreff:text ohne mi: erscheinen nicht mehr als DM; alte Verlaeufe werden bereinigt.
- Internet-Mail-Seite zeigt manuell freigeschaltete/erlaubte Rufzeichen aus mailgw_users.ini mit Status, Tageslimit und erlaubten Absendern.
- Absenderadresse hat ein eigenes Feld fuer Erlauben/Sperren; der Sysop kann Erlauben/Sperren und Listen auch fuer ein anderes Rufzeichen nutzen.

## 0.47.65 – 25.12.2026

- Abgewiesene Internet-Mails erscheinen im Mail-Monitor als Warnzeile und in der neuen Karte "Abgewiesene Eingänge" auf der Internet-Mail-Seite.
- Der Ablehnungsgrund wird dauerhaft in mailgw.db gespeichert; die vollstaendige Mail liegt weiter im Gmail-Ordner gnos-unzustellbar.

## 0.47.64 – 25.12.2026

- MeshCom-Ausgang an offene Domains: 4 Mails pro Tag fuer nicht freigeschaltete Rufzeichen (statt 3); bei Limit Hinweis auf mi:antrag.

## 0.47.63 – 25.12.2026

- Mail-Gateway: unaufgeforderte Internet-Mails je Rufzeichen und Absenderdomain auf 2/Tag begrenzt (Ablehnung, Log/Monitor).
- Bekannte, freigegebene und DMARC-gepruefte Antworten bleiben unbegrenzt; mi allow/deny wirkt auch bei reply_only.
- DMARC-Faelschungen (Gmail-Kopf dmarc=fail) werden abgewiesen; Schalter inbound_dmarc (Standard an).
- MeshCom-Ausgang an offene Domains: 3/Tag fuer nicht freigeschaltete Rufzeichen; HAMNET/UKW/Mailbox unveraendert.

## 0.47.62 – 25.12.2026

- MeshCom DM (Web): sichtbares Rufzeichen-Feld fuer ein beliebiges Ziel; Senden wechselt das Ziel, Enter mit leerem Text setzt nur das Ziel.
- MeshCom DM: Geisterziel aus Mail-Verkehr (ohne echten DM-Eintrag) wird beim Laden verworfen; Verlaufsdatei wird bereinigt.

## 0.47.61 – 25.12.2026

- Mail-Anhang: maximal 20 kB (20.000 Bytes) im Postfach und bei Internet-Mail; eingehende aeltere Anhaenge bis 50 kB bleiben lesbar.

## 0.47.60 – 25.12.2026

- Bild-Sync: Die Zentrale meldet beim Push abgelaufene Bilder/Tombstones (ausserhalb der 7-Tage-Aufbewahrung) als expired; alte Clients bleiben kompatibel.
- Bild-Sync-Client: abgelaufene Eintraege werden lokal entfernt und nicht endlos erneut gepusht; der schnelle Abgleich per Pruef-Hash greift wieder.

## 0.47.59 – 25.12.2026

- MeshCom/APRS-IS: Textmeldungen mit APRS-FI:-Praefix (auch mehrfach) werden bereinigt; m?, m:... und mi:... wirken wieder wie ohne Praefix.
- MeshCom-DM-Fenster: Mail- und Systemverkehr (auch per APRS-FI) ist keine Direct Message mehr; alte Eintraege werden bereinigt.
- MeshCom-DM-Schaltflaechen: nur echte DM-Kontakte, neueste zuerst; reine Zielwahl sortiert nicht mehr um, die Buttons bleiben stabil.

## 0.47.58 – 24.12.2026

- Weboberflaeche: Der Knopf „gnos beenden“ ist auch als systemd-Dienst sichtbar; ein Klick meldet dann den Dienst-Hinweis.
- Media/Sprachnachrichten: Nur noch Codec2 3200 bps (1600/2400 entfallen); Live-Anzeige von Restzeit und Restgroesse mit Autostopp am Limit.
- Rundruf: Prio bleibt 8 Stunden gueltig und verschwindet danach von selbst; das gilt fuer Anzeige, Abgleich und lokale Liste.

## 0.47.55 – 23.12.2026

- Funkgeräte-Hintergrundprüfung: Hält das eigene Modem (Direwolf/Mercury) den CAT-Port auch als seriellen PTT-Port offen, wird er nicht mehr als CAT geprüft.
- Die wiederholten „cannot open COMx“-Meldungen entfallen; bestehende Profile und Konfigurationen bleiben unverändert.
- Windows-Fehler 5 (Zugriff verweigert) beim Öffnen eines COM-Ports gilt als „Port belegt“ statt als fehlende CAT-Antwort; die Probe bricht sofort ab.

## 0.47.54 – 23.12.2026

- 1:1-Funk-Chat: Die Gegenstelle zeigt beim Tippen "✎ schreibt…" (Web, Terminal, UKW/HAMNET); hoechstens alle 10 s ein kurzes Signal, nur mit typing-Cap.
- Postfach: Mails lassen sich im Web und im Terminal-Postfach weiterleiten (Fwd:-Betreff, Kopfzeilen mit Originaltext, Anhang im Web).

## 0.47.53 – 23.12.2026

- Postfach: Mails lassen sich im Web und im Terminal-Postfach weiterleiten (Fwd:-Betreff, Kopfzeilen mit Originaltext, Anhang im Web).

## 0.47.52 – 22.12.2026

- Rundruf-Bruecke: Die Bruecken-Aussendung auf den Zielport (z. B. HAMNET nach UKW) wird zusaetzlich im Monitor als TX angezeigt.

## 0.47.51 – 22.12.2026

- Ports: Ein per port off oder Weboberflaeche gestoppter Port bleibt nach dem Neustart aus, bis er manuell wieder eingeschaltet wird.
- Konfigurierte inaktive Ports bleiben in der Weboberflaeche sichtbar und lassen sich dort wieder einschalten.

## 0.47.50 – 22.12.2026

- HAMNET: KISS-Spiegelung von UKW-/KW-Frames an HAMNET-Clients entfernt; UKW-Stationen erscheinen dort nicht mehr faelschlich als HAMNET.
- Rundruf-Bruecke und Mesh-HELLO bleiben unveraendert.

## 0.47.49 – 22.12.2026

- Mailforwarder immer zuerst; erst nach gescheiterter/gesperrter Funkrunde Alternative (direkt/Mesh). 1:1-Chat-Auto-Via unveraendert.
- Alternativrouten nutzen den gescheiterten Forwarder nicht als ersten Hop; direktes Ziel wird auch bei 2-Hop-Route angerufen, wenn frisch gehoert.
- Gesperrte Forwarder-Funkrunde zaehlt auch dann als Fehlschlag, wenn der HAMNET-Port ihn wegen gleichen Grundrufs wie der Server fuer erreichbar haelt.
- Mesh-Clients (HELLO-Flag c, z. B. gnos-mobile) sind nie Mail-Transit/Ersatz-Forwarder; alte Transit-Routen ueber sie werden entfernt, direkte Route bleibt.
- Direkte Auslieferung an ein Endgeraet nur fuer dessen eigenes Rufzeichen; gnos-mobile weist fremde Empfaenger ab und nimmt eigene Post auch ohne Forwarder an.

## 0.47.45 – 21.12.2026

- 1:1-Chat auf HAMNET ruft Ziele mit angemeldetem Basisruf immer direkt ohne Digipeater-/Mesh-Weg; auch ein angegebener Weg wird auf HAMNET verworfen
- Cross-Medium-Wege ueber ein Gateway (z. B. HAMNET-Client zu UKW-Ziel) funktionieren weiter wie bisher

## 0.47.44 – 21.12.2026

- HAMNET-Clients sind bidirektionale Mesh-Nachbarn und werden im HELLO mit + angekuendigt, auch bei minimalen Clients wie gnos-mobile
- Gespiegelte UKW-Rahmen an angemeldete HAMNET-Clients werden nicht mehr roh zugestellt; verhindert falsche Direktantworten nur auf HAMNET

## 0.47.43 – 21.12.2026

- BBS-Mailbox: Rubriken-Auswahl jetzt als kompakter Knopf mit Suchdialog statt grosser Kachelwand
- Rubriken alphabetisch sortiert (auch Sync-Auswahl und Schreib-Dialog), mit Filter und „Leere ausblenden“

## 0.47.42 – 21.12.2026

- Bestehende Stationen verlieren das alte Standard-Abo der BBS-Rubrik Technik einmalig automatisch
- Eigene Abolisten und bewusst in der Weboberflaeche gewaehlte Rubriken bleiben erhalten; weniger Funkverkehr bei Stationen, die Technik nie gelesen haben

## 0.47.41 – 21.12.2026

- Chat ohne SSID: c DL1ABC ruft den Basisruf (SSID 0); GNOS-Stationen nehmen ihn zusaetzlich zur eigenen SSID an, die eigene SSID bleibt erhalten
- Automatischer Digipeater-Weg fuer den 1:1-Chat aus dem Mesh-Routing, auch zwischen UKW und HAMNET und bei mehreren Hops (hoechstens 2 Digipeater)
- Scheitert die erste Route, probiert GNOS die naechste und zeigt den Hinweis an
- Gateways waehlen den Ausgangsport anhand direkter Mesh-Nachbarn (zuverlaessiger als MHeard)
- Neue Schalter chat_base_alias und chat_routing sind standardmaessig an und nur in der gnos.ini aenderbar

## 0.47.40 – 21.12.2026

- BBS-Forward uebernimmt White-Pages-Aktualisierungen als White Pages statt als unzustellbare Mail an WP
- Ungueltige private BBS-Forward-Empfaenger werden verworfen und protokolliert

## 0.47.39 – 20.12.2026

- Mailbox-Rubriken werden jetzt überall alphabetisch (A-Z) angezeigt
- Die Weboberfläche zeigt viele Rubriken übersichtlich als Raster mit Zähler, Filterfeld und Alle anzeigen / Kompakt

## 0.47.38 – 20.12.2026

- BBS-Abgleich überträgt beim ersten Abruf einer abonnierten Rubrik nur noch die letzten 10 Nachrichten (spart Zeit auf UKW)
- Bei regelmäßigen Abgleichen innerhalb von 5 Tagen kommt danach wie gewohnt der gesamte Zuwachs
- Ist der letzte Abgleich einer Rubrik länger als 5 Tage her, werden wieder nur die letzten 10 Nachrichten übertragen

## 0.47.37 – 20.12.2026

- Korrektur bei MeshCom-Serverlisten: Der Abruf über HTTP-Rückfall (z. B. für 192.68.17.26) funktioniert wieder; HTTPS nutzt weiterhin geprüfte Zertifikate
- Standardwerte und das Selbst-Update ziehen die HTTP-Rückfalladresse automatisch nach

## 0.47.36 – 20.12.2026

- Der Knopf unten links im Menü wechselt jetzt direkt zwischen Normaler Ansicht und Kompakt-Ansicht (die aktuelle Seite bleibt erhalten)
- Der bisherige Knopf zur klassischen Ansicht wurde aus dem Menü entfernt (die klassische Ansicht bleibt im Code erhalten)
- Der doppelte Link unter Einstellungen entfällt damit

## 0.47.35 – 20.12.2026

- Neu: alternative kompakte Weboberfläche unter /compact für kleinere Laptop-Bildschirme (ab 1280x720) und Browser-Zoom
- Gleiches Aussehen wie bisher (HUD und klassisch), aber mit kleineren Schriften, Knöpfen, Eingabefeldern und schmaler Seitenleiste
- Der Monitor unten ist dort anfangs ausgeblendet und lässt sich mit einem Klick in der Kopfzeile wieder einblenden
- Die normale Weboberfläche bleibt unverändert; ein Link zur Kompakt-Ansicht liegt unter Einstellungen -> Darstellung

## 0.47.34 – 20.12.2026

- Sicherungen und Updates prüfen Sperren und bewahren bei Fehlern den Rückweg.
- Vor der ersten Passwortänderung ist die Wiederherstellung nur lokal möglich.
- Windows wartet bei unklarer Digirig-Audiozuordnung. Modemfehler blockieren den Neustart.
- Mailbox und Internet-Mail behandeln Anhänge, Abbrüche und Bestätigungen zuverlässiger.
- MeshCom prüft HTTPS, sortiert Zeilen am Nummernumlauf und sichert offene Abholhinweise.

## 0.47.33 – 19.12.2026

- Windows: nach einem Rechner-Neustart startet GNOS wieder (vorher konnte eine liegengebliebene Sperrdatei den Start verhindern)
- Windows mit Digirig: ist er nicht angesteckt, startet das Modem nicht auf einer anderen Soundkarte, sondern wartet auf ihn
- Windows mit Digirig Lite: hat Windows die Soundkarten neu nummeriert, stellt GNOS die Auswahl beim Start richtig

## 0.47.32 – 19.12.2026

- Das Installationspaket enthaelt keine Entwicklerunterlagen und Tests mehr; am Programm aendert sich nichts

## 0.47.31 – 19.12.2026

- Korrektur zu 0.47.29: Stationen wiederholen keine Rundrufe mehr, das macht nur noch die Zentrale
- Digipeat gilt jetzt nur noch fuer direkte Verbindungen ueber die Station (z. B. c DL1ABC via DL1UDO)
- Der Knopf auf der Rundruf-Seite heisst jetzt "Digipeater (Via-Verbindungen)"

## 0.47.30 – 19.12.2026

- Der erste BBS-Abgleich einer neuen Station holt keine Gruppe mehr mit (vorher Technik); erst kommt nur die Liste der Gruppen, danach die abonnierten

## 0.47.29 – 19.12.2026

- Neu bei "Meine Funkgeraete": Mit "Test-Ton senden" laesst sich der Sendepegel pruefen (bis 15 Sekunden 1-kHz-Ton, danach wird die PTT immer freigegeben)
- Das Digirig Lite steht bei der Einrichtung in der Geraeteliste und wird automatisch erkannt (Linux, Windows, Web); PTT und Soundkarte sind schon eingetragen
- Mails gehen zuerst per Funk: Wird die Station auf UKW oder HAMNET gehoert, versucht GNOS es mehrmals nach kurzer Pause, MeshCom kommt erst danach
- Die Anzeige Empfangspegel haengt nicht mehr an alten Werten: nach dem Zurueckdrehen des Reglers zeigt sie sofort den neuen Pegel
- Der Abgleich der Rundrufe mit der Mailbox startet schon 1 bis 3 Minuten nach dem Programmstart (vorher 20 bis 30 Minuten)
- Digipeat (Wiederholen gehoerter Rundrufe auf UKW) ist jetzt bei allen Stationen standardmaessig eingeschaltet
- Neueinrichtung ohne CAT-Kabel (Digirig): ein altes Funkgeraet (z. B. IC-9700) einer frueheren Einrichtung taucht nicht mehr wieder auf
- Per MeshCom kommen hoechstens 6 Zeilen je Mail an (mit Hinweis auf GNOS-NG) und die Mail gilt dann als zugestellt; Neuabruf fruehestens nach 15 Minuten

## 0.47.28 – 19.12.2026

- Funkgeraete mit CM108-Chip (z. B. Digirig Lite) lassen sich fuer die Sendetaste (PTT) in der Weboberflaeche einrichten, unter Linux und Windows
- Neuer Bereich "Audio-Pegel" bei "Meine Funkgeraete": Empfangs- und Sendelautstaerke der Soundkarte per Schieberegler einstellen
- Auf deutschem Windows wird das CM108-Geraet jetzt gefunden (Umlaute in Geraetenamen brachten die Erkennung zum Absturz)
- Die Anzeige "Empfangspegel" zeigt, ob das Signal zu leise, gut oder uebersteuert ist (nach empfangenen Paketen)

## 0.47.26 – 18.12.2026

- Das Mesh-Routing sendet HELLO bei ruhigem Netz seltener (UKW bis 15 Minuten, HAMNET bis 1 Stunde); bei aelteren Nachbarn bleibt der alte Takt
- Faellt die naechste Station auf dem Weg einer Mail aus, wechselt GNOS schneller auf einen anderen Weg oder sucht sofort einen neuen
- Mail-Auftraege per MeshCom (m: an andere Stationen, mi:) bearbeitet nur noch die Zentrale; die Internet-Mail im Menue funktioniert wie bisher
- Frische Installationen: ein Fehler in der Vorlage der Mesh-Routing-Einstellungen ist behoben, die neue gnos.ini laesst sich wieder laden
- Die Beispieldatei fuer das Internet-Mail-Gateway enthaelt nur noch eine Beispieladresse

## 0.47.24 – 17.12.2026

- Testversion ohne Aenderung am Programm, um das Update von GitHub zu pruefen

## 0.47.23 – 17.12.2026

- Updates kommen jetzt von GitHub und, solange es sie gibt, auch von HiDrive; faellt eine Quelle aus, nimmt die Station die andere
- Signatur und Pruefsumme der Pakete werden wie bisher geprueft, egal woher sie kommen
- Das Programmprotokoll (gnos.log) zeigt bei Updates, welche Quelle gefragt wurde und warum ein Paket nicht angeboten wird

## 0.47.22 – 17.12.2026

- Die Mailliste im Web zeigt beim Absender die Quittung vom Ziel: gruener Haken bei zugestellt, gelb solange die Quittung aussteht

## 0.47.21 – 17.12.2026

- Der Knopf "Alle jetzt versuchen" (kick all) loest keine Flut von MeshCom-Abholhinweisen mehr aus; die Hinweis-Zeiten bleiben bestehen

## 0.47.20 – 17.12.2026

- Solange eine Verbindung zu einem Nachbarn offen ist, bleiben dieser Nachbar und die Routen ueber ihn gueltig und laufen nicht mitten im Abgleich ab

## 0.47.19 – 16.12.2026

- Wartet eine Mail auf den Funkweg, beendet ein laufender Abgleich (BBS, Bilder, Rundruf) seine Verbindung und gibt den Platz frei
- Neue Abgleiche starten erst, wenn keine Mail mehr zur Zustellung ansteht

## 0.47.18 – 16.12.2026

- Hat eine Station mehr Nachbarn als in ein HELLO passen, meldet jedes HELLO ein anderes Fenster der Liste, sodass alle regelmaessig vorkommen
- Die Mail-Ansicht zeigt beim Absender die Quittung vom Ziel: gruener Punkt und Haken bei zugestellt, gelb solange die Quittung aussteht

## 0.47.17 – 16.12.2026

- Ein Gateway mit UKW und HAMNET meldet seine Nachbarn auf beiden Medien; Stationen sehen so Routen zu Stationen am anderen Medium
- Routen werden je Medium gefuehrt; wird eine Station auf UKW und HAMNET gehoert, gibt es zwei Wege, und beim Ausfall bleibt der andere

## 0.47.16 – 16.12.2026

- Die MeshCom-Bremsen aus 0.47.12 bis 0.47.14 entfallen; die Hinweis-Zeiten bei Server und Clients bleiben unveraendert
- Clients mit eingetragenem Mailforwarder senden Postfach-Mail nicht mehr ueber MeshCom; sie wartet auf einen Funk- oder HAMNET-Weg
- DMs, Gruppen, Live-Nachrichten und die taegliche Abfrage m?g bleiben unveraendert

## 0.47.15 – 16.12.2026

- Clients mit eingetragenem Mailforwarder senden keine eigenen Abholhinweise oder Mail-DMs mehr ins MeshCom; das uebernimmt der Mailserver
- Das automatische Nachfragen nach Post ueber MeshCom (m?g) erfolgt hoechstens einmal taeglich
- DMs, Gruppen und Live-Nachrichten im MeshCom bleiben unveraendert

## 0.47.14 – 16.12.2026

- Die MeshCom-Bremse gilt auch fuer reine MeshCom-Stationen: bleibt eine automatische Sendung unbeantwortet, folgt die naechste fruestens nach einer Stunde
- Antwort des Forwarders, quittierter Abholhinweis, Funk- oder Mesh-Weg und Jetzt neu bewerten heben die Bremse auf
- Auch die automatischen Abholhinweise ans MeshCom sind gebremst: ohne Funk-, HAMNET- oder Mesh-Weg hoechstens einer je Stunde und Station
- Die Bremse bleibt nach einem Neustart erhalten; DMs, Gruppen und Handbefehle sind nicht betroffen

## 0.47.12 – 16.12.2026

- Neue MeshCom-Bremse: faellt der Mailforwarder auf allen Funk- und HAMNET-Wegen aus, sendet jede Station hoechstens einmal je Stunde per MeshCom an ihn
- Die Bremse gilt auch nach einem Neustart und endet, wenn der Forwarder wieder gehoert wird, eine Mesh-Route besteht oder Jetzt neu bewerten gedrueckt wird
- Mesh-Routing hat jetzt Vorrang vor MeshCom: Mails mit Mesh-Route gehen zuerst an den ersten Hop der Route
- MeshCom und Mailforwarder folgen erst, wenn der erste Hop nicht zu hoeren ist oder das Mesh viermal scheiterte
- Die Knoepfe Jetzt neu bewerten und Aktualisieren auf der Seite Mesh-Routing funktionieren jetzt
- Das Log nennt je Mail den Grund der Wegwahl, auch ob der erste Hop gehoert wurde

## 0.47.9 – 16.12.2026

- Mails mit vielen Fehlversuchen ueber den Mailforwarder nutzen jetzt eine bestehende Mesh-Route; Fehlversuche zaehlen erst ab der Route.
- Der Knopf Jetzt neu bewerten setzt diesen Zaehler zurueck.
- Im Log steht je Mail eine Zeile, ob eine Mesh-Route bestand oder warum der Forwarder genommen wird.
- Das Update setzt alte Standardzeiten beim Mesh-Routing einmalig auf HELLO 200 und Nachbar/Route 700 Sekunden; eigene Werte bleiben.

## 0.47.8 – 16.12.2026

- Neue Standardwerte beim Mesh-Routing: HELLO alle 200 Sekunden, Nachbarn und Routen gelten 700 Sekunden; ein ausgefallener Nachbar faellt nach 10 Minuten auf.
- Mail an eine andere SSID (zum Beispiel DL3RBW-7) nutzt die Mesh-Route zur Station mit demselben Grundrufzeichen.
- Ist eine Station nur ueber das Mesh erreichbar, ruft GNOS sie nicht mehr direkt an, auch wenn ein alter MHeard-Eintrag Reichweite vortaeuscht.
- Auf der Seite Mesh-Routing sendet der Knopf Jetzt neu bewerten sofort ein HELLO und prueft wartende Mails erneut.

## 0.47.7 – 16.12.2026

- Der eingetragene Mailforwarder ist nur noch letzte Moeglichkeit: gibt es eine Mesh-Route zum Ziel, nimmt die Mail diese statt des Forwarders.
- Ohne Route, bei einem gesperrten Weg oder nach 4 gescheiterten Versuchen geht die Mail wie bisher an den Mailforwarder.
- Ein altes MHeard-Eintrag blockiert die Mesh-Suche nicht mehr; nur frisch gehoerte Stationen zaehlen als direkt erreichbar.
- Eine Linkfehler-Meldung, die die eigene Station betrifft, wird nicht noch einmal weitergesendet; das spart Funkverkehr.

## 0.47.5 – 16.12.2026

- Mesh-Routing laeuft jetzt auch ueber HAMNET: Stationen mit HAMNET und UKW verbinden beide Netze, so findet eine Suche auch Stationen im jeweils anderen Netz.
- Neuer Schalter hamnet im Abschnitt mesh_route (Standard yes); er wird bei bestehenden Installationen automatisch ergaenzt.
- Mesh-Frames tragen immer das Stationsrufzeichen als Absender, auch waehrend einer Mailbox-Sitzung; Routensuchen werden dadurch nicht mehr verworfen.
- Die Routensuche braucht keine SSID: DL3RBW findet DL3RBW-1.
- Das HELLO wird auf HAMNET auch bei offener Verbindung gesendet; es kommt alle 5 Minuten.
- Mesh-Routing und Mail ueber mehrere Stationen sind bei allen Stationen und auch bei HAMNET-Clients nach dem Update eingeschaltet.

## 0.47.3 – 16.12.2026

- Neu: Mesh-Routing. GNOS-Stationen auf UKW finden selbst Wege ueber mehrere Stationen; die Seite Mesh-Routing zeigt Nachbarn, Routen und Suchen.
- Mails zu Stationen, die nicht direkt erreichbar sind, nehmen den Weg ueber das Mesh; der bisherige Weg ueber Funk, MeshCom und Gateway bleibt erhalten.
- Bei Mails ueber mehrere Stationen kommt eine Zustellquittung; bleibt sie aus, geht die Mail ueber eine andere Station noch einmal.
- Mesh-Routing ist standardmaessig an (Einstellung enabled im Abschnitt mesh_route); mit no verhaelt sich GNOS wie zuvor.
- Alle 5 Minuten sendet jede Station ein kurzes HELLO; eine Routensuche gibt es nur fuer Stationen, die erkennbar am GNOS-Mesh teilnehmen.
- Aeltere GNOS-Versionen ignorieren die Mesh-Frames und bleiben mit neuen Stationen voll kompatibel.
- Das Web-Update ergaenzt die neuen Schluessel im Abschnitt mesh_route in bestehenden Konfigurationen; vorhandene Werte bleiben unveraendert.

## 0.43.59 – 15.12.2026

- Unter Einstellungen > Darstellung laesst sich jetzt zwischen normalen und kleinen Schaltflaechen waehlen.
- Die kleine Darstellung verkleinert Schaltflaechen und Eingabefelder deutlich und gilt nur fuer den jeweiligen Browser.
- Farben und Aufbau bleiben gleich; bei hoher Vergroesserung oder kleiner Bildschirmaufloesung passen die Bedienelemente wieder besser.

## 0.43.58 – 15.12.2026

- Sicherungen anderer GNOS-Versionen werden nicht mehr angenommen; nur Sicherungen der installierten Version lassen sich wiederherstellen.
- Aeltere Sicherungen werden in der Backup-Liste nicht mehr angezeigt; die Auswahl enthaelt nur Sicherungen der eigenen Version.
- Unter Windows erscheint beim GNOS-Start keine UAC-Abfrage der Firewall-Hilfe mehr, wenn die Firewall-Regeln bereits vorhanden sind.
- Eine Administratorabfrage erfolgt nur noch, wenn die Firewall-Regeln eingerichtet oder geaendert werden muessen.

## 0.43.57 – 15.12.2026

- Das portable Windows-Paket enthaelt wieder Mercury 1.9.24 im Ordner mercury\.
- Setup und Launcher finden mercury.exe damit direkt in der Installation; die Warnung ueber fehlendes Mercury entfaellt.
- Der Build prueft die enthaltene mercury.exe und schliesst mercury-ui.exe aus.

## 0.43.56 – 15.12.2026

- Die Windows-Uebernahme einer vorhandenen Installation fuehrt jetzt alle Versionsschritte aus; auch 0.43.55-Installationen ziehen backup_keep = 0 sauber nach.
- Fehlende UKW-Einstellungen werden beim Windows-Import ergaenzt; die dynamische UKW-Verteilung bleibt nur auf der berechtigten Zentrale aktiv.
- Clients behalten dynamic = no; die lokale Einstellung ist auf Clients ohne Wirkung.

## 0.43.55 – 15.12.2026

- Die Liste vorhandener Sicherungen hat jetzt Loeschen-Schaltflaechen fuer einzelne Sicherungen und fuer alle Sicherungen.
- Das interne Start-Backup ist standardmaessig abgeschaltet; bestehende Einstellungen mit dem alten Standardwert werden umgestellt.
- Unter Windows erscheinen beim Einrichten und Start der Firewall-Regeln keine PowerShell- oder Konsolenfenster mehr; nur die UAC-Abfrage bleibt.

## 0.43.54 – 15.12.2026

- Nach einer Wiederherstellung unter Linux bleibt die HTTPS-Verbindung im Browser gueltig.
- Bei selbstsigniertem Zertifikat behaelt die Zielinstallation Zertifikat, Schluessel und lokale CA; die uebrigen Daten werden vollstaendig wiederhergestellt.
- Die Weboberflaeche zeigt nach dem Neustart wieder die Anmeldung statt im Warte-Overlay stehen zu bleiben.

## 0.43.53 – 15.12.2026

- Die Wiederherstellung unter Windows wird nicht mehr durch geöffnete Logdateien wie var/console.log blockiert.
- Vorhandene Logs bleiben erhalten; Datenbanken, Konfiguration und Zustände werden vollständig aus der Sicherung übernommen.
- Die Sicherung enthält weiterhin alle Daten und optional die Logdateien.

## 0.43.52 – 15.12.2026

- In den Einstellungen lässt sich jetzt ein vollständiges Backup aller GNOS-Daten in einen wählbaren Ordner speichern; der genaue Speicherort wird angezeigt.
- Vorhandene Sicherungen werden mit Datum, Version und Größe aufgelistet; Download und Einspielen auf frischer Installation inklusive.
- Die Wiederherstellung prüft die Sicherung vorab, sichert den bisherigen Stand, startet GNOS kontrolliert neu und funktioniert unter Linux und Windows.

## 0.43.51 – 15.12.2026

- Eine Linux-Neuinstallation ohne --upgrade sichert nach Bestätigung alle alten Benutzerdaten (.config, .local/share, .local/state) als .bak und startet neu.

## 0.43.50 – 15.12.2026

- Eine Linux-Neuinstallation sichert eine vorhandene ~/.config/gnos-ng als .bak, startet sauber neu und weist auf --upgrade zum Erhalt alter Daten hin.

## 0.43.49 – 15.12.2026

- Das Linux-Setup erzwingt bei Neuinstallationen den Passwortwechsel auch dann, wenn noch eine ältere Konfiguration ohne eigenes Web-Passwort vorliegt.

## 0.43.48 – 15.12.2026

- Neue Web-Passwörter benötigen mindestens 8 Zeichen und mindestens 2 Sonderzeichen; der Hinweis wird bei der Passworteingabe angezeigt.

## 0.43.47 – 15.12.2026

- Bei einer Neuinstallation ohne eigenes Web-Passwort verlangt die Weboberfläche beim ersten Aufruf sofort die Änderung des Standard-Passworts.
- Bestehende Installationen und Upgrades behalten ihr bisheriges Verhalten bei.

## 0.43.46 – 15.12.2026

- Windows erlaubt HTTPS im lokalen Netz auch im Netzwerkprofil „Öffentlich“. Das Standardpasswort funktioniert weiterhin.
- Ein Upgrade übernimmt funktionierende LAN-Einstellungen und repariert die lokale Beschränkung aus betroffenen Vorversionen.

## 0.43.45 – 15.12.2026

- „GNOS beenden“ bricht laufende Aussendungen, Verbindungen und Übertragungen sofort ab.
- GNOS gibt seine lokalen Ressourcen frei und beendet den Prozess auch dann, wenn das Aufräumen hängen bleibt.

## 0.43.44 – 15.12.2026

- Die Weboberfläche ist standardmäßig per HTTPS im LAN erreichbar, auch mit dem Standardpasswort.
- Ein Upgrade behält vorhandene LAN-Bindungen. Mit der Setup-Option für LAN-Zugriff kann eine lokale Bindung wieder geöffnet werden.

## 0.43.43 – 15.12.2026

- Selbst-Update sichert Datenbanken und Einstellungen und prüft die Betriebsbereitschaft wiederholt.
- Funk-, Mail- und Webpfade behandeln Sitzungswechsel, große Eingaben und langsame Verbindungen robuster.
- Webzugriff aus dem Netz benötigt HTTPS und ein persönliches Passwort. Bindungen mit Standardpasswort wechseln auf lokalen Zugriff.
- Das Windows-Setup bezieht Mercury bei Bedarf separat. Bestehende Mercury-Installationen bleiben erhalten.

## 0.43.42 – 15.12.2026

- Das automatische Linux-Upgrade mit --yes startet einen zuvor laufenden GNOS-Dienst wieder zuverlässig.

## 0.43.41 – 15.12.2026

- Mesh DM zeigt Nachrichten nach einem Zielwechsel wieder an, filtert Mail- und Blätterbefehle heraus und behält höchstens die letzten 10 Einträge.
- Antworten im Web-Postfach auf externe Internet-E-Mails öffnet Internet-Mail mit Original-Absender, sofern dieser nicht per Funk oder MeshCom erreichbar ist.
- Der UDP-Empfangsport für MeshCom (Standard 1799) lässt sich in den Einstellungen ohne Neustart sowie beim Setup ändern; gesendet wird weiter an Port 1799.

## 0.43.40 – 14.12.2026

- GNOS erkennt mehrere bereits laufende rigctld-Dienste über ihre TCP-Endpunkte, ohne belegte serielle Anschlüsse zu öffnen.
- Geteilte Funkgeräte lassen sich automatisch oder mit einer rigctld-Adresse einrichten; vorhandene Profile bleiben unverändert.
- Nach einem USB-Neuanschluss kann GNOS einen eindeutig veralteten rigctld-Dienst bei Funk-Idle kontrolliert neu starten.
- Der Funkgeräte-Scan protokolliert USB-Port, offene Dateideskriptoren und CAT-Antworten mit einer sichtbaren Scan-ID für die Fehlersuche.

## 0.43.38 – 14.12.2026

- Unter Linux lässt sich GNOS nun per --service als systemd-Systemdienst betreiben, sodass auch ohne grafische Oberfläche kein Terminalfenster erscheint.
- Über ./gnos-service.sh enable oder disable aktivieren und deaktivieren bestehende Installationen nach dem Web-Update den Systemdienst ohne Neuinstallation.
- Fehlendes tmux wird beim Aktivieren automatisch nachinstalliert, damit das laufende Terminal jederzeit über tmux attach -t gnos einsehbar bleibt.
- Fehlbedienungen, Root-Aufrufe und Konflikte mit laufenden GNOS-Prozessen werden abgefangen und ausführlich in gnos-service-debug.log protokolliert.

## 0.43.37 – 14.12.2026

- Die Mailzustellung läuft je Port und auf Mehrverbindungs-UKW-Kanälen nun parallel, sodass kurze Mails und andere Ports nicht hinter langen warten.
- Mindestens ein Verbindungsplatz bleibt auf Mehrverbindungs-Ports stets für eingehende Anrufe frei.
- Beendet man GNOS während einer aktiven Mailübertragung, bricht der Abbau sofort ohne lange Wartezeit sauber ab.

## 0.43.36 – 14.12.2026

- Eingehende I-Rahmen im Verbindungsaufbau lösen kein DM mehr aus, sodass bei verpasstem UA weder DM-Stakkato noch Selbstabbruch entstehen.
- Im Grundzustand wird höchstens ein DM alle 2 s gesendet, um mehrfache Kurzaussendungen bei Burst-Resten zu vermeiden.
- Quittungen (RR) nehmen fällige UKW-CAP-Meldungen nun bis zu 8 s im Voraus direkt im selben Sendeschub mit.

## 0.43.35 – 13.12.2026

- Gedrosselte UKW-Clients weichen per KISS-SLOTTIME/PERSIST dynamisch zurück, damit ruhigere Stationen und die Zentrale Vorrang behalten.
- Bei mehreren aktiven Verbindungen auf dem UKW-Kanal beendet P=1 Mehr-Frame-Bursts, sodass Quittungen (RR F=1) sofort ohne 1,5-s-Wartezeit folgen.
- Zentrale (CSL) bleibt mit kürzerem DWAIT und höherem PERSIST vorrangig auf der Frequenz, lässt Clients aber mehr Platz für Quittungen.

## 0.43.34 – 13.12.2026

- UKW-Fairness reagiert deutlich schneller: 30-s-Messfenster, 8-s-Regelintervall, Eingriff bereits ab 15 % Überschuss mit stärkerem Einstieg ab 70 ms.
- Kurze Quittungspausen bis 6 s setzen aktive Verbindungen nicht mehr auf 0 ms zurück, solange direkt vorher Nutzdaten gelaufen sind.
- Empfänger zählen nun auch fremde Pakete auf der Frequenz als Kanalbelegung für ihren Antwort-Timer (T1), um Fehlabbrüche bei Mehrstationsbetrieb zu vermeiden.

## 0.43.33 – 13.12.2026

- Gemeinsame Uplink- und Downlink-Fairness auf der Zentrale: Mehr-Frame-Bursts bis 3 Pakete, sanfte Downlink-Pausen bei Überlast und weniger Steuerframes.
- Bei geteiltem UKW-Kanal wächst der Antwort-Timer mit den aktiven Verbindungen und das Sendefenster bleibt bei mindestens 2 Rahmen.
- Clients bündeln fällige Quittungen und Fairness-Meldungen zusammen in einen Sendevorgang statt zweier getrennter Kurzaussendungen.
- Die Ansicht UKW-Fairness richtet alle Zahlenspalten bündig aus, unterscheidet Uplink/Downlink und erklärt alle Kennzahlen direkt auf der Seite.

## 0.43.32 – 13.12.2026

- Eingabezeilen und Senden-Buttons in der Weboberfläche brechen bei Browser-Zoom oder kleineren Displays sauber um, statt aus den Karten zu laufen.
- Zweispaltige Karten stapeln sich automatisch untereinander, sobald neben der Seitenleiste nicht mehr genug Breite vorhanden ist.

## 0.43.31 – 13.12.2026

- Auf der Zentrale zeigt der administrative Menüpunkt UKW-Fairness live je Station Pace-Wert, Lease-Restzeit, Warteschlange und die letzten Änderungen.
- UKW-Fairness-Ereignisse (CAP-Bedarf, SET-Änderungen, aktive Refreshes und Scheduler-Konkurrenz) werden zusätzlich nachvollziehbar in gnos.log protokolliert.

## 0.43.30 – 13.12.2026

- UKW-Clients mit zentralem Mailforwarder nehmen signierte CSL-Vorgaben an und erneuern CAP alle 20 s bei Bedarf (sonst 30 s).
- UKW-Fairness-Leases gelten 90 Sekunden, sodass auch einzelne verlorene Steuerframes überbrückt werden.
- Die Sendebremse greift sanft schrittweise bis 500 ms nach FX.25-Rahmensendezeit und löst bei Entlastung oder Konkurrenzende wieder auf 0 ms.

## 0.43.29 – 13.12.2026

- Änderungen am UKW-Fairness-Pace werden auf der Zentrale in ukw_fairness.jsonl protokolliert.

## 0.43.28 – 13.12.2026

- Löscht ein Client sein eigenes Bild, wird die Löschung über Delta an CSL und anschließend an andere Clients übertragen.
- CSL prüft bei Client-Löschungen, ob das Bild dem sendenden Stationsgrundruf gehört.

## 0.43.27 – 13.12.2026

- Gelöschte Bilder werden jetzt auch über den UKW-Delta-Sync auf den Clients entfernt.
- Bereits gespeicherte Löschmeldungen werden beim ersten Delta-Lauf nach dem Update mit übertragen.

## 0.43.26 – 13.12.2026

- BBS-Sync überträgt Änderungen am Nachrichtenbestand nach dem ersten Vollabgleich als kompaktes Delta.
- Neue Clients und Server erkennen die Delta-Fähigkeit per HELLO. Alte GNOS-Clients und -Server bleiben beim bisherigen Vollmanifest.
- Bei verlorener oder nicht passender Baseline fordert GNOS automatisch wieder den Vollbestand an.
- Abgebrochene Syncs ohne FIN werden als fehlgeschlagen gemeldet.

## 0.43.25 – 13.12.2026

- Clients melden ihre UKW-Fähigkeit nur an DL4QB/DB0SEP; die Sperre für Regelbefehle bei diesen Mailforwardern bleibt erhalten.

## 0.43.24 – 13.12.2026

- Mehrere UKW-Stationen teilen sich den Kanal fairer; Unterstuetzte GNOS-Clients bekommen bei Bedarf signierte, temporaere Sendepausen.
- Alte AX.25-Stationen bleiben ohne neue Antwortpflicht nutzbar; die Regelung ist auf CSL standardmaessig ausgeschaltet.
- Media-Sync sendet geaenderte Miniaturbilder erneut und loest bei unveraenderten Uploads keinen Sync aus.

## 0.43.23 – 13.12.2026

- Neue Mail, Rundruf und eingehende Funk-Chatnachrichten haben unterscheidbare, etwas deutlichere Hinweistöne.

## 0.43.22 – 13.12.2026

- Empfangene und gesendete AX.25-Funkframes werden mit HAMNET-Teilnehmern geteilt, auch wenn GNOS als HAMNET-Client verbunden ist.

## 0.43.21 – 13.12.2026

- Nachrichten an die eigene Station kommen im eigenen Posteingang an. Auch bereits wartende eigene Nachrichten werden dort abgelegt.

## 0.43.20 – 13.12.2026

- Im linken Menü erscheint unter Update eines von zehn transparenten Weihnachtsmotiven. Das Motiv wechselt alle 30 Minuten.

## 0.43.19 – 13.12.2026

- 14 Fehler aus dem vollständigen Code-Review wurden behoben und erneut geprüft.
- Laufende Aussendungen werden bei Neustarts und Gerätetests besser geschützt; das manuelle Windows-Upgrade beendet keine Prozesse mehr gewaltsam.
- GNOS lässt sich auch bei einer hängenden PingPong-Verbindung beenden und wartet beim Mailversand auf das gespeicherte Ergebnis.
- Einstellungen werden zuverlässig geprüft und gespeichert; der große gelbe Speichern-Button liegt mittig.
- Chatreiter und Mailansichten bleiben auch bei verzögerten Antworten auf dem gewählten Inhalt.
- Passwortfehler und die Abmeldung nach Inaktivität werden korrekt behandelt; nach einem Web-Portwechsel wird die neue Adresse angeboten.
- Der UKW-Bilderabgleich überträgt bereits bestätigte Bilder nicht erneut. AX.25-T2 bleibt einheitlich bei 1,5 Sekunden.

## 0.43.18 – 12.12.2026

- AX.25-T2 ist auf CSL und Clients einheitlich auf 1500 ms eingestellt.
- Neue Stationskonfigurationen übernehmen ebenfalls 1500 ms.

## 0.43.17 – 12.12.2026

- Alle Einstellungen lassen sich über einen deutlich sichtbaren Speichern-Button prüfen und gemeinsam übernehmen.
- Rufzeichen und SSID werden zusammen geprüft und gespeichert; nötige Neustarts werden angezeigt.
- HAMNET kann nur mit Aktivierungsschlüssel eingeschaltet werden; Erreichbarkeit wird vorab geprüft und verständlich erklärt.
