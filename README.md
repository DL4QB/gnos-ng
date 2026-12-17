# gnos-ng

Native Neuimplementierung des Packet-Radio-Programms **gnos** (KA9Q NOS) in Python
(ab 3.9, überwiegend Standardbibliothek). Chat, Mailbox/BBS, SMTP, Rundrufe und
Bildübertragung laufen über UKW (AX.25/Direwolf), KW (Mercury-Modem), HAMNET und
MeshCom. Dazu kommen ein hybrides Mesh-Routing (RIP und DSR), eine Weboberfläche
und eine Textoberfläche (Textual oder curses).

> Stand: Entwicklungsstand für Funkamateure. Der Quelltext wird privat gepflegt und
> hier auf Zuruf des Autors veröffentlicht; der Stand entspricht jeweils einer
> Version aus `CHANGELOG.md`.

## Installation

**Linux (Raspberry Pi / Debian 13):**

```bash
./setup.sh            # fragt nach Rufzeichen, Funkgerät und Ports
./start.sh
./setup.sh --help     # alle Optionen; --check-only prüft nur die Voraussetzungen
```

**Windows:** `windows/setup.cmd` (portables Paket, alles im Programmordner),
`windows/update.cmd`, `windows/remove.ps1`. Hinweise: `windows/README-WINDOWS.md`
und `windows/SETUP.md`.

Konfigurationsbeispiele liegen in `examples/`, Dienstvorlage in `etc/systemd/`.

## Pakete und Updates

Fertige, signierte Pakete werden getrennt vom Quelltext verteilt; das Programm
prüft Updates mit einem eingebauten öffentlichen Schlüssel
(`gnos_ng/updater/release_key.py`). Die privaten Schlüssel gehören nie in dieses
Repository.

## Änderungen

- `CHANGELOG.md`: Änderungsprotokoll der letzten Versionen
- `RELEASE-NOTES.md`: Hinweise je Version

## Lizenz

GPL, siehe `LICENSE`. Die mitgelieferte Mercury-Software unter `vendor/mercury/`
steht unter ihrer eigenen Lizenz.

Kontakt: DL4QB (dl4qb@darc.de)
