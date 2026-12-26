# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

- Interne VM-Sicherung erstellt taeglich sieben rollierende Staende mit konsistenten SQLite-Abzuegen und geschuetzter Betriebskonfiguration.

- Interne Umzugswerkzeuge übertragen Installation und Nutzdaten mit SQLite-Online-Sicherungen, Inhaltsprüfung und wiederholbarem Nachsync. Startsperren schützen die vorbereitete Zielinstanz.

## 0.47.81 – 26.12.2026

- MeshCom-Einlieferungen (m:, mi:, gm:): max. 3 je Grundrufzeichen in 15 min (mail_submit_max/-window); danach Hinweis; HAMNET/UKW frei.
- gm:-Handover/-Empfang auf pickup_max_lines = 6 Zeilen begrenzt; zu lange gm:-Koepfe abgewiesen; Setup/Beispiele: mail_submit_*, pickup_nomail_max = 3.
- READMEs (gnos-ng, GitHub DE/EN, gnos-mobile) und Setup-Handbuecher: MeshCom only stark eingeschraenkt, volle Funktionen nur mit UKW/HAMNET.

## 0.47.80 – 26.12.2026

- Ohne `mailforwarder` sendet eine normale Station (ohne `hub_mode`) nicht mehr per MeshCom; die Post bleibt in der Warteschlange, Forwarder ist Pflicht.
- Hinweis beim Schreiben im Postfach ergaenzt; die Mailserver-Zentrale (`[meshcom] hub_mode = yes`) sendet weiterhin direkt per MeshCom.
- Tests: leerer Forwarder ohne hub_mode bleibt lokal, Server-Fixtures in Tests auf hub_mode umgestellt.

## 0.47.79 – 26.12.2026

- Neue administrative Sperrliste (nur Zentrale mit `hub_mode = yes`) fuer Grundrufzeichen inkl. aller SSIDs, versteckt in `[block] calls` der gnos.ini.
- Abweisung an allen Mail-Schnittstellen (MeshCom, HAMNET-Server, Mailbox/BBS, SMTP ein/aus, BBS-Abgleich); Hinweis mit dl4qb@darc.de.
- Web (nur hub_mode): Karte „Gesperrte Rufzeichen“ unter Funk-Ports & Modem mit Liste, Sperren/Freigeben und `/api/blocklist`.
- MeshCom `m?` und `m?g` teilen je Grundrufzeichen 3 Abfragen, dann 15 min Sperre mit Kontakt-Hinweis; Zusendung an gesperrte Ziele/Absender wird uebergangen.
- Handbuecher DE/EN zu HAMNET-Schluessel optional und Sperre nachgezogen; Linux-Setup-Bild S_35 neu, Diagramme N_01/N_02/N_05 aktualisiert.

## 0.47.78 – 26.12.2026

- 1:1-Chat-Relay (FlexNet-nahe Knotenkette) ist jetzt Standard (`[mesh_route] chat_relay = yes`; Update setzt alte `no`-Werte auf `yes`): bekannte Mesh-Routen werden bevorzugt hop-by-hop über die Zwischenknoten aufgebaut, alte Stationen/Fehler fallen automatisch auf den Via-Digipeater-Pfad zurück.
- Desktop-Chat startet bei fehlender Route automatisch eine DSR-Suche (wie gnos-mobile) und baut dann das Relay auf; manueller Digipeater-Weg hat Vorrang.
- HAMNET: neue Server-Option `[port:hamnet] require_key` (Standard `no`): offen für jedes gültige Rufzeichen ohne Schlüssel; mitgelieferte gültige Schlüssel werden weiter akzeptiert und gemeldet, `require_key = yes` schaltet die alte Allow-/Key-Pflicht wieder ein. HAMNET-Clients verbinden auch ohne `secret`.
- Web/Setup: HAMNET-Hinweis „Schlüssel optional“, Verteiler im Adressbuch (Postfach) nachträglich bearbeitbar (Name und Rufzeichenliste direkt änderbar), Beispiele angepasst; Tests Relay-Kaskade 4/6 Knoten und HAMNET offen/strikt.

## 0.47.77 – 26.12.2026

- 1:1-Chat über Knotenketten (FlexNet-nah): neue Option `[mesh_route] chat_relay` (Standard `no`; V1 nur Text): Ziel bestätigt den Aufbau, jeder Abschnitt ist eine eigene AX.25-Verbindung (Hop-to-Hop-ARQ), Zwischenknoten bleiben unsichtbar (2 Slots), Linkverlust baut die Kette ab, neuer Aufruf sucht eine neue Route; Fallback auf `via` bei Fehler oder alten Zielen.
- Relay-Dienst unter Basisruf-15 mit `GNOS/1 RELAY OPEN/OK/FAIL/DATA/CLOSE`; `rmesh_relay_routes` ohne `MAX_DIGIS`-Deckel bis `max_hops` (Clients nicht als Transit), `rmesh_relay_next_port` mit Port-/Medienwahl je Abschnitt.
- Web: Relay-Auswahl im Verbindungsdialog und in der Einstellungskarte „Mesh-Routing (HAMNET-Ports)“; `/api/radio/connect` reicht `relay` weiter; `chat_relay = no` in `setup.sh`, Windows-Setup und Beispiel-INIs.
- Tests `tests/test_relay.py`, `tests/test_rmesh_relay.py`, `tests/test_relay_integration.py` (Kette UKW/HAMNET, Abbruch/Neustart, Via-Fallback).

## 0.47.76 – 26.12.2026

- Mesh-Routing: optionale Porttrennung für eine Kaskade (`[mesh_route] hamnet_port_split`, Standard `no`): jeder HAMNET-Port eines Knotens wird getrennt als Medium `HAMNET:<PORT>` geroutet (Nachbarn, Routen, Linkfehler, Digipeat/Via-Rückweg, Anzeige); im Normalbetrieb mit einem HAMNET-Port (Stern) nicht nötig, Standard bleibt abwärtskompatibel.
- Web-Einstellungen: neue Karte „Mesh-Routing (HAMNET-Ports)“ mit Hinweis „nur für Kaskade, im Stern aus lassen“ und Neustarthinweis; `hamnet_port_split = no` samt Kommentar in `setup.sh`, Windows-Setup und Beispiel-INIs.
- Abgleich nach Review: RERR (`E1`) trägt kein Medium und sperrt/drosselt die Kante mediumübergreifend, lokale Linkausfälle bleiben portgenau; `_other_medium_alive` vergleicht nur die Medium-Familie (UKW vs. HAMNET); Tests `tests/test_rmesh_port_split.py`.

## 0.47.75 – 26.12.2026

- Via-Pfad und Digipeat bis 3 Digipeater (`MAX_DIGIS = 3`; Chat-Routing bis 4 Hops, Meldung „At most 3 digipeaters“).
- Broadcast-Brücke für `[meshcom] hub_mode = yes`-Knoten (zusätzlich `hamnet-server`) über alle AX.25-Ports (UKW und HAMNET-Client/Server, auch Kaskaden): eigenes Rufzeichen mit H-Bit an den Pfad bis 3, kein Weiterreichen bei eigenem Rufzeichen im Pfad oder vollem Pfad, keine Doppelanzeige/-aussendung; Via-Rückweg zu HAMNET-Clients (`_path_out_port` nutzt den HAMNET-Client-Kanal/MHeard).
- HAMNET-Client-Kanal gilt als bidirektional (auch minimale Handy-Clients ohne HELLO-Items) → 2-Hop-Routen zu ihnen; Schnell-HELLO bei neuen Nachbarn auf allen HELLO-Ports; `mail_search` Standard wieder `known` (`all` bleibt Option, Migration entfernt, Sturmschutz max. 4 parallele Suchen), MeshCom-Suche unverändert.
- Via-Verbindungen: manuelles Trennen (`hard_disconnect`) sendet den DISC mit Via-Pfad; MHeard-Einträge nur über Digipeater (`via`) gelten nicht als direkt erreichbar (Mail nutzt die Mesh-Route statt Direktanruf).

## 0.47.69 – 26.12.2026

- Mesh-Routing-Sturmschutz: RERR-Wiederholungen je Kante mit exponentiellem Backoff (10 s bis max. 600 s; Reset bei HELLO/offener Verbindung), globale Limits für eigene (6/min) und weitergeleitete (10/min) RERR; veraltete Nachbarn (über 1 h) werden beim Laden der mesh.db verworfen.

## 0.47.68 – 26.12.2026

- Mesh-Routing meldet einen abgelaufenen Nachbarn auf einem Medium nicht mehr als Linkausfall (RERR) und sperrt keine Routen, wenn derselbe Link über ein anderes Medium aktiv ist; dadurch endet die Dauer-RERR-Schleife (z. B. alter UKW-Eintrag bei lebendem HAMNET-Client, `dauerhaft alle 10 s`).

## 0.47.67 – 26.12.2026

- HAMNET-Server lässt AX.25-Digipeat-Rahmen eines angemeldeten Knotens mit fremder Quelle durch, wenn der Knoten selbst mit H-Bit im Digipeater-Pfad steht (z. B. Rückantwort eines UKW-Clients über einen HAMNET-Knoten); fremde Quelle ohne diesen Pfad bleibt verworfen.

## 0.47.66 – 25.12.2026

- MeshCom-DM-Fenster zeigt nur noch die Unterhaltung mit dem gewählten Ziel; Umschalten (Schaltflächen, `:dm`, `@call`) stellt den Verlauf auf den Partner um, DMs anderer Absender erscheinen nur als Ereignishinweis.
- System- und Mailtexte landen nicht mehr im DM-Verlauf: alte BBS-Befehle mit `Ø`/`ø` statt `0` (z. B. `dbØsep add`) erhalten den Hinweis, Internet-Mail im Format `adresse@domain:betreff:text` ohne `mi:` geht einmalig an das Gateway; bestehende DM-Verläufe werden beim Laden bereinigt.
- Internet-Mail-Seite: neue Karte „Freigeschaltete Rufzeichen“ mit allen manuell freigeschalteten oder erlaubten Einträgen aus `mailgw_users.ini` (Status, Tageslimit, erlaubte Absender).
- Internet-Mail-Seite: eigenes Feld für Absenderadresse (Erlauben/Sperren); Sysop nutzt `mi allow|deny [<Rufzeichen>] <Adresse>` und `mi list [<Rufzeichen>]`.

## 0.47.65 – 25.12.2026

- Eingehende abgewiesene oder unzustellbare Internet-Mails erscheinen jetzt im Mail-Monitor (`mail_monitor.jsonl` bzw. Mail-Monitor-Seite) als Warnzeile `Mail IMAP: rejected message …`; Log, allgemeiner Monitor und Gmail-Ordner `gnos-unzustellbar` bleiben wie bisher.
- Internet-Mail-Seite (Sysop): neue Karte „Abgewiesene Eingänge“ mit den letzten 10 abgewiesenen Mails (Zeit, Absender, Zielrufzeichen, Grund). Der Grund wird dauerhaft in `mailgw.db` gespeichert (`inbound.reason`, Migration fuer bestehende Datenbanken).

## 0.47.64 – 25.12.2026

- MeshCom-Ausgang an offene Domains: Standard-Tageslimit fuer nicht freigeschaltete Rufzeichen von 3 auf 4 erhoeht (`meshcom_open_daily_limit = 4`).
- Bei erreichtem Limit nennt die Antwort an den MeshCom-Absender jetzt den Freischaltungsweg (`request access: DM mi:antrag`), wie bei fehlender Freischaltung.

## 0.47.63 – 25.12.2026

- Mail-Gateway: Unaufgeforderte eingehende Internet-Mails (nicht Antwort, nicht bekannter Briefpartner, nicht freigegebener Absender) sind auf `inbound_unsolicited_daily` je Zielrufzeichen und Tag begrenzt (Standard 2), zusaetzlich `inbound_unsolicited_domain_daily` je Absenderdomain (Standard 2); weitere werden abgewiesen (`gnos-unzustellbar`, Log/Monitor, kein Abholhinweis). Vertrauenswuerdige Absender (bekannt, freigegeben, Antwort mit DMARC-Pass) bleiben unbegrenzt.
- `allowed_senders` aus `mailgw_users.ini` (`mi allow`/`mi deny`) wirkt jetzt in jedem `inbound_mode`, auch bei `reply_only`.
- DMARC-Schutz: `inbound_dmarc = true` (Standard) wertet den Gmail-`Authentication-Results`-Kopf aus; ausdrueckliches `dmarc=fail` wird abgewiesen (Spoofing), fehlender DMARC-Eintrag bleibt wie bisher zugelassen.
- MeshCom-Ausgang an offene Domains (`open_domains`) ist fuer nicht freigeschaltete Rufzeichen auf `meshcom_open_daily_limit` je Tag begrenzt (Standard 3); HAMNET/UKW/Mailbox (`origin=bbs`) und freigeschaltete Rufzeichen bleiben beim allgemeinen Limit.

## 0.47.62 – 25.12.2026

- MeshCom DM (Web): Im DM-Fenster gibt es wieder ein sichtbares Rufzeichen-Feld fuer ein beliebiges Ziel (vorbefuellt mit dem aktuellen Ziel). Nachricht absenden sendet an das eingetragene Rufzeichen und wechselt das Ziel; Enter mit leerem Text setzt nur das Ziel. Die Schaltflaechen „Zuletzt“ bleiben.
- MeshCom DM: Ein gespeichertes Ziel, das in keinem echten DM-Eintrag vorkommt (z. B. aus frueherem Mail-Verkehr), wird beim Laden verworfen und die Verlaufsdatei bereinigt; echte DM-Ziele bleiben erhalten.

## 0.47.61 – 25.12.2026

- Mail-Anhang: Neue Anhaenge im Postfach und bei Internet-Mail sind auf maximal 20 kB (20.000 Bytes) begrenzt; der Hinweis in der Weboberflaeche, die Browser-Pruefung und die serverseitige Pruefung (`mail_attachment.py`) nennen 20 kB. Eingehende Anhaenge frueherer Staende bis 50 kB bleiben lesbar; das Transportlimit bleibt unveraendert.

## 0.47.60 – 25.12.2026

- Bild-Sync (IMGSYNC): Der Server meldet im Push-ACK Eintraege ausserhalb seiner Aufbewahrungsfrist (Standard 7 Tage) als `expired=...` und weist sie im Log aus; angenommene Eintraege bleiben unveraendert.
- Bild-Sync-Client: Vom Server als abgelaufen gemeldete Bilder und Tombstones werden lokal entfernt, nicht mehr bei jedem Abgleich erneut gepusht und kein Bildrumpf mehr dafuer gesendet; danach greift der schnelle CHECK/NOOP-Abgleich wieder. Alte Clients ignorieren den Zusatz und bleiben kompatibel.

## 0.47.59 – 25.12.2026

- MeshCom/APRS-IS: Textmeldungen mit vorangestelltem `APRS-FI:` (auch mehrfach, z. B. `APRS-FI:APRS-FI:m?`) werden vor der Auswertung bereinigt; `m?`, `m:...`, `mi:...`, `hf:...` und alte BBS-Befehle wirken damit wieder wie ohne Praefix. Der bisherige Weg ohne Praefix bleibt unveraendert.
- MeshCom-DM-Fenster: Mail- und Systemverkehr (auch ueber APRS-FI) erscheint nicht mehr als Direct Message in Verlauf und Partnerliste; alte solche Eintraege in `mesh_dm_history.json` werden beim Laden entfernt.
- MeshCom-DM-Schaltflaechen: Die Partnerliste zeigt nur echte DM-Kontakte, neueste zuerst; reine Zielwahl (`:dm`, Klick) sortiert nicht mehr um, die Schaltflaechen bleiben an ihrem Platz.

## 0.47.58 – 24.12.2026

- Rundruf: Die Option Prio bleibt 8 Stunden gueltig und verschwindet danach selbsttaetig (Anzeige, lokale Liste, Speicherung und Mailbox-Abgleich); normale Rundrufe bleiben unveraendert.

## 0.47.57 – 24.12.2026

- Media/Sprachnachrichten: nur noch FreeDV/Codec2 3200 bps (1600/2400 entfallen); waehrend der Aufnahme zeigen Restzeit, freie Bytes und Fortschrittsbalken den verbleibenden Platz, am Limit (aus `[images] max_body_bytes`) stoppt die Aufnahme selbsttaetig; Modusauswahl entfaellt.

## 0.47.56 – 24.12.2026

- Weboberflaeche: Der Knopf „gnos beenden“ ist auf allen Stationen sichtbar, auch wenn gnos als systemd-Dienst laeuft; als Dienst meldet der Klick den Hinweis, statt den Knopf zu verstecken.

## 0.47.55 – 23.12.2026

- Funkgeräte-Hintergrundprüfung: Hält das eigene Modem (Direwolf/Mercury) den CAT-Port gleichzeitig als seriellen PTT-Port offen, wird dieser Port nicht mehr als CAT geprüft; die wiederholten `cannot open COMx`-Meldungen entfallen. Bestehende Profile und Konfigurationen bleiben unverändert.
- Windows-Fehler 5 (Zugriff verweigert) beim Öffnen eines COM-Ports gilt als „Port belegt“ statt als fehlende CAT-Antwort; die Probe bricht dann sofort ab, statt alle Baudraten und Protokolle zu wiederholen.

## 0.47.54 – 23.12.2026

- 1:1-Funk-Chat: Die Gegenstelle zeigt beim Tippen "✎ schreibt…" (Web, Terminal, UKW/HAMNET); hoechstens alle 10 s ein kurzes Signal, nur mit typing-Cap.
- Postfach: Mails lassen sich im Web und im Terminal-Postfach weiterleiten (Fwd:-Betreff, Kopfzeilen mit Originaltext, Anhang im Web).

## 0.47.53 – 23.12.2026

- Postfach: Mails lassen sich im Web und im Terminal-Postfach weiterleiten (Fwd:-Betreff, Kopfzeilen mit Originaltext, Anhang im Web).


## 0.47.51 – 22.12.2026

- Ports: `port <name> off` (auch ueber die Weboberflaeche) bleibt nach einem Neustart erhalten und wird erst durch manuelles Einschalten wieder aktiv.
- Konfigurierte, aber inaktive Ports bleiben in der Weboberflaeche sichtbar und lassen sich dort wieder einschalten.

## 0.47.50 – 22.12.2026

- HAMNET: KISS-Spiegelung von UKW-/KW-Frames an HAMNET-Clients entfernt; UKW-Stationen erscheinen dort nicht mehr faelschlich als HAMNET. Rundruf-Bruecke und Mesh-HELLO bleiben unveraendert.

## 0.47.49 – 22.12.2026

- Mailweg: Der direkte Zielanruf nach gescheitertem Mailforwarder umgeht die 2-Hop-Sperre nur noch bei frisch gehoertem/verbundenem Ziel; sonst bleibt die Mesh-Route ueber den Nachbarn. Regression aus 0.47.48 behoben.

## 0.47.48 – 22.12.2026

- Mailweg nach Forwarder-Fehlschlag: Alternativrouten duerfen den gescheiterten Forwarder nicht als ersten Hop nutzen; direkter Zielanruf (z. B. Handy `DF4QB-7`) wird auch bei bestehender 2-Hop-Route versucht, wenn das Ziel frisch gehoert/verbunden ist.

## 0.47.47 – 22.12.2026

- Mailweg: Eine gesperrte Forwarder-Funkrunde (`radio_state`) wird auch dann als Fehlschlag erkannt, wenn der HAMNET-Port den Forwarder wegen gleichen Grundrufzeichens wie der Server fuer erreichbar haelt; erst danach Alternative (direkt/Mesh). 0.47.46-Fehler behoben.

## 0.47.46 – 22.12.2026

- Mailweg: Der eingetragene Mailforwarder wird immer zuerst genommen; erst wenn seine Funkrunde gescheitert/gesperrt ist, greifen Alternative (direktes Ziel bzw. Mesh-Route). 1:1-Chat-Auto-Via bleibt unveraendert.
- Mesh-Routing: Endstationen/Clients (HELLO-Flag `c`, z. B. gnos-mobile) sind nie Mail-Transit oder alternativer Forwarder; alte Transit-Routen ueber sie werden entfernt, die direkte Route zum Client bleibt.
- Direkte Auslieferung an ein Endgeraet (z. B. Handy) nur fuer dessen eigenes Rufzeichen; die App weist fremde Empfaenger weiterhin ab und nimmt auch ohne erreichbaren Forwarder Post fuer sich an.

## 0.47.45 – 21.12.2026

- 1:1-Chat/HAMNET: Ziele, deren Basisruf ueber HAMNET angemeldet ist, werden immer direkt ohne Digipeater-/Mesh-Weg gerufen (auch wenn ein Weg angegeben oder eine Mesh-Route vorhanden ist). Ein direkter Kandidat unterdrueckt via-Routen auch beim Basis-Treffer ueber eine andere SSID; Cross-Medium-Wege ueber ein Gateway bleiben erhalten.

## 0.47.44 – 21.12.2026

- Mesh-Routing/HAMNET: Angemeldete HAMNET-Server-Clients gelten als direkter, bidirektionaler Mesh-Nachbar (auch bei minimalem HELLO ohne Nachbarliste wie gnos-mobile) und werden waehrend der TCP-Anmeldung frisch gehalten; der Server nimmt sie mit `+` ins HELLO auf, andere Stationen lernen die Route.
- UKW/HAMNET-Spiegel: Rahmen an aktuell auf HAMNET angemeldete Clients werden nicht mehr roh gespiegelt; ein HAMNET-Client kann einen UKW-Direktruf so nicht mehr als direkten HAMNET-Anruf annehmen und ohne Rueckweg beantworten.

## 0.47.43 – 21.12.2026

- BBS-Weboberflaeche: Rubriken werden ueber einen kompakten Knopf („Rubrik: …“) mit Suchdialog gewaehlt statt ueber eine dauerhafte Kachelwand; Nachrichtenliste und Lesefenster behalten ihren Platz.
- Suchdialog mit alphabetischer Rubrikliste, Zaehlern, Filter, „Leere ausblenden“ und Tastaturbedienung (Enter/Pfeil unten); Sortierung fuer Waehler, Sync-Auswahl und Schreib-Dropdown einheitlich (Gross-/Kleinschreibung und Umlaute beachtet).

## 0.47.42 – 21.12.2026

- BBS-Abgleich: Bei bestehenden Stationen wird die alte voreingestellte Abo-Zeile `Technik` in `bbs_sync.ini` beim Update einmalig geleert; eigene Listen und die Weboberflaechen-Form `[rubrics]` bleiben unveraendert. Lokale Nachrichten bleiben erhalten.

## 0.47.41 – 21.12.2026

- 1:1-Chat: Der Basisruf (SSID 0) wird zusaetzlich als Chat-Adresse angenommen; `c CALL` ohne SSID ruft den Basisruf, auch im Web. Die eigene SSID bleibt fuer Baken, Quelladresse und direkte Anrufe erhalten.
- Mesh-Routing: 1:1-Verbindungen setzen den Digipeater-Weg automatisch aus der Route (auch medienuebergreifend und im gleichen Medium), hoechstens 2 Digipeater. Bei Timeout wird die naechste Route versucht und der Hinweis angezeigt.
- Neubau der Wegewahl am Gateway nutzt direkte Mesh-Nachbarn zur Portwahl (zuverlaessiger als MHeard, besonders zwischen UKW und HAMNET).
- Service-Rufzeichen (Mailbox, Convers-Raum) duerfen nicht auf der eigenen Basis (SSID 0) liegen; Warnung/Abweisung. Schalter `ax25.chat_base_alias` und `mesh_route.chat_routing` Standard an, nur in der gnos.ini aenderbar.

## 0.47.40 – 21.12.2026

- BBS-Forward: White-Pages-Aktualisierungen, die als privates Proposal mit Empfaengerfeld `WP` eingehen (z. B. von DB0RES), werden als White Pages uebernommen statt als unzustellbare Postfach-Mail an `WP` zu scheitern.
- BBS-Forward: private Proposal-Nachrichten mit ungueltigem Empfaenger werden verworfen und protokolliert, bevor sie in die Mail-Warteschlange gelangen.

## 0.47.39 – 20.12.2026

- BBS-Rubriken werden überall alphabetisch (A–Z, ohne Groß-/Kleinschreibung) sortiert (`BoxStore.bulletins()` + Frontend).
- Neue, übersichtliche Rubrik-Ansicht auf `#bbs`: festes Aktions-/Reiterband oben, darunter alphabetisches Kachel-Raster mit Zählern, Live-Filter (ab 8 Rubriken) und „Alle anzeigen / Kompakt“ (ab 15 Rubriken).
- Leere Rubriken optisch dezent abgesetzt; auf `/compact` pixelgenau 3 Zeilen ohne angeschnittene Kacheln.

## 0.47.38 – 20.12.2026

- BBS-Sync überträgt beim Erstsync einer abonnierten Rubrik höchstens die letzten 10 Nachrichten (schont UKW-Bandbreite).
- Reguläre Folge-Syncs (`<= 5 Tage` Abstand) holen weiterhin den gesamten Zuwachs ohne Nachladen übersprungener Altnachrichten.
- Liegt der letzte erfolgreiche Sync einer Rubrik länger als 5 Tage zurück, werden wieder höchstens die letzten 10 Nachrichten geholt und der `floor` angehoben.
- `NOOP`-Syncs erneuern `synced_at`, damit die 5-Tage-Frist bei ruhigen Rubriken nicht fälschlich abläuft.

## 0.47.37 – 20.12.2026

- MeshCom-Präsenzlisten lassen für rein lesende öffentliche Knotenlisten wieder explizite HTTP-Rückfälle zu (behebt Abruf von `192.68.17.26`); HTTPS bleibt mit Zertifikatsprüfung und Redirect-Schutz erhalten.
- Vorgaben in `config.py`, `meshpresence.py`, `setup.sh`, `windows/setup-common.ps1` und `examples/*.ini` wieder auf `https | http`.
- Updater-Migration (`migrate.py`) ergänzt den HTTP-Rückfall idempotent für Stationen mit der 0.47.34–0.47.36-Standardvorgabe.
