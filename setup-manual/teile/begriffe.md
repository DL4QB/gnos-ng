- **AX.25:** Übertragungsprotokoll für Packet Radio auf UKW.
- **Baudrate (Bd):** Übertragungsgeschwindigkeit, z. B. `1200 Bd` oder
  `2400 Bd` auf dem Funkkanal oder `19200` bei der Steuerleitung zum
  Funkgerät. Beide Seiten müssen denselben Wert nutzen.
- **CAT / CI-V:** Steuerverbindung zwischen Computer und Funkgerät
  (Frequenz auslesen, Sendertastung schalten). CI-V heißt sie bei Icom.
- **COM-Port / serielle Schnittstelle:** Anschluss, über den der Computer
  das Funkgerät steuert. Unter Windows `COM3`, unter Linux `/dev/ttyUSB0`.
- **Direwolf:** Software-Modem für Packet Radio (AX.25 / FX.25) über die
  Soundkarte, für UKW/UHF.
- **Dummy-Load:** Kunstantenne, die die Sendeleistung aufnimmt, ohne zu
  strahlen. Für Tests geeignet.
- **FX.25:** Erweiterung von AX.25 mit Fehlerkorrektur für robustere
  Übertragung.
- **Hamlib:** Bibliothek, die viele Funkgeräte einheitlich steuert. Jedes
  Gerät hat eine Modellnummer (zeigt `rigctl -l`).
- **HAMNET:** Schnelles Datennetz im Amateurfunk auf Basis von TCP/IP.
- **HAMNET-Schlüssel:** Optionales Kennwort für die Anmeldung an einem
  HAMNET-Server. Normalerweise nicht nötig (die zentrale Station ist offen);
  nur wenn der Server eine Schlüsselpflicht hat (`require_key = yes`), bekommst
  du ihn vom Sysop der Station.
- **Mailbox (BBS):** Packet-Mailbox mit öffentlichen Rubriken und
  Nachrichten.
- **MeshCom:** LoRa-Funknetz für Textnachrichten, angebunden über einen
  eigenen Knoten per UDP (`EXTUDP`).
- **Mercury:** Software-Modem für Kurzwelle.
- **Postfach:** Deine persönliche Post in gnos-ng.
- **PTT (Push-To-Talk):** Schaltsignal, das das Funkgerät auf Senden
  schaltet.
- **rigctld:** Hintergrunddienst aus Hamlib, über den gnos-ng und Direwolf
  gemeinsam auf die Steuerschnittstelle des Funkgeräts zugreifen.
- **Selbst signiertes Zertifikat:** Vom eigenen Rechner erzeugter
  Schlüssel für HTTPS, den der Browser einmalig bestätigt haben möchte.
- **SmartScreen:** Windows-Sicherheitsprüfung, die vor Programmen ohne
  kostenpflichtige Herstellersignatur warnt.
- **SSID:** Zahl nach dem Bindestrich eines Rufzeichens (z. B. `-2` in
  `DL1ABC-2`), um mehrere Stationen oder Dienste unter einem Rufzeichen zu
  unterscheiden.
- **Sysop:** Betreiber einer zentralen Station oder Mailbox.
