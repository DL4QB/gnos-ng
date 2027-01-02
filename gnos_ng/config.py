"""Konfiguration fuer gnos-ng.

Die Parameter sind an die historische AUTOEXEC.NET angelehnt, aber auf die
Mercury-Welt reduziert.  INI-Datei, damit sie ohne Zusatzpakete lesbar und
mit einem Editor aenderbar bleibt.
"""

from __future__ import annotations

import configparser
import os
import copy
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

from .ax25 import SMTP_SSID
from .ports import PortConfig

# Fruehere Schalter; in alten gnos.ini-Dateien ohne Wirkung.
OBSOLETE_KEYS = (("station", "smtp_ssid", ("", "7")),
                 ("station", "radio_single_call", ("", "no", "off", "false", "0")))

DEFAULTS: dict[str, dict[str, str]] = {
    "station": {
        "callsign": "DL1ABC",
        "ssid": "0",
        # Chatverbindung (Funk) nach so vielen Sekunden ohne Nutzdaten in
        # beide Richtungen trennen; 0 = nie.  Standard 60 min.
        "chat_timeout": "3600",
        "hostname": "gnos",
        "sysopname": "Operator",
        "motd": "Welcome to gnos-ng",
    },
    "ports": {
        # Kommagetrennte Liste aktiver Funk-Ports; leer = Kompatibilitaet:
        # genau ein Port "hf" aus [mercury]/[ax25] wie bisher.
        "active": "",
        # Port fuer Verbindungen ohne Port-Angabe (leer = erster Port).
        "default": "hf",
    },
    "routes": {
        # Statische Wegewahl: CALL = portname.  Ein Schluessel ohne SSID
        # passt auf alle SSIDs, ein Schluessel mit SSID genau.
        # Beispiel: DB0XYZ = vhf
    },
    "ukw": {
        # Fairer Zugriff bei gleichzeitigen UKW-Datenverbindungen. Nur auf
        # einer berechtigten Zentrale (CSL) wirksam; Clients behalten no und
        # werden von der Zentrale ueber CAP/SET geregelt.
        "dynamic": "no",
    },
    "mercury": {
        "host": "127.0.0.1",
        "port": "8100",
        "reconnect_delay": "5",
        "transport": "kiss-tcp",  # kiss-tcp | vara-arq
        "vara_bandwidth": "2300",  # 500 | 2300 | 2750
        "broadcast_port": "8100",
        "coalesce_ms": "200",
        "shutdown_process": "no",
        "shutdown_match": "",
        "autostart": "no",
        "command": "",
    },
    "beacon": {
        "enabled": "no",
        # regulaere Bake alle 15 min (die erste gleich nach dem Start)
        "interval": "900",
        "text": "",
        # Alle 6 Stunden (0, 6, 12, 18 Uhr) einen Rundruf mit der Ortszeit
        # senden (yes/no; die CSL schaltet das spaeter ein).  Nur ueber
        # Funk/HAMNET, nie Mercury/Kurzwelle; Text: "Es ist HH:00 Uhr Ortszeit."
        "time_broadcast": "no",
        # Alle 4 Stunden (0/4/8/12/16/20 Uhr, 2 min nach der Zeitansage) einen
        # lustigen Spruch ueber gnos-ng als Rundruf senden (yes/no).
        "fun_broadcast": "no",
    },
    "ax25": {
        "paclen": "200",
        "maxframe": "4",
        "retry": "8",
        "t1_ms": "4000",
        "t3_ms": "180000",
        "maxheard": "20",
        # Stationen, die so viele Tage nicht gehoert wurden, aus MHeard
        # entfernen (0 = nie); sie erscheinen erst wieder beim naechsten Hoeren.
        "mheard_keep_days": "7",
        "beacon_interval": "0",
        "beacon_text": "",
        "accept_incoming": "yes",
        # 1:1-Verbindungen ueber diese Station weiterreichen
        # (``c CALL via MYCALL``, ``:digipeat on|off``).  Seit 0.47.29
        # standardmaessig an; gehoerte Rundrufe werden nicht wiederholt.
        "digipeat": "yes",
        # Mehrere gleichzeitige AX.25-Verbindungen je Port (1-8).  Mercury
        # kann nur eine Sitzung und ignoriert den Wert.
        "max_links": "3",
        # Basisrufzeichen (SSID 0) zusaetzlich als 1:1-Chat-Adresse annehmen,
        # auch wenn die Station eine eigene SSID nutzt.  Standard an; nur in
        # der gnos.ini abschaltbar (Setup fragt den Wert nicht ab).
        "chat_base_alias": "yes",
    },
    "ip": {
        "address": "44.130.17.151",
        "netmask": "255.255.255.0",
        "ttl": "16",
    },
    "convers": {
        "require_consent": "yes",
        "invite_timeout": "120",
        "auto_accept": "no",
        "telnet_can_invite": "yes",
        # Cross-Convers: ab so vielen Bytes Rueckstau auf dem Link eines
        # Teilnehmers werden weitergeleitete Zeilen fuer ihn verworfen
        # (0 = aus).  Danach einmal "*** text shortened: ... (slow link)".
        "max_backlog": "1024",
        # Convers-Raum unter eigenem Rufzeichen (nur Funk): wer ihn anruft,
        # ist sofort im Kanal.  Leer = Grundrufzeichen mit -11.
        "room_enabled": "no",
        "room_callsign": "",
        "room_channel": "#gnos",
        "room_max_sessions": "5",
        # Trennung nach so vielen Minuten ohne eigene Eingabe (0 = nie).
        "room_timeout_min": "60",
        # Verlauf (hoechstens KB), uebersteht Neustarts; Zeilen je /up-Seite;
        # Datei (leer = convers_room.log neben gnos.ini).
        "room_history_kb": "50",
        "room_page_lines": "15",
        "room_history": "",
        # Ping-Pong-Convers (conversd, z. B. im HAMNET): Server fuer den Raum.
        # Leer = aus.  Teilnehmer wechseln im Raum mit /join <Nummer> in
        # Kanaele dort (eigene Anmeldung mit ihrem Rufzeichen);
        # pingpong_backup = Backup-Knoten (Format host:port, leer = keiner);
        # pingpong_channel = Kanal, mit dem der Raumkanal verbunden ist
        # (leer = keine Dauerverbindung);
        # pingpong_topic = Thema beim Verbinden im Kanal setzen (leer = nicht setzen).
        "pingpong_host": "",
        "pingpong_port": "3600",
        "pingpong_backup": "",
        "pingpong_channel": "",
        "pingpong_topic": "",
    },
    "smtp": {
        "gateway": "",
        # Mailforwarder: ist er gesetzt, geht JEDE ausgehende Mail an diese
        # Station (Mailserver, z. B. DL4QB-2), die sie nach ihren Kriterien
        # (HF, MeshCom-Strom, Serverlisten, Abholhinweis) zustellt.  Leer =
        # selbst zustellen, gateway nur als Rueckfall.
        "mailforwarder": "",
        # HF-Rufzeichen des Mailforwarders, falls es vom Mesh-Rufzeichen
        # abweicht (z. B. DB0SEP-2 im Mesh, DL4QB-2 auf HF).  Leer = gleiches
        # Rufzeichen wie mailforwarder.
        "mailforwarder_hf": "",
        # Station mit dem Internet-Mail-Gateway (mi): ohne eigenes Gateway geht
        # Internet-Mail als gnos-Mail dorthin.  Leer = mi nur am Gateway selbst.
        "internet_gateway": "DL4QB-2",
        # MeshCom-Knoten, ueber den der Mailforwarder im Mesh erreichbar ist
        # (z. B. DB0SEP-12 mit Mesh-Gateway).  Gesetzt und eigenes MeshCom
        # aktiv: Rueckfallweg zum Mailforwarder, wenn HF nicht erreichbar ist
        # (HF hat Vorrang).
        "mailforwarder_node": "",
        "timer": "3600",
        "send_timeout": "90",
        "connect_timeout": "45",
        # Neuer Versuch nach einem gescheiterten Zustellversuch (HF-Timeout,
        # Abbruch, MeshCom ohne Bestaetigung): danach wird der Weg neu
        # gewaehlt (Serverliste, MHeard).
        "retry_interval": "300",
        "connect_jitter": "30",
        # Mails fuer fremde Rufzeichen annehmen und weiterleiten (Mailserver).
        "relay": "yes",
        # Kuerzere Anrufzeit, wenn es einen anderen Weg gibt (MeshCom/Relay).
        "fallback_timeout": "90",
        # Weitergeleitete Mail nach so vielen Stunden aufgeben (0 = nie).
        "relay_max_age": "72",
        "require_mheard": "yes",
        # So lange gilt eine Station als "auf Funk gehoert"; etwas laenger als
        # die Bake (900 s).
        "mheard_max_age": "960",
        # Postabfrage: erst wenn der Mailserver so lange nicht auf Funk zu
        # hoeren war (und auf die Funk-Abfrage nicht antwortet): MeshCom.
        "mesh_poll_after": "1800",
        "max_mail_size": "65536",
    },
    "telnet": {
        "enabled": "yes",
        "host": "127.0.0.1",
        "port": "2323",
        "default_channel": "#gnos",
        "motd": "gnos-ng Convers-Gateway",
        # Leer = Passwort ist das Rufzeichen (wie bisher); sonst gilt dieses
        # gemeinsame Passwort fuer alle Telnet-Benutzer.
        "password": "",
    },
    "web": {
        # Weboberflaeche im Browser (seit 0.39.0, nur Standardbibliothek).
        # Ohne password_hash gilt das Standard-Passwort "admin" (eigenes:
        # "web passwd" oder "python3 -m gnos_ng --web-passwd").
        "enabled": "no",
        "host": "0.0.0.0",
        "port": "8780",
        # PBKDF2-SHA256: pbkdf2_sha256$<iterationen>$<salt>$<hash>
        "password_hash": "",
        # Bei Neuinstallation beim ersten Web-Aufruf Passwortwechsel erzwingen (yes/no)
        "password_change_required": "no",
        "session_minutes": "120",
        # HTTPS mit selbstsigniertem Zertifikat (yes/no)
        "https": "yes",
        # Beide gesetzt = eigenes Zertifikat (Vorrang vor selbstsigniertem)
        "cert_file": "",
        "key_file": "",
        # Beim Start den Browser oeffnen (nur bei lokaler Adresse)
        "open_browser": "no",
        # Farbschema-Vorgabe: auto (folgt dem System), light, dark
        "theme": "auto",
        # S&F-Adminoberflaeche in der Weboberflaeche anzeigen (yes/no, Standard no)
        "bbs_admin": "no",
    },
    "update": {
        # check the internet (GitHub, HiDrive) for new gnos-ng versions and offer them in the web interface
        "enabled": "yes",
        # hours between checks (1-168)
        "check_hours": "6",
        # update source: auto = GitHub primary, HiDrive only as fallback (a root other than / = HiDrive only),
        # github = GitHub only, hidrive = HiDrive only
        "source": "auto",
        # GitHub repository (owner/name) with the signed release packages
        "github_repo": "DL4QB/gnos-ng",
        # HiDrive share id of the release folder (fallback source)
        "share": "2nyxm4gfpg",
        # folder inside the share (/ = normal releases)
        "root": "/",
        # older program folders kept after a successful update (1-5)
        "keep_versions": "2",
    },
    "ui": {
        # Oberflaeche: advanced = alle Fenster (HF, Broadcast, 4 Mesh-Chats,
        # Mail); meshcom = MeshCom-Client mit Mail: 2 Mesh-Chats + Mail-
        # Kontrollfenster, nur Mail-/Mesh-Befehle (seit 0.20.0).  Die
        # Funktionen im Hintergrund sind in beiden Faellen dieselben.
        "profile": "advanced",
        "monitor_height": "10",
        "monitor": "yes",
        "fake_traffic": "no",
        "fake_interval": "7",
        "fake_calls": "DL4QB,DG6DBN,DL4DI,DH4DAN,DB0RES",
        "color": "yes",
        "history_size": "200",
        # Fenster "Mail Monitor" (Zustellung, Abholung, Entscheidungen) in der
        # Vollansicht zeigen; no = die Meldungen stehen im Monitor.  Das
        # Profil meshcom zeigt das Fenster immer.
        "mail_monitor": "no",
        # Fenster "Mail Review": die letzten 20 Mails dieser Station mit Text,
        # Datum, Absender und Status (Aufsicht des Betreibers); nur mit yes
        # sichtbar (seit 0.21.0).
        "mail_review": "no",
        "chat_spacing": "yes",
        # Vor jedem Befehl die Arbeitsflaeche des aktiven Fensters leeren
        # (alle Profile).  Ausnahmen: copy/clear/quit/exit, "win N", ein
        # offener Mesh-Chat, laufender BBS-/Mail-Dialog und in der
        # Vollansicht ein offener HF-Chat.  no = nie leeren (seit 0.22.24).
        "clear_on_command": "yes",
        # Hinweistoene bei Chat-Verbindung und neuer Mail (``:notify on|off``).
        # notify_sound: auto = eine Soundkarte, die kein Funkgeraet ist
        # (ueber SSH oder ohne solche Karte: Terminal-Glocke); bell = nur
        # Terminal-Glocke; sonst ein Geraet (ALSA plughw:CARD=PCH,DEV=0,
        # PulseAudio/PipeWire-Sink oder unter Windows ein Teil des Namens).
        # notify_exclude: weitere Namensteile von Funk-Soundkarten, Komma.
        "notify": "yes",
        "notify_sound": "auto",
        "notify_exclude": "",
    },
    "bbs": {
        # Mailbox (BBS) mit eigenem Rufzeichen, nur ueber UKW/KW; MeshCom,
        # Convers und Telnet haben keinen Zugang.  Sysop: ':c bbs'.
        "enabled": "no",
        # leer = eigenes Grundrufzeichen mit -10
        "callsign": "",
        "max_sessions": "5",
        "timeout_min": "10",
        "user_create_bulletin": "yes",
        "max_bulletins": "50",
        "max_text_kb_vhf": "16",
        "max_text_kb_hf": "4",
        "max_attach_kb_vhf": "256",
        "max_attach_kb_hf": "32",
        "sevenplus_max_kb": "500",
        # Aufbewahrung in Tagen: aeltere Nachrichten werden geloescht
        # (Beispieltexte des Sysops bleiben); 0 = unbegrenzt
        "keep_days": "90",
        # relativ = neben der gnos.ini
        "data_dir": "bbs",
        # Telnet-Zugang auf Port 4719 (OpenBCM-kompatibel, Benutzer + Store & Forward; 0 = aus)
        "telnet_port": "0",
        # Lauschende Adresse fuer BBS-Telnet (0.0.0.0 = alle Netze inkl. HAMNET)
        "telnet_host": "0.0.0.0",
        # Hierarchische Adresse fuer R:-Zeilen beim Store & Forward (z. B. DL4QB.#NW.DEU.EU)
        "haddress": "",
        # Rufzeichen fuer BBS-Telnet / HAMNET-S&F (leer = callsign; CSL: DB0SEP, nie auf UKW)
        "telnet_callsign": "",
    },
    "bbs_sync": {
        # Virtuelles Fenster "Mailbox" fuer lokale Ablage und Rubrik-Sync
        "local_window": "yes",
        # Zielrufzeichen der Server-Mailbox (z. B. DL4QB-10); leer = kein Sync
        "target": "",
        # Taegliche Startzeit HH:MM (z. B. 23:00); 00:00 = alle 2 Stunden zu
        # einer zufaelligen Minute; leer = nur manuell (:mb now)
        "time": "",
        # Hoechstgroesse fuer lokale Uploads und Sync-Anhaenge in KB
        "max_attach_kb": "30",
        # Maximales Alter (Tage) beim Erstsync abonnierter Rubriken (0 = alle)
        "max_age_days": "14",
    },
    "files": {
        "receive_dir": "~/.local/share/gnos-ng/received",
        "max_size": "1048576",
        "chunk_size": "200",
        "auto_accept": "yes",
        "start_timeout": "120",
        "timeout": "900",
        "buffer_threshold": "800",
        "receive_timeout": "120",
    },
    "meshcom": {
        "enabled": "no",
        # Rufzeichen dieser Station im MeshCom-Netz (Kennung hf:<call>,
        # Absender der Antworten, Mailserver fuer andere gnos-Stationen);
        # leer = [station] callsign.  Beispiel: HF als DL4QB-2, im Mesh als
        # DB0SEP-2 (seit 0.21.0).  hf:<callsign> wird weiter angenommen.
        "mesh_call": "",
        # Uebergang von einer alten BBS: DMs, die mit einem dieser Woerter
        # beginnen (z. B. "db0sep l", "db0sep-12 r 1"), bekommen sofort
        # legacy_text und legacy_help als Antwort; leer = aus (seit 0.21.0).
        "legacy_bbs": "",
        "legacy_text": "",
        # leer = "Help: m? = read mail (w = more, del = delete) | "
        #        "m:CALL:subject:text = send mail" (ohne Chat seit 0.21.3)
        "legacy_help": "",
        "node_ip": "",
        "node_call": "",
        "port": "1799",
        "bind": "0.0.0.0",
        "accept_ips": "",
        "monitor_ips": "",
        "prefix": "hf:",
        "max_chats": "4",
        "timeout": "300",
        # MeshCom-Client ([ui] profile = meshcom): Kanal bleibt offen, bis er
        # mit :d getrennt wird (0); sonst Sekunden ohne Nachricht.
        "client_timeout": "0",
        # Beim Oeffnen eines Kanals Hinweis, wenn die Gegenstation laenger als
        # open_warn_age s nicht gehoert wurde (Strom/Serverlisten); 0 = aus.
        "open_warn_age": "3600",
        "tx_delay": "10",
        "ack_timeout": "120",
        "retries": "0",
        "max_bytes": "110",
        "reply_prefix": "yes",
        "test_prefix": "",
        "busy_text": "all chats busy, please try later",
        "open_text": "Hf channel open",
        "close_text": "Hf channel timeout",
        # DM ohne Kennung hf:<call> (z. B. aus der Handy-App): nachfragen, ob
        # der Chat angenommen wird (yes/no).  no = wie bisher nur kurz halten.
        "dm_ask": "yes",
        # So lange (s) DMs eines Absenders mit offener Frage halten; die Frage
        # selbst gilt so lange.
        "dm_ask_hold": "600",
        # Nach "no" denselben Absender so lange (s) nicht mehr fragen.
        "dm_ask_block": "1800",
        "convers": "yes",
        "mail_via_mesh": "yes",
        "mail_heard_window": "600",
        "mail_max_lines": "6",
        "mail_ack_wait": "900",
        "stream_keep": "1800",
        # Filter fuer Fenster 5 (Mesh Live): kommagetrennte Muster (* erlaubt),
        # die am Zeilenanfang oder per *...* geprueft werden.
        "stream_ignore": "test*, tst*, wetter*, wx*, *temp=*, *hum=*, *luftdruck*, meshcomwebdesk*",
        # Vorsatz fuer eigene Zeilen in Mesh Live (z. B. DL4QB-2), leer = keiner.
        "live_prefix": "",
        "stream_file": "",
        # MeshCom-Serverlisten (nodes.json, aeltere Server nodes.html): dritte
        # Quelle fuer Mail per MeshCom-DM an entfernte Stationen (nach
        # HF-MHeard und UDP-Strom).  Listen kommagetrennt, Alternativen einer
        # Liste mit "|" (die erste erreichbare gilt, z. B. https vor http);
        # eine Basisadresse wie https://host/ wird zu https://host/nodes.json
        # ergaenzt, ohne Schema wird erst https, dann http versucht.  Abgefragt
        # wird nur auf der Mailserver-Zentrale; Intervall 1800 s = 1-h-Fenster
        # (presence_max_age) minus Beacon-Intervall (30 min).  HTTPS nutzt
        # geprueftes TLS.
        # Mail per Mesh: erst genau die adressierte SSID, sonst beliebige
        # SSID desselben Rufzeichens (die SSID ist im Mesh egal).
        "mail_any_ssid": "yes",
        # Mail an MeshCom-Nutzer nach dem BBS-Prinzip: erst ein kurzer
        # Abholhinweis, die Mail geht erst nach "m?" des Empfaengers raus
        # (die MeshCom-Quittung kommt vom Knoten, nicht von der App).
        # Nach einem vom Knoten quittierten Hinweis bekommt dieselbe Station
        # fruehestens nach pickup_notice_interval s wieder einen Hinweis
        # (Standard 12 h).  Eine neue Mail loest sofort einen Hinweis aus;
        # nach pickup_hold h ohne Abholung oder wenn das Ziel nicht erreichbar
        # war: verwerfen, ohne Rueckmeldung an den Absender (7 Tage).
        "mail_pickup": "yes",
        "pickup_notice_interval": "43200",
        "pickup_hold": "168",
        # Abholhinweis zaehlt erst, wenn der Knoten des Empfaengers ihn
        # quittiert; ohne Quittung neuer Hinweis nach [smtp] retry_interval
        # (hoechstens pickup_notice_retries mal je Hinweis).
        "pickup_notice_retries": "1",
        # Abstand bis zum neuen Hinweis ohne Quittung (seit 0.22.2, vorher
        # [smtp] retry_interval = 5 min).  Stationen, die nur laut
        # Serverliste aktiv sind, bekommen keine Wiederholung.
        "pickup_notice_retry_delay": "1800",
        # Mail-Auftrag m:call:betreff:text mit gleichem Absender, Empfaenger,
        # Betreff und Text innerhalb mail_dup_window s nicht erneut ablegen
        # (spaete Kopien im Mesh); 0 = aus.
        "mail_dup_window": "7200",
        # Entfernte gnos-Station mit Mailforwarder per Mesh: beim Start und
        # dann alle pickup_poll_interval s selbst mit "m?g" nach Post fragen
        # (falls ein Abholhinweis verloren ging); 0 = aus.  Seit 0.22.5
        # 2 h (der Mailserver schickt ohnehin Abholhinweise); manuell: check.
        "pickup_poll_interval": "7200",
        # Mit Funk: die automatische MeshCom-Abfrage (m?g) hoechstens alle
        # pickup_mesh_interval s (nur wenn die Funkfrage unbeantwortet blieb).
        "pickup_mesh_interval": "21600",
        # Erste Abfrage nach dem Start erst nach pickup_poll_delay s plus
        # Zufall 0..pickup_poll_jitter s (seit 0.22.3).
        "pickup_poll_delay": "120",
        "pickup_poll_jitter": "90",
        # Abholung per m?g still seit pickup_restart s (Zeilen oder "w"
        # verloren): neu fragen, der Mailserver beginnt von vorn; 0 = aus.
        "pickup_restart": "300",
        # Abholung mit m? (App): pickup_lines Zeilen (je hoechstens max_bytes)
        # je Schritt, danach "w = weiter, stopp = Ende" (seit 0.38.2: 2, vorher 1).
        "pickup_lines": "2",
        # Hoechstens pickup_max_lines Zeilen je Mail bei m?, danach "mail too
        # long for MeshCom"; die Mail gilt dann als zugestellt.  0 = alle Zeilen.
        "pickup_max_lines": "6",
        # m? und m?g ohne Post: ab der pickup_nomail_max-ten
        # Anfrage (Standard 3) Sperrhinweis und pickup_nomail_lock s Sperre je
        # Grundrufzeichen (SSID egal).  Waehrend der Sperre keine Antwort.
        # pickup_nomail_max = 0 oder pickup_nomail_lock = 0 = Begrenzung aus.
        "pickup_nomail_max": "3",
        "pickup_nomail_lock": "900",
        # Einlieferungen ueber MeshCom (m:, mi:, gm:): hoechstens
        # mail_submit_max neue Mails je Grundrufzeichen (SSID egal) in
        # mail_submit_window s; danach Ablehnung mit Hinweis.  HAMNET/UKW
        # (SMTP, Mailbox) sind nicht begrenzt.  0 = Begrenzung aus.
        "mail_submit_max": "3",
        "mail_submit_window": "900",
        # Uebertragung gm: zwischen gnos-Stationen (m?g, Einlieferung an den
        # Mailforwarder): page_lines Zeilen je Block, dann "w"; beide Seiten
        # muessen denselben Wert haben.  Ohne "msg saved" binnen
        # forward_timeout s gilt die Einlieferung als gescheitert (neuer
        # Versuch nach retry_interval).
        "page_lines": "3",
        "forward_timeout": "900",
        "presence": "yes",
        "presence_urls": "https://meshcom.oevsv.at/nodes.json | http://meshcom.oevsv.at/nodes.json, http://meshcom.hamnet.network/nodes.json | http://192.68.17.26/nodes.json",
        "presence_interval": "1800",
        "presence_max_age": "3600",
        "presence_timeout": "20",
    },
    # Mesh-Routing (RIP/DSR-Hybrid ueber UKW); siehe docs/mesh-routing-plan.md.
    "mesh_route": {
        "enabled": "yes",
        "hello_interval": "200",       # s zwischen zwei HELLO je Port
        "hello_jitter": "30",          # +/- s Zufallsanteil
        "hello_adaptive": "yes",       # adaptiver HELLO-Takt (bei Ruhe verlangsamen)
        "hello_max_ukw": "900",        # s Hoechstabstand auf UKW
        "hello_max_hamnet": "1200",    # s Hoechstabstand auf HAMNET
        "hello_density": "10",         # UKW-Nachbarn ab denen Mindestabstand waechst (0 = aus)
        "fast_hello": "yes",           # Schnell-HELLO bei neuem Nachbarn
        "fast_failover": "yes",        # sofortiger Routenwechsel bei Linkfehler
        "neighbor_valid": "700",       # s bis ein Nachbar ausser Dienst gilt
        "max_hops": "16",
        "route_ttl": "700",            # s Gueltigkeit einer Route
        "max_alternatives": "3",       # Routen je Ziel
        "media": "ukw",                # ukw | ukw,hamnet
        "hamnet": "yes",               # HAMNET-Ports zusaetzlich nutzen
        "ring": "1,3,6,12,16",
        "rreq_wait_base": "4",
        "rreq_wait_hop": "1.5",
        "rreq_jitter_min": "0.5",
        "rreq_jitter_max": "3",
        "search_rate": "6",
        "forward_rate": "30",
        "backoff_min": "60",
        "backoff_max": "900",
        "cache_reply": "yes",
        "block_seconds": "300",
        "mail_routing": "yes",
        "mail_search": "known",
        "mail_max_hops": "8",
        "ack_timeout": "21600",
        "resend_after": "1800",
        "max_resends": "2",
        # 1:1-Chat: Digipeater-Weg automatisch aus der Mesh-Route setzen und
        # bei Timeout weitere Routen probieren.  Standard an; nur in der
        # gnos.ini abschaltbar (Setup fragt den Wert nicht ab).
        "chat_routing": "yes",
        # Nur fuer eine Kaskade (mehrere HAMNET-Ports an einem Knoten, z. B.
        # Client zu einer Zentrale UND eigener HAMNET-Server fuer eigene
        # Clients): jeder HAMNET-Port wird dann getrennt als Medium
        # HAMNET:<PORT> geroutet.  Im Normalbetrieb mit einem HAMNET-Port
        # (Stern) NICHT benoetigt - aus lassen (Standard).
        "hamnet_port_split": "no",
        # 1:1-Chat ueber Knotenketten (FlexNet-aehnlich, nur Text).  Standard
        # an; alte Stationen im Pfad -> automatischer Fallback auf via.
        "chat_relay": "yes",
    },
    "images": {
        "enabled": "yes",
        "retention_days": "7",
        "max_bytes": "6144",
        "ukw_offline_limit": "5",
        "poll_minutes": "60",
        "poll_jitter_minutes": "20",
        "sync_target": "",
        "max_body_bytes": "32768",
        "max_thumb_bytes": "4096",
    },
    "aprs": {
        # Optionales Add-on; Standard aus.  Bei enabled = no werden keine
        # APRS-Verbindungen, Threads oder Datenbanken geoeffnet.
        "enabled": "no",
        # Eigenes APRS-Rufzeichen; leer = keine Vorbelegung (local_call als Rueckfall)
        "callsign": "",
        # APRS-IS-Passcode fuer das Grundrufzeichen; leer = keine Vorbelegung
        "passcode": "",
        # Heimatkoordinaten fuer Kartenmittelpunkt und Filtervorschlag
        "home_lat": "",
        "home_lon": "",
        # Karte: osm = OpenStreetMap-Kacheln (Browser braucht Internet),
        # none = keine Kacheln
        "map_tiles": "osm",
        # Lokales LoRa-iGate per KISS/TCP (nur Empfang; kein LoRa-Senden)
        "kiss_enabled": "no",
        "kiss_host": "",
        "kiss_port": "8001",
        # APRS-IS (Port 14580, nutzerdefinierter Filter)
        "is_enabled": "no",
        "is_host": "euro.aprs2.net",
        "is_port": "14580",
        "is_filter": "",
        # Manuelles Senden ueber APRS-IS (Status/Nachricht) nur mit Freigabe
        "is_tx_enabled": "no",
        "packet_retention_days": "7",
        "station_retention_days": "30",
    },
    "paths": {
        "mailbox": "~/.local/share/gnos-ng/mailbox.db",
        # Interne Sicherung beim Start und taeglich (leer = Ordner "backup" neben
        # der Mailbox); so viele Staende bleiben erhalten (0 = aus, Standard).
        "backup_dir": "",
        "backup_keep": "0",
        # Ordner fuer manuelle Benutzer-Backups (.gnosbackup); leer = sichtbarer
        # Standardordner (Linux ~/GNOS-Backups, Windows Dokumente/GNOS-Backups)
        "backup_export_dir": "",
        "mheard": "~/.local/share/gnos-ng/mheard.json",
        "log": "~/.local/state/gnos-ng/gnos.log",
        "log_max_bytes": "1000000",
        "log_backups": "5",
    },
}

# Standardwerte aller ``[port:<name>]``-Schluessel an einer Stelle.
# ``Config.ports()`` nutzt sie; ``PortConfig`` haelt dieselben Werte
# (``tests/test_ports.py`` prueft das).  ``kiss_port = 0`` bedeutet bei
# ``modem = direwolf`` den Direwolf-Standard 8001.  ``baud = 0`` schaltet
# die Sendezeitschaetzung ab; Direwolf bekommt ohne eigene Angabe 1200 Bd
# und ``tx_overhead_ms = 1000`` (siehe ``_apply_air_defaults``).
PORT_DEFAULTS: dict[str, str] = {
    "modem": "mercury",
    "host": "127.0.0.1",
    "port": "8100",
    "broadcast_port": "0",
    "kiss_port": "0",
    "autostart": "no",
    "command": "",
    # rigctld host:port fuer CAT (leer = kein CAT); Pflicht bei modem = auto.
    "rig": "",
    # Icom-CI-V bzw. Yaesu-CAT ohne rigctld: <Schnittstelle>:<Baud>:<Adresse
    # oder yaesu>, z. B. COM1:19200:A2 oder COM5:38400:yaesu.  cat_set_mode: beim Start auf UKW nach FM-D/FM schalten.
    "civ": "",
    "cat_set_mode": "yes",
    # CAT-Automatik (modem = auto): Poll- und Stabilitaetszeit in Sekunden.
    "cat_poll": "5",
    "cat_settle": "10",
    # Startbefehle der beiden Modems fuer modem = auto; command gilt dort nicht.
    "mercury_command": "",
    "direwolf_command": "",
    # 200 statt 256: FX.25 (RS 255,239) schuetzt nur Rahmen, deren
    # bitgestopfter Rahmen inkl. Flags in 239 Byte passt; ein voller
    # Datenrahmen mit 256 Byte Info ginge ohne FEC hinaus.
    "paclen": "200",
    "maxframe": "4",
    "retry": "8",
    "t1_ms": "4000",
    # 180 s statt 30 s: ruhende Verbindungen pollen sonst alle 25-30 s und
    # belegen den 2400-Bd-Kanal.
    "t3_ms": "180000",
    # T2 Antwortverzoegerung (ms): Quittung im Antwort-I-Rahmen statt eines
    # eigenen RR davor; 0 = sofort quittieren.
    "t2_ms": "1500",
    "baud": "0",
    "tx_overhead_ms": "0",
    # DCD: vor eigenem Anruf/eigener Bake so lange auf freien Kanal warten
    # (Sekunden, 0 = nicht warten).
    "dcd_max_wait": "30",
    # Optionale KISS-Parameter fuer Direwolf (leer = Direwolf-Konfiguration
    # gilt, nichts senden).
    "kiss_txdelay": "",
    "kiss_persist": "",
    "kiss_slottime": "",
    # Mehrere gleichzeitige AX.25-Verbindungen je Port (1-8).  Mercury-Ports
    # koennen nur eine Sitzung und ignorieren den Wert.
    "max_links": "3",
    "beacon_enabled": "no",
    "beacon_interval": "900",
    "beacon_text": "",
    # HAMNET-Server (modem = hamnet-server): erlaubte Rufzeichen
    # (Grundrufzeichen, jede SSID), Komma-getrennt; leer = niemand.
    "allow": "",
    # HAMNET-Server: Schluessel je Rufzeichen "DL3MC:<key>, DF4QB:<key>";
    # Rufzeichen mit Schluessel muessen sich per HMAC anmelden.
    "secrets": "",
    # HAMNET-Server: Schluesselpflicht (yes/no).  Standard no = offen fuer
    # jedes gueltige Rufzeichen; mitgelieferte gueltige Schluessel bleiben
    # erlaubt.  yes = alte Pflicht (allow/secrets).
    "require_key": "no",
    # HAMNET-Client (modem = hamnet): eigener Schluessel vom Sysop des Servers
    "secret": "",
}


def _as_int(value: str, fallback: int = 0) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return fallback


def _as_float(value: str, fallback: float = 0.0) -> float:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return fallback


def _as_bool(value: str, fallback: bool = False) -> bool:
    text = (value or "").strip().lower()
    if text in ("1", "yes", "true", "on"):
        return True
    if text in ("0", "no", "false", "off"):
        return False
    return fallback


def _default_gnos_home() -> Path:
    env = os.environ.get("GNOS_HOME")
    # Selbst ermittelter Wert (GNOS_HOME_AUTO) gilt nur fuer den eigenen
    # Programmordner: Nach einem Selbst-Update erbt die neue Version die
    # Umgebung der alten und wuerde sonst ${GNOS_HOME} auf den alten
    # Versionsordner aufloesen (Datenbanken dort, Ordner wird aufgeraeumt).
    if env and os.environ.get("GNOS_HOME_AUTO") != "1":
        return Path(env).expanduser()
    # Portabler Betrieb: Projektverzeichnis (Elternordner des Pakets).
    return Path(__file__).resolve().parent.parent


if "GNOS_HOME" not in os.environ or os.environ.get("GNOS_HOME_AUTO") == "1":
    os.environ["GNOS_HOME"] = str(_default_gnos_home())
    os.environ["GNOS_HOME_AUTO"] = "1"

_ALIASES = {
    "call": ("station", "callsign"),
    "callsign": ("station", "callsign"),
    "ssid": ("station", "ssid"),
    "hostname": ("station", "hostname"),
    "sysopname": ("station", "sysopname"),
    "mercury_host": ("mercury", "host"),
    "mercury_port": ("mercury", "port"),
    "smtp_gateway": ("smtp", "gateway"),
    "mailforwarder": ("smtp", "mailforwarder"),
    "smtp_mailforwarder": ("smtp", "mailforwarder"),
    "mailforwarder_hf": ("smtp", "mailforwarder_hf"),
    "mailforwarder_node": ("smtp", "mailforwarder_node"),
    "fake_traffic": ("ui", "fake_traffic"),
    "fake": ("ui", "fake_traffic"),
    "monitor": ("ui", "monitor"),
    "monitor_height": ("ui", "monitor_height"),
}

# Rufzeichen-Felder in gnos.ini: False = strenges AX.25 (Grundrufzeichen <= 6,
# SSID 0..15), True = auch MeshCom-Rufzeichen (Grundrufzeichen <= 7, SSID 0..99).
CALLSIGN_KEYS: dict[tuple[str, str], bool] = {
    ("station", "callsign"): False,
    ("bbs", "callsign"): False,
    ("bbs_sync", "target"): False,
    ("convers", "room_callsign"): False,
    ("smtp", "mailforwarder_hf"): False,
    ("smtp", "gateway"): True,
    ("smtp", "mailforwarder"): True,
    ("smtp", "mailforwarder_node"): True,
    ("meshcom", "mesh_call"): True,
    ("meshcom", "node_call"): True,
    ("meshcom", "live_prefix"): True,
    ("aprs", "callsign"): False,
}


def is_valid_callsign(value: str, *, allow_mesh_ssid: bool = True) -> bool:
    """Prueft ein Rufzeichen (Buchstabe + Ziffer im Grundrufzeichen, Befund V2)."""
    from . import ax25, meshcom

    text = (value or "").strip().upper()
    if not meshcom.valid_call(text):
        return False
    if not allow_mesh_ssid:
        try:
            ax25.parse_call(text)
        except ValueError:
            return False
    return True


def default_config_path() -> Path:
    env = os.environ.get("GNOS_NG_CONFIG")
    if env:
        return Path(env).expanduser()
    cwd = Path("gnos.ini")
    if cwd.is_file():
        return cwd.resolve()
    return Path("~/.config/gnos-ng/gnos.ini").expanduser()


# Modemnamen in der INI -> internes Modem eines Ports.
_PORT_MODEM_ALIASES = {
    "mercury": "mercury",
    "vara": "mercury",
    "vara-arq": "mercury",
    "arq": "mercury",
    "direwolf": "direwolf",
    "auto": "auto",
    "ax25": "ax25",
    "kiss": "ax25",
    "kiss-tcp": "ax25",
    "none": "none",
    "off": "none",
    "meshcom": "none",
    "hamnet": "hamnet",
    "hamnet-server": "hamnet-server",
}

# Gueltige Port-Modems (Rest faellt auf ax25 zurueck).
_PORT_MODEMS = ("mercury", "ax25", "direwolf", "none", "auto", "hamnet",
                "hamnet-server")


def _normalise_modem(value: str) -> str:
    """``transport``/``modem`` einer INI auf einen Port-Modemnamen bringen."""
    value = (value or "").strip().lower()
    return _PORT_MODEM_ALIASES.get(value, value or "ax25")


class Config:
    """Geladene Konfiguration mit Defaults aus AUTOEXEC.NET-Analyse."""

    # Startparameter ``--modem`` (nur fuer diesen Lauf, nie in der INI):
    # ``"mercury"`` oder ``"direwolf"`` erzwingt die Betriebsart, ``""`` =
    # wie in gnos.ini.
    force_modem: str = ""

    def __init__(self, path: Optional[os.PathLike | str] = None) -> None:
        self._lock = threading.RLock()
        self.path = Path(path).expanduser() if path else default_config_path()
        self.cp = configparser.ConfigParser(interpolation=None)
        self._dirty: set[tuple[str, str]] = set()
        self._removed: set[tuple[str, str]] = set()
        self._load_defaults()
        self.loaded_file = False
        if self.path.is_file():
            # utf-8-sig: eine INI mit BOM (PowerShell "Set-Content -Encoding
            # UTF8", aeltere Editoren unter Windows) brach sonst den Start ab
            # (MissingSectionHeaderError, live 26.11.).
            self.cp.read(self.path, encoding="utf-8-sig")
            self.loaded_file = True

    def _load_defaults(self) -> None:
        for section, values in DEFAULTS.items():
            self.cp[section] = dict(values)

    # -- Lesen ---------------------------------------------------------
    def get(self, section: str, key: str, fallback: str = "") -> str:
        with self._lock:
            value = self.cp.get(section, key, fallback=fallback)
            # ${GNOS_HOME} und andere Umgebungsvariablen in Pfaden erlauben.
            return os.path.expandvars(value)

    def getint(self, section: str, key: str, fallback: int = 0) -> int:
        with self._lock:
            try:
                return self.cp.getint(section, key, fallback=fallback)
            except ValueError:
                return fallback

    def getfloat(self, section: str, key: str, fallback: float = 0.0) -> float:
        with self._lock:
            try:
                return self.cp.getfloat(section, key, fallback=fallback)
            except ValueError:
                return fallback

    def getbool(self, section: str, key: str, fallback: bool = False) -> bool:
        with self._lock:
            try:
                return self.cp.getboolean(section, key, fallback=fallback)
            except ValueError:
                return fallback

    # -- Schreiben -----------------------------------------------------
    def set(self, section: str, key: str, value: str) -> None:
        with self._lock:
            if not self.cp.has_section(section):
                self.cp.add_section(section)
            self.cp.set(section, key, value)
            self._dirty.add((section, key))

    def remove_option(self, section: str, key: str) -> None:
        """Einen Schluessel aus der INI entfernen (beim naechsten ``save``)."""
        with self._lock:
            if self.cp.has_section(section):
                self.cp.remove_option(section, key)
            self._removed.add((section, key))
            self._dirty.discard((section, key))

    @contextmanager
    def transaction(self):
        """Mehrere Aenderungen samt Speicherung sperren und bei Fehler zuruecknehmen."""
        with self._lock:
            before, dirty, removed = (copy.deepcopy(self.cp), self._dirty.copy(),
                                      self._removed.copy())
            try:
                yield self
            except Exception:
                self.cp, self._dirty, self._removed = before, dirty, removed
                raise

    def resolve_key(self, name: str) -> tuple[str, str]:
        """Loest einen Kurznamen oder ``section.key`` ohne Schreibzugriff auf."""
        name = name.strip().lower()
        if name in _ALIASES:
            return _ALIASES[name]
        if "." in name:
            section, key = name.split(".", 1)
            return section, key
        raise KeyError(f"Unknown parameter: {name}")

    def apply_alias(self, name: str, value: str) -> tuple[str, str]:
        """Setzt einen Kurznamen (z. B. 'callsign') oder 'section.key'."""
        section, key = self.resolve_key(name)
        self.set(section, key, value)
        return section, key

    def uses_mail_ssid(self, call: str) -> bool:
        """True, wenn ``call`` die fuer Mail reservierte SSID traegt."""
        _base, sep, ssid = (call or "").strip().partition("-")
        return bool(sep) and ssid.isdigit() and int(ssid) == SMTP_SSID

    def obsolete_settings(self) -> list[tuple[str, str]]:
        """Gesetzte Alt-Schalter, die nichts mehr bewirken."""
        found = []
        for section, key, harmless in OBSOLETE_KEYS:
            value = (self.get(section, key, "") or "").strip()
            if value.lower() not in harmless:
                found.append((key, value))
        return found

    def invalid_callsigns(self) -> list[tuple[str, str, str]]:
        """Ungueltige Rufzeichen in der geladenen Konfiguration (Befund V2).

        Liefert ``[(section, key, raw_value), ...]`` fuer alle nicht-leeren
        (und bei ``station.callsign`` auch leeren) Rufzeichen-Eintraege, die
        keine gueltige Buchstaben+Ziffer-Kombination besitzen.
        """
        bad: list[tuple[str, str, str]] = []
        for (section, key), allow_mesh in CALLSIGN_KEYS.items():
            raw = (self.get(section, key, "") or "").strip()
            if not raw:
                if (section, key) == ("station", "callsign"):
                    bad.append((section, key, raw))
                continue
            if not is_valid_callsign(raw, allow_mesh_ssid=allow_mesh):
                bad.append((section, key, raw))
        if self.cp.has_section("routes"):
            for route_call, _port in self.cp.items("routes"):
                raw = (route_call or "").strip()
                if raw and not is_valid_callsign(raw, allow_mesh_ssid=False):
                    bad.append(("routes", raw, raw))
        return bad

    def save(self) -> None:
        """Nur geaenderte Schluessel schreiben; Kommentare erhalten.

        Die Datei wird ueber eine temporaere Datei und os.replace ersetzt,
        damit ein Abbruch keine halbe INI hinterlaesst.
        """
        with self._lock:
            import re
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_file():
                lines = self.path.read_text(encoding="utf-8-sig").splitlines()
                for section, key in sorted(self._removed):
                    header = f"[{section}]"
                    start = None
                    end = len(lines)
                    for i, line in enumerate(lines):
                        if line.strip().lower() == header.lower():
                            start = i
                            break
                    if start is None:
                        continue
                    for i in range(start + 1, len(lines)):
                        if lines[i].lstrip().startswith("["):
                            end = i
                            break
                    for i in range(start + 1, end):
                        m = re.match(r"^(\s*)" + re.escape(key) + r"\s*[:=](.*)$",
                                     lines[i], re.IGNORECASE)
                        if m:
                            lines.pop(i)
                            break
                for section, key in sorted(self._dirty):
                    value = self.cp.get(section, key)
                    header = f"[{section}]"
                    start = None
                    end = len(lines)
                    for i, line in enumerate(lines):
                        if line.strip().lower() == header.lower():
                            start = i
                            break
                    if start is None:
                        if lines and lines[-1].strip():
                            lines.append("")
                        lines.extend([header, f"{key} = {value}", ""])
                        continue
                    for i in range(start + 1, len(lines)):
                        if lines[i].lstrip().startswith("["):
                            end = i
                            break
                    replaced = False
                    for i in range(start + 1, end):
                        m = re.match(r"^(\s*)" + re.escape(key) + r"\s*[:=](.*)$",
                                     lines[i], re.IGNORECASE)
                        if m:
                            rest = m.group(2)
                            comment = ""
                            if ";" in rest:
                                rest, c = rest.split(";", 1)
                                comment = " ;" + c
                            lines[i] = f"{m.group(1)}{key} = {value}{comment}"
                            replaced = True
                            break
                    if not replaced:
                        lines.insert(end, f"{key} = {value}")
                text = "\n".join(lines) + "\n"
            else:
                import io
                buf = io.StringIO()
                self.cp.write(buf)
                text = buf.getvalue()
            configparser.ConfigParser(interpolation=None).read_string(text)
            fd, name = tempfile.mkstemp(prefix=self.path.name + ".", suffix=".tmp", dir=self.path.parent)
            tmp = Path(name)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(text)
                try:
                    os.chmod(tmp, os.stat(self.path).st_mode & 0o7777)
                except OSError:
                    pass
                os.replace(tmp, self.path)
                self._dirty.clear()
                self._removed.clear()
            finally:
                tmp.unlink(missing_ok=True)

    # -- Abgeleitete Werte ---------------------------------------------
    @property
    def local_call(self) -> str:
        call = self.get("station", "callsign").strip().upper()
        ssid = self.getint("station", "ssid", 0)
        if "-" in call:
            return call
        return f"{call}-{ssid}" if ssid else call

    @property
    def mesh_call(self) -> str:
        """Rufzeichen im MeshCom-Netz ([meshcom] mesh_call, sonst local_call)."""
        call = (self.get("meshcom", "mesh_call", "") or "").strip().upper()
        return call or self.local_call

    @property
    def base_call(self) -> str:
        return self.local_call.split("-", 1)[0]

    @property
    def smtp_call(self) -> str:
        return f"{self.base_call}-{SMTP_SSID}"

    @property
    def mercury_endpoint(self) -> tuple[str, int]:
        return (
            self.get("mercury", "host"),
            self.getint("mercury", "port", 8100),
        )

    # -- Funk-Ports ----------------------------------------------------
    def _legacy_port_config(self, name: str = "hf") -> PortConfig:
        """Der eine Port aus [mercury]/[ax25] (bisheriges Verhalten)."""
        transport = self.get("mercury", "transport", "kiss-tcp").strip().lower()
        modem = _normalise_modem(transport)
        if modem not in ("mercury", "ax25", "direwolf", "none", "auto"):
            modem = "ax25"
        port = self.getint("mercury", "port", 8100)
        pcfg = PortConfig(
            name=name,
            modem=modem,
            host=self.get("mercury", "host", "127.0.0.1"),
            port=port,
            broadcast_port=self.getint("mercury", "broadcast_port", 0) or (port - 200),
            kiss_port=port,
            autostart=self.getbool("mercury", "autostart", False),
            command=self.get("mercury", "command", ""),
            paclen=self.getint("ax25", "paclen", 200),
            maxframe=self.getint("ax25", "maxframe", 4),
            retry=self.getint("ax25", "retry", 8),
            t1_ms=self.getint("ax25", "t1_ms", 4000),
            t3_ms=self.getint("ax25", "t3_ms", 180000),
            t2_ms=self.getint("ax25", "t2_ms", 1500),
            accept_incoming=self.getbool("ax25", "accept_incoming", True),
            max_links=self.getint("ax25", "max_links", 3),
            beacon_enabled=self.getbool("beacon", "enabled", False),
            beacon_interval=self.getint("beacon", "interval", 900),
            beacon_text=self.get("beacon", "text", ""),
        )
        self._apply_air_defaults(pcfg, None)
        return pcfg

    def _apply_air_defaults(self, pcfg: PortConfig,
                            section: Optional[str]) -> None:
        """``baud``/``tx_overhead_ms``: Direwolf ohne eigene Angabe 1200 Bd.

        ``PORT_DEFAULTS`` bleibt bei 0 (unbekannt, kein T1-Zuschlag); nur ein
        Direwolf-Port bekommt die ueblichen 1200 Bd und 1000 ms Vorlauf, wenn
        der ``[port:<name>]``-Abschnitt nichts anderes vorgibt.
        """
        has_baud = bool(section) and self.cp.has_option(section, "baud")
        has_tx = bool(section) and self.cp.has_option(section, "tx_overhead_ms")
        has_t3 = bool(section) and self.cp.has_option(section, "t3_ms")
        if pcfg.modem in ("direwolf", "auto"):
            # Auch ein auto-Port kann im Direwolf-Betrieb laufen.
            if not has_baud:
                pcfg.baud = 1200
            if not has_tx:
                pcfg.tx_overhead_ms = 1000
            if not has_t3 and pcfg.t3_ms <= 0:
                # [ax25] t3_ms = 0 stammt aus dem Mercury-Betrieb.  Ohne T3
                # bemerkt ein AX.25-Port eine abgerissene Verbindung (DISC
                # verloren) nie, der Slot bliebe belegt (live 26.11.).
                pcfg.t3_ms = _as_int(PORT_DEFAULTS["t3_ms"])
        else:
            if not has_baud:
                pcfg.baud = _as_int(PORT_DEFAULTS["baud"])
            if not has_tx:
                pcfg.tx_overhead_ms = _as_int(PORT_DEFAULTS["tx_overhead_ms"])

    def _apply_hamnet_defaults(self, pcfg: PortConfig, section: str) -> None:
        """HAMNET-Port: TCP statt Funk - kurze Zeiten, kein Modem, kein DCD.

        Gilt nur fuer Werte, die der ``[port:<name>]``-Abschnitt nicht selbst
        setzt (Altabschnitte wie ``[ax25]`` gelten hier nicht)."""
        from .hamnet import DEFAULT_PORT, MAX_CLIENTS
        own = lambda key: self.cp.has_option(section, key)  # noqa: E731
        server = pcfg.modem == "hamnet-server"
        defaults = {"kiss_port": DEFAULT_PORT, "t1_ms": 3000, "t2_ms": 50,
                    "t3_ms": 60000, "maxframe": 7, "paclen": 256, "retry": 10,
                    "baud": 0, "tx_overhead_ms": 0, "dcd_max_wait": 0,
                    "autostart": False, "command": "", "rig": "", "civ": "",
                    "broadcast_port": 0}
        if server:
            defaults["max_links"] = MAX_CLIENTS
        for key, value in defaults.items():
            if not own(key):
                setattr(pcfg, key, value)
        if pcfg.kiss_port <= 0:
            # 0 bedeutet bei HAMNET der Standardport 8093 (analog 8001 bei Direwolf).
            pcfg.kiss_port = DEFAULT_PORT
        if server and not own("host"):
            pcfg.host = "0.0.0.0"     # Betreiber: alle Adressen, Zugang per Liste

    def _port_config(self, name: str) -> PortConfig:
        """Ein ``[port:<name>]``-Abschnitt, fehlende Werte aus den Altabschnitten.

        Reihenfolge: ``[port:<name>]`` > Altabschnitt (``[mercury]``,
        ``[ax25]``, ``[beacon]``) > ``PORT_DEFAULTS``.
        """
        pcfg = self._legacy_port_config(name=name)
        section = self._port_section(name)
        if not self.cp.has_section(section):
            self._apply_air_defaults(pcfg, None)
            return pcfg
        for key, raw_default in PORT_DEFAULTS.items():
            if not self.cp.has_option(section, key):
                continue
            # Der Typ des Port-Feldes entscheidet, wie gelesen wird; der
            # Standardwert kommt aus PORT_DEFAULTS.
            legacy = getattr(pcfg, key, None)
            if key in ("cat_poll", "cat_settle", "dcd_max_wait"):
                # Sekunden; in Tests sind auch Bruchteile erlaubt.
                value: object = self.getfloat(section, key,
                                              _as_float(raw_default))
            elif isinstance(legacy, bool):
                value = self.getbool(section, key,
                                     _as_bool(raw_default))
            elif isinstance(legacy, int):
                value = self.getint(section, key, _as_int(raw_default))
            else:
                value = self.get(section, key, raw_default)
            setattr(pcfg, key, value)
        pcfg.modem = _normalise_modem(pcfg.modem)
        if pcfg.modem not in _PORT_MODEMS:
            pcfg.modem = "ax25"
        pcfg.host = pcfg.host or PORT_DEFAULTS["host"]
        self._apply_air_defaults(pcfg, section)
        if pcfg.modem in ("hamnet", "hamnet-server"):
            self._apply_hamnet_defaults(pcfg, section)
        if pcfg.modem == "direwolf":
            # Direwolf erbt keine Mercury-Startwerte: ohne eigene Angabe gilt
            # der Direwolf-KISS-Port 8001 und kein Autostart.
            if not self.cp.has_option(section, "kiss_port"):
                pcfg.kiss_port = 0
            if not self.cp.has_option(section, "autostart"):
                pcfg.autostart = False
            if not self.cp.has_option(section, "command"):
                pcfg.command = ""
        elif pcfg.modem == "auto":
            # Ein auto-Port erbt keine Mercury-Startwerte.  Ohne eigene
            # Angabe gilt der Direwolf-KISS-Port 8001, kein Autostart und
            # kein klassischer command (nur mercury/direwolf_command).
            if not self.cp.has_option(section, "broadcast_port"):
                pcfg.broadcast_port = 0
            if not self.cp.has_option(section, "kiss_port"):
                pcfg.kiss_port = 0
            if not self.cp.has_option(section, "autostart"):
                pcfg.autostart = False
            if not self.cp.has_option(section, "command"):
                pcfg.command = ""
            if not self.cp.has_option(section, "mercury_command"):
                pcfg.mercury_command = ""
            if not self.cp.has_option(section, "direwolf_command"):
                pcfg.direwolf_command = ""
        # Nicht in PORT_DEFAULTS, weil es eine Eigenschaft der AX.25-Schicht
        # aus [ax25] bleibt.
        if self.cp.has_option(section, "accept_incoming"):
            pcfg.accept_incoming = self.getbool(section, "accept_incoming",
                                                pcfg.accept_incoming)
        return pcfg

    def ports(self) -> list[PortConfig]:
        """Aktive Funk-Ports als ``PortConfig``-Liste.

        Ohne ``[ports] active`` genau ein Port ``hf`` aus ``[mercury]`` und
        ``[ax25]`` (bestehende INIs laufen unveraendert).  Sonst je Name aus
        ``active`` ein ``[port:<name>]``-Abschnitt mit Rueckfall auf die
        Altwerte.
        """
        active = (self.get("ports", "active", "") or "").strip()
        if not active:
            return [self._legacy_port_config()]
        # Portnamen immer klein: Befehle, Routing und MHeard vergleichen
        # klein geschrieben (Review 27.11.: "VHF" war nicht erreichbar).
        ports = [self._port_config(name.strip().lower())
                 for name in active.split(",") if name.strip()]
        if not ports:
            return [self._legacy_port_config()]
        return ports

    def configured_port_names(self) -> list[str]:
        """Namen aller ``[port:<name>]``-Abschnitte in Dateireihenfolge."""
        names: list[str] = []
        for section in self.cp.sections():
            low = section.lower()
            if not low.startswith("port:"):
                continue
            name = section.split(":", 1)[1].strip().lower()
            if name and name not in names:
                names.append(name)
        return names

    def port_config(self, name: str) -> PortConfig:
        """Konfiguration eines Ports (auch wenn er in ``active`` fehlt)."""
        return self._port_config(name.strip().lower())

    def inactive_port_names(self) -> list[str]:
        """Konfigurierte Ports, die derzeit nicht in ``[ports] active`` stehen."""
        active = {p.name for p in self.ports()}
        return [n for n in self.configured_port_names() if n not in active]

    def default_port_name(self) -> str:
        """``[ports] default``, sonst der erste aktive Port."""
        default = (self.get("ports", "default", "") or "").strip().lower()
        if default:
            return default
        return self.ports()[0].name

    def _port_section(self, name: str) -> str:
        """Abschnittsname ``[port:<name>]`` ohne Ruecksicht auf Gross-/
        Kleinschreibung (configparser unterscheidet bei Abschnitten)."""
        wanted = f"port:{name}".lower()
        for section in self.cp.sections():
            if section.lower() == wanted:
                return section
        return f"port:{name}"

    # -- Statische Wegewahl --------------------------------------------
    def routes(self) -> dict[str, str]:
        """``[routes]`` als ``CALL -> Portname`` (Schluessel in Grossschrift)."""
        if not self.cp.has_section("routes"):
            return {}
        routes: dict[str, str] = {}
        for call, port in self.cp.items("routes"):
            call = (call or "").strip().upper()
            port = (port or "").strip().lower()
            if call and port:
                routes[call] = port
        return routes

    def route_for(self, call: str) -> str:
        """Statische Route fuer ``call`` ("" = keine).

        Ein Schluessel ohne SSID passt auf alle SSIDs, ein Schluessel mit
        SSID genau.
        """
        routes = self.routes()
        if not routes:
            return ""
        call = (call or "").strip().upper()
        base = call.split("-")[0]
        if call in routes:
            return routes[call]
        if base in routes and "-" not in base:
            return routes[base]
        return ""

    @property
    def bbs_enabled(self) -> bool:
        return self.getbool("bbs", "enabled", False)

    @property
    def bbs_call(self) -> str:
        call = self.get("bbs", "callsign", "").strip().upper()
        return call or f"{self.base_call}-10"

    @property
    def room_call(self) -> str:
        call = self.get("convers", "room_callsign", "").strip().upper()
        return call or f"{self.base_call}-11"

    @property
    def room_enabled(self) -> bool:
        """Eingeschaltet und mit eigenem Rufzeichen (sonst gaebe es zwei
        Dienste unter derselben Adresse)."""
        if not self.getbool("convers", "room_enabled", False):
            return False
        taken = {self.local_call.upper(), self.smtp_call.upper()}
        if self.bbs_enabled:
            taken.add(self.bbs_call.upper())
        return self.room_call not in taken

    @property
    def room_channel(self) -> str:
        from . import convers as convmod
        try:
            return convmod.normalize_channel(self.get("convers", "room_channel", ""))
        except ValueError:
            return convmod.DEFAULT_CHANNEL

    @property
    def room_history_path(self) -> Path:
        value = self.get("convers", "room_history", "").strip()
        if value:
            path = Path(value).expanduser()
            return path if path.is_absolute() else self.path.resolve().parent / path
        return self.path.resolve().parent / "convers_room.log"

    @property
    def bbs_data_dir(self) -> Path:
        p = Path(self.get("bbs", "data_dir", "bbs") or "bbs").expanduser()
        return p if p.is_absolute() else self.path.resolve().parent / p

    @property
    def mailbox_path(self) -> Path:
        p = Path(self.get("paths", "mailbox")).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def backup_dir(self) -> Path:
        value = self.get("paths", "backup_dir", "").strip()
        return (Path(value).expanduser() if value
                else self.mailbox_path.parent / "backup")

    @property
    def backup_export_dir(self) -> Path:
        """Ordner fuer manuelle Benutzer-Backups (sichtbarer Standard)."""
        value = self.get("paths", "backup_export_dir", "").strip()
        if value:
            p = Path(value).expanduser()
            return p if p.is_absolute() else self.path.resolve().parent / p
        if os.name == "nt":
            return Path.home() / "Documents" / "GNOS-Backups"
        return Path.home() / "GNOS-Backups"

    @property
    def log_path(self) -> Path:
        p = Path(self.get("paths", "log")).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def describe(self) -> str:
        lines = [
            f"Configuration: {self.path}"
            + ("" if self.loaded_file else "  (not present, defaults active)"),
            f"  Station      : {self.local_call}  (SMTP: {self.smtp_call})",
            f"  Hostname     : {self.get('station', 'hostname')}",
            f"  Mercury      : {self.get('mercury', 'host')}:{self.get('mercury', 'port')}"
            f"  [{self.get('mercury', 'transport')}]",
            f"  IP (AMPR)    : {self.get('ip', 'address')}",
            f"  Mailbox      : {self.mailbox_path}",
            f"  SMTP-Gateway : {self.get('smtp', 'gateway') or '-'}",
            f"  Mailforwarder: {self.get('smtp', 'mailforwarder') or '-'}",
            f"  MHeard needed: {self.get('smtp', 'require_mheard')}",
            f"  Fake traffic : {self.get('ui', 'fake_traffic')}",
            f"  Web          : {self.web_summary()}",
        ]
        return "\n".join(lines)

    def web_summary(self) -> str:
        """Eine Zeile zur Weboberflaeche (``--print-config``, ``status``)."""
        override = getattr(self, "web_override", None)
        if not (self.getbool("web", "enabled", False) if override is None else override):
            return "off"
        cert = bool(self.get("web", "cert_file", "").strip() and
                    self.get("web", "key_file", "").strip())
        https_on = cert or self.getbool("web", "https", True)
        url = (f"{'https' if https_on else 'http'}://{self.get('web', 'host', '0.0.0.0')}"
               f":{self.get('web', 'port', '8780')}")
        pw = "password set" if self.get("web", "password_hash", "").strip() \
            else "default password admin"
        return f"on, {url} ({pw})"

    def sample_ini(self) -> str:
        cp = configparser.ConfigParser(interpolation=None)
        for section, values in DEFAULTS.items():
            cp[section] = dict(values)
        from io import StringIO

        buf = StringIO()
        cp.write(buf)
        return buf.getvalue()
