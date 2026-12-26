<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-de-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-de-light.svg">
  <img alt="GNOS-NG — Multinachrichtenzentrale bei DB0SEP / DL4QB" src="assets/banner-de-light.svg" width="100%">
</picture>

<br>

<a id="top"></a>**Deutsch** · [English ⬇](#english-version)

<br>

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Plattformen](https://img.shields.io/badge/Plattform-Linux%20%7C%20Raspberry%20Pi%20%7C%20Windows-0284C7?style=flat-square)](#schnelleinstieg--in-2-minuten-einsatzbereit)
[![Kreuz-Zentrale](https://img.shields.io/badge/Kreuz--Zentrale-UKW%20%E2%86%94%20KW%20%E2%86%94%20HAMNET%20%E2%86%94%20MeshCom-10B981?style=flat-square)](#warum-gnos-ng--datenkommunikation-der-nächsten-generation)
[![Aktuelles Release](https://img.shields.io/badge/Download-Aktuelles%20Release-F59E0B?style=flat-square&logo=github)](https://github.com/DL4QB/gnos-ng/releases)
[![Lizenz](https://img.shields.io/badge/Lizenz-GPL--2.0--or--later-6366F1?style=flat-square)](LICENSE)

<h3>
  Multinachrichtenzentrale bei DB0SEP / DL4QB —<br>
  dezentrale Amateurfunk-Datenkommunikation mit Kreuzkommunikation über UKW, KW, MeshCom &amp; HAMNET.
</h3>

<p>
  <a href="https://github.com/DL4QB/gnos-ng/releases"><b>⬇ Aktuelles Release herunterladen</b></a> ·
  <a href="https://www.youtube.com/channel/UCyLGbhcqtbWBfpgxeE38jQg"><b>🎬 Tutorial-Videos (DE &amp; EN)</b></a> ·
  <a href="#-warum-gnos-ng--datenkommunikation-der-nächsten-generation">Warum GNOS-NG?</a> ·
  <a href="#-blick-ins-lagezentrum--menü-rundgang">Oberfläche &amp; Funktionen</a> ·
  <a href="#-schnelleinstieg--in-2-minuten-einsatzbereit">In 2 Minuten starten</a>
</p>

<p>
  🎬 <b>Tutorial-Videos (Deutsch &amp; English):</b>
  <a href="https://www.youtube.com/channel/UCyLGbhcqtbWBfpgxeE38jQg"><b>▶ Alle Video-Tutorials ansehen (YouTube: Deutsch &amp; Englisch)</b></a>
</p>

<p>
  📘 <b>Setup-Handbücher (PDF, einsteigerfreundlich, bebildert):</b>
  <a href="SETUP-MANUAL-LINUX.pdf">Linux / Raspberry Pi</a> ·
  <a href="SETUP-MANUAL-WINDOWS.pdf">Windows</a>
</p>

<p>
  🌐 <b>Handbuch Netzszenarien (PDF, bebildert):</b>
  <a href="NETWORK-SCENARIOS-MANUAL-DE.pdf">Deutsch</a> ·
  <a href="NETWORK-SCENARIOS-MANUAL-EN.pdf">English</a>
</p>

</div>

> ## 📬 DB0SEP ist die Mailbox — GNOS-NG ist dafür vorkonfiguriert
>
> **DB0SEP ist die zentrale Mailbox und der Mailserver im Netz.** GNOS-NG ist ab Werk auf die Zusammenarbeit mit **DB0SEP** eingestellt: Mail-Forwarder **`DB0SEP-2`**, MeshCom-Knoten **`DB0SEP-12`** und KW-Weg **`DL4QB-2`** (BBS DB0SEP-2) sind bereits voreingestellt.
>
> **Fast nichts manuell konfigurieren:** Im Wesentlichen nur das eigene **Rufzeichen** eintragen (Funkgerät/Schnittstelle werden automatisch erkannt bzw. ausgewählt) — **Mailbox, Mail-Abholung, Rundrufe, Medien-Pinnwand und Convers** arbeiten mit **DB0SEP** als eigentlicher Mailbox zusammen.

> ## ⚠️ Wichtig: MeshCom only ist stark eingeschränkt
>
> Mit der Betriebsart **MeshCom only** funktioniert gnos-ng **nur sehr eingeschränkt**. Ohne eigene Funk- oder HAMNET-Anbindung stehen im Wesentlichen nur kurze MeshCom-Nachrichten (Chat, Gruppen, Live) zur Verfügung; **Postfach-Mails senden/empfangen, Mailbox/BBS, Rundrufe, Convers, Dateien/Medien und die vollständige Mailzustellung funktionieren nicht oder nur eingeschränkt.**
>
> **Alle Funktionen von gnos-ng sind erst mit einer UKW- oder HAMNET-Verbindung verfügbar.** Für den vollen Funktionsumfang eine UKW- (Packet Radio/Direwolf) oder HAMNET-Verbindung einrichten.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/01-hud-control-room.png" alt="GNOS-NG Web-Lagezentrum (HUD)" width="100%"><br>
      <sub><b>Web-Lagezentrum (HUD)</b> — Status-Ampel, 1h-Aktivitätsringe für KW/UKW/MeshCom, 24h-Verkehr &amp; Live-Monitor</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/02b-mesh-topology.png" alt="GNOS-NG Mesh-Routing Topologie" width="100%"><br>
      <sub><b>Hybrides Mesh-Routing (Menü: Mesh-Routing)</b> — Selbstorganisierende Topologie über UKW &amp; HAMNET über mehrere Hops</sub>
    </td>
  </tr>
</table>

> **📡 HAMNET-Zugang:** Das **HAMNET** ist ohne Aktivierungsschlüssel nutzbar – mit deinem Amateurfunk-Rufzeichen verbinden und loslegen. Ein Schlüssel ist optional und wird nur benötigt, wenn der Betreiber eines Servers die Schlüsselpflicht einschaltet.
>
> **🌐 HAMNET per VPN nutzen:** Du kannst das HAMNET auch ganz simpel per VPN nutzen — ohne eigene HAMNET-Richtfunkanbindung. Die Einrichtung unter **[vpn.hamnet.network/w/](https://vpn.hamnet.network/w/)** funktioniert ganz unkompliziert über deinen **DARC-Login**.

---

## ⚡ Warum GNOS-NG? — Datenkommunikation der nächsten Generation

Klassischer Packet-Radio hat gezeigt, wie leistungsfähig unabhängige Funknetze sein können — doch bisherige Software steckte oft in starren Einband-Inseln, manuell gepflegten Weiterleitungen und reinen Textterminals fest.

**GNOS-NG greift die Idee von KA9Q NOS / Packet-Radio auf und entwickelt sie zu einer modernen, multifunktionalen Nachrichtenzentrale weiter.** Statt getrennte Werkzeuge für UKW, Kurzwelle, LoRa-MeshCom, BBS-Mailboxen und Dateitransfer zu jonglieren, verbindet GNOS-NG **alle digitalen Amateurfunkwege** unter einer gemeinsamen Oberfläche — mit **echter Kreuzkommunikation**:

<table>
  <tr>
    <td width="33%" valign="top">
      <h4>🔀 Echte Kreuzkommunikation</h4>
      <p>Nachrichten, Rubriken und Routen fließen nahtlos <b>zwischen UKW/70cm, Kurzwelle (KW), HAMNET und MeshCom</b>. Eine 2m-Portabelstation erreicht Stationen im HAMNET, während MeshCom-LoRa-Handgeräte automatische Abholhinweise erhalten.</p>
    </td>
    <td width="33%" valign="top">
      <h4>🕸️ Selbstorganisierendes Mesh</h4>
      <p>Stationen finden ihre Nachbarn automatisch per <code>HELLO</code>-Bake und ermitteln bei Bedarf Multi-Hop-Pfade über <b>hybrides RIP- + DSR-Routing</b> — inklusive Ende-zu-Ende-Zustellquittung und selbstständigem Ausweichen bei Linkausfall.</p>
    </td>
    <td width="33%" valign="top">
      <h4>📡 Lokal, autark &amp; überall bedienbar</h4>
      <p>Alle Daten liegen lokal in SQLite auf deinem Raspberry Pi, Linux-Rechner oder Windows-Laptop — <b>ohne Cloud, ohne Internetzwang</b>. Steuerbar per Browser am Desktop, am Smartphone im WLAN oder klassisch per SSH/Terminal.</p>
    </td>
  </tr>
</table>

| Klassische Einzelprogramme | **GNOS-NG Nachrichtenzentrale** |
|---|---|
| Getrennte Tools für Direwolf/UKW, KW-Modems, MeshCom & BBS | **Eine Plattform** mit Kreuzkommunikation über UKW FX.25, KW Mercury/VARA-ARQ, HAMNET & MeshCom |
| Manuelle Digipeater-Ketten & starres Weiterleiten | **Selbstorganisierendes Mesh-Routing** (RIP `HELLO` + bedarfsweise DSR-Routensuche) |
| Mails ohne Rückmeldung | **Ende-zu-Ende-Zustellquittung** & Pfadverfolgung direkt in der Mailliste |
| Reiner ASCII-Text | **Medien-Pinnwand (`IMGSYNC`)** für komprimierte **AVIF/WebP-Fotos** & **Codec2-Sprachnachrichten** |
| Mühsame Einrichtung von COM-Ports, Soundkarten & PTT | **Automatische Geräteerkennung** für Icom/Yaesu-Transceiver, USB-Audio & Geräteprofile |
| Nur Kommandozeile | **Dunkles Lagezentrum (HUD)**, helle Stationszentrale, Mobil-Ansicht & geteilte TUI |

### Kreuzkommunikation im praktischen Einsatz

- **Fieldday & Portabelbetrieb:** Laptop oder Raspberry Pi per USB an den Transceiver anschließen. GNOS-NG erkennt Funkgerät und Soundkarte automatisch, funkt auf **UKW mit 2400 Bd QPSK + FX.25** oder auf **Kurzwelle per Mercury VARA-ARQ** und macht dein Tablet oder Handy im lokalen WLAN zur mobilen Funkzentrale.
- **Autarker Notfunk ohne Infrastruktur:** Wenn Mobilfunk und Internet ausfallen, arbeitet jede Station unabhängig weiter. Stelle eine als **`NOTFUNK-DRINGEND`** markierte Lagekarte oder eine kurze **FreeDV-/Codec2-Sprachmeldung** auf die Medien-Pinnwand — kompakte Vorschauen werden sofort priorisiert synchronisiert, und das Mesh-Routing umgeht ausgefallene Stationen eigenständig.
- **Brücke zwischen Funkwegen & Netzen:** Stationen mit UKW und HAMNET vermitteln ihre Nachbarschaft medienübergreifend. Eine reine UKW-Station kommuniziert mühelos mit HAMNET-Knoten, während über MeshCom-LoRa portabel erreichbare Funkfreunde zeitgleich über neue Mails benachrichtigt werden.

---

## 📸 Blick ins Lagezentrum — Menü-Rundgang

> Sämtliche Aufnahmen stammen aus einer laufenden **GNOS-NG**-Instanz mit realistischen Beispieldaten und zeigen den Funktionsumfang direkt aus dem linken Bedienmenü.

### 1. Hybrides Mesh-Routing — Nachbarn, Linkqualität & Medienwechsel

GNOS-NG bewertet laufend die bidirektionale Verbindungsqualität (`RX quality` / `Their quality`) über **UKW** und **HAMNET**. Ist ein Ziel über beide Wege erreichbar, nutzt GNOS-NG den schnellsten Pfad und hält die Funkstrecke als Ausfallreserve bereit — inklusive bedarfsweiser **DSR-Routensuche** über mehrere Hops.

<p align="center">
  <img src="assets/screenshots/02-mesh-routing.png" alt="GNOS-NG Mesh-Routing Nachbarn und Routentabelle" width="100%">
</p>

---

### 2. Postfach mit Zustellquittung & Dateianhängen

Schreibe Mails offline samt Dateianhang und Verteilerlisten. GNOS-NG wählt automatisch den optimalen Weg (`Direkt` → `Multi-Hop-Mesh` → `BBS-Forwarder` → `MeshCom-Hinweis`). Im Ordner **Gesendet** bestätigt ein **grüner Haken**, dass die Gegenstation die Mail über mehrere Mesh-Hops quittiert hat; gelb zeigt eine noch ausstehende Endquittung.

<p align="center">
  <img src="assets/screenshots/03-mail-receipts.png" alt="GNOS-NG Postfach mit Zustellquittung und Anhang" width="100%">
</p>

---

### 3. MeshCom-Anbindung & Priorisierte Rundrufe

Verfolge **MeshCom**-Live-Streams, Gruppenkanäle (z. B. `262`) und Direktnachrichten direkt neben dem klassischen Funkbetrieb — und sende angeheftete **Rundrufe & Baken** mit Digipeater-Bestätigung (`✓`) und automatischem Abgleich zwischen den Stationen (`↺`).

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/08-meshcom.png" alt="GNOS-NG MeshCom Live und Gruppen" width="100%"><br>
      <sub><b>MeshCom</b> — Live-Stream, Gruppen-Tabs, DMs &amp; netzübergreifende Hinweise</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/10-broadcasts.png" alt="GNOS-NG Rundruf und Bake" width="100%"><br>
      <sub><b>Rundruf &amp; Bake</b> — Prio-Meldungen, Filter &amp; Digipeater-Bestätigung</sub>
    </td>
  </tr>
</table>

---

### 4. Dezentrale Medien-Pinnwand (`IMGSYNC`) & Helle Stationszentrale

Versende Fotos direkt per Kamera oder Dateiauswahl oder nimm kurze **FreeDV-/Codec2-Sprachnachrichten** im Browser auf — auf winzige **AVIF-/WebP-Größen** komprimiert für schmalbandige UKW- und HAMNET-Wege. Lieber eine helle Oberfläche? Wechsle jederzeit in die **klassische helle Ansicht** für direkten Funk-Chat, Convers-Räume und Dateitransfers.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/04-media-board.png" alt="GNOS-NG Dezentrale Medien-Pinnwand" width="100%"><br>
      <sub><b>Medien-Pinnwand (IMGSYNC)</b> — Komprimierte Bilder, NOTFUNK-DRINGEND &amp; Codec2-Sprache</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/05-radio-chat-light.png" alt="GNOS-NG Helle Stationszentrale mit Funk-Chat" width="100%"><br>
      <sub><b>Funk-Chat (Hell)</b> — Direkte QSOs, SHA-256-Dateitransfer, Convers &amp; Live-Monitor</sub>
    </td>
  </tr>
</table>

---

### 5. Funk-Ports, Gehörte Stationen (MHeard) & Geräteprofile („Meine Funkgeräte“)

Behalte **UKW-Direwolf**, **KW-Mercury** und **HAMNET** im Blick, sieh alle gehörten Stationen medienübergreifend unter **Gehörte Stationen** und wechsle mit einem Klick zwischen deinen Transceivern (**Meine Funkgeräte**, z. B. `IC-9700` Station, `IC-7100` Portabel, `IC-705` SOTA) samt sicherem Rückfall auf das vorherige Gerät.

<table>
  <tr>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/11-ports-hamnet.png" alt="GNOS-NG Funk-Ports und Modem" width="100%"><br>
      <sub><b>Funk-Ports &amp; Modem</b> — UKW, KW &amp; HAMNET-Status</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/12-mheard.png" alt="GNOS-NG Gehörte Stationen MHeard" width="100%"><br>
      <sub><b>Gehörte Stationen</b> — Alle Wege in einer Übersicht</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/13-my-radios.png" alt="GNOS-NG Meine Funkgeräte" width="100%"><br>
      <sub><b>Meine Funkgeräte</b> — Profilwechsel mit Schutz-Rollback</sub>
    </td>
  </tr>
</table>

---

### 6. Mobile Web-UI & Geteilte Terminal-Oberfläche (TUI)

Nimm das Lagezentrum auf dem Smartphone mit ins Shack oder ins Feld — oder arbeite klassisch per SSH/Konsole in der geteilten **Textual-/curses-Oberfläche** mit Eingabezeile, Statusstreifen, Mehrfenster-Reitern und farbigem Live-Monitor.

<table>
  <tr>
    <td width="32%" align="center" valign="top">
      <img src="assets/screenshots/06-mobile-hud.png" alt="GNOS-NG Mobile Weboberfläche" width="100%"><br>
      <sub><b>Mobile Web-UI</b> — Optimiert für Smartphone &amp; Tablet</sub>
    </td>
    <td width="68%" align="center" valign="top">
      <img src="assets/screenshots/07-tui-terminal.png" alt="GNOS-NG Geteilte Terminal-Oberfläche" width="100%"><br>
      <sub><b>Terminal-UI (Textual / curses)</b> — Schneller Tastaturbetrieb über Konsole oder SSH</sub>
    </td>
  </tr>
</table>

---

## 🌐 Architektur & Kreuzkommunikation im Detail

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/network-architecture-de-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/diagrams/network-architecture-de-light.svg">
  <img alt="GNOS-NG Multi-Transport- und Mesh-Architektur" src="assets/diagrams/network-architecture-de-light.svg" width="100%">
</picture>

</div>

### Intelligente Wegwahl & Ausfallsicherheit bei Mails

```mermaid
flowchart LR
    A["Ausgehende Mail<br/>(SQLite-Warteschlange)"] --> B{"Ziel direkt hörbar<br/>oder per HAMNET?"}
    B -- Ja --> C["Direktzustellung<br/>(HAMNET / UKW / KW)"]
    B -- Nein --> D{"Mesh-Route vorhanden<br/>(RIP / DSR)?"}
    D -- Ja --> E["Weiterleitung über 1. Hop<br/>(+ DSR-Routensuche)"]
    D -- Nein --> F{"Mailforwarder / BBS<br/>eingerichtet?"}
    F -- Ja --> G["Relay über BBS<br/>(Store & Forward)"]
    F -- Nein --> H["MeshCom-Abholhinweis<br/>(falls erreichbar)"]
    C --> I["✓ Zustellquittung"]
    E --> I
    G --> I
```

<details>
<summary><b>Aufklappen für die vollständige Übersicht aller implementierten Module</b></summary>

- **Funk- und Datenwege (Kreuzkommunikation):**
  - **UKW / 70cm (`direwolf`):** AX.25 Layer-2 + **FX.25**-Vorwärtsfehlerkorrektur (`2400 Bd` QPSK Standard, `1200 Bd` AFSK optional), dynamische UKW-Kanalfairness auf der Zentralstation.
  - **Kurzwelle (`mercury`):** **VARA-kompatibles ARQ** (Control `8300` / Data `8301` inkl. SNR-Verlauf) sowie **Broadcast-KISS/TCP** (`8100`), plus `modem = auto` Frequenz-/Modemumschaltung über `rigctld`.
  - **HAMNET:** Authentifizierter KISS/TCP-Tunnel als schnelle Brücke zwischen HF/UKW-Stationen und dem HAMNET-IP-Backbone.
  - **MeshCom:** Direktanbindung an deinen LoRa-MeshCom-Knoten (`EXTUDP`, Port `1799`) für Direktnachrichten, Gruppen, Live-Stream und automatische Mail-Abholhinweise.
- **Nachrichten, BBS, Medien & Konferenzen:**
  - **Postfach & Internet-Gateway:** Lokale SQLite-Ablage (Eingang, Gesendet, Warteschlange, Gesperrt), 50-KB-Base85-Dateianhänge, Adressbuch & Verteilerlisten, Mail-Monitor/Prüfung, Multi-Hop-Quittungen, optionales Internet-E-Mail-Gateway (`mi:`).
  - **Packet-BBS:** Öffentliche Rubriken, OpenBCM-kompatibles Store & Forward (`bbs_fwd.ini`), abonnierter Rubriken-Abgleich, `MYBBS` und integrierter **7PLUS**-Download-Manager.
  - **Medien-Pinnwand (`IMGSYNC`):** AVIF-/WebP-Komprimierung im Browser, Kamera-Schnappschuss, FreeDV-/Codec2-Sprachaufnahme, `NOTFUNK-DRINGEND`-Priorisierung, SHA-256-Deduplizierung und zweistufiger Abgleich über HAMNET & UKW/70cm.
  - **Rundrufe, Convers & Dateien:** Angeheftete Rundrufe, Digipeater-Bestätigung, Convers-Raum `#gnos` + Funk-`INVITE`/`ACCEPT`, lokales Telnet-Gateway und SHA-256-geprüfter Dateitransfer (`FILE/FDATA/FEND/FACK`; klassisches TCP/IP-FTP ist bewusst nicht enthalten).
- **Hardware-Erkennung & Betriebssicherheit:**
  - **Plug & Play für Transceiver:** Erkennt Icom CI-V (`IC-7100`, `IC-7300`, `IC-7610`, `IC-705`, `IC-9700`), Yaesu (`FT-991 / FT-991A`), USB-Audio-Codecs und jedes Hamlib-Gerät (`rigctl -l`) sowie gemeinsame `rigctld`-Instanzen.
  - **Signierte Selbst-Updates & Sicherung:** Web-Update mit **RSA-3072 PKCS#1 v1.5 + SHA-256**-Prüfung (`gnos_ng/updater/release_key.py`), Sendeschutz (`txguard`), automatischem 3-Versuche-Rollback und Komplettsicherung/-wiederherstellung.

</details>

---

## 🚀 Schnelleinstieg — In 2 Minuten einsatzbereit

Starte direkt mit den fertigen Installationspaketen von **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)** — alles Nötige ist entweder schon im Paket enthalten oder wird vom Setup-Assistenten automatisch eingerichtet.

| Plattform | Voraussetzungen | Vom Setup mitgebracht / eingerichtet |
|---|---|---|
| **Windows** | Windows 10 oder 11 (64-Bit), optional USB-Funkgerät | **Portables Komplettpaket (.zip)** inkl. Python, Textual, **Mercury** und **Direwolf** — keine Systeminstallation |
| **Linux / Raspberry Pi** | Debian 13 (Trixie) oder Raspberry Pi OS (`arm64` / `amd64`), Python **3.9+** | Geführtes `./setup.sh` richtet Mercury (HERMES-`apt`), `rigctld`, `systemd`-Dienst & `Textual`-UI ein |

### Windows (Portables Komplettpaket — ohne Vorinstallation)

1. Lade **`gnos-ng-windows-portable-<version>.zip`** von **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)** herunter.
2. Entpacke das gesamte ZIP-Archiv in einen eigenen Ordner (z. B. `C:\gnos-ng`) — **nicht direkt aus der ZIP-Ansicht starten**.
3. Starte **`Setup.exe`** (bei SmartScreen auf *„Weitere Informationen → Trotzdem ausführen“* klicken).
4. Wähle im grafischen Assistenten deine Betriebsart (mit Funkgerät, nur MeshCom oder nur HAMNET), dein Rufzeichen sowie Soundkarte/PTT.
5. Starte jederzeit mit **`gnos-ng.exe`** — dein Browser öffnet automatisch die Weboberfläche (Initialpasswort: `admin`, wird beim ersten Login direkt geändert).

> Weitere Windows-Hinweise: [`windows/SETUP.md`](windows/SETUP.md) · [`windows/README-WINDOWS.md`](windows/README-WINDOWS.md) · [`windows/portable/README.md`](windows/portable/README.md)

### Linux / Raspberry Pi (Geführtes Setup)

```bash
# gnos-ng-install-<version>.tar.gz von GitHub Releases laden, entpacken und starten:
./setup.sh --check-only   # optional: nur Voraussetzungen prüfen
./setup.sh                # interaktives Setup (Funkgerät, nur MeshCom oder nur HAMNET)
./start.sh                # GNOS-NG starten
```

### Erstanmeldung & Bebilderte Handbücher (PDF)

- **Browser-Zugang:** Öffne `https://localhost:8780/` (bzw. die LAN-IP), bestätige einmalig das lokale selbstsignierte TLS-Zertifikat, melde dich mit `admin` an und vergib sofort dein eigenes Passwort.
- **Schritt-für-Schritt-Handbücher:** Die ausführlichen, bebilderten Einsteiger-PDFs für Linux und Windows [`SETUP-MANUAL-LINUX.pdf`](SETUP-MANUAL-LINUX.pdf) und [`SETUP-MANUAL-WINDOWS.pdf`](SETUP-MANUAL-WINDOWS.pdf) im Hauptordner des Repositorys; die bearbeitbaren Quellen liegen in [`setup-manual/`](setup-manual/). Dieselben PDFs hängen an jedem **[GitHub-Release](https://github.com/DL4QB/gnos-ng/releases)**.
- **Handbuch Netzszenarien:** Standard-Netz nutzen, einen zweiten Master per HAMNET abgleichen lassen oder ein eigenes, unabhängiges Netz (mit eigenen HAMNET-Schlüsseln) aufbauen: [`NETWORK-SCENARIOS-MANUAL-DE.pdf`](NETWORK-SCENARIOS-MANUAL-DE.pdf) (Deutsch) und [`NETWORK-SCENARIOS-MANUAL-EN.pdf`](NETWORK-SCENARIOS-MANUAL-EN.pdf) (Englisch); Quellen in [`network-scenarios-manual/`](network-scenarios-manual/).
- **Beispielkonfigurationen & Dienstvorlagen:** [`examples/`](examples/) · [`etc/systemd/`](etc/systemd/).

---

## 🔒 Sicherheit, Updates & Zuverlässigkeit

- **RSA-3072-signierte Selbst-Updates:** Jedes Web-Update prüft `SHA256SUMS.sig` gegen den eingebauten öffentlichen Schlüssel (`gnos_ng/updater/release_key.py`) per **RSA-3072 PKCS#1 v1.5 + SHA-256**, bevor neue Dateien entpackt werden.
- **Sendeschutz beim Neustart:** Updates und Funkgerätewechsel warten zuverlässig, bis laufende Aussendungen abgeschlossen sind (`txguard`).
- **Automatisches Rollback nach 3 Versuchen:** Startet eine neue Version nicht sauber, stellt der integrierte Watchdog automatisch die vorherige Installation samt Konfiguration wieder her.
- **Komplettsicherung auf Knopfdruck:** Exportiere und lade vollständige Stations-Snapshots (Konfiguration, SQLite-Postfach/BBS, Schlüssel) jederzeit unter *Einstellungen → Sicherung*.

---

## 📡 Spezielle Dienste & Optionen bei DB0SEP

Bestimmte zentrale Funktionen und Dienste stehen **ausschließlich bei der Station DB0SEP** zur Verfügung (nicht auf beliebigen eigenen Stationen). Eine Übersicht und Beschreibung dieser speziellen DB0SEP-Optionen findest du direkt auf der QRZ-Seite von DB0SEP:

- **🔗 [qrz.com/db/DB0SEP](https://www.qrz.com/db/DB0SEP)** — Dokumentation der exklusiv bei **DB0SEP** nutzbaren Optionen und Dienste.

---

## 💬 Unterstützung, Mitarbeit & Lizenz

- **Fragen, Ideen & Fehlerberichte:** Bitte über **[GitHub Issues](https://github.com/DL4QB/gnos-ng/issues)** melden (inkl. Betriebssystem, Version aus `CHANGELOG.md` und anonymisierten Logs — niemals `gnos.ini`, HAMNET-Schlüssel oder Passwörter hochladen).
- **Änderungsprotokoll:** [`RELEASE-NOTES.md`](RELEASE-NOTES.md) · [`CHANGELOG.md`](CHANGELOG.md)
- **Kontakt:** **DL4QB** (dl4qb (ät) darc (punkt) de)
- **Lizenz:** **GPL-2.0-or-later** — siehe [`LICENSE`](LICENSE) und [`pyproject.toml`](pyproject.toml). Mitgelieferte Drittkomponenten wie Mercury unter `vendor/mercury/` unterliegen ihrer jeweiligen eigenen Lizenz.

---

<div align="center">
  <sub>Entwickelt für ausfallsichere, zukunftsfähige Amateurfunk-Datenkommunikation · 73 de DL4QB</sub>
</div>

---

<a id="english-version"></a>

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg">
  <img alt="GNOS-NG — Multi-Messaging Hub at DB0SEP / DL4QB" src="assets/banner-light.svg" width="100%">
</picture>

<br>

[Deutsch ⬆](#top) · **English**

<br>

[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Platforms](https://img.shields.io/badge/Platform-Linux%20%7C%20Raspberry%20Pi%20%7C%20Windows-0284C7?style=flat-square)](#quick-start--2-minute-install)
[![Cross-Hub](https://img.shields.io/badge/Cross--Hub-VHF%20%E2%86%94%20HF%20%E2%86%94%20HAMNET%20%E2%86%94%20MeshCom-10B981?style=flat-square)](#why-gnos-ng--a-new-generation-of-amateur-data-communication)
[![Latest Release](https://img.shields.io/badge/Download-Latest%20Release-F59E0B?style=flat-square&logo=github)](https://github.com/DL4QB/gnos-ng/releases)
[![License](https://img.shields.io/badge/License-GPL--2.0--or--later-6366F1?style=flat-square)](LICENSE)

<h3>
  Multi-Messaging Hub at DB0SEP / DL4QB —<br>
  decentralized amateur radio data communication bridging VHF, HF, MeshCom &amp; HAMNET.
</h3>

<p>
  <a href="https://github.com/DL4QB/gnos-ng/releases"><b>⬇ Download Latest Release</b></a> ·
  <a href="https://www.youtube.com/channel/UCyLGbhcqtbWBfpgxeE38jQg"><b>🎬 Tutorial Videos (DE &amp; EN)</b></a> ·
  <a href="#-why-gnos-ng--a-new-generation-of-amateur-data-communication">Why GNOS-NG?</a> ·
  <a href="#-inside-the-control-room--sidebar-tour">UI Tour</a> ·
  <a href="#-quick-start--2-minute-install">Install in 2 Minutes</a>
</p>

<p>
  🎬 <b>Tutorial Videos (Deutsch &amp; English):</b>
  <a href="https://www.youtube.com/channel/UCyLGbhcqtbWBfpgxeE38jQg"><b>▶ Watch all Video Tutorials (YouTube: Deutsch &amp; English)</b></a>
</p>

<p>
  📘 <b>Setup manuals (PDF, beginner-friendly, illustrated; written in German):</b>
  <a href="SETUP-MANUAL-LINUX.pdf">Linux / Raspberry Pi</a> ·
  <a href="SETUP-MANUAL-WINDOWS.pdf">Windows</a>
</p>

<p>
  🌐 <b>Network scenarios manual (PDF, illustrated):</b>
  <a href="NETWORK-SCENARIOS-MANUAL-EN.pdf">English</a> ·
  <a href="NETWORK-SCENARIOS-MANUAL-DE.pdf">Deutsch</a>
</p>

</div>

> ## 📬 DB0SEP is the mailbox — GNOS-NG comes preconfigured for it
>
> **DB0SEP is the central mailbox and mail server on the network.** GNOS-NG is ready out of the box to work with **DB0SEP**: mail forwarder **`DB0SEP-2`**, MeshCom node **`DB0SEP-12`** and HF route **`DL4QB-2`** (DB0SEP-2 BBS) are already preset.
>
> **Almost nothing to configure manually:** In essence, just enter your own **callsign** (radio/interface are detected or selected automatically) — **mailbox, mail retrieval, broadcasts, media board and Convers** work with **DB0SEP** as the actual mailbox.

> ## ⚠️ Important: MeshCom only is very limited
>
> With the **MeshCom only** installation mode, gnos-ng works **only in a very limited way**. Without a VHF/UHF radio or HAMNET connection, essentially only short MeshCom messages (chat, groups, live) are available; **sending/receiving mailbox mail, mailbox/BBS, broadcasts, Convers, files/media and full mail delivery do not work or are severely limited.**
>
> **All gnos-ng features are available only with a VHF/UHF or HAMNET connection.** For the full feature set, configure a VHF/UHF (packet radio/Direwolf) or HAMNET connection.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/01-hud-control-room.png" alt="GNOS-NG Control Room HUD" width="100%"><br>
      <sub><b>Control Room (HUD)</b> — Live status lamp, 1 h activity rings across HF/VHF/MeshCom, 24 h traffic &amp; packet monitor</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/02b-mesh-topology.png" alt="GNOS-NG Hybrid Mesh Routing Topology" width="100%"><br>
      <sub><b>Hybrid Mesh Routing (Sidebar: Mesh routing)</b> — Self-organizing topology bridging VHF &amp; HAMNET across multiple hops</sub>
    </td>
  </tr>
</table>

> **📡 HAMNET Access:** **HAMNET** works without an activation key — connect with your amateur radio callsign and start. A key is optional and only needed when a server operator enables the key requirement.
>
> **🌐 Using HAMNET via VPN:** You can also access HAMNET very easily via VPN — no dedicated RF HAMNET link required. Setup at **[vpn.hamnet.network/w/](https://vpn.hamnet.network/w/)** works simply with your **DARC login**.

---

## ⚡ Why GNOS-NG? — A New Generation of Amateur Data Communication

Classic Packet Radio proved that amateurs could build independent digital networks — yet most tools remained stuck in isolated single-band silos, static paths, and 80×25 text terminals.

**GNOS-NG takes the spirit of KA9Q NOS / Packet Radio and evolves it into a modern, multifunctional communications hub.** Instead of running separate programs for VHF, shortwave, LoRa MeshCom, BBS bulletins, and file exchange, GNOS-NG unites **every digital amateur path** inside one sleek, zero-cloud platform with **true cross-communication**:

<table>
  <tr>
    <td width="33%" valign="top">
      <h4>🔀 True Cross-Communication</h4>
      <p>Messages, bulletins, and routes move seamlessly <b>across VHF/UHF, HF Shortwave, HAMNET, and MeshCom</b>. A 2m portable station can reach a peer over HAMNET, while MeshCom LoRa handhelds get instant mail-pickup alerts.</p>
    </td>
    <td width="33%" valign="top">
      <h4>🕸️ Self-Organizing Mesh</h4>
      <p>Stations discover neighbors automatically via <code>HELLO</code> beacons and compute multi-hop paths on demand with <b>Hybrid RIP + DSR Routing</b> — including end-to-end delivery receipts and automatic detouring when a relay drops.</p>
    </td>
    <td width="33%" valign="top">
      <h4>📡 Local-First &amp; Ready Anywhere</h4>
      <p>Everything stays locally on your Raspberry Pi, Linux box, or Windows laptop in SQLite — <b>no cloud, no internet required</b>. Control your entire station from a desktop browser, smartphone on Wi-Fi, or SSH terminal.</p>
    </td>
  </tr>
</table>

| Legacy Single-Mode Setup | **GNOS-NG Communications Hub** |
|---|---|
| Separate apps for Direwolf/VHF, HF modems, MeshCom & BBS | **One unified hub** bridging VHF FX.25, HF Mercury/VARA-ARQ, HAMNET & MeshCom |
| Manual digipeater chains & blind forwarding | **Automatic Hybrid Mesh Routing** (RIP `HELLO` + on-demand DSR route discovery) |
| Fire-and-forget messages | **End-to-end delivery receipts** & path tracing directly in your Mail folder |
| Plain ASCII text only | **Media Board (`IMGSYNC`)** with compressed **AVIF/WebP photos** & **Codec2 voice memos** |
| Hand-editing serial ports, audio cards & PTT | **Plug-and-play hardware detection** for Icom/Yaesu rigs, USB codecs & multi-rig profiles |
| Terminal-only operation | **Dark Control Room (HUD)**, Light Station Console, Mobile Web UI & Split-Screen TUI |

### How Cross-Communication Works in Practice

- **Field Day & SOTA Portability:** Plug a Raspberry Pi or Windows laptop into your transceiver via USB. GNOS-NG auto-detects your rig and sound card, runs **2400 Bd QPSK + FX.25** on VHF or **Mercury VARA-ARQ** on HF, and turns your tablet or phone into a wireless shack console.
- **Off-Grid Emergency Communications (EmComm):** When the internet and cell towers go dark, every station remains autonomous. Post an **`EMERGENCY-URGENT`** situation map or a **FreeDV / Codec2 voice memo** to the Media Board — compact previews sync first, urgent traffic takes priority, and multi-hop mesh routing automatically bypasses failed stations.
- **Seamless Gateway Bridging:** Dual-port stations running VHF AX.25 alongside HAMNET automatically advertise neighbors across both media. Field stations on 2 meters exchange mail, BBS rubrics, and media with HAMNET nodes transparently — while MeshCom LoRa nodes stay notified in real time.

---

## 📸 Inside the Control Room — Sidebar Tour

> Every screenshot below comes directly from a live running **GNOS-NG** instance with realistic sample traffic — showing the breadth of the left-hand sidebar menu.

### 1. Hybrid Mesh Routing — Neighbors, Quality & Multi-Medium Failover

GNOS-NG continuously measures bidirectional link quality (`RX quality` / `Their quality`) across **VHF** and **HAMNET**. When a station is reachable over both media, GNOS-NG keeps the faster route active and retains the RF path as an automatic backup — plus on-demand **DSR Route Search** for multi-hop targets.

<p align="center">
  <img src="assets/screenshots/02-mesh-routing.png" alt="GNOS-NG Mesh Routing Neighbors and Multi-Medium Routing Table" width="100%">
</p>

---

### 2. Mail with End-to-End Receipts & Attachments

Compose mail offline with attachments and distribution lists. GNOS-NG selects the smartest path automatically (`Direct` → `Multi-Hop Mesh` → `BBS Forwarder` → `MeshCom Notice`). In your **Sent** list, a **green checkmark badge** confirms the recipient received your mail across multiple hops, while an amber badge shows intermediate handoff.

<p align="center">
  <img src="assets/screenshots/03-mail-receipts.png" alt="GNOS-NG Mail with Multi-Hop Delivery Receipts and Attachment" width="100%">
</p>

---

### 3. MeshCom LoRa Integration & Priority Broadcasts

Keep **MeshCom** live streams, group channels (`262`, etc.), and direct messages right next to RF operations — and send priority-pinned **Broadcasts & Beacons** with digipeater confirmation (`✓`) and automatic cross-station synchronization (`↺`).

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/08-meshcom.png" alt="GNOS-NG MeshCom Live and Group Channels" width="100%"><br>
      <sub><b>MeshCom</b> — Live LoRa stream, group tabs, DMs &amp; cross-gateway alerts</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/10-broadcasts.png" alt="GNOS-NG Broadcast and Beacon" width="100%"><br>
      <sub><b>Broadcast &amp; Beacon</b> — Pinned priority alerts, filters &amp; digipeater confirmation</sub>
    </td>
  </tr>
</table>

---

### 4. Decentralized Media Board (`IMGSYNC`) & Light Station Console

Share photos directly from your camera or file picker, or record short **FreeDV / Codec2** voice messages in the browser — compressed to tiny **AVIF/WebP** payloads for narrow-band VHF/HAMNET links. Prefer a bright workspace? Switch anytime to the **Light Station Console** for live Radio Chat, Convers rooms, and file transfers.

<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/04-media-board.png" alt="GNOS-NG Decentralized Media Board" width="100%"><br>
      <sub><b>Media Board (IMGSYNC)</b> — Compressed photos, EMERGENCY-URGENT flag &amp; Codec2 voice</sub>
    </td>
    <td width="50%" align="center" valign="top">
      <img src="assets/screenshots/05-radio-chat-light.png" alt="GNOS-NG Light Station Console Radio Chat" width="100%"><br>
      <sub><b>Radio Chat (Light Mode)</b> — Direct QSOs, SHA-256 file transfer, Convers &amp; live monitor</sub>
    </td>
  </tr>
</table>

---

### 5. Radio Ports, Heard Stations (MHeard) & Multi-Rig Profiles

Manage **VHF Direwolf**, **HF Mercury**, and **HAMNET** ports at a glance, inspect every station heard across all bands in **Heard Stations**, and switch between multiple transceivers (**My Radios** — e.g. `IC-9700` base, `IC-7100` portable, `IC-705` SOTA pack) with automatic trial verification.

<table>
  <tr>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/11-ports-hamnet.png" alt="GNOS-NG Radio Ports and Modem" width="100%"><br>
      <sub><b>Radio Ports &amp; Modem</b> — VHF, HF &amp; HAMNET status</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/12-mheard.png" alt="GNOS-NG Heard Stations MHeard" width="100%"><br>
      <sub><b>Heard Stations</b> — Unified MHeard across all paths</sub>
    </td>
    <td width="33.3%" align="center" valign="top">
      <img src="assets/screenshots/13-my-radios.png" alt="GNOS-NG My Radios Multi-Rig Switcher" width="100%"><br>
      <sub><b>My Radios</b> — 1-click rig profiles with safety rollback</sub>
    </td>
  </tr>
</table>

---

### 6. Mobile Web UI & Split-Screen Terminal UI (TUI)

Carry the Control Room in your pocket over local Wi-Fi, or connect via SSH/console to the classic split-screen **Textual / curses** terminal interface with command prompt, multi-window tabs, and color-coded live monitor.

<table>
  <tr>
    <td width="32%" align="center" valign="top">
      <img src="assets/screenshots/06-mobile-hud.png" alt="GNOS-NG Mobile Responsive Control Room" width="100%"><br>
      <sub><b>Mobile Web UI</b> — Built for phones &amp; tablets</sub>
    </td>
    <td width="68%" align="center" valign="top">
      <img src="assets/screenshots/07-tui-terminal.png" alt="GNOS-NG Split-Screen Terminal UI" width="100%"><br>
      <sub><b>Terminal UI (Textual / curses)</b> — Fast keyboard workflow over SSH or console</sub>
    </td>
  </tr>
</table>

---

## 🌐 Architecture & Cross-Communication Flow

<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/diagrams/network-architecture-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="assets/diagrams/network-architecture-light.svg">
  <img alt="GNOS-NG Multi-Transport and Hybrid Mesh Architecture" src="assets/diagrams/network-architecture-light.svg" width="100%">
</picture>

</div>

### Smart Mail Delivery & Fallback Logic

```mermaid
flowchart LR
    A["Outgoing Mail<br/>(SQLite Outbox)"] --> B{"Direct Peer<br/>Heard / HAMNET?"}
    B -- Yes --> C["Direct SMTP-Lite<br/>(HAMNET / VHF / HF)"]
    B -- No --> D{"Hybrid Mesh Route<br/>(RIP / DSR)?"}
    D -- Yes --> E["Forward via First Hop<br/>(+ DSR Route Discovery)"]
    D -- No --> F{"Mail Forwarder /<br/>BBS Configured?"}
    F -- Yes --> G["Relay via BBS<br/>(Store & Forward)"]
    F -- No --> H["MeshCom Pickup Notice<br/>(if reachable)"]
    C --> I["✓ Delivery Receipt"]
    E --> I
    G --> I
```

<details>
<summary><b>Click to inspect the complete list of implemented capabilities</b></summary>

- **Cross-Transport Core:**
  - **VHF / UHF (`direwolf`):** AX.25 Layer-2 + **FX.25** forward error correction (`2400 Bd` QPSK default, `1200 Bd` AFSK optional), dynamic VHF channel fairness scheduler.
  - **HF Shortwave (`mercury`):** **VARA-compatible ARQ** (Control `8300` / Data `8301` with SNR telemetry) and **Broadcast KISS/TCP** (`8100`), plus `modem = auto` switching via `rigctld`.
  - **HAMNET:** Authenticated KISS/TCP tunnel bridging RF stations and IP-connected stations across medium boundaries.
  - **MeshCom:** Connects to your local LoRa MeshCom node (`EXTUDP`, port `1799`) for DMs, group channels, live stream sync, and automated mail pickup notices.
- **Messaging, BBS, Media & Conferencing:**
  - **Personal Mail & Internet Gateway:** Local SQLite inbox/sent/queue/blocked, 50 KB Base85 attachments, address book & distribution lists, mail review/monitoring, multi-hop mesh receipts, optional Internet e-mail gateway (`mi:`).
  - **Packet BBS:** Bulletin boards, OpenBCM-compatible Store & Forward (`bbs_fwd.ini`), subscribed rubrics sync, `MYBBS`, and built-in **7PLUS** encoder/download manager.
  - **Media Board (`IMGSYNC`):** Browser-side AVIF/WebP image compression, camera capture, FreeDV/Codec2 voice recording, `EMERGENCY-URGENT` priority, SHA-256 deduplication, and two-stage sync over HAMNET & VHF/UHF.
  - **Broadcasts, Convers & Files:** Pinned broadcasts, digipeater confirmation, `#gnos` Convers rooms + RF `INVITE`/`ACCEPT`, local Telnet gateway, and reliable SHA-256 chunked file transfer (`FILE/FDATA/FEND/FACK`; legacy TCP/IP FTP intentionally omitted).
- **Hardware Auto-Detection & Self-Protection:**
  - **Plug & Play Radios:** Probes Icom CI-V (`IC-7100`, `IC-7300`, `IC-7610`, `IC-705`, `IC-9700`), Yaesu (`FT-991 / FT-991A`), USB audio codecs, and any Hamlib rig (`rigctl -l`), plus shared `rigctld`.
  - **Signed Self-Update & Backups:** Web-based updates verified via **RSA-3072 PKCS#1 v1.5 + SHA-256** (`gnos_ng/updater/release_key.py`), TX-safe restart guard (`txguard`), 3-attempt automatic rollback watchdog, and one-click backup/restore.

</details>

---

## 🚀 Quick Start — 2-Minute Install

Get your station on the air with pre-built packages from **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)** — everything you need is either bundled or installed automatically by the setup wizard.

| Platform | Requirements | What Setup Provides |
|---|---|---|
| **Windows** | Windows 10 or 11 (64-bit), optional USB transceiver | **All-in-One Portable ZIP** with embedded Python, Textual, **Mercury**, and **Direwolf** — zero system install |
| **Linux / Raspberry Pi** | Debian 13 (Trixie) or Raspberry Pi OS (`arm64` / `amd64`), Python **3.9+** | Guided `./setup.sh` installs Mercury (HERMES `apt`), `rigctld`, `systemd` service & `Textual` UI |

### Windows (Portable All-in-One — Zero Dependencies)

1. Download **`gnos-ng-windows-portable-<version>.zip`** from **[GitHub Releases](https://github.com/DL4QB/gnos-ng/releases)**.
2. Extract the full ZIP into a dedicated folder (e.g. `C:\gnos-ng`) — **never launch from inside the ZIP preview**.
3. Run **`Setup.exe`** (click *"More info → Run anyway"* if SmartScreen appears).
4. Pick your mode (Radio, MeshCom-only, or HAMNET), callsign, and sound card/PTT in the graphical wizard.
5. Launch **`gnos-ng.exe`** — your browser opens directly to the Web UI (initial password: `admin`, changed immediately on first login).

> Windows guides: [`windows/SETUP.md`](windows/SETUP.md) · [`windows/README-WINDOWS.md`](windows/README-WINDOWS.md) · [`windows/portable/README.md`](windows/portable/README.md)

### Linux / Raspberry Pi (Guided Setup)

```bash
# Download & extract gnos-ng-install-<version>.tar.gz from GitHub Releases, then:
./setup.sh --check-only   # optional: check prerequisites only
./setup.sh                # interactive setup (Radio, MeshCom-only, or HAMNET-only)
./start.sh                # launch GNOS-NG
```

### First Login & Illustrated Setup Handbooks (PDF)

- **Browser Access:** Open `https://localhost:8780/` (or your station's LAN IP), accept the local self-signed TLS certificate once, sign in with `admin`, and set your own password.
- **Step-by-Step Beginner Handbooks:** Illustrated PDF manuals for Linux and Windows (written in German): [`SETUP-MANUAL-LINUX.pdf`](SETUP-MANUAL-LINUX.pdf) and [`SETUP-MANUAL-WINDOWS.pdf`](SETUP-MANUAL-WINDOWS.pdf) in the repository root; the editable sources are in [`setup-manual/`](setup-manual/). The same PDFs are attached to each **[GitHub Release](https://github.com/DL4QB/gnos-ng/releases)**.
- **Network scenarios manual:** how to join the standard network, run a second master that syncs with it, or build your own independent network (with your own HAMNET keys): [`NETWORK-SCENARIOS-MANUAL-EN.pdf`](NETWORK-SCENARIOS-MANUAL-EN.pdf) (English) and [`NETWORK-SCENARIOS-MANUAL-DE.pdf`](NETWORK-SCENARIOS-MANUAL-DE.pdf) (German); sources in [`network-scenarios-manual/`](network-scenarios-manual/).
- **Config Examples & Service Files:** [`examples/`](examples/) · [`etc/systemd/`](etc/systemd/).

---

## 🔒 Security, Updates & Local Reliability

- **RSA-3072 Verified Self-Updates:** Every Web UI update checks `SHA256SUMS.sig` against the built-in public key (`gnos_ng/updater/release_key.py`) using **RSA-3072 PKCS#1 v1.5 + SHA-256** before unpacking.
- **TX-Safe Restarts:** Updates and rig switches automatically wait for active RF transmissions to finish (`txguard`).
- **3-Attempt Automatic Rollback:** If a new version fails to start cleanly, the watchdog restores your previous installation and config automatically.
- **One-Click Station Backup:** Export and restore full station snapshots (settings, SQLite mail/BBS, keys) anytime under **Settings → Backup**.

---

## 📡 Exclusive Services & Options at DB0SEP

Certain central features and gateway options are **exclusively available via DB0SEP** (not on arbitrary standalone stations). You can find the full overview and description of these DB0SEP-only options on DB0SEP's QRZ page:

- **🔗 [qrz.com/db/DB0SEP](https://www.qrz.com/db/DB0SEP)** — Documentation of the options and services available exclusively at **DB0SEP**.

---

## 💬 Support, Contributing & License

- **Questions, Feedback & Bugs:** Open an issue in **[GitHub Issues](https://github.com/DL4QB/gnos-ng/issues)** with your OS, version (`CHANGELOG.md`), and anonymized logs (never upload `gnos.ini`, HAMNET keys, or passwords).
- **Changelog & Release Notes:** [`RELEASE-NOTES.md`](RELEASE-NOTES.md) · [`CHANGELOG.md`](CHANGELOG.md)
- **Contact:** **DL4QB** (dl4qb (ät) darc (punkt) de)
- **License:** **GPL-2.0-or-later** — see [`LICENSE`](LICENSE) and [`pyproject.toml`](pyproject.toml). Third-party binaries such as Mercury under `vendor/mercury/` remain subject to their own licenses.

---

<div align="center">
  <sub>Built for next-generation, resilient amateur radio data communication · 73 de DL4QB</sub>
</div>
