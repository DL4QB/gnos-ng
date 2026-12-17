#!/usr/bin/env bash
# Stellt sicher, dass die beiden PDFs des Handbuchs Netzszenarien (deutsch und
# englisch) der aktuellen Version im Zielordner liegen:
#   gnos-handbuch-netzszenarien-<version>.pdf
#   gnos-manual-network-scenarios-<version>.pdf
# Sind sie vorhanden und neuer als alle Quellen (Markdown, Bilder, md2html),
# werden sie wiederverwendet, sonst neu gebaut (build_handbuecher_pdf.sh --netz).
# Schlaegt der Bau fehl, endet das Skript mit Fehler (Export nach GitHub darf
# das Handbuch nicht auslassen, AGENTS.md "Netzszenarien-Handbuch").
#
# Aufruf: packaging/ensure_netz_pdfs.sh <zielordner>
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(dirname "$HERE")"
DOCS="$ROOT/docs/handbuecher"
OUTDIR="${1:?usage: packaging/ensure_netz_pdfs.sh <zielordner>}"
VERSION="$(cd "$ROOT" && python3 -c 'import gnos_ng; print(gnos_ng.__version__)')"
mkdir -p "$OUTDIR"

fresh=1
for stem in gnos-handbuch-netzszenarien gnos-manual-network-scenarios; do
    pdf="$OUTDIR/$stem-$VERSION.pdf"
    if [ ! -s "$pdf" ]; then
        fresh=0
        continue
    fi
    if [ -n "$(find "$DOCS/$stem.md" "$DOCS/images" "$HERE/md2html.py" \
            -newer "$pdf" -type f -print -quit 2>/dev/null)" ]; then
        fresh=0
    fi
done

if [ "$fresh" = 1 ]; then
    echo "Netzszenarien-PDFs $VERSION sind aktuell ($OUTDIR)"
    exit 0
fi

"$HERE/build_handbuecher_pdf.sh" --netz "$OUTDIR"
for stem in gnos-handbuch-netzszenarien gnos-manual-network-scenarios; do
    [ -s "$OUTDIR/$stem-$VERSION.pdf" ] \
        || { echo "FEHLER: $stem-$VERSION.pdf fehlt nach dem Bau" >&2; exit 1; }
done
