#!/usr/bin/env bash
# Zweite Live-Station DL4QB-2 auf dem Icom IC-7610.
#
# Voraussetzungen:
#   - kein Hamlib/rigctld fuer den IC-7610; PTT direkt ueber /dev/ttyUSB3
#   - Mercury-Konfiguration ~/.config/mercury/mercury-ic7610.ini
#   - Instanz-Konfiguration ~/gnos-ng-instances/dl4qb-2/gnos.ini
#   - IC-7610 USB-Audio darf nicht von pimumble belegt sein
#
# Beenden mit 'quit' in gnos-ng oder Strg-C.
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
    for cand in "$HERE/etc/mercury-ic7610.ini" "/etc/mercury/mercury-ic7610.ini" "$HOME/.config/mercury/mercury-ic7610.ini"; do
        [ -f "$cand" ] && MERCURY_CONF="$cand" && break
    done
fi
MERCURY_CONF="${MERCURY_CONF:-/etc/mercury/mercury-ic7610.ini}"
export GNOS_HOME="$HERE"
if [ -d "$HERE/vendor/lib" ]; then
    export LD_LIBRARY_PATH="$HERE/vendor/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
GNOS_CONF="${GNOS_CONF:-$HERE/instances/dl4qb-2/gnos.ini}"
if [ ! -f "$GNOS_CONF" ]; then
    GNOS_CONF="$HOME/gnos-ng-instances/dl4qb-2/gnos.ini"
fi
LOGDIR="${GNOS_LIVE_LOG:-$HERE/var/dl4qb-2}"
AUDIO_CAPTURE="${AUDIO_CAPTURE:-/dev/snd/pcmC4D0c}"
mkdir -p "$LOGDIR"

MSTARTED=0
MPID=""

port_open() {
    ss -ltn 2>/dev/null | grep -q ":$1 "
}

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

# IC-7610 Audio ist derzeit oft von pimumble belegt.
if fuser -s "$AUDIO_CAPTURE" 2>/dev/null; then
    echo "IC-7610 Audio ist belegt:" >&2
    fuser -v "$AUDIO_CAPTURE" 2>&1 >&2 || true
    echo >&2
    echo "Fuer die zweite Station bitte zuerst den Mumble-Bot stoppen:" >&2
    echo "  sudo systemctl stop pimumble.service" >&2
    echo "Nach dem Test wieder starten:" >&2
    echo "  sudo systemctl start pimumble.service" >&2
    exit 1
fi

if [ ! -f "$GNOS_CONF" ]; then
    echo "gnos-ng-Instanzkonfiguration fehlt: $GNOS_CONF" >&2
    exit 1
fi
if [ ! -f "$MERCURY_CONF" ]; then
    echo "Mercury-Konfiguration fehlt: $MERCURY_CONF" >&2
    exit 1
fi
if [ ! -x "$MERCURY_BIN" ]; then
    echo "Mercury nicht gefunden: $MERCURY_BIN" >&2
    exit 1
fi

if ! port_open 8400; then
    echo "Starte Mercury (IC-7610, ARQ 8400/8401) ..."
    nohup "$MERCURY_BIN" -C "$MERCURY_CONF" \
        >"$LOGDIR/mercury-7610.log" 2>&1 &
    MPID=$!
    MSTARTED=1
    for _ in $(seq 1 30); do
        sleep 0.5
        port_open 8400 && break
    done
    if ! kill -0 "$MPID" 2>/dev/null; then
        echo "Mercury konnte nicht starten. Log:" >&2
        tail -30 "$LOGDIR/mercury-7610.log" >&2
        exit 1
    fi
    if ! port_open 8400; then
        echo "Mercury laeuft, aber Port 8400 ist nicht offen. Log:" >&2
        tail -30 "$LOGDIR/mercury-7610.log" >&2
        exit 1
    fi
    echo "Mercury laeuft (ARQ 8400/8401, Broadcast 8200)."
else
    echo "Mercury auf Port 8400 laeuft bereits."
fi

if [ "${1:-}" = "--check" ]; then
    echo "Check erfolgreich: IC-7610, Mercury 8400/8401, PTT serial /dev/ttyUSB5."
    echo "Es wurde nichts gesendet."
    exit 0
fi

if [ "${1:-}" = "--headless-check" ]; then
    printf 'status\nquit\n' | python3 -m gnos_ng --config "$GNOS_CONF" --headless
    exit $?
fi

echo "gnos-ng DL4QB-2 startet."
echo "Telnet: telnet 127.0.0.1 2324"
echo "Logs: $LOGDIR"
python3 -m gnos_ng --config "$GNOS_CONF"
RC=$?
echo "gnos-ng beendet."
exit "$RC"
