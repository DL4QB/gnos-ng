#!/usr/bin/env bash
# Startet den lokalen Demo-Betrieb: Fake-Mercury + zwei gnos-ng-Instanzen.
#
#   ./examples/run_demo.sh            # zwei Terminalfenster (GNOME)
#   ./examples/run_demo.sh --manual   # nur Fake-Mercury, Startbefehle ausgeben
#
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE" || exit 1

MODE="${1:-auto}"

python3 tools/fake_mercury.py &
FAKE_PID=$!
trap 'kill "$FAKE_PID" 2>/dev/null' EXIT INT TERM
sleep 1

manual() {
    cat <<'EOF'

Fake-Mercury laeuft. Starte die beiden Stationen in zwei Terminals:

  Terminal A:  cd /home/USER/gnos/gnos-ng
               python3 -m gnos_ng --config examples/station_a.ini

  Terminal B:  cd /home/USER/gnos/gnos-ng
               python3 -m gnos_ng --config examples/station_b.ini

Ablauf:
  A: c DL2ABC
  A: hallo von A
  A: m DL2ABC  /  Betreff  /  Text  /  .
  A: d
  B: bbs  /  r 1  /  a 1  /  Antwort  /  .

Beenden mit Strg-C in diesem Terminal beendet auch den Fake-Mercury.
EOF
}

if [ "$MODE" = "--manual" ]; then
    manual
    wait "$FAKE_PID"
    exit 0
fi

if command -v gnome-terminal >/dev/null 2>&1 && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    gnome-terminal --title="gnos-ng Station A (DL1ABC)" -- \
        bash -c "cd '$HERE'; python3 -m gnos_ng --config examples/station_a.ini; exec bash" &
    gnome-terminal --title="gnos-ng Station B (DL2ABC)" -- \
        bash -c "cd '$HERE'; python3 -m gnos_ng --config examples/station_b.ini; exec bash" &
    echo "Zwei Stationen gestartet. Strg-C beendet den Fake-Mercury."
    wait "$FAKE_PID"
else
    manual
    wait "$FAKE_PID"
fi
