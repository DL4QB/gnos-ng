<!-- setup-stand: 0.47.81 fcfbc48a8c -->
# gnos-ng Handbuch: Setup für Windows

**Setup Windows** · gnos-ng Version __VERSION__ · für Einsteiger

Dieses Handbuch führt dich Schritt für Schritt durch die erste Einrichtung
(Installation) und das Aktualisieren (Upgrade) von **gnos-ng** auf einem
Windows-Computer. Es setzt keinerlei Vorkenntnisse voraus: Alle
Fachbegriffe und jedes Eingabefeld werden an Ort und Stelle einfach erklärt.

Die Oberfläche des Windows-Einrichtungsassistenten ist auf **Englisch**. Im
Handbuch stehen alle englischen Feld- und Knopfnamen exakt so, wie du sie
auf dem Bildschirm siehst, gefolgt von der deutschen Erklärung.

---

## 1. Voraussetzungen und Paket

Bevor du beginnst, prüfe kurz, ob dein Computer und dein Funkzubehör bereit
sind.

### 1.1 Was du brauchst

- **Windows 10 oder Windows 11 (64 Bit):** gnos-ng benötigt zwingend ein
    64-Bit-Windows. Auf einem alten 32-Bit-Windows startet das Setup nicht
    (die Systemprüfung meldet dies sofort als Fehler).
- **Freier Speicherplatz:** Halte ausreichend Platz für das entpackte
    Programmverzeichnis (inklusive Python, Direwolf und Mercury) sowie für
    spätere Nachrichten, Logdateien und empfangene Dateien bereit.
- **Benutzerrechte:** Für die normale Einrichtung brauchst du **keine**
    Administratorrechte. Nur ganz am Ende, beim Anlegen der
    Windows-Firewall-Regeln, fragt Windows einmalig nach der Zustimmung
    durch einen Administrator.
- **Funkgerät per USB (für den Funkbetrieb):** Schließe dein Funkgerät vor
    dem Start des Assistenten mit einem USB-Datenkabel direkt an den
    Computer an (möglichst ohne USB-Hub) und schalte es ein. Es benötigt eine
    eingebaute oder externe USB-Soundkarte sowie eine serielle Schnittstelle
    (COM-Port) für die Sendertastung (**PTT** = Push-To-Talk, schaltet auf
    Senden) und gegebenenfalls für die Gerätesteuerung (**CAT** =
    Computer-Aided Transceiver, bei Icom **CI-V** genannt). Falls Windows das
    Gerät nicht erkennt, installiere zuvor den USB-Treiber des Herstellers
    (bei vielen Icom-Geräten ist das der Treiber „Silicon Labs CP210x“).
- **Eigener MeshCom-Knoten (optional):** **MeshCom** ist ein
    LoRa-Funknetz auf 433 MHz für Textnachrichten und Abholhinweise. Wenn du
    einen eigenen MeshCom-Knoten im Heimnetz betreibst, halte seine
    IP-Adresse und sein Rufzeichen bereit. Am Knoten muss die Weiterleitung
    **EXTUDP** auf die IP-Adresse dieses Windows-Computers zeigen.
- **HAMNET-Zugang (optional):** Das **HAMNET** ist ein schnelles
    Datennetz im Amateurfunk auf Basis von TCP/IP. Wenn du über ein
    HAMNET-VPN oder direkt im Heimnetz Zugang zur zentralen Station hast,
    kannst du gnos-ng auch darüber verbinden. Ein **HAMNET-Schlüssel ist
    derzeit nicht nötig**: Die zentrale Station nimmt dein Rufzeichen ohne
    Schlüssel an. Nur falls der Betreiber eines Servers die Schlüsselpflicht
    eingeschaltet hat (`require_key = yes`), brauchst du einen persönlichen
    Schlüssel vom Sysop; du kannst ihn auch später noch nachtragen.

### 1.2 Was ist ohne Funkgerät möglich?

Du kannst gnos-ng auch auf einem Rechner ohne angeschlossenes Funkgerät
nutzen. Der Assistent bietet dafür zwei Betriebsarten an:

> <span style="font-size: 0.92em">**Hinweis zu „MeshCom only“:** Der **volle Funktionsumfang** von gnos-ng – Postfach, Mailbox/BBS, Rundrufe, Convers, Dateien/Medien und die vollständige Mailzustellung – steht mit einer **UKW- oder HAMNET-Verbindung (auch HAMNET per VPN)** zur Verfügung. In diesem Zusammenspiel ist **MeshCom hervorragend integriert**. Wer gnos-ng nur mit MeshCom betreibt, sollte sich bewusst sein, dass in dieser Betriebsart nur ein eingeschränkter Teil der Funktionen verfügbar ist; der volle Funktionsumfang setzt eine UKW- oder HAMNET-Anbindung voraus.</span>

- **MeshCom only:** Du verbindest gnos-ng ausschließlich mit deinem eigenen
    MeshCom-Knoten im Heimnetz. Du brauchst kein Funkgerät, keine Soundkarte
    und kein Kurzwellen-Modem (Mercury). Die Oberfläche ist sichtbar; der volle
    Funktionsumfang steht erst mit UKW- oder HAMNET-Verbindung zur Verfügung
    (siehe Hinweis oben).
- **Hamnet only:** Du verbindest gnos-ng über TCP/IP (HAMNET) direkt mit
    der zentralen Station. Damit nutzt du Mail, Mailbox, Convers und Rundrufe
    genau wie über Funk – nur eben über das Datennetz. Optional kannst du
    zusätzlich deinen MeshCom-Knoten einbinden.

### 1.3 Woher kommt das Paket?

Für Windows wird gnos-ng als fertiges **portables Komplettpaket** im
ZIP-Format ausgeliefert:

`gnos-ng-windows-portable-<version>.zip`

In diesem Archiv ist bereits alles enthalten, was für den Betrieb nötig
ist:

- gnos-ng selbst (`gnos-ng.exe` und `Setup.exe`)
- Python 3.12 (64 Bit; eine eigene Python-Installation ist nicht nötig)
- Textual (für die optionale Terminal-Ansicht)
- **Mercury** (Software-Modem für Kurzwelle)
- **Direwolf** (Software-Modem für UKW/UHF Packet Radio mit AX.25 und FX.25)

Alle Einstellungen und Daten bleiben direkt in diesem Programmordner (in
den Unterordnern `etc\` und `var\`). Es wird nichts in `AppData` oder in der
Windows-Registry gespeichert. Wenn du gnos-ng später entfernen möchtest,
reicht es, den Programmordner zu löschen.

---

## 2. Paket entpacken und Setup starten

### 2.1 ZIP-Archiv vollständig entpacken

- **Was tun?** Entpacke das gesamte ZIP-Archiv
    `gnos-ng-windows-portable-<version>.zip` vollständig in einen eigenen,
    leeren Ordner auf deiner Festplatte, zum Beispiel nach `C:\gnos\gnos-ng`.
- **Warum nötig?** Wenn du `Setup.exe` direkt aus der geöffneten
    ZIP-Datei heraus doppelklickst, entpackt Windows die Dateien nur in einen
    vorübergehenden (temporären) Ordner. Andere Programmdateien verschwinden
    dabei oder werden von Windows wieder gelöscht. Das Setup erkennt einen
    solchen Start aus dem Temp-Ordner sofort und bricht mit einer Warnung ab,
    weil sonst zum Beispiel `direwolf.exe` fehlt.
- **Ordnerwahl und typischer Fehler:** Wähle einen kurzen Pfad ohne
    Sonderzeichen (z. B. `C:\gnos`). Entpacke ein neues Paket **niemals**
    über eine bereits bestehende gnos-ng-Installation: Der Assistent
    verweigert in diesem Fall den Start, damit deine bisherigen
    Einstellungen und Daten nicht versehentlich überschrieben werden.

![Dialog zum vollständigen Entpacken des Windows-ZIP-Archivs](images/S_20_win_entpacken.png)

Gehe beim Entpacken Schritt für Schritt so vor:

1. Klicke mit der rechten Maustaste auf die heruntergeladene ZIP-Datei.
2. **Wichtig bei blockierten Dateien:** Öffne zunächst **Eigenschaften**.
    Siehst du ganz unten einen Hinweis auf die Herkunft aus dem Internet,
    setze den Haken bei **Zugelassen** (oder **Unblock**) und klicke auf
    **Übernehmen**. Erst danach entpacken.
3. Klicke erneut mit der rechten Maustaste auf die ZIP-Datei und wähle
    **Alle extrahieren…**.
4. Prüfe im Dialogfenster den Zielpfad (oder wähle über **Durchsuchen…**
    einen passenden Ordner wie `C:\gnos`) und klicke auf **Extrahieren**.

### 2.2 SmartScreen-Warnung bei Setup.exe bestätigen

Öffne nun den entpackten Ordner und starte `Setup.exe` per Doppelklick.

![Windows-SmartScreen-Warnung beim ersten Start von Setup.exe](images/S_21_win_smartscreen.png)

- **Warum erscheint die Warnung?** `Setup.exe` besitzt keine
    kostenpflichtige digitale Herstellersignatur, weil gnos-ng ein freies
    Amateurfunkprojekt ist. Windows Defender SmartScreen zeigt deshalb beim
    ersten Start das blaue Fenster **„Der Computer wurde durch Windows
    geschützt“**.
- **Was tun?** Klicke im Text auf den unterstrichenen Link ① **Weitere
    Informationen**.

![SmartScreen nach Klick auf Weitere Informationen mit Knopf Trotzdem ausführen](images/S_22_win_smartscreen_trotzdem.png)

- **Was tun?** Jetzt zeigt Windows den Namen (`App: Setup.exe`), den
    Hinweis `Herausgeber: Unbekannter Herausgeber` und unten zwei Knöpfe.
    Klicke auf ① **Trotzdem ausführen**, um den grafischen
    Einrichtungsassistenten zu öffnen.

---

## 3. Der Einrichtungsassistent Schritt für Schritt

Der Assistent führt dich über bis zu vier Seiten: **Welcome**, **Station**,
**Sound card, PTT and Direwolf** und **Finish**. Unten rechts im Fenster
befinden sich immer dieselben Navigationsknöpfe:

- **< Back:** einen Schritt zurückgehen (auf der ersten Seite deaktiviert).
- **Next >:** Eingaben prüfen und zur nächsten Seite wechseln (auf Seite 4
    heißt dieser Knopf **Install** und ganz am Ende **Finish**).
- **Cancel:** Einrichtung nach einer Sicherheitsabfrage abbrechen. Bis zum
    Klick auf **Install** werden keine Änderungen geschrieben.

### 3.1 Seite 1: Welcome (Systemprüfung und Vorgehensweise)

![Seite Welcome des Windows-Assistenten mit Systemprüfung und Auswahl der Vorgehensweise](images/S_23_win_willkommen.png)

#### System check (Systemprüfung)

Oben prüft der Assistent automatisch deinen Computer und den entpackten
Ordner. Jede Zeile zeigt unter **Check** den geprüften Punkt und unter
**Result** das Ergebnis (grün = in Ordnung, orange = Hinweis/Warnung,
rot = Fehler):

- `Windows`: Prüft, ob ein 64-Bit-Windows (10 oder 11) vorliegt und ob
    gnos-ng in einer VirtualBox-VM läuft (`VirtualBox VM`). Bei „32 bit“
    ist kein Betrieb möglich.
- `gnos-ng`: Prüft, ob die Programmdateien (`gnos_ng\__main__.py`) im
    Ordner vorhanden sind. Fehlt etwas, entpacke das ZIP-Archiv noch einmal
    vollständig.
- `Python`: Zeigt die erkannte Python-Version (mindestens 3.9; im
    Komplettpaket ist Python 3.12 unter `python\python.exe` enthalten).
- `Textual`: Prüft die optionale Terminal-Oberfläche. Sie wird nur
    benötigt, wenn du gnos-ng später gezielt im Textmodus (`--terminal`)
    startest.
- `Mercury`: Prüft, ob `mercury.exe` im Ordner `mercury\` vorhanden ist.
    Mercury wird nur für Kurzwelle (und die Option **Shortwave with
    Mercury**) benötigt, nicht für reinen UKW-Direwolf-Betrieb, MeshCom oder
    HAMNET.
- `Direwolf`: Prüft, ob `direwolf\direwolf.exe` im gnos-Ordner liegt.
    Direwolf wird für UKW/UHF Packet Radio (AX.25) benötigt und ist im
    portablen Komplettpaket bereits enthalten.
- `Radio (USB)`: Sucht über Windows nach angeschlossenen USB-Funkgeräten.
    Wenn kein Funkgerät angeschlossen ist, erscheint hier ein Hinweis – für
    **MeshCom only** oder **Hamnet only** ist das normal.
- `Radio (CAT)`: Fragt über die seriellen Ports per CI-V (Icom) oder CAT
    (Yaesu) nach Modell und Frequenz. Steht dort `in use by another program`,
    beende andere Funkprogramme (z. B. Logbuch oder WSJT-X). Antwortet kein
    Gerät, kannst du dein Modell auf Seite 2 einfach von Hand wählen.
- `PTT (radio menu)`: Erscheint bei erkannten Icom-Geräten und prüft im
    Gerätemenü, ob `USB SEND` und `DATA MOD` passend eingestellt sind. Bei
    einer Warnung zeigt ein Hinweisfenster direkt die nötigen Menüpunkte.
- `Configuration`: Erscheint nur, wenn im aktuellen Ordner bereits eine
    `etc\gnos.ini` liegt. Bei einer Neueinrichtung sichert der Assistent
    diese Datei automatisch als `.bak`.
- `Upgrade` / `Previous installation`: Listet gefundene ältere oder
    bestehende gnos-ng-Installationen auf diesem Computer auf.

#### Knopf Install missing parts

Dieser Knopf erscheint rechts unter der Tabelle nur dann, wenn bei der
Systemprüfung etwas fehlt (etwa Python, Textual, Mercury oder Direwolf)
und ein 64-Bit-Windows vorliegt. Beim vollständigen portablen Paket ist er
im Normalfall ausgeblendet. Ein Klick lädt nach jeweiliger Rückfrage die
fehlenden Bestandteile aus dem Internet herunter.

#### Bereich Procedure (Vorgehensweise wählen)

Hier wählst du aus, was der Assistent tun soll (immer genau eine der drei
Hauptoptionen):

1. **Upgrade existing installation (keep configuration and data):**
    - **Was tun?** Wähle diese Option, wenn du bereits eine ältere
        gnos-ng-Version auf deinem PC nutzt und sie am bisherigen Ort
        aktualisieren möchtest. Im Auswahlfeld darunter steht der gefundene
        Ordner; mit **Browse...** kannst du einen anderen Ordner wählen.
    - **Pflicht / Standard:** Optional; wird vom Assistenten automatisch
        vorausgewählt, wenn eine ältere Installation gefunden wurde.
    - **Was bewirkt es?** Programmdateien werden aktualisiert, alle
        Einstellungen und Daten bleiben erhalten (Details in Kapitel 4.1).

2. **New setup (callsign, MeshCom node, BBS; with radio: sound card, PTT test):**
    - **Was tun?** Wähle diese Option für eine **Erstinstallation** oder
        eine komplett neue Einrichtung.
    - **Unteroptionen für den Betrieb ohne Funkgerät:**
        - **MeshCom only: no radio and no Mercury (the screen is the same,
            with all windows):** Hake dies an, wenn du kein Funkgerät
            angeschlossen hast und gnos-ng nur über deinen MeshCom-Knoten nutzt.
            Wurde beim Start kein USB-Funkgerät erkannt (und keine VM), setzt
            der Assistent diesen Haken automatisch als Vorschlag.
        - **Hamnet only: no radio interface - connect to the central station
            over HAMNET (TCP/IP):** Hake dies an, wenn du ohne Funkgerät über
            HAMNET arbeiten möchtest. Beide Unteroptionen schließen sich
            gegenseitig aus.

![Seite Welcome mit ausgewählter Option Hamnet only für den Betrieb ohne Funkgerät](images/S_23b_win_willkommen_nur_hamnet.png)

3. **Take over the settings of an existing installation (update):**
    - **Was tun?** Wähle diese Option, wenn du eine vorhandene Installation
        in diesen **neuen** Ordner übernehmen möchtest. Wähle den alten
        Ordner im Auswahlfeld oder über **Browse...**.
    - **Was bewirkt es?** `etc\gnos.ini`, `etc\mercury.ini`,
        `etc\direwolf.conf` und der Ordner `var\` (Mailbox, MHeard, empfangene
        Dateien) werden in diesen neuen Ordner kopiert (Details in Kapitel
        4.2).

Klicke auf **Next >**, um zur nächsten Seite zu gelangen. (Bei
**Upgrade** oder **Take over** springt der Assistent direkt zu Seite 4
**Finish**.)

---

### 3.2 Seite 2: Station (Rufzeichen, Funkgerät, MeshCom, HAMNET)

Auf dieser Seite legst du dein Stationsrufzeichen, dein Funkgerät (falls
vorhanden), deinen MeshCom-Knoten und die HAMNET-Verbindung fest.

![Seite Station für UKW Packet Radio mit Direwolf und Beispieldaten](images/S_24_win_station.png)

#### Your callsign with SSID

- **Was tun?** Trage dein eigenes Amateurfunkrufzeichen mit einem
    Bindestrich und einer Zahl (**SSID**) ein, zum Beispiel `DF4QB-4`.
    *(Hinweis: `DL1ABC-2` im Screenshot ist nur ein Beispiel.)*
- **Warum nötig?** Die **SSID** (Secondary Station Identifier, Werte
    `0` bis `15`) unterscheidet mehrere Geräte oder Dienste unter demselben
    Rufzeichen. So weiß das Netz, welche Station gemeint ist.
- **Pflicht / Standard:** **Pflichtfeld.** Es gibt keinen Standardwert.
- **Typische Fehler und Lösung:**
    - Rufzeichen ohne Ziffer oder ungültiges Format: Der Assistent meldet
        `Invalid callsign` und verlangt Buchstaben, mindestens eine Ziffer und
        eine SSID.
    - SSID `7` eingetragen: Die SSID **`7`** ist in gnos-ng für den
        persönlichen Postempfang reserviert. Der Assistent lehnt sie mit der
        Meldung `SSID 7 is reserved for mail` ab – wähle eine andere Zahl
        zwischen `0` und `15` (außer `7`), z. B. `-1`, `-2` oder `-4`.

#### Radio, Hamlib model / baud und Radio ports

*(In den Betriebsarten **MeshCom only** und **Hamnet only** sind diese
Felder grau und deaktiviert, weil kein Funkgerät verwendet wird.)*

- **Radio:**
    - **Was tun?** Prüfe, ob dein Funkgerät hier bereits eingetragen ist
        (rechts daneben steht dann z. B. `detected on COM1: IC-9700, 144.95`).
        Falls nicht, wähle dein Modell aus der Liste (Icom IC-7100, IC-7300,
        IC-7610, IC-705, IC-9700 sowie Yaesu FT-991/FT-991A, FT-891, FT-710,
        FTDX10, FTDX101D, FTDX101MP) oder wähle **Other radio (Hamlib
        number)**.
    - **Pflicht oder optional?** Für Kurzwelle (Mercury) **Pflicht**. Für
        reinen UKW-Betrieb (**VHF/UHF packet radio (AX.25)**) ist die Wahl
        **optional**, weil Direwolf unter Windows die Sendertastung nicht über
        Hamlib, sondern seriell auf der nächsten Seite steuert.

- **Hamlib model / baud:**
    - **Was tun?** Bei bekannten Modellen füllt der Assistent die
        **Hamlib-Modellnummer** (Kennzahl der Funkgeräte-Steuerbibliothek
        Hamlib, z. B. `3070` für IC-7100, `1035` für FT-991/991A) und die
        **Baudrate** (Übertragungsgeschwindigkeit der Steuerleitung)
        automatisch aus. Bei **Other radio** gibst du die Nummer selbst ein.
    - **Woher bekommt man die Info?** Aus dem Menü deines Funkgeräts (CAT /
        CI-V Baudrate, z. B. `19200` oder `115200`). Beide Seiten – Funkgerät
        und Assistent – müssen exakt dieselbe Baudrate nutzen.
    - **Hinweis:** Bei **VHF/UHF packet radio (AX.25)** bleiben beide Felder
        grau (`VHF/UHF: not needed, PTT on next page`), weil sie für Direwolf
        nicht gebraucht werden.

- **Radio ports:**
    - **Was tun?** Wähle aus, welchen Funkweg du nutzt:
        - **VHF/UHF packet radio (AX.25):** Standard für UKW/UHF Packet Radio
            über das Software-Modem **Direwolf**.
        - **Shortwave with Mercury (or SSB on VHF):** Für Kurzwelle (oder SSB
            auf UKW) über das Software-Modem **Mercury**.
    - **Standard übernehmbar?** Falls dein Funkgerät per CAT erkannt wurde
        und eine Frequenz unter 30 MHz eingestellt war, wählt der Assistent
        automatisch Kurzwelle vor, sonst **VHF/UHF packet radio (AX.25)**.

![Seite Station bei Auswahl Kurzwelle mit Mercury mit aktiven Hamlib-Feldern](images/S_24b_win_station_kw.png)

> **Hinweis zum Mailserver:** Den zentralen Mailserver fragt der Assistent
> nicht ab. Er ist fest auf `DB0SEP-2` (MeshCom-Zugang `DB0SEP-12`)
> voreingestellt und kann bei Bedarf später in
> `etc\gnos.ini` geändert werden.

#### Your MeshCom node (EXTUDP, UDP)

- **Use MeshCom:**
    - **Was tun?** Setze den Haken, wenn du einen eigenen MeshCom-Knoten
        anbinden möchtest (bei **MeshCom only** ist der Haken Pflicht und
        fest gesetzt; sonst optional).
- **Node IP:**
    - **Was tun?** Trage die IP-Adresse deines **eigenen** MeshCom-Knotens
        im Heimnetz ein *(im Bild ist `192.168.1.50` nur ein Beispiel)*.
    - **Woher bekommt man die Info?** Aus der Weboberfläche/App deines
        MeshCom-Knotens oder der Geräteliste deines Routers.
    - **Warum nötig?** Am Knoten muss **EXTUDP** genau auf die IP-Adresse
        dieses Windows-Computers zeigen, damit gnos-ng und der Knoten UDP-Pakete
        austauschen können.
- **Callsign:**
    - **Was tun?** Trage das Rufzeichen deines **eigenen** MeshCom-Knotens
        ein *(im Bild ist `DL1ABC-1` nur ein Beispiel)*.
    - **Typischer Fehler und Lösung:** Trage hier niemals das Rufzeichen
        der zentralen BBS (`DB0SEP-12`) ein. Tust du es doch, verwirft gnos-ng
        Direktnachrichten an deinen Knoten – der Assistent warnt dich in
        diesem Fall mit einem Hinweisdialog.
- **UDP port:**
    - **Was tun?** Standardwert **`1799`** stehen lassen.
    - **Standard übernehmbar?** Ja, der Empfangsport ist standardmäßig
        `1799` (der Sendeport bleibt immer `1799`).

#### HAMNET: central station over TCP/IP (as if by radio)

*(Bei **MeshCom only** ist dieser Bereich grau und deaktiviert. Bei
**Hamnet only** ist er dein Hauptverbindungsweg.)*

![Seite Station in der Betriebsart Hamnet only mit deaktivierten Funkfeldern und aktivem Test-Knopf](images/S_24c_win_station_nur_hamnet.png)

- **Address:**
    - **Was tun?** Adresse der zentralen Station. Der Standardwert
        `dl4qb.ikev2.hamnet.cloud` ist bereits eingetragen.
    - **Standard übernehmbar?** Ja, nur ändern, wenn dir der Sysop eine
        andere Adresse oder lokale IP nennt.
- **Port:**
    - **Was tun?** TCP-Port der zentralen Station. Der Standardwert **`8093`**
        ist vorbelegt und kann übernommen werden.
- **Key:**
    - **Was tun?** Normalerweise **leer lassen** – die zentrale Station ist
        offen und braucht keinen Schlüssel. Nur falls der Betreiber des Servers
        die Schlüsselpflicht eingeschaltet hat, gib hier deinen persönlichen
        HAMNET-Schlüssel ein (die Eingabe wird verdeckt mit Punkten angezeigt).
    - **Woher bekommt man die Info?** Nur bei eingeschalteter Schlüsselpflicht:
        direkt vom **Sysop** der zentralen Station.
    - **Pflicht oder optional?** **Optional.** Du kannst einen Schlüssel
        später jederzeit in der Weboberfläche unter „Funk-Ports & Modem“
        nachtragen.
- **Test:**
    - **Was tun?** Klicke auf **Test**, um zu prüfen, ob die zentrale Station
        über HAMNET oder LAN antwortet und die Anmeldung annimmt – auch ohne
        Schlüssel.
    - **Typische Fehler und Lösung:** Antwortet die Station nicht, prüfe, ob
        dein HAMNET-VPN aktiv ist, Rufzeichen und Adresse stimmen und – nur bei
        eingeschalteter Schlüsselpflicht – der Schlüssel exakt eingegeben wurde.

Klicke auf **Next >**. *(Bei **MeshCom only** und **Hamnet only** wird
Seite 3 übersprungen und der Assistent geht direkt zu Seite 4 **Finish**.)*

---

### 3.3 Seite 3: Sound card, PTT and Direwolf (Audio und Sendertastung)

Auf Seite 3 verbindest du gnos-ng mit der Soundkarte und der
Sendertastung (**PTT**) deines Funkgeräts. Je nach deiner Auswahl auf
Seite 2 sind unterschiedliche Bereiche aktiv:

- Bei **VHF/UHF packet radio (AX.25)** sind die oberen Mercury-Felder
    ausgegraut und du füllst nur den unteren Kasten **Direwolf (VHF/UHF,
    AX.25 with FX.25)** aus.
- Bei **Shortwave with Mercury (or SSB on VHF)** sind die oberen Felder
    aktiv und der Direwolf-Kasten wird ausgeblendet.

#### Variante A: UKW/UHF Packet Radio mit Direwolf

![Seite Sound card, PTT and Direwolf bei UKW-Einrichtung mit aktivem Direwolf-Bereich](images/S_25_win_soundkarte.png)

Im Kasten **Direwolf (VHF/UHF, AX.25 with FX.25)** findest du folgende
Felder:

- **direwolf.exe:**
    - Zeigt den Pfad zur mitgelieferten Datei `direwolf.exe` im gnos-Ordner
        (nur zur Anzeige, nicht änderbar).
- **PTT:**
    - **Was tun?** Wähle oder trage den COM-Port und die Steuerleitung für
        die Sendertastung im Format `COMx RTS` oder `COMx DTR` ein *(im Bild
        ist `COM4 RTS` nur ein Beispiel)*.
    - **Pflicht:** Ja. Direwolf für Windows nutzt keine CAT/Hamlib-Tastung,
        sondern immer eine serielle Leitung (`RTS` oder `DTR`).
    - **Woher bekommt man die Info?** Wurde ein Icom-Gerät auf Seite 1 per
        CI-V erkannt, schlägt der Assistent den passenden Port vor (meist der
        zweite USB-COM-Port, oft `... B`, mit `DTR` oder `RTS` je nach
        Menüpunkt `USB SEND` am Funkgerät).
- **Find / test PTT:**
    - **Was tun?** Klicke auf diesen Knopf, um die serielle PTT-Leitung zu
        finden bzw. zu testen.
    - **Wichtig vor dem Klick:** Der Assistent fragt vorher ausdrücklich, ob
        eine **Antenne oder ein Dummy-Load** angeschlossen und ein eventuell
        laufendes gnos geschlossen ist. Danach tastet er den Sender kurz und
        fragt, ob das Funkgerät gesendet hat (TX-Lampe).
    - **Typische Fehler und Lösung:** Tastet das Funkgerät nicht, stelle im
        Gerätemenü `USB SEND` passend auf `DTR` oder `RTS` ein, schließe
        andere Programme, die den COM-Port blockieren, und teste erneut.
- **ADEVICE** und **Speaker (to radio):**
    - **Was tun?** Wähle links das Aufnahmegerät (Eingang vom Funkgerät) und
        rechts unter **Speaker (to radio)** das Wiedergabegerät (Ausgang zum
        Funkgerät) aus, im Normalfall jeweils `USB Audio CODEC`.
    - **Pflicht:** Ja. Die Soundkarten-Nummern werden direkt in
        `etc\direwolf.conf` eingetragen.
- **Speed:**
    - **Was tun?** Wähle die Übertragungsgeschwindigkeit auf dem UKW-Kanal:
        - **2400 Bd QPSK (standard):** Standard für gnos-ng (etwa 1,7-mal
            schneller). Übernimm diese Vorgabe, wenn alle Stationen in deiner
            Runde sie nutzen.
        - **1200 Bd AFSK (classic packet):** Nur wählen, wenn deine
            Gegenstationen klassisches 1200-Bd-Packet nutzen.
    - **Was bewirkt es?** Der Fehlerschutz **FX.25** (`FX25TX 16`) ist immer
        aktiv und bleibt auch für klassische AX.25-Gegenstationen lesbar. Der
        Assistent schreibt `MYCALL`, `PTT`, `ADEVICE`, `MODEM` und
        `KISSPORT 8001` in `etc\direwolf.conf`.

#### Variante B: Kurzwelle mit Mercury

![Seite Sound card, PTT and Direwolf bei Kurzwellen-Einrichtung mit aktiver PTT-Auswahl](images/S_25b_win_soundkarte_kw.png)

Beim Öffnen dieser Seite startet der Assistent im Hintergrund kurz
`mercury -z`, um alle Soundkarten zu ermitteln (und speichert die Liste in
`var\mercury-devices.txt`).

- **Capture (from the radio)** und **Playback (to the radio):**
    - **Was tun?** Wähle für Aufnahme (Capture) und Wiedergabe (Playback)
        die USB-Soundkarte deines Funkgeräts (z. B. `Line (USB Audio CODEC)`
        und `Speakers (USB Audio CODEC)`).
    - **Pflicht:** Ja.
    - **Typischer Fehler und Lösung:** Bleiben hier die internen
        PC-Lautsprecher oder das Laptop-Mikrofon ausgewählt, kommt am
        Funkgerät kein Signal an. Wurde gar keine Soundkarte gefunden
        (`No sound cards detected`), prüfe USB-Kabel, Netzteil und Treiber des
        Funkgeräts.
- **PTT (Sendertastung):**
    - **Hamlib/CAT via the CI-V port (recommended):** Empfohlener Standard.
        Mercury schaltet das Funkgerät per Steuerbefehl über den CAT/CI-V-Port
        auf Senden.
    - **Serial via RTS/DTR:** Nur wählen, wenn du über eine klassische
        serielle Leitung tastest. Dann wird rechts das Feld **Line:** (`rts`
        oder `dtr`) aktiv.
- **COM port:**
    - **Was tun?** Wähle den COM-Port des Funkgeräts. Bei Icom IC-7100 ist
        CI-V/CAT der erste der beiden CP210x-Ports; bei Yaesu liegt CAT auf
        dem `Enhanced`-Port und serielles PTT auf dem `Standard`-Port.
- **Test PTT:**
    - **Was tun?** Klicke auf **Test PTT**. Mercury sendet über
        `mercury.exe -Q` etwa **eine Sekunde** lang.
    - **Wichtig:** Schließe vorher unbedingt eine **Antenne oder einen
        Dummy-Load** an!
    - **Danach:** Der Assistent fragt `Did the radio transmit (TX indicator)?`.
        Klicke auf **Ja**, wenn die Sende-LED am Funkgerät geleuchtet hat.
    - **Typischer Fehler und Lösung:** Schlägt der Test fehl (`PTT test
        failed`), prüfe COM-Port, Tastmethode (`Hamlib/CAT` vs. `Serial`),
        Baudrate sowie im Funkgeräte-Menü die Einstellung `USB SEND` und
        `DATA MOD = USB`.
- **Skip the PTT test (transmitting is then not verified):**
    - **Was tun?** Nur anhaken, wenn du den PTT-Test bewusst überspringen
        willst (dann ist das Senden noch nicht geprüft). Ohne erfolgreichen
        PTT-Test oder diesen Haken lässt dich der Assistent nicht weiter.

Klicke auf **Next >**.

---

### 3.4 Seite 4: Finish (Zusammenfassung, Weboberfläche und Installation)

![Seite Finish vor dem Klick auf Install mit Zusammenfassung und Einstellungen zur Weboberfläche](images/S_26_win_abschluss.png)

Oben zeigt der Assistent eine **Zusammenfassung** deiner Einstellungen
(Rufzeichen, Funkgerät, Radio ports, Direwolf/Audio, PTT-Status, MeshCom,
BBS). Prüfe die Angaben kurz; mit **< Back** kannst du noch Korrekturen
vornehmen.

Darunter folgen die letzten Einstellungen:

- **Create the desktop shortcut 'gnos-ng' (or point it to this folder):**
    - **Was bewirkt es?** Erstellt auf dem Desktop die Verknüpfung `gnos-ng`
        (oder richtet eine bestehende Verknüpfung auf diesen Ordner aus).
    - **Standard übernehmbar?** Ja, Haken gesetzt lassen.
- **Firewall rules: allow MeshCom UDP 1799, Mercury local only (may ask for admin rights):**
    - **Was bewirkt es?** Richtet alle nötigen Windows-Firewall-Regeln in
        einem einzigen Schritt ein: eingehendes UDP `1799` (bzw. dein
        MeshCom-Port) für MeshCom, eingehendes TCP `8780` falls die
        Weboberfläche im Heimnetz freigegeben wird, sowie lokale Sperr-Regeln
        für `mercury.exe` und `direwolf.exe`, damit Windows beim Starten keine
        störenden Abfragen über das Browserfenster legt.
    - **Hinweis zur Admin-Abfrage:** Beim Klick auf **Install** fragt
        Windows einmalig per Benutzerkontensteuerung (UAC), ob Änderungen
        vorgenommen werden dürfen – bestätige mit **Ja**.
- **Web interface:**
    - **also home network (LAN) (Standard):** Die Weboberfläche (Port `8780`,
        HTTPS) ist auf diesem Computer und auf anderen Geräten in deinem
        Heimnetz (PC, Tablet, Handy) erreichbar. Wichtig: Greife von
        unterwegs aus Sicherheitsgründen **nur über ein VPN** zu, niemals über
        eine Portweiterleitung am Router.
    - **only this computer:** Die Weboberfläche ist ausschließlich lokal auf
        diesem PC erreichbar (`https://127.0.0.1:8780/`).
- **Password:** und **Repeat:** (optional):
    - **Was tun?** Vergib hier optional ein eigenes Passwort für die
        Weboberfläche (in beiden Feldern identisch eingeben).
    - **Passwort-Regeln:** Wenn du ein Passwort eingibst, muss es
        **mindestens 8 Zeichen** lang sein und **mindestens 2 Sonderzeichen**
        (z. B. `!`, `?`, `-`, `#`) enthalten.
    - **Felder leer lassen:** Bei einer Neuinstallation gilt dann zunächst
        das Standardpasswort `admin`, das du beim ersten Web-Login ändern
        musst. Bei einem Update oder einer Übernahme bleibt ein bereits
        gesetztes Passwort unverändert erhalten.

Klicke nun auf **Install**.

#### Fortschritt und Abschluss

Im großen Protokollfeld protokolliert der Assistent alle Arbeitsschritte:

1. Schreiben der Konfigurationsdateien (`etc\direwolf.conf`,
    `etc\mercury.ini`, `etc\gnos.ini`) und Einrichten des selbst signierten
    HTTPS-Zertifikats.
2. Setzen der Windows-Firewall-Regeln (hier erscheint ggf. die
    Admin-Abfrage).
3. Kurzer Teststart von Mercury auf Port `8300` (entfällt bei UKW-only mit
    Direwolf, MeshCom only und Hamnet only).
4. Schreiben von `etc\windows.json` (Pfade für den Starter).
5. Erstellen der Desktop-Verknüpfung `gnos-ng`.
6. Abschließende Prüfung von `gnos-ng --version` und `etc\gnos.ini`.

![Seite Finish nach erfolgreicher Installation mit Status Set up und Knopf Finish](images/S_27_win_fertig.png)

Sobald unten links grün **`Set up.`** erscheint und im Protokoll **`Done.
gnos-ng is set up.`** steht, verwandelt sich der Knopf rechts unten in
**Finish**.

Klicke auf **Finish**: Der Assistent schließt sich, startet `gnos-ng.exe`
im Hintergrund und öffnet direkt die Weboberfläche im Browser.

---

## 4. Upgrade und Einstellungsübernahme

Wenn du bereits eine frühere Version von gnos-ng unter Windows nutzt,
kannst du auf zwei Wegen auf eine neue Version wechseln. Beende zuvor ein
laufendes gnos-ng in der Weboberfläche über **gnos beenden** (**Quit
gnos**) – beende das Programm niemals während einer laufenden Aussendung.

![Seite Welcome im erkannten Upgrade-Modus mit Auswahl einer vorhandenen Installation](images/S_28_win_upgrade.png)

### 4.1 Upgrade existing installation (Aktualisieren am bisherigen Ort)

1. Entpacke das neue ZIP-Archiv in einen **neuen, leeren** Ordner
    (niemals in den bestehenden Installationsordner).
2. Starte `Setup.exe` aus dem neuen Ordner.
3. Auf Seite 1 (**Welcome**) erkennt der Assistent deine bisherige
    Installation und wählt **Upgrade existing installation (keep
    configuration and data)** automatisch aus. Über **Browse...** kannst du
    bei Bedarf einen anderen Ordner wählen.
4. Klicke auf **Next >** (du gelangst direkt zu Seite 4 **Finish**) und
    dort auf **Install**.

**Was wird gesichert und was bleibt gleich?**
- Falls gnos-ng noch läuft, fragt der Assistent, ob er es beenden darf.
- Vor dem Überschreiben legt der Assistent automatisch eine
    **Sicherungskopie** des alten Ordners neben dem Installationsordner an
    (`.gnos-previous-<version>-<zeitstempel>`).
- Alle Programmdateien werden auf die neue Version aktualisiert.
- Deine Konfiguration (`etc\gnos.ini`, `etc\mercury.ini`,
    `etc\direwolf.conf`) und deine Daten (`var\` mit Postfach, Mailbox,
    MHeard und empfangenen Dateien) bleiben vollständig erhalten. Neue
    Konfigurationsschlüssel werden automatisch ergänzt.
- Die Firewall-Regeln werden auf portbasierte Regeln umgestellt, damit
    spätere Selbst-Updates über die Weboberfläche ohne erneute Admin-Abfrage
    funktionieren.

### 4.2 Variante: Take over the settings of an existing installation

Wenn du die neue Version direkt im neu entpackten Ordner betreiben und
deine bisherigen Daten dorthin umziehen möchtest:

1. Wähle auf Seite 1 **Take over the settings of an existing installation
    (update)**.
2. Wähle den alten Installationsordner aus der Liste oder über
    **Browse...**.
3. Klicke auf **Next >** und auf Seite 4 auf **Install**.

**Was passiert dabei?**
- Der bisherige Ordner bleibt unverändert als Reserve liegen.
- `etc\gnos.ini`, `etc\mercury.ini`, `etc\direwolf.conf` sowie der gesamte
    Ordner `var\` (Mailbox, MHeard, empfangene Dateien) werden in den neuen
    Ordner kopiert.
- Pfade in `gnos.ini` werden auf den neuen Ordner umgeschrieben und neue
    Konfigurationsschlüssel ergänzt.
- Desktop-Symbol und Firewall-Regeln werden auf den neuen Ordner
    umgestellt.

---

## 5. Nach dem Setup

Nach dem erfolgreichen Abschluss des Assistenten muss Folgendes zu sehen
sein:

- Auf der letzten Seite des Assistenten stand unten links grün **`Set up.`**
    und im Protokoll **`Done. gnos-ng is set up.`**.
- Auf deinem Desktop liegt das Programmsymbol **`gnos-ng`**.
- Im Programmordner sind unter `etc\` die Dateien `gnos.ini` und
    `windows.json` (sowie je nach Betriebsart `direwolf.conf` und/oder
    `mercury.ini`) vorhanden.
- Nach dem Klick auf **Finish** (oder per Doppelklick auf das
    Desktop-Symbol `gnos-ng`) startet `gnos-ng.exe` unsichtbar im
    Hintergrund, startet bei Bedarf Mercury oder Direwolf und öffnet die
    Weboberfläche im Browser. Wenn du das Browserfenster schließt, läuft
    gnos-ng im Hintergrund weiter; ein erneuter Klick auf das Desktop-Symbol
    öffnet die Weboberfläche wieder. Zum Beenden nutzt du in der
    Weboberfläche **gnos beenden** (**Quit gnos**).

{{include: teile/nach-dem-setup.md}}

---

## 6. Hilfe bei typischen Problemen

In der folgenden Tabelle findest du typische Meldungen und Probleme beim
Windows-Setup sowie die passende Lösung. Für die Fehlersuche speichert der
Assistent ein genaues Protokoll in `var\setup.log` (und die erkannten
Audio-Geräte in `var\mercury-devices.txt`). Mit `Setup.exe --console`
kannst du bei Bedarf auch die Textfassung des Setups starten.

| Problem / Meldung | Ursache | Lösung |
|---|---|---|
| Windows zeigt beim Start von `Setup.exe` die Warnung „Der Computer wurde durch Windows geschützt“. | `Setup.exe` ist nicht digital signiert (Windows Defender SmartScreen). | Auf **Weitere Informationen** klicken und danach **Trotzdem ausführen** wählen. |
| Meldung beim Start: `The setup was started directly from the ZIP file...` (oder Dateien wie `direwolf.exe` fehlen). | `Setup.exe` wurde direkt aus dem geöffneten ZIP-Fenster heraus gestartet. Windows löscht Dateien im Temp-Ordner wieder. | Das ZIP-Archiv zuerst per Rechtsklick → **Alle extrahieren…** vollständig in einen eigenen Ordner (z. B. `C:\gnos`) entpacken und `Setup.exe` dort starten. |
| Meldung beim Start: `This setup was started inside a folder that is not a place for a new installation...`. | Das neue Paket wurde in einen bereits vorhandenen gnos-ng-Ordner oder einen unvollständigen Update-Ordner entpackt. | Das ZIP-Archiv in einen neuen, komplett leeren Ordner entpacken und `Setup.exe` von dort starten. |
| Windows blockiert `Setup.exe` oder DLL-Dateien nach dem Entpacken. | Windows hat die heruntergeladene ZIP-Datei als „aus dem Internet stammend“ gesperrt. | Vor dem Entpacken: Rechtsklick auf die ZIP-Datei → **Eigenschaften** → **Zugelassen** anhaken → **Übernehmen**. Wurde bereits entpackt: in einer PowerShell `Get-ChildItem -Path C:\gnos -Recurse | Unblock-File` ausführen. |
| `No sound cards detected` oder USB-Soundkarte des Funkgeräts fehlt. | Funkgerät ausgeschaltet, USB-Kabel fehlt (oder ist ein reines Ladekabel) oder USB-Treiber nicht installiert. | Funkgerät einschalten, USB-Kabel direkt am PC anschließen, Treiber prüfen, `var\mercury-devices.txt` kontrollieren und Setup neu starten. |
| `No COM port found - PTT is not possible without a serial port.` | Unter Windows ist kein serieller Anschluss (COM-Port) für das Funkgerät vorhanden. | USB-Verbindung und Treiber (z. B. Silicon Labs CP210x) im Windows-Geräte-Manager unter „Anschlüsse (COM & LPT)“ prüfen. |
| Im System check erscheint beim COM-Port `in use by another program`. | Ein anderes Programm (z. B. Logbuch, WSJT-X, FLDIGI) belegt die serielle Schnittstelle. | Alle anderen Funkprogramme schließen, die auf den COM-Port zugreifen, und das Setup neu starten. |
| PTT-Test schaltet das Funkgerät nicht (`PTT test failed` oder `The radio did not transmit`). | Falscher COM-Port (z. B. Port A statt Port B bei Icom), falsche Leitung (`rts`/`dtr`), falsche Baudrate oder falsche Menü-Einstellung am Funkgerät. | Port und Leitung prüfen (bei Icom IC-7100 ist CAT Port A und serielles PTT Port B; bei Yaesu ist CAT `Enhanced` und PTT `Standard`). Im Funkgeräte-Menü `USB SEND` passend einstellen und Test wiederholen. |
| Funkgerät tastet beim Test, aber es wird kein Ton übertragen (oder falsches Audio). | Im Funkgerät steht `DATA MOD` nicht auf `USB`, oder es wurde eine PC-Soundkarte statt `USB Audio CODEC` gewählt. | Im Funkgeräte-Menü `DATA MOD = USB` einstellen. Auf Seite 3 für Capture/Playback bzw. `ADEVICE` unbedingt die USB-Soundkarte des Funkgeräts wählen. |
| `Mercury did not open port 8300` beim Teststart auf Seite 4. | Port `8300` ist durch eine bereits laufende Mercury-Instanz belegt, oder die Soundkarten-Einstellung in `etc\mercury.ini` passt nicht. | Prüfen, ob noch ein altes `mercury.exe` läuft (es darf nur eine Mercury-Instanz laufen), und in `var\mercury.err.log` sowie `var\mercury.out.log` nachsehen. |
| Warnung bei MeshCom wegen Rufzeichen `DB0SEP-12`. | Im Feld **Callsign** unter **Your MeshCom node** wurde versehentlich die BBS-Adresse `DB0SEP-12` statt des eigenen Knotens eingetragen. | Das Rufzeichen deines **eigenen** MeshCom-Knotens (z. B. `DF4QB-1`) eintragen, sonst verwirft gnos-ng Direktnachrichten. |
| Weboberfläche (Port `8780`) ist von anderen Geräten im Heimnetz nicht erreichbar oder Port `8780` belegt. | Auf Seite 4 war `only this computer` gewählt, die Firewall-Abfrage (UAC) wurde abgelehnt oder ein anderes Programm nutzt Port `8780`. | Auf Seite 4 **also home network (LAN)** wählen und die Firewall-Abfrage mit **Ja** bestätigen; ggf. prüfen, ob bereits ein anderes Programm auf Port `8780` läuft. |
| Virenscanner meldet oder verschiebt `Setup.exe` oder `gnos-ng.exe` in Quarantäne. | Nicht signierte EXE-Dateien lösen bei manchen Virenscannern einen Fehlalarm aus. | Das Paket mit der Prüfsumme in `SHA256SUMS` der Veröffentlichung vergleichen und den Installationsordner bei Bedarf als Ausnahme im Virenscanner hinterlegen. |

---

## 7. Begriffe

{{include: teile/begriffe.md}}
