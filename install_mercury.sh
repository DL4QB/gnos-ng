#!/usr/bin/env bash
# Installiert Mercury aus dem mitgelieferten .deb und legt die
# Konfigurationen unter /etc/mercury ab.
#
# Aufruf: ./install_mercury.sh
# Voraussetzung: Debian/Ubuntu/Mint, sudo.
set -eu

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEB="$(ls "$HERE"/vendor/mercury_*.deb 2>/dev/null | head -n 1 || true)"

if [ -z "$DEB" ]; then
    echo "Kein Mercury-.deb unter $HERE/vendor gefunden." >&2
    echo "Bauen mit: tools/build_mercury_deb.sh" >&2
    exit 1
fi

if [ "$(id -u)" -eq 0 ]; then
    SUDO=""
else
    SUDO="sudo"
fi

echo "Installiere $DEB ..."
$SUDO apt-get install -y "$DEB"

echo "Installiere Konfigurationen nach /etc/mercury ..."
$SUDO install -d -m 0755 /etc/mercury
for f in "$HERE"/etc/mercury-*.ini; do
    [ -f "$f" ] || continue
    $SUDO install -m 0644 "$f" "/etc/mercury/$(basename "$f")"
done

echo
echo "Pruefe Installation:"
if command -v mercury >/dev/null 2>&1; then
    mercury -V 2>&1 | head -n 2 || true
else
    echo "  mercury nicht im PATH gefunden." >&2
fi

MISSING="$(ldd /usr/bin/mercury 2>/dev/null | grep 'not found' || true)"
if [ -n "$MISSING" ]; then
    echo "  Fehlende Bibliotheken:" >&2
    echo "$MISSING" >&2
    echo "  Bitte Pakete nachinstallieren (z. B. libhamlib4)." >&2
    exit 1
fi

echo "  Bibliotheken vollstaendig."
echo
echo "Fertig. Start der Stationen mit:"
echo "  $HERE/examples/start_live_ic7100.sh"
echo "  $HERE/examples/start_live_ic7610.sh"
echo
echo "Hinweis: Audio- und PTT-Geraete in /etc/mercury/mercury-ic7100.ini"
echo "bzw. mercury-ic7610.ini muessen zur jeweiligen Hardware passen."
