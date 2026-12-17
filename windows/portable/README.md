# Portables Windows-Paket (EXE-basiert)

Dieses Verzeichnis enthält alles, um das vollständig portable
Windows-Paket zu bauen:

```
gnos-ng-windows-portable-<version>.zip
```

Enthalten sind gnos-ng, eine eingebettete Python-Distribution, Textual,
Mercury und zwei native Windows-Launcher:

| Datei | Aufgabe |
|---|---|
| `Setup.exe` | Windows-GUI-Programm (kein Konsolenfenster): entsperrt das Paket (entfernt `Zone.Identifier`) und startet den grafischen Assistenten `windows\setup-gui.ps1` unsichtbar; `--console` startet die Konsolenfassung `windows\setup.ps1` (Diagnose) |
| `gnos-ng.exe` | startet Mercury (falls Port 8300 zu ist), dann `python\python.exe -m gnos_ng`, und beendet Mercury beim Verlassen |

**Wichtig:** Für Windows werden künftig **immer EXE-Launcher** ausgeliefert.
`.cmd`/`.ps1` bleiben nur Diagnose-Fallback, weil Windows 11 Dateien aus
einem heruntergeladenen ZIP blockieren kann (Mark-of-the-Web,
SmartScreen, Smart App Control). Eine `.cmd` lässt sich nicht signieren,
eine EXE schon.

## Bauen

```bash
windows/portable/build_portable.sh
```

Das ZIP landet wie die anderen Pakete im Elternordner des Projekts
(`/home/USER/gnos`; umstellbar mit `OUT_DIR`). Agentendateien und `AGENTS.md` sind
ausgeschlossen (gemeinsame Liste `packaging/package_excludes.txt`, auch für
`tools/build_install_package.sh`); der Build prüft das ZIP selbst darauf.

Optionen:

```bash
OUT=/pfad/paket.zip \
OUT_DIR=/pfad/ausgabe \
BUILD_DIR=/tmp/gnos-build \
CACHE=/tmp/gnos-cache \
KEEP=1 \
windows/portable/build_portable.sh
```

Voraussetzungen auf dem Build-Rechner:

- Linux x86_64
- `curl`, `unzip`, `zip`, `rsync`
- `python3` mit `pip`
- Internetzugang

Der Build lädt einmalig nach `$HOME/.cache/gnos-ng-portable` und baut
daraus das ZIP. Mit `KEEP=1` bleibt das temporäre Build-Verzeichnis
erhalten.

## Versionen und Quellen

| Bestandteil | Version | Quelle |
|---|---|---|
| Python embeddable | 3.12.10 | `https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip` |
| Mercury Windows x64 | 1.9.24 | `https://github.com/Rhizomatica/mercury/releases/download/v1.9.24/mercury-1.9.24-w64-1b13fab1.zip` |
| Mercury SHA-256 | – | `7b7951ba83a300716b60f271d81688e2db2bf47a81494048f17d5ca583e254d4` |
| Textual | 2.1.2 | PyPI, siehe `requirements-portable.txt` |
| Zig (Cross-Compiler) | 0.13.0 | `https://ziglang.org/download/0.13.0/zig-linux-x86_64-0.13.0.tar.xz` |

Die Python-Wheels werden mit

```bash
python3 -m pip download --only-binary=:all: \
    -r windows/portable/requirements-portable.txt
```

geladen und nach `python\Lib\site-packages` entpackt.

## Aufbau des Pakets

```
gnos-ng\
  Setup.exe
  gnos-ng.exe
  BITTE-ZUERST-LESEN.txt
  etc\
  var\
  gnos_ng\
  python\
    python.exe
    python312._pth
    Lib\site-packages\...
  mercury\
    mercury.exe
    *.dll
    mercury.ini.example
  windows\
    setup.ps1, remove.ps1, start.ps1, ...
```

`python312._pth` wird vom Build gesetzt auf:

```
python312.zip
.
..
Lib\site-packages
import site
```

Damit findet die eingebettete Python-Distribution sowohl die
Standardbibliothek als auch das Projektverzeichnis und Textual.

## Launcher kompilieren

Der Build ruft auf:

```bash
zig cc -target x86_64-windows-gnu -O2 -s \
    -o gnos-ng.exe launcher/gnos-ng.c -lws2_32 -luser32
zig cc -target x86_64-windows-gnu -O2 -s \
    -municode -Wl,--subsystem,windows \
    -o Setup.exe launcher/setup.c -luser32 -lshell32
```

`-Wl,--subsystem,windows` macht `Setup.exe` zum GUI-Programm (PE-Subsystem
2, kein Konsolenfenster); `-municode` wählt `wWinMain`.

`gnos-ng.exe` verhält sich so:

1. Argumente vorhanden? Dann `python -m gnos_ng <argumente>` ausführen
   (z. B. `gnos-ng.exe --version`, `--init-config`).
2. `etc\gnos.ini` fehlt? Dann `Setup.exe --from-launcher` starten; das
   eigene Konsolenfenster ist solange ausgeblendet.
3. Port 8300 prüfen; falls zu, `mercury\mercury.exe -C etc\mercury.ini`
   versteckt starten und bis zu 20 s warten.
4. `python\python.exe -m gnos_ng --config etc\gnos.ini --ui textual`
   im Programmverzeichnis starten.
5. Nach dem Beenden Mercury beenden, wenn es selbst gestartet wurde.

`Setup.exe` entfernt vor dem Start rekursiv den
`Zone.Identifier`-Stream und ruft ohne Fenster (`CREATE_NO_WINDOW`) auf:

```text
powershell.exe -NoProfile -STA -ExecutionPolicy Bypass -WindowStyle Hidden -File windows\setup-gui.ps1
```

Der Assistent (`setup-gui.ps1`, WinForms) und die Konsolenfassung
(`setup.ps1`) nutzen dieselben Funktionen aus `setup-common.ps1`.
Aufbau, Bau und Testverfahren: `VORGANGSSTAND.md`, Abschnitt 5.4.

## Direwolf unter Windows

Direwolf 1.8.1 liegt seit 0.27.4 im Paket (`direwolf\`, GPL-2.0, Quellen auf
GitHub `wb2osz/direwolf`). Es wird nichts außerhalb des gnos-Ordners
installiert. Im Setup ist UKW (`[port:vhf]`) vorbelegt; `etc\direwolf.conf`
und der Startbefehl werden geschrieben:

```ini
[ports]
active = vhf
default = vhf

[port:vhf]
modem = direwolf
host = 127.0.0.1
kiss_port = 8001
autostart = yes
command = "<Ordner>\direwolf\direwolf.exe" -c "<Ordner>\etc\direwolf.conf" -t 0
```

`gnos-ng.exe` startet den Prozess beim Start und beendet ihn beim
Verlassen (nie während einer Sendung). Nimmt `host:kiss_port` nicht binnen
15 s an, kommt eine Warnung und gnos läuft ohne Modem weiter. Die
Befehlszeile geht unter Windows ohne Shell an `CreateProcess`; Pfade mit
Leerzeichen in Anführungszeichen setzen. Für die VM ist kein zusätzliches
Python nötig.

Unter Windows kommt der selbst gestartete Prozess zusätzlich in ein
Job-Objekt mit `KILL_ON_JOB_CLOSE`: Stirbt gnos (auch durch einen Absturz),
beendet Windows Direwolf/Mercury mit. Unter Linux übernimmt das
`PR_SET_PDEATHSIG`.

In einer VirtualBox-VM ist das Host-Audio mehrere hundert Millisekunden
verzögert, die PTT nicht. Das Setup schreibt dort `TXDELAY 60` und
`TXTAIL 50` (sonst 60/10); siehe `windows/SETUP.md` Abschnitt 8.

### CAT-Automatik (`modem = auto`)

`modem = auto` braucht rigctld aus Hamlib, unter Windows z. B.
`rigctld.exe -m <Modell> -r COM3 -t 4532`. Im Port `rig = 127.0.0.1:4532`
setzen und die beiden Startbefehle `mercury_command` / `direwolf_command`
eintragen (bei `auto` gilt `command` nicht). gnos liest nur Frequenz und
Betriebsart; ohne erreichbares rigctld bleibt das letzte Modem stehen.
Beispiel: `examples/station_auto_ic7100.ini`.

## Setup und Entfernen

Der Assistent bevorzugt die mitgelieferte Python-Distribution
(`python\python.exe`), legt die Desktop-Verknüpfung auf `gnos-ng.exe`,
setzt in einem Admin-Schritt die Firewall-Regeln („gnos-ng MeshCom UDP
1799", „gnos-ng Mercury local only") und kann die Einstellungen einer
früheren Installation übernehmen (Update). Regeln anderer Installationen
bleiben dabei stehen.

`windows/remove.ps1` erkennt das mitgelieferte Python und überspringt
die Frage nach einer System-Python-Deinstallation. Der Ordner enthält
alles; zum Entfernen genügt Löschen des Ordners.

## Signierung

Das Testpaket ist **nicht signiert**. SmartScreen kann einmalig warnen.
Optionen:

- **SignPath Foundation** (kostenlos für Open Source): öffentliches
  Repo, OSI-Lizenz, CI, Code-Signing-Policy.
- **Azure Artifact Signing** (früher Trusted Signing): kostenpflichtig,
  Identitätsprüfung; Organisationen in der EU, Einzelpersonen nur
  USA/Kanada.
- **Kommerzielles OV/EV-Zertifikat**: Identitätsprüfung, Kosten, dafür
  sofort vertrauenswürdig.

Selbstsignieren hilft SmartScreen nicht. Wichtig: Das mitgelieferte
`mercury.exe` ist upstream-seitig unsigniert. Bei aktivem
**Smart App Control** kann es trotz signierter Launcher blockiert
werden.

## Getestet

- Build unter Linux mit Zig 0.13.0.
- Unter Wine: `gnos-ng.exe --version`, `import textual`,
  `import gnos_ng.ui_textual`, `--init-config`, `Setup.exe` mit
  PowerShell-Stub.
- Auf Windows 11 (Test durch den Benutzer): Setup, Start und Betrieb
  erfolgreich.
- 0.18.4 auf der Windows-10-VM: Assistent ohne Konsolenfenster,
  Neu-Einrichten inkl. PTT-Test (IC-7100), Update aus 0.18.3, Erststart
  über `gnos-ng.exe`, `Setup.exe --console`.
