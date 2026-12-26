<!-- setup-stand: 0.47.81 fcfbc48a8c -->
# gnos-ng Handbuch: Setup für Linux

**Setup Linux** · gnos-ng Version __VERSION__ · für Einsteiger

Dieses Handbuch führt dich Schritt für Schritt durch die erste Einrichtung
(Installation) und das Aktualisieren (Upgrade) von **gnos-ng** auf einem
Linux-Computer oder Raspberry Pi. Es setzt keinerlei Linux-Vorkenntnisse
voraus: Alle Arbeitsschritte im Terminal, alle Fachbegriffe und jede Frage
des Einrichtungsprogramms werden an Ort und Stelle einfach erklärt.

Die Ausgaben und Fragen von `setup.sh` im Terminal sind auf **Englisch**. Im
Handbuch stehen alle englischen Fragen und Meldungen exakt so, wie du sie auf
dem Bildschirm siehst, gefolgt von der deutschen Erklärung.

---

## 1. Voraussetzungen und Paket

Bevor du beginnst, prüfe kurz, ob dein Linux-Rechner (oder Raspberry Pi) und
dein Funkzubehör bereit sind.

### 1.1 Was du brauchst

- **Linux-System (Debian / Raspberry Pi OS / Ubuntu):**
    - Für den vollen Betrieb inklusive Kurzwelle (**Mercury**) benötigt
        `setup.sh` **Debian 13 (Trixie)** oder ein darauf basierendes
        **Raspberry Pi OS** (mit `libc6` 2.38 oder neuer).
    - Reiner **UKW/UHF-Betrieb (Direwolf)** sowie **MeshCom only** und
        **Hamnet only** laufen auch auf **Debian 12**.
    - Unterstützte Prozessor-Architekturen sind **64-Bit ARM (`arm64`)** (z. B.
        Raspberry Pi 4 oder 5 mit 64-Bit-OS) und **64-Bit PC (`amd64`)**. Auf
        anderen Architekturen erscheint nur eine Warnung.
- **Python 3.9 oder neuer:** Mit den Standardmodulen `sqlite3` und `curses`.
    Auf aktuellen Linux-Systemen ist Python bereits vorhanden; fehlt etwas,
    kann `setup.sh` es per `apt` nachinstallieren.
- **Freier Speicherplatz:** Im persönlichen Ordner (`$HOME`) sollten
    mindestens **100 MB** freier Speicherplatz vorhanden sein (für Konfiguration,
    Datenbank, Logdateien und empfangene Dateien).
- **Internetzugang:** Erforderlich, um fehlende Systempakete per `apt` und bei
    Kurzwelle das Software-Modem **Mercury** aus dem offiziellen
    HERMES-Repository (`debian.hermes.radio`) herunterzuladen.
- **Benutzerrechte (`sudo` und Gruppen `dialout`, `audio`):**
    - Starte `setup.sh` immer als **normaler Benutzer** (niemals als `root`
        oder mit `sudo ./setup.sh`). Das Skript fragt selbst per `sudo` nach
        deinem Passwort, wenn Systempakete oder Dienste eingerichtet werden.
    - Für den Zugriff auf USB-Funkgeräte und USB-Soundkarten muss dein Benutzer
        Mitglied der Gruppen **`dialout`** und **`audio`** sein. Fehlt eine
        Gruppe, trägt `setup.sh` sie nach deiner Bestätigung automatisch ein.
- **Funkgerät per USB (für den Funkbetrieb):** Schließe dein Funkgerät vor
    dem Start von `setup.sh` mit einem USB-Datenkabel direkt an den Computer
    an (auf dem Raspberry Pi möglichst ohne passiven USB-Hub) und schalte es
    ein. Es benötigt eine eingebaute oder externe USB-Soundkarte sowie in der
    Regel eine serielle Schnittstelle (`/dev/ttyUSB...` oder `/dev/ttyACM...`)
    für die Gerätesteuerung (**CAT** = Computer-Aided Transceiver, bei Icom
    **CI-V** genannt) und die Sendertastung (**PTT** = Push-To-Talk).
- **Eigener MeshCom-Knoten (optional):** **MeshCom** ist ein
    LoRa-Funknetz auf 433 MHz für Textnachrichten und Abholhinweise. Wenn du
    einen eigenen MeshCom-Knoten im Heimnetz betreibst, halte seine
    IP-Adresse und sein Rufzeichen bereit. Am Knoten muss die Weiterleitung
    **EXTUDP** auf die IP-Adresse dieses Linux-Rechners zeigen.
- **HAMNET-Zugang (optional):** Das **HAMNET** ist ein schnelles Datennetz im
    Amateurfunk auf Basis von TCP/IP. Wenn du über ein HAMNET-VPN oder direkt
    im Heimnetz Zugang zur zentralen Station hast, kannst du gnos-ng auch
    darüber verbinden. Ein **HAMNET-Schlüssel ist derzeit nicht nötig**: Die
    zentrale Station nimmt dein Rufzeichen ohne Schlüssel an. Nur falls der
    Betreiber eines Servers die Schlüsselpflicht eingeschaltet hat
    (`require_key = yes`), brauchst du einen persönlichen Schlüssel vom Sysop;
    du kannst ihn auch später noch nachtragen.

### 1.2 Was ist ohne Funkgerät möglich?

Du kannst gnos-ng auch auf einem Linux-Rechner oder Raspberry Pi ohne
angeschlossenes Funkgerät nutzen. Das Setup bietet dafür zwei Betriebsarten an:

> <span style="font-size: 0.92em">**Hinweis zu „MeshCom only“:** Der **volle Funktionsumfang** von gnos-ng – Postfach, Mailbox/BBS, Rundrufe, Convers, Dateien/Medien und die vollständige Mailzustellung – steht mit einer **UKW- oder HAMNET-Verbindung (auch HAMNET per VPN)** zur Verfügung. In diesem Zusammenspiel ist **MeshCom hervorragend integriert**. Wer gnos-ng nur mit MeshCom betreibt, sollte sich bewusst sein, dass in dieser Betriebsart nur ein eingeschränkter Teil der Funktionen verfügbar ist; der volle Funktionsumfang setzt eine UKW- oder HAMNET-Anbindung voraus.</span>

- **MeshCom only:** Du verbindest gnos-ng ausschließlich mit deinem eigenen
    MeshCom-Knoten im Heimnetz. Du brauchst kein Funkgerät, keine Soundkarte
    und kein Kurzwellen-Modem (Mercury). Die Oberfläche ist sichtbar; der volle
    Funktionsumfang steht erst mit UKW- oder HAMNET-Verbindung zur Verfügung
    (siehe Hinweis oben).
- **Hamnet only:** Du verbindest gnos-ng über TCP/IP (HAMNET) direkt mit der
    zentralen Station. Damit nutzt du Mail, Mailbox, Convers und Rundrufe
    genau wie über Funk – nur eben über das Datennetz. Optional kannst du
    zusätzlich deinen MeshCom-Knoten einbinden.

### 1.3 Woher kommt das Paket und was wird installiert?

Für Linux wird gnos-ng als gepacktes Archiv im `.tar.gz`-Format ausgeliefert:

`gnos-ng-install-<version>.tar.gz`

Im Archiv enthalten sind das Programm selbst (`gnos_ng/`), das
Einrichtungsskript `setup.sh`, das Dienst-Skript `gnos-service.sh` sowie die
Kurzanleitung `LOS-GEHTS.txt`. **Mercury** ist im Linux-Paket nicht direkt
enthalten, sondern wird bei Bedarf durch `setup.sh` automatisch aus dem
offiziellen HERMES-apt-Repository installiert.

Je nach gewählter Betriebsart richtet `setup.sh` folgende Bestandteile ein:

- **Systempakete (per `apt`):** `python3`, `wget`, `gnupg`, `alsa-utils`,
    `libhamlib-utils`, `iproute2`, `procps`, `systemd`, `gawk`,
    `ca-certificates`, optional `python3-textual` (für die moderne
    Terminal-Ansicht), `libnss3-tools` (`certutil` für das Browser-Zertifikat)
    sowie bei `--service` zusätzlich `tmux`.
- **Modems:** **Direwolf** (per `apt`, für UKW/UHF Packet Radio mit AX.25 und
    FX.25) und/oder **Mercury** (über `debian.hermes.radio`, für Kurzwelle).
- **Systemdienste (`systemd`):**
    - `rigctld-gnos.service`: Hintergrunddienst für die Funkgerätesteuerung
        (CAT/PTT), sofern ein Funkgerät per CAT angebunden ist und kein fremder
        `rigctld` mitbenutzt wird.
    - `gnos-ng.service`: Optionaler Systemdienst zum automatischen Starten beim
        Hochfahren (über `--service` oder `./gnos-service.sh enable`).
- **Speicherorte auf deinem Rechner:**
    - Programmordner (z. B. `~/gnos-ng`): `start.sh`, `gnos-service.sh`,
        `setup-debug.log`
    - Konfiguration: `~/.config/gnos-ng/gnos.ini`,
        `~/.config/gnos-ng/direwolf.conf` (bei UKW),
        `~/.config/mercury/mercury-gnos.ini` (bei Kurzwelle)
    - Daten (Mailbox, MHeard, empfangene Dateien): `~/.local/share/gnos-ng/`
    - Protokolle (Logs): `~/.local/state/gnos-ng/`

---

## 2. Paket holen, entpacken und Setup starten

Wenn du noch nie mit einem Linux-Terminal gearbeitet hast, folge einfach genau
diesen Schritten.

### 2.1 Terminal öffnen und Archiv entpacken

1. **Terminal öffnen:**
    - Auf dem **Raspberry Pi** klickst du oben links in der Leiste auf das
        schwarze Symbol mit `>_` (**Terminal**).
    - Unter **Debian oder Ubuntu** drückst du die Tastenkombination
        `Strg + Alt + T` oder öffnest das Anwendungsmenü und suchst nach
        **Terminal**.
2. **In den Download-Ordner wechseln:** Tippe folgenden Befehl ein und drücke
    die Eingabetaste (`Enter`):
    ```bash
    cd ~/Downloads
    ```
    *(Mit `ls` kannst du dir anzeigen lassen, welche Dateien im Ordner liegen,
    z. B. `gnos-ng-install-0.47.22.tar.gz`.)*
3. **Archiv entpacken:** Entpacke das Archiv mit `tar`:
    ```bash
    tar -xzf gnos-ng-install-*.tar.gz
    ```
    Dadurch entsteht ein neuer Unterordner `gnos-ng-install`.
4. **In den festen Programmordner verschieben (empfohlen):** Damit dein
    gnos-Ordner immer einen kurzen, eindeutigen Namen hat, verschiebe ihn in
    dein persönliches Verzeichnis (`~` steht für deinen Home-Ordner, z. B.
    `/home/pi`):
    ```bash
    mv gnos-ng-install ~/gnos-ng
    ```
    *(Falls du ein **Upgrade** einer bereits vorhandenen Installation unter
    `~/gnos-ng` machen möchtest, überschreibe den alten Ordner **nicht**!
    Entpacke das neue Paket stattdessen in einen eigenen Ordner wie
    `~/gnos-ng-neu` und starte `setup.sh` von dort – Details dazu in
    Kapitel 4.1.)*
5. **In den Programmordner wechseln:**
    ```bash
    cd ~/gnos-ng
    ```

### 2.2 Setup starten (und optionale Startschalter)

Starte das Einrichtungsprogramm als normaler Benutzer (ohne `sudo`):

```bash
./setup.sh
```

Wenn du vorab nur prüfen möchtest, ob alle Systemvoraussetzungen erfüllt sind,
ohne dass etwas installiert oder verändert wird, nutze:

```bash
./setup.sh --check-only
```

#### Übersicht aller Startoptionen (`./setup.sh --help`)

Im Normalfall reicht `./setup.sh` ohne Zusätze, weil dich das Skript durch
alle Fragen führt. Für automatisierte Abläufe oder Sonderfälle kennt
`setup.sh` folgende Schalter:

- **Betriebsart:**
    - `--full` / `--with-radio`: Vollinstallation mit Funkgerät (und ggf.
        Mercury/Direwolf).
    - `--meshcom-client` / `--mesh-only`: Nur MeshCom-Client (kein Funkgerät,
        kein Mercury, kein `rigctld`, kein PTT-Test).
    - `--hamnet-only`: Kein Funkgerät; Verbindung über HAMNET (TCP/IP) zur
        zentralen Station (MeshCom optional).
- **Funk-Ports und AX.25:**
    - `--ports MODE`: Funk-Ports wählen: `hf` (Mercury, Standard), `vhf`
        (Direwolf), `both` (zwei Funkgeräte) oder `auto` (ein Funkgerät, CAT
        wählt das Modem anhand der Frequenz).
    - `--ax25-baud BAUD`: AX.25-Geschwindigkeit für Direwolf: `2400` (QPSK,
        Standard) oder `1200` (AFSK); beide immer mit FX.25.
- **Station und MeshCom:**
    - `--callsign CALL`: Eigenes Rufzeichen mit SSID (z. B. `DL1ABC-1`).
    - `--node-ip IP`: IP-Adresse deines eigenen MeshCom-Knotens (`EXTUDP`).
    - `--node-call CALL`: Rufzeichen deines eigenen MeshCom-Knotens.
    - `--node-port PORT`: Lokaler UDP-Empfangsport für MeshCom (Standard
        `1799`).
- **HAMNET:**
    - `--hamnet` / `--no-hamnet`: Zusätzlichen HAMNET-Port einrichten bzw.
        weglassen.
    - `--hamnet-host HOST`: Adresse der zentralen Station (Standard
        `dl4qb.ikev2.hamnet.cloud`).
    - `--hamnet-port PORT`: TCP-Port der zentralen Station (Standard `8093`).
    - `--hamnet-key KEY`: HAMNET-Schlüssel (optional; nur falls der Server einen verlangt).
- **Funkgerät, Audio und PTT:**
    - `--serial DEVICE`: CAT-Schnittstelle, z. B. `/dev/ttyUSB0`.
    - `--baud BAUD`: CAT-Baudrate (Standard `19200`).
    - `--rig-model NUM`: Hamlib-Modellnummer (Standard `3070` = Icom IC-7100;
        weitere Beispiele: `2037` Kenwood TS-590SG, `1035` Yaesu FT-991). Alle
        Nummern zeigt `rigctl -l`.
    - `--audio DEVICE`: ALSA-Soundkarte, z. B. `plughw:CARD=CODEC,DEV=0`.
    - `--ptt-test` / `--skip-ptt-test`: PTT-Test am Ende ausführen (Standard,
        sendet 1 Sekunde) oder überspringen.
- **Weboberfläche und Anzeige:**
    - `--web`: Weboberfläche nur lokal auf diesem Rechner (`127.0.0.1`).
    - `--web-lan`: Weboberfläche auch im Heimnetz (`0.0.0.0`, Standard).
    - `--no-web`: Keine Weboberfläche.
    - `--with-textual` / `--skip-textual`: Moderne Textual-Oberfläche
        installieren bzw. weglassen (`curses` bleibt aktiv).
    - `--monitor` / `--no-monitor`: Log-Fenster unter dem Trennstrich im
        Terminal anzeigen oder ausblenden.
- **Systemdienst, Upgrade und Prüfung:**
    - `--service` / `--no-service`: `gnos-ng` als `systemd`-Dienst (mit
        `tmux`) einrichten, aktivieren und starten (Standard: `--no-service`).
    - `--upgrade [PFAD]`: Bestehende Installation aktualisieren (Konfiguration
        und Daten bleiben erhalten).
    - `--fresh`: Upgrade-Erkennung überspringen und komplett neu einrichten
        (sichert vorhandene Ordner unter `~/.config/gnos-ng`,
        `~/.local/share/gnos-ng`, `~/.local/state/gnos-ng` und
        `~/.cache/gnos-ng` als `.bak` und leert die aktiven Pfade).
    - `--yes` / `-y`: Alle Fragen mit dem Standardwert beantworten.
    - `--check-only`: Nur Voraussetzungen prüfen, nichts installieren.
    - `-h` / `--help`: Hilfe anzeigen.
- **Experten-Optionen (normalerweise nicht nötig):**
    - `--bbs CALL` (Standard `DB0SEP-2`), `--bbs-hf CALL` (Standard
        `DL4QB-2`), `--bbs-node CALL` (Standard `DB0SEP-12`), `--no-bbs`
        (Mail nicht generell über die BBS leiten).

---

## 3. Setup Schritt für Schritt

Im Hauptweg (Szenario a) richten wir gnos-ng für ein **UKW/UHF-Funkgerät**
(Beispiel: Icom IC-9700 mit `2400 Bd`), optionalen **MeshCom-Knoten** und
**Weboberfläche im Heimnetz** ein. Danach zeigen die Abschnitte 3.10 bis 3.12
alle Abweichungen für **Kurzwelle (Mercury)**, **Hamnet only** und
**MeshCom only**.

> **Hinweis zu Beispieldaten:** Rufzeichen wie `DL1ABC-2`, `DL1ABC-1`,
> IP-Adressen wie `192.168.1.50` und der HAMNET-Schlüssel `EXAMPLE-KEY` in den
> folgenden Abbildungen sind reine **Beispieldaten**. Trage dort immer deine
> eigenen Werte ein.

### 3.1 Installationsart wählen

![Auswahl der Installationsart in setup.sh](images/S_01_linux_installationsart.png)

Oben zeigt das Terminal das Arbeitsverzeichnis (`Directory`), das erkannte
System (`System`) und die Architektur (`Architecture`). Darunter fragt
`setup.sh` nach der gewünschten Betriebsart (`Installation type`):

- `1) MeshCom only (no radio, no Mercury)`
- ① `2) Full: radio (VHF/UHF and/or HF) and MeshCom`
- `3) Hamnet only: no radio interface - connect to the central station over HAMNET (TCP/IP) as if by radio (mail, mailbox, convers, broadcasts)`

- **Was tun?** Gib bei ② **`Choice [1/2/3, default 2]:`** die Zahl **`2`**
    ein (oder drücke `Enter`, wenn ein Funkgerät erkannt wurde) für eine
    Vollinstallation mit Funkgerät.
    - *(Wurde kein Funkgerät per USB erkannt, lautet die Abfrage
        `Choice [1/2/3, default 1]:` und schlägt `1` vor.)*
- **Warum nötig?** Damit weiß das Setup, ob es Treiber/Modems für ein Funkgerät
    einrichten muss oder ob du nur über MeshCom bzw. HAMNET arbeitest.
- **Pflicht / Standard:** Pflichtauswahl (`1`, `2` oder `3`). Standard ist `2`,
    wenn ein Funkgerät erkannt wurde, sonst `1`.

#### Mögliche Systemprüfungen und Bestätigungen direkt danach

Unter `==> Checking requirements` prüft `setup.sh` dein System. Je nach
Zustand deines Rechners können hier folgende Rückfragen erscheinen:

- **Fehlende Systempakete:** Fehlt eines der benötigten Werkzeuge (`wget`,
    `gpg`, `arecord`, `rigctl`, `ss`, `pgrep` usw.), listet `setup.sh` sie
    unter `Missing requirements:` auf und fragt:
    `Install these packages now via apt? [Y/n]`
    - Bestätige mit `Enter` (oder `y`), und gib bei Aufforderung dein
        `sudo`-Passwort ein.
- **Textual-Oberfläche:** Ist `python3-textual` noch nicht installiert (und
    nicht zu alt für gnos-ng), fragt das Setup:
    `Install the modern Textual screen (python3-textual)? [Y/n]`
    - Bestätige mit `Enter` für die moderne Terminal-Ansicht, oder wähle `n`
        für den klassischen `curses`-Modus (für die Weboberfläche spielt das
        keine Rolle).
- **Linux-Version:** Läuft kein Debian 13 (Trixie) und soll Kurzwelle
    eingerichtet werden, warnt das Skript (`This setup is meant for Debian 13
    (Trixie).`) und fragt `Continue anyway? [Y/n]`.
- **Fehlende Rechte für USB/Audio (`dialout` / `audio`):**
    `Your user may not yet use the radio's USB ports (group ...).`
    `Add this permission now? [Y/n]`
    - Bestätige mit `Enter` (`y`). Das Setup trägt deinen Benutzer in die
        Gruppen `dialout` und `audio` ein und startet sich automatisch mit den
        neuen Rechten neu. *(Wichtig: Nach Abschluss des Setups musst du dich
        einmal ab- und wieder anmelden, damit auch das Desktop-Symbol die
        neuen Gruppenrechte hat.)*

### 3.2 Rufzeichen mit SSID eingeben

![Eingabe des eigenen Rufzeichens mit SSID in setup.sh](images/S_02_linux_rufzeichen.png)

- **Frage:** ① `Your callsign with SSID (e.g. DL1ABC-1):`
- **Was tun?** Trage dein eigenes Amateurfunkrufzeichen mit einem Bindestrich
    und einer Zahl (**SSID**) ein – im Bild steht als Beispiel `DL1ABC-2`.
- **Warum nötig?** Die **SSID** (Secondary Station Identifier, `0` bis `15`)
    unterscheidet mehrere Stationen oder Dienste unter demselben Rufzeichen.
- **Woher bekommt man die Info?** Dein eigenes Amateurfunkrufzeichen mit
    einer frei gewählten SSID (z. B. `-1`, `-2` oder `-4`).
- **Pflicht / Standard:** **Pflichtfeld.** Es gibt keinen Standardwert.
- **Typische Fehler und Lösung:**
    - Ungültiges Format (ohne Buchstaben/Ziffer oder ohne SSID): `Invalid
        callsign '...' (must contain letters and a digit, e.g. DL1ABC-1).`
    - SSID **`7`** verwendet: Die SSID **`7`** ist in gnos-ng für den
        persönlichen Postempfang reserviert (`<rufzeichen>-7`). Das Setup meldet
        `Enter an SSID (0-15); SSID 7 is reserved for mail.` – wähle eine
        andere Zahl zwischen `0` und `15` außer `7`.

> **Hinweis zum Mailserver (BBS):** Nach dem Rufzeichen zeigt das Setup die
> Zeile `Mail via BBS DB0SEP-2 (HF DL4QB-2, node DB0SEP-12)`. Diese
> Voreinstellung wird nicht abgefragt; bei Bedarf lässt sie sich später in
> `~/.config/gnos-ng/gnos.ini` (oder über Experten-Schalter) ändern.

#### Mögliche Abfragen vor der Funkgeräte-Suche

- **Laufendes gnos-ng:** Läuft bereits eine gnos-ng-Instanz, blockiert sie
    Soundkarte und Funkgerät. Das Setup fragt:
    `gnos is running at the moment; it holds the sound card and the radio.`
    `Close gnos now? [Y/n]`
    - Bestätige mit `Enter` (sofern gerade keine Aussendung läuft!).
- **Bereits laufender `rigctld` eines anderen Programms:** Erkennt das Setup
    einen fremden `rigctld` (z. B. von WSJT-X oder einem Logbuch), bietet es
    an, diesen gemeinsam zu nutzen:
    `Use the running rigctld ...? [Y/n]` bzw. `Use this rigctld for gnos? [Y/n]`
    - Das fremde Programm bleibt dabei unberührt.

### 3.3 Funkgerät und Funk-Ports wählen

![Auswahl der Funk-Ports für UKW/UHF in setup.sh](images/S_03_linux_funkgeraet_ports.png)

Im Abschnitt `==> Looking for the radio (CAT)` sucht `setup.sh` automatisch
nach angeschlossenen Icom- oder Yaesu-Geräten. Im Beispielbild wurde ein
`Icom IC-9700 via the USB cable, 145500 kHz` erkannt.

> **Hinweis für Icom IC-9700:** Prüft das Setup das Gerätemenü, weist es
> gegebenenfalls auf fehlende Menü-Einstellungen hin:
> - `DATA MOD is not USB. On the IC-9700: MENU > SET > Connectors > MOD Input > DATA MOD = USB` -> `Set DATA MOD to USB now? [Y/n]`
> - `USB SEND is OFF (needed only for PTT over a serial line)...`

Danach erscheint ① **`Radio ports:`** mit vier Auswahlmöglichkeiten:

- `1) HF only (Mercury) - shortwave, or SSB on VHF`
- `2) VHF/UHF only (Direwolf, AX.25 1200/2400 Bd)`
- `experts: 3) HF and VHF on two radios`
- ② `4) One radio for HF and VHF (CAT chooses the modem)`

- **Was tun?** Wähle bei `Choice [default 2]:` den gewünschten Betriebsweg:
    - Für **UKW/UHF Packet Radio** wähle **`2`** (Standard, wenn das erkannte
        Gerät auf einer Frequenz ab 30 MHz steht).
    - Für **Kurzwelle** wähle **`1`** (Standard, wenn eine Frequenz unter
        30 MHz erkannt wurde).
    - **`3` (`both`):** Für Fortgeschrittene mit **zwei** getrennten
        Funkgeräten und **zwei** Soundkarten (ein Gerät für Kurzwelle/Mercury,
        ein zweites für UKW/Direwolf).
    - **`4` (`auto`):** Für ein Kombigerät (z. B. IC-7100, IC-705, FT-991A),
        bei dem gnos-ng je nach eingestellter Frequenz automatisch zwischen
        Mercury (KW) und Direwolf (UKW) umschaltet.
- **Standard übernehmbar?** Ja, einfach `Enter` drücken, wenn der Vorschlag
    zur eingestellten Frequenz passt.

#### Sonderfälle: Fragen, die in den Standard-Bildern nicht vorkommen

Falls dein Funkgerät nicht automatisch per CAT erkannt wird (oder du ohne
CAT-Kabel bzw. mit zwei Geräten arbeitest), stellt `setup.sh` zusätzliche
Fragen:

1. **Funkgerät von Hand wählen** *(wenn kein Gerät automatisch per CAT
    geantwortet hat)*:
    Das Setup zeigt eine nummerierte Liste mit 14 gängigen Modellen (Icom
    IC-7100, IC-7300, IC-705, IC-9700, IC-7610, Yaesu FT-991/991A, FT-891,
    FT-710, FT-818, Kenwood TS-590S/SG, TS-890S, TS-2000, Xiegu G90) sowie
    `0) another radio or no CAT cable`:
    ```text
    Number [0]:
    Hamlib model number of your radio (empty = no CAT):
    CAT port (number, empty = no CAT):
    CAT baud rate [19200]:
    ```
    - Wähle die Nummer deines Geräts (oder `0` und gib die Hamlib-Nummer von
        `rigctl -l` ein). Lässt du die Modellnummer oder den CAT-Port leer,
        wechselt das Setup in den Modus **ohne CAT** (`NO_CAT=yes`, nur für
        UKW/UHF mit Direwolf möglich).
    - Die **CAT baud rate** (Standard `19200`) muss exakt mit dem Menü deines
        Funkgeräts übereinstimmen.

2. **PTT ohne CAT** *(nur bei UKW/UHF ohne CAT-Kabel)*:
    Wenn kein CAT-Kabel genutzt wird, fragt das Setup, wie der Sender getastet
    wird (serielle Schnittstellenliste plus `v) VOX`):
    ```text
    PTT [v/1]:
    PTT signal line (RTS/DTR) [RTS]:
    Test PTT now? The radio transmits for 1 second. [Y/n]
    Did the radio switch to transmit? [Y/n]
    ```
    - Wähle die Nummer der seriellen Schnittstelle und danach die Steuerleitung
        `RTS` oder `DTR` (oder `v` für VOX, z. B. bei einem SignaLink-Interface).
    - Bestätige beim PTT-Test nur, wenn eine Antenne oder ein Dummy-Load
        angeschlossen ist, und prüfe, ob die Sende-LED am Funkgerät kurz
        aufleuchtet.

3. **Zweites Gerät bei `--ports both` (Option 3):**
    Da Kurzwelle und UKW zwei getrennte Funkgeräte nutzen, fragt das Setup nach
    der zweiten Soundkarte und dem zweiten seriellen PTT-Anschluss:
    ```text
    ALSA device for VHF/Direwolf:
    VHF CAT/PTT device [/dev/ttyUSB1]:
    VHF PTT line (RTS/DTR) [RTS]:
    ```
    - Wichtig: Die beiden Ports müssen unterschiedliche Soundkarten und
        unterschiedliche serielle Schnittstellen verwenden.

### 3.4 AX.25-Geschwindigkeit wählen (nur bei UKW/UHF, Both oder Auto)

![Auswahl der AX.25-Geschwindigkeit für Direwolf in setup.sh](images/S_04_linux_ax25_baudrate.png)

- **Frage:** ① `AX.25 speed (Direwolf, always with FX.25); the other station needs the same:`
    - `1) 1200 Bd AFSK - classic packet stations`
    - ② `2) 2400 Bd QPSK - standard for gnos, about 1.7x faster`
    - `Choice [default 2]:`
- **Was tun?** Wähle **`2`** (Standard) für **2400 Bd QPSK**, sofern deine
    Gegenstationen ebenfalls gnos-ng mit 2400 Bd nutzen. Wähle `1` nur, wenn du
    klassische 1200-Bd-Packet-Stationen erreichen möchtest.
- **Warum nötig?** Beide Stationen auf dem Kanal müssen dieselbe
    Geschwindigkeit nutzen. Der Fehlerschutz **FX.25** (`FX25TX 16` / `-X 16`)
    ist immer aktiv und bleibt auch für klassische AX.25-Empfänger lesbar.
- **Pflicht / Standard:** Pflichtauswahl (`1` oder `2`), Standard ist **`2`**.

### 3.5 Eigenen MeshCom-Knoten einbinden (optional)

Unter `==> Your MeshCom node` kannst du deinen eigenen MeshCom-Knoten im
Heimnetz anbinden. Das Setup weist darauf hin, dass **EXTUDP** am Knoten auf
diesen Computer zeigen muss (ein Knoten liefert nur an eine IP-Adresse).

#### IP-Adresse des MeshCom-Knotens

![Eingabe der IP-Adresse des MeshCom-Knotens](images/S_05_linux_meshcom_ip.png)

- **Frage:** ① `IP of YOUR MeshCom node (Enter = no MeshCom, - = none):`
- **Was tun?** Gib die IP-Adresse deines **eigenen** MeshCom-Knotens im
    Heimnetz ein (im Bild ist `192.168.1.50` nur ein Beispiel). Möchtest du
    **kein** MeshCom nutzen, drücke einfach `Enter` (oder gib `-` ein).
- **Woher bekommt man die Info?** Aus der App/Weboberfläche deines
    MeshCom-Knotens oder aus der Geräteliste deines Routers.
- **Pflicht / Standard:** Im Vollbetrieb **optional** (`Enter` = kein MeshCom).

#### Rufzeichen des MeshCom-Knotens

![Eingabe des Rufzeichens des MeshCom-Knotens](images/S_06_linux_meshcom_rufzeichen.png)

*(Erscheint nur, wenn du eine IP-Adresse eingegeben hast.)*

- **Frage:** ① `Callsign of YOUR MeshCom node (e.g. DL1ABC-1):`
- **Was tun?** Trage das Rufzeichen deines **eigenen** MeshCom-Knotens ein
    (im Bild `DL1ABC-1` als Beispiel).
- **Pflicht / Standard:** **Pflicht**, sobald eine MeshCom-IP angegeben wurde.
- **Typischer Fehler:** Trage hier niemals das Rufzeichen der zentralen BBS
    (`DB0SEP-12`) ein – hier gehört ausschließlich dein eigener Knoten hin.

#### UDP-Empfangsport des MeshCom-Knotens

![Eingabe des UDP-Empfangsports für MeshCom](images/S_07_linux_meshcom_port.png)

*(Erscheint nur, wenn du eine IP-Adresse eingegeben hast.)*

- **Frage:** ① `UDP receive port for MeshCom node (default 1799; TX stays 1799) [1799]:`
- **Was tun?** Drücke einfach **`Enter`**, um den Standardport **`1799`** zu
    übernehmen.
- **Pflicht / Standard:** Pflicht (gültiger Port `1`–`65535`), Standard ist
    **`1799`**.

### 3.6 HAMNET-Port optional hinzufügen

![Abfrage zum Hinzufügen eines HAMNET-Ports](images/S_08_linux_hamnet_abfrage.png)

- **Frage:** ① `Add HAMNET port (central station over TCP/IP)? [y/N]`
- **Was tun?** Gib **`n`** ein (oder drücke `Enter`), wenn du nur über Funk
    und/oder MeshCom arbeitest. Gib **`y`** ein, wenn du zusätzlich eine
    HAMNET-Verbindung zur zentralen Station einrichten möchtest.
- **Pflicht / Standard:** Optional (`y`/`n`), Standard ist **`n`** (nein).

### 3.7 Paketinstallation und Soundkarte wählen

Danach installiert `setup.sh` automatisch die benötigten Audiopakete
(`alsa-utils`, `libhamlib-utils`) und je nach Port-Wahl **Direwolf** und/oder
**Mercury**:
- Fehlt **Direwolf**, fragt das Setup: `Install Direwolf via apt? [Y/n]` –
    bestätige mit `Enter` (`y`).

Anschließend testet `setup.sh` unter `==> Looking for the sound card` alle
gefundenen Soundkarten jeweils eine Sekunde lang (`Testing the sound cards (1
second each) ...`):

![Auswahl der Soundkarte des Funkgeräts in setup.sh](images/S_09_linux_soundkarte.png)

- **Anzeige:** ① zeigt den Namen der erkannten Funk-Soundkarte, z. B.
    `1) USB Audio CODEC (Icom IC-9700)` mit `test: signal OK
    [plughw:CARD=CODEC,DEV=0]`. Darunter stehen weitere Karten des Rechners
    (z. B. `2) bcm2835 Headphones`).
- **Frage:** ② `Sound card of the radio, Enter accepts the suggestion [1]:`
- **Was tun?** Prüfe, ob der Vorschlag in den eckigen Klammern (hier `[1]`)
    zu deinem Funkgerät passt (`USB Audio CODEC`), und drücke **`Enter`**
    (oder gib die passende Nummer ein).
- **Pflicht / Standard:** **Pflicht.** Standard ist die vorgeschlagene Nummer.
- **Typischer Fehler:** Wählst du versehentlich den internen Kopfhörer- oder
    HDMI-Ausgang des Rechners, kommt beim Funkgerät kein Audiosignal an.

#### Mögliche Abfrage zu System-Sounds (Desktop)

Erkennt `setup.sh`, dass der Linux-Desktop seine Systemtöne aktuell über die
Soundkarte des Funkgeräts ausgibt, warnt es dich:
`System sounds of this computer go to the radio's sound card - they would be transmitted.`
- Je nach System fragt es `Send system sounds to another output instead? [Y/n]`
    (leitet Systemtöne auf die normale PC-Soundkarte um) oder
    `Keep the desktop (system sounds, browser) away from the radio's sound card? [Y/n]`
    (blendet die Funk-Soundkarte für PipeWire/WirePlumber aus, während
    Direwolf/Mercury weiter direkt per ALSA darauf zugreifen). Bestätige mit
    `Enter` (`y`), damit keine Browser- oder Warntöne über Funk ausgesendet
    werden.

### 3.8 Weboberfläche und Passwort-Hinweis

Im Hintergrund richtet `setup.sh` nun `rigctld-gnos.service` (für CAT/PTT)
ein und schreibt die Direwolf-Konfiguration (`~/.config/gnos-ng/direwolf.conf`).
Danach fragt es unter `==> Web interface` nach der Erreichbarkeit der
Weboberfläche:

![Auswahl der Erreichbarkeit der Weboberfläche in setup.sh](images/S_10_linux_weboberflaeche.png)

- **Anzeige:**
    - `1 = only on this computer (https://127.0.0.1:8780)`
    - ① `2 = also in the home network (LAN); from outside only via VPN`
- **Frage:** ② `Web interface [2]:`
- **Was tun?** Wähle **`2`** (Standard, einfach `Enter` drücken), wenn du die
    Weboberfläche auch von einem anderen PC, Tablet oder Handy im Heimnetz
    öffnen möchtest. Wähle `1`, wenn der Zugriff nur direkt auf diesem Rechner
    erlaubt sein soll.
- **Sicherheitshinweis:** Greife von unterwegs **nur über ein VPN** auf dein
    Heimnetz zu, niemals über eine Portweiterleitung im Router.
- **Pflicht / Standard:** Pflicht (`1` oder `2`), Standard ist **`2`**.

Anschließend schreibt das Setup `~/.config/gnos-ng/gnos.ini`, erzeugt ein
selbst signiertes HTTPS-Zertifikat (und hinterlegt es nach Möglichkeit direkt
für Chrome/Chromium/Firefox) und zeigt bei aktivem LAN-Zugriff ggf. die
Heimnetz-Adresse sowie diesen Passwort-Hinweis:

![Hinweis auf das Standardpasswort admin beim ersten Web-Login](images/S_11_linux_web_passwort_hinweis.png)

- **Anzeige:** ① `Web password: default 'admin' - you must change it on first web login`
- **Was bedeutet das?** Bei einer Neuinstallation lautet das erste Passwort für
    die Weboberfläche **`admin`**. Beim allerersten Anmelden im Browser musst
    du es sofort in ein eigenes, sicheres Passwort ändern. Alternativ kannst
    du es schon im Terminal mit dem angezeigten Befehl `--web-passwd` setzen.

### 3.9 PTT-Test und Abschlussmeldung

Vor dem Abschluss führt `setup.sh` automatisch einen **1-Sekunden-PTT-Test**
durch (`==> PTT test (1 second transmission)`):
- `The radio is keyed briefly now.` -> schaltet den Sender kurz ein und prüft
    per CAT, ob er sendet (`PTT OK (during=1, after=0).`).
- **Wichtig:** Vor dem Start von `setup.sh` muss daher immer eine **Antenne
    oder ein Dummy-Load** am Funkgerät angeschlossen sein. (Mit
    `./setup.sh --skip-ptt-test` lässt sich der Test überspringen.)

Zum Schluss erscheint die Zusammenfassung unter `==> Done`:

![Abschlussmeldung von setup.sh bei UKW/UHF-Einrichtung](images/S_12_linux_abschluss.png)

- ① `Start gnos with the desktop icon "gnos-ng" (opens in the browser).` –
    Der normale Start erfolgt über das neue Desktop-Symbol (oder im Terminal
    über `./start.sh --terminal` zur Fehlersuche).
- Darunter listet die Übersicht alle eingerichteten Werte: `UI` (`Textual`
    oder `curses`), `MeshCom`, `Radio`, `Sound card`, `PTT`, `Radio ports`,
    `AX.25`, `BBS (mail)`, die Konfigurationspfade sowie `CAT service:
    rigctld-gnos.service (127.0.0.1:4532)`.
- ② `Note: on the first start the firewall may ask about telnet port 2323.
    Access is local only (127.0.0.1) on purpose.` – Der lokale Telnet-Port
    ist nur von diesem Rechner aus erreichbar.

---

### 3.10 Abweichungen bei Kurzwelle / Mercury (Szenario b)

Wenn du ein Kurzwellen-Funkgerät (im Beispiel ein Icom IC-7300 auf `7100 kHz`)
einrichtest, läuft das Setup fast genauso ab wie in Abschnitt 3.1–3.9. Folgende
drei Schritte unterscheiden sich:

1. **Vorgeschlagener Funk-Port (`1` statt `2`):**

![Auswahl HF only bei erkanntem Kurzwellen-Funkgerät](images/S_22_linux_funkgeraet_ports_hf.png)

- Unter ① **`Radio ports:`** erkennt das Setup an der Frequenz (`7100 kHz`),
    dass Kurzwelle eingestellt ist, und schlägt bei `Choice [default 1]:`
    automatisch **`1`** (**HF only (Mercury)**) vor.
- Die Frage nach der AX.25-Geschwindigkeit (Direwolf) entfällt anschließend,
    da für Kurzwelle ausschließlich **Mercury** genutzt wird.

2. **Mercury-Installation und Soundkarte:**

![Installation von Mercury aus dem HERMES-Repository und Soundkarten-Auswahl](images/S_27_linux_soundkarte.png)

- Vor der Soundkarten-Suche richtet `setup.sh` automatisch das offizielle
    HERMES-Repository ein (`==> Setting up the Mercury repository`), installiert
    `mercury`, `alsa-utils` und `libhamlib-utils` und zeigt die Version an
    (`==> Mercury version`).
- Danach wählst du wie gewohnt bei ①/② die Soundkarte des Kurzwellengeräts
    (z. B. `USB Audio CODEC (Icom IC-7300)`).

3. **Abschlussmeldung mit Mercury-Hinweisen:**

![Abschlussmeldung bei Kurzwellen-Einrichtung mit Mercury](images/S_29_linux_abschluss.png)

- In der Zusammenfassung stehen zusätzlich `Mercury config:
    /home/pi/.config/mercury/mercury-gnos.ini` sowie der Hinweis für künftige
    Mercury-Updates: `Mercury updates: sudo apt update && sudo apt upgrade`.
- Die Hinweise ① (Desktop-Symbol zum Starten) und ② (lokaler Telnet-Port)
    entsprechen der UKW-Einrichtung.

---

### 3.11 Abweichungen bei Hamnet only (Szenario c)

Wenn du bei der Installationsart (Abschnitt 3.1) **`3` (Hamnet only)** wählst,
entfallen alle Funkgeräte-, CAT-, Soundkarten- und PTT-Fragen. Stattdessen
erscheinen folgende Schritte:

1. **Optionales MeshCom überspringen (oder IP angeben):**

![Optionale MeshCom-Abfrage im Modus Hamnet only](images/S_32_linux_meshcom_ip_hamnetonly.png)

- Bei ① `IP of YOUR MeshCom node (Enter = no MeshCom, - = none):` kannst du
    deinen MeshCom-Knoten einbinden oder mit **`-`** (oder `Enter`)
    überspringen.

2. **Adresse der zentralen Station:**

![Eingabe der Adresse der zentralen HAMNET-Station](images/S_33_linux_hamnet_adresse.png)

- **Frage:** ① `Address of the central station [dl4qb.ikev2.hamnet.cloud]:`
- **Was tun?** Drücke **`Enter`**, um die voreingestellte Adresse
    `dl4qb.ikev2.hamnet.cloud` zu übernehmen, oder gib eine andere Adresse
    ein, falls dein Sysop dir eine genannt hat.
- **Standard übernehmbar?** Ja.

3. **TCP-Port der zentralen Station:**

![Eingabe des TCP-Ports der zentralen HAMNET-Station](images/S_34_linux_hamnet_port.png)

- **Frage:** ① `TCP port [8093]:`
- **Was tun?** Drücke **`Enter`**, um den Standardport **`8093`** zu
    übernehmen.

4. **HAMNET-Schlüssel (optional):**

![Eingabe des persönlichen HAMNET-Schlüssels](images/S_35_linux_hamnet_key.png)

- **Frage:** ① `HAMNET key (optional - only if the server requires one; empty = none):`
- **Was tun?** Drücke normalerweise einfach **`Enter`**: Die zentrale Station
    ist offen und braucht keinen Schlüssel. Nur wenn der Betreiber des Servers
    die Schlüsselpflicht eingeschaltet hat, gibst du deinen persönlichen
    Schlüssel ein (im Bild ist `EXAMPLE-KEY` nur eine Attrappe; bei der echten
    Eingabe bleiben die Zeichen aus Sicherheitsgründen unsichtbar).
- **Pflicht / Standard:** **Optional, Standard leer.** Einen Schlüssel kannst
    du später jederzeit in der Weboberfläche unter **Station → Funk-Ports &
    Modem** nachtragen.
- Danach prüft `setup.sh` die Verbindung zur zentralen Station – auch ohne
    Schlüssel – und meldet `HAMNET: the central station answers.` oder eine
    Warnung (`HAMNET not reachable.`).

Danach fragt das Setup nur noch nach der Weboberfläche (Abschnitt 3.8) und
beendet die Einrichtung.

---

### 3.12 Abweichungen bei MeshCom only (Szenario d)

> <span style="font-size: 0.92em">**Hinweis zu „MeshCom only“:** Der **volle Funktionsumfang** von gnos-ng – Postfach, Mailbox/BBS, Rundrufe, Convers, Dateien/Medien und die vollständige Mailzustellung – steht mit einer **UKW- oder HAMNET-Verbindung (auch HAMNET per VPN)** zur Verfügung. In diesem Zusammenspiel ist **MeshCom hervorragend integriert**. Wer gnos-ng nur mit MeshCom betreibt, sollte sich bewusst sein, dass in dieser Betriebsart nur ein eingeschränkter Teil der Funktionen verfügbar ist; der volle Funktionsumfang setzt eine UKW- oder HAMNET-Anbindung voraus.</span>

Wenn du bei der Installationsart (Abschnitt 3.1) **`1` (MeshCom only)**
wählst, gibt es ebenfalls keine Funkgeräte-, Soundkarten- oder HAMNET-Abfragen.
Einziger Unterschied bei der MeshCom-Einrichtung:

![Pflichteingabe der MeshCom-IP im Modus MeshCom only](images/S_42_linux_meshcom_ip.png)

- **Frage:** ① `IP of YOUR MeshCom node []:`
- **Was tun?** Gib hier die IP-Adresse deines eigenen MeshCom-Knotens ein (im
    Beispiel `192.168.1.50`).
- **Pflicht / Standard:** **Pflichtfeld** (darf nicht leer bleiben, weil
    MeshCom in dieser Betriebsart dein einziger Verbindungsweg ist).

Danach folgen wie gewohnt Knotens-Rufzeichen, UDP-Port `1799` und die Wahl der
Weboberfläche.

---

## 4. Upgrade und Neuinstallation über eine vorhandene Installation

### 4.1 Bestehende Installation aktualisieren (Upgrade, Szenario e)

Wenn du bereits eine frühere Version von gnos-ng auf deinem Linux-Rechner nutzt
und alle Einstellungen sowie Nachrichten behalten möchtest:

1. Entpacke das neue Paket (`gnos-ng-install-<version>.tar.gz`) in einen
    **neuen, separaten Ordner** (z. B. `~/gnos-ng-neu`, **nicht** in deinen
    bisherigen gnos-Ordner!).
2. Wechsle im Terminal in den neuen Ordner (`cd ~/gnos-ng-neu`) und starte
    `./setup.sh`.
3. `setup.sh` sucht automatisch nach vorhandenen Installationen (oder du gibst
    den alten Ordner direkt mit `./setup.sh --upgrade ~/gnos-ng` an).

![Upgrade-Abfrage beim Erkennen einer älteren gnos-ng-Installation](images/S_50_linux_upgrade_frage.png)

- **Frage:** ① `Found gnos-ng 0.40.0 in /home/pi/gnos-ng-alt. Upgrade to 0.47.22? [Y/n]`
- **Was tun?** Bestätige mit **`Enter`** oder **`y`**, um das Upgrade
    durchzuführen.
- **Hinweis bei laufendem gnos-ng:** Läuft der Systemdienst `gnos-ng.service`,
    fragt das Setup `gnos-ng.service is active. Stop it now and restart after
    upgrade? [Y/n]` und startet ihn danach automatisch wieder. Läuft gnos-ng
    im Hintergrund oder in `tmux`, fordert dich das Setup auf, es zuerst in
    der Weboberfläche über **gnos beenden** (**Quit gnos**) zu beenden (niemals
    während einer laufenden Aussendung!).
- **Hinweis bei mehreren Installationen:** Findet `setup.sh` mehr als eine
    Installation, bricht es sicherheitshalber ab (`Not sure which installation
    to upgrade. Re-run with the folder: ./setup.sh --upgrade <folder>`). Starte
    es dann mit dem genauen Pfad des Zielordners.

#### Abschluss des Upgrades

![Abschlussmeldung eines erfolgreichen Upgrades in setup.sh](images/S_51_linux_upgrade_ende.png)

- ① `Backup:` Vor dem Überschreiben erstellt das Setup automatisch ein
    komplettes Backup-Archiv im Elternordner
    (`gnos-ng-vor-upgrade-<version>-<datum>.tar.gz`).
- Alle Programmdateien werden aktualisiert, bestehende `gnos.ini`,
    `direwolf.conf`, `mercury-gnos.ini` sowie deine Mailbox- und
    MHeard-Daten bleiben erhalten und neue Konfigurationsschlüssel werden
    automatisch ergänzt.
- ② `==> Upgrade complete (...)` zeigt den erfolgreichen Abschluss an.

### 4.2 Neuinstallation über eine vorhandene Installation (Szenario f)

Wenn bereits alte gnos-ng-Daten im Benutzerverzeichnis liegen, du aber kein
Upgrade machst (oder `./setup.sh --fresh` verwendest), schützt `setup.sh`
deine Daten vor unbemerktem Verlust:

![Sicherheitsabfrage vor dem Zurücksetzen bestehender gnos-ng-Daten](images/S_60_linux_backup_frage.png)

- Das Setup listet die gefundenen Ordner auf (z. B.
    `/home/pi/.config/gnos-ng`, `~/.local/share/gnos-ng`,
    `~/.local/state/gnos-ng`, `~/.cache/gnos-ng`) und fragt:
    ① `Continue with fresh installation from scratch (back up old data to .bak and delete active data)? [y/N]`
- **Was tun?**
    - Drücke **`Enter`** (Standard **`n`**), um abzubrechen – dann bleibt
        alles unangetastet und du kannst stattdessen `./setup.sh --upgrade
        <ordner>` starten.
    - Gib **`y`** ein, wenn du wirklich komplett von vorn beginnen möchtest.
        Die alten Ordner werden dann automatisch nach `.bak` (z. B.
        `~/.config/gnos-ng.bak`) verschoben, und das Setup läuft wie eine
        frische Erstinstallation durch.

![Passwort-Hinweis nach einer frischen Neuinstallation über bestehende Daten](images/S_61_linux_web_passwort_hinweis.png)

- Da bei einer frischen Neuinstallation keine alte `gnos.ini` mehr aktiv
    ist, erscheint am Ende wie bei der Erstinstallation wieder der Hinweis ①
    `Web password: default 'admin' - you must change it on first web login`.

---

## 5. Nach dem Setup

Nach dem erfolgreichen Abschluss von `setup.sh` ist dein Linux-System
startklar:

- **Normaler Start (Desktop-Symbol oder Hintergrund):**
    - Auf deinem Desktop und im Anwendungsmenü liegt das Symbol **`gnos-ng`**.
        Ein Klick darauf startet gnos-ng im Hintergrund (bei Bedarf inklusive
        Mercury, Direwolf und `rigctld-gnos.service`) und öffnet direkt die
        Weboberfläche im Browser.
    - Alternativ kannst du im Terminal `./start.sh --background` ausführen.
    - Wenn du das Browserfenster schließt, läuft gnos-ng im Hintergrund weiter.
        Zum vollständigen Beenden klickst du in der Weboberfläche auf **gnos
        beenden** (**Quit gnos**).
- **Gruppenrechte aktivieren (`dialout` / `audio`):** Falls `setup.sh` deinen
    Benutzer während der Einrichtung neu zu `dialout` oder `audio` hinzugefügt
    hat, melde dich einmal vom Desktop ab und wieder an (oder starte den
    Rechner neu), damit auch das Desktop-Symbol die neuen Rechte übernimmt.
- **Debug-Modus im Terminal (`./start.sh --terminal`):** Unter Linux öffnet
    sich beim normalen Start kein Terminalfenster. Nur wenn du zur
    Fehlersuche oder Beobachtung das Textfenster sehen möchtest, starte im
    Programmordner:
    ```bash
    ./start.sh --terminal
    ```

![Terminal-Ansicht von gnos-ng im Debug-Modus mit Eingabezeile, Status und Reiterleiste](images/S_30_gnos_terminal.png)

In dieser Terminal-Ansicht siehst du:
- ① Die aktive **Eingabezeile** oben (`G-Chat 1>`), in der du Befehle wie
    `help` oder `:ports` eingeben kannst.
- ② Die **Startzeile** mit dem Gesamtstatus (`OK - all settings are fine`) und
    den aktiven Ports/Modems.
- ③ Die **Webadresse** (z. B. `https://192.168.1.50:8780/`), über die du die
    Weboberfläche im Browser aufrufst.
- In der roten Leiste darüber stehen Uhrzeit, Rufzeichen, Zähler (`TX`, `RX`,
    `Mail`, `Queue`) und rechts die gnos-ng-Version. Ganz unten liegt die
    **Reiterleiste** (`1*G-Chat 1` bis `8 Mailbox`, umschaltbar mit `F1` bis
    `F8`).

- **Als Systemdienst beim Booten betreiben (`gnos-service.sh`):**
    Möchtest du, dass gnos-ng auf einem Raspberry Pi oder Server nach jedem
    Neustart automatisch im Hintergrund startet (auch ohne grafische
    Anmeldung), kannst du es als `systemd`-Dienst (`gnos-ng.service`)
    einrichten – entweder schon beim Setup mit `./setup.sh --service` oder
    jederzeit nachträglich im Programmordner:
    ```bash
    ./gnos-service.sh enable
    ```
    *(Das Skript installiert bei Bedarf automatisch `tmux`, richtet
    `gnos-ng.service` ein und startet ihn direkt. Starte es als normaler
    Benutzer ohne `sudo`.)*
    Weitere nützliche Befehle von `./gnos-service.sh`:
    - `./gnos-service.sh status`: Zeigt Zustand von Dienst, Autostart und
        `tmux`-Sitzung.
    - `./gnos-service.sh attach`: Öffnet das laufende Terminal des Dienstes in
        `tmux` (wieder verlassen ohne den Dienst zu beenden mit `Strg + b`,
        dann `d`).
    - `./gnos-service.sh stop` / `start` / `restart`: Dienst anhalten, starten
        oder neu starten.
    - `./gnos-service.sh logs` (oder `logs -f` zum Mitlesen): Zeigt das
        Dienst-Protokoll (`gnos-service-debug.log`) und das `systemd`-Journal.
    - `./gnos-service.sh disable`: Beendet und entfernt den Systemdienst
        wieder.
    *(Optionen wie `--config FILE`, `--args "..."`, `--no-start` oder `--yes`
    zeigt `./gnos-service.sh --help`.)*
- **Raspberry-Pi-Hinweise:**
    - Nutze ein stabiles Netzteil. Schließe das USB-Funkgerät direkt an den
        Raspberry Pi an, nicht an einen passiven USB-Hub.
    - Für Kurzwelle (Mercury) muss auf dem Pi ein aktuelles Raspberry Pi OS
        auf Basis von **Debian 13 (Trixie)** laufen.
- **Firewall-Hinweis (`ufw`):**
    Ist auf deinem Linux-System die Firewall `ufw` aktiv und hast du bei der
    Weboberfläche den Heimnetz-Zugriff (**LAN**) gewählt, erlaubt `setup.sh`
    automatisch den Web-Port (Standard `8780/tcp`) sowie ggf. einen
    aktivierten BBS-Telnet-Port in `ufw`.

{{include: teile/nach-dem-setup.md}}

---

## 6. Hilfe bei typischen Problemen

In der folgenden Tabelle findest du typische Meldungen und Probleme beim
Linux-Setup oder beim Systemdienst sowie die passende Lösung. Für die
Fehlersuche legt `setup.sh` automatisch die Datei `setup-debug.log` im
Programmordner an (und `gnos-service.sh` schreibt `gnos-service-debug.log`).

| Problem / Meldung | Ursache | Lösung |
|---|---|---|
| `Please run as a normal user (sudo is asked when needed).` (oder `Please run as your normal user (without sudo): ./gnos-service.sh enable`) | `setup.sh` oder `gnos-service.sh` wurde fälschlich mit `sudo` bzw. als `root` gestartet. | Als normaler Benutzer ohne `sudo` starten (`./setup.sh` bzw. `./gnos-service.sh enable`); das Skript fragt bei Bedarf selbst nach `sudo`. |
| `No connection to debian.hermes.radio. Check internet/proxy.` | Kein Internetzugang oder `debian.hermes.radio` nicht erreichbar, um Mercury herunterzuladen. | Netzwerkverbindung und Proxy prüfen; für reinen UKW-Betrieb `--ports vhf` oder ohne Funk `--mesh-only` nutzen. |
| `Invalid callsign '...'` oder `Enter an SSID (0-15); SSID 7 is reserved for mail.` | Rufzeichen enthält keine Buchstaben/Ziffern oder nutzt die für Mail reservierte SSID `7`. | Gültiges Amateurfunkrufzeichen mit Bindestrich und einer SSID von `0` bis `15` (außer `7`, z. B. `-1`, `-2`) eingeben. |
| `Mercury (shortwave) cannot be installed on this system: it needs Debian 13 (Trixie) with libc6 2.38` | Das Linux-System ist älter als Debian 13 (z. B. Debian 12 / Bookworm). | Auf Debian 13 (Trixie) aktualisieren oder im Dialog mit `y` nur **VHF/UHF (Direwolf)** bzw. `--mesh-only` wählen. |
| `User ... is not in group dialout` oder `Please log out and log in once (new permission: ...).` | Der Benutzer hat noch keine aktiven Gruppenrechte für USB-Seriell (`dialout`) oder Soundkarte (`audio`). | Im Setup die Gruppenaufnahme mit `y` bestätigen und dich nach Abschluss einmal ab- und wieder anmelden (oder neu starten). |
| `No answering CAT interface found.` oder `No Icom or Yaesu radio answered over CAT` | Funkgerät ist ausgeschaltet, USB-Kabel fehlt/ist defekt, falsche CAT-Baudrate oder anderes Modell. | Funkgerät einschalten, USB-Kabel prüfen, im angezeigten Menü das Modell von Hand wählen und die Baudrate aus dem Gerätemenü abgleichen (oder ohne CAT mit Direwolf/VOX fortfahren). |
| `DATA MOD is not USB` oder `USB SEND is OFF` (Icom IC-9700) | Im Menü des Funkgeräts ist der USB-Audioeingang bzw. die USB-Sendertastung nicht aktiviert. | Im Setup `Set DATA MOD to USB now?` mit `y` bestätigen bzw. im Gerätemenü `DATA MOD = USB` und (bei seriellem PTT) `USB SEND = USB (B) DTR` einstellen. |
| `CAT does not answer via rigctld (127.0.0.1:4532).` | `rigctld-gnos.service` erreicht das Funkgerät nicht oder ein anderes Programm blockiert den seriellen Port. | Andere Funkprogramme schließen, USB-Port/Baudrate prüfen und mit `systemctl status rigctld-gnos.service` nachsehen. |
| `Audio device does not work: ...` oder `No second sound card found.` | Gewählte Soundkarte ist nicht angeschlossen, belegt oder im Modus `both` fehlt die zweite Soundkarte. | USB-Soundkarte prüfen, laufende Audio-/Funkprogramme schließen und im Modus `both` zwei getrennte Soundkarten verwenden (bei einem Funkgerät `auto` wählen). |
| `System sounds of this computer go to the radio's sound card - they would be transmitted.` | Der Linux-Desktop nutzt die USB-Soundkarte des Funkgeräts als Standard-Ausgabe. | Die Rückfrage im Setup mit `y` bestätigen, um Systemtöne umzuleiten bzw. die Funk-Soundkarte für den Desktop auszublenden. |
| `PTT test failed: before=... during=... after=...` | Das Funkgerät hat beim 1-Sekunden-Test nicht über CAT auf Senden geschaltet. | CAT-Kabel, Baudrate und Gerätemenü (`CI-V` / `CAT` / `USB SEND`) prüfen; zum Überspringen `--skip-ptt-test` nutzen. |
| `Not sure which installation to upgrade. Re-run with the folder: ... --upgrade <folder>` | Auf dem Rechner wurden mehrere gnos-ng-Installationen gefunden. | Setup gezielt mit dem gewünschten Zielordner starten: `./setup.sh --upgrade /pfad/zum/ordner`. |
| `Existing installation in ... is newer (... > ...); skipping upgrade.` | Die bereits installierte Version ist neuer als das gerade gestartete Paket. | Das aktuellere Installationspaket herunterladen; ein Downgrade wird übersprungen. |
| `ufw: could not allow LAN access to TCP 8780` | Die `ufw`-Firewall konnte die Regel für den Heimnetz-Zugriff nicht automatisch eintragen. | Im Terminal manuell `sudo ufw allow 8780/tcp` ausführen (oder beim Setup `1 = only on this computer` wählen). |
| `systemd is not running as init (no /run/systemd/system)` oder `No running tmux session 'gnos' found` | Der Systemdienst wird in einer Umgebung ohne `systemd` (z. B. Container) aufgerufen oder der Dienst läuft noch nicht. | Systemdienst nur auf einem regulären Linux mit `systemd` nutzen und vorher mit `./gnos-service.sh enable` bzw. `start` starten. |

---

## 7. Begriffe

{{include: teile/begriffe.md}}
