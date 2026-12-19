#!/usr/bin/env bash
# Live-Start auf dem IC-7100-Rechner.
# Startet Mercury nur, wenn Port 8300 noch nicht lauscht.
# Beendet Mercury beim Verlassen nur, wenn dieses Skript es gestartet hat.
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$HERE" || exit 1

if [ -z "${MERCURY_BIN:-}" ]; then
    for cand in "$HERE/vendor/mercury/mercury" "/usr/bin/mercury" "$HOME/mercury/mercury"; do
        [ -x "$cand" ] && MERCURY_BIN="$cand" && break
    done
fi
MERCURY_BIN="${MERCURY_BIN:-/usr/bin/mercury}"
if [ -z "${MERCURY_CONF:-}" ]; then
    for cand in "$HERE/etc/mercury-ic7100.ini" "/etc/mercury/mercury-ic7100.ini" "$HOME/.config/mercury/mercury-ic7100.ini"; do
        [ -f "$cand" ] && MERCURY_CONF="$cand" && break
    done
fi
MERCURY_CONF="${MERCURY_CONF:-/etc/mercury/mercury-ic7100.ini}"
export GNOS_HOME="$HERE"
if [ -d "$HERE/vendor/lib" ]; then
    export LD_LIBRARY_PATH="$HERE/vendor/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
LOGDIR="${GNOS_LIVE_LOG:-$HERE/var/dl4qb-1}"
mkdir -p "$LOGDIR"

MSTARTED=0
MPID=""

port_open() {
    ss -ltn 2>/dev/null | grep -q ':8300 '
}

if ! port_open; then
    if [ ! -x "$MERCURY_BIN" ]; then
        echo "Mercury nicht gefunden: $MERCURY_BIN" >&2
        exit 1
    fi
    if [ ! -f "$MERCURY_CONF" ]; then
        echo "Mercury-Konfiguration fehlt: $MERCURY_CONF" >&2
        exit 1
    fi
    echo "Starte Mercury ..."
    nohup "$MERCURY_BIN" -C "$MERCURY_CONF" >"$LOGDIR/mercury.log" 2>&1 &
    MPID=$!
    MSTARTED=1
    for _ in $(seq 1 20); do
        sleep 0.5
        port_open && break
    done
    if ! kill -0 "$MPID" 2>/dev/null; then
        echo "Mercury konnte nicht starten. Log:" >&2
        tail -30 "$LOGDIR/mercury.log" >&2
        exit 1
    fi
    if ! port_open; then
        echo "Mercury laeuft, aber Port 8300 ist nicht offen. Log:" >&2
        tail -30 "$LOGDIR/mercury.log" >&2
        kill "$MPID" 2>/dev/null
        exit 1
    fi
    echo "Mercury laeuft (Port 8300/8301)."
else
    echo "Mercury laeuft bereits (Port 8300 belegt)."
fi

mercury_pids() {
    # Nur echte Mercury-Prozesse, nicht Shells mit aehnlicher Kommandozeile.
    for pid in $(pgrep -x mercury 2>/dev/null); do
        if tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -Fq -- "$MERCURY_CONF"; then
            echo "$pid"
        fi
    done
}

cleanup() {
    # Immer die zu dieser Station passende Mercury-Instanz beenden.
    if [ "$MSTARTED" = 1 ] && [ -n "$MPID" ]; then
        kill "$MPID" 2>/dev/null
        for _ in $(seq 1 20); do
            kill -0 "$MPID" 2>/dev/null || break
            sleep 0.2
        done
        wait "$MPID" 2>/dev/null
    fi
    for pid in $(mercury_pids); do
        kill "$pid" 2>/dev/null
    done
    for _ in $(seq 1 20); do
        [ -z "$(mercury_pids)" ] && break
        sleep 0.2
    done
}
trap cleanup EXIT INT TERM HUP

if [ "${1:-}" = "--check" ]; then
    echo "Check erfolgreich: Mercury erreichbar auf 8300/8301."
    echo "Es wurde nichts gesendet."
    exit 0
fi

if [ "${1:-}" = "--headless-check" ]; then
    printf 'status\nquit\n' | python3 -m gnos_ng \
        --config examples/station_live_ic7100.ini --headless
    exit $?
fi

echo "gnos-ng startet. Telnet: telnet 127.0.0.1 2323"
python3 -m gnos_ng --config examples/station_live_ic7100.ini
RC=$?
echo "gnos-ng beendet."
echo "Mercury-Log: $LOGDIR/mercury.log"
exit "$RC"
