# Änderungsprotokoll

Nur Unveröffentlicht und die letzten drei Versionen; je Version höchstens
fünf kurze Punkte. Ältere Details bleiben in der Git-Historie dieser Datei.

## Unveröffentlicht

## 0.47.30 – 19.12.2026 (BBS-Abgleich ohne vorabonnierte Rubrik)

- Neue Stationen abonnieren beim ersten BBS-Abgleich keine Rubrik mehr (`bbs_sync.ini`: `rubrics =` leer, vorher `Technik`); der erste Abgleich holt nur die Liste der Server-Rubriken, abonnierte Rubriken werden danach abgeglichen. Bestehende `bbs_sync.ini` bleiben unveraendert.

## 0.47.29 – 19.12.2026 (Sendepegel-Test, Digirig im Setup, Mail erst Funk, MeshCom max. 6 Zeilen; enthaelt die nie veroeffentlichten 0.47.27 und 0.47.28)

- Sendepegel-Test bei "Audio-Pegel": Knopf "Test-Ton senden" tastet die PTT und sendet bis zu 15 s einen 1-kHz-Ton ueber die gewaehlte Soundkarte (Stopp-Knopf, harte 15-s-Grenze, PTT wird immer freigegeben; Routen `/api/audio/txtest*`, Modul `txtest.py`); Empfangspegel-Anzeige wertet nur die letzten 10 Pegel und nach einem Reglerwechsel nur neue Zeilen aus (alte Uebersteuerung blieb sonst als "clip" stehen).
- Digirig Lite steht in allen Einrichtungen in der Geraeteliste und wird ueber die USB-Kennung 0d8c:0012 erkannt (setup.sh, Windows-Assistent GUI/Konsole, Weboberflaeche); PTT-HID, GPIO 3 und Soundkarte werden vorbelegt, andere CM108-Adapter nur von Hand.
- Mail/MeshCom: solange die Station auf UKW/HAMNET gehoert wird, bis zu 6 Funkversuche (Pause 2 min), MeshCom erst als letzter Ausweg; hoechstens 6 Zeilen je Mail fuer jeden Empfaenger (auch `m?g` und DM) mit Hinweis auf das Maximum und GNOS-NG; dieselbe Mail per `m?g` hoechstens alle 15 min, gekuerzte Mail gilt als zugestellt.
- Neueinrichtung ohne CAT (Digirig): alte rigctld-gnos.service wird entfernt und nicht mehr als Funkgeraet (IC-9700) eingelesen; Enter waehlt die Vorgabe.
- Digipeat standardmaessig an (Setup, Vorlagen; Migration `no` -> `yes`); Rundruf-Abgleich (`bcsync`) startet 1 min (+ bis 2 min) nach Programmstart statt nach 20-30 min.

## 0.47.28 – 19.12.2026 (CM108-PTT, Audio-Pegel; nie einzeln veroeffentlicht, in 0.47.29 enthalten)

- CM108-PTT (z. B. Digirig Lite) ueber Weboberflaeche/Einrichtungsassistent, auf Linux (`/dev/hidraw`) und Windows (HID-Pfad); Direwolf `PTT CM108`, Mercury `method=cm108`.
- Neuer Bereich "Audio-Pegel" auf "Meine Funkgeraete": Empfangs- und Sendelautstaerke per Regler (Linux ALSA-Mixer, Windows Endpunkt), AGC-Schalter unter Linux, Empfangspegel-Ampel aus dem Direwolf-Log.
- Fehler behoben (Windows): PowerShell-Ausgabe wird als UTF-8 gelesen; auf deutschem Windows fand die Weboberflaeche das CM108-Geraet nicht.
- Neue Routen `/api/audio`, `/api/audio/volume`, `/api/audio/agc`; Module `audiolevel.py`, `audiomixer_win.py`, `web/audio.py`.

