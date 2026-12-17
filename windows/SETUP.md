# Windows-Setup für gnos-ng

Diese Anleitung führt durch die Installation auf einem frischen
Windows 10/11 (64 Bit).

## 0. Verzeichnislayout

Alles liegt im Programmordner:

```
gnos-ng\
├── gnos_ng\          Programm
├── windows\          setup/update/remove/diagnose
├── etc\              gnos.ini, mercury.ini
├── mercury\          mercury.exe + DLLs
├── var\              Mailbox, MHeard, Logs, empfangene Dateien
├── remove.cmd        alles entfernen
├── start.cmd         starten (wird erzeugt/aktualisiert)
└── ...
```

Es werden **keine** Konfigurations- oder Datenverzeichnisse in
`%APPDATA%` oder `%LOCALAPPDATA%` mehr angelegt.

## 1. Vorher prüfen: Ist das Funkgerät da?

Das Funkgerät muss per USB angeschlossen und eingeschaltet sein.
Windows muss zwei Dinge zeigen:

- **zwei serielle USB-Ports** (Silicon Labs CP210x, oft `... A` und `... B`)
- **USB Audio CODEC** als Soundkarte

Prüfen mit:

```bat
windows\diagnose.cmd
```

Erwartete Ausgabe (gekürzt):

```
== Funkgeraet (PnP) ==
IC-7100 ... A
IC-7100 ... B
USB Audio CODEC

== COM-Ports ==
  COM3  ... IC-7100 ... A
  COM4  ... IC-7100 ... B

== Audio ==
USB Audio CODEC
```

Steht dort **„KEIN USB-Funkgeraet erkannt“** und nur
`Kommunikationsanschluss (COM1)` bzw. `High Definition Audio Device`,
dann sieht Windows das Funkgerät nicht. Dann zuerst beheben:

- anderes USB-Kabel (kein reines Ladekabel)
- anderer USB-Port, kein Hub
- Funkgerät ein/aus
- Geräte-Manager: „Anschlüsse (COM & LPT)“ und „Audioeingänge und -ausgänge“
- ggf. CP210x-/USB-Audio-Treiber installieren

Ohne diese Geräte ist kein PTT und kein HF-Betrieb möglich.

## 2. Setup starten

```bat
windows\setup.cmd
```

Das Setup:

1. prüft Windows 64 Bit und Internet
2. installiert bei Bedarf **Python 3.12** von python.org (benutzerweit)
3. installiert bei Bedarf **Textual** per pip
4. lädt bei Bedarf das offizielle **Mercury-ZIP** von GitHub
5. erkennt Funkgerät, Soundkarten und COM-Ports
6. schlägt USB-Audio und USB-COM vor
7. schreibt `etc\mercury.ini`
8. testet PTT eine Sekunde (`mercury -Q`)
9. startet Mercury und prüft Port 8300
10. fragt das Rufzeichen und schreibt `etc\gnos.ini`

## 2a. Funkgerät bestimmen

Das Setup erkennt standardmäßig:

| Modell | Hamlib | Baud |
|---|---:|---:|
| Icom IC-7100 | 3070 | 19200 |
| Icom IC-7300 | 3073 | 115200 |
| Icom IC-7610 | 3078 | 115200 |
| Icom IC-705 | 3085 | 115200 |

Erkennung erfolgt über die Windows-PnP-Gerätenamen. Wird keines der
Modelle erkannt, fragt das Setup:

```
1) IC-7100 (Hamlib 3070)
2) IC-7300 (Hamlib 3073)
3) IC-7610 (Hamlib 3078)
4) IC-705  (Hamlib 3085)
5) anderes Icom-Modell
6) anderes Funkgeraet (Hamlib-Nummer)
```

Bei 5/6 wird die Hamlib-Nummer und die Baudrate explizit abgefragt.

Ohne Rückfrage (z. B. `-Yes`) muss das Modell vorgegeben werden:

```bat
windows\setup.cmd -Callsign DL4QB-1 -HamlibModel 3070 -Yes
```

`-HamlibModel` und `-HamlibBaud` überschreiben die Erkennung.

Standard-PTT-Methode ist **Hamlib/CAT**. Seriell RTS/DTR ist optional.
Bei Hamlib heißt der COM-Port „CAT/CI-V-COM-Port“; beim IC-7100 ist das
der A-Port. Für serielle PTT wird der B-Port verwendet.

## 3. PTT-Test

Bei der Frage

```
Hat das Funkgeraet getastet? [J/N]
```

muss das Funkgerät tatsächlich senden. Wenn nicht:

- `l` = andere Leitung testen (`rts`/`dtr`)
- `p` = anderen COM-Port wählen
- `a` = abbrechen

Nach vier Fehlversuchen oder mit `-Yes` bricht das Setup ab. Es wird
**nicht** einfach weiter installiert.

Beim IC-7100:

- PTT ist der **zweite** USB-Port (`... B`), nicht CAT (`... A`)
- im Funkgerät: `SET > Connectors > USB SEND` = **USB(B) RTS**
- Leitung im Setup: `rts`
- CAT/CI-V wird für gnos-ng nicht benötigt

## 4. Mercury-Konfiguration

Das Setup schreibt:

```
etc\mercury.ini
```

Wichtige Werte:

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

gnos-ng verbindet sich nur über TCP mit Mercury. Audio und PTT macht
Mercury.

## 4a. Mail-Gateway (`[smtp] gateway`)

Das Setup schreibt `[smtp] gateway = DB0SEP-2` – auch mit `-NoBbs`. Der
Schlüssel ist kein BBS-Schalter: Er nennt die Station, an die gnos-ng
**nicht zustellbare** Mail gibt (Rückfall-Weiterleitung, wenn `via` leer
ist). Mit `-NoBbs` bleibt die eigene Mailbox also aus, das Gateway aber
gesetzt.

Soll keine Weiterleitung erfolgen (z. B. im Test oder bei eigener
Zustellung), in `etc\gnos.ini` leer setzen:

```ini
[smtp]
gateway =
```

Danach gnos-ng neu starten. `-NoBbs` ändert nur Forwarder und BBS-Angebot,
nicht diesen Wert.

## 4b. Firewall-Regeln

Das Setup legt in einem Admin-Schritt zwei Regeln an, sofern die
Einrichtung sie braucht:

- **gnos-ng MeshCom UDP 1799** – erlaubt eingehendes UDP 1799 für das
  portable Python (nur mit MeshCom).
- **gnos-ng Mercury local only** – blockiert eingehende Verbindungen zu
  `mercury.exe`. gnos-ng spricht Mercury nur über 127.0.0.1 an; Loopback
  filtert die Windows-Firewall nicht. Die Regel verhindert den
  Sicherheitshinweis beim ersten Mercury-Start.

Vor dem Anlegen liest das Setup die vorhandenen Regeln gleichen Namens und
ersetzt **nur** Regeln, deren Programmpfad zu dieser Installation oder zu
der gerade übernommenen Installation gehört (Löschung mit `program=`).
Regeln anderer, parallel genutzter Installationen bleiben unangetastet.
Braucht die Einrichtung weder MeshCom noch Mercury (z. B. `Ports = vhf`),
wird nichts angelegt und nichts Fremdes gelöscht.

Mehrere portable Installationen können damit nebeneinander bestehen.
Konsole und GUI nutzen dieselbe Funktion. Gehen Regeln verloren, im
jeweiligen Programmordner `Setup.exe` erneut ausführen (bei einer
bestehenden Installation „Übernahme“ wählen).

## 5. Starten

```bat
windows\start.cmd
```

oder die optionale Desktop-Verknüpfung.

Das Startskript startet Mercury mit der erzeugten Konfiguration, startet
gnos-ng mit der Textual-Oberfläche und beendet Mercury beim Verlassen,
wenn es selbst gestartet wurde.

## 5a. Update auf eine neue Version

Für eine neue Version:

1. Neue ZIP herunterladen und **irgendwo** entpacken.
2. Darin `windows\update.cmd` starten.

Das Update:

- beendet laufendes gnos-ng und Mercury,
- sichert den alten Programmordner,
- kopiert die neuen Programmdateien in die bestehende Installation,
- aktualisiert Textual,
- lässt `etc\`, `mercury\` und `var\` unverändert,
- prüft die neue Version.

Die Konfiguration, Mailbox, MHeard und Logs bleiben also erhalten.
Mercury wird bewusst **nicht** automatisch ersetzt; dafür
`windows\setup.cmd` erneut ausführen.

Wenn keine bestehende Installation gefunden wird, meldet das Update das
und verweist auf `setup.cmd`.

**Umstieg von einer älteren AppData-Version:** Nach dem Update einmal
`windows\setup.cmd` ausführen. Es übernimmt Mailbox, MHeard, empfangene
Dateien und Mercury in das neue portable Layout (`etc`, `var`, `mercury`).
Danach liegen keine gnos-Daten mehr in `%APPDATA%`/`%LOCALAPPDATA%`.

## 6. Optionen

```bat
windows\setup.cmd -Callsign DL4QB-1
windows\setup.cmd -Callsign DL4QB-1 -Yes
windows\setup.cmd -SkipPttTest
windows\setup.cmd -MercuryExe "C:\Pfad\mercury.exe"
```

`-Yes` bestätigt Rückfragen, verlangt aber `-Callsign`. `-SkipPttTest`
überspringt nur den Sendetest; die Konfiguration wird trotzdem geprüft.

## 7. Wenn etwas nicht geht

```bat
windows\diagnose.cmd
```

Zeigt System, PnP-Geräte, COM-Ports, Audio, Python, Textual, Mercury,
Port 8300, Konfigurationen und die letzten Logs. Es wird nichts geändert.

Logs:

```
var\mercury.err.log
var\mercury.out.log
var\gnos.log
var\mercury-devices.txt
```

## 8. VirtualBox-VM

Wird gnos-ng in einer Windows-VM betrieben, sieht Windows nur die
virtuelle Soundkarte (`High Definition Audio Device`) und die
durchgereichte serielle Schnittstelle (`COM1`). Das ist normal.

Wichtig:

- **Audio** wird von VirtualBox über den Host geleitet. Der Host-Eingang
  und -Ausgang müssen auf den `USB Audio CODEC` des Funkgeraets zeigen.
- **PTT** läuft in diesem Fall über **Hamlib/CAT** auf COM1
  (IC-7100: Modell 3070, 19200 Bd), nicht über RTS/DTR.
- Das Setup erkennt VirtualBox und schlaegt diese Variante vor.
- **Direwolf in der VM:** Das Host-Audio wird über VirtualBox/PipeWire
  geleitet und ist um mehrere hundert Millisekunden verzögert; die PTT über
  COM2 DTR ist sofort da. `TXDELAY 30` bedeutet 300 ms (Direwolf zählt in
  10-ms-Einheiten). Damit beginnt die Aussendung zu früh; bei der Gegenstelle
  kam nichts an. Das Setup schreibt in einer VM deshalb `TXDELAY 60` (600 ms)
  und `TXTAIL 50` (500 ms), sonst `TXDELAY 60` (600 ms) und `TXTAIL 10`
  (100 ms) (`etc\direwolf.conf`, `windows\setup-common.ps1`). Gemessen am
  IC-9700 in der VM: 50/50 und 60/50 vollständig, `TXDELAY 40` (400 ms) und
  `TXTAIL 30` (300 ms) mit Verlusten.
- **Lautstaerke:** Den Sender nicht uebersteuern. Am IC-9700 begrenzte er in
  der VM ab etwa 25 % Host-Lautstaerke; 20 % sind dort richtig.

Host pruefen (Linux):

```bash
pactl get-default-source
pactl get-default-sink
pactl list source-outputs | grep -A6 "VirtualBox"
pactl list sink-inputs   | grep -A6 "VirtualBox"
lsusb | grep -E "08bb:2901|10c4:ea60"
```

Erwartet: VirtualBox haengt an der USB-Quelle/-Ziel des Codec
(z. B. `alsa_input.usb-Burr-Brown...` und `alsa_output.usb-Burr-Brown...`),
und `lsusb` zeigt `08bb:2901` (PCM2901) sowie die beiden CP210x-Ports.

### Geprüfte Konfiguration (Windows10-Klon)

- VirtualBox UART1 -> Host `/dev/ttyUSB1` = IC-7100 **A/CAT**
- PTT: Hamlib Modell 3070, 19200 Bd, COM1
- Audio: Windows sieht `High Definition Audio Device` (virtuell);
  VirtualBox hängt auf dem Host an
  `alsa_input.usb-Burr-Brown...` und `alsa_output.usb-Burr-Brown...`

- Host-USB: `08bb:2901` (PCM2901) und zwei `10c4:ea60` (CP210x)

Damit ist das Audio der IC-7100-Codec, nicht das interne Mikrofon des
Hosts und nicht eine zusätzliche Windows-Soundkarte.

`controlvm audioin on` gilt nur zur Laufzeit. Für dauerhaft:
VM-Einstellungen -> Audio -> Audioeingang aktivieren, oder bei
ausgeschalteter VM `VBoxManage modifyvm ... --audioin on`.

Fuer dauerhaften USB-Durchgriff statt Host-Audio:

- VirtualBox-USB-Controller aktivieren
- Benutzer in `vboxusers`
- Filter fuer `08bb:2901` und `10c4:ea60`
- danach `windows\diagnose.cmd`: zwei CP210x + USB Audio CODEC

## 8a. Alles entfernen

```
remove.cmd
```

Entfernt:

- alle Programm-, Konfigurations- und Datendateien im Projektordner
  (`gnos_ng`, `etc`, `var`, `mercury`, Tests, Doku usw.)
- alte `%APPDATA%\gnos-ng`- und `%LOCALAPPDATA%\gnos-ng`-Reste
- Desktop- und Startmenü-Verknüpfungen
- laufende gnos-ng-/Mercury-Prozesse

Danach gibt `remove.cmd` auf der Kommandozeile den vollständigen Pfad
aus und fordert auf, den verbliebenen Ordner selbst zu löschen. Ein
Explorer-Fenster wird **nicht** geöffnet:

```
Bitte loeschen Sie jetzt im Explorer den Ordner:
  C:\gnos\gnos-ng-windows-0.9.x\gnos-ng
```

Das ist nötig, weil Windows ein Verzeichnis nicht löschen kann, in dem
noch eine Shell steht. Im Ordner verbleiben nur `remove.cmd` und
`windows\remove.ps1`; beide verschwinden mit dem Ordner. Das
`remove.cmd`-Fenster nach der Aufforderung schließen, dann im Explorer
löschen.

Optional:

- Textual (wird gefragt)
- Python: wird separat und **deutlich hervorgehoben** gefragt.
  Für die Deinstallation muss zweimal `J` eingegeben werden.
  `-Yes` entfernt Python nie automatisch.
  Das Skript versucht zuerst `winget`, danach den Registry-Uninstaller.
  Schlägt beides fehl, erscheint der manuelle Befehl
  `winget uninstall --id Python.Python.3.12 --exact`.

Danach ist der Rechner wieder bei null, ohne Python zwangsweise zu
entfernen.

## 9. Linux bleibt unberührt

Die Windows-Dateien liegen ausschließlich unter `windows/`. Das
Linux-Paket enthält sie nicht.
