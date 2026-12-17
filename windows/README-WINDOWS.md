# gnos-ng unter Windows

Erste Windows-Fassung (Phase 2). Die PowerShell-Skripte sind syntaktisch
geprüft und der Abbruchpfad wurde auf Windows getestet; ein vollständiger
HF-Test mit Funkgerät steht noch aus.

**Einsteigeranleitung: [SETUP.md](SETUP.md)** (inkl. Modellwahl und VirtualBox/VM)

**Portables Komplettpaket:** Enthaelt Python, Textual und Mercury und
wird ueber `Setup.exe`/`gnos-ng.exe` bedient. Anleitung im Paket:
`BITTE-ZUERST-LESEN.txt`. Build und technische Details:
[portable/README.md](portable/README.md).
**Diagnose: `windows\diagnose.cmd`**
**Update: neue ZIP entpacken, `windows\update.cmd`**

## Voraussetzungen

- Windows 10 oder 11, 64 Bit
- Internetzugang
- Funkgerät per USB angeschlossen
- optional: Windows Terminal (für die Textual-Oberfläche empfohlen)

## Installation

1. Projektverzeichnis auf den Windows-Rechner kopieren.
2. `windows\diagnose.cmd` ausführen und prüfen, ob das Funkgerät
   erkannt wird (zwei CP210x-COM-Ports und USB Audio CODEC).
3. `windows\setup.cmd` doppelklicken.

Das Setup arbeitet geführt:

1. **Python 3.9+** prüfen; bei Bedarf den offiziellen Installer von
   python.org herunterladen und benutzerweit installieren (winget nur als
   Ersatz).
2. **Textual** prüfen und per `pip` nachinstallieren.
3. **Mercury** als offizielles ZIP von GitHub herunterladen und nach
   `mercury\` im Programmordner entpacken. Kein GUI-Installer.
4. **Funkgerät** über PnP erkennen (IC-/CP210x/USB-Audio).
   Wird nur interne HD-Audio- oder COM1-Hardware gefunden, bricht das
   Setup mit einem Hinweis ab, statt falsche Geräte zu verwenden.
5. **Soundkarten** über `mercury.exe -z` erkennen und auswählen.
6. **COM-Ports** über die Windows-PnP-Geräte auflisten und den
   PTT-Port auswählen.
7. **PTT-Leitung** (`rts`/`dtr`) abfragen.
8. `etc\mercury.ini` erzeugen.
9. **PTT-Test** (`mercury.exe -Q`, eine Sekunde Aussendung). Schlägt er
   fehl, wird das Setup abgebrochen; auf Wunsch mit anderer Leitung oder
   anderem COM-Port erneut versucht.
10. Mercury starten und Port 8300 prüfen.
11. Rufzeichen abfragen und `etc\gnos.ini` schreiben.

## Mercury-Konfiguration

Das Setup schreibt:

```ini
[main]
sound_system = wasapi
input_device = ...
output_device = ...
arq_tcp_base_port = 8300
broadcast_tcp_port = 8100

[ptt]
method = serial
device = COMx
line = rts
```

Falls keine COM-Schnittstelle gefunden wird, wird `method = none`
geschrieben; Senden ist dann nicht möglich.

Audio-IDs und COM-Nummern können sich nach dem Umstecken ändern. In dem
Fall `windows\setup.cmd` erneut ausführen. Die Mercury-Rohausgabe von
`-z` wird unter `var\mercury-devices.txt` gespeichert.

## Starten

```
windows\start.cmd
```

oder die optionale Desktop-Verknüpfung.

Das Startskript:

1. startet Mercury mit der erzeugten `mercury.ini`, falls Port 8300
   noch nicht offen ist,
2. startet gnos-ng mit der Textual-Oberfläche,
3. beendet Mercury beim Verlassen, wenn es selbst gestartet wurde.

## Optionen von setup.cmd

```
windows\setup.cmd -Callsign DL4QB-1
windows\setup.cmd -Callsign DL4QB-1 -Yes
windows\setup.cmd -SkipPttTest
windows\setup.cmd -SkipTextual
windows\setup.cmd -MercuryExe "C:\Pfad\mercury.exe"
```

`-Yes` bestätigt alle Rückfragen. `-SkipTextual` ist unter Windows nicht
sinnvoll, weil `curses` dort nicht verfügbar ist.

## Fenster wechseln

Es gibt zwei Chatfenster und ein Broadcast-Fenster:

| Taste | Fenster |
|---|---|
| `F1` / `F2` / `F3` | Chat 1 / Chat 2 / Broadcasts |
| `Alt+1` / `Alt+2` / `Alt+3` | dito (Linux-Terminals) |
| `Alt+Links` / `Alt+Rechts` | durchschalten (empfohlen unter Windows) |
| `Strg+Links` / `Strg+Rechts` | durchschalten |
| Mausklick auf die blaue Leiste | direktes Fenster |
| `win 1` … `win 3` | Befehl in der Eingabezeile |

**Wichtig unter Windows:** `Alt+1`, `Alt+2`, `Alt+3` sind auf der
Zahlentastatur **Alt-Codes** und erzeugen Zeichen wie `☺`, `☻`, `♥`.
Sie funktionieren deshalb in der Windows-Konsole nicht als
Fensterwechsel. Stattdessen `F1`–`F3`, `Alt+Links/Rechts` oder einen
Mausklick auf die Leiste verwenden.

Neue Broadcasts erscheinen im Fenster `Broadcasts` gelb unterlegt und
werden in der Leiste als `3 Broadcasts (N neu)` gezaehlt. Beim Öffnen
des Fensters verschwindet die Markierung.

## Logs

```
var\mercury.out.log
var\mercury.err.log
var\gnos.log
var\mercury-devices.txt
```

## Fehlerbehebung

**Mercury startet nicht**
- `mercury.err.log` prüfen.
- Port 8300 belegt? `Test-NetConnection 127.0.0.1 -Port 8300`
- Audio-Gerät in `mercury.ini` prüfen; ggf. `sound_system = dsound`
  statt `wasapi` versuchen.

**Keine Soundkarten erkannt**
- `mercury.exe -z` manuell ausführen.
- USB-Kabel/Funkgerät prüfen.
- `mercury-devices.txt` ansehen.

**Kein COM-Port**
- Geräte-Manager prüfen (Anschlüsse COM & LPT).
- Funkgerät-Treiber installieren.
- Ohne COM kein PTT; `mercury.ini` entsprechend anpassen.

**PTT wurde nicht getastet**
- Wurde der richtige COM-Port gewählt? Beim IC-7100 ist PTT der
  zweite USB-Seriell-Port (`... B`), nicht CAT (`... A`).
- Im Funkgerät `USB Send` auf `USB(B) RTS` stellen.
- Leitung im Setup entsprechend `rts` wählen.
- Mercury darf während des Tests nicht bereits laufen; das Setup beendet
  eine laufende Instanz nach Rückfrage.
- Bei falscher Leitung/Port bietet das Setup einen erneuten Versuch an.

**PTT testen**
```
mercury\mercury-1.9.24\mercury.exe -C etc\mercury.ini -Q
```
Das tastet eine Sekunde.

## Linux bleibt unberührt

Die Windows-Dateien liegen ausschließlich unter `windows/`. Das
Linux-Paket enthält sie nicht; Linux nutzt weiterhin Textual mit
curses-Fallback.
