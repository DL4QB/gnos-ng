# gnos-ng Handbuch: Netzszenarien

**gnos-ng __VERSION__** · Stand 17.12.2026 · für alle, die ihre Station an ein Netz anbinden oder ein eigenes Netz aufbauen

Dieses Handbuch beantwortet eine Frage: **Was muss ich einstellen, damit meine
Station zu dem Netz gehört, das ich meine?** Es zeigt drei Szenarien, jedes mit
Netzzeichnung, Schritt-für-Schritt-Anleitung, Bildern aus dem Programm und der
Erklärung, **warum** eine Einstellung nötig ist.

| Szenario | Wer bist du? | Was musst du tun? | Kapitel |
|---|---|---|---|
| **1 Standard-Netz** | Du nutzt das bestehende Netz um die Zentrale **DL4QB / DB0SEP**. | Nichts in der `gnos.ini` ändern. Bei HAMNET: normalerweise kein Schlüssel nötig. | 2 |
| **2 Zweiter Master** | Du betreibst einen eigenen Master, der sich per HAMNET von DL4QB / DB0SEP abgleicht, und hast eigene Clients. | Master: Mailbox einschalten. Clients: vier Werte ändern. | 3 |
| **3 Eigenes Netz** | Du betreibst ein unabhängiges Netz ohne Verbindung zu DL4QB / DB0SEP, mit eigenen UKW- und HAMNET-Nutzern. | Master: Server-Rolle und ggf. eigene HAMNET-Schlüssel. Clients: vier Werte plus HAMNET-Adresse. | 4 |

Die Beispiele nutzen erfundene Rufzeichen: **DL6XYZ-2** und **DB0ABC-2** für
einen fremden Master, **DF1ABC-4**, **DL8AAA-4** für Clients. Ersetze sie durch
deine eigenen.

---

## 1. Überblick: Welches Szenario passt zu dir?

### 1.1 Der Grundgedanke: Master und Clients

In einem gnos-Netz gibt es eine Station, die Dienste für alle anderen bereithält.
In diesem Handbuch heißt sie **Master** (im Netz von DL4QB / DB0SEP: die
**Zentrale**). Alle übrigen Stationen sind **Clients**. Der Master bietet:

| Dienst des Masters | Wofür er da ist |
|---|---|
| **Mailserver** | nimmt die Post der Clients an, hält sie vor und stellt sie zu |
| **Mailbox** (z. B. `DL4QB-10`) | gemeinsame Nachrichten-Rubriken, die jeder Client abgleicht |
| **HAMNET-Server** (Port 8093) | Anlaufstelle für Stationen, die über das Datennetz kommen |
| **Brücke UKW ↔ HAMNET** | gibt Rundrufe zwischen Funk und Datennetz weiter |
| **MeshCom-Knoten** (optional) | Rückweg für kurze Mail über das MeshCom-Netz |

Jeder **Client** merkt sich in seiner `gnos.ini` vier Werte, die auf *seinen*
Master zeigen. Das Setup schreibt dort die Vorgaben **DB0SEP-2**, **DL4QB-2**,
**DB0SEP-12** und **DL4QB-10** hinein. Das passt für alle, die zum Netz von
DL4QB / DB0SEP gehören. Gehört deine Station zu einem anderen Master, müssen
diese vier Werte auf **seine** Rufzeichen zeigen. Darum geht es in den Kapiteln 3
und 4.

### 1.2 Entscheidungshilfe

![Entscheidungshilfe: Welches Szenario passt zu dir?](images/N_05_entscheidung.png)

Beantworte von oben nach unten zwei Fragen:

1. **Willst du das bestehende Netz nur nutzen?** Dann ist es **Szenario 1**. Du
   brauchst nichts umzubauen.
2. **Soll dein eigener Master mit der Zentrale (per HAMNET) abgleichen?** Wenn ja,
   ist es **Szenario 2**: Die Zentrale bleibt Master, dein Master holt sich die
   Daten dort ab. Wenn nein, ist es **Szenario 3**: Dein Netz arbeitet allein.

### 1.3 Die drei Wege zwischen den Stationen

Die Zeichnungen in diesem Handbuch benutzen überall dieselben Linien:

- **HAMNET** (durchgezogen, violett): Datennetz der Funkamateure. Es arbeitet
  wie ein Funkkanal, belegt aber keine Frequenz. Eine bestehende, angemeldete
  HAMNET-Verbindung nimmt gnos **vor** dem Funk.
- **UKW-Funk** (gestrichelt, grün): Direwolf mit AX.25. Die Reichweite ist
  **regional**: Nur wer den Master hört (und von ihm gehört wird), kommt über UKW
  durch.
- **MeshCom** (gepunktet, orange): kurze Nachrichten über einen MeshCom-Knoten.
  Mail geht darüber nur als Rückfall.

> **Wichtig:** Der **Mailbox-Abgleich** läuft **nur über UKW oder HAMNET**,
> **nie über MeshCom und nie über Kurzwelle**. Wer nur MeshCom hat, bekommt Mail,
> aber keine Mailbox-Rubriken.

### 1.4 Was du für alle Szenarien brauchst

- **gnos-ng ist installiert** (Setup-Handbuch für Linux oder Windows).
- Du kannst dich in der **Weboberfläche** anmelden (`https://localhost:8780/`).
- Du kannst die Datei **`gnos.ini`** mit einem Texteditor öffnen. Wo sie liegt und
  wie du sie sicher änderst, steht im Abschnitt 3.4.

---

## 2. Szenario 1: Das Standard-Netz um DL4QB / DB0SEP

![Szenario 1: Das Standard-Netz um DL4QB / DB0SEP](images/N_01_szenario1_standardnetz.png)

### 2.1 Das Bild

- Die **Zentrale** (blau) ist der einzige Master. Sie bietet Mailserver, Mailbox,
  HAMNET-Server, UKW-Brücke und einen MeshCom-Knoten.
- **Links** hängen Stationen über **HAMNET**. Ein **HAMNET-Schlüssel** ist
  normalerweise nicht nötig; die Zentrale ist offen für gültige Rufzeichen.
  Nur bei eingeschalteter Schlüsselpflicht braucht jede Station einen eigenen
  Schlüssel.
- **Rechts** liegen Stationen im **UKW-Bereich** der Zentrale. Sie brauchen
  keinen Schlüssel.
- **Unten rechts** liegt eine Station, die die Zentrale auf UKW nicht erreicht.
  Für sie bleibt nur **MeshCom**: Mail ja, Mailbox-Abgleich nein.

### 2.2 Was du tun musst

**In der `gnos.ini` musst du nichts ändern.** Das Setup trägt die Zentrale als
Mailserver (`DB0SEP-2`, `DL4QB-2`, `DB0SEP-12`) und als Ziel des
Mailbox-Abgleichs (`DL4QB-10`) schon ein. Alles arbeitet nach dem Setup von selbst.
Bei HAMNET kommt ein Schritt dazu (Adresse übernehmen; ein Schlüssel ist normalerweise nicht nötig).

### 2.3 Über UKW anbinden

1. Richte gnos-ng mit dem Setup ein und wähle für dein Funkgerät **VHF/UHF packet
   radio (AX.25)**.
2. Prüfe unter **Station → Gehörte Stationen**, ob **DL4QB-2** oder **DL4QB-10**
   erscheint. Die Zentrale sendet regelmäßig eine **Bake** (alle 15 Minuten);
   spätestens dann taucht sie in der Liste auf.
3. Erscheint sie nie, bist du **außerhalb der UKW-Reichweite**. Dann hilft nur
   MeshCom für Mail, oder du nutzt HAMNET.

**Warum nur regional?** UKW trägt nicht weit. Die Zentrale steht an einem Ort; nur
wer sie von dort aus erreicht, kann über UKW Mail zustellen und die Mailbox
abgleichen. Der **Mailbox-Abgleich** startet erst, wenn die Zentrale in den
letzten 16 Minuten gehört wurde.

### 2.4 Über HAMNET anbinden

Du brauchst eine **IP-Verbindung ins HAMNET** (HAMNET-VPN oder direkter
Zugang), die **gnos nicht für dich herstellen kann**. Ein persönlicher
**HAMNET-Schlüssel ist normalerweise nicht nötig**: Die Zentrale nimmt jede
gültige Station ohne Schlüssel an. Nur wenn der Betreiber die Schlüsselpflicht
eingeschaltet hat (`require_key = yes`), brauchst du einen Schlüssel von ihm.

**Warum ein Schlüssel (nur bei Schlüsselpflicht)?** Das HAMNET ist offen, jeder
im Netz könnte sich an der Zentrale melden. Mit dem Schlüssel beweist deine
Station, dass sie zu dem angelegten Rufzeichen gehört. Der Schlüssel selbst geht
dabei **nie über das Netz**; gnos schickt nur einen daraus berechneten
Prüfcode. Ohne Schlüsselpflicht (Standard) meldet sich deine Station einfach mit
ihrem Rufzeichen an.

**Weg A: beim Setup.** Das Setup fragt danach (Linux im Terminal, Windows auf der
Seite „Station“). Du übernimmst die Vorgaben und trägst nur den Schlüssel ein:

![Linux: Frage nach dem HAMNET-Port](images/S_08_linux_hamnet_abfrage.png)

- ① Antworte mit **`y`**, um einen HAMNET-Port einzurichten. Danach fragt das
  Setup nach der **Adresse** (`dl4qb.ikev2.hamnet.cloud` ist die Vorgabe) und dem
  **Port** (`8093`). Übernimm beide mit **Enter**.

![Linux: HAMNET-Schlüssel](images/S_35_linux_hamnet_key.png)

- ① Drücke normalerweise einfach **Enter** (die Frage ist ein optionaler
  Schlüssel; „empty = none“). Nur bei eingeschalteter Schlüsselpflicht fügst du
  hier den **Schlüssel** ein; er bleibt auf dem Bildschirm unsichtbar. Später
  kannst du ihn in der Weboberfläche eintragen (Weg B).

![Windows: Seite Station mit der Gruppe HAMNET](images/S_24_win_station.png)

- Unter **Windows** steht die Gruppe **HAMNET** unten auf der Seite „Station“:
  **Address** und **Port** bleiben, das Feld **Key** lässt du normalerweise
  leer. Nur bei eingeschalteter Schlüsselpflicht trägst du dort den Schlüssel
  ein. Mit **Test** prüft das Setup, ob die Zentrale antwortet und die Anmeldung
  annimmt – auch ohne Schlüssel.

**Weg B: später in der Weboberfläche.** Öffne **Station → Funk-Ports & Modem**
und suche die Karte **HAMNET-Anmeldung**:

![Karte HAMNET-Anmeldung](images/W_26_hamnet_anmeldung.png)

- ① **Ziel:** die Zentrale mit Port.
- ② **Zustand:** Das Ziel ist **„verbunden, angemeldet“**.
- ③ **Schlüssel gesetzt:** ja oder nein. Ohne Schlüssel zeigt die Karte den
  Hinweis, dass er optional ist.
- ④ Feld **Schlüssel** (normalerweise leer), ⑤ **Speichern**, ⑥ **Schlüssel
  entfernen**.

Nach **Speichern** meldet sich deine Station sofort neu an. Hatte sie vorher
keinen HAMNET-Port, legt die Weboberfläche ihn an und verlangt einen
**Neustart von gnos**.

### 2.5 So prüfst du, ob alles läuft

1. Die Karte **HAMNET-Anmeldung** zeigt **„verbunden, angemeldet“**.
2. Der **Monitor** unten meldet `HAMNET: logged in at …`.
3. Unter **Gehörte Stationen** steht **DL4QB-2** mit dem Anschluss **hamnet**.
4. Unter **Mailbox (BBS)** nennt die Statuszeile in Klammern das Ziel des
   Abgleichs: `status: ready (DL4QB-10)`.

### 2.6 Welcher Weg für was

| Funktion | UKW | HAMNET | MeshCom | Kurzwelle |
|---|---|---|---|---|
| **Mail** | ja | ja (hat Vorrang vor Funk) | nur als Rückfall (Abholhinweis) | ja |
| **Mailbox-Abgleich** | ja | ja | **nein** | **nein** (nur von Hand verbinden) |

### 2.7 Was im Hintergrund passiert

1. Deine Mail geht an den eingetragenen Mailserver. Bei bestehender
   HAMNET-Verbindung nimmt gnos **HAMNET vor Funk**.
2. Der Mailbox-Abgleich läuft nach Zeitplan (täglich zu einer festen Uhrzeit oder
   alle zwei Stunden zu einer zufälligen Minute) mit der Mailbox `DL4QB-10`.
3. Die Zentrale gibt Rundrufe über ihre **Brücke** zwischen UKW und HAMNET weiter.
   Darum erreichen UKW-Stationen und HAMNET-Stationen einander.

---

## 3. Szenario 2: Ein zweiter Master holt sich die Daten von der Zentrale

![Szenario 2: Ein zweiter Master holt sich die Daten von der Zentrale](images/N_02_szenario2_aussenstelle.png)

### 3.1 Das Bild

- Die **Zentrale** bleibt Master des Netzes. Ihre eigenen Clients bleiben
  **unverändert** (Kasten oben rechts).
- **Master 2** (grün) ist für die Zentrale ein **Client per HAMNET**: Er meldet
  sich an (normalerweise ohne Schlüssel; nur bei Schlüsselpflicht mit einem
  Schlüssel von DL4QB) und gleicht seine Mailbox mit `DL4QB-10` ab.
- Master 2 bedient seinerseits **eigene Clients** auf UKW. Sie hören ihn und die
  Zentrale oft nicht; für sie ist Master 2 die Zentrale vor Ort.
- Der orange Kasten rechts sagt, was auf **jedem Client von Master 2** zu ändern
  ist. Das ist der Kern dieses Kapitels (Abschnitt 3.4).

### 3.2 Master 2 einrichten

Master 2 arbeitet im **Standard-Setup wie in Szenario 1**: HAMNET-Port (ein
Schlüssel ist normalerweise nicht nötig), Mailserver und Abgleich-Ziel bleiben
auf den Vorgaben (`DB0SEP-2`, `DL4QB-10`). **Eine** Änderung kommt dazu: Er muss
seine eigene Mailbox einschalten.

![Master 2: Mailbox einschalten in der gnos.ini](images/N_23_master2_bbs.png)

- ① `[bbs]`, `enabled = yes`: **schaltet die Mailbox der Station ein.**

**Warum?** Im Setup steht `enabled = no`. Dann nimmt die Station keine Anrufe auf
ihrer Mailbox an. Erst mit `yes` hört sie auf das Rufzeichen
**`DL6XYZ-10`** (dein Rufzeichen ohne SSID plus `-10`). Das Feld `callsign` bleibt
leer: gnos bildet das Rufzeichen selbst.

Danach:

1. **Rubriken festlegen:** Öffne **Mailbox (BBS) → Sync-Rubriken** und trage die
   Rubriken ein, die dein Master von der Zentrale holen soll (Standard:
   **Technik**). Nur diese Rubriken laufen durch die Kette zu deinen Clients.
2. **Bake nicht ausschalten.** Master 2 sendet alle 15 Minuten eine Bake (Vorgabe
   des Setups). Nur dadurch **hören** ihn seine Clients, und nur dann starten sie
   den Mailbox-Abgleich.
3. **Prüfen:** Die Statuszeile unter **Mailbox (BBS)** nennt in Klammern
   `(DL4QB-10)`, und **Jetzt abgleichen** holt die Rubriken.

### 3.3 Warum die Clients von Master 2 umgestellt werden müssen

Jede frisch eingerichtete Station trägt die Zentrale als Mailserver und als
Abgleich-Ziel ein. Deine UKW-Clients erreichen die Zentrale aber **nicht**:

- Ihre **Mail** ginge an `DB0SEP-2` / `DL4QB-2`. Auf UKW antwortet dort niemand;
  die Mail bliebe in der Warteschlange und wird nach **72 Stunden** aufgegeben.
- Ihr **Mailbox-Abgleich** versucht `DL4QB-10`. Auch dort kommt kein Funkkontakt
  zustande, und der Abgleich wird übersprungen („not heard“).

Zeigen die vier Werte stattdessen auf **Master 2**, geht beides über UKW zu ihm.
Er reicht die Mail über HAMNET an die Zentrale weiter und gleicht die Rubriken mit
ihr ab.

### 3.4 Die vier Werte auf dem Client ändern

![Welcher Wert in der gnos.ini zeigt auf was?](images/N_04_wert_zuordnung.png)

Die vier Werte stehen in zwei Abschnitten der `gnos.ini` des **Clients**:

| Nr | Abschnitt, Schlüssel | Vorgabe (Setup) | Neu (Beispiel) | Bedeutung |
|---|---|---|---|---|
| 1 | `[smtp]` `mailforwarder` | `DB0SEP-2` | `DB0ABC-2` | Mailserver, wie er im **MeshCom-Netz** heißt. Alle ausgehende Post geht an ihn. |
| 2 | `[smtp]` `mailforwarder_hf` | `DL4QB-2` | `DL6XYZ-2` | Mailserver, wie er **auf UKW/Kurzwelle** heißt. Leer = wie Nr. 1. |
| 3 | `[smtp]` <code style="white-space:nowrap">mailforwarder_node</code> | `DB0SEP-12` | `DB0ABC-12` | **MeshCom-Knoten** des Masters. Leer = kein MeshCom-Weg. |
| 4 | `[bbs_sync]` `target` | `DL4QB-10` | `DL6XYZ-10` | **Mailbox** des Masters für den Abgleich. |

**Hat dein Master nur ein Rufzeichen** (das ist der Normalfall bei einem Master
ohne MeshCom), trägst du nur **Nr. 1 und Nr. 4** ein und lässt Nr. 2 und Nr. 3
**leer**:

![Hat dein Master nur ein Rufzeichen: Nr. 2 und 3 leer lassen](images/N_22_client_ein_rufzeichen.png)

- ① `mailforwarder = DL6XYZ-2`: dein Master.
- ② und ③: **leer lassen**, nicht ausfüllen.
- ④ `target = DL6XYZ-10`: seine Mailbox.

> **Wichtig: Vorgaben nicht stehen lassen, sondern überschreiben oder leeren.**
> Steht in Nr. 2 weiter `DL4QB-2`, versucht der Client auf UKW die Zentrale und
> nicht deinen Master. Das ist der häufigste Fehler.

#### Schritt für Schritt

1. **gnos beenden:** In der Weboberfläche links unten **gnos beenden** (nicht
   während einer Aussendung). Sonst überschreibt gnos deine Änderung beim
   nächsten Speichern einer Einstellung.

2. **Datei öffnen.** Auf **Linux** liegt sie unter `~/.config/gnos-ng/gnos.ini`,
   zum Beispiel im Terminal mit `nano ~/.config/gnos-ng/gnos.ini`. Auf
   **Windows** liegt sie als `etc\gnos.ini` im Programmordner von gnos-ng;
   öffne sie mit Rechtsklick → **Öffnen mit → Editor**.

3. **Abschnitt suchen:** Suche nach `[smtp]` (Strg+W im `nano`, Strg+F im Editor).

4. **Werte ändern** wie in der Tabelle: nach dem `=` der neue Wert, bei „leer“
   **nichts**. Schreibe jedes Rufzeichen vollständig mit SSID, zum
   Beispiel `DL6XYZ-2`. Die **SSID 7** ist für Mail reserviert und gehört nie in
   diese Einträge.

5. **Zweiten Abschnitt:** Suche `[bbs_sync]` und ändere `target`.

6. **Speichern** und **gnos wieder starten** (Desktop-Symbol `gnos-ng`).

So sieht die Änderung in der Datei aus (Beispiel mit zwei Rufzeichen):

![Vorher und Nachher in der gnos.ini des Clients](images/N_21_client_vorher_nachher.png)

- ① bis ④ sind die vier Werte; die Nummern entsprechen der Tabelle oben.

#### Kontrolle

![Mailbox-Seite des Clients mit dem Ziel DL6XYZ-10](images/N_14_client_mailbox.png)

- ① Die Statuszeile nennt in Klammern das **Ziel des Abgleichs**:
  `status: ready (DL6XYZ-10)`. Steht dort noch `DL4QB-10`, hat der Client den
  Wert nicht übernommen.
- ② **Jetzt abgleichen** startet den Abgleich sofort. Er klappt nur, wenn dein
  Master in den letzten 16 Minuten **gehört** wurde (Seite **Gehörte
  Stationen**).

Zum Prüfen der Mail schreibst du eine Mail an eine andere Station. Unter **Postfach →
Gesendet** zeigt der **Zustellweg** den Weg über deinen Master.

### 3.5 So läuft es im Hintergrund

![Szenario 2: So laufen Mailbox und Mail durch die Kette](images/N_06_szenario2_wege.png)

- **A, Mailbox-Rubriken:** Jemand schreibt in der Zentrale in eine Rubrik. Master 2
  holt die Nachricht per HAMNET, der Client holt sie von Master 2 per UKW. Schreibt
  der Client selbst, läuft es in die Gegenrichtung.
- **B, Mail:** Der Client gibt seine Mail an Master 2. Der hat selbst die Zentrale
  als Mailserver eingetragen und reicht die Mail dorthin weiter; die Zentrale stellt zu.
  Antworten finden den Rückweg.

### 3.6 Grenzen in Szenario 2

- **Zeitplan:** Jede Stufe gleicht nach ihrem eigenen Zeitplan ab. Eine
  Nachricht braucht durch die Kette deshalb eine Weile.
- **Neue Mail an einen Client hinter Master 2:** Die Zentrale kennt seine Clients
  nicht. Eine **Antwort** findet den Rückweg über Master 2. Eine ganz neue Mail
  kommt nur an, wenn der Client im MeshCom-Netz aktiv ist (Abholhinweis).
- **Rubriken:** Nur Rubriken, die Master 2 abonniert hat, erreichen seine Clients.

---

## 4. Szenario 3: Ein eigenes, unabhängiges Netz

![Szenario 3: Ein eigenes, unabhängiges Netz](images/N_03_szenario3_autark.png)

### 4.1 Das Bild

- **Kein HAMNET zur Zentrale.** DL4QB / DB0SEP (grau) bleibt außen vor.
- Dein **Master** ist der einzige Master seines Netzes. Er ist selbst **Mailserver**,
  hat die **Mailbox**, den **HAMNET-Server** und die **UKW-Station mit Brücke**.
- **Links** hängen deine **HAMNET-Nutzer**. Ein Schlüssel ist normalerweise
  nicht nötig (offener Server); nur bei eingeschalteter Schlüsselpflicht braucht
  jeder einen **Schlüssel von deinem Master**.
- **Rechts** liegen deine **UKW-Clients** in der Reichweite deines Masters.
- Schlüssel für die Schlüsselpflicht **erzeugst du selbst** (orange Kasten oben
  rechts).

### 4.2 Den Master einrichten

Der Master wird wie jede Station mit dem Setup eingerichtet (UKW, optional
MeshCom). Beim **HAMNET** beantwortest du auf Linux die Frage nach dem
HAMNET-Port mit **`n`**; unter Windows lässt du **Address** und **Key** wie sie
sind, du änderst den Abschnitt gleich. Danach änderst du die `gnos.ini`:

![Master (Szenario 3): diese Stellen der gnos.ini ändern](images/N_24_master3_ini.png)

| Nr | Abschnitt, Schlüssel | Wert | Warum |
|---|---|---|---|
| 1 | `[smtp]` `mailforwarder`, `mailforwarder_hf`, `mailforwarder_node` | **leer** | Dein Master ist **selbst** der Mailserver. Steht dort noch `DB0SEP-2`, schickt er alle Post an die Zentrale, erreicht sie nicht, und die Mail bleibt hängen. |
| 2 | `[bbs_sync]` `target` | **leer** | Dein Master ist selbst der **Server** der Rubriken. Mit einem Ziel verhielte er sich wie ein Client (kein Löschvermerk für seine Clients) und riefe `DL4QB-10` vergeblich an. |
| 3 | `[bbs]` `enabled` | `yes` | schaltet die **Mailbox** `DL6XYZ-10` ein (wie in Szenario 2). |
| 4 | `[ports]` `active` | z. B. `vhf, hamnet` | schaltet den **HAMNET-Server-Port** zusätzlich zu deinem UKW-Port ein. `vhf` ist **dein** vorhandener UKW-Port; hänge `hamnet` an. |
| 5 | `[port:hamnet]` | `modem = hamnet-server`, `host = 0.0.0.0`, `kiss_port = 8093`, `allow =`, `secrets =`, `require_key = no` | macht aus dem Port den **HAMNET-Server**: `0.0.0.0` = auf allen Adressen hören, `8093` = Port, `allow` und `secrets` füllt gnos bei Bedarf mit den Zugängen. `require_key = no` (Standard) nimmt jedes gültige Rufzeichen ohne Schlüssel an; mit `yes` gilt wieder die alte Zugangs- und Schlüsselpflicht. |
| 6 | `[web]` `hamnet_keys` | `yes` | schaltet die **Schlüsselverwaltung** frei (Abschnitt 4.3). |

Hat das Setup schon einen Abschnitt `[port:hamnet]` angelegt (Windows immer, Linux
nach `y`), **änderst du ihn** und legst keinen zweiten an: `modem` auf
`hamnet-server`, `host` auf `0.0.0.0`, und die Zeile `secret` (ohne s) löschst du.

Danach:

1. **Firewall:** Erlaube **eingehend** den **TCP-Port 8093**.
2. **gnos neu starten.**
3. **Prüfen:** Unter **Funk-Ports & Modem** erscheint der Port `hamnet` mit dem
   Modem **hamnet-server**, Verbindungen **0 / 16**.
4. **Bake nicht ausschalten** (alle 15 Minuten, Vorgabe), damit deine UKW-Clients
   den Master hören.

> **Hinweis zur Sicherheit:** Das HAMNET-Protokoll ist, wie Amateurfunk,
> **unverschlüsselt**. Ohne Schlüsselpflicht kann sich jedes gültige Rufzeichen
> anmelden; mit `require_key = yes` schützt der Schlüssel die Anmeldung.
> Betreibe den Port deshalb im **HAMNET oder in einem VPN**, nicht offen im
> Internet.

### 4.3 Eigene Schlüssel erzeugen (in der Benutzerversion ausgeblendet)

**Warum ist das ausgeblendet?** Die Schlüsselverwaltung ist nur für die
Zentrale gedacht. Darum fehlt die Karte in der Version für normale Benutzer: Das
Setup legt weder den Server-Port noch den Schalter `hamnet_keys` an, und auch
die Beispiel-Dateien enthalten ihn nicht. Ohne Schlüsselpflicht brauchst du die
Karte nicht; nur wenn du `require_key = yes` setzt, vergibst du hier Schlüssel.
Die Karte **HAMNET-Zugänge** erscheint nur, wenn **beides** da ist:

- ein Port mit `modem = hamnet-server` (Nr. 4 und 5 oben) **und**
- der Schalter `[web] hamnet_keys = yes` (Nr. 6 oben).

Fehlt der Schalter, siehst du bei einem Server-Port **gar keine** HAMNET-Karte.
Mit Schalter und Server-Port sieht der Master statt der Karte „HAMNET-Anmeldung“
die Karte **HAMNET-Zugänge**.

**So vergibst du einen Schlüssel:**

![Karte HAMNET-Zugänge auf dem Master](images/N_11_server_zugaenge.png)

- ① Karte **HAMNET-Zugänge** unter **Station → Funk-Ports & Modem**.
- ② Die Liste: Rufzeichen, ob ein **Schlüssel** gesetzt ist, ob die Station
  gerade **online** ist (mit ihrer Adresse). Rechts **Neuer Schlüssel** und
  **Entfernen**.
- ③ **online** = die Station ist gerade angemeldet.
- ④ Feld **Rufzeichen** (Grundrufzeichen ohne SSID, z. B. `DL8CCC`).
- ⑤ **Zugang anlegen**.

Nach **Zugang anlegen** zeigt gnos den Schlüssel **ein einziges Mal**:

![Der neue Schlüssel, nur jetzt sichtbar](images/N_12_server_schluessel.png)

- ① Der **Schlüssel** für das angelegte Rufzeichen.
- ② **Kopieren** legt ihn in die Zwischenablage.
- ③ Der Hinweis: Der Schlüssel wird **nur jetzt** angezeigt. Gib ihn der Station
  weiter; sie trägt ihn in der Weboberfläche oder im Setup ein.

Wichtig dazu:

- Du legst nur das **Grundrufzeichen** an. Es gilt für **alle SSIDs** (`DL8CCC-1`,
  `DL8CCC-4`, …).
- Gib den Schlüssel **nur dem Inhaber des Rufzeichens** weiter, nicht per Rundruf.
- **Neuer Schlüssel** macht den alten sofort ungültig und trennt die Station.
  **Entfernen** nimmt ihr den Zugang.
- Die Schlüssel stehen in deiner `gnos.ini` (Dateirechte 600). Gib die Datei nie
  weiter und lege sie nicht in ein Archiv, das andere sehen.
- **Ohne Weboberfläche** (Linux): `python3 -m gnos_ng.hamnet newkey` erzeugt einen
  Schlüssel. Du trägst ihn selbst in `[port:hamnet]` ein: das Rufzeichen bei
  `allow`, `Rufzeichen:Schlüssel` bei `secrets`, mehrere mit Komma getrennt.

### 4.4 Die Clients einrichten

Alle Clients deines Netzes brauchen die **vier Werte** aus Abschnitt 3.4, mit den
Rufzeichen **deines** Masters. Das gilt für UKW- und für HAMNET-Clients.

**UKW-Clients:** Sie ändern nur die vier Werte (Abschnitt 3.4). Sie brauchen keinen
Schlüssel.

**HAMNET-Clients:** Sie ändern zusätzlich das Ziel (und nur bei
Schlüsselpflicht den Schlüssel) des HAMNET-Ports. Das geht schon im **Setup**:
Auf Linux trägst du bei **Address of the central station** die Adresse **deines
Masters** ein (statt `dl4qb.ikev2.hamnet.cloud`), auf Windows im Feld
**Address**. Einen Schlüssel trägst du nur bei eingeschalteter Schlüsselpflicht
im Feld **Key** ein. Auch `--hamnet-host`, `--hamnet-port` und `--hamnet-key`
gibt es für `setup.sh`.

So steht es danach in der `gnos.ini` des Clients:

![HAMNET-Abschnitt eines Clients im eigenen Netz](images/N_25_client_hamnet_ziel.png)

- ① `host`: die **Adresse deines Masters** (Name oder IP im HAMNET).
- ② `secret`: der **Schlüssel**, den dein Master für dieses Rufzeichen erzeugt
  hat – nur nötig, wenn dein Master `require_key = yes` gesetzt hat.

Später kannst du den Schlüssel in der Weboberfläche ändern (Karte
**HAMNET-Anmeldung**); das **Ziel** änderst du unter **Einstellungen → Station
einrichten**.

#### Kontrolle auf dem Client

![HAMNET-Anmeldung eines Clients mit der Adresse des eigenen Masters](images/N_13_client_anmeldung.png)

- ① **Ziel:** die Adresse **deines Masters**, nicht DL4QB.
- ② **Zustand:** **„verbunden, angemeldet“**.
- ③ **Schlüssel gesetzt:** ja (nur bei Schlüsselpflicht) oder nein (normal).

Prüfe zusätzlich die **Mailbox-Seite** (`status: ready (DL6XYZ-10)`, siehe Abschnitt 3.4).

### 4.5 Grenzen in Szenario 3

- **UKW-Zentralregelung und Rundruf-Löschung** sind Funktionen der Zentrale
  DL4QB / DB0SEP. Dein Master hat sie nicht; er braucht sie auch nicht.
- **Updates** holt gnos über das Internet. Ohne Internetzugang bleibt die
  Update-Anzeige leer; du spielst neue Pakete dann von Hand ein.
- **Erreichbarkeit:** Deine HAMNET-Nutzer müssen die Adresse deines Masters per IP
  erreichen können, und dein Master muss UKW-Clients hören können.

---

## 5. Wenn etwas nicht klappt

| Du siehst … | Das heißt … | Das tust du |
|---|---|---|
| HAMNET-Karte: **abgelehnt**, `authentication failed` | Der Master hat die Schlüsselpflicht eingeschaltet; der Schlüssel ist falsch oder erneuert worden. | Beim Betreiber des Masters nach dem aktuellen Schlüssel fragen. |
| HAMNET-Karte: **abgelehnt**, `not on the allow list` | Der Master hat die Schlüsselpflicht eingeschaltet; dein Rufzeichen ist nicht freigeschaltet. | Den Betreiber bitten, dein Rufzeichen anzulegen (Abschnitt 4.3). |
| HAMNET-Karte: **abgelehnt** mit „Rufzeichen temporaer gesperrt“ | Dein Rufzeichen ist auf dem Master gesperrt. | an dl4qb@darc.de wenden. |
| HAMNET-Karte: **nicht verbunden** | Der Master ist nicht erreichbar. | Adresse und Port prüfen, HAMNET-VPN prüfen, beim Master den Port 8093 in der Firewall öffnen. |
| Mailbox-Statuszeile zeigt `DL4QB-10`, aber du gehörst zu Master 2 | `bbs_sync target` wurde nicht geändert oder gnos lief beim Ändern. | Abschnitt 3.4: gnos beenden, `[bbs_sync] target` ändern, starten. |
| Mailbox-Abgleich: **not in MHeard** / „Sync skipped“ | Der Master wurde in den letzten 16 Minuten nicht gehört. | Prüfen, ob der Master eine **Bake** sendet; **Gehörte Stationen** ansehen. |
| Mail bleibt im Postfach unter **Warteschlange** („wartet“) | Der Mailserver ist nicht erreichbar, oder in `mailforwarder_hf` steht noch `DL4QB-2`. | Die vier Werte prüfen (Abschnitt 3.4), besonders Nr. 2 und 3. |
| Auf dem Master fehlt die Karte **HAMNET-Zugänge** | `hamnet_keys = yes` oder der Port `hamnet-server` fehlt. | Abschnitt 4.3: beides prüfen, gnos neu starten. |
| Auf dem Master zeigt der Port nur **hamnet**, nicht **hamnet-server** | `modem = hamnet-server` wurde nicht eingetragen. | `[port:hamnet]` ändern (Abschnitt 4.2). |

---

## 6. Begriffe

- **Master:** Station, die Mailserver, Mailbox und HAMNET-Server für andere
  anbietet. Im Netz von DL4QB / DB0SEP heißt sie **Zentrale**.
- **Client:** normale Station, die an einem Master hängt.
- **Mailserver / Mailforwarder:** die Station, an die ein Client **alle**
  ausgehende Post gibt (Einstellung `mailforwarder`). Sie stellt zu.
- **Mailbox:** die gemeinsame Packet-Mailbox des Masters (z. B. `DL4QB-10`) mit
  Rubriken. Das **Postfach** dagegen ist deine persönliche Post.
- **Mailbox-Abgleich (Sync):** gnos gleicht die abonnierten Rubriken mit der
  Mailbox des Masters ab, in beide Richtungen.
- **HAMNET:** schnelles Datennetz der Funkamateure auf TCP/IP.
- **HAMNET-Schlüssel:** optionales Kennwort für ein Rufzeichen; normalerweise
  nicht nötig, nur bei Schlüsselpflicht des HAMNET-Servers.
- **Bake:** regelmäßige Aussendung einer Station; damit wird sie von anderen
  **gehört**.
- **Brücke:** Funktion des Masters, die Rundrufe zwischen UKW und HAMNET
  weitergibt.
- **MeshCom:** LoRa-Netz mit Internet-Anbindung; in gnos für kurze Nachrichten.
- **`gnos.ini`:** die Konfigurationsdatei deiner Station.
