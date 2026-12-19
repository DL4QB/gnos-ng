#!/usr/bin/env bash
# Startet ein komplettes Testlabor:
#   - Fake-Mercury (Ports 8100/8101)
#   - automatische Fake-Station DL2ABC (Port 8101)
#   - gnos-ng Station A (DL1ABC) im aktuellen Terminal
#
# Beenden mit 'quit' in gnos-ng oder Strg-C.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE" || exit 1
LOGDIR="${TMPDIR:-/tmp}/gnos-ng-lab"
mkdir -p "$LOGDIR"
MERCURY_LOG="$LOGDIR/fake_mercury.log"
STATION_LOG="$LOGDIR/fake_station.log"

cleanup() {
    [ -n "${STATION_PID:-}" ] && kill "$STATION_PID" 2>/dev/null
    [ -n "${MERCURY_PID:-}" ] && kill "$MERCURY_PID" 2>/dev/null
    wait "$STATION_PID" 2>/dev/null
    wait "$MERCURY_PID" 2>/dev/null
}
trap cleanup EXIT INT TERM

python3 tools/fake_mercury.py >"$MERCURY_LOG" 2>&1 &
MERCURY_PID=$!
python3 tools/fake_station.py --config examples/station_fake.ini >"$STATION_LOG" 2>&1 &
STATION_PID=$!

sleep 1.5
if ! kill -0 "$MERCURY_PID" 2>/dev/null; then
    echo "Fake-Mercury konnte nicht starten: $MERCURY_LOG" >&2
    exit 1
fi
if ! kill -0 "$STATION_PID" 2>/dev/null; then
    echo "Fake-Station konnte nicht starten: $STATION_LOG" >&2
    exit 1
fi

echo "Testlabor laeuft:"
echo "  A: DL1ABC  -> Mercury 8100"
echo "  B: DL2ABC  -> Mercury 8101 (Bot)"
echo "  Telnet:    telnet 127.0.0.1 2323   (Login: Rufzeichen / Passwort=Rufzeichen)"
echo "  Logs: $LOGDIR"
echo
echo "Beispiele:"
echo "  c DL2ABC"
echo "  hallo"
echo "  m DL2ABC   (Betreff, Text, dann '.')"
echo "  d          (danach kommt die Antwort per SMTP)"
echo "  bbs        (l, r 1, a 1, q)"
echo "  c DL2ABC ; send /pfad/datei"
echo "  convers #gnos   (/help, /topic, /who, /me, /leave)"
echo "  mheard / status / monitor on / fake on / win 2 / help"
echo
python3 -m gnos_ng --config examples/station_a.ini
RC=$?
echo
echo "Labor beendet. Bot-Log: $STATION_LOG"
exit "$RC"
